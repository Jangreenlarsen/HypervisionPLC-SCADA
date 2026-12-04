"""Kontrol af miljøfilen (`/etc/hypervisionplc-scada.env`) ved opstart (DRI-9, D-25).

systemd læser miljøfilen uden at kontrollere den: en tastefejl i et navn (`SCADA_PROT=8080`) ignoreres tavst, en linje uden `=` også,
og en ugyldig værdi (`SCADA_PORT=80a`) giver et nedbrud i en løkke med en utydelig traceback. Her kontrolleres alle `SCADA_*`
mod de kendte navne og de talværdier, serveren faktisk bruger — FØR noget andet importeres, så en fejl står i klar tekst i
loggen. Kun standardbiblioteket (modulet importeres af `app/__main__.py` og `scada-tool`, også med en død venv).

`check_environ` → (fejl, advarsler). Fejl stopper opstarten (exit 78, EX_CONFIG); advarsler logges og vises på System › Status.
"""

from __future__ import annotations

import difflib
import math
import re
from pathlib import Path
from typing import Mapping

EXIT_CONFIG = 78       # sysexits.h EX_CONFIG — deploy/hypervisionplc-scada.service: RestartPreventExitStatus=78

# navn -> art. float: tal (som float() i config.py); int+: helt tal; port: 1-65535; bool: 1/true/yes eller
# 0/false/no; hours: timer ≥ 0 (ugyldigt tåles af config.py, men advares); str/path: fri tekst
KNOWN: dict[str, str] = {
    "SCADA_DATA_DIR": "path", "SCADA_HOST": "str", "SCADA_PORT": "port", "SCADA_PLC_RATE": "float", "SCADA_POLL_FAST_S": "float",
    "SCADA_POLL_SLOW_S": "float", "SCADA_POLL_EXT_S": "float", "SCADA_PLC_TIMEOUT_S": "float", "SCADA_FRONTEND_DIR": "path",
    "SCADA_MANUAL_DIR": "path", "SCADA_LLM_CATALOG": "path", "SCADA_SOURCE_URL": "str", "SCADA_UPDATE_REPO": "str",
    "SCADA_COOKIE_SECURE": "bool", "SCADA_API_DOCS": "bool", "SCADA_SESSION_HOURS": "float",
    "SCADA_SESSION_MAX_HOURS_PRIVILEGED": "hours", "SCADA_SESSION_MAX_HOURS": "hours", "SCADA_WS_REVALIDATE_S": "float",
    "SCADA_ADMIN_PASSWORD": "str", "SCADA_BACKUP_HOURS": "float", "SCADA_BACKUP_KEEP": "int+", "SCADA_TREND_BACKUP_KEEP": "int+",
    "SCADA_ALARM_TICK_S": "float", "SCADA_SYMBOL_TICK_S": "float", "SCADA_ALARM_COMM_DELAY_S": "float", "SCADA_HEALTH_ALARMS": "bool",
    "SCADA_HEALTH_ALARM_SAMPLE_S": "float", "SCADA_HEALTH_ALARM_WARMUP_S": "float", "SCADA_TREND_DAYS": "float",
    "SCADA_TREND_FLUSH_S": "float", "SCADA_ENERGY_DAYS": "float", "SCADA_TREND_ROLLUP_10M_DAYS": "float",
    "SCADA_TREND_ROLLUP_HOUR_DAYS": "float", "SCADA_TIME_PLC_S": "float", "SCADA_NET_STATE_DIR": "path", "SCADA_UPDATE_STATE_DIR": "path",
    "SCADA_KEYS_DIR": "path", "SCADA_LLM_PORT": "port", "SCADA_TRUSTED_PROXIES": "str", "SCADA_TZ": "tz",
    # værktøj og udvikling (scada-tool, test) — kan stå i miljøet uden at være en fejl
    "SCADA_APP_DIR": "path", "SCADA_RELEASES_DIR": "path", "SCADA_OTA_HELPER": "str", "SCADA_KEYS_TRUSTED": "str",
    "SCADA_RECOVER_FROM_HELPER": "str", "SCADA_MIN_FREE_KB": "str", "SCADA_HEALTH_WAIT_S": "str", "SCADA_STABLE_S": "str",
    "SCADA_SIGNING_KEY": "str", "SCADA_SIGN_ANY_KEY": "str",
}
LOG_LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")
_BOOL = {"1": True, "true": True, "yes": True, "0": False, "false": False, "no": False}
_LINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _float(text: str) -> float | None:
    try:
        return float(text)             # (som config.py: også "inf", "nan" og "+5" kan læses)
    except ValueError:
        return None


def _int(text: str) -> int | None:
    try:
        return int(text)               # (som config.py: også "+5", "-1" og " 7")
    except ValueError:
        return None


# Fejl = tjenesten kan ikke starte (config.py kaster, eller porten kan ikke åbnes). Det config.py selv accepterer, er en advarsel.
RATE_RANGE = (0.0, 9.0)                # SCADA_PLC_RATE: 0 < r <= 9 (Settings.__post_init__)
POSITIVE = ("SCADA_POLL_FAST_S", "SCADA_POLL_SLOW_S", "SCADA_PLC_TIMEOUT_S")
# Opbevaring af nedsamplet historik (dage): udenfor grænserne nægter serveren at starte (en 0 ville slette al historikken). Samme tal som
# config.ROLLUP_*_LIMITS (envcheck importerer ikke config — kun standardbiblioteket); en test sikrer, at de er ens.
RANGES = {"SCADA_TREND_ROLLUP_10M_DAYS": (7.0, 3650.0), "SCADA_TREND_ROLLUP_HOUR_DAYS": (30.0, 7300.0)}
FINITE = ("SCADA_POLL_EXT_S",)       # 0 = eksterne slaver polles hver cyklus (plc_runtime) — kun inf/nan er en fejl


def _check_value(name: str, kind: str, value: str, errors: list[str], warnings: list[str]) -> None:
    text = value.strip()
    if kind == "port":
        n = _int(text)
        if n is None or not 1 <= n <= 65535:
            errors.append(f"{name}='{value}' er ikke et portnummer (1-65535)")
    elif kind == "int+":
        n = _int(text)
        if n is None:
            errors.append(f"{name}='{value}' skal være et helt tal")
        elif n < 0:
            warnings.append(f"{name}='{value}' er negativ — det giver sandsynligvis ikke det, du forventer")
    elif kind == "float":
        if not text:                               # (tom = standarden, som config.py)
            return
        v = _float(text)
        if v is None:
            errors.append(f"{name}='{value}' skal være et tal")
        elif name == "SCADA_PLC_RATE":             # (config.py kaster ved <= 0 eller > 9; NaN slipper forbi dens sammenligning — afvises her)
            if not (math.isfinite(v) and RATE_RANGE[0] < v <= RATE_RANGE[1]):
                errors.append(f"{name}='{value}' skal være et endeligt tal over 0 og højst 9 forespørgsler pr. sekund (PLC'ens grænse er 10 pr. IP)")
        elif name in RANGES:
            lo, hi = RANGES[name]
            if not (math.isfinite(v) and lo <= v <= hi):
                errors.append(f"{name}='{value}' skal være et tal mellem {lo:g} og {hi:g} (dage) — ellers slettes den nedsamplede historik")
        elif name in POSITIVE:
            if not (math.isfinite(v) and v > 0):
                errors.append(f"{name}='{value}' skal være et endeligt tal over 0 (sekunder)")
        elif name in FINITE and not math.isfinite(v):
            errors.append(f"{name}='{value}' skal være et endeligt tal (sekunder)")
        elif not math.isfinite(v) or v < 0:
            warnings.append(f"{name}='{value}' er ikke et sædvanligt tal (uendeligt, ikke-et-tal eller negativt) — tjek værdien")
    elif kind == "hours":
        v = _float(text) if text else 0.0
        if v is None or not 0.0 <= v < float("inf"):
            warnings.append(f"{name}='{value}' er ikke et antal timer ≥ 0 — standarden bruges")
    elif kind == "bool":
        if text and text.lower() not in _BOOL:
            warnings.append(f"{name}='{value}' er ikke en gyldig til/fra-værdi (brug 1/true/yes eller 0/false/no)"
                            + (" — tolkes som SLÅET FRA, så cookien sendes også over HTTP" if name == "SCADA_COOKIE_SECURE" else ""))
    elif kind == "tz":
        try:                                     # (tom giver også en fejl: ZoneInfo('') kaster, og tidszonen læses ved import)
            from zoneinfo import ZoneInfo
            ZoneInfo(text)
        except Exception:
            errors.append(f"{name}='{value}' er ikke en kendt tidszone (fx Europe/Copenhagen)")


def check_environ(environ: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """(fejl, advarsler) for processens miljø: ukendte `SCADA_*`-navne (med forslag), ugyldige værdier og et ugyldigt LOG_LEVEL."""
    errors: list[str] = []
    warnings: list[str] = []
    for name in sorted(environ):
        if not name.startswith("SCADA_"):
            continue
        kind = KNOWN.get(name)
        if kind is None:
            near = difflib.get_close_matches(name, [k for k in KNOWN if k not in ("SCADA_ADMIN_PASSWORD",)], n=1, cutoff=0.75)
            warnings.append(f"Ukendt miljøvariabel {name} — den bruges ikke" + (f" (mente du {near[0]}?)" if near else ""))
            continue
        _check_value(name, kind, environ[name], errors, warnings)
    level = environ.get("LOG_LEVEL")
    if level is not None and level.strip() and level.strip().upper() not in LOG_LEVELS:
        errors.append(f"LOG_LEVEL='{level}' er ikke et niveau ({', '.join(LOG_LEVELS)})")
    return errors, warnings


def check_envfile(path: Path) -> tuple[list[str], list[str]]:
    """Selve miljøfilen (til `scada-tool check`): linjer, systemd ignorerer tavst (uden `NAVN=`), og navne/værdier som ovenfor."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return [f"miljøfilen {path} kan ikke læses: {exc}"], []
    values: dict[str, str] = {}
    warnings: list[str] = []
    for no, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if not _LINE.match(line):
            warnings.append(f"linje {no} ('{line[:40]}') er ikke NAVN=værdi — systemd ignorerer den tavst")
            continue
        name, _, value = line.partition("=")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    errors, more = check_environ(values)
    return errors, warnings + more
