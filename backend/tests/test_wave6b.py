"""Bølge 6b: sikkerhedssmåting og secrets — SIK-9 (CSV-formelværn), SIK-11 (småting), DRI-7 (secrets.json holdbarhed)."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.csvsafe import cell
from app.main import create_app
from app.services.health import assess
from app.storage.secrets import SecretStore
from app.storage.trends_db import TrendDatabase
from tests.test_health import _data

ADMIN_PW = "test-admin-pw-1"


@pytest.fixture
def api(tmp_path):
    settings = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0, start_runtimes=False)
    with TestClient(create_app(settings)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        yield c


# ------------------------------------------------------------------------------------------------ SIK-9
def test_cell_neutralises_formulas_but_not_numbers():
    for text in ("=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx", "\nx"):
        assert cell(text) == "'" + text
    assert cell("Normal") == "Normal" and cell("") == "" and cell(-5.5) == -5.5 and cell(0) == 0 and cell(None) is None


def test_trend_export_neutralises_tag_names(api):
    api.app.state.trend_db.insert_many([("=HYPERLINK(1)", 1_000_000.0, 1.5)])
    r = api.get("/api/trends/export", params={"tags": "=HYPERLINK(1)", "start": 999_999, "end": 1_000_001})
    assert r.status_code == 200
    assert ";'=HYPERLINK(1);1,5" in r.text


def test_energy_export_neutralises_headers(api):
    api.post("/api/plcs", json={"key": "p1", "name": "P1", "base_url": "http://127.0.0.1:1", "username": "u", "password": "p"})
    tag = {"source": "p1:hr:1", "plc": "p1", "description": "=cmd|' /C calc'!A0", "unit": "kWh", "scale": 1.0, "offset": 0.0,
           "writable": False, "confirm_write": False, "energy": True, "trend": True}
    api.app.state.manager.db.insert_tag("E1", tag)
    r = api.get("/api/energy/export", params={"tags": "E1", "period": "day"})
    assert r.status_code == 200, r.text
    header = r.text.lstrip("﻿").splitlines()[0].split(";")
    assert header[2].startswith("'=cmd") and header[2].endswith("(kWh)")


# ------------------------------------------------------------------------------------------------ SIK-11
def test_api_docs_are_off_by_default_and_on_with_the_flag(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0, start_runtimes=False)
    assert s.api_docs is False
    with TestClient(create_app(s)) as c:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(path).status_code == 404, path
        assert c.get("/api/v1/integration/openapi.json").status_code == 200       # integrationens egen beskrivelse er uændret
    monkeypatch.setenv("SCADA_API_DOCS", "1")
    s2 = Settings(data_dir=tmp_path, frontend_dir=tmp_path / "nope", admin_password=ADMIN_PW, backup_hours=0, start_runtimes=False)
    with TestClient(create_app(s2)) as c:
        assert c.get("/openapi.json").status_code == 200


def test_trend_views_are_filtered_by_the_users_scope(api):
    view = {"name": "Blandet", "tags": ["Egen", "Fremmed"], "assign": {"Egen": 1, "Fremmed": 2}, "range": "1h"}
    only_foreign = {"name": "Kun fremmed", "tags": ["Fremmed"], "assign": {}, "range": "1h"}
    assert api.post("/api/trends/views", json=view).status_code == 200
    assert api.post("/api/trends/views", json=only_foreign).status_code == 200
    assert len(api.get("/api/trends/views").json()) == 2                       # admin: alt
    scope = api.app.state.scope_service
    real = scope.visible_tags
    scope.visible_tags = lambda user: {"Egen"}                                  # type: ignore[method-assign]
    try:
        got = api.get("/api/trends/views").json()
    finally:
        scope.visible_tags = real                                               # type: ignore[method-assign]
    assert got == [{"name": "Blandet", "tags": ["Egen"], "assign": {"Egen": 1}, "range": "1h"}]


def test_server_generates_the_api_key(api):
    r = api.post("/api/system/integration/keys", json={"name": "auto", "scope": {"all": True}})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    import re
    assert re.fullmatch(r"hv_[A-Za-z0-9_-]{43}", key)
    assert key not in api.get("/api/system/integration/keys").text             # vises kun i oprettelsessvaret
    assert key not in api.get("/api/audit?limit=50").text
    other = api.post("/api/system/integration/keys", json={"name": "auto2", "scope": {"all": True}}).json()["key"]
    assert other != key
    bad = api.post("/api/system/integration/keys", json={"name": "dårlig", "key": "hv_for-kort", "scope": {"all": True}})
    assert bad.status_code == 422                                               # klienten kan ikke vælge nøglen
    ok = api.get("/api/v1/integration/info", headers={"Authorization": f"Bearer {key}"})
    assert ok.status_code == 200


def test_trend_merge_does_not_trust_the_uploaded_schema(tmp_path):
    db = TrendDatabase(tmp_path / "t.db")
    assert db._conn.execute("PRAGMA trusted_schema").fetchone()[0] == 0
    src = tmp_path / "up.db"
    con = sqlite3.connect(src)
    con.executescript("CREATE TABLE trend_tags(id INTEGER PRIMARY KEY, name TEXT UNIQUE);"
                      "CREATE TABLE samples(tag_id INTEGER, ts REAL, value REAL, PRIMARY KEY(tag_id, ts));"
                      "INSERT INTO trend_tags VALUES (1,'A'); INSERT INTO samples VALUES (1, 10.0, 2.0);")
    con.commit()
    con.close()
    assert db.merge_from(src)["samples_added"] == 1
    assert db._conn.execute("PRAGMA trusted_schema").fetchone()[0] == 0
    db.close()


# ------------------------------------------------------------------------------------------------ DRI-7
def _store(tmp_path):
    return SecretStore(tmp_path / "secrets.json")


def test_save_keeps_the_previous_good_version_as_bak(tmp_path):
    s = _store(tmp_path)
    s.set_plc_password("p1", "ét")
    s.set_plc_password("p2", "to")
    bak = json.loads((tmp_path / "secrets.json.bak").read_text(encoding="utf-8"))
    assert bak == {"plc_passwords": {"p1": "ét"}}
    assert s.status() is None and not list(tmp_path.glob(".*.tmp"))


def test_corrupt_file_is_restored_from_bak_and_the_corrupt_copy_is_kept(tmp_path, caplog):
    s = _store(tmp_path)
    s.set_plc_password("p1", "ét")
    s.set_plc_password("p2", "to")                                  # .bak = kun p1
    (tmp_path / "secrets.json").write_text("{halv", encoding="utf-8")
    with caplog.at_level("WARNING"):
        assert s.get_plc_password("p1") == "ét"
    st = s.status()
    assert st and st["kind"] == "restored"
    kept = list(tmp_path.glob("secrets.json.corrupt-*"))
    assert [k.read_text(encoding="utf-8") for k in kept] == ["{halv"] and kept[0].name == st["quarantine"]
    assert json.loads((tmp_path / "secrets.json").read_text(encoding="utf-8")) == {"plc_passwords": {"p1": "ét"}}
    assert "ét" not in caplog.text and "halv" not in caplog.text
    assert "secrets_restored" in {p["code"] for p in assess(_data(secrets=st))["problems"]}


@pytest.mark.parametrize("junk", ["{halv", "", "[1, 2]", '"tekst"'])
def test_corrupt_file_without_a_usable_bak_starts_empty_with_an_error(tmp_path, junk):
    (tmp_path / "secrets.json").write_text(junk, encoding="utf-8")
    s = _store(tmp_path)                                            # opdages allerede ved opstart
    assert s.status()["kind"] == "corrupt"
    assert s.get_plc_password("p1") is None and not s.has_secret("a", "b")
    assert [k.read_text(encoding="utf-8") for k in tmp_path.glob("secrets.json.corrupt-*")] == [junk]
    s.set_plc_password("p1", "ny")                                  # SCADA kan gemme igen, uden at den ødelagte kopi røres
    assert s.get_plc_password("p1") == "ny"
    assert len(list(tmp_path.glob("secrets.json.corrupt-*"))) == 1
    probs = assess(_data(secrets=s.status()))["problems"]
    assert any(p["code"] == "secrets_corrupt" and p["level"] == "error" for p in probs)


def test_corrupt_file_and_corrupt_bak(tmp_path):
    (tmp_path / "secrets.json").write_text("{x", encoding="utf-8")
    (tmp_path / "secrets.json.bak").write_text("{y", encoding="utf-8")
    s = _store(tmp_path)
    assert s.status()["kind"] == "corrupt" and s.get_plc_password("p") is None


def test_missing_file_is_not_corruption_and_unreadable_is_not_touched(tmp_path, monkeypatch):
    s = _store(tmp_path)
    assert s.status() is None and s.get_plc_password("p") is None
    s.set_plc_password("p", "x")
    real = type(tmp_path / "x").read_text

    def deny(self, *a, **k):
        if self.name == "secrets.json":
            raise PermissionError("nej")
        return real(self, *a, **k)

    monkeypatch.setattr(type(tmp_path / "x"), "read_text", deny)
    with pytest.raises(RuntimeError):
        s.get_plc_password("p")
    monkeypatch.undo()
    assert s.get_plc_password("p") == "x" and not list(tmp_path.glob("secrets.json.corrupt-*"))


def test_utf8_bom_is_not_corruption(tmp_path):
    (tmp_path / "secrets.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"plc_passwords": {"p1": "ét"}}).encode("utf-8"))
    s = _store(tmp_path)
    assert s.status() is None and s.get_plc_password("p1") == "ét"
    assert not list(tmp_path.glob("secrets.json.corrupt-*"))


def test_a_section_that_is_not_an_object_is_ignored_not_fatal(tmp_path, caplog):
    (tmp_path / "secrets.json").write_text(json.dumps({"plc_passwords": {"p1": "x"}, "ekstra": "tekst", "liste": [1]}), encoding="utf-8")
    with caplog.at_level("WARNING"):
        s = _store(tmp_path)
        assert s.get_plc_password("p1") == "x" and s.get_plc_password("p1") == "x"
    assert s.status() is None and not list(tmp_path.glob("secrets.json.corrupt-*"))
    assert caplog.text.count("ignoreres") == 1                       # én advarsel, ikke én pr. læsning
    s.set_plc_password("p2", "y")
    assert json.loads((tmp_path / "secrets.json").read_text(encoding="utf-8")) == {"plc_passwords": {"p1": "x", "p2": "y"}}


def test_quarantine_copy_is_private_and_exact(tmp_path):
    import os
    import stat
    raw = b"{halv \xff"
    (tmp_path / "secrets.json").write_bytes(raw)
    s = _store(tmp_path)
    (q,) = tmp_path.glob("secrets.json.corrupt-*")
    assert q.read_bytes() == raw
    if os.name == "posix":
        assert stat.S_IMODE(q.stat().st_mode) == 0o600
    assert s.status()["quarantine"] == q.name


def test_unreadable_bak_touches_nothing(tmp_path, monkeypatch):
    (tmp_path / "secrets.json").write_text("{halv", encoding="utf-8")
    (tmp_path / "secrets.json.bak").write_text("{}", encoding="utf-8")
    real = type(tmp_path / "x").read_text

    def deny(self, *a, **k):
        if self.name == "secrets.json.bak":
            raise PermissionError("nej")
        return real(self, *a, **k)

    monkeypatch.setattr(type(tmp_path / "x"), "read_text", deny)
    s = _store(tmp_path)                                            # opstarten melder fejlen i loggen, men kaster ikke
    with pytest.raises(RuntimeError):
        s.get_plc_password("p")
    assert (tmp_path / "secrets.json").read_text(encoding="utf-8") == "{halv"
    assert not list(tmp_path.glob("secrets.json.corrupt-*")) and s.status() is None


def test_status_text_names_the_time_and_that_it_stands_until_restart(tmp_path):
    (tmp_path / "secrets.json").write_text("{halv", encoding="utf-8")
    msg = [p["message"] for p in assess(_data(secrets=_store(tmp_path).status()))["problems"] if p["code"] == "secrets_corrupt"][0]
    assert "blev fundet ødelagt (" in msg and "genstartes" in msg
