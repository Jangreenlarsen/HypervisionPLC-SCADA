"""Trend-optager: gemmer historik for tags med `trend` slået til.

Regler (skåner disken på en Raspberry Pi):
- En værdi gemmes når den ændrer sig — højst én gang pr. `trend_interval_s`. En ændring inden for
  intervallet huskes og gemmes når intervallet er gået (den seneste værdi går ikke tabt).
- Til/fra-skift gemmes altid med det samme.
- "Jeg lever"-værdi hvert `keepalive_s` sekund, så grafen ikke ser ud til at stoppe.
- Ingen gyldig værdi (PLC nede) gemmes som et hul (NULL), så grafen ikke tegner en falsk linje.
- Skrives samlet (én transaktion) hvert `flush_s` sekund; data ældre end `retention_days` slettes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ..storage.trends_db import TrendDatabase
from .clock import WAITING_STATES, Clock
from .live_cache import LiveValue
from .manager import PlcManager
from ..aio import wait_for
from ..logthrottle import log_throttle

log = logging.getLogger(__name__)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return None


# Højst så mange ventende målinger i hukommelsen, mens databasen ikke tager imod (ca. 8 tags × 3 timer)
MAX_BUFFER_ROWS = 100_000
PURGE_EVERY_S = 3600.0   # timevis oprydning af gammel historik


class TrendRecorder:
    def __init__(self, manager: PlcManager, tdb: TrendDatabase, *, flush_s: float = 5.0,
                 keepalive_s: float = 300.0, retention_days: float = 30.0, energy_days: float = 400.0):
        self.manager = manager
        self.tdb = tdb
        self.flush_s = flush_s
        self.keepalive_s = keepalive_s
        self.retention_days = retention_days
        self.energy_days = energy_days
        self._last: dict[str, tuple[float, float | None]] = {}
        self._pending: dict[str, tuple[float, float | None]] = {}
        self._buffer: list[tuple[str, float, float | None]] = []
        self._config: dict[str, tuple[float, bool]] = {}  # navn → (interval, er til/fra)
        self._last_purge: float | None = None   # monotont ur: et ur, der springer, må ikke udsætte/fremskynde oprydningen
        self.clock = Clock()   # TID-1: der ryddes ikke op efter et ur, der ikke er til at stole på (fremme = al historik væk)
        # (nyeste måling fra før opstart, monoton tid ved opstart): uden NTP rykker oprydningen højst så meget frem, som tiden
        # faktisk er gået — et ur, der står langt fremme, sletter ikke historikken (reviewer TID-1)
        self._ref: tuple[float, float] | None = None
        self._started = time.time()
        self.rows_written = 0   # rækker skrevet til disken siden start (skrivemåling)
        self.flushes = 0        # antal skrivninger med mindst én række

    def _refresh_config(self) -> None:
        from .tagsource import TagSourceError, parse_source

        cfg = {}
        for t in self.manager.db.list_trend_tags():
            try:
                is_bool = parse_source(t["source"]).datatype == "bool"
            except TagSourceError:
                is_bool = False
            cfg[t["name"]] = (float(t["trend_interval_s"]), is_bool)
        self._config = cfg

    def offer(self, name: str, live: LiveValue) -> None:
        cfg = self._config.get(name)
        if cfg is None:
            return
        interval, is_bool = cfg
        value = _number(live.value) if live.quality == "good" else None
        if live.quality == "good" and value is None:
            return  # strenge o.l. kan ikke vises som graf
        ts = live.ts or time.time()
        last = self._last.get(name)
        if last is not None and ts < last[0]:
            # Ældre end det, der allerede er gemt (en hændelse fra køen, der blev overhalet af en "jeg lever"-værdi): den må ikke
            # flytte `_last` baglæns eller lægge en forældet værdi i `_pending`, som senere overskriver den nyere
            return
        bool_change = (is_bool or isinstance(live.value, bool)) and last is not None and value != last[1]
        if last is None or (value is None) != (last[1] is None) or bool_change:
            self._store(name, ts, value)
        elif value != last[1]:
            if ts - last[0] >= interval:
                self._store(name, ts, value)
            else:
                self._pending[name] = (ts, value)

    @staticmethod
    def _from_event(item: dict[str, Any]) -> LiveValue:
        return LiveValue(value=item.get("value"), quality=item.get("quality", "unknown"),
                         ts=item.get("ts") or 0.0, error=item.get("error"))

    def write_stats(self, now: float | None = None) -> dict[str, float | int | None]:
        """Skrivemåling: rækker og skrivninger siden start, og et overslag pr. døgn (først efter 10 min, ellers for usikkert)."""
        now = time.time() if now is None else now
        up = max(0.0, now - self._started)
        per_day = round(self.rows_written / up * 86400) if up >= 600 else None
        flushes_per_day = round(self.flushes / up * 86400) if up >= 600 else None
        return {"since": self._started, "uptime_s": round(up), "rows": self.rows_written, "flushes": self.flushes,
                "rows_per_day": per_day, "flushes_per_day": flushes_per_day}

    def forget(self, name: str) -> int:
        """Slet al historik for tagget — også værdier der endnu ikke er skrevet (ellers dukker de op igen).
        Returnerer antal slettede samples."""
        self._buffer = [r for r in self._buffer if r[0] != name]
        self._last.pop(name, None)
        self._pending.pop(name, None)
        before = self.tdb.stats().get(name, {}).get("samples", 0)
        self.tdb.forget(name)
        return before

    def _store(self, name: str, ts: float, value: float | None) -> None:
        self._buffer.append((name, ts, value))
        self._last[name] = (ts, value)
        self._pending.pop(name, None)

    def _collect(self, now: float) -> list[tuple[str, float, float | None]]:
        """Saml rækkerne, der skal skrives, og tøm bufferen. Kører på event-loopet (rører bufferen); selve skrivningen kan ske i en tråd."""
        self._refresh_config()
        for name, (ts, value) in list(self._pending.items()):
            interval = self._config.get(name, (10.0, False))[0]
            if now - self._last.get(name, (0.0, None))[0] >= interval:
                self._store(name, ts, value)  # gemmes med det tidspunkt værdien blev målt
        for name in self._config:
            last = self._last.get(name)
            live = self.manager.cache.get(name)
            if live.quality == "good" and (last is None or now - last[0] >= self.keepalive_s):
                value = _number(live.value)
                if value is not None:
                    self._store(name, now, value)
        rows, self._buffer = self._buffer, []
        return rows

    def _requeue(self, rows: list[tuple[str, float, float | None]]) -> None:
        """Læg rækkerne tilbage og prøv igen ved næste flush (kodeanalyse F3: de gik før tabt ved fx "database is
        locked"). Grænse, så en længere fejl ikke fylder hukommelsen — de ældste kasseres først. Kun på event-loopet."""
        keep = rows + self._buffer
        if len(keep) > MAX_BUFFER_ROWS:
            log.warning("Trend: databasen tager ikke imod data — kasserer %d ældste målinger", len(keep) - MAX_BUFFER_ROWS)
            keep = keep[-MAX_BUFFER_ROWS:]
        self._buffer = keep

    def _written(self, rows: list[tuple[str, float, float | None]]) -> None:
        if rows:
            self.rows_written += len(rows)
            self.flushes += 1

    def flush(self, now: float | None = None, purge: bool = True) -> int:
        """Gem bufferen (synkront: nedlukning og tests; run() skriver i en tråd). `purge=False`: oprydningen overlades til kalderen."""
        now = time.time() if now is None else now
        rows = self._collect(now)
        try:
            self.tdb.insert_many(rows)
        except Exception:
            self._requeue(rows)
            raise
        self._written(rows)
        if purge and self.purge_due(now):
            self.purge(now)
        return len(rows)

    async def flush_async(self, now: float | None = None) -> int:
        """Som flush(purge=False), men skrivningen sker i en tråd: event-loopet venter aldrig på trend-databasens lås."""
        now = time.time() if now is None else now
        rows = self._collect(now)
        try:
            await asyncio.to_thread(self.tdb.insert_many, rows)
        except BaseException:
            self._requeue(rows)   # (også ved annullering: rækkerne ryger ikke tabt)
            raise
        self._written(rows)
        return len(rows)

    def purge_due(self, now: float) -> bool:
        return self._last_purge is None or time.monotonic() - self._last_purge >= PURGE_EVERY_S

    def purge(self, now: float) -> None:
        """Slet historik ældre end opbevaringstiden (energi-tags længere). Må køre i en tråd."""
        state = self.clock.state()
        if state in WAITING_STATES:
            # Prøv igen om et minut (ikke først om en time): uret bliver typisk synkroniseret kort efter opstart
            self._last_purge = time.monotonic() - PURGE_EVERY_S + 60
            return
        self._last_purge = time.monotonic()
        if state == "unsynced" and self._ref is not None:
            capped = self._ref[0] + (time.monotonic() - self._ref[1]) + PURGE_EVERY_S
            if capped < now:
                log.warning("Trend: uret er ikke synkroniseret og står %.0f s længere fremme end historikken tilsiger — "
                            "der ryddes op efter historikkens tid", now - capped)
                now = capped
        energy_cut = now - max(self.energy_days, self.retention_days) * 86400
        keep = {t["name"]: energy_cut for t in self.manager.db.list_energy_tags()}
        removed = self.tdb.purge_before(now - self.retention_days * 86400, keep)
        if removed:
            log.info("Trend: slettede %d samples ældre end %g dage", removed, self.retention_days)

    async def run(self) -> None:
        queue = self.manager.cache.subscribe(maxsize=2000)
        self._refresh_config()
        try:
            newest = await asyncio.to_thread(self.tdb.newest_ts)
            self._ref = None if newest is None else (newest, time.monotonic())
        except Exception:   # noqa: BLE001 — uden reference ryddes der op efter uret (som før)
            log.exception("Trend: nyeste måling kunne ikke læses")
        next_flush = time.monotonic() + self.flush_s
        try:
            while True:
                timeout = max(0.0, next_flush - time.monotonic())
                try:
                    batch = [await wait_for(queue.get(), timeout=timeout)]
                    for _ in range(queue.qsize()):      # tøm det, der allerede ligger i køen, før der flushes (loft: køens længde nu)
                        batch.append(queue.get_nowait())
                    for delta in batch:
                        for name, item in delta.items():
                            # DAT-8: værdien fra selve hændelsen, ikke cachens nu-værdi — ellers ser en kort puls (0→1→0, hvor
                            # hændelserne ligger i køen samtidig) ud som den seneste værdi hele vejen, og pulsen tabes
                            self.offer(name, self._from_event(item))
                except asyncio.TimeoutError:
                    pass
                if time.monotonic() >= next_flush:
                    next_flush = time.monotonic() + self.flush_s
                    try:
                        now = time.time()
                        await self.flush_async(now)
                        if self.purge_due(now):
                            # i en tråd: oprydningen må ikke stoppe polling og live-værdier (kodeanalyse F2)
                            await asyncio.to_thread(self.purge, now)
                        log_throttle.ok("trends.flush", log, "Trend: gem samples")
                    except Exception:
                        log_throttle.error("trends.flush", "Trend: kunne ikke gemme samples", exc_info=True, logger=log)
        finally:
            self.manager.cache.unsubscribe(queue)
            try:
                self.flush(purge=False)  # gem det sidste ved nedlukning (ingen oprydning på event-loopet her)
            except Exception:
                log.exception("Trend: kunne ikke gemme ved nedlukning")
