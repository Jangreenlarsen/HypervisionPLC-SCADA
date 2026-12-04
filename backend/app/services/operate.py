"""Betjening: skriv til PLC'en fra Overview (setpunkt, toggle, puls).

Regler:
- Kun tags markeret skrivbare, og kun hr/coil-kilder (valideret ved oprettelse/opdatering).
- Operatøren arbejder i tekniske enheder; værdien omregnes til rå PLC-værdi ved invers
  skalering: rå = (værdi - offset) / scale. Heltalstyper afrundes og tjekkes mod typens grænser.
- min/max på tagget håndhæves her (backend), ikke kun i dialogen.
- Efter skrivning læses værdien tilbage. Er den anderledes (fx et ST-program med output-
  binding overskriver registret), returneres en advarsel i stedet for at påstå succes.
- Puls nulstilles af serveren, så en lukket browser ikke efterlader en udgang tændt.
- Alle forsøg — også de afviste — registreres i audit-loggen.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import struct
import time
import uuid
from typing import Any

from ..plc.client import ext_base
from ..plc.errors import PlcApiError, PlcAuthError, PlcError, PlcForbidden, PlcHalfWritten, PlcRateLimited, PlcUnreachable
from .audit import REJECTED, UNCERTAIN, AuditService
from .auth import CurrentUser
from .errors import ServiceError
from .live_cache import LiveValue
from .manager import PlcManager
from .tagsource import ST_TYPE_MAP, TagSource, apply_scaling, decode_words, parse_source
from .write_guard import LOCKED_STATUS

log = logging.getLogger(__name__)

# Hvileværdien efter en puls (SLUK) skrives med genforsøg i så lang tid, før udgangen meldes som ikke nulstillet
REST_RETRY_S = 10.0
# Genopretning efter genstart (GEN-1): så ofte prøves hvileværdien igen for en puls, der var i gang, da SCADA stoppede
RECOVER_RETRY_S = 30.0
RECOVER_ACTOR = "system:puls-genopretning"

INT_RANGES = {"uint": (0, 65535), "int": (-32768, 32767), "dint": (-2**31, 2**31 - 1), "dword": (0, 2**32 - 1)}


def _plc_error(exc: PlcError, what: str) -> ServiceError:
    if isinstance(exc, PlcUnreachable):
        return ServiceError(503, f"{what}: PLC'en svarer ikke — {exc.message}")
    if isinstance(exc, PlcRateLimited):
        return ServiceError(429, f"{what}: PLC'en er overbelastet — prøv igen om lidt")
    if isinstance(exc, (PlcAuthError, PlcForbidden)):
        return ServiceError(502, f"{what}: SCADA-brugeren på PLC'en må ikke skrive — {exc.message} "
                                 "(kræver privilegiet write på PLC'en)")
    if isinstance(exc, PlcApiError):
        return ServiceError(409, f"{what}: PLC'en afviste — {exc.message}")
    return ServiceError(502, f"{what}: {exc.message}")


def _write_error(exc: PlcError, what: str) -> ServiceError:
    """Fejl ved en skrivning. Intet svar, efter at kaldet er sendt (timeout), er IKKE "intet er skrevet": PLC'en kan have
    udført det, kun svaret gik tabt → 504, ubekræftet (BET-5, fund P-10). Kunne forbindelsen slet ikke oprettes, er intet
    sendt (også login-kaldet før skrivningen, `unsent`) → som `_plc_error` (503). En kun delvist udført skrivning (første ord
    skrevet) er ukendt/ufuldstændig → 504 med forklaringen, aldrig "intet sendt"."""
    if isinstance(exc, PlcHalfWritten):
        return ServiceError(UNCERTAIN_STATUS, f"{what}: {exc.message}",
                            {"half_written": True, "words_written": exc.words_written, "words_total": exc.words_total})
    if isinstance(exc, PlcUnreachable) and not exc.not_sent:
        return ServiceError(504, f"{what}: intet svar fra PLC'en — skrivningen kan være udført, kontrollér værdien "
                                 f"({exc.message})")
    return _plc_error(exc, what)


UNCERTAIN_STATUS = 504   # en ServiceError med denne status er en skrivning med ukendt udfald (audit: uncertain)
INTERRUPTED = "Afbrudt, før udfaldet var kendt — skrivningen kan være udført; kontrollér værdien"
INTERNAL = "Intern fejl, efter at skrivningen var sendt — den kan være udført; kontrollér værdien"


def _rest_error(exc: PlcError, what: str) -> ServiceError:
    """Hvileværdien efter en puls kunne ikke skrives. TÆND er (eller kan være) sendt, så udgangen kan stå tændt —
    uanset HVORFOR hvileværdien fejlede, er udfaldet ukendt, aldrig "intet udført" (reviewer bølge 3b)."""
    return ServiceError(UNCERTAIN_STATUS, f"{what} ({exc.message})")



def to_raw(value: Any, source: TagSource, scale: float, offset: float) -> tuple[int | float | bool, Any]:
    """Teknisk værdi → (rå værdi, faktisk teknisk værdi efter afrunding)."""
    if source.kind in ("logic", "global"):
        # ST-variabel: typen kendes af PLC'en, som konverterer og tjekker området (FEAT-503)
        if isinstance(value, bool):
            return value, value
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ServiceError(400, "Værdien skal være et tal eller til/fra")
        raw = (value - offset) / scale
        if float(raw).is_integer():
            return int(raw), apply_scaling(int(raw), scale, offset)
        return raw, value
    if source.kind == "coil" or source.datatype == "bool":
        if isinstance(value, bool):
            return value, value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value), bool(value)
        raise ServiceError(400, "Værdien skal være til eller fra (true/false)")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ServiceError(400, "Værdien skal være et tal")
    raw = (value - offset) / scale
    if source.datatype == "real":
        return raw, value
    lo, hi = INT_RANGES[source.datatype]
    raw_int = round(raw)
    if not lo <= raw_int <= hi:
        raise ServiceError(400, f"Værdien {value} giver rå værdien {raw_int}, som er uden for {source.datatype} ({lo}…{hi})")
    return raw_int, apply_scaling(raw_int, scale, offset)


class OperateService:
    def __init__(self, manager: PlcManager, audit: AuditService):
        self.manager = manager
        self.db = manager.db
        self.audit = audit
        self._locks: dict[str, asyncio.Lock] = {}
        self._via: dict[str, str] = {}   # kilde → register der blev skrevet i stedet for en input-bundet ST-variabel
        # Tags hvis hvileværdi efter en puls IKKE kunne skrives (udgangen kan stå tændt) → (plc, besked). Giver en alarm,
        # indtil tagget skrives med succes igen.
        self.stuck: dict[str, tuple[str, str]] = {}
        # GEN-1, fund P-02: en igangværende puls og "ikke nulstillet" gemmes i databasen (`pulse_pending`). Poster fra en
        # TIDLIGERE proces (anden `session`) er pulser, der blev afbrudt af et nedbrud/en genstart: hvileværdien skrives, så
        # snart PLC'en kan nås. Et sessions-id i stedet for uret: en Pi uden RTC kan starte med et ur, der går bagud.
        self._session = uuid.uuid4().hex
        self._recover_failed: set[str] = set()   # tags hvis første mislykkede genopretning allerede står i audit-loggen
        self._recover_held: set[str] = set()     # tags hvis genopretning holdes tilbage af lokal betjening (afgørelsen er auditeret)
        try:
            for row in self.db.list_pulse_pending():
                self.stuck[row["tag"]] = (row["plc"], row["stuck"] or (
                    f"{row['tag']}: SCADA stoppede midt i en puls — hvileværdien skrives igen, når PLC'en kan nås"))
        except Exception:   # noqa: BLE001 — opstarten må ikke stoppe; pulser virker da som før (kun i hukommelsen)
            log.exception("Igangværende pulser kunne ikke læses fra databasen")

    # ------------------------------------------------------------- igangværende puls (GEN-1)
    def _pending(self, tag_name: str, source: TagSource, rest_raw: Any) -> None:
        """Notér pulsen FØR TÆND skrives. En fejl her stopper ikke pulsen (sikringen i hukommelsen gælder stadig)."""
        try:
            self.db.set_pulse_pending(tag_name, source.plc, str(source), json.dumps(rest_raw), time.time(), self._session)
        except Exception:   # noqa: BLE001
            log.exception("Puls på %s kunne ikke noteres i databasen — genopretning efter genstart er ikke mulig", tag_name)

    def _pending_done(self, tag_name: str) -> None:
        try:
            self.db.delete_pulse_pending(tag_name)
        except Exception:   # noqa: BLE001
            log.exception("Puls på %s kunne ikke fjernes fra databasen", tag_name)

    def _pending_stuck(self, tag_name: str, message: str) -> None:
        try:
            self.db.set_pulse_stuck(tag_name, message)
        except Exception:   # noqa: BLE001
            log.exception("'Ikke nulstillet' for %s kunne ikke gemmes i databasen", tag_name)

    def _written(self, tag_name: str) -> None:
        """Tagget er skrevet og bekræftet (under tag-låsen): en evt. "ikke nulstillet" og en gemt puls er forældede — ellers
        kunne genopretningen senere skrive hvileværdien oven i det, operatøren lige har sat (reviewer 2026-11-30)."""
        self.stuck.pop(tag_name, None)
        self._recover_failed.discard(tag_name)
        self._pending_done(tag_name)

    def _clear_unstarted(self, tag_name: str) -> None:
        """TÆND blev afvist (ikke udført): posten fjernes — men aldrig en "ikke nulstillet" fra en tidligere puls."""
        if tag_name not in self.stuck:
            self._pending_done(tag_name)

    async def _rest_after_cancel(self, runtime: Any, source: TagSource, tag_name: str, rest_raw: Any) -> None:
        """TÆND blev afbrudt undervejs (udfaldet er ukendt): skriv hvileværdien skærmet mod afbrydelsen."""
        try:
            await asyncio.shield(self._write_rest(runtime, source, tag_name, rest_raw))
        except (PlcError, ServiceError, asyncio.CancelledError) as exc:
            log.error("Puls på %s blev afbrudt, og hvileværdien kunne ikke bekræftes: %s", tag_name, exc)

    async def recover_pending(self) -> None:
        """Baggrundsopgave: skriv hvileværdien for pulser, der var i gang, da SCADA stoppede. Prøves hvert RECOVER_RETRY_S,
        til alle er skrevet eller opgivet. Audit: første fejl, succes og opgivelse (ikke hvert forsøg)."""
        actor = CurrentUser(username=RECOVER_ACTOR, role="admin", must_change_password=False, token_hash="")
        while True:
            try:
                rows = [r for r in self.db.list_pulse_pending() if r["session"] != self._session]
            except Exception:   # noqa: BLE001 — fx "database is locked": prøv igen, opgiv ikke
                log.exception("Igangværende pulser kunne ikke læses fra databasen — prøver igen")
                await asyncio.sleep(RECOVER_RETRY_S)
                continue
            if not rows:
                return
            for row in rows:
                try:
                    await self._recover_one(actor, row)
                except Exception:   # noqa: BLE001 — én fejl må ikke stoppe genopretningen af de andre
                    log.exception("Genopretning af afbrudt puls på %s fejlede", row["tag"])
            await asyncio.sleep(RECOVER_RETRY_S)

    def _abandon(self, actor: CurrentUser, name: str, plc: str, detail: dict[str, Any], why: str, keep_alarm: bool) -> None:
        """Genopretning opgives (audit + log). `keep_alarm`: alarmen står (posten flyttes til denne session, så den ikke
        prøves igen før næste genstart); ellers fjernes posten."""
        message = f"{name}: hvileværdien efter en afbrudt puls skrives ikke automatisk ({why}) — kontrollér udgangen"
        log.error(message)
        self._log(actor, "", "pulse_recover_abandoned", name, detail, error=ServiceError(409, message))
        self._recover_failed.discard(name)
        if keep_alarm:
            self.stuck[name] = (plc, message)
            try:
                self.db.adopt_pulse_pending(name, self._session, message)
            except Exception:   # noqa: BLE001
                log.exception("Afbrudt puls på %s kunne ikke markeres som opgivet", name)
        else:
            self.stuck.pop(name, None)
            self._pending_done(name)

    async def _recover_one(self, actor: CurrentUser, row: dict[str, Any]) -> None:
        name = row["tag"]
        detail: dict[str, Any] = {"source": row["source"], "rest": row["rest"], "started_at": row["started_at"]}
        tag = self.db.get_tag(name)
        if tag is None:
            self._abandon(actor, name, row["plc"], detail, "tagget er slettet", keep_alarm=False)
            return
        if not tag["writable"]:
            self._abandon(actor, name, row["plc"], detail, "tagget er ikke længere skrivbart", keep_alarm=True)
            return
        if tag["source"] != row["source"]:
            # Adressen/datatypen er ændret siden pulsen: hvileværdien hører til den gamle adresse — skriv aldrig et andet sted
            self._abandon(actor, name, row["plc"], detail, f"tagets kilde er ændret til {tag['source']}", keep_alarm=True)
            return
        try:
            source = parse_source(tag["source"])
            rest_raw = json.loads(row["rest"])
        except Exception as exc:   # noqa: BLE001
            self._abandon(actor, name, row["plc"], detail, f"posten kan ikke læses: {exc}", keep_alarm=True)
            return
        runtime = self.manager.runtimes.get(source.plc)
        if runtime is None:
            return   # PLC'en kører ikke (endnu): prøves igen; alarmen står imens
        async with self._locks.setdefault(name, asyncio.Lock()):
            current = [r for r in self.db.list_pulse_pending() if r["tag"] == name]
            if not current or current[0]["session"] == self._session:
                return   # skrevet/afløst i mellemtiden (fx skrevet af en operatør efter opstarten)
            # NY-12: er PLC'en i lokal betjening (lokal-signalet er højt eller ukendt), skrives hvileværdien IKKE — en tekniker ved
            # tavlen kan have overtaget udgangen. Tjekket sker UNDER tag-låsen, lige før skrivningen. Alarmen står med en tekst, der
            # siger det, og afgørelsen auditeres én gang; prøves igen, når signalet er lavt. (En manuel spærring i SCADA er fortsat
            # undtaget: den skal ikke holde en tændt udgang tændt.)
            guard = getattr(self.manager, "write_guard", None)
            if guard is not None and "local" in guard.probe(source.plc).sources:
                hold = (f"{name}: hvileværdien skrives ikke, mens PLC'en er i lokal betjening — kontrollér udgangen; prøves igen, "
                        "når PLC'en er i fjernbetjening")
                self.stuck[name] = (source.plc, hold)
                if name not in self._recover_held:
                    self._recover_held.add(name)
                    log.warning("Afbrudt puls på %s: hvileværdien skrives ikke, mens PLC'en er i lokal betjening — alarmen står", name)
                    self._log(actor, "", "pulse_recover", name, detail, error=ServiceError(LOCKED_STATUS, hold), result=REJECTED)
                return
            if name in self._recover_held:
                self._recover_held.discard(name)
                self.stuck[name] = (source.plc, f"{name}: SCADA stoppede midt i en puls — hvileværdien skrives igen, når PLC'en kan nås")
            try:
                await self._write_rest(runtime, source, name, rest_raw)
            except (PlcError, ServiceError) as exc:
                log.error("Afbrudt puls på %s: hvileværdien kunne stadig ikke skrives (%s) — prøves igen", name, exc.message)
                if name not in self._recover_failed:
                    self._recover_failed.add(name)
                    self._log(actor, "", "pulse_recover", name, detail,
                              error=ServiceError(502, f"{exc.message} — prøves igen hvert {RECOVER_RETRY_S:g}. sekund"))
                return
        self._recover_failed.discard(name)
        log.warning("Afbrudt puls på %s: hvileværdien er skrevet efter genstart", name)
        self._log(actor, "", "pulse_recover", name, detail)
        runtime.poke()

    def _prepare(self, tag_name: str, allowed: set[str] | None = None) -> tuple[dict[str, Any], TagSource, Any]:
        if allowed is not None and tag_name not in allowed:
            raise ServiceError(403, f"Du har ikke adgang til at betjene '{tag_name}' — det kræver en klik-handling "
                                    "i en tegning du har adgang til")
        tag = self.db.get_tag(tag_name)
        if tag is None:
            raise ServiceError(404, f"Tagget '{tag_name}' findes ikke")
        if not tag["writable"]:
            raise ServiceError(403, f"Tagget '{tag_name}' er ikke skrivbart")
        source = parse_source(tag["source"])
        if source.kind not in ("hr", "coil", "logic", "global"):
            raise ServiceError(403, f"Tagget '{tag_name}' kan ikke skrives ({source.kind} er kun-læs)")
        # NY-12: lokal/fjern-spærring FØR alt andet, der kunne skrive — alle skrivestier (skriv, skift, puls, symboler, ugeprogrammer)
        # går gennem `_prepare`. Hvileværdien efter en allerede startet puls (`_write_rest`) gør ikke og skal ikke.
        self.manager.write_guard.check(source.plc)
        runtime = self.manager.runtimes.get(source.plc)
        if runtime is None:
            raise ServiceError(409, f"PLC '{source.plc}' er ikke aktiv: {self.manager.status(source.plc)['message']}")
        return tag, source, runtime

    def check_remote(self, tag_names: list[str]) -> None:
        """Tidligt tjek af lokal/fjern-spærringen for de PLC'er, tagsene ligger på (symbolbetjeningen: før kode og forventning
        tælles, så en spærret PLC ikke bruger en kodeforsøg). Ukendte tags springes over — `_prepare` afviser dem senere."""
        seen: set[str] = set()
        for name in tag_names:
            tag = self.db.get_tag(name)
            if tag is None:
                continue
            try:
                plc = parse_source(tag["source"]).plc
            except Exception:   # noqa: BLE001 — en ulæselig kilde afvises af `_prepare`
                continue
            if plc not in seen:
                seen.add(plc)
                self.manager.write_guard.check(plc)

    async def _write_raw(self, runtime: Any, source: TagSource, raw: Any, urgent: bool = False) -> str:
        """→ "ok" når skrivningen er bekræftet; for eksterne slaver evt. "timeout"/"queued" (ikke bekræftet).
        `urgent`: sikkerhedsskrivning (hvileværdi efter puls) — afvises ikke af klientens lokale rate-limit-pause."""
        if source.is_external:
            # Med `wait`: PLC'en svarer når slaven har bekræftet, fejlet eller ikke nået at svare
            return await runtime.client.write_ext(ext_base(source), source.kind, source.addr, raw, source.datatype,
                                                  urgent=urgent)
        if source.kind == "logic":
            try:
                await runtime.client.write_logic_var(source.program, source.var, raw, urgent=urgent)
            except PlcApiError as exc:
                # PLC'en afviser en variabel, der er bundet som INPUT fra et register (den ville blive overskrevet hver cyklus).
                # Så skriver vi i stedet det register, variablen læser fra — det er det, bindingen er til for.
                if exc.status != 409 or "bound as input" not in exc.message.lower():
                    raise
                self._via[str(source)] = await self._write_via_input_binding(runtime, source, raw, urgent)
            return "ok"
        if source.kind == "global":
            await runtime.client.write_global(source.var, raw, urgent=urgent)
            return "ok"
        if source.kind == "coil":
            await runtime.client.write_coil(source.addr, bool(raw), urgent=urgent)
            return "ok"
        await runtime.client.write_hr(source.addr, raw, source.datatype, urgent=urgent)
        return "ok"

    async def _write_rest(self, runtime: Any, source: TagSource, tag_name: str, raw: Any) -> None:
        """Skriv hvileværdien efter en puls (SLUK) — med genforsøg i op til REST_RETRY_S, så en enkelt timeout eller en
        kort rate-limit-pause ikke efterlader en udgang tændt (kodeanalyse 26.10.2026, F4). Lykkes det ikke: tagget
        markeres som "ikke nulstillet" (alarm), og den sidste fejl kastes. En ekstern slave, der ikke når at bekræfte
        ("timeout"/"queued"), prøves også igen — at skrive samme værdi igen er harmløst."""
        deadline = time.monotonic() + REST_RETRY_S
        delay, attempts = 0.25, 0
        last: PlcError | None = None
        while True:
            attempts += 1
            try:
                result = await self._write_raw(runtime, source, raw, urgent=True)
                if result == "ok":
                    if attempts > 1:
                        log.warning("Hvileværdien for %s blev skrevet efter %d forsøg", tag_name, attempts)
                    self.stuck.pop(tag_name, None)
                    self._pending_done(tag_name)
                    return
                last = PlcUnreachable(f"slaven bekræftede ikke skrivningen ({result})")
            except PlcError as exc:
                last = exc
            if time.monotonic() + delay > deadline:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, 2.0)
        assert last is not None
        message = f"{tag_name} kunne ikke sættes tilbage til hvileværdien efter en puls ({attempts} forsøg): {last.message}"
        self.stuck[tag_name] = (source.plc, message)
        self._pending_stuck(tag_name, message)
        log.error("%s — udgangen kan stå tændt", message)
        raise last

    def alarm_conditions(self, now: float) -> tuple[list[Any], set[str]]:
        """Alarmkilde: udgange der ikke kunne nulstilles efter en puls (kontrollér udgangen på anlægget)."""
        from .alarms import Condition
        conds = [Condition(f"tag:{name}:pulse_stuck", name, plc, "state", "ON", None,
                           f"{message} — kontrollér udgangen", priority="high")
                 for name, (plc, message) in self.stuck.items()]
        return conds, set()

    async def _write_via_input_binding(self, runtime: Any, source: TagSource, raw: Any, urgent: bool = False) -> str:
        """Skriv det register, som ST-variablen er bundet til som INPUT (HR eller coil). → "HR 18" (til audit og besked).
        32-bit-typer skrives som to registre, lav ord først (som PLC'ens input-binding læser dem)."""
        try:
            items = await runtime.client.bindings(urgent=urgent)
        except PlcUnreachable as exc:
            exc.unsent = True   # (kun en læsning: den egentlige skrivning er endnu ikke sendt)
            raise
        mine = [b for b in items if b.get("direction") == "input" and b.get("program") == source.program
                and b.get("name") == source.var]
        if not mine:
            raise ServiceError(409, f"PLC'en siger, at '{source.var}' er bundet som input, men bindingen kunne ikke findes — "
                                    "kontrollér bindingen på PLC'en")
        b = mine[0]
        rtype, addr, vtype = str(b.get("register_type")), int(b.get("register_addr", -1)), str(b.get("type", "INT")).upper()
        if rtype == "DI":
            raise ServiceError(409, f"'{source.var}' er bundet som input fra et digitalt input (DI {addr}) — det kan kun læses, "
                                    "ikke skrives")
        if rtype == "Coil":
            await runtime.client.write_coil(addr, bool(raw), urgent=urgent)
            return f"coil {addr}"
        if vtype == "BOOL":
            words = [1 if raw else 0]
        elif vtype == "INT":
            words = [int(raw) & 0xFFFF]
        elif vtype in ("DINT", "DWORD", "TIME"):
            v = int(raw) & 0xFFFFFFFF
            words = [v & 0xFFFF, v >> 16]
        elif vtype == "REAL":
            bits = struct.unpack("<I", struct.pack("<f", float(raw)))[0]
            words = [bits & 0xFFFF, bits >> 16]
        else:
            raise ServiceError(409, f"'{source.var}' ({vtype}) kan ikke skrives via sit input-register")
        for i, w in enumerate(words):
            try:
                await runtime.client.write_hr(addr + i, w, "uint", urgent=urgent)
            except PlcError as exc:
                if i == 0:
                    raise    # intet skrevet endnu: fejlen oversættes som ved en almindelig skrivning
                # De første ord er skrevet: værdien står halvt i PLC'en (nyt lav ord, gammelt høj ord) — aldrig "intet sendt".
                # En PlcError (ikke en ServiceError), så puls og hvileværdi behandler den som en skrivning med ukendt udfald
                message = (f"{source.var} blev kun delvist skrevet: HR {addr}–{addr + i - 1} er skrevet, men HR {addr + i} "
                           f"fejlede ({exc.message}) — værdien i PLC'en er ufuldstændig; kontrollér og skriv den igen")
                log.error("Halvt udført skrivning af %s via input-register: %s (typen %s, %d ord)", source, message, vtype, len(words))
                raise PlcHalfWritten(message, words_written=i, words_total=len(words)) from exc
        return f"HR {addr}" + (f"–{addr + len(words) - 1}" if len(words) > 1 else "")

    def _show(self, tag_name: str, value: Any) -> None:
        """Vis PLC'ens tilbagelæste værdi med det samme (v4.4.2): uden SSE ville den først nå skærmen ved næste
        polling-runde (op til et par sekunder). Det er PLC'ens egen værdi — ikke den ønskede — så intet bliver vist forkert."""
        if value is not None:
            self.manager.cache.update({tag_name: LiveValue(value=value, quality="good", ts=time.time())})

    async def _readback(self, runtime: Any, source: TagSource, tag: dict[str, Any]) -> Any:
        if source.kind in ("logic", "global"):
            if source.kind == "logic":
                variables = (await runtime.client.logic_program(source.program)).get("variables") or []
            else:
                variables = await runtime.client.logic_globals()
            var = next((v for v in variables if isinstance(v, dict) and v.get("name") == source.var), None)
            if var is None or var.get("value") is None:
                return None
            value = var["value"]
            if ST_TYPE_MAP.get(str(var.get("type")).upper()) == "bool" and isinstance(value, (int, bool)):
                return bool(value)
            return apply_scaling(value, tag["scale"], tag["offset"])
        if source.is_external:
            items = await runtime.client.read_ext(ext_base(source), source.kind, source.addr, source.words,
                                                  max_age_ms=0, wait_ms=1000)
            if any(state != "ok" or v is None for v, state in items):
                return None  # skrevet og bekræftet af slaven, men kunne ikke læses tilbage
            ext_words = [int(bool(v)) if isinstance(v, bool) else int(v) for v, _ in items]
            return apply_scaling(decode_words(ext_words, source.datatype), tag["scale"], tag["offset"])
        addr = source.addr
        if addr is None:   # kan ikke ske for et register-tag (valideres ved oprettelse) — men læs aldrig en tilfældig adresse
            raise ServiceError(500, f"Tagget har ingen registeradresse ({source})")
        words = await runtime.client.read_bulk(source.kind, addr, source.words)
        value = decode_words([words[a] for a in range(addr, addr + source.words)], source.datatype)
        return apply_scaling(value, tag["scale"], tag["offset"])

    @staticmethod
    def _same(a: Any, b: Any) -> bool:
        if isinstance(a, bool) or isinstance(b, bool):
            return bool(a) == bool(b)
        return math.isclose(float(a), float(b), rel_tol=1e-4, abs_tol=1e-6)

    def _log(self, actor: CurrentUser, ip: str, action: str, tag: str, detail: dict[str, Any],
             error: ServiceError | None = None, warning: str = "", attempt: int | None = None,
             result: str | None = None) -> None:
        """Audit. `attempt`: posten fra `audit.begin` (skrevet før PLC-kaldet, BET-6) får udfaldet; ellers en ny post.
        En fejl med status 504 er en skrivning med ukendt udfald → `uncertain`."""
        if result is None:
            result = (UNCERTAIN if error.status == UNCERTAIN_STATUS else REJECTED if error.status == LOCKED_STATUS else "error"
                      ) if error else ("warning" if warning else "ok")
        message = error.message if error else warning
        if attempt is not None:
            self.audit.finish(attempt, actor.username, ip, action, tag, detail, result, message)
        else:
            self.audit.record(actor.username, ip, action, tag, detail, result, message)

    @staticmethod
    def _check_limits(tag: dict[str, Any], source: TagSource, value: Any) -> None:
        if source.kind != "coil" and not isinstance(value, bool) and isinstance(value, (int, float)):
            # min/max: 0 er en gyldig grænse — derfor `is not None`, ikke truthiness.
            if tag["min"] is not None and value < tag["min"]:
                raise ServiceError(400, f"Værdien {value:g} er under minimum {tag['min']:g}")
            if tag["max"] is not None and value > tag["max"]:
                raise ServiceError(400, f"Værdien {value:g} er over maksimum {tag['max']:g}")

    @staticmethod
    def _fmt_state(value: Any) -> str:
        if isinstance(value, bool):
            return '"til"' if value else '"fra"'   # i anførselstegn: ændret til "til"
        if isinstance(value, (int, float)):
            return f"{value:g}"
        return str(value)

    async def write(self, actor: CurrentUser, ip: str, tag_name: str, value: Any, action: str = "write",
                    allowed: set[str] | None = None, allowed_values: set[float] | None = None,
                    toggle: bool = False, expected: Any = None) -> dict[str, Any]:
        """Skriv `value` — eller med `toggle=True` det modsatte af den værdi PLC'en har NU. Ved toggle læses
        værdien frisk fra PLC'en under tag-låsen, så samtidige tryk giver til→fra og aldrig "til" to gange
        (BUGS v0.27.0 #2), og en forældet cache-værdi aldrig bruges.

        `expected` (kun toggle): den værdi klienten så, da operatøren bekræftede. Afviger PLC'ens værdi (læst under
        låsen), afvises med 409 og intet skrives — så en bekræftelse aldrig gør det modsatte af det viste (BET-2).
        Uden `expected` (ældre klient) udføres toggle som før, og det logges. Med `expected` afvises også, når cachens
        værdi ikke er frisk (kvalitet ≠ good): operatøren kan da ikke have set en pålidelig værdi."""
        detail: dict[str, Any] = {"requested": "toggle" if toggle else value}
        attempt: int | None = None
        try:
            tag, source, runtime = self._prepare(tag_name, allowed)
            if toggle and expected is not None:
                detail["expected"] = expected
                lv = self.manager.cache.get(tag_name)
                if lv.quality != "good":
                    detail["quality"] = lv.quality
                    log.warning("Toggle af %s afvist: værdiens kvalitet er %s (bruger %s)", tag_name, lv.quality, actor.username)
                    raise ServiceError(503, f"Betjening af '{tag_name}' er spærret — værdien er ikke frisk "
                                            f"(kvalitet: {lv.quality}). Intet er skrevet")
            elif toggle:
                detail["expected_missing"] = True
                log.info("Toggle af %s uden 'expected' (ældre klient, bruger %s) — udføres mod PLC'ens aktuelle værdi",
                         tag_name, actor.username)
            # Operatør med kun en omskifter: kun dens positioner (ikke vilkårlige værdier via API'et)
            if not toggle and allowed_values is not None and not (
                    isinstance(value, (int, float)) and float(value) in allowed_values):
                shown = ", ".join(f"{v:g}" for v in sorted(allowed_values)) or "ingen"
                raise ServiceError(403, f"Værdien {value} er ikke en af omskifterens positioner ({shown})")
            detail["source"] = str(source)
            detail["old"] = self.manager.cache.get(tag_name).value
            if not toggle:
                self._check_limits(tag, source, value)
                raw, actual = to_raw(value, source, tag["scale"], tag["offset"])
                detail.update(raw=raw, written=actual)
            async with self._locks.setdefault(tag_name, asyncio.Lock()):
                if toggle:
                    try:
                        current = await self._readback(runtime, source, tag)
                    except PlcError as exc:
                        raise _plc_error(exc, f"Kan ikke skifte '{tag_name}': den aktuelle værdi kunne ikke læses") from exc
                    if current is None:
                        raise ServiceError(409, f"Kan ikke skifte '{tag_name}': den aktuelle værdi er ukendt")
                    detail["old"] = current
                    if expected is not None and not self._same(current, expected):
                        detail["actual"] = current
                        log.warning("Toggle af %s afvist: operatøren så %s, PLC'en har %s (bruger %s)", tag_name,
                                    expected, current, actor.username)
                        raise ServiceError(409, f"Værdien af '{tag_name}' er ændret til {self._fmt_state(current)}, siden du "
                                                f"åbnede dialogen (du så {self._fmt_state(expected)}) — tjek og prøv igen. "
                                                "Intet er skrevet")
                    value = (not current) if isinstance(current, bool) else (0 if current else 1)
                    self._check_limits(tag, source, value)
                    raw, actual = to_raw(value, source, tag["scale"], tag["offset"])
                    detail.update(raw=raw, written=actual)
                self.manager.write_guard.check(source.plc)   # NY-12: igen UNDER låsen — spærringen kan være sat, mens vi ventede
                attempt = self.audit.begin(actor.username, ip, action, tag_name, detail)   # spor FØR PLC-kaldet (BET-6)
                try:
                    try:
                        confirmed = await self._write_raw(runtime, source, raw)
                    except PlcHalfWritten:
                        raise   # første ord er skrevet: udfaldet er kendt som ufuldstændigt — ingen tilbagelæsning-som-bekræftelse
                    except PlcUnreachable as exc:
                        if exc.not_sent:
                            raise   # forbindelsen kunne ikke oprettes, eller kaldet nåede aldrig ud: intet er sendt
                        # Kaldet er sendt, men svaret udeblev: PLC'en kan have udført det — tilbagelæsningen afgør (BET-5)
                        confirmed = "no_answer"
                        detail["write_result"] = f"intet svar: {exc.message}"
                        log.warning("Skrivning af %s=%s: intet svar fra PLC'en (%s) — læser tilbage (bruger %s)",
                                    tag_name, actual, exc.message, actor.username)
                    if confirmed == "ok":
                        self._written(tag_name)
                    via = self._via.pop(str(source), None)
                    try:
                        readback = await self._readback(runtime, source, tag)
                        if via:   # variablen får værdien fra registret ved næste ST-cyklus — giv den et øjeblik
                            detail["via_register"] = via
                            for _ in range(6):
                                if readback is not None and self._same(readback, actual):
                                    break
                                await asyncio.sleep(0.25)
                                readback = await self._readback(runtime, source, tag)
                    except PlcError as exc:
                        # Skrivningen er sendt: en fejlet tilbagelæsning gør den ikke til "fejlet" — udfaldet afgøres nedenfor
                        readback = None
                        detail["readback_error"] = exc.message
                except PlcError as exc:
                    raise _write_error(exc, "Skrivning fejlede") from exc
                if confirmed != "ok" and readback is not None and self._same(readback, actual):
                    self._written(tag_name)   # tilbagelæsningen bekræfter værdien: en ventende puls-nulstilling er forældet
                self._show(tag_name, readback)
            runtime.poke()
        except ServiceError as exc:
            if exc.extra.get("half_written"):   # to-ords-skrivning via input-register: første ord er skrevet (audit: uncertain)
                detail.update(half_written=True, words_written=exc.extra.get("words_written"))
            self._log(actor, ip, action, tag_name, detail, error=exc, attempt=attempt)
            raise
        except asyncio.CancelledError:
            if attempt is not None:
                self._log(actor, ip, action, tag_name, detail, warning=INTERRUPTED, attempt=attempt, result=UNCERTAIN)
            raise
        except Exception:
            if attempt is not None:   # forsøget må aldrig stå åbent til næste opstart (og få en forkert forklaring)
                self._log(actor, ip, action, tag_name, detail, warning=INTERNAL, attempt=attempt, result=UNCERTAIN)
            raise
        try:
            return self._write_outcome(actor, ip, action, tag_name, source, detail, confirmed, readback, actual,
                                       toggle, attempt)
        except ServiceError:
            raise
        except Exception:
            self._log(actor, ip, action, tag_name, detail, warning=INTERNAL, attempt=attempt, result=UNCERTAIN)
            raise

    def _write_outcome(self, actor: CurrentUser, ip: str, action: str, tag_name: str, source: TagSource,
                       detail: dict[str, Any], confirmed: str, readback: Any, actual: Any, toggle: bool,
                       attempt: int | None) -> dict[str, Any]:
        """Udfaldet af en sendt skrivning ud fra PLC'ens/slavens svar og tilbagelæsningen (BET-5)."""
        detail["readback"] = readback
        if confirmed not in ("ok", "no_answer"):
            detail["slave_result"] = confirmed  # ikke bekræftet af slaven — tilbagelæsningen afgør
        warning = ""
        if readback is None and confirmed != "ok":
            err = ServiceError(UNCERTAIN_STATUS, f"Skrivningen af '{tag_name}' blev ikke bekræftet, og værdien kunne ikke "
                                                 "læses tilbage — den kan være udført; kontrollér værdien")
            self._log(actor, ip, action, tag_name, detail, error=err, attempt=attempt)
            raise err
        if confirmed != "ok" and readback is not None and not self._same(readback, actual):
            # Gælder både intet svar fra PLC'en og en ekstern slave, der ikke bekræftede (timeout/queued)
            who = "PLC'en" if confirmed == "no_answer" else source.device
            err = ServiceError(UNCERTAIN_STATUS, f"Intet svar fra {who} på skrivningen af {self._fmt_state(actual)} til "
                                                 f"'{tag_name}', og PLC'en viser nu {self._fmt_state(readback)} — "
                                                 "skrivningen er ikke bekræftet; kontrollér værdien")
            self._log(actor, ip, action, tag_name, detail, error=err, attempt=attempt)
            raise err
        if readback is None:
            warning = f"Skrevet og bekræftet af {source.device}, men værdien kunne ikke læses tilbage endnu"
        elif confirmed == "no_answer":
            warning = "PLC'en svarede ikke på skrivningen, men tilbagelæsningen viser den nye værdi"
        elif not self._same(readback, actual):
            warning = (f"PLC'en viser {readback} efter skrivning af {actual} — værdien er sandsynligvis "
                       "overskrevet af PLC'ens eget program (fx en ST-binding)")
        self._log(actor, ip, action, tag_name, detail, warning=warning, attempt=attempt)
        result = {"tag": tag_name, "written": actual, "readback": readback, "matches": not warning, "warning": warning}
        if toggle:
            result["from"] = detail["old"]  # værdien PLC'en havde lige før skiftet (læst under låsen)
        return result

    # ------------------------------------------------- byggesten til symboler (symbol_operate.py)

    async def write_value(self, tag_name: str, value: Any) -> Any:
        """Skriv én værdi uden tilbagelæsning og uden audit (symbolets betjening logger hele skiftet samlet).
        Samme omregning, min/max og tag-lås som `write`. → den skrevne tekniske værdi. Kaster ServiceError."""
        tag, source, runtime = self._prepare(tag_name)
        self._check_limits(tag, source, value)
        raw, actual = to_raw(value, source, tag["scale"], tag["offset"])
        async with self._locks.setdefault(tag_name, asyncio.Lock()):
            self.manager.write_guard.check(source.plc)   # NY-12: igen under låsen (spærringen kan være sat, mens vi ventede)
            try:
                confirmed = await self._write_raw(runtime, source, raw)
            except PlcError as exc:
                raise _write_error(exc, f"Skrivning til {tag_name} fejlede") from exc
            if confirmed != "ok":
                # Slaven bekræftede ikke (timeout/queued): skrivningen kan være udført — ikke "skrevet" (reviewer 3b)
                raise ServiceError(UNCERTAIN_STATUS, f"Skrivning til {tag_name}: {source.device} bekræftede ikke "
                                                     f"({confirmed}) — den kan være udført; kontrollér værdien")
            self._written(tag_name)
            try:   # én tilbagelæsning, så symbolet skifter med det samme (v4.4.2) — fejler den, gør pollingen det
                self._show(tag_name, await self._readback(runtime, source, tag))
            except PlcError:
                pass
        runtime.poke()
        return actual

    async def pulse_value(self, tag_name: str, value: Any, rest: Any, ms: int) -> None:
        """Puls på et register: værdi → vent `ms` → hvileværdi. Hvileværdien skrives ALTID — også hvis kaldet
        afbrydes, og også ved timeout på første skrivning (udfaldet er da ukendt, jf. `pulse`)."""
        tag, source, runtime = self._prepare(tag_name)
        self._check_limits(tag, source, value)
        self._check_limits(tag, source, rest)
        raw, _ = to_raw(value, source, tag["scale"], tag["offset"])
        rest_raw, _ = to_raw(rest, source, tag["scale"], tag["offset"])
        async with self._locks.setdefault(tag_name, asyncio.Lock()):
            self.manager.write_guard.check(source.plc)   # NY-12: igen under låsen — før noget noteres eller skrives
            first_error: PlcError | None = None
            self._pending(tag_name, source, rest_raw)
            try:
                await self._write_raw(runtime, source, raw)
            except PlcUnreachable as exc:
                first_error = exc
            except PlcError as exc:
                self._clear_unstarted(tag_name)
                raise _plc_error(exc, f"Puls på {tag_name} kunne ikke startes") from exc
            except ServiceError:
                self._clear_unstarted(tag_name)   # afvist før/uden skrivning (fx en ST-binding der ikke kan skrives)
                raise
            except asyncio.CancelledError:
                await self._rest_after_cancel(runtime, source, tag_name, rest_raw)
                raise
            try:
                if first_error is None:
                    await asyncio.sleep(ms / 1000)
            except asyncio.CancelledError:
                # Afbrudt under pulsen: nulstil, men lad annulleringen gå videre (en fejl her må ikke sluge den)
                try:
                    await self._write_rest(runtime, source, tag_name, rest_raw)
                except PlcError as exc:
                    log.error("Puls på %s afbrudt, og hvileværdien kunne ikke skrives: %s", tag_name, exc.message)
                raise
            try:
                await self._write_rest(runtime, source, tag_name, rest_raw)
            except PlcError as exc:
                raise _rest_error(exc, f"ADVARSEL: {tag_name} blev ikke sat tilbage til hvileværdien") from exc
            if first_error is not None:
                raise _write_error(first_error, f"Puls på {tag_name} kunne ikke bekræftes (hvileværdien er skrevet)")
        runtime.poke()

    async def toggle(self, actor: CurrentUser, ip: str, tag_name: str, allowed: set[str] | None = None,
                     expected: Any = None) -> dict[str, Any]:
        if allowed is not None and tag_name not in allowed:
            exc = ServiceError(403, f"Du har ikke adgang til at betjene '{tag_name}'")
            self._log(actor, ip, "toggle", tag_name, {}, error=exc)
            raise exc
        return await self.write(actor, ip, tag_name, None, action="toggle", allowed=allowed, toggle=True, expected=expected)

    async def pulse(self, actor: CurrentUser, ip: str, tag_name: str, ms: int,
                    allowed: set[str] | None = None) -> dict[str, Any]:
        if not 100 <= ms <= 10_000:
            raise ServiceError(400, "Pulslængde skal være 100-10000 ms")
        detail: dict[str, Any] = {"ms": ms}
        attempt: int | None = None
        try:
            tag, source, runtime = self._prepare(tag_name, allowed)
            if source.datatype == "real":
                raise ServiceError(400, "Puls kræver et til/fra-tag (coil eller heltals-register)")
            on_raw: Any = True if source.kind == "coil" else 1
            off_raw: Any = False if source.kind == "coil" else 0
            async with self._locks.setdefault(tag_name, asyncio.Lock()):
                self.manager.write_guard.check(source.plc)   # NY-12: igen under låsen — før noget noteres eller skrives
                self._pending(tag_name, source, off_raw)
                attempt = self.audit.begin(actor.username, ip, "pulse", tag_name, detail)   # spor FØR PLC-kaldet (BET-6)
                try:
                    await self._write_raw(runtime, source, on_raw)
                except PlcUnreachable as exc:
                    # Timeout/forbindelsesfejl: PLC'en kan have udført TÆND — kun svaret gik tabt. Send derfor
                    # SLUK alligevel, så en udgang aldrig efterlades tændt (BUGS v0.27.0 #1).
                    detail["on_result"] = "ukendt (timeout)"
                    try:
                        await self._write_rest(runtime, source, tag_name, off_raw)
                    except PlcError as off_exc:
                        raise _rest_error(off_exc, "ADVARSEL: pulsen kunne ikke bekræftes, og udgangen kunne ikke "
                                                   "sættes til fra — kontrollér udgangen") from off_exc
                    raise _write_error(exc, "Puls kunne ikke bekræftes (udgangen er sat til fra for en sikkerheds "
                                            "skyld)") from exc
                except PlcError as exc:
                    # PLC'en svarede og afviste: TÆND er ikke udført, så der er intet at nulstille
                    self._clear_unstarted(tag_name)
                    raise _plc_error(exc, "Puls kunne ikke startes") from exc
                except ServiceError:
                    self._clear_unstarted(tag_name)   # afvist før/uden skrivning (fx en ST-binding der ikke kan skrives)
                    raise
                except asyncio.CancelledError:
                    await self._rest_after_cancel(runtime, source, tag_name, off_raw)
                    raise
                # Nulstil ALTID — også hvis requesten afbrydes undervejs — og prøv igen ved fejl (F4)
                try:
                    await asyncio.sleep(ms / 1000)
                except asyncio.CancelledError:
                    try:   # en fejl her må ikke sluge annulleringen (pulsen står da som "ikke nulstillet")
                        await self._write_rest(runtime, source, tag_name, off_raw)
                    except PlcError as exc:
                        log.error("Puls på %s afbrudt, og udgangen kunne ikke nulstilles: %s", tag_name, exc.message)
                    raise
                try:
                    await self._write_rest(runtime, source, tag_name, off_raw)
                except PlcError as exc:
                    raise _rest_error(exc, "ADVARSEL: pulsen blev sat men IKKE nulstillet") from exc
            runtime.poke()
        except ServiceError as exc:
            self._log(actor, ip, "pulse", tag_name, detail, error=exc, attempt=attempt)
            raise
        except asyncio.CancelledError:
            if attempt is not None:
                self._log(actor, ip, "pulse", tag_name, detail, warning=INTERRUPTED, attempt=attempt, result=UNCERTAIN)
            raise
        except Exception:
            if attempt is not None:
                self._log(actor, ip, "pulse", tag_name, detail, warning=INTERNAL, attempt=attempt, result=UNCERTAIN)
            raise
        self._log(actor, ip, "pulse", tag_name, detail, attempt=attempt)
        return {"tag": tag_name, "ms": ms}
