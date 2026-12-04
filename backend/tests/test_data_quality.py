"""Bølge 3a: PLC-data der lyver eller kommer for sent.

DAT-3 (P-04): en død PLC opdages på sekunder. DAT-4 (P-07): COMM-alarmer ryddes ikke falsk under start/genindlæsning.
DAT-5 (P-08): et ældre poll-svar overskriver ikke en nyere SSE-værdi. DAT-6 (P-13): forældede eksterne værdier er ikke
*good*. DAT-7 (P-09): to samtidige genindlæsninger af en PLC efterlader ikke en forældreløs runtime.
"""

import asyncio
import json
import time

import httpx
import pytest

from app.config import Settings
from app.plc.client import PlcClient
from app.plc.errors import PlcUnreachable
from app.services.live_cache import LiveCache
from app.services.plc_runtime import PlcRuntime, RuntimeTag
from app.services.tagsource import parse_source
from app.storage.db import Database
from tests.test_alarms import _active, _wait, api  # noqa: F401  (fixture)


def _tags(*specs):
    return [RuntimeTag(name, parse_source(src)) for name, src in specs]


def _runtime(mock_plc, **kw):
    client = PlcClient(mock_plc.url, "scada", "scada123", rate=50, burst=50)
    return PlcRuntime("plc1", client, LiveCache(), sse_enabled=False, **kw), client


# ------------------------------------------------------------------------------------------------ DAT-3
@pytest.mark.anyio
async def test_dead_plc_aborts_the_cycle_after_two_unanswered_calls(mock_plc):
    rt, client = _runtime(mock_plc)
    rt.set_tags(_tags(("A", "plc1:hr:1"), ("B", "plc1:coil:0"), ("C", "plc1:di:0"), ("S", "plc1:logic:1:Niveau")))
    await rt.poll_once()
    calls = []

    async def silent(*a, **_k):
        calls.append(a)
        raise PlcUnreachable("PLC'en svarede ikke inden for tidsgrænsen (test)")

    client.read_bulk = silent  # type: ignore[method-assign]
    client.logic_program = silent  # type: ignore[method-assign]
    with pytest.raises(PlcUnreachable):
        await rt.poll_once()
    assert len(calls) == 2   # ikke alle fire kald, der hver ville vente på sin timeout
    await client.close()


@pytest.mark.anyio
async def test_refused_connection_aborts_at_once(mock_plc):
    rt, client = _runtime(mock_plc)
    rt.set_tags(_tags(("A", "plc1:hr:1"), ("B", "plc1:coil:0"), ("S", "plc1:logic:1:Niveau")))
    calls = []

    async def refused(*a, **_k):
        calls.append(a)
        raise PlcUnreachable("Kan ikke forbinde til PLC (test)", connect=True)

    client.read_bulk = refused  # type: ignore[method-assign]
    with pytest.raises(PlcUnreachable):
        await rt.poll_once()
    assert len(calls) == 1
    await client.close()


@pytest.mark.anyio
async def test_one_slow_first_call_is_still_isolated(mock_plc):
    mock_plc.state.coils[0] = True
    rt, client = _runtime(mock_plc)
    rt.set_tags(_tags(("A", "plc1:hr:1"), ("B", "plc1:coil:0")))
    real = client.read_bulk

    async def slow_hr(kind, start, count):
        if kind == "hr":
            raise PlcUnreachable("timeout (test)")
        return await real(kind, start, count)

    client.read_bulk = slow_hr  # type: ignore[method-assign]
    await rt.poll_once()   # første kald uden svar, andet lykkes: kun HR's tags er tabt
    assert rt.cache.get("A").quality == "comm_error" and rt.cache.get("B").quality == "good"
    assert rt.status.state == "ok"
    await client.close()


@pytest.mark.anyio
async def test_plc_stalling_mid_cycle_aborts_after_two_unanswered_in_a_row(mock_plc):
    rt, client = _runtime(mock_plc)
    rt.set_tags(_tags(("A", "plc1:hr:1"), ("B", "plc1:coil:0"), ("C", "plc1:di:0"),
                      ("S1", "plc1:logic:1:Niveau"), ("S2", "plc1:logic:2:X")))
    real, calls = client.read_bulk, []

    async def stall_after_hr(kind, start, count):
        if kind == "hr":
            return await real(kind, start, count)
        calls.append(kind)
        raise PlcUnreachable("timeout (test)")

    client.read_bulk = stall_after_hr  # type: ignore[method-assign]
    client.logic_program = stall_after_hr  # type: ignore[method-assign]
    with pytest.raises(PlcUnreachable):
        await rt.poll_once()
    assert len(calls) == 2   # HR lykkedes, så gik PLC'en i stå: ikke alle resterende kald venter deres timeout
    await client.close()


@pytest.mark.anyio
async def test_one_refused_connect_after_success_is_isolated(mock_plc):
    rt, client = _runtime(mock_plc)
    rt.set_tags(_tags(("A", "plc1:hr:1"), ("B", "plc1:coil:0")))
    real = client.read_bulk

    async def refuse_coil(kind, start, count):
        if kind == "coil":
            raise PlcUnreachable("Kan ikke forbinde (test)", connect=True)
        return await real(kind, start, count)

    client.read_bulk = refuse_coil  # type: ignore[method-assign]
    await rt.poll_once()
    assert rt.cache.get("A").quality == "good" and rt.cache.get("B").quality == "comm_error"
    await client.close()


@pytest.mark.parametrize("exc, connect", [
    (httpx.ConnectError("refused"), True),
    (httpx.ConnectTimeout("connect timeout"), True),
    (httpx.ReadTimeout("read timeout"), False),
])
def test_client_marks_connection_errors(exc, connect):
    def handler(request):
        raise exc

    async def go():
        c = PlcClient("http://plc", "u", "p", transport=httpx.MockTransport(handler))
        try:
            await c.read_bulk("hr", 0, 1)
        finally:
            await c.close()

    with pytest.raises(PlcUnreachable) as ei:
        asyncio.run(go())
    assert ei.value.connect is connect


def test_settling_states(tmp_path):
    from app.services.manager import PlcManager
    from app.storage.secrets import SecretStore

    mgr = PlcManager(Database(tmp_path / "scada.db"), SecretStore(tmp_path / "s.json"), LiveCache(),
                     Settings(data_dir=tmp_path))
    assert mgr.settling("plc1") is True                 # serveren er lige startet: PLC'en er ikke startet endnu
    mgr._not_started["plc1"] = "PLC'en er deaktiveret"
    assert mgr.settling("plc1") is False

    class _Rt:
        def __init__(self, state, tags):
            self.status = type("S", (), {"state": state})()
            self.has_tags = tags

    mgr.runtimes["plc1"] = _Rt("connecting", True)       # type: ignore[assignment]
    assert mgr.settling("plc1") is True
    mgr.runtimes["plc1"] = _Rt("connecting", False)      # type: ignore[assignment]
    assert mgr.settling("plc1") is False                # uden tags kommer første cyklus aldrig
    mgr.runtimes["plc1"] = _Rt("error", True)            # type: ignore[assignment]
    assert mgr.settling("plc1") is False
    mgr.runtimes.clear()

    async def boom(key):
        raise RuntimeError("test")

    mgr._reload_locked = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        asyncio.run(mgr.reload_plc("plc1"))
    assert "plc1" not in mgr._reloading                 # ryddes også, når genindlæsningen fejler


# ------------------------------------------------------------------------------------------------ DAT-5
@pytest.mark.anyio
async def test_older_poll_answer_does_not_overwrite_newer_sse_value(mock_plc):
    rt, client = _runtime(mock_plc)
    rt.set_tags(_tags(("DI", "plc1:coil:3")))
    await rt.poll_once()
    assert rt.cache.get("DI").value is False

    async def poll_racing_sse(kind, start, count):
        old = {start + i: 0 for i in range(count)}         # PLC'en svarede, før DI'et skiftede …
        await rt._on_sse_register("coil", 3, 1)            # … og SSE melder ændringen, mens svaret er undervejs
        return old

    client.read_bulk = poll_racing_sse  # type: ignore[method-assign]
    await rt.poll_once()
    assert rt.cache.get("DI").value is True   # ingen ON → OFF → ON
    client.read_bulk = lambda kind, start, count: _const({start + i: 0 for i in range(count)})  # type: ignore[method-assign]
    await rt.poll_once()
    assert rt.cache.get("DI").value is False  # et senere poll-svar gælder igen
    await client.close()


async def _const(v):
    return v


# ------------------------------------------------------------------------------------------------ DAT-6
class _ExtClient:
    def __init__(self):
        self.answer = [(7, "ok", 100)]

    async def read_ext(self, base, kind, start, count, **_kw):
        return list(self.answer)


def _ext_rt(**kw):
    rt = PlcRuntime("plc1", _ExtClient(), LiveCache(), sse_enabled=False, **kw)  # type: ignore[arg-type]
    rt.set_tags(_tags(("X", "plc1:rtu:90:hr:0")))
    return rt


async def _ext_poll(rt):
    rt._ext_last = 0.0
    await rt.poll_once()


@pytest.mark.anyio
async def test_old_external_value_from_plc_cache_is_not_good():
    rt = _ext_rt()
    await _ext_poll(rt)
    assert rt.cache.get("X").quality == "good" and rt.cache.get("X").value == 7
    rt.client.answer = [(7, "ok", 45_000)]   # PLC'ens cache-værdi er 45 s gammel: slaven har ikke svaret længe
    await _ext_poll(rt)
    v = rt.cache.get("X")
    assert v.quality == "comm_error" and v.value == 7 and "Forældet" in v.error and "RS485-slave 90" in v.error


@pytest.mark.anyio
async def test_pending_after_ok_ages_out():
    rt = _ext_rt()
    await _ext_poll(rt)
    rt.client.answer = [(None, "pending", None)]
    await _ext_poll(rt)
    assert rt.cache.get("X").quality == "good"          # kort pending: sidste værdi gælder stadig
    for k in rt._ext_at:                                # tiden går (uden at testen afhænger af maskinens hastighed)
        rt._ext_at[k] -= rt.ext_stale_s + 1
    await _ext_poll(rt)
    v = rt.cache.get("X")
    assert v.quality == "comm_error" and v.value == 7   # men ikke i det uendelige
    rt.client.answer = [(8, "ok", 20)]
    await _ext_poll(rt)
    assert rt.cache.get("X").quality == "good" and rt.cache.get("X").value == 8


@pytest.mark.anyio
async def test_stale_external_area_is_partial_so_the_alarm_is_raised_and_clears_again():
    """En død slave, PLC'en bliver ved med at svare ok for (stigende age_ms), skal give plc:<nøgle>:partial."""
    from app.services.alarms import AlarmService
    rt = _ext_rt()
    await _ext_poll(rt)
    assert rt.status.partial == []
    rt.client.answer = [(7, "ok", 45_000)]
    await _ext_poll(rt)
    assert rt.cache.get("X").quality == "comm_error"
    assert len(rt.status.partial) == 1 and "Forældet" in rt.status.partial[0]["message"] and rt.status.partial[0]["tags"] == 1
    plc = {"key": "plc1", "name": "PLC 1"}
    problems = AlarmService._comm_problems(plc, {"state": "ok", "message": "", "partial": rt.status.partial})
    assert [k for k, _ in problems] == ["plc:plc1:partial"] and "Forældet" in problems[0][1]
    rt.client.answer = [(7, "ok", 20)]                  # slaven svarer igen
    await _ext_poll(rt)
    assert rt.status.partial == [] and rt._partial == {}


@pytest.mark.anyio
async def test_stale_external_area_is_quiet_right_after_a_plc_restart():
    rt = _ext_rt()
    await _ext_poll(rt)
    now = time.monotonic()
    rt.note_uptime(600_000, now - 30.0)
    rt.note_uptime(5_000, now)                       # genstart opdaget: PLC'en skal have tid til at læse slaverne igen
    rt.client.answer = [(7, "ok", 45_000)]
    await _ext_poll(rt)
    assert rt.cache.get("X").quality == "comm_error"    # tagget vises som forældet som før ...
    assert rt.status.partial == []                       # ... men der er endnu ingen alarm
    rt._ext_epoch -= rt.ext_stale_s + 1                  # tiden går
    await _ext_poll(rt)
    assert len(rt.status.partial) == 1


@pytest.mark.anyio
async def test_stale_area_is_logged_once_and_kept_through_a_reconnect(caplog):
    """Reviewer: ingen log pr. poll, så længe slaven er død; og en allerede stående alarm ryddes ikke (og rejses ikke igen som ny
    ukvitteret) af en genoprettet forbindelse — kun NYE områder undertrykkes i `ext_stale_s`."""
    import logging
    rt = _ext_rt()
    await _ext_poll(rt)
    rt.client.answer = [(7, "ok", 45_000)]
    with caplog.at_level(logging.WARNING, logger="app.services.plc_runtime"):
        for _ in range(4):
            await _ext_poll(rt)
    assert len(rt.status.partial) == 1
    assert sum("er forældet" in r.getMessage() for r in caplog.records) == 1
    rt._ext_epoch = time.monotonic()                     # forbindelsen er netop genoprettet
    await _ext_poll(rt)
    assert len(rt.status.partial) == 1                   # den stående post beholdes (alarmen forbliver, ingen ny)


@pytest.mark.anyio
async def test_real_call_failure_keeps_priority_over_the_stale_text():
    from app.plc.errors import PlcApiError
    rt = _ext_rt()
    await _ext_poll(rt)
    rt.client.answer = [(7, "ok", 45_000)]
    await _ext_poll(rt)
    assert "Forældet" in rt.status.partial[0]["message"]

    async def boom(*a, **kw):
        raise PlcApiError("Slave 90 ikke konfigureret", status=404)
    rt.client.read_ext = boom
    await _ext_poll(rt)
    assert len(rt.status.partial) == 1 and "ikke konfigureret" in rt.status.partial[0]["message"]


@pytest.mark.anyio
async def test_32bit_external_tag_is_stale_when_its_oldest_word_is():
    rt = PlcRuntime("plc1", _ExtClient(), LiveCache(), sse_enabled=False)  # type: ignore[arg-type]
    rt.set_tags(_tags(("D", "plc1:rtu:90:hr:0:dint")))
    rt.client.answer = [(0, "ok", 100), (5, "ok", 100)]
    await _ext_poll(rt)
    assert rt.cache.get("D").quality == "good" and rt.cache.get("D").value == 5
    rt.client.answer = [(0, "ok", 100), (5, "ok", 60_000)]
    await _ext_poll(rt)
    assert rt.cache.get("D").quality == "comm_error" and "Forældet" in rt.cache.get("D").error


@pytest.mark.anyio
async def test_older_ext_poll_does_not_overwrite_newer_sse_value():
    rt = _ext_rt()
    await _ext_poll(rt)

    class _Racing(_ExtClient):
        async def read_ext(self, *a, **kw):
            rt._on_sse_ext({"src": "rtu", "slave": 90, "type": "hr", "addr": 0, "status": "ok", "value": 9})
            return [(7, "ok", 100)]   # svaret blev givet før SSE-ændringen

    rt.client = _Racing()
    await _ext_poll(rt)
    assert rt.cache.get("X").value == 9


def test_age_rejects_non_finite_and_negative():
    from app.plc.client import _age
    assert [_age(x) for x in (12, 3.7, -1, float("nan"), float("inf"), True, "5", None)] == [12, 3, None, None, None, None, None, None]


@pytest.mark.anyio
async def test_old_firmware_without_ages_uses_receipt_time():
    rt = _ext_rt()
    rt.client.answer = [(5, "ok")]
    await _ext_poll(rt)
    assert rt.cache.get("X").quality == "good" and rt.cache.get("X").value == 5


def test_client_returns_ages_from_plc():
    body = {"src": "rtu", "slave": 90, "type": "hr", "address": 0, "value": 234, "status": "ok", "age_ms": 936,
            "count": 2, "values": [234, None], "states": ["ok", "error"], "ages_ms": [936, 208]}

    def handler(request):
        if request.url.path == "/api/login":
            return httpx.Response(200, json={"token": "t"})
        return httpx.Response(200, content=json.dumps(body))

    async def go():
        c = PlcClient("http://plc", "u", "p", transport=httpx.MockTransport(handler))
        try:
            return (await c.read_ext("/api/ext/rtu/90", "hr", 0, 2, ages=True),
                    await c.read_ext("/api/ext/rtu/90", "hr", 0, 2))
        finally:
            await c.close()

    aged, plain = asyncio.run(go())
    assert aged == [(234, "ok", 936), (None, "error", 208)]
    assert plain == [(234, "ok"), (None, "error")]


# ------------------------------------------------------------------------------------------------ DAT-7
def test_concurrent_reloads_are_serialised(tmp_path):
    from app.services.manager import PlcManager
    from app.storage.secrets import SecretStore

    mgr = PlcManager(Database(tmp_path / "scada.db"), SecretStore(tmp_path / "s.json"), LiveCache(),
                     Settings(data_dir=tmp_path))
    inside = {"now": 0, "max": 0, "settling": []}

    async def fake(key):
        inside["now"] += 1
        inside["max"] = max(inside["max"], inside["now"])
        inside["settling"].append(mgr.settling(key))
        await asyncio.sleep(0.02)
        inside["now"] -= 1

    mgr._reload_locked = fake  # type: ignore[method-assign]

    async def go():
        await asyncio.gather(mgr.reload_plc("plc1"), mgr.reload_plc("plc1"), mgr.reload_plc("plc1"))

    asyncio.run(go())
    assert inside["max"] == 1 and inside["settling"] == [True] * 3
    assert "plc1" not in mgr._reloading


# ------------------------------------------------------------------------------------------------ DAT-4
def test_comm_alarm_is_held_while_plc_settles(api, mock_plc):  # noqa: F811
    svc = api.app.state.alarm_service
    svc.comm_delay_s = 0.0
    mock_plc.state.users["scada"] = "andet"
    mock_plc.state.revoke_all_sessions()
    comm = _wait(lambda: _active(api).get("plc:plc1:comm"))
    mgr = svc.manager
    real = mgr.status
    mgr.status = lambda key: {"state": "connecting", "message": "", "partial": [], "settling": True}
    try:
        time.sleep(0.5)   # flere alarm-tick: uden DAT-4 ville alarmen blive ryddet her
        still = _active(api).get("plc:plc1:comm")
        assert still is not None and still["state"] == "active_unack" and still["raised_at"] == comm["raised_at"]
    finally:
        mgr.status = real
    events = [e["event"] for e in api.get("/api/alarms/history").json() if e["key"] == "plc:plc1:comm"]
    assert events.count("raise") == 1 and "clear" not in events
