"""DRI-2: katastrofekopi (scada-db-*.db.gz) — indhold, backupmål (send_db), Status-advarsel og gendannelse med scada-tool."""

from __future__ import annotations

import gzip
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from app import tool
from app.services import backup as backup_mod
from app.services import backup_targets as bt
from app.services.auth import hash_password
from app.services.backup import BackupService
from app.services.backup_targets import BackupScheduler, OWN_FILE, validate_target
from app.services.errors import ServiceError
from app.services.health import BACKUP_GRACE_S, HealthService, assess
from app.services.metrics import render
from app.storage.db import SCHEMA_VERSION, Database
from app.storage.secrets import SecretStore
from tests.test_backup_targets import FakeBackup, FakeRemote
from tests.test_tool import env, make_db  # noqa: F401
from tests.test_updates import api  # noqa: F401

MB = 1024 * 1024


def _svc(api) -> BackupService:
    return api.app.state.backup_service


def _open_copy(path: Path, tmp_path: Path) -> sqlite3.Connection:
    raw = tmp_path / f"{path.name}.open.db"
    raw.write_bytes(gzip.decompress(path.read_bytes()))
    return sqlite3.connect(raw)


# ------------------------------------------------------------------ kopiens indhold

def test_katastrofekopien_har_brugere_men_ingen_sessioner_og_er_privat(api, tmp_path):
    api.post("/api/users", json={"username": "operatoer", "role": "operator", "password": "Operatoer-pw-12"})
    live = _svc(api).db
    assert live._query("SELECT COUNT(*) AS n FROM sessions")[0]["n"] >= 1          # admin er logget ind
    name = _svc(api).save_dr_copy()
    path = _svc(api).backup_dir / name
    assert name.startswith("scada-db-") and name.endswith(".db.gz") and path.read_bytes()[:2] == b"\x1f\x8b"
    con = _open_copy(path, tmp_path)
    try:
        assert {r[0] for r in con.execute("SELECT username FROM users")} == {"admin", "operatoer"}
        assert con.execute("SELECT password_hash FROM users WHERE username = 'operatoer'").fetchone()[0].startswith(("scrypt", "$"))
        assert con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM audit").fetchone()[0] >= 1
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(SCHEMA_VERSION)
    finally:
        con.close()
    assert live._query("SELECT COUNT(*) AS n FROM sessions")[0]["n"] >= 1          # den kørende database er urørt
    assert api.get("/api/auth/me").status_code == 200
    assert not [p for p in path.parent.iterdir() if p.name.endswith((".tmp", ".tmp-db"))]    # ingen halve filer
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    assert b"secrets" not in gzip.decompress(path.read_bytes())[:200]


def test_kopien_ligger_paa_listen_kan_hentes_og_staar_ikke_som_auto(api):
    name = _svc(api).save_dr_copy()
    listed = {f["name"]: f for f in api.get("/api/backup/files").json()}
    assert listed[name]["kind"].startswith("katastrofekopi")
    r = api.get(f"/api/backup/files/{name}")
    assert r.status_code == 200 and r.headers["content-type"] == "application/gzip"
    assert _svc(api).dr_copy_status()["count"] == 1 and _svc(api).dr_copy_status()["bytes"] == len(r.content)
    assert api.get("/api/backup/files/scada-db-20200101-000000.db.gz").status_code == 404      # mønstret findes, filen ikke
    assert api.get("/api/backup/files/scada-db-x.db.gz").status_code == 400


def test_kopien_er_konsistent_under_samtidige_skrivninger(api, tmp_path):
    stop = threading.Event()
    audit = api.app.state.audit_service

    def writer() -> None:
        while not stop.is_set():
            audit.record("system", "", "test.skriv", "x", {"n": 1})

    t = threading.Thread(target=writer)
    t.start()
    try:
        paths = []
        for _ in range(3):
            svc = _svc(api)
            name = svc.save_dr_copy()
            paths.append(svc.backup_dir / name)
            time.sleep(1.05)                                   # filnavnet har sekundopløsning
    finally:
        stop.set()
        t.join()
    counts = []
    for p in paths:
        con = _open_copy(p, tmp_path)
        try:
            assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            counts.append(con.execute("SELECT COUNT(*) FROM audit").fetchone()[0])
        finally:
            con.close()
    assert counts == sorted(counts) and counts[-1] > counts[0]


def test_oprydning_beholder_de_nyeste_og_roerer_ikke_andre_filer(api):
    svc = _svc(api)
    svc.keep = 2
    for stamp in ("20200101-000001", "20200101-000002", "20200101-000003"):
        (svc.backup_dir / f"scada-db-{stamp}.db.gz").write_bytes(gzip.compress(b"x"))
    other = svc.backup_dir / "scada-auto-20200101-000001.json.gz"
    other.write_bytes(gzip.compress(b"{}"))
    new = svc.save_dr_copy()
    names = sorted(p.name for p in svc.backup_dir.glob("scada-db-*"))
    assert names == ["scada-db-20200101-000003.db.gz", new] and other.exists()


def test_for_lidt_plads_giver_507_og_status_men_ingen_fil(api, monkeypatch):
    monkeypatch.setattr(backup_mod, "_disk_free", lambda path: 10 * MB)
    with pytest.raises(ServiceError) as exc:
        _svc(api).save_dr_copy()
    assert exc.value.status == 507 and "katastrofekopien" in exc.value.message
    assert "db.auto" in _svc(api).space_status()
    assert list(_svc(api).backup_dir.glob("scada-db-*")) == []


def test_en_beskadiget_kopi_afvises_og_efterlader_ingenting(api, monkeypatch):
    def bad(src, raw, clean):
        raise ServiceError(500, "Katastrofekopien er beskadiget (integrity_check: x)")

    monkeypatch.setattr(BackupService, "_make_clean_copy", staticmethod(bad))
    with pytest.raises(ServiceError):
        _svc(api).save_dr_copy()
    assert list(_svc(api).backup_dir.iterdir()) == []


def test_status_og_metrics_viser_kopiens_alder_og_stoerrelse(api):
    assert HealthService._backup(api.app.state)["dr_age_s"] is None
    _svc(api).save_dr_copy()
    b = HealthService._backup(api.app.state)
    assert b["dr_count"] == 1 and b["dr_age_s"] is not None and b["dr_bytes"] > 0
    text = render({"backup": b, "backup_dr": {"targets": 1, "age_s": 5, "interval_h": 24}})
    assert "scada_last_dr_copy_age_seconds" in text and "scada_last_dr_copy_bytes" in text and "scada_dr_backup_targets 1" in text


# ------------------------------------------------------------------ backupmål

def test_send_db_er_valgfri_standard_falsk_og_kraever_mindst_en_slags():
    t = validate_target({"name": "NAS", "method": "sftp", "host": "nas.local", "username": "u"})
    assert t["send_db"] is False
    assert validate_target({"name": "NAS", "method": "sftp", "host": "h", "username": "u", "send_db": True})["send_db"] is True
    only_db = validate_target({"name": "NAS", "method": "sftp", "host": "h", "username": "u",
                               "send_config": False, "send_trends": False, "send_db": True})
    assert only_db["send_db"] is True
    for bad in ({"send_config": False, "send_trends": False, "send_db": False}, {"send_db": "ja"}, {"send_db": 1}):
        with pytest.raises(ServiceError):
            validate_target({"name": "NAS", "method": "sftp", "host": "h", "username": "u", **bad})
    legacy = {"id": "ab", "name": "Gammel", "method": "sftp", "host": "h", "port": 22, "path": "", "username": "u", "url": "", "share": "",
              "export": "", "auth": "password", "verify_tls": True, "send_config": True, "send_trends": True, "keep": 7,
              "http_auth": "none", "enabled": True, "host_key": None}          # oprettet før DRI-2: ingen send_db
    assert validate_target({"keep": 3}, legacy)["send_db"] is False


def test_katastrofekopiens_filnavn_hoerer_til_vores_egne_filer():
    assert OWN_FILE.match("scada-db-20261203-020000.db.gz")
    assert not OWN_FILE.match("scada-db-20261203-020000.db") and not OWN_FILE.match("scada-db-20261203-020000.db.gz.part")


@pytest.fixture
def sched(tmp_path, monkeypatch):
    monkeypatch.setattr(bt, "RETRY_DELAYS_S", (0.0, 0.0))
    FakeRemote.store, FakeRemote.fail = {}, None
    s = BackupScheduler(tmp_path, SecretStore(tmp_path / "secrets.json"), FakeBackup(tmp_path), config_dir=tmp_path / "config")
    s.transport_factory = lambda t, seen=None: FakeRemote(t, s._secret(t["id"]))
    return s


def _target(s, **kw):
    return s.create({"name": kw.pop("name", "NAS"), "method": "sftp", "host": "nas.local", "username": "backup", "password": "Hemmelig-123", **kw})


@pytest.mark.anyio
async def test_kopien_sendes_kun_til_maal_med_send_db_og_ryddes_for_sig(sched):
    _target(sched, name="Uden")
    _target(sched, name="Med", send_db=True, keep=2)
    for i in range(1, 4):
        r = await sched.run_once()
        assert r["result"] == "ok" and f"scada-db-20261104-1200{i:02d}.db.gz" in r["files"]
    # begge mål deler FakeRemote.store: tjek via sendelisten pr. mål i stedet
    t_without = next(t for t in sched.targets() if t["name"] == "Uden")
    t_with = next(t for t in sched.targets() if t["name"] == "Med")
    assert sched.last_db_success.get(t_with["id"]) and t_without["id"] not in sched.last_db_success
    assert sched.results[t_with["id"]]["files"] != sched.results[t_without["id"]]["files"]
    assert any(n.startswith("scada-db-") for n in sched.results[t_with["id"]]["files"])
    assert not any(n.startswith("scada-db-") for n in sched.results[t_without["id"]]["files"])
    assert sorted(n for n in FakeRemote.store if n.startswith("scada-db-")) == ["scada-db-20261104-120002.db.gz", "scada-db-20261104-120003.db.gz"]


def test_et_maal_oprettet_foer_dri2_oplyser_send_db_falsk(sched):
    t = _target(sched)
    stored = [{k: v for k, v in x.items() if k != "send_db"} for x in sched.targets()]
    sched._save_targets(stored)
    assert "send_db" not in sched.targets()[0]
    assert sched.list_public()[0]["send_db"] is False and t["send_db"] is False


@pytest.mark.anyio
async def test_en_fejlet_katastrofekopi_stopper_ikke_de_andre_filer(sched):
    _target(sched, send_db=True)

    def boom():
        raise OSError("disken er fuld")

    sched.backup.save_dr_copy = boom
    r = await sched.run_once()
    assert r["result"] == "error" and "Katastrofekopi" in r["local_error"]
    assert any(n.startswith("scada-auto-") for n in FakeRemote.store)         # konfigurationen blev stadig sendt


@pytest.mark.anyio
async def test_dr_status_taeller_fra_aktiveringen_og_fra_sidste_afsendelse(sched):
    _target(sched, name="Uden")
    assert sched.dr_status()["targets"] == 0 and sched.dr_status()["age_s"] is None
    t = _target(sched, name="Med", send_db=True)
    _target(sched, name="Slukket", send_db=True, enabled=False)
    since = sched._get(t["id"])["send_db_since"]
    assert since >= sched.started
    st = sched.dr_status(since + 3 * 3600)
    assert st["targets"] == 1 and st["age_s"] == 3 * 3600 and st["interval_h"] == 24.0     # aldrig sendt: fra aktiveringen
    await sched.run_once()
    assert sched.dr_status(sched.last_db_success[t["id"]] + 60)["age_s"] == 60
    assert sched.metrics()["last_db_success"] == {"Med": sched.last_db_success[t["id"]]}


def test_et_gammelt_maal_der_faar_katastrofekopi_taeller_fra_nu_ikke_fra_serverstart(sched):
    t = _target(sched)
    assert "send_db_since" not in sched._get(t["id"])
    sched.started -= 10 * 86400                                              # serveren har kørt længe
    sched.update(t["id"], {"send_db": True})
    since = sched._get(t["id"])["send_db_since"]
    assert abs(since - time.time()) < 5
    assert sched.dr_status(since + 60)["age_s"] == 60
    sched.update(t["id"], {"keep": 3})                                       # en anden ændring nulstiller ikke tiden
    assert sched._get(t["id"])["send_db_since"] == since
    sched.update(t["id"], {"enabled": False})
    sched.update(t["id"], {"enabled": True})                                 # genaktiveret: tæller forfra
    assert sched._get(t["id"])["send_db_since"] >= since


@pytest.mark.anyio
async def test_seneste_afsendelse_gemmes_og_overlever_genstart_og_last_run_bevares(sched, tmp_path):
    t = _target(sched, send_db=True)
    await sched.run_once()
    ok_at = sched.last_db_success[t["id"]]
    state = sched._section(bt.STATE_SECTION)
    assert state["last_db_success"] == {t["id"]: ok_at} and state["last_run"] > time.time() - 10       # begge felter ligger i samme afsnit
    again = BackupScheduler(tmp_path, SecretStore(tmp_path / "secrets.json"), FakeBackup(tmp_path / "andet"), config_dir=tmp_path / "config")
    assert again.last_db_success == {t["id"]: ok_at}
    assert again.dr_status(ok_at + 100)["age_s"] == 100                      # efter en genstart regnes fra den gemte afsendelse
    sched.delete(t["id"])
    assert sched._section(bt.STATE_SECTION)["last_db_success"] == {}


# ------------------------------------------------------------------ Status-advarslen

def _dr_codes(dr, uptime=BACKUP_GRACE_S + 1):
    problems = assess({"uptime_s": uptime, "backup_dr": dr, "plcs": [], "alarms": {}})["problems"]
    return [p for p in problems if p["code"] == "dr_backup"]


def test_advarsel_naar_ingen_destination_sender_katastrofekopien():
    [p] = _dr_codes({"interval_h": 24.0, "targets": 0, "age_s": None})
    assert p["level"] == "warn" and "System › Backup" in p["message"] and "brugerne" in p["message"]


def test_advarsel_naar_kopien_ikke_er_sendt_i_to_intervaller():
    assert _dr_codes({"interval_h": 24.0, "targets": 1, "age_s": 47 * 3600}) == []
    [p] = _dr_codes({"interval_h": 24.0, "targets": 1, "age_s": 49 * 3600})
    assert "49 timer" in p["message"] and p["level"] == "warn"


def test_ingen_advarsel_uden_tidsplan_foer_respitten_eller_uden_data():
    assert _dr_codes({"interval_h": 0.0, "targets": 0, "age_s": None}) == []
    assert _dr_codes({"interval_h": 24.0, "targets": 0, "age_s": None}, uptime=60) == []
    assert _dr_codes(None) == []


def test_advarslen_bliver_ikke_en_driftsalarm():
    from app.services.health_alarms import NO_ALARM_CODES
    assert "dr_backup" in NO_ALARM_CODES


# ------------------------------------------------------------------ scada-tool backup restore FIL.db.gz

def _dr_file(env, name="scada-db-20261203-020000.db.gz", mutate=None) -> Path:
    """En katastrofekopi af den database, der er i data-mappen (samme kode som tjenesten bruger)."""
    src = env / "data" / "scada.db"
    raw, clean = env / "raw.tmp-db", env / "clean.tmp-db"
    BackupService._make_clean_copy(src, raw, clean)
    raw.unlink()
    if mutate:
        con = sqlite3.connect(clean)
        mutate(con)
        con.commit()
        con.close()
    out = env / name
    out.write_bytes(gzip.compress(clean.read_bytes()))
    clean.unlink()
    return out


def _fake_service(monkeypatch):
    monkeypatch.setattr(tool, "run", lambda cmd, timeout=30: (0, ""))
    monkeypatch.setattr(tool, "wait_health", lambda port, seconds, want=None: True)


def test_restore_af_db_gz_giver_brugerne_tilbage_men_ingen_sessioner(env, monkeypatch, capsys):
    db = make_db(env)
    db.insert_user("senere", {"password_hash": hash_password("Hemmelig-12345"), "role": "operator"})
    db.insert_session("tokenhash", "admin", time.time() + 3600, "127.0.0.1")
    made = _dr_file(env)                                   # (kopien er lavet med både brugeren "senere" og en session)
    db._execute("DELETE FROM users WHERE username = 'senere'")
    db.close()
    _fake_service(monkeypatch)
    assert tool.main(["--yes", "backup", "restore", str(made)]) == 0
    out = capsys.readouterr().out
    assert "secrets.json" in out and "Gendannet" in out
    restored = Database(env / "data" / "scada.db")
    assert {u["username"] for u in restored.list_users()} == {"admin", "senere"}
    assert restored._query("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == 0
    assert list((env / "data" / "backups").glob("scada-before-restore-*.db"))             # den gamle gemt først
    assert not list((env / "data").glob("*.restore.tmp"))


def test_restore_afviser_nyere_skema_og_roerer_ikke_databasen(env, monkeypatch, capsys):
    db = make_db(env)
    made = _dr_file(env, mutate=lambda con: con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),)))
    db.insert_user("senere", {"password_hash": hash_password("Hemmelig-12345"), "role": "operator"})
    db.close()
    _fake_service(monkeypatch)
    assert tool.main(["--yes", "backup", "restore", str(made)]) == 1
    assert "NYERE" in capsys.readouterr().out
    assert {u["username"] for u in Database(env / "data" / "scada.db").list_users()} == {"admin", "senere"}
    assert not list((env / "data").glob("*.restore.tmp"))


def test_restore_afviser_ugyldige_filer(env, monkeypatch, capsys):
    db = make_db(env)
    good = _dr_file(env)
    db.close()
    _fake_service(monkeypatch)
    not_gz = env / "scada-db-x.db.gz"
    not_gz.write_bytes(b"det her er ikke gzip")
    cut = env / "scada-db-cut.db.gz"
    cut.write_bytes(good.read_bytes()[:200])
    junk = env / "scada-db-junk.db.gz"
    junk.write_bytes(gzip.compress(b"SQLite format 3\x00" + b"\x00" * 100))
    foreign = env / "scada-db-foreign.db.gz"
    con = sqlite3.connect(env / "foreign.db")
    con.execute("CREATE TABLE t (x)")
    con.commit()
    con.close()
    foreign.write_bytes(gzip.compress((env / "foreign.db").read_bytes()))
    for bad in (not_gz, cut, junk, foreign, env / "findes-ikke.db.gz"):
        assert tool.main(["--yes", "backup", "restore", str(bad)]) == 1, bad.name
        assert not list((env / "data").glob("*.restore.tmp")), bad.name
    out = capsys.readouterr().out
    assert "gyldig .gz" in out and "ikke en SCADA-database" in out
    assert {u["username"] for u in Database(env / "data" / "scada.db").list_users()} == {"admin"}


def test_restore_afviser_komprimeringsbombe(env, monkeypatch, capsys):
    db = make_db(env)
    made = _dr_file(env)
    db.close()
    _fake_service(monkeypatch)
    monkeypatch.setattr(tool._GzipDbReader, "MAX_UNPACKED", 4096)
    assert tool.main(["--yes", "backup", "restore", str(made)]) == 1
    assert "for stor udpakket" in capsys.readouterr().out
    assert not list((env / "data").glob("*.restore.tmp"))


def test_restore_af_db_afviser_ogsaa_nyere_skema(env, monkeypatch, capsys):
    db = make_db(env)
    db.close()
    plain = env / "gammel.db"
    plain.write_bytes((env / "data" / "scada.db").read_bytes())
    con = sqlite3.connect(plain)
    con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 5),))
    con.commit()
    con.close()
    _fake_service(monkeypatch)
    assert tool.main(["--yes", "backup", "restore", str(plain)]) == 1
    assert "NYERE" in capsys.readouterr().out


def test_web_gendannelse_afviser_en_katastrofekopi_med_en_vejledning(api):
    name = _svc(api).save_dr_copy()
    gz = (_svc(api).backup_dir / name).read_bytes()
    for body in (gz, gzip.decompress(gz)):
        r = api.post("/api/backup/restore", content=body)
        assert r.status_code == 400 and "scada-tool backup restore" in r.json()["error"]


def test_hentning_af_en_backup_staar_i_auditloggen(api):
    name = _svc(api).save_dr_copy()
    assert api.get(f"/api/backup/files/{name}").status_code == 200
    rows = api.app.state.audit_service.db._query("SELECT * FROM audit WHERE action = 'backup.download'")
    assert len(rows) == 1 and rows[0]["target"] == name and '"dr"' in rows[0]["detail"] and rows[0]["username"] == "admin"


def test_web_gendannelse_skelner_trend_historik_fra_katastrofekopi(api, tmp_path):
    import sqlite3 as sq
    p = tmp_path / "t.db"
    con = sq.connect(p)
    con.execute("CREATE TABLE trend_tags (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute("CREATE TABLE samples (tag_id INTEGER, ts REAL, value REAL)")
    con.commit()
    con.close()
    for body in (gzip.compress(p.read_bytes()), p.read_bytes()):
        r = api.post("/api/backup/restore", content=body)
        assert r.status_code == 400 and "trend-historik" in r.json()["error"] and "scada-tool" not in r.json()["error"]


def test_restore_afviser_triggere_views_og_virtuelle_tabeller(env, monkeypatch, capsys):
    db = make_db(env)
    db.close()
    _fake_service(monkeypatch)
    for ddl in ("CREATE TRIGGER evil AFTER INSERT ON audit BEGIN DELETE FROM users; END",
                "CREATE VIEW v_users AS SELECT username FROM users",
                "CREATE VIRTUAL TABLE ft USING fts5(x)"):
        def mutate(con, ddl=ddl):
            try:
                con.execute(ddl)
            except sqlite3.OperationalError:
                pytest.skip("SQLite uden fts5")
        made = _dr_file(env, mutate=mutate)
        assert tool.main(["--yes", "backup", "restore", str(made)]) == 1, ddl
        assert "findes ikke i SCADA's skema" in capsys.readouterr().out
        assert {u["username"] for u in Database(env / "data" / "scada.db").list_users()} == {"admin"}
        assert not list((env / "data").glob("*.restore.tmp"))


def test_restore_sletter_engangsadgangskoden_og_giver_0600(env, monkeypatch, capsys):
    db = make_db(env)
    made = _dr_file(env)
    db.close()
    data = env / "data"
    (data / "initial-admin-password.txt").write_text("engangs\n", encoding="utf-8")
    _fake_service(monkeypatch)
    assert tool.main(["--yes", "backup", "restore", str(made)]) == 0
    assert not (data / "initial-admin-password.txt").exists()
    assert "initial-admin-password.txt" in capsys.readouterr().out
    if os.name != "nt":
        assert (data / "scada.db").stat().st_mode & 0o777 == 0o600
    assert {u["username"] for u in Database(data / "scada.db").list_users()} == {"admin"}


def test_restore_af_db_roerer_ikke_engangsadgangskoden(env, monkeypatch):
    db = make_db(env)
    db.close()
    plain = env / "kopi.db"
    plain.write_bytes((env / "data" / "scada.db").read_bytes())
    (env / "data" / "initial-admin-password.txt").write_text("engangs\n", encoding="utf-8")
    _fake_service(monkeypatch)
    assert tool.main(["--yes", "backup", "restore", str(plain)]) == 0
    assert (env / "data" / "initial-admin-password.txt").exists()


def test_swap_db_fjerner_wal_shm_og_journalrester_og_bruger_den_stagede_kopi(env):
    data = env / "data"
    data.mkdir(exist_ok=True)

    class S:
        data_dir = data
        db_path = data / "scada.db"

    for name, content in (("scada.db", b"gammel"), ("scada.db-wal", b"w"), ("scada.db-shm", b"s"), ("scada.db-journal", b"j"),
                          ("scada.db.restore.tmp", b"ny")):
        (data / name).write_bytes(content)
    tool._swap_db(S, "scada.db.restore.tmp")
    assert (data / "scada.db").read_bytes() == b"ny"
    assert sorted(p.name for p in data.iterdir()) == ["scada.db", "updates"]
