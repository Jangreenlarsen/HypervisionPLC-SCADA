"""Bølge 5b (PERF-1, PERF-2): alarmevaluering uden gentagne tabelgennemgange, én transaktion pr. evaluering,
læseforbindelser der ikke holder skrivelåsen."""

import asyncio
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from app.services.alarms import AlarmService
from app.services.live_cache import LiveCache, LiveValue
from app.storage.db import Database
from app.storage.trends_db import TrendDatabase


class _Manager:
    """Det alarmmotoren bruger af PlcManager: live-cache og PLC-status."""

    def __init__(self, db):
        self.db = db
        self.cache = LiveCache()

    def status(self, key):
        return {"state": "ok", "message": ""}


def _db(tmp_path):
    db = Database(tmp_path / "scada.db")
    db.insert_plc("plc1", {"name": "PLC 1", "base_url": "http://x", "username": "u", "enabled": True,
                           "sse_enabled": False, "verify_tls": True})
    return db


def _tag(db, name, **kw):
    db.insert_tag(name, {"source": f"plc1:hr:{abs(hash(name)) % 1000}", "plc": "plc1", "description": "", "unit": "", "scale": 1.0,
                         "offset": 0.0, "decimals": 1, "writable": False, "min": None, "max": None, "confirm_write": False, **kw})


def _good(mgr, **values):
    mgr.cache.update({n: LiveValue(value=v, quality="good", ts=time.time()) for n, v in values.items()})


@pytest.fixture
def env(tmp_path):
    db = _db(tmp_path)
    mgr = _Manager(db)
    svc = AlarmService(mgr, db, tick_s=1.0)
    yield db, mgr, svc
    db.close()


# ------------------------------------------------------------------ PERF-1: katalog

def test_catalog_is_reused_until_tags_or_plcs_change(env):
    db, _, _ = env
    _tag(db, "A", alarm_h=80.0)
    c1 = db.catalog()
    assert db.catalog() is c1                                     # uændret: samme billede (ingen ny læsning)
    db.set_setting("x", "1")                                      # en skrivning til en anden tabel rører det ikke
    assert db.catalog() is c1
    db.update_tag("A", {"alarm_h": 70.0})
    c2 = db.catalog()
    assert c2 is not c1 and c2.by_name["A"]["alarm_h"] == 70.0    # en rettelse slår igennem straks
    _tag(db, "B")
    assert {t["name"] for t in db.catalog().tags} == {"A", "B"} and db.catalog().alarm_names == {"A"}
    db.update_plc("plc1", {"enabled": False})
    assert db.catalog().plcs[0]["enabled"] is False
    db.delete_tag("B")
    assert "B" not in db.catalog().by_name


def test_catalog_rows_are_read_only(env):
    db, _, _ = env
    _tag(db, "A")
    with pytest.raises(TypeError):
        db.catalog().by_name["A"]["unit"] = "x"                   # type: ignore[index]
    assert db.catalog().tags[0]["unit"] == ""


def test_rolled_back_write_does_not_leave_a_stale_catalog(env):
    db, _, _ = env
    _tag(db, "A")
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.update_tag("A", {"unit": "kW"})
            assert db.catalog().by_name["A"]["unit"] == "kW"      # set midt i transaktionen
            raise RuntimeError("fejl")
    assert db.catalog().by_name["A"]["unit"] == ""                # …men ikke efter tilbagerulningen
    assert db.get_tag("A")["unit"] == ""


def test_synchronous_normal_on_main_database(env):
    db, _, _ = env
    with db._lock:
        assert db._conn.execute("PRAGMA synchronous").fetchone()[0] == 1      # 1 = NORMAL


# ------------------------------------------------------------------ PERF-1: evaluering

def test_changed_alarm_limit_applies_at_next_evaluation(env):
    db, mgr, svc = env
    _tag(db, "T", alarm_h=80.0)
    _good(mgr, T=75.0)
    svc.evaluate()
    assert svc.state == {}
    db.update_tag("T", {"alarm_h": 70.0})                          # grænsen sænkes
    svc.evaluate()
    assert list(svc.state) == ["tag:T:high"]
    db.update_tag("T", {"alarm_h": None, "alarm_hh": None})        # alarmopsætningen fjernes mens alarmen er aktiv
    svc.evaluate()
    assert svc.state["tag:T:high"]["state"] == "rtn_unack"         # ryddes (ukvitteret) som før


def test_tag_without_config_but_with_alarm_state_is_still_frozen_on_bad_quality(env):
    db, mgr, svc = env
    _tag(db, "T", alarm_h=80.0)
    _good(mgr, T=90.0)
    svc.evaluate()
    db.update_tag("T", {"alarm_h": None})
    mgr.cache.update({"T": LiveValue(value=90.0, quality="comm_error", ts=time.time())})
    svc.evaluate()
    assert svc.state["tag:T:high"]["state"] == "active_unack"      # ukendt værdi: alarmen røres ikke


def test_hysteresis_uses_levels_per_tag(env):
    db, mgr, svc = env
    for i in range(30):
        _tag(db, f"T{i}", alarm_h=80.0, alarm_deadband=5.0)
    _good(mgr, **{f"T{i}": 85.0 for i in range(30)})
    svc.evaluate()
    assert len(svc.state) == 30
    _good(mgr, **{f"T{i}": (78.0 if i % 2 else 70.0) for i in range(30)})   # 78 er inden for dødbåndet (> 75)
    svc.evaluate()
    cleared = {k for k, a in svc.state.items() if a["state"] == "rtn_unack"}
    assert cleared == {f"tag:T{i}:high" for i in range(30) if i % 2 == 0}


def test_evaluation_is_one_transaction(env):
    db, mgr, svc = env
    _tag(db, "A", alarm_h=10.0)
    _tag(db, "B", alarm_h=10.0)
    _good(mgr, A=20.0, B=20.0)
    seen = []
    real = db.insert_alarm_event

    def spy(entry, keep):
        seen.append(db._conn.in_transaction)
        real(entry, keep)

    db.insert_alarm_event = spy                                    # type: ignore[method-assign]
    svc.evaluate()
    assert seen == [True, True] and not db._conn.in_transaction
    assert len(db.list_alarm_states()) == 2


def test_failure_of_whole_transaction_leaves_database_and_memory_consistent(env):
    db, mgr, svc = env
    _tag(db, "A", alarm_h=10.0)
    _tag(db, "B", alarm_h=10.0)
    _good(mgr, A=20.0, B=20.0)
    real = _fail_commit(db)
    with pytest.raises(sqlite3.OperationalError):
        svc.evaluate()
    assert not db._conn.in_transaction
    assert db.list_alarm_states() == [] and db.list_alarm_events(10) == []   # alt eller intet
    assert svc.state == {}                                         # hukommelsen følger databasen
    db.transaction = real                                          # type: ignore[method-assign]
    svc.evaluate()                                                 # næste runde rejser begge alarmer helt
    assert set(svc.state) == {"tag:A:high", "tag:B:high"}
    assert {a["key"] for a in db.list_alarm_states()} == set(svc.state)


def test_reload_failure_is_retried_before_next_evaluation(env):
    db, mgr, svc = env
    _tag(db, "A", alarm_h=10.0)
    _good(mgr, A=20.0)
    real_list = db.list_alarm_states
    real = _fail_commit(db)
    db.list_alarm_states = lambda: (_ for _ in ()).throw(sqlite3.OperationalError("y"))            # type: ignore[method-assign]
    with pytest.raises(sqlite3.OperationalError):
        svc.evaluate()
    assert svc._state_dirty and "tag:A:high" in svc.state          # genindlæsningen fejlede: huskes
    db.list_alarm_states, db.transaction = real_list, real         # type: ignore[method-assign]
    svc.evaluate()
    assert not svc._state_dirty
    assert [a["key"] for a in db.list_alarm_states()] == ["tag:A:high"] == list(svc.state)


def test_evaluation_time_is_measured(env):
    db, mgr, svc = env
    assert svc.eval_stats()["max_s"] is None
    svc.evaluate()
    st = svc.eval_stats()
    assert st["count"] == 1 and st["last_s"] > 0 and st["max_s"] >= st["last_s"] and st["slow"] == 0


def test_many_tags_evaluate_quickly(env):
    db, mgr, svc = env
    with db.transaction():
        for i in range(3000):
            _tag(db, f"T{i}", alarm_h=80.0 if i % 10 == 0 else None)
    _good(mgr, **{f"T{i}": 90.0 for i in range(0, 3000, 10)})
    svc.evaluate()                                                 # første: bygger kataloget og rejser 300 alarmer
    assert len(svc.state) == 300
    t0 = time.perf_counter()
    for _ in range(5):
        svc.evaluate()
    per = (time.perf_counter() - t0) / 5
    print(f"evaluering, 3000 tags / 300 alarmer: {per * 1000:.1f} ms")
    assert per < 0.25


def test_debounce_limits_evaluations_during_a_stream_of_changes(env):
    db, mgr, svc = env
    calls = []
    svc.evaluate = lambda now=None: calls.append(time.monotonic())   # type: ignore[method-assign]

    async def go():
        task = asyncio.create_task(svc.run())
        await asyncio.sleep(0.05)
        end = time.monotonic() + 1.0
        i = 0
        while time.monotonic() < end:
            mgr.cache.update({"X": LiveValue(value=i, quality="good", ts=time.time())})
            i += 1
            await asyncio.sleep(0.005)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(go())
    assert 2 <= len(calls) <= 6                                    # ~1 pr. 250 ms (ellers ~200 for en evaluering pr. ændring)
    assert all(b - a >= 0.25 - 0.02 for a, b in zip(calls, calls[1:]))


# ------------------------------------------------------------------ PERF-2: læseforbindelser

def test_read_connection_sees_committed_writes_and_is_read_only(env):
    db, _, _ = env
    db.insert_alarm_event({"ts": 1.0, "key": "k", "tag": "", "plc": "", "level": "H", "priority": "low", "event": "raise",
                           "value": 1, "username": "", "message": "ø"}, 100)
    assert [e["message"] for e in db.list_alarm_events(10, q="Ø")] == ["ø"]    # pylower findes også på læseforbindelsen
    assert db._rconn is not None
    with pytest.raises(sqlite3.OperationalError):
        db._rconn.execute("DELETE FROM alarm_events")
    db.insert_audit({"ts": 2.0, "username": "u", "action": "a", "result": "ok"}, 100)
    assert len(db.list_audit(10)) == 1                              # skrivning → læsning i samme tråd ses straks


def test_long_read_does_not_block_writes_on_main_connection(env):
    db, _, _ = env
    for i in range(40):
        db.insert_alarm_event({"ts": float(i), "key": "k", "tag": "", "plc": "", "level": "H", "priority": "low",
                               "event": "raise", "value": i, "username": "", "message": "m"}, 1000)
    db._execute("UPDATE alarm_events SET search = NULL")            # PERF-4: rækker uden `search` søges felt for felt via pylower (nedenfor gjort langsom)
    db.list_alarm_events(1)                                         # åbner læseforbindelsen
    assert db._rconn is not None
    db._rconn.create_function("pylower", 1, lambda s: (time.sleep(0.02), s)[1], deterministic=True)   # ~2,4 s for hele rækken
    started = threading.Event()
    result = []

    def slow_read():
        started.set()
        result.append(db.list_alarm_events(100, q="m"))

    t = threading.Thread(target=slow_read)
    t.start()
    started.wait()
    time.sleep(0.2)
    t0 = time.perf_counter()
    db.insert_audit({"ts": 1.0, "username": "u", "action": "a", "result": "ok"}, 100)
    db.set_setting("k", "v")
    assert db.get_setting("k") == "v"
    waited = time.perf_counter() - t0
    assert t.is_alive(), "læsningen skulle stadig køre"
    t.join()
    assert waited < 0.5 and len(result[0]) == 40


def test_read_falls_back_to_main_connection_if_it_cannot_open(env, monkeypatch):
    db, _, _ = env
    monkeypatch.setattr("app.storage.db._ro_connect", lambda path: (_ for _ in ()).throw(sqlite3.OperationalError("nej")))
    assert db.list_audit(5) == []
    assert db._rconn is None


def test_close_closes_read_connection(tmp_path):
    db = _db(tmp_path)
    db.list_alarm_events(1)
    rc = db._rconn
    db.close()
    assert db._rconn is None
    with pytest.raises(sqlite3.ProgrammingError):
        rc.execute("SELECT 1")                                      # type: ignore[union-attr]
    (tmp_path / "scada.db").unlink()                                # (Windows: filen er ikke længere låst)


@pytest.fixture
def tdb(tmp_path):
    t = TrendDatabase(tmp_path / "t.db")
    yield t
    t.close()


def _fill(tdb, n=5):
    tdb.insert_many([("A", 100.0 + i, float(i)) for i in range(n)])


def test_trend_reads_use_read_connection_and_see_data(tdb):
    _fill(tdb)
    assert tdb.newest_ts() == 104.0
    assert tdb.stats()["A"]["samples"] == 5
    assert [r[1] for r in tdb.series("A", 100.0, 105.0, 5.0)][-1] is not None
    assert list(tdb.raw(["A"], 100.0, 104.0, 100))[0] == ("A", 100.0, 0.0)
    assert tdb.samples_with_prev("A", 102.0, 110.0)[0] == (101.0, 1.0)
    assert tdb._rconn is not None
    with pytest.raises(sqlite3.OperationalError):
        tdb._rconn.execute("DELETE FROM samples")
    tdb.insert_many([("A", 105.0, 5.0)])
    assert tdb.newest_ts() == 105.0                                 # nye skrivninger ses straks


def test_long_trend_read_does_not_block_recording_or_ping(tdb):
    _fill(tdb)
    tdb.stats()
    holding = threading.Event()
    release = threading.Event()

    def long_read():
        with tdb._session():                                        # en lang læsning: holder læselåsen
            holding.set()
            release.wait(5)

    t = threading.Thread(target=long_read)
    t.start()
    holding.wait()
    try:
        t0 = time.perf_counter()
        tdb.insert_many([("A", 200.0, 1.0)])
        tdb.ping()
        assert time.perf_counter() - t0 < 0.5
    finally:
        release.set()
        t.join()
    assert tdb.newest_ts() == 200.0


def test_relocate_reopens_read_connection_on_new_file(tdb, tmp_path):
    _fill(tdb)
    assert tdb.newest_ts() == 104.0                                 # åbner læseforbindelsen på den gamle fil
    old_rconn = tdb._rconn
    (tmp_path / "ny").mkdir()
    moved = tdb.relocate(tmp_path / "ny" / "t2.db")
    assert moved.exists()
    assert tdb._rconn is None and old_rconn is not tdb._rconn       # lukket; genåbnes ved næste læsning
    assert tdb.newest_ts() == 104.0 and tdb.stats()["A"]["samples"] == 5
    tdb.insert_many([("A", 300.0, 9.0)])
    assert tdb.newest_ts() == 300.0
    assert Path(tdb.path) == tmp_path / "ny" / "t2.db"
    assert tdb._rconn is not None


def test_trend_merge_visible_to_reads(tdb, tmp_path):
    _fill(tdb, 3)
    other = TrendDatabase(tmp_path / "o.db")
    other.insert_many([("A", 500.0, 1.0), ("B", 500.0, 2.0)])
    other.close()
    assert tdb.newest_ts() == 102.0
    tdb.merge_from(tmp_path / "o.db")
    assert tdb.newest_ts() == 500.0 and set(tdb.stats()) == {"A", "B"}
    assert [r[1] for r in tdb.series("B", 400.0, 600.0, 100.0) if r[1] is not None] == [2.0]


# ------------------------------------------------------------------ reviewer: forsinkelser, lyttere, savepoints

def _listener(db):
    got = []
    def on(row, event, now):
        got.append((row["key"], event, db._conn.in_transaction))
    return got, on


def _fail_commit(db):
    """Som en fejl ved COMMIT: kroppen når at køre færdig (i hukommelsen og i databasen), så rulles alt tilbage."""
    from contextlib import contextmanager
    real = db.transaction

    @contextmanager
    def failing():
        with real():
            yield
            raise sqlite3.OperationalError("commit failed")

    db.transaction = failing                                       # type: ignore[method-assign]
    return real


def test_rollback_restores_delay_and_listeners_hear_nothing(env):
    db, mgr, svc = env
    _tag(db, "T", alarm_h=10.0, alarm_delay_s=5.0)
    _good(mgr, T=20.0)
    got, on = _listener(db)
    svc.listeners.append(on)
    svc.evaluate(100.0)                                            # forsinkelsen begynder: 100
    assert svc._pending == {"tag:T:high": 100.0} and svc.state == {}
    real = _fail_commit(db)
    with pytest.raises(sqlite3.OperationalError):
        svc.evaluate(106.0)                                        # ville rejse alarmen — men rulles tilbage
    assert svc.state == {} and db.list_alarm_states() == [] and db.list_alarm_events(10) == []
    assert svc._pending == {"tag:T:high": 100.0}                   # ingen ekstra forsinkelse
    assert got == [] and svc.eval_stats()["rollbacks"] == 1
    db.transaction = real                                          # type: ignore[method-assign]
    svc.evaluate(106.5)                                            # 100 + 5 er gået: rejses straks
    assert list(svc.state) == ["tag:T:high"]
    assert got == [("tag:T:high", "raise", False)]                 # lytteren kaldes efter COMMIT, én gang


def test_rollback_restores_comm_since(env):
    db, mgr, svc = env
    mgr.status = lambda key: {"state": "error", "message": "nede"}  # type: ignore[method-assign]
    svc.evaluate(100.0)
    assert svc._comm_since == {"plc:plc1:comm": 100.0}
    _fail_commit(db)
    with pytest.raises(sqlite3.OperationalError):
        svc.evaluate(200.0)
    assert svc._comm_since == {"plc:plc1:comm": 100.0}


def test_subscribers_are_told_only_after_commit(env):
    db, mgr, svc = env
    _tag(db, "T", alarm_h=10.0)
    _good(mgr, T=20.0)
    q = svc.subscribe()
    _fail_commit(db)
    with pytest.raises(sqlite3.OperationalError):
        svc.evaluate()
    assert q.empty()


def test_one_failing_alarm_does_not_block_the_others(env):
    db, mgr, svc = env
    for n in ("A", "B"):
        _tag(db, n, alarm_h=10.0)
    _good(mgr, A=20.0, B=20.0)
    got, on = _listener(db)
    svc.listeners.append(on)
    real_event = db.insert_alarm_event

    def event(entry, keep):
        if entry["key"] == "tag:A:high":
            raise sqlite3.OperationalError("disk I/O error")
        real_event(entry, keep)

    db.insert_alarm_event = event                                  # type: ignore[method-assign]
    svc.evaluate()                                                 # ingen undtagelse: A rulles tilbage, B gemmes
    assert list(svc.state) == ["tag:B:high"]
    assert [a["key"] for a in db.list_alarm_states()] == ["tag:B:high"]   # (A's upsert gik forud for hændelsen: rullet tilbage)
    assert got == [("tag:B:high", "raise", False)]
    assert svc.eval_stats()["rollbacks"] == 1
    db.insert_alarm_event = real_event                             # type: ignore[method-assign]
    svc.evaluate()
    assert set(svc.state) == {"tag:A:high", "tag:B:high"} and svc.eval_stats()["rollbacks"] == 1
    assert sorted(g[0] for g in got) == ["tag:A:high", "tag:B:high"]


def test_failing_alarm_keeps_its_delay_and_state(env):
    db, mgr, svc = env
    _tag(db, "A", alarm_h=10.0, alarm_delay_s=5.0)
    _tag(db, "C", alarm_h=10.0)
    _good(mgr, A=20.0, C=20.0)
    svc.evaluate(100.0)
    assert svc._pending == {"tag:A:high": 100.0} and list(svc.state) == ["tag:C:high"]
    real = db.upsert_alarm_state

    def upsert(row):
        if row["key"] == "tag:A:high":
            raise sqlite3.OperationalError("x")
        real(row)

    db.upsert_alarm_state = upsert                                 # type: ignore[method-assign]
    svc.evaluate(106.0)                                            # A skal rejses, men skrivningen fejler
    assert "tag:A:high" not in svc.state and svc._pending == {"tag:A:high": 100.0}
    # en aktiv alarm, der ikke kan ryddes: tilstanden i hukommelsen og i databasen er uændret
    _good(mgr, C=1.0)
    db.upsert_alarm_state = lambda row: (_ for _ in ()).throw(sqlite3.OperationalError("x"))   # type: ignore[method-assign]
    svc.evaluate(107.0)
    assert svc.state["tag:C:high"]["state"] == "active_unack"
    assert db.list_alarm_states()[0]["state"] == "active_unack" and [e["event"] for e in db.list_alarm_events(10)] == ["raise"]
    db.upsert_alarm_state = real                                   # type: ignore[method-assign]
    svc.evaluate(108.0)
    assert set(svc.state) == {"tag:A:high", "tag:C:high"} and svc.state["tag:C:high"]["state"] == "rtn_unack"


def test_methods_with_own_transaction_nest_as_savepoints(env):
    db, _, _ = env
    db.insert_user("admin", {"password_hash": "x", "role": "admin"})
    with db.transaction():
        db.set_setting("k", "v")
        assert db.update_user_guarded("admin", {"role": "viewer"}, keep_admin=True) == "last_admin"   # rulles tilbage for sig selv
        assert db.get_user("admin")["role"] == "admin"
        assert db.update_user_guarded("admin", {"disabled": False}, keep_admin=True) == "ok"
        assert db._conn.in_transaction
    assert db.get_setting("k") == "v" and not db._conn.in_transaction and db._sp == []
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.insert_user("u2", {"password_hash": "x", "role": "viewer"})
            assert db.delete_user_guarded("u2") == "ok"
            db.insert_user("u3", {"password_hash": "x", "role": "viewer"})
            raise RuntimeError("fejl")
    assert db.get_user("u3") is None and db.get_user("u2") is None


def test_savepoint_rollback_invalidates_catalog(env):
    db, _, _ = env
    _tag(db, "A")
    with db.transaction():
        with pytest.raises(RuntimeError):
            with db.savepoint():
                db.update_tag("A", {"unit": "kW"})
                assert db.catalog().by_name["A"]["unit"] == "kW"
                raise RuntimeError("x")
        assert db.catalog().by_name["A"]["unit"] == ""


def test_metrics_show_rollbacks():
    from app.services.metrics import render
    text = render({"alarm_eval": {"last_s": 0.001, "max_s": 0.002, "count": 5, "slow": 0, "rollbacks": 3}})
    assert "scada_alarm_eval_rollbacks_total 3" in text and "scada_alarm_eval_seconds 0.001" in text


def test_sqlite_rolling_back_the_transaction_aborts_evaluation_and_nothing_is_lost(env):
    """SQLite kan selv rulle transaktionen tilbage midt i en evaluering (fuld disk, I/O-fejl): evalueringen afbrydes, intet gemmes i
    autocommit, og alle alarmer meldes til lytterne præcis én gang ved næste evaluering."""
    from app.storage.db import TransactionLost
    db, mgr, svc = env
    names = [f"T{i}" for i in range(8)]
    for n in names:
        _tag(db, n, alarm_h=10.0, alarm_delay_s=0.0)
    _good(mgr, **{n: 20.0 for n in names})
    got, on = _listener(db)
    svc.listeners.append(on)
    real = db.upsert_alarm_state
    calls = []

    def flaky(row):
        calls.append(row["key"])
        if len(calls) == 3:
            db._conn.execute("ROLLBACK")                           # som SQLites automatiske tilbagerulning
            raise sqlite3.OperationalError("database or disk is full")
        real(row)

    db.upsert_alarm_state = flaky                                  # type: ignore[method-assign]
    with pytest.raises(TransactionLost):
        svc.evaluate()
    assert len(calls) == 3                                         # intet skrevet efter tabet
    assert db.list_alarm_states() == [] and db.list_alarm_events(100) == [] and svc.state == {}
    assert got == [] and not db._conn.in_transaction and db._sp == []
    assert svc.eval_stats()["rollbacks"] == 1
    db.upsert_alarm_state = real                                   # type: ignore[method-assign]
    svc.evaluate()
    assert len(db.list_alarm_states()) == 8 and set(svc.state) == {f"tag:{n}:high" for n in names}
    assert sorted(k for k, _, _ in got) == sorted(f"tag:{n}:high" for n in names)
    assert all(ev == "raise" and not intx for _, ev, intx in got)  # præcis én gang hver, efter COMMIT


def test_savepoint_outside_transaction_is_refused(env):
    db, _, _ = env
    with pytest.raises(RuntimeError):
        with db.savepoint():
            pass
