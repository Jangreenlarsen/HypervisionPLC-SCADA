"""Pålideligt ur før tidsstyrede handlinger (TID-1, fund D-08/P-17/D-15).

En Raspberry Pi uden RTC starter med et forkert ur (1970 eller sidste nedlukning), indtil NTP har synkroniseret. Ugeprogrammer
og trend-oprydningen handler på vægur: et ugeprogram ville skrive efter forkert tid, og en oprydning med et ur langt fremme
ville slette al historik. Derfor venter de, til uret er til at stole på:

- *invalid*: uret er før denne udgave (version.json's ændringstid, bevaret fra pakken), og NTP har ikke synkroniseret: med
  sikkerhed forkert. Venter, til NTP har synkroniseret, eller uret er rettet.
- *waiting*: systemd siger "ikke synkroniseret" endnu, og der er gået under GRACE_S siden start. Venter.
- *unsynced*: stadig ikke synkroniseret efter GRACE_S (fx et isoleret anlæg uden tidsserver, men med RTC eller VM-ur).
  Ugeprogrammer handler (ellers kørte et anlæg uden NTP aldrig sine programmer) — på det lokale ur, der kan gå forkert (fx
  en Pi uden RTC, hvis ur står på sidste nedlukning); Status advarer. Trend-oprydningen rykker højst frem med den tid, der
  faktisk er gået siden opstart (trends.py), så et ur langt fremme ikke sletter historikken.
- *synced* / *unknown* (kan ikke afgøres, fx uden systemd): handler.
Har uret først været synkroniseret, regnes et senere tab af synkronisering som *synced* (uret driver kun lidt).
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from ..config import REPO_ROOT
from .health import read_time_sync

log = logging.getLogger(__name__)

GRACE_S = 300.0
FLOOR_FALLBACK = 1_793_491_200.0   # 2026-11-01 UTC: ældre kan uret ikke være for denne udgave
WAITING_STATES = ("invalid", "waiting")

# Kilden til synkroniseringen. Tests sætter den til `lambda: None` (conftest), så CI-maskinens ur ikke styrer testene.
sync_source: Callable[[], bool | None] = read_time_sync


def install_floor() -> float:
    """Tidligst mulige rigtige tid: version.json's ændringstid (pakken er bygget/installeret, så tiden var mindst dét)."""
    try:
        return max(FLOOR_FALLBACK, (REPO_ROOT / "version.json").stat().st_mtime)
    except OSError:
        return FLOOR_FALLBACK


class Clock:
    def __init__(self, floor: float | None = None, grace_s: float = GRACE_S, quiet: bool = False):
        self.floor = install_floor() if floor is None else floor
        self.grace_s = grace_s
        self._t0 = time.monotonic()
        self._synced_once = False
        self._last_state = ""
        self.quiet = quiet          # tid-siden (TimeService) kun aflæser: ugeprogrammer og trends logger allerede tilstandsskift

    @property
    def synced_once(self) -> bool:
        """Har uret været synkroniseret siden tjenesten startede? (Status: et senere tab regnes ikke som 'ikke synkroniseret'.)"""
        return self._synced_once

    def state(self) -> str:
        """invalid | waiting | unsynced | synced | unknown. Kan starte timedatectl (højst hvert 60. s): kald i en tråd."""
        sync = sync_source()
        if sync is True:
            self._synced_once = True
        if sync is True or self._synced_once:
            st = "synced"   # NTP vinder over gulvet (gulvet kan være sat af et ur, der stod for langt fremme ved installationen)
        elif time.time() < self.floor:
            st = "invalid"
        else:
            if sync is None:
                st = "unknown"
            elif time.monotonic() - self._t0 < self.grace_s:
                st = "waiting"
            else:
                st = "unsynced"
        if st != self._last_state:
            if not self.quiet:
                self._log(st)
            self._last_state = st
        return st

    def _log(self, st: str) -> None:
        if st == "invalid":
            log.error("Serverens ur (%s) er før installationen — ugeprogrammer og trend-oprydning venter på et rigtigt ur",
                      time.strftime("%Y-%m-%d %H:%M", time.localtime()))
        elif st == "waiting":
            log.warning("Serverens ur er ikke synkroniseret (NTP) endnu — ugeprogrammer og trend-oprydning venter op til %d s",
                        int(self.grace_s))
        elif st == "unsynced":
            log.warning("Serverens ur er stadig ikke synkroniseret (NTP) — ugeprogrammer og trend-oprydning kører på det lokale ur")
        elif self._last_state in WAITING_STATES:
            log.info("Serverens ur er til at stole på (%s) — tidsstyrede handlinger kører", st)

    @staticmethod
    def waiting_text(st: str) -> str:
        if st == "invalid":
            return "Venter på et rigtigt ur: serverens ur er før installationen (tidsserver/NTP mangler)"
        if st == "waiting":
            return "Venter på at serverens ur bliver synkroniseret (NTP)"
        return ""
