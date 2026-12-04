"""System › Konfiguration (lag 2) — kun admin. Læsning (placering, størrelser, skrivemåling, netværksstatus) og trend-indstillinger."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from .. import clientip
from ..config import env_trusted_proxies
from ..services import netconfig, sysconfig
from ..services.errors import ServiceError
from ..services.auth import CurrentUser
from .auth import ADMIN, audit, require

router = APIRouter(prefix="/api/system/config")


class TrendSettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retention_days: float
    flush_s: float
    energy_days: float
    rollup_10m_days: float | None = None    # NY-5: mangler de, beholdes de nuværende værdier
    rollup_hour_days: float | None = None
    confirm_rollup_delete: bool = False     # NY-5: kortere opbevaring af nedsamplet historik sletter data — kræver bekræftelse


class StorageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trend_dir: str


_move_lock = asyncio.Lock()


def _trend_storage(request: Request) -> dict[str, Any]:
    db = request.app.state.trend_query
    return {"path": str(db.path), "configured": sysconfig.load_trend_dir(request.app.state.settings.data_dir),
            "warning": request.app.state.trend_storage_warning, "roots": [r.as_posix() for r in sysconfig.TREND_DIR_ROOTS]}


def _trend_view(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    trend_stats = request.app.state.trend_query.stats()
    return {
        "retention_days": settings.trend_days, "flush_s": settings.trend_flush_s, "energy_days": settings.energy_days,
        "rollup_10m_days": settings.trend_rollup_10m_days, "rollup_hour_days": settings.trend_rollup_hour_days,
        "rollup": dict(request.app.state.trend_recorder.rollup_status),
        "overridden": bool(sysconfig.load_overrides(settings.data_dir)),
        "limits": {k: {"min": lo, "max": hi} for k, (lo, hi, _l) in sysconfig.TREND_LIMITS.items()},
        "tags": len(trend_stats), "samples": sum(s["samples"] for s in trend_stats.values()),
        "write": request.app.state.trend_recorder.write_stats(), "storage": _trend_storage(request),
    }


@router.get("", dependencies=[ADMIN])
async def get_config(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    storage, network = await asyncio.gather(asyncio.to_thread(sysconfig.storage_info, settings.data_dir),
                                            asyncio.to_thread(sysconfig.network_status))
    return {
        "storage": storage,
        "trends": _trend_view(request),
        "network": network,
        "network_config": _net(request).status(),
    }


@router.get("/trends/impact", dependencies=[ADMIN])
async def trends_impact(request: Request, rollup_10m_days: float, rollup_hour_days: float) -> dict[str, Any]:
    """Hvad en ny opbevaring af nedsamplet historik ville slette (rækker, overslag over bytes) — til bekræftelsen i UI."""
    values = sysconfig.validate_trend_settings({"retention_days": request.app.state.settings.trend_days, "flush_s": 5,
                                                "energy_days": request.app.state.settings.energy_days,
                                                "rollup_10m_days": rollup_10m_days, "rollup_hour_days": rollup_hour_days})
    return await asyncio.to_thread(request.app.state.trend_recorder.rollup_impact, values["rollup_10m_days"], values["rollup_hour_days"])


@router.put("/trends", dependencies=[ADMIN])
async def put_trends(body: TrendSettingsBody, request: Request) -> dict[str, Any]:
    """Opbevaring, skriveinterval og energi-opbevaring. Gemmes og gælder straks (ingen genstart)."""
    settings = request.app.state.settings
    recorder = request.app.state.trend_recorder
    old = {"retention_days": settings.trend_days, "flush_s": settings.trend_flush_s, "energy_days": settings.energy_days,
           "rollup_10m_days": settings.trend_rollup_10m_days, "rollup_hour_days": settings.trend_rollup_hour_days}
    given = {k: v for k, v in body.model_dump().items() if v is not None and k != "confirm_rollup_delete"}
    values = sysconfig.validate_trend_settings({**{k: old[k] for k in ("rollup_10m_days", "rollup_hour_days")}, **given})
    impact: dict[str, Any] = {"rows_10m": 0, "rows_1h": 0, "bytes": 0}
    if values["rollup_10m_days"] < old["rollup_10m_days"] or values["rollup_hour_days"] < old["rollup_hour_days"]:
        impact = await asyncio.to_thread(recorder.rollup_impact, values["rollup_10m_days"], values["rollup_hour_days"])
        if (impact["rows_10m"] or impact["rows_1h"]) and not body.confirm_rollup_delete:
            raise ServiceError(409, f"Kortere opbevaring sletter ca. {impact['rows_10m']:,} 10-minuts- og {impact['rows_1h']:,} timerækker "
                                    f"(ca. {impact['bytes'] / 1e6:.0f} MB nedsamplet historik) ved næste oprydning — bekræft for at fortsætte")
    await asyncio.to_thread(sysconfig.save_trend_settings, settings.data_dir, values)
    settings.trend_days, settings.trend_flush_s, settings.energy_days = (
        values["retention_days"], values["flush_s"], values["energy_days"])
    settings.trend_rollup_10m_days, settings.trend_rollup_hour_days = values["rollup_10m_days"], values["rollup_hour_days"]
    recorder.retention_days, recorder.flush_s, recorder.energy_days = (
        values["retention_days"], values["flush_s"], values["energy_days"])
    recorder.rollup_10m_days, recorder.rollup_hour_days = values["rollup_10m_days"], values["rollup_hour_days"]
    audit(request, "system.config.trends", "", {"old": old, "new": values, "rollup_delete_estimate": impact})
    return _trend_view(request)


# ---------------------------------------------------------------- netværk
class NetworkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interface: str
    mode: str
    ip: str = ""
    prefix: int = 0
    gateway: str = ""
    dns: list[str] = []
    hostname: str = ""
    fallback_after: int = 5   # kun for dhcp_fallback (kontroller à 30 s uden DHCP-svar); frontend sender altid feltet (v1.8.2)


def _net(request: Request) -> netconfig.NetworkService:
    return request.app.state.network_service


@router.get("/network", dependencies=[ADMIN])
async def get_network(request: Request) -> dict[str, Any]:
    return _net(request).status()


@router.put("/network")
async def put_network(body: NetworkBody, request: Request, user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    """Valider og anmod om en netværksændring. Hjælperen anvender den og venter på bekræftelse (ellers gendannes den gamle)."""
    status = await asyncio.to_thread(sysconfig.network_status)
    names = [n["name"] for n in status["interfaces"]] if status["available"] else None
    cfg = netconfig.validate_network(body.model_dump(), names)
    result = _net(request).request_apply(cfg, user.username)
    audit(request, "system.config.network", cfg["interface"], {"new": cfg})
    return result


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    override: bool = False   # "bekræft alligevel": kontrollen før bekræftelse fandt problemer (DRI-10)


@router.post("/network/confirm", dependencies=[ADMIN])
async def confirm_network(request: Request, body: ConfirmBody | None = None) -> dict[str, Any]:
    net = _net(request)
    override = bool(body and body.override)
    problems = ((net.status().get("checks") or {}).get("problems")) or []
    result = net.confirm(override)
    audit(request, "system.config.network.confirm", "", {"override": True, "problems": problems} if override and problems else {})
    return result


@router.post("/network/revert", dependencies=[ADMIN])
async def revert_network(request: Request) -> dict[str, Any]:
    result = _net(request).revert()
    audit(request, "system.config.network.revert", "", {})
    return result


@router.put("/storage", dependencies=[ADMIN])
async def put_storage(body: StorageBody, request: Request) -> dict[str, Any]:
    """Flyt trend-databasen til en anden disk (eller tilbage til datamappen). Kører online; den gamle fil bevares som `.moved`."""
    settings = request.app.state.settings
    db = request.app.state.trend_query
    if _move_lock.locked():
        raise ServiceError(409, "En flytning er allerede i gang")
    async with _move_lock:
        target = sysconfig.validate_trend_dir(body.trend_dir, settings.data_dir, db.path)
        old = str(db.path)
        try:
            moved = await asyncio.to_thread(db.relocate, target)
        except (OSError, FileExistsError) as exc:
            raise ServiceError(500, f"Flytningen mislykkedes — databasen er uændret: {exc}") from exc
        stored = "" if target.parent.resolve() == settings.data_dir.resolve() else str(target.parent)
        await asyncio.to_thread(sysconfig.save_section, settings.data_dir, "storage", {"trend_dir": stored})
        request.app.state.trend_storage_warning = ""
        audit(request, "system.config.storage", "trends.db", {"from": old, "to": str(target), "kept_as": str(moved)})
        return _trend_view(request)


# ---------------------------------------------------------------- betroede proxyer (klientens IP, SIK-3)
class ProxyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trusted: str = ""     # tom = tilbage til standarden (SCADA_TRUSTED_PROXIES eller 127.0.0.1, ::1)


def _proxy_view(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    nets = clientip.trusted_networks(settings.trusted_proxies)
    seen = clientip.explain(request.client.host if request.client else "", request.headers.get("x-real-ip"),
                            ", ".join(request.headers.getlist("x-forwarded-for")), nets)
    return {"trusted": settings.trusted_proxies, "effective": [str(n) for n in nets], "default": env_trusted_proxies(),
            "overridden": bool(sysconfig.load_trusted_proxies(settings.data_dir)), "seen": seen}


@router.get("/proxy", dependencies=[ADMIN])
async def get_proxy(request: Request) -> dict[str, Any]:
    """Hvilke proxyer serveren stoler på til at oplyse klientens adresse — og hvad serveren ser for DENNE forespørgsel."""
    return _proxy_view(request)


@router.put("/proxy", dependencies=[ADMIN])
async def put_proxy(body: ProxyBody, request: Request) -> dict[str, Any]:
    """Gem listen over betroede proxyer (IP/CIDR). Gælder straks, kræver ikke root. Loopback er altid betroet."""
    settings = request.app.state.settings
    value = sysconfig.validate_trusted_proxies(body.trusted)
    old = settings.trusted_proxies
    await asyncio.to_thread(sysconfig.save_section, settings.data_dir, "proxy", {"trusted": value})
    settings.trusted_proxies = value or env_trusted_proxies()
    audit(request, "system.config.proxy", "", {"old": old, "new": settings.trusted_proxies})
    return _proxy_view(request)
