"""Kendte enheder: en signeret cookie efter vellykket login gør, at brugeren kan logge ind, selv om en angriber har låst brugernavnet
(login-lås pr. brugernavn på tværs af IP-adresser). (bruger, IP)- og IP-låsene gælder stadig for alle."""

import time

import pytest
from fastapi.testclient import TestClient

import app.services.auth as auth_mod
from app.config import Settings
from app.main import create_app
from app.services.errors import ServiceError

ADMIN_PW = "test-admin-pw-1"
USER_PW = "Hemmelig-kode-12345"


@pytest.fixture
def client(tmp_path):
    s = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0)
    with TestClient(create_app(s), client=("127.0.0.1", 5000)) as c:
        c.tmp = tmp_path
        yield c


@pytest.fixture
def svc(client, monkeypatch):
    monkeypatch.setattr(auth_mod, "IP_MAX_FAILS", 10_000)         # kun brugernavnslåsen er i spil
    return client.app.state.auth_service


def lock_username(svc, name="admin", prefix="10.9"):
    """En angriber fejler fra mange adresser, til brugernavnet er låst."""
    for i in range(auth_mod.USER_MAX_FAILS):
        with pytest.raises(ServiceError) as ei:
            svc.login(name, "forkert-forkert", f"{prefix}.0.{i}")
        assert ei.value.status == 401


def test_login_sets_a_signed_device_cookie_for_the_browser(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 200
    cookie = r.headers.get_list("set-cookie")
    dev = next(c for c in cookie if c.startswith("scada_dev="))
    assert "HttpOnly" in dev and "SameSite=strict" in dev.replace("Strict", "strict") and f"Max-Age={90 * 86400}" in dev
    assert client.cookies.get("scada_dev")
    client.post("/api/auth/logout")                       # en kendt enhed huskes, også efter logout
    assert client.cookies.get("scada_dev")


def test_a_known_device_can_still_log_in_while_the_username_is_locked_and_an_unknown_one_cannot(svc, client):
    cookie = svc.issue_device_cookie("admin")
    lock_username(svc)
    with pytest.raises(ServiceError) as ei:
        svc.login("admin", ADMIN_PW, "10.8.0.1")                   # ukendt enhed
    assert ei.value.status == 429 and "brugernavn" in ei.value.message
    token, user = svc.login("admin", ADMIN_PW, "10.8.0.2", cookie)   # kendt enhed
    assert token and user.username == "admin"
    # samme over HTTP: browseren sender cookien selv
    client.cookies.set("scada_dev", cookie)
    assert client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW}).status_code == 200


def test_failed_attempts_from_a_known_device_do_not_count_against_the_username(svc):
    cookie = svc.issue_device_cookie("admin")
    for i in range(auth_mod.USER_MAX_FAILS * 2):                    # mange fejl, men fra forskellige adresser
        with pytest.raises(ServiceError) as ei:
            svc.login("admin", "forkert-forkert", f"10.7.0.{i}", cookie)
        assert ei.value.status == 401
    assert svc._user_fails == {} and "admin" not in svc._user_lock
    svc.login("admin", ADMIN_PW, "10.8.0.1")                        # brugernavnet er ikke låst for andre


def test_the_per_ip_and_per_user_ip_locks_still_apply_to_known_devices(svc):
    cookie = svc.issue_device_cookie("admin")
    for _ in range(auth_mod.MAX_FAILS):
        with pytest.raises(ServiceError):
            svc.login("admin", "forkert-forkert", "10.6.0.1", cookie)
    with pytest.raises(ServiceError) as ei:
        svc.login("admin", ADMIN_PW, "10.6.0.1", cookie)
    assert ei.value.status == 429


def test_the_ip_limit_applies_to_known_devices(svc, monkeypatch):
    monkeypatch.setattr(auth_mod, "IP_MAX_FAILS", 3)
    cookie = svc.issue_device_cookie("admin")
    for i in range(3):
        with pytest.raises(ServiceError):
            svc.login(f"ukendt{i}", "x", "10.5.0.1")
    with pytest.raises(ServiceError) as ei:
        svc.login("admin", ADMIN_PW, "10.5.0.1", cookie)
    assert ei.value.status == 429 and "denne adresse" in ei.value.message


def test_forged_expired_foreign_or_malformed_cookies_do_not_help(svc):
    good = svc.issue_device_cookie("admin")
    exp, _, sig = good.partition(".")
    svc.create_user({"username": "anden", "role": "viewer", "password": USER_PW})
    other = svc.issue_device_cookie("anden")                         # en anden brugers cookie
    admin_row = svc.db.get_user("admin")
    expired = f"{int(time.time()) - 10}.{svc._device_sig(admin_row, int(time.time()) - 10)}"   # korrekt signeret, men udløbet
    bad = [f"{exp}.{'0' * len(sig)}", f"{int(exp) + 1000}.{sig}", other, expired, "", "skrald", "." + sig, exp + ".", "x" * 500, f"{exp}"]
    lock_username(svc)
    for i, cookie in enumerate(bad):
        with pytest.raises(ServiceError) as ei:
            svc.login("admin", ADMIN_PW, f"10.4.0.{i}", cookie)
        assert ei.value.status == 429, cookie[:30]
    svc.login("admin", ADMIN_PW, "10.4.1.1", good)                   # kun den ægte virker


def test_a_cookie_is_useless_for_an_unknown_username(svc):
    cookie = svc.issue_device_cookie("admin")
    for i in range(auth_mod.USER_MAX_FAILS):
        with pytest.raises(ServiceError):
            svc.login("findes-ikke", "x", f"10.3.0.{i}", cookie)
    assert svc.issue_device_cookie("findes-ikke") is None
    assert "findes-ikke" in svc._user_lock or len(svc._user_fails.get("findes-ikke", [])) > 0       # tælles som for en ukendt enhed


def test_a_new_password_invalidates_existing_device_cookies(svc, client):
    cookie = svc.issue_device_cookie("admin")
    assert svc._known_device(cookie, svc.db.get_user("admin"), time.time())
    client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    r = client.patch("/api/users/admin", json={"password": "Helt-nyt-kodeord-9876"})
    assert r.status_code == 200, r.text
    assert not svc._known_device(cookie, svc.db.get_user("admin"), time.time())
    # også ved skift af egen adgangskode og ved nulstilling fra scada-tool (samme kolonne)
    svc.create_user({"username": "bruger1", "role": "viewer", "password": USER_PW})
    c1 = svc.issue_device_cookie("bruger1")
    svc.db.update_user_guarded("bruger1", {"password_hash": auth_mod.hash_password("Noget-andet-12345")}, keep_admin=False)
    assert not svc._known_device(c1, svc.db.get_user("bruger1"), time.time())


def test_disabling_or_recreating_a_user_invalidates_the_cookie(svc):
    svc.create_user({"username": "bruger2", "role": "viewer", "password": USER_PW})
    cookie = svc.issue_device_cookie("bruger2")
    svc.db.update_user_guarded("bruger2", {"disabled": True}, keep_admin=False)
    svc.db.update_user_guarded("bruger2", {"disabled": False}, keep_admin=False)
    assert not svc._known_device(cookie, svc.db.get_user("bruger2"), time.time())
    cookie = svc.issue_device_cookie("bruger2")
    svc.db.delete_user_guarded("bruger2")
    time.sleep(0.01)
    svc.create_user({"username": "bruger2", "role": "viewer", "password": USER_PW})     # samme navn, samme adgangskode
    assert not svc._known_device(cookie, svc.db.get_user("bruger2"), time.time())


def test_the_device_key_is_kept_in_secrets_json_and_never_in_the_database(svc, client):
    key = client.app.state.secrets.get_secret("auth", "device_key")
    assert key is None or len(key) == 64
    svc.issue_device_cookie("admin")
    assert client.app.state.secrets.get_secret("auth", "device_key") == svc._device_key().decode()
    cookie = svc.issue_device_cookie("admin")
    assert key is None or key not in cookie                           # nøglen er aldrig i cookien


def test_the_cookie_survives_a_restart_because_the_key_is_stored(tmp_path):
    s = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0)
    with TestClient(create_app(s)) as c:
        cookie = c.app.state.auth_service.issue_device_cookie("admin")
    with TestClient(create_app(s)) as c2:
        svc = c2.app.state.auth_service
        assert svc._known_device(cookie, svc.db.get_user("admin"), time.time())


# ------------------------------------------------------------------ login må aldrig afhænge af enheds-cookien

def test_login_works_when_secrets_json_cannot_be_written(client, monkeypatch, caplog):
    store = client.app.state.secrets

    def refuse(*_a, **_k):
        raise PermissionError("ingen skriveadgang")
    monkeypatch.setattr(store, "set_secret", refuse)
    svc = client.app.state.auth_service
    r = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 200 and not client.cookies.get("scada_dev")        # ingen cookie, men login virker
    assert svc.issue_device_cookie("admin") is None
    assert not svc._known_device("1.abc", svc.db.get_user("admin"), time.time())
    assert "PermissionError" in caplog.text and "device_key" not in caplog.text.replace("auth/device_key", "")


def test_login_works_when_secrets_json_is_corrupt(client):
    (client.tmp / "secrets.json").write_text("{ikke json", encoding="utf-8")
    for _ in range(2):
        r = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        assert r.status_code == 200
    # DRI-7: den ødelagte fil er sikret som .corrupt-<tid> (aldrig tabt), og SCADA kører videre med en frisk, tom fil
    saved = list(client.tmp.glob("secrets.json.corrupt-*"))
    assert len(saved) == 1 and saved[0].read_text(encoding="utf-8") == "{ikke json"
    assert client.app.state.secrets.status()["kind"] == "corrupt"


def test_without_a_secret_store_cookies_are_off_and_login_works(tmp_path):
    from app.services.auth import AuthService
    from app.storage.db import Database
    svc = AuthService(Database(tmp_path / "x.db"), tmp_path)
    svc.bootstrap(ADMIN_PW)
    assert svc.issue_device_cookie("admin") is None
    assert svc.login("admin", ADMIN_PW, "1.2.3.4", "123.abc")[0]


@pytest.mark.parametrize("cookie", ["².x", "²", "9999999999.åbc", "1234.٠", "٣٤.abc", "٣٤٥٦٧٨٩٠١٢٣٤٥.x", "-5.x", "1e9.x", " 12.x", "99999999999999999999.x",
                                    "1" * 12 + "." + "é" * 64, "\x00.\x00"])
def test_malformed_or_non_ascii_cookies_are_just_unknown_devices(svc, cookie):
    user = svc.db.get_user("admin")
    assert svc._known_device(cookie, user, time.time()) is False
    token, _ = svc.login("admin", ADMIN_PW, "10.1.0.1", cookie)              # ingen 500, bare en ukendt enhed
    assert token


def test_the_device_key_is_created_once_even_with_parallel_requests(client, monkeypatch):
    import threading
    svc = client.app.state.auth_service
    svc._device_key_cache = None
    calls = []
    real = client.app.state.secrets.set_secret

    def slow_set(section, name, value):
        calls.append(value)
        time.sleep(0.05)
        real(section, name, value)
    monkeypatch.setattr(client.app.state.secrets, "set_secret", slow_set)
    keys = []
    threads = [threading.Thread(target=lambda: keys.append(svc._device_key())) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) <= 1 and len(set(keys)) == 1 and keys[0] is not None
