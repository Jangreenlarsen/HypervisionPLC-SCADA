"""Audit-log: hvem gjorde hvad, hvornår — skrivninger til PLC og konfigurationsændringer.

Adgangskoder og andre hemmeligheder må ALDRIG lægges i `detail` (CLAUDE.md regel 6).
"""

from __future__ import annotations

import logging
import time
from typing import Any

from ..storage.db import Database

log = logging.getLogger("scada.audit")
KEEP_ROWS = 50_000
ATTEMPT = "attempt"        # skrivning sendt, udfaldet endnu ukendt
UNCERTAIN = "uncertain"    # PLC'en svarede ikke (eller requesten blev afbrudt): skrivningen kan være udført
REJECTED = "rejected"      # afvist før noget blev sendt til PLC'en, fordi fjernbetjening er spærret (NY-12, lokal/fjern)
_SECRET_KEYS = {"password", "old_password", "new_password", "token", "password_hash"}


def _scrub(detail: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in detail.items():
        if k in _SECRET_KEYS:
            out[k] = "***" if v else v
        elif isinstance(v, dict):
            out[k] = _scrub(v)
        else:
            out[k] = v
    return out


class AuditService:
    def __init__(self, db: Database):
        self.db = db

    def record(self, username: str, ip: str, action: str, target: str = "", detail: dict[str, Any] | None = None,
               result: str = "ok", message: str = "") -> int | None:
        entry = {"ts": time.time(), "username": username, "ip": ip, "action": action, "target": target,
                 "detail": _scrub(detail or {}), "result": result, "message": message}
        audit_id = None
        try:
            audit_id = self.db.insert_audit(entry, KEEP_ROWS)
        except Exception:  # audit må aldrig vælte selve handlingen — men det skal fremgå af loggen
            log.exception("Kunne ikke skrive audit-post: %s %s", action, target)
        log.info("AUDIT %s %s %s %s %s", username, action, target, result, message)
        return audit_id

    # Et forsøg (BET-6, fund P-14): posten skrives FØR PLC-kaldet og får udfaldet bagefter. Afbrydes requesten, eller
    # stopper serveren midt i skrivningen, står der altså et spor — som usikkert, ikke som ingenting.
    def begin(self, username: str, ip: str, action: str, target: str, detail: dict[str, Any]) -> int | None:
        return self.record(username, ip, action, target, detail, ATTEMPT, "Sendt til PLC'en — udfaldet afventes")

    def finish(self, audit_id: int | None, username: str, ip: str, action: str, target: str, detail: dict[str, Any],
               result: str, message: str = "") -> None:
        """Udfaldet af `begin`. Kunne forsøget ikke skrives (`audit_id` None), eller er posten væk, skrives en ny post."""
        if audit_id is not None:
            try:
                if self.db.update_audit(audit_id, _scrub(detail), result, message):
                    log.info("AUDIT %s %s %s %s %s", username, action, target, result, message)
                    return
            except Exception:
                log.exception("Kunne ikke opdatere audit-post %s: %s %s", audit_id, action, target)
        self.record(username, ip, action, target, detail, result, message)

    def close_interrupted(self) -> int:
        """Ved opstart: forsøg, serveren aldrig nåede at afslutte, markeres usikre (skrivningen kan være udført)."""
        try:
            n = self.db.close_audit_attempts("Afbrudt: serveren stoppede, før udfaldet var kendt — skrivningen kan være "
                                             "udført; kontrollér værdien")
        except Exception:
            log.exception("Kunne ikke afslutte afbrudte audit-forsøg")
            return 0
        if n:
            log.warning("AUDIT %d skriveforsøg uden udfald fra før genstarten er markeret usikre", n)
        return n

    def list(self, limit: int = 200, action: str | None = None) -> list[dict[str, Any]]:
        return self.db.list_audit(max(1, min(limit, 2000)), action)
