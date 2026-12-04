"""TID-3: tid som kernefunktion — validering, tidszone (POSIX til PLC'en), anmodning til root-hjælperen, PLC'ernes ur (mock-PLC),
afvigelsesberegning, alarmer med hysterese, "Brug SCADA som tidsserver" (audit gammel → ny), roller og metrics."""

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

import app.services.auth as auth_mod
from app.config import Settings
from app.main import create_app
from app.plc.client import parse_ntp
from app.plc.errors import PlcApiError
from app.services import sysconfig, timesync
from app.services.errors import ServiceError
from app.services.timesync import TimeService

ADMIN_PW = "test-admin-pw-1"


# ---------------------------------------------------------------- validering
def test_servere_valideres_strengt():
    assert timesync.validate_servers(["NTP1.Example.DK", " 10.1.1.5 ", "ntp1.example.dk", ""]) == ["ntp1.example.dk", "10.1.1.5"]
    assert timesync.validate_servers(None) == [] and timesync.validate_servers([]) == []
    for bad in ["a;b", "-x.dk", "a..dk", "127.0.0.1", "0.0.0.0", "999.1.1.1", "224.0.0.1", "169.254.1.1", "localhost", "a b", "x" * 64 + ".dk",
                "$(id)", "ntp.dk\nallow all", "ntp:123", "ø.dk"]:
        with pytest.raises(ServiceError) as e:
            timesync.validate_servers([bad])
        assert e.value.status == 400, bad
    with pytest.raises(ServiceError):
        timesync.validate_servers([f"s{i}.example.dk" for i in range(9)])
    with pytest.raises(ServiceError):
        timesync.validate_servers("ntp.dk")


def test_net_valideres_strengt():
    assert timesync.validate_nets(["10.1.1.0/24", "10.1.1.34", "10.1.1.7/24", "10.1.1.0/24"]) == ["10.1.1.0/24", "10.1.1.34/32"]
    for bad in ["10.0.0.0/7", "0.0.0.0/0", "127.0.0.0/8", "224.0.0.0/8", "10.0.0.0/33", "10.0.0/24", "10.0.0.0/24 x", "a/24", "10.0.0.0/-1", "169.254.0.0/16"]:
        with pytest.raises(ServiceError) as e:
            timesync.validate_nets([bad])
        assert e.value.status == 400, bad
    with pytest.raises(ServiceError):
        timesync.validate_nets([f"10.{i}.0.0/16" for i in range(9)])


def test_opsaetning_kraever_net_ved_tilbud_og_tilbud_ved_noedkilde():
    base = {"servers": [], "serve": True, "allow": ["10.1.1.0/24"], "emergency": False, "timezone": "Europe/Copenhagen"}
    assert timesync.validate_time_config(base)["allow"] == ["10.1.1.0/24"]
    with pytest.raises(ServiceError) as e:
        timesync.validate_time_config({**base, "allow": []})
    assert "mindst ét net" in e.value.message
    with pytest.raises(ServiceError) as e:
        timesync.validate_time_config({**base, "serve": False, "emergency": True})
    assert "Nødkilde" in e.value.message
    with pytest.raises(ServiceError):
        timesync.validate_time_config({**base, "serve": "ja"})
    with pytest.raises(ServiceError):
        timesync.validate_time_config({**base, "timezone": "Findes/Ikke"})
    with pytest.raises(ServiceError):
        timesync.validate_time_config({**base, "timezone": "../etc/passwd"})


def test_alarmgraense_og_plc_ntp_valideres():
    assert timesync.validate_alarm_config({"enabled": True, "drift_s": 5}) == {"enabled": True, "drift_s": 5.0}
    for bad in (1.0, 4000, float("nan"), "5", True, None):
        with pytest.raises(ServiceError):
            timesync.validate_alarm_config({"enabled": True, "drift_s": bad})
    ok = {"enabled": True, "server": "10.1.1.2", "timezone": "CET-1CEST,M3.5.0,M10.5.0/3", "sync_interval_min": 60}
    assert timesync.validate_plc_ntp(ok) == ok
    for k, v in (("server", "a;b"), ("server", ""), ("server", "x" * 48), ("timezone", "x" * 48), ("timezone", ""), ("sync_interval_min", 0),
                 ("sync_interval_min", 1441), ("sync_interval_min", True), ("enabled", 1)):
        with pytest.raises(ServiceError):
            timesync.validate_plc_ntp({**ok, k: v})


def test_forespoergslen_til_hjaelperen_indeholder_kun_sikre_tegn():
    cfg = {"servers": ["ntp.example.dk"], "serve": True, "allow": ["10.1.1.0/24"], "emergency": True, "timezone": "Europe/Copenhagen"}
    text = timesync.build_request(cfg, "adm\nSERVE=1;x", "id\n1")
    lines = text.splitlines()
    assert len(lines) == 8 and all("=" in ln for ln in lines) and "ONLY=0" in lines
    assert lines[0] == "ID=id1" and lines[1] == "BY=admSERVE1x"
    assert "SERVERS=ntp.example.dk" in lines and "SERVE=1" in lines and "ALLOW=10.1.1.0/24" in lines and "EMERGENCY=1" in lines


# ---------------------------------------------------------------- tidszone
def test_posix_tz_laeses_fra_zoneinfo_og_er_til_plc_formatet():
    assert timesync.posix_tz("Europe/Copenhagen") == "CET-1CEST,M3.5.0,M10.5.0/3"
    assert timesync.posix_tz("UTC") == "UTC0"
    assert len(timesync.posix_tz("Asia/Kolkata")) <= 47
    with pytest.raises(ServiceError):
        timesync.posix_tz("Findes/Ikke")


def test_posix_tz_afviser_en_regel_der_er_for_lang(monkeypatch):
    monkeypatch.setattr(timesync, "_tzif_bytes", lambda name: b"TZif2" + b"\0" * 20 + b"\n" + b"X" * 60 + b"\n")
    with pytest.raises(ServiceError) as e:
        timesync.posix_tz("Europe/Copenhagen")
    assert "PLC'ens format" in e.value.message


def test_scada_tidszone_foelger_miljoevariabel_saa_gemt_saa_standard(tmp_path, monkeypatch):
    monkeypatch.delenv("SCADA_TZ", raising=False)
    monkeypatch.setenv("SCADA_DATA_DIR", str(tmp_path))
    assert sysconfig.scada_timezone_name() == "Europe/Copenhagen"
    sysconfig.save_section(tmp_path, "time", {"timezone": "Europe/Paris"})                 # ønsket, men endnu ikke anvendt: gælder ikke
    assert sysconfig.scada_timezone_name() == "Europe/Copenhagen"
    sysconfig.save_section(tmp_path, "time_applied", {"timezone": "Europe/London"})
    assert sysconfig.scada_timezone_name() == "Europe/London"
    sysconfig.save_section(tmp_path, "time_applied", {"timezone": "Findes/Ikke"})
    assert sysconfig.scada_timezone_name() == "Europe/Copenhagen"
    monkeypatch.setenv("SCADA_TZ", "UTC")
    assert sysconfig.scada_timezone_name() == "UTC"


# ---------------------------------------------------------------- PLC'ens ur: beregning
def test_afvigelsen_regnes_fra_midtpunktet_og_epoch_plus_et_halvt_sekund():
    # PLC'en siger 1000 (sandt tidspunkt i [1000, 1001)); SCADA's kald varede fra 999.9 til 1000.3 → midtpunkt 1000.1
    assert timesync.clock_offset(1000, 999.9, 1000.3) == pytest.approx(0.4)
    assert timesync.clock_offset(1030, 1000.0, 1000.2) == pytest.approx(30.4)
    assert timesync.clock_offset(970, 1000.0, 1000.2) == pytest.approx(-29.6)


def test_net_forslag_ud_fra_plc_adressen():
    assert timesync.plc_subnet_hint("http://10.1.1.34") == "10.1.1.0/24"
    assert timesync.plc_subnet_hint("https://192.168.7.20:8443") == "192.168.7.0/24"
    assert timesync.plc_subnet_hint("http://plc.lan") == "" and timesync.plc_subnet_hint("") == ""


def test_parse_ntp_afviser_ugyldigt_svar_og_bevarer_nul():
    now = time.time()
    st = parse_ntp({"enabled": True, "server": "x", "timezone": "UTC0", "sync_interval_min": 60, "synced": True, "sync_count": 0,
                    "error_count": 0, "epoch": 1700000000, "last_sync_age_ms": 0, "local_time": "t"}, now, now + 0.1)
    assert st.synced and st.epoch == 1700000000 and st.sync_count == 0 and st.last_sync_age_ms == 0 and st.error_count == 0
    st = parse_ntp({"enabled": False, "synced": False, "epoch": 5}, now, now)
    assert st.epoch is None and st.last_sync_age_ms is None            # uden synkronisering er epoch ikke gyldig
    for bad in (None, [], {"enabled": "ja", "synced": True}, {"synced": True}):
        with pytest.raises(PlcApiError):
            parse_ntp(bad, now, now)


# ---------------------------------------------------------------- alarmer (rene, uden PLC)
def _entry(synced=True, offset=0.0, ntp_enabled=True):
    return {"state": "ok", "ntp": {"enabled": ntp_enabled, "server": "s", "timezone": "UTC0", "sync_interval_min": 60},
            "synced": synced, "offset_s": offset if synced else None, "checked_at": 0.0, "stale": False}


@pytest.fixture
def svc(tmp_path):
    s = TimeService(tmp_path, tmp_path / "state", poll_s=300)
    s._first_eval = False
    return s


CFG = {"enabled": True, "drift_s": 5.0}


def keys(svc, now=0.0):
    return sorted(c.key for c in svc.alarm_conditions(now)[0])


def test_afvigelse_kraever_to_malinger_og_har_hysterese(svc):
    svc._evaluate("p1", "Anlæg", _entry(offset=8.0), CFG, 1000.0)
    assert keys(svc) == []                                              # én måling er ingen alarm
    svc._evaluate("p1", "Anlæg", _entry(offset=8.0), CFG, 1300.0)
    assert keys(svc) == ["time:p1:drift"]
    cond = svc.alarm_conditions(0)[0][0]
    assert cond.kind == "sys" and cond.plc == "p1" and "8 s" in cond.message and "Anlæg" in cond.message and cond.prio == "medium"
    svc._evaluate("p1", "Anlæg", _entry(offset=3.0), CFG, 1600.0)       # mellem grænsen (5) og halvdelen (2,5): tilstanden bevares
    svc._evaluate("p1", "Anlæg", _entry(offset=3.0), CFG, 1900.0)
    assert keys(svc) == ["time:p1:drift"]
    svc._evaluate("p1", "Anlæg", _entry(offset=2.0), CFG, 2200.0)
    assert keys(svc) == ["time:p1:drift"]                               # en enkelt god måling rydder ikke
    svc._evaluate("p1", "Anlæg", _entry(offset=-1.0), CFG, 2500.0)
    assert keys(svc) == []


def test_en_enkelt_afvigelse_i_en_god_raekke_giver_ingen_alarm(svc):
    for i, off in enumerate([8.0, 0.0, 8.0, 0.0, 8.0]):
        svc._evaluate("p1", "A", _entry(offset=off), CFG, 1000.0 + 300 * i)
    assert keys(svc) == []


def test_negativ_afvigelse_alarmerer_ogsaa(svc):
    for i in range(2):
        svc._evaluate("p1", "A", _entry(offset=-20.0), CFG, 1000.0 + 300 * i)
    assert keys(svc) == ["time:p1:drift"]


def test_ikke_synkroniseret_alarmerer_foerst_efter_forsinkelse_og_flere_maalinger(svc):
    svc._evaluate("p1", "A", _entry(synced=False), CFG, 1000.0)
    svc._evaluate("p1", "A", _entry(synced=False), CFG, 1300.0)         # to målinger, men kun 300 s (PLC'en kan netop være genstartet)
    assert keys(svc) == []
    svc._evaluate("p1", "A", _entry(synced=False), CFG, 1700.0)         # 700 s
    assert keys(svc) == ["time:p1:sync"]
    svc._evaluate("p1", "A", _entry(), CFG, 2000.0)
    assert keys(svc) == ["time:p1:sync"]                                # én synkroniseret måling rydder ikke
    svc._evaluate("p1", "A", _entry(), CFG, 2300.0)
    assert keys(svc) == []


def test_en_kort_pause_uden_synkronisering_nulstiller_taelleren(svc):
    svc._evaluate("p1", "A", _entry(synced=False), CFG, 1000.0)
    svc._evaluate("p1", "A", _entry(), CFG, 1300.0)
    svc._evaluate("p1", "A", _entry(synced=False), CFG, 1600.0)
    svc._evaluate("p1", "A", _entry(synced=False), CFG, 1900.0)
    assert keys(svc) == []                                              # forsinkelsen tælles fra første måling i den nye række


def test_ntp_slaaet_fra_paa_plc_eller_alarmer_slaaet_fra_giver_ingen_alarm(svc):
    for i in range(4):
        svc._evaluate("p1", "A", _entry(synced=False, ntp_enabled=False), CFG, 1000.0 + 400 * i)
        svc._evaluate("p2", "B", _entry(offset=50.0), {"enabled": False, "drift_s": 5.0}, 1000.0 + 400 * i)
    assert keys(svc) == []


def test_afvigelse_vurderes_ikke_mod_et_ur_der_ikke_er_til_at_stole_paa(svc):
    svc.clock_state = "invalid"
    for i in range(3):
        svc._evaluate("p1", "A", _entry(offset=500.0), CFG, 1000.0 + 300 * i)
    assert keys(svc) == []
    svc.clock_state = "synced"
    for i in range(2):
        svc._evaluate("p1", "A", _entry(offset=500.0), CFG, 2000.0 + 300 * i)
    assert keys(svc) == ["time:p1:drift"]


def test_alarmer_overlever_en_genstart_og_en_plc_der_ikke_er_maalt(tmp_path):
    rows = {"time:p1:drift": {"state": "active_unack", "plc": "p1", "message": "PLC A: uret afviger 9 s", "priority": "medium"},
            "time:p2:sync": {"state": "active_ack", "plc": "p2", "message": "PLC B: ur ikke synkroniseret", "priority": "medium"},
            "time:p3:sync": {"state": "cleared", "plc": "p3", "message": "x", "priority": "medium"},
            "sys:disk": {"state": "active_unack", "plc": "", "message": "x", "priority": "high"}}

    class DB:
        def get_plc(self, key):
            return {"key": key, "enabled": True} if key in ("p1", "p2") else {"key": key, "enabled": False} if key == "p4" else None

    class M:
        db = DB()
        runtimes: dict = {"p1": object(), "p2": object()}

    s = TimeService(tmp_path, tmp_path / "state", M(), poll_s=300, stored=lambda: rows)
    assert sorted(c.key for c in s.alarm_conditions(0)[0]) == ["time:p1:drift", "time:p2:sync"]    # før første måling: de gemte gentages
    s._first_eval = False
    s._restored = set()
    # p1 måles og er i orden igen → alarmen ophører efter to gode målinger; p2 er aldrig målt (nede) → dens alarm bevares
    s._evaluate("p1", "A", _entry(offset=0.0), CFG, 10.0)
    assert sorted(c.key for c in s.alarm_conditions(0)[0]) == ["time:p2:sync"]


def test_gemt_alarm_rejses_igen_ved_foerste_dårlige_maaling_efter_genstart(tmp_path):
    rows = {"time:p1:drift": {"state": "active_unack", "plc": "p1", "message": "PLC A: uret afviger 9 s", "priority": "medium"}}
    s = TimeService(tmp_path, tmp_path / "state", poll_s=300, stored=lambda: rows)
    s.alarm_conditions(0)                                               # første kald: husker de gemte
    s._first_eval = False
    s._evaluate("p1", "A", _entry(offset=9.0), CFG, 10.0)               # kun én måling, men alarmen var aktiv før genstarten
    assert keys(s) == ["time:p1:drift"]


# ---------------------------------------------------------------- hele vejen: API, mock-PLC, roller, audit
def _wait(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not (value := predicate()):
        if time.monotonic() > deadline:
            raise AssertionError("timeout")
        time.sleep(0.05)
    return value


@pytest.fixture
def api(tmp_path, mock_plc, monkeypatch):
    state = tmp_path / "net-state"
    state.mkdir()
    settings = Settings(data_dir=tmp_path / "data", net_state_dir=state, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW,
                        poll_fast_s=0.05, poll_slow_s=0.2, plc_rate=9, backup_hours=0, time_plc_poll_s=3600)
    monkeypatch.setattr(timesync, "local_address_for", lambda host, port: ("10.1.1.2", "10.1.1.34"))
    with TestClient(create_app(settings)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        c.post("/api/plcs", json={"key": "plc1", "name": "Anlæg 1", "base_url": mock_plc.url, "username": "scada", "password": "scada123",
                                  "sse_enabled": False})
        c.post("/api/tags", json={"name": "T", "source": "plc1:hr:5"})
        _wait(lambda: c.get("/api/live?tags=T").json()["values"]["T"]["quality"] == "good")
        c.state, c.mock, c.req = state, mock_plc, tmp_path / "data" / "config" / "time.request"
        c.svc = c.app.state.time_service
        c.svc._last_refresh = float("-inf")
        yield c


BODY = {"servers": ["ntp1.example.dk"], "serve": True, "allow": ["10.1.1.0/24"], "emergency": False, "timezone": "Europe/Copenhagen"}


def _login(api, username, role):
    api.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    api.post("/api/users", json={"username": username, "role": role, "password": "Hemmelig-123"})
    api.post("/api/auth/login", json={"username": username, "password": "Hemmelig-123"})
    api.post("/api/auth/password", json={"old_password": "Hemmelig-123", "new_password": "Hemmelig-123-ny"})


def test_uden_hjaelper_giver_gem_en_klar_409_og_skriver_intet(api):
    r = api.put("/api/system/time", json=BODY)
    assert r.status_code == 409 and "ikke installeret" in r.json()["error"]
    assert not api.req.exists()
    assert api.get("/api/system/time").json()["enabled"] is False


def test_gem_skriver_anmodning_gemmer_oensket_og_auditerer(api):
    (api.state / "time-enabled").write_text("")
    r = api.put("/api/system/time", json=BODY)
    assert r.status_code == 200, r.text
    text = api.req.read_text(encoding="utf-8")
    assert "SERVERS=ntp1.example.dk\n" in text and "SERVE=1\n" in text and "ALLOW=10.1.1.0/24\n" in text and "TIMEZONE=Europe/Copenhagen\n" in text
    assert not (api.req.parent / "time.request.tmp").exists()
    body = r.json()
    assert body["apply"]["state"] == "queued" and body["apply"]["busy"] and body["config"]["serve"] is True
    saved = json.loads((api.req.parent / "settings.json").read_text(encoding="utf-8"))["time"]
    assert saved["allow"] == ["10.1.1.0/24"] and saved["request_id"] and saved["timezone"] == "Europe/Copenhagen"
    audited = [e for e in api.get("/api/audit?limit=20").json() if e["action"] == "system.config.time"]
    assert audited and audited[0]["detail"]["new"]["allow"] == ["10.1.1.0/24"] and audited[0]["detail"]["old"]["serve"] is False
    assert api.put("/api/system/time", json=BODY).status_code == 409           # en ny bestilling imens den første venter


def test_resultatet_fra_hjaelperen_vises_efter_id(api):
    (api.state / "time-enabled").write_text("")
    api.put("/api/system/time", json=BODY)
    rid = api.get("/api/system/time").json()["config"]["request_id"]
    api.req.unlink()                                                    # hjælperen har taget anmodningen
    assert api.get("/api/system/time").json()["apply"]["state"] == "running"
    (api.state / "time-apply.json").write_text(json.dumps({"id": "gammel", "state": "ok", "message": "x", "ts": 1}))
    assert api.get("/api/system/time").json()["apply"]["state"] == "running"        # et resultat for en ANDEN anmodning tæller ikke
    (api.state / "time-apply.json").write_text(json.dumps({"id": rid, "state": "failed", "message": "chrony afviste opsætningen", "chrony": "failed",
                                                          "timezone": "unchanged", "by": "admin", "ts": 2}))
    ap = api.get("/api/system/time").json()["apply"]
    assert ap["state"] == "failed" and ap["message"] == "chrony afviste opsætningen" and ap["chrony"] == "failed" and not ap["busy"]
    (api.state / "time-apply.json").write_text(json.dumps({"id": rid, "state": "ok", "message": "anvendt", "ts": 3}))
    assert api.get("/api/system/time").json()["apply"]["state"] == "applied"


def test_hængende_anmodning_meldes_som_stalled(api):
    (api.state / "time-enabled").write_text("")
    api.put("/api/system/time", json=BODY)
    old = time.time() - 600
    os.utime(api.req, (old, old))
    ap = api.get("/api/system/time").json()["apply"]
    assert ap["state"] == "stalled" and "hypervisionplc-scada-time.path" in ap["message"]
    assert api.put("/api/system/time", json=BODY).status_code == 200            # en stale anmodning blokerer ikke


@pytest.mark.parametrize("patch, fragment", [
    ({"servers": ["a;b"]}, "gyldigt værtsnavn"), ({"allow": ["10.0.0.0/7"]}, "for stort"), ({"allow": []}, "mindst ét net"),
    ({"timezone": "Findes/Ikke"}, "Tidszone"), ({"serve": False, "emergency": True}, "Nødkilde"),
])
def test_ugyldig_opsaetning_giver_specifik_400(api, patch, fragment):
    (api.state / "time-enabled").write_text("")
    r = api.put("/api/system/time", json={**BODY, **patch})
    assert r.status_code == 400 and fragment in r.json()["error"]
    assert not api.req.exists()
    assert api.put("/api/system/time", json={**BODY, "ukendt": 1}).status_code == 422


def test_kun_admin_maa_aendre_opsaetning_og_alarmgraense(api):
    (api.state / "time-enabled").write_text("")
    _login(api, "eng", "engineer")
    assert api.put("/api/system/time", json=BODY).status_code == 403
    assert api.put("/api/system/time/alarm", json={"enabled": True, "drift_s": 5}).status_code == 403
    assert api.get("/api/system/time").status_code == 403
    _login(api, "op", "operator")
    assert api.post("/api/system/time/plc/plc1/use-scada", json={}).status_code == 403
    assert api.put("/api/system/time/plc/plc1", json={"enabled": True, "server": "10.1.1.2", "timezone": "UTC0", "sync_interval_min": 60}).status_code == 403
    assert not api.req.exists()


def test_alarmgraense_gemmes_og_auditeres(api):
    r = api.put("/api/system/time/alarm", json={"enabled": True, "drift_s": 12})
    assert r.status_code == 200 and r.json()["alarm"] == {"enabled": True, "drift_s": 12.0}
    assert api.put("/api/system/time/alarm", json={"enabled": True, "drift_s": 0.5}).status_code == 400
    assert [e for e in api.get("/api/audit?limit=20").json() if e["action"] == "system.config.time.alarm"]


def test_status_viser_tidsserverens_filer_og_markerer_gamle(api):
    now = time.time()
    (api.state / "time.json").write_text(json.dumps({"ts": now, "chrony_installed": True, "chrony_active": True, "serving": True,
                                                     "tracking": {"synced": True, "stratum": 3, "offset_s": 0.0001, "ref": "x"}}))
    srv = api.get("/api/system/time").json()["server"]
    assert srv["fresh"] is True and srv["tracking"]["stratum"] == 3
    (api.state / "time.json").write_text(json.dumps({"ts": now - 1000, "chrony_installed": True}))
    assert api.get("/api/system/time").json()["server"]["fresh"] is False
    (api.state / "time.json").write_text("ikke json")
    assert api.get("/api/system/time").json()["server"] is None


def test_tidszonelisten_og_urets_sandhed(api):
    zones = api.get("/api/system/time/timezones").json()["timezones"]
    assert "Europe/Copenhagen" in zones and all("posix/" not in z for z in zones)
    clock = api.get("/api/system/time").json()["clock"]
    assert clock["tz_scada"] == timesync.TZ.key and clock["restart_needed"] is False
    sysconfig.save_section(api.svc.data_dir, "time_applied", {"timezone": "Europe/London"})
    expected = timesync.TZ.key != "Europe/London" and not os.environ.get("SCADA_TZ")
    assert api.get("/api/system/time").json()["clock"]["restart_needed"] is expected


def test_plc_tabel_maaler_uret_og_regner_afvigelsen(api):
    api.mock.state.ntp["enabled"] = True
    api.mock.state.ntp_offset_s = 30.0
    rows = api.get("/api/system/time?refresh=1").json()["plcs"]
    assert len(rows) == 1 and rows[0]["key"] == "plc1" and rows[0]["subnet_hint"].endswith("/24")
    c = rows[0]["clock"]
    assert c["state"] == "ok" and c["synced"] is True and c["ntp"]["enabled"] is True
    assert 29.0 <= c["offset_s"] <= 31.5 and c["rtt_s"] >= 0 and c["last_sync_age_s"] == 1.2
    assert rows[0]["can_use_scada"] is False and "tilbyder ikke tid" in rows[0]["why_not"]


def test_plc_uden_ntp_endpoint_meldes_som_ikke_understoettet(api):
    api.mock.state.ntp_api = False
    c = api.get("/api/system/time?refresh=1").json()["plcs"][0]["clock"]
    assert c["state"] == "unsupported" and "firmware" in c["message"]


def test_alarm_efter_to_malinger_via_api(api):
    api.mock.state.ntp["enabled"] = True
    api.mock.state.ntp_offset_s = 40.0
    api.get("/api/system/time?refresh=1")
    assert api.svc.alarm_conditions(0)[0] == []
    api.svc._last_refresh = float("-inf")
    api.get("/api/system/time?refresh=1")
    conds = api.svc.alarm_conditions(0)[0]
    assert [c.key for c in conds] == ["time:plc1:drift"] and "Anlæg 1" in conds[0].message
    # PLC'en rettes: to gode målinger rydder
    api.mock.state.ntp_offset_s = 0.0
    for _ in range(2):
        api.svc._last_refresh = float("-inf")
        api.get("/api/system/time?refresh=1")
    assert api.svc.alarm_conditions(0)[0] == []


def test_manuel_opdatering_er_begraenset_i_hastighed(api):
    api.get("/api/system/time?refresh=1")
    n = api.mock.state.request_log.count("GET /api/ntp") if api.mock.state.request_log else None
    api.get("/api/system/time?refresh=1")
    api.get("/api/system/time?refresh=1")
    if n is not None:
        assert api.mock.state.request_log.count("GET /api/ntp") == n


def _applied(api, **server):
    """Hjælperen har anvendt den seneste anmodning, og chrony kører og tilbyder tid (som time-info.py melder det)."""
    rid = api.get("/api/system/time").json()["config"]["request_id"]
    api.state.joinpath("time-apply.json").write_text(json.dumps({"id": rid, "state": "ok", "message": "anvendt", "chrony": "ok", "timezone": "unchanged", "ts": 1}))
    api.state.joinpath("time.json").write_text(json.dumps({"ts": time.time(), "chrony_installed": True, "chrony_active": True, "serving": True,
                                                            "clients": 0, **server}))


def _serve_config(api):
    (api.state / "time-enabled").write_text("")
    assert api.put("/api/system/time", json=BODY).status_code == 200
    api.req.unlink()
    _applied(api)


def test_brug_scada_som_tidsserver_skriver_og_gemmer_og_auditerer_gammel_og_ny(api):
    _serve_config(api)
    rows = api.get("/api/system/time").json()["plcs"]
    assert rows[0]["can_use_scada"] is True and rows[0]["scada_address"] == "10.1.1.2"
    old = dict(api.mock.state.ntp)
    r = api.post("/api/system/time/plc/plc1/use-scada", json={"persist": True})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["old"] == {"enabled": old["enabled"], "server": old["server"], "timezone": old["timezone"], "sync_interval_min": old["sync_interval_min"]}
    assert res["new"] == {"enabled": True, "server": "10.1.1.2", "timezone": timesync.posix_tz(timesync.TZ.key), "sync_interval_min": 60}
    assert res["persisted"] is True and res["verified"] is True and res["warning"] == ""
    assert api.mock.state.ntp["server"] == "10.1.1.2" and api.mock.state.ntp["enabled"] is True
    assert api.mock.state.saves == 1 and api.mock.state.saved_ntp["server"] == "10.1.1.2"
    audited = [e for e in api.get("/api/audit?limit=30").json() if e["action"] == "plc.ntp"]
    assert len(audited) == 1 and audited[0]["target"] == "plc1" and audited[0]["result"] == "ok"
    assert audited[0]["detail"]["old"]["server"] == old["server"] and audited[0]["detail"]["new"]["server"] == "10.1.1.2"
    assert audited[0]["username"] == "admin"
    # igen: uændret → ingen ny skrivning, ingen ny save
    r2 = api.post("/api/system/time/plc/plc1/use-scada", json={"persist": True}).json()
    assert r2["unchanged"] is True and r2["persisted"] is True and api.mock.state.saves == 2   # uændret, men "gem varigt" er valgt: gemmes


def test_uden_at_gemme_varigt_paa_plc_en(api):
    _serve_config(api)
    res = api.post("/api/system/time/plc/plc1/use-scada", json={"persist": False}).json()
    assert res["persisted"] is False and api.mock.state.saves == 0 and api.mock.state.ntp["server"] == "10.1.1.2"


def test_gamle_vaerdier_kan_saettes_tilbage(api):
    _serve_config(api)
    old = api.post("/api/system/time/plc/plc1/use-scada", json={}).json()["old"]
    r = api.put("/api/system/time/plc/plc1", json={**old, "persist": True})
    assert r.status_code == 200 and api.mock.state.ntp["server"] == old["server"] and api.mock.state.ntp["enabled"] is old["enabled"]
    assert len([e for e in api.get("/api/audit?limit=30").json() if e["action"] == "plc.ntp"]) == 2


def test_knappen_afvises_med_aarsag_naar_forudsaetninger_mangler(api, monkeypatch):
    # SCADA tilbyder ikke tid
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "tilbyder ikke tid" in r.json()["error"] and api.mock.state.ntp["server"] == "pool.ntp.org"
    _serve_config(api)
    # PLC'ens adresse uden for de tilladte net
    monkeypatch.setattr(timesync, "local_address_for", lambda host, port: ("192.168.9.2", "192.168.9.20"))
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "192.168.9.20" in r.json()["error"] and "net" in r.json()["error"]
    monkeypatch.setattr(timesync, "local_address_for", lambda host, port: ("10.1.1.2", "10.1.1.34"))
    # SCADA'ens eget ur er ikke til at stole på
    api.svc.clock_state = "invalid"
    assert api.post("/api/system/time/plc/plc1/use-scada", json={}).status_code == 409
    api.svc.clock_state = "unsynced"
    assert api.post("/api/system/time/plc/plc1/use-scada", json={}).status_code == 409        # ikke nødkilde
    # chrony kører ikke
    api.svc.clock_state = "synced"
    (api.state / "time.json").write_text(json.dumps({"ts": time.time(), "chrony_installed": True, "chrony_active": False}))
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "chrony" in r.json()["error"]
    assert api.mock.state.ntp["server"] == "pool.ntp.org" and api.mock.state.saves == 0
    _applied(api)
    assert api.post("/api/system/time/plc/plc1/use-scada", json={}).status_code == 200
    assert api.post("/api/system/time/plc/ukendt/use-scada", json={}).status_code == 404


def test_plc_der_afviser_skrivningen_giver_specifik_fejl_og_audit_error(api):
    _serve_config(api)
    api.mock.state.reject_writes = "Safe mode aktiv"
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "Safe mode aktiv" in r.json()["error"]
    audited = [e for e in api.get("/api/audit?limit=30").json() if e["action"] == "plc.ntp"]
    assert len(audited) == 1 and audited[0]["result"] == "error" and "Safe mode aktiv" in audited[0]["message"]
    assert api.mock.state.saves == 0


def test_fejl_ved_gem_varigt_giver_advarsel_men_opsaetningen_er_anvendt(api, monkeypatch):
    _serve_config(api)
    runtime = api.app.state.manager.runtimes["plc1"]

    async def boom():
        raise PlcApiError("NVS fuld", status=500)
    monkeypatch.setattr(runtime.client, "save_config", boom)
    res = api.post("/api/system/time/plc/plc1/use-scada", json={"persist": True}).json()
    assert res["persisted"] is False and "IKKE gemmes varigt" in res["warning"] and "NVS fuld" in res["warning"]
    assert api.mock.state.ntp["server"] == "10.1.1.2"
    audited = [e for e in api.get("/api/audit?limit=30").json() if e["action"] == "plc.ntp"]
    assert audited[0]["result"] == "warning"


def test_alle_plc_er_samlet_med_resultat_pr_plc(api, mock_plc):
    _serve_config(api)
    res = api.post("/api/system/time/plcs/use-scada", json={}).json()["results"]
    assert len(res) == 1 and res[0]["ok"] is True and res[0]["key"] == "plc1" and res[0]["new"]["server"] == "10.1.1.2"


def test_alle_plc_afvises_foer_loekken_naar_scada_ikke_tilbyder_tid(api):
    r = api.post("/api/system/time/plcs/use-scada", json={})
    assert r.status_code == 409 and "tilbyder ikke tid" in r.json()["error"] and api.mock.state.saves == 0


def test_ugyldig_plc_ntp_body_afvises_og_intet_sendes(api):
    for body in ({"enabled": True, "server": "a;b", "timezone": "UTC0", "sync_interval_min": 60},
                 {"enabled": True, "server": "10.1.1.2", "timezone": "UTC0", "sync_interval_min": 0}):
        r = api.put("/api/system/time/plc/plc1", json=body)
        assert r.status_code == 400
    assert api.mock.state.saves == 0 and api.mock.state.ntp["server"] == "pool.ntp.org"


def test_metrics_og_status_indeholder_tid(api):
    api.mock.state.ntp["enabled"] = True
    api.get("/api/system/time?refresh=1")
    api.state.joinpath("time.json").write_text(json.dumps({"ts": time.time(), "chrony_installed": True, "chrony_active": True, "serving": True,
                                                            "clients": 3, "tracking": {"synced": True, "stratum": 2, "offset_s": 0.001}}))
    from app.services import metrics
    import asyncio
    details = asyncio.run(_details(api))
    text = metrics.render(details)
    assert 'scada_plc_time_synced{plc="plc1"} 1' in text and "scada_time_chrony_stratum 2" in text and "scada_time_clients 3" in text
    assert 'scada_plc_time_offset_seconds{plc="plc1"}' in text and "scada_time_synced_once" in text


async def _details(api):
    # (health.details læser app.state; her kaldes de to dele direkte, uden event-loopet fra TestClient)
    hs = api.app.state.health_service
    state = api.app.state
    out = hs._loop_part(state, 60.0)
    out["time_server"] = state.time_service.server_status()
    return out


def test_status_advarer_om_manglende_chrony_og_afvigende_tidszone():
    from app.services.health import _time_problems
    assert _time_problems({}) == []
    p = _time_problems({"time_server": {"fresh": True, "chrony_installed": False}})
    assert p and p[0]["code"] == "chrony" and "apt install chrony" in p[0]["message"]
    p = _time_problems({"time_server": {"fresh": True, "chrony_installed": True, "serving": True, "chrony_active": False}})
    assert p and p[0]["code"] == "chrony"
    assert _time_problems({"time_server": {"fresh": False, "chrony_installed": False}}) == []          # gammel fil: ukendt, ikke en fejl
    p = _time_problems({"time": {"tz": {"os": "UTC", "scada": "Europe/Copenhagen"}}})
    assert p and p[0]["code"] == "tz" and "UTC" in p[0]["message"] and "Europe/Copenhagen" in p[0]["message"]
    assert _time_problems({"time": {"tz": {"os": "Europe/Copenhagen", "scada": "Europe/Copenhagen"}}}) == []
    assert _time_problems({"time": {"tz": {"os": None, "scada": "Europe/Copenhagen"}}}) == []         # ukendt (Windows)


def test_clock_husker_at_uret_har_vaeret_synkroniseret():
    from app.services.clock import Clock
    import app.services.clock as clock_mod
    seq = iter([False, True, False])
    old = clock_mod.sync_source
    clock_mod.sync_source = lambda: next(seq)
    try:
        c = Clock(floor=0.0)
        assert c.synced_once is False
        c.state(); assert c.synced_once is False
        assert c.state() == "synced" and c.synced_once is True
        assert c.state() == "synced"           # et senere tab regnes ikke som "ikke synkroniseret"
    finally:
        clock_mod.sync_source = old


# ---------------------------------------------------------------- login-låse på det monotone ur
def test_login_laase_foelger_det_monotone_ur_ikke_vaegget(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0, start_runtimes=False)
    with TestClient(create_app(settings)) as c:
        svc = c.app.state.auth_service
        mono, wall = {"t": 5000.0}, {"t": 1_800_000_000.0}
        monkeypatch.setattr(auth_mod.time, "monotonic", lambda: mono["t"])
        monkeypatch.setattr(auth_mod.time, "time", lambda: wall["t"])
        for _ in range(auth_mod.MAX_FAILS):
            with pytest.raises(ServiceError) as e:
                svc.login("admin", "forkert-forkert", "9.9.9.9")
            assert e.value.status == 401
        with pytest.raises(ServiceError) as e:
            svc.login("admin", ADMIN_PW, "9.9.9.9")
        assert e.value.status == 429
        wall["t"] += 7 * 86400            # uret hopper en uge frem (NTP-rettelse af et forkert ur): låsen må ikke udløbe
        with pytest.raises(ServiceError) as e:
            svc.login("admin", ADMIN_PW, "9.9.9.9")
        assert e.value.status == 429
        wall["t"] -= 30 * 86400           # … eller en måned tilbage: låsen må ikke vare for evigt
        mono["t"] += auth_mod.LOCK_S + 1
        svc.login("admin", ADMIN_PW, "9.9.9.9")      # monotont ur: låsen er udløbet


# ---------------------------------------------------------------- reviewer-rettelser
def test_knappen_kraever_anvendt_opsaetning_frisk_status_og_en_allow_regel(api):
    (api.state / "time-enabled").write_text("")
    assert api.put("/api/system/time", json=BODY).status_code == 200               # gemt, men hjælperen har ikke anvendt den
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "ikke anvendt" in r.json()["error"]
    api.req.unlink()
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "ikke anvendt" in r.json()["error"]            # intet resultat endnu
    _applied(api)
    api.state.joinpath("time.json").write_text(json.dumps({"ts": time.time() - 1000, "chrony_installed": True, "chrony_active": True, "serving": True}))
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "for gammel" in r.json()["error"]
    api.state.joinpath("time.json").unlink()
    assert api.post("/api/system/time/plc/plc1/use-scada", json={}).status_code == 409
    _applied(api, serving=False)
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "allow-regel" in r.json()["error"]
    assert api.mock.state.ntp["server"] == "pool.ntp.org" and api.mock.state.saves == 0


def test_plc_skrivninger_kraever_admin(api):
    _serve_config(api)
    _login(api, "eng", "engineer")
    assert api.post("/api/system/time/plc/plc1/use-scada", json={}).status_code == 403
    assert api.post("/api/system/time/plcs/use-scada", json={}).status_code == 403
    body = {"enabled": True, "server": "10.1.1.2", "timezone": "UTC0", "sync_interval_min": 60}
    assert api.put("/api/system/time/plc/plc1", json=body).status_code == 403
    assert api.mock.state.saves == 0 and api.mock.state.ntp["server"] == "pool.ntp.org"


def test_uaendret_i_samlet_resultat_og_gem_varigt_ved_uaendret(api):
    _serve_config(api)
    api.post("/api/system/time/plc/plc1/use-scada", json={"persist": False})
    assert api.mock.state.saves == 0
    res = api.post("/api/system/time/plcs/use-scada", json={"persist": False}).json()["results"]
    assert res[0]["ok"] is True and res[0]["unchanged"] is True and api.mock.state.saves == 0
    res = api.post("/api/system/time/plcs/use-scada", json={"persist": True}).json()["results"]
    assert res[0]["unchanged"] is True and res[0]["persisted"] is True and api.mock.state.saves == 1       # gemmes, selv om intet ændres


def test_maaling_med_for_lang_svartid_kasseres_og_taeller_ikke(tmp_path):
    from app.plc.client import NtpStatus
    s = TimeService(tmp_path, tmp_path / "state", poll_s=300)
    base = dict(enabled=True, server="s", timezone="UTC0", sync_interval_min=60, synced=True, sync_count=1, error_count=0, epoch=1000,
                last_sync_age_ms=1, local_time="")
    slow = s._entry(NtpStatus(**base, sent_at=900.0, received_at=902.5))
    assert slow["offset_s"] is None and slow["offset_discarded"] is True and slow["rtt_s"] == 2.5
    fast = s._entry(NtpStatus(**base, sent_at=999.9, received_at=1000.1))
    assert fast["offset_s"] is not None and fast["offset_discarded"] is False
    s._first_eval = False
    for i in range(4):
        s._evaluate("p1", "A", slow, CFG, 1000.0 + 300 * i)
    assert keys(s) == []


def test_klienten_maaler_tiden_omkring_selve_kaldet_ikke_ventetiden(api):
    import asyncio
    runtime = api.app.state.manager.runtimes["plc1"]
    client = runtime.client

    async def go():
        await client._lock.acquire()                    # en anden opgave holder klientens lås
        task = asyncio.ensure_future(client.get_ntp())
        await asyncio.sleep(0.6)
        client._lock.release()
        return await task
    loop = api.portal.call if hasattr(api, "portal") else None
    if loop is None:
        pytest.skip("ingen portal til appens event-loop")
    st = api.portal.call(go)
    assert st.received_at - st.sent_at < 0.5            # ventetiden på låsen (0,6 s) er ikke med


def test_deaktiveret_plc_rydder_maaling_og_alarm_og_gemt_alarm_rejses_ikke(api):
    api.mock.state.ntp["enabled"] = True
    api.mock.state.ntp_offset_s = 40.0
    for _ in range(2):
        api.svc._last_refresh = float("-inf")
        api.get("/api/system/time?refresh=1")
    assert keys(api.svc) == ["time:plc1:drift"]
    assert api.patch("/api/plcs/plc1", json={"enabled": False}).status_code == 200
    api.svc._last_refresh = float("-inf")
    api.get("/api/system/time?refresh=1")
    assert "plc1" not in api.svc._alarm and "plc1" not in api.svc.plc_clock and keys(api.svc) == []
    rows = {"time:plc1:drift": {"state": "active_unack", "plc": "plc1", "message": "x", "priority": "medium"}}
    api.svc.stored = lambda: rows
    assert keys(api.svc) == []                          # en gemt række for en deaktiveret PLC rejses ikke igen


def test_uden_maaling_giver_gemte_raekker_ingen_alarmer(tmp_path):
    rows = {"time:p1:drift": {"state": "active_unack", "plc": "p1", "message": "x", "priority": "medium"}}
    s = TimeService(tmp_path, tmp_path / "state", poll_s=0, stored=lambda: rows)
    assert s.alarm_conditions(0) == ([], set())


def test_maaleintervallet_har_en_nedre_graense(tmp_path):
    assert TimeService(tmp_path, tmp_path / "s", poll_s=5).poll_s == timesync.POLL_MIN_S
    assert TimeService(tmp_path, tmp_path / "s", poll_s=0).poll_s == 0
    assert TimeService(tmp_path, tmp_path / "s", poll_s=300).poll_s == 300


def test_anvendt_tidszone_gemmes_kun_naar_hjaelperen_har_sat_den_uafhaengigt_af_chrony(api):
    (api.state / "time-enabled").write_text("")
    api.put("/api/system/time", json={**BODY, "timezone": "Europe/London"})
    api.req.unlink()
    rid = api.get("/api/system/time").json()["config"]["request_id"]
    settings = lambda: json.loads((api.req.parent / "settings.json").read_text(encoding="utf-8"))   # noqa: E731
    api.state.joinpath("time-apply.json").write_text(json.dumps({"id": rid, "state": "failed", "chrony": "failed", "timezone": "failed", "message": "x"}))
    api.get("/api/system/time")
    assert "time_applied" not in settings()                                    # tidszonen blev ikke sat
    api.state.joinpath("time-apply.json").write_text(json.dumps({"id": rid, "state": "failed", "chrony": "failed", "timezone": "changed", "message": "chrony"}))
    st = api.get("/api/system/time").json()
    assert st["apply"]["state"] == "failed" and settings()["time_applied"] == {"timezone": "Europe/London", "request_id": rid}
    assert st["clock"]["tz_wanted"] == "Europe/London"


def test_kun_disse_servere_kraever_en_server_og_sendes_til_hjaelperen(api):
    (api.state / "time-enabled").write_text("")
    r = api.put("/api/system/time", json={**BODY, "servers": [], "only_servers": True})
    assert r.status_code == 400 and "mindst én tidsserver" in r.json()["error"] and not api.req.exists()
    assert api.put("/api/system/time", json={**BODY, "only_servers": True}).status_code == 200
    assert "ONLY=1\n" in api.req.read_text(encoding="utf-8")


def test_noedkilde_uden_hardware_ur_kraever_kvittering(api, monkeypatch):
    (api.state / "time-enabled").write_text("")
    monkeypatch.setattr(timesync, "has_rtc", lambda: False)
    body = {**BODY, "emergency": True}
    r = api.put("/api/system/time", json=body)
    assert r.status_code == 400 and "hardware-ur" in r.json()["error"] and not api.req.exists()
    assert api.put("/api/system/time", json={**body, "emergency_ack": True}).status_code == 200
    api.req.unlink()
    monkeypatch.setattr(timesync, "has_rtc", lambda: True)
    assert api.put("/api/system/time", json=body).status_code == 200            # med RTC kræves ingen kvittering
    assert api.get("/api/system/time").json()["clock"]["has_rtc"] is True


def test_offentlige_net_i_allow_giver_en_advarsel(api):
    (api.state / "time-enabled").write_text("")
    api.put("/api/system/time", json={**BODY, "allow": ["10.1.1.0/24", "8.8.8.0/24"]})
    assert api.get("/api/system/time").json()["public_nets"] == ["8.8.8.0/24"]


def test_status_melder_kun_manglende_chrony_naar_den_skal_bruges():
    from app.services.health import _time_problems
    other = {"fresh": True, "chrony_installed": False, "ntp_synchronized": True, "timesyncd_active": True}
    assert _time_problems({"time_server": other}) == []                        # en anden tidsdæmon holder uret, og SCADA skal ikke tilbyde tid
    assert _time_problems({"time_server": other, "time_serve_wanted": True})[0]["code"] == "chrony"
    nothing = {"fresh": True, "chrony_installed": False, "ntp_synchronized": False, "timesyncd_active": False}
    assert _time_problems({"time_server": nothing})[0]["code"] == "chrony"      # ingen tidsdæmon overhovedet


def test_servere_og_net_validering_er_ens_for_nul_oktet():
    for bad in ("0.1.2.3", "0.0.0.1"):
        with pytest.raises(ServiceError):
            timesync.validate_servers([bad])
    with pytest.raises(ServiceError):
        timesync.validate_nets(["0.0.0.0/8"])


def test_run_loekken_noterer_den_anvendte_tidszone_uden_at_siden_er_aaben(tmp_path, monkeypatch):
    import asyncio
    state = tmp_path / "state"
    state.mkdir()
    s = TimeService(tmp_path, state, poll_s=300)
    sysconfig.save_section(tmp_path, "time", {"servers": [], "serve": False, "allow": [], "emergency": False, "timezone": "Europe/London",
                                              "request_id": "r1", "requested_at": time.time()})
    (state / "time-apply.json").write_text(json.dumps({"id": "r1", "state": "ok", "message": "x", "chrony": "ok", "timezone": "changed"}))
    n = {"sleeps": 0}

    async def fake_sleep(_s):
        n["sleeps"] += 1
        if n["sleeps"] >= 2:                      # første: opstartsventen; anden: efter ét gennemløb af løkken
            raise asyncio.CancelledError

    monkeypatch.setattr(timesync.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(s.run())
    assert sysconfig.read_settings(tmp_path)["time_applied"] == {"timezone": "Europe/London", "request_id": "r1"}


def test_kun_disse_servere_der_er_mistet_meldes(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    s = TimeService(tmp_path, state, poll_s=300)
    sysconfig.save_section(tmp_path, "time", {"servers": ["a.dk"], "only_servers": True, "serve": False, "allow": [], "emergency": False,
                                              "timezone": "Europe/Copenhagen", "request_id": "r1", "requested_at": time.time()})
    (state / "time-apply.json").write_text(json.dumps({"id": "r1", "state": "ok", "message": "x", "chrony": "ok", "timezone": "unchanged"}))
    base = {"ts": time.time(), "chrony_installed": True, "chrony_active": True}
    (state / "time.json").write_text(json.dumps({**base, "conf_disabled": 3, "effective_sources": ["server a.dk iburst prefer"]}))
    assert s.status()["only_lost"] is False
    (state / "time.json").write_text(json.dumps({**base, "conf_disabled": 0}))
    assert s.status()["only_lost"] is True                                     # chrony.conf er sat tilbage (pakkeopgradering)


def test_noedkilde_kraever_altid_kvittering_paa_en_raspberry_pi(monkeypatch):
    monkeypatch.setattr(timesync, "has_rtc", lambda: True)
    monkeypatch.setattr(timesync, "is_raspberry_pi", lambda: False)
    assert timesync.rtc_ack_needed() is False
    monkeypatch.setattr(timesync, "is_raspberry_pi", lambda: True)               # en Pi 5 har rtc0 også uden batteri
    assert timesync.rtc_ack_needed() is True
    monkeypatch.setattr(timesync, "has_rtc", lambda: False)
    monkeypatch.setattr(timesync, "is_raspberry_pi", lambda: False)
    assert timesync.rtc_ack_needed() is True


# ---------------------------------------------------------------- SCADA's adresse set fra PLC'erne (bag NAT)
def test_scada_adresse_valideres_strengt():
    assert timesync.validate_scada_address(None) == "" and timesync.validate_scada_address("  ") == ""
    assert timesync.validate_scada_address(" 192.168.140.50 ") == "192.168.140.50"
    assert timesync.validate_scada_address("SCADA.Anlaeg.DK") == "scada.anlaeg.dk"
    for bad in ["127.0.0.1", "0.0.0.0", "169.254.1.1", "224.0.0.1", "999.1.1.1", "localhost", "a b", "a,b", "a;b", "10.1.1.2\nx", "-x.dk", "ø.dk",
                "ntp:123", "x" * 50 + ".dk", 5, ["10.1.1.2"]]:
        with pytest.raises(ServiceError) as e:
            timesync.validate_scada_address(bad)
        assert e.value.status == 400 and "Adresse til PLC'erne" in e.value.message, bad


def test_scada_adresse_gemmes_og_auditeres_gammel_til_ny(api):
    assert api.get("/api/system/time").json()["scada_address"] == ""
    r = api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"})
    assert r.status_code == 200 and r.json()["scada_address"] == "192.168.140.50"
    assert api.put("/api/system/time/scada-address", json={"address": ""}).json()["scada_address"] == ""
    audited = [e for e in api.get("/api/audit?limit=20").json() if e["action"] == "system.config.time.scada_address"]
    assert [(e["detail"]["old"], e["detail"]["new"]) for e in reversed(audited)] == [("", "192.168.140.50"), ("192.168.140.50", "")]
    assert audited[0]["username"] == "admin"
    bad = api.put("/api/system/time/scada-address", json={"address": "127.0.0.1"})
    assert bad.status_code == 400 and "Adresse til PLC'erne" in bad.json()["error"]
    assert api.put("/api/system/time/scada-address", json={"address": "1.2.3.4", "x": 1}).status_code == 422
    assert api.get("/api/system/time").json()["scada_address"] == ""      # en afvist værdi ændrer intet


def test_kun_admin_maa_angive_scada_adressen(api):
    _login(api, "eng", "engineer")
    assert api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"}).status_code == 403
    _login(api, "op", "operator")
    assert api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"}).status_code == 403
    api.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert api.get("/api/system/time").json()["scada_address"] == ""
    assert not [e for e in api.get("/api/audit?limit=20").json() if e["action"] == "system.config.time.scada_address"]


def test_brug_scada_bruger_den_angivne_adresse_i_stedet_for_den_udledte(api):
    _serve_config(api)
    row = api.get("/api/system/time").json()["plcs"][0]
    assert row["scada_address"] == "10.1.1.2" and row["address_source"] == "derived"
    assert api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"}).status_code == 200
    row = api.get("/api/system/time").json()["plcs"][0]
    assert row["scada_address"] == "192.168.140.50" and row["address_source"] == "given" and row["can_use_scada"] is True
    res = api.post("/api/system/time/plc/plc1/use-scada", json={"persist": False}).json()
    assert res["new"]["server"] == "192.168.140.50" and api.mock.state.ntp["server"] == "192.168.140.50"
    plc_audit = [e for e in api.get("/api/audit?limit=30").json() if e["action"] == "plc.ntp"]
    assert plc_audit[0]["detail"]["new"]["server"] == "192.168.140.50"
    # tom igen: udledt som før
    api.put("/api/system/time/scada-address", json={"address": ""})
    assert api.get("/api/system/time").json()["plcs"][0]["address_source"] == "derived"
    assert api.post("/api/system/time/plc/plc1/use-scada", json={"persist": False}).json()["new"]["server"] == "10.1.1.2"


def test_den_angivne_adresse_omgaar_ikke_forudsaetningerne(api):
    api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"})
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})      # SCADA tilbyder ikke tid
    assert r.status_code == 409 and "tilbyder ikke tid" in r.json()["error"] and api.mock.state.ntp["server"] == "pool.ntp.org"


def test_angivet_adresse_omgaar_ikke_de_tilladte_net(api, monkeypatch):
    _serve_config(api)
    api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"})
    monkeypatch.setattr(timesync, "local_address_for", lambda host, port: ("192.168.9.2", "192.168.9.20"))
    r = api.post("/api/system/time/plc/plc1/use-scada", json={})
    assert r.status_code == 409 and "192.168.9.20" in r.json()["error"] and api.mock.state.ntp["server"] == "pool.ntp.org"
    monkeypatch.setattr(timesync, "local_address_for", lambda host, port: ("10.1.1.2", "10.1.1.34"))
    r = api.post("/api/system/time/plcs/use-scada", json={})             # samlet kørsel bruger også den angivne adresse
    assert r.status_code == 200, r.text
    assert api.mock.state.ntp["server"] == "192.168.140.50"


def test_ip_i_uventet_talform_afvises_som_vaertsnavn():
    for bad in ["0x7f000001", "0x7f.0.0.1", "127.1", "a.0x1", "ntp.123", "0x7f.0x1"]:
        with pytest.raises(ServiceError):
            timesync.validate_scada_address(bad)
        with pytest.raises(ServiceError):
            timesync.validate_servers([bad])
    assert timesync.validate_scada_address("ntp1.anlaeg.dk") == "ntp1.anlaeg.dk"
    assert timesync.validate_servers(["0xff.example.dk"]) == ["0xff.example.dk"]   # kun et numerisk/hex SIDSTE label afvises


def test_uaendret_adresse_giver_ingen_ny_audit(api):
    api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"})
    api.put("/api/system/time/scada-address", json={"address": "192.168.140.50"})
    audited = [e for e in api.get("/api/audit?limit=20").json() if e["action"] == "system.config.time.scada_address"]
    assert len(audited) == 1
    assert api.put("/api/system/time/scada-address", json={"address": "x" * 300}).status_code == 422


def test_ugyldig_gemt_scada_adresse_ignoreres(api):
    sysconfig.save_section(api.svc.data_dir, "time_scada_address", {"address": "127.0.0.1"})
    assert api.svc.scada_address() == ""
