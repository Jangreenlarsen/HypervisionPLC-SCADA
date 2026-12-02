"""Absolut sessionslevetid (SIK-6): loft pr. rolle, ingen glidende fornyelse ud over loftet, WebSocket fornyer ikke (undtagen panel)."""

import hashlib
import time

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PW = "test-admin-pw-1"
H = 3600.0


def _settings(tmp_path, **kw):
    return Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, **kw)


def _login(client, user, pw):
    return client.post("/api/auth/login", json={"username": user, "password": pw})


@pytest.fixture
def admin(tmp_path):
    with TestClient(create_app(_settings(tmp_path))) as c:
        assert _login(c, "admin", ADMIN_PW).status_code == 200
        yield c


def _make_user(admin_client, username, role, pw="Hemmelig-123"):
    assert admin_client.post("/api/users", json={"username": username, "role": role, "password": pw}).status_code == 201
    c = TestClient(admin_client.app)
    assert _login(c, username, pw).json()["must_change_password"] is True
    assert c.post("/api/auth/password", json={"old_password": pw, "new_password": pw + "-ny"}).status_code == 204
    return c      # (skiftet adgangskode: de øvrige sessioner for brugeren slettes, men denne klients session bevares)


def _db(client):
    return client.app.state.auth_service.db


def _hash(client):
    return hashlib.sha256(client.cookies.get("scada_session").encode()).hexdigest()


def _age(client, hours, *, expires_in=2 * H):
    """Gør klientens session `hours` gammel, men stadig glidende gyldig (udløber om `expires_in` s)."""
    now = time.time()
    _db(client)._execute("UPDATE sessions SET created_at = ?, expires_at = ? WHERE token_hash = ?",
                         (now - hours * H, now + expires_in, _hash(client)))


def test_engineer_session_ends_after_12_hours_even_while_in_use(admin):
    eng = _make_user(admin, "tekniker", "engineer")
    _age(eng, 11.0)
    assert eng.get("/api/auth/me").status_code == 200                 # under loftet
    _age(eng, 12.5)                                                    # den glidende udløbstid er stadig i fremtiden …
    r = eng.get("/api/auth/me")
    assert r.status_code == 401 and r.json()["error"] == "Sessionen er udløbet — log ind igen"   # … men loftet er nået
    assert _db(admin).get_session(_hash(eng)) is None                  # sessionen er slettet
    r = eng.get("/api/auth/me")                                        # parallelle kald med samme token får samme besked
    assert r.status_code == 401 and "Sessionen er udløbet" in r.json()["error"]
    assert _login(eng, "tekniker", "Hemmelig-123-ny").status_code == 200   # nyt login virker (nyt token)
    assert eng.get("/api/auth/me").status_code == 200


def test_admin_has_the_privileged_cap_and_viewer_operator_the_longer_one(admin):
    for role in ("viewer", "operator"):
        c = _make_user(admin, f"bruger_{role}", role)
        _age(c, 13.0)
        assert c.get("/api/auth/me").status_code == 200, role          # 12 t gælder ikke betjeningen
        _age(c, 25.0)
        r = c.get("/api/auth/me")
        assert r.status_code == 401 and "Sessionen er udløbet" in r.json()["error"], role
    _age(admin, 13.0)
    assert admin.get("/api/auth/me").status_code == 401


def test_panel_has_no_cap(admin):
    panel = _make_user(admin, "vaeg", "panel")
    _age(panel, 24 * 30)
    assert panel.get("/api/auth/me").status_code == 200


def test_zero_means_no_cap_and_invalid_values_fall_back(tmp_path, monkeypatch):
    with TestClient(create_app(_settings(tmp_path, session_max_hours_privileged=0, session_max_hours=0))) as c:
        assert _login(c, "admin", ADMIN_PW).status_code == 200
        _age(c, 24 * 30)
        assert c.get("/api/auth/me").status_code == 200
    s = Settings(data_dir=tmp_path, session_max_hours_privileged=-1, session_max_hours=float("nan"))
    assert (s.session_max_hours_privileged, s.session_max_hours) == (12.0, 24.0)
    monkeypatch.setenv("SCADA_SESSION_MAX_HOURS_PRIVILEGED", "tolv")
    monkeypatch.setenv("SCADA_SESSION_MAX_HOURS", "-3")
    s = Settings(data_dir=tmp_path)
    assert (s.session_max_hours_privileged, s.session_max_hours) == (12.0, 24.0)
    monkeypatch.setenv("SCADA_SESSION_MAX_HOURS_PRIVILEGED", "6")
    monkeypatch.setenv("SCADA_SESSION_MAX_HOURS", "0")
    s = Settings(data_dir=tmp_path)
    assert (s.session_max_hours_privileged, s.session_max_hours) == (6.0, 0.0)


def test_renewal_never_pushes_expiry_past_the_cap(admin):
    eng = _make_user(admin, "tekniker", "engineer")
    _age(eng, 11.5, expires_in=30)                                     # udløber om 30 s → fornyes ved næste kald
    assert eng.get("/api/auth/me").status_code == 200
    session = _db(admin).get_session(_hash(eng))
    assert session["expires_at"] == pytest.approx(session["created_at"] + 12 * H, abs=2)   # ikke nu + 8 t
    assert session["expires_at"] < time.time() + 0.6 * H


def test_login_expiry_is_capped_when_the_sliding_window_is_longer(tmp_path):
    with TestClient(create_app(_settings(tmp_path, session_hours=20.0))) as c:
        assert _login(c, "admin", ADMIN_PW).status_code == 200
        session = _db(c).get_session(_hash(c))
        assert session["expires_at"] - session["created_at"] == pytest.approx(12 * H, abs=5)


def test_websocket_does_not_renew_the_session_except_for_panel(admin):
    eng = _make_user(admin, "tekniker", "engineer")
    panel = _make_user(admin, "vaeg", "panel")
    for client, renews in ((eng, False), (panel, True)):
        _age(client, 1.0, expires_in=1000)                             # snart udløbet (glidende)
        cookie = {"cookie": f"scada_session={client.cookies.get('scada_session')}"}
        with client.websocket_connect("/ws/live", headers=cookie) as ws:
            ws.send_json({"type": "subscribe", "tags": []})
            assert ws.receive_json()["type"] in ("alarms", "snapshot")
        expires = _db(admin).get_session(_hash(client))["expires_at"]
        if renews:
            assert expires > time.time() + 7 * H                       # panelet fornyes af WebSocket-trafikken
        else:
            assert expires < time.time() + 1100                        # åben fane holder ikke sessionen i live
        # …og et almindeligt kald fornyer stadig (kun panel/eng har et loft langt over 1 t)
        assert client.get("/api/auth/me").status_code == 200
        assert _db(admin).get_session(_hash(client))["expires_at"] > time.time() + 7 * H


def test_websocket_is_closed_with_4401_when_the_cap_is_reached(admin):
    from starlette.websockets import WebSocketDisconnect

    eng = _make_user(admin, "tekniker", "engineer")
    _age(eng, 13.0)
    cookie = {"cookie": f"scada_session={eng.cookies.get('scada_session')}"}
    with eng.websocket_connect("/ws/live", headers=cookie) as ws:
        assert ws.receive_json() == {"type": "error", "error": "Du er ikke logget ind"}
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
        assert info.value.code == 4401


def test_a_clock_that_went_back_cannot_extend_the_cap(admin):
    eng = _make_user(admin, "tekniker", "engineer")
    now = time.time()
    _db(eng)._execute("UPDATE sessions SET created_at = ?, expires_at = ? WHERE token_hash = ?", (now + 100 * H, now + 30, _hash(eng)))
    assert eng.get("/api/auth/me").status_code == 200
    session = _db(admin).get_session(_hash(eng))
    assert session["expires_at"] < time.time() + 8.1 * H          # created_at i fremtiden regnes som "nu": ikke created + 12 t
