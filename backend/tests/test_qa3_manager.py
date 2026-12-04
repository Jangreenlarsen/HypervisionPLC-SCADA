"""QA-3: PlcManager (services/manager.py) — tilføj, fjern, genstart, forbindelsesfejl og oprydning af tasks."""

import asyncio

import pytest

from app.config import Settings
from app.services.live_cache import LiveCache
from app.services.manager import PlcManager
from app.storage.db import Database
from app.storage.secrets import SecretStore
from tests.conftest import wait_for

pytestmark = pytest.mark.anyio

_TAG = {"description": "", "unit": "", "scale": 1.0, "offset": 0.0, "writable": False, "confirm_write": False}


def _settings(tmp_path, **kw) -> Settings:
    return Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, plc_timeout_s=1.0, **kw)


def _add_plc(db, secrets, key, url, *, enabled=True, password="scada123", sse=False):
    db.insert_plc(key, {"name": key, "base_url": url, "username": "scada", "enabled": enabled,
                        "sse_enabled": sse, "verify_tls": False})
    if password is not None:
        secrets.set_plc_password(key, password)


def _add_tag(db, name, source, plc="plc1"):
    db.insert_tag(name, {**_TAG, "source": source, "plc": plc})


def _remove_plc(db, key):
    for row in db.list_tags(plc=key):
        db.delete_tag(row["name"])
    assert db.delete_plc(key)


@pytest.fixture
def env(tmp_path):
    db = Database(tmp_path / "scada.db")
    secrets = SecretStore(tmp_path / "secrets.json")
    cache = LiveCache()
    return db, secrets, cache, tmp_path


def _manager(env, **kw) -> PlcManager:
    db, secrets, cache, tmp_path = env
    return PlcManager(db, secrets, cache, _settings(tmp_path, **kw))


def _live_tasks(mgr: PlcManager) -> list[asyncio.Task]:
    return [t for rt in mgr.runtimes.values() for t in rt._tasks if not t.done()]


async def test_start_all_starts_one_runtime_per_enabled_plc_with_polling(env, mock_plc):
    db, secrets, cache, _ = env
    mock_plc.state.hr[1] = 11
    _add_plc(db, secrets, "plc1", mock_plc.url)
    _add_tag(db, "A", "plc1:hr:1")
    mgr = _manager(env)
    await mgr.start_all()
    try:
        assert set(mgr.runtimes) == {"plc1"}
        await wait_for(lambda: cache.get("A") is not None and cache.get("A").quality == "good")
        assert cache.get("A").value == 11
        st = mgr.status("plc1")
        assert st["state"] != "stopped"
        assert st["sse"] == {"state": "off_in_scada"}
    finally:
        await mgr.stop_all()


async def test_add_plc_after_start_via_reload(env, mock_plc):
    db, secrets, cache, _ = env
    mgr = _manager(env)
    await mgr.start_all()
    assert mgr.runtimes == {}
    assert mgr.status("plc9") == {"state": "stopped", "message": "Ikke startet", "attention": False,
                                  "settling": True}
    _add_plc(db, secrets, "plc1", mock_plc.url)
    _add_tag(db, "A", "plc1:hr:2")
    mock_plc.state.hr[2] = 5
    await mgr.reload_plc("plc1")
    try:
        assert "plc1" in mgr.runtimes
        await wait_for(lambda: cache.get("A") is not None and cache.get("A").quality == "good")
        assert cache.get("A").value == 5
    finally:
        await mgr.stop_all()


async def test_remove_plc_stops_runtime_and_cancels_tasks(env, mock_plc):
    db, secrets, cache, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url, sse=True)
    _add_tag(db, "A", "plc1:hr:3")
    mgr = _manager(env)
    await mgr.start_all()
    runtime = mgr.runtimes["plc1"]
    tasks = list(runtime._tasks)
    assert len(tasks) == 2                       # poll + SSE
    await wait_for(lambda: cache.get("A") is not None and cache.get("A").quality == "good")
    _remove_plc(db, "plc1")
    await mgr.reload_plc("plc1")
    assert "plc1" not in mgr.runtimes
    assert all(t.done() for t in tasks)          # ingen forældreløse tasks
    assert runtime._tasks == []
    assert runtime.status.state == "stopped"
    assert mgr.status("plc1")["message"] == "Ikke startet"
    await wait_for(lambda: mock_plc.state.sse_active == 0)   # SSE-pladsen på PLC'en er frigivet


async def test_restart_replaces_runtime_without_leaking_tasks(env, mock_plc):
    db, secrets, cache, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url, sse=True)
    _add_tag(db, "A", "plc1:hr:4")
    mgr = _manager(env)
    await mgr.start_all()
    try:
        first = mgr.runtimes["plc1"]
        old_tasks = list(first._tasks)
        await wait_for(lambda: first.sse.status.state == "connected")
        await mgr.reload_plc("plc1")
        second = mgr.runtimes["plc1"]
        assert second is not first
        assert all(t.done() for t in old_tasks)
        assert len(_live_tasks(mgr)) == 2
        await wait_for(lambda: second.sse.status.state == "connected")
        assert mock_plc.state.sse_active == 1    # gammel SSE-forbindelse lukket, kun den nye er åben
    finally:
        await mgr.stop_all()
    assert _live_tasks(mgr) == []


async def test_concurrent_reloads_leave_exactly_one_runtime(env, mock_plc):
    """DAT-7: dobbeltklik på Gem må ikke efterlade en forældreløs runtime."""
    db, secrets, _, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url, sse=True)
    _add_tag(db, "A", "plc1:hr:5")
    mgr = _manager(env)
    await mgr.start_all()
    try:
        await asyncio.gather(*(mgr.reload_plc("plc1") for _ in range(5)))
        assert len(mgr.runtimes) == 1
        names = sorted(t.get_name() for t in asyncio.all_tasks() if t.get_name().startswith(("poll-", "sse-")) and not t.done())
        assert names == ["poll-plc1", "sse-plc1"]
        assert not mgr._reloading
        await wait_for(lambda: mgr.runtimes["plc1"].sse.status.state == "connected")
        await wait_for(lambda: mock_plc.state.sse_active == 1)
    finally:
        await mgr.stop_all()


async def test_unreachable_plc_reports_error_and_keeps_manager_alive(env):
    db, secrets, cache, _ = env
    _add_plc(db, secrets, "plc1", "http://127.0.0.1:1")      # port 1: forbindelse nægtes
    _add_tag(db, "A", "plc1:hr:1")
    mgr = _manager(env)
    await mgr.start_all()
    try:
        await wait_for(lambda: cache.get("A") is not None and cache.get("A").quality != "good", timeout=10)
        await wait_for(lambda: mgr.status("plc1")["state"] == "error", timeout=10)
        st = mgr.status("plc1")
        assert st["errors"] >= 1 and st["message"]
        assert not mgr.settling("plc1")
        assert _live_tasks(mgr)                            # runtime fortsætter med at prøve (ikke død)
    finally:
        await mgr.stop_all()
    assert _live_tasks(mgr) == []


async def test_plc_recovers_when_it_comes_back(env, mock_plc):
    db, secrets, cache, _ = env
    mock_plc.state.hr[1] = 21
    _add_plc(db, secrets, "plc1", mock_plc.url)
    _add_tag(db, "A", "plc1:hr:1")
    mgr = _manager(env)
    await mgr.start_all()
    try:
        await wait_for(lambda: cache.get("A") is not None and cache.get("A").quality == "good")
        mock_plc.state.users["scada"] = "andet-kodeord"
        mock_plc.state.revoke_all_sessions()
        await wait_for(lambda: cache.get("A").quality == "comm_error")
        mock_plc.state.users["scada"] = "scada123"
        mock_plc.state.hr[1] = 22
        await mgr.reload_plc("plc1")                       # tekniker gemmer igen → ny runtime logger ind
        await wait_for(lambda: cache.get("A").quality == "good" and cache.get("A").value == 22)
    finally:
        await mgr.stop_all()


async def test_disabled_plc_has_no_runtime_and_tags_become_unknown(env, mock_plc):
    db, secrets, cache, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url, enabled=False)
    _add_tag(db, "A", "plc1:hr:1")
    mgr = _manager(env)
    await mgr.start_all()
    assert mgr.runtimes == {}
    assert cache.get("A").quality == "unknown"
    assert mgr.status("plc1")["message"] == "PLC'en er deaktiveret"
    assert not mgr.status("plc1")["attention"]
    assert not mgr.settling("plc1")
    # aktiveres → kommer i gang
    db.update_plc("plc1", {"enabled": True})
    await mgr.reload_plc("plc1")
    try:
        assert "plc1" in mgr.runtimes
        await wait_for(lambda: cache.get("A").quality == "good")
    finally:
        await mgr.stop_all()


async def test_missing_password_flags_attention_and_starts_nothing(env, mock_plc):
    db, secrets, cache, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url, password=None)
    _add_tag(db, "A", "plc1:hr:1")
    mgr = _manager(env)
    await mgr.start_all()
    assert mgr.runtimes == {}
    st = mgr.status("plc1")
    assert st["attention"] is True and "adgangskode" in st["message"]
    assert cache.get("A").quality == "unknown"
    # adgangskode sat → attention ryddes og runtime starter
    secrets.set_plc_password("plc1", "scada123")
    await mgr.reload_plc("plc1")
    try:
        assert "plc1" in mgr.runtimes
        assert mgr.status("plc1")["state"] != "stopped"        # kører nu; `attention` hører kun til stoppede PLC'er
        assert "plc1" not in mgr._attention
    finally:
        await mgr.stop_all()


async def test_runtimes_off_setting_starts_nothing(env, mock_plc):
    db, secrets, _, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url)
    mgr = _manager(env, start_runtimes=False)
    await mgr.start_all()
    assert mgr.runtimes == {}
    assert "slået fra" in mgr.status("plc1")["message"]
    assert not mgr.settling("plc1")


async def test_two_plcs_are_independent(env, mock_plc):
    db, secrets, cache, _ = env
    mock_plc.state.hr[1] = 31
    _add_plc(db, secrets, "plc1", mock_plc.url)
    _add_plc(db, secrets, "plc2", "http://127.0.0.1:1")      # død PLC
    _add_tag(db, "Gode", "plc1:hr:1", plc="plc1")
    _add_tag(db, "Doede", "plc2:hr:1", plc="plc2")
    mgr = _manager(env)
    await mgr.start_all()
    try:
        assert set(mgr.runtimes) == {"plc1", "plc2"}
        await wait_for(lambda: cache.get("Gode").quality == "good")
        await wait_for(lambda: mgr.status("plc2")["state"] == "error", timeout=10)
        assert mgr.status("plc1")["state"] != "error"
        assert cache.get("Gode").value == 31
        # fjern kun plc2
        _remove_plc(db, "plc2")
        await mgr.reload_plc("plc2")
        assert set(mgr.runtimes) == {"plc1"}
        assert cache.get("Gode").quality == "good"
    finally:
        await mgr.stop_all()
    assert mgr.runtimes == {}


async def test_stop_all_is_idempotent_and_cleans_everything(env, mock_plc):
    db, secrets, _, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url, sse=True)
    _add_tag(db, "A", "plc1:hr:1")
    mgr = _manager(env)
    await mgr.start_all()
    await wait_for(lambda: mgr.runtimes["plc1"].sse.status.state == "connected")
    runtime = mgr.runtimes["plc1"]
    await mgr.stop_all()
    await mgr.stop_all()                                    # andet kald er ufarligt
    assert mgr.runtimes == {}
    assert runtime._tasks == [] and runtime.status.state == "stopped"
    await wait_for(lambda: mock_plc.state.sse_active == 0)


async def test_stop_all_waits_for_reload_in_progress(env, mock_plc):
    db, secrets, _, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url)
    mgr = _manager(env)
    await mgr.start_all()
    reload_task = asyncio.create_task(mgr.reload_plc("plc1"))
    stop_task = asyncio.create_task(mgr.stop_all())
    await asyncio.gather(reload_task, stop_task)
    assert mgr.runtimes == {}                               # stop_all fik sidste ord — ingen genopstået runtime
    assert _live_tasks(mgr) == []


async def test_suspended_tags_are_not_polled_but_marked_unknown(env, mock_plc):
    db, secrets, cache, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url)
    _add_tag(db, "Aktiv", "plc1:hr:1")
    _add_tag(db, "Pauset", "plc1:hr:2")
    mgr = _manager(env)
    mgr.suspended_tags = lambda: {"Pauset"}
    await mgr.start_all()
    try:
        await wait_for(lambda: cache.get("Aktiv") is not None and cache.get("Aktiv").quality == "good")
        assert cache.get("Pauset").quality == "unknown"
        assert mgr.suspended() == {"Pauset"}
        # den kaldende funktion fejler → alle tags pollas (fejlen sluges, men logges)
        def boom():
            raise RuntimeError("x")
        mgr.suspended_tags = boom
        assert mgr.suspended() == set()
    finally:
        await mgr.stop_all()


async def test_invalid_tag_source_in_database_is_skipped(env, mock_plc):
    db, secrets, cache, _ = env
    _add_plc(db, secrets, "plc1", mock_plc.url)
    _add_tag(db, "God", "plc1:hr:1")
    _add_tag(db, "Daarlig", "plc1:hr:1")
    db._execute("UPDATE tags SET source = 'volapyk' WHERE name = 'Daarlig'")
    mgr = _manager(env)
    await mgr.start_all()
    try:
        await wait_for(lambda: cache.get("God") is not None and cache.get("God").quality == "good")
        assert [t.name for t in mgr.runtimes["plc1"]._tags] == ["God"]
    finally:
        await mgr.stop_all()
