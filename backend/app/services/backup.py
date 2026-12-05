"""Backup og restore af SCADA-projektet.

Indhold: PLC-forbindelser (UDEN adgangskoder), tags, tegninger med alle versioner og bindinger.
Ikke med: brugere (en restore må aldrig kunne låse administratorer ude), sessioner, audit-log
og hemmeligheder (CLAUDE.md regel 6).

Katastrofekopien (`scada-db-*.db.gz`, DRI-2) er noget andet: en konsistent kopi af HELE databasen — også brugere (adgangskode-hashes),
audit og alarmhistorik — uden sessioner og uden `secrets.json`. Den gendannes på en ny maskine med `scada-tool backup restore`.

Restore er "alt eller intet":
1. Hele filen valideres først — SVG'er saneres igen, kilder/bindinger tjekkes. Fejl → intet ændres.
2. Den nuværende tilstand gemmes automatisk som backup på serveren.
3. SVG-filer skrives i en staging-mappe og byttes ind; databasen udskiftes i én transaktion.
   Fejler databasen, byttes de gamle filer tilbage.
4. PLC-runtimes genstartes. Adgangskoder for PLC-nøgler der allerede fandtes, bevares.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .. import safeio
from ..config import read_version
from ..logthrottle import log_throttle
from ..storage.files import DrawingFiles
from .bindings import BindingError, binding_tags, validate_binding
from .schedules import validate_schedule
from .symbol_flow import clean_def
from .symbol_ports import MAX_TYPES, clean_ports, clean_type
from . import library as lib
from .trend_views import clean_view
from .simulator import MAX_SCENARIOS, clean_scenario
from .drawing_tree import sanitize_parents
from .connection_groups import MAX_MEMBERS as MAX_CG_MEMBERS, clean_anims as clean_conn_anims, clean_name as clean_conn_name
from .symbol_groups import GROUP_KINDS, MAX_GROUP_MEMBERS, MAX_GROUP_NAME, MAX_GROUPS
from .symbols import SymbolConfig, config_tags, too_many_anims
from .endpoint import url_endpoint
from .errors import ServiceError
from .manager import PlcManager
from .plcs import normalize_base_url
from .svg_sanitize import SvgError, sanitize_svg
from .tags import TAG_NAME_RE, WRITABLE_KINDS, rationale_minutes, rationale_text
from .tagsource import PLC_KEY_RE, TagSourceError, parse_source

log = logging.getLogger(__name__)

FORMAT = "hypervisionplc-scada-backup"
MAX_TREND_DB_BYTES = 2 * 1024 * 1024 * 1024  # udpakket historik ved indlæsning
FORMAT_VERSION = 1
MAX_RESTORE_BYTES = 64 * 1024 * 1024
_DRAWING_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z")
# Slags → tekst på siden Backup (filnavnet scada-<slags>-…). Filnavnsmønstret bygges af den samme liste, så en ny slags altid kan
# hentes og gendannes (v6.0.0 b0395: "pre-v6" og "foer-signalvej-fjern" manglede i mønstret).
_KIND_TEXT = {"auto": "auto", "foer-restore": "før restore", "foer-plc-fjern": "før PLC fjernet", "foer-tag-slet": "før tags slettet", "pre-update": "før opdatering", "pre-v6": "før opgradering til v6", "foer-signalvej-fjern": "før signalvejene blev fjernet",
              "foer-versionsbeskaering": "før beskæring af tegningsversioner"}
# Projekt-backups er .json.gz fra v6.32.0 (DRI-3); ældre .json kan stadig vises, hentes og gendannes
_BACKUP_NAME = re.compile(r"^(scada-(" + "|".join(re.escape(k) for k in _KIND_TEXT) + r")-\d{8}-\d{6}\.json(\.gz)?"
                          r"|trends-(auto|foer-plc-fjern|foer-tag-slet)-\d{8}-\d{6}\.db\.gz"
                          r"|scada-db-\d{8}-\d{6}\.db\.gz)\Z")
# Katastrofekopi (DRI-2): hele databasen (brugere, audit, alarmhistorik — ikke sessioner) som scada-db-<tid>.db.gz
_DR_FILE = re.compile(r"^scada-db-\d{8}-\d{6}\.db\.gz\Z")
DR_KIND_TEXT = "katastrofekopi (database med brugere)"
MIN_DR_COPY_BYTES = 20 * 1024 * 1024             # mindste pladsskøn for en katastrofekopi (en lille database er hurtigt vokset)
_CONFIG_FILE = re.compile(r"^scada-(?P<kind>[a-z0-9-]+?)-\d{8}-\d{6}\.json(\.gz)?\Z")
MAX_ERRORS = 25
MAX_RESTORE_UNPACKED_BYTES = 256 * 1024 * 1024   # udpakket JSON ved gendannelse (zip-bombe-værn)
MIN_FREE_BYTES = 200 * 1024 * 1024               # ledig plads der altid skal være tilbage efter en backup
MIN_CONFIG_BACKUP_BYTES = 50 * 1024 * 1024
MB = 1024 * 1024
GZIP_MAGIC = b"\x1f\x8b"
STALE_TMP_S = 3600.0                             # oprydning ved opstart: halvfærdige filer ældre end 1 time
SPACE_PROBLEM_TTL_S = 24 * 3600.0                # et pladsproblem på Status udløber efter 24 timer
STALE_MOVED_S = 7 * 86400.0                      # ... og trends.db.moved ældre end 7 dage


def read_backup_json(raw: bytes | bytearray) -> Any:
    """Indholdet af en backup-fil (rå JSON eller gzip) → Python-objekt. Gzip udpakkes i bidder med loft (`MAX_RESTORE_UNPACKED_BYTES`).
    Kaster ServiceError(400/413) med dansk tekst."""
    if raw[:2] == GZIP_MAGIC:
        out = bytearray()
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as src:
                while chunk := src.read(1024 * 1024):
                    if len(out) + len(chunk) > MAX_RESTORE_UNPACKED_BYTES:
                        raise ServiceError(413, f"Backup-filen er for stor udpakket (max {MAX_RESTORE_UNPACKED_BYTES // MB} MB) — "
                                                "den afvises som beskyttelse mod en komprimeringsbombe")
                    out += chunk
        except (OSError, EOFError, zlib.error):
            raise ServiceError(400, "Filen er ikke en gyldig .gz-fil (beskadiget eller afkortet)") from None
        raw = out        # (json.loads læser en bytearray direkte — ingen ekstra kopi)
    if raw[:15] == b"SQLite format 3":
        if b"trend_tags" in raw[:65536]:        # tabelnavnene står på databasens første side(r)
            raise ServiceError(400, "Filen er trend-historik (trends-….db.gz), ikke en projekt-backup — flet den ind under Backup › Trend-historik "
                                    "(Indlæs historik)")
        raise ServiceError(400, "Filen er en katastrofekopi af databasen (scada-db-….db.gz, med brugere), ikke en projekt-backup — den gendannes "
                                "på maskinen med 'scada-tool backup restore FIL.db.gz' (se manualen)")
    try:
        return json.loads(raw)
    except ValueError:
        raise ServiceError(400, "Filen er ikke gyldig JSON") from None


def _fsync_dir(path: Path) -> None:
    """fsync af en mappe, så omdøbningen overlever et strømsvigt (virker ikke på Windows — springes over)."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _disk_free(path: Path) -> int:
    """Ledig plads på disken under `path` (egen funktion, så tests kan erstatte den)."""
    return shutil.disk_usage(path).free


def _alarm_fields(t: dict[str, Any], datatype: str) -> tuple[dict[str, Any], str]:
    """Alarmfelter fra en backup (ældre backups uden alarmer giver blot ingen alarmer)."""
    def num(key: str, default: Any) -> Any:
        v = t.get(key, default)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f"{key} skal være et tal")
        return float(v)

    try:
        out = {k: num(k, None) for k in ("alarm_hh", "alarm_h", "alarm_l", "alarm_ll")}
        out["alarm_deadband"] = num("alarm_deadband", 0.0) or 0.0
        out["alarm_delay_s"] = num("alarm_delay_s", 0.0) or 0.0
    except ValueError as exc:
        return {}, str(exc)
    on = t.get("alarm_on")
    if on not in (None, "true", "false"):
        return {}, "alarm_on skal være null, 'true' eller 'false'"
    out["alarm_on"] = on
    ap = t.get("alarm_priority")
    if isinstance(ap, str):
        ap = ap.strip() or None
    if ap not in (None, "high", "medium", "low"):
        return {}, "alarm_priority skal være null, 'high', 'medium' eller 'low'"
    out["alarm_priority"] = ap
    try:
        for k in ("alarm_consequence", "alarm_action"):
            out[k] = rationale_text(t.get(k), k)
        out["alarm_response_min"] = rationale_minutes(t.get("alarm_response_min"))
    except ValueError as exc:
        return {}, f"alarm: {exc}"
    out["trend"] = bool(t.get("trend", False))
    try:
        iv = num("trend_interval_s", 10.0)
    except ValueError as exc:
        return {}, str(exc)
    if iv is None or not 1 <= iv <= 3600:
        return {}, "trend_interval_s skal være 1-3600"
    out["trend_interval_s"] = iv
    energy = t.get("energy")
    if energy not in (None, "counter", "power"):
        return {}, "energy skal være null, 'counter' eller 'power'"
    try:
        factor = num("energy_factor", 1.0)
    except ValueError as exc:
        return {}, str(exc)
    if factor is None or not 0 < factor <= 1_000_000:
        return {}, "energy_factor skal være et positivt tal"
    if energy is not None and (not out["trend"] or datatype == "bool"):
        return {}, "energi kræver historik og et tal-tag"
    out["energy"], out["energy_factor"] = energy, factor
    limits = [out[k] for k in ("alarm_ll", "alarm_l", "alarm_h", "alarm_hh") if out[k] is not None]
    if limits != sorted(limits):
        return {}, "alarmgrænserne skal stige (LL ≤ L ≤ H ≤ HH)"
    if out["alarm_deadband"] < 0 or not 0 <= out["alarm_delay_s"] <= 3600:
        return {}, "ugyldigt dødbånd/forsinkelse"
    if limits and datatype == "bool":
        return {}, "HH/H/L/LL-grænser kræver et tal-tag"
    if on is not None and datatype not in ("bool", "auto"):
        return {}, "til/fra-alarm kræver et til/fra-tag"
    return out, ""


class BackupService:
    def __init__(self, manager: PlcManager, files: DrawingFiles, backup_dir: Path, keep: int = 7, trend_keep: int = 2):
        self.manager = manager
        self.db = manager.db
        self.files = files
        self.backup_dir = backup_dir
        self.keep = keep
        self.trend_keep = trend_keep
        self.trend_db: Any = None  # sættes når trend-historikken er startet (main.py)
        backup_dir.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        # Status (DRI-3): dele der blev sprunget over pga. plads ("config"/"trends" → {at, message}), og seneste oprydning
        self.space_problems: dict[str, dict[str, Any]] = {}
        self.last_cleanup: dict[str, Any] | None = None
        self._state_lock = threading.Lock()

    # ----------------------------------------------------------------- eksport

    def export(self, created_by: str) -> dict[str, Any]:
        data = self.db.export_project()
        versions = []
        for v in data["versions"]:
            svg = self.files.read(v["drawing_id"], v["version"])
            if svg is None:
                log.warning("Backup: SVG mangler for %s v%s — springes over", v["drawing_id"], v["version"])
                continue
            versions.append({**v, "svg": svg})
        drawings = []
        for d in data["drawings"]:
            drawings.append({**d, "versions": [{k: v[k] for k in ("version", "comment", "created_at", "svg")}
                                               for v in versions if v["drawing_id"] == d["id"]]})
        return {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "app_version": read_version()["version"],
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "created_by": created_by,
            "contents": "PLC-forbindelser (uden adgangskoder), tags, tegninger, bindinger",
            "plcs": data["plcs"],
            "tags": [{k: v for k, v in t.items()} for t in data["tags"]],
            "drawings": drawings,
            "bindings": data["bindings"],
            "settings": data["settings"],
            "schedules": data["schedules"],
            "symbol_meta": data["symbol_meta"],
            "symbol_config": data["symbol_config"],
            "symbol_groups": data["symbol_groups"],
            "connection_groups": data.get("connection_groups", []),
            "sim_scenarios": data.get("sim_scenarios", []),
            "trend_views": data["trend_views"],
            "symbol_ports": data["symbol_ports"],
            "symbol_flow": data["symbol_flow"],
            "library_symbols": data["library_symbols"],
            "library_layout": data["library_layout"],
        }

    # ------------------------------------------------------------ plads og oprydning (DRI-3)

    def require_space(self, need: int, what: str, path: Path, status_key: str | None = None) -> None:
        """Kræv `need` bytes + 200 MB ledigt på disken under `path`. ServiceError(507) med hvor meget der mangler; registreres til Status
        (`space_problems[status_key]`, kun for automatiske kilder: `config.auto`, `trends.auto`, `db.auto` (katastrofekopien), `config.pre-update`; ryddes igen når der er plads, ved
        et senere tjek, eller efter 24 timer). Andre kald (manuel download, før restore, første beskæring) giver kun 507 til kalderen. Kan pladsen ikke måles, fortsættes der (disken kan stadig fejle senere)."""
        try:
            free = _disk_free(path)
        except OSError as exc:
            log.warning("Ledig plads kunne ikke måles under %s: %s", path, exc)
            return
        required = need + MIN_FREE_BYTES
        if free >= required:
            if status_key:
                with self._state_lock:
                    self.space_problems.pop(status_key, None)
                log_throttle.ok(f"backup.space.{status_key}", log, f"Plads til {what}")
            return
        mb = lambda n: -(-n // MB)  # noqa: E731 — op til hele MB
        msg = (f"For lidt ledig plads til {what}: der kræves ca. {mb(required)} MB ledigt (forventet størrelse {mb(need)} MB + "
               f"{MIN_FREE_BYTES // MB} MB reserve), men der er kun {free // MB} MB — der mangler {mb(required - free)} MB. "
               "Frigør plads (slet gamle backups eller logfiler, se System › Status) og prøv igen.")
        if status_key:
            with self._state_lock:
                self.space_problems[status_key] = {"at": time.time(), "message": msg, "required": required}
            log_throttle.error(f"backup.space.{status_key}", "Backup sprunget over: %s", msg, logger=log)
        raise ServiceError(507, msg)

    def space_status(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        """Aktuelle pladsproblemer til Status. Et problem forsvinder, når disken nu har plads til det, der manglede, eller efter 24 timer."""
        now = time.time() if now is None else now
        with self._state_lock:
            items = list(self.space_problems.items())
        try:
            free: int | None = _disk_free(self.backup_dir)
        except OSError:
            free = None
        out = {}
        for key, p in items:
            if now - p["at"] > SPACE_PROBLEM_TTL_S or (free is not None and free >= p.get("required", float("inf"))):
                with self._state_lock:
                    if self.space_problems.get(key) is p:
                        del self.space_problems[key]
                continue
            out[key] = dict(p)
        return out

    def note_cleanup(self, freed_bytes: int, files: int, versions: int) -> None:
        """Registrér en oprydning til Status (frigjort plads, tidspunkt). Oprydninger tæt på hinanden (opstart) lægges sammen."""
        now = time.time()
        with self._state_lock:
            prev = self.last_cleanup
            if prev is not None and now - prev["at"] < 300:
                freed_bytes += prev["freed_bytes"]
                files += prev["files"]
                versions += prev["versions"]
            self.last_cleanup = {"at": now, "freed_bytes": freed_bytes, "files": files, "versions": versions}

    def cleanup_stale(self, data_dir: Path, trend_path: Path | None = None, now: float | None = None,
                      trend_fallback: bool = False) -> dict[str, Any]:
        """Ryd halvfærdige filer efter nedbrud/strømsvigt (kør i en tråd ved opstart). Kun disse, kun almindelige filer (ingen symlinks),
        kun i backupmappen og datamappens tmp/:
        - `*.tmp`, `*.tmp-db`, `.<navn>.<pid>.tmp` ældre end 1 time
        - `trends.db.moved` (+ -wal/-shm) ældre end 7 dage — i datamappen og i den konfigurerede trend-mappe (`.moved` ligger på den GAMLE
          placering). Er trend-stien faldet tilbage til datamappen (`trend_fallback`), røres `.moved` slet ikke: historikken på den manglende
          disk er urørt, og en `.moved` kan være den eneste kopi
        Rører aldrig failed-restore-*, interrupted-update-*, scada.db* eller trends.db selv."""
        now = time.time() if now is None else now
        removed: list[tuple[str, int]] = []

        def remove(p: Path, max_age: float) -> None:
            try:
                if p.is_symlink() or not p.is_file():
                    return
                st = p.stat()
                if now - st.st_mtime < max_age:
                    return
                p.unlink()
            except OSError as exc:
                log.warning("Oprydning: kunne ikke slette %s: %s", p, exc)
                return
            removed.append((str(p), st.st_size))
            log.info("Oprydning ved opstart: slettede %s (%d bytes)", p.name, st.st_size)

        for d in (self.backup_dir, data_dir / "tmp"):
            try:
                names = sorted(os.listdir(d)) if d.is_dir() and not d.is_symlink() else []
            except OSError as exc:
                log.warning("Oprydning: kunne ikke læse %s: %s", d, exc)
                continue
            for name in names:
                if name.endswith(".tmp") or name.endswith(".tmp-db"):
                    remove(d / name, STALE_TMP_S)
        if trend_path is not None and not trend_fallback:
            for d in dict.fromkeys((data_dir, trend_path.parent)):
                for suffix in ("", "-wal", "-shm"):
                    remove(d / (trend_path.name + ".moved" + suffix), STALE_MOVED_S)
        freed = sum(s for _, s in removed)
        if removed:
            self.note_cleanup(freed, len(removed), 0)
        return {"files": len(removed), "bytes": freed, "names": [Path(n).name for n, _ in removed]}

    def _config_files(self) -> list[tuple[Path, str]]:
        """Projekt-backups (.json og .json.gz) i backupmappen → (sti, slags), sorteret efter navn (= tidspunkt)."""
        out = []
        try:
            names = sorted(os.listdir(self.backup_dir))
        except OSError:
            return []
        for name in names:
            m = _CONFIG_FILE.match(name)
            p = self.backup_dir / name
            if m and p.is_file() and not p.is_symlink():
                out.append((p, m.group("kind")))
        return out

    def save_to_server(self, kind: str, created_by: str) -> str:
        """Gem en projekt-backup som scada-<slags>-<tid>.json.gz (gzip niveau 6; tmp + fsync + replace). ServiceError(507) uden plads."""
        files = self._config_files()
        newest = 0
        if files:
            try:
                newest = max(files, key=lambda f: f[0].stat().st_mtime)[0].stat().st_size
            except OSError:
                newest = 0
        self.require_space(max(int(newest * 1.5), MIN_CONFIG_BACKUP_BYTES), "projekt-backuppen", self.backup_dir,
                           {"auto": "config.auto", "pre-update": "config.pre-update"}.get(kind))
        name = f"scada-{kind}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json.gz"
        path = self.backup_dir / name
        tmp = self.backup_dir / f".{name}.{os.getpid()}-{threading.get_ident()}.tmp"
        data = json.dumps(self.export(created_by), ensure_ascii=False).encode("utf-8")
        try:
            with tmp.open("wb") as f:
                with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=6, mtime=int(time.time())) as gz:
                    view = memoryview(data)
                    for i in range(0, len(view), MB):
                        gz.write(view[i:i + MB])
                f.flush()
                os.fsync(f.fileno())
            safeio.replace(tmp, path)
            _fsync_dir(self.backup_dir)
        finally:
            tmp.unlink(missing_ok=True)
        self._prune(kind)
        return name

    def _prune(self, kind: str) -> None:
        mine = [p for p, k in self._config_files() if k == kind]
        for old in mine[: max(0, len(mine) - self.keep)]:
            old.unlink(missing_ok=True)

    # ------------------------------------------------------- katastrofekopi (DRI-2)

    def _dr_files(self) -> list[Path]:
        """Katastrofekopier i backupmappen (almindelige filer, ingen symlinks), ældste først (navnet er tidspunktet)."""
        try:
            names = sorted(os.listdir(self.backup_dir))
        except OSError:
            return []
        return [p for n in names if _DR_FILE.match(n) and (p := self.backup_dir / n).is_file() and not p.is_symlink()]

    @staticmethod
    def _make_clean_copy(src_path: Path, raw: Path, clean: Path) -> None:
        """Konsistent kopi af databasen uden sessioner. Blokerende (kør i en tråd). Egen skrivebeskyttet forbindelse (ikke tjenestens lås):
        SQLites backup-API tager hele kilden i ÉN læsetransaktion (WAL), så kopien er et øjebliksbillede uanset samtidige skrivninger.
        Derefter tømmes `sessions`, og `VACUUM INTO` skriver en ny fil uden de slettede rækker (de ville ellers ligge i frie sider);
        resultatet kontrolleres med integrity_check. Begge filer oprettes først tomme med 0600 (de indeholder adgangskode-hashes)."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        for p in (raw, clean):
            p.unlink(missing_ok=True)
            os.close(os.open(p, flags, 0o600))
        src = sqlite3.connect(src_path.absolute().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            dst = sqlite3.connect(raw, isolation_level=None)
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")          # én fil, uden -wal
                dst.execute("DELETE FROM sessions")
                dst.execute("VACUUM INTO ?", (str(clean),))
            finally:
                dst.close()
        finally:
            src.close()
        out = sqlite3.connect(clean, isolation_level=None)
        try:
            out.execute("PRAGMA journal_mode=DELETE")
            result = out.execute("PRAGMA integrity_check").fetchall()
            if result != [("ok",)]:
                raise ServiceError(500, f"Katastrofekopien er beskadiget (integrity_check: {result[0][0] if result else 'intet svar'})")
            if out.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] != 0:
                raise ServiceError(500, "Katastrofekopien indeholder stadig sessioner")
        finally:
            out.close()

    def save_dr_copy(self) -> str:
        """Gem en katastrofekopi `scada-db-<tid>.db.gz`: hele databasen (brugere, audit, alarmhistorik) uden sessioner og uden
        `secrets.json`. gzip niveau 6, tmp + fsync + replace, 0600; pladscheck (ServiceError 507 → Status); de ældste ud over `keep` slettes.
        Blokerende (kør i en tråd)."""
        db_path = Path(self.db._path)
        db_size = wal_size = 0
        try:
            db_size = db_path.stat().st_size
            wal_size = db_path.with_name(db_path.name + "-wal").stat().st_size
        except OSError:
            pass
        last_gz = max((p.stat().st_size for p in self._dr_files()), default=0)
        # kopien + den oprensede kopi (VACUUM INTO) + WAL under kopieringen + den komprimerede fil (som seneste, mindst en tredjedel)
        need = 2 * db_size + wal_size + max(int(last_gz * 1.2), db_size // 3, MIN_DR_COPY_BYTES)
        self.require_space(need, "katastrofekopien af databasen", self.backup_dir, "db.auto")
        name = f"scada-db-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db.gz"
        path = self.backup_dir / name
        raw = self.backup_dir / f".{name}.tmp-db"
        clean = self.backup_dir / f".{name}.clean.tmp-db"
        tmp = self.backup_dir / f".{name}.{os.getpid()}-{threading.get_ident()}.tmp"
        try:
            self._make_clean_copy(db_path, raw, clean)
            raw.unlink(missing_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                with clean.open("rb") as src, gzip.GzipFile(fileobj=f, mode="wb", compresslevel=6, mtime=int(time.time())) as gz:
                    shutil.copyfileobj(src, gz, MB)
                f.flush()
                os.fsync(f.fileno())
            safeio.replace(tmp, path)
            _fsync_dir(self.backup_dir)
        finally:
            for p in (raw, clean, tmp):
                p.unlink(missing_ok=True)
                for ext in ("-wal", "-shm", "-journal"):
                    p.with_name(p.name + ext).unlink(missing_ok=True)
        files = self._dr_files()
        for old in files[: max(0, len(files) - max(self.keep, 1))]:
            old.unlink(missing_ok=True)
        log.info("Katastrofekopi gemt: %s (%d bytes)", name, path.stat().st_size)
        return name

    def dr_copy_status(self, now: float | None = None) -> dict[str, Any]:
        """Seneste katastrofekopi til Status og /metrics: antal, alder (s) og størrelse (bytes); alder/størrelse er None uden kopier."""
        now = time.time() if now is None else now
        files = self._dr_files()
        if not files:
            return {"count": 0, "age_s": None, "bytes": None}
        try:
            st = files[-1].stat()
        except OSError:
            return {"count": len(files), "age_s": None, "bytes": None}
        return {"count": len(files), "age_s": max(0, round(now - st.st_mtime)), "bytes": st.st_size}

    def list_server_backups(self) -> list[dict[str, Any]]:
        out = []
        def stat(p: Path) -> os.stat_result | None:
            try:
                return p.stat()
            except OSError:            # en fil, der blev beskåret/slettet, mens listen blev lavet — springes over, vælter ikke listen
                return None
        for p, kind in reversed(self._config_files()):
            if (st := stat(p)) is not None:
                out.append({"name": p.name, "size": st.st_size, "created": st.st_mtime, "kind": _KIND_TEXT.get(kind, kind)})
        for p in reversed(self._dr_files()):
            if (st := stat(p)) is not None:
                out.append({"name": p.name, "size": st.st_size, "created": st.st_mtime, "kind": DR_KIND_TEXT})
        for p in sorted(self.backup_dir.glob("trends-*.db.gz"), reverse=True):
            if (st := stat(p)) is not None:
                out.append({"name": p.name, "size": st.st_size, "created": st.st_mtime,
                            "kind": "historik" if p.name.startswith("trends-auto-") else "historik før PLC fjernet"})
        return sorted(out, key=lambda f: f["created"], reverse=True)

    # ------------------------------------------------------- trend-historik

    def write_trend_snapshot(self, dest_gz: Path, status_key: str | None = None) -> int:
        """Komprimeret øjebliksbillede af trend-historikken → filstørrelse. Blokerende (kør i en tråd)."""
        if self.trend_db is None:
            raise ServiceError(503, "Trend-historikken er ikke startet")
        db_size = wal_size = 0
        try:
            db_path = Path(self.trend_db.path)
            db_size = db_path.stat().st_size
            wal_size = db_path.with_name(db_path.name + "-wal").stat().st_size
        except (OSError, AttributeError, TypeError):
            pass
        last_gz = 0
        try:
            last_gz = max((p.stat().st_size for p in self.backup_dir.glob("trends-*.db.gz")), default=0)
        except OSError:
            pass
        # den ukomprimerede kopi (.tmp-db, inkl. WAL) + den komprimerede fil (som seneste, mindst halvdelen af databasen) + reserve
        need = db_size + wal_size + max(int(last_gz * 1.2), int(db_size * 0.5))
        self.require_space(need, "historik-øjebliksbilledet", dest_gz.parent, status_key)
        raw = dest_gz.with_name(dest_gz.name + ".tmp-db")
        tmp = dest_gz.with_name(dest_gz.name + ".tmp")
        try:
            self.trend_db.snapshot(raw)
            with raw.open("rb") as src, tmp.open("wb") as f:
                with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=6) as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(dest_gz)
        finally:
            raw.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
        return dest_gz.stat().st_size

    def save_trend_snapshot(self, kind: str = "auto") -> str:
        """Øjebliksbillede af historikken. `kind` "foer-plc-fjern": før en PLC fjernes med historik (egen slags, så de
        automatiske ikke ryddes af den — og omvendt). Blokerende (kør i en tråd)."""
        name = f"trends-{kind}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db.gz"
        self.write_trend_snapshot(self.backup_dir / name, "trends.auto" if kind == "auto" else None)
        files = sorted(self.backup_dir.glob(f"trends-{kind}-*.db.gz"))
        for old in files[: max(0, len(files) - max(self.trend_keep, 1 if kind != "auto" else 0))]:
            old.unlink(missing_ok=True)
        return name

    def merge_trends(self, upload: Path) -> dict[str, Any]:
        """Flet en uploadet historik (.db eller .db.gz) ind i den eksisterende. Blokerende (kør i en tråd)."""
        if self.trend_db is None:
            raise ServiceError(503, "Trend-historikken er ikke startet")
        db_file = upload
        unpacked = upload.with_name(upload.name + ".db")
        try:
            with upload.open("rb") as f:
                magic = f.read(16)
            if magic[:2] == b"\x1f\x8b":
                try:
                    with gzip.open(upload, "rb") as src, unpacked.open("wb") as dst:
                        copied = 0
                        while chunk := src.read(1024 * 1024):
                            copied += len(chunk)
                            if copied > MAX_TREND_DB_BYTES:
                                raise ServiceError(413, f"Historikken er for stor udpakket (max {MAX_TREND_DB_BYTES // 1024 // 1024} MB)")
                            dst.write(chunk)
                except (OSError, EOFError):
                    raise ServiceError(400, "Filen er ikke en gyldig .gz-fil") from None
                db_file = unpacked
            elif not magic.startswith(b"SQLite format 3"):
                raise ServiceError(400, "Filen er hverken en trend-historik (.db) eller en komprimeret (.db.gz)")
            try:
                return self.trend_db.merge_from(db_file)
            except ValueError as exc:
                raise ServiceError(400, str(exc)) from None
        finally:
            unpacked.unlink(missing_ok=True)

    def server_backup_path(self, name: str) -> Path:
        if not _BACKUP_NAME.match(name):  # forsvar mod sti-traversering
            raise ServiceError(400, "Ugyldigt filnavn")
        path = self.backup_dir / name
        if not path.is_file():
            raise ServiceError(404, f"Backup '{name}' findes ikke")
        return path

    # ----------------------------------------------------------- validering

    def validate(self, backup: Any) -> dict[str, Any]:
        """Returnér normaliserede data klar til replace_project. Kaster ServiceError(400) med alle fundne fejl."""
        errors: list[str] = []

        def err(msg: str) -> None:
            if len(errors) < MAX_ERRORS:
                errors.append(msg)

        if not isinstance(backup, dict) or backup.get("format") != FORMAT:
            raise ServiceError(400, "Filen er ikke en HypervisionPLC SCADA-backup")
        if backup.get("format_version") != FORMAT_VERSION:
            raise ServiceError(400, f"Ukendt backup-formatversion {backup.get('format_version')!r} — forventet {FORMAT_VERSION}")
        for key in ("plcs", "tags", "drawings", "bindings"):
            if not isinstance(backup.get(key), list):
                raise ServiceError(400, f"Backup mangler listen '{key}'")

        plcs, plc_keys = [], set()
        for i, p in enumerate(backup["plcs"]):
            where = f"PLC #{i + 1}"
            if not isinstance(p, dict):
                err(f"{where}: ikke et objekt")
                continue
            key = p.get("key")
            if not isinstance(key, str) or not PLC_KEY_RE.match(key) or key in plc_keys:
                err(f"{where}: ugyldig eller dublet nøgle {key!r}")
                continue
            try:
                url = normalize_base_url(p.get("base_url", ""))
            except ServiceError as exc:
                err(f"PLC {key}: {exc.message}")
                continue
            username = p.get("username")
            if not isinstance(username, str) or not username.strip():
                err(f"PLC {key}: brugernavn mangler")
                continue
            plc_keys.add(key)
            plcs.append({"key": key, "name": str(p.get("name") or key)[:64], "base_url": url,
                         "username": username.strip(), "enabled": bool(p.get("enabled", True)),
                         "sse_enabled": bool(p.get("sse_enabled", True)), "verify_tls": bool(p.get("verify_tls", True))})

        tags, tag_names = [], set()
        for i, t in enumerate(backup["tags"]):
            name = t.get("name") if isinstance(t, dict) else None
            if not isinstance(name, str) or not TAG_NAME_RE.match(name) or name in tag_names:
                err(f"Tag #{i + 1}: ugyldigt eller dublet navn {name!r}")
                continue
            try:
                source = parse_source(t.get("source"))
            except TagSourceError as exc:
                err(f"Tag {name}: {exc}")
                continue
            if source.plc not in plc_keys:
                err(f"Tag {name}: PLC '{source.plc}' findes ikke i backuppen")
                continue
            scale, offset = t.get("scale", 1), t.get("offset", 0)
            nums_ok = all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                          for x in (scale, offset)) and scale != 0
            lo, hi = t.get("min"), t.get("max")
            if not nums_ok or any(x is not None and (isinstance(x, bool) or not isinstance(x, (int, float)))
                                  for x in (lo, hi)) or (lo is not None and hi is not None and lo > hi):
                err(f"Tag {name}: ugyldig skala/offset/min/max")
                continue
            writable = bool(t.get("writable", False))
            if writable and source.kind not in WRITABLE_KINDS:
                err(f"Tag {name}: kun hr/coil kan være skrivbare")
                continue
            dec = t.get("decimals")
            if dec is not None and (isinstance(dec, bool) or not isinstance(dec, int) or not 0 <= dec <= 6):
                err(f"Tag {name}: decimals skal være 0-6")
                continue
            alarm, alarm_err = _alarm_fields(t, source.datatype)
            if alarm_err:
                err(f"Tag {name}: {alarm_err}")
                continue
            priority = t.get("priority") or "normal"   # ældre backups har ingen prioritet
            if priority not in ("normal", "high") or (priority == "high" and not source.is_external):
                err(f"Tag {name}: priority skal være 'normal' (eller 'high' for eksterne Modbus-tags)")
                continue
            alarm["priority"] = priority
            tag_names.add(name)
            tags.append({"name": name, "source": str(source), "plc": source.plc,
                         "description": str(t.get("description") or "")[:200], "unit": str(t.get("unit") or "")[:16],
                         "scale": float(scale), "offset": float(offset), "decimals": dec, "writable": writable,
                         "min": lo, "max": hi, "confirm_write": bool(t.get("confirm_write", True)), **alarm})

        drawings, versions, files, drawing_ids = [], [], {}, set()
        for i, d in enumerate(backup["drawings"]):
            did = d.get("id") if isinstance(d, dict) else None
            if not isinstance(did, str) or not _DRAWING_ID.match(did) or did in drawing_ids:
                err(f"Tegning #{i + 1}: ugyldigt eller dublet id {did!r}")
                continue
            vlist = d.get("versions")
            if not isinstance(vlist, list) or not vlist:
                err(f"Tegning {did}: ingen versioner")
                continue
            numbers: set[int] = set()
            ok = True
            for v in vlist:
                num = v.get("version") if isinstance(v, dict) else None
                if not isinstance(num, int) or num < 1 or num in numbers:
                    err(f"Tegning {did}: ugyldigt versionsnummer {num!r}")
                    ok = False
                    continue
                try:
                    result = sanitize_svg(v.get("svg") or "")
                except SvgError as exc:
                    err(f"Tegning {did} v{num}: {exc}")
                    ok = False
                    continue
                numbers.add(num)
                files[(did, num)] = result.svg
                versions.append({"drawing_id": did, "version": num, "comment": str(v.get("comment") or "")[:200],
                                 "size": len(result.svg.encode()), "width": result.width, "height": result.height,
                                 "created_at": v.get("created_at") if isinstance(v.get("created_at"), (int, float)) else None})
            active = d.get("active_version")
            if ok and active not in numbers:
                err(f"Tegning {did}: aktiv version {active!r} findes ikke")
                ok = False
            if ok:
                drawing_ids.add(did)
                drawings.append({"id": did, "name": str(d.get("name") or did)[:80], "active_version": active,
                                 "disabled": d.get("disabled") is True})   # ældre backups har ingen deaktivering

        # Tegningshierarkiet (v6.22.0): ugyldige forældre (ukendt/sig selv/cirkel/for dyb) ryddes — aldrig en fejl.
        # Ældre backups har ingen parent_id (alle på øverste niveau).
        raw_parents: dict[str, Any] = {}
        for rd in backup["drawings"]:
            if isinstance(rd, dict) and isinstance(rd.get("id"), str):
                raw_parents.setdefault(rd["id"], rd.get("parent_id"))     # første forekomst gælder (som ved selve tegningen)
        parent_map, dropped = sanitize_parents({d["id"]: raw_parents.get(d["id"]) for d in drawings},
                                               {d["id"]: d["name"] for d in drawings})
        for line in dropped:
            log.warning("Backup: forælder ryddes ved gendannelse — %s", line)
        for d in drawings:
            d["parent_id"] = parent_map.get(d["id"])

        bindings, seen = [], set()
        for i, b in enumerate(backup["bindings"]):
            if not isinstance(b, dict):
                err(f"Binding #{i + 1}: ikke et objekt")
                continue
            did, element = b.get("drawing_id"), b.get("element")
            if did not in drawing_ids or not isinstance(element, str) or not element:
                err(f"Binding #{i + 1}: ukendt tegning {did!r} eller element mangler")
                continue
            try:
                nb = validate_binding(b)
            except BindingError as exc:
                err(f"Binding {did}#{element}: {exc}")
                continue
            if nb["anim"] == "click:goto":
                if nb["params"]["drawing"] not in drawing_ids:
                    err(f"Binding {did}#{element}: goto-tegning '{nb['params']['drawing']}' findes ikke i backuppen")
                    continue
            elif missing := [t for t in binding_tags(nb) if t not in tag_names]:
                err(f"Binding {did}#{element}: tagget '{missing[0]}' findes ikke i backuppen")
                continue
            pos = b.get("position", 0)
            if not isinstance(pos, int) or (did, element, pos) in seen:
                err(f"Binding {did}#{element}: ugyldig/dublet position")
                continue
            seen.add((did, element, pos))
            bindings.append({"drawing_id": did, "element": element, "position": pos, **nb})

        symbol_meta = []
        raw_meta = backup.get("symbol_meta", [])  # ældre backups har ingen symbol-forklaringer
        if not isinstance(raw_meta, list):
            err("symbol_meta skal være en liste")
            raw_meta = []
        for i, m in enumerate(raw_meta):
            if (not isinstance(m, dict) or m.get("drawing_id") not in drawing_ids or not isinstance(m.get("element"), str)
                    or not isinstance(m.get("description"), str) or len(m["description"]) > 500):
                err(f"Symbol-forklaring #{i + 1}: ugyldig (kendt tegning, element og tekst på højst 500 tegn kræves)")
                continue
            symbol_meta.append({"drawing_id": m["drawing_id"], "element": m["element"], "description": m["description"]})

        symbol_config = []
        raw_cfg = backup.get("symbol_config", [])  # ældre backups har ingen symbol-konfigurationer
        if not isinstance(raw_cfg, list):
            err("symbol_config skal være en liste")
            raw_cfg = []
        tag_names_all = {t["name"] for t in tags}
        for i, c in enumerate(raw_cfg):
            if not isinstance(c, dict) or c.get("drawing_id") not in drawing_ids or not isinstance(c.get("element"), str):
                err(f"Symbol-konfiguration #{i + 1}: ukendt tegning eller element mangler")
                continue
            if c["element"].startswith("sv~"):
                continue     # en signalvejs opsætning (før v6.0.0-b0395): signalvejene er fjernet
            where = f"Symbol {c['drawing_id']}#{c['element']}"
            try:
                cfg = SymbolConfig.model_validate(c.get("config")).model_dump()
            except ValidationError as exc:
                err(f"{where}: ugyldig konfiguration ({exc.errors()[0].get('msg', 'fejl')})")
                continue
            if too_many_anims(cfg, c["element"]):
                err(f"{where}: for mange animationer")
                continue
            if missing := [t for t in config_tags(cfg) if t not in tag_names_all]:
                err(f"{where}: tagget '{missing[0]}' findes ikke i backuppen")
                continue
            for sg in cfg.get("signals", []):
                sg["virtual"] = False        # virtuelle signaler er fjernet (v6.0.0-b0395)
            for a in cfg.get("anims", []):
                a["auto"] = False
            symbol_config.append({"drawing_id": c["drawing_id"], "element": c["element"], "config": cfg})

        symbol_groups = []
        raw_groups = backup.get("symbol_groups", [])  # ældre backups har ingen symbolgrupper
        if not isinstance(raw_groups, list):
            err("symbol_groups skal være en liste")
            raw_groups = []
        seen_groups: set[tuple[str, str]] = set()
        for i, g in enumerate(raw_groups):
            ok = (isinstance(g, dict) and g.get("drawing_id") in drawing_ids and isinstance(g.get("name"), str)
                  and 0 < len(g["name"]) <= MAX_GROUP_NAME and g.get("kind") in GROUP_KINDS
                  and isinstance(g.get("members"), list) and len(g["members"]) <= MAX_GROUP_MEMBERS
                  and all(isinstance(m, str) and 0 < len(m) <= 120 for m in g["members"]))
            if not ok:
                err(f"Symbolgruppe #{i + 1}: ugyldig (kendt tegning, navn, art og medlemmer kræves)")
                continue
            if (g["drawing_id"], g["name"].casefold()) in seen_groups:
                err(f"Symbolgruppe '{g['name']}' på {g['drawing_id']}: navnet findes to gange")
                continue
            if sum(1 for d, _ in seen_groups if d == g["drawing_id"]) >= MAX_GROUPS:
                err(f"Tegningen {g['drawing_id']} har flere end {MAX_GROUPS} symbolgrupper")
                continue
            seen_groups.add((g["drawing_id"], g["name"].casefold()))
            members = list(dict.fromkeys(g["members"]))
            anims: dict[str, list[dict[str, Any]]] = {}
            raw_anims = g.get("anims") or {}   # backups fra før v0.131.0 har ingen gruppe-animationer
            bad = not isinstance(raw_anims, dict)
            for el, lst in ({} if bad else raw_anims).items():
                try:
                    cfg = SymbolConfig.model_validate({"op": "view", "anims": lst}).model_dump()
                except ValidationError as exc:
                    err(f"Symbolgruppe '{g['name']}', {el}: ugyldige animationer ({exc.errors()[0].get('msg', 'fejl')})")
                    continue
                if too_many_anims(cfg):
                    err(f"Symbolgruppe '{g['name']}', {el}: for mange animationer")
                    continue
                if el not in members:
                    err(f"Symbolgruppe '{g['name']}': animationer på '{el}', som ikke er medlem")
                elif missing := [t for t in config_tags(cfg) if t not in tag_names_all]:
                    err(f"Symbolgruppe '{g['name']}', {el}: tagget '{missing[0]}' findes ikke i backuppen")
                else:
                    anims[el] = cfg["anims"]
            if bad:
                err(f"Symbolgruppe '{g['name']}': anims skal være et objekt")
            symbol_groups.append({"drawing_id": g["drawing_id"], "name": g["name"], "kind": g["kind"],
                                  "members": members, "anims": anims})

        connection_groups = []
        raw_cg = backup.get("connection_groups", [])   # forbindelsesgrupper (v6.1.0); ældre backups har ingen
        if not isinstance(raw_cg, list):
            err("connection_groups skal være en liste")
            raw_cg = []
        seen_cg: set[tuple[str, str]] = set()
        for i, g in enumerate(raw_cg):
            ok = (isinstance(g, dict) and g.get("drawing_id") in drawing_ids and isinstance(g.get("name"), str) and len(g["name"]) <= 60
                  and isinstance(g.get("members"), list) and len(g["members"]) <= MAX_CG_MEMBERS
                  and all(isinstance(m, str) and 0 < len(m) <= 120 for m in g["members"]))
            if not ok:
                err(f"Forbindelsesgruppe #{i + 1}: ugyldig (kendt tegning, navn og medlemmer kræves)")
                continue
            if not isinstance(g.get("is_default", False), bool):
                err(f"Forbindelsesgruppe #{i + 1}: is_default skal være sand eller falsk")
                continue
            if not g.get("is_default"):
                try:
                    g = {**g, "name": clean_conn_name(g["name"])}
                except ServiceError as exc:
                    err(f"Forbindelsesgruppe #{i + 1}: {exc.message}")
                    continue
            key = (g["drawing_id"], "" if g.get("is_default") else g["name"].casefold())
            if key in seen_cg:
                err(f"Forbindelsesgruppe '{g['name']}' på {g['drawing_id']}: findes to gange")
                continue
            try:
                anims = clean_conn_anims(g.get("anims", []))
            except ServiceError as exc:
                err(f"Forbindelsesgruppe '{g['name']}': {exc.message}")
                continue
            seen_cg.add(key)
            connection_groups.append({"drawing_id": g["drawing_id"], "name": "" if g.get("is_default") else g["name"],
                                      "is_default": bool(g.get("is_default")), "members": list(dict.fromkeys(g["members"])), "anims": anims})

        sim_scenarios = []
        raw_sim = backup.get("sim_scenarios", [])     # simulatorens scenarier (v6.5.0); ældre backups har ingen
        if not isinstance(raw_sim, list):
            err("sim_scenarios skal være en liste")
            raw_sim = []
        seen_sim: set[tuple[str, str]] = set()
        for i, s in enumerate(raw_sim):
            if not isinstance(s, dict) or s.get("drawing_id") not in drawing_ids:
                err(f"Simulator-scenarie #{i + 1}: ukendt tegning")
                continue
            try:
                clean = clean_scenario(s)
            except ServiceError as exc:
                err(f"Simulator-scenarie #{i + 1}: {exc.message}")
                continue
            key = (s["drawing_id"], clean["name"].casefold())
            if key in seen_sim:
                err(f"Simulator-scenarie '{clean['name']}' på {s['drawing_id']}: findes to gange")
                continue
            if sum(1 for x in sim_scenarios if x["drawing_id"] == s["drawing_id"]) >= MAX_SCENARIOS:
                err(f"Simulator-scenarier på {s['drawing_id']}: højst {MAX_SCENARIOS}")
                continue
            seen_sim.add(key)
            sim_scenarios.append({"drawing_id": s["drawing_id"], **clean})

        trend_views = []
        raw_views = backup.get("trend_views", [])   # ældre backups har ingen gemte trend-visninger
        if not isinstance(raw_views, list):
            err("trend_views skal være en liste")
            raw_views = []
        seen_views: set[str] = set()
        for i, v in enumerate(raw_views):
            try:
                clean = clean_view(v if isinstance(v, dict) else {})
            except ServiceError as exc:
                err(f"Trend-visning #{i + 1}: {exc.message}")
                continue
            if clean["name"].casefold() in seen_views:
                err(f"Trend-visning '{clean['name']}': navnet findes to gange")
                continue
            seen_views.add(clean["name"].casefold())
            trend_views.append(clean)

        symbol_ports: dict[str, list[list[float]]] = {}
        raw_ports = backup.get("symbol_ports", {})   # ældre backups har ingen rettede tilslutningspunkter
        if not isinstance(raw_ports, dict):
            err("symbol_ports skal være et objekt")
            raw_ports = {}
        if len(raw_ports) > MAX_TYPES:
            err(f"symbol_ports: højst {MAX_TYPES} symboler kan have rettede tilslutningspunkter")
            raw_ports = {}
        for sym_type, ports in raw_ports.items():
            try:
                symbol_ports[clean_type(sym_type)] = clean_ports(ports)
            except ServiceError as exc:
                err(f"Tilslutningspunkter for '{sym_type}': {exc.message}")

        symbol_flow: dict[str, Any] | None = None
        if "symbol_flow" in backup:   # ældre backups har ingen ind/ud-definitioner: så røres de ikke ved gendannelse
            raw_flow = backup["symbol_flow"]
            symbol_flow = {}
            if not isinstance(raw_flow, dict) or len(raw_flow) > MAX_TYPES:
                err("symbol_flow skal være et objekt med højst %d symboler" % MAX_TYPES)
                raw_flow = {}
            for sym_type, d in raw_flow.items():
                try:
                    symbol_flow[clean_type(sym_type)] = clean_def(d)
                except ServiceError as exc:
                    err(f"Ind/ud for '{sym_type}': {exc.message}")

        # Egne symboler (v3.28.0) — ældre backups har dem ikke; så røres bibliotekets egne symboler ikke ved gendannelse
        library: dict[str, Any] = {}
        if "library_symbols" in backup:
            raw_lib = backup.get("library_symbols")
            if not isinstance(raw_lib, list) or len(raw_lib) > lib.MAX_SYMBOLS:
                err(f"library_symbols skal være en liste med højst {lib.MAX_SYMBOLS} symboler")
                raw_lib = []
            lib_rows, lib_labels, lib_types = [], set(), set()
            for i, ls in enumerate(raw_lib):
                try:
                    if not isinstance(ls, dict):
                        raise ServiceError(400, "skal være et objekt")
                    t = lib.clean_type(ls.get("type"))
                    label = lib.clean_label(ls.get("label"))
                    if label.casefold() in lib_labels:
                        raise ServiceError(400, "navnet findes to gange")
                    if t in lib_types:
                        raise ServiceError(400, f"typen '{t}' findes to gange")
                    lib_types.add(t)
                    lib_labels.add(label.casefold())
                    svg = lib.clean_fragment(str(ls.get("svg", "")), {"x": 0, "y": 0, "w": 100, "h": 100})
                    version = ls.get("version", 1)
                    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
                        raise ServiceError(400, "ugyldig version")
                    lib_rows.append({"type": t, "label": label, "hint": lib.clean_hint(ls.get("hint")), "svg": svg,
                                     "preset": lib.check_preset(ls.get("preset"), svg), "version": version})
                except ServiceError as exc:
                    err(f"Eget symbol #{i + 1}: {exc.message}")
            library["library_symbols"] = lib_rows
            try:
                raw_layout = backup.get("library_layout")
                library["library_layout"] = (lib.clean_layout(raw_layout, {r["type"] for r in lib_rows})
                                             if raw_layout else None)
            except ServiceError as exc:
                err(f"Bibliotekets opdeling: {exc.message}")

        schedules = []
        raw_schedules = backup.get("schedules", [])  # ældre backups har ingen ugeprogrammer
        if not isinstance(raw_schedules, list):
            err("schedules skal være en liste")
            raw_schedules = []
        tag_rows = {t["name"]: {**t, "writable": bool(t["writable"])} for t in tags}
        seen_names: set[str] = set()
        for i, s in enumerate(raw_schedules):
            try:
                clean = validate_schedule(s, tag_rows)
            except ServiceError as exc:
                err(f"Ugeprogram #{i + 1}: {exc.message}")
                continue
            if clean["name"] in seen_names:
                err(f"Ugeprogram '{clean['name']}': navnet findes to gange")
                continue
            seen_names.add(clean["name"])
            schedules.append(clean)

        if errors:
            more = " (flere fejl udeladt)" if len(errors) >= MAX_ERRORS else ""
            raise ServiceError(400, "Backuppen kan ikke gendannes — intet er ændret:\n- " + "\n- ".join(errors) + more)
        settings = backup.get("settings") if isinstance(backup.get("settings"), dict) else {}
        start = settings.get("start_drawing")
        # En start-tegning der ikke findes i backuppen ignoreres (ikke en fejl — Overview viser så den første)
        return {"plcs": plcs, "tags": tags, "drawings": drawings, "versions": versions, "bindings": bindings,
                "files": files, "settings": {"start_drawing": start if start in drawing_ids else None},
                "schedules": schedules, "symbol_meta": symbol_meta, "symbol_config": symbol_config,
                "symbol_groups": symbol_groups, "connection_groups": connection_groups, "sim_scenarios": sim_scenarios,
                "trend_views": trend_views,
                "symbol_ports": symbol_ports, **({"symbol_flow": symbol_flow} if symbol_flow is not None else {}), **library}

    # ---------------------------------------------------------------- restore

    def _swap_in_project(self, data: dict[str, Any]) -> None:
        """Skift filer og database ud (blokerende; kør i en tråd). Under `mutation_lock`: ikke samtidig med en beskæring af versioner
        eller nye versioner (DRI-3). Fejler databasen, gendannes de gamle filer."""
        staging = self.files.stage(data["files"])
        with self.files.mutation_lock:
            old_dir = self.files.swap_in(staging)
            try:
                self.db.replace_project(data)
            except Exception:
                log.exception("Restore fejlede i databasen — gamle tegningsfiler gendannes")
                self.files.swap_back(old_dir)
                self.db.invalidate_symbols()   # runtimen kan have indlæst nye filer med den gamle database imellem (PERF-3)
                raise ServiceError(500, "Restore fejlede — den tidligere tilstand er bevaret") from None
            shutil.rmtree(old_dir, ignore_errors=True)
            from .drawings import PRUNE_DONE_KEY
            self.db.set_meta(PRUNE_DONE_KEY, None)   # de gendannede versioner kan beskæres: ny backup før den første beskæring

    async def restore(self, backup: Any, actor: str) -> dict[str, Any]:
        async with self._lock:
            # validering og sikkerhedskopien før gendannelsen (database, tegningsfiler, gzip, fsync) er blokerende: i tråde, så live-data,
            # alarmer og login ikke fryser, mens en stor backup behandles (DRI-9)
            data = await asyncio.to_thread(self.validate, backup)
            before = await asyncio.to_thread(self.save_to_server, "foer-restore", actor)
            old_plcs = {p["key"]: (p["base_url"], bool(p["verify_tls"])) for p in self.db.list_plcs()}
            old_keys = set(old_plcs)
            await asyncio.to_thread(self._swap_in_project, data)      # låsen tages i tråden: event-loopet blokeres ikke

            new_keys = {p["key"] for p in data["plcs"]}
            for key in old_keys - new_keys:
                self.manager.secrets.delete_plc_password(key)
            # SIK-5: en PLC med samme nøgle, men en anden modpart (skema/vært/port) i backuppen: den gemte adgangskode hører til den gamle
            # server og slettes (adgangskoder følger ikke med i en backup) — ellers ville den blive sendt til en anden adresse.
            # Samme regel som ved redigering: slår backuppen certifikatkontrollen fra (https), slettes den også
            def _changed(p: dict[str, Any]) -> bool:
                old_url, old_verify = old_plcs[p["key"]]
                weakened = old_verify and not p["verify_tls"] and old_url.lower().startswith("https")
                return url_endpoint(p["base_url"]) != url_endpoint(old_url) or weakened
            cleared = [p["key"] for p in data["plcs"]
                       if p["key"] in old_plcs and _changed(p) and self.manager.secrets.has_plc_password(p["key"])]
            for key in cleared:
                self.manager.secrets.delete_plc_password(key)
            if cleared:
                log.warning("Restore: gemt adgangskode slettet for %d PLC'er med ny adresse eller uden certifikatkontrol i backuppen: %s",
                            len(cleared), ", ".join(cleared))
            self.manager.cache.remove(list(self.manager.cache.snapshot().keys()))
            for key in old_keys | new_keys:
                await self.manager.reload_plc(key)
            missing = sorted(k for k in new_keys if not self.manager.secrets.has_plc_password(k))
            pins = self.db.symbol_pin_keys()
            missing_pins = sorted(f"{c['drawing_id']}#{c['element']}" for c in data.get("symbol_config", [])
                                  if any((c["config"].get("lock") or {}).get("positions") or [])
                                  and (c["drawing_id"], c["element"]) not in pins)
            log.info("Restore gennemført af %s: %d PLC'er, %d tags, %d tegninger, %d bindinger",
                     actor, len(data["plcs"]), len(data["tags"]), len(data["drawings"]), len(data["bindings"]))
            return {"plcs": len(data["plcs"]), "tags": len(data["tags"]), "drawings": len(data["drawings"]),
                    "schedules": len(data["schedules"]),
                    "versions": len(data["versions"]), "bindings": len(data["bindings"]),
                    "symbol_configs": len(data.get("symbol_config", [])), "symbol_groups": len(data.get("symbol_groups", [])),
                    # B5: symboler med nøglelås uden kode (fx gendannet på en ny server) — en tekniker skal sætte koden
                    "missing_pins": missing_pins,
                    "missing_passwords": missing, "passwords_cleared": len(cleared), "pre_restore_backup": before}
