"""/ws/live (SIK-7): origin før accept, loft pr. bruger, hastighedsgrænse på beskeder, PLC-fejltekst og -liste efter rolle/adgang."""

import contextlib
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api import live_ws
from app.api.live_ws import FLOOD_MAX, MAX_WS_PER_USER, SUBSCRIBE_MAX, _allowed_plcs, _plc_summary
from app.config import Settings
from app.main import create_app
from app.services.auth import CurrentUser
from app.logthrottle import log_throttle
from app.services.metrics import render

ADMIN_PW = "test-admin-pw-1"
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><text id="Niveau_A">-</text></svg>')


def _wait(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not (value := predicate()):
        if time.monotonic() > deadline:
            raise AssertionError("timeout")
        time.sleep(0.05)
    return value


@pytest.fixture(autouse=True)
def _reset_throttle():
    log_throttle.reset()
    yield


@pytest.fixture
def api(tmp_path):
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0)
    with TestClient(create_app(settings)) as c:
        assert c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW}).status_code == 200
        yield c


def _cookie(client):
    return {"cookie": f"scada_session={client.cookies.get('scada_session')}"}


def _health(client):
    return client.app.state.health_service


def _session(client):
    import hashlib
    return hashlib.sha256(client.cookies.get("scada_session").encode()).hexdigest()


def _new_login(api, user="admin", pw=ADMIN_PW):
    c = TestClient(api.app)
    assert c.post("/api/auth/login", json={"username": user, "password": pw}).status_code == 200
    return c


# ------------------------------------------------------------------------------------------------ origin

def _rejected_with_4403(client, origin):
    """Forbindelsen accepteres kun for at sige fra: en fejlbesked (ingen data) og så 4403."""
    with client.websocket_connect("/ws/live", headers={**_cookie(client), "origin": origin}) as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error" and "origin" in msg["error"]
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
        return info.value.code


def test_foreign_origin_gets_an_error_and_4403_without_any_data(api, caplog):
    with caplog.at_level("ERROR"):
        assert _rejected_with_4403(api, "http://evil.example") == 4403
    assert _health(api).ws_rejected["origin"] == 1
    assert _health(api).ws_clients == 0 and _health(api).ws_per_user == {}
    assert any("fremmed origin" in r.getMessage() for r in caplog.records)
    for _ in range(5):                                   # en gentagen afvisning fylder ikke loggen (log_throttle), men tælles
        _rejected_with_4403(api, "http://evil.example")
    assert _health(api).ws_rejected["origin"] == 6
    assert sum("fremmed origin" in r.getMessage() for r in caplog.records) == 1


def test_same_origin_and_missing_origin_are_accepted(api):
    for origin in ({"origin": "http://testserver"}, {}):
        with api.websocket_connect("/ws/live", headers={**_cookie(api), **origin}) as ws:
            ws.send_json({"type": "subscribe", "tags": []})
            assert ws.receive_json()["type"] in ("alarms", "snapshot")
    assert _health(api).ws_rejected["origin"] == 0


def test_origin_with_other_port_or_host_is_rejected(api):
    for origin in ("http://testserver.evil.example", "https://evil.example:8443", "null"):
        assert _rejected_with_4403(api, origin) == 4403, origin


# ------------------------------------------------------------------------------------------------ loft pr. bruger

def test_per_user_limit_and_counter_falls_when_a_connection_closes(api):
    with contextlib.ExitStack() as stack:
        sockets = []
        for _ in range(MAX_WS_PER_USER):
            ws = stack.enter_context(api.websocket_connect("/ws/live", headers=_cookie(api)))
            assert ws.receive_json()["type"] == "alarms"                  # sendt først efter at forbindelsen er talt
            sockets.append(ws)
        assert _health(api).ws_per_user == {_session(api): MAX_WS_PER_USER}
        with api.websocket_connect("/ws/live", headers=_cookie(api)) as extra:
            msg = extra.receive_json()
            assert msg["type"] == "error" and "For mange åbne live-forbindelser" in msg["error"] and str(MAX_WS_PER_USER) in msg["error"]
            with pytest.raises(WebSocketDisconnect) as info:
                extra.receive_json()
            assert info.value.code == 4429
        assert _health(api).ws_rejected["limit"] == 1
        assert _health(api).ws_per_user == {_session(api): MAX_WS_PER_USER}      # den afviste blev ikke talt med
        sockets[0].close()
        _wait(lambda: _health(api).ws_per_user.get(_session(api)) == MAX_WS_PER_USER - 1)
        with api.websocket_connect("/ws/live", headers=_cookie(api)) as again:   # plads igen
            assert again.receive_json()["type"] == "alarms"
    _wait(lambda: _health(api).ws_per_user == {} and _health(api).ws_clients == 0)    # alt ryddet op ved lukning


def test_limit_is_per_session_so_a_shared_account_on_many_screens_is_not_blocked(api):
    second = _new_login(api)                               # samme konto, egen session (en anden skærm)
    assert _session(second) != _session(api)
    with contextlib.ExitStack() as stack:
        for _ in range(MAX_WS_PER_USER):
            assert stack.enter_context(api.websocket_connect("/ws/live", headers=_cookie(api))).receive_json()["type"] == "alarms"
        with second.websocket_connect("/ws/live", headers=_cookie(second)) as ws:
            assert ws.receive_json()["type"] == "alarms"
        assert _health(api).ws_per_user[_session(api)] == MAX_WS_PER_USER


def test_limit_is_per_user(api):
    api.post("/api/users", json={"username": "andre", "role": "viewer", "password": "Hemmelig-123"})
    other = TestClient(api.app)
    other.post("/api/auth/login", json={"username": "andre", "password": "Hemmelig-123"})
    other.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})
    with contextlib.ExitStack() as stack:
        for _ in range(MAX_WS_PER_USER):
            assert stack.enter_context(api.websocket_connect("/ws/live", headers=_cookie(api))).receive_json()["type"] == "alarms"
        with other.websocket_connect("/ws/live", headers=_cookie(other)) as ws:
            assert ws.receive_json()["type"] == "alarms"                   # en anden bruger rammes ikke af admins loft


# ------------------------------------------------------------------------------------------------ hastighedsgrænse

def test_real_flood_closes_with_1008(api):
    with api.websocket_connect("/ws/live", headers=_cookie(api)) as ws:
        for _ in range(FLOOD_MAX + 1):
            ws.send_json({"type": "subscribe", "tags": []})
        seen = []
        with pytest.raises(WebSocketDisconnect) as info:
            while True:
                seen.append(ws.receive_json())
        assert info.value.code == 1008
        assert any(m["type"] == "error" and "For mange beskeder" in m["error"] for m in seen)
    assert _health(api).ws_rejected["rate"] == 1
    _wait(lambda: _health(api).ws_per_user == {})


def test_a_burst_is_coalesced_not_closed(api, monkeypatch):
    """En normal byge (fx tastetryk i editoren) lukker ikke forbindelsen: de første behandles, resten samles til den seneste."""
    monkeypatch.setattr(live_ws, "SUBSCRIBE_WINDOW_S", 1.5)
    n = SUBSCRIBE_MAX + 5
    with api.websocket_connect("/ws/live", headers=_cookie(api)) as ws:
        for i in range(n):
            ws.send_json({"type": "subscribe", "tags": [f"T{i}"]})
        got: list[set[str]] = []
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            msg = ws.receive_json()
            if msg["type"] == "snapshot":
                got.append(set(msg["values"]))
                if f"T{n - 1}" in got[-1]:
                    break
        assert got[:SUBSCRIBE_MAX] == [{f"T{i}"} for i in range(SUBSCRIBE_MAX)]        # de første fik straks svar
        assert got[-1] == {f"T{n - 1}"}                                                 # den seneste blev anvendt, da vinduet tillod det
        assert all(f"T{i}" not in s for s in got for i in range(SUBSCRIBE_MAX, n - 1))  # de mellemliggende er samlet væk
    assert _health(api).ws_rejected["rate"] == 0


def test_normal_subscribe_rate_is_fine(api):
    with api.websocket_connect("/ws/live", headers=_cookie(api)) as ws:
        for _ in range(SUBSCRIBE_MAX):
            ws.send_json({"type": "subscribe", "tags": []})
        snapshots = 0
        while snapshots < SUBSCRIBE_MAX:
            snapshots += ws.receive_json()["type"] == "snapshot"
    assert _health(api).ws_rejected["rate"] == 0


# ------------------------------------------------------------------------------------------------ ingen lækkede pladser

def test_an_exception_during_setup_does_not_leak_counters_or_subscriptions(api, monkeypatch):
    app = api.app
    queues_before = (len(app.state.cache._subscribers), len(app.state.alarm_service._subscribers))

    def boom(_user):
        raise RuntimeError("visible_tags fejlede")

    monkeypatch.setattr(app.state.scope_service, "visible_tags", boom)
    for _ in range(MAX_WS_PER_USER + 3):                     # flere gange end loftet: lækkede pladser ville give 4429
        with pytest.raises(Exception):
            with api.websocket_connect("/ws/live", headers=_cookie(api)) as ws:
                ws.receive_json()
    assert _health(api).ws_clients == 0 and _health(api).ws_per_user == {}
    assert (len(app.state.cache._subscribers), len(app.state.alarm_service._subscribers)) == queues_before
    monkeypatch.undo()
    with api.websocket_connect("/ws/live", headers=_cookie(api)) as ws:      # og en almindelig forbindelse virker stadig
        assert ws.receive_json()["type"] == "alarms"


# ------------------------------------------------------------------------------------------------ plcs-beskeden

class _FakeDb:
    def __init__(self):
        self.plcs = [{"key": "a", "name": "PLC A"}, {"key": "b", "name": "PLC B"}]
        self.tags = [{"name": "T1", "plc": "a"}, {"name": "T2", "plc": "b"}, {"name": "T3", "plc": "a"}]

    def list_plcs(self):
        return self.plcs

    def list_tags(self):
        return self.tags


def _manager():
    return SimpleNamespace(db=_FakeDb(), status=lambda key: {"state": "error", "message": f"Timeout mod http://10.9.9.9 ({key})",
                                                             "sse": {"state": "connected"}})


def _user(role, drawings=None):
    return CurrentUser("u", role, False, "h", drawings)


def test_plc_message_is_only_sent_to_engineer_and_admin():
    m = _manager()
    for role in ("engineer", "admin"):
        out = _plc_summary(m, _user(role))
        assert out["a"]["message"] == "Timeout mod http://10.9.9.9 (a)" and set(out) == {"a", "b"}, role
    for role in ("viewer", "operator", "panel"):
        out = _plc_summary(m, _user(role))
        assert out["a"] == {"name": "PLC A", "state": "error", "message": "", "sse": "connected"}, role
        assert "10.9.9.9" not in str(out)


def test_scoped_user_only_gets_plcs_that_have_visible_tags():
    m = _manager()
    allowed = _allowed_plcs(m, {"T1", "ikke-et-tag"})
    assert allowed == {"a"}
    assert set(_plc_summary(m, _user("operator", frozenset({"x"})), allowed)) == {"a"}
    assert _allowed_plcs(m, None) is None                                   # ingen begrænsning
    assert _allowed_plcs(m, set()) == set() and _plc_summary(m, _user("viewer", frozenset()), set()) == {}
    assert set(_plc_summary(m, _user("operator"), None)) == {"a", "b"}


def test_plcs_over_the_websocket_follow_role_and_scope(api, mock_plc):
    assert api.post("/api/plcs", json={"key": "plc1", "base_url": mock_plc.url, "username": "scada", "password": "scada123",
                                       "sse_enabled": False}).status_code == 201
    assert api.post("/api/plcs", json={"key": "plc2", "base_url": "http://127.0.0.1:1", "username": "x", "password": "y",
                                       "sse_enabled": False}).status_code == 201
    assert api.post("/api/tags", json={"name": "Niveau_A", "source": "plc1:hr:1"}).status_code == 201
    a = api.post("/api/drawings", json={"name": "Anlæg A", "svg": SVG}).json()["drawing"]["id"]
    assert api.post("/api/users", json={"username": "op_a", "role": "operator", "password": "Hemmelig-123", "drawings": [a]}).status_code == 201
    op = TestClient(api.app)
    op.post("/api/auth/login", json={"username": "op_a", "password": "Hemmelig-123"})
    op.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})

    def first_plcs(client):
        with client.websocket_connect("/ws/live", headers=_cookie(client)) as ws:
            ws.send_json({"type": "subscribe", "tags": []})
            for _ in range(50):
                msg = ws.receive_json()
                if msg["type"] == "plcs":
                    return msg["plcs"]
        raise AssertionError("ingen plcs-besked")

    admin_view = first_plcs(api)
    assert set(admin_view) == {"plc1", "plc2"}                              # uændret for tekniker/admin
    op_view = first_plcs(op)
    assert set(op_view) == {"plc1"}                                         # kun PLC'en med tags i brugerens tegning
    assert all(p["message"] == "" for p in op_view.values())


def test_metrics_expose_the_rejected_counters():
    text = render({"ws_clients": 1, "ws_rejected": {"origin": 2, "limit": 1, "rate": 0}})
    assert 'scada_ws_rejected_total{reason="origin"} 2' in text
    assert 'scada_ws_rejected_total{reason="limit"} 1' in text
    assert 'scada_ws_rejected_total{reason="rate"} 0' in text
