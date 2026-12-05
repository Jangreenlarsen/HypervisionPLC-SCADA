"""Server-værktøjskassen `scada-tool` (v5.6.0): de mest brugte vedligeholdelsesfunktioner samlet i ét kommando på serveren.

Køres på maskinen som root via `scada-tool` (deploy/scada-tool.sh) — virker også, når web-siden ikke kører:

    scada-tool status                          version, tjeneste, health, opdatering, disk, hukommelse, seneste fejl
    scada-tool check                           diagnose: hvorfor starter serveren ikke? (også miljøfil, Python-miljø, databasens skema)
    scada-tool repair-venv [--wheels MAPPE]    genskab Python-miljøet efter en OS-opgradering (DRI-9)
    scada-tool logs [-n N] [-f] [--fejl] [--tjeneste scada|update|nginx|llm]
    scada-tool start | stop | restart
    scada-tool update status | reset | apply FIL.tar | rollback     (rollback: symlinket tilbage til den forrige version, DRI-1)
    scada-tool update allow-unsigned FIL.tar | --sha256 HEX | --off   tillad ÉN bestemt usigneret pakke i 1 time (SIK-4; kun root)
    scada-tool backup list | create | restore FIL.db | FIL.db.gz   (.db.gz = katastrofekopien scada-db-*.db.gz, DRI-2)
    scada-tool user list | reset NAVN
    scada-tool config
    scada-tool maint …                         diskoprydning (scada-maint)

Alt der ændrer noget, spørger først (eller kræver --yes) og logges i systemloggen (`logger -t scada-tool`). Adgangskoder læses kun fra
terminalen (eller stdin) — aldrig fra kommandolinjen — og vises eller logges aldrig.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Sequence

from . import envcheck
from . import safeio
from .safeio import SafeDir, UnsafePath, drop_privileges, read_nofollow, refuse_symlinks

APP = Path(os.environ.get("SCADA_APP_DIR") or "/opt/hypervisionplc-scada")      # (ikke det generiske "APP": det kan arves fra miljøet)
# Release-mapperne (DRI-1): APP er et symlink til REL/<version>-b<build>; REL/previous peger på den forrige version
REL = Path(os.environ.get("SCADA_RELEASES_DIR") or "/opt/hypervisionplc-scada-releases")
RELEASE_NAME = re.compile(r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,4})?-b[0-9]{1,6}(\.r[0-9]{1,2})?$")
# Opdateringshjælperens tilstand (deploy/apply-update.sh) i den root-ejede mappe: efter en vellykket opdatering
LAST_STATE, LAST_DB = "last-update.state", "last-update-db.sqlite"
UPDATE_STATE = "update.state"          # en opdatering i gang/afbrudt (genoprettes af deploy/recover.sh)
STATE_FIELDS = {"FROM_REL": RELEASE_NAME, "PREV_REL": RELEASE_NAME, "DB_COPY": re.compile(r"^[01]$"),
                "DB_SCHEMA": re.compile(r"^[0-9]{1,6}$"), "TS": re.compile(r"^[0-9]{1,12}$")}
NO_DATABASE = 10           # exit-kode for "der er ingen database" (db-snapshot/db-schema) — hjælperen fortsætter uden kopi
ENVFILE = Path(os.environ.get("ENVFILE", "/etc/hypervisionplc-scada.env"))
UNITS = {"scada": "hypervisionplc-scada", "update": "hypervisionplc-scada-update", "nginx": "nginx", "llm": "hypervisionplc-scada-llm"}
SECRET = re.compile(r"PASS|PWD|SECRET|TOKEN|KEY|PIN|CREDENTIAL|AUTH|COOKIE", re.I)
UPDATE_WAIT_S = 50 * 60    # som hjælperens værste forløb: TimeoutStartSec=45min (bygning, 240 s health, tilbagerulning) + margen
ASSUME_YES = False


def say(msg: str = "") -> None:
    print(msg, flush=True)


def audit(msg: str) -> None:
    """Systemloggen (aldrig en adgangskode)."""
    try:
        subprocess.run(["logger", "-t", "scada-tool", msg], timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def run(cmd: Sequence[str], timeout: float = 30) -> tuple[int, str]:
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, errors="replace")
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)


def confirm(question: str) -> bool:
    if ASSUME_YES:
        return True
    if not sys.stdin.isatty():
        say(f"{question} — afbrudt (kræver --yes, når der ikke er en terminal)")
        return False
    return input(f"{question} [j/N] ").strip().lower() in ("j", "ja", "y", "yes")


def settings() -> Any:
    from .config import Settings
    try:
        return Settings()
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Miljøfilen er ugyldig: {exc}") from None


def version_of(root: Path = APP) -> str:
    try:
        d = json.loads((root / "version.json").read_text(encoding="utf-8"))
        return f"{d['version']} build {d['build']}"
    except (OSError, ValueError, KeyError):
        return "ukendt"


def is_active(unit: str) -> bool | None:
    code, out = run(["systemctl", "is-active", unit], 10)
    if code == 127:
        return None          # ingen systemd (fx under test)
    return out.strip() == "active"


def is_running(unit: str) -> bool | None:
    """Som is_active, men også mens en oneshot-tjeneste kører ('activating') — fx opdateringstjenesten."""
    code, out = run(["systemctl", "is-active", unit], 10)
    if code == 127:
        return None
    return out.strip() in ("active", "activating", "reloading", "deactivating")


def _owner_of(ref: Path) -> tuple[int, int]:
    st = ref.stat()
    return st.st_uid, st.st_gid


def _scratch_dir() -> str | None:
    """Midlertidig arbejdsplads til root (mkdtemp: 0700, unik): disken, ikke en lille tmpfs, når den findes."""
    return "/var/tmp" if os.path.isdir("/var/tmp") else None


# SIKKERHED (SIK-2): scada-tool kører som root, men data-mappen og dens undermapper ejes af tjenesten, som kan lægge symlinks,
# hardlinks og FIFO'er dér og bytte en mappe ud med et symlink. Alt, root skriver, chown'er, tømmer eller sletter i den, går derfor
# gennem app/safeio.py (O_NOFOLLOW|O_EXCL, dir_fd, fchown på åben fil) — aldrig gennem Path.write_text/chmod/os.chown på en sti.
def write_json(path: Path, data: dict[str, Any], mode: int = 0o644, like: Path | None = None) -> None:
    """Skriv atomisk (tmp + replace) — web-siden læser filen, mens vi skriver. Følger aldrig et symlink."""
    owner = _owner_of(like) if like is not None else None
    with SafeDir(path.parent) as d:
        d.write_atomic(path.name, json.dumps(data, ensure_ascii=False).encode("utf-8"), mode, owner)


def num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def fix_owner(s: Any) -> None:
    """Root har måske åbnet databasen: giv scada.db, -wal og -shm tilbage til ejeren af data-mappen (ellers kan tjenesten ikke skrive).
    Et symlink (eller hardlink) med et af navnene følges ikke — det springes over med en advarsel."""
    for ext in ("", "-wal", "-shm"):
        p = Path(str(s.db_path) + ext)
        try:
            _chown_like(p, s.data_dir, trusted_parent=True, strict=True)
        except UnsafePath as exc:
            say(f"ADVARSEL: ejerskabet af {p.name} er ikke ændret: {exc}")


def health(port: int, timeout: float = 3) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            data = json.load(r)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def wait_health(port: int, seconds: float, want: tuple[str, str] | None = None) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        h = health(port)
        if h and h.get("status") == "ok" and (want is None or (str(h.get("version")), str(h.get("build"))) == want):
            return True
        time.sleep(2)
    return False


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(read_nofollow(path).decode("utf-8"))      # root læser ikke gennem et symlink i tjenestens mapper
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def human(n: float) -> str:
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


# ------------------------------------------------------------------------------------------------- status

def memory_line() -> str:
    try:
        info = {k: int(v.split()[0]) * 1024 for k, v in (ln.split(":", 1) for ln in Path("/proc/meminfo").read_text().splitlines())}
        return f"{human(info['MemAvailable'])} ledig af {human(info['MemTotal'])}"
    except (OSError, KeyError, ValueError):
        return "ukendt"


def cmd_status(_: argparse.Namespace) -> int:
    s = settings()
    say(f"Version installeret:   {version_of()}")
    active = is_active(UNITS["scada"])
    code, since = run(["systemctl", "show", UNITS["scada"], "-p", "ActiveEnterTimestamp", "--value"], 10)
    say(f"Tjeneste:              {'kører' if active else 'KØRER IKKE' if active is False else 'ukendt'}{f' (siden {since})' if active and code == 0 and since else ''}")
    h = health(s.port)
    say(f"/api/health (:{s.port}):   " + (f"ok — {h.get('version')} build {h.get('build')}" if h and h.get("status") == "ok"
                                          else "SVARER IKKE" + ("" if active else " (tjenesten kører ikke — prøv: scada-tool check)")))
    st = _update_status(s)
    if st:
        say(f"Seneste opdatering:    {st.get('state')} — {st.get('message')} ({st.get('from')} → {st.get('to')})")
    say_releases()
    for label, path in (("Disk (data)", s.data_dir), ("Disk (/)", Path("/"))):
        try:
            u = shutil.disk_usage(path)
            say(f"{label + ':':<22} {human(u.free)} ledig af {human(u.total)} ({100 * u.used // max(u.total, 1)} % brugt)")
        except OSError:
            pass
    say(f"Hukommelse:            {memory_line()}")
    for key in ("update", "nginx", "llm"):
        a = is_running(UNITS[key])
        if a is not None:
            say(f"{UNITS[key] + ':':<46} {'kører' if a else 'ikke aktiv'}")
    code, errs = run(["journalctl", "-u", UNITS["scada"], "-p", "err", "--since", "-2 hours", "--no-pager", "-n", "5", "-o", "cat"], 15)
    if code == 0 and errs and "-- No entries --" not in errs:
        say("\nSeneste fejl i loggen (2 timer):")
        say("\n".join("  " + ln[:200] for ln in errs.splitlines()))
    return 0


# ------------------------------------------------------------------------------------------------- check

def cmd_check(_: argparse.Namespace) -> int:
    """Diagnose af en server, der ikke starter: hvert tjek siger OK eller hvad der er galt."""
    try:
        s = settings()
    except SystemExit as exc:
        say(f"FEJL   {exc}")
        return 1
    bad = 0

    def line(ok: bool, what: str, detail: str = "") -> None:
        nonlocal bad
        bad += 0 if ok else 1
        say(f"{'OK    ' if ok else 'FEJL  '} {what}" + (f" — {detail}" if detail else ""))

    line(version_of() != "ukendt", "version.json kan læses", version_of())
    line(ENVFILE.is_file(), f"miljøfilen {ENVFILE} findes")
    if ENVFILE.is_file():        # DRI-9: tastefejl i miljøfilen ignoreres tavst af systemd; ugyldige værdier giver nedbrud ved start
        env_errors, env_warnings = envcheck.check_envfile(ENVFILE)
        line(not env_errors, "miljøfilens værdier er gyldige", "; ".join(env_errors))
        for w in env_warnings:
            say(f"BEMÆRK {w}")
    # Python-miljøet (DRI-9): efter en OS-opgradering kan venv'ens python pege på en fortolker, der ikke findes mere
    venv_ok, venv_detail = venv_state()
    if venv_ok is not None:
        line(venv_ok, "Python-miljøet (venv) virker", venv_detail if not venv_ok else f"Python {venv_detail}")
    # appen skal kunne importeres med serverens egen Python (fanger en manglende import, syntaksfejl, manglende pakke)
    if venv_ok is False:
        say("       (importtjekket springes over: Python-miljøet er dødt)")
    else:
        code, out = run([str(APP / "venv" / "bin" / "python") if venv_ok else sys.executable, "-c", "import app.main"], 90)
        if code == 0:
            line(True, "appen kan importeres (python -c 'import app.main')")
        else:
            line(False, "appen kan IKKE importeres", "sidste linjer:\n    " + "\n    ".join(out.splitlines()[-6:]))
    # nedgraderingsværn: databasen må ikke være fra en nyere version end koden
    try:
        newer = db_too_new(s)
    except (sqlite3.Error, OSError, UnsafePath) as exc:
        newer = None
        say(f"BEMÆRK schema_version kunne ikke læses: {exc}")
    if newer:
        line(False, "databasens schema_version passer til koden", newer)
    # databaserne
    for path in (s.db_path, s.data_dir / "trends.db"):
        if not path.exists():
            line(path != s.db_path, f"{path.name} findes", "(oprettes ved første start)" if path != s.db_path else "mangler")
            continue
        try:
            with drop_privileges(s.data_dir):         # SQLite som tjenestens bruger (følger symlinks på -wal/-shm; SIK-2)
                con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
                res = con.execute("PRAGMA quick_check").fetchone()
                con.close()
            line(bool(res) and res[0] == "ok", f"{path.name}: PRAGMA quick_check", str(res[0] if res else "intet svar"))
        except sqlite3.Error as exc:
            line(False, f"{path.name} kan ikke åbnes", str(exc))
    fix_owner(s)         # (en skrivebeskyttet åbning kan have oprettet -shm som root)
    # rettigheder: tjenestens bruger skal kunne skrive i data-mappen
    code, user = run(["systemctl", "show", UNITS["scada"], "-p", "User", "--value"], 10)
    if code == 0 and user.strip():
        try:
            import pwd
            owner = pwd.getpwuid(s.data_dir.stat().st_uid).pw_name
            line(owner == user.strip(), f"data-mappen {s.data_dir} ejes af tjenestens bruger", f"ejer {owner}, tjenesten kører som {user.strip()}")
        except (ImportError, KeyError, OSError) as exc:
            line(False, "data-mappen kan ikke undersøges", str(exc))
    # tjenesten og porten
    active = is_active(UNITS["scada"])
    if active is not None:
        line(bool(active), "tjenesten kører", "" if active else "start den med: scada-tool start")
    h = health(s.port)
    line(bool(h and h.get("status") == "ok"), f"/api/health svarer på port {s.port}", f"{h.get('version')} build {h.get('build')}" if h else "")
    if active is False or (active is not None and not h):
        code, journal = run(["journalctl", "-u", UNITS["scada"], "-n", "40", "--no-pager", "-o", "cat"], 15)
        hit = [ln for ln in journal.splitlines() if re.search(r"Traceback|Error|error|Exception|FEJL", ln)]
        if hit:
            say("\nFra loggen (seneste fejl):")
            say("\n".join("  " + ln[:220] for ln in hit[-8:]))
    # en hængende opdatering?
    st = _update_status(s)
    if st and st.get("state") in ("applying", "queued"):
        ua = is_running(UNITS["update"])
        age = time.time() - num(st.get("ts"))
        line(not (ua is False and age > 120), "opdateringsstatus", f"står som '{st.get('state')}' i {age / 60:.0f} min, men opdateringstjenesten kører ikke — ryd med: scada-tool update reset")
    say("\n" + ("Alt ser fint ud." if not bad else f"{bad} problem{'er' if bad != 1 else ''} fundet."))
    return 1 if bad else 0


VENV_PYTHON_VERSION = "3.13"        # som install.sh: kun Python 3.13 (de låste hjul er bygget til den)


def venv_state(app: Path | None = None) -> tuple[bool | None, str]:
    """Kan programmappens venv køre sin Python? (True, "3.13") | (False, årsag) | (None, "") hvis der slet ikke er et venv (udvikling).

    Efter en OS-opgradering kan `venv/bin/python` pege på en fortolker, der er væk (brudt symlink), eller på en anden Python-version end
    de installerede biblioteker er bygget til. Så starter tjenesten ikke, og scada-tool.sh falder tilbage til systemets python3."""
    venv = (app or APP) / "venv"
    if not os.path.lexists(venv):
        return None, ""
    py = venv / "bin" / "python"
    if not os.path.lexists(py):
        return False, f"{py} findes ikke"
    code, out = run([str(py), "-E", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], 15)
    if code != 0:
        return False, f"{py} kan ikke køres ({out.splitlines()[-1][:160] if out else 'ingen besked'}) — typisk efter en OS-opgradering. Genskab: scada-tool repair-venv"
    if out.strip() != VENV_PYTHON_VERSION:
        return False, f"venv'et bruger Python {out.strip()}, men SCADA kræver {VENV_PYTHON_VERSION}"
    return True, out.strip()


def db_too_new(s: Any) -> str | None:
    """Teksten til `check`, hvis databasen er fra en nyere version end koden (nedgraderingsværn, DRI-9); ellers None. Læses som
    tjenestens bruger og uden at følge symlinks (`db_schema`, SIK-2) — aldrig som root direkte i tjenestens mappe."""
    from .storage.db import SCHEMA_VERSION, schema_too_new_text
    found = db_schema(s)
    return schema_too_new_text(s.db_path, found) if found is not None and found > SCHEMA_VERSION else None


def cmd_repair_venv(a: argparse.Namespace) -> int:
    """Genskab programmappens Python-miljø (venv) med systemets Python 3.13 og de låste biblioteker (SIK-8: --require-hashes) — efter en
    OS-opgradering, hvor venv'ens python er død. Offline: --wheels MAPPE (wheels/ fra en udpakket OTA-pakke); ellers hentes de låste
    versioner fra PyPI (stadig kontrolleret mod SHA256). Koden og databasen røres ikke. Det gamle miljø flyttes til venv.old, det nye bygges
    direkte på sin plads (et venv kan ikke flyttes), og fejler noget, sættes det gamle tilbage. Virker det nuværende
    miljø, kræves --force. Alternativ: installér en ny OTA-pakke (`scada-tool update apply`), som bygger et nyt venv."""
    if not _is_root():
        say("repair-venv skal køres som root.")
        return 1
    s = settings()
    target = APP.resolve()
    lock = target / "backend" / "requirements.lock"
    if not lock.is_file():
        say(f"{lock} findes ikke — {target} er ikke en SCADA-programmappe.")
        return 1
    if APP.is_symlink() and (target.parent != REL.resolve() or not RELEASE_NAME.match(target.name)):
        say(f"{APP} peger ikke på en release-mappe i {REL} — afbrudt, intet er ændret.")
        return 1
    if target.stat().st_uid != os.geteuid():
        say(f"{target} ejes ikke af root — afbrudt (tjenestens bruger må ikke kunne ændre programmappen).")
        return 1
    if is_running(UNITS["update"]):
        say("Opdateringstjenesten kører lige nu — vent til den er færdig (den bygger selv et nyt Python-miljø).")
        return 1
    venv, old = target / "venv", target / "venv.old"
    if any(p.is_symlink() for p in (venv, old)):
        say(f"{venv} eller {old} er et symlink — afbrudt, intet er ændret.")
        return 1
    state, detail = venv_state(target)
    if state is True and not a.force:
        say(f"Python-miljøet virker ({detail}) — der er intet at genskabe. Brug --force for at bygge det forfra alligevel.")
        return 1
    py3 = shutil.which("python3")
    if py3 is None:
        say("python3 findes ikke — installér Python 3.13 (sudo apt install python3 python3-venv) og prøv igen.")
        return 1
    code, ver = run([py3, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], 15)
    if code != 0 or ver.strip() != VENV_PYTHON_VERSION:
        say(f"Systemets python3 er {ver.strip() or 'ukendt'}, men SCADA kræver Python {VENV_PYTHON_VERSION}. Installér en nyere SCADA-pakke "
            "(den kan have nyere biblioteker), eller Python 3.13 — intet er ændret.")
        return 1
    wheels = Path(a.wheels) if a.wheels else None
    if wheels is not None and not wheels.is_dir():
        say(f"{wheels} er ikke en mappe (forventer wheels/ fra en udpakket OTA-pakke).")
        return 1
    if not confirm(f"Genskab Python-miljøet i {venv} med {py3} (tjenesten stoppes; det nuværende miljø gemmes som venv.old og sættes tilbage ved en fejl)?"):
        return 1
    audit(f"repair-venv {target.name}")
    was_working = state is True
    shutil.rmtree(old, ignore_errors=True)
    run(["systemctl", "stop", UNITS["scada"]], 120)

    def restore(why: str) -> int:
        """Det nye miljø kasseres, og det gamle (hvis der var et) sættes tilbage på sin plads; virkede det, startes tjenesten igen."""
        shutil.rmtree(venv, ignore_errors=True)
        if os.path.lexists(old):
            safeio.replace(old, venv)
        say(why)
        if was_working:
            run(["systemctl", "start", UNITS["scada"]], 120)
            say("Det gamle Python-miljø er sat tilbage, og tjenesten er startet igen." if wait_health(s.port, 90)
                else "Det gamle Python-miljø er sat tilbage, men serveren svarer ikke — se: scada-tool check")
        else:
            say("Det gamle Python-miljø var dødt og er sat tilbage uændret; tjenesten er stadig stoppet. Prøv igen, eller installér en ny OTA-pakke.")
        return 1

    # Et venv kan ikke flyttes (shebangs og pyvenv.cfg har den absolutte sti, jf. install.sh): det nye bygges direkte på sin endelige
    # plads, og det gamle ligger imens som venv.old
    try:
        if os.path.lexists(venv):
            safeio.replace(venv, old)
    except OSError as exc:
        say(f"Det nuværende venv kunne ikke flyttes ({exc}) — afbrudt, intet er ændret.")
        if was_working:
            run(["systemctl", "start", UNITS["scada"]], 120)
        return 1
    say("Bygger nyt venv …")
    code, out = run([py3, "-m", "venv", str(venv)], 300)
    if code != 0:
        return restore(f"python3 -m venv fejlede: {out[-400:]}\nInstallér pakken python3-venv (sudo apt install python3-venv) og prøv igen.")
    vpy = str(venv / "bin" / "python")
    pip = [vpy, "-m", "pip", "install", "-q", "--disable-pip-version-check"]
    if wheels is not None:
        pip += ["--no-index", "--find-links", str(wheels)]
    say("Installerer de låste biblioteker …" + (" (offline fra " + str(wheels) + ")" if wheels else " (fra PyPI, kontrolleret mod SHA256)"))
    steps = (("installationen af bibliotekerne", pip + ["--require-hashes", "-r", str(lock)], 1800, None),
             ("pip check", [vpy, "-m", "pip", "check"], 600, None),
             ("compileall", [vpy, "-m", "compileall", "-q", str(target / "backend")], 600, None),
             ("importtjekket (import app.main)", [vpy, "-E", "-c", "import app.main"], 120, target / "backend"))
    for step, cmd, timeout, cwd in steps:
        code, out = _run_in(cmd, cwd, timeout) if cwd is not None else run(cmd, timeout)
        if code != 0:
            hint = ("\nIngen forbindelse til PyPI? Udpak en OTA-pakke (tar -xf scada-*.tar) og kør: scada-tool repair-venv --wheels scada/wheels"
                    if wheels is None and cmd is steps[0][1] else "")
            return restore(f"{step} fejlede: {out[-600:]}{hint}")
    code, out = run(["systemctl", "start", UNITS["scada"]], 120)
    if code != 0 or not wait_health(s.port, 90):
        detail = out[-200:] if code != 0 else "ingen svar på /api/health"
        if was_working:                          # det gamle miljø virkede: tilbage til det, så anlægget ikke står uden tjeneste
            run(["systemctl", "stop", UNITS["scada"]], 120)
            return restore(f"Det nye Python-miljø blev bygget, men serveren kom ikke op med det ({detail}).")
        say(f"Python-miljøet er genskabt, men serveren svarer ikke — se: scada-tool check ({detail})")
        return 1
    shutil.rmtree(old, ignore_errors=True)
    say(f"Python-miljøet er genskabt, og serveren svarer: {version_of()}")
    return 0


def _run_in(cmd: Sequence[str], cwd: Path, timeout: float) -> tuple[int, str]:
    """Som `run`, men i en bestemt mappe (importtjekket skal køre i backend/)."""
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, errors="replace", cwd=str(cwd))
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)


# ------------------------------------------------------------------------------------------------- logs, start/stop

def cmd_logs(a: argparse.Namespace) -> int:
    cmd = ["journalctl", "-u", UNITS[a.tjeneste], "--no-pager", "-o", "short-iso", "-n", str(a.n)]
    if a.fejl:
        cmd += ["-p", "err"]
    if a.f:
        cmd.append("-f")
    return subprocess.call(cmd)


def cmd_service(a: argparse.Namespace) -> int:
    s = settings()
    if a.action != "start" and not confirm(f"{a.action} {UNITS['scada']}?"):
        return 1
    code, out = run(["systemctl", a.action, UNITS["scada"]], 120)
    audit(f"{a.action} {UNITS['scada']} (exit {code})")
    if code != 0:
        say(f"systemctl {a.action} fejlede: {out}")
        return 1
    if a.action == "stop":
        say("Tjenesten er stoppet.")
        return 0
    say("Venter på /api/health …")
    if wait_health(s.port, 60):
        say(f"Serveren svarer: {version_of()}")
        return 0
    say("Serveren svarer ikke efter 60 s. De seneste linjer i loggen:")
    subprocess.call(["journalctl", "-u", UNITS["scada"], "-n", "25", "--no-pager", "-o", "cat"])
    say("\nKør 'scada-tool check' for en diagnose.")
    return 1


# ------------------------------------------------------------------------------------------------- opdatering

def _updates(s: Any) -> Path:
    return s.data_dir / "updates"


def _update_status(s: Any) -> dict[str, Any] | None:
    """Nyeste opdateringsstatus: hjælperens root-ejede mappe, ellers den gamle placering i <data>/updates (ældre hjælper)."""
    from .services.updates import latest_status
    return latest_status(s.update_state_dir, _updates(s))[0]


def _update_log(s: Any, lines: int = 20) -> list[str]:
    """Seneste linjer af opdateringsloggen (samme prioritering som status; symlinks følges ikke)."""
    for base in (s.update_state_dir, _updates(s)):
        try:
            return read_nofollow(base / "update.log").decode("utf-8", errors="replace").splitlines()[-lines:]
        except OSError:
            continue
    return []


def cmd_update_status(_: argparse.Namespace) -> int:
    s = settings()
    d = _updates(s)
    st = _update_status(s)
    say(json.dumps(st, ensure_ascii=False, indent=2) if st else "Ingen opdateringsstatus (aldrig opdateret via web/CLI).")
    staged = read_json(d / "staged.json")
    if staged:
        say(f"Klargjort pakke: {staged.get('version')} build {staged.get('build')} ({staged.get('relation')})")
    say(f"Anmodning venter: {'ja' if (d / 'apply.request').exists() else 'nej'}")
    ua = is_running(UNITS["update"])
    say(f"Opdateringstjenesten: {'kører' if ua else 'kører ikke' if ua is False else 'ukendt'}")
    say_keys(s)
    say_releases()
    log = _update_log(s)
    if log:
        say("\nupdate.log (seneste 20 linjer):\n" + "\n".join("  " + ln for ln in log))
    return 0


def say_keys(s: Any) -> None:
    """Udgiverens nøgler (SIK-4) og en evt. tilladelse til en usigneret opdatering."""
    from .services import signing
    keys, skipped = signing.read_keys(s.keys_dir)
    say(f"Udgiverens nøgler ({s.keys_dir}):")
    for k in keys:
        say(f"  {k.name:<24} {k.fingerprint}")
    for line in skipped:
        say(f"  springes over: {line}")
    if not keys:
        say("  INGEN — opdateringer afvises (se manualen: Signerede pakker og udgiverens nøgle)")
    allowed = signing.allow_unsigned(s.update_state_dir)
    if allowed is not None:
        say(f"Usigneret opdatering tilladt til {time.strftime('%H:%M:%S', time.localtime(allowed[0]))} — kun pakken med SHA256 "
            f"{allowed[1]} (én opdatering)")


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def cmd_update_allow_unsigned(a: argparse.Namespace) -> int:
    """Nødudgang (SIK-4): tillad ÉN bestemt usigneret (eller forkert signeret) pakke inden for 1 time — fx en lokal testbygning uden
    nøgle eller en pakke signeret med en ny nøgle, anlægget ikke kender endnu. Tilladelsen er bundet til pakkens SHA256 (FIL.tar eller
    --sha256). Markøren er root:root 0600 i hjælperens root-ejede mappe ("<udløb> <sha256>"); en læsbar kopi (allow-unsigned.info) viser
    den for tjenesten. Hjælperen sletter begge ved den næste anmodning, der når signaturtrinnet, og logger brugen."""
    import hashlib

    from .services import signing
    s = settings()
    if not _is_root():
        say("Kun root kan tillade en usigneret opdatering (sudo scada-tool update allow-unsigned FIL.tar).")
        return 1
    d = s.update_state_dir
    if d.is_symlink() or not d.is_dir() or d.stat().st_uid != (os.geteuid() if hasattr(os, "geteuid") else 0):
        say(f"{d} findes ikke eller ejes ikke af root — kør 'sh deploy/install.sh' som root.")
        return 1
    if a.off:
        with SafeDir(d, trusted=True) as sd:
            sd.unlink(signing.ALLOW_UNSIGNED)
            sd.unlink(signing.ALLOW_UNSIGNED_INFO)
        audit("update allow-unsigned slået fra")
        say("Tilladelsen til en usigneret opdatering er fjernet.")
        return 0
    if bool(a.file) == bool(a.sha256):
        say("Angiv præcis én pakke: scada-tool update allow-unsigned FIL.tar  (eller --sha256 HEX)")
        return 2
    if a.sha256:
        sha = a.sha256.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            say("--sha256 skal være 64 hex-tegn (pakkens SHA256)")
            return 2
        what = f"pakken med SHA256 {sha}"
    else:
        pkg = Path(a.file)
        try:
            h = hashlib.sha256()
            with pkg.open("rb") as f:
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(block)
        except OSError as exc:
            say(f"Pakken kan ikke læses: {exc}")
            return 1
        sha = h.hexdigest()
        what = f"{pkg.name} (SHA256 {sha})"
    say("ADVARSEL: en usigneret pakke kan indeholde hvad som helst og køres som root. Brug kun en pakke, du selv har bygget.")
    if not confirm(f"Tillad en usigneret opdatering med {what} den næste time?"):
        return 1
    until = int(time.time()) + signing.ALLOW_UNSIGNED_S
    text = signing.marker_text(until, sha).encode("ascii")
    with SafeDir(d, trusted=True) as sd:        # (root-ejet mappe; skrives aldrig gennem et symlink)
        sd.write_atomic(signing.ALLOW_UNSIGNED, text, 0o600, (0, 0) if _is_root() else None)
        sd.write_atomic(signing.ALLOW_UNSIGNED_INFO, text, 0o640)      # (gruppen scada arves af mappen: tjenesten kan læse den)
    audit(f"update allow-unsigned: én usigneret opdatering tilladt til {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(until))} "
          f"for SHA256 {sha}")
    say(f"En usigneret opdatering med {what} er tilladt til {time.strftime('%H:%M:%S', time.localtime(until))}. "
        "Tilladelsen bruges (og slettes) af den næste opdatering og logges i update.log.")
    return 0


def cmd_update_reset(a: argparse.Namespace) -> int:
    """Ryd en hængende opdatering (status 'applying'/'queued', en anmodning eller halvfærdige filer) — rører kun updates/-mappen."""
    s = settings()
    d = _updates(s)
    if is_running(UNITS["update"]) and not a.force:
        say("Opdateringstjenesten kører lige nu — vent til den er færdig (eller brug --force, hvis du er sikker på, at den hænger).")
        return 1
    st = _update_status(s) or {}
    say(f"Status nu: {st.get('state', 'ingen')} — {st.get('message', '')}")
    if not confirm("Ryd den hængende opdatering?"):
        return 1
    try:
        with SafeDir(d) as sd:           # navnene fjernes relativt til den åbnede mappe; et symlink følges aldrig
            for name in ("apply.request", "apply.request.tmp", "incoming.tar", "staged.tar.tmp"):
                sd.unlink(name)
            for name in sd.listdir():
                if name.startswith("incoming-") and name.endswith(".part"):
                    sd.unlink(name)
    except UnsafePath as exc:
        say(f"Opdateringsmappen er ikke sikker at rydde som root: {exc}")
        return 1
    keep = ("from", "to", "by")
    write_json(d / "status.json", {"state": "failed", "message": "Ryddet manuelt med scada-tool update reset", "ts": time.time(),
                                   **{k: st[k] for k in keep if k in st}}, like=d)
    audit("update reset: hængende opdatering ryddet")
    say("Ryddet. Du kan nu uploade/anvende en pakke igen.")
    return 0


def _backup_db(s: Any, kind: str) -> Path:
    """SQLite-backup af scada.db til <data>/backups. Hele trinnet kører som tjenestens bruger (drop_privileges; som root kun ved test og
    på maskiner, hvor datamappen ejes af root): backuppen laves i en privat arbejdsmappe og kopieres derefter ind i backups-mappen
    med en sikker skrivning (O_EXCL|O_NOFOLLOW), så et forudlagt symlink med backupfilens navn ikke følges. Symlink-tjekket
    af databasefilerne er kun forsvar i dybden."""
    with drop_privileges(s.data_dir):       # SQLite som tjenestens bruger (se safeio.drop_privileges)
        owner = _owner_of(s.data_dir)
        refuse_symlinks(*(Path(str(s.db_path) + ext) for ext in ("", "-wal", "-shm", "-journal")))    # root åbner databasen: forsvar i dybden
        name = f"scada-{kind}-{time.strftime('%Y%m%d-%H%M%S')}.db"
        work = tempfile.mkdtemp(prefix="scada-tool-", dir=_scratch_dir())
        try:
            tmp = Path(work) / name
            src = sqlite3.connect(f"file:{s.db_path}?mode=ro", uri=True, timeout=30)
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            with SafeDir(s.data_dir, trusted=True) as root, root.subdir("backups", create=True, owner=owner) as backups, tmp.open("rb") as f:
                backups.write_new(name, f, 0o600, owner)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    fix_owner(s)
    return s.data_dir / "backups" / name


def _chown_like(path: Path, ref: Path, *, trusted_parent: bool = False, strict: bool = False) -> None:
    """Giv `path` samme ejer som `ref` — uden at følge et symlink (fchown på en åben, kontrolleret fil). `strict`: kast UnsafePath
    i stedet for at ignorere et symlink/hardlink, så kalderen kan advare."""
    try:
        owner = _owner_of(ref)
        with SafeDir(path.parent, trusted=trusted_parent) as d:
            d.chown_existing(path.name, owner)
    except UnsafePath:
        if strict:
            raise
    except (OSError, AttributeError):
        pass


def cmd_update_apply(a: argparse.Namespace) -> int:
    """Installér en OTA-pakke fra en fil på serveren (samme kontrol og tilbagerulning som System › Opdatering)."""
    from .services import signing
    from .services.errors import ServiceError
    from .services.updates import inspect_package, relation
    s = settings()
    d = _updates(s)
    pkg = Path(a.file)
    if not (d / "enabled").is_file():
        say("Opdatering er ikke aktiveret på denne server (eller data-mappen er en anden end opdateringstjenestens) — kør 'sh deploy/install.sh' som root.")
        return 1
    if is_running(UNITS["update"]):
        say("Opdateringstjenesten kører lige nu — vent til den er færdig.")      # (gælder også med --force: to kørsler ødelægger hinanden)
        return 1
    st = _update_status(s) or {}
    if st.get("state") in ("applying", "queued") and not a.force:
        say("En opdatering står som i gang — tjek 'scada-tool update status', og ryd evt. med 'scada-tool update reset'.")
        return 1
    # først en kopi i en root-ejet arbejdsmappe, og alt kontrolleres på KOPIEN — så kontrolsummen i anmodningen er af præcis den
    # fil, der installeres. Ind i tjenestens mappe skrives der kun med en sikker skrivning (aldrig gennem et symlink).
    owner = _owner_of(d)
    work = tempfile.mkdtemp(prefix="scada-tool-", dir=_scratch_dir())
    tmp = Path(work) / "staged.tar"
    try:
        try:
            shutil.copyfile(pkg, tmp)
            tmp.chmod(0o600)
            info = inspect_package(tmp)
        except (ServiceError, OSError) as exc:
            say(f"Pakken kan ikke bruges: {getattr(exc, 'message', exc)}")
            return 1
        cur = json.loads((APP / "version.json").read_text(encoding="utf-8"))
        rel = relation(cur, info)
        say(f"Pakke:      {info['version']} build {info['build']} ({human(info['size'])}, {info['files']} filer)")
        say(f"SHA256:     {info['sha256']}")
        say(f"Installeret: {cur.get('version')} build {cur.get('build')} → pakken er "
            f"{dict(newer='nyere', same='den samme', older='ÆLDRE', unknown='ukendt').get(rel, rel)}")
        if rel == "older":
            say("Nedgradering understøttes ikke (databasen kan være opgraderet).")
            return 1
        if rel == "same" and not a.reinstall:
            say("Samme version — brug --reinstall for at geninstallere.")
            return 1
        # Signaturen (SIK-4): FIL.tar.sig ved siden af pakken (eller --sig). Forhåndskontrol her; hjælperen kontrollerer igen som root.
        sig_path = Path(a.sig) if a.sig else pkg.with_name(pkg.name + ".sig")
        sig_raw: bytes | None = None
        if sig_path.is_file():
            sig_raw = read_nofollow(sig_path, limit=2048)
        try:
            sig = signing.check(signing.ota_message(info["version"], info["build"], info["sha256"]), sig_raw, s.keys_dir,
                                s.update_state_dir, sig_path.name, info["sha256"])
        except ServiceError as exc:
            say(f"Pakken kan ikke bruges: {exc.message}")
            if sig_raw is None:
                say(f"(signaturen ledes efter i {sig_path}; en lokal testbygning kan tillades én gang med 'scada-tool update allow-unsigned')")
            return 1
        say(f"Signatur:   {'godkendt med ' + str(sig['key']) + ' (' + str(sig['fingerprint']) + ')' if sig['signed'] else 'IKKE signeret — tilladt én gang (allow-unsigned)'}")
        if not confirm("Installér pakken nu? Serveren genstartes, og rulles tilbage, hvis den nye version ikke svarer"):
            return 1
        if not a.no_backup:
            say(f"Backup af databasen: {_backup_db(s, 'pre-update-cli').name}")
        try:
            with SafeDir(d) as sd, tmp.open("rb") as f:
                sd.unlink("staged.tar.sig")               # en gammel signatur må aldrig følge en ny pakke
                if sig_raw is not None:
                    sd.write_atomic("staged.tar.sig", (signing.encode_signature(signing.parse_signature(sig_raw)) + "\n").encode("ascii"),
                                    0o644, owner)
                sd.write_atomic("staged.tar", f, 0o600, owner)
        except OSError as exc:
            say(f"Pakken kunne ikke lægges klar i {d}: {exc}")
            return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    try:
        write_json(d / "staged.json", {**info, "relation": rel, "uploaded_by": "scada-tool", "uploaded_at": time.time(),
                                       "signed": sig["signed"], "signature_key": sig["key"],
                                       "signature_fingerprint": sig["fingerprint"]}, like=d)
        write_json(d / "status.json", {"state": "queued", "message": "Anmodning sendt til opdateringstjenesten", "from": cur.get("version"),
                                       "to": info["version"], "by": "scada-tool", "ts": int(time.time())}, like=d)
        with SafeDir(d) as sd:
            sd.write_atomic("apply.request", (f"SHA256={info['sha256']}\nBY=scada-tool\nVERSION={info['version']}\nBUILD={info['build']}\n").encode("utf-8"),
                            0o644, owner)      # først nu ser opdateringstjenesten anmodningen
    except OSError as exc:
        say(f"Anmodningen kunne ikke skrives i {d}: {exc}")
        return 1
    audit(f"update apply {info['version']} build {info['build']} fra {pkg.name}")
    say("Anmodning sendt. Venter på resultatet …")
    end, last = time.time() + UPDATE_WAIT_S, ""
    while time.time() < end:
        time.sleep(3)
        st = _update_status(s) or {}
        msg = f"{st.get('state')}: {st.get('message')}"
        if msg != last:
            say("  " + msg)
            last = msg
        if st.get("state") in ("done", "failed", "rolled_back"):
            if st["state"] != "done":
                log = _update_log(s)
                if log:
                    say("\nupdate.log:\n" + "\n".join("  " + ln for ln in log))
            return 0 if st["state"] == "done" else 1
    say("Tiden gik, før opdateringen blev færdig — tjek 'scada-tool update status'.")
    return 1

# ------------------------------------------------------------------------------------------------- release-mapper (DRI-1)

def link_name(link: Path) -> str | None:
    """Release-navnet, et symlink peger på — kun et gyldigt navn på en rigtig mappe i REL (aldrig et symlink videre), ellers None."""
    try:
        target = os.readlink(link)
    except OSError:
        return None
    name = Path(target.replace("\\", "/")).name
    if not RELEASE_NAME.fullmatch(name) or (REL / name).is_symlink() or not (REL / name).is_dir():
        return None
    return name


def releases() -> list[dict[str, Any]]:
    """Versionerne i REL: navn, version, godkendt (.ok, med tidspunkt), aktuel/forrige."""
    cur, prev = link_name(APP), link_name(REL / "previous")
    out: list[dict[str, Any]] = []
    try:
        entries = sorted(REL.iterdir(), key=lambda p: p.name)
    except OSError:
        return out
    for p in entries:
        if not RELEASE_NAME.fullmatch(p.name) or p.is_symlink() or not p.is_dir():
            continue
        ok = p / ".ok"
        try:
            ok_ts: float | None = ok.stat().st_mtime
        except OSError:
            ok_ts = None
        out.append({"name": p.name, "version": version_of(p), "ok": ok_ts is not None, "ok_ts": ok_ts,
                    "current": p.name == cur, "previous": p.name == prev})
    return out


def say_releases() -> None:
    rels = releases()
    if not rels:
        if APP.is_dir() and not APP.is_symlink():
            say("Versioner på disken:  (almindelig programmappe — release-mapper oprettes ved næste opdatering)")
        return
    say("Versioner på disken:")
    for r in rels:
        mark = "aktuel" if r["current"] else "forrige" if r["previous"] else ""
        good = (f"godkendt {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['ok_ts']))}" if r["ok"] else "IKKE godkendt (.ok mangler)")
        say(f"  {r['name']:<20} {mark:<8} {good}")


def switch_link(link: Path, target: str) -> None:
    """Peg `link` på `target` atomisk: et nyt symlink ved siden af, derefter rename oven på det gamle (som `ln -sfn` + `mv -T`)."""
    tmp = link.with_name(link.name + ".lnk")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
    os.symlink(target, tmp, target_is_directory=True)
    try:
        os.replace(tmp, link)     # bevidst uden safeio.replace's genforsøg: Windows-reserven nedenfor tager PermissionError straks
    except PermissionError:
        if os.name != "nt":
            raise
        os.rmdir(link) if link.is_dir() and not link.is_symlink() else os.unlink(link)    # (Windows/udvikling: ikke atomisk)
        safeio.replace(tmp, link)
    getattr(os, "sync", lambda: None)()


def read_state(path: Path) -> dict[str, str]:
    """Opdateringshjælperens tilstandsfil (KEY=værdi, root-ejet) — kun kendte felter med gyldigt format."""
    try:
        text = read_nofollow(path).decode("utf-8", errors="replace")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, val = line.partition("=")
        rx = STATE_FIELDS.get(key)
        if sep and rx is not None and rx.fullmatch(val):
            out[key] = val
    return out


def release_schema(rel_dir: Path) -> int | None:
    """SCHEMA_VERSION i en versions kode — det skema, versionen kender. Fra QA-6 bor tallet i storage/db_schema.py; ældre versioner
    har det i storage/db.py (begge prøves, db_schema.py først)."""
    storage = rel_dir / "backend" / "app" / "storage"
    for name in ("db_schema.py", "db.py"):
        try:
            m = re.search(r"^SCHEMA_VERSION\s*=\s*([0-9]{1,6})\b", (storage / name).read_text(encoding="utf-8"), re.M)
        except OSError:
            continue
        if m:
            return int(m.group(1))
    return None


def _schema_of(path: Path) -> int | None:
    """schema_version i en SQLite-fil (kun læsning). None: filen findes ikke, eller værdien kan ikke læses."""
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            con.execute("PRAGMA trusted_schema=OFF")         # filen kan være forelagt udefra (SIK-11)
            row = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        finally:
            con.close()
        return int(row[0]) if row else None
    except (sqlite3.Error, TypeError, ValueError):
        return None


def db_schema(s: Any) -> int | None:
    """schema_version i den rigtige database — åbnet som tjenestens bruger (SIK-2)."""
    with drop_privileges(s.data_dir):
        refuse_symlinks(*(Path(str(s.db_path) + ext) for ext in ("", "-wal", "-shm", "-journal")))
        return _schema_of(s.db_path)


def snapshot_db(s: Any, dest: Path) -> int | None:
    """Konsistent kopi af scada.db (sqlite3.backup) til `dest` i root-hjælperens egen mappe — til tilbagerulning, hvis en ny version
    hæver skemaet. SQLite kører som tjenestens bruger i en privat arbejdsmappe (som _backup_db); først den færdige kopi skrives som
    root til dest (tmp, fsync, rename, 0600). Kopien får journal_mode=DELETE: én fil uden -wal. → kopiens schema_version, None: ingen database."""
    if not s.db_path.is_file():
        return None
    with drop_privileges(s.data_dir):
        refuse_symlinks(*(Path(str(s.db_path) + ext) for ext in ("", "-wal", "-shm", "-journal")))
        work = tempfile.mkdtemp(prefix="scada-tool-", dir=_scratch_dir())
    try:
        with drop_privileges(s.data_dir):
            tmp = Path(work) / "snapshot.db"
            src = sqlite3.connect(f"file:{s.db_path}?mode=ro", uri=True, timeout=30)
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
            finally:
                dst.close()
                src.close()
            schema = _schema_of(tmp)          # af den private kopi, som tjenestens bruger — før den kopieres videre
            f = tmp.open("rb")
        part = dest.with_name(dest.name + ".part")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(part)
        with f:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "wb") as out:
                shutil.copyfileobj(f, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
        safeio.replace(part, dest)
    finally:
        with drop_privileges(s.data_dir):
            shutil.rmtree(work, ignore_errors=True)
    return schema


def restore_db_copy(s: Any, src: Path, keep_kind: str) -> str | None:
    """Erstat scada.db med kopien `src` (tjenesten skal være stoppet): kopien lægges privat i datamappen og kontrolleres (quick_check)
    som tjenestens bruger, den nuværende database gemmes i backups (`keep_kind`), derefter byttes. → None, eller fejlteksten (databasen urørt)."""
    try:
        with _open_backup_source(s, src) as f:
            tmp_name = _stage_db_copy(s, f)
    except ValueError:
        return "kopien er beskadiget (quick_check)"
    except (OSError, sqlite3.Error) as exc:
        return f"kopien kan ikke åbnes: {exc}"
    try:
        say(f"Den nuværende database er gemt som {_backup_db(s, keep_kind).name}")
    except (OSError, sqlite3.Error) as exc:
        say(f"ADVARSEL: den nuværende database kunne ikke gemmes først ({exc}) — gendanner alligevel")
    try:
        _swap_db(s, tmp_name)
    except OSError as exc:
        _drop_restore_copy(s, tmp_name)
        return f"udskiftningen fejlede: {exc}"
    fix_owner(s)
    return None


def cmd_update_db_snapshot(a: argparse.Namespace) -> int:
    """(Til opdateringshjælperen) Kopi af databasen før skiftet til en ny version. Udskriver `schema_version=N`."""
    s = settings()
    try:
        schema = snapshot_db(s, Path(a.dest))
    except (OSError, sqlite3.Error) as exc:
        say(f"Kopien af databasen fejlede: {exc}")
        return 1
    if schema is None:
        if not s.db_path.is_file():
            say("Ingen database endnu.")
            return NO_DATABASE
        say("Kopien af databasen har ingen schema_version.")
        return 1
    say(f"schema_version={schema}")
    return 0


def cmd_update_db_schema(_: argparse.Namespace) -> int:
    """(Til opdateringshjælperen) Databasens schema_version nu. Udskriver `schema_version=N`."""
    s = settings()
    schema = db_schema(s)
    if schema is None:
        say("Databasens schema_version kan ikke læses (eller der er ingen database).")
        return NO_DATABASE
    say(f"schema_version={schema}")
    return 0


def cmd_update_db_restore(a: argparse.Namespace) -> int:
    """(Til opdateringshjælperen/genopretningen) Gendan databasekopien fra før opdateringen. Tjenesten skal være stoppet."""
    s = settings()
    if is_active(UNITS["scada"]):
        say("SCADA-tjenesten kører — databasen kan kun gendannes, når den er stoppet.")
        return 1
    err = restore_db_copy(s, Path(a.file), "before-rollback")
    if err:
        say(f"Databasen er ikke gendannet: {err}")
        return 1
    audit(f"update db-restore fra {Path(a.file).name}")
    say("Databasen er gendannet fra kopien fra før opdateringen.")
    return 0


def cmd_update_rollback(_: argparse.Namespace) -> int:
    """Gå tilbage til den forrige version: symlinket skiftes til REL/previous (koden OG dens Python-biblioteker). Har den nuværende
    version hævet databasens skema, gendannes kopien fra før opdateringen (samme regel som opdateringshjælperen)."""
    s = settings()
    if not APP.is_symlink():
        say(f"{APP} er ikke et symlink til en release-mappe (installationen er fra før v6.30.0) — der er ingen forrige version at skifte til.")
        return 1
    cur, prev = link_name(APP), link_name(REL / "previous")
    if prev is None or prev == cur:
        say("Der er ingen forrige version at gå tilbage til (se 'scada-tool status').")
        return 1
    pdir = REL / prev
    if not (pdir / "backend").is_dir() or not (pdir / "version.json").is_file() or not (pdir / "venv").is_dir():
        say(f"Den forrige version ({prev}) er ufuldstændig — afbrudt, intet er ændret.")
        return 1
    if is_running(UNITS["update"]):
        say("Opdateringstjenesten kører lige nu — vent til den er færdig.")
        return 1
    if (s.update_state_dir / UPDATE_STATE).exists() or (s.update_state_dir / UPDATE_STATE).is_symlink():
        # En afbrudt opdatering skal genoprettes efter sine egne regler (forrige version, databasekopien) — ikke blandes med en rollback
        say("En opdatering blev afbrudt (update.state findes) — genopret først med "
            "/usr/local/lib/hypervisionplc-scada/recover.sh (eller genstart maskinen), og se 'scada-tool status'. Intet er ændret.")
        return 1
    # Databasen: kender den forrige version ikke databasens skema, skal kopien fra før opdateringen tilbage (hvis den hører til)
    now_schema = db_schema(s)
    st = read_state(s.update_state_dir / LAST_STATE)
    snap = s.update_state_dir / LAST_DB
    has_snap = st.get("FROM_REL") == prev and st.get("DB_COPY") == "1" and snap.is_file() and "DB_SCHEMA" in st
    base = int(st["DB_SCHEMA"]) if has_snap else release_schema(pdir)
    restore = False
    if now_schema is not None and base is not None and now_schema > base:
        if has_snap:
            restore = True
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(snap.stat().st_mtime))
            say(f"Databasens skema ({now_schema}) er nyere end den forrige versions ({base}): kopien fra før opdateringen ({when}) "
                "gendannes — ændringer siden da går tabt (den nuværende database gemmes først i backups).")
        else:
            say(f"ADVARSEL: databasens skema ({now_schema}) er nyere end den forrige versions ({base}), og der er ingen kopi fra før "
                "opdateringen. Den forrige version starter måske ikke — gendan i så fald en backup (scada-tool backup restore).")
    say(f"Installeret: {version_of()} ({cur or 'ukendt'})   Forrige: {version_of(pdir)} ({prev})")
    if not confirm("Gå tilbage til den forrige version?"):
        return 1
    code, out = run(["systemctl", "stop", UNITS["scada"]], 120)
    if code != 0 or is_active(UNITS["scada"]):
        say(f"Tjenesten kunne ikke stoppes ({out}) — afbrudt, intet er ændret.")
        return 1
    if restore:
        err = restore_db_copy(s, snap, "before-rollback")
        if err:
            say(f"Databasen kunne ikke gendannes ({err}) — afbrudt, versionen er ikke skiftet. Starter tjenesten igen.")
            run(["systemctl", "start", UNITS["scada"]], 120)
            return 1
    try:
        switch_link(APP, str(pdir))
    except OSError as exc:
        say(f"Symlinket kunne ikke skiftes ({exc}) — starter tjenesten igen. Tjek 'scada-tool check'.")
        run(["systemctl", "start", UNITS["scada"]], 120)
        return 1
    if cur:
        with contextlib.suppress(OSError):
            switch_link(REL / "previous", cur)         # så kan der skiftes frem igen med samme kommando
    # Kopien og tilstanden fra opdateringen er brugt (eller hører ikke længere til den aktuelle version): fjernes, så en senere
    # rollback aldrig lægger en gammel databasekopi tilbage oven på data fra efter denne tilbagerulning
    for name in (LAST_STATE, LAST_DB):
        with contextlib.suppress(OSError):
            os.unlink(s.update_state_dir / name)
    audit(f"update rollback til {prev}" + (" (databasen gendannet fra kopien før opdateringen)" if restore else ""))
    run(["systemctl", "start", UNITS["scada"]], 120)
    want: tuple[str, str] | None = None
    try:
        v = json.loads((pdir / "version.json").read_text(encoding="utf-8"))
        want = (str(v["version"]), str(v["build"]))
    except (OSError, ValueError, KeyError):
        pass
    ok = wait_health(s.port, 120, want)
    say(f"{'Serveren svarer' if ok else 'Serveren svarer IKKE'}: {version_of()}" + ("" if ok else " — kør 'scada-tool check'"))
    return 0 if ok else 1

# ------------------------------------------------------------------------------------------------- backup, brugere

def _in_datadir(path: Path, data_dir: Path) -> bool:
    """Ligger stien (som navngivet, uden at følge et symlink i sidste led) i datamappen — også når datamappen selv er et symlink?"""
    named = Path(os.path.abspath(path))
    parent_real = Path(os.path.realpath(named.parent))
    roots = {Path(os.path.abspath(data_dir)), Path(os.path.realpath(data_dir))}
    return any(r in named.parents or r == parent_real or r in parent_real.parents for r in roots)


def _open_backup_source(s: Any, src: Path) -> Any:
    """Åbn backupfilen til læsning og returnér filobjektet (filbeskrivelsen holdes åben, så en udskiftning af STIEN bagefter ikke
    ændrer, hvad der kopieres). Ligger den i datamappen (tjenestens), åbnes den som tjenestens bruger og med O_NOFOLLOW; et symlink
    afvises. En fil, administratoren selv har lagt et andet sted, åbnes som root."""
    inside = _in_datadir(src, s.data_dir)
    if inside and not hasattr(os, "O_NOFOLLOW"):
        refuse_symlinks(src)                          # (Windows/udvikling: lstat-kontrol i stedet)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | (getattr(os, "O_NOFOLLOW", 0) if inside else 0)
    with (drop_privileges(s.data_dir) if inside else contextlib.nullcontext()):
        fd = os.open(src, flags)
    return os.fdopen(fd, "rb")


class _GzipDbReader:
    """Pakker en .db.gz-fil (katastrofekopien) ud i bidder til `SafeDir.write_new`. Udpakningen er begrænset (zip-bombe-værn: aldrig mere
    end der er ledig plads, højst `MAX_UNPACKED`), og en beskadiget/afkortet fil bliver til en ValueError med dansk tekst."""
    MAX_UNPACKED = 16 * 1024 ** 3
    RESERVE = 512 * 1024 ** 2

    def __init__(self, f: Any, data_dir: Path):
        self._gz = gzip.GzipFile(fileobj=f, mode="rb")
        try:
            free = shutil.disk_usage(data_dir).free
        except OSError:
            free = self.MAX_UNPACKED
        self.limit = max(0, min(self.MAX_UNPACKED, free - self.RESERVE))
        self.total = 0

    def read(self, n: int = -1) -> bytes:
        try:
            block = self._gz.read(n)
        except (OSError, EOFError, zlib.error):
            raise ValueError("filen er ikke en gyldig .gz-fil (beskadiget eller afkortet)") from None
        self.total += len(block)
        if self.total > self.limit:
            raise ValueError(f"filen er for stor udpakket (over {human(self.limit)}; der skal være plads til den på disken) — afvist")
        return block


def _stage_db_copy(s: Any, f: Any, *, full: bool = False) -> str:
    """Læg en privat kopi af en database (fra en åben fil) i datamappen og kontrollér den som tjenestens bruger: quick_check, eller (`full`)
    det grundige integrity_check. → navnet på kopien. ValueError (tekst = årsagen): kopien er beskadiget; OSError/sqlite3.Error: den kunne
    ikke laves. Kopien er fjernet ved fejl."""
    owner = _owner_of(s.data_dir)
    tmp_name = s.db_path.name + ".restore.tmp"
    try:
        with SafeDir(s.data_dir, trusted=True) as root:
            # 0600: kopien ejes af tjenestens bruger (fchown), som er den eneste, der skal læse og skrive databasen (root læser alligevel)
            root.write_new(tmp_name, f, 0o600, owner)
        with drop_privileges(s.data_dir):       # SQLite som tjenestens bruger; kopien ligger i tjenestens mappe
            con = sqlite3.connect(f"file:{s.data_dir / tmp_name}?mode=ro", uri=True)
            try:
                con.execute("PRAGMA trusted_schema=OFF")     # den forelagte database er upålidelig (SIK-11)
                pragma = "integrity_check" if full else "quick_check"
                ok = con.execute(f"PRAGMA {pragma}").fetchone()
            finally:
                con.close()
    except (OSError, sqlite3.Error):
        _drop_restore_copy(s, tmp_name)
        raise
    if not ok or ok[0] != "ok":
        _drop_restore_copy(s, tmp_name)
        raise ValueError(pragma)
    return tmp_name


def _foreign_objects(path: Path, own_schema: str) -> list[str]:
    """Triggere, views og virtuelle tabeller i en SQLite-fil, som SCADA's eget skema (`own_schema`) ikke opretter. En trigger eller et view i en
    forelagt database kører SQL med tjenestens rettigheder, hver gang en tabel røres. Kun læsning."""
    own = {m.group(2).lower() for m in re.finditer(r"CREATE\s+(TRIGGER|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)", own_schema, re.I)}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        con.execute("PRAGMA trusted_schema=OFF")             # den forelagte database er upålidelig (SIK-11)
        rows = con.execute("SELECT type, name, sql FROM sqlite_master WHERE type IN ('trigger', 'view') "
                           "OR (type = 'table' AND sql LIKE 'CREATE VIRTUAL TABLE%')").fetchall()
    finally:
        con.close()
    return [f"{'virtuel tabel' if t == 'table' else t} '{n}'" for t, n, _ in rows if n.lower() not in own or t == "table"]


def _schema_problem(s: Any, tmp_name: str, *, required: bool) -> str | None:
    """Passer den stagede kopi til denne version? Skemaet må ikke være nyere end det, koden kender (en ældre migreres ved opstart).
    `required` (katastrofekopien): skemaet SKAL kunne læses, ellers er filen ikke en SCADA-database. → None (ok) eller fejlteksten."""
    from .storage.db import _SCHEMA, SCHEMA_VERSION
    with drop_privileges(s.data_dir):
        schema = _schema_of(s.data_dir / tmp_name)
        extra = _foreign_objects(s.data_dir / tmp_name, _SCHEMA) if schema is not None else []
    if extra:
        return ("kopien indeholder " + ", ".join(extra[:5]) + " (triggere, views og virtuelle tabeller findes ikke i SCADA's skema og kunne "
                "køre kode i databasen) — afvist")
    if schema is None:
        return "filen er ikke en SCADA-database (schema_version kan ikke læses)" if required else None
    if schema > SCHEMA_VERSION:
        return (f"kopien er fra en NYERE version (skema {schema}; denne installation kender {SCHEMA_VERSION}) — "
                "opdatér installationen til mindst samme version først")
    return None


def _swap_db(s: Any, tmp_name: str) -> None:
    """Byt den kontrollerede kopi ind som scada.db (relativt til den åbnede datamappe, uden at følge symlinks — SIK-2)."""
    with SafeDir(s.data_dir, trusted=True) as root:
        root.fsync(tmp_name)                         # kopien skal være på disken, før den får databasens navn
        for ext in ("-wal", "-shm", "-journal"):     # rester fra den gamle database må ikke hænge ved den nye
            root.unlink(s.db_path.name + ext)
        root.replace(tmp_name, s.db_path.name)
        root.fsync()


def _drop_restore_copy(s: Any, tmp_name: str) -> None:
    try:
        with SafeDir(s.data_dir, trusted=True) as root:
            root.unlink(tmp_name)
    except OSError:
        pass


def _forget_initial_admin_password(s: Any) -> None:
    """Efter en katastrofekopi: den nye maskines engangsadgangskode til admin (initial-admin-password.txt) hørte til den database, der lige er
    udskiftet — kopiens brugere har deres egne adgangskoder. Filen slettes (uden at følge et symlink), så den ikke ligger tilbage som en
    hemmelighed til en konto, der ikke findes mere."""
    try:
        with SafeDir(s.data_dir, trusted=True) as root:
            if root.exists("initial-admin-password.txt"):
                root.unlink("initial-admin-password.txt")
                say("Engangsadgangskoden fra den nye installation (initial-admin-password.txt) er slettet — brug kopiens brugere "
                    "(glemt: 'scada-tool user reset admin').")
    except OSError as exc:
        say(f"ADVARSEL: initial-admin-password.txt kunne ikke slettes ({exc}) — slet den selv.")


def cmd_backup(a: argparse.Namespace) -> int:
    s = settings()
    bdir = s.data_dir / "backups"
    if a.action == "list":
        files = sorted([p for p in bdir.glob("*") if p.is_file()], key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files:
            st = p.stat()
            say(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))}  {human(st.st_size):>9}  {p.name}")
        if not files:
            say("Ingen backups.")
        return 0
    if a.action == "create":
        say(f"Backup af databasen: {_backup_db(s, 'cli')}")
        audit("backup create")
        return 0
    # restore: en .db (SQLite-kopi fra denne maskine) eller en .db.gz (katastrofekopien, DRI-2, evt. fra en anden maskine).
    # JSON-backups gendannes i System › Backup.
    src = Path(a.file or "")
    packed = src.name.endswith(".db.gz")
    if not src.is_file() or not (src.suffix == ".db" or packed):
        say("Angiv en .db- eller .db.gz-backup (se 'scada-tool backup list'). JSON-backups gendannes i web: System › Backup.")
        return 1
    # 1) en privat KOPI i datamappen, lavet fra en åben filbeskrivelse (ikke fra stien, der kan byttes ud, mens vi spørger) — 2) kontrol
    # af KOPIEN som tjenestens bruger (en .db.gz pakkes ud i bidder med loft; grundigt integrity_check) og af skemaet (ikke nyere end
    # denne version) — 3) først derefter spørgsmål, stop, backup og udskiftning. Tjenesten startes altid igen ved fejl.
    try:
        with _open_backup_source(s, src) as f:
            tmp_name = _stage_db_copy(s, _GzipDbReader(f, s.data_dir) if packed else f, full=packed)
    except ValueError as exc:
        say(f"Backuppen er beskadiget ({exc}).")
        return 1
    except (OSError, sqlite3.Error) as exc:
        say(f"Backuppen kan ikke åbnes: {exc}")
        return 1
    problem = _schema_problem(s, tmp_name, required=packed)
    if problem:
        _drop_restore_copy(s, tmp_name)
        say(f"Backuppen kan ikke gendannes: {problem}.")
        return 1
    if not confirm(f"Erstat databasen med {src.name}? Serveren stoppes, og den nuværende database gemmes først"):
        _drop_restore_copy(s, tmp_name)
        return 1
    if is_running(UNITS["update"]):
        _drop_restore_copy(s, tmp_name)
        say("Opdateringstjenesten kører lige nu — vent til den er færdig.")
        return 1
    code, out = run(["systemctl", "stop", UNITS["scada"]], 120)
    if code != 0 or is_active(UNITS["scada"]):
        _drop_restore_copy(s, tmp_name)
        say(f"Tjenesten kunne ikke stoppes ({out}) — afbrudt, databasen er urørt.")
        return 1
    try:
        keep = _backup_db(s, "before-restore")
    except (OSError, sqlite3.Error) as exc:
        _drop_restore_copy(s, tmp_name)
        say(f"Backup af den nuværende database fejlede ({exc}) — databasen er urørt. Starter tjenesten igen.")
        run(["systemctl", "start", UNITS["scada"]], 120)
        return 1
    try:
        _swap_db(s, tmp_name)
    except OSError as exc:
        _drop_restore_copy(s, tmp_name)
        say(f"Gendannelsen fejlede ({exc}) — den nuværende database er urørt (kopi: {keep.name}). Starter tjenesten igen.")
        run(["systemctl", "start", UNITS["scada"]], 120)
        return 1
    if packed:
        _forget_initial_admin_password(s)
    audit(f"backup restore {src.name} (den gamle gemt som {keep.name})")
    run(["systemctl", "start", UNITS["scada"]], 120)
    ok = wait_health(s.port, 60)
    say(f"Gendannet. Den gamle database ligger i {keep.name}. Serveren svarer: {'ja' if ok else 'NEJ — kør scada-tool check'}")
    if packed:
        say("Husk: secrets.json (PLC-adgangskoder, tokens, adgangskoder til backup-destinationer) er IKKE med i katastrofekopien — læg din egen "
            "kopi tilbage, eller sæt adgangskoderne igen under PLC'er og Backup.")
    return 0 if ok else 1


def _read_password() -> str:
    if sys.stdin.isatty():
        a, b = getpass.getpass("Ny adgangskode: "), getpass.getpass("Gentag adgangskoden: ")
        if a != b:
            raise SystemExit("De to adgangskoder er ikke ens.")
        return a
    return sys.stdin.readline().rstrip("\n")       # fra stdin (aldrig fra kommandolinjen)


def cmd_user(a: argparse.Namespace) -> int:
    from .storage.db import Database, SchemaTooNew
    s = settings()
    if not s.db_path.is_file():
        say(f"Databasen {s.db_path} findes ikke — tjek 'scada-tool config' (forkert data-mappe?).")
        return 1
    try:
        # SQLite åbnes som tjenestens bruger (ikke root): den åbner selv -wal/-shm/-journal og følger symlinks (SIK-2)
        with drop_privileges(s.data_dir):
            try:
                db = Database(s.db_path)
            except SchemaTooNew as exc:      # nedgraderingsværn (DRI-9): intet er rørt
                say(f"FEJL: {exc}")
                return 1
            try:
                return _user(a, db, s)
            finally:
                try:
                    db._conn.close()
                except Exception:
                    pass
    finally:
        fix_owner(s)         # root må ikke efterlade scada.db-wal/-shm, som tjenesten ikke kan skrive i


def _user(a: argparse.Namespace, db: Any, s: Any) -> int:
    from .services.audit import AuditService
    from .services.auth import check_password_rules, hash_password
    from .services.errors import ServiceError
    if a.action == "list":
        for u in db.list_users():
            say(f"{u['username']:<24} {u['role']:<10} {'deaktiveret' if u.get('disabled') else 'aktiv'}")
        return 0
    user = db.get_user_ci(a.name or "")
    if not user:
        say(f"Brugeren '{a.name}' findes ikke. Se 'scada-tool user list'.")
        return 1
    try:
        pw = check_password_rules(_read_password(), user["username"])
    except ServiceError as exc:
        say(str(getattr(exc, "message", exc)))
        return 1
    res = db.update_user_guarded(user["username"], {"password_hash": hash_password(pw), "must_change_password": not a.keep,
                                                    **({"disabled": False} if a.enable else {})}, keep_admin=False)
    if res != "ok":
        say(f"Kunne ikke opdatere brugeren ({res}).")
        return 1
    db.delete_user_sessions(user["username"])
    audit(f"user reset: adgangskoden for '{user['username']}' er nulstillet")
    AuditService(db).record("scada-tool (root)", "", "user.reset_cli", user["username"], {"must_change": not a.keep})
    say(f"Adgangskoden for '{user['username']}' er nulstillet; åbne sessioner er lukket."
        + ("" if a.keep else " Brugeren skal vælge en ny ved næste login."))
    say("Er brugeren låst efter for mange forsøg, ryddes låsen ved: scada-tool restart")
    return 0


# ------------------------------------------------------------------------------------------------- config

def cmd_config(_: argparse.Namespace) -> int:
    s = settings()
    say(f"Version:        {version_of()}")
    say(f"Program:        {APP}")
    say(f"Data:           {s.data_dir}")
    say(f"Port/vært:      {s.host}:{s.port}")
    say(f"Miljøfil:       {ENVFILE}")
    try:
        for ln in ENVFILE.read_text(encoding="utf-8").splitlines():
            if ln.strip() and not ln.lstrip().startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                hide = v.strip() and (SECRET.search(k) or re.search(r"://[^/\s]*@", v))
                say(f"  {k.strip()} = " + ("(sat)" if hide else v.strip()))
    except OSError:
        say("  (kan ikke læses)")
    code, out = run(["hostname", "-I"], 5)
    if code == 0:
        say(f"Adresser:       {out}")
    code, out = run(["ss", "-ltn"], 5)
    if code == 0:
        say("Lytter på:\n" + "\n".join("  " + ln for ln in out.splitlines()[1:] if ":" in ln))
    return 0


def cmd_maint(a: argparse.Namespace) -> int:
    from . import maint
    return int(maint.main(a.args) or 0) if hasattr(maint, "main") else subprocess.call([sys.executable, "-m", "app.maint", *a.args])


# ------------------------------------------------------------------------------------------------- opbygning

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scada-tool", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yes", "-y", action="store_true", help="svar ja på spørgsmål (til scripts)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="overblik over serveren").set_defaults(fn=cmd_status)
    sub.add_parser("check", help="diagnose: hvorfor starter serveren ikke?").set_defaults(fn=cmd_check)
    rv = sub.add_parser("repair-venv", help="genskab Python-miljøet (efter en OS-opgradering)")
    rv.add_argument("--wheels", help="mappen wheels/ fra en udpakket OTA-pakke (uden den hentes de låste versioner fra PyPI)")
    rv.add_argument("--force", action="store_true", help="byg forfra, selv om det nuværende Python-miljø virker")
    rv.set_defaults(fn=cmd_repair_venv)
    lg = sub.add_parser("logs", help="systemloggen")
    lg.add_argument("-n", type=int, default=50)
    lg.add_argument("-f", action="store_true", help="følg løbende")
    lg.add_argument("--fejl", action="store_true", help="kun fejl")
    lg.add_argument("--tjeneste", choices=sorted(UNITS), default="scada", dest="tjeneste")
    lg.set_defaults(fn=cmd_logs)
    for name in ("start", "stop", "restart"):
        sub.add_parser(name, help=f"{name} SCADA-tjenesten").set_defaults(fn=cmd_service, action=name)
    up = sub.add_parser("update", help="opdatering")
    us = up.add_subparsers(dest="ucmd", required=True)
    us.add_parser("status").set_defaults(fn=cmd_update_status)
    rs = us.add_parser("reset", help="ryd en hængende opdatering")
    rs.add_argument("--force", action="store_true")
    rs.set_defaults(fn=cmd_update_reset)
    ap = us.add_parser("apply", help="installér en OTA-pakke fra en fil")
    ap.add_argument("file")
    ap.add_argument("--reinstall", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--sig", help="signaturfilen (standard: FIL.tar.sig ved siden af pakken)")
    ap.set_defaults(fn=cmd_update_apply)
    us.add_parser("rollback", help="gå tilbage til forrige version").set_defaults(fn=cmd_update_rollback)
    au = us.add_parser("allow-unsigned", help="tillad ÉN bestemt usigneret pakke i 1 time (kun root, SIK-4)")
    au.add_argument("file", nargs="?", help="pakken, der må installeres usigneret (dens SHA256 beregnes)")
    au.add_argument("--sha256", help="pakkens SHA256 i stedet for filen")
    au.add_argument("--off", action="store_true", help="fjern tilladelsen igen")
    au.set_defaults(fn=cmd_update_allow_unsigned)
    # Til opdateringshjælperen og genopretningen ved opstart (deploy/apply-update.sh, deploy/recover.sh)
    sn = us.add_parser("db-snapshot", help="(intern) kopi af databasen før en opdatering")
    sn.add_argument("dest")
    sn.set_defaults(fn=cmd_update_db_snapshot)
    us.add_parser("db-schema", help="(intern) databasens schema_version").set_defaults(fn=cmd_update_db_schema)
    dr = us.add_parser("db-restore", help="(intern) gendan databasekopien fra før en opdatering")
    dr.add_argument("file")
    dr.set_defaults(fn=cmd_update_db_restore)
    bk = sub.add_parser("backup", help="backup af databasen")
    bk.add_argument("action", choices=("list", "create", "restore"))
    bk.add_argument("file", nargs="?")
    bk.set_defaults(fn=cmd_backup)
    us2 = sub.add_parser("user", help="brugere (nulstil adgangskode)")
    us2.add_argument("action", choices=("list", "reset"))
    us2.add_argument("name", nargs="?")
    us2.add_argument("--keep", action="store_true", help="kræv ikke ny adgangskode ved næste login")
    us2.add_argument("--enable", action="store_true", help="aktivér også brugeren, hvis den er deaktiveret")
    us2.set_defaults(fn=cmd_user)
    sub.add_parser("config", help="porte, stier, miljø (aldrig hemmeligheder)").set_defaults(fn=cmd_config)
    mt = sub.add_parser("maint", help="diskoprydning (scada-maint)")
    mt.add_argument("args", nargs=argparse.REMAINDER)
    mt.set_defaults(fn=cmd_maint)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    global ASSUME_YES
    args = build_parser().parse_args(argv)
    ASSUME_YES = bool(args.yes)
    if args.cmd == "user" and args.action == "reset" and not args.name:
        print("Angiv brugernavn: scada-tool user reset NAVN", file=sys.stderr)
        return 2
    try:
        return int(args.fn(args) or 0)
    except UnsafePath as exc:        # symlink/hardlink i tjenestens mapper: afvist (SIK-2) — en pæn besked i stedet for en traceback
        say(f"Afvist af sikkerhedshensyn: {exc}")
        say("Tjenestens mapper må ikke indeholde symlinks eller hårde links, som root skal skrive til. Ryd dem manuelt og prøv igen.")
        return 1


if __name__ == "__main__":
    try:
        code = main()
        sys.stdout.flush()
    except BrokenPipeError:        # fx `scada-tool config | head`: ingen traceback
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = 0
    sys.exit(code)
