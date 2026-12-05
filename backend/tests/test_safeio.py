"""SIK-2 (fund S-03): scada-tool og scada-maint kører som root i tjenestens datamappe og må ikke følge symlinks eller hardlinks.

Symlink-testene springes over, hvis symlinks ikke kan oprettes (Windows uden rettigheder); de er kørt i WSL/Linux (se rapporten)."""

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from app import maint, safeio, tool
from app.config import Settings
from app.safeio import SafeDir, UnsafePath, read_nofollow, refuse_symlinks
from tests.test_tool import env, make_db  # noqa: F401  (fixture + hjælper)


def symlink(link: Path, target: Path, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks kan ikke oprettes her (kræver rettigheder) — testet i WSL")


@pytest.fixture
def outside(tmp_path):
    """En fil UDEN FOR datamappen, som et symlink peger på — den må aldrig ændres."""
    f = tmp_path / "udenfor" / "vigtig.txt"
    f.parent.mkdir()
    f.write_text("original", encoding="utf-8")
    return f


# ------------------------------------------------------------------ safeio

def test_write_atomic_replaces_a_symlink_instead_of_following_it(tmp_path, outside):
    d = tmp_path / "d"
    d.mkdir()
    symlink(d / "status.json", outside)
    with SafeDir(d) as sd:
        sd.write_atomic("status.json", b'{"ok": 1}', 0o644)
    assert outside.read_text(encoding="utf-8") == "original"
    assert not (d / "status.json").is_symlink() and json.loads((d / "status.json").read_text()) == {"ok": 1}


def test_a_preplanted_temp_name_is_not_followed(tmp_path, outside):
    d = tmp_path / "d"
    d.mkdir()
    symlink(d / f".status.json.{os.getpid()}.tmp", outside)          # det forudsigelige tmp-navn
    with SafeDir(d) as sd:
        sd.write_atomic("status.json", b"x", 0o644)
    assert outside.read_text(encoding="utf-8") == "original" and (d / "status.json").read_bytes() == b"x"


def test_create_removes_an_existing_symlink_and_makes_a_new_file(tmp_path, outside):
    d = tmp_path / "d"
    d.mkdir()
    symlink(d / "ny.db", outside)
    with SafeDir(d) as sd:
        sd.write_new("ny.db", b"data", 0o600)
    assert outside.read_text(encoding="utf-8") == "original" and (d / "ny.db").read_bytes() == b"data"


def test_chown_existing_and_truncate_refuse_symlinks_and_hardlinks(tmp_path, outside):
    d = tmp_path / "d"
    d.mkdir()
    symlink(d / "scada.db-wal", outside)
    with SafeDir(d) as sd:
        with pytest.raises(UnsafePath):
            sd.chown_existing("scada.db-wal", (os.getuid() if hasattr(os, "getuid") else 0, 0))
        with pytest.raises(UnsafePath):
            sd.truncate("scada.db-wal")
        sd.chown_existing("findes-ikke", (0, 0))                       # manglende fil: intet sker
    assert outside.read_text(encoding="utf-8") == "original"
    try:
        os.link(outside, d / "hard.log")
    except (OSError, NotImplementedError):
        return
    with SafeDir(d) as sd, pytest.raises(UnsafePath):
        sd.truncate("hard.log")
    assert outside.read_text(encoding="utf-8") == "original"


def test_a_directory_that_is_a_symlink_is_refused_unless_trusted(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    symlink(link, real, directory=True)
    with pytest.raises(UnsafePath):
        SafeDir(link)
    with SafeDir(link, trusted=True) as sd:           # fx en flyttet datamappe valgt af administratoren
        sd.write_new("a.txt", b"a")
    assert (real / "a.txt").read_bytes() == b"a"


def test_names_with_path_parts_are_refused(tmp_path):
    with SafeDir(tmp_path) as sd:
        for bad in ("../x", "a/b", "", "..", "a\\b"):
            with pytest.raises(UnsafePath):
                sd.write_new(bad, b"x")


def test_read_nofollow_and_refuse_symlinks(tmp_path, outside):
    symlink(tmp_path / "l.json", outside)
    with pytest.raises(OSError):
        read_nofollow(tmp_path / "l.json")
    with pytest.raises(UnsafePath):
        refuse_symlinks(tmp_path / "l.json")
    refuse_symlinks(tmp_path / "findes-ikke")
    assert read_nofollow(outside) == b"original"


# ------------------------------------------------------------------ scada-tool

def test_tool_writes_status_without_following_a_symlink(env, outside):
    d = env / "data" / "updates"
    symlink(d / "status.json", outside)
    tool.write_json(d / "status.json", {"state": "failed", "ts": 1}, like=d)
    assert outside.read_text(encoding="utf-8") == "original"
    assert json.loads((d / "status.json").read_text())["state"] == "failed"


def test_tool_backup_does_not_follow_a_planted_symlink_with_the_backup_name(env, monkeypatch, outside):
    make_db(env)
    fixed = "20260101-000000"
    monkeypatch.setattr(tool.time, "strftime", lambda fmt: fixed)
    backups = env / "data" / "backups"
    backups.mkdir()
    symlink(backups / f"scada-cli-{fixed}.db", outside)
    dest = tool._backup_db(tool.settings(), "cli")
    assert outside.read_text(encoding="utf-8") == "original"
    assert not dest.is_symlink() and sqlite3.connect(dest).execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_tool_backup_refuses_a_symlinked_backups_directory(env, outside):
    make_db(env)
    elsewhere = env / "andetsteds"
    elsewhere.mkdir()
    symlink(env / "data" / "backups", elsewhere, directory=True)
    with pytest.raises(UnsafePath):
        tool._backup_db(tool.settings(), "cli")
    assert not list(elsewhere.iterdir())


def closed_db(env):
    """En databasefil uden -wal/-shm (forbindelsen lukket), så testen selv kan lægge et symlink med det navn."""
    db = make_db(env)
    db._conn.close()
    for ext in ("-wal", "-shm"):
        (env / "data" / f"scada.db{ext}").unlink(missing_ok=True)


def test_tool_refuses_to_open_a_database_with_a_symlinked_wal(env, outside):
    closed_db(env)
    symlink(env / "data" / "scada.db-wal", outside)
    with pytest.raises(UnsafePath):
        tool._backup_db(tool.settings(), "cli")
    assert outside.read_text(encoding="utf-8") == "original"


def test_fix_owner_skips_a_symlinked_wal_and_warns(env, outside, capsys):
    closed_db(env)
    symlink(env / "data" / "scada.db-shm", outside)
    tool.fix_owner(tool.settings())
    assert "scada.db-shm" in capsys.readouterr().out and outside.read_text(encoding="utf-8") == "original"


def test_tool_update_reset_does_not_follow_symlinks_in_the_updates_directory(env, outside):
    d = env / "data" / "updates"
    symlink(d / "apply.request", outside)
    assert tool.main(["--yes", "update", "reset"]) == 0
    assert outside.read_text(encoding="utf-8") == "original" and not (d / "apply.request").exists() and not (d / "apply.request").is_symlink()


def test_tool_update_reset_refuses_a_symlinked_updates_directory(env, outside):
    elsewhere = env / "andetsteds"
    elsewhere.mkdir()
    (elsewhere / "apply.request").write_text("x", encoding="utf-8")
    (env / "data" / "updates").rmdir()
    symlink(env / "data" / "updates", elsewhere, directory=True)
    assert tool.main(["--yes", "update", "reset"]) == 1
    assert (elsewhere / "apply.request").exists()


def test_tool_update_apply_does_not_follow_a_planted_staged_tar(env, monkeypatch, outside):
    from tests.test_tool import package
    make_db(env)
    d = env / "data" / "updates"
    (d / "enabled").write_text("", encoding="utf-8")
    symlink(d / "staged.tar", outside)
    symlink(d / "apply.request", outside)
    pkg = package(env / "pkg.tar", "5.1.0", "0101")
    from tests import sigkeys
    (env / "pkg.tar.sig").write_text(sigkeys.ota_signature(pkg), encoding="ascii")     # SIK-4
    symlink(d / "staged.tar.sig", outside)

    def helper(_seconds):
        (d / "status.json").write_text(json.dumps({"state": "done", "message": "ok", "ts": time.time() + 1}), encoding="utf-8")
    monkeypatch.setattr(tool.time, "sleep", helper)
    assert tool.main(["--yes", "update", "apply", str(pkg)]) == 0
    assert outside.read_text(encoding="utf-8") == "original"
    assert (d / "staged.tar").read_bytes() == pkg.read_bytes() and "VERSION=5.1.0" in (d / "apply.request").read_text(encoding="utf-8")


def test_tool_restore_does_not_follow_a_planted_tmp_or_wal(env, monkeypatch, outside):
    db = make_db(env)
    assert tool.main(["backup", "create"]) == 0
    made = next((env / "data" / "backups").glob("scada-cli-*.db"))
    db._conn.close()
    symlink(env / "data" / "scada.db.restore.tmp", outside)
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (0, ""))
    monkeypatch.setattr(tool, "wait_health", lambda port, seconds, want=None: True)
    assert tool.main(["--yes", "backup", "restore", str(made)]) == 0
    assert outside.read_text(encoding="utf-8") == "original" and not (env / "data" / "scada.db.restore.tmp").exists()


def test_tool_status_does_not_print_the_content_of_a_symlinked_status_file(env, outside, capsys):
    outside.write_text(json.dumps({"state": "done", "message": "HEMMELIGT"}), encoding="utf-8")
    symlink(env / "data" / "updates" / "status.json", outside)
    assert tool.main(["update", "status"]) == 0
    assert "HEMMELIGT" not in capsys.readouterr().out


# ------------------------------------------------------------------ scada-maint

@pytest.fixture
def mt(tmp_path):
    data = tmp_path / "data"
    (data / "updates").mkdir(parents=True)
    (data / "backups").mkdir()
    s = Settings(data_dir=data, net_state_dir=tmp_path / "net", update_state_dir=tmp_path / "upd", admin_password="x")
    return maint.Maint(s, execute=True, out=lambda *_: None, use_service=False), data


def test_maint_logs_do_not_truncate_a_symlinked_log(mt, outside):
    m, data = mt
    symlink(data / "updates" / "evil.log", outside)
    (data / "updates" / "update.log").write_text("linje\n" * 10, encoding="utf-8")
    m.logs()
    assert outside.read_text(encoding="utf-8") == "original"
    assert (data / "updates" / "update.log").read_text(encoding="utf-8") == ""


def test_maint_includes_the_root_owned_update_log_directory(mt):
    m, _ = mt
    m.s.update_state_dir.mkdir()
    (m.s.update_state_dir / "update.log").write_text("x" * 50, encoding="utf-8")
    assert m.logs() >= 50 and (m.s.update_state_dir / "update.log").read_text(encoding="utf-8") == ""


def test_maint_backups_refuses_a_symlinked_backups_directory(mt, tmp_path):
    m, data = mt
    elsewhere = tmp_path / "andetsteds"
    elsewhere.mkdir()
    for i in range(4):
        (elsewhere / f"scada-{i}.json").write_text("x", encoding="utf-8")
    (data / "backups").rmdir()
    symlink(data / "backups", elsewhere, directory=True)
    m.backups(keep=1)
    assert len(list(elsewhere.iterdir())) == 4


def test_maint_refuses_a_database_with_a_symlinked_journal(mt, outside):
    m, data = mt
    con = sqlite3.connect(data / "scada.db")
    con.execute("CREATE TABLE audit (ts REAL)")
    con.execute("CREATE TABLE alarm_events (ts REAL)")
    con.commit()
    con.close()
    symlink(data / "scada.db-journal", outside)
    with pytest.raises(SystemExit):
        m.history(90, 90)
    assert outside.read_text(encoding="utf-8") == "original"


def test_maint_trends_reset_archive_does_not_follow_a_planted_name(mt, tmp_path, monkeypatch, outside):
    m, data = mt
    m.trend_path.write_bytes(b"trend-data")
    arch = tmp_path / "arkiv"
    arch.mkdir()
    monkeypatch.setattr(maint.time, "strftime", lambda fmt: "20260101-000000")
    symlink(arch / "trends-20260101-000000.db.gz", outside)
    m.trends_reset(arch)
    assert outside.read_text(encoding="utf-8") == "original"
    assert not (arch / "trends-20260101-000000.db.gz").is_symlink() and (arch / "trends-20260101-000000.db.gz").stat().st_size > 0


def test_dir_fd_operations_are_really_used_on_posix():
    """Reviewer: `os.replace in os.supports_dir_fd` er altid False, så alt kørte i den sti-baserede reserve (TOCTOU)."""
    from app import safeio
    if os.name == "posix":
        assert safeio._DIRFD is True


def test_a_directory_swapped_for_a_symlink_after_opening_is_not_followed(tmp_path, outside):
    """Med dir_fd skriver root i den ÅBNEDE mappe, selv om stien bagefter byttes ud med et symlink."""
    from app import safeio
    if not safeio._DIRFD:
        pytest.skip("kræver dir_fd (Linux)")
    d = tmp_path / "d"
    d.mkdir()
    moved = tmp_path / "flyttet"
    with SafeDir(d) as sd:
        d.rename(moved)
        symlink(d, outside.parent, directory=True)      # stien peger nu et andet sted hen
        sd.write_atomic("status.json", b"x", 0o644)
    assert (moved / "status.json").read_bytes() == b"x" and not (outside.parent / "status.json").exists()


def test_drop_privileges_switches_to_the_data_owner_and_always_restores_root(tmp_path, monkeypatch):
    """Som root køres SQLite-trinnene som datamappens ejer (tjenestens bruger) og root genetableres, også ved fejl."""
    from app import safeio
    calls = []
    st = os.stat(tmp_path)
    fake = type("S", (), {"st_uid": 997, "st_gid": 996})()
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "getgroups", lambda: [0, 5], raising=False)
    monkeypatch.setattr(os, "setgroups", lambda g: calls.append(("groups", list(g))), raising=False)
    monkeypatch.setattr(os, "setegid", lambda g: calls.append(("egid", g)), raising=False)
    monkeypatch.setattr(os, "seteuid", lambda u: calls.append(("euid", u)), raising=False)
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: fake)
    with safeio.drop_privileges(tmp_path):
        assert calls == [("groups", [996]), ("egid", 996), ("euid", 997)]
    assert calls[3:] == [("euid", 0), ("egid", 0), ("groups", [0, 5])]
    calls.clear()
    with pytest.raises(RuntimeError):
        with safeio.drop_privileges(tmp_path):
            raise RuntimeError("fejl")
    assert calls[-3:] == [("euid", 0), ("egid", 0), ("groups", [0, 5])]
    # ejes mappen af root, eller er vi ikke root: ingen ændring
    calls.clear()
    fake.st_uid = 0
    with safeio.drop_privileges(tmp_path):
        pass
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    with safeio.drop_privileges(tmp_path):
        pass
    assert calls == []
    assert st  # (os.stat blev kun erstattet midlertidigt)


def test_a_partial_privilege_switch_is_restored(tmp_path, monkeypatch):
    from app import safeio
    calls = []
    fake = type("S", (), {"st_uid": 997, "st_gid": 996})()
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "getgroups", lambda: [0], raising=False)
    monkeypatch.setattr(os, "setgroups", lambda g: calls.append(("groups", list(g))), raising=False)
    monkeypatch.setattr(os, "setegid", lambda g: calls.append(("egid", g)), raising=False)

    def fail(_u):
        raise PermissionError("seteuid")
    monkeypatch.setattr(os, "seteuid", lambda u: fail(u) if u == 997 else calls.append(("euid", u)), raising=False)
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: fake)
    with pytest.raises(PermissionError):
        with safeio.drop_privileges(tmp_path):
            raise AssertionError("må ikke nås")
    assert calls[-3:] == [("euid", 0), ("egid", 0), ("groups", [0])]


def test_tool_main_gives_a_clean_message_instead_of_a_traceback_for_unsafe_paths(env, outside, capsys):
    make_db(env)
    elsewhere = env / "andetsteds"
    elsewhere.mkdir()
    symlink(env / "data" / "backups", elsewhere, directory=True)
    assert tool.main(["backup", "create"]) == 1
    out = capsys.readouterr().out
    assert "Afvist af sikkerhedshensyn" in out and "Traceback" not in out


# ------------------------------------------------------------------ restore: TOCTOU og at tjenesten altid startes igen

def _commands(monkeypatch):
    seen = []
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (seen.append(list(cmd)) or (0, "")))
    monkeypatch.setattr(tool, "wait_health", lambda port, seconds, want=None: True)
    return seen


def _users(env):
    from app.storage.db import Database
    d = Database(env / "data" / "scada.db")
    names = {u["username"] for u in d.list_users()}
    d._conn.close()
    return names


def test_restore_copies_from_an_open_file_so_a_swap_during_the_question_changes_nothing(env, monkeypatch, outside):
    db = make_db(env)
    assert tool.main(["backup", "create"]) == 0
    made = next((env / "data" / "backups").glob("scada-cli-*.db"))
    db.insert_user("senere", {"password_hash": auth_hash(), "role": "operator"})
    db._conn.close()
    _commands(monkeypatch)
    outside.write_bytes(b"IKKE EN DATABASE - hemmelig")

    def swap_then_yes(_question):
        made.unlink()
        symlink(made, outside)             # backupfilen byttes ud med et symlink, mens der spørges
        return True
    monkeypatch.setattr(tool, "confirm", swap_then_yes)
    assert tool.main(["backup", "restore", str(made)]) == 0
    assert _users(env) == {"admin"}                                   # gendannet fra KOPIEN, taget før spørgsmålet
    assert outside.read_bytes() == b"IKKE EN DATABASE - hemmelig"
    assert not (env / "data" / "scada.db.restore.tmp").exists()


def test_restore_refuses_a_symlinked_backup_in_the_data_directory(env, monkeypatch, outside, capsys):
    closed_db(env)
    outside.write_bytes(b"hemmelig")
    (env / "data" / "backups").mkdir()
    link = env / "data" / "backups" / "x.db"
    symlink(link, outside)
    seen = _commands(monkeypatch)
    assert tool.main(["--yes", "backup", "restore", str(link)]) == 1
    assert "kan ikke åbnes" in capsys.readouterr().out and not any("stop" in c for c in seen)
    assert outside.read_bytes() == b"hemmelig" and not (env / "data" / "scada.db.restore.tmp").exists()


def test_restore_from_a_corrupt_copy_leaves_nothing_behind_and_never_stops_the_service(env, monkeypatch, capsys):
    closed_db(env)
    bad = env / "data" / "backups" / "daarlig.db"
    bad.parent.mkdir(exist_ok=True)
    bad.write_bytes(b"ikke en sqlite-database" * 50)
    seen = _commands(monkeypatch)
    assert tool.main(["--yes", "backup", "restore", str(bad)]) == 1
    assert not any("stop" in c for c in seen) and not (env / "data" / "scada.db.restore.tmp").exists()


def test_the_service_is_started_again_when_the_backup_before_restore_fails(env, monkeypatch, capsys):
    db = make_db(env)
    assert tool.main(["backup", "create"]) == 0
    made = next((env / "data" / "backups").glob("scada-cli-*.db"))
    db._conn.close()
    seen = _commands(monkeypatch)

    def boom(*_a, **_k):
        raise OSError("disken er fuld")
    monkeypatch.setattr(tool, "_backup_db", boom)
    assert tool.main(["--yes", "backup", "restore", str(made)]) == 1
    cmds = [c[1] for c in seen if c[0] == "systemctl"]
    assert cmds == ["stop", "start"]                                  # stoppet, og startet igen
    out = capsys.readouterr().out
    assert "disken er fuld" in out and "Starter tjenesten igen" in out
    assert not (env / "data" / "scada.db.restore.tmp").exists() and _users(env) == {"admin"}


def test_the_service_is_started_again_when_a_rollback_fails_midway(env, monkeypatch, capsys):
    # release-mapper (DRI-1): symlinket kan ikke skiftes → tjenesten startes igen på den nuværende version
    rel = env / "releases"
    for name, ver in (("4.0.0-b0001", "4.0.0"), ("5.0.0-b0100", "5.0.0")):
        (rel / name / "backend").mkdir(parents=True)
        (rel / name / "venv").mkdir()
        (rel / name / "version.json").write_text(f'{{"version": "{ver}", "build": "{name[-4:]}"}}', encoding="utf-8")
    app_link = env / "app"
    (app_link / "version.json").unlink()
    app_link.rmdir()
    symlink(app_link, rel / "5.0.0-b0100", directory=True)
    symlink(rel / "previous", Path("4.0.0-b0001"), directory=True)
    monkeypatch.setattr(tool, "REL", rel)
    seen = _commands(monkeypatch)

    def boom(*_a, **_k):
        raise OSError("skrivebeskyttet")
    monkeypatch.setattr(tool, "switch_link", boom)
    assert tool.main(["--yes", "update", "rollback"]) == 1
    assert [c[1] for c in seen if c[0] == "systemctl"] == ["stop", "start"]
    assert "Symlinket kunne ikke skiftes" in capsys.readouterr().out
    assert tool.link_name(app_link) == "5.0.0-b0100"


def auth_hash() -> str:
    from app.services.auth import hash_password
    return hash_password("Hemmelig-12345")


def test_in_datadir_handles_a_symlinked_data_directory(tmp_path):
    real = tmp_path / "rigtig"
    (real / "backups").mkdir(parents=True)
    link = tmp_path / "link"
    symlink(link, real, directory=True)
    assert tool._in_datadir(real / "backups" / "x.db", link)
    assert tool._in_datadir(link / "backups" / "x.db", real)
    assert not tool._in_datadir(tmp_path / "andet" / "x.db", real)


# ---- replace: kun Windows prøver igen ved PermissionError (virusscanner/indeksering); Linux er ét os.replace

def _flaky_replace(fails: int):
    calls = []

    def fake(src, dst):
        calls.append((src, dst))
        if len(calls) <= fails:
            raise PermissionError(5, "Access is denied")
    return fake, calls


def test_replace_retries_permission_error_on_windows(monkeypatch):
    fake, calls = _flaky_replace(2)
    monkeypatch.setattr(safeio, "_WINDOWS", True)
    monkeypatch.setattr(safeio.os, "replace", fake)
    monkeypatch.setattr(safeio.time, "sleep", lambda s: None)
    safeio.replace("a", "b")
    assert len(calls) == 3


def test_replace_gives_up_on_windows_after_the_last_try(monkeypatch):
    fake, calls = _flaky_replace(99)
    monkeypatch.setattr(safeio, "_WINDOWS", True)
    monkeypatch.setattr(safeio.os, "replace", fake)
    monkeypatch.setattr(safeio.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        safeio.replace("a", "b")
    assert len(calls) == 7


def test_replace_does_not_retry_on_linux(monkeypatch):
    fake, calls = _flaky_replace(1)
    monkeypatch.setattr(safeio, "_WINDOWS", False)
    monkeypatch.setattr(safeio.os, "replace", fake)
    with pytest.raises(PermissionError):
        safeio.replace("a", "b")
    assert len(calls) == 1
