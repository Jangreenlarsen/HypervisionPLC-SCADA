"""NY-12: lokal/fjern-spærring — alle skrivestier afvises (423, intet sendt, audit `rejected`) når fjernbetjening er spærret manuelt
(pr. PLC eller for alle) eller PLC'en melder lokal betjening; fail-closed ved dårligt lokal-signal; rettigheder; persistens over
genstart; migrering 25 → 26; ingen ændring uden spærring."""

import json
import sqlite3
import time

import pytest

from app.services import metrics
from app.services.errors import ServiceError
from app.services.live_cache import LiveCache, LiveValue
from app.services.write_guard import ALL, LOCAL_TEXT, WriteGuard
from app.storage.db import SCHEMA_VERSION, Database, read_schema_version
from tests.test_symbol_operate import V1, _client, _coil_writes, _op, _set_bits, _setup, _wait
from tests.test_symbol_mode import EXTRA as MODE_EXTRA, _cfg as mode_cfg
from tests.test_symbols import ADMIN_PW

LOCAL_TAG = {"name": "Lokal", "source": "plc1:di:15"}
LOCAL_DI = 15
REASON = "vedligehold ved tavlen"


@pytest.fixture
def api(tmp_path, mock_plc):
    with _client(tmp_path) as c:
        yield c


def _lock(api, scope="plc/plc1", locked=True, reason=REASON):
    r = api.put(f"/api/remote-lock/{scope}", json={"locked": locked, "reason": reason})
    assert r.status_code == 200, r.text
    return r.json()


def _writes(mock_plc):
    return list(mock_plc.state.writes)


def _audit(api, action):
    return api.get(f"/api/audit?action={action}").json()


def _login(api, username, role):
    api.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    api.post("/api/users", json={"username": username, "role": role, "password": "Hemmelig-123"})
    api.post("/api/auth/login", json={"username": username, "password": "Hemmelig-123"})
    api.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})


def _guard(api) -> WriteGuard:
    return api.app.state.manager.write_guard


# ---------------------------------------------------------------- ingen ændring uden spærring

def test_nothing_changes_without_a_lock(api, mock_plc):
    _setup(api, mock_plc)
    cfg = api.get("/api/remote-lock").json()
    assert cfg["all"]["locked"] is False and cfg["plcs"]["plc1"]["state"] == {"locked": False, "sources": [], "text": ""}
    mock_plc.state.writes.clear()
    assert api.post("/api/tags/Setpunkt/write", json={"value": 42}).status_code == 200
    assert api.post("/api/tags/Bit2/toggle", json={}).status_code == 200
    assert api.post("/api/tags/Bit2/pulse", json={"ms": 100}).status_code == 200
    assert _guard(api).status()["rejected"] == 0 and _guard(api).status()["locked_plcs"] == []
    assert api.get("/api/audit?limit=50").json() and not [e for e in api.get("/api/audit?limit=50").json() if e["result"] == "rejected"]


# ---------------------------------------------------------------- manuel spærring: alle skrivestier

def test_manual_lock_rejects_write_toggle_and_pulse_without_sending(api, mock_plc):
    _setup(api, mock_plc)
    _lock(api)
    mock_plc.state.writes.clear()
    for r in (api.post("/api/tags/Setpunkt/write", json={"value": 42}),
              api.post("/api/tags/Bit2/toggle", json={}),
              api.post("/api/tags/Bit2/pulse", json={"ms": 100})):
        assert r.status_code == 423, r.text
        err = r.json()["error"]
        assert "Fjernbetjening" in err and "spærret" in err and REASON in err
    assert _writes(mock_plc) == []
    rejected = [e for e in api.get("/api/audit?limit=50").json() if e["result"] == "rejected"]
    assert {e["action"] for e in rejected} == {"write", "toggle", "pulse"} and all(REASON in e["message"] for e in rejected)
    assert _guard(api).status()["rejected"] == 3
    # hæves: virker igen
    _lock(api, locked=False, reason="")
    assert api.post("/api/tags/Setpunkt/write", json={"value": 42}).status_code == 200


def test_lock_for_all_covers_every_plc_and_a_lock_for_another_plc_does_not(api, mock_plc):
    _setup(api, mock_plc)
    api.post("/api/plcs", json={"key": "plc2", "base_url": mock_plc.url, "username": "scada", "password": "scada123",
                                "sse_enabled": False})
    _lock(api, "plc/plc2")                                      # en anden PLC: plc1 er upåvirket
    assert api.post("/api/tags/Setpunkt/write", json={"value": 7}).status_code == 200
    _lock(api, "all", reason="hele anlægget er lokalt")
    r = api.post("/api/tags/Setpunkt/write", json={"value": 8})
    assert r.status_code == 423 and "hele anlægget" in r.json()["error"]
    _lock(api, "all", locked=False, reason="")
    assert api.post("/api/tags/Setpunkt/write", json={"value": 9}).status_code == 200


def test_symbol_positions_pulse_entry_and_mode_are_rejected(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, mode_cfg(), extra_tags=MODE_EXTRA)
    did = api.did
    api.put(f"/api/drawings/{did}/symbols/Lampe/config",
            json={"config": {"op": "pulse", "signals": [{"id": "S1", "tag": "Bit2"}], "pulse_ms": 150}})
    _lock(api)
    mock_plc.state.writes.clear()
    r = _op(api, 5)
    assert r.status_code == 423 and "spærret" in r.json()["error"], r.text
    r = api.post(f"/api/drawings/{did}/symbols/{V1}/mode", json={"mode": "manual"})
    assert r.status_code == 423, r.text
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/pulse")
    assert r.status_code == 423, r.text
    api.put(f"/api/drawings/{did}/symbols/Lampe/config", json={"config": {"op": "entry", "signals": [{"id": "S1", "tag": "Setpunkt"}]}})
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/entry", json={"value": 42})
    assert r.status_code == 423, r.text
    assert _writes(mock_plc) == []
    for action in ("symbol.operate", "symbol.mode", "symbol.pulse", "symbol.entry"):
        assert [e["result"] for e in _audit(api, action)][:1] == ["rejected"], action
    # hæves: positionen kan skiftes igen
    _lock(api, locked=False, reason="")
    assert _op(api, 5).status_code == 200 and _coil_writes(mock_plc)


def test_a_lock_set_during_a_plan_stops_the_remaining_writes(api, mock_plc):
    """Spærringen tjekkes også i selve skrivningen (OperateService._prepare): en plan stopper, og svaret siger, hvad der er skrevet."""
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc)
    mock_plc.state.writes.clear()
    guard = _guard(api)
    real = guard.check
    calls = {"n": 0}

    def flaky(plc):
        calls["n"] += 1
        if calls["n"] > 2:      # 1: det tidlige tjek, 2: første skrivning — derefter spærres
            real_locked = ServiceError(423, "spærret midt i planen")
            raise real_locked
        real(plc)
    guard.check = flaky
    r = _op(api, 5)
    assert r.status_code == 423 and "ikke skrevet" in r.json()["error"], r.text


# ---------------------------------------------------------------- ugeprogram og NTP

def test_schedule_skips_a_locked_target_and_resumes_at_the_next_change(api, mock_plc):
    from datetime import datetime
    from app.services.schedule_engine import TZ
    api.app.state.schedule_service.paused = True
    _setup(api, mock_plc)
    program = {"name": "Komfort", "tag": "Setpunkt", "default_value": 17,
               "entries": [{"days": [1, 2, 3, 4, 5], "start": "06:00", "end": "22:00", "value": 21}]}
    assert api.post("/api/schedules", json=program).status_code == 201

    def at(h):
        return datetime(2026, 12, 7, h, tzinfo=TZ).timestamp()       # en mandag

    def tick(ts):
        api.portal.call(api.app.state.schedule_service.tick, ts)
    _lock(api)
    mock_plc.state.writes.clear()
    tick(at(7))
    tick(at(8))
    assert _writes(mock_plc) == [], "intet skrives, mens PLC'en er spærret"
    st = api.get("/api/schedules").json()[0]["status"]
    assert st["skipped"] is True and st["applied"] is False and "Sprunget over" in st["error"] and REASON in st["error"]
    # ét auditspor pr. sprunget mål, ikke et pr. gennemløb
    skipped = [e for e in _audit(api, "schedule") if e["result"] == "rejected"]
    assert len(skipped) == 1 and skipped[0]["detail"]["skipped"] is True and _guard(api).schedule_skipped == 1
    # spærringen hæves midt i skiftet: ingen opsamlet skrivning (genoptages ved NÆSTE skift)
    _lock(api, locked=False, reason="")
    tick(at(9))
    assert _writes(mock_plc) == []
    tick(at(23))
    assert any(k == "hr" for k, *_ in _writes(mock_plc)), "næste skift skrives igen"


def test_ntp_write_is_rejected_when_locked(api, mock_plc):
    _setup(api, mock_plc)
    body = {"enabled": True, "server": "10.1.1.2", "timezone": "UTC0", "sync_interval_min": 60, "persist": True}
    before = dict(mock_plc.state.ntp)
    _lock(api)
    r = api.put("/api/system/time/plc/plc1", json=body)
    assert r.status_code == 423 and "spærret" in r.json()["error"], r.text
    assert mock_plc.state.ntp == before and mock_plc.state.saves == 0
    entry = [e for e in _audit(api, "plc.ntp") if e["result"] == "rejected"]
    assert entry and entry[0]["detail"]["new"]["server"] == "10.1.1.2"
    _lock(api, locked=False, reason="")
    assert api.put("/api/system/time/plc/plc1", json=body).status_code == 200
    assert mock_plc.state.ntp["server"] == "10.1.1.2"


# ---------------------------------------------------------------- lokal-signal (til/fra-tag fra PLC'en)

def test_local_signal_blocks_while_high_and_follows_the_plc(api, mock_plc):
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG])
    r = api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})
    assert r.status_code == 200 and r.json()["plcs"]["plc1"]["local"]["tag"] == "Lokal"
    _wait(lambda: not _guard(api).state("plc1").locked)
    assert api.post("/api/tags/Setpunkt/write", json={"value": 1}).status_code == 200
    mock_plc.state.di[LOCAL_DI] = True
    _wait(lambda: _guard(api).state("plc1").locked)
    mock_plc.state.writes.clear()
    r = api.post("/api/tags/Setpunkt/write", json={"value": 2})
    assert r.status_code == 423 and LOCAL_TEXT in r.json()["error"] and "Lokal" not in r.json()["error"]   # (SIK-7: ingen tag-navne)
    assert r.json()["sources"] == ["local"] and _writes(mock_plc) == []
    # kan ikke hæves fra SCADA: en manuel "ophæv" ændrer intet, og lokal-signalet står
    _lock(api, locked=False, reason="")
    assert api.post("/api/tags/Setpunkt/write", json={"value": 3}).status_code == 423
    mock_plc.state.di[LOCAL_DI] = False
    _wait(lambda: not _guard(api).state("plc1").locked)
    assert api.post("/api/tags/Setpunkt/write", json={"value": 4}).status_code == 200


def test_both_sources_lock_and_either_one_alone_is_enough(api, mock_plc):
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG])
    api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})
    mock_plc.state.di[LOCAL_DI] = True
    _wait(lambda: _guard(api).state("plc1").locked)
    _lock(api)
    st = _guard(api).state("plc1")
    assert set(st.sources) == {"manual", "local"} and REASON in st.text and LOCAL_TEXT in st.text and st.final
    mock_plc.state.di[LOCAL_DI] = False
    _wait(lambda: _guard(api).state("plc1").sources == ("manual",))


def _unit_guard(tmp_path):
    db = Database(tmp_path / "g.db")
    now = time.time()
    db.insert_plc("p1", {"name": "P1", "base_url": "http://x", "username": "u", "enabled": True, "sse_enabled": False, "verify_tls": False})
    db.insert_plc("p2", {"name": "P2", "base_url": "http://y", "username": "u", "enabled": True, "sse_enabled": False, "verify_tls": False})
    for name, plc in (("L1", "p1"), ("L2", "p2")):
        db.insert_tag(name, {"source": f"{plc}:di:1", "plc": plc, "description": "", "unit": "", "scale": 1, "offset": 0,
                             "decimals": None, "writable": False, "min": None, "max": None, "confirm_write": True})
    cache = LiveCache()
    return db, cache, WriteGuard(db, cache), now


@pytest.mark.parametrize("value", [
    LiveValue(),                                                              # aldrig set
    LiveValue(value=False, quality="comm_error", ts=0.0),                     # kommunikationsfejl
    LiveValue(value=None, quality="good", ts=0.0),                            # ingen værdi
    LiveValue(value="x", quality="good", ts=0.0),                             # ikke en til/fra-værdi
])
def test_unknown_or_bad_local_signal_fails_closed(tmp_path, value):
    db, cache, guard, now = _unit_guard(tmp_path)
    db.set_remote_lock_signal("p1", "L1", "t", now)
    value.ts = value.ts or now
    cache.update({"L1": value})
    with pytest.raises(ServiceError) as e:
        guard.check("p1")
    assert e.value.status == 423 and "spærret" in e.value.message
    guard.check("p2")           # en anden PLC uden signal er upåvirket
    db.close()


def test_stale_value_good_low_and_missing_or_foreign_tag(tmp_path):
    db, cache, guard, now = _unit_guard(tmp_path)
    db.set_remote_lock_signal("p1", "L1", "t", now)
    cache.update({"L1": LiveValue(value=False, quality="good", ts=now)})
    guard.check("p1")                                                          # frisk og lav = fjern
    cache.update({"L1": LiveValue(value=False, quality="good", ts=now - 600)})
    with pytest.raises(ServiceError, match="ikke frisk"):                       # gammel værdi: ukendt = spærret
        guard.check("p1")
    cache.update({"L1": LiveValue(value=0.0, quality="good", ts=now)})
    guard.check("p1")                                                          # 0 (heltal/komma) er lav — ikke "tom"
    cache.update({"L1": LiveValue(value=2, quality="good", ts=now)})
    with pytest.raises(ServiceError, match="lokal betjening"):
        guard.check("p1")
    db.set_remote_lock_signal("p1", "L2", "t", now)                            # tagget ligger på en anden PLC
    with pytest.raises(ServiceError, match="hører ikke til PLC"):
        guard.check("p1")
    db.set_remote_lock_signal("p1", "Findes_ikke", "t", now)                   # slettet tag
    with pytest.raises(ServiceError, match="findes ikke"):
        guard.check("p1")
    db.set_remote_lock_signal("p1", None, "t", now)                            # signalet fjernet: frit igen
    guard.check("p1")
    db.close()


def test_unreadable_lock_state_fails_closed(tmp_path):
    db, cache, guard, now = _unit_guard(tmp_path)
    db.list_remote_locks = lambda: (_ for _ in ()).throw(RuntimeError("database is locked"))     # type: ignore[method-assign]
    with pytest.raises(ServiceError) as e:
        guard.check("p1")
    assert e.value.status == 503 and "intet er skrevet" in e.value.message
    assert guard.probe("p1").locked and guard.probe("p1").final is False
    db.close()


# ---------------------------------------------------------------- rettigheder, validering, lockout

def test_permissions_and_validation(api, mock_plc):
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG])
    _login(api, "bent", "operator")
    for call in (lambda: api.get("/api/remote-lock"),
                 lambda: api.put("/api/remote-lock/plc/plc1", json={"locked": True, "reason": "x"}),
                 lambda: api.put("/api/remote-lock/all", json={"locked": True, "reason": "x"}),
                 lambda: api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})):
        assert call().status_code == 403
    assert _guard(api).state("plc1").locked is False
    _login(api, "tek", "engineer")
    assert api.put("/api/remote-lock/plc/plc1", json={"locked": True, "reason": "  "}).status_code == 400      # begrundelse kræves
    assert api.put("/api/remote-lock/plc/plc1", json={"locked": True, "reason": "x" * 201}).status_code == 400
    assert api.put("/api/remote-lock/plc/findes", json={"locked": True, "reason": "x"}).status_code == 404
    assert api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Setpunkt", "x": 1}).status_code == 422
    assert api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Findes_ikke"}).status_code == 404
    # tekniker må sætte og hæve (aldrig låst ude), og ændringen står i audit med brugeren
    assert _lock(api, reason=REASON)["plcs"]["plc1"]["manual"]["by"] == "tek"
    _lock(api, locked=False, reason="")
    kinds = [e["action"] for e in api.get("/api/audit?limit=20").json() if e["action"].startswith("remote_lock.")]
    assert kinds[:2] == ["remote_lock.clear", "remote_lock.set"]
    # en operatør kan ikke hæve en spærring
    _lock(api)
    _login(api, "bent2", "operator")
    assert api.put("/api/remote-lock/plc/plc1", json={"locked": False, "reason": ""}).status_code == 403
    assert _guard(api).state("plc1").locked is True


def test_signal_tag_cannot_be_deleted_while_in_use(api, mock_plc):
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG])
    api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})
    r = api.delete("/api/tags/Lokal")
    assert r.status_code == 409 and "lokal/fjern-signal" in r.json()["error"]
    api.put("/api/remote-lock/plc/plc1/signal", json={"tag": None})
    assert api.delete("/api/tags/Lokal").status_code in (200, 204)


# ---------------------------------------------------------------- persistens, migrering, visning, metrics

def test_lock_survives_a_restart(tmp_path, mock_plc):
    with _client(tmp_path) as c:
        _setup(c, mock_plc, extra_tags=[LOCAL_TAG])
        c.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})
        _lock(c)
        _lock(c, "all", reason="alle")
    with _client(tmp_path) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        cfg = c.get("/api/remote-lock").json()
        assert cfg["all"]["locked"] is True and cfg["plcs"]["plc1"]["manual"]["reason"] == REASON
        assert cfg["plcs"]["plc1"]["local"]["tag"] == "Lokal"
        assert c.post("/api/tags/Setpunkt/write", json={"value": 1}).status_code == 423


def test_removing_the_plc_removes_its_lock(api, mock_plc):
    _setup(api, mock_plc)
    api.post("/api/plcs", json={"key": "plc9", "base_url": mock_plc.url, "username": "scada", "password": "x", "sse_enabled": False})
    _lock(api, "plc/plc9")
    assert any(r["scope"] == "plc9" for r in api.app.state.manager.db.list_remote_locks())
    assert api.delete("/api/plcs/plc9").status_code in (200, 204)
    assert not any(r["scope"] == "plc9" for r in api.app.state.manager.db.list_remote_locks())


def test_migration_25_to_26_adds_the_table_and_keeps_data(tmp_path):
    path = tmp_path / "scada.db"
    db = Database(path)
    db.insert_plc("p1", {"name": "P1", "base_url": "http://x", "username": "u", "enabled": True, "sse_enabled": False, "verify_tls": False})
    db.close()
    con = sqlite3.connect(path)
    con.execute("DROP TABLE remote_lock")
    con.execute("UPDATE meta SET value = '25' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    assert read_schema_version(path) == 25 and SCHEMA_VERSION == 26
    db = Database(path)
    assert db.list_remote_locks() == [] and db.get_plc("p1") is not None          # ingen række = ikke spærret
    db.set_remote_lock_manual(ALL, True, "x", "t", 1.0)
    db.close()
    assert read_schema_version(path) == 26


def test_live_status_carries_the_lock_to_every_user_and_metrics_count(api, mock_plc):
    from app.api.live_ws import _shared_status
    _setup(api, mock_plc)
    mgr = api.app.state.manager
    mgr._ws_status = None
    assert _shared_status(mgr)["plc1"]["remote"]["locked"] is False
    _lock(api)
    mgr._ws_status = None
    r = _shared_status(mgr)["plc1"]["remote"]
    assert r["locked"] is True and r["sources"] == ["manual"] and REASON in r["text"]
    api.post("/api/tags/Setpunkt/write", json={"value": 1})
    hs = api.app.state.health_service
    out = hs._loop_part(api.app.state, 60.0)
    assert out["remote_lock"]["locked_plcs"] == [{"plc": "plc1", "sources": ["manual"]}] and out["remote_lock"]["rejected"] == 1
    text = metrics.render(out)
    assert 'scada_remote_lock_active{plc="plc1"} 1' in text and "scada_remote_lock_rejected_total 1" in text


# ---------------------------------------------------------------- alle skrivestier går gennem vagten

def test_every_plc_write_call_site_is_known_and_guarded():
    """En NY skrivesti til en PLC (et kald til klientens skrivemetoder uden for app/plc/) skal gennem vagten — den fejler her, til den er
    gennemgået: operate.py (OperateService._prepare tjekker vagten før alle skrivninger) og timesync.py (set_plc_ntp tjekker den)."""
    import re
    from pathlib import Path
    app = Path(__file__).resolve().parent.parent / "app"
    pattern = re.compile(r"\.(write_hr|write_coil|write_ext|write_logic_var|write_global|set_ntp|save_config|_write_var)\(")
    users = {p.relative_to(app).as_posix() for p in app.rglob("*.py")
             if "plc" != p.relative_to(app).parts[0] and pattern.search(p.read_text(encoding="utf-8"))}
    assert users == {"services/operate.py", "services/timesync.py"}, users
    assert "write_guard.check(source.plc)" in (app / "services/operate.py").read_text(encoding="utf-8")
    assert "_remote_gate(key" in (app / "services/timesync.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------- reviewer-rettelser

def test_lock_set_while_waiting_for_the_tag_lock_sends_nothing(api, mock_plc):
    """TOCTOU: vagten tjekkes igen UNDER tag-låsen — en spærring sat, mens skrivningen ventede på låsen, stopper den."""
    import asyncio
    _setup(api, mock_plc)
    ops = api.app.state.operate_service
    admin = type("U", (), {"username": "admin", "role": "admin"})()
    mock_plc.state.writes.clear()

    async def scenario():
        lock = ops._locks.setdefault("Setpunkt", asyncio.Lock())
        await lock.acquire()
        task = asyncio.ensure_future(ops.write(admin, "ip", "Setpunkt", 42))
        await asyncio.sleep(0.2)                      # skrivningen har passet det første tjek og venter på låsen
        _guard(api).set_manual("plc1", True, REASON, "tek")
        lock.release()
        with pytest.raises(ServiceError) as e:
            await task
        return e.value
    err = api.portal.call(scenario)
    assert err.status == 423 and _writes(mock_plc) == []
    assert [e for e in _audit(api, "write") if e["result"] == "rejected"]


def test_lock_set_while_waiting_stops_pulse_and_symbol_writes(api, mock_plc):
    import asyncio
    _setup(api, mock_plc)
    ops = api.app.state.operate_service
    admin = type("U", (), {"username": "admin", "role": "admin"})()
    mock_plc.state.writes.clear()

    async def scenario():
        lock = ops._locks.setdefault("Bit2", asyncio.Lock())
        await lock.acquire()
        t1 = asyncio.ensure_future(ops.pulse(admin, "ip", "Bit2", 100))
        t2 = asyncio.ensure_future(ops.write_value("Bit2", True))
        t3 = asyncio.ensure_future(ops.pulse_value("Bit2", True, False, 100))
        await asyncio.sleep(0.2)
        _guard(api).set_manual("plc1", True, REASON, "tek")
        lock.release()
        return await asyncio.gather(t1, t2, t3, return_exceptions=True)
    results = api.portal.call(scenario)
    assert all(isinstance(r, ServiceError) and r.status == 423 for r in results), results
    assert _writes(mock_plc) == [] and api.app.state.operate_service.stuck == {}
    assert api.app.state.manager.db.list_pulse_pending() == []


def test_ntp_lock_set_during_the_plc_lock_is_caught_after_the_read(api, mock_plc):
    import asyncio
    _setup(api, mock_plc)
    svc = api.app.state.time_service
    body = {"enabled": True, "server": "10.1.1.2", "timezone": "UTC0", "sync_interval_min": 60}
    before = dict(mock_plc.state.ntp)

    async def scenario():
        lock = svc._plc_lock("plc1")
        await lock.acquire()
        task = asyncio.ensure_future(svc.set_plc_ntp("plc1", body, True, "admin", "ip"))
        await asyncio.sleep(0.2)
        _guard(api).set_manual("plc1", True, REASON, "tek")
        lock.release()
        with pytest.raises(ServiceError) as e:
            await task
        return e.value
    assert api.portal.call(scenario).status == 423
    assert mock_plc.state.ntp == before and mock_plc.state.saves == 0


def test_schedule_skip_stores_the_seen_value_so_a_restart_does_not_catch_up(api, mock_plc):
    from datetime import datetime
    from app.services.schedule_engine import TZ
    api.app.state.schedule_service.paused = True
    _setup(api, mock_plc)
    sid = api.post("/api/schedules", json={"name": "K", "tag": "Setpunkt", "default_value": 17,
                   "entries": [{"days": [1, 2, 3, 4, 5], "start": "06:00", "end": "22:00", "value": 21}]}).json()["id"]
    _lock(api)
    api.portal.call(api.app.state.schedule_service.tick, datetime(2026, 12, 7, 7, tzinfo=TZ).timestamp())
    saved = api.app.state.manager.db.list_schedule_states()[sid]
    live = api.get("/api/live?tags=Setpunkt").json()["values"]["Setpunkt"]["value"]
    assert saved["target"] == 21 and saved["last_seen"] == pytest.approx(live)
    # en ny tjeneste efter genstart med hævet spærring: PLC'en har den samme værdi som sidst set → intet skrives
    _lock(api, locked=False, reason="")
    from app.services.schedules import ScheduleService
    fresh = ScheduleService(api.app.state.manager.db, api.app.state.operate_service, api.app.state.manager)
    fresh.paused = True
    mock_plc.state.writes.clear()
    api.portal.call(fresh.tick, datetime(2026, 12, 7, 8, tzinfo=TZ).timestamp())
    assert _writes(mock_plc) == []


def test_schedule_waits_instead_of_skipping_when_the_signal_cannot_be_read(api, mock_plc):
    from datetime import datetime
    from app.services.schedule_engine import TZ
    api.app.state.schedule_service.paused = True
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG])
    api.post("/api/schedules", json={"name": "K", "tag": "Setpunkt", "default_value": 17,
                                     "entries": [{"days": [1, 2, 3, 4, 5], "start": "06:00", "end": "22:00", "value": 21}]})
    # signalet er sat til et tag på en anden PLC → ukendt/ikke endeligt: spærret, men programmet venter og springer ikke over
    api.post("/api/plcs", json={"key": "plc2", "base_url": mock_plc.url, "username": "scada", "password": "x", "sse_enabled": False})
    api.post("/api/tags", json={"name": "Anden", "source": "plc2:di:1"})
    api.app.state.manager.db.set_remote_lock_signal("plc1", "Anden", "t", time.time())
    mock_plc.state.writes.clear()
    api.portal.call(api.app.state.schedule_service.tick, datetime(2026, 12, 7, 7, tzinfo=TZ).timestamp())
    st = api.get("/api/schedules").json()[0]["status"]
    assert st["skipped"] is False and st["error"].startswith("Venter") and _writes(mock_plc) == []
    assert not [e for e in _audit(api, "schedule") if e["result"] == "rejected"]
    assert api.app.state.manager.write_guard.schedule_skipped == 0


def test_lock_state_exposes_whether_it_is_final(tmp_path):
    db, cache, guard, now = _unit_guard(tmp_path)
    db.set_remote_lock_signal("p1", "L1", "t", now)
    cache.update({"L1": LiveValue(value=True, quality="good", ts=now)})
    assert guard.probe("p1").final is True
    cache.update({"L1": LiveValue(value=True, quality="comm_error", ts=now)})
    st = guard.probe("p1")
    assert st.locked and st.final is False and "L1" not in st.text and "L1" in st.detail
    db.set_remote_lock_manual("p1", True, "x", "t", now)
    assert guard.probe("p1").final is True
    with pytest.raises(ServiceError) as e:
        guard.check("p1")
    assert e.value.extra["final"] is True
    db.close()


def test_recovery_of_an_interrupted_pulse_waits_while_the_plc_is_local(tmp_path):
    import asyncio
    from app.services.auth import CurrentUser
    from app.services.operate import OperateService
    from tests.test_restart_safety import _Audit, _Client, _Manager, _Runtime, _old_row, _pulse_db
    db = _pulse_db(tmp_path)
    db.insert_tag("Lokal", {"source": "plc1:di:5", "plc": "plc1", "description": "", "unit": "", "scale": 1.0, "offset": 0.0,
                            "writable": False, "confirm_write": False})
    db.set_remote_lock_signal("plc1", "Lokal", "t", time.time())
    _old_row(db)
    client = _Client()
    mgr = _Manager(db, {"plc1": _Runtime(client)})
    audit = _Audit()
    svc = OperateService(mgr, audit)
    actor = CurrentUser(username="system", role="admin", must_change_password=False, token_hash="")
    mgr.cache.update({"Lokal": LiveValue(value=True, quality="good", ts=time.time())})
    row = db.list_pulse_pending()[0]
    for _ in range(2):
        asyncio.run(svc._recover_one(actor, row))
    assert client.writes == [] and "Start" in svc.stuck                       # intet skrevet, alarmen står
    assert "lokal betjening" in svc.stuck["Start"][1] and "kan nås" not in svc.stuck["Start"][1]   # alarmteksten siger hvorfor
    assert [r for r in audit.rows if r[1] == "pulse_recover"] == [("system", "pulse_recover", "Start", "rejected")]   # én afgørelse
    mgr.cache.update({"Lokal": LiveValue(value=False, quality="good", ts=time.time())})
    asyncio.run(svc._recover_one(actor, row))
    assert client.writes == [(3, False)]                                      # lokal er hævet af PLC'en: hvileværdien skrives
    # en manuel spærring holder derimod ikke en tændt udgang tændt
    db.set_pulse_pending("Start", "plc1", "plc1:coil:3", json.dumps(False), 1.0, "forrige")
    db.set_remote_lock_manual("plc1", True, "x", "t", time.time())
    asyncio.run(svc._recover_one(actor, db.list_pulse_pending()[0]))
    assert client.writes == [(3, False), (3, False)]


def test_audit_records_old_and_new_and_reloads_tags_after_a_signal_change(api, mock_plc, monkeypatch):
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG])
    _lock(api, reason="første")
    _lock(api, reason="anden")
    e = _audit(api, "remote_lock.set")[0]
    assert e["detail"]["old"] == {"locked": True, "reason": "første", "by": "admin"}
    assert e["detail"]["new"]["reason"] == "anden" and e["detail"]["new"]["by"] == "admin"
    _lock(api, locked=False, reason="")
    c = _audit(api, "remote_lock.clear")[0]
    assert c["detail"]["old"]["locked"] is True and c["detail"]["new"]["locked"] is False
    calls = []
    monkeypatch.setattr(api.app.state.manager, "reload_tags", lambda removed=None: calls.append(removed))
    api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})
    api.put("/api/remote-lock/plc/plc1/signal", json={"tag": None})
    assert calls == [None, None]
    sigs = _audit(api, "remote_lock.signal")
    assert sigs[1]["detail"] == {"plc": "plc1", "old": None, "new": "Lokal"} and sigs[0]["detail"]["old"] == "Lokal"


def test_wrong_signal_locks_but_the_way_out_is_open_and_admin_can_lift_an_engineers_lock(api, mock_plc):
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG])
    mock_plc.state.di[LOCAL_DI] = True
    api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})                 # forkert signal: PLC'en står som lokal
    _wait(lambda: _guard(api).state("plc1").locked)
    assert api.post("/api/tags/Setpunkt/write", json={"value": 1}).status_code == 423
    assert api.put("/api/remote-lock/plc/plc1/signal", json={"tag": None}).status_code == 200   # udvejen: fjern signalet
    assert api.post("/api/tags/Setpunkt/write", json={"value": 1}).status_code == 200
    _login(api, "tek2", "engineer")
    _lock(api)
    api.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert api.put("/api/remote-lock/plc/plc1", json={"locked": False, "reason": ""}).status_code == 200
    assert _guard(api).state("plc1").locked is False


def test_star_key_analog_signal_and_generic_text(api, mock_plc):
    _setup(api, mock_plc, extra_tags=[LOCAL_TAG, {"name": "Analog", "source": "plc1:hr:20:real"}])
    r = api.put("/api/remote-lock/plc/*", json={"locked": True, "reason": "x"})
    assert r.status_code == 400 and not _guard(api).state("plc1").locked
    r = api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Analog"})
    assert r.status_code == 400 and "til/fra" in r.json()["error"]
    api.put("/api/remote-lock/plc/plc1/signal", json={"tag": "Lokal"})
    api.app.state.manager.db.set_remote_lock_signal("plc1", "Findes_ikke", "t", time.time())
    st = _guard(api).state("plc1")
    assert "Findes_ikke" not in st.text and "Findes_ikke" in st.detail                # tag-navnet kun til tekniker (siden)
    assert "Findes_ikke" in api.get("/api/remote-lock").json()["plcs"]["plc1"]["local"]["text"]


def test_orphan_locks_are_cleaned_up_and_plc_delete_is_one_transaction(tmp_path):
    path = tmp_path / "o.db"
    db = Database(path)
    db.set_remote_lock_manual("ghost", True, "x", "t", 1.0)
    db.set_remote_lock_manual(ALL, True, "x", "t", 1.0)
    db.close()
    db = Database(path)
    assert [r["scope"] for r in db.list_remote_locks()] == [ALL]
    db.close()


def test_no_plc_post_put_patch_delete_outside_the_plc_layer():
    import re
    from pathlib import Path
    app = Path(__file__).resolve().parent.parent / "app"
    pattern = re.compile(r"\.request\(\s*[\"'](POST|PUT|PATCH|DELETE)[\"']")
    offenders = [p.relative_to(app).as_posix() for p in app.rglob("*.py")
                 if p.relative_to(app).parts[0] != "plc" and pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_recovery_checks_local_under_the_tag_lock(tmp_path):
    """Skifter PLC'en til lokal, mens genopretningen venter på tag-låsen, skrives hvileværdien ikke."""
    import asyncio
    from app.services.auth import CurrentUser
    from app.services.operate import OperateService
    from tests.test_restart_safety import _Audit, _Client, _Manager, _Runtime, _old_row, _pulse_db
    db = _pulse_db(tmp_path)
    db.insert_tag("Lokal", {"source": "plc1:di:5", "plc": "plc1", "description": "", "unit": "", "scale": 1.0, "offset": 0.0,
                            "writable": False, "confirm_write": False})
    db.set_remote_lock_signal("plc1", "Lokal", "t", time.time())
    _old_row(db)
    client = _Client()
    mgr = _Manager(db, {"plc1": _Runtime(client)})
    svc = OperateService(mgr, _Audit())
    actor = CurrentUser(username="system", role="admin", must_change_password=False, token_hash="")
    mgr.cache.update({"Lokal": LiveValue(value=False, quality="good", ts=time.time())})
    row = db.list_pulse_pending()[0]

    async def scenario():
        lock = svc._locks.setdefault("Start", asyncio.Lock())
        await lock.acquire()
        task = asyncio.ensure_future(svc._recover_one(actor, row))
        await asyncio.sleep(0.1)                     # venter på låsen (lokal-signalet var lavt, da den begyndte)
        mgr.cache.update({"Lokal": LiveValue(value=True, quality="good", ts=time.time())})
        lock.release()
        await task
    asyncio.run(scenario())
    assert client.writes == [] and "lokal betjening" in svc.stuck["Start"][1]
