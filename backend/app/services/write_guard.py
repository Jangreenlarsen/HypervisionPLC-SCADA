"""Lokal/fjern-spærring (NY-12, kriterie C6): SCADA må ikke skrive til en PLC, der betjenes lokalt.

Én fælles vagt i service-laget — ikke i API'et alene. ALLE skrivestier til en PLC går gennem `WriteGuard.check(plc)`:
`OperateService._prepare` (skriv, skift, puls, symbolets positioner/driftsart/setpunkt/trykknap og ugeprogrammer, som alle
skriver gennem OperateService) og `TimeService.set_plc_ntp` (PLC'ens NTP-opsætning, også "gem varigt"). Intet sendes til PLC'en,
og forsøget afvises med 423 og en specifik tekst; kalderen auditerer det som `rejected`.

To kilder kan spærre — enhver af dem spærrer (ELLER):
- **manuel**: sat i SCADA af tekniker/admin med begrundelse, pr. PLC eller for alle PLC'er (`*`). Gemt i databasen (`remote_lock`),
  overlever genstart. Kan altid hæves af tekniker/admin — det er den, der ikke kan låse nogen ude.
- **lokal-signal**: valgfrit til/fra-tag pr. PLC (høj = lokal betjening). Styres af PLC'en og kan ikke hæves fra SCADA (det er
  meningen). FAIL-CLOSED: er tagget slettet, ligger det på en anden PLC, eller er værdien ukendt/gammel/dårlig, regnes PLC'en for
  lokal. Tagget holdes altid i polling (`drawing_activity.suspended_tags` springer det over).

Undtagelser: ingen for operatører og andre roller. Hvileværdien efter en puls, der allerede er startet (`_write_rest`, genopretning
efter genstart), går IKKE gennem vagten — det er en sikkerhedsskrivning, der afslutter noget, der allerede er sendt, og at lade en
udgang stå tændt ville være værre end at skrive. Ugeprogrammer springer et spærret mål over (ingen opsamling: det genoptages ved
næste skift).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from ..storage.db import Database
from .errors import ServiceError
from .live_cache import LiveCache
from .tagsource import parse_source

log = logging.getLogger(__name__)

LOCKED_STATUS = 423
ALL = "*"                      # scope for "alle PLC'er"
REASON_MAX = 200
LOCAL_TEXT = "PLC'en er i lokal betjening — fjernbetjening er spærret"


@dataclass(frozen=True)
class LockState:
    locked: bool
    sources: tuple[str, ...] = ()      # "all", "manual", "local" (enhver af dem spærrer)
    text: str = ""                     # til alle brugere: aldrig tag-navne eller andre PLC'ers nøgler (SIK-7)
    detail: str = ""                   # til tekniker/admin (siden): med tag-navnet
    final: bool = False                # endelig spærring: manuel, alle, eller lokal-signal høj og frisk. Ikke endelig: signalet kan ikke aflæses
                                       # eller er sat forkert — ugeprogrammer venter og prøver igen i stedet for at springe målet over

    def public(self) -> dict[str, Any]:
        return {"locked": self.locked, "sources": list(self.sources), "text": self.text}


def _truthy(value: Any) -> bool | None:
    """Lokal-signalets værdi: True/False, eller None når den ikke er en til/fra-værdi (fail-closed hos kalderen)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return None


class WriteGuard:
    def __init__(self, db: Database, cache: LiveCache, settings: Any = None):
        self.db = db
        self.cache = cache
        self.settings = settings
        self.rejected = 0                                  # afviste skrivninger siden start (metrics)
        self.rejected_by: dict[str, int] = {}              # … pr. PLC
        self.schedule_skipped = 0                          # ugeprogram-mål sprunget over siden start

    # ------------------------------------------------------------------ tilstand

    def _max_age(self) -> float:
        """Hvor gammel en lokal-signal-værdi må være (som driftsarten i symbolbetjeningen): en værdi, der ikke længere udgives,
        må ikke stå som "ikke lokal"."""
        st = self.settings
        if st is None:
            return 10.0
        return max(3 * float(st.poll_slow_s), 3 * float(st.poll_ext_s), 10.0)

    def _rows(self) -> dict[str, dict[str, Any]]:
        return {r["scope"]: r for r in self.db.list_remote_locks()}

    def _local(self, plc: str, tag_name: str) -> tuple[bool, bool, str, str]:
        """(spærret, endelig, tekst, detalje) fra lokal-signalet. Fail-closed. Teksten nævner aldrig tagget (SIK-7), detaljen gør."""
        tag = self.db.get_tag(tag_name)
        if tag is None:
            return (True, False,
                    "Lokal/fjern-signalet findes ikke — fjernbetjening er spærret, til signalet er rettet",
                    f"Lokal/fjern-signalet '{tag_name}' findes ikke")
        if tag["plc"] != plc:
            return (True, False,
                    "Lokal/fjern-signalet hører ikke til PLC'en — fjernbetjening er spærret, til signalet er rettet",
                    f"Lokal/fjern-signalet '{tag_name}' hører til en anden PLC ({tag['plc']})")
        lv = self.cache.get(tag_name)
        age = time.time() - lv.ts if lv.ts > 0 else None
        if lv.quality != "good" or lv.value is None or age is None or age > self._max_age():
            why = lv.quality if lv.quality != "good" else "ikke frisk"
            return (True, False,
                    f"Lokal/fjern-signalet kan ikke aflæses ({why}) — fjernbetjening er spærret, til signalet kendes igen",
                    f"Lokal/fjern-signalet '{tag_name}' kan ikke aflæses ({why})")
        local = _truthy(lv.value)
        if local is None:
            return (True, False,
                    "Lokal/fjern-signalet har en uventet værdi — fjernbetjening er spærret",
                    f"Lokal/fjern-signalet '{tag_name}' har en uventet værdi ({lv.value!r})")
        if local:
            return True, True, LOCAL_TEXT, f"{LOCAL_TEXT} (signal: {tag_name})"
        return False, False, "", ""

    @staticmethod
    def _manual_text(scope: str, row: dict[str, Any]) -> str:
        who = row.get("set_by") or "en bruger"
        why = (row.get("reason") or "").strip()
        head = ("Fjernbetjening er spærret for hele anlægget" if scope == ALL
                else "Fjernbetjening af PLC'en er spærret") + f" af {who}"
        return f"{head}: {why}" if why else head

    def _state(self, plc: str, rows: dict[str, dict[str, Any]]) -> LockState:
        sources: list[str] = []
        texts: list[str] = []
        details: list[str] = []
        final = False
        if (row := rows.get(ALL)) and row.get("manual"):
            sources.append("all")
            texts.append(self._manual_text(ALL, row))
            details.append(texts[-1])
            final = True
        row = rows.get(plc)
        if row and row.get("manual"):
            sources.append("manual")
            texts.append(self._manual_text(plc, row))
            details.append(texts[-1])
            final = True
        if row and row.get("local_tag"):
            blocked, is_final, text, detail = self._local(plc, str(row["local_tag"]))
            if blocked:
                sources.append("local")
                texts.append(text)
                details.append(detail)
                final = final or is_final
        if not sources:
            return LockState(False)
        return LockState(True, tuple(sources), "; ".join(texts), "; ".join(details), final)

    def state(self, plc: str) -> LockState:
        return self._state(plc, self._rows())

    # ------------------------------------------------------------------ vagten

    def check(self, plc: str) -> None:
        """Kaster ServiceError(423) med den specifikke tekst, hvis PLC'en er spærret. Kan tilstanden ikke afgøres (databasen svarer
        ikke), spærres også — fail-closed — med 503."""
        try:
            st = self.state(plc)
        except Exception as exc:   # noqa: BLE001 — en vagt, der ikke kan svare, må aldrig lade en skrivning igennem
            log.exception("Spærrestatus for PLC %s kunne ikke læses — skrivning afvist", plc)
            self._count(plc)
            raise ServiceError(503, "Spærrestatus for fjernbetjening kan ikke læses — intet er skrevet", {"final": False}) from exc
        if st.locked:
            self._count(plc)
            raise ServiceError(LOCKED_STATUS, st.text, {"remote_locked": True, "sources": list(st.sources), "final": st.final})

    def _count(self, plc: str) -> None:
        self.rejected += 1
        self.rejected_by[plc] = self.rejected_by.get(plc, 0) + 1

    def probe(self, plc: str) -> LockState:
        """Tilstanden uden at tælle en afvisning (ugeprogrammer, visning). Kan den ikke læses, er PLC'en spærret, men IKKE endeligt."""
        try:
            return self.state(plc)
        except Exception:   # noqa: BLE001
            log.exception("Spærrestatus for PLC %s kunne ikke læses", plc)
            return LockState(True, ("unreadable",), "Spærrestatus for fjernbetjening kan ikke læses", "", False)

    # ------------------------------------------------------------------ opsætning (tekniker/admin; API-laget tjekker rollen)

    def snapshot(self, plc_keys: list[str]) -> dict[str, dict[str, Any]]:
        """Tilstand pr. PLC til live-strømmen (alle brugere): kun om den er spærret, kilder og teksten."""
        try:
            rows = self._rows()
        except Exception:   # noqa: BLE001
            log.exception("Spærrestatus kunne ikke læses")
            return {}
        return {key: self._state(key, rows).public() for key in plc_keys}

    def config(self) -> dict[str, Any]:
        """Hele opsætningen til siden (tekniker/admin): manuel spærring for alle og pr. PLC, valgt lokal-signal og dets tilstand."""
        rows = self._rows()

        def manual(row: dict[str, Any] | None) -> dict[str, Any]:
            if not row or not row.get("manual"):
                return {"locked": False, "reason": "", "by": "", "at": None}
            return {"locked": True, "reason": row["reason"], "by": row["set_by"], "at": row["set_at"]}

        plcs: dict[str, Any] = {}
        for plc in self.db.list_plcs():
            key = plc["key"]
            row = rows.get(key)
            st = self._state(key, rows)
            local_tag = row.get("local_tag") if row else None
            local = None
            if local_tag:
                blocked, _final, _text, detail = self._local(key, str(local_tag))
                lv = self.cache.get(str(local_tag))
                local = {"tag": local_tag, "locked": blocked, "text": detail, "quality": lv.quality, "by": row["local_by"], "at": row["local_at"]}
            plcs[key] = {"name": plc["name"], "manual": manual(row), "local": local, "state": {**st.public(), "text": st.detail or st.text}}
        return {"all": manual(rows.get(ALL)), "plcs": plcs}

    def set_manual(self, scope: str, locked: bool, reason: str, actor: str) -> dict[str, Any]:
        """Sæt eller hæv den manuelle spærring for `scope` ('*' = alle, ellers en PLC-nøgle). Sæt kræver en begrundelse."""
        reason = (reason or "").strip()
        if scope != ALL and (scope == "" or ALL in scope or self.db.get_plc(scope) is None):
            raise ServiceError(404, f"PLC '{scope}' findes ikke")
        if locked and not reason:
            raise ServiceError(400, "Angiv en begrundelse for spærringen (fx 'vedligehold ved tavlen')")
        if len(reason) > REASON_MAX or any(ord(c) < 32 for c in reason):
            raise ServiceError(400, f"Begrundelsen må højst være {REASON_MAX} tegn og kun på én linje")
        old = next((r for r in self.db.list_remote_locks() if r["scope"] == scope), None)
        before = {"locked": bool(old and old["manual"]), "reason": (old or {}).get("reason", ""), "by": (old or {}).get("set_by", "")}
        self.db.set_remote_lock_manual(scope, locked, reason if locked else "", actor, time.time())
        log.warning("Fjernbetjening %s for %s af %s%s", "SPÆRRET" if locked else "frigivet",
                    "alle PLC'er" if scope == ALL else f"PLC {scope}", actor, f": {reason}" if locked else "")
        return {"scope": scope, "locked": locked, "reason": reason if locked else "", "old": before}

    def set_signal(self, plc: str, tag_name: str | None, actor: str) -> dict[str, Any]:
        """Vælg (eller fjern med None) PLC'ens lokal-signal. Tagget skal ligge på samme PLC og være et læsbart til/fra-tag."""
        if ALL in plc or self.db.get_plc(plc) is None:
            raise ServiceError(404, f"PLC '{plc}' findes ikke")
        tag_name = (tag_name or "").strip() or None
        if tag_name is not None:
            tag = self.db.get_tag(tag_name)
            if tag is None:
                raise ServiceError(404, f"Tagget '{tag_name}' findes ikke")
            if tag["plc"] != plc:
                raise ServiceError(400, f"Tagget '{tag_name}' hører til PLC '{tag['plc']}' — lokal-signalet skal ligge på PLC '{plc}'")
            try:
                analog = parse_source(tag["source"]).datatype == "real"
            except Exception:   # noqa: BLE001 — en ulæselig kilde kan ikke være et til/fra-signal
                analog = True
            if analog:
                raise ServiceError(400, f"Tagget '{tag_name}' er et analogt (decimal) tag — lokal/fjern-signalet skal være et til/fra-tag "
                                        "(coil, digital indgang eller heltalsregister: forskelligt fra 0 = lokal)")
        old_row = next((r for r in self.db.list_remote_locks() if r["scope"] == plc), None)
        old_tag = old_row["local_tag"] if old_row else None
        self.db.set_remote_lock_signal(plc, tag_name, actor, time.time())
        log.warning("Lokal/fjern-signal for PLC %s: %s (af %s)", plc, tag_name or "fjernet", actor)
        return {"plc": plc, "tag": tag_name or None, "old": old_tag}

    # ------------------------------------------------------------------ metrics / status

    def status(self) -> dict[str, Any]:
        try:
            rows = self._rows()
            keys = [p["key"] for p in self.db.list_plcs()]
            locked = {k: self._state(k, rows) for k in keys}
        except Exception:   # noqa: BLE001
            log.exception("Spærrestatus kunne ikke læses")
            return {"locked_plcs": [], "rejected": self.rejected, "rejected_by": dict(self.rejected_by),
                    "schedule_skipped": self.schedule_skipped, "error": True}
        return {"locked_plcs": [{"plc": k, "sources": list(s.sources)} for k, s in locked.items() if s.locked],
                "all": bool((rows.get(ALL) or {}).get("manual")), "plcs": len(keys),
                "rejected": self.rejected, "rejected_by": dict(self.rejected_by), "schedule_skipped": self.schedule_skipped}
