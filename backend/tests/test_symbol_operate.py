"""Symbolstandard fase 3: betjening — skriveplan, break-before-make, stop ved fejl, puls med hvile, fejl/låst,
nøglelås, samtidighed, accept, trykknap/setpunkt, adgang og forhåndsvisning."""

import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_symbols import ADMIN_PW, SVG, TAGS, dec_bin

V1 = "V1"


def _wait(predicate, timeout=6.0):
    deadline = time.monotonic() + timeout
    while not (value := predicate()):
        if time.monotonic() > deadline:
            raise AssertionError("timeout")
        time.sleep(0.05)
    return value


def _client(tmp_path, timeout_s=5.0):
    settings = Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.1, plc_rate=9, symbol_tick_s=0.1,
                        alarm_tick_s=0.1, plc_timeout_s=timeout_s, frontend_dir=tmp_path / "nope",
                        admin_password=ADMIN_PW, backup_hours=0)
    return TestClient(create_app(settings))


def _setup(c, mock_plc, config=None, element=V1, pin=None, extra_tags=()):
    c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    c.post("/api/plcs", json={"key": "plc1", "base_url": mock_plc.url, "username": "scada",
                              "password": "scada123", "sse_enabled": False})
    for t in (*TAGS, *extra_tags):
        c.post("/api/tags", json=t)
    did = c.post("/api/drawings", json={"name": "Anlæg", "svg": SVG}).json()["drawing"]["id"]
    body = {"config": config or dec_bin(display="remote")}
    if pin:
        body["pin"] = pin
    r = c.put(f"/api/drawings/{did}/symbols/{element}/config", json=body)
    assert r.status_code == 200, r.text
    names = [t["name"] for t in (*TAGS, *extra_tags)]
    _wait(lambda: all(v["quality"] == "good" for v in c.get(f"/api/live?tags={','.join(names)}").json()["values"].values()))
    c.did = did
    return did


def _op(c, position, pin=None, element=V1):
    body = {"position": position}
    if pin is not None:
        body["pin"] = pin
    return c.post(f"/api/drawings/{c.did}/symbols/{element}/operate", json=body)


def _coil_writes(mock_plc):
    return [(a, v) for k, a, v in mock_plc.state.writes if k == "coil"]


def _set_bits(mock_plc, n):
    mock_plc.state.coils[10], mock_plc.state.coils[11], mock_plc.state.coils[12] = bool(n & 1), bool(n & 2), bool(n & 4)
    mock_plc.state.di[10], mock_plc.state.di[11], mock_plc.state.di[12] = bool(n & 1), bool(n & 2), bool(n & 4)


@pytest.fixture
def api(tmp_path, mock_plc):
    with _client(tmp_path) as c:
        yield c


# ------------------------------------------------------------------ skriveplan

def test_break_before_make_and_only_changed_signals(api, mock_plc):
    _set_bits(mock_plc, 1)                    # position 1: Bit0=1
    _setup(api, mock_plc)
    _wait(lambda: api.app.state.symbol_runtime.state(api.did, V1) and api.app.state.symbol_runtime.state(api.did, V1).pos == 0)
    mock_plc.state.writes.clear()
    r = _op(api, 5)                           # position 6 = 110: Bit0 0 (først), Bit1 1, Bit2 1
    assert r.status_code == 200, r.text
    assert _coil_writes(mock_plc) == [(10, False), (11, True), (12, True)]
    assert [w["tag"] for w in r.json()["writes"]] == ["Bit0", "Bit1", "Bit2"]
    entry = api.get("/api/audit?action=symbol.operate").json()[0]
    assert entry["result"] == "ok" and entry["detail"]["position"] == "6" and entry["detail"]["from"] == "1"
    # PLC'en melder tilbage (DI 10 følger coil 10 — det gør mock-PLC'en ikke selv)
    for a in (10, 11, 12):
        mock_plc.state.di[a] = mock_plc.state.coils[a]
    # Allerede i position 6 → kun det der mangler skrives (intet)
    _wait(lambda: api.app.state.symbol_runtime.state(api.did, V1).pos == 5)
    cache = api.app.state.cache   # skriveplanen sammenligner med kommandoernes værdier
    _wait(lambda: [cache.get(t).value for t in ('Bit0', 'Bit1', 'Bit2')] == [False, True, True])
    mock_plc.state.writes.clear()
    assert _op(api, 5).status_code == 200 and _coil_writes(mock_plc) == []


def test_expected_position_is_checked_against_shown_or_chosen(api, mock_plc):
    """BET-2: klientens forventede position skal være den viste eller den sidst valgte (hurtige tryk); ellers 409."""
    _set_bits(mock_plc, 1)                    # PLC'en står i position 1 (indeks 0)
    _setup(api, mock_plc)
    _wait(lambda: api.app.state.symbol_runtime.state(api.did, V1) and api.app.state.symbol_runtime.state(api.did, V1).pos == 0)

    def op(position, expected=None):
        body = {"position": position}
        if expected is not None:
            body["expected"] = expected
        return api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json=body)

    mock_plc.state.writes.clear()
    r = op(5, expected=3)                     # operatøren regnede med 4, men PLC'en står i 1
    assert r.status_code == 409, r.text
    assert "Positionen er ændret til" in r.json()["error"] and "tjek og prøv igen" in r.json()["error"]
    assert _coil_writes(mock_plc) == []
    entry = api.get("/api/audit?action=symbol.operate").json()[0]
    assert entry["result"] == "error" and entry["detail"]["expected"] == "4" and entry["detail"]["actual"] == "1"

    assert op(5, expected=0).status_code == 200                      # den viste position
    assert _coil_writes(mock_plc)                                     # skrevet
    # PLC'en har endnu ikke svaret: serveren viser stadig 1, men 6 er sidst valgt — hurtige tryk tæller videre derfra
    assert op(6, expected=5).status_code == 200
    assert op(6, expected=3).status_code == 409                      # hverken vist (1) eller valgt (7)
    assert op(0, expected=6).status_code == 200


def test_stale_chosen_does_not_satisfy_expected(api, mock_plc):
    """Reviewer: en forældet sidst valgt position (PLC'en har selv flyttet sig siden) må ikke give et match."""
    _set_bits(mock_plc, 1)                    # PLC'en står i position 1 (indeks 0)
    _setup(api, mock_plc)
    rt = api.app.state.symbol_runtime
    _wait(lambda: rt.state(api.did, V1) and rt.state(api.did, V1).pos == 0)
    rt.set_chosen((api.did, V1), 5, "tidligere", time.time() - 120)      # valgt for to minutter siden, PLC'en står andetsteds
    _wait(lambda: rt.state(api.did, V1).pos == 0)
    mock_plc.state.writes.clear()
    r = api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json={"position": 2, "expected": 5})
    assert r.status_code == 409 and "Positionen er ændret til" in r.json()["error"], r.text
    assert _coil_writes(mock_plc) == []
    r = api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json={"position": 2, "expected": 0})
    assert r.status_code == 200, r.text


def test_concurrent_shifts_with_same_expected_only_one_wins(api, mock_plc):
    """A (0→5) og B (0→3) forventer begge 0: kun ét skift udføres, det andet afvises, og PLC'en får kun det enes skrivninger."""
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc)
    _wait(lambda: api.app.state.symbol_runtime.state(api.did, V1).pos == 0)
    mock_plc.state.writes.clear()
    mock_plc.state.slow_writes, mock_plc.state.slow_write_s = 3, 0.3
    results = {}

    def go(name, pos):
        results[name] = api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json={"position": pos, "expected": 0})

    ta, tb = threading.Thread(target=go, args=("A", 5)), threading.Thread(target=go, args=("B", 2))
    ta.start()
    time.sleep(0.05)
    tb.start()
    ta.join()
    tb.join()
    assert sorted(r.status_code for r in results.values()) == [200, 409], [r.text for r in results.values()]
    winner = "A" if results["A"].status_code == 200 else "B"
    assert _coil_writes(mock_plc) == ([(10, False), (11, True), (12, True)] if winner == "A" else [(11, True)])


def test_expected_is_checked_under_the_lock_after_a_slow_pin_check(api, mock_plc, monkeypatch):
    """Under den langsomme nøglekontrol holder B symbolets lås og kontrollerer `expected` bagefter, mod frisk tilstand —
    et samtidigt skift A kan ikke snige sig ind (afvises: 'betjenes allerede'), og B's forventning er stadig sand."""
    _set_bits(mock_plc, 1)
    cfg = dec_bin(display="remote", lock={"positions": [False] * 5 + [True, False], "leave": False})
    _setup(api, mock_plc, cfg, pin="4711")
    svc = api.app.state.symbol_operate_service
    order = []
    real = svc._check_pin

    def slow(*a, **k):
        order.append("pin")
        time.sleep(0.5)
        return real(*a, **k)

    monkeypatch.setattr(svc, "_check_pin", slow)
    res = {}

    def b():
        res["B"] = api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json={"position": 5, "pin": "4711", "expected": 0})

    t = threading.Thread(target=b)
    t.start()
    _wait(lambda: order)
    res["A"] = api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json={"position": 2, "expected": 0})
    t.join()
    assert res["A"].status_code == 409 and "betjenes allerede" in res["A"].json()["error"]
    assert res["B"].status_code == 200, res["B"].text


def test_operate_without_expected_still_works_and_is_logged(api, mock_plc, caplog):
    import logging
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc)
    with caplog.at_level(logging.INFO, logger="app.services.symbol_operate"):
        assert _op(api, 5).status_code == 200                        # ældre klient / ukendt position: ingen kontrol
    assert "uden 'expected'" in caplog.text
    assert api.get("/api/audit?action=symbol.operate").json()[0]["detail"]["expected_missing"] is True


def test_plan_endpoint_shows_writes_without_writing(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc)
    mock_plc.state.writes.clear()
    r = api.get(f"/api/drawings/{api.did}/symbols/{V1}/plan/5")
    assert r.status_code == 200 and [(w["tag"], w["value"]) for w in r.json()["writes"]] == [("Bit0", 0), ("Bit1", 1), ("Bit2", 1)]
    assert mock_plc.state.writes == []


def test_failed_write_stops_the_plan_and_reports_exactly(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc)
    mock_plc.state.writes.clear()
    mock_plc.state.reject_addr[("coil", 12)] = "Udgang låst af PLC-program"
    r = _op(api, 5)
    assert r.status_code == 409
    body = r.json()
    assert "Udgang låst af PLC-program" in body["error"] and "Skrevet: Bit0, Bit1" in body["error"]
    assert "ikke skrevet: Bit2" in body["error"] and body["not_written"] == ["Bit2"]
    assert _coil_writes(mock_plc) == [(10, False), (11, True)]          # intet rulles tilbage
    assert api.get("/api/audit?action=symbol.operate").json()[0]["result"] == "error"
    assert (api.app.state.symbol_runtime.chosen.get((api.did, V1)) or {}).get("chosen") != 5


def test_register_pulse_writes_value_then_rest(api, mock_plc):
    cfg = dec_bin(display="local", signals=[{"id": "S1", "tag": "Mode"},
                                            {"id": "S2", "tag": "Kommando", "write": "pulse", "ms": 200, "rest": 0}],
                  positions=[{"label": "Hand"}, {"label": "0"}, {"label": "Auto"}],
                  planes=[{"signal": "S1", "values": [0, 1, 2]}, {"signal": "S2", "values": [11, 12, 13]}],
                  anims=[])
    _setup(api, mock_plc, cfg)
    mock_plc.state.writes.clear()
    r = _op(api, 2)
    assert r.status_code == 200, r.text
    hr = [(a, v) for k, a, v in mock_plc.state.writes if k == "hr"]
    assert hr == [(30, 2), (33, 13), (33, 0)]                # sæt Mode, puls 13 → hvile 0
    rows = api.get("/api/audit?action=symbol.operate").json()
    assert len(rows) == 1 and rows[0]["result"] == "ok"      # ét spor: forsøget (BET-6) har fået sit udfald
    assert rows[0]["detail"]["plan"] == ["Mode", "Kommando"]


PULSE_CFG = dec_bin(display="local", signals=[{"id": "S1", "tag": "Mode"},
                                               {"id": "S2", "tag": "Kommando", "write": "pulse", "ms": 200, "rest": 0}],
                    positions=[{"label": "A"}, {"label": "B"}],
                    planes=[{"signal": "S1", "values": [0, 1]}, {"signal": "S2", "values": [11, 12]}], anims=[])


def test_register_pulse_writes_rest_even_when_value_times_out(tmp_path, mock_plc):
    """Udfaldet af pulsværdien er ukendt (svaret tabt) → hvileværdien skrives alligevel."""
    with _client(tmp_path, timeout_s=0.5) as c:
        mock_plc.state.hr[30] = 1                  # Mode står allerede på B → planen er kun pulsen
        _setup(c, mock_plc, PULSE_CFG)
        mock_plc.state.writes.clear()
        mock_plc.state.slow_writes, mock_plc.state.slow_write_s = 1, 1.0
        r = _op(c, 1)
        assert r.status_code == 504 and "hvileværdien er skrevet" in r.json()["error"]
        assert [(a, v) for k, a, v in mock_plc.state.writes if k == "hr"] == [(33, 12), (33, 0)]
        assert mock_plc.state.hr[33] == 0


def test_timeout_on_set_write_stops_plan_before_pulse(tmp_path, mock_plc):
    with _client(tmp_path, timeout_s=0.5) as c:
        _setup(c, mock_plc, PULSE_CFG)
        mock_plc.state.writes.clear()
        mock_plc.state.slow_writes, mock_plc.state.slow_write_s = 1, 1.0   # Mode svarer for sent
        r = _op(c, 1)
        assert r.status_code == 504 and r.json()["not_written"] == ["Kommando"] and r.json()["uncertain"] == ["Mode"]
        assert "usikkert (intet svar fra PLC'en): Mode" in r.json()["error"]
        rows = c.get("/api/audit?action=symbol.operate").json()
        assert len(rows) == 1 and rows[0]["result"] == "uncertain"
        assert [(a, v) for k, a, v in mock_plc.state.writes if k == "hr"] == [(30, 1)]


# ------------------------------------------------------------------ blokering, samtidighed, adgang

def test_fault_tag_blocks_operation(api, mock_plc):
    _setup(api, mock_plc, dec_bin(display="remote", fault="Fejl"))
    mock_plc.state.di[11] = True
    _wait(lambda: api.get("/api/live?tags=Fejl").json()["values"]["Fejl"]["value"] is True)
    mock_plc.state.writes.clear()
    r = _op(api, 3)
    assert r.status_code == 409 and "Fejl er aktiv" in r.json()["error"] and mock_plc.state.writes == []


def test_concurrent_operation_is_refused(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc)
    mock_plc.state.slow_writes, mock_plc.state.slow_write_s = 3, 0.4
    results = []
    t1 = threading.Thread(target=lambda: results.append(_op(api, 5)))
    t1.start()
    time.sleep(0.15)
    results.append(_op(api, 2))
    t1.join()
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [r.text for r in results]
    assert any("betjenes allerede" in r.text for r in results)


def test_operator_needs_drawing_access_and_viewer_cannot_operate(api, mock_plc):
    _setup(api, mock_plc)
    other = api.post("/api/drawings", json={"name": "Andet", "svg": SVG}).json()["drawing"]["id"]
    for name, role, drawings in (("vis", "viewer", None), ("op_b", "operator", [other])):
        body = {"username": name, "role": role, "password": "Hemmelig-123"}
        if drawings:
            body["drawings"] = drawings
        api.post("/api/users", json=body)
    api.post("/api/auth/login", json={"username": "vis", "password": "Hemmelig-123"})
    api.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})
    assert _op(api, 1).status_code == 403
    api.post("/api/auth/login", json={"username": "op_b", "password": "Hemmelig-123"})
    api.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})
    r = _op(api, 1)
    assert r.status_code == 404 and "findes ikke" in r.json()["error"]
    # og symbolets kommando-tags kan ikke skrives uden om positionerne
    assert api.post("/api/tags/Bit1/write", json={"value": True}).status_code == 403


# ------------------------------------------------------------------ nøglelås

def test_locked_position_needs_pin_with_lockout(api, mock_plc):
    _set_bits(mock_plc, 1)
    cfg = dec_bin(display="remote", lock={"positions": [False] * 5 + [True, False], "leave": False})
    _setup(api, mock_plc, cfg, pin="4711")
    mock_plc.state.writes.clear()
    r = _op(api, 5)
    assert r.status_code == 403 and "indtast koden" in r.json()["error"]
    assert _op(api, 5, "0000").json()["error"] == "Forkert kode (1 af 3 forsøg)"
    assert _op(api, 5, "1111").status_code == 403
    r = _op(api, 5, "2222")
    assert r.status_code == 429 and "spærret i 60 s" in r.json()["error"]
    r = _op(api, 5, "4711")                                 # rigtig kode, men stadig spærret
    assert r.status_code == 429 and "spærret for dig" in r.json()["error"]
    assert mock_plc.state.writes == []
    api.app.state.symbol_operate_service.reset_pin_fails(api.did, V1)   # (som når en tekniker sætter koden igen)
    assert _op(api, 5, "4711").status_code == 200
    log = api.get("/api/audit?limit=50").json()
    assert [e["action"] for e in log if e["action"] in ("symbol.unlock",)] == ["symbol.unlock"]
    assert sum(e["action"] == "symbol.pin_failed" for e in log) == 3
    assert not re.search(r"(?<![0-9])(4711|2222)(?![0-9])", str(log))   # (tidsstempler kan indeholde cifrene)
    # Uden lås skiftes frit
    assert _op(api, 1).status_code == 200


def test_leaving_locked_position_needs_pin_when_chosen(api, mock_plc):
    _set_bits(mock_plc, 1)
    cfg = dec_bin(display="remote", lock={"positions": [True] + [False] * 6, "leave": True})
    _setup(api, mock_plc, cfg, pin="1234")
    _wait(lambda: api.app.state.symbol_runtime.state(api.did, V1) and api.app.state.symbol_runtime.state(api.did, V1).pos == 0)
    assert _op(api, 3).status_code == 403
    assert _op(api, 3, "1234").status_code == 200


# ------------------------------------------------------------------ accept, trykknap, setpunkt

def test_accept_takes_plc_position_and_writes_nothing(api, mock_plc):
    _set_bits(mock_plc, 3)
    _setup(api, mock_plc, dec_bin(display="local", validate_s=1, alarm="medium"))
    rt = api.app.state.symbol_runtime
    _wait(lambda: rt.state(api.did, V1) and rt.state(api.did, V1).state == "confirmed")
    rt.set_chosen((api.did, V1), 6, "olsen")
    _wait(lambda: rt.state(api.did, V1).state == "mismatch")
    mock_plc.state.writes.clear()
    r = api.post(f"/api/drawings/{api.did}/symbols/{V1}/accept")
    assert r.status_code == 200 and r.json()["label"] == "3"
    assert mock_plc.state.writes == [] and rt.state(api.did, V1).state == "confirmed"
    assert api.post(f"/api/drawings/{api.did}/symbols/{V1}/accept").status_code == 409


def test_pulse_and_entry_symbols(api, mock_plc):
    did = _setup(api, mock_plc, {"op": "pulse", "signals": [{"id": "S1", "tag": "Bit2"}], "pulse_ms": 150,
                                 "anims": [{"part": "Lampe_glas", "type": "fill", "src": "Bit2"}]}, element="Lampe")
    mock_plc.state.writes.clear()
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/pulse")
    assert r.status_code == 200 and _coil_writes(mock_plc) == [(12, True), (12, False)]
    api.put(f"/api/drawings/{did}/symbols/Lampe/config",
            json={"config": {"op": "entry", "signals": [{"id": "S1", "tag": "Setpunkt"}]}})
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/entry", json={"value": 150})
    assert r.status_code == 400 and "over maksimum 100" in r.json()["error"]
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/entry", json={"value": 42})
    assert r.status_code == 200 and r.json()["written"] == 42
    # forkert betjeningsform
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/pulse")
    assert r.status_code == 409 and "setpunkt" in r.json()["error"]


def test_pulse_needs_no_good_read_quality_but_entry_and_positions_do(api, mock_plc, monkeypatch):
    """En puls ("nulstil fejl") kan gives, selv om kommando-tagget ikke kan læses; setpunkt og positioner kræver frisk værdi."""
    from app.services.live_cache import LiveValue
    did = _setup(api, mock_plc, {"op": "pulse", "signals": [{"id": "S1", "tag": "Bit2"}], "pulse_ms": 150,
                                 "anims": [{"part": "Lampe_glas", "type": "fill", "src": "Bit2"}]}, element="Lampe")
    cache = api.app.state.symbol_operate_service.cache
    monkeypatch.setattr(cache, "get", lambda name: LiveValue(value=False, quality="comm_error"))
    mock_plc.state.writes.clear()
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/pulse")
    assert r.status_code == 200, r.text
    assert _coil_writes(mock_plc) == [(12, True), (12, False)]
    api.put(f"/api/drawings/{did}/symbols/Lampe/config",
            json={"config": {"op": "entry", "signals": [{"id": "S1", "tag": "Setpunkt"}]}})
    r = api.post(f"/api/drawings/{did}/symbols/Lampe/entry", json={"value": 42})
    assert r.status_code == 503 and "Ingen forbindelse" in r.json()["error"]


# ------------------------------------------------------------------ gamle bindinger og forhåndsvisning

def test_configured_symbol_ignores_old_bindings(api, mock_plc):
    did = _setup(api, mock_plc)
    api.delete(f"/api/drawings/{did}/symbols/{V1}/config")
    # v5.1.0: også et symbol uden opsætning afviser simple bindinger, og gamle bindinger i databasen bruges ikke
    assert api.put(f"/api/drawings/{did}/bindings/V1_greb",
                   json={"bindings": [{"tag": "Lys", "anim": "fill"}]}).status_code == 409
    ds = api.app.state.drawing_service
    ds.db.set_element_bindings(did, "V1_greb", ds._normalize_bindings([{"tag": "Lys", "anim": "fill"}]))
    assert not any(b["element"] == "V1_greb" for b in api.get(f"/api/drawings/{did}/view").json()["bindings"])
    api.put(f"/api/drawings/{did}/symbols/{V1}/config", json={"config": dec_bin()})
    assert not any(b["element"] == "V1_greb" and b["tag"] == "Lys"
                   for b in api.get(f"/api/drawings/{did}/view").json()["bindings"])


def test_preview_returns_plans_and_errors_without_saving(api, mock_plc):
    did = _setup(api, mock_plc)
    api.delete(f"/api/drawings/{did}/symbols/{V1}/config")
    r = api.post(f"/api/drawings/{did}/symbols/{V1}/preview", json={"config": dec_bin()})
    assert r.status_code == 200 and r.json()["errors"] == 0
    plans = r.json()["plans"]
    assert len(plans) == 7 and [(w["tag"], w["value"]) for w in plans[0]["writes"]] == [("Bit1", 0), ("Bit2", 0), ("Bit0", 1)]
    bad = dec_bin()
    bad["signals"][0]["tag"] = "Lys"
    r = api.post(f"/api/drawings/{did}/symbols/{V1}/preview", json={"config": bad})
    assert r.json()["errors"] == 1 and "ikke skrivbart" in r.json()["steps"]["2"][0] and r.json()["plans"] == []
    assert api.get(f"/api/drawings/{did}/symbols/{V1}/config").json()["config"] is None


def test_pin_lockout_escalates_per_user_and_symbol_and_survives_restart(api, mock_plc, monkeypatch):
    """Kodeanalyse 2, G3: spærringen var altid 60 s pr. bruger og forsvandt ved genstart."""
    import app.services.symbol_operate as so
    _set_bits(mock_plc, 1)
    cfg = dec_bin(display="remote", lock={"positions": [False] * 5 + [True, False], "leave": False})
    _setup(api, mock_plc, cfg, pin="4711")
    svc = api.app.state.symbol_operate_service
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(so.time, "time", lambda: clock["t"])
    svc._mono = lambda: clock["t"] + 5000.0          # låsen måles monotont; her følger det monotone ur testens ur
    for _ in range(3):
        _op(api, 5, "0000")
    assert "60 s" in _op(api, 5, "4711").json()["error"]           # 1. spærring: 60 s
    clock["t"] += 61
    for _ in range(3):
        r = _op(api, 5, "0000")
    assert r.status_code == 429 and "300 s" not in r.json()["error"] and "5 min" in r.json()["error"]   # 2.: 5 min
    # gemt i databasen: en ny service (som efter genstart) kender spærringen
    fresh = so.SymbolOperateService(svc.operate, svc.runtime, svc.audit)
    fresh._mono = lambda: clock["t"] + 9000.0        # ny proces: eget monotont ur
    state = fresh._pin_state((api.did, V1))
    assert state["users"]["admin"]["level"] == 2 and state["users"]["admin"]["until"] > clock["t"]
    clock["t"] += 301
    assert _op(api, 5, "4711").status_code == 200                  # rigtig kode nulstiller alt
    assert svc._pin_state((api.did, V1)) == {"sym": {}, "users": {}}
    # symbolet i alt: SYMBOL_TRIES fejl fordelt på "flere brugere" spærrer symbolet for alle
    monkeypatch.setattr(so, "PIN_TRIES", 100)
    monkeypatch.setattr(so, "SYMBOL_TRIES", 4)
    for _ in range(4):
        r = _op(api, 5, "0000")
    assert r.status_code == 429
    assert "symbolet" in _op(api, 5, "4711").json()["error"]


def test_pin_lock_follows_the_monotonic_clock_not_the_wall_clock(api, mock_plc, monkeypatch):
    """TID-3: et ur, der stilles, må hverken forkorte eller forlænge spærringen; efter en genstart er vægurets rest
    højst den gemte spærretid."""
    import app.services.symbol_operate as so
    _set_bits(mock_plc, 1)
    cfg = dec_bin(display="remote", lock={"positions": [False] * 5 + [True, False], "leave": False})
    _setup(api, mock_plc, cfg, pin="4711")
    svc = api.app.state.symbol_operate_service
    wall = {"t": 1_000_000.0}
    mono = {"t": 500.0}
    monkeypatch.setattr(so.time, "time", lambda: wall["t"])
    svc._mono = lambda: mono["t"]
    for _ in range(3):
        _op(api, 5, "0000")
    assert "60 s" in _op(api, 5, "4711").json()["error"]
    wall["t"] += 10 * 3600                       # uret stilles 10 timer frem: spærringen står stadig
    mono["t"] += 30
    assert _op(api, 5, "4711").status_code == 429
    wall["t"] -= 20 * 3600                       # uret stilles langt tilbage: spærringen bliver ikke længere
    mono["t"] += 31
    assert _op(api, 5, "4711").status_code == 200
    # ny proces og uret stillet tilbage: resten er højst den gemte spærretid (60 s), ikke timer
    for _ in range(3):
        _op(api, 5, "0000")
    fresh = so.SymbolOperateService(svc.operate, svc.runtime, svc.audit)
    fresh._mono = lambda: mono["t"]
    wall["t"] -= 5 * 3600
    with pytest.raises(so.ServiceError) as e:
        fresh._check_pin(type("U", (), {"username": "admin"})(), "ip", (api.did, V1), "4711", "x")
    assert e.value.status == 429 and "60 s" in e.value.message
    mono["t"] += 61
    fresh._check_pin(type("U", (), {"username": "admin"})(), "ip", (api.did, V1), "4711", "x")   # udløbet


def _fresh_setup(api, mock_plc):
    _set_bits(mock_plc, 1)                    # position 1 (indeks 0)
    _setup(api, mock_plc)
    rt = api.app.state.symbol_runtime
    _wait(lambda: rt.state(api.did, V1) and rt.state(api.did, V1).pos == 0)

    def op(position, expected):
        return api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json={"position": position, "expected": expected})
    return rt, op


def test_fresh_chosen_is_not_accepted_when_plc_reached_it_and_moved_on_by_itself(api, mock_plc):
    """BUGS: valgte operatøren X, og PLC'en bekræftede X og flyttede selv til Y, godtog serveren expected=X fra en klient med
    forsinket visning. Efter at valget er nået, godtages kun selve valget."""
    rt, op = _fresh_setup(api, mock_plc)
    assert op(5, 0).status_code == 200        # valgt: indeks 5; PLC'en står endnu i udgangspositionen 0
    assert op(6, 5).status_code == 200        # hurtigt tryk, før PLC'en har meldt tilbage: virker
    _set_bits(mock_plc, 7)                    # PLC'en når den sidst valgte (indeks 6) ...
    _wait(lambda: rt.state(api.did, V1).remote == 6)
    _set_bits(mock_plc, 3)                    # ... og flytter selv videre til indeks 2
    _wait(lambda: rt.state(api.did, V1).remote == 2)
    mock_plc.state.writes.clear()
    r = op(0, 6)                              # klienten ser stadig sin egen valgte position (indeks 6)
    assert r.status_code == 409 and "Positionen er ændret til" in r.json()["error"], r.text
    assert _coil_writes(mock_plc) == []
    assert op(0, 2).status_code == 200        # den viste position virker stadig


def test_fresh_chosen_is_not_accepted_when_plc_falls_back_to_the_origin_after_reaching_it(api, mock_plc):
    rt, op = _fresh_setup(api, mock_plc)
    assert op(5, 0).status_code == 200
    _set_bits(mock_plc, 6)                    # nået (indeks 5)
    _wait(lambda: rt.state(api.did, V1).remote == 5)
    _set_bits(mock_plc, 1)                    # PLC'en falder selv tilbage til udgangspositionen (indeks 0)
    _wait(lambda: rt.state(api.did, V1).remote == 0)
    assert op(6, 5).status_code == 409


def test_fresh_chosen_is_not_accepted_when_plc_jumps_to_a_position_not_on_the_way(api, mock_plc):
    """Reviewer B: afviser PLC'en valget og springer selv til en position, der ikke ligger på vejen (signalerne har hverken
    udgangspositionens eller målets værdi), skal en forventet position = valget afvises, selv om valget ikke er nået."""
    rt, op = _fresh_setup(api, mock_plc)                    # PLC'en står i indeks 0 (kode 001)
    assert op(2, 0).status_code == 200                      # mål: indeks 2 (kode 011) — bit 0 og 2 må ikke ændres på vejen
    _set_bits(mock_plc, 2)                                  # indeks 1 (kode 010): bit 0 er 0 — hverken 1 (udgang) eller mål (1)
    _wait(lambda: rt.state(api.did, V1).remote == 1)
    assert op(4, 2).status_code == 409
    _set_bits(mock_plc, 1)                                  # tilbage i udgangspositionen: stadig på vejen
    _wait(lambda: rt.state(api.did, V1).remote == 0)
    assert op(4, 2).status_code == 200


def test_pin_mono_pruning_keeps_entries_the_wall_clock_still_calls_locked(api, mock_plc, monkeypatch):
    import app.services.symbol_operate as so
    svc = api.app.state.symbol_operate_service
    monkeypatch.setattr(so, "PIN_MONO_MAX", 2)
    now = time.time()
    svc._pin_mono = {(("d", "a"), "u1"): (now - 10, svc._mono() - 5),     # begge udløbet → ryddes
                     (("d", "b"), "u2"): (now + 600, svc._mono() - 5),    # monotont udløbet, vægur siger spærret → bevares
                     (("d", "c"), "u3"): (now - 10, svc._mono() + 60)}    # vægur udløbet, monotont ikke → bevares
    svc._lock_left(("d", "z"), "u9", {"until": now + 5, "lock_s": 5})
    assert set(svc._pin_mono) == {(("d", "b"), "u2"), (("d", "c"), "u3"), (("d", "z"), "u9")}


def test_fresh_chosen_is_accepted_while_plc_passes_intermediate_positions(api, mock_plc):
    """Et binært symbol skrives bit for bit: mellemkoderne er andre gyldige positioner, mens valget endnu ikke er nået."""
    rt, op = _fresh_setup(api, mock_plc)
    assert op(5, 0).status_code == 200
    _set_bits(mock_plc, 2)                    # mellemkode (indeks 1), valget (indeks 5) endnu ikke nået
    _wait(lambda: rt.state(api.did, V1).remote == 1)
    assert op(6, 5).status_code == 200


def test_passive_symbol_cannot_be_operated_and_writes_nothing(api, mock_plc):
    cfg = dec_bin(passive=True, signals=[{"id": f"S{b + 1}", "fb": f"Bit{b}_fb"} for b in range(3)])
    _setup(api, mock_plc, cfg)
    mock_plc.state.writes.clear()
    r = _op(api, 2)
    assert r.status_code == 409 and "kun visning" in r.json()["error"]
    assert api.get(f"/api/drawings/{api.did}/symbols/{V1}/plan/2").status_code == 409
    assert api.post(f"/api/drawings/{api.did}/symbols/{V1}/accept").status_code == 409
    assert mock_plc.state.writes == []
