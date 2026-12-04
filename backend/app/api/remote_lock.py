"""Lokal/fjern-spærring (NY-12, lag 2): manuel spærring af fjernbetjening pr. PLC eller for alle, og valg af lokal-signal.

Alt går gennem `WriteGuard` (services/write_guard.py). Tekniker og admin må sætte og hæve spærringen og vælge lokal-signal — den
der må sætte den manuelle spærring kan altid også hæve den (ingen lockout). Lokal-signalet styres af PLC'en og kan ikke hæves
herfra. Hver ændring auditeres. Den løbende tilstand pr. PLC står i live-strømmen (`plcs[...].remote`) for alle brugere."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from ..services.errors import ServiceError
from ..services.write_guard import ALL, WriteGuard
from .auth import ENGINEER, audit

router = APIRouter(prefix="/api/remote-lock")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LockBody(_Model):
    locked: bool
    reason: str = ""


class SignalBody(_Model):
    tag: str | None = None      # None/tom = intet lokal-signal


def _guard(request: Request) -> WriteGuard:
    return request.app.state.manager.write_guard    # type: ignore[no-any-return]


@router.get("", dependencies=[ENGINEER])
async def get_remote_lock(request: Request) -> dict[str, Any]:
    return _guard(request).config()


def _set(request: Request, scope: str, body: LockBody) -> dict[str, Any]:
    user = request.state.user
    result = _guard(request).set_manual(scope, body.locked, body.reason, user.username)
    old = result["old"]
    audit(request, "remote_lock.set" if body.locked else "remote_lock.clear", scope,
          {"scope": "all" if scope == ALL else scope, "old": old, "new": {"locked": result["locked"], "reason": result["reason"],
                                                                         "by": user.username}})
    return _guard(request).config()


@router.put("/all", dependencies=[ENGINEER])
async def put_all(body: LockBody, request: Request) -> dict[str, Any]:
    return _set(request, ALL, body)


@router.put("/plc/{key}", dependencies=[ENGINEER])
async def put_plc(key: str, body: LockBody, request: Request) -> dict[str, Any]:
    if key == ALL:
        raise ServiceError(400, "'*' er ikke en PLC-nøgle — brug /api/remote-lock/all")
    return _set(request, key, body)


@router.put("/plc/{key}/signal", dependencies=[ENGINEER])
async def put_signal(key: str, body: SignalBody, request: Request) -> dict[str, Any]:
    user = request.state.user
    result = _guard(request).set_signal(key, body.tag, user.username)
    audit(request, "remote_lock.signal", key, {"plc": key, "old": result["old"], "new": result["tag"]})
    # signal-tagget kan have været sat på pause (kun en deaktiveret tegning brugte det): det skal pollas nu
    request.app.state.manager.reload_tags()
    return _guard(request).config()
