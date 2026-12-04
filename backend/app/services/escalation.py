"""Eskalering af notifikationer for ikke-kvitterede alarme (NY-4, ISA-18.2/EEMUA 191: en alarm ingen reagerer på skal videre).

Regler (opsætningen ligger i notifikationernes konfiguration, `escalation`, og redigeres kun af admin):
- Kun alarme i tilstanden `active_unack` eskaleres. Kvittering, ophør (`rtn_unack`) og udsættelse (alarmen forlader tilstanden) stopper
  eskaleringen straks — hvert tick ser på den aktuelle tilstand, ikke på hændelser. En forværring (H -> HH) giver en ny forekomst
  (`raised_at` nulstilles) og dermed et nyt forløb. Alarmer under minimumsprioriteten for notifikationer, og `sys:notify`, eskaleres ikke.
- Trin n forfalder `delay_min` minutter efter trin n-1 (trin 1: efter alarmen blev rejst). Mangler `delay_min`, bruges tagets
  `alarm_response_min` (ISA-18.2 svartid), ellers `default_delay_min`. Valgfri gentagelse af sidste trin hver `repeat_min` minut.
- Forfalder flere trin/gentagelser for samme alarm på én gang (nedetid, ny opsætning, ur-spring), sendes kun det HØJESTE; de lavere
  reserveres uden afsendelse (status `skipped`, tæller ikke i loftet).
- Idempotens: (alarmnøgle, `raised_at`, trin) reserveres i tabellen `alarm_escalations` FØR afsendelsen. Genstart og dobbelte tick
  sender derfor aldrig et lykkedes trin to gange. Mislykkes afsendelsen (efter notifikationernes egne forsøg igen), markeres trinnet
  `failed` og prøves igen, højst `MAX_ATTEMPTS` gange og højst hvert `RETRY_AFTER_S`, så længe alarmen er ukvitteret.
- Alarmflod: trin der forfalder i samme tick sendes som ÉN besked pr. trin (højst 20 alarmer vist). Loftet `max_per_hour` tælles på
  et eget sendelog (`escalation_sends`, beskåret efter 1 time) og gælder alle beskeder (trin, gentagelser og "ophørt"); det kan
  hverken nulstilles af kvittering, udsættelse eller flappende alarmer. Forfaldne trin ud over loftet venter (reserveres ikke).
- Valgfrit (`on_clear`): når en eskaleret alarm går væk, sendes en "ophørt"-besked til dem, trinnene faktisk blev sendt til (modtagerne
  gemmes i rækken ved reservationen, så senere ændringer i opsætningen ikke ændrer hvem der får den).
- Afsendelserne kører som egne opgaver, så én død kanal ikke holder andre trin tilbage; de annulleres ved nedlukning (rækken markeres
  mislykket og auditeres som "afbrudt", så den prøves igen efter genstart).
- Alle afsendelser går gennem `NotificationService.deliver` (samme kanaler, forsøg igen, tællere og hemmelighedsværn); intet nyt netværkskald.
- Audit og log indeholder aldrig e-mailadresser (kun antal og domæner) og aldrig hemmeligheder.

Der findes ingen vedligeholds-/undertrykkelsestilstand for alarme i SCADA i dag; når den indføres, skal `_candidates` udelade de undertrykte.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any, Awaitable, Callable, Mapping

from ..logthrottle import log_throttle
from ..storage.db import Database
from .alarms import AlarmService
from .audit import AuditService
from .notifier import MAX_PER_MESSAGE, NEVER_NOTIFY, PRIORITY_RANK, NotificationService

log = logging.getLogger(__name__)

TICK_S = 10.0
CLEAR_KEEP_S = 86_400.0          # en ophørt-besked, der ikke kunne sendes (eskalering slået fra), glemmes efter et døgn
RATIONALE_KINDS = ("state", "high", "low")   # kun tag-alarmer har en svartid (som Alarmer-siden)
MAX_ATTEMPTS = 3                 # et mislykket trin sendes højst så mange gange i alt
RETRY_AFTER_S = 300.0            # og højst én gang pr. 5 min
MAX_INFLIGHT = 20                # samtidige afsendelser (en død kanal ophober ikke ubegrænset mange)
CAP_WINDOW_S = 3600.0
FAIL_STREAK_PROBLEM = 3          # så mange mislykkede beskeder i træk giver en problemmelding (Status)

Due = list[tuple[dict[str, Any], list[int]]]      # [(alarm, lavere trin der springes over)]


def _domains(recipients: list[str]) -> list[str]:
    return sorted({r.rpartition("@")[2].lower() for r in recipients})


class EscalationService:
    def __init__(self, db: Database, alarms: AlarmService, notifier: NotificationService, audit: AuditService | None = None, *,
                 tick_s: float = TICK_S, clock: Callable[[], float] = time.time) -> None:
        self.db = db
        self.alarms = alarms
        self.notifier = notifier
        self.audit = audit
        self.tick_s = tick_s
        self.clock = clock
        self.stats = {"alarms": 0, "messages": 0, "failed": 0, "deferred": 0, "clears": 0, "cancelled": 0, "stopped": 0}
        self.recent: deque[dict[str, Any]] = deque(maxlen=20)
        self.waiting = 0            # aktive, ukvitterede alarme med et trin tilbage (sidste tick)
        self.fail_streak = 0
        self.last_error = ""
        self.last_deferred: float | None = None
        self.cap = 0                # loftet fra sidste tick (til problemmeldingen)
        self._inflight: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------- tidsplan

    @staticmethod
    def _response_min(tag: Mapping[str, Any] | None, kind: str) -> int | None:
        v = (tag or {}).get("alarm_response_min") if kind in RATIONALE_KINDS else None
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else None   # 0/tom = ikke sat

    def schedule(self, row: dict[str, Any], esc: dict[str, Any], by_name: Mapping[str, Any]) -> list[tuple[int, float, dict[str, Any]]]:
        """[(trinnummer, sekunder efter `raised_at`, trinnet)] — trinene og evt. gentagelser af det sidste."""
        steps = esc["steps"]
        if not steps:
            return []
        fallback = self._response_min(by_name.get(row["tag"]) if row.get("tag") else None, row.get("kind", "")) or esc["default_delay_min"]
        out: list[tuple[int, float, dict[str, Any]]] = []
        t = 0.0
        for st in steps:
            t += (st["delay_min"] if st["delay_min"] is not None else fallback) * 60.0
            out.append((len(out) + 1, t, st))
        if esc["repeat_min"] > 0:
            for _ in range(esc["repeat_max"]):
                t += esc["repeat_min"] * 60.0
                out.append((len(out) + 1, t, steps[-1]))
        return out

    def _candidates(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        rank = PRIORITY_RANK[cfg["min_priority"]]
        return [a for a in list(self.alarms.state.values())
                if a["state"] == "active_unack" and PRIORITY_RANK.get(a["priority"], 9) <= rank
                and not any(a["key"].startswith(p) for p in NEVER_NOTIFY)]

    # ------------------------------------------------------------- hændelser

    def on_alarm_event(self, row: dict[str, Any], event: str, now: float) -> None:
        """Alarmmotorens lytter: ophører en alarm, der er eskaleret, bliver den mærket til en "ophørt"-besked (kun med `on_clear`)."""
        if event != "clear":
            return
        cfg = self.notifier.config()
        if not (cfg["enabled"] and cfg["escalation"]["enabled"] and cfg["escalation"]["on_clear"]):
            return
        info = json.dumps({k: row.get(k, "") for k in ("tag", "plc", "kind", "level", "priority", "message")} | {"time": now})
        self.db.mark_escalation_cleared(row["key"], row["raised_at"], info)

    # ------------------------------------------------------------- tick

    def _spawn(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        async def safe() -> None:
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception:
                log_throttle.error("escalation.send", "Afsendelse af eskalering fejlede uventet", exc_info=True, logger=log)
        task = asyncio.create_task(safe())
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        return task

    async def tick(self, now: float | None = None, *, wait: bool = True) -> None:
        """Ét gennemløb. `wait`: afvent afsendelserne (tests); driften lader dem køre videre som egne opgaver."""
        now = self.clock() if now is None else now
        cfg = self.notifier.config()
        esc = cfg["escalation"]
        self.cap = esc["max_per_hour"]
        if not (cfg["enabled"] and esc["enabled"] and esc["steps"]):
            self.waiting = 0
            return
        self.db.prune_escalation_sends(now - CAP_WINDOW_S)
        rows = self.db.list_escalations()
        have = {(r["key"], r["raised_at"], r["step"]): r for r in rows}
        by_name = self.db.catalog().by_name
        due: dict[int, tuple[dict[str, Any], Due]] = {}
        waiting = 0
        for a in self._candidates(cfg):
            cand: list[tuple[int, dict[str, Any]]] = []
            pending = False
            for n, offset, st in self.schedule(a, esc, by_name):
                r = have.get((a["key"], a["raised_at"], n))
                if r is not None and r["status"] != "failed":
                    continue                                  # sendt eller sprunget over
                if r is not None and r["attempts"] >= MAX_ATTEMPTS:
                    continue                                  # opgivet
                if a["raised_at"] + offset <= now and (r is None or now - r["sent_at"] >= RETRY_AFTER_S):
                    cand.append((n, st))
                else:
                    pending = True
            if cand:
                top, st = max(cand, key=lambda c: c[0])
                due.setdefault(top, (st, []))[1].append((a, [n for n, _ in cand if n != top]))
            waiting += bool(cand) or pending
        self.waiting = waiting
        tasks = [self._spawn(self._send_step(n, st, items, esc, now)) for n, (st, items) in sorted(due.items())]
        tasks += [self._spawn(self._send_clear_group(webhook, list(recipients), events, esc, now))
                  for (webhook, recipients), events in self._clear_groups(esc, rows).items()]
        if wait and tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._cleanup(now)

    def _blocked(self, esc: dict[str, Any], now: float, what: int) -> bool:
        """Loftet pr. time eller for mange afsendelser undervejs: intet reserveres, og forsøget gentages ved næste tick."""
        if len(self._inflight) >= MAX_INFLIGHT or self.db.count_escalation_sends(now - CAP_WINDOW_S) >= esc["max_per_hour"]:
            self.stats["deferred"] += 1       # tælles pr. tick, hvor loftet holder afsendelser tilbage
            self.last_deferred = now
            log_throttle.error("escalation.cap", "Eskalering udsat: loftet på %d beskeder pr. time er nået (eller for mange afsendelser undervejs) "
                               "— %d alarm(er) venter", esc["max_per_hour"], what, logger=log)
            return True
        return False

    def _still_unacked(self, event: dict[str, Any]) -> bool:
        """`keep` til afsendelsen (før hvert forsøg, også de forsinkede): en "ikke kvitteret"-hændelse sendes kun, mens alarmen stadig er
        ukvitteret og samme forekomst. Andre hændelser (ophørt) filtreres ikke."""
        if event["event"] != "escalate":
            return True
        cur = self.alarms.state.get(event["key"])
        return cur is not None and cur["state"] == "active_unack" and cur["raised_at"] == event["raised_at"]

    async def _send_step(self, n: int, step: dict[str, Any], items: Due, esc: dict[str, Any], now: float) -> None:
        # (alarmen kan være kvitteret, ophørt eller udsat, siden tickets oversigt blev lavet)
        items = [(a, lower) for a, lower in items
                 if (cur := self.alarms.state.get(a["key"])) is not None and cur["state"] == "active_unack" and cur["raised_at"] == a["raised_at"]]
        if not items or self._blocked(esc, now, len(items)):
            return
        batch_id = f"{int(now * 1000)}-{n}"
        targets = json.dumps({"webhook": step["webhook"], "recipients": step["recipients"]})
        wanted = tuple(c for c, use in (("webhook", step["webhook"]), ("email", bool(step["recipients"]))) if use)
        # alarme -> de kanaler, trinnet endnu ikke er leveret til (et genforsøg efter en delvis fejl sender kun til de manglende)
        by_need: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for a, lower in items:
            if (self.db.claim_escalation(a["key"], a["raised_at"], n, now, batch_id, targets)
                    or self.db.claim_escalation_retry(a["key"], a["raised_at"], n, now, batch_id, targets, MAX_ATTEMPTS, RETRY_AFTER_S)):
                for k in lower:
                    self.db.skip_escalation(a["key"], a["raised_at"], k, now)
                done = self.db.escalation_done(a["key"], a["raised_at"], n)
                by_need.setdefault(tuple(c for c in wanted if c not in done), []).append(a)
        for need, group in by_need.items():
            if not need:                                    # (opsætningen er ændret, så alt allerede er leveret)
                for a in group:
                    self.db.finish_escalation(a["key"], a["raised_at"], n, [], "sent")
                continue
            by_key = {a["key"]: a for a in group}
            self.db.record_escalation_send(now, batch_id)
            events = [{"event": "escalate", "time": now, "key": a["key"], "raised_at": a["raised_at"], "tag": a["tag"], "plc": a["plc"],
                       "kind": a.get("kind", ""), "level": a["level"], "priority": a["priority"], "message": a["message"], "step": n,
                       "repeat": n > len(esc["steps"]), "unacked_min": int((now - a["raised_at"]) // 60)} for a in group]

            def settle(outcome: dict[str, tuple[list[str], str]], by_key: dict[str, dict[str, Any]] = by_key) -> None:
                for key, (done, status) in outcome.items():
                    self.db.finish_escalation(key, by_key[key]["raised_at"], n, done, status)

            def delivered(channel: str, keys: list[str], by_key: dict[str, dict[str, Any]] = by_key) -> None:
                for key in keys:     # straks: en annullering eller et nedbrud må ikke få kanalen til at sende trinnet igen
                    if key in by_key:
                        self.db.add_escalation_done(key, by_key[key]["raised_at"], n, channel)

            await self._dispatch("alarm.escalation", events, step, need, now, n, settle, self._still_unacked, delivered)
            self.stats["alarms"] += len(events)

    async def _dispatch(self, action: str, events: list[dict[str, Any]], step: dict[str, Any], channels: tuple[str, ...], now: float, n: int,
                        settle: Callable[[dict[str, tuple[list[str], str]]], None], keep: Callable[[dict[str, Any]], bool] | None = None,
                        on_ok: Callable[[str, list[str]], None] | None = None) -> None:
        """Send, tæl, log og audit. `settle({nøgle: (leverede kanaler, status)})` gemmer udfaldet pr. alarm: sent (alt igennem), failed (noget
        mangler og prøves igen) eller skipped (alarmen blev kvitteret/væk under afsendelsen, så den ikke selv fik trinnet). Kanaler der er
        kommet igennem registreres straks (`on_ok`). Annulleres afsendelsen (nedlukning), markeres rækkerne mislykkede (de allerede leverede
        kanaler bevares) og auditeres som afbrudt."""
        target = events[0]["key"] if len(events) == 1 else f"{len(events)} alarmer"
        detail = {"step": n, "alarms": len(events), "keys": [e["key"] for e in events[:MAX_PER_MESSAGE]],
                  "recipient_count": len(step["recipients"]), "recipient_domains": _domains(step["recipients"]), "webhook": step["webhook"]}
        try:
            results, error = await self._deliver(events, step, channels, keep, on_ok)
        except asyncio.CancelledError:
            self.stats["cancelled"] += 1
            settle({e["key"]: ([], "failed") for e in events})
            self._audit(action, target, False, "afbrudt", {**detail, "channels": []})
            raise
        delivered = [ch for ch, r in results.items() if r["ok"]]
        ok = not error
        outcome: dict[str, tuple[list[str], str]] = {}
        for e in events:
            got = [ch for ch, r in results.items() if r["ok"] and e["key"] in r.get("keys", [])]
            if channels and all(ch in got for ch in channels):
                status = "sent"
            elif keep is not None and not keep(e):
                status = "skipped"       # alarmen blev kvitteret/væk undervejs og fik (helt eller delvist) ikke trinnet
            else:
                status = "failed"
            outcome[e["key"]] = (got, status)
        settle(outcome)
        if ok and not delivered:
            self.stats["stopped"] += 1
            log.warning("ESKALERING trin %d stoppet: alarmen blev kvitteret eller er væk, inden beskeden gik af sted", n)
            self._audit(action, target, True, "stoppet: ikke længere ukvitteret", {**detail, "channels": delivered})
            return
        self.stats["messages"] += 1
        if action == "alarm.escalation.clear":
            self.stats["clears"] += len(events)
        self.stats["failed"] += 0 if ok else 1
        self.fail_streak = 0 if ok else self.fail_streak + 1
        if not ok:
            self.last_error = error
        used = delivered or list(channels)
        self.recent.append({"ts": now, "step": n, "kind": "clear" if action.endswith(".clear") else "escalation", "alarms": len(events),
                            "channels": used, "ok": ok, "error": error})
        log.warning("ESKALERING %s: %d alarm(er) -> %s (%s)", f"trin {n}" if n else "ophørt", len(events), ", ".join(used) or "ingen kanal",
                    "sendt" if ok else f"FEJLEDE: {error}")
        self._audit(action, target, ok, error, {**detail, "channels": used})

    async def _deliver(self, events: list[dict[str, Any]], step: dict[str, Any], channels: tuple[str, ...],
                       keep: Callable[[dict[str, Any]], bool] | None,
                       on_ok: Callable[[str, list[str]], None] | None = None) -> tuple[dict[str, dict[str, Any]], str]:
        """→ (resultat pr. kanal, fejltekst — tom hvis alle kanaler kom igennem eller blev stoppet fordi alarmen var kvitteret)."""
        try:
            results = await self.notifier.deliver(events, channels=channels, recipients=step["recipients"] or None, escalation=True, keep=keep, on_channel_ok=on_ok)
        except asyncio.CancelledError:
            raise
        except Exception as exc:        # (kun typen: en fejltekst kan indeholde en adresse; detaljerne står i notifikationernes egen log)
            log_throttle.error("escalation.deliver", "Afsendelse af eskalering fejlede uventet", exc_info=True, logger=log)
            return {}, f"uventet fejl ({type(exc).__name__})"
        errors = [f"{ch}: {r['error']}" for ch, r in results.items() if not r["ok"] and not r.get("stopped")]
        missing = [ch for ch in channels if ch not in results]
        if missing:
            errors.append("kanal ikke slået til: " + ", ".join(missing))
        return results, "; ".join(errors)[:300]

    def _clear_groups(self, esc: dict[str, Any], rows: list[dict[str, Any]]) -> dict[tuple[bool, tuple[str, ...]], list[dict[str, Any]]]:
        """Alarmer, der er ophørt efter en eskalering, grupperet efter hvem de skal have besked: ({webhook, modtagere} -> hændelser).
        Modtagerne er dem, trinnene FAKTISK blev leveret til (kanalerne i rækkens `done`, adresserne gemt ved reservationen) — ikke dem et
        mislykket eller igangværende forsøg endnu ikke har nået. Uden en leveret kanal er der intet at sige, og mærket fjernes."""
        if not esc["on_clear"]:
            return {}
        inst: dict[tuple[str, float], list[dict[str, Any]]] = {}
        for r in rows:
            if r["cleared"] == 1 and r["info"]:
                inst.setdefault((r["key"], r["raised_at"]), []).append(r)
        groups: dict[tuple[bool, tuple[str, ...]], list[dict[str, Any]]] = {}
        for (key, raised_at), rs in inst.items():
            webhook, top = False, 0
            recipients: set[str] = set()
            for r in rs:
                delivered = json.loads(r["done"] or "[]")
                tg: dict[str, Any] = json.loads(r["targets"]) if r["targets"] else {"webhook": False, "recipients": []}
                if "webhook" in delivered and tg["webhook"]:
                    webhook = True
                if "email" in delivered:
                    recipients |= set(tg["recipients"])
                if delivered:
                    top = max(top, r["step"])
            if not webhook and not recipients:
                self.db.claim_escalation_clear(key, raised_at)
                continue
            event = {"event": "clear", "key": key, "raised_at": raised_at, "step": top, **json.loads(rs[0]["info"])}
            groups.setdefault((webhook, tuple(sorted(recipients, key=str.lower))), []).append(event)
        return groups

    async def _send_clear_group(self, webhook: bool, recipients: list[str], events: list[dict[str, Any]], esc: dict[str, Any], now: float) -> None:
        if not events or self._blocked(esc, now, len(events)):
            return
        claimed = [e for e in events if self.db.claim_escalation_clear(e["key"], e["raised_at"])]
        if not claimed:
            return
        self.db.record_escalation_send(now, f"{int(now * 1000)}-clear")
        out = [{k: v for k, v in e.items() if k != "raised_at"} for e in claimed]
        channels = tuple(c for c, use in (("webhook", webhook), ("email", bool(recipients))) if use)

        def settle(outcome: dict[str, tuple[list[str], str]]) -> None:      # en mislykket "ophørt"-besked er kun en oplysning: den tabes (meldt og talt)
            pass

        await self._dispatch("alarm.escalation.clear", out, {"webhook": webhook, "recipients": recipients}, channels, now, 0, settle)

    def _cleanup(self, now: float) -> None:
        """Rækker for forekomster, der ikke længere findes (kvitteret og væk, udsat, forværret), slettes — undtagen dem, der venter på en
        "ophørt"-besked. En række der har ventet over et døgn (eskalering slået fra), glemmes. Rækkerne læses igen her, så en "ophørt",
        der er markeret siden tickets start, ikke tabes. Loftet påvirkes ikke (det tælles på sendeloggen)."""
        live = {(a["key"], a["raised_at"]) for a in list(self.alarms.state.values())}
        seen: set[tuple[str, float]] = set()
        for r in self.db.list_escalations():
            inst = (r["key"], r["raised_at"])
            if inst in seen or inst in live:
                continue
            if r["cleared"] != 1 or now - r["sent_at"] > CLEAR_KEEP_S:
                seen.add(inst)
                self.db.delete_escalations(*inst)

    def _audit(self, action: str, target: str, ok: bool, error: str, detail: dict[str, Any]) -> None:
        if self.audit is not None:
            self.audit.record("system", "", action, target, detail, "ok" if ok else "error", error)

    # ------------------------------------------------------------- drift

    async def run(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.tick_s)
                try:
                    await self.tick(wait=False)
                    log_throttle.ok("escalation.tick", log, "Eskalering")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log_throttle.error("escalation.tick", "Fejl i eskaleringen", exc_info=True, logger=log)
        finally:
            tasks = list(self._inflight)
            for t in tasks:
                t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    def problem(self, now: float | None = None) -> str:
        """Til Status: tomt hvis alt er i orden, ellers hvorfor eskaleringen ikke når frem eller holdes tilbage."""
        now = self.clock() if now is None else now
        if self.fail_streak >= FAIL_STREAK_PROBLEM:
            return f"Eskaleringer kan ikke sendes ({self.fail_streak} i træk): {self.last_error}"
        if self.last_deferred is not None and now - self.last_deferred < CAP_WINDOW_S:
            return f"Eskaleringer holdes tilbage af loftet på {self.cap} beskeder pr. time — alarmer venter på besked"
        return ""

    def status(self) -> dict[str, Any]:
        """Til siden, Status og metrics: tællere siden start, ventende alarme og de seneste eskaleringer (nyeste først)."""
        return {**self.stats, "waiting": self.waiting, "problem": self.problem(), "recent": list(self.recent)[::-1]}
