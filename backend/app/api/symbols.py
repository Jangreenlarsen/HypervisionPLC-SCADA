"""REST for symbol-konfigurationer (lag 2). Teknik: docs/SYMBOLSTANDARD_IMPLEMENTERING.md afsnit 6."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from fastapi import Depends

from ..services.auth import CurrentUser
from ..services.errors import ServiceError
from ..services.symbol_operate import SymbolOperateService
from ..services.symbols import SymbolService, validate_config, write_plan
from .auth import ENGINEER, VIEWER, audit, client_ip, require

OPERATOR = require("operator")

router = APIRouter(prefix="/api/drawings")
report_router = APIRouter(prefix="/api")      # /api/symbol-migration (v5.1.0)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConfigBody(_Model):
    config: dict[str, Any]
    pin: str | None = Field(default=None, max_length=8)   # skriv-kun; gemmes kun som hash


class OperateBody(_Model):
    position: int = Field(ge=0, le=7)
    pin: str | None = Field(default=None, max_length=8)
    # Positionen klienten regnede med som den nuværende (viste, eller ved hurtige tryk den sidst bestilte). Afviger
    # serverens position, afvises med 409. Udeladt (ældre klienter, ukendt position): ingen kontrol, men det logges.
    expected: int | None = Field(default=None, ge=0, le=7)


class EntryBody(_Model):
    value: bool | int | float


class ModeBody(_Model):
    mode: Literal["auto", "manual"]
    pin: str | None = Field(default=None, max_length=8)   # kræves, når den viste position er låst med "kode for at forlade"
    # Driftsarten klienten så; afviger den aflæste, afvises med 409 (som `expected` ved positionsskift). Udeladt = ingen kontrol.
    expected: Literal["auto", "manual"] | None = None


class CopyBody(_Model):
    targets: list[str] = Field(min_length=1, max_length=500)
    overwrite: bool = False


class PreviewBody(_Model):
    config: dict[str, Any]


def _svc(request: Request) -> SymbolService:
    return request.app.state.symbol_service


def _ops(request: Request) -> SymbolOperateService:
    return request.app.state.symbol_operate_service


def _check(request: Request, drawing_id: str) -> None:
    if not request.app.state.scope_service.can_see_drawing(request.state.user, drawing_id):
        raise ServiceError(404, f"Tegningen '{drawing_id}' findes ikke")


@router.get("/{drawing_id}/used-ids", dependencies=[ENGINEER])
async def used_ids(drawing_id: str, request: Request) -> list[str]:
    """Id'er med symbolopsætning eller binding (også forsvundne) — Tegn bruger dem ikke til nye elementer."""
    return _svc(request).used_ids(drawing_id)


@router.get("/{drawing_id}/symbols", dependencies=[ENGINEER])
async def list_symbols(drawing_id: str, request: Request) -> list[dict[str, Any]]:
    """Symbolerne i tegningen (bibliotekstype eller navn) og om de har en opsætning."""
    return _svc(request).list_symbols(drawing_id)


@router.get("/{drawing_id}/symbols-orphaned", dependencies=[ENGINEER])
async def orphaned(drawing_id: str, request: Request) -> list[dict[str, Any]]:
    """Symbolopsætninger på elementer, der ikke findes i den aktive version (v0.88.0)."""
    return _svc(request).orphaned(drawing_id)


class MoveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(min_length=1, max_length=120)


@router.post("/{drawing_id}/symbols/{element}/move", dependencies=[ENGINEER])
async def move_config(drawing_id: str, element: str, body: MoveBody, request: Request) -> dict[str, Any]:
    result = _svc(request).move(request.state.user, drawing_id, element, body.target)
    audit(request, "symbol.move", f"{drawing_id}#{element}", {"target": body.target, "dropped": result["dropped"]})
    return result


@router.post("/{drawing_id}/symbols/{element}/copy", dependencies=[ENGINEER])
async def copy_config(drawing_id: str, element: str, body: CopyBody, request: Request) -> dict[str, Any]:
    """Kopiér symbolets gemte opsætning (tag og animationer) til andre symboler — hver kopi valideres for sig."""
    result = _svc(request).copy_to(request.state.user, drawing_id, element, body.targets, body.overwrite)
    audit(request, "symbol.copy", f"{drawing_id}#{element}",
          {"ok": result["ok"], "skipped": result["skipped"], "error": result["error"],
           "targets": [r["element"] for r in result["results"] if r["status"] == "ok"][:100]})
    return result


@router.get("/{drawing_id}/symbols/{element}/config", dependencies=[VIEWER])
async def get_config(drawing_id: str, element: str, request: Request) -> dict[str, Any]:
    _check(request, drawing_id)
    return _svc(request).get(drawing_id, element)


@router.put("/{drawing_id}/symbols/{element}/config", dependencies=[ENGINEER])
async def put_config(drawing_id: str, element: str, body: ConfigBody, request: Request) -> dict[str, Any]:
    result = _svc(request).put(request.state.user, drawing_id, element, body.config, body.pin)
    # Audit: konfigurationen (aldrig koden — kun at den er sat)
    audit(request, "symbol.config", f"{drawing_id}#{element}",
          {"op": result["config"]["op"], "pin_set": body.pin is not None})
    if body.pin is not None:
        _ops(request).reset_pin_fails(drawing_id, element)
        audit(request, "symbol.pin_set", f"{drawing_id}#{element}", {})
    return result


class PinBody(_Model):
    pin: str = Field(max_length=8)


@router.put("/{drawing_id}/symbols/{element}/pin", dependencies=[ENGINEER])
async def set_pin(drawing_id: str, element: str, body: PinBody, request: Request) -> dict[str, Any]:
    """Sæt/skift koden (skriv-kun). Svaret siger kun at en kode er sat — aldrig koden (CLAUDE.md regel 6)."""
    result = _svc(request).set_pin(request.state.user, drawing_id, element, body.pin)
    _ops(request).reset_pin_fails(drawing_id, element)
    audit(request, "symbol.pin_set", f"{drawing_id}#{element}", {})
    return result


@router.delete("/{drawing_id}/symbols/{element}/pin", dependencies=[ENGINEER])
async def clear_pin(drawing_id: str, element: str, request: Request) -> dict[str, Any]:
    result = _svc(request).clear_pin(request.state.user, drawing_id, element)
    _ops(request).reset_pin_fails(drawing_id, element)
    audit(request, "symbol.pin_cleared", f"{drawing_id}#{element}", {})
    return result


class DeleteManyBody(_Model):
    elements: list[str] = Field(min_length=1, max_length=500)


@router.post("/{drawing_id}/symbols/delete-configs", dependencies=[ENGINEER])
async def delete_configs(drawing_id: str, body: DeleteManyBody, request: Request) -> dict[str, Any]:
    """Fjern opsætningen på flere symboler samtidigt (alt eller intet)."""
    _check(request, drawing_id)
    result = _svc(request).delete_many(drawing_id, body.elements)
    audit(request, "symbol.configs_deleted", drawing_id, {"removed": result["removed"][:100], "skipped": len(result["skipped"])})
    return result


@router.delete("/{drawing_id}/symbols/{element}/config", status_code=204, dependencies=[ENGINEER])
async def delete_config(drawing_id: str, element: str, request: Request) -> None:
    _svc(request).delete(drawing_id, element)
    audit(request, "symbol.config_deleted", f"{drawing_id}#{element}", {})


# ------------------------------------------------------------------ betjening (operatør)

@router.get("/{drawing_id}/symbols/{element}/plan/{position}", dependencies=[VIEWER])
async def plan(drawing_id: str, element: str, position: int, request: Request) -> dict[str, Any]:
    """De skrivninger et skift til `position` vil give lige nu (til dialogen) — skriver intet."""
    _check(request, drawing_id)
    return {"position": position, "writes": _ops(request).plan(drawing_id, element, position)}


@router.post("/{drawing_id}/symbols/{element}/operate")
async def operate(drawing_id: str, element: str, body: OperateBody, request: Request,
                  user: CurrentUser = Depends(OPERATOR)) -> dict[str, Any]:
    _check(request, drawing_id)
    return await _ops(request).operate_position(user, client_ip(request), drawing_id, element, body.position, body.pin,
                                                expected=body.expected)


@router.post("/{drawing_id}/symbols/{element}/pulse")
async def pulse(drawing_id: str, element: str, request: Request, user: CurrentUser = Depends(OPERATOR)) -> dict[str, Any]:
    _check(request, drawing_id)
    return await _ops(request).pulse(user, client_ip(request), drawing_id, element)


@router.post("/{drawing_id}/symbols/{element}/entry")
async def entry(drawing_id: str, element: str, body: EntryBody, request: Request,
                user: CurrentUser = Depends(OPERATOR)) -> dict[str, Any]:
    _check(request, drawing_id)
    return await _ops(request).entry(user, client_ip(request), drawing_id, element, body.value)


@router.post("/{drawing_id}/symbols/{element}/mode")
async def mode(drawing_id: str, element: str, body: ModeBody, request: Request,
               user: CurrentUser = Depends(OPERATOR)) -> dict[str, Any]:
    """NY-7: skift driftsart (auto/manual) — operatør; ikke blokeret af driftsarten selv, men koden kræves ved låst vist position."""
    _check(request, drawing_id)
    return await _ops(request).operate_mode(user, client_ip(request), drawing_id, element, body.mode, body.pin,
                                            expected=body.expected)


@router.post("/{drawing_id}/symbols/{element}/accept")
async def accept(drawing_id: str, element: str, request: Request, user: CurrentUser = Depends(OPERATOR)) -> dict[str, Any]:
    _check(request, drawing_id)
    return _ops(request).accept(user, client_ip(request), drawing_id, element)


# ------------------------------------------------------------------ guiden (tekniker)

@router.post("/{drawing_id}/symbols/{element}/preview", dependencies=[ENGINEER])
async def preview(drawing_id: str, element: str, body: PreviewBody, request: Request) -> dict[str, Any]:
    """Valider en konfiguration uden at gemme den, og vis skriveplanen pr. position (guidens trin 6)."""
    svc = _svc(request)
    svc.drawings._require(drawing_id)
    info = svc.info(drawing_id, element)
    if info is None:
        raise ServiceError(404, f"Elementet '{element}' findes ikke i den aktive version af tegningen")
    # Koden tastes i guiden og sendes først ved gem — så kræv den ikke her (PUT afviser stadig lås uden kode)
    others = {k: v for k, v in svc.configs(drawing_id).items() if k != element}
    cfg, res = validate_config(body.config, info, svc._tags(), has_pin=True, element_id=element, others=others)
    plans = ([{"position": k, "label": p["label"], "writes": write_plan(cfg, k)} for k, p in enumerate(cfg["positions"])]
             if cfg["op"] == "positions" and not cfg.get("passive") and not res.count else [])
    return {"config": cfg, "steps": res.steps, "warnings": res.warnings, "errors": res.count, "plans": plans}


@report_router.get("/symbol-migration", dependencies=[ENGINEER])
async def migration_report(request: Request) -> dict[str, Any] | None:
    """Rapporten fra opgraderingen v5.1.0 (den gamle symbolmodel fjernet): konverterede symboler og dem, der skal sættes op
    i guiden. None = ingen rapport (eller ryddet)."""
    return request.app.state.symbol_service.migration_report()


@report_router.delete("/symbol-migration", status_code=204, dependencies=[ENGINEER])
async def clear_migration_report(request: Request) -> None:
    request.app.state.symbol_service.clear_migration_report()
    audit(request, "symbol.migration_report_cleared", "", {})
