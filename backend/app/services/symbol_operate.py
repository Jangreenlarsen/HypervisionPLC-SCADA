"""Symbolstandard fase 3: betjening af symboler (lag 3).

Teknik: docs/SYMBOLSTANDARD_IMPLEMENTERING.md afsnit 5.3–5.4. Reference: prototypens `operate`, `operatePulse`,
`operateEntry`, `accept`, `needsPin`, `blockedMsg`.

Regler for alle kald:
- rolle ≥ operator og tegningen i brugerens adgang (API-laget);
- symbolet er konfigureret med den rette betjeningsform og findes i den aktive tegningsversion;
- fejl/låst-tagget er ikke Til (og er kendt); kommando-tagsene har gyldige værdier (ingen komm.fejl);
- én betjening ad gangen pr. symbol (ellers 409).

Positionsskift skriver signalerne efter skriveplanen (break-before-make). Fejler en skrivning, stopper planen —
der rulles ikke tilbage, fordi et automatisk tilbageskift kan være farligere end at stå stille; svaret siger præcis
hvad der er skrevet. Pulssignaler skriver altid deres hvileværdi (også hvis browseren lukkes).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from typing import Any

from .audit import REJECTED, UNCERTAIN, AuditService
from .auth import CurrentUser, verify_password
from .errors import ServiceError
from .operate import UNCERTAIN_STATUS, OperateService
from .symbol_runtime import SymbolRuntime
from .write_guard import LOCKED_STATUS
from .symbols import mode_info, mode_of, needs_pin, needs_pin_mode, positions_between, write_plan

log = logging.getLogger(__name__)

PIN_TRIES = 3          # forkerte koder pr. bruger, før brugeren spærres
SYMBOL_TRIES = 10      # forkerte koder for symbolet i alt (alle brugere), før symbolet spærres
# Spærretider, der stiger ved gentagne spærringer (kodeanalyse 2, G3 — før altid 60 s, så en firecifret kode kunne
# gennemprøves på ~2 døgn). Nulstilles ved rigtig kode, eller når en tekniker sætter/fjerner koden.
PIN_LOCK_STEPS = (60.0, 300.0, 900.0, 3600.0)
PIN_LOCK_S = PIN_LOCK_STEPS[0]
PIN_MONO_MAX = 256     # højst så mange monotone udløb i hukommelsen, før de udløbne ryddes
# En sidst valgt position tæller som "den nuværende" for hurtige tryk så længe (mindst) så mange sekunder (BET-2)
CHOSEN_FRESH_S = 5.0


def _fmt_wait(seconds: float) -> str:
    s = max(1, math.ceil(seconds))
    return f"{s} s" if s < 120 else f"{math.ceil(s / 60)} min"


class SymbolOperateService:
    def __init__(self, operate: OperateService, runtime: SymbolRuntime, audit: AuditService):
        self.operate = operate
        self.runtime = runtime
        self.db = operate.db
        self.cache = operate.manager.cache
        self.audit = audit
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        # Nøglelås pr. symbol: {"sym": {count, level, until}, "users": {navn: {count, level, until}}}. Gemt i databasen
        # (setting pinlock.<tegning>.<element>), så en genstart ikke nulstiller spærringen (G3). PIN tjekkes i en tråd.
        self._pin_guard = threading.Lock()
        self._mono = time.monotonic        # (kan erstattes i tests)
        self._pin_mono: dict[tuple[tuple[str, str], str], tuple[float, float]] = {}   # (symbol, bruger|"") → (until, monotont udløb)
        self._background: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------- fælles tjek

    def _config(self, drawing_id: str, element: str, op: str) -> dict[str, Any]:
        if self.runtime.drawings.is_disabled(drawing_id):
            raise ServiceError(409, "Tegningen er deaktiveret — den er offline og kan ikke betjenes")
        row = self.db.get_symbol_config(drawing_id, element)
        if row is None:
            raise ServiceError(404, f"'{element}' er ikke et konfigureret symbol")
        cfg = row["config"]
        if cfg.get("passive"):   # v2.8.0: kun visning — afvises her, så det også gælder direkte kald til API'et
            raise ServiceError(409, f"'{element}' er sat op som kun visning — det kan ikke betjenes")
        if cfg.get("op") != op:
            what = {"positions": "positioner", "pulse": "trykknap", "entry": "setpunkt", "view": "kun visning"}
            raise ServiceError(409, f"Symbolet er sat op som {what.get(cfg.get('op'), cfg.get('op'))} — ikke {what[op]}")
        if self.runtime.symbols.get((drawing_id, element)) is None:
            self.runtime.reload()
            if self.runtime.symbols.get((drawing_id, element)) is None:
                raise ServiceError(409, f"'{element}' findes ikke i den aktive version af tegningen")
        return cfg

    def _blocked(self, cfg: dict[str, Any], quality: bool = True) -> None:
        """Prototypens `blockedMsg`: fejl/låst-tag aktivt eller ukendt, eller komm.fejl på kommando-tags.
        `quality=False` (trykknap/puls): kommando-tagsenes læsekvalitet kræves ikke — en puls som "nulstil fejl" skal kunne
        gives, også når læsningen er dårlig. Fejl/låst-tagget og PLC'ens egen afvisning gælder stadig."""
        fault = cfg.get("fault")
        if fault:
            lv = self.cache.get(fault)
            if lv.quality != "good" or lv.value is None:
                raise ServiceError(409, f"Betjening er blokeret — {fault} (fejl/låst) er ukendt")
            if bool(lv.value):
                raise ServiceError(409, f"Betjening er blokeret — {fault} er aktiv")
        for s in cfg.get("signals", []) if quality else []:
            if s.get("tag") and self.cache.get(s["tag"]).quality != "good":
                raise ServiceError(503, f"Ingen forbindelse til {s['tag']} — intet er skrevet")

    def _remote_gate(self, cfg: dict[str, Any], extra: tuple[str, ...] = ()) -> None:
        """NY-12: lokal/fjern-spærring — afvis (423) før kode, forventning og skriveplan, hvis en PLC, symbolet skriver til, er spærret.
        Selve skrivningerne tjekkes igen i `OperateService._prepare` (en spærring sat midt i en plan stopper resten)."""
        self.operate.check_remote([s["tag"] for s in cfg.get("signals", []) if s.get("tag")] + list(extra))

    def _mode_now(self, info: dict[str, Any]) -> str:
        """Driftsarten lige nu: 'auto', 'manual' eller 'unknown'. En værdi er kun frisk, når kvaliteten er god og `ts` er nyere end
        max(3 × langsom polling, 3 × ekstern polling, 10 s). NB: `ts` opdateres, hver gang pollingen udgiver tagget (også uændret) —
        grænsen måler altså, om runtimen stadig udgiver værdien, ikke hvor gammel selve prøven i PLC'en er. Et tag der ikke længere
        polles, må ikke blive stående som "manuel"."""
        lv = self.cache.get(info["read"])
        st = self.operate.manager.settings
        max_age = max(3 * float(st.poll_slow_s), 3 * float(st.poll_ext_s), 10.0)
        return mode_of(info, lv.value, lv.quality, time.time() - lv.ts if lv.ts > 0 else None, max_age)

    def _mode_gate(self, cfg: dict[str, Any]) -> None:
        """NY-7: positionsskift er manuel betjening. Står udstyret i auto (eller kendes driftsarten ikke), afvises før noget
        skrives. Symboler uden driftsart påvirkes ikke. Skift af driftsart selv (`operate_mode`) går aldrig gennem denne kontrol.
        Et ekstra lag: det egentlige interlock hører hjemme i PLC'en."""
        info = mode_info(cfg)
        if info is None:
            return
        mode = self._mode_now(info)
        if mode == "auto":
            raise ServiceError(409, "Udstyret kører i auto — skift til manuel først. Intet er skrevet")
        if mode == "unknown":
            raise ServiceError(503, f"Driftsarten kan ikke aflæses ({info['read']} har ikke en frisk værdi) — "
                                    "skift til manuel kan ikke kontrolleres. Intet er skrevet")

    def _lock(self, key: tuple[str, str]) -> asyncio.Lock:
        lock = self._locks.setdefault(key, asyncio.Lock())
        if lock.locked():
            raise ServiceError(409, "Symbolet betjenes allerede — prøv igen om et øjeblik")
        return lock

    def _record(self, actor: CurrentUser, ip: str, action: str, key: tuple[str, str], detail: dict[str, Any],
                error: ServiceError | None = None, attempt: int | None = None, result: str | None = None) -> None:
        """Audit. `attempt`: posten skrevet før første PLC-kald (BET-6) får udfaldet. Ukendt udfald (504) → uncertain."""
        if result is None:
            result = (UNCERTAIN if error.status == UNCERTAIN_STATUS else REJECTED if error.status == LOCKED_STATUS else "error"
                      ) if error else "ok"
        message = error.message if error else ""
        if attempt is not None:
            self.audit.finish(attempt, actor.username, ip, action, f"{key[0]}#{key[1]}", detail, result, message)
        else:
            self.audit.record(actor.username, ip, action, f"{key[0]}#{key[1]}", detail, result, message)

    # ------------------------------------------------------------- nøglelås

    @staticmethod
    def _pin_key(key: tuple[str, str]) -> str:
        return f"pinlock.{key[0]}.{key[1]}"

    def _pin_state(self, key: tuple[str, str]) -> dict[str, Any]:
        try:
            state = json.loads(self.db.get_setting(self._pin_key(key)) or "{}")
        except ValueError:
            state = {}
        if not isinstance(state, dict):
            state = {}
        state.setdefault("sym", {})
        state.setdefault("users", {})
        return state

    def reset_pin_fails(self, drawing_id: str, element: str) -> None:
        """Ny eller fjernet kode: spærringer og fejltællere for symbolet gælder ikke længere."""
        with self._pin_guard:
            self.db.set_setting(self._pin_key((drawing_id, element)), None)
            for k in [k for k in self._pin_mono if k[0] == (drawing_id, element)]:
                del self._pin_mono[k]

    @staticmethod
    def _bump(entry: dict[str, Any], limit: int, now: float) -> float:
        """Tæl en fejl; ved `limit` spærres med stigende tid. → spærretid i sekunder (0 = ikke spærret nu)."""
        entry["count"] = int(entry.get("count", 0)) + 1
        if entry["count"] < limit:
            return 0.0
        level = int(entry.get("level", 0))
        lock_s = PIN_LOCK_STEPS[min(level, len(PIN_LOCK_STEPS) - 1)]
        entry.update(count=0, level=level + 1, until=now + lock_s, lock_s=lock_s)
        return lock_s

    def _lock_left(self, key: tuple[str, str], who: str, entry: dict[str, Any]) -> float:
        """Resterende spærretid i sekunder (≤ 0 = ikke spærret). Målt på det monotone ur i processen, så et ur der stilles,
        hverken forkorter eller forlænger spærringen. Udløbet gemmes i databasen som vægur (`until`) og bruges kun, når
        processen første gang ser spærringen (efter en genstart): resten er højst den gemte spærretid (`lock_s`), så et
        ur, der er stillet tilbage, ikke kan give en spærring på timer eller dage."""
        until = float(entry.get("until", 0))
        if until <= 0:
            return 0.0
        mono = self._mono()
        if len(self._pin_mono) > PIN_MONO_MAX:
            # Ryd udløbne poster — kun dem, hvor BÅDE vægurets udløb og det monotone er passeret: en post slettet for tidligt
            # genberegnes fra vægurets rest, og et ur stillet tilbage ville så låse igen
            wall = time.time()
            for k in [k for k, v in self._pin_mono.items() if v[1] <= mono and v[0] < wall]:
                del self._pin_mono[k]
        cached = self._pin_mono.get((key, who))
        if cached is None or cached[0] != until:
            left = until - time.time()
            lock_s = float(entry.get("lock_s", PIN_LOCK_STEPS[-1]))
            cached = (until, mono + min(left, lock_s, PIN_LOCK_STEPS[-1]))
            self._pin_mono[(key, who)] = cached
        return cached[1] - mono

    def _check_pin(self, actor: CurrentUser, ip: str, key: tuple[str, str], pin: str | None, label: str) -> None:
        now = time.time()
        with self._pin_guard:
            state = self._pin_state(key)
            user_left = self._lock_left(key, actor.username, state["users"].get(actor.username, {}))
            sym_left = self._lock_left(key, "", state["sym"])
        left = max(user_left, sym_left)
        if left > 0:
            who = "symbolet (for mange forkerte koder i alt)" if sym_left >= user_left else "dig"
            raise ServiceError(429, f"For mange forkerte koder — betjening er spærret for {who} i {_fmt_wait(left)}")
        stored = self.db.get_symbol_pin_hash(*key)
        if stored is None:
            raise ServiceError(409, f"{label} er låst, og der er ingen kode — en tekniker skal sætte en kode")
        if not pin:
            raise ServiceError(403, f"{label} er låst — indtast koden")
        if not verify_password(pin, stored):
            with self._pin_guard:
                state = self._pin_state(key)          # læs igen: en anden bruger kan have fejlet imens
                mine = state["users"].setdefault(actor.username, {})
                user_lock = self._bump(mine, PIN_TRIES, now)
                sym_lock = self._bump(state["sym"], SYMBOL_TRIES, now)
                attempts = mine.get("count", 0)
                for who, entry, lock in ((actor.username, mine, user_lock), ("", state["sym"], sym_lock)):
                    if lock:   # ny spærring: det monotone udløb sættes straks (vægurets `until` er kun til genstart)
                        self._pin_mono[(key, who)] = (float(entry["until"]), self._mono() + lock)
                self.db.set_setting(self._pin_key(key), json.dumps(state))
            lock_s = max(user_lock, sym_lock)
            if lock_s:
                self._record(actor, ip, "symbol.pin_failed", key, {"locked_s": lock_s, "symbol_locked": bool(sym_lock)})
                log.warning("PIN for %s/%s: spærret i %.0f s efter forkerte koder (sidst: %s)", key[0], key[1], lock_s,
                            actor.username)
                raise ServiceError(429, f"Forkert kode — betjening af symbolet er spærret i {_fmt_wait(lock_s)}")
            self._record(actor, ip, "symbol.pin_failed", key, {"attempts": attempts})
            raise ServiceError(403, f"Forkert kode ({attempts} af {PIN_TRIES} forsøg)")
        with self._pin_guard:
            self.db.set_setting(self._pin_key(key), None)   # rigtig kode: alle tællere og niveauer nulstilles
            for k in [k for k in self._pin_mono if k[0] == key]:
                del self._pin_mono[k]
        self._record(actor, ip, "symbol.unlock", key, {"position": label})

    # ------------------------------------------------------------- betjening

    def plan(self, drawing_id: str, element: str, position: int) -> list[dict[str, Any]]:
        cfg = self._config(drawing_id, element, "positions")
        if not 0 <= position < len(cfg["positions"]):
            raise ServiceError(400, f"Positionen findes ikke (0–{len(cfg['positions']) - 1})")
        return write_plan(cfg, position, lambda t: self.cache.get(t).value if self.cache.get(t).quality == "good" else None)

    def _check_expected(self, cfg: dict[str, Any], labels: list[str], key: tuple[str, str], st: Any, expected: int,
                        position: int, actor: CurrentUser, detail: dict[str, Any]) -> None:
        """Afvis (409), hvis `expected` hverken er den viste position eller en FRISK sidst valgt position. En forældet
        `chosen` (PLC'en har selv flyttet sig siden) må ikke give et match — så kunne en bekræftelse gå mod en anden position
        end den, operatøren så."""
        shown = st.pos if st else None
        in_range = 0 <= expected < len(labels)
        detail["expected"] = labels[expected] if in_range else expected
        ch = self.runtime.chosen.get(key)
        chosen = ch["chosen"] if ch else None
        fresh = ch is not None and chosen is not None and (
            (st is not None and st.state == "pending")
            or time.time() - float(ch["chosen_at"]) < max(float(cfg.get("validate_s", 5)), CHOSEN_FRESH_S))
        # Har PLC'en selv forladt både udgangspositionen og valget (X → Y), er valget ikke længere "den nuværende"
        fresh = fresh and self.runtime.chosen_is_current(key, st.remote if st else None)
        if expected == shown or (fresh and expected == chosen):
            return
        detail["actual"] = labels[shown] if shown is not None else None
        now_txt = f'"{labels[shown]}"' if shown is not None else "ukendt"
        seen_txt = f'"{labels[expected]}"' if in_range else str(expected)
        log.warning("Symbol %s#%s: skift til %s afvist — operatøren regnede med %s, serveren har %s (bruger %s)",
                    key[0], key[1], labels[position], seen_txt, now_txt, actor.username)
        raise ServiceError(409, f"Positionen er ændret til {now_txt}, siden du åbnede dialogen (du så {seen_txt}) "
                                "— tjek og prøv igen. Intet er skrevet")

    def _between(self, cfg: dict[str, Any], key: tuple[str, str], remote: int | None, position: int) -> set[int]:
        """Positioner PLC'en må passere på vejen til `position` (fra `remote`). Ved hurtige tryk, før det forrige valg er nået,
        regnes også det forrige valgs vej og selve valget med."""
        out = positions_between(cfg, remote, position)
        prev, rec = self.runtime.chosen.get(key), self.runtime.chosen_from.get(key)
        if (prev is not None and rec is not None and rec["between"] is not None and not rec["reached"]
                and rec["at"] == prev["chosen_at"] and prev["chosen"] is not None
                and time.time() - float(prev["chosen_at"]) < max(float(cfg.get("validate_s", 5)), CHOSEN_FRESH_S)):
            out |= set(rec["between"]) | {int(prev["chosen"])}
        return out

    async def operate_position(self, actor: CurrentUser, ip: str, drawing_id: str, element: str, position: int,
                               pin: str | None = None, expected: int | None = None) -> dict[str, Any]:
        """`expected`: positionen klienten regnede med som den nuværende (BET-2). Accepteres, hvis den er symbolets viste
        position ELLER den sidst valgte, når valget er friskt (så hurtige tryk, der tæller videre fra den bestilte position,
        før PLC'en har meldt tilbage, stadig virker). Ellers 409 uden at skrive noget. Uden `expected` (ældre klient) ingen
        kontrol, men logget. Kontrollen (og nøglelåsen) sker UNDER symbolets lås med tilstanden læst på ny, så et samtidigt
        skift aldrig kan gå forbi en forældet forventning."""
        key = (drawing_id, element)
        detail: dict[str, Any] = {"to": position}
        try:
            cfg = self._config(drawing_id, element, "positions")
            labels = [p["label"] for p in cfg["positions"]]
            if not 0 <= position < len(labels):
                raise ServiceError(400, f"Positionen findes ikke (0–{len(labels) - 1})")
            detail["position"] = labels[position]
            self._remote_gate(cfg)
            lock = self._lock(key)
        except ServiceError as exc:
            self._record(actor, ip, "symbol.operate", key, detail, exc)
            raise
        async with lock:
            try:
                st = self.runtime.state(drawing_id, element)       # læst under låsen: et skift lige gennemført er med
                shown = st.pos if st else None
                if shown is not None:
                    detail["from"] = labels[shown]
                self._mode_gate(cfg)                               # NY-7: auto → 409 før kode og forventning tælles
                if expected is not None:
                    self._check_expected(cfg, labels, key, st, expected, position, actor, detail)
                else:
                    detail["expected_missing"] = True
                    log.info("Symbol %s#%s: skift uden 'expected' (ældre klient eller ukendt position, bruger %s)",
                             drawing_id, element, actor.username)
                if needs_pin(cfg, shown, position):
                    locked = (cfg.get("lock") or {}).get("positions") or []
                    target_locked = position < len(locked) and locked[position]
                    label = f'"{labels[position]}"' if target_locked or shown is None else f'"{labels[shown]}"'
                    detail["pin"] = True
                    await asyncio.to_thread(self._check_pin, actor, ip, key, pin, label)   # scrypt i en tråd (G1)
                self._blocked(cfg)
                # Igen lige før skrivningen: driftsarten kan være skiftet, mens koden blev tjekket (scrypt), eller af et andet
                # symbol, der deler driftsart-tag (hvert symbol har sin egen lås)
                self._mode_gate(cfg)
            except ServiceError as exc:
                self._record(actor, ip, "symbol.operate", key, detail, exc)
                raise
            plan = write_plan(cfg, position, lambda t: self.cache.get(t).value)
            done: list[dict[str, Any]] = []
            uncertain: list[str] = []   # intet svar (timeout): PLC'en kan have udført skrivningen
            detail["plan"] = [w["tag"] for w in plan]
            attempt = self.audit.begin(actor.username, ip, "symbol.operate", f"{key[0]}#{key[1]}",
                                       detail) if plan else None
            try:
                for w in (x for x in plan if not x["pulse"]):
                    try:
                        written = await self.operate.write_value(w["tag"], w["value"])
                    except ServiceError as exc:
                        if exc.status == UNCERTAIN_STATUS:
                            uncertain.append(w["tag"])
                        raise
                    done.append({"tag": w["tag"], "value": written})
                pulses = [w for w in plan if w["pulse"]]
                if pulses:
                    # Pulserne kører som selvstændige opgaver: hvileværdien skrives også hvis requesten afbrydes
                    tasks = [asyncio.ensure_future(self.operate.pulse_value(w["tag"], w["value"], w["rest"], int(w["ms"])))
                             for w in pulses]
                    for t in tasks:
                        self._background.add(t)
                        t.add_done_callback(self._background.discard)
                    results = await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
                    first: ServiceError | None = None
                    for w, res in zip(pulses, results):   # hver puls for sig: en fejl i én skjuler ikke de andres udfald
                        if isinstance(res, ServiceError):
                            if res.status == UNCERTAIN_STATUS:
                                uncertain.append(w["tag"])
                            first = first or res
                        elif isinstance(res, BaseException):
                            uncertain.append(w["tag"])   # uventet fejl under pulsen: udfaldet er ukendt
                            first = first or ServiceError(UNCERTAIN_STATUS, f"Puls på {w['tag']}: {res}")
                        else:
                            done.append({"tag": w["tag"], "value": w["value"], "pulse_ms": w["ms"], "rest": w["rest"]})
                    if first is not None:
                        raise first
            except ServiceError as exc:
                missing = [w["tag"] for w in plan if w["tag"] not in {d["tag"] for d in done} | set(uncertain)]
                detail.update(writes=done, uncertain=uncertain, not_written=missing)
                msg = (f"{exc.message}. Skrevet: {', '.join(d['tag'] for d in done) or 'intet'}; "
                       + (f"usikkert (intet svar fra PLC'en): {', '.join(uncertain)}; " if uncertain else "")
                       + f"ikke skrevet: {', '.join(missing) or 'intet'}. Kontrollér symbolet.")
                err = ServiceError(exc.status, msg, {"writes": done, "uncertain": uncertain, "not_written": missing})
                self._record(actor, ip, "symbol.operate", key, detail, err, attempt=attempt,
                             result=UNCERTAIN if uncertain else REJECTED if exc.status == LOCKED_STATUS and not done else "error")
                log.warning("Symbol %s#%s: skift til %s stoppet efter %d skrivning(er): %s", drawing_id, element,
                            labels[position], len(done), exc.message)
                raise err from exc
            except asyncio.CancelledError:
                detail.update(writes=done, uncertain=uncertain)
                self._record(actor, ip, "symbol.operate", key, detail, attempt=attempt, result=UNCERTAIN)
                raise
            except Exception as exc:   # forsøget må aldrig stå åbent til næste opstart
                detail.update(writes=done, uncertain=uncertain, internal_error=str(exc))
                self._record(actor, ip, "symbol.operate", key, detail, attempt=attempt, result=UNCERTAIN)
                raise
            detail["writes"] = done
            # Udfaldet registreres FØR runtimens tilstand opdateres: fejler det, er skrivningerne stadig korrekt sporet
            self._record(actor, ip, "symbol.operate", key, detail, attempt=attempt)
            self.runtime.set_chosen(key, position, actor.username,
                                    between=self._between(cfg, key, st.remote if st else None, position))
            self.runtime.evaluate(flow=False)     # (flowet beregnes af runtimens løkke, i en tråd)
        log.info("Symbol %s#%s: %s valgt af %s (%d skrivning(er))", drawing_id, element, labels[position],
                 actor.username, len(done))
        st = self.runtime.state(drawing_id, element)
        return {"element": element, "position": position, "label": labels[position], "writes": done,
                "state": st.state if st else "unknown"}

    async def pulse(self, actor: CurrentUser, ip: str, drawing_id: str, element: str) -> dict[str, Any]:
        key = (drawing_id, element)
        try:
            cfg = self._config(drawing_id, element, "pulse")
            self._remote_gate(cfg)
            self._blocked(cfg, quality=False)
            lock = self._lock(key)
        except ServiceError as exc:
            self._record(actor, ip, "symbol.pulse", key, {}, exc)
            raise
        async with lock:
            tag = cfg["signals"][0]["tag"]
            result = await self.operate.pulse(actor, ip, tag, int(cfg.get("pulse_ms", 500)))
        return {"element": element, **result}

    async def entry(self, actor: CurrentUser, ip: str, drawing_id: str, element: str, value: Any) -> dict[str, Any]:
        key = (drawing_id, element)
        try:
            cfg = self._config(drawing_id, element, "entry")
            self._remote_gate(cfg)
            self._blocked(cfg)
            lock = self._lock(key)
        except ServiceError as exc:
            self._record(actor, ip, "symbol.entry", key, {"requested": value}, exc)
            raise
        async with lock:
            result = await self.operate.write(actor, ip, cfg["signals"][0]["tag"], value, action="symbol.entry")
        return {"element": element, **result}

    async def operate_mode(self, actor: CurrentUser, ip: str, drawing_id: str, element: str, mode: str,
                           pin: str | None = None, expected: str | None = None) -> dict[str, Any]:
        """NY-7: skift driftsart (`auto`/`manual`) ved at skrive symbolets driftsart-signal. Kræver rollen operatør og tegningens
        adgang. Driftsarten selv og fejl/låst-tagget blokerer aldrig skiftet (ellers kunne udstyret blive stående i auto uden udvej).

        Nøglelåsen gælder dog: har symbolet "kode for at forlade", og den VISTE position er låst, kræves koden (samme kontrol,
        tæller og spærring som et positionsskift — beslutning NY-7). Ellers kunne driftsskiftet omgå en låst position.

        `expected`: driftsarten klienten så ('auto'/'manual'); afviger den aflæste (BET-2-mønstret), afvises med 409 uden at skrive.
        Uden `expected` (eller når klienten så 'ukendt') ingen kontrol. Auditeres som `symbol.mode` på tegning#element med
        fra-/til-driftsart; selve tag-skrivningen står som `symbol.mode_write` på kommando-tagget."""
        key = (drawing_id, element)
        detail: dict[str, Any] = {"to": mode}
        try:
            if mode not in ("auto", "manual"):
                raise ServiceError(400, "Driftsarten skal være 'auto' eller 'manual'")
            if expected not in (None, "auto", "manual"):
                raise ServiceError(400, "Forventet driftsart skal være 'auto' eller 'manual'")
            cfg = self._config(drawing_id, element, "positions")
            info = mode_info(cfg)
            if info is None:
                raise ServiceError(409, f"'{element}' har ingen driftsart sat op")
            detail["tag"] = info["write"]
            self._remote_gate(cfg, (info["write"],))
            lock = self._lock(key)
        except ServiceError as exc:
            self._record(actor, ip, "symbol.mode", key, detail, exc)
            raise
        async with lock:
            try:
                now_mode = self._mode_now(info)          # læst under låsen
                detail["from"] = now_mode
                if expected is not None:
                    detail["expected"] = expected
                    if now_mode != expected:
                        txt = {"auto": "auto", "manual": "manuel", "unknown": "ukendt"}
                        raise ServiceError(409, f"Driftsarten er ændret til {txt[now_mode]}, siden du åbnede dialogen "
                                                f"(du så {txt[expected]}) — tjek og prøv igen. Intet er skrevet")
                st = self.runtime.state(drawing_id, element)
                shown = st.pos if st else None
                if needs_pin_mode(cfg, shown):
                    labels = [p["label"] for p in cfg["positions"]]
                    detail["pin"] = True
                    label = f'"{labels[shown]}"' if shown is not None else "Symbolet (den viste position er ukendt)"
                    await asyncio.to_thread(self._check_pin, actor, ip, key, pin, label)
                value = 1 if (mode == "auto") == info["auto_high"] else 0
                result = await self.operate.write(actor, ip, info["write"], value, action="symbol.mode_write")
            except ServiceError as exc:
                self._record(actor, ip, "symbol.mode", key, detail, exc)
                raise
            except asyncio.CancelledError:   # afbrudt midt i skiftet: udfaldet er ukendt (som ved positionsskift)
                self._record(actor, ip, "symbol.mode", key, detail, result=UNCERTAIN)
                raise
            except Exception as exc:
                detail["internal_error"] = str(exc)
                self._record(actor, ip, "symbol.mode", key, detail, result=UNCERTAIN)
                raise
        detail["written"] = result.get("written")
        if result.get("warning"):
            detail["warning"] = result["warning"]
        self._record(actor, ip, "symbol.mode", key, detail)
        log.info("Symbol %s#%s: driftsart %s → %s valgt af %s", drawing_id, element, now_mode, mode, actor.username)
        return {"element": element, "mode": mode, **result}

    def accept(self, actor: CurrentUser, ip: str, drawing_id: str, element: str) -> dict[str, Any]:
        """Kvittér en afvigelse ved at acceptere PLC'ens position (der skrives intet til PLC'en)."""
        key = (drawing_id, element)
        cfg = self._config(drawing_id, element, "positions")
        st = self.runtime.state(drawing_id, element)
        if st is None or st.state != "mismatch" or st.remote is None:
            exc = ServiceError(409, "Der er ingen afvigelse at acceptere")
            self._record(actor, ip, "symbol.accept", key, {}, exc)
            raise exc
        labels = [p["label"] for p in cfg["positions"]]
        self.runtime.set_chosen(key, st.remote, f"accepteret af {actor.username}",
                                time.time() - float(cfg.get("validate_s", 5)))
        self.runtime.evaluate(flow=False)     # (flowet beregnes af runtimens løkke, i en tråd)
        self._record(actor, ip, "symbol.accept", key, {"from": labels[st.pos] if st.pos is not None else None,
                                                       "accepted": labels[st.remote]})
        return {"element": element, "position": st.remote, "label": labels[st.remote]}
