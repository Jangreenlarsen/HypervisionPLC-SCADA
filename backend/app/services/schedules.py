"""Ugeprogrammer (lag 3): validering, opbevaring og afvikling.

Afvikling: hvert TICK_S sekund beregnes den ønskede værdi for hvert aktivt program. Ændrer den sig
(et skift, eller programmet er nyt/ændret), skrives den — men kun hvis PLC'en ikke allerede har den.
Mellem to skift røres tagget ikke, så en operatør kan overstyre manuelt indtil næste skift. Fejler en
skrivning (fx PLC nede), prøves igen efter RETRY_S, og fejlen vises på programmet.
Skrivning sker gennem OperateService: samme regler (skrivbar, min/max), tilbagelæsning og audit-log
(afsender "ugeprogram:<navn>").
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import date, datetime, timedelta
from typing import Any, List

from .auth import CurrentUser
from .clock import WAITING_STATES, Clock
from .errors import ServiceError
from .schedule_engine import DAY_NAMES, TZ, changes, desired, parse_hhmm, program_from, week_segments
from .tagsource import TagSourceError, parse_source
from .write_guard import LOCKED_STATUS
from ..aio import wait_for
from ..logthrottle import log_throttle

log = logging.getLogger(__name__)
TICK_S = 15.0
RETRY_S = 60.0
# Efter en opdaget PLC-genstart (uptime) sammenlignes værdien først, når cachen har en læsning fra EFTER genstarten — men
# højst så længe, ellers ville en uændret værdi (ingen ny læsning) blokere overstyringsregistreringen
RESTART_SETTLE_S = 20.0
# Anslået opstartstidspunkt (monotont ur minus driftstid) er ikke eksakt: værdier set inden for så mange sekunder før regnes som set efter
BOOT_MARGIN_S = 2.0
HIST_MAX = 4
MAX_ENTRIES = 50
MAX_EXCEPTIONS = 100


def _is_bool_tag(tag: dict[str, Any]) -> bool:
    try:
        s = parse_source(tag["source"])
    except TagSourceError:
        return False
    return s.kind == "coil" or s.datatype == "bool"


def _value(v: Any, tag: dict[str, Any], where: str) -> float:
    if _is_bool_tag(tag):
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        if v in (0, 1):
            return float(v)
        raise ServiceError(400, f"{where}: '{tag['name']}' er et til/fra-tag — værdien skal være Til eller Fra")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ServiceError(400, f"{where}: værdien skal være et tal")
    # 0 er en gyldig grænse — derfor `is not None`
    if tag.get("min") is not None and v < tag["min"]:
        raise ServiceError(400, f"{where}: {v:g} er under tagets minimum {tag['min']:g}")
    if tag.get("max") is not None and v > tag["max"]:
        raise ServiceError(400, f"{where}: {v:g} er over tagets maksimum {tag['max']:g}")
    return float(v)


def validate_schedule(data: Any, tags: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Normalisér et ugeprogram. Bruges af API'et og ved restore af en backup (samme regler)."""
    if not isinstance(data, dict):
        raise ServiceError(400, "Ugeprogrammet skal være et objekt")
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 60:
        raise ServiceError(400, "Navn skal udfyldes (højst 60 tegn)")
    tag = tags.get(str(data.get("tag") or ""))
    if tag is None:
        raise ServiceError(400, f"Tagget '{data.get('tag')}' findes ikke")
    if not tag.get("writable"):
        raise ServiceError(400, f"Tagget '{tag['name']}' er ikke skrivbart — markér det skrivbart under Tags")
    entries_in = data.get("entries") or []
    exceptions_in = data.get("exceptions") or []
    if not isinstance(entries_in, list) or len(entries_in) > MAX_ENTRIES:
        raise ServiceError(400, f"Højst {MAX_ENTRIES} perioder")
    if not isinstance(exceptions_in, list) or len(exceptions_in) > MAX_EXCEPTIONS:
        raise ServiceError(400, f"Højst {MAX_EXCEPTIONS} undtagelser")
    entries = []
    for i, e in enumerate(entries_in, 1):
        where = f"Periode {i}"
        if not isinstance(e, dict):
            raise ServiceError(400, f"{where}: ugyldig")
        days = e.get("days")
        if not isinstance(days, list) or not days or any(isinstance(d, bool) or d not in range(1, 8) for d in days):
            raise ServiceError(400, f"{where}: vælg mindst én ugedag")
        try:
            start, end = parse_hhmm(str(e.get("start"))), parse_hhmm(str(e.get("end")))
        except ValueError as exc:
            raise ServiceError(400, f"{where}: {exc}") from None
        if start == end or start == 1440:
            raise ServiceError(400, f"{where}: start og slut skal være forskellige (brug 00:00-24:00 for hele døgnet)")
        entries.append({"days": sorted(set(days)), "start": e["start"], "end": e["end"], "value": _value(e.get("value"), tag, where)})
    exceptions = []
    for i, x in enumerate(exceptions_in, 1):
        where = f"Undtagelse {i}"
        if not isinstance(x, dict):
            raise ServiceError(400, f"{where}: ugyldig")
        try:
            d0, d1 = date.fromisoformat(str(x.get("date_from"))), date.fromisoformat(str(x.get("date_to")))
        except ValueError:
            raise ServiceError(400, f"{where}: datoer skal være ÅÅÅÅ-MM-DD") from None
        if d0 > d1:
            raise ServiceError(400, f"{where}: fra-dato er efter til-dato")
        value = None if x.get("value") is None else _value(x["value"], tag, where)
        exceptions.append({"date_from": d0.isoformat(), "date_to": d1.isoformat(), "value": value,
                           "note": str(x.get("note") or "")[:60]})
    default = data.get("default_value")
    default = None if default is None else _value(default, tag, "Standardværdi")
    if not entries and default is None and not exceptions:
        raise ServiceError(400, "Tilføj mindst én periode eller en standardværdi")
    return {"name": name, "tag": tag["name"], "enabled": bool(data.get("enabled", True)), "default_value": default,
            "entries": entries, "exceptions": exceptions}


class ScheduleService:
    def __init__(self, db: Any, operate: Any, manager: Any):
        self.db = db
        self.operate = operate
        self.manager = manager
        self._state: dict[int, dict[str, Any]] = {}  # id → {target, done, error, last_write, retry_at, last_seen, recheck}
        self._loaded = False   # den gemte tilstand (schedule_state) læses ved første gennemløb
        self._wake = asyncio.Event()
        self.actor_prefix = "ugeprogram:"
        self.paused = False  # kun til tests: baggrundsløkken springer gennemløb over
        self.clock = Clock()    # TID-1: intet skrives efter et ur, der ikke er til at stole på
        self.clock_wait = ""    # forklaring på programmerne, mens der ventes på uret

    def _tags(self) -> dict[str, dict[str, Any]]:
        return {t["name"]: t for t in self.db.list_tags()}

    # ------------------------------------------------------------------ CRUD

    def list(self) -> list[dict[str, Any]]:
        now = datetime.now(TZ)
        return [self._public(s, now) for s in self.db.list_schedules()]

    def get(self, sid: int) -> dict[str, Any]:
        s = self.db.get_schedule(sid)
        if s is None:
            raise ServiceError(404, f"Ugeprogram {sid} findes ikke")
        return self._public(s, datetime.now(TZ))

    def create(self, data: Any) -> dict[str, Any]:
        clean = validate_schedule(data, self._tags())
        if self.db.get_schedule_by_name(clean["name"]):
            raise ServiceError(409, f"Der findes allerede et ugeprogram med navnet '{clean['name']}'")
        sid = self.db.insert_schedule(clean)
        self._changed(sid)
        return self.get(sid)

    def update(self, sid: int, data: Any) -> dict[str, Any]:
        if self.db.get_schedule(sid) is None:
            raise ServiceError(404, f"Ugeprogram {sid} findes ikke")
        clean = validate_schedule(data, self._tags())
        other = self.db.get_schedule_by_name(clean["name"])
        if other and other["id"] != sid:
            raise ServiceError(409, f"Der findes allerede et ugeprogram med navnet '{clean['name']}'")
        self.db.update_schedule(sid, clean)
        self._changed(sid)
        return self.get(sid)

    def delete(self, sid: int) -> None:
        if not self.db.delete_schedule(sid):
            raise ServiceError(404, f"Ugeprogram {sid} findes ikke")
        self._state.pop(sid, None)

    def preview(self, data: Any) -> dict[str, Any]:
        """Ugeoversigt og kommende skift for et (evt. ikke gemt) program — samme beregning som afviklingen."""
        clean = validate_schedule({**(data if isinstance(data, dict) else {}), "name": "preview"}, self._tags())
        return self._timeline(clean, datetime.now(TZ))

    def usage(self, tag: str) -> List[str]:   # typing.List: metoden `list` ovenfor skygger for den indbyggede i klassen
        """Navne på ugeprogrammer der skriver til tagget (tag-servicen bruger det til at blokere sletning m.m.)."""
        return [s["name"] for s in self.db.list_schedules() if s["tag"] == tag]

    def _changed(self, sid: int) -> None:
        self._state.pop(sid, None)  # beregnes og anvendes på ny ved næste gennemløb
        self._forget(sid)           # også den gemte tilstand: et ændret program anvendes altid på ny
        self._wake.set()

    # ------------------------------------------------------------------ visning

    def _timeline(self, s: dict[str, Any], now: datetime) -> dict[str, Any]:
        p = program_from(s)
        monday = now.date() - timedelta(days=now.weekday())
        upcoming = changes(p, now, 7)
        return {
            "now_value": desired(p, now),
            "next_changes": [{"at": t.timestamp(), "value": v} for t, v in upcoming[1:11]],
            "week": [{"day": DAY_NAMES[i], "date": (monday + timedelta(days=i)).isoformat(), "segments": segs}
                     for i, segs in enumerate(week_segments(p, monday))],
        }

    def _public(self, s: dict[str, Any], now: datetime) -> dict[str, Any]:
        st = self._state.get(s["id"], {})
        return {**s, **self._timeline(s, now),
                "status": {"target": st.get("target"), "applied": st.get("done", False) and not st.get("skipped", False),
                           "skipped": bool(st.get("skipped", False)),
                           "error": st.get("error", "") or (self.clock_wait if s.get("enabled") else ""),
                           "last_write": st.get("last_write")}}

    # ------------------------------------------------------------------ afvikling

    # Tilstanden gemmes (GEN-2, fund P-05/P-06): `target` = det mål, programmet sidst har etableret, `last_seen` = den værdi
    # PLC'en sidst havde, mens målet var anvendt (også en manuel overstyring). Efter en SCADA-genstart eller tabt forbindelse
    # sammenlignes PLC'ens værdi med `last_seen`: uændret → overstyringen står, intet skrives; ændret → PLC'en har mistet
    # værdien (fx genstartet med standardværdien) → målet skrives igen. Der skrives aldrig, før PLC'en har en gyldig værdi.

    def _load(self) -> None:
        self._loaded = True
        try:
            saved = self.db.list_schedule_states()
        except Exception:   # noqa: BLE001 — uden gemt tilstand opfører programmet sig som ved et nyt mål
            log.exception("Ugeprogrammernes gemte tilstand kunne ikke læses")
            return
        for sid, row in saved.items():
            self._state.setdefault(sid, {"target": row["target"], "done": True, "error": "",
                                         "last_seen": row["last_seen"], "recheck": True,
                                         "hist": [] if row["last_seen"] is None else [(row["last_seen"], float("-inf"))]})

    @staticmethod
    def _set_seen(st: dict[str, Any], value: float | None, mono: float) -> None:
        """Husk den værdi PLC'en har nu (også en manuel overstyring) med tidspunktet — de seneste få gemmes, så en
        PLC-genstart, der opdages EFTER at en værdi er set, kan se bort fra det, der blev set efter opstarten."""
        st["last_seen"] = value
        if value is None:
            return
        hist = st.setdefault("hist", [])
        hist.append((value, mono))   # monotont ur: et ur, der springer, ændrer ikke rækkefølgen mod opstartstidspunktet
        del hist[:-HIST_MAX]

    @staticmethod
    def _seen_before(st: dict[str, Any], boot: float) -> float | None:
        """Den seneste værdi, der blev set FØR PLC'en startede (anslået `boot`) — standardværdien efter en genstart kan ellers
        være gemt som 'overstyring', hvis ugeprogrammet kørte mellem genstarten og opdagelsen af den."""
        for value, at in reversed(st.get("hist", [])):
            if at < boot - BOOT_MARGIN_S:
                return float(value)
        return None

    def _persist(self, sid: int, st: dict[str, Any]) -> None:
        try:
            self.db.set_schedule_state(sid, float(st["target"]), None if st.get("last_seen") is None else float(st["last_seen"]))
        except Exception:   # noqa: BLE001
            log.exception("Ugeprogram %s: tilstanden kunne ikke gemmes", sid)

    def _forget(self, sid: int) -> None:
        try:
            self.db.delete_schedule_state(sid)
        except Exception:   # noqa: BLE001
            log.exception("Ugeprogram %s: den gemte tilstand kunne ikke fjernes", sid)

    def _suspended(self, tag: str) -> bool:
        fn = getattr(self.manager, "suspended", None)
        try:
            return bool(fn and tag in fn())
        except Exception:   # noqa: BLE001
            return False

    async def tick(self, now: float | None = None, mono: float | None = None) -> None:
        """`now` = vægur (programmet), `mono` = monotont ur (udsættelser: et ur, der springer, må ikke forlænge dem).
        Tests giver kun `now`; så bruges den også som monoton tid."""
        if mono is None:
            mono = time.monotonic() if now is None else now
        now = time.time() if now is None else now
        clock = await asyncio.to_thread(self.clock.state)
        if clock in WAITING_STATES:
            self.clock_wait = Clock.waiting_text(clock)
            return
        self.clock_wait = ""
        dt = datetime.fromtimestamp(now, TZ)
        if not self._loaded:
            self._load()
        tags = self._tags()
        programs = self.db.list_schedules()
        # En gendannet backup (eller en kaskade ved sletning af en PLC/et tag) erstatter ugeprogrammerne med nye id'er: tilstand
        # for programmer, der ikke findes mere, hører ikke til nogen — den ryddes (id'er genbruges aldrig: AUTOINCREMENT)
        live_ids = {p["id"] for p in programs}
        for gone in [sid for sid in self._state if sid not in live_ids]:
            del self._state[gone]
            log.info("Ugeprogram %s findes ikke mere (slettet eller gendannet fra backup) — tilstanden ryddet", gone)
        for s in programs:
            try:
                await self._tick_one(s, now, mono, dt, tags)
            except Exception:   # noqa: BLE001 — ét program med fejl (fx en ikke-numerisk værdi) må ikke stoppe de andre
                log.exception("Ugeprogram %s: gennemløb fejlede", s.get("name"))

    async def _tick_one(self, s: dict[str, Any], now: float, mono: float, dt: datetime,
                        tags: dict[str, dict[str, Any]]) -> None:
        sid = s["id"]
        if not s["enabled"]:
            if self._state.pop(sid, None) is not None:
                self._forget(sid)
            return
        target = desired(program_from(s), dt)
        st = self._state.setdefault(sid, {})
        if target is None:
            st.update(target=None, done=True, error="")
            return
        if st.get("target") != target:
            st.update(target=target, done=False, error="", retry_at=0.0, last_seen=None, recheck=False, hist=[], skipped=False)
        tag = tags.get(s["tag"])
        is_bool = _is_bool_tag(tag) if tag is not None else False
        live = self.manager.cache.get(s["tag"])
        good = live.quality == "good" and live.value is not None
        restarts = self._plc_restarts(tag)
        seen = (1.0 if live.value else 0.0) if good and is_bool else (float(live.value) if good else None)

        def same(a: float | None, b: float | None) -> bool:
            if a is None or b is None:
                return False
            return bool(a) == bool(b) if is_bool else math.isclose(a, b, abs_tol=1e-6)

        if st.get("done"):
            if st.get("skipped"):
                return                      # NY-12: målet blev sprunget over (fjernbetjening spærret) — ingen opsamling, før næste skift
            if not good:
                st["recheck"] = True        # forbindelsen er tabt: sammenlign, når der igen er en gyldig værdi
                return
            if restarts is not None and st.get("restarts_seen", restarts[0]) != restarts[0]:
                # PLC'en er genstartet uden at give en kommunikationsfejl (kort genstart; en RS485-slave i `pending` beholder
                # sin sidste værdi som god): en ændret værdi er så et tab af værdien, ikke en manuel overstyring
                log.info("Ugeprogram %s: PLC'en er genstartet — værdien af %s sammenlignes med målet", s["name"], s["tag"])
                st.update(recheck=True, restart_wall=restarts[1], restart_wait_until=mono + RESTART_SETTLE_S,
                          restart_ref=self._seen_before(st, restarts[2]))
            if restarts is not None:
                st["restarts_seen"] = restarts[0]
            if st.get("recheck") and st.get("restart_wall") is not None:
                if live.ts <= st["restart_wall"] and mono < st.get("restart_wait_until", 0.0):
                    return                  # endnu ingen læsning fra efter genstarten
                st.pop("restart_wall", None)
            recheck = st.pop("recheck", False)
            ref = st.pop("restart_ref") if "restart_ref" in st else st.get("last_seen")   # (efter en genstart: set før opstarten)
            if recheck and ref is not None and not same(seen, ref) and not same(seen, target):
                log.warning("Ugeprogram %s: %s er %s efter genstart/genoprettet forbindelse (før %s) — PLC'en har mistet "
                            "værdien; %s skrives igen", s["name"], s["tag"], seen, ref, target)
                st.update(done=False, retry_at=0.0)
            else:
                if not same(seen, st.get("last_seen")):
                    self._set_seen(st, seen, mono)   # også en manuel overstyring huskes, så den overlever en genstart
                    self._persist(sid, st)
                return
        if restarts is not None:
            st["restarts_seen"] = restarts[0]   # (ikke anvendt endnu: målet skrives uanset)
        if mono < st.get("retry_at", 0.0):
            return
        if tag is None:
            st.update(error=f"Tagget '{s['tag']}' findes ikke længere", retry_at=mono + RETRY_S)
            return
        if not good and not self._suspended(s["tag"]):
            # Skriv aldrig blindt: uden en gyldig værdi ved vi ikke, om PLC'en allerede har målet (eller en overstyring)
            st["error"] = f"Venter på en gyldig værdi fra PLC'en ({live.error or live.quality})"
            return
        if same(seen, target):
            st["done"], st["error"] = True, ""   # PLC'en har allerede værdien — skriv ikke
            self._set_seen(st, seen, mono)
            self._persist(sid, st)
            return
        actor = CurrentUser(username=self.actor_prefix + s["name"], role="admin", must_change_password=False,
                            token_hash="")
        if self._skip_if_locked(s, tag, target, actor, st, seen, mono):
            return
        try:
            await self.operate.write(actor, "ugeprogram", s["tag"], bool(target) if is_bool else target,
                                     action="schedule")
            st.update(done=True, error="", last_write=now, recheck=False)
            self._set_seen(st, float(target), mono)
            if self._state.get(sid) is st:   # programmet er ikke redigeret, mens vi skrev (ellers er tilstanden forældet)
                self._persist(sid, st)
            log.info("Ugeprogram %s: %s = %s", s["name"], s["tag"], target)
        except ServiceError as exc:
            if exc.status == LOCKED_STATUS and exc.extra.get("final") is True:
                # spærringen blev sat mellem tjekket og skrivningen (OperateService har auditeret afvisningen): samme overspring
                self._skip(s, tag, target, actor, st, seen, mono, exc.message, audit=False)
                return
            st.update(error=exc.message, retry_at=mono + RETRY_S)
            log.warning("Ugeprogram %s kunne ikke skrive %s: %s", s["name"], s["tag"], exc.message)

    def _skip_if_locked(self, s: dict[str, Any], tag: dict[str, Any], target: Any, actor: CurrentUser, st: dict[str, Any],
                        seen: float | None, mono: float) -> bool:
        """NY-12: er fjernbetjening ENDELIGT spærret for tagets PLC (manuelt, for alle, eller lokal-signal højt og friskt), springes
        målet over: logges og auditeres én gang, vises i status, og der gøres intet mere, før næste skift (ingen opsamlet skrivning,
        når spærringen hæves). Kan spærringen ikke afgøres (signalet kan ikke aflæses, databasen svarer ikke), er det ikke endeligt:
        programmet venter og prøver igen. → sprunget over/venter (skriv ikke)."""
        guard = getattr(self.manager, "write_guard", None)
        if guard is None or not tag.get("plc"):
            return False
        state = guard.probe(tag["plc"])
        if not state.locked:
            return False
        if not state.final:
            st.update(error=f"Venter: {state.text}", retry_at=mono + RETRY_S)
            return True
        self._skip(s, tag, target, actor, st, seen, mono, state.text, audit=True)
        return True

    def _skip(self, s: dict[str, Any], tag: dict[str, Any], target: Any, actor: CurrentUser, st: dict[str, Any], seen: float | None,
              mono: float, reason: str, audit: bool) -> None:
        message = f"Sprunget over: {reason} — genoptages ved næste skift"
        st.update(done=True, skipped=True, error=message)
        # Husk PLC'ens nuværende værdi som "set": efter en genstart af SCADA ser programmet så ingen ændring og skriver intet, når
        # spærringen er hævet (ellers ville det sprungne mål blive skrevet som en opsamling)
        self._set_seen(st, seen, mono)
        self._persist(s["id"], st)
        guard = self.manager.write_guard
        guard.schedule_skipped += 1
        log.warning("Ugeprogram %s: målet %s for %s sprunget over — %s", s["name"], target, s["tag"], reason)
        if audit:   # (en afvisning fra selve skrivningen er allerede auditeret af OperateService)
            self.operate.audit.record(actor.username, "ugeprogram", "schedule", s["tag"],
                                      {"requested": target, "skipped": True, "plc": tag["plc"]}, "rejected", message)

    def _plc_restarts(self, tag: dict[str, Any] | None) -> tuple[int, float, float] | None:
        """(antal, vægur for opdagelsen af seneste, anslået opstartstidspunkt for den) genstarter af tagets PLC set via driftstiden; None hvis manageren ikke kan sige det."""
        fn = getattr(self.manager, "plc_restarts", None)
        if fn is None or tag is None or not tag.get("plc"):
            return None
        try:
            n, at, boot = fn(tag["plc"])
            return int(n), float(at), float(boot)
        except Exception:   # noqa: BLE001 — et supplement: uden det gælder kun kommunikationsfejl-reglen
            log.debug("PLC-genstarter kunne ikke aflæses", exc_info=True)
            return None

    async def run(self) -> None:
        while True:
            try:
                if not self.paused:
                    await self.tick()
                log_throttle.ok("schedules.tick", log, "Ugeprogrammer")
            except Exception:
                log_throttle.error("schedules.tick", "Ugeprogrammer: gennemløb fejlede", exc_info=True, logger=log)
            self._wake.clear()
            try:
                await wait_for(self._wake.wait(), timeout=TICK_S)
            except asyncio.TimeoutError:
                pass
