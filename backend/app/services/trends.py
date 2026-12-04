"""Trend-optager: gemmer historik for tags med `trend` slået til.

Regler (skåner disken på en Raspberry Pi):
- En værdi gemmes når den ændrer sig — højst én gang pr. `trend_interval_s`. En ændring inden for
  intervallet huskes og gemmes når intervallet er gået (den seneste værdi går ikke tabt).
- Til/fra-skift gemmes altid med det samme.
- "Jeg lever"-værdi hvert `keepalive_s` sekund, så grafen ikke ser ud til at stoppe.
- Ingen gyldig værdi (PLC nede) gemmes som et hul (NULL), så grafen ikke tegner en falsk linje.
- Skrives samlet (én transaktion) hvert `flush_s` sekund; rå data ældre end `retention_days` slettes.

Nedsampling (NY-5): historik, der nærmer sig slutningen af den rå opbevaring (afskæring + 1 døgn), rulles i baggrunden op til 10-minuts- og timerækker (min/max/gennemsnit/antal/sidste værdi),
så en top ses stadig i en års-graf. Rå punkter slettes først, når deres rollup er committet (tagets vandmærke).
Rollup-rækker opbevares `rollup_10m_days` (10 min) og `rollup_hour_days` (1 time) — indstilleligt under System › Konfiguration.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from ..storage.trends_db import ROLLUP_ROW_BYTES, TrendDatabase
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
# Nedsampling: kun data, der nærmer sig slutningen af den rå opbevaring, rulles op — ældre end afskæringen + 1 døgn. Marginen sikrer,
# at opruldningen er committet, før de rå punkter slettes (og at sene rækker i bufferen er landet), og at rå og rollup højst
# overlapper ca. ét døgn (ingen dobbeltlagring af hele perioden).
ROLLUP_MARGIN_S = 86400.0
ROLLUP_EVERY_S = 600.0      # når alt er rullet op
ROLLUP_RETRY_S = 30.0       # når der er mere at tage (efter en portion) eller efter en fejl
ROLLUP_BUDGET_S = 5.0       # arbejdstid pr. kørsel (lås slippes mellem hver portion; resten tages næste gang)
ROLLUP_INFO_EVERY_S = 6 * 3600.0   # rækketælling til Status (tæller tabellerne på en særskilt forbindelse — sjældent)


class TrendRecorder:
    def __init__(self, manager: PlcManager, tdb: TrendDatabase, *, flush_s: float = 5.0,
                 keepalive_s: float = 300.0, retention_days: float = 30.0, energy_days: float = 400.0,
                 rollup_10m_days: float = 365.0, rollup_hour_days: float = 1825.0):
        self.manager = manager
        self.tdb = tdb
        self.flush_s = flush_s
        self.keepalive_s = keepalive_s
        self.retention_days = retention_days
        self.energy_days = energy_days
        self.rollup_10m_days = rollup_10m_days     # opbevaring af 10-minuts-rækker
        self.rollup_hour_days = rollup_hour_days   # opbevaring af timerækker
        # audit af oprydning af rollup-rækker (sættes i main.py): kaldes med (handling, detaljer), når rækker er slettet
        self.on_purge: Callable[[str, dict[str, Any]], None] | None = None
        self._orphans_done = False
        self._next_rollup = 0.0                    # monotont tidspunkt for næste kørsel
        self._next_rollup_info = 0.0
        self.rollup_status: dict[str, Any] = {
            "runs": 0, "errors": 0, "chunks": 0, "rows": 0, "lag_s": None, "complete": None, "last_ok": None, "last_s": None,
            "max_tx_s": 0.0, "last_error": "", "rows_10m": None, "rows_1h": None, "bytes_10m": None, "bytes_1h": None}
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

    def _forget_memory(self, name: str) -> None:
        self._buffer = [r for r in self._buffer if r[0] != name]
        self._last.pop(name, None)
        self._pending.pop(name, None)

    def forget(self, name: str) -> int:
        """Slet al historik for tagget — også værdier der endnu ikke er skrevet (ellers dukker de op igen).
        Returnerer antal slettede samples."""
        self._forget_memory(name)
        before = self.tdb.stats().get(name, {}).get("samples", 0)
        self.tdb.forget(name)
        return before

    async def forget_async(self, name: str) -> int:
        """Som `forget`, men databasedelen kører i en tråd (event-loopet venter ikke på trend-databasens lås): bufferen røres kun på
        event-loopet. Til API-kald; `forget` bruges af tråde og af tag-sletning."""
        self._forget_memory(name)
        before = (await asyncio.to_thread(self.tdb.stats)).get(name, {}).get("samples", 0)
        await asyncio.to_thread(self.tdb.forget, name)
        return int(before)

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
        now = self._cap_now(now, state, warn=True)
        # NY-5: rul først det op, der skal slettes — rå punkter slettes kun før tagets vandmærke (rollup committet)
        self._rollup_run(now)
        energy_cut = now - max(self.energy_days, self.retention_days) * 86400
        keep = {t["name"]: energy_cut for t in self.manager.db.list_energy_tags()}
        removed = self.tdb.purge_before(now - self.retention_days * 86400, keep, rolled_only=True)
        if removed:
            self.tdb.reclaim()   # NY-5: frigjorte sider tilbage til disken (kun databaser oprettet med auto_vacuum=INCREMENTAL)
        if removed:
            log.info("Trend: slettede %d samples ældre end %g dage", removed, self.retention_days)
        n10, n1h = self.tdb.purge_rollup(*self._rollup_cutoffs(now))
        if n10 or n1h:
            detail = {"rows_10m": n10, "rows_1h": n1h, "rollup_10m_days": self.rollup_10m_days, "rollup_hour_days": self.rollup_hour_days}
            log.info("Trend: slettede %d 10-minuts- og %d timerækker (opbevaring: 10 min %g dage, 1 time %g dage)", n10, n1h,
                     self.rollup_10m_days, self.rollup_hour_days)
            if self.on_purge is not None:
                try:
                    self.on_purge("trend.rollup.purge", detail)
                except Exception:   # noqa: BLE001 — auditfejl må ikke vælte oprydningen
                    log.exception("Trend: audit af sletning af rollup-rækker fejlede")

    def _rollup_cutoffs(self, now: float, days_10m: float | None = None, days_1h: float | None = None) -> tuple[float, float]:
        """Afskæringer for (10-minuts-, time-)rækker. Timerækker opbevares aldrig kortere end 10-minuts-rækker."""
        d10 = self.rollup_10m_days if days_10m is None else days_10m
        d1h = self.rollup_hour_days if days_1h is None else days_1h
        return now - d10 * 86400, now - max(d1h, d10) * 86400

    def rollup_impact(self, days_10m: float, days_1h: float, now: float | None = None) -> dict[str, Any]:
        """Hvad en ny (kortere) opbevaring af rollup-rækker ville slette (til bekræftelsesdialogen): rækker og overslag over bytes.
        Må køre i en tråd."""
        n10, n1h = self.tdb.rollup_count_before(*self._rollup_cutoffs(time.time() if now is None else now, days_10m, days_1h))
        return {"rows_10m": n10, "rows_1h": n1h, "bytes": (n10 + n1h) * ROLLUP_ROW_BYTES}

    def _cap_now(self, now: float, state: str, warn: bool) -> float:
        """TID-1: står uret langt fremme uden NTP, regnes tiden efter historikkens egen tid (højst den forløbne tid frem)."""
        if state == "unsynced" and self._ref is not None:
            capped = self._ref[0] + (time.monotonic() - self._ref[1]) + PURGE_EVERY_S
            if capped < now:
                if warn:
                    log.warning("Trend: uret er ikke synkroniseret og står %.0f s længere fremme end historikken tilsiger — "
                                "der ryddes op efter historikkens tid", now - capped)
                now = capped
        return now

    # ------------------------------------------------------------------ nedsampling (NY-5)
    def rollup_due(self) -> bool:
        return time.monotonic() >= self._next_rollup

    def rollup(self, now: float) -> bool:
        """Kør én portion nedsampling (må køre i en tråd). Venter på et ur, der er til at stole på, som oprydningen.
        → True når alt er rullet op. Fejl logges og tælles — kaster ikke (opsamlingen må aldrig stoppe af den)."""
        state = self.clock.state()
        if state in WAITING_STATES:
            self._next_rollup = time.monotonic() + 60
            return False
        return self._rollup_run(self._cap_now(now, state, warn=False))

    def _rollup_run(self, now: float) -> bool:
        st = self.rollup_status
        began = time.monotonic()
        try:
            raw_cut = now - self.retention_days * 86400
            energy_until = now - max(self.energy_days, self.retention_days) * 86400 + ROLLUP_MARGIN_S
            if not self._orphans_done:
                self._orphans_done = True
                orphans = self.tdb.cleanup_orphans()
                if orphans:
                    log.warning("Trend: %d forældreløse rollup-rækker (uden tag) slettet", orphans)
            res = self.tdb.rollup(raw_cut + ROLLUP_MARGIN_S, budget_s=ROLLUP_BUDGET_S, now=now,
                                  until_by_name={t["name"]: energy_until for t in self.manager.db.list_energy_tags()})
        except Exception as exc:   # noqa: BLE001 — vandmærket ligger sammen med rækkerne: næste kørsel genoptager
            st["errors"] += 1
            st["last_error"] = f"{type(exc).__name__}: {exc}"
            self._next_rollup = time.monotonic() + ROLLUP_RETRY_S
            log_throttle.error("trends.rollup", "Trend: nedsampling fejlede (genoptages automatisk)", exc_info=True, logger=log)
            return False
        log_throttle.ok("trends.rollup", log, "Trend: nedsampling")
        st["runs"] += 1
        st["chunks"] += res["chunks"]
        st["rows"] += res["rows"]
        st["lag_s"], st["complete"], st["last_error"] = res["lag_s"], res["complete"], ""
        st["last_ok"], st["last_s"] = time.time(), round(time.monotonic() - began, 3)
        st["max_tx_s"] = max(st["max_tx_s"], round(res["max_tx_s"], 4))
        self._next_rollup = time.monotonic() + (ROLLUP_EVERY_S if res["complete"] else ROLLUP_RETRY_S)
        if res["chunks"]:
            log.info("Trend: nedsampling: %d portioner, %d rækker, rest %.0f s (længste skrivning %.0f ms)",
                     res["chunks"], res["rows"], res["lag_s"], res["max_tx_s"] * 1000)
        if st["rows_10m"] is None or time.monotonic() >= self._next_rollup_info:
            self._next_rollup_info = time.monotonic() + ROLLUP_INFO_EVERY_S
            try:
                st.update(self.tdb.rollup_info())
            except Exception:   # noqa: BLE001 — kun til visning
                log.debug("Trend: rollup-størrelse kunne ikke læses", exc_info=True)
        return bool(res["complete"])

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
                        if self.rollup_due():
                            await asyncio.to_thread(self.rollup, now)   # (i en tråd, små portioner — som oprydningen)
                        log_throttle.ok("trends.flush", log, "Trend: gem samples")
                    except Exception:
                        log_throttle.error("trends.flush", "Trend: kunne ikke gemme samples", exc_info=True, logger=log)
        finally:
            self.manager.cache.unsubscribe(queue)
            try:
                self.flush(purge=False)  # gem det sidste ved nedlukning (ingen oprydning på event-loopet her)
            except Exception:
                log.exception("Trend: kunne ikke gemme ved nedlukning")
