"""SIK-3: klientens rigtige IP bag betroede proxyer, indstillingen i System › Konfiguration, og login-låsningen
(forfalsket X-Forwarded-For, reservation før scrypt, lås pr. brugernavn, oprydning af tællere, ip_allow)."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

import app.services.auth as auth_mod
from app import clientip
from app.config import Settings
from app.main import create_app
from app.services.errors import ServiceError
from tests.test_integration import BASE, bearer

ADMIN_PW = "test-admin-pw-1"
LOOP = clientip.trusted_networks("127.0.0.1,::1")
PROXY = clientip.trusted_networks("127.0.0.1,::1,10.1.130.1")


# ------------------------------------------------------------------ regel for klientens IP

def test_a_spoofed_header_from_an_untrusted_peer_changes_nothing():
    assert clientip.resolve("203.0.113.9", "1.2.3.4", "5.6.7.8", LOOP) == "203.0.113.9"
    assert clientip.resolve("203.0.113.9", None, "5.6.7.8, 127.0.0.1", LOOP) == "203.0.113.9"


def test_behind_the_local_nginx_the_real_ip_header_is_used_and_xff_is_ignored():
    # nginx overskriver X-Real-IP med $remote_addr; en forfalsket XFF fra klienten ændrer intet
    assert clientip.resolve("127.0.0.1", "203.0.113.9", "6.6.6.6", LOOP) == "203.0.113.9"
    assert clientip.resolve("::1", "203.0.113.9", "6.6.6.6, 7.7.7.7", LOOP) == "203.0.113.9"
    assert clientip.resolve("127.0.0.1", None, "6.6.6.6", LOOP) == "127.0.0.1"          # ingen X-Real-IP: sidst kendte


def test_a_trusted_front_proxy_chain_gives_the_real_client():
    # klient → forreste proxy (10.1.130.1) → SCADA'ens nginx (127.0.0.1) → tjenesten
    assert clientip.resolve("127.0.0.1", "10.1.130.1", "104.28.45.7", PROXY) == "104.28.45.7"
    # klienten har selv skrevet et falsk led til venstre; nginx har lagt de rigtige til højre
    assert clientip.resolve("127.0.0.1", "10.1.130.1", "9.9.9.9, 104.28.45.7, 10.1.130.1", PROXY) == "104.28.45.7"
    # forreste proxy er IKKE betroet: dens adresse er klienten (ingen forfalskning mulig)
    assert clientip.resolve("127.0.0.1", "10.1.130.1", "9.9.9.9", LOOP) == "10.1.130.1"
    # intern klient på LAN (fx 10.1.1.20) bag forreste proxy
    assert clientip.resolve("127.0.0.1", "10.1.130.1", "10.1.1.20", PROXY) == "10.1.1.20"


@pytest.mark.parametrize("real,xff,expected", [
    ("ikke-en-ip", "5.6.7.8", "127.0.0.1"),                 # ugyldig X-Real-IP → peer
    ("", "5.6.7.8", "127.0.0.1"),
    ("10.1.130.1", "", "10.1.130.1"),                       # ingen kæde → sidst kendte (proxyen)
    ("10.1.130.1", "skrald", "10.1.130.1"),                 # ugyldigt led → stop, sidst kendte
    ("10.1.130.1", "9.9.9.9, skrald", "10.1.130.1"),        # alt til venstre for et ugyldigt led nås aldrig
    ("10.1.130.1", "x" * 500, "10.1.130.1"),
    ("::ffff:104.28.45.7", "", "104.28.45.7"),              # IPv4-mappet IPv6 normaliseres
])
def test_invalid_or_missing_values_fall_back_to_the_last_known_address(real, xff, expected):
    assert clientip.resolve("127.0.0.1", real, xff, PROXY) == expected


def test_x_real_ip_is_only_believed_from_loopback_not_from_other_trusted_proxies():
    # peer er en betroet, men ikke-lokal proxy: kun X-Forwarded-For-gennemløbet gælder
    assert clientip.resolve("10.1.130.1", "9.9.9.9", "104.28.45.7", PROXY) == "104.28.45.7"
    assert clientip.resolve("10.1.130.1", "9.9.9.9", None, PROXY) == "10.1.130.1"          # X-Real-IP ignoreres helt
    assert clientip.resolve("10.1.130.1", "9.9.9.9", "6.6.6.6, 104.28.45.7", PROXY) == "104.28.45.7"


def test_a_result_taken_from_a_header_is_never_loopback():
    assert clientip.resolve("10.1.130.1", None, "127.0.0.1", PROXY) == "10.1.130.1"        # peer, ikke loopback fra en header
    assert clientip.resolve("10.1.130.1", None, "::1, 127.0.0.1", PROXY) == "10.1.130.1"
    assert clientip.resolve("127.0.0.1", "10.1.130.1", "127.0.0.1", PROXY) == "127.0.0.1"   # loopback fra en header → peer
    assert clientip.resolve("127.0.0.1", "127.0.0.1", "6.6.6.6", PROXY) == "127.0.0.1"


def test_a_peer_that_is_not_an_ip_is_returned_unchanged():
    assert clientip.resolve("testclient", "1.2.3.4", None, LOOP) == "testclient"
    assert clientip.resolve(None, "1.2.3.4", None, LOOP) == ""


def test_loopback_is_always_trusted_and_bad_entries_never_break_resolution():
    nets = clientip.trusted_networks("10.0.0.0/8, ugyldig, 0.0.0.0/0, 8.0.0.0/7")
    assert clientip.is_trusted(clientip.parse_address("127.0.0.1"), nets)
    assert clientip.is_trusted(clientip.parse_address("10.9.8.7"), nets)
    assert not clientip.is_trusted(clientip.parse_address("8.8.8.8"), nets)        # for brede net springes over


def test_validation_of_the_trusted_list():
    assert clientip.normalize_list("10.1.130.1, 10.2.0.0/16;  ::1") == "10.1.130.1, 10.2.0.0/16, ::1"
    assert clientip.normalize_list("10.1.130.7/24") == "10.1.130.0/24"
    assert clientip.normalize_list("") == ""
    assert clientip.normalize_list("10.0.0.0/8, 2001:db8::/32") == "10.0.0.0/8, 2001:db8::/32"     # grænsen er tilladt
    with pytest.raises(ValueError, match="for bredt"):
        clientip.normalize_list("10.0.0.0/7")
    for bad in ("hej", "10.1.1.300", "10.0.0.0/33", "0.0.0.0/0", "::/0", "10.0.0.0/7", "2001:db8::/31", ",".join(f"10.0.{i}.1" for i in range(65))):
        with pytest.raises(ValueError):
            clientip.normalize_list(bad)


# ------------------------------------------------------------------ tjenesten og indstillingen

def _settings(tmp_path, **kw):
    return Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0, **kw)


@pytest.fixture
def server(tmp_path):
    with TestClient(create_app(_settings(tmp_path)), client=("127.0.0.1", 5000)) as c:
        c.tmp = tmp_path
        yield c


def login(c, user="admin", pw=ADMIN_PW, headers=None):
    return c.post("/api/auth/login", json={"username": user, "password": pw}, headers=headers or {})


def test_env_setting_is_validated_and_defaults_to_loopback(monkeypatch, tmp_path):
    assert _settings(tmp_path).trusted_proxies == "127.0.0.1, ::1"
    monkeypatch.setenv("SCADA_TRUSTED_PROXIES", "10.1.130.1,10.2.0.0/16")
    assert _settings(tmp_path).trusted_proxies == "10.1.130.1, 10.2.0.0/16"
    monkeypatch.setenv("SCADA_TRUSTED_PROXIES", "ikke-en-ip")
    with pytest.raises(ValueError, match="SCADA_TRUSTED_PROXIES"):
        _settings(tmp_path)


def test_the_audit_log_uses_the_real_client_ip_behind_nginx(server):
    login(server, headers={"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "6.6.6.6"})
    rows = server.get("/api/audit?action=login").json()
    assert rows and rows[0]["ip"] == "203.0.113.9"


def test_front_proxy_must_be_added_before_its_chain_is_believed(server):
    h = {"X-Real-IP": "10.1.130.1", "X-Forwarded-For": "104.28.45.7"}
    login(server, headers=h)
    assert server.get("/api/audit?action=login").json()[0]["ip"] == "10.1.130.1"      # endnu ikke betroet
    assert server.put("/api/system/config/proxy", json={"trusted": "10.1.130.1"}).status_code == 200
    server.post("/api/auth/logout")
    login(server, headers=h)
    assert server.get("/api/audit?action=login").json()[0]["ip"] == "104.28.45.7"


def test_the_setting_is_validated_saved_audited_and_shows_what_the_server_sees(server, tmp_path):
    h = {"X-Real-IP": "10.1.130.1", "X-Forwarded-For": "104.28.45.7"}
    login(server)
    r = server.get("/api/system/config/proxy", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["trusted"] == "127.0.0.1, ::1" and body["overridden"] is False
    assert body["seen"]["peer"] == "127.0.0.1" and body["seen"]["x_real_ip"] == "10.1.130.1" and body["seen"]["client_ip"] == "10.1.130.1"
    assert body["seen"]["peer_trusted"] is True and body["seen"]["real_ip_trusted"] is False
    for bad in ("hej", "0.0.0.0/0", "10.0.0.0/40", 5):
        r = server.put("/api/system/config/proxy", json={"trusted": bad})
        assert r.status_code in (400, 422), bad
    r = server.put("/api/system/config/proxy", json={"trusted": "10.1.130.1, 10.2.0.0/16"}, headers=h)
    assert r.status_code == 200 and r.json()["trusted"] == "10.1.130.1, 10.2.0.0/16" and r.json()["overridden"] is True
    assert r.json()["seen"]["client_ip"] == "104.28.45.7" and "127.0.0.1/32" in r.json()["effective"]
    assert server.get("/api/audit?action=system.config.proxy").json()
    # gemt: en ny serverinstans med samme datamappe starter med listen
    with TestClient(create_app(_settings(tmp_path)), client=("127.0.0.1", 5000)) as c2:
        assert c2.app.state.settings.trusted_proxies == "10.1.130.1, 10.2.0.0/16"
    # tom = tilbage til standarden
    r = server.put("/api/system/config/proxy", json={"trusted": ""})
    assert r.json()["trusted"] == "127.0.0.1, ::1" and r.json()["overridden"] is False


def test_the_setting_is_admin_only(server):
    assert server.get("/api/system/config/proxy").status_code == 401
    login(server)
    server.post("/api/users", json={"username": "tek", "role": "engineer", "password": "Hemmelig-kode-12345"})
    eng = TestClient(server.app, client=("127.0.0.1", 5000))
    eng.post("/api/auth/login", json={"username": "tek", "password": "Hemmelig-kode-12345"})
    eng.post("/api/auth/password", json={"old_password": "Hemmelig-kode-12345", "new_password": "Nyt-hemmeligt-kode-9876"})
    assert eng.get("/api/system/config/proxy").status_code == 403
    assert eng.put("/api/system/config/proxy", json={"trusted": "10.0.0.1"}).status_code == 403


def test_ip_allow_of_an_integration_key_uses_the_real_client_ip(server):
    login(server)
    r = server.post("/api/system/integration/keys", json={"name": "node-red", "scope": {"all": True}, "ip_allow": ["203.0.113.0/24"]})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    anon = TestClient(server.app, client=("127.0.0.1", 5000))
    ok = anon.get(BASE + "/info", headers={**bearer(key), "X-Real-IP": "203.0.113.9"})
    assert ok.status_code == 200
    # forfalsket XFF/X-Real-IP kan ikke give en tilladt adresse: nginx overskriver X-Real-IP, og XFF ignoreres
    bad = anon.get(BASE + "/info", headers={**bearer(key), "X-Real-IP": "198.51.100.1", "X-Forwarded-For": "203.0.113.9"})
    assert bad.status_code == 403
    # direkte forbindelse fra en ikke-betroet adresse: headers ignoreres helt
    direct = TestClient(server.app, client=("198.51.100.1", 5000)).get(BASE + "/info", headers={**bearer(key), "X-Real-IP": "203.0.113.9"})
    assert direct.status_code == 403


# ------------------------------------------------------------------ login-låsning

def test_login_lock_cannot_be_bypassed_with_changing_forwarded_headers(server):
    for i in range(5):
        r = login(server, "admin", "forkert-forkert", headers={"X-Forwarded-For": f"1.1.1.{i}"})
        assert r.status_code == 401
    r = login(server, "admin", ADMIN_PW, headers={"X-Forwarded-For": "2.2.2.2"})
    assert r.status_code == 429 and "prøv igen" in r.json()["error"]


@pytest.fixture
def svc(tmp_path):
    with TestClient(create_app(_settings(tmp_path))) as c:
        yield c.app.state.auth_service


def test_parallel_attempts_cannot_exceed_the_limit(svc, monkeypatch):
    calls = {"n": 0}
    real = auth_mod.verify_password
    lock = threading.Lock()

    def slow(pw, stored):
        with lock:
            calls["n"] += 1
        time.sleep(0.15)
        return real(pw, stored)
    monkeypatch.setattr(auth_mod, "verify_password", slow)
    results = []

    def attempt():
        try:
            svc.login("admin", "forkert-forkert", "9.9.9.9")
        except ServiceError as exc:
            results.append(exc.status)
    threads = [threading.Thread(target=attempt) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls["n"] <= auth_mod.MAX_FAILS                       # højst grænsen når at beregne scrypt
    assert results.count(429) >= 20 - auth_mod.MAX_FAILS


def test_a_successful_login_gives_back_its_reservation(svc):
    for _ in range(3):
        with pytest.raises(ServiceError):
            svc.login("admin", "forkert-forkert", "9.9.9.9")
    svc.login("admin", ADMIN_PW, "9.9.9.9")
    assert svc._fails == {} and svc._user_fails == {} and svc._ip_fails.get("9.9.9.9", []) != [] and len(svc._ip_fails["9.9.9.9"]) == 3
    for _ in range(4):                                            # tællerne er nulstillet: igen 4 fejl uden lås
        with pytest.raises(ServiceError) as ei:
            svc.login("admin", "forkert-forkert", "9.9.9.9")
        assert ei.value.status == 401


def test_a_busy_server_does_not_count_as_a_failed_attempt(svc, monkeypatch):
    def busy(*_a):
        raise ServiceError(503, "optaget")
    monkeypatch.setattr(svc, "verify", busy)
    for _ in range(10):
        with pytest.raises(ServiceError) as ei:
            svc.login("admin", ADMIN_PW, "9.9.9.9")
        assert ei.value.status == 503
    assert svc._fails == {} and svc._ip_fails == {} and svc._user_fails == {}


def test_the_username_is_locked_across_addresses_with_increasing_waits(svc, monkeypatch):
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(auth_mod.time, "time", lambda: clock["t"])
    monkeypatch.setattr(auth_mod.time, "monotonic", lambda: clock["t"])    # låse og tællere går på det monotone ur (TID-3)
    monkeypatch.setattr(auth_mod, "IP_MAX_FAILS", 1000)
    for i in range(auth_mod.USER_MAX_FAILS):
        with pytest.raises(ServiceError) as ei:
            svc.login("Admin", "forkert-forkert", f"10.0.0.{i}")     # ny adresse hver gang: ingen (bruger, IP)-lås
        assert ei.value.status == 401
    with pytest.raises(ServiceError) as ei:
        svc.login("admin", ADMIN_PW, "10.0.1.1")                      # selv det rigtige svar afvises, mens låsen varer
    assert ei.value.status == 429 and "brugernavn" in ei.value.message
    clock["t"] += auth_mod.USER_LOCK_BASE_S + 1                       # første lås udløbet
    for i in range(auth_mod.USER_MAX_FAILS):
        with pytest.raises(ServiceError):
            svc.login("admin", "forkert-forkert", f"10.0.2.{i}")
    assert svc._user_lock["admin"][1] == 2
    clock["t"] += auth_mod.USER_LOCK_BASE_S + 1                       # den anden lås er dobbelt så lang: stadig låst
    with pytest.raises(ServiceError) as ei:
        svc.login("admin", ADMIN_PW, "10.0.3.1")
    assert ei.value.status == 429
    clock["t"] += auth_mod.USER_LOCK_BASE_S * 2
    svc.login("admin", ADMIN_PW, "10.0.3.1")                          # udløbet: kan logge ind


def test_unknown_and_known_usernames_are_locked_identically(svc):
    for name in ("admin", "findes-ikke"):
        for _ in range(auth_mod.MAX_FAILS):
            with pytest.raises(ServiceError):
                svc.login(name, "forkert-forkert", "8.8.8.8")
        with pytest.raises(ServiceError) as ei:
            svc.login(name, ADMIN_PW, "8.8.8.8")
        assert ei.value.status == 429


def test_the_counters_are_cleaned_up_and_bounded(svc, monkeypatch):
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(auth_mod.time, "time", lambda: clock["t"])
    monkeypatch.setattr(auth_mod.time, "monotonic", lambda: clock["t"])    # låse og tællere går på det monotone ur (TID-3)
    for i in range(30):
        with pytest.raises(ServiceError):
            svc.login(f"ukendt{i}", "forkert-forkert", f"7.7.7.{i}")
    assert len(svc._fails) == 30 and len(svc._user_fails) == 30 and len(svc._ip_fails) == 30
    clock["t"] += auth_mod.IP_FAIL_WINDOW_S + auth_mod.PRUNE_INTERVAL_S + 1
    with pytest.raises(ServiceError):
        svc.login("ny", "forkert-forkert", "7.7.8.8")
    assert len(svc._fails) == 1 and len(svc._user_fails) == 1 and len(svc._ip_fails) == 1 and svc._locked_until == {}
    # størrelsen er begrænset, også inden for vinduet
    monkeypatch.setattr(auth_mod, "MAX_TRACKED", 20)
    for i in range(60):
        with pytest.raises(ServiceError):
            svc.login(f"flere{i}", "forkert-forkert", f"6.6.6.{i}")
    assert max(len(svc._fails), len(svc._user_fails), len(svc._ip_fails)) <= 21


def test_existing_protection_against_username_enumeration_is_kept(svc, monkeypatch):
    calls = []
    real = auth_mod.verify_password
    monkeypatch.setattr(auth_mod, "verify_password", lambda pw, stored: calls.append(stored) or real(pw, stored))
    with pytest.raises(ServiceError) as a:
        svc.login("findes-ikke", "forkert-forkert", "5.5.5.5")
    with pytest.raises(ServiceError) as b:
        svc.login("admin", "forkert-forkert", "5.5.5.6")
    assert a.value.message == b.value.message and len(calls) == 2         # scrypt også for ukendt bruger (dummy-hash)
