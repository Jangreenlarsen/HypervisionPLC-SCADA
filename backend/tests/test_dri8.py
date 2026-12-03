"""DRI-8: driftsovervågning — genstarter, fejlede enheder, LLM-cgroup, mounts og WAL-størrelse på Status og /metrics."""

from app.services import sysunits
from app.services.health import WAL_WARN_BYTES, assess
from app.services.metrics import render

SHOW_SCADA = "Id=hypervisionplc-scada.service\nLoadState=loaded\nNRestarts=3\nActiveState=active\nResult=success\nControlGroup=/system.slice/hypervisionplc-scada.service\n"
SHOW_LLM = ("Id=hypervisionplc-scada-llm.service\nLoadState=loaded\nActiveState=active\nNRestarts=1\nResult=success\nControlGroup=/system.slice/hypervisionplc-scada-llm.service\n"
            "MemoryCurrent=5000000000\nMemoryPeak=5500000000\nMemoryMax=6442450944\n")
FAILED = ("● hypervisionplc-scada-update.service loaded failed failed Installér en OTA-opdatering\n"
          "hypervisionplc-scada-llm.service loaded failed failed LLM\n"
          "  hypervisionplc-scada-config.service loaded failed failed Netværk\n"
          "● hypervisionplc-scada-netwatch.timer loaded failed failed DHCP-vagt\n"
          "hypervisionplc-scada.service loaded failed failed SCADA\n")


def _runner(scada=SHOW_SCADA, llm=SHOW_LLM, failed=FAILED):
    def run(cmd):
        if cmd[1] == "list-units":
            return failed
        return scada + "\n" + llm          # ét kald, en blok pr. enhed
    return run


def _problems(**data):
    base = {"now": 1_000_000.0, "uptime_s": 600, "plcs": [], "loop": {"lag_max_s": 0.01}, "db": {"ok": True, "latency_s": 0.001},
            "host": {"mem_total": 4e9, "mem_available": 2e9, "cpu_temp_c": 50.0, "throttled": None}, "backup": {"interval_h": 24, "last_age_s": 3600}}
    base.update(data)
    return {p["code"]: p for p in assess(base)["problems"]}


def test_parse_show_and_numbers():
    kv = sysunits.parse_show(SHOW_LLM)
    assert kv["MemoryMax"] == "6442450944"
    assert sysunits._int("[not set]") is None and sysunits._int("infinity") is None and sysunits._int("0") == 0 and sysunits._int(None) is None


def test_parse_failed_lists_own_units_with_or_without_the_bullet():
    assert sysunits.parse_failed(FAILED) == ["hypervisionplc-scada-update.service", "hypervisionplc-scada-llm.service",
                                              "hypervisionplc-scada-config.service", "hypervisionplc-scada-netwatch.timer",
                                              "hypervisionplc-scada.service"]
    assert sysunits.parse_failed("nginx.service loaded failed failed nginx\n") == []
    assert sysunits.parse_failed("") == []


def test_read_units_reads_restarts_llm_memory_and_oom(tmp_path):
    cg = tmp_path / "system.slice" / "hypervisionplc-scada-llm.service"
    cg.mkdir(parents=True)
    (cg / "memory.events").write_text("low 0\nhigh 0\nmax 2\noom 1\noom_kill 2\n")
    u = sysunits.read_units(_runner(), tmp_path)
    assert u["scada"] == {"restarts": 3, "active": "active", "result": "success"}
    assert u["llm"]["mem_current"] == 5_000_000_000 and u["llm"]["mem_max"] == 6442450944 and u["llm"]["oom_kills"] == 2
    # kun langtkørende tjenester og timere: oneshot-hjælperne (update, config) kan stå som failed efter en kontrolleret afvisning;
    # LLM har sin egen besked
    assert u["failed"] == ["hypervisionplc-scada-netwatch.timer", "hypervisionplc-scada.service"]
    assert u["llm"]["oom"] is True


def test_read_units_without_systemd_or_llm(tmp_path):
    assert sysunits.read_units(lambda cmd: None, tmp_path) is None
    u = sysunits.read_units(_runner(llm="Id=hypervisionplc-scada-llm.service\nLoadState=not-found\nActiveState=inactive\n", failed=""), tmp_path)
    assert u["llm"] is None and u["failed"] == []


def test_oom_kills_refuses_paths_outside_the_cgroup_root(tmp_path):
    assert sysunits.read_oom_kills("/../../etc", tmp_path) is None
    assert sysunits.read_oom_kills(None, tmp_path) is None
    assert sysunits.read_oom_kills("/finnes/ikke", tmp_path) is None


def test_recent_automatic_restarts_are_a_warning_old_ones_are_not():
    units = {"scada": {"restarts": 2}}
    assert "restarts" in _problems(units=units, uptime_s=3600)
    assert "restarts" not in _problems(units=units, uptime_s=3 * 86400)          # stabil i over et døgn: ikke længere et problem
    assert "restarts" not in _problems(units={"scada": {"restarts": 0}})
    assert "restarts" not in _problems(units={"scada": {"restarts": None}})      # ukendt er ikke et problem


def test_failed_units_and_llm_oom_are_reported():
    p = _problems(units={"scada": {"restarts": 0}, "failed": ["hypervisionplc-scada-netwatch.timer"], "llm": {"oom_kills": 1}})
    assert "hypervisionplc-scada-netwatch.timer" in p["units_failed"]["message"] and p["units_failed"]["level"] == "warn"
    assert "llm_oom" in p
    assert "llm_oom" in _problems(units={"scada": {}, "llm": {"result": "oom-kill", "oom_kills": None}})       # systemd's egen notering
    assert "oom" in _problems(units={"scada": {"result": "oom-kill"}})
    assert not {"units_failed", "llm_oom"} & set(_problems(units={"scada": {}, "failed": [], "llm": {"oom_kills": 0}}))
    assert not {"units_failed", "llm_oom"} & set(_problems(units=None))


def test_low_space_on_other_mounts_is_graded_like_the_data_disk():
    big = 100_000_000_000
    mounts = [{"label": "backup", "path": "/mnt/b", "total": big, "free": 3_000_000_000},       # 3 %: rød
              {"label": "log", "path": "/var/log", "total": big, "free": 8_000_000_000},         # 8 %: gul
              {"label": "system", "path": "/", "total": big, "free": 60_000_000_000},
              {"label": "small", "path": "/var/log", "total": 500_000_000, "free": 300_000_000, "fstype": "ext4"},   # 60 % fri: ingen byte-grænse
              {"label": "ram", "path": "/var/log", "total": 50_000_000, "free": 1_000_000, "fstype": "tmpfs"}]      # log2ram: springes over
    p = _problems(mounts=mounts)
    assert p["disk_backup"]["level"] == "error" and p["disk_log"]["level"] == "warn" and "disk_system" not in p
    assert "disk_small" not in p and "disk_ram" not in p


def test_a_yellow_extra_disk_is_status_only_but_a_red_one_raises_an_alarm():
    from app.services.health_alarms import HealthAlarms
    ha = HealthAlarms(None, None, sample_s=1, warmup_s=0)
    probs = [{"level": "warn", "area": "disk", "message": "x", "code": "disk_log"}, {"level": "error", "area": "disk", "message": "y", "code": "disk_backup"}]
    ha.update(probs, 1000.0)
    ha.update(probs, 1001.0)
    assert {c.key for c in ha.alarm_conditions(1001.0)[0]} == {"sys:disk_backup"}


def test_fstype_lookup_is_none_when_the_mount_table_is_missing(tmp_path):
    assert sysunits.fstype_of(tmp_path / "ingen", tmp_path / "findes-ikke") is None


def test_a_huge_wal_file_is_a_warning():
    p = _problems(db_files={"config": {"bytes": 1000, "wal_bytes": 10_000}, "trends": {"bytes": 1000, "wal_bytes": WAL_WARN_BYTES + 1}})
    assert "wal_trends" in p and "wal_config" not in p
    assert not [c for c in _problems(db_files={"config": {"bytes": None, "wal_bytes": None}}) if c.startswith("wal_")]


def test_mounts_count_each_disk_once_and_skip_missing_paths(tmp_path):
    a = tmp_path / "a"
    a.mkdir()
    got = sysunits.read_mounts([("data", tmp_path), ("backup", a), ("log", tmp_path / "findes-ikke")])
    assert [m["label"] for m in got] == ["data"]          # samme disk, og en sti der ikke findes
    assert got[0]["total"] > 0 and got[0]["free"] >= 0


def test_db_file_sizes(tmp_path):
    (tmp_path / "scada.db").write_bytes(b"x" * 10)
    (tmp_path / "scada.db-wal").write_bytes(b"y" * 4)
    got = sysunits.read_db_files(tmp_path / "scada.db", tmp_path / "trends.db")
    assert got["config"] == {"bytes": 10, "wal_bytes": 4} and got["trends"] == {"bytes": None, "wal_bytes": None}
    assert "trends" not in sysunits.read_db_files(tmp_path / "scada.db", None)


def test_metrics_expose_the_new_numbers_and_skip_unknown_ones():
    d = {"units": {"scada": {"restarts": 2}, "failed": ["a.service"], "llm": {"mem_current": 5, "mem_max": 10, "oom_kills": 1, "restarts": 0}},
         "process": {"oom_kills": 0}, "mounts": [{"label": "backup", "path": "/b", "total": 10, "free": 4}],
         "db_files": {"config": {"bytes": 100, "wal_bytes": 8}, "trends": {"bytes": None, "wal_bytes": None}}}
    text = render(d)
    for needle in ("scada_service_restarts 2", "scada_systemd_failed_units 1", "scada_llm_memory_bytes 5", "scada_llm_memory_max_bytes 10",
                   "scada_llm_oom_kills 1", "scada_process_oom_kills 0", 'scada_mount_free_bytes{mount="backup"} 4',
                   'scada_db_wal_bytes{db="config"} 8', 'scada_db_file_bytes{db="config"} 100'):
        assert needle in text, needle
    assert 'db="trends"' not in text                      # filen findes ikke: udeladt, ikke 0
    assert "scada_service_restarts" not in render({})     # uden systemd udelades målingen helt


def test_health_details_contains_the_new_sections(tmp_path):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    s = Settings(data_dir=tmp_path, poll_fast_s=0.05, poll_slow_s=0.2, frontend_dir=tmp_path / "nope", admin_password="test-admin-pw-1", backup_hours=0)
    with TestClient(create_app(s)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pw-1"})
        d = c.get("/api/health/details").json()
    assert d["db_files"]["config"]["bytes"] and "trends" in d["db_files"]
    assert isinstance(d["mounts"], list) and all(m["label"] != "data" for m in d["mounts"])
    assert "units" in d       # None uden systemd (Windows/CI-test); ordbog på målmaskinen
