"""OTA-opdatering (lag 3): tjek og stil en opdateringspakke klar, og bed den privilegerede hjælper om at installere den.

Arbejdsdeling (se deploy/apply-update.sh):
  * SCADA-tjenesten kører som en almindelig bruger og kan hverken skrive til programmappen eller genstarte sig selv.
  * Den modtager pakken, KONTROLLERER den (uden at pakke den ud), tager en backup og lægger `apply.request` i
    `<data>/updates/`. En root-tjeneste (systemd .path) installerer pakken, genstarter, tjekker /api/health og
    ruller tilbage ved fejl. Hjælperen skriver status og log i sin EGEN root-ejede mappe (`state_dir`, standard
    /var/lib/hypervisionplc-scada-update), som tjenesten kun læser; en ældre version af hjælperen skrev i `<data>/updates/`,
    så begge steder læses, og den nyeste status (højeste `ts`) vinder.
  * Pakken pakkes aldrig ud her — hjælperen flytter den ind i sin egen mappe, kopierer den, tjekker kontrolsummen og pakker
    selv ud som root.

Signerede pakker (SIK-4): pakken skal have udgiverens signatur (`<pakke>.sig`), som gemmes ved siden af den klargjorte pakke
(`staged.tar.sig`). Tjenesten forhåndskontrollerer signaturen (services/signing.py), så en usigneret pakke afvises straks;
den bindende kontrol sker i root-hjælperen, før noget fra pakken køres. Kontrolsummen beskytter mod beskadigelse og mod at en
anden pakke end den godkendte installeres; signaturen mod en pakke, udgiveren ikke har lavet (også fra en kompromitteret tjeneste).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import tarfile
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator

from ..config import read_version
from ..safeio import read_nofollow
from . import signing
from .errors import ServiceError

log = logging.getLogger(__name__)

MAX_PACKAGE_BYTES = 60 * 1024 * 1024      # under nginx' grænse (64 MB), så fejlen kommer fra appen og ikke som en nginx-side
MAX_FILES = 20_000
MAX_UNPACKED_BYTES = 600 * 1024 * 1024
ROOT = "scada"
REQUIRED = ("version.json", "deploy/install.sh", "deploy/apply-update.sh", "backend/app/main.py",
            "backend/requirements.txt", "frontend/dist/index.html")
_VERSION = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}(\.\d{1,4})?\Z")   # MAJOR.MINOR.PATCH[.D] — D under fejlsøgning (CLAUDE.md)
_BUILD = re.compile(r"^\d{1,6}\Z")
_USER = re.compile(r"[^A-Za-z0-9_.@-]")
APPLYING_STALE_S = 50 * 60               # "applying" så længe = gået i stå (hjælperens TimeoutStartSec er 45 min, DRI-1)
NO_HELPER_STALE_S = 2 * 60               # ... eller efter 2 min, hvis opdateringstjenesten slet ikke kører (fx genstart midt i opdateringen)
HELPER_UNIT = "hypervisionplc-scada-update.service"
DEFAULT_STATE_DIR = Path("/var/lib/hypervisionplc-scada-update")   # root-ejet: hjælperens status.json og update.log


_helper_cache: tuple[float, bool | None] = (0.0, None)


def helper_running() -> bool | None:
    """Kører opdateringstjenesten (root-hjælperen)? None = kan ikke afgøres (ingen systemd). Svaret huskes i 10 s, så siden, der
    spørger om opdateringsstatus hvert par sekunder, ikke hver gang venter på systemctl."""
    global _helper_cache
    now = time.monotonic()
    if now - _helper_cache[0] < 10:
        return _helper_cache[1]
    try:
        out = subprocess.run(["systemctl", "is-active", HELPER_UNIT], capture_output=True, text=True, timeout=5).stdout.strip()
        val: bool | None = out in ("active", "activating", "reloading", "deactivating")
    except (OSError, subprocess.SubprocessError):
        val = None
    _helper_cache = (now, val)
    return val


def _key(version: str, build: str) -> tuple[int, int, int, int, int]:
    """Sammenligningsnøgle; debug-versioner har et fjerde tal (0.63.1.1 er nyere end 0.63.1)."""
    parts = [int(x) for x in version.split(".")]
    if len(parts) not in (3, 4):
        raise ValueError(f"Ugyldig version: {version}")
    major, minor, patch = parts[:3]
    debug = parts[3] if len(parts) == 4 else 0
    return major, minor, patch, debug, int(build)


def relation(current: dict[str, str], new: dict[str, str]) -> str:
    """'newer' | 'same' | 'older' | 'unknown' (den installerede version kan ikke læses)."""
    try:
        a, b = _key(current["version"], current["build"]), _key(new["version"], new["build"])
    except (KeyError, ValueError):
        return "unknown"
    return "newer" if b > a else "same" if b == a else "older"


def read_json_file(path: Path) -> dict[str, Any] | None:
    """Læs en JSON-fil uden at følge et symlink (scada-tool kører som root og læser også i tjenestens mappe)."""
    try:
        data = json.loads(read_nofollow(path).decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _ts(status: dict[str, Any] | None) -> float:
    try:
        return float((status or {}).get("ts", 0))
    except (TypeError, ValueError):
        return 0.0


def latest_status(*dirs: Path) -> tuple[dict[str, Any] | None, Path | None]:
    """Nyeste `status.json` blandt mapperne (højeste `ts`; ved lige tid vinder den første) og den mappe, den lå i.
    Den root-ejede mappe skal stå først: en opdatering FRA en ældre version skriver stadig i `<data>/updates/`."""
    best: dict[str, Any] | None = None
    where: Path | None = None
    for d in dirs:
        st = read_json_file(d / "status.json")
        if st is not None and (best is None or _ts(st) > _ts(best)):
            best, where = st, d
    return best, where


def inspect_package(path: Path) -> dict[str, Any]:
    """Kontrollér en pakke uden at pakke den ud: sikre filnavne, kun filer og mapper, størrelser, nødvendige filer og version.
    → {version, build, sha256, size, files}. Kaster ServiceError(400) med en klar besked."""
    size = path.stat().st_size
    if size == 0:
        raise ServiceError(400, "Ingen fil modtaget")
    if size > MAX_PACKAGE_BYTES:
        raise ServiceError(413, f"Pakken er for stor (max {MAX_PACKAGE_BYTES // 1024 // 1024} MB)")
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    names: set[str] = set()
    total = 0
    version_raw: bytes | None = None
    try:
        with tarfile.open(path, "r:*") as tar:
            for member in tar:
                if len(names) >= MAX_FILES:
                    raise ServiceError(400, f"Pakken har for mange filer (max {MAX_FILES})")
                name = member.name
                parts = PurePosixPath(name).parts
                if not parts or name.startswith(("/", "\\")) or "\\" in name or ".." in parts or ":" in parts[0]:
                    raise ServiceError(400, f"Pakken indeholder en usikker sti: {name[:80]}")
                if parts[0] != ROOT:
                    raise ServiceError(400, f"Alt i pakken skal ligge under '{ROOT}/' (fandt '{name[:80]}') — byg den med deploy/make-package.sh")
                if not (member.isreg() or member.isdir()):
                    raise ServiceError(400, f"Pakken indeholder noget andet end filer og mapper ({name[:80]})")
                total += member.size
                if total > MAX_UNPACKED_BYTES:
                    raise ServiceError(400, "Pakken fylder for meget udpakket")
                names.add("/".join(parts))
                if name.rstrip("/") == f"{ROOT}/version.json" and member.isreg():
                    stream = tar.extractfile(member)
                    version_raw = stream.read(4096) if stream else None
    except tarfile.TarError:
        raise ServiceError(400, "Filen er ikke en gyldig tar-pakke (.tar, .tar.gz eller .tgz)") from None
    except EOFError:
        raise ServiceError(400, "Pakken er beskadiget eller afbrudt (uventet slutning)") from None
    missing = [r for r in REQUIRED if f"{ROOT}/{r}" not in names]
    if missing:
        raise ServiceError(400, f"Pakken mangler: {', '.join(missing)}")
    try:
        meta = json.loads(version_raw or b"")
        version, build = str(meta["version"]), str(meta["build"])
    except (ValueError, KeyError, TypeError):
        raise ServiceError(400, "version.json i pakken kan ikke læses") from None
    if not _VERSION.match(version) or not _BUILD.match(build):
        raise ServiceError(400, f"version.json i pakken har et ugyldigt versionsnummer ({version} build {build})")
    return {"version": version, "build": build, "sha256": digest.hexdigest(), "size": size, "files": len(names)}


class UpdateService:
    def __init__(self, data_dir: Path, backups: Any, current: Callable[[], dict[str, str]] = read_version,
                 state_dir: Path | None = None, keys_dir: Path | None = None):
        self.dir = data_dir / "updates"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state = state_dir or DEFAULT_STATE_DIR      # ejes af root: hjælperens status og log (tjenesten kun læser)
        self.keys_dir = keys_dir or signing.DEFAULT_KEYS_DIR   # udgiverens offentlige nøgler (root-ejet, SIK-4)
        self.backups = backups
        self.current = current
        self._receiving = threading.Lock()   # én pakke modtages ad gangen (upload eller GitHub)
        self.helper_running = helper_running

    # ------------------------------------------------------------- filer
    @property
    def enabled(self) -> bool:
        """Hjælperen er installeret (install.sh lægger markøren)."""
        return (self.dir / "enabled").is_file()

    @property
    def incoming(self) -> Path:
        return self.dir / "incoming.tar"

    def _read(self, name: str) -> dict[str, Any] | None:
        try:
            data = json.loads((self.dir / name).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _write(self, name: str, data: dict[str, Any]) -> None:
        tmp = self.dir / f"{name}.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.dir / name)

    def _last_status(self) -> tuple[dict[str, Any] | None, Path]:
        """Nyeste status fra den root-ejede mappe og den gamle placering (se `latest_status`) + mappen den kom fra."""
        last, where = latest_status(self.state, self.dir)
        return last, where or self.state

    def _log_tail(self, lines: int = 40, source: Path | None = None) -> list[str]:
        """Loggen fra samme sted som den viste status (ellers den root-ejede, så den gamle placering)."""
        for d in ([source] if source else []) + [self.state, self.dir]:
            try:
                return (d / "update.log").read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
            except OSError:
                continue
        return []

    # ------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        current = self.current()
        staged = self._read("staged.json")
        if staged:
            staged["relation"] = relation(current, staged)
        last, source = self._last_status()
        pending = (self.dir / "apply.request").exists()
        state = (last or {}).get("state", "idle")
        if pending and state not in ("applying", "queued"):
            state = "queued"
        if state in ("applying", "queued") and last:
            age = time.time() - float(last.get("ts", 0))
            # en genstart midt i en opdatering efterlader "applying" for evigt — uden en kørende hjælper regnes den som hængende efter 2 min
            # Kører hjælperen beviseligt, er den aldrig "hængende" (systemd stopper den selv efter TimeoutStartSec, og OnFailure genopretter)
            running = self.helper_running() if age > NO_HELPER_STALE_S else None
            if running is not True and (age > APPLYING_STALE_S or (age > NO_HELPER_STALE_S and running is False)):
                state = "stalled"
        if (state == "failed" and last and current and str(last.get("from", "")) != str(last.get("to", ""))
                and str(last.get("to", "")) == f"{current.get('version')} build {current.get('build')}"):
            # "failed", men den nye version ER installeret og kører (fx den forrige versions hjælper, hvis eget tjek fejlede efter, at
            # den nye version var godkendt, DRI-1) — sig det, så ingen installerer igen eller ruller tilbage på et forkert grundlag
            last = {**last, "installed": True,
                    "message": f"{last.get('message', '')} — men {last['to']} er installeret og kører nu (se loggen)"}
        keys, _ = signing.read_keys(self.keys_dir)
        allowed = signing.allow_unsigned(self.state)
        return {"enabled": self.enabled, "current": current, "staged": staged, "state": state, "last": last,
                "busy": state in ("applying", "queued"), "log": self._log_tail(source=source),
                "keys": [{"name": k.name, "fingerprint": k.fingerprint} for k in keys],
                "unsigned_allowed_until": allowed[0] if allowed else None,
                "unsigned_allowed_sha256": allowed[1] if allowed else None}

    # ------------------------------------------------------------- pakke
    @contextmanager
    def receiving(self) -> Iterator[Path]:
        """Egen midlertidig fil til en pakke, der modtages — kun én ad gangen; filen slettes altid bagefter."""
        self._require_enabled()
        self._require_idle()
        if not self._receiving.acquire(blocking=False):
            raise ServiceError(409, "En anden pakke modtages allerede — vent til den er færdig")
        path: Path | None = None
        try:
            fd, name = tempfile.mkstemp(dir=self.dir, prefix="incoming-", suffix=".part")
            os.close(fd)
            path = Path(name)
            yield path
        finally:
            if path is not None:
                path.unlink(missing_ok=True)
            self._receiving.release()

    def stage(self, uploaded_by: str, source: Path | None = None, signature: bytes | str | None = None) -> dict[str, Any]:
        """Kontrollér den modtagne pakke (`source`, ellers `incoming.tar`) og dens signatur (indholdet af `<pakke>.sig`); ved succes
        bliver den til den klargjorte (`staged.tar` + `staged.tar.sig`). Uden gyldig signatur afvises den (ServiceError), medmindre
        root har tilladt én usigneret opdatering (`scada-tool update allow-unsigned`)."""
        self._require_enabled()
        self._require_idle()
        src = source or self.incoming
        info = inspect_package(src)
        name = f"scada-{info['version']}-b{info['build']}.tar"
        sig = signing.check(signing.ota_message(info["version"], info["build"], info["sha256"]), signature, self.keys_dir,
                            self.state, f"{name}.sig", info["sha256"])
        info["relation"] = relation(self.current(), info)
        info["uploaded_by"] = uploaded_by
        info["uploaded_at"] = time.time()
        info["signed"] = sig["signed"]
        info["signature_key"] = sig["key"]
        info["signature_fingerprint"] = sig["fingerprint"]
        sig_file = self.dir / "staged.tar.sig"
        sig_file.unlink(missing_ok=True)          # en gammel signatur må aldrig følge en ny pakke
        if signature is not None and signature.strip():          # (også en signatur, der ikke passede, når allow-unsigned er sat)
            tmp = self.dir / "staged.tar.sig.tmp"
            tmp.write_text(signing.encode_signature(signing.parse_signature(signature)) + "\n", encoding="ascii")
            tmp.replace(sig_file)
        src.replace(self.dir / "staged.tar")
        self._write("staged.json", info)
        log.info("Opdateringspakke klargjort: %s build %s (%s) af %s — %s", info["version"], info["build"], info["relation"], uploaded_by,
                 f"signeret ({sig['key']}, {sig['fingerprint']})" if sig["signed"] else "IKKE signeret (allow-unsigned er sat af root)")
        return info

    def discard(self) -> None:
        self._require_idle()
        for name in ("staged.tar", "staged.tar.sig", "staged.json", "incoming.tar"):
            (self.dir / name).unlink(missing_ok=True)

    def apply(self, sha256: str, actor: str, reinstall: bool = False) -> dict[str, Any]:
        """Tag en backup og bed hjælperen installere den klargjorte pakke. Kontrolsummen skal være den admin har set."""
        self._require_enabled()
        self._require_idle()
        staged = self._read("staged.json")
        if not staged or not (self.dir / "staged.tar").is_file():
            raise ServiceError(409, "Der er ingen klargjort pakke — upload en først")
        if staged.get("sha256") != sha256:
            raise ServiceError(409, "Kontrolsummen svarer ikke til den klargjorte pakke — hent status igen og kontrollér pakken")
        rel = relation(self.current(), staged)
        if rel == "older":
            raise ServiceError(409, f"Pakken ({staged['version']} build {staged['build']}) er ældre end den installerede — "
                                    "nedgradering understøttes ikke, fordi databasen kan være opgraderet")
        if rel == "same" and not reinstall:
            raise ServiceError(409, "Pakken er samme version som den installerede — bekræft at den skal geninstalleres")
        if not (self.dir / "staged.tar.sig").is_file() and signing.allow_unsigned_until(self.state, str(staged["sha256"])) is None:
            # (klargjort usigneret, mens root havde tilladt det — tilladelsen er udløbet eller brugt; hjælperen ville afvise den)
            raise ServiceError(409, f"{signing.NOT_SIGNED}, og der er ikke (længere) tilladt en usigneret opdatering — "
                                    "upload pakken igen sammen med dens .sig-fil")
        backup = self.backups.save_to_server("pre-update", actor)
        who = _USER.sub("", actor)[:64] or "ukendt"
        self._write("status.json", {"state": "queued", "message": "Anmodning sendt til opdateringstjenesten", "from": self.current()["version"],
                                    "to": staged["version"], "by": who, "ts": int(time.time()), "backup": backup})
        tmp = self.dir / "apply.request.tmp"
        tmp.write_text(f"SHA256={staged['sha256']}\nBY={who}\nVERSION={staged['version']}\nBUILD={staged['build']}\n", encoding="utf-8")
        tmp.replace(self.dir / "apply.request")      # først nu ser hjælperen den
        log.warning("OTA-opdatering anmodet af %s: %s → %s build %s (backup %s, %s)", who, self.current()["version"], staged["version"],
                    staged["build"], backup, f"signeret med {staged.get('signature_key')}" if staged.get("signed") else "USIGNERET")
        return {"queued": True, "backup": backup, "version": staged["version"], "build": staged["build"]}

    # ------------------------------------------------------------- hjælp
    def _require_enabled(self) -> None:
        if not self.enabled:
            raise ServiceError(409, "Opdatering via web er ikke aktiveret på denne server — kør 'sh deploy/install.sh' som root én gang")

    def _require_idle(self) -> None:
        state = self.status()["state"]
        if state == "stalled":
            # en hængende opdatering (fx genstart midt i den) må ikke blokere — og en gammel anmodning må ikke blive liggende og
            # udløse en installation af en pakke, der siden er skiftet ud
            (self.dir / "apply.request").unlink(missing_ok=True)
        if state in ("queued", "applying"):
            raise ServiceError(409, "En opdatering er i gang — vent til den er færdig")
