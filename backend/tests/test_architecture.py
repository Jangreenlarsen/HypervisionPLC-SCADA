"""QA-5 (Q-10, Q-11): arkitekturen i ARCHITECTURE.md håndhæves med stdlib `ast` — ingen nye afhængigheder.

Regler:
  1. Kun `app/plc/` må bruge httpx (og andre HTTP-klienter). Alle andre udgående HTTP-brugere står på HTTP_ALLOWLIST med begrundelse.
  2. Lagrækkefølge: api -> services -> storage / plc / llm. Intet baglæns, intet lag springes over.
  3. `subprocess` (og os.system m.fl.) kun i filer på SUBPROCESS_ALLOWLIST.
  4. API-laget rører ikke databasen. Kendte rester står på API_DB_ALLOWLIST med begrundelse og udløbsdato:
     nye overtrædelser fejler, og en rest der er fjernet skal også fjernes fra listen.

En ny undtagelse tilføjes kun med en begrundelse, der er skrevet i ARCHITECTURE.md eller her."""
from __future__ import annotations

import ast
import datetime as dt
from collections import Counter
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

# ---------------------------------------------------------------------------------------------------------------------
# Allowlister (alle med begrundelse)
# ---------------------------------------------------------------------------------------------------------------------

HTTP_MODULES = {"httpx", "httpcore", "requests", "aiohttp", "urllib3", "http.client", "urllib.request", "smtplib"}

#: Moduler uden for plc/, der må importere en HTTP-/SMTP-klient. Ingen af dem må tale med en PLC.
HTTP_ALLOWLIST = {
    "app/llm/client.py": "Lag 4c: den lokale LLM-tjeneste (kun loopback), ARCHITECTURE.md",
    "app/services/notifier.py": "Alarmnotifikation: webhook (HTTP POST) og SMTP til adresser en admin har sat op, ARCHITECTURE.md",
    "app/services/github_releases.py": "OTA fra GitHub Releases (kun github.com/api.github.com i SCADA_UPDATE_REPO), ARCHITECTURE.md",
    "app/services/llm_catalog.py": "Download af LLM-modeller fra GitHub-releases i det konfigurerede repo (kun admin)",
    "app/services/backup_targets.py": "Backup-destinationer (WebDAV/HTTP-upload) en admin har sat op; aldrig en PLC",
    "app/services/manager.py": "Kun typen httpx.AsyncBaseTransport i TransportFactory, så tests kan indsætte en mock-transport i PLC-klienten; "
                               "intet kald",
    "app/tool.py": "Kommandolinjeværktøjet: GET http://127.0.0.1:<port>/api/health mod SCADA selv (urllib), aldrig en PLC",
}

SUBPROCESS_ALLOWLIST = {
    "app/maint.py": "Root-hjælperen: systemctl, journalctl og logger",
    "app/tool.py": "Kommandolinjeværktøjet: systemctl, journalctl, installation",
    "app/services/assistant.py": "Læser LLM-enhedens tilstand med `systemctl show` (kun læsning)",
    "app/services/health.py": "`timedatectl show` til tidssynkronisering på Status (kun læsning)",
    "app/services/sysconfig.py": "`ip -j` til netværksoplysninger (kun læsning)",
    "app/services/sysunits.py": "`systemctl`/`journalctl` til enhedsstatus på Status",
    "app/services/updates.py": "`systemctl is-active` på OTA-hjælperen (kun læsning)",
}

#: Moduler der sammensætter hele programmet og derfor må importere alle lag.
COMPOSITION_ROOTS = {"main", "__main__", "tool", "maint"}

# Hvilke lag et lag må importere (fra sig selv og fælles hjælpemoduler "common" er altid tilladt).
LAYER_ALLOWED = {
    "api": {"api", "services", "common"},
    "services": {"services", "storage", "plc", "llm", "common"},
    "storage": {"storage", "common"},
    "plc": {"plc", "common"},
    "llm": {"llm", "common"},
    "common": {"common"},
}

#: API-moduler der stadig rører databasen: {fil: (højst antal forekomster, begrundelse)}. Udløber: se API_DB_EXPIRES.
API_DB_EXPIRES = dt.date(2027, 6, 30)
API_DB_ALLOWLIST = {
    "app/api/energy.py": (2, "læser trend-databasen (TrendDatabase.stats/serier) direkte; flyttes til en trend-service i QA-6 (db.py-split)"),
    "app/api/trends.py": (4, "læser trend-databasen (serier, stats, størrelse) direkte; flyttes til TrendService i QA-6"),
    "app/api/system_config.py": (3, "viser/flytter trend-databasens placering (relocate) — hører i sysconfig-servicen, QA-6"),
    "app/api/live_ws.py": (2, "WebSocket-løkken læser Database.catalog()/catalog_gen hvert tick (ydelse); skal bag en LiveService, QA-6"),
    "app/api/routes.py": (2, "sundhedstjek /api/ready kalder Database._query('SELECT 1') og TrendDatabase.ping; skal bag HealthService, QA-6"),
}
API_DB_ATTRS = {"db", "_db", "trend_db", "trends_db", "tdb"}
API_DB_CLASSES = {"Database", "TrendDatabase", "SecretStore", "DrawingFiles"}


# ---------------------------------------------------------------------------------------------------------------------
# Hjælp
# ---------------------------------------------------------------------------------------------------------------------

def _rel(path: Path) -> str:
    return "app/" + path.relative_to(APP).as_posix()


def _modules() -> list[Path]:
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def _tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _package_of(path: Path) -> list[str]:
    parts = ["app", *path.relative_to(APP).with_suffix("").parts]
    return parts[:-1]          # modulets pakke (for __init__.py: pakken selv, fordi "__init__" er sidste del)


def _imports(path: Path) -> set[str]:
    """Alle importerede modulnavne (absolutte, fx 'app.services.tags' eller 'httpx'), også inde i funktioner."""
    pkg = _package_of(path)
    found: set[str] = set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - (node.level - 1)]
                name = ".".join([*base, *([node.module] if node.module else [])])
            else:
                name = node.module or ""
            found.add(name)
            if name == "app":                      # `from .. import clientip` -> app.clientip
                found.update(f"app.{a.name}" for a in node.names)
    return found


def _layer(module: str) -> str | None:
    parts = module.split(".")
    if parts[0] != "app":
        return None
    if len(parts) > 1 and parts[1] in ("api", "services", "storage", "plc", "llm"):
        return parts[1]
    return "common"


def _own_layer(path: Path) -> str | None:
    top = path.relative_to(APP).parts[0].removesuffix(".py")
    return None if top in COMPOSITION_ROOTS else _layer(f"app.{top}")


def _matches(name: str, wanted: set[str]) -> bool:
    return any(name == m or name.startswith(m + ".") for m in wanted)


# ---------------------------------------------------------------------------------------------------------------------
# 1. Udgående HTTP kun i plc/ (og på den begrundede liste)
# ---------------------------------------------------------------------------------------------------------------------

def test_only_plc_layer_uses_http_clients():
    bad = {}
    for p in _modules():
        rel = _rel(p)
        if rel.startswith("app/plc/") or rel in HTTP_ALLOWLIST:
            continue
        used = sorted(n for n in _imports(p) if _matches(n, HTTP_MODULES))
        if used:
            bad[rel] = used
    assert not bad, (f"Kun app/plc/ må bruge HTTP-klienter ({sorted(HTTP_MODULES)}). Flyt kaldet til PLC-klientlaget, eller tilføj "
                     f"en begrundet post i HTTP_ALLOWLIST (og ARCHITECTURE.md): {bad}")


def test_http_allowlist_has_no_dead_entries():
    dead = [rel for rel in HTTP_ALLOWLIST
            if not (APP.parent / rel).exists() or not any(_matches(n, HTTP_MODULES) for n in _imports(APP.parent / rel))]
    assert not dead, f"Fjern fra HTTP_ALLOWLIST (bruger ikke længere en HTTP-klient): {dead}"


# ---------------------------------------------------------------------------------------------------------------------
# 2. Lagrækkefølge
# ---------------------------------------------------------------------------------------------------------------------

def test_layer_order():
    violations = []
    for p in _modules():
        own = _own_layer(p)
        if own is None:
            continue
        for name in sorted(_imports(p)):
            target = _layer(name)
            if target is not None and target not in LAYER_ALLOWED[own]:
                violations.append(f"{_rel(p)} ({own}) importerer {name} ({target})")
    assert not violations, ("Lagene skal følge ARCHITECTURE.md (api -> services -> storage/plc/llm, intet baglæns eller sprunget over):\n"
                            + "\n".join(violations))


# ---------------------------------------------------------------------------------------------------------------------
# 3. subprocess
# ---------------------------------------------------------------------------------------------------------------------

def _spawns_processes(path: Path) -> bool:
    if "subprocess" in _imports(path):
        return True
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Attribute):
            if node.attr in ("create_subprocess_exec", "create_subprocess_shell", "Popen"):
                return True
            if node.attr in ("system", "popen", "execv", "execvp", "spawnv") and isinstance(node.value, ast.Name) and node.value.id == "os":
                return True
    return False


def test_subprocess_only_in_allowlisted_modules():
    bad = [_rel(p) for p in _modules() if _rel(p) not in SUBPROCESS_ALLOWLIST and _spawns_processes(p)]
    assert not bad, f"subprocess/os.system kun i SUBPROCESS_ALLOWLIST (med begrundelse): {bad}"


def test_subprocess_allowlist_has_no_dead_entries():
    dead = [rel for rel in SUBPROCESS_ALLOWLIST if not (APP.parent / rel).exists() or not _spawns_processes(APP.parent / rel)]
    assert not dead, f"Fjern fra SUBPROCESS_ALLOWLIST: {dead}"


# ---------------------------------------------------------------------------------------------------------------------
# 4. API-laget rører ikke databasen
# ---------------------------------------------------------------------------------------------------------------------

def _db_touches(path: Path) -> int:
    """Antal steder, hvor et API-modul tilgår en database: `<x>.db`, `<x>.trend_db`, getattr(x, "db"), og klasserne selv."""
    n = 0
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Attribute) and node.attr in API_DB_ATTRS:
            n += 1
        elif isinstance(node, ast.Name) and node.id in API_DB_CLASSES:
            n += 1
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2
              and isinstance(node.args[1], ast.Constant) and node.args[1].value in API_DB_ATTRS):
            n += 1
    return n


def test_api_layer_does_not_touch_the_database():
    counts = Counter({_rel(p): _db_touches(p) for p in (APP / "api").glob("*.py")})
    new = {rel: n for rel, n in counts.items() if n and (rel not in API_DB_ALLOWLIST or n > API_DB_ALLOWLIST[rel][0])}
    assert not new, ("API-laget må ikke kalde databasen direkte (ARCHITECTURE.md, lag 2): flyt kaldet til en service. "
                     f"Fundet: {new}")


def test_api_db_allowlist_only_shrinks():
    counts = {_rel(p): _db_touches(p) for p in (APP / "api").glob("*.py")}
    stale = {rel: (counts.get(rel, 0), limit) for rel, (limit, _why) in API_DB_ALLOWLIST.items() if counts.get(rel, 0) < limit}
    assert not stale, f"Sæt antallet ned (eller fjern posten), så ryddet gæld ikke kan vende tilbage: {stale} (fundet, tilladt)"


def test_api_db_allowlist_not_expired():
    assert dt.date.today() <= API_DB_EXPIRES, (
        f"API_DB_ALLOWLIST udløb {API_DB_EXPIRES}: flyt de sidste databasekald til services (QA-6), eller forny datoen med en begrundelse")
    assert all(why.strip() for _n, why in API_DB_ALLOWLIST.values())
