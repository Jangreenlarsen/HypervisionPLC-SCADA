"""DRI-3: disk og backup — gzip-backups, pladstjek, oprydning ved opstart, beskæring af tegningsversioner, logthrottle."""

from __future__ import annotations

import gzip
import json
import logging
import os
import time
from pathlib import Path

import pytest

from app.logthrottle import LogThrottle, log_throttle
from app.services import backup as backup_mod
from app.services.backup import read_backup_json
from app.services.drawings import KEEP_VERSIONS
from app.services.errors import ServiceError
from app.services.health import assess
from tests.test_updates import api, enable, make_tar, upload  # noqa: F401

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect id="Tank" width="5" height="5"/>'
       '<text id="Niveau">-</text></svg>')
MB = 1024 * 1024


def _svc(api):
    return api.app.state.backup_service


def _low_disk(monkeypatch, free_mb: int):
    monkeypatch.setattr(backup_mod, "_disk_free", lambda path: free_mb * MB)


def _drawing(api, versions: int = 1) -> str:
    did = api.post("/api/drawings", json={"name": "Hoved", "svg": SVG}).json()["drawing"]["id"]
    for i in range(versions - 1):
        assert api.post(f"/api/drawings/{did}/versions", json={"svg": SVG.replace("-", str(i)), "comment": f"c{i}", "activate": False}).status_code == 201
    return did


# ------------------------------------------------------------------ gzip

def test_nye_backups_er_gzip_og_kan_gendannes(api):
    _drawing(api)
    name = _svc(api).save_to_server("auto", "test")
    path = api.app.state.backup_service.backup_dir / name
    assert name.endswith(".json.gz") and path.read_bytes()[:2] == b"\x1f\x8b"
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]            # ingen halve filer
    data = json.loads(gzip.decompress(path.read_bytes()))
    assert data["format"] == "hypervisionplc-scada-backup"
    r = api.post("/api/backup/restore", content=path.read_bytes(), headers={"content-type": "application/gzip"})
    assert r.status_code == 200, r.text
    assert r.json()["drawings"] == 1


def test_gammel_json_backup_kan_stadig_listes_hentes_og_gendannes(api):
    _drawing(api)
    data = api.get("/api/backup").json()
    old = _svc(api).backup_dir / "scada-auto-20200101-010101.json"
    old.write_text(json.dumps(data), encoding="utf-8")
    listed = {f["name"]: f for f in api.get("/api/backup/files").json()}
    assert listed["scada-auto-20200101-010101.json"]["kind"] == "auto"
    r = api.get("/api/backup/files/scada-auto-20200101-010101.json")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert api.post("/api/backup/restore", content=old.read_bytes()).status_code == 200


def test_beskaering_af_server_backups_taeller_json_og_json_gz_sammen(api):
    svc = _svc(api)
    svc.keep = 2
    for stamp in ("20200101-000001", "20200101-000002"):
        (svc.backup_dir / f"scada-auto-{stamp}.json").write_text("{}", encoding="utf-8")
    (svc.backup_dir / "scada-auto-20200101-000003.json.gz").write_bytes(gzip.compress(b"{}"))
    svc.save_to_server("auto", "test")
    names = sorted(p.name for p in svc.backup_dir.glob("scada-auto-*"))
    assert len(names) == 2 and names[0] == "scada-auto-20200101-000003.json.gz"


def test_destination_beskaerer_ogsaa_json_gz():
    from app.services.backup_targets import OWN_FILE
    assert OWN_FILE.match("scada-auto-20260101-020000.json.gz") and OWN_FILE.match("scada-auto-20260101-020000.json")
    assert not OWN_FILE.match("scada-foer-restore-20260101-020000.json.gz") and not OWN_FILE.match("scada-auto-20260101-020000.json.gz.part")


def test_restore_afviser_komprimeringsbombe_og_beskadiget_gzip(api, monkeypatch):
    monkeypatch.setattr(backup_mod, "MAX_RESTORE_UNPACKED_BYTES", 1 * MB)
    bomb = gzip.compress(b"0" * (3 * MB))
    assert len(bomb) < 64 * 1024
    r = api.post("/api/backup/restore", content=bomb)
    assert r.status_code == 413 and "udpakket" in r.json()["error"]
    r = api.post("/api/backup/restore", content=bomb[:30])
    assert r.status_code == 400 and "gz" in r.json()["error"]
    with pytest.raises(ServiceError) as exc:
        read_backup_json(b"\x1f\x8b" + b"junk")
    assert exc.value.status == 400
    assert read_backup_json(gzip.compress(b'{"a": 1}')) == {"a": 1} == read_backup_json(b'{"a": 1}')


def test_upload_graense_paa_64_mb_bevares(api, monkeypatch):
    monkeypatch.setattr("app.api.backup.MAX_RESTORE_BYTES", 100)
    r = api.post("/api/backup/restore", content=b"x" * 200)
    assert r.status_code == 413 and "for stor" in r.json()["error"]


# ------------------------------------------------------------------ pladstjek

def test_for_lidt_plads_giver_507_med_mangel_og_registreres_til_status(api, monkeypatch):
    _drawing(api)
    _low_disk(monkeypatch, 100)       # kræver 50 + 200 MB
    with pytest.raises(ServiceError) as exc:
        _svc(api).save_to_server("auto", "test")
    assert exc.value.status == 507 and "mangler 150 MB" in exc.value.message and "100 MB" in exc.value.message
    assert not list(_svc(api).backup_dir.glob("scada-auto-*"))
    assert "config.auto" in _svc(api).space_problems
    # Status: rød, med koden backup_space
    res = assess({"backup_space": dict(_svc(api).space_problems), "now": time.time()})
    prob = [p for p in res["problems"] if p["code"] == "backup_space"]
    assert res["level"] == "error" and prob and "mangler 150 MB" in prob[0]["message"]
    _low_disk(monkeypatch, 5000)      # der er plads igen → problemet forsvinder
    _svc(api).save_to_server("auto", "test")
    assert _svc(api).space_problems == {}


def test_pladskravet_foelger_seneste_backup_og_trend_databasen(api, monkeypatch):
    svc = _svc(api)
    seen = []
    monkeypatch.setattr(backup_mod, "_disk_free", lambda path: seen.append(path) or 10_000 * MB)
    big = svc.backup_dir / "scada-auto-20200101-000001.json"
    big.write_bytes(b"x" * (100 * MB))
    _low_disk(monkeypatch, 340)       # 100 MB × 1,5 + 200 = 350 MB kræves
    with pytest.raises(ServiceError) as exc:
        svc.save_to_server("foer-restore", "test")
    assert exc.value.status == 507 and "mangler 10 MB" in exc.value.message
    assert svc.space_problems == {}          # kun automatiske kilder vises på Status
    big.unlink()

    class FakeTrend:
        path = svc.backup_dir / "trends.db"
        called = False

        def snapshot(self, dest):
            FakeTrend.called = True
            dest.write_bytes(b"SQLite format 3\0" + b"0" * 100)

    FakeTrend.path.write_bytes(b"0" * (100 * MB))
    svc.trend_db = FakeTrend()
    (svc.backup_dir / "trends.db-wal").write_bytes(b"0" * (20 * MB))
    _low_disk(monkeypatch, 310)       # 100 + 20 (WAL) + max(0, 100 × 0,5) + 200 = 370 MB
    with pytest.raises(ServiceError) as exc:
        svc.save_trend_snapshot()
    assert exc.value.status == 507 and "mangler 60 MB" in exc.value.message and not FakeTrend.called
    assert "trends.auto" in svc.space_problems
    _low_disk(monkeypatch, 400)
    assert svc.space_status() == {}   # pladsen er tilbage: problemet forsvinder ved næste opslag
    name = svc.save_trend_snapshot()
    assert (svc.backup_dir / name).is_file() and FakeTrend.called
    assert not [p for p in svc.backup_dir.iterdir() if p.name.endswith((".tmp", ".tmp-db"))]


def test_opdatering_afvises_uden_plads_og_intet_sendes_til_hjaelperen(api, tmp_path, monkeypatch):
    enable(api)
    info = upload(api, make_tar(tmp_path / "p.tar", "99.1.0", "0123")).json()
    _low_disk(monkeypatch, 100)
    r = api.post("/api/system/update/apply", json={"sha256": info["sha256"]})
    assert r.status_code == 507 and "mangler" in r.json()["error"]
    assert not (api.updates / "apply.request").exists()
    assert api.get("/api/system/update").json()["state"] == "idle"


def test_tmp_filer_ryddes_ved_fejl_under_skrivning(api, monkeypatch):
    _drawing(api)
    svc = _svc(api)

    def boom(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(backup_mod.os, "fsync", boom)
    with pytest.raises(OSError):
        svc.save_to_server("auto", "test")
    assert list(svc.backup_dir.iterdir()) == []


# ------------------------------------------------------------------ oprydning ved opstart

def _age(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


def test_oprydning_roerer_kun_det_tilladte(api, tmp_path):
    svc = _svc(api)
    data = tmp_path
    (data / "tmp").mkdir(exist_ok=True)
    trend = data / "trends.db"
    old, fresh = 2 * 3600, 60
    delete = [svc.backup_dir / "scada-auto-x.tmp", svc.backup_dir / "trends-auto-x.db.gz.tmp-db",
              svc.backup_dir / ".scada-auto-1.json.gz.123.tmp", data / "tmp" / "abc.tmp"]
    keep = [svc.backup_dir / "scada-auto-fresh.tmp",                       # for ny (en backup kan være i gang)
            svc.backup_dir / "failed-restore-20260101", svc.backup_dir / "interrupted-update-1",
            svc.backup_dir / "scada-auto-20200101-000001.json.gz", data / "scada.db", data / "scada.db-wal",
            trend, data / "tmp" / "upload.upload"]
    for p in delete + keep:
        p.write_bytes(b"x" * 10)
        _age(p, old)
    _age(svc.backup_dir / "scada-auto-fresh.tmp", fresh)
    moved_old, moved_new = data / "trends.db.moved", data / "trends.db.moved-wal"
    moved_old.write_bytes(b"m" * 7)
    moved_new.write_bytes(b"m")
    _age(moved_old, 8 * 86400)
    _age(moved_new, 6 * 86400)
    outside = data / "andet.tmp"            # uden for backup-mappen og tmp/: røres ikke
    outside.write_bytes(b"x")
    _age(outside, old)
    target = data / "secret.txt"
    target.write_text("hemmelig")
    link = svc.backup_dir / "link.tmp"
    try:
        link.symlink_to(target)
        _age(target, old)
    except OSError:
        link = None                          # (symlinks kræver rettigheder på Windows)

    rep = svc.cleanup_stale(data, trend)
    assert sorted(rep["names"]) == sorted([p.name for p in delete] + ["trends.db.moved"])
    assert rep["bytes"] == 10 * len(delete) + 7 and rep["files"] == len(delete) + 1
    for p in delete + [moved_old]:
        assert not p.exists(), p
    for p in keep + [moved_new, outside, target]:
        assert p.exists(), p
    if link is not None:
        assert link.is_symlink() and target.read_text() == "hemmelig"
    assert svc.last_cleanup["freed_bytes"] == rep["bytes"] and svc.last_cleanup["files"] == rep["files"]


# ------------------------------------------------------------------ beskæring af tegningsversioner

def test_standard_er_50_nyeste(api):
    assert KEEP_VERSIONS == 50 and api.app.state.drawing_service.keep_versions == 50


def test_beskaering_bevarer_nyeste_aktive_bindinger_og_logger_audit(api):
    ds = api.app.state.drawing_service
    ds.keep_versions = 3
    did = _drawing(api, 2)                                  # v1 aktiv, v2
    assert api.put(f"/api/drawings/{did}/bindings/Tank", json={"bindings": [{"anim": "click:goto", "params": {"drawing": did}}]}).status_code == 200
    first = api.post(f"/api/drawings/{did}/versions", json={"svg": SVG, "activate": False})   # v3: intet at beskære endnu
    assert first.status_code == 201
    assert not list(_svc(api).backup_dir.glob("scada-foer-versionsbeskaering-*"))             # ingen beskæring → ingen backup
    for i in range(4):
        assert api.post(f"/api/drawings/{did}/versions", json={"svg": SVG.replace("-", f"n{i}"), "activate": False}).status_code == 201
    d = api.get(f"/api/drawings/{did}").json()
    assert [v["version"] for v in d["versions"]] == [7, 6, 5, 1] and d["active_version"] == 1     # 3 nyeste + den aktive
    files = sorted(p.name for p in (api.app.state.drawing_service.files.root / did).iterdir())
    assert files == ["v1.svg", "v5.svg", "v6.svg", "v7.svg"]                                   # SVG-filer slettet efter commit
    assert api.get(f"/api/drawings/{did}/bindings").json()                                     # bindinger rører beskæringen ikke
    assert api.get(f"/api/drawings/{did}/svg").status_code == 200
    # backup før den FØRSTE beskæring — kun én gang
    assert len(list(_svc(api).backup_dir.glob("scada-foer-versionsbeskaering-*.json.gz"))) == 1
    audit = api.get("/api/audit?action=drawing.prune").json()
    assert audit and {v for a in audit for v in a["detail"]["versions"]} == {2, 3, 4} and audit[0]["target"] == did
    # en beskåret version kan ikke aktiveres, og en aktiv version beskæres aldrig (også ved nye versioner)
    assert api.patch(f"/api/drawings/{did}", json={"active_version": 2}).status_code == 404
    assert api.patch(f"/api/drawings/{did}", json={"active_version": 5}).status_code == 200
    for i in range(3):
        api.post(f"/api/drawings/{did}/versions", json={"svg": SVG.replace("-", f"m{i}"), "activate": False})
    d = api.get(f"/api/drawings/{did}").json()
    assert d["active_version"] == 5 and 5 in [v["version"] for v in d["versions"]] and (ds.files.root / did / "v5.svg").is_file()


def test_beskaering_uden_backup_sletter_intet(api, monkeypatch):
    ds = api.app.state.drawing_service
    did = _drawing(api, 5)
    ds.keep_versions = 2
    _low_disk(monkeypatch, 10)                              # backup før første beskæring kan ikke tages
    assert ds.prune_versions(did) == []
    assert [v["version"] for v in api.get(f"/api/drawings/{did}").json()["versions"]] == [5, 4, 3, 2, 1]
    assert ds.db.get_meta("version_prune_done") is None
    _low_disk(monkeypatch, 5000)
    assert ds.prune_versions(did) == [2, 3]                 # v1 er aktiv, v4-5 er de nyeste
    assert ds.db.get_meta("version_prune_done") is not None


def test_beskaering_ved_opstart_prune_all_og_ingen_ting_at_goere(api):
    ds = api.app.state.drawing_service
    a, b = _drawing(api, 4), api.post("/api/drawings", json={"name": "Anden", "svg": SVG}).json()["drawing"]["id"]
    ds.keep_versions = 2
    res = ds.prune_all()
    assert res == {a: [2]} and b not in res
    assert ds.prune_all() == {}
    assert ds.backups.last_cleanup["versions"] == 1


# ------------------------------------------------------------------ logthrottle

def _fail(t, key, lg, exc=ValueError, msg="Kunne ikke gemme: %s", arg="x"):
    try:
        raise exc("fejl")
    except Exception:
        return t.error(key, msg, arg, exc_info=True, logger=lg)


def test_logthrottle_foerste_med_stak_derefter_hvert_10_minut_og_i_orden_igen(caplog):
    now = [1000.0]
    t = LogThrottle(interval_s=600, clock=lambda: now[0])
    lg = logging.getLogger("test.throttle")
    with caplog.at_level(logging.INFO, logger="test.throttle"):
        assert _fail(t, "k", lg) is True
        assert caplog.records[-1].exc_info and "gentaget" not in caplog.records[-1].getMessage()
        for _ in range(5):
            now[0] += 60
            assert _fail(t, "k", lg) is False                                           # undertrykt
        assert len(caplog.records) == 1 and t.suppressed_total == 5 and t.failing() == 1
        now[0] += 400                                                                   # >= 600 s siden sidst logget
        assert _fail(t, "k", lg) is True
        assert "(gentaget 6 gange)" in caplog.records[-1].getMessage()
        assert _fail(t, "andre", lg) is True                                             # egen nøgle → logges straks
        assert t.ok("k", lg, "Gem") is True and "i orden igen" in caplog.records[-1].getMessage()
        assert t.ok("k", lg) is False                                                    # kun én gang (ingen ny fejl siden)
        assert t.stats() == {"errors": 8, "suppressed": 5, "failing": 1}                 # kun "andre" er stadig i fejl


def test_logthrottle_ny_fejltype_eller_besked_logges_straks(caplog):
    t = LogThrottle(interval_s=600, clock=lambda: 1000.0)
    lg = logging.getLogger("test.throttle.type")
    with caplog.at_level(logging.INFO, logger="test.throttle.type"):
        assert _fail(t, "k", lg) is True and _fail(t, "k", lg) is False
        assert _fail(t, "k", lg, exc=OSError) is True                 # anden undtagelsestype
        assert _fail(t, "k", lg, msg="Anden besked %s") is True       # anden besked
        assert _fail(t, "k", lg, arg="anden-tegning") is True         # første argument (fx tegning) er en anden
        assert _fail(t, "k", lg, exc=OSError) is False                # den er allerede set i vinduet


def test_logthrottle_flapping_giver_ikke_ny_stak_og_i_orden_igen_hver_gang(caplog):
    now = [0.0]
    t = LogThrottle(interval_s=600, clock=lambda: now[0])
    lg = logging.getLogger("test.throttle.flap")
    with caplog.at_level(logging.INFO, logger="test.throttle.flap"):
        assert _fail(t, "k", lg) is True
        assert t.ok("k", lg) is True                                   # første "i orden igen"
        for _ in range(4):                                             # fejl → ok → fejl … inden for vinduet
            now[0] += 30
            assert _fail(t, "k", lg) is False
            assert t.ok("k", lg) is False
        assert [r.levelno for r in caplog.records] == [logging.ERROR, logging.WARNING]
        assert t.suppressed_total == 4 and t.failing() == 0
        now[0] += 700                                                  # vinduet er gået: den skyldte "i orden igen" meldes
        assert t.ok("k", lg) is True and "i orden igen" in caplog.records[-1].getMessage()
        assert t.ok("k", lg) is False


def test_logthrottle_tilstand_udloeber_uden_ok():
    now = [0.0]
    t = LogThrottle(interval_s=600, clock=lambda: now[0])
    lg = logging.getLogger("test.throttle.expire")
    lg.addHandler(logging.NullHandler())
    _fail(t, "uden-ok", lg)
    assert t.failing() == 1
    now[0] += 601
    assert t.failing() == 0 and t.stats()["failing"] == 0              # ingen fejl i et helt vindue → ikke længere "i fejl"
    assert _fail(t, "uden-ok", lg) is True                              # ny række: ny stak


def test_logthrottle_traadsikker():
    import threading
    t = LogThrottle(interval_s=3600)
    lg = logging.getLogger("test.throttle.threads")
    lg.addHandler(logging.NullHandler())
    threads = [threading.Thread(target=lambda: [t.error("k", "fejl", logger=lg) for _ in range(200)]) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert t.errors_total == 1600 and t.suppressed_total == 1599


def test_logthrottle_taellere_paa_metrics():
    from app.services.metrics import render
    log_throttle.reset()
    log_throttle.error("m", "fejl", logger=logging.getLogger("test.metrics"))
    log_throttle.error("m", "fejl", logger=logging.getLogger("test.metrics"))
    text = render({"log_throttle": log_throttle.stats(), "backup_space": {"config": {}}, "cleanup": {"at": 5.0, "freed_bytes": 7}})
    assert "scada_repeated_errors_total 2" in text and "scada_log_suppressed_total 1" in text
    assert "scada_backup_space_problem 1" in text and "scada_cleanup_last_freed_bytes 7" in text
    log_throttle.reset()


def test_trendens_flush_bruger_throttle_ikke_log_exception():
    import inspect
    from app.services import trends
    src = inspect.getsource(trends.TrendRecorder.run)
    assert 'log_throttle.error("trends.flush"' in src and 'log.exception("Trend: kunne ikke gemme samples")' not in src


# ------------------------------------------------------------------ reviewer-rettelser

def test_moved_ryddes_paa_den_gamle_og_den_konfigurerede_placering_men_ikke_ved_fallback(api, tmp_path):
    svc = _svc(api)
    old_dir = tmp_path / "gammel"
    new_dir = tmp_path / "ny"
    old_dir.mkdir()
    new_dir.mkdir()
    trend = new_dir / "trends.db"                          # historikken er flyttet fra datamappen til ny/
    victims = [tmp_path / "trends.db.moved", tmp_path / "trends.db.moved-wal", new_dir / "trends.db.moved"]
    for p in victims:
        p.write_bytes(b"m")
        _age(p, 8 * 86400)
    fresh = tmp_path / "trends.db.moved-shm"
    fresh.write_bytes(b"m")
    _age(fresh, 86400)
    other = old_dir / "trends.db.moved"                    # en mappe der hverken er datamappen eller den konfigurerede
    other.write_bytes(b"m")
    _age(other, 8 * 86400)
    # fallback (den konfigurerede disk mangler): .moved røres slet ikke
    rep = svc.cleanup_stale(tmp_path, tmp_path / "trends.db", trend_fallback=True)
    assert rep["files"] == 0 and all(p.exists() for p in victims)
    rep = svc.cleanup_stale(tmp_path, trend)
    assert rep["files"] == 3 and not any(p.exists() for p in victims)
    assert fresh.exists() and other.exists()


def test_pladsproblem_udloeber_efter_24_timer_og_pre_update_vises(api, monkeypatch):
    svc = _svc(api)
    _low_disk(monkeypatch, 10)
    with pytest.raises(ServiceError):
        svc.save_to_server("pre-update", "admin")
    assert list(svc.space_status()) == ["config.pre-update"]
    assert svc.space_status(now=time.time() + 25 * 3600) == {}


def test_beskaaret_version_giver_klar_fejl(api):
    ds = api.app.state.drawing_service
    did = _drawing(api, 3)
    ds.keep_versions = 1
    ds.prune_versions(did)
    r = api.get(f"/api/drawings/{did}/svg?version=2")
    assert r.status_code == 404 and "kan være beskåret" in r.json()["error"]


def test_beskaering_og_gendannelse_deler_laas(api):
    import threading
    ds = api.app.state.drawing_service
    did = _drawing(api, 4)
    ds.keep_versions = 1
    done = threading.Event()
    with ds.files.mutation_lock:                       # som en gendannelse midt i swap_in/replace_project
        th = threading.Thread(target=lambda: (ds.prune_versions(did), done.set()))
        th.start()
        assert not done.wait(0.5)                      # beskæringen venter
        assert [v["version"] for v in ds.db.list_versions(did)] == [4, 3, 2, 1]
    assert done.wait(10)
    th.join()
    assert [v["version"] for v in ds.db.list_versions(did)] == [4, 1]


def test_gendannelse_med_mange_versioner_nulstiller_flaget_og_ny_backup_tages_foer_beskaering(api):
    ds = api.app.state.drawing_service
    did = _drawing(api, 8)
    ds.keep_versions = 100
    backup = api.get("/api/backup").json()
    assert len(backup["drawings"][0]["versions"]) == 8
    ds.keep_versions = 3
    assert ds.prune_versions(did)                       # første beskæring: backup + flag
    assert ds.db.get_meta("version_prune_done") is not None
    n_before = len(list(_svc(api).backup_dir.glob("scada-foer-versionsbeskaering-*")))
    r = api.post("/api/backup/restore", json=backup)
    assert r.status_code == 200, r.text
    assert ds.db.get_meta("version_prune_done") is None                 # nulstillet af gendannelsen
    assert len(ds.db.list_versions(did)) == 8
    time.sleep(1.1)                                     # backup-navne har sekund-opløsning
    assert ds.prune_versions(did)
    assert len(list(_svc(api).backup_dir.glob("scada-foer-versionsbeskaering-*"))) >= n_before + (0 if n_before else 1)
    assert ds.db.get_meta("version_prune_done") is not None
    assert len(ds.db.list_versions(did)) <= 4


def test_beskaering_samtidig_med_aktivering_og_nye_versioner(api):
    import threading
    ds = api.app.state.drawing_service
    did = _drawing(api, 6)
    ds.keep_versions = 2
    ds.prune_versions(did)
    errors: list[Exception] = []
    stop = threading.Event()

    def pruner():
        while not stop.is_set():
            ds.prune_all()

    th = threading.Thread(target=pruner)
    th.start()
    try:
        for i in range(15):
            try:
                ds.add_version(did, SVG.replace("-", f"x{i}"), activate=(i % 3 == 0))
                cur = ds.get(did)["versions"]
                ds.activate(did, cur[len(cur) // 2]["version"])
            except ServiceError as exc:
                assert exc.status == 404            # en version kan være beskåret mellem opslag og aktivering — aldrig andet
            except Exception as exc:                # noqa: BLE001
                errors.append(exc)
    finally:
        stop.set()
        th.join()
    assert not errors
    d = ds.get(did)
    assert d["active_version"] in [v["version"] for v in d["versions"]]
    assert (ds.files.root / did / f"v{d['active_version']}.svg").is_file()
    assert len(d["versions"]) <= 3


def test_opstart_beskaerer_og_skriver_audit(tmp_path, mock_plc):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    pw = "test-admin-pw-1"

    def settings():
        return Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, plc_rate=9, frontend_dir=tmp_path / "nope",
                        admin_password=pw, backup_hours=0)
    with TestClient(create_app(settings())) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": pw})
        did = c.post("/api/drawings", json={"name": "Stor", "svg": SVG}).json()["drawing"]["id"]
        for _i in range(KEEP_VERSIONS + 4):             # 55 versioner: de fire ældste (undtagen den aktive v1) skal beskæres
            assert c.post(f"/api/drawings/{did}/versions", json={"svg": SVG, "activate": False}).status_code == 201
    # (de første beskæringer er sket allerede ved gem; nulstil flaget og tilføj versioner direkte, så opstarten har noget at gøre)
    with TestClient(create_app(settings())) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": pw})
        ds = c.app.state.drawing_service
        ds.keep_versions = 100
        for _ in range(3):
            ds.add_version(did, SVG, activate=False)
        n = len(ds.db.list_versions(did))
        assert n > KEEP_VERSIONS + 1
    with TestClient(create_app(settings())) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": pw})
        _wait_for(lambda: len(c.app.state.drawing_service.db.list_versions(did)) == KEEP_VERSIONS + 1)
        audit = _wait_for(lambda: c.get("/api/audit?action=drawing.prune").json())
        assert any(a["username"] == "system" and a["target"] == did for a in audit)
        d = c.get(f"/api/drawings/{did}").json()
        assert d["active_version"] == 1 and 1 in [v["version"] for v in d["versions"]]


def _wait_for(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while not (v := pred()):
        assert time.monotonic() < end, "timeout"
        time.sleep(0.1)
    return v
