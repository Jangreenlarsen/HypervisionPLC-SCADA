"""System › Konfiguration › Tid (lag 2): tidsserver (chrony), tidszone, PLC'ernes ur. Se services/timesync.py.

Alt der ændrer noget — tidsserver, alarmgrænse og skrivning af en PLC's NTP-opsætning ("Brug SCADA som tidsserver", "Sæt tilbage") — kræver
admin. PLC-skrivningerne auditeres med gammel → ny værdi."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..services import timesync
from ..services.auth import CurrentUser
from ..services.errors import ServiceError
from .auth import ADMIN, audit, client_ip, require

router = APIRouter(prefix="/api/system/time")


def _svc(request: Request) -> timesync.TimeService:
    return request.app.state.time_service    # type: ignore[no-any-return]


class TimeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    servers: list[str] = []
    serve: bool
    allow: list[str] = []
    emergency: bool = False
    emergency_ack: bool = False   # kvittering for nødkilden på en maskine uden hardware-ur (RTC)
    only_servers: bool = False    # kun de angivne servere: Debians pool/sourcedir i chrony.conf kommenteres ud
    timezone: str


class AlarmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    drift_s: float


class ScadaAddressBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str = Field(default="", max_length=253)


class UseScadaBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    persist: bool = True       # gem også varigt på PLC'en (PLC'ens "save": gemmer hele dens konfiguration)


class PlcNtpBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    server: str
    timezone: str
    sync_interval_min: int
    persist: bool = True


async def _full(request: Request, refresh: bool = False) -> dict[str, Any]:
    svc = _svc(request)
    if refresh:
        await svc.refresh()
    return {**svc.status(), "plcs": await svc.plc_rows(), "plc_poll_s": svc.poll_s}


@router.get("", dependencies=[ADMIN])
async def get_time(request: Request, refresh: bool = False) -> dict[str, Any]:
    """Opsætning, tidsserverens status, urets tilstand/tidszoner og PLC'ernes ur. `refresh`: mål PLC'erne nu (højst hvert 10. s)."""
    return await _full(request, refresh)


@router.get("/timezones", dependencies=[ADMIN])
async def get_timezones() -> dict[str, Any]:
    return {"timezones": timesync.available_timezones()}


@router.put("", dependencies=[ADMIN])
async def put_time(body: TimeBody, request: Request, user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    """Valider og bestil en ændring af tidsserver/tidszone; root-hjælperen anvender den og melder resultatet."""
    svc = _svc(request)
    values = body.model_dump()
    ack = bool(values.pop("emergency_ack"))
    cfg = timesync.validate_time_config(values)
    if cfg["emergency"] and not ack and timesync.rtc_ack_needed():
        why = ("maskinen har intet hardware-ur (RTC)" if not timesync.has_rtc() else
               "en Raspberry Pi har kun et batteri-ur med ekstra batteri (en Pi 5 har rtc0 også uden batteri), og SCADA kan ikke se, om der sidder et")
        raise ServiceError(400, f"Nødkilde: {why}, så den kan starte efter en strømafbrydelse med et forkert ur — og alle PLC'er følger det. "
                                "Sæt flueben i kvitteringen, hvis det er forstået")
    old = {k: v for k, v in svc.config().items() if k not in ("request_id", "requested_at")}
    svc.request_apply(cfg, user.username)
    audit(request, "system.config.time", cfg["timezone"], {"old": old, "new": cfg})
    return await _full(request)


@router.put("/alarm", dependencies=[ADMIN])
async def put_alarm(body: AlarmBody, request: Request) -> dict[str, Any]:
    """Alarmer om PLC'ernes ur: til/fra og grænsen for afvigelse (sekunder). Gælder straks."""
    svc = _svc(request)
    old = svc.alarm_config()
    new = svc.save_alarm_config(body.model_dump())
    audit(request, "system.config.time.alarm", "", {"old": old, "new": new})
    return await _full(request)


@router.put("/scada-address")
async def put_scada_address(body: ScadaAddressBody, request: Request,
                            user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    """SCADA's adresse set fra PLC'erne (valgfri; tom = udled den). Bruges af 'Brug SCADA som tidsserver' i stedet for den udledte —
    nødvendig bag NAT. Skriver intet til PLC'erne; ændringen auditeres med gammel → ny."""
    old, new = _svc(request).save_scada_address(body.address, user.username)
    if old != new:      # uændret værdi (direkte API-kald) giver ingen audit-række
        audit(request, "system.config.time.scada_address", new, {"old": old, "new": new})
    return await _full(request)


@router.post("/plc/{key}/use-scada")
async def use_scada(key: str, body: UseScadaBody, request: Request,
                    user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    """Sæt PLC'en til at bruge SCADA som tidsserver (server = SCADA's adresse på PLC'ens net, tidszone = SCADA's)."""
    return await _svc(request).use_scada(key, user.username, client_ip(request), body.persist)


@router.post("/plcs/use-scada")
async def use_scada_all(body: UseScadaBody, request: Request, user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    """Det samme for alle kørende PLC'er, én ad gangen; svaret har ét resultat pr. PLC."""
    return await _svc(request).use_scada_all(user.username, client_ip(request), body.persist)


@router.put("/plc/{key}")
async def put_plc_ntp(key: str, body: PlcNtpBody, request: Request,
                      user: CurrentUser = Depends(require("admin"))) -> dict[str, Any]:
    """Skriv en bestemt NTP-opsætning til en PLC (fx for at sætte den gamle tilbage efter 'Brug SCADA som tidsserver')."""
    values = body.model_dump()
    persist = bool(values.pop("persist"))
    return await _svc(request).set_plc_ntp(key, values, persist, user.username, client_ip(request), via="restore")
