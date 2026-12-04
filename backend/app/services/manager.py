"""Holder én PlcRuntime pr. aktiv PLC og fodrer dem med tags fra databasen.

Fase 1: alle tags på aktive PLC'er polles. Fase 2 indsnævrer til de tags, der vises
i åbne tegninger (+ alarm-tags).
"""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace
from typing import Any, Callable

import httpx

from ..config import Settings
from ..plc.client import PlcClient
from ..storage.db import Database
from ..storage.secrets import SecretStore
from .live_cache import LiveCache, LiveValue
from .plc_runtime import PlcRuntime, RuntimeTag
from .tagsource import TagSourceError, parse_source
from .write_guard import WriteGuard

log = logging.getLogger(__name__)

TransportFactory = Callable[[str], "httpx.AsyncBaseTransport | None"]


class PlcManager:
    def __init__(
        self,
        db: Database,
        secrets: SecretStore,
        cache: LiveCache,
        settings: Settings,
        transport_factory: TransportFactory | None = None,
    ):
        self.db = db
        self.secrets = secrets
        self.cache = cache
        self.settings = settings
        self._transport_factory = transport_factory
        self.runtimes: dict[str, PlcRuntime] = {}
        # NY-12: lokal/fjern-spærring — den fælles vagt for alle skrivestier til en PLC (operate, symbolbetjening, ugeprogrammer, NTP)
        self.write_guard = WriteGuard(db, cache, settings)
        self._not_started: dict[str, str] = {}
        self._attention: set[str] = set()
        # Lås pr. PLC: to samtidige genindlæsninger (dobbeltklik på Gem) ville ellers kunne efterlade en forældreløs
        # runtime, der poller dobbelt og holder SSE- og sessionspladser på PLC'en (DAT-7, fund P-09)
        self._locks: dict[str, asyncio.Lock] = {}
        self._reloading: set[str] = set()
        # PLC-genstarter set via driftstiden (nøgle → (antal, vægur for opdagelsen, anslået opstartstidspunkt, monotont)); overlever en genindlæsning af runtime
        self._restarts: dict[str, tuple[int, float, float]] = {}

    async def start_all(self) -> None:
        for plc in self.db.list_plcs():
            await self.reload_plc(plc["key"])

    async def stop_all(self) -> None:
        for key in list(self.runtimes) + [k for k in self._locks if k not in self.runtimes]:
            async with self._locks.setdefault(key, asyncio.Lock()):   # en genindlæsning i gang gøres færdig først
                await self._stop(key)

    async def reload_plc(self, key: str) -> None:
        """Genstart runtime efter en ændring af forbindelsesindstillinger (eller sletning)."""
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            self._reloading.add(key)
            try:
                await self._reload_locked(key)
            finally:
                self._reloading.discard(key)

    async def _reload_locked(self, key: str) -> None:
        await self._stop(key)
        self._attention.discard(key)
        plc = self.db.get_plc(key)
        if plc is None:
            self._not_started.pop(key, None)
            return
        if not plc["enabled"]:
            self._not_running(key, "PLC'en er deaktiveret")
            return
        password = self.secrets.get_plc_password(key)
        if password is None:
            self._not_running(key, "Ingen adgangskode sat for PLC-brugeren")
            self._attention.add(key)   # aktiv PLC, der aldrig kommer i gang, før en tekniker sætter en adgangskode
            return
        if not self.settings.start_runtimes:
            self._not_started[key] = "Runtimes er slået fra i denne instans"
            return
        transport = self._transport_factory(key) if self._transport_factory else None
        client = PlcClient(
            plc["base_url"], plc["username"], password,
            rate=self.settings.plc_rate, burst=max(1, int(self.settings.plc_rate)),
            timeout=self.settings.plc_timeout_s, verify_tls=plc["verify_tls"], name=key, transport=transport,
        )
        runtime = PlcRuntime(
            key, client, self.cache,
            sse_enabled=plc["sse_enabled"], verify_tls=plc["verify_tls"],
            fast_interval=self.settings.poll_fast_s, slow_interval=self.settings.poll_slow_s,
            ext_interval=self.settings.poll_ext_s,
            on_restart=lambda boot: self._note_restart(key, boot),
        )
        runtime.set_tags(self._runtime_tags(key, self._suspended()))
        self._not_started.pop(key, None)
        self.runtimes[key] = runtime
        runtime.start()
        log.info("Startede runtime for PLC %s (%s)", key, plc["base_url"])

    def _note_restart(self, key: str, boot: float) -> None:
        count = self._restarts.get(key, (0, 0.0, 0.0))[0] + 1
        self._restarts[key] = (count, time.time(), boot)

    def plc_restarts(self, key: str) -> tuple[int, float, float]:
        """(antal genstarter af PLC'en set via driftstiden, vægur for opdagelsen af den seneste, anslået opstartstidspunkt (MONOTONT ur)
        for den) — ugeprogrammet genskriver sit mål og ser bort fra det, det så efter opstarten."""
        return self._restarts.get(key, (0, 0.0, 0.0))

    def _not_running(self, key: str, message: str) -> None:
        """PLC'en pollas ikke: dens tags må ikke blive stående som *good* med de sidste værdier (DAT-1, fund P-03) —
        Overview, integrations-API'et, alarmer, trend-keepalive og energi ville ellers bruge frosne tal som var de live."""
        self._not_started[key] = message
        names = [row["name"] for row in self.db.list_tags(plc=key)]
        if names:
            now = time.time()
            self.cache.update({n: LiveValue(quality="unknown", ts=now, error=message) for n in names})
            log.info("PLC %s pollas ikke (%s) — %d tags markeret ukendte", key, message, len(names))

    # Tags kun deaktiverede tegninger bruger (v1.6.0): sættes af main.py til `drawing_activity.suspended_tags`
    suspended_tags: Any = None

    def reload_tags(self, removed: list[str] | None = None) -> None:
        if removed:
            self.cache.remove(removed)
        suspended = self._suspended()
        for key, runtime in self.runtimes.items():
            runtime.set_tags(self._runtime_tags(key, suspended))
        if suspended:
            now = time.time()
            self.cache.update({n: LiveValue(quality="unknown", ts=now, error="Pollas ikke — kun deaktiverede tegninger bruger tagget")
                               for n in suspended})

    def suspended(self) -> set[str]:
        """Tags der ikke pollas (kun deaktiverede tegninger bruger dem) — ugeprogrammet må skrive dem uden en live-værdi."""
        return self._suspended()

    def _suspended(self) -> set[str]:
        if self.suspended_tags is None:
            return set()
        try:
            return set(self.suspended_tags())
        except Exception:
            log.exception("Kunne ikke afgøre hvilke tags der er suspenderet — alle tags pollas")
            return set()

    def _runtime_tags(self, key: str, suspended: set[str] | frozenset[str] = frozenset()) -> list[RuntimeTag]:
        tags = []
        for row in self.db.list_tags(plc=key):
            if row["name"] in suspended:
                continue
            try:
                source = parse_source(row["source"])
            except TagSourceError as exc:
                # Kan kun ske ved manuel redigering af databasen — valideres ellers ved oprettelse.
                log.error("Tag %s har ugyldig kilde i databasen: %s", row["name"], exc)
                continue
            tags.append(RuntimeTag(row["name"], source, row["scale"], row["offset"], row.get("priority") or "normal"))
        return tags

    async def _stop(self, key: str) -> None:
        runtime = self.runtimes.pop(key, None)
        if runtime is not None:
            await runtime.stop()
            log.info("Stoppede runtime for PLC %s", key)

    def settling(self, key: str) -> bool:
        """PLC'ens tilstand er endnu ikke afgjort: den genindlæses, er ikke startet endnu efter serverstart, eller har
        runtime, der endnu ikke har gennemført første cyklus. Så må en COMM-alarm hverken ryddes eller rejses (DAT-4,
        fund P-07) — ellers blev den ryddet falsk og rejst igen som ny og ukvitteret."""
        if key in self._reloading:
            return True
        runtime = self.runtimes.get(key)
        if runtime is None:
            return key not in self._not_started
        return runtime.status.state == "connecting" and runtime.has_tags

    def status(self, key: str) -> dict[str, Any]:
        runtime = self.runtimes.get(key)
        if runtime is None:
            return {"state": "stopped", "message": self._not_started.get(key, "Ikke startet"),
                    "attention": key in self._attention, "settling": self.settling(key)}
        st = runtime.status
        sse = runtime.sse.status if runtime.sse is not None else None
        return {
            "state": st.state,
            "settling": self.settling(key),
            "message": st.message,
            "last_ok": st.last_ok or None,
            "cycles": st.cycles,
            "errors": st.errors,
            "requests_per_cycle": runtime.requests_per_cycle,
            "request_rate": (None if (r := runtime.request_rate()) is None else round(r, 2)),
            "request_count": runtime.client.request_count,
            "throttled": st.throttled,                     # 429 fra PLC'en siden start (rate-limit)
            "last_throttled": st.last_throttled or None,
            "uptime_ms": runtime.uptime_ms,                # PLC'ens driftstid (GET /api/status), None = ukendt
            "plc_restarts": self.plc_restarts(key)[0],      # genstarter af PLC'en set siden SCADA startede
            "plan": st.plan,
            "partial": st.partial,
            "slowest": runtime.slowest(),
            "sse": ({"state": sse.state, "message": sse.message, "events": sse.events,
                     "external": bool(sse.extra.get("external")), "ext_events": runtime.sse.ext_events,  # type: ignore[union-attr]
                     "ext_by_src": dict(runtime.sse.ext_by_src),  # type: ignore[union-attr]
                     "covered": sum(len(v) for v in list(runtime.sse.covered.values()))}  # type: ignore[union-attr]
                    if sse else {"state": "off_in_scada"}),
        }


def plc_catalog(manager: Any) -> Any:
    """PLC'er og tags som det delte, gemte billede (PERF-1) — ingen SQL pr. kald. Kun en database uden `catalog()` (testdobbelt) læses
    direkte. Bruges af WebSocket-løkken hvert tick (QA-6: API-laget rører ikke databasen)."""
    db = manager.db
    if hasattr(db, "catalog"):
        return db.catalog()
    return SimpleNamespace(plcs=db.list_plcs(), tags=db.list_tags())


def catalog_gen(manager: Any) -> Any:
    """Katalogets generation (`Database.catalog_gen`) — ændres ved enhver skrivning til PLC'er/tags. None hos en testdobbelt uden den."""
    return getattr(manager.db, "catalog_gen", None)
