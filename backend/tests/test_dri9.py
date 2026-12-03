"""DRI-9: småting i driften — miljøfil, nedgraderingsværn, død venv, --hw, fornyelse af selvsigneret certifikat, logrotation,
backup i tråd."""

import asyncio
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app import envcheck, tool
from app.storage.db import SCHEMA_VERSION, Database, SchemaTooNew, check_schema_not_newer, read_schema_version
from tests.test_letsencrypt import DEPLOY, OPENSSL, SH, box, needs_tools, run  # noqa: F401 — fixture

REPO = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ miljøfilen (D-25)

def test_environment_unknown_names_get_a_suggestion_and_known_ones_pass():
    errors, warnings = envcheck.check_environ({"SCADA_PROT": "8000", "SCADA_PORT": "8000", "LOG_LEVEL": "info", "PATH": "x"})
    assert errors == [] and len(warnings) == 1 and "SCADA_PROT" in warnings[0] and "SCADA_PORT" in warnings[0]


@pytest.mark.parametrize("env", [{"SCADA_PORT": "80a"}, {"SCADA_PORT": ""}, {"SCADA_PORT": "70000"}, {"SCADA_PLC_RATE": "hurtigt"},
                                 {"SCADA_PLC_RATE": "12"}, {"SCADA_POLL_FAST_S": "0"}, {"SCADA_POLL_FAST_S": "-1"},
                                 {"SCADA_PLC_RATE": "-2"}, {"SCADA_PLC_RATE": "inf"}, {"SCADA_PLC_RATE": "nan"}, {"SCADA_POLL_SLOW_S": "inf"},
                                 {"SCADA_POLL_FAST_S": "nan"}, {"SCADA_PLC_TIMEOUT_S": "0"}, {"SCADA_BACKUP_KEEP": "mange"},
                                 {"SCADA_TZ": "Mars/Olympus"}, {"SCADA_TZ": ""}, {"LOG_LEVEL": "LOUD"}])
def test_environment_invalid_values_are_errors(env):
    errors, _ = envcheck.check_environ(env)
    assert errors, env


@pytest.mark.parametrize("env", [{"SCADA_BACKUP_KEEP": "-1"}, {"SCADA_BACKUP_KEEP": "+5"},
                                 {"SCADA_TREND_DAYS": "nan"}, {"SCADA_TREND_DAYS": "-3"}, {"SCADA_PORT": "+8000"}])
def test_environment_values_config_py_accepts_are_at_most_a_warning(env):
    errors, warnings = envcheck.check_environ(env)
    assert errors == []                                    # config.py læser værdien, så serveren starter
    assert bool(warnings) == (list(env.values()) not in (["+5"], ["+8000"]))   # "+5" og "+8000" er gyldige tal; resten får en advarsel


def test_environment_valid_values_and_lenient_ones():
    errors, warnings = envcheck.check_environ({"SCADA_PORT": "8000", "SCADA_PLC_RATE": "4.5", "SCADA_TZ": "Europe/Copenhagen",
                                               "SCADA_COOKIE_SECURE": "true", "SCADA_BACKUP_KEEP": "0", "SCADA_BACKUP_HOURS": ""})
    assert errors == [] and warnings == []
    _, warnings = envcheck.check_environ({"SCADA_COOKIE_SECURE": "ture", "SCADA_SESSION_MAX_HOURS": "-3"})
    assert len(warnings) == 2 and "SLÅET FRA" in warnings[0] + warnings[1]       # en tastefejl må ikke tavst slå Secure-cookien fra


def test_envfile_reports_lines_systemd_ignores_silently(tmp_path):
    f = tmp_path / "scada.env"
    f.write_text("# kommentar\nSCADA_PORT=8000\nSCADA_HOST 127.0.0.1\nSCADA_PROT=1\nSCADA_LLM_PORT=\"80x\"\n", encoding="utf-8")
    errors, warnings = envcheck.check_envfile(f)
    assert any("SCADA_LLM_PORT" in e for e in errors)
    assert any("linje 3" in w for w in warnings) and any("SCADA_PROT" in w for w in warnings)
    assert envcheck.check_envfile(tmp_path / "findes-ikke")[0]


def test_python_m_app_stops_with_exit_78_and_a_clear_message_on_a_bad_environment(tmp_path):
    env = {**os.environ, "SCADA_PORT": "80a", "SCADA_DATA_DIR": str(tmp_path)}
    r = subprocess.run([sys.executable, "-m", "app"], cwd=REPO / "backend", env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == envcheck.EXIT_CONFIG == 78
    assert "SCADA_PORT='80a'" in r.stderr and "Traceback" not in r.stderr


def test_the_unit_does_not_restart_on_a_configuration_error():
    assert "RestartPreventExitStatus=78" in (DEPLOY / "hypervisionplc-scada.service").read_text(encoding="utf-8")


def test_environment_warnings_reach_the_status_page(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    monkeypatch.setenv("SCADA_PROT", "1")
    s = Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, frontend_dir=tmp_path / "nope", admin_password="test-admin-pw-1", backup_hours=0)
    with TestClient(create_app(s)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pw-1"})
        problems = c.get("/api/health/details").json()["problems"]
    assert any(p["code"] == "env" and "SCADA_PROT" in p["message"] for p in problems)


# ------------------------------------------------------------------ nedgraderingsværn (D-21)

def test_a_newer_database_is_refused_and_left_untouched(tmp_path):
    path = tmp_path / "scada.db"
    Database(path).close()
    import sqlite3
    con = sqlite3.connect(path)
    con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
    con.commit()
    con.close()
    before = path.read_bytes()
    with pytest.raises(SchemaTooNew, match="NYERE version"):
        Database(path)
    with pytest.raises(SchemaTooNew):
        check_schema_not_newer(path)
    assert read_schema_version(path) == SCHEMA_VERSION + 1                # ikke sænket af _migrate
    assert path.read_bytes() == before


def test_equal_older_missing_and_foreign_databases_are_fine(tmp_path):
    path = tmp_path / "scada.db"
    assert read_schema_version(path) is None
    check_schema_not_newer(path)
    Database(path).close()
    assert read_schema_version(path) == SCHEMA_VERSION
    check_schema_not_newer(path)
    import sqlite3
    other = tmp_path / "x.db"
    sqlite3.connect(other).execute("CREATE TABLE t(a)").connection.close()
    assert read_schema_version(other) is None


def test_a_corrupt_database_file_is_not_a_schema_problem_but_still_a_known_open_error(tmp_path):
    import sqlite3
    path = tmp_path / "scada.db"
    path.write_bytes(b"dette er ikke en SQLite-database" * 50)
    assert read_schema_version(path) is None
    check_schema_not_newer(path)                           # ingen SchemaTooNew/DatabaseError her ...
    with pytest.raises(sqlite3.DatabaseError):             # ... så lifespan kan give "DATABASEN … KAN IKKE ÅBNES"
        Database(path)


def test_a_locked_database_is_never_read_as_no_version(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "scada.db"
    Database(path).close()

    class Locked:
        def execute(self, *a):
            raise sqlite3.OperationalError("database is locked")

        def close(self):
            pass
    monkeypatch.setattr("app.storage.db.sqlite3.connect", lambda *a, **k: Locked())
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        read_schema_version(path)                           # ikke None: så ville en nyere database kunne slippe igennem
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        check_schema_not_newer(path)


def test_user_commands_refuse_a_newer_database_with_a_clear_message(tmp_path, monkeypatch, capsys):
    import argparse
    import sqlite3
    Database(tmp_path / "scada.db").close()
    con = sqlite3.connect(tmp_path / "scada.db")
    con.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    monkeypatch.setenv("SCADA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(tool, "fix_owner", lambda s: None)
    assert tool.cmd_user(argparse.Namespace(action="list", name=None)) == 1
    out = capsys.readouterr().out
    assert "NYERE version" in out and "Traceback" not in out


def test_check_reads_the_schema_through_the_privilege_dropping_helper(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(tool, "db_schema", lambda s: calls.append(s) or SCHEMA_VERSION + 5)
    s = type("S", (), {"db_path": tmp_path / "scada.db"})()
    assert "NYERE version" in tool.db_too_new(s) and calls == [s]
    monkeypatch.setattr(tool, "db_schema", lambda s: SCHEMA_VERSION)
    assert tool.db_too_new(s) is None
    monkeypatch.setattr(tool, "db_schema", lambda s: None)
    assert tool.db_too_new(s) is None


def test_python_m_app_refuses_a_newer_database_before_serving(tmp_path):
    import sqlite3
    Database(tmp_path / "scada.db").close()
    con = sqlite3.connect(tmp_path / "scada.db")
    con.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    env = {**os.environ, "SCADA_DATA_DIR": str(tmp_path), "SCADA_PORT": "8999"}
    r = subprocess.run([sys.executable, "-m", "app"], cwd=REPO / "backend", env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 78 and "NYERE version" in r.stderr and "schema_version 999" in r.stderr


# ------------------------------------------------------------------ død venv (D-14)

def _release(tmp_path: Path, python_ok: bool) -> Path:
    app = tmp_path / "rel"
    (app / "backend").mkdir(parents=True)
    (app / "backend" / "requirements.lock").write_text("x==1 --hash=sha256:00\n", encoding="utf-8")
    (app / "version.json").write_text('{"version": "6.38.0", "build": "0491"}', encoding="utf-8")
    py = app / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("x")
    return app


def test_venv_state_detects_a_dead_python_a_wrong_version_and_a_healthy_one(tmp_path, monkeypatch):
    assert tool.venv_state(tmp_path / "ingen") == (None, "")                        # udvikling: intet venv
    app = _release(tmp_path, True)
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (126, "bad interpreter: No such file or directory"))
    ok, detail = tool.venv_state(app)
    assert ok is False and "repair-venv" in detail
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (0, "3.12\n"))
    assert tool.venv_state(app)[0] is False
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (0, "3.13\n"))
    assert tool.venv_state(app) == (True, "3.13")
    (app / "venv" / "bin" / "python").unlink()
    assert tool.venv_state(app)[0] is False                                         # selve filen mangler


@pytest.fixture
def repair_env(tmp_path, monkeypatch):
    app = _release(tmp_path, False)
    monkeypatch.setattr(tool, "APP", app)
    monkeypatch.setattr(tool, "REL", tmp_path)
    monkeypatch.setattr(tool, "audit", lambda msg: None)
    monkeypatch.setattr(tool, "ASSUME_YES", True)
    monkeypatch.setattr(tool, "_is_root", lambda: True)
    monkeypatch.setattr(tool, "is_running", lambda unit: False)
    monkeypatch.setattr(tool, "settings", lambda: type("S", (), {"port": 8000})())
    monkeypatch.setattr(tool, "wait_health", lambda port, seconds, want=None: True)
    monkeypatch.setattr(tool.shutil, "which", lambda name: "/usr/bin/python3")
    monkeypatch.setattr(os, "geteuid", lambda: app.stat().st_uid, raising=False)
    calls: list[list[str]] = []

    def fake_run(cmd, timeout=30):
        calls.append(list(cmd))
        if cmd[:2] == ["/usr/bin/python3", "-c"]:
            return 0, "3.13\n"
        if cmd[1:3] == ["-m", "venv"]:                       # python3 -m venv <ny mappe>
            py = Path(cmd[3]) / "bin" / "python"
            py.parent.mkdir(parents=True)
            py.write_text("ny")
        return 0, ""
    monkeypatch.setattr(tool, "run", fake_run)
    monkeypatch.setattr(tool, "_run_in", lambda cmd, cwd, timeout: fake_run(cmd, timeout))
    return app, calls


def _args(**kw):
    import argparse
    return argparse.Namespace(wheels=kw.get("wheels"), force=kw.get("force", False))


def test_repair_venv_moves_the_old_one_aside_and_builds_in_place(repair_env):
    app, calls = repair_env
    seen = {}
    orig = tool.run

    def spy(cmd, timeout=30):
        if cmd[1:3] == ["-m", "venv"]:
            seen["old_aside"] = (app / "venv.old" / "bin" / "python").read_text() == "x" and not (app / "venv").exists()
        return orig(cmd, timeout)
    tool.run = spy
    try:
        assert tool.cmd_repair_venv(_args()) == 0
    finally:
        tool.run = orig
    assert seen["old_aside"] is True                          # det gamle ligger som venv.old, mens det nye bygges på sin endelige plads
    flat = [" ".join(c) for c in calls]
    assert any("-m venv " in c and c.endswith(str(app / "venv")) for c in flat) and not any("venv.new" in c for c in flat)
    pip = next(c for c in flat if "pip install" in c)
    assert "--require-hashes" in pip and "requirements.lock" in pip and "--no-index" not in pip
    stop, start = (flat.index(next(c for c in flat if f"systemctl {a}" in c)) for a in ("stop", "start"))
    check = flat.index(next(c for c in flat if "pip check" in c))
    imp = flat.index(next(c for c in flat if "import app.main" in c))
    assert stop < flat.index(pip) < check < imp < start
    assert (app / "venv" / "bin" / "python").read_text() == "ny" and not (app / "venv.old").exists()


def test_repair_venv_failed_check_puts_the_old_venv_back(repair_env, monkeypatch, capsys):
    app, calls = repair_env
    orig = tool.run

    def failing(cmd, timeout=30):
        if cmd[-1] == "check":
            return 1, "numpy 1 has requirement x"
        return orig(cmd, timeout)
    monkeypatch.setattr(tool, "run", failing)
    assert tool.cmd_repair_venv(_args()) == 1
    assert (app / "venv" / "bin" / "python").read_text() == "x" and not (app / "venv.old").exists()      # det gamle står på sin plads
    out = capsys.readouterr().out
    assert "pip check fejlede" in out and "sat tilbage" in out
    assert not any("systemctl start" in " ".join(c) for c in calls)          # det gamle var dødt: tjenesten startes ikke på ingenting


def test_repair_venv_that_does_not_come_up_falls_back_to_a_working_old_one(repair_env, monkeypatch, capsys):
    app, calls = repair_env
    orig = tool.run
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (0, "3.13\n") if cmd[:3] == [str(app / "venv" / "bin" / "python"), "-E", "-c"] and "sys" in cmd[3] else orig(cmd, timeout))
    healthy = iter([False, True])                             # det nye miljø: intet svar; efter tilbagerulningen: svar
    monkeypatch.setattr(tool, "wait_health", lambda port, seconds, want=None: next(healthy))
    assert tool.cmd_repair_venv(_args(force=True)) == 1
    assert (app / "venv" / "bin" / "python").read_text() == "x" and not (app / "venv.old").exists()
    flat = [" ".join(c) for c in calls]
    assert [c for c in flat if c.startswith("systemctl")] == ["systemctl stop hypervisionplc-scada", "systemctl start hypervisionplc-scada",
                                                              "systemctl stop hypervisionplc-scada", "systemctl start hypervisionplc-scada"]
    out = capsys.readouterr().out
    assert "kom ikke op" in out and "sat tilbage, og tjenesten er startet igen" in out


def test_repair_venv_needs_force_when_the_venv_works_and_refuses_during_an_update(repair_env, monkeypatch, capsys):
    app, calls = repair_env
    orig = tool.run
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (0, "3.13\n") if cmd[:3] == [str(app / "venv" / "bin" / "python"), "-E", "-c"] else orig(cmd, timeout))
    assert tool.cmd_repair_venv(_args()) == 1 and "--force" in capsys.readouterr().out
    assert not any("-m venv" in " ".join(c) for c in calls)
    assert tool.cmd_repair_venv(_args(force=True)) == 0
    monkeypatch.setattr(tool, "is_running", lambda unit: True)
    assert tool.cmd_repair_venv(_args(force=True)) == 1 and "Opdateringstjenesten" in capsys.readouterr().out


def test_repair_venv_offline_uses_the_wheels_folder_and_stops_on_a_failed_install(repair_env, tmp_path, monkeypatch, capsys):
    app, calls = repair_env
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    assert tool.cmd_repair_venv(_args(wheels=str(wheels))) == 0
    assert any("--no-index" in " ".join(c) and str(wheels) in " ".join(c) for c in calls)
    calls.clear()
    orig = tool.run

    def failing(cmd, timeout=30):
        if "pip" in cmd and "install" in cmd:
            return 1, "ERROR: no matching distribution"
        return orig(cmd, timeout)
    monkeypatch.setattr(tool, "run", failing)
    assert tool.cmd_repair_venv(_args()) == 1
    out = capsys.readouterr().out
    assert "no matching distribution" in out and "--wheels" in out
    assert not any("systemctl start" in " ".join(c) for c in calls)   # det gamle var dødt: tjenesten startes ikke på et halvt miljø
    assert (app / "venv" / "bin" / "python").read_text() == "ny"      # og det forrige (fra den første kørsel) er sat tilbage


def test_repair_venv_refuses_wrong_python_non_root_and_missing_wheels(repair_env, tmp_path, monkeypatch, capsys):
    app, calls = repair_env
    monkeypatch.setattr(tool, "_is_root", lambda: False)
    assert tool.cmd_repair_venv(_args()) == 1
    monkeypatch.setattr(tool, "_is_root", lambda: True)
    assert tool.cmd_repair_venv(_args(wheels=str(tmp_path / "findes-ikke"))) == 1
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (0, "3.14\n"))
    assert tool.cmd_repair_venv(_args()) == 1 and "3.13" in capsys.readouterr().out


def test_check_reports_a_dead_venv_and_a_bad_environment_file(repair_env, tmp_path, monkeypatch, capsys):
    app, calls = repair_env
    envfile = tmp_path / "scada.env"
    envfile.write_text("SCADA_PORT=80a\n", encoding="utf-8")
    monkeypatch.setattr(tool, "ENVFILE", envfile)
    monkeypatch.setenv("SCADA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(tool, "settings", lambda: __import__("app.config", fromlist=["Settings"]).Settings())
    monkeypatch.setattr(tool, "is_active", lambda unit: None)
    monkeypatch.setattr(tool, "health", lambda port, timeout=3: None)
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (126, "No such file or directory"))
    assert tool.cmd_check(None) == 1
    out = capsys.readouterr().out
    assert "Python-miljøet (venv) virker" in out and "repair-venv" in out and "SCADA_PORT" in out


def _py_for(script: str) -> str:
    text = (DEPLOY / script).read_text(encoding="utf-8")
    start = text.index("py_for() {")
    return text[start:text.index("\n}\n", start) + 3]


@pytest.mark.skipif(SH is None, reason="sh findes ikke")
@pytest.mark.parametrize("script", ["apply-update.sh", "recover.sh"])
def test_helpers_fall_back_to_the_system_python_when_the_venv_is_dead(tmp_path, script):
    good = tmp_path / "good" / "venv" / "bin"
    dead = tmp_path / "dead" / "venv" / "bin"
    good.mkdir(parents=True)
    dead.mkdir(parents=True)
    (good / "python").write_text("#!/bin/sh\nexit 0\n", newline="\n")
    (good / "python").chmod(0o755)
    (dead / "python").write_text("#!/bin/sh\nexit 127\n", newline="\n")           # som et brudt symlink: kan ikke køre
    (dead / "python").chmod(0o755)
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    (sysbin / "python3").write_text("#!/bin/sh\nexit 0\n", newline="\n")
    (sysbin / "python3").chmod(0o755)
    (tmp_path / "f.sh").write_text(_py_for(script), newline="\n")
    env = {**os.environ, "PATH": f"{sysbin.as_posix()}{os.pathsep}{os.environ['PATH']}"}

    def py(d: str) -> str:
        r = subprocess.run([SH, "-c", f'. "{(tmp_path / "f.sh").as_posix()}"; py_for "{(tmp_path / d).as_posix()}"'], capture_output=True, text=True, env=env, timeout=30)
        return r.stdout.strip()
    assert py("good").endswith("good/venv/bin/python")
    assert py("dead").endswith("sysbin/python3")


def test_scada_tool_and_helpers_use_the_fallback_and_stay_valid_shell():
    assert "command -v python3" in (DEPLOY / "scada-tool.sh").read_text(encoding="utf-8")
    assert "py_for \"$APP\"" in (DEPLOY / "apply-update.sh").read_text(encoding="utf-8")
    if SH:
        for name in ("install.sh", "apply-update.sh", "recover.sh", "scada-tool.sh", "tls-renew.sh", "apply-config.sh"):
            assert subprocess.run([SH, "-n", str(DEPLOY / name)], capture_output=True).returncode == 0, name


# ------------------------------------------------------------------ --hw overskriver ikke admins valg (D-20)

def _hw_functions() -> str:
    text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    return text[text.index("# >>> as_scada"):text.index("# <<< as_scada")]


@pytest.mark.skipif(SH is None, reason="sh findes ikke")
@pytest.mark.parametrize("content,admin", [('{"profile": "vm-16", "by": "jan"}', True), ('{"profile": "pi4", "by": "install.sh"}', False),
                                           ('{"profile": "pi4"}', False), ("ikke json", False)])
def test_hw_profile_chosen_by_an_admin_is_kept(tmp_path, content, admin):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "runuser"
    fake.write_text('#!/bin/sh\nshift 3\nexec "$@"\n', newline="\n")
    fake.chmod(0o755)
    (tmp_path / "f.sh").write_text(_hw_functions(), newline="\n")
    hw = tmp_path / "hw.json"
    hw.write_text(content, newline="\n")
    env = {**os.environ, "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ['PATH']}"}
    r = subprocess.run([SH, "-c", f'. "{(tmp_path / "f.sh").as_posix()}"; hw_is_admin_choice "{hw.as_posix()}"'], capture_output=True, text=True, env=env, timeout=30)
    assert (r.returncode == 0) is admin, r.stderr
    missing = subprocess.run([SH, "-c", f'. "{(tmp_path / "f.sh").as_posix()}"; hw_is_admin_choice "{(tmp_path / "nej.json").as_posix()}"'],
                             capture_output=True, text=True, env=env, timeout=30)
    assert missing.returncode != 0                                              # ingen fil: --hw skriver som før


def test_install_checks_the_admin_choice_before_writing_the_profile():
    text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    assert 'if [ -n "$HW" ] && hw_is_admin_choice "$DATA/config/hw.json"; then' in text


# ------------------------------------------------------------------ fornyelse af selvsigneret certifikat (D-22)

RENEW = DEPLOY / "tls-renew.sh"


def _own_cert(tls: Path, days: int, cn="scada.test", o="HypervisionPLC SCADA", san="DNS:scada.test,IP:10.1.1.31"):
    tls.mkdir(parents=True, exist_ok=True)
    subprocess.run([OPENSSL, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(tls / "privkey.pem"),
                    "-out", str(tls / "fullchain.pem"), "-days", str(days), "-subj", f"/CN={cn}/O={o}", "-addext", f"subjectAltName={san}"],
                   check=True, capture_output=True)


def _renew_env(box_):
    tmp, env, tls, lineage, state, _ = box_
    work = tmp / "work"
    return {**env, "WORK": str(work), "CERT_DEPLOY": str(tmp / "cert-deploy.sh")}, tls, state


@needs_tools
def test_an_expiring_own_certificate_is_renewed_with_the_same_names(box):
    from tests.test_letsencrypt import installed_hook
    tmp = box[0]
    installed_hook(tmp)
    env, tls, state = _renew_env(box)
    _own_cert(tls, 5)
    old = (tls / "fullchain.pem").read_bytes()
    r = run(RENEW, env)
    assert r.returncode == 0, r.stdout + r.stderr
    new = (tls / "fullchain.pem").read_bytes()
    assert new != old and (tls / "fullchain.pem.prev").read_bytes() == old
    text = subprocess.run([OPENSSL, "x509", "-in", str(tls / "fullchain.pem"), "-noout", "-subject", "-ext", "subjectAltName", "-checkend", str(400 * 86400)],
                          capture_output=True, text=True)
    assert "scada.test" in text.stdout and "10.1.1.31" in text.stdout and "HypervisionPLC SCADA" in text.stdout
    assert text.returncode == 0                                              # gyldigt mere end 400 dage frem
    assert (tls / "fullchain.pem.selfsigned").read_bytes() == new           # reserven er også det nye
    assert "fornyet" in (state / "tls-renew.log").read_text(encoding="utf-8")
    assert not list((tmp / "work").glob("renew.*"))                         # arbejdsmappen med nøglen ryddes


@needs_tools
def test_a_certificate_with_plenty_of_time_is_left_alone(box):
    from tests.test_letsencrypt import installed_hook
    installed_hook(box[0])
    env, tls, state = _renew_env(box)
    _own_cert(tls, 200)
    before = (tls / "fullchain.pem").read_bytes()
    assert run(RENEW, env).returncode == 0
    assert (tls / "fullchain.pem").read_bytes() == before and not (tls / "fullchain.pem.prev").exists()


@needs_tools
def test_a_certificate_that_is_not_ours_is_never_renewed(box):
    from tests.test_letsencrypt import installed_hook
    installed_hook(box[0])
    env, tls, state = _renew_env(box)
    _own_cert(tls, 2, o="Min egen CA-kunde")                                 # selvsigneret, men ikke fra install.sh
    before = (tls / "fullchain.pem").read_bytes()
    assert run(RENEW, env).returncode == 0 and (tls / "fullchain.pem").read_bytes() == before
    tmp, benv, btls, lineage, bstate, _ = box
    shutil.copy(lineage / "fullchain.pem", tls / "fullchain.pem")            # udstedt af en CA (Let's Encrypt-lignende): udsteder ≠ emne
    shutil.copy(lineage / "privkey.pem", tls / "privkey.pem")
    before = (tls / "fullchain.pem").read_bytes()
    assert run(RENEW, env).returncode == 0 and (tls / "fullchain.pem").read_bytes() == before


@needs_tools
def test_a_rejected_configuration_keeps_the_old_certificate(box):
    from tests.test_letsencrypt import installed_hook
    installed_hook(box[0])
    env, tls, state = _renew_env(box)
    _own_cert(tls, 5)
    before = (tls / "fullchain.pem").read_bytes()
    r = run(RENEW, {**env, "FAKE_NGINX_FAIL": "1"})
    assert r.returncode == 1
    assert (tls / "fullchain.pem").read_bytes() == before                   # nginx -t afviste: det forrige gendannet, ingen lockout
    assert "FEJL" in (state / "tls-renew.log").read_text(encoding="utf-8")


@needs_tools
def test_the_owner_field_must_match_exactly(box):
    from tests.test_letsencrypt import installed_hook
    installed_hook(box[0])
    env, tls, state = _renew_env(box)
    _own_cert(tls, 2, o="Mit HypervisionPLC SCADA Aps")                      # indeholder navnet, men er ikke vores
    before = (tls / "fullchain.pem").read_bytes()
    assert run(RENEW, env).returncode == 0 and (tls / "fullchain.pem").read_bytes() == before


@needs_tools
def test_an_expiring_selfsigned_reserve_is_renewed_while_another_certificate_is_active(box):
    from tests.test_letsencrypt import installed_hook
    tmp, _, _, lineage, _, _ = box
    installed_hook(tmp)
    env, tls, state = _renew_env(box)
    shutil.copy(lineage / "fullchain.pem", tls / "fullchain.pem")            # aktivt: udstedt af en CA (røres ikke)
    shutil.copy(lineage / "privkey.pem", tls / "privkey.pem")
    active = (tls / "fullchain.pem").read_bytes()
    res = tmp / "reserve"
    _own_cert(res, 3)
    shutil.copy(res / "fullchain.pem", tls / "fullchain.pem.selfsigned")
    shutil.copy(res / "privkey.pem", tls / "privkey.pem.selfsigned")
    old = (tls / "fullchain.pem.selfsigned").read_bytes()
    r = run(RENEW, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tls / "fullchain.pem").read_bytes() == active                    # det aktive certifikat og nginx er urørt
    new = (tls / "fullchain.pem.selfsigned").read_bytes()
    assert new != old
    assert subprocess.run([OPENSSL, "x509", "-in", str(tls / "fullchain.pem.selfsigned"), "-noout", "-checkend", str(400 * 86400)],
                          capture_output=True).returncode == 0
    assert not [c for c in (tmp / "calls.log").read_text().splitlines() if "nginx" in c] if (tmp / "calls.log").exists() else True
    assert "Reserven" in (state / "tls-renew.log").read_text(encoding="utf-8")


def test_installation_wires_up_renewal_logrotate_and_journald():
    text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    for needle in ("tls-renew.sh", "hypervisionplc-scada-certrenew.timer", "/etc/logrotate.d/hypervisionplc-scada", "SystemMaxUse"):
        assert needle in text, needle
    assert "/usr/local/lib/hypervisionplc-scada/tls-renew.sh" in (DEPLOY / "hypervisionplc-scada-certrenew.service").read_text(encoding="utf-8")
    assert "Persistent=true" in (DEPLOY / "hypervisionplc-scada-certrenew.timer").read_text(encoding="utf-8")
    rot = (DEPLOY / "logrotate-hypervisionplc-scada").read_text(encoding="utf-8")
    assert "copytruncate" in rot and "rotate 3" in rot and "hypervisionplc-scada-update/*.log" in rot
    assert "SystemMaxUse=200M" in (DEPLOY / "journald-hypervisionplc-scada.conf").read_text(encoding="utf-8")
    assert b"\r" not in (DEPLOY / "tls-renew.sh").read_bytes()
    unit = (DEPLOY / "hypervisionplc-scada-certrenew.service").read_text(encoding="utf-8")
    assert "ProtectSystem=strict" in unit and "NoNewPrivileges=true" in unit and "ReadWritePaths=" in unit      # hærdet som de andre hjælpere
    after_rm = text.split("-e /etc/systemd/journald.conf.d/90-hypervisionplc-scada.conf")[1][:300]
    assert "systemctl restart systemd-journald" in after_rm                                                   # også når vores drop-in fjernes


# ------------------------------------------------------------------ backup og restore i tråd (D-24)

def test_download_and_listing_of_backups_run_off_the_event_loop(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    from app.services.backup import BackupService
    s = Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, frontend_dir=tmp_path / "nope", admin_password="test-admin-pw-1", backup_hours=0)
    seen: dict[str, bool] = {}
    for name in ("export", "list_server_backups", "validate", "save_to_server"):
        orig = getattr(BackupService, name)

        def spy(self, *a, _orig=orig, _name=name, **k):
            try:
                asyncio.get_running_loop()
                seen[_name] = False                          # kørt PÅ event-loopet
            except RuntimeError:
                seen[_name] = True                           # kørt i en tråd (ingen kørende loop)
            return _orig(self, *a, **k)
        monkeypatch.setattr(BackupService, name, spy)
    with TestClient(create_app(s)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pw-1"})
        seen.clear()
        body = c.get("/api/backup")
        assert body.status_code == 200 and c.get("/api/backup/files").status_code == 200
        assert c.post("/api/backup/restore", content=body.content).status_code == 200
    assert seen == {"export": True, "list_server_backups": True, "validate": True, "save_to_server": True}, seen
    assert threading.current_thread() is threading.main_thread()


def test_listing_survives_a_backup_that_disappears_while_listing(tmp_path, monkeypatch):
    from app.services.backup import BackupService
    svc = BackupService.__new__(BackupService)
    svc.backup_dir = tmp_path
    gone = tmp_path / "scada-20260101-000000.json.gz"
    monkeypatch.setattr(svc, "_config_files", lambda: [(gone, "manual")])
    monkeypatch.setattr(svc, "_dr_files", lambda: [])
    assert svc.list_server_backups() == []


def test_poll_ext_zero_is_allowed_but_infinite_is_an_error():
    # 0 er gyldigt i config.py/plc_runtime (eksterne slaver hver cyklus) — det må ikke give exit 78 efter en opdatering
    from app import envcheck
    for value, ok in (("0", True), ("-1", True), ("inf", False), ("nan", False)):
        errors: list[str] = []
        warnings: list[str] = []
        envcheck._check_value("SCADA_POLL_EXT_S", "float", value, errors, warnings)
        assert (not errors) is ok, (value, errors)
