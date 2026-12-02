"""Gemt hemmelighed ved skiftet modpart (SIK-5): adgangskoden/tokenet slettes, når adressen ændres uden ny værdi — PLC, backupmål, SMTP, webhook, restore."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.endpoint import host_endpoint, url_endpoint
from app.services.errors import ServiceError
from app.services.notifier import NotificationService
from app.storage.secrets import SecretStore

ADMIN_PW = "test-admin-pw-1"
PLC_PW = "plc-hemmelig-1"


@pytest.fixture
def api(tmp_path):
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0)
    with TestClient(create_app(settings)) as c:
        assert c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW}).status_code == 200
        yield c


def _secrets(api):
    return api.app.state.secrets


def _audit(api, action):
    return [e for e in api.get("/api/audit").json() if e["action"] == action]


# ------------------------------------------------------------------------------------------------ sammenligningen

def test_endpoint_comparison_ignores_case_default_ports_and_paths():
    assert url_endpoint("HTTP://Plc.Local") == url_endpoint("http://plc.local:80") == ("http", "plc.local", 80)
    assert url_endpoint("https://h.example/a?x=1") == url_endpoint("https://H.example:443/b")
    assert url_endpoint("http://h") != url_endpoint("https://h")                 # skemaet
    assert url_endpoint("http://h:81") != url_endpoint("http://h")               # porten
    assert url_endpoint("http://h") != url_endpoint("http://g")                  # værten
    assert url_endpoint(None) == url_endpoint("") == url_endpoint("http://h:xx") == ("", "", None)
    assert host_endpoint(" SMTP.Laces.dk ") == host_endpoint("smtp.laces.dk", None)


# ------------------------------------------------------------------------------------------------ PLC

def _plc(api, base_url="http://127.0.0.1:1"):
    r = api.post("/api/plcs", json={"key": "plc1", "base_url": base_url, "username": "scada", "password": PLC_PW, "sse_enabled": False})
    assert r.status_code == 201, r.text
    assert r.json()["has_password"] is True


@pytest.mark.parametrize("new_url", ["http://127.0.0.2:1", "http://127.0.0.1:2", "https://127.0.0.1:1"])
def test_plc_password_is_deleted_when_scheme_host_or_port_changes(api, new_url, caplog):
    _plc(api)
    with caplog.at_level("WARNING"):
        r = api.patch("/api/plcs/plc1", json={"base_url": new_url})
    assert r.status_code == 200, r.text
    assert r.json()["has_password"] is False and r.json()["password_cleared"] is True
    assert not _secrets(api).has_plc_password("plc1")
    assert any("adgangskode er slettet" in rec.getMessage() for rec in caplog.records)
    assert PLC_PW not in caplog.text and PLC_PW not in r.text
    assert _audit(api, "plc.update")[0]["detail"]["password_cleared"] is True
    assert api.get("/api/plcs/plc1").json()["has_password"] is False


def test_plc_password_is_kept_for_other_changes_and_when_a_new_one_is_sent(api):
    _plc(api, "http://localhost:80")
    for body in ({"name": "Nyt navn"}, {"username": "andet"}, {"enabled": False}, {"base_url": "http://LOCALHOST/"},
                 {"base_url": "http://localhost"}):
        r = api.patch("/api/plcs/plc1", json=body)
        assert r.status_code == 200, (body, r.text)
        assert r.json()["has_password"] is True and "password_cleared" not in r.json(), body
    assert _secrets(api).get_plc_password("plc1") == PLC_PW
    r = api.patch("/api/plcs/plc1", json={"base_url": "http://127.0.0.9:1", "password": "ny-adgangskode-2"})
    assert r.json()["has_password"] is True and "password_cleared" not in r.json()
    assert _secrets(api).get_plc_password("plc1") == "ny-adgangskode-2"
    assert "password_cleared" not in _audit(api, "plc.update")[0]["detail"]


def test_plc_without_a_stored_password_reports_nothing_cleared(api):
    assert api.post("/api/plcs", json={"key": "plc1", "base_url": "http://127.0.0.1:1", "username": "s", "sse_enabled": False}).status_code == 201
    r = api.patch("/api/plcs/plc1", json={"base_url": "http://127.0.0.2:1"})
    assert r.status_code == 200 and "password_cleared" not in r.json()


# ------------------------------------------------------------------------------------------------ backupmål

def _target(api, **kw):
    body = {"name": "NAS", "method": "sftp", "host": "nas.example.com", "port": 22, "username": "bk", "password": "mål-hemmelig-1", **kw}
    r = api.post("/api/backup/targets", json=body)
    assert r.status_code == 201, r.text
    t = r.json()
    api.app.state.secrets.set_secret("backup_targets", f"{t['id']}.private_key", "PRIVAT-NØGLE")      # klientens egen nøgle
    return t


def _has(api, tid, name):
    return api.app.state.secrets.get_secret("backup_targets", f"{tid}.{name}") is not None


@pytest.mark.parametrize("change", [{"host": "andet.example.com"}, {"port": 2222}, {"host": "10.0.0.5"}])
def test_backup_target_password_is_deleted_when_host_or_port_changes(api, change, caplog):
    t = _target(api)
    assert _has(api, t["id"], "password")
    with caplog.at_level("WARNING"):
        r = api.patch(f"/api/backup/targets/{t['id']}", json=change)
    assert r.status_code == 200, r.text
    assert r.json()["has_password"] is False and r.json()["password_cleared"] is True
    assert not _has(api, t["id"], "password") and _has(api, t["id"], "private_key")          # SSH-nøglen bliver
    assert "mål-hemmelig-1" not in caplog.text + r.text
    assert _audit(api, "backup.target.update")[0]["detail"]["password_cleared"] is True


def test_backup_target_url_share_and_export_are_counterparties_too(api):
    https = _target(api, name="Web", method="https", url="https://backup.example.com/up", http_auth="bearer", keep=0, path="")
    smb = _target(api, name="Share", method="smb", host="fil.example.com", port=None, share="backup")
    r = api.patch(f"/api/backup/targets/{https['id']}", json={"url": "https://backup.example.com/andet/sted"})     # kun stien
    assert r.json()["has_password"] is True and "password_cleared" not in r.json()
    r = api.patch(f"/api/backup/targets/{https['id']}", json={"url": "https://anden.example.com/up"})
    assert r.json()["has_password"] is False and r.json()["password_cleared"] is True
    r = api.patch(f"/api/backup/targets/{smb['id']}", json={"share": "andet"})
    assert r.json()["has_password"] is False and r.json()["password_cleared"] is True


def test_backup_target_password_is_kept_for_other_changes_or_with_a_new_one(api):
    t = _target(api)
    for body in ({"name": "Nyt navn"}, {"keep": 3}, {"path": "mappe"}, {"host": "NAS.Example.com"}, {"password": ""}):
        r = api.patch(f"/api/backup/targets/{t['id']}", json=body)
        assert r.status_code == 200, (body, r.text)
        assert r.json()["has_password"] is True and "password_cleared" not in r.json(), body
    r = api.patch(f"/api/backup/targets/{t['id']}", json={"host": "ny.example.com", "password": "ny-hemmelig-2"})
    assert r.json()["has_password"] is True and "password_cleared" not in r.json()
    assert api.app.state.secrets.get_secret("backup_targets", f"{t['id']}.password") == "ny-hemmelig-2"


def test_backup_target_method_change_and_share_case(api):
    t = _target(api, name="FTPS", method="ftps", host="ftp.example.com", port=2121)
    r = api.patch(f"/api/backup/targets/{t['id']}", json={"method": "ftp", "port": 2121})        # samme vært og port, anden protokol
    assert r.status_code == 200, r.text
    assert r.json()["has_password"] is False and r.json()["password_cleared"] is True
    smb = _target(api, name="Share", method="smb", host="fil.example.com", port=None, share="backup")
    r = api.patch(f"/api/backup/targets/{smb['id']}", json={"share": "BACKUP"})                  # store/små bogstaver er ens
    assert r.json()["has_password"] is True and "password_cleared" not in r.json()


def test_turning_off_certificate_checks_deletes_the_password_but_turning_on_does_not(api):
    _plc(api)
    r = api.patch("/api/plcs/plc1", json={"verify_tls": False})
    assert r.json()["has_password"] is False and r.json()["password_cleared"] is True
    assert api.patch("/api/plcs/plc1", json={"password": PLC_PW}).json()["has_password"] is True
    r = api.patch("/api/plcs/plc1", json={"verify_tls": True})                                   # falsk → sand er ikke en svækkelse
    assert r.json()["has_password"] is True and "password_cleared" not in r.json()
    r = api.patch("/api/plcs/plc1", json={"verify_tls": False, "password": "ny-adgangskode-2"})   # med ny adgangskode bevares den nye
    assert r.json()["has_password"] is True and "password_cleared" not in r.json()
    t = _target(api, name="Web", method="https", url="https://backup.example.com/up", http_auth="bearer", keep=0, path="")
    r = api.patch(f"/api/backup/targets/{t['id']}", json={"verify_tls": False})
    assert r.json()["has_password"] is False and r.json()["password_cleared"] is True


# ------------------------------------------------------------------------------------------------ SMTP og webhook

@pytest.fixture
def notifier(tmp_path):
    return NotificationService(tmp_path, SecretStore(tmp_path / "secrets.json"), instance="t")


def _smtp(svc):
    svc.update({"email": {"provider": "smtp", "host": "smtp.laces.dk", "port": 587, "security": "starttls", "password": "smtp-hemmelig-1",
                          "sender": "s@laces.dk", "recipients": ["j@laces.dk"]}})
    assert svc.secrets.has_secret("notifications", "smtp_password")


def test_smtp_password_is_deleted_when_the_host_changes(notifier, caplog):
    _smtp(notifier)
    with caplog.at_level("WARNING"):
        r = notifier.update({"email": {"host": "smtp.andet.dk"}})
    assert r["secrets_cleared"] == ["smtp_password"] and "smtp_password (slettet: ny adresse)" in r["secrets_changed"]
    assert r["public"]["config"]["email"]["has_password"] is False
    assert not notifier.secrets.has_secret("notifications", "smtp_password")
    assert "smtp-hemmelig-1" not in caplog.text


def test_smtp_password_is_kept_for_same_host_other_fields_or_a_new_password(notifier):
    _smtp(notifier)
    for email in ({"host": "SMTP.laces.dk"}, {"port": 465, "security": "ssl"}, {"sender": "x@laces.dk"}, {"host": "smtp.laces.dk"}):
        r = notifier.update({"email": email})
        assert r["secrets_cleared"] == [] and r["public"]["config"]["email"]["has_password"] is True, email
    r = notifier.update({"email": {"host": "smtp.andet.dk", "password": "ny-smtp-2"}})
    assert r["secrets_cleared"] == [] and notifier.secrets.get_secret("notifications", "smtp_password") == "ny-smtp-2"


def test_webhook_token_is_deleted_when_the_url_host_changes(notifier):
    notifier.update({"webhook": {"url": "https://hooks.example.test/a", "token": "token-0123456789"}})
    r = notifier.update({"webhook": {"url": "https://hooks.example.test/en/anden/sti"}})              # samme vært: token bevares
    assert r["secrets_cleared"] == [] and r["public"]["config"]["webhook"]["has_token"] is True
    r = notifier.update({"webhook": {"url": "https://evil.example.test/a"}})
    assert r["secrets_cleared"] == ["webhook_token"] and r["public"]["config"]["webhook"]["has_token"] is False
    assert r["public"]["config"]["webhook"]["has_url"] is True
    notifier.update({"webhook": {"token": "token-0123456789"}})
    r = notifier.update({"webhook": {"url": "http://evil.example.test/a"}})                            # nyt skema = ny modpart
    assert r["secrets_cleared"] == ["webhook_token"]
    r = notifier.update({"webhook": {"url": "https://tredje.example.test/a", "token": "nyt-token-0123456"}})   # ny værdi i samme kald
    assert r["secrets_cleared"] == [] and notifier.secrets.get_secret("notifications", "webhook_token") == "nyt-token-0123456"


def test_invalid_update_deletes_nothing(notifier):
    _smtp(notifier)
    with pytest.raises(ServiceError):
        notifier.update({"email": {"host": "smtp.andet.dk", "security": "ingen-sikkerhed"}})
    assert notifier.secrets.has_secret("notifications", "smtp_password")


def test_notifications_api_reports_cleared_secrets(api):
    body = {"email": {"provider": "smtp", "host": "smtp.laces.dk", "port": 587, "security": "starttls", "password": "smtp-hemmelig-1",
                      "sender": "s@laces.dk", "recipients": ["j@laces.dk"]}}
    assert api.put("/api/system/notifications", json=body).status_code == 200
    r = api.put("/api/system/notifications", json={"email": {"host": "smtp.andet.dk"}})
    assert r.status_code == 200 and r.json()["secrets_cleared"] == ["smtp_password"]
    assert "smtp-hemmelig-1" not in r.text
    assert "smtp_password (slettet: ny adresse)" in _audit(api, "system.notifications.config")[0]["detail"]["secrets"]
    assert "secrets_cleared" not in api.put("/api/system/notifications", json={"on_clear": False}).json()


# ------------------------------------------------------------------------------------------------ restore

def test_restore_deletes_passwords_of_plcs_with_a_different_counterparty(tmp_path):
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0)
    with TestClient(create_app(settings)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        for key, url in (("flyttet", "http://127.0.0.1:1"), ("samme", "http://127.0.0.1:2"), ("ny_port", "http://127.0.0.1:3")):
            assert c.post("/api/plcs", json={"key": key, "base_url": url, "username": "s", "password": PLC_PW, "sse_enabled": False}).status_code == 201
        backup = c.get("/api/backup").json()
        for p in backup["plcs"]:
            if p["key"] == "flyttet":
                p["base_url"] = "http://10.99.99.99:1"
            if p["key"] == "ny_port":
                p["base_url"] = "http://127.0.0.1:3/"          # samme modpart (skråstreg ignoreres)
        r = c.post("/api/backup/restore", json=backup)
        assert r.status_code == 200, r.text
        result = r.json()
        assert result["passwords_cleared"] == 1
        secrets = c.app.state.secrets
        assert not secrets.has_plc_password("flyttet")
        assert secrets.get_plc_password("samme") == PLC_PW and secrets.get_plc_password("ny_port") == PLC_PW
        assert result["missing_passwords"] == ["flyttet"]
        assert PLC_PW not in r.text


def test_restore_deletes_the_password_when_the_backup_turns_off_certificate_checks(tmp_path):
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0)
    with TestClient(create_app(settings)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        for key, url in (("svagere", "https://127.0.0.1:1"), ("uaendret", "https://127.0.0.1:2"), ("http", "http://127.0.0.1:3")):
            assert c.post("/api/plcs", json={"key": key, "base_url": url, "username": "s", "password": PLC_PW, "sse_enabled": False,
                                             "verify_tls": True}).status_code == 201
        backup = c.get("/api/backup").json()
        for p in backup["plcs"]:
            if p["key"] in ("svagere", "http"):
                p["verify_tls"] = False                       # http: feltet har ingen betydning → adgangskoden bevares
        r = c.post("/api/backup/restore", json=backup)
        assert r.status_code == 200, r.text
        assert r.json()["passwords_cleared"] == 1
        secrets = c.app.state.secrets
        assert not secrets.has_plc_password("svagere")
        assert secrets.get_plc_password("uaendret") == PLC_PW and secrets.get_plc_password("http") == PLC_PW
