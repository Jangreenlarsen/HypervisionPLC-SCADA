"""Selvhelende tjeneste (DRI-5): sd_notify, watchdog-ping fra lag-proben, hukommelse (cgroup/RSS) og /api/health?deep=1."""

from __future__ import annotations

import asyncio
import os
import socket
import sqlite3
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import sdnotify
from app.api import routes
from app.config import Settings
from app.main import create_app
from app.services import health as health_mod
from app.services.health import HealthService, assess, parse_rss


def _dgram_unix_ok() -> bool:
    if not hasattr(socket, "AF_UNIX"):
        return False
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).close()
        return True
    except (OSError, AttributeError):
        return False


needs_unix_dgram = pytest.mark.skipif(not _dgram_unix_ok(), reason="AF_UNIX/SOCK_DGRAM findes ikke her")


# ------------------------------------------------------------------ sdnotify

def test_notify_noop_without_socket(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert sdnotify.notify("READY=1") is False


def test_notify_bad_socket_returns_false(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "findes-ikke.sock"))
    assert sdnotify.notify("READY=1") is False


@needs_unix_dgram
def test_notify_sends_datagram(monkeypatch, tmp_path):
    path = str(tmp_path / "n.sock")   # kort sti (AF_UNIX-grænse)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        srv.bind(path)
        srv.settimeout(2)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        assert sdnotify.notify("READY=1") is True
        assert srv.recv(100) == b"READY=1"
    finally:
        srv.close()


@pytest.mark.skipif(sys.platform != "linux", reason="abstrakte adresser kun på Linux")
def test_notify_abstract_address(monkeypatch):
    name = f"scada-test-{os.getpid()}"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        srv.bind("\0" + name)
        srv.settimeout(2)
        monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
        assert sdnotify.notify("WATCHDOG=1") is True
        assert srv.recv(100) == b"WATCHDOG=1"
    finally:
        srv.close()


def test_ping_interval():
    assert sdnotify.ping_interval(30) == 10.0
    assert sdnotify.ping_interval(6) == 2.0


def test_enable_watchdog_without_socket(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert sdnotify.enable_watchdog() is False


def test_enable_watchdog_sends_usec_then_ping(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(sdnotify, "notify", lambda msg: sent.append(msg) or True)
    assert sdnotify.enable_watchdog(30) is True
    assert sent == ["WATCHDOG_USEC=30000000", "WATCHDOG=1"]


# ------------------------------------------------------------------ watchdog-ping fra proben

def _run_probe(seconds: float, interval: float, watchdog_s: float | None) -> HealthService:
    hs = HealthService()
    hs.watchdog_s = watchdog_s

    async def go() -> None:
        task = asyncio.create_task(hs.run_lag_probe(interval=interval))
        await asyncio.sleep(seconds)
        task.cancel()
    asyncio.run(go())
    return hs


def test_probe_pings_throttled(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(sdnotify, "ping_interval", lambda s: 0.3)
    monkeypatch.setattr(sdnotify, "notify", lambda msg: sent.append(msg) or True)
    _run_probe(1.0, 0.05, 30.0)
    assert set(sent) == {"WATCHDOG=1"}
    assert 2 <= len(sent) <= 5   # ca. hvert 0,3 s i 1 s — ikke hvert 0,05 s


def test_probe_silent_without_watchdog(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(sdnotify, "notify", lambda msg: sent.append(msg) or True)
    _run_probe(0.3, 0.02, None)
    assert sent == []


def test_probe_logs_large_lag(monkeypatch, caplog):
    ticks = iter([0.0, 6.0])   # første kald = start, andet = efter sleep: 6 s uden at svare
    import types
    monkeypatch.setattr(health_mod, "time", types.SimpleNamespace(monotonic=lambda: next(ticks, 7.0), time=time.time))
    with caplog.at_level("ERROR", logger="app.services.health"):
        _run_probe(0.2, 0.01, None)
    assert any("event-loop-lag" in r.message for r in caplog.records)


# ------------------------------------------------------------------ hukommelse

STATUS = """Name:\tpython
VmPeak:\t  900000 kB
VmHWM:\t  300000 kB
VmRSS:\t  250000 kB
Threads:\t8
"""


def test_parse_rss():
    assert parse_rss(STATUS) == {"rss": 250000 * 1024, "rss_peak": 300000 * 1024}
    assert parse_rss("Name:\tx\n") is None
    assert parse_rss("VmRSS:\tabc kB\n") is None


def test_assess_memory_warning():
    cap = 3 * 1024 ** 3

    def codes(proc):
        return [p["code"] for p in assess({"process": proc})["problems"]]
    assert "rss" not in codes({"cgroup_current": cap // 2, "cgroup_max": cap, "oom_kills": 0})
    assert "rss" in codes({"cgroup_current": int(cap * 0.8), "cgroup_max": cap, "oom_kills": 0})
    assert "rss" not in codes({"cgroup_current": cap, "cgroup_max": None, "oom_kills": None})   # loft ukendt
    assert "oom" in codes({"cgroup_current": 1, "cgroup_max": cap, "oom_kills": 2})
    assert assess({"process": None})["level"] == "ok"


def test_read_cgroup(tmp_path):
    root = tmp_path / "cg"
    d = root / "system.slice" / "x.service"
    d.mkdir(parents=True)
    (d / "memory.current").write_text("12345\n")
    (d / "memory.max").write_text("3221225472\n")
    (d / "memory.events").write_text("low 0\nhigh 0\nmax 4\noom 1\noom_kill 1\n")
    proc = tmp_path / "cgroup"
    proc.write_text("0::/system.slice/x.service\n")
    assert health_mod.read_cgroup(proc, root) == {"cgroup_current": 12345, "cgroup_max": 3221225472, "oom_kills": 1}
    (d / "memory.max").write_text("max\n")
    assert health_mod.read_cgroup(proc, root)["cgroup_max"] is None
    assert health_mod.read_cgroup(tmp_path / "nej", root) == {"cgroup_current": None, "cgroup_max": None, "oom_kills": None}


# ------------------------------------------------------------------ /api/health?deep=1

@pytest.fixture
def client(tmp_path):
    settings = Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, frontend_dir=tmp_path / "nope",
                        admin_password="test-admin-pw-1")
    with TestClient(create_app(settings)) as c:
        c.app.state.health_service._lag.clear()   # CI-belastning må ikke give falsk "loop"
        yield c


def _deep(client):
    client.app.state.deep_health_cache = None   # (ellers svarer de 2 s cache)
    return client.get("/api/health?deep=1")


def test_health_plain_unchanged(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and "source_url" in body and "failed" not in body


def test_health_deep_ok(client):
    r = _deep(client)
    assert r.status_code == 200
    assert r.json() == client.get("/api/health").json()


def test_health_deep_database_error(client, monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error /hemmelig/sti")
    monkeypatch.setattr(client.app.state.manager.db, "_query", boom)
    r = _deep(client)
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded" and body["failed"] == ["db"] and "version" in body
    assert "hemmelig" not in r.text
    assert client.get("/api/health").status_code == 200   # uden deep uændret


def test_health_deep_trend_database_error(client, monkeypatch):
    def boom():
        raise sqlite3.DatabaseError("malformed")
    monkeypatch.setattr(client.app.state.trend_db, "ping", boom)
    r = _deep(client)
    assert r.status_code == 503 and r.json()["failed"] == ["trends_db"]


class _DeadTask:
    def done(self) -> bool:
        return True

    def cancelled(self) -> bool:
        return False

    def exception(self) -> BaseException:
        return RuntimeError("faldet")


class _CancelledTask(_DeadTask):
    def cancelled(self) -> bool:
        return True


def test_health_deep_dead_task(client):
    client.app.state.critical_tasks = {**client.app.state.critical_tasks, "trends": _DeadTask()}
    r = _deep(client)
    assert r.status_code == 503 and r.json()["failed"] == ["task:trends"]
    assert "faldet" not in r.text


def test_health_deep_cancelled_task(client):
    client.app.state.critical_tasks = {**client.app.state.critical_tasks, "alarms": _CancelledTask()}
    r = _deep(client)
    assert r.status_code == 503 and r.json()["failed"] == ["task:alarms"]


def test_health_deep_probe_timeout(client, monkeypatch):
    monkeypatch.setattr(routes, "DEEP_DB_TIMEOUT_S", 0.1)
    monkeypatch.setattr(client.app.state.trend_db, "ping", lambda: time.sleep(0.5))
    r = _deep(client)
    assert r.status_code == 503 and r.json()["failed"] == ["trends_db"]


def test_health_deep_hanging_probe_is_not_restarted(client, monkeypatch):
    """En probe-tråd, der stadig hænger, genbruges: gentagne kald må ikke fylde trådpuljen."""
    release = threading.Event()
    calls: list[int] = []

    def hang() -> None:
        calls.append(1)
        release.wait(5)

    monkeypatch.setattr(routes, "DEEP_DB_TIMEOUT_S", 0.1)
    monkeypatch.setattr(client.app.state.trend_db, "ping", hang)
    try:
        assert _deep(client).json()["failed"] == ["trends_db"]
        assert _deep(client).json()["failed"] == ["trends_db"]
        assert len(calls) == 1
    finally:
        release.set()


def test_health_deep_cached(client, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(client.app.state.trend_db, "ping", lambda: calls.append(1))
    assert _deep(client).status_code == 200
    assert client.get("/api/health?deep=1").status_code == 200
    assert len(calls) == 1   # andet kald inden for 2 s får det cachede svar


def test_health_deep_loop_lag(client):
    client.app.state.health_service.record_lag(6.0)
    r = _deep(client)
    assert r.status_code == 503 and "loop" in r.json()["failed"]


def test_health_deep_slow_loop_is_not_failure(client):
    client.app.state.health_service.record_lag(2.0)   # langsom (gul på Status), men ikke hængt
    assert _deep(client).status_code == 200


# ------------------------------------------------------------------ lifespan -> systemd

def test_lifespan_notifies_in_order(tmp_path, monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(sdnotify, "notify", lambda msg: sent.append(msg) or True)
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password="test-admin-pw-1")
    with TestClient(create_app(settings)) as c:
        assert sent[:3] == ["READY=1", "WATCHDOG_USEC=30000000", "WATCHDOG=1"]   # (proben kan nå et ping mere)
        assert c.app.state.health_service.watchdog_s == 30.0
    assert sent[-1] == "STOPPING=1" and sent.count("STOPPING=1") == 1


def test_lifespan_without_systemd_has_no_watchdog(tmp_path, monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password="test-admin-pw-1")
    with TestClient(create_app(settings)) as c:
        assert c.app.state.health_service.watchdog_s is None
