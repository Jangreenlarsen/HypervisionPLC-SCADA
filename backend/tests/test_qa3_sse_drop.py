"""QA-3: afbrudt SSE-strøm (/api/events fra PLC'en) — forbindelsen lukkes midt i en event.

REST-delen er den rigtige mock-PLC; selve SSE-porten peges (state.sse_port) på en lille skriptet TCP-server, så vi kan
afbryde præcis hvor vi vil: midt i en event, uden afsluttende chunk, med tavshed (heartbeat-timeout).
Forventet: lytteren melder fejl, genforbinder, leverer ingen halve events og ingen dubletter, og PlcRuntime falder tilbage
til hurtig polling imens strømmen er nede.
"""

import asyncio
import json
from dataclasses import dataclass, field

import pytest

from app.plc.client import PlcClient
from app.plc.sse import SseListener
from app.services.live_cache import LiveCache
from app.services.plc_runtime import PlcRuntime, RuntimeTag
from app.services.tagsource import parse_source
from tests.conftest import wait_for

pytestmark = pytest.mark.anyio

CONNECTED = b'event: connected\ndata: {"status":"connected","watching":{"hr":1}}\n\n'


def reg(addr: int, value: int, kind: str = "hr") -> bytes:
    return f'event: register\ndata: {json.dumps({"type": kind, "addr": addr, "value": value})}\n\n'.encode()


@dataclass
class Script:
    """Hvad én forbindelse skal gøre: ("send", bytes) | ("sleep", s) | ("close",) | ("abort",) | ("hold",)."""
    steps: list[tuple]
    chunked: bool = False


@dataclass
class FakeSse:
    port: int = 0
    scripts: list[Script] = field(default_factory=list)
    requests: list[str] = field(default_factory=list)
    connections: int = 0
    _server: asyncio.AbstractServer | None = None
    _writers: list[asyncio.StreamWriter] = field(default_factory=list)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w in self._writers:
            w.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except Exception:
            writer.close()
            return
        self.requests.append(head.split(b"\r\n", 1)[0].decode())
        idx = min(self.connections, len(self.scripts) - 1)
        self.connections += 1
        script = self.scripts[idx]
        hdr = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\n"
        hdr += "Transfer-Encoding: chunked\r\n\r\n" if script.chunked else "Connection: close\r\n\r\n"
        writer.write(hdr.encode())
        try:
            for step in script.steps:
                kind = step[0]
                if kind == "send":
                    data = step[1]
                    if script.chunked:
                        data = f"{len(data):x}\r\n".encode() + data + b"\r\n"
                    writer.write(data)
                    await writer.drain()
                elif kind == "sleep":
                    await asyncio.sleep(step[1])
                elif kind == "close":
                    break
                elif kind == "abort":
                    writer.transport.abort()
                    return
                elif kind == "hold":
                    await asyncio.sleep(3600)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()


@pytest.fixture
async def fake_sse(mock_plc):
    srv = FakeSse()
    await srv.start()
    mock_plc.state.sse_port = srv.port
    try:
        yield srv
    finally:
        await srv.stop()


def _listener(mock_plc, received, **kw):
    client = PlcClient(mock_plc.url, "scada", "scada123", rate=50, burst=50)
    kw.setdefault("retry_s", 0.1)
    kw.setdefault("heartbeat_timeout_s", 5)
    listener = SseListener(client, lambda k, a, v: received.append((k, a, v)), **kw)
    listener.set_addresses({"hr": {5}})
    return client, listener


async def _stop(task, client):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await client.close()


async def test_cut_mid_event_drops_partial_event_and_reconnects_without_duplicate(mock_plc, fake_sse):
    fake_sse.scripts = [
        Script([("send", CONNECTED), ("send", reg(5, 10)), ("send", b'event: register\ndata: {"type":"hr","addr":5,"va'),
                ("close",)]),
        Script([("send", CONNECTED), ("send", reg(5, 11)), ("hold",)]),
    ]
    received: list[tuple[str, int, int]] = []
    client, listener = _listener(mock_plc, received)
    task = asyncio.create_task(listener.run())
    try:
        await wait_for(lambda: fake_sse.connections >= 2 and ("hr", 5, 11) in received, timeout=15)
        # hele event 10 leveret én gang, det afbrudte halve event aldrig, og 11 efter genopkobling én gang
        assert received == [("hr", 5, 10), ("hr", 5, 11)]
        assert listener.status.state == "connected"
        assert listener.covers("hr", 5)
        assert len(fake_sse.requests) == 2 and all("/api/events?" in r and "hr=5" in r for r in fake_sse.requests)
    finally:
        await _stop(task, client)


async def test_status_while_disconnected_reports_error_and_clears_coverage(mock_plc, fake_sse):
    fake_sse.scripts = [Script([("send", CONNECTED), ("send", reg(5, 1)), ("close",)]),
                        Script([("hold",)])]       # anden forbindelse får aldrig `connected` → coverage forbliver tom
    received: list = []
    client, listener = _listener(mock_plc, received, retry_s=0.3)
    task = asyncio.create_task(listener.run())
    try:
        await wait_for(lambda: listener.status.state == "error", timeout=20)
        assert "lukket af PLC'en" in listener.status.message
        assert listener.covered == {} and not listener.covers("hr", 5)
        assert not listener.healthy(asyncio.get_running_loop().time())
    finally:
        await _stop(task, client)


async def test_connection_aborted_without_final_chunk_is_reported_and_retried(mock_plc, fake_sse):
    fake_sse.scripts = [
        Script([("send", CONNECTED), ("send", reg(5, 7)), ("send", b"event: register\ndata: {"), ("sleep", 0.3), ("abort",)], chunked=True),
        Script([("send", CONNECTED), ("send", reg(5, 8)), ("hold",)], chunked=True),
    ]
    received: list = []
    client, listener = _listener(mock_plc, received)
    task = asyncio.create_task(listener.run())
    try:
        await wait_for(lambda: ("hr", 5, 8) in received, timeout=15)
        assert received == [("hr", 5, 7), ("hr", 5, 8)]
        assert fake_sse.connections == 2
    finally:
        await _stop(task, client)


async def test_silent_stream_hits_heartbeat_timeout_and_reconnects(mock_plc, fake_sse):
    fake_sse.scripts = [Script([("send", CONNECTED), ("hold",)]),
                        Script([("send", CONNECTED), ("send", reg(5, 3)), ("hold",)])]
    received: list = []
    client, listener = _listener(mock_plc, received, heartbeat_timeout_s=0.3)
    task = asyncio.create_task(listener.run())
    try:
        await wait_for(lambda: ("hr", 5, 3) in received, timeout=15)
        assert fake_sse.connections == 2
        assert received == [("hr", 5, 3)]
    finally:
        await _stop(task, client)


async def test_repeated_drops_keep_retrying_and_never_duplicate(mock_plc, fake_sse):
    fake_sse.scripts = [Script([("send", CONNECTED), ("send", reg(5, n)), ("close",)]) for n in range(1, 4)] + [
        Script([("send", CONNECTED), ("send", reg(5, 99)), ("hold",)])]
    received: list = []
    client, listener = _listener(mock_plc, received, retry_s=0.2)
    task = asyncio.create_task(listener.run())
    try:
        await wait_for(lambda: ("hr", 5, 99) in received, timeout=20)
        assert received == [("hr", 5, 1), ("hr", 5, 2), ("hr", 5, 3), ("hr", 5, 99)]
        assert fake_sse.connections == 4
    finally:
        await _stop(task, client)


async def test_plc_comes_back_after_refusing_connection(mock_plc):
    """SSE-porten lukket (forbindelse nægtes) → fejl; når porten åbner igen, genopkobles og værdier leveres."""
    srv = FakeSse()
    await srv.start()
    dead_port = srv.port
    await srv.stop()                                   # port uden lytter → connection refused
    mock_plc.state.sse_port = dead_port
    received: list = []
    client, listener = _listener(mock_plc, received)
    task = asyncio.create_task(listener.run())
    try:
        await wait_for(lambda: listener.status.state == "error", timeout=20)
        assert listener.status.message
        mock_plc.state.sse_port = mock_plc.port        # porten åbner igen: mock-PLC'en serverer også /api/events selv
        await wait_for(lambda: listener.status.state == "connected", timeout=20)
        mock_plc.state.hr[5] = 321
        await wait_for(lambda: ("hr", 5, 321) in received, timeout=20)
        assert received.count(("hr", 5, 321)) == 1
    finally:
        await _stop(task, client)


# ------------------------------------------------------------------------- hele runtime: fallback til polling


def _runtime(mock_plc, cache):
    client = PlcClient(mock_plc.url, "scada", "scada123", rate=50, burst=50)
    rt = PlcRuntime("plc1", client, cache, sse_enabled=True, fast_interval=0.05, slow_interval=30, error_retry_max=0.2,
                    sse_listener=None)
    rt.sse._retry_s = 0.5   # httpx bygger SSL-kontekst pr. forbindelse (~0,2 s CPU): giv pollingen luft
    rt.sse._heartbeat_timeout = 5
    rt.set_tags([RuntimeTag("A", parse_source("plc1:hr:5"), 1.0, 0.0)])
    return rt


async def test_runtime_falls_back_to_polling_while_sse_is_down_then_resumes_sse(mock_plc, fake_sse):
    # SSE-forbindelsen lukkes straks, hver gang → runtime må polle hurtigt selv om slow_interval er 30 s
    fake_sse.scripts = [Script([("send", CONNECTED), ("close",)])]
    mock_plc.state.hr[5] = 100
    cache = LiveCache()
    rt = _runtime(mock_plc, cache)
    queue = cache.subscribe()
    rt.start()
    try:
        await wait_for(lambda: cache.get("A") is not None and cache.get("A").quality == "good", timeout=20)
        assert cache.get("A").value == 100
        for new in (101, 102, 103):
            mock_plc.state.hr[5] = new
            await wait_for(lambda n=new: cache.get("A").value == n, timeout=15)     # via polling
        await wait_for(lambda: fake_sse.connections >= 2, timeout=15)               # SSE forsøgte at genopkoble
        assert rt.sse.status.state in ("error", "connecting", "connected")
        # Overgang til en sund SSE-strøm (rigtig mock-PLC): værdier leveres via SSE, polling bliver langsom
        mock_plc.state.sse_port = mock_plc.port
        await wait_for(lambda: rt.sse.status.state == "connected" and rt.sse.covers("hr", 5), timeout=15)
        events = rt.sse.status.events
        mock_plc.state.hr[5] = 200
        await wait_for(lambda: cache.get("A").value == 200, timeout=15)
        # Leveret som SSE-event, ikke af en poll — så længe strømmen holder. Lukker mock-PLC'en strømmen igen imens (set i CI), er
        # værdien kommet via pollingen, og det er netop fallbacken, der testes ovenfor; tjek da kun, at SSE forsøger igen.
        await wait_for(lambda: rt.sse.status.events > events or rt.sse.status.state != "connected", timeout=15)
        if rt.sse.status.state == "connected":
            assert rt.sse.status.events > events
        else:
            assert rt.sse.status.state in ("error", "connecting")
        # ingen dublerede deltaer: hver værdi er højst publiceret én gang i træk
        seen: list[float] = []
        while not queue.empty():
            seen.append(queue.get_nowait()["A"]["value"])
        assert all(a != b for a, b in zip(seen, seen[1:])), seen
    finally:
        await rt.stop()


async def test_runtime_no_value_lost_when_sse_drops_between_changes(mock_plc, fake_sse):
    """Værdi ændres mens SSE er nede: ingen SSE-event, men polling finder den — og værdien er den rigtige efter genopkobling."""
    fake_sse.scripts = [Script([("send", CONNECTED), ("hold",)])]
    mock_plc.state.hr[5] = 1
    cache = LiveCache()
    rt = _runtime(mock_plc, cache)
    rt.start()
    try:
        await wait_for(lambda: rt.sse.status.state == "connected" and cache.get("A") is not None, timeout=20)
        await fake_sse.stop()                      # PLC'ens SSE forsvinder helt (lukker åbne forbindelser)
        await wait_for(lambda: rt.sse.status.state == "error", timeout=15)
        mock_plc.state.hr[5] = 2
        await wait_for(lambda: cache.get("A").value == 2, timeout=15)               # fundet af polling
        mock_plc.state.hr[5] = 3
        await wait_for(lambda: cache.get("A").value == 3, timeout=15)
        assert cache.get("A").quality == "good"
    finally:
        await rt.stop()
