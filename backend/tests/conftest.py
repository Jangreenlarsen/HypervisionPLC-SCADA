from __future__ import annotations

import socket
import threading
import time
from dataclasses import dataclass
from typing import Iterator

import pytest
import uvicorn

from mock_plc.app import MockPlcState, create_mock_plc, default_state

import app.services.auth as _auth
import app.services.clock as _clock

# Lav scrypt-omkostning i tests (QA-2): hver oprettelse/login koster ellers ~50 ms CPU. Hashen gemmer selv n/r/p, så
# verifikationen er uændret; produktionens værdi står i app/services/auth.py og testes ikke her.
_auth._SCRYPT = {"n": 2**10, "r": 8, "p": 1}


# Testmaskinens NTP-tilstand (fx en CI-container uden tidsserver) må ikke få ugeprogrammer og trend-oprydning til at vente
# (TID-1). Testene af selve urvagten sætter kilden eksplicit.
_clock.sync_source = lambda: None


@pytest.fixture(autouse=True)
def _publisher_keys(tmp_path_factory, monkeypatch):
    """SIK-4: tjenesten og scada-tool kontrollerer pakkers signatur mod nøglerne i SCADA_KEYS_DIR — i testene en engangsnøgle
    (tests/sigkeys.py), aldrig udgiverens rigtige. Testene af signaturerne sætter selv mappen, hvor det betyder noget."""
    from tests import sigkeys
    d = tmp_path_factory.getbasetemp() / "publisher-keys"
    if not (d / sigkeys.KEY_NAME).exists():
        sigkeys.install_key(d)
    monkeypatch.setenv("SCADA_KEYS_DIR", str(d))
    return d


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class MockHandle:
    state: MockPlcState
    url: str
    port: int


class _Server:
    def __init__(self, app, port: int):
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                timeout_graceful_shutdown=1)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "_Server":
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("mock-PLC startede ikke")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


@pytest.fixture
def mock_plc() -> Iterator[MockHandle]:
    state = default_state()
    port = free_port()
    state.sse_port = port
    state.sse_heartbeat_s = 1.0
    with _Server(create_mock_plc(state), port):
        yield MockHandle(state, f"http://127.0.0.1:{port}", port)


async def wait_for(predicate, timeout: float = 5.0, interval: float = 0.05):
    """Vent (async) til predicate() er sand; returnér værdien eller fejl med timeout."""
    import anyio

    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError("betingelse blev ikke opfyldt inden for timeout")
        await anyio.sleep(interval)
