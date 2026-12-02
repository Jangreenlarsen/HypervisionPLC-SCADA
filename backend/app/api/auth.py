"""Login, sessioner og brugeradministration (lag 2) + rolle-afhængigheder til alle andre routes."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from fastapi import APIRouter, Depends, Request, Response, WebSocket
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import HTTPConnection

from .. import clientip
from ..services.auth import DEVICE_COOKIE_TTL_S, AuthService, CurrentUser, role_at_least
from ..services.errors import ServiceError

COOKIE = "scada_session"
DEVICE_MAX_AGE = int(DEVICE_COOKIE_TTL_S)
DEVICE_COOKIE = "scada_dev"      # "kendt enhed": signeret, 90 dage — se services/auth.py (login-lås pr. brugernavn)
router = APIRouter(prefix="/api")


def _auth(request: Request) -> AuthService:
    return request.app.state.auth_service


def client_ip(request: HTTPConnection) -> str:
    """Klientens adresse — til login-låsning, audit, integrationsnøglers `ip_allow` og hastighedsgrænser. ALTID denne funktion,
    aldrig `request.client.host` (det er proxyens adresse bag nginx). Headers (X-Real-IP, X-Forwarded-For) bruges kun, når
    forbindelsen kommer fra en betroet proxy (SCADA_TRUSTED_PROXIES / System › Konfiguration) — se app/clientip.py."""
    peer = request.client.host if request.client else ""
    nets = clientip.trusted_networks(request.app.state.settings.trusted_proxies)
    return clientip.resolve(peer, request.headers.get("x-real-ip"), ", ".join(request.headers.getlist("x-forwarded-for")), nets)


def require(role: str, *, allow_password_change: bool = False) -> Callable[[Request], CurrentUser]:
    """Afhængighed: kræver login med mindst `role`. Rollen tjekkes i backend — UI'et skjuler blot knapper."""

    def dependency(request: Request) -> CurrentUser:
        user, capped = _auth(request).session_lookup(request.cookies.get(COOKIE))
        if user is None:
            raise ServiceError(401, "Sessionen er udløbet — log ind igen" if capped else "Du er ikke logget ind")
        if user.must_change_password and not allow_password_change:
            raise ServiceError(403, "Du skal skifte din adgangskode før du kan fortsætte")
        if not role_at_least(user.role, role):
            raise ServiceError(403, f"Kræver rollen '{role}' — du er '{user.role}'")
        request.state.user = user
        return user

    return dependency


def audit(request: Request, action: str, target: str = "", detail: dict[str, Any] | None = None) -> None:
    """Registrér en gennemført konfigurationsændring (kaldes efter succes)."""
    user = getattr(request.state, "user", None)
    request.app.state.audit_service.record(user.username if user else "-", client_ip(request), action, target,
                                           detail or {})


VIEWER = Depends(require("viewer"))
ENGINEER = Depends(require("engineer"))
ADMIN = Depends(require("admin"))


def websocket_user(ws: WebSocket) -> CurrentUser | None:
    """Brugeren bag WebSocket-forbindelsens session. Forbindelsen fornyer IKKE sessionen (SIK-6) — ellers holder en åben fane
    den i live for evigt — undtagen for rollen `panel` (kiosk/vægskærm, som kun har WebSocket-trafik)."""
    auth = ws.app.state.auth_service
    token = ws.cookies.get(COOKIE)
    user = auth.session_user(token, renew=False)
    if user is not None and user.role == "panel":
        user = auth.session_user(token)
    if user is None or user.must_change_password:
        return None
    return user


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginBody(_Model):
    username: str
    password: str


class PasswordBody(_Model):
    old_password: str
    new_password: str


class UserCreate(_Model):
    username: str
    role: str
    password: str
    drawings: list[str] | None = None  # None = alle tegninger


class UserUpdate(_Model):
    role: str | None = None
    disabled: bool | None = None
    password: str | None = None
    drawings: list[str] | None = None  # sendes null eksplicit = alle tegninger


@router.post("/auth/login")
async def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
    try:
        # scrypt i en tråd (kodeanalyse 2, G1): ellers holdt fejlede logins hele serveren travl
        token, user = await asyncio.to_thread(_auth(request).login, body.username, body.password, client_ip(request),
                                              request.cookies.get(DEVICE_COOKIE))
    except ServiceError as exc:
        request.app.state.audit_service.record(body.username[:64], client_ip(request), "login", body.username[:64],
                                               {}, "error", exc.message)
        raise
    request.app.state.audit_service.record(user.username, client_ip(request), "login", user.username)
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/",
                        secure=request.app.state.settings.cookie_secure,
                        max_age=int(_auth(request).session_ttl_s))
    device = _auth(request).issue_device_cookie(user.username)       # fornyes ved hvert login (90 dage fra nu)
    if device:
        response.set_cookie(DEVICE_COOKIE, device, httponly=True, samesite="strict", path="/",
                            secure=request.app.state.settings.cookie_secure, max_age=DEVICE_MAX_AGE)
    return user.public()


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, response: Response) -> None:
    _auth(request).logout(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")


@router.get("/auth/me")
async def me(user: CurrentUser = Depends(require("viewer", allow_password_change=True))) -> dict[str, Any]:
    return user.public()


class PaletteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(max_length=100)


@router.get("/auth/me/palette")
async def get_palette(request: Request, user: CurrentUser = Depends(require("engineer"))) -> dict[str, Any]:
    """"Mine symboler" i Tegn (v0.78.0) — pr. bruger."""
    return {"symbols": _auth(request).palette(user)}


@router.put("/auth/me/palette")
async def put_palette(body: PaletteBody, request: Request, user: CurrentUser = Depends(require("engineer"))) -> dict[str, Any]:
    return {"symbols": _auth(request).set_palette(user, body.symbols)}


@router.post("/auth/password", status_code=204)
async def change_password(body: PasswordBody, request: Request,
                          user: CurrentUser = Depends(require("viewer", allow_password_change=True))) -> None:
    await asyncio.to_thread(_auth(request).change_own_password, user, body.old_password, body.new_password)
    audit(request, "user.password", user.username)


@router.get("/users", dependencies=[ADMIN])
async def list_users(request: Request) -> list[dict[str, Any]]:
    return _auth(request).list_users()


@router.post("/users", status_code=201, dependencies=[ADMIN])
async def create_user(body: UserCreate, request: Request) -> dict[str, Any]:
    result = _auth(request).create_user(body.model_dump())
    audit(request, "user.create", body.username, {"role": body.role, "drawings": body.drawings})
    return result


@router.patch("/users/{username}")
async def update_user(username: str, body: UserUpdate, request: Request,
                      user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    result = _auth(request).update_user(user, username, data)
    audit(request, "user.update", username, data)
    return result


@router.delete("/users/{username}", status_code=204)
async def delete_user(username: str, request: Request, user: CurrentUser = Depends(require("admin"))) -> None:
    _auth(request).delete_user(user, username)
    audit(request, "user.delete", username)
