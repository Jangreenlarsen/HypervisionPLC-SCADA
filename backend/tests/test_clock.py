"""TID-1: ugeprogrammer og trend-oprydning venter på et ur, der er til at stole på."""

import asyncio
import time

import pytest

import app.services.clock as clock_mod
from app.services.clock import Clock
from app.services.schedules import ScheduleService
from app.services.trends import TrendRecorder
from app.services.live_cache import LiveCache
from app.storage.trends_db import TrendDatabase


class _StubManager:
    def __init__(self):
        self.db = type("Db", (), {"list_trend_tags": lambda self: [], "list_energy_tags": lambda self: []})()
        self.cache = LiveCache()


@pytest.fixture
def sync(monkeypatch):
    box = {"v": None}
    monkeypatch.setattr(clock_mod, "sync_source", lambda: box["v"])
    return box


def test_states(sync):
    assert Clock(floor=time.time() + 3600).state() == "invalid"      # uret står før installationen
    sync["v"] = False
    assert Clock(floor=0, grace_s=300).state() == "waiting"
    assert Clock(floor=0, grace_s=0).state() == "unsynced"            # isoleret anlæg uden NTP: kører efter fristen
    sync["v"] = None
    assert Clock(floor=0).state() == "unknown"
    c = Clock(floor=0, grace_s=300)
    sync["v"] = True
    assert c.state() == "synced"
    sync["v"] = False
    assert c.state() == "synced"                                      # har været synkroniseret: et senere tab venter ikke


def test_install_floor_is_not_before_fallback():
    assert clock_mod.install_floor() >= clock_mod.FLOOR_FALLBACK


class _NoDb:
    def __getattr__(self, name):
        raise AssertionError(f"db.{name} må ikke kaldes, mens der ventes på uret")


def test_schedule_waits_for_clock(sync):
    svc = ScheduleService(_NoDb(), operate=None, manager=None)
    svc.clock = Clock(floor=time.time() + 3600)
    asyncio.run(svc.tick())
    assert "før installationen" in svc.clock_wait
    sync["v"] = False
    svc.clock = Clock(floor=0, grace_s=300)
    asyncio.run(svc.tick())
    assert "synkroniseret" in svc.clock_wait


class _CountingTdb(TrendDatabase):
    def __init__(self, path):
        super().__init__(path)
        self.purges = 0

    def purge_before(self, cutoff, keep=None, **kw):
        self.purges += 1
        return super().purge_before(cutoff, keep, **kw)


def test_trend_purge_waits_for_clock(tmp_path, sync):
    tdb = _CountingTdb(tmp_path / "t.db")
    try:
        rec = TrendRecorder(_StubManager(), tdb)
        rec.clock = Clock(floor=time.time() + 3600)
        assert rec.purge_due(time.time())
        rec.purge(time.time())
        assert tdb.purges == 0
        assert not rec.purge_due(time.time())       # prøver igen om et minut, ikke straks (og ikke først om en time)
        rec.clock = Clock(floor=0)
        rec._last_purge = None
        rec.purge(time.time())
        assert tdb.purges == 1
    finally:
        tdb.close()


def test_trend_purge_interval_uses_monotonic_clock(tmp_path, monkeypatch):
    tdb = TrendDatabase(tmp_path / "t.db")
    try:
        rec = TrendRecorder(_StubManager(), tdb)
        rec.clock = Clock(floor=0)
        rec.purge(time.time())
        # vægur sprunget en dag frem (NTP retter et forkert ur): oprydningen kører ikke ekstra af den grund
        assert not rec.purge_due(time.time() + 86400)
    finally:
        tdb.close()


def test_ntp_wins_over_floor(sync):
    # gulvet kan være sat af et ur, der stod for langt fremme ved installationen: NTP-synkroniseret ur er det rigtige
    sync["v"] = True
    assert Clock(floor=time.time() + 3600).state() == "synced"


class _Live:
    def __init__(self, value):
        self.quality, self.value, self.error = "good", value, ""


class _Cache:
    def __init__(self, value):
        self.v = value

    def get(self, name):
        return _Live(self.v)


class _Db:
    def __init__(self):
        self.prog = {"id": 1, "name": "P", "tag": "T", "enabled": True, "default_value": 5.0, "entries": [], "exceptions": []}

    def list_schedules(self):
        return [self.prog]

    def list_tags(self):
        return [{"name": "T", "source": "plc1:hr:1", "writable": True}]

    def list_schedule_states(self):
        return {}

    def set_schedule_state(self, *a):
        pass

    def delete_schedule_state(self, *a):
        pass


class _Operate:
    def __init__(self, fail=None):
        self.writes, self.fail = [], fail

    async def write(self, actor, ip, tag, value, action):
        from app.services.errors import ServiceError
        self.writes.append(value)
        if self.fail:
            raise ServiceError(503, self.fail)


def _svc(operate, value=0.0):
    mgr = type("M", (), {"cache": _Cache(value)})()
    svc = ScheduleService(_Db(), operate, mgr)
    svc.clock = Clock(floor=0, grace_s=0)
    return svc


def test_schedule_writes_when_unsynced_after_grace(sync):
    sync["v"] = False
    op = _Operate()
    svc = _svc(op)
    asyncio.run(svc.tick())
    assert op.writes == [5.0] and svc.clock_wait == ""


def test_clock_wait_cleared_when_synced(sync):
    sync["v"] = False
    svc = _svc(_Operate())
    svc.clock = Clock(floor=0, grace_s=300)
    asyncio.run(svc.tick())
    assert svc.clock_wait
    sync["v"] = True
    asyncio.run(svc.tick())
    assert svc.clock_wait == ""


def test_retry_follows_monotonic_not_wall_clock():
    op = _Operate(fail="PLC nede")
    svc = _svc(op)

    async def run():
        await svc.tick(now=1_800_000_000.0, mono=100.0)
        await svc.tick(now=1_800_000_000.0 + 3600, mono=110.0)   # vægur sprunget en time frem: RETRY_S ikke gået
        assert len(op.writes) == 1
        await svc.tick(now=1_800_000_000.0 - 3600, mono=161.0)   # vægur sprunget tilbage: RETRY_S er gået
        assert len(op.writes) == 2

    asyncio.run(run())


def test_unsynced_purge_capped_by_elapsed_time(tmp_path, sync):
    sync["v"] = False
    tdb = TrendDatabase(tmp_path / "t.db")
    try:
        t0 = 1_800_000_000.0
        tdb.insert_many([("A", t0 - 5 * 86400, 1.0), ("A", t0, 2.0)])
        rec = TrendRecorder(_StubManager(), tdb, retention_days=1)
        rec.clock = Clock(floor=0, grace_s=0)
        rec._ref = (tdb.newest_ts(), time.monotonic())
        rec.purge(t0 + 365 * 86400)        # ur et år fremme: kun data ældre end (historikkens tid - 1 døgn) slettes
        assert [r[1] for r in tdb.raw(["A"], 0, 1e12, 10)] == [t0]
    finally:
        tdb.close()


@pytest.mark.parametrize("sync_value, expect", [(None, True), (False, True), (True, False)])
def test_health_floor_error_only_without_ntp(monkeypatch, sync_value, expect):
    from app.services import health
    monkeypatch.setattr(clock_mod, "install_floor", lambda: time.time() + 3600)
    d = {"plcs": [], "host": {"time_sync": sync_value}}
    msgs = [p["message"] for p in health.assess(d)["problems"]]
    assert any("før installationen" in m for m in msgs) is expect
