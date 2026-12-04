"""PERF-3 og PERF-4 (bølge 6e): versionstæller for symbol-runtimen, delt PLC-status i live-WS med scope, bisect i `_names_in`,
indekser, præfiksopslag i meta og alarmhistorikkens søgekolonne (migrering 23 → 24)."""

from __future__ import annotations

import random
import sqlite3
from types import SimpleNamespace

import pytest

from app.api import live_ws
from app.api.live_ws import _allowed_plcs, _plc_summary
from app.services.auth import CurrentUser
from app.services.live_cache import LiveCache
from app.services.plc_runtime import PlcRuntime, RuntimeTag
from app.services.symbol_runtime import SymbolRuntime
from app.services.tagsource import parse_source
from app.storage.db import SCHEMA_VERSION, Database, prefix_range, search_text

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect id="R" width="1" height="1"/></svg>'


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "scada.db")
    yield d
    d.close()


def _drawing(db: Database, did: str = "d1", name: str = "Tegning") -> None:
    db.add_drawing_version(did, name, {"size": 10}, True)


def _event(db: Database, tag: str, plc: str, message: str, ts: float = 1.0, key: str = "k") -> None:
    db.insert_alarm_event({"ts": ts, "key": key, "tag": tag, "plc": plc, "level": "H", "priority": "low", "event": "raise",
                           "value": 1, "message": message}, 1000)


# ------------------------------------------------------------------------------------------------ PERF-3a: symbol_gen

def _bumps(db: Database, write) -> bool:
    before = db.symbol_gen
    write()
    return db.symbol_gen > before


def test_symbol_gen_is_counted_for_every_write_path(db):
    assert _bumps(db, lambda: _drawing(db))                                                     # ny tegning
    assert _bumps(db, lambda: db.add_drawing_version("d1", None, {"size": 10}, True))           # ny aktiv version
    assert _bumps(db, lambda: db.add_drawing_version("d1", None, {"size": 10}, False))          # ny, ikke-aktiv version
    assert _bumps(db, lambda: db.set_active_version("d1", 1))                                   # tilbagerulning af aktiv version
    assert _bumps(db, lambda: db.set_drawing_disabled("d1", True))
    assert _bumps(db, lambda: db.set_drawing_disabled("d1", False))
    assert _bumps(db, lambda: db.prune_versions("d1", 1))
    assert _bumps(db, lambda: db.set_symbol_config("d1", "R", {"op": "view"}, "t"))
    assert _bumps(db, lambda: db.set_symbol_config("d1", "R", {"op": "positions"}, "t"))        # ændret opsætning
    assert _bumps(db, lambda: db.delete_symbol_config("d1", "R"))
    assert _bumps(db, lambda: db.set_symbol_flow("pumpe", {"ports": [[0.5, 0.5]], "ways": []}))  # meta symbolflow.*
    assert _bumps(db, lambda: db.set_symbol_flow("pumpe", None))
    assert _bumps(db, lambda: db.set_symbol_ports("pumpe", [[0.0, 0.0]]))                        # meta symbolports.*
    assert _bumps(db, lambda: db.set_symbol_ports("pumpe", None))
    assert _bumps(db, lambda: db.delete_drawing("d1"))                                          # sletning (kaskade til symbol_config)


def test_symbol_gen_is_counted_for_restore_cascade_and_rollback(db):
    _drawing(db)
    db.set_symbol_config("d1", "R", {"op": "view"}, "t")
    assert _bumps(db, lambda: db.replace_project({"plcs": [], "tags": [], "drawings": [], "versions": [], "bindings": []}))
    assert db.list_drawings() == [] and db.list_symbol_configs() == []                          # (kaskaden tog opsætningen med)
    _drawing(db)
    assert _bumps(db, lambda: db.replace_project({"plcs": [], "tags": [], "drawings": [], "versions": [], "bindings": [],
                                                  "symbol_flow": {"a": {"ports": [], "ways": []}}}))
    assert db.list_symbol_flow() == {"a": {"ports": [], "ways": []}}

    def failing() -> None:
        with pytest.raises(RuntimeError), db.transaction():
            db.set_symbol_flow("x", {"ports": [], "ways": []})
            raise RuntimeError("boom")
    before = db.symbol_gen
    failing()
    assert db.symbol_gen >= before + 2          # skrivningen og tilbagerulningen er begge talt (en læsning midt i kan være set)
    assert "x" not in db.list_symbol_flow()

    _drawing(db, "d2", "To")
    db.set_symbol_config("d2", "R", {"op": "view"}, "t")
    assert _bumps(db, lambda: db.remove_tags_cascade([], [("d2", "R", {"op": "view"})], [], [], {}, {}, "t"))   # UPDATE symbol_config


def test_symbol_gen_ignores_unrelated_writes(db):
    _drawing(db)
    before = db.symbol_gen
    db.set_setting("k", "v")
    db.set_meta("intern", "1")
    db.set_trend_view("v", {"name": "v"})
    db.set_symbol_state("d1", "R", 1, 1.0, "t")
    _event(db, "", "", "m")
    db.upsert_alarm_state({"key": "k", "tag": "", "plc": "", "kind": "x", "level": "H", "priority": "low", "state": "active_unack",
                           "raised_at": 1.0, "value": 1, "message": ""})
    assert db.symbol_gen == before


class _Drawings:
    def disabled_ids(self) -> set[str]:
        return set()

    def svg(self, did: str) -> str:
        return SVG


def test_symbol_runtime_reloads_only_when_the_counter_changes(db, monkeypatch):
    _drawing(db)
    rt = SymbolRuntime(db, LiveCache(), _Drawings())
    reloads = []
    real = rt.reload
    monkeypatch.setattr(rt, "reload", lambda: (reloads.append(1), real())[1])
    queries = []
    real_query = db._query
    monkeypatch.setattr(db, "_query", lambda *a, **k: (queries.append(a[0]), real_query(*a, **k))[1])
    rt.evaluate(flow=False)
    assert len(reloads) == 1                                  # første gang
    del queries[:]
    for _ in range(5):
        rt.evaluate(flow=False)
    assert len(reloads) == 1 and queries == []                # uændret: ingen reload og ingen SQL i tjekket
    db.set_symbol_config("d1", "R", {"op": "positions", "positions": [{"label": "A"}], "planes": [], "signals": []}, "t")
    rt.evaluate(flow=False)
    assert len(reloads) == 2 and ("d1", "R") in rt.symbols
    db.set_symbol_flow("pumpe", {"ports": [[0.5, 0.5]], "ways": []})
    rt.evaluate(flow=False)
    assert len(reloads) == 3
    db.set_drawing_disabled("d1", True)
    rt.evaluate(flow=False)
    assert len(reloads) == 4
    rt.evaluate(flow=False)
    assert len(reloads) == 4


def test_a_write_during_reload_gives_a_new_reload(db, monkeypatch):
    """Tælleren læses FØR indlæsningen: en skrivning midt i reload må ikke gå tabt."""
    _drawing(db)
    rt = SymbolRuntime(db, LiveCache(), _Drawings())
    real = db.list_symbol_configs

    def racing(*a, **k):
        rows = real(*a, **k)
        db.set_symbol_flow("under-indlaesning", {"ports": [], "ways": []})
        return rows
    monkeypatch.setattr(db, "list_symbol_configs", racing)
    rt.reload()
    monkeypatch.setattr(db, "list_symbol_configs", real)
    reloads = []
    real_reload = rt.reload
    monkeypatch.setattr(rt, "reload", lambda: (reloads.append(1), real_reload())[1])
    rt.evaluate(flow=False)
    assert reloads == [1]


# ------------------------------------------------------------------------------------------------ PERF-3b: flow-jobs

def test_flow_jobs_are_grouped_per_drawing():
    from app.services.flow_calc import FlowEngine
    eng = FlowEngine(LiveCache())
    eng.topos = {"a": SimpleNamespace(elements={}, links=[]), "b": SimpleNamespace(elements={}, links=[]),
                 "tom": SimpleNamespace(elements={}, links=[])}
    pump = {"op": "positions", "flow": {"pump": True, "capacity": 100}}
    symbols = {("a", "p1"): dict(pump), ("a", "v1"): {"op": "positions"}, ("b", "p2"): dict(pump), ("c", "p3"): dict(pump)}
    jobs = dict(eng.jobs(symbols, {}))
    assert set(jobs) == {"a", "b"}                            # "tom" har ingen pumpe; "c" har ingen topologi
    assert set(jobs["a"][2]) == {"p1", "v1"} and set(jobs["b"][2]) == {"p2"}
    assert eng.jobs(symbols, {}) == []                        # uændret input: ingen nyt job


# ------------------------------------------------------------------------------------------------ PERF-3c: delt PLC-status

class _FakeDb:
    def __init__(self):
        self.plcs = [{"key": "a", "name": "PLC A"}, {"key": "b", "name": "PLC B"}]
        self.tags = [{"name": "T1", "plc": "a"}, {"name": "T2", "plc": "b"}]

    def list_plcs(self):
        return self.plcs

    def list_tags(self):
        return self.tags


def _manager(calls: list[str] | None = None):
    def status(key):
        if calls is not None:
            calls.append(key)
        return {"state": "error", "message": f"Timeout mod http://10.9.9.9 ({key})", "sse": {"state": "connected"}}
    return SimpleNamespace(db=_FakeDb(), status=status)


def _user(role, drawings=None):
    return CurrentUser("u", role, False, "h", drawings)


def test_shared_status_is_computed_once_and_still_filtered_per_user():
    calls: list[str] = []
    m = _manager(calls)
    eng = _plc_summary(m, _user("engineer"))                  # teknikeren først: den delte kopi har fejlteksten
    op = _plc_summary(m, _user("operator"))
    scoped = _plc_summary(m, _user("operator", frozenset({"x"})), {"a"})
    empty = _plc_summary(m, _user("viewer", frozenset()), set())
    assert sorted(calls) == ["a", "b"]                        # ét kald pr. PLC for alle fire brugere
    assert eng["a"]["message"] == "Timeout mod http://10.9.9.9 (a)" and set(eng) == {"a", "b"}
    assert op["a"] == {"name": "PLC A", "state": "error", "message": "", "sse": "connected"} and set(op) == {"a", "b"}
    assert set(scoped) == {"a"} and "10.9.9.9" not in str(scoped) and "b" not in scoped   # ingen PLC uden for scope
    assert empty == {}
    eng["a"]["message"] = "ændret af kalderen"                # en kalders ændring må ikke slå igennem på de andres
    assert _plc_summary(m, _user("operator"))["a"]["message"] == ""
    assert _plc_summary(m, _user("engineer"))["a"]["message"] == "Timeout mod http://10.9.9.9 (a)"


def test_shared_status_is_recomputed_after_the_ttl(monkeypatch):
    calls: list[str] = []
    m = _manager(calls)
    _plc_summary(m, _user("admin"))
    monkeypatch.setattr(live_ws, "STATUS_TTL_S", 0.0)
    _plc_summary(m, _user("admin"))
    assert len(calls) == 4


def test_allowed_plcs_uses_the_catalog_and_follows_tag_changes(db):
    db.insert_plc("a", {"name": "A", "base_url": "http://x", "username": "u", "enabled": True, "sse_enabled": False, "verify_tls": True})
    db.insert_plc("b", {"name": "B", "base_url": "http://y", "username": "u", "enabled": True, "sse_enabled": False, "verify_tls": True})
    base = {"description": "", "unit": "", "scale": 1.0, "offset": 0.0, "writable": False, "confirm_write": True}
    db.insert_tag("T1", {**base, "source": "a:hr:1", "plc": "a"})
    m = SimpleNamespace(db=db, status=lambda k: {"state": "ok", "message": "", "sse": {"state": "connected"}})
    assert _allowed_plcs(m, {"T1", "findes-ikke"}) == {"a"} and _allowed_plcs(m, None) is None
    db.insert_tag("T2", {**base, "source": "b:hr:2", "plc": "b"})
    assert _allowed_plcs(m, {"T1", "T2"}) == {"a", "b"}       # kataloget følger skrivningen
    queries = []
    real = db._query
    db._query = lambda *a, **k: (queries.append(a[0]), real(*a, **k))[1]      # type: ignore[method-assign]
    _allowed_plcs(m, {"T1"})
    _allowed_plcs(m, {"T1"})
    assert queries == []                                      # ingen SQL pr. kald


# ------------------------------------------------------------------------------------------------ PERF-3d: _names_in

class _Client:
    request_count = 0


def _runtime(specs: list[str]) -> PlcRuntime:
    rt = PlcRuntime("plc1", _Client(), LiveCache(), sse_enabled=False)    # type: ignore[arg-type]
    rt.set_tags([RuntimeTag(f"T{i}", parse_source(s)) for i, s in enumerate(specs)])
    return rt


def _brute(rt: PlcRuntime, kind: str, first: int, last: int, group=None) -> list[str]:
    out = []
    for t in rt._tags:
        s = t.source
        hit = (s.is_external and s.ext_group == group) if group is not None else (s.is_register and not s.is_external and s.kind == kind)
        if hit and s.addr is not None and s.addr <= last and s.addr + s.words > first:
            out.append(t.name)
    return out


def test_names_in_edge_cases():
    rt = _runtime(["plc1:hr:10", "plc1:hr:11:dint", "plc1:hr:20", "plc1:ir:10", "plc1:coil:5", "plc1:rtu:3:hr:10", "plc1:rtu:4:hr:10"])
    assert rt._names_in("hr", 10, 10) == ["T0"]
    assert rt._names_in("hr", 11, 11) == ["T1"]
    assert rt._names_in("hr", 12, 12) == ["T1"]                # 32-bit tag fra 11 dækker også 12
    assert rt._names_in("hr", 13, 19) == []                    # hul
    assert rt._names_in("hr", 0, 9) == [] and rt._names_in("hr", 21, 99) == []
    assert rt._names_in("hr", 0, 255) == ["T0", "T1", "T2"]    # i tags' rækkefølge
    assert rt._names_in("ir", 10, 10) == ["T3"] and rt._names_in("coil", 5, 5) == ["T4"] and rt._names_in("di", 0, 255) == []
    assert rt._names_in("hr", 10, 10, group=("rtu", None, None, 3, "hr")) == ["T5"]
    assert rt._names_in("hr", 0, 99, group=("rtu", None, None, 9, "hr")) == []
    rt.set_tags([RuntimeTag("N", parse_source("plc1:hr:10"))])     # sættes tags om, bygges indekset igen
    assert rt._names_in("hr", 10, 10) == ["N"]


def test_names_in_matches_brute_force_on_random_tags():
    rnd = random.Random(1)
    specs = []
    for _ in range(300):
        kind = rnd.choice(["hr", "ir", "coil", "di"])
        suffix = ":dint" if kind in ("hr", "ir") and rnd.random() < 0.3 else ""
        if rnd.random() < 0.4 and kind in ("hr", "ir"):
            specs.append(f"plc1:rtu:{rnd.randint(1, 3)}:{kind}:{rnd.randint(0, 60)}{suffix}")
        else:
            specs.append(f"plc1:{kind}:{rnd.randint(0, 60)}{suffix}")
    rt = _runtime(specs)
    groups = {t.source.ext_group for t in rt._tags if t.source.is_external}
    for _ in range(400):
        a = rnd.randint(0, 62)
        b = a + rnd.randint(0, 8)
        for kind in ("hr", "ir", "coil", "di"):
            assert rt._names_in(kind, a, b) == _brute(rt, kind, a, b), (kind, a, b)
        for g in groups:
            assert rt._names_in(g[4], a, b, group=g) == _brute(rt, g[4], a, b, g), (g, a, b)


# ------------------------------------------------------------------------------------------------ PERF-4: indekser og præfiks

def test_indexes_exist_and_are_used(db):
    names = {r["name"] for r in db._query("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"bindings_tag", "alarm_state_tag", "alarm_events_ts"} <= names
    plan = " ".join(r["detail"] for r in db._query("EXPLAIN QUERY PLAN DELETE FROM bindings WHERE tag = ?", ("T",)))
    assert "bindings_tag" in plan
    plan = " ".join(r["detail"] for r in db._query("EXPLAIN QUERY PLAN UPDATE alarm_state SET plc = ? WHERE tag = ?", ("p", "T")))
    assert "alarm_state_tag" in plan


def test_prefix_range_matches_only_the_prefix_not_like_wildcards(db):
    assert prefix_range("a.") == ("a.", "a/")
    for k in ("a_b", "axb", "a_", "a%", "A_b", "a_b.c"):
        db.set_meta(k, "1")
    rows = db._query("SELECT key FROM meta WHERE key >= ? AND key < ? ORDER BY key", prefix_range("a_"))
    assert [r["key"] for r in rows] == ["a_", "a_b", "a_b.c"]          # LIKE 'a_%' ville også have ramt "axb" og "A_b"
    assert "axb" in [r["key"] for r in db._query("SELECT key FROM meta WHERE key LIKE 'a_%'")]      # (det gamle LIKE ramte for meget)


def test_meta_prefix_queries_and_restore_leave_lookalike_keys_alone(db):
    db.set_symbol_flow("t1", {"ports": [[0, 0]], "ways": []})
    db.set_symbol_ports("t1", [[0.1, 0.2]])
    db.set_meta("symbolflowX", "{}")                  # ligner præfikset, men uden punktum
    db.set_meta("SymbolFlow.stort", '{"ports": []}')  # LIKE er ufølsom for store/små bogstaver, præfiksopslaget ikke
    db.set_trend_view("Min", {"name": "Min"})
    db.set_setting("trendview", "ikke en visning")
    assert list(db.list_symbol_flow()) == ["t1"] and list(db.list_symbol_ports()) == ["t1"]
    assert [v["name"] for v in db.list_trend_views()] == ["Min"]
    db.replace_project({"plcs": [], "tags": [], "drawings": [], "versions": [], "bindings": [],
                        "symbol_flow": {}, "symbol_ports": {"ny": [[0.0, 0.0]]}})
    assert db.list_symbol_flow() == {} and list(db.list_symbol_ports()) == ["ny"] and db.list_trend_views() == []
    assert db.get_meta("symbolflowX") == "{}" and db.get_meta("SymbolFlow.stort") is not None and db.get_setting("trendview") is not None


# ------------------------------------------------------------------------------------------------ PERF-4: søgekolonnen

def test_search_text_uses_python_lower_for_aeoeaa():
    assert search_text("Tag_ÆØÅ", "PLC1", "Højt NIVEAU") == "tag_æøå\nplc1\nhøjt niveau"


def test_search_column_is_filled_on_insert_and_found_with_aeoeaa(db):
    _event(db, "Niveau_Å", "plc1", "Højt Niveau i BRØND", ts=1.0)
    _event(db, "Pumpe", "plc1", "Stoppet", ts=2.0)
    assert db._query("SELECT search FROM alarm_events ORDER BY id")[0]["search"] == "niveau_å\nplc1\nhøjt niveau i brønd"
    assert [e["tag"] for e in db.list_alarm_events(10, q="BRØND")] == ["Niveau_Å"]
    assert [e["tag"] for e in db.list_alarm_events(10, q="  niveau_å ")] == ["Niveau_Å"]
    assert [e["tag"] for e in db.list_alarm_events(10, q="ÆØÅ")] == []
    assert [e["tag"] for e in db.list_alarm_events(10, q="PLC1")] == ["Pumpe", "Niveau_Å"]
    assert db.list_alarm_events(10, q="findes ikke") == []


def test_search_does_not_match_across_fields(db):
    _event(db, "abc", "def", "ghi")
    assert db.list_alarm_events(10, q="cd") == [] and db.list_alarm_events(10, q="fg") == []
    assert len(db.list_alarm_events(10, q="bc")) == 1 and len(db.list_alarm_events(10, q="def")) == 1
    assert db.list_alarm_events(10, q="c\nd") == []          # et søgeord med linjeskift rammer heller ikke på tværs
    _event(db, "x", "y", "linje1\nlinje2")
    assert len(db.list_alarm_events(10, q="1\nlinje")) == 1  # … men et linjeskift inde i en besked findes stadig


def test_rows_without_search_are_still_found(db):
    _event(db, "Tag", "plc1", "Overløb ÆØÅ")
    db._execute("INSERT INTO alarm_events(ts, key, tag, plc, level, priority, event, message) VALUES (3, 'k2', 'Rå', 'P', 'H', 'low', 'raise', 'Gammel ÆBLE')")
    assert db._query("SELECT search FROM alarm_events ORDER BY id")[1]["search"] is None
    assert [e["tag"] for e in db.list_alarm_events(10, q="æble")] == ["Rå"]
    assert [e["tag"] for e in db.list_alarm_events(10, q="rå")] == ["Rå"]
    assert [e["tag"] for e in db.list_alarm_events(10, q="overløb æøå")] == ["Tag"]


def _make_v23(path):
    """En database som version 6.39 efterlod den: uden søgekolonnen og de nye indekser, schema_version 23."""
    d = Database(path)
    d.close()
    con = sqlite3.connect(path)
    for ix in ("bindings_tag", "alarm_state_tag"):
        con.execute(f"DROP INDEX {ix}")
    con.execute("ALTER TABLE alarm_events DROP COLUMN search")
    con.execute("UPDATE meta SET value = '23' WHERE key = 'schema_version'")
    con.executemany("INSERT INTO alarm_events(ts, key, tag, plc, level, priority, event, value, username, message) "
                    "VALUES (?, 'k', ?, ?, 'H', 'low', 'raise', '1', '', ?)",
                    [(1.0, "Niveau_Å", "PLC1", "Højt NIVEAU i brønd"), (2.0, "", "", "SCADA: ÆØÅ-test"), (3.0, "Pumpe", "Plc2", "Stoppet")])
    con.commit()
    cols = {r[1] for r in con.execute("PRAGMA table_info(alarm_events)")}
    con.close()
    assert "search" not in cols


def test_migration_23_to_24_adds_the_column_backfills_and_keeps_the_data(tmp_path):
    path = tmp_path / "v23.db"
    _make_v23(path)
    assert SCHEMA_VERSION >= 24          # (versionen følger skemabump: 25 = alarm_escalations, NY-4)
    db = Database(path)
    try:
        assert db.get_meta("schema_version") == str(SCHEMA_VERSION)
        assert {r["name"] for r in db._query("SELECT name FROM sqlite_master WHERE type = 'index'")} >= {"bindings_tag", "alarm_state_tag"}
        rows = db._query("SELECT tag, plc, message, search FROM alarm_events ORDER BY id")
        assert [r["message"] for r in rows] == ["Højt NIVEAU i brønd", "SCADA: ÆØÅ-test", "Stoppet"]        # data bevaret uændret
        assert [r["search"] for r in rows] == ["niveau_å\nplc1\nhøjt niveau i brønd", "\n\nscada: æøå-test", "pumpe\nplc2\nstoppet"]
        assert [e["tag"] for e in db.list_alarm_events(10, q="BRØND")] == ["Niveau_Å"]
        assert [e["message"] for e in db.list_alarm_events(10, q="æøå")] == ["SCADA: ÆØÅ-test"]
        assert [e["tag"] for e in db.list_alarm_events(10, q="plc2")] == ["Pumpe"]
    finally:
        db.close()
    db = Database(path)                                            # en ny start gentager hverken ALTER eller backfill (idempotent)
    try:
        assert len(db.list_alarm_events(10)) == 3 and db.get_meta("schema_version") == str(SCHEMA_VERSION)
    finally:
        db.close()


def test_migration_finishes_a_backfill_that_was_interrupted(tmp_path):
    path = tmp_path / "v24.db"
    db = Database(path)
    _event(db, "A", "P", "Æ")
    db.close()
    con = sqlite3.connect(path)
    con.execute("UPDATE alarm_events SET search = NULL")           # kolonnen findes, men backfill nåede ikke at blive færdig
    con.commit()
    con.close()
    db = Database(path)
    try:
        assert db._query("SELECT search FROM alarm_events")[0]["search"] == "a\np\næ"
    finally:
        db.close()


def test_shared_status_follows_catalog_changes_before_the_ttl():
    calls: list[str] = []
    m = _manager(calls)
    m.db.catalog_gen = 1
    _plc_summary(m, _user("admin"))
    _plc_summary(m, _user("admin"))
    assert len(calls) == 2                                          # inden for TTL og samme katalog: genbrugt
    m.db.catalog_gen = 2                                            # PLC slettet/omdøbt
    _plc_summary(m, _user("admin"))
    assert len(calls) == 4


def test_a_failed_backfill_does_not_stop_the_start(tmp_path, caplog):
    path = tmp_path / "v24.db"
    db = Database(path)
    _event(db, "A", "P", "Æble")
    db.close()
    con = sqlite3.connect(path)
    con.execute("UPDATE alarm_events SET search = NULL")
    # UPDATE'et fejler med OperationalError (som ved fuld disk / låst database): triggeren kalder en ukendt funktion
    con.execute("CREATE TRIGGER fail_backfill BEFORE UPDATE ON alarm_events BEGIN SELECT no_such_function(); END")
    con.commit()
    con.close()
    db = Database(path)                                             # starter alligevel
    try:
        assert db._query("SELECT search FROM alarm_events")[0]["search"] is None
        assert "kunne ikke udfyldes" in caplog.text
        assert db.list_alarm_events(10, q="æble")                   # søgningen virker via felterne
    finally:
        db.close()
    con = sqlite3.connect(path)
    con.execute("DROP TRIGGER fail_backfill")
    con.commit()
    con.close()
    db = Database(path)                                             # næste start udfylder
    try:
        assert db._query("SELECT search FROM alarm_events")[0]["search"] == "a\np\næble"
    finally:
        db.close()


def test_alarm_history_rows_do_not_expose_the_search_column(db):
    _event(db, "A", "P", "Æble")
    rows = db.list_alarm_events(10)
    assert rows and all("search" not in r for r in rows)
    assert db.list_alarm_events(10, q="æble")


def test_prefix_range_rejects_unusable_prefixes():
    for bad in ("", "x" + chr(0x10FFFF)):
        with pytest.raises(ValueError):
            prefix_range(bad)


def test_a_downgrade_guard_blocks_the_new_schema(tmp_path):
    from app.storage.db import SchemaTooNew, check_schema_not_newer
    path = tmp_path / "scada.db"
    Database(path).close()
    check_schema_not_newer(path)                                   # samme version: ok
    con = sqlite3.connect(path)
    con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
    con.commit()
    con.close()
    with pytest.raises(SchemaTooNew):
        check_schema_not_newer(path)


def test_search_survives_backup_and_dr_copy_of_the_database_file(tmp_path):
    """Databasekopier (DR/`scada-tool`) er hele SQLite-filen: kolonnen følger med, og en kopi fra før kolonnen migreres ved start."""
    import shutil
    src = tmp_path / "a.db"
    db = Database(src)
    _event(db, "T", "P", "Brønd")
    db.close()
    shutil.copy(src, tmp_path / "b.db")
    copy = Database(tmp_path / "b.db")
    try:
        assert [e["tag"] for e in copy.list_alarm_events(5, q="brønd")] == ["T"]
    finally:
        copy.close()


def test_search_does_not_call_pylower_for_rows_with_search(tmp_path):
    db = Database(tmp_path / "t.db")
    try:
        for i in range(50):
            _event(db, f"T{i}", "P", "Besked", ts=float(i))
        db.list_alarm_events(1)                                  # åbner læseforbindelsen
        calls = []
        db._rconn.create_function("pylower", 1, lambda s: (calls.append(1), s.lower())[1], deterministic=True)   # type: ignore[union-attr]
        assert [e["tag"] for e in db.list_alarm_events(100, q="t7")] == ["T7"]
        assert calls == []                                       # ét instr på `search` — ingen Python-funktion pr. række
    finally:
        db.close()
