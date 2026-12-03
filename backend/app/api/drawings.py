"""REST for tegninger og bindinger (lag 2)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from ..services.drawings import KEEP_VERSIONS, DrawingService
from ..services.errors import ServiceError
from ..services.scope import ScopeService
from .auth import ENGINEER, VIEWER, audit

router = APIRouter(prefix="/api/drawings")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DrawingCreate(_Model):
    name: str
    svg: str
    comment: str = Field(default="", max_length=200)


class VersionCreate(_Model):
    svg: str
    comment: str = Field(default="", max_length=200)
    activate: bool = True
    base_active: int | None = Field(default=None, ge=0)    # UI-2: udgivet version editoren startede fra (kun ved udgivelse); skiftet siden = 409
    base_version: int | None = Field(default=None, ge=0)   # UI-2: nyeste version editoren startede fra; ændret siden = 409. None = ingen kontrol


class DrawingUpdate(_Model):
    name: str | None = None
    active_version: int | None = None
    disabled: bool | None = None   # True = offline (ingen live-data/betjening/polling), False = aktiv igen


class ParentUpdate(_Model):
    parent_id: str | None = Field(default=None, max_length=64)   # None/""/whitespace = ingen overordnet tegning


class StartDrawing(_Model):
    drawing: str | None = Field(default=None, max_length=64)  # None/"" = ingen (den første vises)


class SymbolUpdate(_Model):
    """description: forklaring (tom = fjern). Betjening og animationer sættes op i guiden (symbol_config)."""
    description: str | None = Field(default=None, max_length=500)


class ElementBindings(_Model):
    bindings: list[dict[str, Any]] = Field(max_length=10)


def _svc(request: Request) -> DrawingService:
    return request.app.state.drawing_service


def _scope(request: Request) -> ScopeService:
    return request.app.state.scope_service


def _check(request: Request, drawing_id: str) -> None:
    """Tegninger uden for brugerens adgang 'findes ikke' (afslør ikke at de eksisterer)."""
    if not _scope(request).can_see_drawing(request.state.user, drawing_id):
        raise ServiceError(404, f"Tegningen '{drawing_id}' findes ikke")


def _hide_parent(d: dict[str, Any], allowed: set[str] | None) -> dict[str, Any]:
    """En forælder brugeren ikke har adgang til afsløres ikke (hverken id eller navn): parent_id = null."""
    if allowed is not None and d.get("parent_id") not in allowed:
        return {**d, "parent_id": None}
    return d


def _out(request: Request, d: dict[str, Any]) -> dict[str, Any]:
    """ALLE svar med en tegning går gennem her, så en skjult forælders id aldrig forlader serveren."""
    return _hide_parent(d, _scope(request).drawing_ids(request.state.user))


@router.get("", dependencies=[VIEWER])
async def list_drawings(request: Request) -> list[dict[str, Any]]:
    allowed = _scope(request).drawing_ids(request.state.user)
    return [_hide_parent(d, allowed) for d in _svc(request).list() if allowed is None or d["id"] in allowed]


@router.put("/start", dependencies=[ENGINEER])
async def set_start_drawing(body: StartDrawing, request: Request) -> dict[str, Any]:
    """Vælg tegningen Overview åbner med. Brugere uden adgang til den får deres første tilladte."""
    _svc(request).set_start_drawing(body.drawing)
    audit(request, "drawing.start", body.drawing or "", {"drawing": body.drawing})
    return {"drawing": _svc(request).start_drawing()}


@router.post("", status_code=201, dependencies=[ENGINEER])
async def create_drawing(body: DrawingCreate, request: Request) -> dict[str, Any]:
    result = _svc(request).create(body.name, body.svg, body.comment)
    audit(request, "drawing.create", result["drawing"]["id"], {"name": body.name, "report": result["report"]})
    return {**result, "drawing": _out(request, result["drawing"])}


@router.get("/{drawing_id}", dependencies=[VIEWER])
async def get_drawing(drawing_id: str, request: Request) -> dict[str, Any]:
    _check(request, drawing_id)
    return _out(request, _svc(request).get(drawing_id))


@router.patch("/{drawing_id}", dependencies=[ENGINEER])
async def update_drawing(drawing_id: str, body: DrawingUpdate, request: Request) -> dict[str, Any]:
    _check(request, drawing_id)
    svc = _svc(request)
    if body.name is not None:
        svc.rename(drawing_id, body.name)
    if body.active_version is not None:
        svc.activate(drawing_id, body.active_version)
    if body.disabled is not None:
        svc.set_disabled(drawing_id, body.disabled)
        # Tags kun denne tegning bruger holder op med/starter igen at blive pollet; symbol-runtime springer den over
        request.app.state.manager.reload_tags()
        request.app.state.symbol_runtime.reload()
    audit(request, "drawing.update", drawing_id, body.model_dump(exclude_unset=True))
    return _out(request, svc.get(drawing_id))


@router.put("/{drawing_id}/parent", dependencies=[ENGINEER])
async def set_parent(drawing_id: str, body: ParentUpdate, request: Request) -> dict[str, Any]:
    """Sæt (parent_id) eller ryd (null/tom) den overordnede tegning. Reglerne kontrolleres i backend."""
    _check(request, drawing_id)
    if body.parent_id and body.parent_id.strip():
        _check(request, body.parent_id.strip())     # en begrænset bruger kan ikke pege på en tegning, hun ikke ser
    restricted = _scope(request).drawing_ids(request.state.user) is not None
    old, new = _svc(request).set_parent(drawing_id, body.parent_id, reveal_depth=not restricted)
    if old != new:                                  # uændret forælder: intet skrevet, intet at revidere
        audit(request, "drawing.parent", drawing_id, {"old": old, "new": new})
    return _out(request, _svc(request).get(drawing_id))


@router.get("/{drawing_id}/usage", dependencies=[ENGINEER])
async def drawing_usage(drawing_id: str, request: Request) -> dict[str, Any]:
    """Hvad en sletning af tegningen rammer (til bekræftelsen). Skjulte tegninger/brugere nævnes ikke for en begrænset bruger."""
    _check(request, drawing_id)
    return _svc(request).usage(drawing_id, _scope(request).drawing_ids(request.state.user))


@router.delete("/{drawing_id}", status_code=204, dependencies=[ENGINEER])
async def delete_drawing(drawing_id: str, request: Request) -> None:
    _check(request, drawing_id)
    _svc(request).delete(drawing_id)
    audit(request, "drawing.delete", drawing_id)


@router.post("/{drawing_id}/versions", status_code=201, dependencies=[ENGINEER])
async def add_version(drawing_id: str, body: VersionCreate, request: Request) -> dict[str, Any]:
    _check(request, drawing_id)
    # i en tråd: beskæringen (og dens backup før den første) må ikke blokere event-loopet
    result = await asyncio.to_thread(_svc(request).add_version, drawing_id, body.svg, body.comment, body.activate,
                                    body.base_version, body.base_active)
    pruned = result.pop("pruned", [])
    audit(request, "drawing.version", drawing_id, {"version": result["version"], "report": result["report"]})
    if pruned:      # DRI-3: ældre versioner end de nyeste 50 (den aktive bevares) er slettet
        audit(request, "drawing.prune", drawing_id, {"versions": pruned, "kept": KEEP_VERSIONS})
    return {**result, "drawing": _out(request, result["drawing"])}


@router.get("/{drawing_id}/svg", dependencies=[VIEWER])
async def get_svg(drawing_id: str, request: Request, version: int | None = None) -> Response:
    _check(request, drawing_id)
    svg = _svc(request).svg(drawing_id, version)
    # Saneret SVG serveres med CSP, så den heller ikke kan køre script hvis den åbnes direkte.
    return Response(svg, media_type="image/svg+xml",
                    headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
                             "X-Content-Type-Options": "nosniff"})


@router.get("/{drawing_id}/view", dependencies=[VIEWER])
async def view(drawing_id: str, request: Request) -> dict[str, Any]:
    _check(request, drawing_id)
    return _svc(request).view(drawing_id, _scope(request).drawing_ids(request.state.user))


@router.put("/{drawing_id}/symbols/{element}", dependencies=[ENGINEER])
async def update_symbol(drawing_id: str, element: str, body: SymbolUpdate, request: Request) -> dict[str, Any]:
    """Symbolets forklaring (under Bindinger)."""
    _check(request, drawing_id)
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise ServiceError(400, "Angiv description")
    _svc(request).set_symbol_description(drawing_id, element, data["description"] or "")
    audit(request, "drawing.symbol", drawing_id, {"element": element, **data})
    return {"element": element}


@router.get("/{drawing_id}/bindings", dependencies=[VIEWER])
async def list_bindings(drawing_id: str, request: Request) -> list[dict[str, Any]]:
    _check(request, drawing_id)
    return _svc(request).bindings(drawing_id)


@router.put("/{drawing_id}/bindings/{element}", dependencies=[ENGINEER])
async def set_bindings(drawing_id: str, element: str, body: ElementBindings, request: Request) -> list[dict[str, Any]]:
    _check(request, drawing_id)
    result = _svc(request).set_element_bindings(drawing_id, element, body.bindings)
    audit(request, "binding.set", f"{drawing_id}#{element}", {"bindings": result})
    return result
