"""Tid som kernefunktion (TID-3): SCADA som tidsserver for anlægget, og PLC'ernes ur.

Tre dele:
  * **Tidsserver på maskinen (chrony).** Tjenesten kører som almindelig bruger og kan hverken skrive chrony's opsætning eller
    ændre tidszonen. Den VALIDERER ønsket (servere, net, tidszone) og lægger `time.request` i `<data>/config/`; en root-hjælper
    (deploy/apply-time.sh, systemd .path) validerer igen, skriver chrony's drop-in atomisk og anvender den — samme mønster som
    netværk og genstart (services/netconfig.py, services/power.py). Status læses fra `<state>/time.json`, som root-hjælperen
    deploy/time-info.py skriver hvert 30. sekund (chronyc kræver root til fx klientlisten).
  * **Tidszone — én sandhed.** SCADA'ens tidszone (`schedule_engine.TZ`) vælges ved opstart: miljøvariablen SCADA_TZ, ellers den
    gemte (System › Konfiguration › Tid), ellers Europe/Copenhagen. Samme zone sættes på maskinen (timedatectl) og — som POSIX-streng
    — på PLC'erne. En ændring gælder først for SCADA'en efter en genstart af tjenesten; status viser forskellen (`restart_needed`).
  * **PLC'ernes ur** (kun via `plc/client.py`): `GET /api/ntp` hvert 5. minut → afvigelse mod SCADA'ens ur (svartiden trækkes fra),
    to alarmer (ikke synkroniseret / afviger mere end N s) med forsinkelse og hysterese, og "Brug SCADA som tidsserver" (POST
    /api/ntp, kun admin, audit med gammel → ny værdi). Tidszonen er adskilt i ØNSKET (`time`) og ANVENDT (`time_applied`, først når
    root-hjælperen har meldt, at maskinens tidszone er sat) — SCADA'en vælger sin tidszone ved opstart ud fra den anvendte.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
import zoneinfo
from importlib import resources
from pathlib import Path
from typing import Any, Callable

from ..aio import wait_for
from ..logthrottle import log_throttle
from ..plc.client import NTP_TEXT_MAX, NtpStatus
from ..plc.errors import PlcApiError, PlcError, PlcRateLimited, PlcUnreachable
from . import sysconfig
from .alarms import Condition
from .clock import Clock
from .endpoint import url_endpoint
from .errors import ServiceError
from .schedule_engine import TZ

log = logging.getLogger("scada.time")

MAX_SERVERS = 8              # højst så mange opstrøms tidsservere (hjælperen kontrollerer det samme tal)
MAX_NETS = 8                 # højst så mange net, der må hente tid
MIN_PREFIX = 8               # et net større end /8 er aldrig meningen ("alle")
PENDING_MAX_S = 120          # en anmodning ældre end dette er stale (hjælperen svarer ikke)
STATUS_FRESH_S = 180         # <state>/time.json er hvert 30. s; ældre end dette = ukendt
DRIFT_LIMITS = (2.0, 3600.0)  # PLC'ens epoch har sekundopløsning: under 2 s kan afvigelsen ikke måles pålideligt
DRIFT_DEFAULT_S = 5.0
SYNC_ALARM_DELAY_S = 600.0   # en PLC der ikke er synkroniseret (men skal være det) i så lang tid, alarmeres — ingen støj ved PLC-genstart
SYNC_ALARM_SAMPLES = 2       # …og mindst så mange målinger i træk
DRIFT_SAMPLES = 2            # afvigelsen skal ses i så mange målinger i træk
CLEAR_SAMPLES = 2            # og være væk i så mange, før alarmen ophører
DRIFT_CLEAR_FRAC = 0.5       # hysterese: alarmen ophører først under halvdelen af grænsen
PLC_NTP_INTERVAL_MIN = 60    # "Brug SCADA som tidsserver": PLC'en spørger hver time
APPLY_WHY = {"idle": "ingen bestilling", "queued": "venter på hjælperen", "running": "anvendes", "failed": "den mislykkedes", "stalled": "hjælperen svarer ikke"}
REFRESH_MIN_S = 10.0         # en manuel opdatering af PLC'ernes ur kører højst så ofte
RTT_MAX_S = 1.0              # en måling af PLC'ens ur med længere svartid kasseres (afvigelsen kan ikke måles pålideligt)
POLL_MIN_S = 60.0            # SCADA_TIME_PLC_S under dette hæves hertil (0 = slået fra)

_HOST = re.compile(r"^(?=.{1,253}\Z)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z")
_DOTTED = re.compile(r"^[0-9.]+\Z")
_IANA = re.compile(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}\Z")
_POSIX_TZ = re.compile(r"^[A-Za-z<][A-Za-z0-9+\-,./:<> ]{0,46}\Z")
_PLC_SERVER = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.:-]{0,45}[A-Za-z0-9])?\Z")
_SAFE = re.compile(r"[^A-Za-z0-9_.@-]")


# ---------------------------------------------------------------- tidszoner
_zones_cache: list[str] | None = None


def available_timezones() -> list[str]:
    """IANA-navne, som serveren kender (til listen i UI'et). Uden tidszonedata (fx en udviklingsmaskine) en tom liste."""
    global _zones_cache
    if _zones_cache is None:
        try:
            _zones_cache = sorted(z for z in zoneinfo.available_timezones() if _IANA.fullmatch(z) and not z.startswith(("posix/", "right/")))
        except Exception:    # noqa: BLE001 — en manglende tzdata må ikke vælte siden
            log.warning("Tidszonelisten kunne ikke læses", exc_info=True)
            _zones_cache = []
    return _zones_cache


def validate_timezone(raw: Any) -> str:
    """En IANA-tidszone (fx Europe/Copenhagen) som serveren kender. Afviser med en specifik besked (400)."""
    if not isinstance(raw, str) or not raw.strip():
        raise ServiceError(400, "Tidszone: vælg en tidszone, fx Europe/Copenhagen")
    name = raw.strip()
    if not _IANA.fullmatch(name):
        raise ServiceError(400, f"Tidszone: '{name[:40]}' er ikke et gyldigt tidszonenavn (fx Europe/Copenhagen)")
    zones = available_timezones()
    if zones and name not in zones:
        raise ServiceError(400, f"Tidszone: '{name}' findes ikke i serverens tidszonedata")
    try:
        zoneinfo.ZoneInfo(name)
    except Exception:    # noqa: BLE001 — ZoneInfoNotFoundError, ValueError, OSError
        raise ServiceError(400, f"Tidszone: '{name}' kan ikke indlæses på serveren") from None
    return name


def _tzif_bytes(name: str) -> bytes | None:
    for base in zoneinfo.TZPATH:
        p = Path(base) / name
        try:
            if p.is_file():
                return p.read_bytes()
        except OSError:
            continue
    try:    # udviklingsmaskiner uden systemets zoneinfo: tzdata-pakken
        return resources.files("tzdata.zoneinfo").joinpath(*name.split("/")).read_bytes()
    except (ModuleNotFoundError, FileNotFoundError, OSError, TypeError):
        return None


def posix_tz(name: str) -> str:
    """IANA-navn → POSIX TZ-streng, som PLC'ens NTP-opsætning kræver (fx 'CET-1CEST,M3.5.0,M10.5.0/3'). Læses fra den afsluttende
    linje i zoneinfo-filen (TZif v2+), så der ikke vedligeholdes en tabel. Kan den ikke udledes (eller er over PLC'ens 47 tegn),
    afvises med en specifik besked."""
    validate_timezone(name)
    data = _tzif_bytes(name)
    if not data or not data.startswith(b"TZif") or len(data) < 6 or data[4:5] < b"2":
        raise ServiceError(409, f"Tidszone: POSIX-reglen for '{name}' kan ikke læses på serveren — angiv tidszonen på PLC'en selv")
    footer = data.rstrip(b"\n").rsplit(b"\n", 1)[-1].decode("ascii", "replace").strip()
    if not footer or len(footer) > NTP_TEXT_MAX or not _POSIX_TZ.fullmatch(footer):
        raise ServiceError(409, f"Tidszone: '{name}' kan ikke skrives i PLC'ens format (POSIX-streng på højst {NTP_TEXT_MAX} tegn) — "
                                "angiv tidszonen på PLC'en selv")
    return footer


def has_rtc() -> bool:
    """Har maskinen et hardware-ur (RTC), der holder tiden gennem en strømafbrydelse? (Kun en indikation: /sys/class/rtc/rtc0.)"""
    try:
        return Path("/sys/class/rtc/rtc0").exists()
    except OSError:
        return False


def is_raspberry_pi() -> bool:
    try:
        return "Raspberry Pi" in Path("/proc/device-tree/model").read_text(errors="replace")
    except OSError:
        return False


def rtc_ack_needed() -> bool:
    """Skal nødkilden kvitteres? Ja uden hardware-ur — og altid på en Raspberry Pi: en Pi 5 har /sys/class/rtc/rtc0 også uden batteri, og
    om et batteri sidder på, kan maskinen ikke se."""
    return not has_rtc() or is_raspberry_pi()


def os_timezone() -> str | None:
    """Maskinens tidszone (symlinket /etc/localtime) — uden root. None på Windows eller uden symlink."""
    try:
        target = str(Path("/etc/localtime").resolve())
    except OSError:
        return None
    marker = "zoneinfo/"
    if marker not in target:
        return None
    name = target.split(marker, 1)[1]
    return name if _IANA.fullmatch(name) else None


# ---------------------------------------------------------------- validering
def validate_servers(raw: Any) -> list[str]:
    """Opstrøms tidsservere: værtsnavne eller IPv4-adresser. Tom liste = distributionens standard (Debian's pool)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ServiceError(400, "Tidsservere: skriv en liste")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ServiceError(400, "Tidsservere: hver server skal være tekst")
        name = item.strip().lower()
        if not name:
            continue
        _check_host(name, item, "Tidsserver", "som tidsserver")
        if name not in out:
            out.append(name)
    if len(out) > MAX_SERVERS:
        raise ServiceError(400, f"Tidsservere: højst {MAX_SERVERS}")
    return out


def _check_host(name: str, raw: str, label: str, use: str) -> None:
    """Et værtsnavn eller en IPv4-adresse (`name` er allerede strippet og med små bogstaver). Ingen loopback, link-local, multicast m.m."""
    if not _HOST.fullmatch(name):
        raise ServiceError(400, f"{label}: '{raw.strip()[:60]}' er ikke et gyldigt værtsnavn eller en IPv4-adresse")
    labels = name.rstrip(".").split(".")
    if not _DOTTED.fullmatch(name) and (labels[-1].isdigit() or re.fullmatch(r"0x[0-9a-f]*", labels[-1])):
        # talformer som 0x7f000001 / 0x7f.0.0.1 / 127.1 læses af inet_aton-agtige resolvere som IP (fx loopback) — RFC 3696 §2:
        # et værtsnavns sidste label er aldrig rent numerisk
        raise ServiceError(400, f"{label}: '{raw.strip()[:60]}' ligner en IP-adresse i en uventet talform — skriv den som a.b.c.d")
    if _DOTTED.fullmatch(name):
        try:
            ip = ipaddress.IPv4Address(name)
        except ValueError:
            raise ServiceError(400, f"{label}: '{name}' er ikke en gyldig IPv4-adresse") from None
        if ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.packed[0] == 0:
            raise ServiceError(400, f"{label}: {ip} kan ikke bruges {use}")
    if name in ("localhost", "localhost.localdomain"):
        raise ServiceError(400, f"{label}: 'localhost' kan ikke bruges {use}")


def validate_scada_address(raw: Any) -> str:
    """SCADA's adresse set fra PLC'erne (valgfri): én IPv4-adresse eller ét værtsnavn. Tom (eller None) = udled den fra ruten til PLC'en.
    Skrives til PLC'ens NTP-server-felt, så den må højst fylde PLC'ens 47 tegn."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ServiceError(400, "Adresse til PLC'erne: skriv en IPv4-adresse eller et værtsnavn")
    text = raw.strip()
    if not text:
        return ""
    name = text.lower()
    _check_host(name, text, "Adresse til PLC'erne", "som adresse til tidsserveren")
    if len(name) > NTP_TEXT_MAX or not _PLC_SERVER.fullmatch(name):
        raise ServiceError(400, f"Adresse til PLC'erne: højst {NTP_TEXT_MAX} tegn (PLC'ens felt til NTP-serveren)")
    return name


def validate_nets(raw: Any) -> list[str]:
    """Net (IPv4, CIDR), der må hente tid. En enkelt adresse bliver /32. Større end /8, loopback og multicast afvises."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ServiceError(400, "Net: skriv en liste")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ServiceError(400, "Net: hvert net skal være tekst")
        text = item.strip()
        if not text:
            continue
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}(/\d{1,2})?", text):
            raise ServiceError(400, f"Net: '{text[:40]}' er ikke et gyldigt IPv4-net (fx 192.168.1.0/24)")
        try:
            net = ipaddress.IPv4Network(text if "/" in text else f"{text}/32", strict=False)
        except ValueError:
            raise ServiceError(400, f"Net: '{text}' er ikke et gyldigt IPv4-net (fx 192.168.1.0/24)") from None
        if net.prefixlen < MIN_PREFIX:
            raise ServiceError(400, f"Net: {net} er for stort — præfikset skal være mindst /{MIN_PREFIX}")
        if net.network_address.packed[0] == 0 or net.network_address.is_unspecified or net.network_address.is_loopback or net.network_address.is_multicast \
                or net.network_address.is_link_local or net.network_address.is_reserved:
            raise ServiceError(400, f"Net: {net} kan ikke bruges")
        if str(net) not in out:
            out.append(str(net))
    if len(out) > MAX_NETS:
        raise ServiceError(400, f"Net: højst {MAX_NETS}")
    return out


def validate_time_config(values: dict[str, Any]) -> dict[str, Any]:
    """Hele opsætningen i fast form. Afviser med en specifik besked (400)."""
    serve, emergency, only = values.get("serve"), values.get("emergency", False), values.get("only_servers", False)
    if not isinstance(serve, bool):
        raise ServiceError(400, "Tilbyd tid: vælg til eller fra")
    if not isinstance(emergency, bool):
        raise ServiceError(400, "Nødkilde: vælg til eller fra")
    if not isinstance(only, bool):
        raise ServiceError(400, "Brug kun disse servere: vælg til eller fra")
    cfg: dict[str, Any] = {"servers": validate_servers(values.get("servers")), "only_servers": only, "serve": serve,
                           "allow": validate_nets(values.get("allow")), "emergency": emergency,
                           "timezone": validate_timezone(values.get("timezone"))}
    if only and not cfg["servers"]:
        raise ServiceError(400, "Brug kun disse servere: angiv mindst én tidsserver (ellers står maskinen uden tidskilde)")
    if serve and not cfg["allow"]:
        raise ServiceError(400, "Tilbyd tid: angiv mindst ét net, der må hente tid (fx PLC'ernes net)")
    if emergency and not serve:
        raise ServiceError(400, "Nødkilde: kræver, at SCADA tilbyder tid til anlægsnettet")
    return cfg


def validate_alarm_config(values: dict[str, Any]) -> dict[str, Any]:
    enabled, drift = values.get("enabled"), values.get("drift_s")
    if not isinstance(enabled, bool):
        raise ServiceError(400, "Alarmer: vælg til eller fra")
    lo, hi = DRIFT_LIMITS
    if isinstance(drift, bool) or not isinstance(drift, (int, float)) or drift != drift or not lo <= drift <= hi:
        raise ServiceError(400, f"Grænse for afvigelse: skriv et tal mellem {lo:g} og {hi:g} sekunder")
    return {"enabled": enabled, "drift_s": float(drift)}


def validate_plc_ntp(values: dict[str, Any]) -> dict[str, Any]:
    """Den ønskede NTP-opsætning på en PLC (alle fire felter). Længderne er PLC'ens (48 tegn inkl. afslutning)."""
    enabled, server, tz, interval = (values.get("enabled"), values.get("server"), values.get("timezone"),
                                     values.get("sync_interval_min"))
    if not isinstance(enabled, bool):
        raise ServiceError(400, "PLC'ens NTP: vælg til eller fra")
    if not isinstance(server, str) or not _PLC_SERVER.fullmatch(server.strip()) or len(server.strip()) > NTP_TEXT_MAX:
        raise ServiceError(400, f"NTP-server: 1-{NTP_TEXT_MAX} tegn, kun bogstaver, tal, punktum, kolon og bindestreg")
    if not isinstance(tz, str) or not _POSIX_TZ.fullmatch(tz.strip()) or len(tz.strip()) > NTP_TEXT_MAX:
        raise ServiceError(400, f"Tidszone (POSIX, fx CET-1CEST,M3.5.0,M10.5.0/3): 1-{NTP_TEXT_MAX} tegn")
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= 1440:
        raise ServiceError(400, "Synkroniseringsinterval: et helt tal mellem 1 og 1440 minutter")
    return {"enabled": enabled, "server": server.strip(), "timezone": tz.strip(), "sync_interval_min": interval}


def _clean(value: Any) -> str:
    return _SAFE.sub("", str(value))


def build_request(cfg: dict[str, Any], actor: str, req_id: str) -> str:
    """`NØGLE=værdi`-linjer til hjælperen. Alt er valideret; tegn uden for en sikker mængde fjernes dog også her."""
    lines = {
        "ID": _clean(req_id), "BY": _clean(actor)[:64] or "ukendt",
        "SERVERS": ",".join(_clean(s) for s in cfg["servers"]), "ONLY": "1" if cfg.get("only_servers") else "0",
        "SERVE": "1" if cfg["serve"] else "0",
        "ALLOW": ",".join(re.sub(r"[^0-9./]", "", n) for n in cfg["allow"]), "EMERGENCY": "1" if cfg["emergency"] else "0",
        "TIMEZONE": re.sub(r"[^A-Za-z0-9_+/-]", "", cfg["timezone"]),
    }
    return "".join(f"{k}={v}\n" for k, v in lines.items())


# ---------------------------------------------------------------- PLC'ens ur: beregninger (rene funktioner)
def clock_offset(epoch: int, sent_at: float, received_at: float) -> float:
    """PLC'ens ur minus SCADA'ens (sekunder, + = PLC'en er foran). PLC'ens `epoch` er hele sekunder (afkortet): det sande tidspunkt ligger
    i [epoch, epoch+1), så der regnes med epoch+0,5. SCADA'ens tid er midtpunktet af kaldet (svartiden deles ligeligt mellem
    afsendelse og modtagelse). Nøjagtighed: ca. ±0,5 s + halv svartid."""
    return (epoch + 0.5) - (sent_at + received_at) / 2.0


def plc_subnet_hint(base_url: Any) -> str:
    """Forslag til et net ud fra PLC'ens adresse (/24), '' hvis adressen ikke er en IPv4-adresse."""
    _scheme, host, _port = url_endpoint(base_url)
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return ""
    return str(ipaddress.IPv4Network(f"{ip}/24", strict=False))


def local_address_for(host: str, port: int | None) -> tuple[str, str]:
    """(SCADA'ens adresse på vejen til værten, værtens IPv4-adresse). En UDP-`connect` sender intet — kernen vælger blot
    udgangsadressen. Kaster OSError, hvis værten ikke kan slås op eller ikke kan nås med en rute."""
    infos = socket.getaddrinfo(host, port or 80, socket.AF_INET, socket.SOCK_DGRAM)
    ip = str(infos[0][4][0])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((ip, port or 80))
        return str(s.getsockname()[0]), ip


def _plc_error(exc: PlcError, what: str) -> ServiceError:
    if isinstance(exc, PlcUnreachable):
        return ServiceError(503, f"{what}: PLC'en svarer ikke — {exc.message}")
    if isinstance(exc, PlcRateLimited):
        return ServiceError(429, f"{what}: PLC'en er overbelastet — prøv igen om lidt")
    if isinstance(exc, PlcApiError) and exc.status in (404, 405):
        return ServiceError(409, f"{what}: PLC'ens firmware har ikke /api/ntp — opdatér PLC'en")
    if isinstance(exc, PlcApiError):
        return ServiceError(409, f"{what}: PLC'en afviste — {exc.message}")
    return ServiceError(502, f"{what}: {exc.message}")


# ---------------------------------------------------------------- tjenesten
class TimeService:
    def __init__(self, data_dir: Path, state_dir: Path | None = None, manager: Any = None, audit: Any = None, *,
                 poll_s: float = 300.0, stored: Callable[[], dict[str, dict[str, Any]]] | None = None,
                 clock: Clock | None = None) -> None:
        self.data_dir = data_dir
        self.dir = data_dir / "config"                                             # ejes af tjenesten: anmodningen
        self.state = state_dir or Path("/var/lib/hypervisionplc-scada-net")        # ejes af root: status, resultat
        self.manager = manager
        self.audit = audit
        self.poll_s = 0.0 if poll_s <= 0 else max(POLL_MIN_S, poll_s)    # højst hvert minut: PLC'ens rate-limit og dens ur ændrer sig langsomt
        self._request_lock = threading.Lock()
        self.stored = stored                  # alarmmotorens gemte tilstande (alarmer, der overlever en genstart)
        self.clock = clock or Clock(quiet=True)
        self.clock_state = "unknown"          # sidste måling (Clock.state kan starte en proces: kun i tråd)
        self.plc_clock: dict[str, dict[str, Any]] = {}       # PLC-nøgle → seneste måling
        self._alarm: dict[str, dict[str, Any]] = {}          # PLC-nøgle → alarmtilstand (tællere, aktive)
        self._restored: set[str] = set()
        self._first_eval = self.poll_s > 0        # (uden måling gentages gemte alarmer ikke for evigt)
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_refresh = 0.0
        self.polls = 0
        self.poll_errors = 0
        self.writes = {"ok": 0, "error": 0}

    # ------------------------------------------------------------- opsætning
    @property
    def enabled(self) -> bool:
        """Hjælperen er installeret (deploy/install.sh opretter markøren)."""
        return (self.state / "time-enabled").is_file()

    def config(self) -> dict[str, Any]:
        """Den gemte, ønskede opsætning (standard: ingen egne servere, tilbyder ikke tid, SCADA'ens tidszone)."""
        raw = sysconfig.read_settings(self.data_dir).get("time")
        raw = raw if isinstance(raw, dict) else {}
        cfg: dict[str, Any] = {"servers": [], "only_servers": False, "serve": False, "allow": [], "emergency": False, "timezone": TZ.key}
        try:
            cfg = {**validate_time_config({"servers": raw.get("servers"), "only_servers": raw.get("only_servers", False),
                                           "serve": raw.get("serve", False),
                                           "allow": raw.get("allow"), "emergency": raw.get("emergency", False),
                                           "timezone": raw.get("timezone") or TZ.key})}
        except ServiceError as exc:
            log.warning("Den gemte tidsopsætning er ugyldig og ignoreres: %s", exc.message)
        cfg["request_id"] = str(raw.get("request_id") or "")
        cfg["requested_at"] = float(raw["requested_at"]) if isinstance(raw.get("requested_at"), (int, float)) else 0.0
        return cfg

    def config_serve(self) -> bool:
        """Er SCADA sat op til at tilbyde tid? (Status: manglende chrony er kun et problem, hvis den skal bruges.)"""
        return bool(self.config()["serve"])

    def scada_address(self) -> str:
        """SCADA's angivne adresse set fra PLC'erne ('' = udledes fra ruten til hver PLC). En ugyldig gemt værdi ignoreres (med en advarsel)."""
        raw = sysconfig.read_settings(self.data_dir).get("time_scada_address")
        try:
            return validate_scada_address(raw.get("address") if isinstance(raw, dict) else None)
        except ServiceError as exc:
            if getattr(self, "_bad_address_warned", None) != exc.message:     # én advarsel pr. ugyldig værdi, ikke pr. kald/PLC
                self._bad_address_warned = exc.message
                log.warning("Den gemte adresse til PLC'erne er ugyldig og ignoreres: %s", exc.message)
            return ""

    def save_scada_address(self, raw: Any, actor: str = "") -> tuple[str, str]:
        """Gem adressen (valideret). Returnerer (gammel, ny). Skriver intet til PLC'erne — den bruges først, når 'Brug SCADA som tidsserver'
        køres. Ingen hjælper involveret, så den kan gemmes også uden tidshjælperen."""
        new = validate_scada_address(raw)
        with self._request_lock:        # læs-og-skriv under lås (to samtidige gemninger giver ellers en forkert 'gammel' i audit)
            old = self.scada_address()
            sysconfig.save_section(self.data_dir, "time_scada_address", {"address": new})
        log.warning("SCADA's adresse til PLC'erne ændret af %s: '%s' → '%s'", actor or "?", old, new)
        return old, new

    def alarm_config(self) -> dict[str, Any]:
        raw = sysconfig.read_settings(self.data_dir).get("time_alarm")
        try:
            return validate_alarm_config(raw if isinstance(raw, dict) else {"enabled": True, "drift_s": DRIFT_DEFAULT_S})
        except ServiceError:
            return {"enabled": True, "drift_s": DRIFT_DEFAULT_S}

    def save_alarm_config(self, values: dict[str, Any]) -> dict[str, Any]:
        clean = validate_alarm_config(values)
        sysconfig.save_section(self.data_dir, "time_alarm", clean)
        return clean

    # ------------------------------------------------------------- anmodning til root-hjælperen
    def _request_path(self) -> Path:
        return self.dir / "time.request"

    def _pending(self) -> bool:
        try:
            return time.time() - self._request_path().stat().st_mtime < PENDING_MAX_S
        except OSError:
            return False

    def request_apply(self, cfg: dict[str, Any], actor: str) -> dict[str, Any]:
        if not self.enabled:
            raise ServiceError(409, "Tidsopsætning via web er ikke installeret på denne maskine — opdatér SCADA'en (System › Opdatering) "
                                    "eller kør 'sh deploy/install.sh' som root én gang")
        with self._request_lock:        # to samtidige bestillinger må ikke dele tmp-filen
            if self._pending():
                raise ServiceError(409, "En tidsændring er allerede bestilt — vent et øjeblik")
            req_id = secrets.token_hex(4)
            now = time.time()
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / "time.request.tmp"
            tmp.write_text(build_request(cfg, actor, req_id), encoding="utf-8", newline="\n")
            # det ønskede gemmes før hjælperen ser anmodningen (formularen viser det ønskede, resultatet kommer fra hjælperen)
            sysconfig.save_section(self.data_dir, "time", {**cfg, "request_id": req_id, "requested_at": now})
            tmp.replace(self._request_path())      # først nu ser hjælperen den
        log.warning("Tidsopsætning anmodet af %s: servere=%s tilbyder=%s net=%s nødkilde=%s zone=%s", actor, cfg["servers"], cfg["serve"],
                    cfg["allow"], cfg["emergency"], cfg["timezone"])
        return self.apply_status()

    def _read_json(self, name: str) -> dict[str, Any] | None:
        try:
            data = json.loads((self.state / name).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def apply_status(self) -> dict[str, Any]:
        """Hvor langt er den seneste anmodning: queued | running | applied | failed | stalled | idle (+ hjælperens besked)."""
        cfg = self.config()
        result = self._read_json("time-apply.json")
        state, message = "idle", ""
        if self._request_path().exists():
            try:
                age = time.time() - self._request_path().stat().st_mtime
            except OSError:
                age = 0.0
            state = "stalled" if age > PENDING_MAX_S else "queued"
            if state == "stalled":
                message = "Hjælperen svarer ikke — er den installeret og kører systemd-enheden hypervisionplc-scada-time.path?"
        elif cfg["request_id"]:
            if result and str(result.get("id")) == cfg["request_id"]:
                state = "applied" if result.get("state") == "ok" else "failed"
                message = str(result.get("message") or "")
            else:
                state = "running" if time.time() - cfg["requested_at"] < 60 else "stalled"
                if state == "stalled":
                    message = "Intet resultat fra hjælperen — tjek 'journalctl -u hypervisionplc-scada-time' på maskinen"
        elif result:
            message = str(result.get("message") or "")
        self._note_applied(cfg, result)
        return {"state": state, "message": message, "busy": state in ("queued", "running"),
                "chrony": (result or {}).get("chrony", "") if result and str(result.get("id")) == cfg["request_id"] else "",
                "timezone": (result or {}).get("timezone", "") if result and str(result.get("id")) == cfg["request_id"] else "",
                "by": (result or {}).get("by", ""), "ts": (result or {}).get("ts")}

    def _note_applied(self, cfg: dict[str, Any], result: dict[str, Any] | None) -> None:
        """Den ANVENDTE tidszone (adskilt fra den ønskede): først når hjælperen har meldt, at tidszonen er sat på maskinen (changed/unchanged
        — uafhængigt af, om chrony-trinnet lykkedes), gemmes den som `time_applied`. SCADA'en vælger sin tidszone ved opstart ud fra den."""
        if not cfg["request_id"] or not result or str(result.get("id")) != cfg["request_id"] or result.get("timezone") not in ("changed", "unchanged"):
            return
        cur = sysconfig.read_settings(self.data_dir).get("time_applied")
        if isinstance(cur, dict) and cur.get("request_id") == cfg["request_id"]:
            return
        try:
            sysconfig.save_section(self.data_dir, "time_applied", {"timezone": cfg["timezone"], "request_id": cfg["request_id"]})
        except (ServiceError, OSError) as exc:
            log.warning("Den anvendte tidszone kunne ikke gemmes: %s", exc)

    # ------------------------------------------------------------- tidsserverens status (skrevet af root)
    def server_status(self) -> dict[str, Any] | None:
        """<state>/time.json (deploy/time-info.py). None = hjælperen har ikke kørt endnu / filen kan ikke læses. `fresh`: ikke ældre end
        STATUS_FRESH_S — en gammel fil viser stadig, men markeres."""
        raw = self._read_json("time.json")
        if raw is None:
            return None
        ts = raw.get("ts")
        age = time.time() - float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None
        raw["age_s"] = None if age is None else round(age, 1)
        raw["fresh"] = age is not None and age <= STATUS_FRESH_S
        return raw

    # ------------------------------------------------------------- urets sandhed
    def clock_info(self) -> dict[str, Any]:
        cfg = self.config()
        saved = sysconfig.saved_timezone(self.data_dir)
        os_tz = os_timezone()
        env_tz = os.environ.get("SCADA_TZ", "")
        return {"state": self.clock_state, "synced_once": self.clock.synced_once,
                "tz_scada": TZ.key, "tz_os": os_tz, "tz_saved": saved or None, "tz_env": env_tz or None,
                "tz_wanted": cfg["timezone"], "has_rtc": has_rtc(), "rtc_ack_needed": rtc_ack_needed(),
                # SCADA'en bruger sin tidszone fra opstart: en ændret (gemt) zone gælder først efter en genstart af tjenesten
                "restart_needed": bool(saved) and not env_tz and saved != TZ.key,
                "tz_mismatch": bool(os_tz) and os_tz != TZ.key,
                "now": time.time()}

    def status(self) -> dict[str, Any]:
        cfg = self.config()
        public = [n for n in cfg["allow"] if not ipaddress.IPv4Network(n).is_private] if cfg["serve"] else []
        apply = self.apply_status()
        server = self.server_status()
        # "Brug kun disse servere" er ønsket og anvendt, men chrony.conf har ingen udkommenterede linjer (fx gendannet af en pakkeopgradering)
        only_lost = bool(cfg["only_servers"] and apply["state"] == "applied" and server and server.get("fresh") and server.get("chrony_installed")
                         and not server.get("conf_disabled"))
        return {"enabled": self.enabled, "config": cfg, "scada_address": self.scada_address(), "apply": apply, "server": server, "only_lost": only_lost,
                "clock": self.clock_info(), "alarm": self.alarm_config(), "public_nets": public}

    # ------------------------------------------------------------- PLC'ernes ur
    def _runtime(self, key: str) -> Any:
        return self.manager.runtimes.get(key) if self.manager is not None else None

    def _plc_lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def run(self) -> None:
        """Opdaterer urets tilstand (i en tråd) hvert 30. s og måler PLC'ernes ur hvert `poll_s`. Første måling kort efter opstart."""
        await asyncio.sleep(20.0)
        next_poll = 0.0
        while True:
            try:
                self.clock_state = await asyncio.to_thread(self.clock.state)
                await asyncio.to_thread(self.apply_status)     # noterer en anvendt tidszone, også når ingen kigger på siden
                if self.poll_s > 0 and time.monotonic() >= next_poll:
                    next_poll = time.monotonic() + self.poll_s
                    await self.poll_plcs()
                log_throttle.ok("time.run", log, "Måling af tid og PLC-ure")
            except asyncio.CancelledError:
                raise
            except Exception:
                log_throttle.error("time.run", "Måling af tid og PLC-ure fejlede", exc_info=True, logger=log)
            await asyncio.sleep(30.0)

    async def poll_plcs(self, keys: list[str] | None = None) -> None:
        """Mål de PLC'er, der kører (ikke deaktiverede eller tabte): GET /api/ntp, serielt (PLC'ens rate-limit). Stopper ved 429."""
        if self.manager is None:
            return
        plcs = [p for p in self.manager.db.list_plcs() if keys is None or p["key"] in keys]
        names = {p["key"] for p in self.manager.db.list_plcs()}
        for gone in [k for k in self.plc_clock if k not in names]:
            self.plc_clock.pop(gone, None)
            self._alarm.pop(gone, None)
        cfg = self.alarm_config()
        for plc in plcs:
            key = plc["key"]
            runtime = self._runtime(key)
            if not plc["enabled"] or runtime is None:
                # deaktiveret eller uden runtime: måling og alarmtilstand ryddes (en gemt alarm for den rejses ikke igen)
                self.plc_clock.pop(key, None)
                self._alarm.pop(key, None)
                continue
            if runtime.status.state != "ok":
                # PLC'en svarer ikke: den har sin egen kommunikationsalarm. Målingen og alarmtilstanden bevares (ingen støj, og en
                # alarm ophører ikke, fordi PLC'en er nede) — men markeres som gammel.
                if key in self.plc_clock:
                    self.plc_clock[key] = {**self.plc_clock[key], "stale": True}
                continue
            async with self._plc_lock(key):
                try:
                    status = await wait_for(runtime.client.get_ntp(), timeout=15)
                except PlcRateLimited:
                    self.poll_errors += 1
                    log.info("PLC %s er overbelastet — resten af urmålingen venter til næste runde", key)
                    return
                except (PlcError, asyncio.TimeoutError) as exc:
                    self.poll_errors += 1
                    msg = exc.message if isinstance(exc, PlcError) else "tidsgrænse"
                    if isinstance(exc, PlcApiError) and exc.status in (404, 405):
                        self.plc_clock[key] = {"state": "unsupported", "message": "PLC'ens firmware har ikke /api/ntp",
                                               "checked_at": time.time(), "stale": False}
                    elif key in self.plc_clock:
                        self.plc_clock[key] = {**self.plc_clock[key], "stale": True, "message": msg}
                    log_throttle.error(f"time.plc.{key}", f"PLC {key}: uret kunne ikke læses: {msg}", logger=log)
                    continue
                log_throttle.ok(f"time.plc.{key}", log, f"PLC {key}: ur læst")
            self.polls += 1
            entry = self._entry(status)
            self.plc_clock[key] = entry
            self._evaluate(key, plc["name"], entry, cfg, time.time())
        self._first_eval = False
        self._restored = set()      # de gemte alarmer gælder kun den første måling efter en genstart

    def _entry(self, st: NtpStatus) -> dict[str, Any]:
        offset = clock_offset(st.epoch, st.sent_at, st.received_at) if st.synced and st.epoch is not None else None
        discarded = offset is not None and (st.received_at - st.sent_at) > RTT_MAX_S     # for lang svartid: målingen kasseres
        if discarded:
            offset = None
        return {"state": "ok", "message": "", "ntp": st.config(), "synced": st.synced, "sync_count": st.sync_count,
                "error_count": st.error_count, "offset_s": None if offset is None else round(offset, 2), "offset_discarded": discarded,
                "last_sync_age_s": None if st.last_sync_age_ms is None else round(st.last_sync_age_ms / 1000.0, 1),
                "rtt_s": round(st.received_at - st.sent_at, 3), "local_time": st.local_time, "checked_at": st.received_at,
                "stale": False}

    async def refresh(self, key: str | None = None) -> None:
        """Manuel opdatering fra UI'et: højst hver REFRESH_MIN_S (flere seere må ikke give PLC'en en byrde)."""
        if time.monotonic() - self._last_refresh < REFRESH_MIN_S:
            return
        self._last_refresh = time.monotonic()
        await self.poll_plcs([key] if key else None)

    # ------------------------------------------------------------- alarmer (hysterese)
    def _evaluate(self, key: str, name: str, entry: dict[str, Any], cfg: dict[str, Any], now: float) -> None:
        a = self._alarm.setdefault(key, {"name": name, "sync_bad": 0, "sync_since": None, "sync_ok": 0, "sync_active": False,
                                         "drift_bad": 0, "drift_ok": 0, "drift_active": False, "offset": None})
        a["name"] = name
        restored = {f"time:{key}:sync", f"time:{key}:drift"} & self._restored
        if not cfg["enabled"] or not entry["ntp"]["enabled"]:
            # alarmer slået fra, eller NTP slået fra på PLC'en (så skal den heller ikke være synkroniseret): alt ryddes
            a.update(sync_bad=0, sync_since=None, sync_ok=0, sync_active=False, drift_bad=0, drift_ok=0, drift_active=False)
            return
        # ikke synkroniseret
        if not entry["synced"]:
            a["sync_ok"] = 0
            a["sync_bad"] += 1
            if a["sync_since"] is None:
                a["sync_since"] = now
            held = f"time:{key}:sync" in restored
            if not a["sync_active"] and ((a["sync_bad"] >= SYNC_ALARM_SAMPLES and now - a["sync_since"] >= SYNC_ALARM_DELAY_S) or held):
                a["sync_active"] = True
            a["drift_bad"], a["drift_ok"] = 0, 0      # uden et ur at måle på (en aktiv afvigelsesalarm bevares, til PLC'en er synkroniseret igen)
            return
        a["sync_bad"], a["sync_since"] = 0, None
        a["sync_ok"] += 1
        if a["sync_active"] and a["sync_ok"] >= CLEAR_SAMPLES:
            a["sync_active"] = False
        # afvigelse — kun mod et ur, der er til at stole på
        if self.clock_state in ("invalid", "waiting") or entry["offset_s"] is None:
            return
        offset = float(entry["offset_s"])
        a["offset"] = offset
        limit = float(cfg["drift_s"])
        if abs(offset) > limit:
            a["drift_ok"] = 0
            a["drift_bad"] += 1
            if not a["drift_active"] and (a["drift_bad"] >= DRIFT_SAMPLES or f"time:{key}:drift" in restored):
                a["drift_active"] = True
        elif abs(offset) <= limit * DRIFT_CLEAR_FRAC:
            a["drift_bad"] = 0
            a["drift_ok"] += 1
            if a["drift_active"] and a["drift_ok"] >= CLEAR_SAMPLES:
                a["drift_active"] = False
        else:
            a["drift_ok"] = 0     # mellem grænsen og halvdelen: tilstanden bevares (hysterese)
            if not a["drift_active"]:
                a["drift_bad"] = 0

    def _plc_runs(self, key: str) -> bool:
        """Findes PLC'en, er den aktiveret, og kører dens runtime? (Uden manager, fx i en test af alarmerne alene: ja.)"""
        if self.manager is None:
            return True
        plc = self.manager.db.get_plc(key)
        return plc is not None and bool(plc.get("enabled", True)) and self._runtime(key) is not None

    def _stored_rows(self) -> dict[str, dict[str, Any]]:
        rows = self.stored() if self.stored else {}
        return {k: r for k, r in rows.items() if k.startswith("time:") and r.get("state") in ("active_unack", "active_ack")}

    def alarm_conditions(self, now: float) -> tuple[list[Condition], set[str]]:
        """Alarmkilde (som `HealthAlarms`): PLC-ur ikke synkroniseret, og PLC-ur afviger mere end N s."""
        if self.poll_s <= 0:
            return [], set()          # måling slået fra: ingen urålarmer (og gemte rejses ikke igen)
        if self._first_eval:
            # før første måling: gentag de gemte aktive alarmer, så de hverken ryddes eller rejses igen ved en genstart
            if not self._restored:
                self._restored = set(self._stored_rows())
            return [Condition(k, "", r.get("plc") or "", "sys", "SYS", None, r["message"], priority=r["priority"])
                    for k, r in self._stored_rows().items() if self._plc_runs(r.get("plc") or "")], set()
        conds: list[Condition] = []
        limit = self.alarm_config()["drift_s"]
        for k, r in self._stored_rows().items():
            # en PLC, der endnu ikke er målt siden opstarten (fx nede): dens gemte alarm bevares i stedet for at blive ryddet og rejst igen
            # — men kun for en PLC, der findes, er aktiveret og har en runtime (en deaktiveret PLC får ingen alarm om sit ur)
            plc = r.get("plc") or ""
            if plc and plc not in self._alarm and self.manager is not None and self._plc_runs(plc):
                conds.append(Condition(k, "", plc, "sys", "SYS", None, r["message"], priority=r["priority"]))
        for key, a in self._alarm.items():
            who = f"PLC {a['name']}"
            if a["sync_active"]:
                conds.append(Condition(f"time:{key}:sync", "", key, "sys", "SYS", None,
                                       f"{who}: uret er ikke synkroniseret med en tidsserver (NTP)", priority="medium"))
            if a["drift_active"] and a["offset"] is not None:
                conds.append(Condition(f"time:{key}:drift", "", key, "sys", "SYS", None,
                                       f"{who}: uret afviger {abs(a['offset']):.0f} s fra SCADA'ens (grænse {limit:g} s)", priority="medium"))
        return conds, set()

    # ------------------------------------------------------------- PLC-visning og -skrivning
    async def plc_rows(self) -> list[dict[str, Any]]:
        """Én række pr. PLC til tabellen: seneste urmåling og om 'Brug SCADA som tidsserver' er mulig (ellers hvorfor ikke)."""
        if self.manager is None:
            return []
        cfg, server = self.config(), self.server_status()
        rows = []
        for plc in self.manager.db.list_plcs():
            key = plc["key"]
            plan = await self._plan(plc, cfg, server)
            rows.append({"key": key, "name": plc["name"], "enabled": bool(plc["enabled"]), "running": self._runtime(key) is not None,
                         "base_url": plc["base_url"], "subnet_hint": plc_subnet_hint(plc["base_url"]),
                         "clock": self.plc_clock.get(key), "scada_address": plan["server"], "address_source": plan["source"],
                         "can_use_scada": plan["ok"], "why_not": plan["why"]})
        return rows

    async def _plan(self, plc: dict[str, Any], cfg: dict[str, Any], server: dict[str, Any] | None) -> dict[str, Any]:
        """Hvad 'Brug SCADA som tidsserver' ville skrive til PLC'en, og om det kan lade sig gøre nu. Alle forudsætninger tjekkes her
        (også før en samlet kørsel mod alle PLC'er)."""
        out: dict[str, Any] = {"ok": False, "why": "", "server": "", "plc_ip": "", "source": ""}
        if not plc["enabled"] or self._runtime(plc["key"]) is None:
            out["why"] = "PLC'en er deaktiveret eller kører ikke"
            return out
        if not cfg["serve"]:
            out["why"] = "SCADA tilbyder ikke tid endnu — slå 'Tilbyd tid til anlægsnettet' til og gem"
            return out
        apply = self.apply_status()
        if apply["state"] != "applied":
            out["why"] = ("Tidsopsætningen er endnu ikke anvendt på maskinen (" + (APPLY_WHY.get(apply["state"], apply["state"])) +
                          ") — gem og vent, til hjælperen har anvendt den")
            return out
        if server is None or not server.get("fresh"):
            out["why"] = "Tidsserverens status mangler eller er for gammel — hjælperen kører ikke, eller opdateringen er ikke installeret"
            return out
        if not server.get("chrony_active"):
            out["why"] = "Tidsserveren (chrony) kører ikke på maskinen — se Tidsserver ovenfor"
            return out
        if not server.get("serving"):
            out["why"] = "chrony har ingen allow-regel endnu — SCADA tilbyder ikke tid, selv om opsætningen er gemt"
            return out
        if self.clock_state in ("invalid", "waiting") or (self.clock_state == "unsynced" and not cfg["emergency"]):
            out["why"] = ("SCADA'ens eget ur er ikke til at stole på (ikke synkroniseret med en tidskilde) — vent, til uret er synkroniseret, "
                          "eller vælg nødkilde, hvis anlægget er isoleret")
            return out
        _scheme, host, port = url_endpoint(plc["base_url"])
        try:
            local, ip = await asyncio.to_thread(local_address_for, host, port)
        except OSError as exc:
            out["why"] = f"SCADA'ens adresse på vejen til PLC'en kan ikke findes ({exc})"
            return out
        given = self.scada_address()      # angivet (fx bag NAT): bruges i stedet for den udledte
        out["server"], out["plc_ip"], out["source"] = given or local, ip, "given" if given else "derived"
        nets = [ipaddress.IPv4Network(n) for n in cfg["allow"]]
        if not any(ipaddress.IPv4Address(ip) in n for n in nets):
            out["why"] = f"PLC'ens adresse {ip} ligger ikke i et net, SCADA tilbyder tid til — tilføj nettet under Tidsserver og gem"
            return out
        out["ok"] = True
        return out

    async def use_scada(self, key: str, actor: str, ip: str, persist: bool = True) -> dict[str, Any]:
        """'Brug SCADA som tidsserver' på én PLC: server = SCADA's adresse på PLC'ens net, tidszone = SCADA's (POSIX), interval 60 min."""
        plc = self.manager.db.get_plc(key) if self.manager is not None else None
        if plc is None:
            raise ServiceError(404, f"PLC '{key}' findes ikke")
        plan = await self._plan(plc, self.config(), self.server_status())
        if not plan["ok"]:
            raise ServiceError(409, plan["why"])
        new = {"enabled": True, "server": plan["server"], "timezone": posix_tz(TZ.key), "sync_interval_min": PLC_NTP_INTERVAL_MIN}
        return await self.set_plc_ntp(key, new, persist, actor, ip, via="use_scada")

    async def use_scada_all(self, actor: str, ip: str, persist: bool = True) -> dict[str, Any]:
        """Samme for alle kørende PLC'er, én ad gangen. Forudsætningerne (tidsserver, ur, tidszone) tjekkes før løkken; fejl pr. PLC
        samles og stopper ikke de andre — undtagen overbelastning (429), der stopper resten."""
        if self.manager is None:
            raise ServiceError(409, "Ingen PLC'er")
        cfg, server = self.config(), self.server_status()
        posix_tz(TZ.key)            # kaster, hvis tidszonen ikke kan skrives i PLC'ens format
        if not cfg["serve"]:
            raise ServiceError(409, "SCADA tilbyder ikke tid endnu — slå 'Tilbyd tid til anlægsnettet' til og gem")
        results: list[dict[str, Any]] = []
        stop = False
        for plc in self.manager.db.list_plcs():
            if not plc["enabled"]:
                continue
            if stop:
                results.append({"key": plc["key"], "ok": False, "skipped": True, "message": "Ikke forsøgt (en PLC var overbelastet)"})
                continue
            plan = await self._plan(plc, cfg, server)
            if not plan["ok"]:
                results.append({"key": plc["key"], "ok": False, "skipped": True, "message": plan["why"]})
                continue
            try:
                res = await self.use_scada(plc["key"], actor, ip, persist)
                results.append({"key": plc["key"], "ok": True, "skipped": False, "message": "", **{k: res[k] for k in ("old", "new", "persisted", "verified", "unchanged", "warning")}})
            except ServiceError as exc:
                results.append({"key": plc["key"], "ok": False, "skipped": False, "message": exc.message})
                stop = exc.status == 429
        return {"results": results}

    def _remote_gate(self, key: str, new: dict[str, Any], persist: bool, actor: str, ip: str, via: str) -> None:
        """NY-12: lokal/fjern-spærring gælder også PLC'ens NTP-opsætning (og "gem varigt"). Afvist (423) før noget sendes; auditeres som
        `rejected`. Uden manager/vagt (en test af tiden alene) er der intet at tjekke."""
        guard = getattr(self.manager, "write_guard", None) if self.manager is not None else None
        if guard is None:
            return
        try:
            guard.check(key)
        except ServiceError as exc:
            self.writes["error"] += 1
            if self.audit:
                self.audit.record(actor, ip, "plc.ntp", key, {"new": new, "persist": persist, "via": via}, "rejected", exc.message)
            raise

    async def set_plc_ntp(self, key: str, new: dict[str, Any], persist: bool, actor: str, ip: str, *, via: str = "manual") -> dict[str, Any]:
        """Skriv en NTP-opsætning til en PLC (og gem den varigt på PLC'en, hvis `persist`). Læser den gamle først (audit: gammel → ny),
        skriver spor FØR kaldet (audit.begin), læser tilbage og sammenligner. Returnerer old/new/persisted/verified/warning."""
        clean = validate_plc_ntp(new)
        self._remote_gate(key, clean, persist, actor, ip, via)
        runtime = self._runtime(key)
        if runtime is None:
            raise ServiceError(409, f"PLC '{key}' kører ikke (deaktiveret eller uden adgangskode) — tidsopsætningen kan ikke skrives")
        what = f"PLC {key}: NTP"
        async with self._plc_lock(key):
            try:
                before = await wait_for(runtime.client.get_ntp(), timeout=15)
            except (PlcError, asyncio.TimeoutError) as exc:
                raise (_plc_error(exc, what) if isinstance(exc, PlcError) else ServiceError(504, f"{what}: tidsgrænse")) from None
            self._remote_gate(key, clean, persist, actor, ip, via)   # NY-12: igen UNDER låsen og efter læsningen (kan være sat imens)
            old = before.config()
            detail: dict[str, Any] = {"old": old, "new": clean, "persist": persist, "via": via}
            if old == clean:
                # uændret: intet at skrive — men er "gem varigt" valgt, gemmes den (en tidligere kørsel uden flueben kan have efterladt den kun i RAM)
                warning, persisted = "", False
                if persist:
                    try:
                        await wait_for(runtime.client.save_config(), timeout=15)
                        persisted = True
                        if self.audit:
                            self.audit.record(actor, ip, "plc.ntp", key, {**detail, "persisted": True, "unchanged": True})
                    except (PlcError, asyncio.TimeoutError) as exc:
                        msg = exc.message if isinstance(exc, PlcError) else "tidsgrænse"
                        warning = f"Opsætningen er allerede sat, men kunne IKKE gemmes varigt på PLC'en ({msg})"
                return {"old": old, "new": clean, "persisted": persisted, "verified": True, "unchanged": True, "warning": warning}
            attempt = self.audit.begin(actor, ip, "plc.ntp", key, detail) if self.audit else None   # spor FØR PLC-kaldet
            warning = ""
            persisted = False
            try:
                await wait_for(runtime.client.set_ntp(**clean), timeout=15)
            except (PlcError, asyncio.TimeoutError, ValueError) as exc:
                self.writes["error"] += 1
                if isinstance(exc, ValueError):
                    err = ServiceError(400, str(exc))
                elif isinstance(exc, PlcError):
                    err = _plc_error(exc, what)
                    if isinstance(exc, PlcUnreachable) and not exc.not_sent:
                        err = ServiceError(504, f"{what}: intet svar fra PLC'en — ændringen kan være udført, kontrollér PLC'ens tidsopsætning")
                else:
                    err = ServiceError(504, f"{what}: tidsgrænse — ændringen kan være udført, kontrollér PLC'ens tidsopsætning")
                self._audit_finish(attempt, actor, ip, key, detail, "uncertain" if err.status == 504 else "error", err.message)
                raise err from None
            if persist:
                try:
                    await wait_for(runtime.client.save_config(), timeout=15)
                    persisted = True
                except (PlcError, asyncio.TimeoutError) as exc:
                    msg = exc.message if isinstance(exc, PlcError) else "tidsgrænse"
                    warning = (f"Opsætningen er anvendt på PLC'en, men kunne IKKE gemmes varigt ({msg}) — den går tabt ved en genstart af "
                               "PLC'en, til den gemmes på PLC'en")
            verified = False
            try:
                after = await wait_for(runtime.client.get_ntp(), timeout=15)
                verified = after.config() == clean
                if not verified:
                    warning = (warning + " " if warning else "") + (
                        f"PLC'en svarer med en anden opsætning end den sendte ({after.config()}) — kontrollér den på PLC'en "
                        "(en for lang tekst afkortes af PLC'en)")
                self.plc_clock[key] = self._entry(after)
            except (PlcError, asyncio.TimeoutError):
                warning = (warning + " " if warning else "") + "Opsætningen kunne ikke læses tilbage fra PLC'en"
            self.writes["ok"] += 1
            detail = {**detail, "persisted": persisted, "verified": verified}
            self._audit_finish(attempt, actor, ip, key, detail, "warning" if warning else "ok", warning)
            log.warning("PLC %s: NTP ændret af %s: %s → %s (gemt varigt: %s)", key, actor, old, clean, persisted)
            return {"old": old, "new": clean, "persisted": persisted, "verified": verified, "unchanged": False, "warning": warning}

    def _audit_finish(self, attempt: int | None, actor: str, ip: str, key: str, detail: dict[str, Any], result: str, message: str) -> None:
        if self.audit is None:
            return
        if attempt is not None:
            self.audit.finish(attempt, actor, ip, "plc.ntp", key, detail, result, message)
        else:
            self.audit.record(actor, ip, "plc.ntp", key, detail, result, message)

    # ------------------------------------------------------------- til Status og /metrics (kun hukommelse, ingen I/O)
    def summary(self) -> dict[str, Any]:
        plcs = [{"key": k, "ntp_enabled": bool(e.get("ntp", {}).get("enabled")), "synced": e.get("synced"), "offset_s": e.get("offset_s"),
                 "checked_at": e.get("checked_at"), "stale": bool(e.get("stale"))}
                for k, e in self.plc_clock.items() if e.get("state") == "ok"]
        return {"plcs": plcs, "clock": {"state": self.clock_state, "synced_once": self.clock.synced_once},
                "tz": {"scada": TZ.key, "os": os_timezone()}, "polls": self.polls, "poll_errors": self.poll_errors,
                "writes": dict(self.writes), "alarms": {k: {"sync": a["sync_active"], "drift": a["drift_active"]} for k, a in self._alarm.items()}}
