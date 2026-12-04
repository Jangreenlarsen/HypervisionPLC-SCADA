"""Systemhelbred (lag 3): hvordan har SCADA selv og PLC'erne det? Grundlag for System › Status, og senere /metrics.

Rene funktioner til vurderingen (`assess`), så grænserne kan testes uden en kørende server; `HealthService` holder de
løbende målinger (event-loop-lag, WebSocket-klienter) og samler et samlet billede af `app.state`.
Må ikke tale med PLC'er — kun læse, hvad runtimes allerede ved.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sqlite3
import subprocess
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import sysunits
from .backup_targets import DR_WARN_FACTOR, expected_interval_h
from .. import sdnotify
from ..config import read_version
from ..logthrottle import log_throttle

log = logging.getLogger(__name__)

LEVELS = ("ok", "warn", "error")

# Grænser for gul/rød. Samlet ét sted, så de er lette at finde og ændre.
LAG_WARN_S, LAG_ERROR_S = 0.25, 1.0          # event-loop-lag (maks. seneste minut)
DISK_WARN_FRAC, DISK_ERROR_FRAC = 0.10, 0.05
DISK_WARN_BYTES, DISK_ERROR_BYTES = 1_000_000_000, 200_000_000
MEM_WARN_FRAC = 0.10
TEMP_WARN_C, TEMP_ERROR_C = 75.0, 85.0
BACKUP_WARN_FACTOR = 1.5                      # ældre end 1,5 × backup-intervallet
DB_WARN_S = 0.2
THROTTLE_RECENT_S = 300.0
BACKUP_GRACE_S = 600.0                        # første automatiske backup tages 5 min efter start (backup.py)
CGROUP_WARN_FRAC = 0.75                       # af cgroup'ens MemoryMax (deploy/hypervisionplc-scada.service)
LAG_LOG_ERROR_S = 5.0                         # lag så langt, at det logges som fejl (watchdog-grænsen er 30 s)
WAL_WARN_BYTES = 256 * 1024 ** 2             # en WAL-fil så stor betyder, at SQLite ikke kan tømme den (en langvarig læsning blokerer)
RESTART_RECENT_S = 86400.0                    # en automatisk genstart er kun interessant, hvis den seneste ligger så kort tid tilbage
CERT_WARN_DAYS, CERT_ERROR_DAYS = 21, 7   # certifikatets levetid (Let's Encrypt fornyes ved 30 dage; gul/rød er en fornyelse, der er stoppet)

# Raspberry Pi `get_throttled`: bit 0 undervoltage, 1 frekvens begrænset, 2 throttlet, 3 blød temperaturgrænse;
# bit 16-19 er det samme "har været" siden opstart.
THROTTLE_NOW = {0: "undervoltage", 1: "frekvensen er begrænset", 2: "throttlet", 3: "blød temperaturgrænse"}
THROTTLE_PAST = {16: "undervoltage", 17: "frekvensen har været begrænset", 18: "har været throttlet",
                 19: "har ramt blød temperaturgrænse"}


def decode_throttled(value: int | None) -> dict[str, list[str]] | None:
    if value is None:
        return None
    return {"now": [t for b, t in THROTTLE_NOW.items() if value >> b & 1],
            "past": [t for b, t in THROTTLE_PAST.items() if value >> b & 1]}


POWER_FRESH_S = 300.0   # <state>/power.json (deploy/power-info.sh, hvert 30. s) ældre end dette er ukendt, ikke "i orden"


def read_throttled(state_dir: Path | None, now: float | None = None) -> dict[str, list[str]] | None:
    """Pi-strømstatus: først root-hjælperens fil <state>/power.json (tjenesten må ikke åbne /dev/vcio), ellers kernens sysfs-sti (findes ikke
    på alle kerner). None = ukendt (ikke en Pi, eller filen er for gammel/ugyldig)."""
    now = time.time() if now is None else now
    if state_dir is not None:
        try:
            raw = json.loads((state_dir / "power.json").read_text(encoding="utf-8"))
            if now - float(raw["ts"]) <= POWER_FRESH_S:
                return decode_throttled(int(raw["throttled"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    try:
        return decode_throttled(int(Path("/sys/devices/platform/soc/soc:firmware/get_throttled").read_text().strip(), 16))
    except (OSError, ValueError):
        return None


_time_cache: tuple[float, bool | None] = (0.0, None)


def read_time_sync() -> bool | None:
    """Er serverens ur synkroniseret med en tidsserver (NTP)? None = kan ikke afgøres (ingen systemd/timedatectl, fx på Windows).
    Alarmer, trends og audit bygger på serverens tid. Svaret huskes i 60 s (Status spørger tit; timedatectl er en proces)."""
    global _time_cache
    now = time.monotonic()
    if now - _time_cache[0] < 60 and _time_cache[0] > 0:
        return _time_cache[1]
    val: bool | None = None
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True,
                             timeout=3).stdout.strip().lower()
        val = True if out == "yes" else False if out == "no" else None
    except (OSError, subprocess.SubprocessError):
        val = None
    _time_cache = (now, val)
    return val


def parse_rss(text: str) -> dict[str, int] | None:
    """VmRSS/VmHWM (kB i /proc/<pid>/status) → {"rss": bytes, "rss_peak": bytes}. None hvis VmRSS ikke findes."""
    vals: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("VmRSS", "VmHWM"):
            try:
                vals[key] = int(rest.split()[0]) * 1024
            except (ValueError, IndexError):
                pass
    if "VmRSS" not in vals:
        return None
    return {"rss": vals["VmRSS"], "rss_peak": vals.get("VmHWM", vals["VmRSS"])}


def _read_int(path: Path) -> int | None:
    """Et heltal fra en cgroup-fil; None hvis filen mangler eller indeholder "max" (intet loft)."""
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def read_cgroup(proc_cgroup: Path = Path("/proc/self/cgroup"), root: Path = Path("/sys/fs/cgroup")) -> dict[str, int | None]:
    """Tjenestens egen cgroup (cgroup v2): hukommelsesforbrug, loft (MemoryMax) og antal OOM-drab. Alt None hvis det ikke kan læses."""
    out: dict[str, int | None] = {"cgroup_current": None, "cgroup_max": None, "oom_kills": None}
    try:
        rel = next((line[3:] for line in proc_cgroup.read_text().splitlines() if line.startswith("0::")), None)
    except OSError:
        return out
    if rel is None:
        return out
    base = root / rel.strip().lstrip("/")
    out["cgroup_current"] = _read_int(base / "memory.current")
    out["cgroup_max"] = _read_int(base / "memory.max")
    try:
        for line in (base / "memory.events").read_text().splitlines():
            key, _, val = line.partition(" ")
            if key == "oom_kill" and val.strip().isdigit():
                out["oom_kills"] = int(val)
    except OSError:
        pass
    return out


def read_process_memory() -> dict[str, int | None] | None:
    """SCADA-processens hukommelse: RSS/peak og cgroup'ens tal. None på Windows (ingen /proc)."""
    try:
        rss = parse_rss(Path("/proc/self/status").read_text())
    except OSError:
        return None
    if rss is None:
        return None
    return {**rss, **read_cgroup()}


def read_host(state_dir: Path | None = None) -> dict[str, Any]:
    """Hukommelse, belastning, CPU-temperatur, Pi-throttling og urets synkronisering. Det der ikke findes (fx på Windows) er None."""
    host: dict[str, Any] = {"mem_total": None, "mem_available": None, "load": None, "cpu_temp_c": None, "throttled": None,
                            "time_sync": None}
    try:
        info: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                info[key] = int(rest.split()[0]) * 1024
        host["mem_total"], host["mem_available"] = info.get("MemTotal"), info.get("MemAvailable")
    except (OSError, ValueError):
        pass
    try:
        host["load"] = [float(x) for x in Path("/proc/loadavg").read_text().split()[:3]]
    except (OSError, ValueError):
        pass
    try:
        host["cpu_temp_c"] = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip()) / 1000.0
    except (OSError, ValueError):
        pass
    host["throttled"] = read_throttled(state_dir)
    host["time_sync"] = read_time_sync()
    return host


def read_tls(state_dir: Path, now: float | None = None) -> dict[str, Any] | None:
    """Metadata om det certifikat nginx bruger (skrevet af deploy/cert-deploy.sh til <state>/cert.json). Dage tilbage regnes her,
    så tallet er rigtigt, selv om filen er gammel. None hvis der ikke er en fil (ingen nginx/TLS) eller den ikke kan læses."""
    try:
        raw = json.loads((state_dir / "cert.json").read_text(encoding="utf-8"))
        expires = datetime.strptime(str(raw["not_after"]), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc).timestamp()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    now = time.time() if now is None else now
    return {"issuer": raw.get("issuer", ""), "subject": raw.get("subject", ""), "self_signed": bool(raw.get("self_signed")),
            "fingerprint": raw.get("fingerprint", ""), "not_after_ts": expires, "days_left": int((expires - now) // 86400)}


def check_db_integrity(db_path: Path) -> dict[str, Any]:
    """`PRAGMA quick_check` på scada.db efter opstart (DRI-1, køres i en tråd) → {"ok", "detail", "ts"}.

    ok=False ("beskadiget", logges kritisk): quick_check svarer andet end "ok", eller SQLite afviser selve filen som skadet
    (DatabaseError: "file is not a database", "malformed"). ok=None (advarsel): tjekket kunne ikke køres (låst, ingen adgang, I/O) —
    det siger intet om skade. Vises på System › Status (assess); tjenesten kører videre (en automatisk gendannelse er farligere)."""
    from ..storage.db import quick_check
    t0 = time.monotonic()
    try:
        res = quick_check(db_path)
    except (sqlite3.OperationalError, OSError) as exc:
        log.warning("Databasens integritet kunne ikke kontrolleres (quick_check): %s", exc)
        return {"ok": None, "detail": f"tjekket kunne ikke køres: {exc}"[:300], "ts": time.time()}
    except sqlite3.DatabaseError as exc:
        res = f"SQLite afviser filen: {exc}"
    ok = res == "ok"
    if ok:
        log.info("Databasen er hel (quick_check på %.1f s)", time.monotonic() - t0)
    else:
        log.critical("DATABASEN ER BESKADIGET (quick_check): %s — gendan en backup (System › Backup eller scada-tool backup restore)", res)
    return {"ok": ok, "detail": "" if ok else res[:300], "ts": time.time()}


def _problem(level: str, area: str, message: str, code: str | None = None) -> dict[str, str]:
    """`code` identificerer problemet (bruges som alarmnøgle `sys:<code>`); standard = området."""
    return {"level": level, "area": area, "message": message, "code": code or area}


def _time_problems(d: dict[str, Any]) -> list[dict[str, str]]:
    """Tidsserveren (chrony) og tidszonen (TID-3). Kun det, der er målt: uden hjælperens status (ældre installation, Windows) intet."""
    out: list[dict[str, str]] = []
    srv = d.get("time_server")
    if srv and srv.get("fresh"):
        # Manglende chrony er kun et problem, hvis SCADA skal tilbyde tid, eller ingen anden tidsdæmon holder uret (systemd-timesyncd,
        # ntpsec …): ellers er det valgt, og uret er i orden (kortet Ur (NTP) viser det)
        needed = bool(srv.get("serving")) or bool(d.get("time_serve_wanted")) or (
            srv.get("ntp_synchronized") is not True and not srv.get("timesyncd_active"))
        if srv.get("chrony_installed") is False and needed:
            out.append(_problem("warn", "host", "Tidsserveren (chrony) er ikke installeret — SCADA kan ikke tilbyde tid til PLC'erne, og uret synkroniseres "
                                                "kun, hvis maskinen har en anden tidstjeneste. Installér med 'sudo apt install chrony' "
                                                "(eller opdatér SCADA'en med internetadgang).", "chrony"))
        elif srv.get("chrony_installed") is not False and srv.get("serving") and srv.get("chrony_active") is False:
            out.append(_problem("warn", "host", "SCADA er sat til at tilbyde tid, men tidsserveren (chrony) kører ikke på maskinen — "
                                                "se 'systemctl status chrony'.", "chrony"))
    clock = ((d.get("time") or {}).get("tz") or {})
    if clock.get("os") and clock.get("scada") and clock["os"] != clock["scada"]:
        out.append(_problem("warn", "host", f"Maskinens tidszone ({clock['os']}) er en anden end SCADA'ens ({clock['scada']}) — tider i systemloggen "
                                            "afviger fra dem i SCADA. Ret det under System › Konfiguration › Tid.", "tz"))
    return out


def assess(d: dict[str, Any]) -> dict[str, Any]:
    """Ud fra målingerne: samlet niveau (ok/warn/error) og en liste af problemer med dansk tekst."""
    problems: list[dict[str, str]] = []
    now = d.get("now", time.time())

    for plc in d.get("plcs", []):
        name = plc["name"]
        if not plc["enabled"]:
            continue
        if plc["state"] == "error":
            problems.append(_problem("error", "plc", f"PLC {name}: kommunikation tabt — {plc['message']}"))
        elif plc["state"] == "stopped" and plc.get("attention"):
            problems.append(_problem("error", "plc", f"PLC {name}: ikke startet — {plc['message']}"))
        else:
            for p in plc.get("partial") or []:
                problems.append(_problem("warn", "plc", f"PLC {name}: {p['what']} svarer ikke ({p['tags']} tag) — {p['message']}"))
            lt = plc.get("last_throttled")
            if lt is not None and now - lt < THROTTLE_RECENT_S:
                problems.append(_problem("warn", "plc", f"PLC {name}: har bedt om færre kald (rate-limit) for nylig"))

    lag = d.get("loop", {}).get("lag_max_s")
    if lag is not None:
        if lag >= LAG_ERROR_S:
            problems.append(_problem("error", "server", f"Serveren var optaget i {lag:.1f} s uden at svare (event-loop-lag)", "loop_lag"))
        elif lag >= LAG_WARN_S:
            problems.append(_problem("warn", "server", f"Serveren var kortvarigt optaget ({lag * 1000:.0f} ms event-loop-lag)", "loop_lag"))

    db_s = d.get("db", {}).get("latency_s")
    if d.get("db", {}).get("ok") is False:
        problems.append(_problem("error", "database", f"Databasen svarer ikke: {d['db'].get('error', '')}"))
    elif db_s is not None and db_s >= DB_WARN_S:
        problems.append(_problem("warn", "database", f"Databasen er langsom ({db_s * 1000:.0f} ms)"))
    integ = d.get("db_integrity")
    if integ is not None and integ.get("ok") is False:
        problems.append(_problem("error", "database", f"Databasen er beskadiget (quick_check ved opstart): {integ.get('detail') or 'ukendt fejl'}"
                                                      " — gendan en backup (System › Backup eller scada-tool backup restore)", "db_integrity"))
    elif integ is not None and integ.get("ok") is None:
        problems.append(_problem("warn", "database", f"Databasens integritet kunne ikke kontrolleres ved opstart ({integ.get('detail') or 'ukendt'})"
                                                     " — prøv igen med en genstart af tjenesten, eller kør 'scada-tool check'", "db_integrity"))

    ru = (d.get("trends") or {}).get("rollup") or {}
    if ru.get("last_error"):
        problems.append(_problem("warn", "database", f"Nedsampling af gammel trend-historik fejler (rå historik slettes ikke, før den er rullet op): "
                                                     f"{ru['last_error']}", "trend_rollup"))
    elif (ru.get("lag_s") or 0) > 2 * 86400:
        problems.append(_problem("warn", "database", f"Nedsamplingen af trend-historik er {ru['lag_s'] / 86400:.0f} døgn bagud — rå historik "
                                                     "slettes ikke, før den er rullet op, så trend-databasen vokser (tjek disk og log)", "trend_rollup"))

    disk = d.get("disk")
    if disk:
        frac = disk["free"] / disk["total"] if disk["total"] else 1.0
        free_gb = disk["free"] / 1e9
        if frac < DISK_ERROR_FRAC or disk["free"] < DISK_ERROR_BYTES:
            problems.append(_problem("error", "disk", f"Næsten fuld disk: {free_gb:.2f} GB ledig ({frac * 100:.0f} %)"))
        elif frac < DISK_WARN_FRAC or disk["free"] < DISK_WARN_BYTES:
            problems.append(_problem("warn", "disk", f"Lav ledig plads: {free_gb:.2f} GB ({frac * 100:.0f} %)"))

    host = d.get("host", {})
    if host.get("mem_total") and host.get("mem_available") is not None:
        if host["mem_available"] / host["mem_total"] < MEM_WARN_FRAC:
            problems.append(_problem("warn", "host", f"Lidt hukommelse tilbage ({host['mem_available'] / 1e6:.0f} MB ledig)", "mem"))
    temp = host.get("cpu_temp_c")
    if temp is not None:
        if temp >= TEMP_ERROR_C:
            problems.append(_problem("error", "host", f"CPU'en er meget varm ({temp:.0f} °C)", "temp"))
        elif temp >= TEMP_WARN_C:
            problems.append(_problem("warn", "host", f"CPU'en er varm ({temp:.0f} °C)", "temp"))
    from .clock import install_floor   # (clock importerer health)
    if host.get("time_sync") is not True and time.time() < install_floor():
        problems.append(_problem("error", "host", "Serverens ur står før installationen og er med sikkerhed forkert — ugeprogrammer "
                                                  "og trend-oprydning venter. Tjek netværk og tidsserver (NTP).", "time"))
    elif host.get("time_sync") is False:
        problems.append(_problem("warn", "host", "Uret er ikke synkroniseret med en tidsserver (NTP) — tidspunkter i alarmer, trends og "
                                                 "audit kan være forkerte. Tjek netværk og tidsserver (System › Konfiguration).", "time"))
    problems.extend(_time_problems(d))
    proc = d.get("process") or {}
    cur, cap = proc.get("cgroup_current"), proc.get("cgroup_max")
    if cur is not None and cap and cur > cap * CGROUP_WARN_FRAC:
        problems.append(_problem("warn", "server", f"SCADA-tjenesten bruger meget hukommelse ({cur / 1e6:.0f} MB af loftet på {cap / 1e6:.0f} MB) "
                                                   "— når den loftet, genstarter systemet tjenesten", "rss"))
    if (proc.get("oom_kills") or 0) > 0:
        n = proc["oom_kills"]
        problems.append(_problem("warn", "server", f"SCADA er blevet genstartet pga. hukommelsesloftet {n} gang{'e' if n != 1 else ''}", "oom"))
    for did, why in ((d.get("flow") or {}).get("limited") or {}).items():    # PERF-5: en tegning over flow-grænsen (vises, til den er rettet)
        problems.append(_problem("warn", "server", f"Flowberegning, tegningen '{did}': {why}. Det sidste flow-resultat bevares", "flow_limit"))
    env = d.get("env_warnings") or []
    if env:        # DRI-9: tastefejl i miljøfilen — vises, aldrig tavst
        problems.append(_problem("warn", "server", f"Miljøfilen /etc/hypervisionplc-scada.env har {len(env)} advarsel{'er' if len(env) != 1 else ''}: "
                                                   f"{'; '.join(env[:3])}{' …' if len(env) > 3 else ''} — ret den og genstart tjenesten", "env"))

    # DRI-8: systemd-enhederne, flere mounts og databasernes WAL
    un = d.get("units") or {}
    sc = un.get("scada") or {}
    if sc.get("result") == "oom-kill" and "oom" not in {p["code"] for p in problems}:
        problems.append(_problem("warn", "server", "SCADA-tjenesten blev sidst dræbt af hukommelsesloftet (systemd: oom-kill)", "oom"))
    if (sc.get("restarts") or 0) > 0 and d.get("uptime_s", 0) < RESTART_RECENT_S:
        n = sc["restarts"]
        problems.append(_problem("warn", "server", f"SCADA-tjenesten er genstartet automatisk {n} gang{'e' if n != 1 else ''} siden sidste manuelle start "
                                                   "(nedbrud, hukommelsesloft eller watchdog) — se årsagen: scada-tool logs --fejl", "restarts"))
    llm = un.get("llm") or {}
    if llm.get("oom") or (llm.get("oom_kills") or 0) > 0 or llm.get("result") == "oom-kill":   # (systemd: Result=oom-kill, eller cgroup'ens tæller)
        n = llm.get("oom_kills") or 0
        problems.append(_problem("warn", "assist", "Hjælperens LLM-tjeneste er løbet tør for hukommelse"
                                                   + (f" ({n} gang{'e' if n != 1 else ''} siden den startede)" if n else "") +
                                                   " — vælg en mindre model eller en større hardwareprofil (System › Hjælper)", "llm_oom"))
    failed = un.get("failed") or []
    if failed:
        problems.append(_problem("warn", "server", f"{len(failed)} af SCADA's systemd-enheder er fejlet: {', '.join(failed[:5])}"
                                                   f"{' …' if len(failed) > 5 else ''} — se: systemctl status {failed[0]}", "units_failed"))
    for m in d.get("mounts") or []:
        if m.get("fstype") in ("tmpfs", "ramfs", "devtmpfs"):
            continue      # RAM-diske (fx log2ram på en Pi) er små af natur og tømmes af systemet — ingen advarsel
        # kun brøken: de faste byte-grænser (1 GB / 200 MB) passer til datadisken, ikke til en lille /var/log- eller backup-partition
        mfrac = m["free"] / m["total"] if m["total"] else 1.0
        if mfrac < DISK_ERROR_FRAC:
            level = "error"
        elif mfrac < DISK_WARN_FRAC:
            level = "warn"
        else:
            continue
        problems.append(_problem(level, "disk", f"{'Næsten fuld' if level == 'error' else 'Lav ledig plads på'} {m['label']} ({m['path']}): "
                                                f"{m['free'] / 1e9:.2f} GB ledig ({mfrac * 100:.0f} %)", f"disk_{m['label']}"))
    for name, f in (d.get("db_files") or {}).items():
        if (f.get("wal_bytes") or 0) > WAL_WARN_BYTES:
            problems.append(_problem("warn", "database", f"Databasens skrivelog ({name}) er {f['wal_bytes'] / 1e6:.0f} MB — SQLite kan ikke tømme den "
                                                         "(en langvarig læsning holder den åben); genstart tjenesten, hvis det varer ved", f"wal_{name}"))
    thr = host.get("throttled")
    if thr:
        if thr["now"]:
            problems.append(_problem("error", "host", "Strøm/varme lige nu: " + ", ".join(thr["now"]), "power"))
        elif thr["past"]:
            problems.append(_problem("warn", "host", "Siden opstart: " + ", ".join(thr["past"]), "power_past"))

    tls = d.get("tls")
    if tls:
        days = tls["days_left"]
        who = "Selvsigneret certifikat" if tls["self_signed"] else "Certifikatet"
        if days < 0:
            problems.append(_problem("error", "tls", f"{who} er udløbet (browsere afviser siden)"))
        elif days < CERT_WARN_DAYS:
            level = "error" if days < CERT_ERROR_DAYS else "warn"
            hint = "" if tls["self_signed"] else " — tjek fornyelsen: hypervision-letsencrypt status"
            problems.append(_problem(level, "tls", f"{who} udløber om {days} dage{hint}"))

    fit = d.get("assist_fit")
    if fit and not fit.get("fits", True):      # DRI-4: den installerede model kan sprænge hukommelsesloftet (kører videre)
        problems.append(_problem("warn", "assist", f"Hjælperens model ({fit.get('name') or fit.get('id')}) kan overstige hukommelsesloftet: "
                                                   f"{fit.get('reason')}. Vælg en mindre model eller en større hardwareprofil "
                                                   "(System › Hjælper)", "llm_mem"))
    unit = d.get("assist_unit")
    if unit and unit.get("gave_up"):
        problems.append(_problem("warn", "assist", "Hjælperen er stoppet efter gentagne nedbrud (fx for lidt hukommelse) — tryk Slå til "
                                                   "under System › Hjælper", "llm_down"))

    for channel, error in (d.get("notify") or {}).items():
        label = {"webhook": "webhook", "email": "e-mail"}.get(channel, channel)
        problems.append(_problem("warn", "notify", f"Notifikation via {label} kan ikke sendes: {error}", f"notify_{channel}"))

    esc_problem = (d.get("escalation") or {}).get("problem")       # NY-4: eskalering mislykkes eller holdes tilbage af loftet
    if esc_problem:
        problems.append(_problem("warn", "notify", esc_problem, "notify_escalation"))     # (sys:notify* giver aldrig selv en notifikation)

    for name, error in (d.get("backup_failing") or {}).items():
        problems.append(_problem("warn", "backup", f"Backup til '{name}' fejler: {error}", f"backup_target_{name}"))

    sec = d.get("secrets")      # DRI-7: secrets.json var ødelagt (intet indhold, kun filnavnet på den sikrede kopi)
    if sec and sec.get("kind") in ("corrupt", "restored"):
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(sec["at"])) if sec.get("at") else "ukendt tidspunkt"
        tail = f" Den ødelagte fil er gemt som {sec.get('quarantine')}. Meldingen står, til tjenesten genstartes."
        if sec["kind"] == "corrupt":
            problems.append(_problem("error", "secrets", f"secrets.json blev fundet ødelagt ({when}), og der fandtes ingen brugbar .bak — SCADA kører uden "
                                     f"hemmeligheder: PLC-adgangskoder, notifikations- og backup-adgangskoder skal sættes igen.{tail}", "secrets_corrupt"))
        else:
            problems.append(_problem("warn", "secrets", f"secrets.json blev fundet ødelagt ({when}) og er gendannet fra .bak "
                                     f"(ændringer siden forrige gemning kan mangle).{tail}", "secrets_restored"))

    space = d.get("backup_space") or {}
    if space:        # DRI-3: en backup/et trend-øjebliksbillede blev sprunget over, fordi disken er for fuld
        text = " ".join(str(p.get("message", "")) for _, p in sorted(space.items()))
        problems.append(_problem("error", "backup", f"Backup sprunget over (for lidt plads): {text}", "backup_space"))

    backup = d.get("backup", {})
    interval_h = backup.get("interval_h") or 0
    if interval_h > 0:
        age = backup.get("last_age_s")
        if age is None:
            # den første automatiske backup tages først nogle minutter efter start — ingen advarsel før da (falsk alarm)
            if d.get("uptime_s", 0) >= BACKUP_GRACE_S:
                problems.append(_problem("warn", "backup", "Der er endnu ikke taget nogen automatisk backup"))
        elif age > interval_h * 3600 * BACKUP_WARN_FACTOR:
            problems.append(_problem("warn", "backup", f"Seneste backup er {age / 3600:.0f} timer gammel"))

    dr = d.get("backup_dr")
    if dr and (dr.get("interval_h") or 0) > 0 and d.get("uptime_s", 0) >= BACKUP_GRACE_S:
        # DRI-2: uden en katastrofekopi uden for maskinen (brugere, audit) kan en ny maskine ikke overtage, hvis denne går tabt
        if not dr.get("targets"):
            problems.append(_problem("warn", "backup", "Der sendes ingen katastrofekopi af databasen (med brugere) til en ekstern destination — "
                                                       "går maskinen tabt, mister du brugerne. Slå 'Katastrofekopi' til på en destination, du "
                                                       "stoler på (System › Backup).", "dr_backup"))
        elif dr["age_s"] is not None and dr["age_s"] > dr["interval_h"] * 3600 * DR_WARN_FACTOR:
            problems.append(_problem("warn", "backup", f"Den seneste katastrofekopi uden for maskinen blev sendt for {dr['age_s'] / 3600:.0f} timer "
                                                       "siden (eller er ikke sendt siden opstart) — tjek destinationerne (System › Backup).",
                                     "dr_backup"))

    level = "ok"
    for p in problems:
        if LEVELS.index(p["level"]) > LEVELS.index(level):
            level = p["level"]
    problems.sort(key=lambda p: -LEVELS.index(p["level"]))
    return {"level": level, "problems": problems}


def deep_probes(state: Any) -> list[tuple[str, Callable[[], Any]]]:
    """Kontrolpunkterne i det dybe helbredstjek (DRI-5, `/api/health?deep=1`): (kode, funktion) for hovedforbindelsen til databasen og
    trend-databasen — kun dem, der findes. Funktionerne kører i en tråd hos kalderen og kaster, hvis databasen ikke svarer.
    QA-6: API-laget rører ikke databasen, så probe-funktionerne bygges her."""
    probes: list[tuple[str, Callable[[], Any]]] = []
    db = getattr(state, "manager", None) and state.manager.db
    if db is not None:
        probes.append(("db", lambda: db._query("SELECT 1")))
    trend_db = getattr(state, "trend_db", None)
    if trend_db is not None:
        probes.append(("trends_db", trend_db.ping))
    return probes


class HealthService:
    def __init__(self) -> None:
        self.started = time.time()
        self.ws_clients = 0
        self.ws_per_user: dict[str, int] = {}       # åbne live-forbindelser pr. bruger (loft MAX_WS_PER_USER, SIK-7)
        self.ws_rejected: dict[str, int] = {"origin": 0, "limit": 0, "rate": 0}   # afviste live-forbindelser/-beskeder siden start
        self._lag: deque[tuple[float, float]] = deque(maxlen=240)   # (tid, lag i s) — ca. 2 min ved 0,5 s
        self.lag_last = 0.0
        self.watchdog_s: float | None = None   # sat af lifespan, når systemd's watchdog er slået til (sdnotify.enable_watchdog)

    # ------------------------------------------------------------- løbende målinger

    async def run_lag_probe(self, interval: float = 0.5) -> None:
        """Måler hvor meget en simpel `sleep` overskrider sin tid: det er tiden event-loopet var optaget af andet."""
        last = time.monotonic()
        last_ping = 0.0
        while True:
            await asyncio.sleep(interval)
            now = time.monotonic()
            lag = max(0.0, now - last - interval)
            self.record_lag(lag, now)
            last = now
            if lag >= LAG_LOG_ERROR_S:
                log.error("Event-loopet var optaget i %.1f s uden at svare (event-loop-lag)", lag)
            # systemd-watchdog (DRI-5): pinget fra proben, så et hængende event-loop udløser genstart af tjenesten
            wd = self.watchdog_s
            if wd is not None and now - last_ping >= sdnotify.ping_interval(wd):
                sdnotify.notify("WATCHDOG=1")
                last_ping = now

    def record_lag(self, lag: float, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.lag_last = lag
        self._lag.append((now, lag))

    def lag_max(self, window_s: float = 60.0, now: float | None = None) -> float | None:
        now = time.monotonic() if now is None else now
        values = [lag for t, lag in list(self._lag) if now - t <= window_s]
        return max(values) if values else None

    # ------------------------------------------------------------- samlet billede

    async def details(self, state: Any, lag_window_s: float = 60.0) -> dict[str, Any]:
        """Alt til System › Status og /metrics. `state` er `app.state`. Kun læsning.

        Det der ændres af event-loopet (PLC-status, alarmer, lag-målinger, tællere) læses HER på loopet; kun det
        blokerende (database, disk, filer, glob) køres i en tråd — så ingen datastruktur itereres, mens den ændres."""
        fast = self._loop_part(state, lag_window_s)
        slow = await asyncio.to_thread(self._thread_part, state)
        data = {**fast, **slow}
        if data.get("alarm_kpi") is not None:
            data["alarm_kpi"] = {**data["alarm_kpi"], "standing": data.pop("alarm_standing", None)}   # NY-1: stående alarmer læses på loopet
        data.pop("alarm_standing", None)
        data.update(assess(data))
        return data

    def _loop_part(self, state: Any, lag_window_s: float) -> dict[str, Any]:
        now = time.time()
        plcs = []
        for plc in state.manager.db.list_plcs():
            st = state.manager.status(plc["key"])
            last_ok = st.get("last_ok")
            plcs.append({
                "key": plc["key"], "name": plc["name"], "enabled": bool(plc["enabled"]),
                "state": st["state"], "message": st["message"], "attention": bool(st.get("attention")),
                "last_ok_age_s": round(now - last_ok, 1) if last_ok else None,
                "request_rate": st.get("request_rate"), "requests_per_cycle": st.get("requests_per_cycle"),
                "request_count": st.get("request_count"), "throttled": st.get("throttled", 0), "last_throttled": st.get("last_throttled"),
                "partial": st.get("partial") or [], "cycles": st.get("cycles"), "errors": st.get("errors"),
                "sse": (st.get("sse") or {}).get("state"),
            })
        return {
            "now": now, "started": self.started, "uptime_s": round(now - self.started),
            "version": read_version(), "plcs": plcs,
            "db_integrity": getattr(state, "db_integrity", None),       # quick_check ved opstart (DRI-1)
            "env_warnings": list(getattr(state, "env_warnings", None) or []),   # miljøfilen (DRI-9)
            "loop": {"lag_last_s": round(self.lag_last, 4), "lag_max_s": self.lag_max(lag_window_s)},
            "ws_clients": self.ws_clients, "ws_rejected": dict(self.ws_rejected), "alarms": state.alarm_service.summary(None),
            # alarmevalueringens tid (PERF-1): sidste og største seneste minut, antal og antal over 200 ms
            "alarm_eval": (state.alarm_service.eval_stats() if hasattr(state.alarm_service, "eval_stats") else None),
            "alarm_standing": state.alarm_service.standing(now),
            "trends": self._trends(state),
            "integration": (svc.metrics() if (svc := getattr(state, "integration_service", None)) else None),
            "backup_targets": bs.metrics() if (bs := getattr(state, "backup_scheduler", None)) else None,
            "backup_failing": bs.failing() if bs else {},
            "backup_dr": bs.dr_status() if bs else None,       # katastrofekopi uden for maskinen (DRI-2)
            "tls_admin": ta.metrics() if (ta := getattr(state, "tls_admin", None)) else None,
            "assist": a.metrics() if (a := getattr(state, "assistant", None)) else None,
            "bindings_cache": dict(ds.cache_stats) if (ds := getattr(state, "drawing_service", None)) else None,
            # flowberegningen (v6.1.0): kørsler, sidste beregningstid, fejl, tegninger uden gemte forbindelser, beskeder
            "flow": rt.flow.status() if (rt := getattr(state, "symbol_runtime", None)) is not None and hasattr(rt, "flow") else None,
            # simulatoren (v6.5.0): antal simuleringer, sidste beregningstid, fejl
            "simulator": dict(sim.stats) if (sim := getattr(state, "simulator_service", None)) else None,
            # rapporterne (NY-6): beregnede, afviste (loft/fejl) og afvist fordi to allerede regnede, seneste regnetid
            "reports": rp.snapshot() if (rp := getattr(state, "report_service", None)) is not None else None,
            # opgraderingen v5.1.0 (den gamle symbolmodel fjernet): symboler, der stadig skal sættes op i guiden
            "symbol_migration": self._symbol_migration(state),
            "secrets": ss.status() if (ss := getattr(state, "secrets", None)) is not None else None,   # DRI-7
            "log_throttle": log_throttle.stats(),       # gentagne fejl (DRI-3): talt, ikke logget hver gang
            "time": ts.summary() if (ts := getattr(state, "time_service", None)) is not None else None,   # PLC'ernes ur og urets tilstand (TID-3)
            "notify": notifier.failing() if (notifier := getattr(state, "notifier", None)) else {},
            "notifications": ({"sent": notifier.sent, "failed": notifier.failed, "dropped": notifier.dropped, "queued": len(notifier.pending)}
                              if notifier else None),
            "escalation": esc.status() if (esc := getattr(state, "escalation", None)) is not None else None,    # NY-4
            # lokal/fjern-spærring (NY-12): spærrede PLC'er og afviste skrivninger siden start
            "remote_lock": wg.status() if (wg := getattr(state.manager, "write_guard", None)) is not None else None,
        }

    @staticmethod
    def _symbol_migration(state: Any) -> dict[str, int] | None:
        from .migrations import v51_symbols
        svc = getattr(state, "symbol_service", None)
        if svc is None:
            return None
        if v51_symbols.pending(svc.db):
            return {"pending": 1}          # opgraderingen er ikke kørt (fx backuppen fejlede) — prøves ved næste opstart
        rep = v51_symbols.report(svc.db)
        return {"converted": len(rep.get("converted", [])), "manual": len(rep.get("manual", []))} if rep else None

    def _thread_part(self, state: Any) -> dict[str, Any]:
        """Blokerende opslag (kører i en tråd)."""
        return {
            "db": self._db_probe(state.manager.db),
            "alarm_kpi": self._alarm_kpi(state),
            "disk": self._disk(state.settings.data_dir), "host": read_host(state.settings.net_state_dir),
            "backup": self._backup(state),
            "backup_space": self._backup_space(state),
            "cleanup": self._cleanup(state),
            "tls": read_tls(state.settings.net_state_dir),
            "process": read_process_memory(),
            "units": sysunits.units(), "mounts": self._mounts(state),
            "db_files": sysunits.read_db_files(state.settings.db_path, getattr(getattr(state, "trend_db", None), "path", None)),
            "assist_fit": a.installed_fit() if (a := getattr(state, "assistant", None)) else None,
            "assist_unit": a.service_unit() if a else None,
            "time_server": ts.server_status() if (ts := getattr(state, "time_service", None)) is not None else None,   # chrony (TID-3)
            "time_serve_wanted": ts.config_serve() if ts is not None else False,            # skal SCADA tilbyde tid? (fil: kun i tråden)
        }

    @staticmethod
    def _alarm_kpi(state: Any) -> dict[str, Any] | None:
        """Alarm-KPI (NY-1) fra hændelseshistorikken. En fejl her må ikke vælte hele Status-billedet."""
        try:
            return state.alarm_service.kpi()   # type: ignore[no-any-return]
        except (sqlite3.Error, OSError) as exc:
            log_throttle.error("health.alarm_kpi", "Alarm-KPI kunne ikke beregnes: %s" % exc, logger=log)
            return None

    @staticmethod
    def _db_probe(db: Any) -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            db._query("SELECT 1")
        except (sqlite3.Error, OSError) as exc:
            log.warning("Databasetjek fejlede: %s", exc)
            return {"ok": False, "error": str(exc), "latency_s": None}
        return {"ok": True, "latency_s": round(time.monotonic() - t0, 4)}

    @staticmethod
    def _disk(data_dir: Path) -> dict[str, int] | None:
        try:
            du = shutil.disk_usage(data_dir)
        except OSError:
            return None
        return {"total": du.total, "used": du.used, "free": du.free}

    @staticmethod
    def _mounts(state: Any) -> list[dict[str, Any]]:
        """Fri plads på de diske SCADA skriver til: data, backup, trend-databasen, /var/log og / (hver disk kun én gang; datadisken
        vurderes af `disk`, så den er ikke med her)."""
        backup_dir = getattr(getattr(state, "backup_service", None), "backup_dir", None)
        trend = getattr(getattr(state, "trend_db", None), "path", None)
        paths: list[tuple[str, Path]] = [("data", state.settings.data_dir)]
        if backup_dir is not None:
            paths.append(("backup", Path(backup_dir)))
        if trend is not None:
            paths.append(("trend", Path(trend).parent))
        paths += [("log", Path("/var/log")), ("system", Path("/"))]
        return [m for m in sysunits.read_mounts(paths) if m["label"] != "data"]

    @staticmethod
    def _trends(state: Any) -> dict[str, Any]:
        rec = state.trend_recorder.write_stats()
        try:
            size = state.trend_db.path.stat().st_size
        except OSError:
            size = None
        ru = state.trend_recorder.rollup_status
        # NY-5: nedsampling — rest (s) før alt er rullet op, rækker/størrelse af rollup-tabellerne, fejl
        rollup = {k: ru.get(k) for k in ("lag_s", "complete", "runs", "errors", "last_ok", "last_s", "max_tx_s", "last_error",
                                        "rows_10m", "rows_1h", "bytes_10m", "bytes_1h")}
        return {"db_bytes": size, "rows": rec["rows"], "flushes": rec["flushes"], "rows_per_day": rec["rows_per_day"],
                "rollup": rollup}

    @staticmethod
    def _backup_space(state: Any) -> dict[str, Any]:
        svc = getattr(state, "backup_service", None)
        return svc.space_status() if svc is not None and hasattr(svc, "space_status") else {}

    @staticmethod
    def _cleanup(state: Any) -> dict[str, Any] | None:
        """Seneste oprydning (opstart: halvfærdige filer, beskårne tegningsversioner): tidspunkt, frigjort plads."""
        svc = getattr(state, "backup_service", None)
        last = getattr(svc, "last_cleanup", None)
        return dict(last) if last else None

    @staticmethod
    def _backup(state: Any) -> dict[str, Any]:
        autos = [b for b in state.backup_service.list_server_backups() if b["kind"] == "auto"]
        newest = max((b["created"] for b in autos), default=None)
        sched = getattr(state, "backup_scheduler", None)
        interval_h = expected_interval_h(sched.schedule()) if sched else state.settings.backup_hours
        dr = state.backup_service.dr_copy_status() if hasattr(state.backup_service, "dr_copy_status") else {}
        return {"interval_h": interval_h, "count": len(autos),
                "last_age_s": round(time.time() - newest) if newest else None,
                "dr_count": dr.get("count"), "dr_age_s": dr.get("age_s"), "dr_bytes": dr.get("bytes")}
