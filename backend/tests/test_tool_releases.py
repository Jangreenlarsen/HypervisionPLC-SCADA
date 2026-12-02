"""Release-mapper og tilbagerulning i `scada-tool` (DRI-1): `update rollback` skifter symlinket til den forrige version og gendanner
databasekopien fra før opdateringen kun, når skemaet er hævet; db-snapshot/db-schema/db-restore til opdateringshjælperen; quick_check."""

import os
import sqlite3
import sys
from pathlib import Path

import pytest

from app import tool
from app.services.health import assess, check_db_integrity
from app.storage.db import SCHEMA_VERSION, Database
from app.storage.db import quick_check as db_quick_check

pytestmark = pytest.mark.skipif(sys.platform == "win32" and not hasattr(os, "symlink"), reason="kræver symlinks")


def release(rel: Path, name: str, version: str, build: str, schema: int = SCHEMA_VERSION, ok: bool = True) -> Path:
    d = rel / name
    (d / "backend" / "app" / "storage").mkdir(parents=True)
    (d / "backend" / "app" / "storage" / "db.py").write_text(f"SCHEMA_VERSION = {schema}   # test\n", encoding="utf-8")
    (d / "venv" / "bin").mkdir(parents=True)
    (d / "version.json").write_text(f'{{"version": "{version}", "build": "{build}"}}', encoding="utf-8")
    if ok:
        (d / ".ok").write_text("", encoding="utf-8")
    return d


def link(path: Path, target: str) -> None:
    os.symlink(target, path, target_is_directory=True)


@pytest.fixture
def box(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "updates").mkdir(parents=True)
    state = tmp_path / "update-state"
    state.mkdir()
    rel = tmp_path / "releases"
    rel.mkdir()
    old = release(rel, "6.29.0-b0473", "6.29.0", "0473")
    new = release(rel, "6.30.0-b0474", "6.30.0", "0474")
    app = tmp_path / "app"
    link(app, str(new))
    link(rel / "previous", old.name)
    envfile = tmp_path / "scada.env"
    envfile.write_text("SCADA_PORT=8123\n", encoding="utf-8")
    monkeypatch.setenv("SCADA_DATA_DIR", str(data))
    monkeypatch.setenv("SCADA_UPDATE_STATE_DIR", str(state))
    monkeypatch.setattr(tool, "APP", app)
    monkeypatch.setattr(tool, "REL", rel)
    monkeypatch.setattr(tool, "ENVFILE", envfile)
    monkeypatch.setattr(tool, "audit", lambda msg: None)
    monkeypatch.setattr(tool, "ASSUME_YES", True)
    monkeypatch.setattr(tool, "is_running", lambda unit: False)
    monkeypatch.setattr(tool, "is_active", lambda unit: False)
    calls: list[list[str]] = []
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (calls.append(list(cmd)), (0, ""))[1])
    waited: list[object] = []
    monkeypatch.setattr(tool, "wait_health", lambda port, seconds, want=None: waited.append(want) or True)
    return {"tmp": tmp_path, "data": data, "state": state, "rel": rel, "app": app, "old": old, "new": new, "calls": calls, "waited": waited}


def make_db(path: Path, users: tuple[str, ...] = ("admin",)) -> None:
    db = Database(path)
    for u in users:
        db.insert_user(u, {"password_hash": "x", "role": "admin"})
    db._conn.close()


def set_schema(path: Path, value: int) -> None:
    con = sqlite3.connect(path)
    con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(value),))
    con.commit()
    con.close()


def users(path: Path) -> set[str]:
    con = sqlite3.connect(path)
    try:
        return {r[0] for r in con.execute("SELECT username FROM users")}
    finally:
        con.close()


def schema(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return int(con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0])
    finally:
        con.close()


def test_rollback_switches_the_symlink_to_previous_and_back_again(box, capsys):
    make_db(box["data"] / "scada.db")
    assert tool.link_name(box["app"]) == "6.30.0-b0474"
    assert tool.main(["--yes", "update", "rollback"]) == 0
    assert tool.link_name(box["app"]) == "6.29.0-b0473"                      # koden OG dens venv: hele release-mappen
    assert tool.link_name(box["rel"] / "previous") == "6.30.0-b0474"         # der kan skiftes frem igen
    assert ["systemctl", "stop", "hypervisionplc-scada"] in box["calls"] and ["systemctl", "start", "hypervisionplc-scada"] in box["calls"]
    assert box["waited"][-1] == ("6.29.0", "0473")                            # health skal melde den forrige version
    assert not list(box["tmp"].glob("*.lnk"))
    assert tool.main(["--yes", "update", "rollback"]) == 0
    assert tool.link_name(box["app"]) == "6.30.0-b0474"


def test_rollback_refuses_while_the_helper_runs_and_without_a_usable_previous(box, monkeypatch, capsys):
    monkeypatch.setattr(tool, "is_running", lambda unit: True)
    assert tool.main(["--yes", "update", "rollback"]) == 1
    assert tool.link_name(box["app"]) == "6.30.0-b0474" and not box["calls"]
    monkeypatch.setattr(tool, "is_running", lambda unit: False)
    os.unlink(box["rel"] / "previous")
    assert tool.main(["--yes", "update", "rollback"]) == 1                    # ingen forrige version
    link(box["rel"] / "previous", "../uden-for")                              # peger ud af release-mappen: ignoreres
    assert tool.main(["--yes", "update", "rollback"]) == 1
    os.unlink(box["rel"] / "previous")
    link(box["rel"] / "previous", "6.29.0-b0473")
    (box["old"] / "venv" / "bin").rmdir()
    (box["old"] / "venv").rmdir()
    assert tool.main(["--yes", "update", "rollback"]) == 1                    # ufuldstændig: intet ændret
    assert tool.link_name(box["app"]) == "6.30.0-b0474" and not box["calls"]


def _after_update(box, capsys) -> Path:
    """Som opdateringshjælperen efter en vellykket opdatering: kopi fra før skiftet + tilstand, og data fra efter opdateringen."""
    dbp = box["data"] / "scada.db"
    make_db(dbp)
    assert tool.main(["update", "db-snapshot", str(box["state"] / tool.LAST_DB)]) == 0
    assert f"schema_version={SCHEMA_VERSION}" in capsys.readouterr().out
    (box["state"] / tool.LAST_STATE).write_text(f"FROM_REL=6.29.0-b0473\nPREV_REL=\nDB_COPY=1\nDB_SCHEMA={SCHEMA_VERSION}\nTS=1\n",
                                                encoding="utf-8")
    db = Database(dbp)
    db.insert_user("efter", {"password_hash": "x", "role": "operator"})
    db._conn.close()
    return dbp


def test_rollback_keeps_the_database_when_the_schema_is_unchanged(box, capsys):
    dbp = _after_update(box, capsys)
    assert tool.main(["--yes", "update", "rollback"]) == 0
    assert users(dbp) == {"admin", "efter"}                                       # ingen tab af data fra efter opdateringen
    # tilstand og kopi er brugt op: et senere skift frem og tilbage kan aldrig lægge den gamle kopi tilbage
    assert not (box["state"] / tool.LAST_STATE).exists() and not (box["state"] / tool.LAST_DB).exists()


def test_rollback_restores_the_database_copy_when_the_schema_was_raised(box, capsys):
    dbp = _after_update(box, capsys)
    set_schema(dbp, SCHEMA_VERSION + 5)                                           # den nye version har migreret
    assert tool.main(["--yes", "update", "rollback"]) == 0
    assert users(dbp) == {"admin"} and schema(dbp) == SCHEMA_VERSION
    assert list((box["data"] / "backups").glob("scada-before-rollback-*.db"))     # den nuværende er gemt først
    assert "gendannes" in capsys.readouterr().out
    assert not (box["state"] / tool.LAST_STATE).exists() and not (box["state"] / tool.LAST_DB).exists()
    # frem igen og tilbage igen: ingen kopi længere → advarsel, databasen røres ikke
    assert tool.main(["--yes", "update", "rollback"]) == 0
    db = Database(dbp)
    db.insert_user("senere", {"password_hash": "x", "role": "operator"})
    db._conn.close()
    set_schema(dbp, SCHEMA_VERSION + 5)
    assert tool.main(["--yes", "update", "rollback"]) == 0
    assert "senere" in users(dbp) and "ingen kopi" in capsys.readouterr().out


def test_a_failed_database_restore_switches_nothing_and_keeps_the_copy(box, capsys, monkeypatch):
    dbp = _after_update(box, capsys)
    set_schema(dbp, SCHEMA_VERSION + 5)
    (box["state"] / tool.LAST_DB).write_bytes(b"ikke en database" * 100)          # kopien er beskadiget
    assert tool.main(["--yes", "update", "rollback"]) == 1
    assert tool.link_name(box["app"]) == "6.30.0-b0474" and schema(dbp) == SCHEMA_VERSION + 5
    assert (box["state"] / tool.LAST_DB).exists() and (box["state"] / tool.LAST_STATE).exists()
    assert ["systemctl", "start", "hypervisionplc-scada"] in box["calls"]           # tjenesten startes igen


def test_rollback_without_a_matching_copy_warns_and_keeps_the_database(box, capsys):
    dbp = box["data"] / "scada.db"
    make_db(dbp)
    set_schema(dbp, SCHEMA_VERSION + 1)                                          # nyere end den forrige versions kode kender
    assert tool.main(["--yes", "update", "rollback"]) == 0
    out = capsys.readouterr().out
    assert "ADVARSEL" in out and "ingen kopi" in out
    assert schema(dbp) == SCHEMA_VERSION + 1


def test_db_snapshot_schema_and_restore_for_the_helper(box, capsys, monkeypatch):
    dbp = box["data"] / "scada.db"
    assert tool.main(["update", "db-snapshot", str(box["state"] / "kopi.sqlite")]) == tool.NO_DATABASE   # ingen database endnu
    make_db(dbp)
    assert tool.main(["update", "db-snapshot", str(box["state"] / "kopi.sqlite")]) == 0
    assert not list(box["state"].glob("*.part")) and not (box["state"] / "kopi.sqlite-wal").exists()
    set_schema(dbp, 77)
    capsys.readouterr()
    assert tool.main(["update", "db-schema"]) == 0
    assert capsys.readouterr().out.strip() == "schema_version=77"
    monkeypatch.setattr(tool, "is_active", lambda unit: True)
    assert tool.main(["--yes", "update", "db-restore", str(box["state"] / "kopi.sqlite")]) == 1   # tjenesten kører: urørt
    assert schema(dbp) == 77
    monkeypatch.setattr(tool, "is_active", lambda unit: False)
    assert tool.main(["--yes", "update", "db-restore", str(box["state"] / "kopi.sqlite")]) == 0
    assert schema(dbp) == SCHEMA_VERSION
    (box["state"] / "skadet.sqlite").write_bytes(b"ikke en database" * 100)
    assert tool.main(["--yes", "update", "db-restore", str(box["state"] / "skadet.sqlite")]) == 1
    assert schema(dbp) == SCHEMA_VERSION and not list(box["data"].glob("*.restore.tmp"))


def test_state_file_fields_are_validated(box):
    (box["state"] / "s").write_text("FROM_REL=../../etc\nPREV_REL=6.28.0-b0470\nDB_COPY=ja\nDB_SCHEMA=23\nANDET=x\n", encoding="utf-8")
    assert tool.read_state(box["state"] / "s") == {"PREV_REL": "6.28.0-b0470", "DB_SCHEMA": "23"}
    assert tool.read_state(box["state"] / "findes-ikke") == {}


def test_status_lists_the_releases(box, capsys):
    (box["new"] / ".ok").unlink()
    tool.say_releases()
    out = capsys.readouterr().out
    assert "6.30.0-b0474" in out and "aktuel" in out and "IKKE godkendt" in out
    assert "6.29.0-b0473" in out and "forrige" in out and "godkendt 2" in out


@pytest.mark.parametrize("name,valid", [("6.30.0-b0474", True), ("6.30.0.1-b0474", True), ("6.30.0-b0474.r2", True),
                                        ("6.30-b0474", False), ("6.30.0-b0474/../x", False), ("previous", False), ("", False),
                                        ("6.30.0-b0474\n", False)])
def test_release_names(name, valid):
    assert bool(tool.RELEASE_NAME.fullmatch(name)) is valid


def test_a_release_name_with_a_trailing_newline_is_refused(box):
    # `$` i et regex godtager et afsluttende linjeskift — derfor fullmatch overalt
    (box["state"] / "s").write_text("FROM_REL=6.29.0-b0473\n\nDB_SCHEMA=23\n", encoding="utf-8")
    assert tool.read_state(box["state"] / "s")["FROM_REL"] == "6.29.0-b0473"
    assert tool.STATE_FIELDS["DB_SCHEMA"].fullmatch("23\n") is None


def test_quick_check_failure_is_reported_on_status(tmp_path, caplog, monkeypatch):
    good = tmp_path / "scada.db"
    Database(good).close()
    assert db_quick_check(good) == "ok"
    assert check_db_integrity(good)["ok"] is True
    garbage = tmp_path / "skadet.db"
    garbage.write_bytes(b"ikke en database" * 1000)                            # sqlite kaster
    from app.storage import db as dbmod
    damaged = "*** in database main *** Page 7: btreeInitPage() returns error code 11"
    for path, fake in ((garbage, None), (good, damaged)):
        if fake is not None:
            monkeypatch.setattr(dbmod, "quick_check", lambda p, msg=fake: msg)  # quick_check finder en skade
        with caplog.at_level("CRITICAL"):
            res = check_db_integrity(path)
        assert res["ok"] is False and res["detail"]
        assert any(r.levelname == "CRITICAL" and "BESKADIGET" in r.getMessage() for r in caplog.records)
        probs = assess({"db_integrity": res})["problems"]
        assert [p["code"] for p in probs] == ["db_integrity"] and probs[0]["level"] == "error"
        assert "gendan en backup" in probs[0]["message"]
        caplog.clear()
    assert assess({"db_integrity": {"ok": True, "detail": ""}})["problems"] == []
    assert assess({"db_integrity": None})["problems"] == []                    # endnu ikke tjekket


def test_quick_check_runs_after_startup_and_an_unopenable_database_is_logged(tmp_path, caplog):
    import time as _time
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    s = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password="Hemmelig-kode-12345", backup_hours=0)
    with TestClient(create_app(s)) as c:
        assert c.get("/api/health").status_code == 200
        end = _time.time() + 10
        while c.app.state.db_integrity is None and _time.time() < end:
            _time.sleep(0.05)
        assert c.app.state.db_integrity["ok"] is True
    quiet = tmp_path / "uden-runtimes"
    quiet.mkdir()
    s0 = Settings(data_dir=quiet, frontend_dir=tmp_path / "nope", admin_password="Hemmelig-kode-12345", backup_hours=0,
                  start_runtimes=False)
    with TestClient(create_app(s0)) as c:
        _time.sleep(0.3)
        assert c.app.state.db_integrity is None                      # ingen tråd, når baggrundsopgaverne ikke startes
    bad = tmp_path / "andet"
    bad.mkdir()
    (bad / "scada.db").write_bytes(b"ikke en database" * 1000)
    s2 = Settings(data_dir=bad, frontend_dir=tmp_path / "nope", admin_password="Hemmelig-kode-12345", backup_hours=0,
                  start_runtimes=False)
    with caplog.at_level("CRITICAL"), pytest.raises(sqlite3.DatabaseError):
        with TestClient(create_app(s2)):
            pass
    assert any("KAN IKKE ÅBNES" in r.getMessage() for r in caplog.records)


def test_quick_check_that_cannot_run_is_a_warning_not_damage(tmp_path, caplog, monkeypatch):
    from app.storage import db as dbmod

    def locked(_p):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(dbmod, "quick_check", locked)
    with caplog.at_level("WARNING"):
        res = check_db_integrity(tmp_path / "scada.db")
    assert res["ok"] is None and "locked" in res["detail"]
    assert not any(r.levelname == "CRITICAL" for r in caplog.records)
    (p,) = assess({"db_integrity": res})["problems"]
    assert p["level"] == "warn" and p["code"] == "db_integrity" and "kunne ikke kontrolleres" in p["message"]


def test_rollback_is_refused_while_an_interrupted_update_waits_for_recovery(box, capsys):
    make_db(box["data"] / "scada.db")
    (box["state"] / "update.state").write_text("FROM_REL=6.29.0-b0473\nTS=1\n", encoding="utf-8")
    assert tool.main(["--yes", "update", "rollback"]) == 1
    assert "recover.sh" in capsys.readouterr().out
    assert tool.link_name(box["app"]) == "6.30.0-b0474" and not box["calls"]


def test_maint_status_lists_database_copies_from_interrupted_updates(tmp_path):
    from app import maint
    from app.config import Settings
    data = tmp_path / "data"
    data.mkdir()
    upd = tmp_path / "upd"
    upd.mkdir()
    (upd / "interrupted-update-20261201-120000.db").write_bytes(b"x" * 10)
    (upd / "failed-restore-20261201-120000.db").write_bytes(b"x" * 10)
    (upd / "status.json").write_text("{}", encoding="utf-8")
    lines: list[str] = []
    m = maint.Maint(Settings(data_dir=data, update_state_dir=upd, net_state_dir=tmp_path / "net", admin_password="x"),
                    execute=False, out=lines.append, use_service=False)
    assert [p.name for p in m.update_db_copies()] == ["failed-restore-20261201-120000.db", "interrupted-update-20261201-120000.db"]
    m.status()
    assert sum("afbrudt opdatering" in ln for ln in lines) == 2
