"""QA-3: opgradering af en gammel database (schema v14, v20, v23) til det nuværende skema.

Skemaerne i tests/fixtures/schema_v*.sql er genereret fra den historiske `db.py` (git: 857321a = v14, a36ffc9 = v20, abf50b4 = v23);
de indeholder kun tabeller og indekser. Testen fylder dem med data, åbner filen med den nuværende `Database` og kontrollerer, at
INTET i de gamle kolonner er ændret eller tabt, at nye kolonner/tabeller er kommet til, og at schema_version er SCHEMA_VERSION
(konstanten — aldrig et tal, så testen følger nye skemabump).
"""

import sqlite3
from pathlib import Path

import pytest

from app.storage import db as dbmod
from app.storage.db import Database, SCHEMA_VERSION, SchemaTooNew, read_schema_version

FIXTURES = Path(__file__).parent / "fixtures"
OLD_VERSIONS = [14, 20, 23]


def _open_old(tmp_path: Path, version: int) -> Path:
    path = tmp_path / "scada.db"
    con = sqlite3.connect(path)
    con.executescript((FIXTURES / f"schema_v{version}.sql").read_text(encoding="utf-8"))
    con.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(version),))
    _fill(con, version)
    con.commit()
    con.close()
    return path


def _fill(con: sqlite3.Connection, version: int) -> None:
    now = 1_700_000_000.0
    con.execute("INSERT INTO meta(key, value) VALUES ('setting.site_name', 'Vandværk Æblerød')")
    con.execute("INSERT INTO meta(key, value) VALUES ('setting.trendview.a', '{\"x\": 1}')")
    for key in ("plc1", "plc2"):
        con.execute("INSERT INTO plcs(key, name, base_url, username, enabled, sse_enabled, verify_tls, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'scada', ?, 1, 0, ?, ?)", (key, f"PLC {key}", f"http://10.0.0.{key[-1]}", key == "plc1", now, now))
    tags = [("Niveau", "plc1:hr:10", "plc1", "Tank niveau", "m", 0.1, 5.0, 1, 0, 0.0, 10.0, 1),
            ("Pumpe", "plc1:coil:2", "plc1", "Pumpe 1", "", 1.0, 0.0, None, 1, None, None, 0),
            ("Flow", "plc2:hr:20:real", "plc2", "Flow ÆØÅ", "m3/h", 1.0, 0.0, 2, 0, None, None, 1)]
    for t in tags:
        con.execute('INSERT INTO tags(name, source, plc, description, unit, scale, "offset", decimals, writable, min, max, '
                    "confirm_write, created_at, updated_at, alarm_hh, alarm_h, trend, trend_interval_s, energy, priority) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, ?, ?, ?, ?, ?, ?)",
                    (*t, now, now, 9.0, 8.0, 1, 30.0, "power" if t[0] == "Flow" else None, "high" if t[0] == "Flow" else "normal"))
    con.execute("INSERT INTO users(username, password_hash, role, disabled, must_change_password, created_at, updated_at) "
                "VALUES ('admin', 'scrypt$x', 'admin', 0, 0, ?, ?)", (now, now))
    con.execute("INSERT INTO users(username, password_hash, role, disabled, must_change_password, created_at, updated_at, scoped) "
                "VALUES ('Operatør', 'scrypt$y', 'operator', 0, 1, ?, ?, 1)", (now, now))
    con.execute("INSERT INTO drawings(id, name, active_version, created_at, updated_at, disabled) "
                "VALUES ('d1', 'Hovedbillede', 2, ?, ?, 0)", (now, now))
    con.execute("INSERT INTO drawings(id, name, active_version, created_at, updated_at, disabled) "
                "VALUES ('d2', 'Slukket', 1, ?, ?, 1)", (now, now))
    for v in (1, 2):
        con.execute("INSERT INTO drawing_versions(drawing_id, version, comment, size, width, height, created_at) "
                    "VALUES ('d1', ?, ?, 1234, 800, 600, ?)", (v, f"version {v}", now + v))
    con.execute("INSERT INTO drawing_versions(drawing_id, version, size, created_at) VALUES ('d2', 1, 10, ?)", (now,))
    con.execute("INSERT INTO bindings(drawing_id, element, position, tag, anim, params) VALUES ('d1', 'pump1', 0, 'Pumpe', 'color', '{\"on\": \"#0f0\"}')")
    con.execute("INSERT INTO bindings(drawing_id, element, position, tag, anim, params) VALUES ('d1', 'tank1', 0, 'Niveau', 'fill', '{}')")
    con.execute("INSERT INTO symbol_config(drawing_id, element, config, updated_at, updated_by) VALUES ('d1', 'pump1', '{\"type\":\"pump\"}', ?, 'admin')", (now,))
    con.execute("INSERT INTO user_drawings(username, drawing_id) VALUES ('Operatør', 'd1')")
    events = [("Niveau", "plc1", "high", "alarm", "Niveau HØJ over 9"), ("Pumpe", "plc1", "low", "ack", "Pumpe kvitteret"),
              ("", "plc2", "high", "comm", "PLC plc2 nede ÆØÅ"), ("Flow", "plc2", "medium", "clear", "FLOW normal")]
    for i, (tag, plc, prio, ev, msg) in enumerate(events):
        con.execute("INSERT INTO alarm_events(ts, key, tag, plc, level, priority, event, value, username, message) "
                    "VALUES (?, ?, ?, ?, 'H', ?, ?, '42', 'admin', ?)", (now + i, f"k{i}", tag, plc, prio, ev, msg))
    con.execute("INSERT INTO alarm_state(key, tag, plc, kind, level, priority, state, raised_at, value, message) "
                "VALUES ('Niveau:H', 'Niveau', 'plc1', 'limit', 'H', 'high', 'active', ?, '9.5', 'Niveau HØJ')", (now,))
    con.execute("INSERT INTO audit(ts, username, action, target, detail, result) VALUES (?, 'admin', 'plc.write', 'Pumpe', '{\"v\":1}', 'ok')", (now,))
    con.execute("INSERT INTO schedules(name, tag, enabled, default_value, entries, exceptions, created_at, updated_at) "
                "VALUES ('Ugeprogram', 'Pumpe', 1, 0, '[{\"d\":1}]', '[]', ?, ?)", (now, now))
    if version >= 20:
        con.execute("INSERT INTO alarm_shelf(key, tag, plc, level, priority, message, shelved_by, shelved_at, until_ts, reason) "
                    "VALUES ('Flow:H', 'Flow', 'plc2', 'H', 'medium', 'Flow høj', 'admin', ?, ?, 'service')", (now, now + 3600))
    if version >= 23:
        con.execute("INSERT INTO schedule_state(schedule_id, target, last_seen, updated_at) VALUES (1, 1.0, NULL, ?)", (now,))
        con.execute("INSERT INTO pulse_pending(tag, plc, source, rest, started_at, session) VALUES ('Pumpe', 'plc1', 'plc1:coil:2', '0', ?, 's1')", (now,))


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}


def _cols(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}


def _snapshot(path: Path) -> dict[str, tuple[list[str], list[tuple]]]:
    """Alle rækker i alle tabeller: {tabel: (kolonner, rækker sorteret)}."""
    con = sqlite3.connect(path)
    try:
        out = {}
        for table in sorted(_tables(con)):
            cols = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
            rows = con.execute(f"SELECT {','.join(chr(34) + c + chr(34) for c in cols)} FROM \"{table}\"").fetchall()
            out[table] = (cols, sorted(rows, key=repr))
        return out
    finally:
        con.close()


def _assert_old_data_preserved(before: dict, after: dict) -> None:
    for table, (old_cols, old_rows) in before.items():
        assert table in after, f"tabellen {table} forsvandt ved migrering"
        new_cols, new_rows = after[table]
        if table == "meta":
            old_rows = [r for r in old_rows if r[0] != "schema_version"]
            new_rows = [r for r in new_rows if r[0] != "schema_version"]
        idx = [new_cols.index(c) for c in old_cols]            # gamle kolonner findes alle stadig
        projected = sorted((tuple(r[i] for i in idx) for r in new_rows), key=repr)
        assert projected == old_rows, f"data i {table} er ændret af migreringen"


@pytest.mark.parametrize("version", OLD_VERSIONS)
def test_old_database_migrates_with_data_intact(tmp_path, version):
    path = _open_old(tmp_path, version)
    assert read_schema_version(path) == version
    before = _snapshot(path)
    assert before["alarm_events"][1], "fixturen skal have data"

    db = Database(path)
    db.close()

    assert read_schema_version(path) == SCHEMA_VERSION
    after = _snapshot(path)
    _assert_old_data_preserved(before, after)
    # nyt skema er helt: alle tabeller i et friskt nuværende skema findes også i den migrerede
    fresh = tmp_path / "fresh" / "scada.db"
    Database(fresh).close()
    fresh_snap = _snapshot(fresh)
    assert set(fresh_snap) <= set(after)
    for table, (cols, _) in fresh_snap.items():
        assert set(cols) <= set(after[table][0]), f"{table} mangler kolonner efter migrering: {set(cols) - set(after[table][0])}"
    # indekser fra det friske skema findes også (bortset fra evt. users_username_ci, som kun springes over ved dubletter)
    con_f, con_m = sqlite3.connect(fresh), sqlite3.connect(path)
    idx = lambda c: {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'")}
    assert idx(con_f) <= idx(con_m)
    assert con_m.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert con_m.execute("PRAGMA foreign_key_check").fetchall() == []
    con_f.close()
    con_m.close()


@pytest.mark.parametrize("version", OLD_VERSIONS)
def test_migrated_database_works_through_the_api(tmp_path, version):
    path = _open_old(tmp_path, version)
    db = Database(path)
    try:
        assert {p["key"] for p in db.list_plcs()} == {"plc1", "plc2"}
        tags = {t["name"]: t for t in db.list_tags()}
        assert set(tags) == {"Niveau", "Pumpe", "Flow"}
        assert tags["Niveau"]["scale"] == pytest.approx(0.1) and tags["Niveau"]["offset"] == pytest.approx(5.0)
        assert tags["Flow"]["priority"] == "high" and tags["Flow"]["energy"] == "power"
        assert tags["Niveau"]["alarm_hh"] == 9.0 and tags["Niveau"]["trend"] is True
        # kolonner tilføjet siden den gamle version er til stede med neutrale værdier
        for col in ("alarm_priority", "alarm_consequence", "alarm_action", "alarm_response_min"):
            assert tags["Niveau"][col] is None
        assert db.get_user("admin")["role"] == "admin"
        assert db.get_user_ci("operatør") is not None            # store/små bogstaver (æøå) — ci-opslag virker
        assert db.get_user("Operatør")["scoped"] is True
        assert db.get_user("admin")["scoped"] is False           # eksisterende brugere bevarer adgang til alt
        d1, d2 = db.get_drawing("d1"), db.get_drawing("d2")
        assert d1["active_version"] == 2 and d2["disabled"] is True and d1["disabled"] is False
        assert d1.get("parent_id") is None
        assert {b["element"] for b in db.list_bindings("d1")} == {"pump1", "tank1"}
        assert db.get_user_drawings("Operatør") == ["d1"]
        # alarmhistorik kan søges, også æøå og uafhængigt af store/små bogstaver (search-kolonnen er udfyldt for gamle rækker)
        assert {e["message"] for e in db.list_alarm_events(50, q="æøå")} == {"PLC plc2 nede ÆØÅ"}
        assert {e["message"] for e in db.list_alarm_events(50, q="FLOW")} == {"FLOW normal"}
        assert len(db.list_alarm_events(50)) == 4
        # skrivning virker bagefter: ny alarmhændelse + ny PLC
        db.insert_alarm_event({"ts": 1_800_000_000.0, "key": "ny", "tag": "Pumpe", "plc": "plc1", "level": "H", "priority": "low",
                               "event": "alarm", "value": "1", "username": "", "message": "Ny ÆØÅ"}, keep=1000)
        assert [e["message"] for e in db.list_alarm_events(50, q="ny æøå")] == ["Ny ÆØÅ"]
    finally:
        db.close()


def test_alarm_event_search_column_is_backfilled_exactly(tmp_path):
    path = _open_old(tmp_path, 20)
    Database(path).close()
    con = sqlite3.connect(path)
    cols = _cols(con, "alarm_events")
    if "search" not in cols:
        pytest.skip("dette skema har ingen search-kolonne")
    rows = con.execute("SELECT tag, plc, message, search FROM alarm_events").fetchall()
    con.close()
    assert len(rows) == 4
    for tag, plc, message, search in rows:
        assert search == dbmod.search_text(tag, plc, message)    # samme tekst som nye rækker får
    assert any("æøå" in r[3] for r in rows)                      # Python-lower: æøå små, ikke kun ASCII


def test_migration_is_idempotent_and_keeps_data_on_second_open(tmp_path):
    path = _open_old(tmp_path, 14)
    Database(path).close()
    first = _snapshot(path)
    Database(path).close()
    Database(path).close()
    assert _snapshot(path) == first
    assert read_schema_version(path) == SCHEMA_VERSION


def test_interrupted_search_backfill_is_completed_on_next_start(tmp_path):
    """Afbrudt migrering: rækker med search = NULL udfyldes ved næste start (ingen rækker står tilbage som NULL)."""
    path = _open_old(tmp_path, 23)
    Database(path).close()
    con = sqlite3.connect(path)
    if "search" not in _cols(con, "alarm_events"):
        con.close()
        pytest.skip("dette skema har ingen search-kolonne")
    con.execute("UPDATE alarm_events SET search = NULL WHERE id IN (SELECT id FROM alarm_events LIMIT 2)")
    con.execute("UPDATE meta SET value = '23' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    Database(path).close()
    con = sqlite3.connect(path)
    assert con.execute("SELECT count(*) FROM alarm_events WHERE search IS NULL").fetchone()[0] == 0
    con.close()
    assert read_schema_version(path) == SCHEMA_VERSION


def test_database_without_schema_version_row_is_stamped(tmp_path):
    """Meget gammel/halv database uden schema_version-række: åbnes, får nuværende version, data bevaret."""
    path = _open_old(tmp_path, 14)
    con = sqlite3.connect(path)
    con.execute("DELETE FROM meta WHERE key = 'schema_version'")
    con.commit()
    con.close()
    before = _snapshot(path)
    Database(path).close()
    assert read_schema_version(path) == SCHEMA_VERSION
    _assert_old_data_preserved(before, _snapshot(path))


def test_existing_case_colliding_usernames_do_not_block_migration(tmp_path):
    path = _open_old(tmp_path, 14)
    con = sqlite3.connect(path)
    con.execute("INSERT INTO users(username, password_hash, role, disabled, must_change_password, created_at, updated_at) "
                "VALUES ('ADMIN', 'scrypt$z', 'operator', 0, 0, 1, 1)")
    con.commit()
    con.close()
    db = Database(path)                                         # må ikke kaste; kontiene røres ikke
    try:
        assert {u["username"] for u in db.list_users()} == {"admin", "ADMIN", "Operatør"}
    finally:
        db.close()
    assert read_schema_version(path) == SCHEMA_VERSION


def test_newer_database_is_refused_and_left_untouched(tmp_path):
    path = _open_old(tmp_path, 23)
    con = sqlite3.connect(path)
    con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
    con.commit()
    con.close()
    before = _snapshot(path)
    with pytest.raises(SchemaTooNew):
        Database(path)
    assert read_schema_version(path) == SCHEMA_VERSION + 1
    assert _snapshot(path) == before                            # ingen tabeller/kolonner tilføjet af forsøget


def test_current_version_database_reopens_unchanged(tmp_path):
    path = tmp_path / "scada.db"
    db = Database(path)
    db.insert_plc("p", {"name": "P", "base_url": "http://x", "username": "u", "enabled": True, "sse_enabled": False, "verify_tls": False})
    db.close()
    before = _snapshot(path)
    Database(path).close()
    assert _snapshot(path) == before
