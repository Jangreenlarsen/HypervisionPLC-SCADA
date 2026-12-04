"""Bølge 1c: data der lyver og tilstand der tabes ved genstart.

DAT-1 (P-03): en deaktiveret PLC's tags markeres ukendte. DAT-2 (P-01): et 32-bit-tag blandes aldrig af enkelte SSE-ord.
GEN-1 (P-02): en igangværende puls overlever en genstart (hvileværdien skrives igen). GEN-2 (P-05/P-06): ugeprogrammet
skriver ikke blindt ved start, bevarer en manuel overstyring over en genstart og genskriver, når PLC'en har mistet værdien.
"""

import asyncio
import json
from datetime import datetime

import pytest

from app.services.live_cache import LiveCache, LiveValue
from app.services.operate import OperateService
from app.services.plc_runtime import PlcRuntime, RuntimeTag
from app.services.schedule_engine import TZ
from app.services.schedules import ScheduleService
from app.services.tagsource import parse_source
from app.services.write_guard import WriteGuard
from app.storage.db import Database


def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=TZ).timestamp()


def _plc(db, enabled=True):
    db.insert_plc("plc1", {"name": "PLC 1", "base_url": "http://x", "username": "u", "enabled": enabled,
                           "sse_enabled": False, "verify_tls": False})


# ------------------------------------------------------------------------------------------------ DAT-2
class _NoClient:
    async def logout(self):
        pass

    async def close(self):
        pass


def _runtime(tags):
    cache = LiveCache()
    rt = PlcRuntime("plc1", _NoClient(), cache, sse_enabled=False)
    rt.set_tags([RuntimeTag(n, parse_source(src), 1.0, 0.0) for n, src in tags])
    return rt, cache


def test_sse_word_never_mixes_into_a_32bit_tag():
    rt, cache = _runtime([("Energi", "plc1:hr:10:dint"), ("Lav", "plc1:hr:11"), ("Andet", "plc1:hr:20")])
    rt._raw["hr"].update({10: 0x0000, 11: 0xFFFF, 20: 1})       # samlet læsning (højt ord først): 65535
    rt._publish({}, None)
    assert cache.get("Energi").value == 65535
    asyncio.run(rt._on_sse_register("hr", 11, 0))                # lavt ord ruller over til 0 (højt kommer i næste event)
    assert cache.get("Energi").value == 65535                    # IKKE 0 (halvt nyt tal)
    assert cache.get("Lav").value == 0                           # et enkelt-ords tag på samme adresse får værdien
    assert rt._raw["hr"][11] == 0xFFFF                           # den rå værdi ændres kun af den samlede læsning
    asyncio.run(rt._on_sse_register("hr", 20, 7))
    assert rt._raw["hr"][20] == 7 and cache.get("Andet").value == 7


def test_sse_ext_word_never_mixes_into_a_32bit_ext_tag():
    src32 = "plc1:rtu:5:hr:0:dint"
    src16 = "plc1:rtu:5:hr:4"
    rt, cache = _runtime([("Maaler", src32), ("Enkelt", src16)])
    group = parse_source(src32).ext_group
    rt._ext_raw.update({(group, 0): (0, "ok", ""), (group, 1): (0xFFFF, "ok", ""), (group, 4): (3, "ok", "")})
    rt._publish({}, None)
    assert cache.get("Maaler").value == 65535
    rt._on_sse_ext({"src": "rtu", "slave": 5, "type": "hr", "addr": 1, "status": "ok", "value": 0})
    assert cache.get("Maaler").value == 65535 and rt._ext_raw[(group, 1)][0] == 0xFFFF
    rt._on_sse_ext({"src": "rtu", "slave": 5, "type": "hr", "addr": 4, "status": "ok", "value": 9})
    assert cache.get("Enkelt").value == 9


# ------------------------------------------------------------------------------------------------ DAT-1
def test_disabled_plc_marks_its_tags_unknown(tmp_path):
    from app.config import Settings
    from app.services.manager import PlcManager
    from app.storage.secrets import SecretStore

    db = Database(tmp_path / "scada.db")
    _plc(db, enabled=False)
    db.insert_tag("T1", {"source": "plc1:hr:1", "plc": "plc1", "description": "", "unit": "", "scale": 1.0, "offset": 0.0, "writable": False, "confirm_write": False})
    cache = LiveCache()
    cache.update({"T1": LiveValue(value=42, quality="good", ts=1.0)})
    mgr = PlcManager(db, SecretStore(tmp_path / "s.json"), cache, Settings(data_dir=tmp_path))
    asyncio.run(mgr.reload_plc("plc1"))
    v = cache.get("T1")
    assert v.quality == "unknown" and "deaktiveret" in v.error
    assert mgr.status("plc1")["message"] == "PLC'en er deaktiveret"


# ------------------------------------------------------------------------------------------------ GEN-1
class _Client:
    def __init__(self, fail=False):
        self.writes: list[tuple[int, bool]] = []
        self.fail = fail

    async def write_coil(self, addr, value, urgent=False):
        from app.plc.errors import PlcUnreachable
        if self.fail:
            raise PlcUnreachable("nede")
        self.writes.append((addr, value))


class _Runtime:
    def __init__(self, client):
        self.client = client

    def poke(self):
        pass


class _Manager:
    def __init__(self, db, runtimes=None):
        self.db = db
        self.runtimes = runtimes or {}
        self.cache = LiveCache()
        self.write_guard = WriteGuard(db, self.cache)   # NY-12: ingen spærring sat

    def status(self, key):
        return {"message": "stoppet"}


class _Audit:
    def __init__(self):
        self.rows = []

    def record(self, user, ip, action, tag, detail, result, message):
        self.rows.append((user, action, tag, result))

    def begin(self, user, ip, action, tag, detail):
        return None   # intet forsøg gemt → `finish` skriver en almindelig post

    def finish(self, audit_id, user, ip, action, tag, detail, result, message=""):
        self.record(user, ip, action, tag, detail, result, message)


def _pulse_db(tmp_path):
    db = Database(tmp_path / "scada.db")
    _plc(db)
    db.insert_tag("Start", {"source": "plc1:coil:3", "plc": "plc1", "description": "", "unit": "", "scale": 1.0, "offset": 0.0, "writable": True, "confirm_write": False})
    return db


def test_interrupted_pulse_is_reset_after_restart(tmp_path, monkeypatch):
    import app.services.operate as op
    monkeypatch.setattr(op, "RECOVER_RETRY_S", 0.01)
    monkeypatch.setattr(op, "REST_RETRY_S", 0.0)
    db = _pulse_db(tmp_path)
    db.set_pulse_pending("Start", "plc1", "plc1:coil:3", json.dumps(False), 9e12, "forrige")  # død midt i en puls; uret
    # står bevidst LANGT ude i fremtiden (Pi uden RTC: uret kan gå bagud ved opstart) — sessionen afgør, ikke tiden
    client = _Client()
    audit = _Audit()
    svc = OperateService(_Manager(db), audit)
    assert "Start" in svc.stuck                                         # alarmen står straks efter opstart
    assert svc.alarm_conditions(0)[0][0].priority == "high"

    async def run():
        task = asyncio.create_task(svc.recover_pending())
        await asyncio.sleep(0.05)
        assert client.writes == []                                      # PLC'en kører ikke endnu → venter
        svc.manager.runtimes["plc1"] = _Runtime(client)
        await asyncio.wait_for(task, 2)
    asyncio.run(run())
    assert client.writes == [(3, False)]
    assert db.list_pulse_pending() == [] and "Start" not in svc.stuck
    assert ("system:puls-genopretning", "pulse_recover", "Start", "ok") in audit.rows


def test_pulse_is_recorded_while_running_and_stuck_survives_restart(tmp_path, monkeypatch):
    import app.services.operate as op
    from app.services.auth import CurrentUser
    monkeypatch.setattr(op, "REST_RETRY_S", 0.0)
    db = _pulse_db(tmp_path)
    seen = []

    class Recording(_Client):
        async def write_coil(self, addr, value, urgent=False):
            seen.append([dict(r) for r in db.list_pulse_pending()])
            if value is False:
                from app.plc.errors import PlcUnreachable
                raise PlcUnreachable("svarer ikke")
            self.writes.append((addr, value))

    svc = OperateService(_Manager(db, {"plc1": _Runtime(Recording())}), _Audit())
    user = CurrentUser(username="op", role="operator", must_change_password=False, token_hash="")
    with pytest.raises(Exception):
        asyncio.run(svc.pulse(user, "1.2.3.4", "Start", 100))
    assert seen[0] and seen[0][0]["tag"] == "Start"                     # noteret FØR TÆND
    rows = db.list_pulse_pending()
    assert rows and "ikke sættes tilbage" in rows[0]["stuck"]
    again = OperateService(_Manager(db), _Audit())                      # genstart: "ikke nulstillet" står stadig
    assert "ikke sættes tilbage" in again.stuck["Start"][1]


def test_rejected_pulse_leaves_nothing_behind(tmp_path):
    from app.plc.errors import PlcApiError
    from app.services.auth import CurrentUser
    db = _pulse_db(tmp_path)

    class Rejecting(_Client):
        async def write_coil(self, addr, value, urgent=False):
            raise PlcApiError("safe mode", 409)

    svc = OperateService(_Manager(db, {"plc1": _Runtime(Rejecting())}), _Audit())
    user = CurrentUser(username="op", role="operator", must_change_password=False, token_hash="")
    with pytest.raises(Exception):
        asyncio.run(svc.pulse(user, "1.2.3.4", "Start", 100))
    assert db.list_pulse_pending() == []


# ------------------------------------------------------------------------------------------------ GEN-2
PROGRAM = {"name": "Komfort", "tag": "Setpunkt", "enabled": True, "default_value": 17.0,
           "entries": [{"days": [1, 2, 3, 4, 5], "start": "06:00", "end": "22:00", "value": 21.0}], "exceptions": []}


class _Operate:
    def __init__(self, cache):
        self.cache = cache
        self.writes = []

    async def write(self, actor, ip, tag, value, action=""):
        self.writes.append(value)
        self.cache.update({tag: LiveValue(value=value, quality="good", ts=0)})


def _sched(db, cache):
    mgr = _Manager(db)
    mgr.cache = cache
    op = _Operate(cache)
    svc = ScheduleService(db, op, mgr)
    return svc, op


def _sched_db(tmp_path):
    db = Database(tmp_path / "scada.db")
    _plc(db)
    db.insert_tag("Setpunkt", {"source": "plc1:hr:5", "plc": "plc1", "description": "", "unit": "", "scale": 1.0, "offset": 0.0, "writable": True, "confirm_write": False})
    sid = db.insert_schedule(PROGRAM)
    return db, sid


def _good(cache, v):
    cache.update({"Setpunkt": LiveValue(value=v, quality="good", ts=0)})


def test_no_blind_write_before_a_valid_value(tmp_path):
    db, sid = _sched_db(tmp_path)
    cache = LiveCache()                                                 # ingen værdi endnu (SCADA lige startet)
    svc, op = _sched(db, cache)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    assert op.writes == [] and "Venter" in svc._state[sid]["error"]
    _good(cache, 21.0)                                                  # PLC'en har allerede målet
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))
    assert op.writes == [] and svc._state[sid]["done"] is True


def test_manual_override_survives_scada_restart(tmp_path):
    db, sid = _sched_db(tmp_path)
    cache = LiveCache()
    _good(cache, 17.0)
    svc, op = _sched(db, cache)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    assert op.writes == [21.0]
    _good(cache, 19.5)                                                  # operatøren overstyrer
    asyncio.run(svc.tick(at(2026, 10, 5, 9)))
    assert db.list_schedule_states()[sid]["last_seen"] == 19.5
    svc2, op2 = _sched(db, cache)                                       # SCADA genstarter; PLC'en har stadig 19,5
    asyncio.run(svc2.tick(at(2026, 10, 5, 10)))
    assert op2.writes == []


def test_value_lost_during_scada_restart_is_rewritten(tmp_path):
    db, sid = _sched_db(tmp_path)
    cache = LiveCache()
    _good(cache, 17.0)
    svc, op = _sched(db, cache)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))                           # 21 skrevet
    cache2 = LiveCache()
    svc2, op2 = _sched(db, cache2)
    asyncio.run(svc2.tick(at(2026, 10, 5, 9)))                          # endnu ingen værdi: intet skrives
    assert op2.writes == []
    _good(cache2, 0.0)                                                  # PLC'en genstartede med standardværdien 0
    asyncio.run(svc2.tick(at(2026, 10, 5, 9, 1)))
    assert op2.writes == [21.0]


def test_plc_restart_with_comm_loss_rewrites_but_unchanged_value_does_not(tmp_path):
    db, sid = _sched_db(tmp_path)
    cache = LiveCache()
    _good(cache, 17.0)
    svc, op = _sched(db, cache)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    assert op.writes == [21.0]
    cache.mark_comm_error(["Setpunkt"], "nede")
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 1)))
    _good(cache, 21.0)                                                  # tilbage med samme værdi → intet
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 2)))
    assert op.writes == [21.0]
    cache.mark_comm_error(["Setpunkt"], "nede")
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 3)))
    _good(cache, 0.0)                                                   # tilbage efter PLC-genstart → genskriv
    asyncio.run(svc.tick(at(2026, 10, 5, 8, 4)))
    assert op.writes == [21.0, 21.0]


def test_shift_during_downtime_and_edit_reapply(tmp_path):
    db, sid = _sched_db(tmp_path)
    cache = LiveCache()
    _good(cache, 17.0)
    svc, _ = _sched(db, cache)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))                           # 21
    svc2, op2 = _sched(db, cache)
    asyncio.run(svc2.tick(at(2026, 10, 5, 23)))                         # skift til 17 skete, mens SCADA var nede
    assert op2.writes == [17.0]
    svc2._changed(sid)                                                  # redigeret program → gemt tilstand glemmes
    assert sid not in db.list_schedule_states()
    db.delete_schedule(sid)
    assert db.list_schedule_states() == {}


def _old_row(db):
    db.set_pulse_pending("Start", "plc1", "plc1:coil:3", json.dumps(False), 1.0, "forrige")


def test_operator_write_after_restart_cancels_recovery(tmp_path, monkeypatch):
    """Reviewer 2026-11-30: operatøren tænder efter genstarten → genopretningen må ALDRIG slukke bagefter."""
    import app.services.operate as op
    monkeypatch.setattr(op, "RECOVER_RETRY_S", 0.01)
    db = _pulse_db(tmp_path)
    _old_row(db)
    client = _Client()
    svc = OperateService(_Manager(db, {"plc1": _Runtime(client)}), _Audit())
    svc._readback = lambda *a: _none()                                  # ingen tilbagelæsning i denne test
    asyncio.run(svc.write_value("Start", True))
    assert db.list_pulse_pending() == [] and "Start" not in svc.stuck
    asyncio.run(asyncio.wait_for(svc.recover_pending(), 1))
    assert client.writes == [(3, True)]


async def _none():
    return None


def test_changed_source_is_never_written_and_alarm_stays(tmp_path, monkeypatch):
    import app.services.operate as op
    monkeypatch.setattr(op, "RECOVER_RETRY_S", 0.01)
    db = _pulse_db(tmp_path)
    _old_row(db)
    db.update_tag("Start", {"source": "plc1:coil:9"})
    client = _Client()
    audit = _Audit()
    svc = OperateService(_Manager(db, {"plc1": _Runtime(client)}), audit)
    asyncio.run(asyncio.wait_for(svc.recover_pending(), 1))
    assert client.writes == []
    assert "kilde er ændret" in svc.stuck["Start"][1]
    assert any(a[1] == "pulse_recover_abandoned" for a in audit.rows)
    assert db.list_pulse_pending()[0]["stuck"]                         # alarmen står også efter næste genstart


def test_db_error_during_recovery_is_retried(tmp_path, monkeypatch):
    import app.services.operate as op
    monkeypatch.setattr(op, "RECOVER_RETRY_S", 0.01)
    db = _pulse_db(tmp_path)
    _old_row(db)
    client = _Client()
    svc = OperateService(_Manager(db, {"plc1": _Runtime(client)}), _Audit())
    real = db.list_pulse_pending
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database is locked")
        return real()
    monkeypatch.setattr(db, "list_pulse_pending", flaky)
    asyncio.run(asyncio.wait_for(svc.recover_pending(), 1))
    assert client.writes == [(3, False)]


def test_failed_recovery_is_audited_once(tmp_path, monkeypatch):
    import app.services.operate as op
    monkeypatch.setattr(op, "RECOVER_RETRY_S", 0.0)
    monkeypatch.setattr(op, "REST_RETRY_S", 0.0)
    db = _pulse_db(tmp_path)
    _old_row(db)
    client = _Client(fail=True)
    audit = _Audit()
    svc = OperateService(_Manager(db, {"plc1": _Runtime(client)}), audit)

    async def run():
        task = asyncio.create_task(svc.recover_pending())
        await asyncio.sleep(0.05)
        client.fail = False
        await asyncio.wait_for(task, 1)
    asyncio.run(run())
    recov = [a for a in audit.rows if a[1] == "pulse_recover"]
    assert [a[3] for a in recov] == ["error", "ok"]


def test_service_error_at_on_leaves_nothing_behind(tmp_path):
    from app.services.auth import CurrentUser
    from app.services.errors import ServiceError
    db = _pulse_db(tmp_path)

    class Refusing(_Client):
        async def write_coil(self, addr, value, urgent=False):
            raise ServiceError(409, "bundet som input fra DI")

    svc = OperateService(_Manager(db, {"plc1": _Runtime(Refusing())}), _Audit())
    user = CurrentUser(username="op", role="operator", must_change_password=False, token_hash="")
    with pytest.raises(ServiceError):
        asyncio.run(svc.pulse(user, "1.2.3.4", "Start", 100))
    assert db.list_pulse_pending() == []


def test_one_bad_schedule_does_not_stop_the_others(tmp_path):
    db, sid = _sched_db(tmp_path)
    db.insert_tag("Andet", {"source": "plc1:hr:6", "plc": "plc1", "description": "", "unit": "", "scale": 1.0,
                            "offset": 0.0, "writable": True, "confirm_write": False})
    sid2 = db.insert_schedule({**PROGRAM, "name": "B", "tag": "Andet"})
    cache = LiveCache()
    cache.update({"Setpunkt": LiveValue(value="ikke et tal", quality="good", ts=0),
                  "Andet": LiveValue(value=17.0, quality="good", ts=0)})
    svc, op = _sched(db, cache)
    asyncio.run(svc.tick(at(2026, 10, 5, 8)))
    assert op.writes == [21.0] and svc._state[sid2]["done"] is True
