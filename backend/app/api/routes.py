"""REST-endpoints (lag 2). Ingen forretningslogik — alt delegeres til service-laget."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..aio import wait_for
from ..config import read_version
from .auth import ADMIN, ENGINEER, VIEWER, audit
from ..services.errors import ServiceError
from ..services.plcs import PlcService
from ..services.tags import TagService

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

DEEP_DB_TIMEOUT_S = 2.0
DEEP_LAG_MAX_S = 5.0       # 'hænger', ikke 'langsom' (Status har gul/rød for langsom)
DEEP_LAG_WINDOW_S = 15.0
DEEP_CACHE_S = 2.0


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlcCreate(_Model):
    key: str
    name: str | None = None
    base_url: str
    username: str
    password: str | None = Field(default=None, description="Skriv-kun; returneres aldrig")
    enabled: bool = True
    sse_enabled: bool = True
    verify_tls: bool = True


class PlcUpdate(_Model):
    name: str | None = None
    base_url: str | None = None
    username: str | None = None
    password: str | None = None
    enabled: bool | None = None
    sse_enabled: bool | None = None
    verify_tls: bool | None = None


class TagCreate(_Model):
    trend: bool | None = None
    trend_interval_s: float | None = None
    energy: str | None = None
    energy_factor: float | None = None
    priority: str | None = None
    alarm_hh: float | None = None
    alarm_h: float | None = None
    alarm_l: float | None = None
    alarm_ll: float | None = None
    alarm_deadband: float | None = None
    alarm_delay_s: float | None = None
    alarm_on: str | None = None
    alarm_priority: str | None = None
    alarm_consequence: str | None = None
    alarm_action: str | None = None
    alarm_response_min: Any = None   # valideres i TagService (heltal 0..1440)
    name: str
    source: str
    description: str | None = None
    unit: str | None = None
    scale: float | None = None
    offset: float | None = None
    decimals: int | None = None
    writable: bool | None = None
    min: float | None = None
    max: float | None = None
    confirm_write: bool | None = None


class TagUpdate(_Model):
    trend: bool | None = None
    trend_interval_s: float | None = None
    energy: str | None = None
    energy_factor: float | None = None
    priority: str | None = None
    alarm_hh: float | None = None
    alarm_h: float | None = None
    alarm_l: float | None = None
    alarm_ll: float | None = None
    alarm_deadband: float | None = None
    alarm_delay_s: float | None = None
    alarm_on: str | None = None
    alarm_priority: str | None = None
    alarm_consequence: str | None = None
    alarm_action: str | None = None
    alarm_response_min: Any = None   # valideres i TagService (heltal 0..1440)
    source: str | None = None
    description: str | None = None
    unit: str | None = None
    scale: float | None = None
    offset: float | None = None
    decimals: int | None = None
    writable: bool | None = None
    min: float | None = None
    max: float | None = None
    confirm_write: bool | None = None


class TagImport(_Model):
    tags: list[dict[str, Any]]


def _plcs(request: Request) -> PlcService:
    return request.app.state.plc_service


def _tags(request: Request) -> TagService:
    return request.app.state.tag_service


async def _deep_probe(request: Request) -> list[str]:
    """Selve dybe tjek (DRI-5): fejlkoder. Kun SCADA selv — PLC-status tæller ikke. Detaljer logges af kalderen."""
    state = request.app.state
    failed: list[str] = []
    details: list[str] = []

    inflight: dict[str, asyncio.Future[Any]] | None = getattr(state, "deep_health_inflight", None)
    if inflight is None:
        inflight = state.deep_health_inflight = {}

    async def probe(code: str, fn: Any) -> None:
        # En tråd, der stadig hænger (fx på trend-låsen under en flytning), genbruges i stedet for at starte en ny: ellers kunne
        # gentagne kald fylde trådpuljen, så al anden to_thread i appen går i stå.
        fut = inflight.get(code)
        if fut is not None and not fut.done():
            failed.append(code)
            details.append(f"{code}: forrige tjek svarer stadig ikke")
            return
        fut = inflight[code] = asyncio.ensure_future(asyncio.to_thread(fn))
        try:
            await wait_for(asyncio.shield(fut), timeout=DEEP_DB_TIMEOUT_S)
        except Exception as exc:   # noqa: BLE001 — enhver fejl (også timeout) betyder "ikke sund"; kun koden går til klienten
            failed.append(code)
            details.append(f"{code}: {type(exc).__name__}: {exc}")

    db = getattr(state, "manager", None) and state.manager.db
    if db is not None:
        await probe("db", lambda: db._query("SELECT 1"))
    trend_db = getattr(state, "trend_db", None)
    if trend_db is not None:
        await probe("trends_db", trend_db.ping)
    hs = getattr(state, "health_service", None)
    lag = hs.lag_max(DEEP_LAG_WINDOW_S) if hs is not None else None
    if lag is not None and lag >= DEEP_LAG_MAX_S:
        failed.append("loop")
        details.append(f"loop: event-loop-lag {lag:.1f} s seneste {DEEP_LAG_WINDOW_S:.0f} s")
    for name, task in (getattr(state, "critical_tasks", None) or {}).items():
        if task is not None and task.done():
            failed.append(f"task:{name}")
            exc = None if task.cancelled() else task.exception()
            details.append(f"task:{name}: afsluttet ({'annulleret' if task.cancelled() else repr(exc)})")
    state.deep_health_details = details
    return failed


async def _deep_failures(request: Request) -> list[str]:
    """Dybt tjek med én probe ad gangen og 2 s cache: samtidige/hurtige kald deler resultatet (en overbelastet server må ikke også
    belastes af helbredstjek). Logger kun, når resultatet skifter."""
    state = request.app.state
    lock: asyncio.Lock | None = getattr(state, "deep_health_lock", None)
    if lock is None:
        lock = state.deep_health_lock = asyncio.Lock()
    async with lock:
        cached = getattr(state, "deep_health_cache", None)
        if cached is not None and time.monotonic() - cached[0] < DEEP_CACHE_S:
            return list(cached[1])
        failed = await _deep_probe(request)
        previous = cached[1] if cached is not None else []
        if failed != previous:
            if failed:
                log.warning("Dybt helbredstjek fejlede: %s", "; ".join(getattr(state, "deep_health_details", [])) or ",".join(failed))
            elif cached is not None:
                log.info("Dybt helbredstjek er i orden igen")
        state.deep_health_cache = (time.monotonic(), failed)
        return list(failed)


@router.get("/health", response_model=None)
async def health(request: Request, deep: bool = False) -> Any:
    """Uden `deep`: liveness som altid. `deep=1`: tjekker database, trend-database, event-loop og kritiske opgaver; 503 + koder ved fejl."""
    if deep:
        failed = await _deep_failures(request)
        if failed:
            return JSONResponse({"status": "degraded", **read_version(), "failed": failed}, status_code=503)
    return {"status": "ok", **read_version(), "source_url": request.app.state.settings.source_url}


@router.get("/plcs", dependencies=[ENGINEER])
async def list_plcs(request: Request) -> list[dict[str, Any]]:
    return _plcs(request).list()


@router.post("/plcs", status_code=201, dependencies=[ADMIN])
async def create_plc(body: PlcCreate, request: Request) -> dict[str, Any]:
    data = body.model_dump()
    result = await _plcs(request).create(data)
    audit(request, "plc.create", body.key, data)
    return result


@router.get("/plcs/{key}", dependencies=[ENGINEER])
async def get_plc(key: str, request: Request) -> dict[str, Any]:
    return _plcs(request).get(key)


@router.patch("/plcs/{key}", dependencies=[ADMIN])
async def update_plc(key: str, body: PlcUpdate, request: Request) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    result = await _plcs(request).update(key, data)
    audit(request, "plc.update", key, {**data, **({"password_cleared": True} if result.get("password_cleared") else {})})
    return result


class PlcRemoveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["move", "all"]
    target: str | None = Field(default=None, max_length=64)
    confirm: str = Field(default="", max_length=64)


@router.get("/plcs/{key}/usage", dependencies=[ADMIN])
async def plc_usage(key: str, request: Request) -> dict[str, Any]:
    """Hvad en fjernelse af PLC'en rammer: tags, tegninger, symboler, ugeprogrammer, visninger, API-nøgler og alarmer."""
    return request.app.state.plc_removal.usage(key)


@router.post("/plcs/{key}/remove", dependencies=[ADMIN])
async def remove_plc(key: str, body: PlcRemoveBody, request: Request) -> dict[str, Any]:
    """Fjern PLC'en: `move` flytter tagsene til `target`; `all` fjerner tags og alle henvisninger (backup først,
    `confirm` skal være PLC'ens nøgle)."""
    svc = request.app.state.plc_removal
    try:
        if body.mode == "move":
            if not body.target:
                raise ServiceError(400, "Vælg den PLC, tagsene skal flyttes til")
            result = await svc.move(request.state.user, key, body.target)
        else:
            if body.confirm != key:
                raise ServiceError(400, f"Skriv PLC'ens nøgle ('{key}') for at bekræfte, at alt fjernes")
            result = await svc.remove_all(request.state.user, key)
    except ServiceError as exc:   # også afviste/fejlede forsøg står i loggen
        audit(request, "plc.remove", key, {"mode": body.mode, "target": body.target, "error": exc.message, "status": exc.status})
        raise
    audit(request, "plc.remove", key, result)
    return result


@router.delete("/plcs/{key}", status_code=204, dependencies=[ADMIN])
async def delete_plc(key: str, request: Request) -> None:
    await _plcs(request).delete(key)
    audit(request, "plc.delete", key)


@router.get("/plcs/{key}/discover", dependencies=[ENGINEER])
async def discover_plc(key: str, request: Request) -> dict[str, Any]:
    return await _plcs(request).discover(key)


@router.get("/tags", dependencies=[VIEWER])
async def list_tags(request: Request, plc: str | None = None) -> list[dict[str, Any]]:
    visible = request.app.state.scope_service.visible_tags(request.state.user)
    return [t for t in _tags(request).list(plc=plc) if visible is None or t["name"] in visible]


@router.post("/tags", status_code=201, dependencies=[ENGINEER])
async def create_tag(body: TagCreate, request: Request) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    result = _tags(request).create(data)
    audit(request, "tag.create", body.name, data)
    return result


@router.post("/tags/import", dependencies=[ENGINEER])
async def import_tags(body: TagImport, request: Request) -> dict[str, Any]:
    result = _tags(request).import_many(body.tags)
    if result["created"]:
        audit(request, "tag.import", "", {"created": result["created"]})
    return result


@router.get("/tags/{name}", dependencies=[VIEWER])
async def get_tag(name: str, request: Request) -> dict[str, Any]:
    visible = request.app.state.scope_service.visible_tags(request.state.user)
    if visible is not None and name not in visible:
        raise ServiceError(404, f"Tag '{name}' findes ikke")
    return _tags(request).get(name)


@router.patch("/tags/{name}", dependencies=[ENGINEER])
async def update_tag(name: str, body: TagUpdate, request: Request) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True)
    result, changes = _tags(request).update_audited(name, data)
    audit(request, "tag.update", name, {"changes": changes})   # NY-3: gammel og ny værdi for alle ændrede felter
    return result


class TagNamesBody(BaseModel):
    names: list[str] = Field(min_length=1, max_length=1000)


@router.post("/tags/usage", dependencies=[ENGINEER])
async def tags_usage(body: TagNamesBody, request: Request) -> dict[str, Any]:
    """Hvad sletning af tagsene rammer: tegninger (bindinger, symbolopsætninger), ugeprogrammer, visninger, API-nøgler."""
    return request.app.state.plc_removal.tag_usage(body.names)


@router.post("/tags/remove", dependencies=[ENGINEER])
async def remove_tags(body: TagNamesBody, request: Request) -> dict[str, Any]:
    """Slet tags OG alle henvisninger til dem i én transaktion (backup først, hvis de bruges eller har historik)."""
    try:
        result = await request.app.state.plc_removal.remove_tags(request.state.user, body.names)
    except ServiceError as e:
        audit(request, "tag.remove", ", ".join(body.names[:20]), {"error": e.message, "names": body.names[:100]})
        raise
    audit(request, "tag.remove", ", ".join(body.names[:20]), {"names": body.names[:100], **result})
    return result


@router.delete("/tags/{name}", status_code=204, dependencies=[ENGINEER])
async def delete_tag(name: str, request: Request, force: bool = False) -> None:
    _tags(request).delete(name, force=force)
    request.app.state.alarm_service.forget({name})   # tagets alarmtilstand og udsættelse (som ved plc_removal); gamle hændelser bevares
    audit(request, "tag.delete", name, {"force": True} if force else None)


@router.get("/live", dependencies=[VIEWER])
async def live_values(request: Request, tags: str | None = Query(default=None, description="Kommasepareret liste")) -> dict[str, Any]:
    names = [t.strip() for t in tags.split(",") if t.strip()] if tags else [t["name"] for t in _tags(request).list()]
    visible = request.app.state.scope_service.visible_tags(request.state.user)
    if visible is not None:
        names = [n for n in names if n in visible]
    return {"values": request.app.state.cache.snapshot(names)}
