"""Konfiguration fra miljøvariabler (evt. via .env-fil indlæst af systemd/EnvironmentFile)."""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

from .clientip import DEFAULT_TRUSTED, normalize_list

REPO_ROOT = Path(__file__).resolve().parents[2]

log = logging.getLogger(__name__)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"Miljøvariablen {name} skal være et tal, ikke '{raw}'") from None


# Opbevaring af nedsamplet historik (dage) — samme grænser som System › Konfiguration (sysconfig.TREND_LIMITS) og envcheck.RANGES.
# En værdi udenfor (0, negativ, uendelig) ville slette al nedsamplet historik ved næste oprydning: serveren nægter at starte.
ROLLUP_10M_LIMITS = (7.0, 3650.0)
ROLLUP_HOUR_LIMITS = (30.0, 7300.0)


def _env_float_range(name: str, default: float, lo: float, hi: float) -> float:
    v = _env_float(name, default)
    if not (math.isfinite(v) and lo <= v <= hi):
        raise ValueError(f"Miljøvariablen {name} skal være et tal mellem {lo:g} og {hi:g} (dage), ikke '{os.environ.get(name)}'")
    return v


def _env_hours(name: str, default: float) -> float:
    """Et antal timer ≥ 0 (0 = ingen grænse). Ugyldigt, negativt eller ikke-endeligt → standarden, med en advarsel."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not (0.0 <= value < float("inf")):       # (NaN fejler også sammenligningen)
        log.warning("%s='%s' er ugyldig (forventer et antal timer ≥ 0, 0 = intet loft) — bruger standarden %g", name, raw, default)
        return default
    return value


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("SCADA_DATA_DIR", REPO_ROOT / "data")))
    host: str = field(default_factory=lambda: os.environ.get("SCADA_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("SCADA_PORT", "8000")))
    log_level: str = field(default_factory=lambda: os.environ.get("LOG_LEVEL", "INFO").upper())
    plc_rate: float = field(default_factory=lambda: _env_float("SCADA_PLC_RATE", 5.0))
    poll_fast_s: float = field(default_factory=lambda: _env_float("SCADA_POLL_FAST_S", 0.5))
    poll_slow_s: float = field(default_factory=lambda: _env_float("SCADA_POLL_SLOW_S", 2.0))
    # Eksterne slaver (RS485/expansion boards via /api/ext): bussen er langsom og PLC'ens cache lille
    poll_ext_s: float = field(default_factory=lambda: _env_float("SCADA_POLL_EXT_S", 2.0))
    plc_timeout_s: float = field(default_factory=lambda: _env_float("SCADA_PLC_TIMEOUT_S", 5.0))
    frontend_dir: Path = field(default_factory=lambda: Path(os.environ.get("SCADA_FRONTEND_DIR", REPO_ROOT / "frontend" / "dist")))
    # Manualens markdown (hjælperens viden): i udviklingen frontend/src/manual, installeret <app>/frontend/manual
    manual_dir: Path = field(default_factory=lambda: Path(os.environ.get("SCADA_MANUAL_DIR") or next(
        (p for p in (REPO_ROOT / "frontend" / "src" / "manual", REPO_ROOT / "frontend" / "manual") if p.is_dir()),
        REPO_ROOT / "frontend" / "manual")))
    # LLM-kataloget: i udviklingen deploy/llm-models.json, installeret <app>/llm-models.json
    llm_catalog: Path = field(default_factory=lambda: Path(os.environ.get("SCADA_LLM_CATALOG") or next(
        (p for p in (REPO_ROOT / "deploy" / "llm-models.json", REPO_ROOT / "llm-models.json") if p.is_file()),
        REPO_ROOT / "llm-models.json")))
    # AGPL §13: brugere over netværket skal tilbydes kildekoden — peg på jeres egen fork ved ændringer.
    source_url: str = field(default_factory=lambda: os.environ.get(
        "SCADA_SOURCE_URL", "https://github.com/Jangreenlarsen/HypervisionPLC-SCADA"))
    # OTA fra GitHub: repoet hvis Releases tilbydes under System › Opdatering. Tom = slået fra (fx anlæg uden internet).
    update_repo: str = field(default_factory=lambda: os.environ.get("SCADA_UPDATE_REPO", "Jangreenlarsen/HypervisionPLC-SCADA"))
    # Sæt til true når serveren kører bag TLS (nginx) — så sendes session-cookien kun over HTTPS.
    cookie_secure: bool = field(default_factory=lambda: os.environ.get("SCADA_COOKIE_SECURE", "").lower() in ("1", "true", "yes"))
    # SIK-11: FastAPIs egen /docs, /redoc og /openapi.json (hele API-overfladen) er slået fra; SCADA_API_DOCS=1 slår dem til ved udvikling.
    # Integrations-API'ets egen beskrivelse (/api/v1/integration/openapi.json) er upåvirket.
    api_docs: bool = field(default_factory=lambda: os.environ.get("SCADA_API_DOCS", "").lower() in ("1", "true", "yes"))
    session_hours: float = field(default_factory=lambda: _env_float("SCADA_SESSION_HOURS", 8.0))
    # Absolut sessionslevetid (SIK-6): en session kan ikke fornys ud over så mange timer fra login, uanset aktivitet.
    # Teknikere/admin (engineer/admin) har et kortere loft end betjeningen (viewer/operator); driftpanelet (panel) har intet.
    # 0 = intet loft; ugyldig eller negativ værdi → standarden (med en advarsel i loggen).
    session_max_hours_privileged: float = field(default_factory=lambda: _env_hours("SCADA_SESSION_MAX_HOURS_PRIVILEGED", 12.0))
    session_max_hours: float = field(default_factory=lambda: _env_hours("SCADA_SESSION_MAX_HOURS", 24.0))
    # Åbne /ws/live-forbindelser gentjekker sessionen så ofte: logout, deaktivering, rolle- og tegningsadgang slår
    # igennem inden for så mange sekunder. En åben live-forbindelse forlænger IKKE sessionen (SIK-6) — kun rollen
    # panel (kiosk/vægskærm, som kun har WebSocket-trafik) fornys af den.
    ws_revalidate_s: float = field(default_factory=lambda: _env_float("SCADA_WS_REVALIDATE_S", 10.0))
    # Kun ved første opstart (ingen brugere): adgangskode til 'admin'. Ellers genereres en engangsadgangskode.
    admin_password: str | None = field(default_factory=lambda: os.environ.get("SCADA_ADMIN_PASSWORD") or None)
    # Automatisk backup på serveren hvert N. time (0 = fra); de seneste `backup_keep` gemmes.
    backup_hours: float = field(default_factory=lambda: _env_float("SCADA_BACKUP_HOURS", 24.0))
    backup_keep: int = field(default_factory=lambda: int(os.environ.get("SCADA_BACKUP_KEEP", "7")))
    # Antal automatiske øjebliksbilleder af trend-historikken der gemmes (0 = ingen)
    trend_backup_keep: int = field(default_factory=lambda: int(os.environ.get("SCADA_TREND_BACKUP_KEEP", "2")))
    alarm_tick_s: float = field(default_factory=lambda: _env_float("SCADA_ALARM_TICK_S", 1.0))
    # Symbolernes position/tilstand genberegnes ved hver live-ændring og mindst så ofte (valideringstid, Venter → Afvigelse)
    symbol_tick_s: float = field(default_factory=lambda: _env_float("SCADA_SYMBOL_TICK_S", 0.5))
    # En PLC skal have været utilgængelig så længe før kommunikationsalarmen udløses
    alarm_comm_delay_s: float = field(default_factory=lambda: _env_float("SCADA_ALARM_COMM_DELAY_S", 10.0))
    # Interne alarmer om SCADA selv (disk, lag, strøm, temperatur, backup, certifikat): til/fra, måleinterval og opstartsventetid
    health_alarms: bool = field(default_factory=lambda: os.environ.get("SCADA_HEALTH_ALARMS", "1") not in ("0", "false", "no"))
    health_alarm_sample_s: float = field(default_factory=lambda: _env_float("SCADA_HEALTH_ALARM_SAMPLE_S", 30.0))
    health_alarm_warmup_s: float = field(default_factory=lambda: _env_float("SCADA_HEALTH_ALARM_WARMUP_S", 60.0))
    # PLC'ernes ur (TID-3): hvor tit GET /api/ntp måles pr. PLC (sekunder; 0 = ingen måling og ingen urålarmer)
    time_plc_poll_s: float = field(default_factory=lambda: _env_float("SCADA_TIME_PLC_S", 300.0))
    trend_days: float = field(default_factory=lambda: _env_float("SCADA_TREND_DAYS", 30.0))
    trend_flush_s: float = field(default_factory=lambda: _env_float("SCADA_TREND_FLUSH_S", 5.0))
    # Energi-tags gemmes længere end anden historik, så måneds-/årsrapporter er mulige.
    energy_days: float = field(default_factory=lambda: _env_float("SCADA_ENERGY_DAYS", 400.0))
    # Nedsampling (NY-5): rå punkter beholdes `trend_days`; ældre historik rulles op til 10-minuts- og timerækker (min/max/gns.),
    # som opbevares så længe her (dage). Standard: 10 min i 1 år, 1 time i 5 år (ca. 3 + 2,5 MB pr. tag, uafhængigt af målefrekvensen, se docs/PLATFORM_OG_KRAV.md).
    trend_rollup_10m_days: float = field(default_factory=lambda: _env_float_range("SCADA_TREND_ROLLUP_10M_DAYS", 365.0, *ROLLUP_10M_LIMITS))
    trend_rollup_hour_days: float = field(default_factory=lambda: _env_float_range("SCADA_TREND_ROLLUP_HOUR_DAYS", 1825.0, *ROLLUP_HOUR_LIMITS))
    # Root-ejet mappe med status/log for netværksændringer (deploy/apply-config.sh); tjenesten kun læser den
    net_state_dir: Path = field(default_factory=lambda: Path(os.environ.get("SCADA_NET_STATE_DIR", "/var/lib/hypervisionplc-scada-net")))
    # Root-ejet mappe med status/log for OTA-opdateringer (deploy/apply-update.sh); tjenesten kun læser den
    update_state_dir: Path = field(default_factory=lambda: Path(os.environ.get("SCADA_UPDATE_STATE_DIR", "/var/lib/hypervisionplc-scada-update")))
    # Udgiverens offentlige nøgler (SIK-4, root-ejet): forhåndskontrol af signerede pakker — selve kontrollen sker i root-hjælperne
    keys_dir: Path = field(default_factory=lambda: Path(os.environ.get("SCADA_KEYS_DIR", "/etc/hypervisionplc-scada/keys")))
    # LLM-hjælperen (v3.37.0): llama-server lytter kun på 127.0.0.1:<port> (deploy/hypervisionplc-scada-llm.service)
    llm_port: int = field(default_factory=lambda: int(os.environ.get("SCADA_LLM_PORT", "8091")))
    # Betroede reverse proxyer (IP/CIDR, kommasepareret): kun fra dem læses klientens adresse af X-Real-IP/X-Forwarded-For (SIK-3).
    # Loopback er altid betroet. Kan også sættes under System › Konfiguration (gemmes i <data>/config/settings.json og vinder).
    trusted_proxies: str = field(default_factory=lambda: os.environ.get("SCADA_TRUSTED_PROXIES") or DEFAULT_TRUSTED)
    start_runtimes: bool = True

    def __post_init__(self) -> None:
        if self.plc_rate <= 0 or self.plc_rate > 9:
            raise ValueError("SCADA_PLC_RATE skal være mellem 0 og 9 req/s (PLC'ens grænse er 10 pr. IP)")
        if self.poll_fast_s <= 0 or self.poll_slow_s <= 0:
            raise ValueError("Poll-intervaller skal være > 0")
        if not (0.0 <= self.session_max_hours_privileged < float("inf")):
            self.session_max_hours_privileged = 12.0
        if not (0.0 <= self.session_max_hours < float("inf")):
            self.session_max_hours = 24.0
        try:
            self.trusted_proxies = normalize_list(self.trusted_proxies)
        except ValueError as exc:
            raise ValueError(f"SCADA_TRUSTED_PROXIES: {exc}") from None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "scada.db"

    @property
    def secrets_path(self) -> Path:
        return self.data_dir / "secrets.json"

    def warn_insecure(self) -> list[str]:
        """Usikre indstillinger skal være synlige ved opstart (CLAUDE.md regel 12)."""
        warnings = []
        try:
            loopback = ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            loopback = self.host == "localhost"
        if not loopback and not self.cookie_secure:
            warnings.append(
                f"SCADA_HOST={self.host}: serveren lytter på netværket uden TLS — login og session-cookies "
                "sendes ukrypteret. Kør bag nginx med TLS og sæt SCADA_COOKIE_SECURE=true."
            )
        return warnings


def env_trusted_proxies() -> str:
    """Betroede proxyer fra miljøvariablen (eller standarden) — det, der gælder, når intet er gemt under System › Konfiguration."""
    try:
        return normalize_list(os.environ.get("SCADA_TRUSTED_PROXIES") or DEFAULT_TRUSTED)
    except ValueError:
        return DEFAULT_TRUSTED


def read_version() -> dict[str, str]:
    path = REPO_ROOT / "version.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"version": str(data["version"]), "build": str(data["build"])}
    except (OSError, ValueError, KeyError) as exc:
        log.warning("Kan ikke læse %s: %s", path, exc)
        return {"version": "ukendt", "build": "ukendt"}
