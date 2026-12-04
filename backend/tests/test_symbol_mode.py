"""NY-7: fælles driftsart (manuel/auto) på symboler med positioner — positionsskift afvises (409) i auto, skift af driftsart
selv er altid muligt for en operatør, rettigheder, audit, og symboler uden driftsart er uændrede."""

import time

import pytest

from tests.test_symbol_operate import V1, _client, _coil_writes, _op, _set_bits, _setup, _wait
from tests.test_symbols import SVG, dec_bin

EXTRA = [
    {"name": "Auto", "source": "plc1:coil:13", "writable": True},
    {"name": "Auto_fb", "source": "plc1:di:13"},
]
AUTO_COIL = 13


def _cfg(**over):
    base = dec_bin(display="remote")
    base["signals"] = [*base["signals"], {"id": "AUTO", "tag": "Auto", "fb": "Auto_fb"}]
    base["mode_signal"] = "AUTO"
    base.update(over)
    return base


@pytest.fixture
def api(tmp_path, mock_plc):
    with _client(tmp_path) as c:
        yield c


def _set_auto(api, mock_plc, auto: bool) -> None:
    mock_plc.state.di[AUTO_COIL] = auto
    mock_plc.state.coils[AUTO_COIL] = auto
    cache = api.app.state.cache
    _wait(lambda: cache.get("Auto_fb").value == auto)


def _mode(api, mode, element=V1):
    return api.post(f"/api/drawings/{api.did}/symbols/{element}/mode", json={"mode": mode})


def _audit(api, action):
    return api.get(f"/api/audit?action={action}").json()


def test_positions_are_rejected_in_auto_and_nothing_is_written(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)
    _set_auto(api, mock_plc, True)
    mock_plc.state.writes.clear()
    r = _op(api, 5)
    assert r.status_code == 409, r.text
    assert "Udstyret kører i auto — skift til manuel først" in r.json()["error"]
    assert _coil_writes(mock_plc) == []
    entry = _audit(api, "symbol.operate")[0]
    assert entry["result"] == "error" and "auto" in entry["message"]


def test_positions_work_in_manual(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)
    _set_auto(api, mock_plc, False)
    mock_plc.state.writes.clear()
    assert _op(api, 5).status_code == 200
    assert _coil_writes(mock_plc)
    # driftsart-signalet er ikke med i skriveplanen
    assert AUTO_COIL not in [a for a, _ in _coil_writes(mock_plc)]


def test_mode_gate_comes_before_the_pin_and_expected_checks(api, mock_plc):
    """I auto afvises før koden tjekkes: et forkert forsøg tæller ikke som en forkert kode."""
    _set_bits(mock_plc, 1)
    cfg = _cfg(lock={"positions": [False] * 5 + [True, False], "leave": False})
    _setup(api, mock_plc, cfg, pin="4711", extra_tags=EXTRA)
    _set_auto(api, mock_plc, True)
    r = api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate", json={"position": 5, "pin": "0000", "expected": 3})
    assert r.status_code == 409 and "kører i auto" in r.json()["error"]
    assert _audit(api, "symbol.pin_failed") == []


def test_mode_switch_is_always_allowed_even_with_fault_and_unlocked_position(api, mock_plc):
    """Ingen lockout: skift af driftsart kræver hverken manuel drift eller et fejl/låst-tag uden fejl. Koden kræves kun, når den viste
    position er låst (se test_mode_switch_needs_the_pin_when_the_shown_position_is_locked) — her står symbolet i en ulåst position."""
    _set_bits(mock_plc, 1)
    cfg = _cfg(fault="Fejl", lock={"positions": [False] * 5 + [True, False], "leave": True})
    _setup(api, mock_plc, cfg, pin="4711", extra_tags=EXTRA)
    _set_auto(api, mock_plc, True)
    mock_plc.state.di[11] = True                        # fejl/låst aktiv (Fejl = di 11)
    _wait(lambda: api.app.state.cache.get("Fejl").value is True)
    assert _op(api, 2).status_code == 409               # positionsskift er blokeret (auto)
    mock_plc.state.writes.clear()
    r = _mode(api, "manual")
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "manual" and r.json()["written"] is False
    assert _coil_writes(mock_plc) == [(AUTO_COIL, False)]
    write = _audit(api, "symbol.mode_write")[0]                       # selve tag-skrivningen
    assert write["result"] == "ok" and write["target"] == "Auto" and write["detail"]["requested"] == 0
    entry = _audit(api, "symbol.mode")[0]                              # symbol-rækken: tegning#element, fra → til
    assert entry["result"] == "ok" and entry["target"] == f"{api.did}#{V1}"
    assert entry["detail"]["from"] == "auto" and entry["detail"]["to"] == "manual" and entry["detail"]["tag"] == "Auto"
    r = _mode(api, "auto")                              # og tilbage igen — heller ikke blokeret af fejlen
    assert r.status_code == 200 and _coil_writes(mock_plc)[-1] == (AUTO_COIL, True)


def test_mode_auto_high_false_inverts_the_meaning(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, _cfg(mode_auto_high=False), extra_tags=EXTRA)
    _set_auto(api, mock_plc, True)                      # 1 = manuel her
    assert _op(api, 5).status_code == 200
    mock_plc.state.writes.clear()
    assert _mode(api, "auto").status_code == 200
    assert _coil_writes(mock_plc) == [(AUTO_COIL, False)]


def test_unknown_mode_blocks_positions_but_not_the_switch(api, mock_plc, monkeypatch):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)
    cache = api.app.state.symbol_operate_service.cache
    real = cache.get

    class Bad:
        value, quality, ts = None, "comm_error", 0.0

    monkeypatch.setattr(cache, "get", lambda tag: Bad() if tag == "Auto_fb" else real(tag))
    r = _op(api, 5)
    assert r.status_code == 503 and "Driftsarten kan ikke aflæses" in r.json()["error"]
    monkeypatch.setattr(cache, "get", real)
    assert _mode(api, "manual").status_code == 200


def test_symbols_without_mode_signal_are_unchanged(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, extra_tags=EXTRA)             # almindelig opsætning
    mock_plc.state.di[AUTO_COIL] = True                 # irrelevant uden mode_signal
    assert _op(api, 5).status_code == 200
    r = _mode(api, "manual")
    assert r.status_code == 409 and "ingen driftsart" in r.json()["error"]
    cfg = api.get(f"/api/drawings/{api.did}/view").json()["symbol_config"][V1]
    assert "mode" not in cfg


def test_view_exposes_mode_for_the_client(api, mock_plc):
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)
    cfg = api.get(f"/api/drawings/{api.did}/view").json()["symbol_config"][V1]
    assert cfg["mode"] == {"signal": "AUTO", "tag": "Auto_fb", "auto_high": True}
    assert "Auto" in api.get(f"/api/drawings/{api.did}/view").json()["tags"]


def test_mode_switch_needs_operator_and_drawing_access(api, mock_plc):
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)
    other = api.post("/api/drawings", json={"name": "Andet", "svg": SVG}).json()["drawing"]["id"]
    for name, role, drawings in (("vis", "viewer", None), ("op_b", "operator", [other])):
        body = {"username": name, "role": role, "password": "Hemmelig-123"}
        if drawings:
            body["drawings"] = drawings
        api.post("/api/users", json=body)
    api.post("/api/auth/login", json={"username": "vis", "password": "Hemmelig-123"})
    api.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})
    assert _mode(api, "manual").status_code == 403
    api.post("/api/auth/login", json={"username": "op_b", "password": "Hemmelig-123"})
    api.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})
    assert _mode(api, "manual").status_code == 404
    assert api.post(f"/api/drawings/{api.did}/symbols/{V1}/mode", json={"mode": "bogus"}).status_code in (400, 404, 422)


# ------------------------------------------------------------------ opsætning (validering)

def test_config_validation_of_mode_signal(api, mock_plc):
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)

    def put(cfg):
        return api.put(f"/api/drawings/{api.did}/symbols/{V1}/config", json={"config": cfg})

    assert put(_cfg()).status_code == 200
    r = put(_cfg(mode_signal="XX"))
    assert r.status_code == 400 and "findes ikke" in r.text
    # Vis = "Valgt position" giver falske afvigelser, når PLC'en selv flytter udstyret i auto
    r = put(_cfg(display="local"))
    assert r.status_code == 400 and "PLC'ens position" in r.text
    planes = _cfg()["planes"]
    planes[0] = {"signal": "AUTO", "values": [0, 1, 0, 1, 0, 1, 0]}
    r = put(_cfg(planes=[planes[0], *planes[1:]]))
    assert r.status_code == 400 and "kontaktplan" in r.text
    # et tal-register (ikke til/fra) kan ikke være driftsart
    cfg = _cfg()
    cfg["signals"][3] = {"id": "AUTO", "tag": "Mode", "fb": "Mode_fb"}
    r = put(cfg)
    assert r.status_code == 400 and "til/fra" in r.text
    # de afviste forsøg ændrede ikke den gemte opsætning
    saved = api.get(f"/api/drawings/{api.did}/symbols/{V1}/config").json()
    assert saved["config"]["mode_signal"] == "AUTO"


# ------------------------------------------------------------------ nøglelås, forventet driftsart, friskhed, to gange tjek

LOCKED = {"positions": [False] * 5 + [True, False], "leave": True}


def _locked_setup(api, mock_plc, **over):
    _set_bits(mock_plc, 6)                                     # PLC'en står i position 6 (indeks 5) — låst, med "kode for at forlade"
    _setup(api, mock_plc, _cfg(lock=LOCKED, fault="Fejl", **over), pin="4711", extra_tags=EXTRA)
    rt = api.app.state.symbol_runtime
    _wait(lambda: rt.state(api.did, V1) and rt.state(api.did, V1).pos == 5)


def _mode_pin(api, mode, pin=None, expected=None):
    body = {"mode": mode}
    if pin is not None:
        body["pin"] = pin
    if expected is not None:
        body["expected"] = expected
    return api.post(f"/api/drawings/{api.did}/symbols/{V1}/mode", json=body)


def test_mode_switch_needs_the_pin_when_the_shown_position_is_locked(api, mock_plc):
    """Beslutning NY-7: nøglelåsen gælder også driftsskift (ellers omgås en låst position), men driftsarten og et aktivt
    fejl/låst-tag blokerer stadig ikke."""
    _locked_setup(api, mock_plc)
    _set_auto(api, mock_plc, True)
    mock_plc.state.writes.clear()
    r = _mode_pin(api, "manual")
    assert r.status_code == 403 and "indtast koden" in r.json()["error"]
    r = _mode_pin(api, "manual", "0000")
    assert r.status_code == 403 and "Forkert kode (1 af 3" in r.json()["error"]
    assert _coil_writes(mock_plc) == []
    assert _audit(api, "symbol.pin_failed")
    assert _audit(api, "symbol.mode")[0]["result"] == "error" and _audit(api, "symbol.mode")[0]["detail"]["pin"] is True
    r = _mode_pin(api, "manual", "4711")                       # rigtig kode: skiftet gennemføres, selv om udstyret står i auto
    assert r.status_code == 200, r.text
    assert _coil_writes(mock_plc) == [(AUTO_COIL, False)]
    assert _audit(api, "symbol.unlock")
    assert _audit(api, "symbol.mode")[0]["result"] == "ok"


def test_mode_switch_pin_is_throttled_like_position_shifts(api, mock_plc):
    _locked_setup(api, mock_plc)
    _set_auto(api, mock_plc, True)
    mock_plc.state.writes.clear()
    codes = [_mode_pin(api, "manual", "0000").status_code for _ in range(3)]
    assert codes == [403, 403, 429]                            # tredje forkerte kode spærrer
    r = _mode_pin(api, "manual", "4711")
    assert r.status_code == 429 and "spærret" in r.json()["error"]
    assert _coil_writes(mock_plc) == []


def test_mode_switch_without_lock_on_shown_position_needs_no_pin(api, mock_plc):
    _set_bits(mock_plc, 1)                                     # position 1 er ikke låst; kun position 6 er
    _setup(api, mock_plc, _cfg(lock=LOCKED), pin="4711", extra_tags=EXTRA)
    _wait(lambda: api.app.state.symbol_runtime.state(api.did, V1).pos == 0)
    assert _mode_pin(api, "manual").status_code == 200


def test_expected_mode_is_checked_and_audited(api, mock_plc):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)
    _set_auto(api, mock_plc, True)
    mock_plc.state.writes.clear()
    r = _mode_pin(api, "manual", expected="manual")            # operatøren så "manuel", PLC'en står i auto
    assert r.status_code == 409 and "Driftsarten er ændret til auto" in r.json()["error"] and "du så manuel" in r.json()["error"]
    assert _coil_writes(mock_plc) == []
    entry = _audit(api, "symbol.mode")[0]
    assert entry["result"] == "error" and entry["detail"]["expected"] == "manual" and entry["detail"]["from"] == "auto"
    assert _mode_pin(api, "manual", expected="auto").status_code == 200
    assert _coil_writes(mock_plc) == [(AUTO_COIL, False)]


def test_stale_mode_value_is_unknown(api, mock_plc, monkeypatch):
    """Et tag der ikke længere polles (gammel `ts`) giver ukendt driftsart — aldrig "manuel"."""
    import time
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)
    cache = api.app.state.symbol_operate_service.cache
    real = cache.get

    class Old:
        value, quality, ts = False, "good", time.time() - 120

    monkeypatch.setattr(cache, "get", lambda tag: Old() if tag == "Auto_fb" else real(tag))
    mock_plc.state.writes.clear()
    r = _op(api, 5)
    assert r.status_code == 503 and "Driftsarten kan ikke aflæses" in r.json()["error"]
    assert _coil_writes(mock_plc) == []
    assert _mode_pin(api, "auto").status_code == 200           # skiftet kan stadig gives (ukendt spærrer ikke)


def test_mode_is_checked_again_after_the_slow_pin_check(api, mock_plc, monkeypatch):
    """Driftsarten skifter til auto, mens koden tjekkes (scrypt): intet skrives. (Også når et andet symbol deler driftsart-tag.)"""
    import threading
    _set_bits(mock_plc, 1)
    cfg = _cfg(lock={"positions": [False] * 5 + [True, False], "leave": False})
    _setup(api, mock_plc, cfg, pin="4711", extra_tags=EXTRA)
    _set_auto(api, mock_plc, False)
    svc = api.app.state.symbol_operate_service
    real = svc._check_pin
    started = threading.Event()

    def slow(*a, **k):
        started.set()
        time.sleep(0.6)
        return real(*a, **k)

    monkeypatch.setattr(svc, "_check_pin", slow)
    mock_plc.state.writes.clear()
    res = {}
    t = threading.Thread(target=lambda: res.update(r=api.post(f"/api/drawings/{api.did}/symbols/{V1}/operate",
                                                                 json={"position": 5, "pin": "4711"})))
    t.start()
    assert started.wait(3)
    _set_auto(api, mock_plc, True)                             # driftsarten skifter, mens koden tjekkes
    t.join()
    assert res["r"].status_code == 409 and "kører i auto" in res["r"].json()["error"], res["r"].text
    assert _coil_writes(mock_plc) == []


def test_unknown_shown_position_with_leave_lock_fails_closed(api, mock_plc):
    """Kendes den viste position ikke (ingen position matcher PLC'ens bits), kan den være en låst: koden kræves (fail-closed)."""
    _set_bits(mock_plc, 0)                                     # kode 000 matcher ingen position
    _setup(api, mock_plc, _cfg(lock=LOCKED), pin="4711", extra_tags=EXTRA)
    rt = api.app.state.symbol_runtime
    _wait(lambda: rt.state(api.did, V1) is not None and rt.state(api.did, V1).pos is None)
    _set_auto(api, mock_plc, True)
    mock_plc.state.writes.clear()
    r = _mode_pin(api, "manual")
    assert r.status_code == 403 and "indtast koden" in r.json()["error"] and "ukendt" in r.json()["error"]
    assert _coil_writes(mock_plc) == []
    assert _mode_pin(api, "manual", "4711").status_code == 200
    assert _coil_writes(mock_plc) == [(AUTO_COIL, False)]


def test_unknown_shown_position_without_locked_positions_needs_no_pin(api, mock_plc):
    _set_bits(mock_plc, 0)
    _setup(api, mock_plc, _cfg(lock={"positions": [False] * 7, "leave": True}), pin="4711", extra_tags=EXTRA)
    rt = api.app.state.symbol_runtime
    _wait(lambda: rt.state(api.did, V1) is not None and rt.state(api.did, V1).pos is None)
    assert _mode_pin(api, "manual").status_code == 200


def test_unexpected_error_during_mode_switch_is_audited_as_uncertain(api, mock_plc, monkeypatch):
    _set_bits(mock_plc, 1)
    _setup(api, mock_plc, _cfg(), extra_tags=EXTRA)

    async def boom(*a, **k):
        raise RuntimeError("uventet")

    monkeypatch.setattr(api.app.state.symbol_operate_service.operate, "write", boom)
    with pytest.raises(RuntimeError):
        _mode_pin(api, "manual")
    entry = _audit(api, "symbol.mode")[0]
    assert entry["result"] == "uncertain" and entry["detail"]["internal_error"] == "uventet"
