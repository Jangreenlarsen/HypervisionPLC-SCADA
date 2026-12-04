"""Alarmnotifikation (lag 2) — kun admin: konfiguration, prøvebesked og status. Hemmeligheder (webhook-adresse/-token, SMTP-adgangskode)
er skriv-kun: svaret siger kun *om* de er sat. Se services/notifier.py."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from ..services.escalation import EscalationService
from ..services.notifier import NotificationService
from .auth import ADMIN, audit

router = APIRouter(prefix="/api/system/notifications")


class WebhookBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    url: str | None = None
    token: str | None = None
    clear_url: bool = False
    clear_token: bool = False


class EmailBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    provider: str | None = None
    host: str | None = None
    port: int | None = None
    security: str | None = None
    username: str | None = None
    sender: str | None = None
    recipients: list[str] | None = None
    password: str | None = None
    clear_password: bool = False
    resend_key: str | None = None
    clear_resend_key: bool = False


class EscalationStepBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delay_min: int | None = None        # None = tagets svartid, ellers standardventetiden
    webhook: bool = False
    recipients: list[str] = []


class EscalationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    default_delay_min: int | None = None
    on_clear: bool | None = None
    repeat_min: int | None = None
    repeat_max: int | None = None
    max_per_hour: int | None = None
    steps: list[EscalationStepBody] | None = None


class NotificationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    min_priority: str | None = None
    on_clear: bool | None = None
    batch_s: float | None = None
    webhook: WebhookBody | None = None
    email: EmailBody | None = None
    escalation: EscalationBody | None = None


def _svc(request: Request) -> NotificationService:
    return request.app.state.notifier


def _public(request: Request) -> dict[str, Any]:
    """Siden: konfiguration + afsendelser + status (aldrig hemmeligheder) + eskaleringens tællere og seneste eskaleringer."""
    esc: EscalationService | None = getattr(request.app.state, "escalation", None)
    return {**_svc(request).public(), "escalation_status": esc.status() if esc is not None else None}


@router.get("", dependencies=[ADMIN])
async def get_notifications(request: Request) -> dict[str, Any]:
    return _public(request)


@router.put("", dependencies=[ADMIN])
async def put_notifications(body: NotificationBody, request: Request) -> dict[str, Any]:
    data = body.model_dump(exclude_unset=True, exclude_none=True)
    if body.escalation is not None and body.escalation.steps is not None:
        # (exclude_none ville fjerne `delay_min: None` — "tagets svartid" — men trinnet må gerne mangle feltet; kun rækkefølgen bevares)
        data["escalation"]["steps"] = [s.model_dump() for s in body.escalation.steps]
    result = _svc(request).update(data)
    # audit: hvad der er ændret, aldrig værdierne (adresser, token og adgangskode er hemmeligheder)
    audit(request, "system.notifications.config", "", {"changed": sorted(k for k in data if k not in ("webhook", "email")) +
                                                      [f"{ch}.{k}" for ch in ("webhook", "email") for k in (data.get(ch) or {})
                                                       if k not in ("url", "token", "password", "resend_key")] +
                                                      [f"escalation.{k}" for k in (data.get("escalation") or {})],
                                                      "secrets": result["secrets_changed"],
                                                      # eskaleringens trin: kun antal modtagere pr. trin (audit kan læses af tekniker — ingen adresser)
                                                      **({"escalation_steps": [{"delay_min": st["delay_min"], "webhook": st["webhook"],
                                                                                "recipients": len(st["recipients"])}
                                                                               for st in data["escalation"]["steps"]]}
                                                         if "steps" in (data.get("escalation") or {}) else {})})
    public = {**result["public"], "escalation_status": _public(request)["escalation_status"]}
    if result["secrets_cleared"]:      # UI'et skriver, hvilke hemmeligheder der blev slettet, fordi adressen er ændret (SIK-5)
        return {**public, "secrets_cleared": result["secrets_cleared"]}
    return public


@router.post("/test", dependencies=[ADMIN])
async def test_notifications(request: Request) -> dict[str, Any]:
    results = await _svc(request).send_test()
    audit(request, "system.notifications.test", "", {ch: r["ok"] for ch, r in results.items()})
    return {"results": results, **_public(request)}
