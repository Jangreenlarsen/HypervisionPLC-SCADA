"""LLM-grænser (DRI-4): katalogets `fits` efter målt spids mod profilens hukommelsesloft, afvist hentning og installation,
advarsel for en installeret model, der ikke passer, og start der altid er tilladt."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.health import assess
from app.services.hwprofile import PROFILES
from app.services.llm_catalog import LlmCatalog, estimate_peak_mb, fit_check
from tests.test_assist import ADMIN_PW, hw

CATALOG = Path(__file__).resolve().parents[2] / "deploy" / "llm-models.json"
REPO = "Jangreenlarsen/HypervisionPLC-SCADA"


def real_entries(profile, arch="x86_64"):
    return {e["id"]: e for e in LlmCatalog(CATALOG, REPO).entries(arch, profile, None)}


def test_fit_check_boundary_is_inclusive():
    assert PROFILES["vm-16"]["llm_mem_mb"] == 9000
    ok, reason = fit_check("vm-16", 9000)
    assert ok and reason == ""
    ok, reason = fit_check("vm-16", 9001)
    assert not ok and "Kræver ca. 9,0 GB — profilen giver 9,0 GB" in reason
    ok, reason = fit_check("vm-16", 10200)
    assert not ok and reason == "Kræver ca. 10,2 GB — profilen giver 9,0 GB"
    assert fit_check("vm-16", 100, allowed=False)[0] is False
    assert fit_check("vm-16", 100, blocked="glibc for gammel") == (False, "glibc for gammel")
    assert fit_check("pi4", 1)[0] is False        # profil uden hjælper


def test_unmeasured_model_is_estimated_from_file_size(tmp_path):
    p = tmp_path / "k.json"
    p.write_text(json.dumps({"llama": {"build": "b1"}, "models": {
        "umaalt": {"name": "U", "size": 3221225472, "profiles": ["vm-8", "vm-16"], "published": ["x86_64"]},
        "maalt": {"name": "M", "size": 2497281120, "peak_mb": 4000, "profiles": ["vm-8"], "published": ["x86_64"]}}}))
    cat = LlmCatalog(p, REPO)
    assert estimate_peak_mb(2497281120) == 5001
    e = {x["id"]: x for x in cat.entries("x86_64", "vm-8", None)}
    assert e["umaalt"]["peak_estimated"] and e["umaalt"]["peak_mb"] == 6451 and not e["umaalt"]["fits"]   # 6451 > 6000
    assert e["maalt"]["peak_mb"] == 4000 and not e["maalt"]["peak_estimated"] and e["maalt"]["fits"]
    assert e["maalt"]["mem_mb"] == 6000
    assert {x["id"]: x for x in cat.entries("x86_64", "vm-16", None)}["umaalt"]["fits"]    # 6451 <= 9000 og profilen er tilladt


def test_package_with_wrong_size_does_not_borrow_catalog_values(tmp_path):
    p = tmp_path / "k.json"
    p.write_text(json.dumps({"llama": {"build": "b1"}, "models": {
        "kendt": {"name": "K", "size": 1000, "peak_mb": 100, "profiles": ["vm-16"], "published": ["x86_64"]},
        "ond": {"name": "O", "size": "stor", "peak_mb": "x", "profiles": ["vm-16"], "published": ["x86_64"]}}}))
    cat = LlmCatalog(p, REPO)
    assert cat.check_model("kendt", 1000, "vm-16")["fits"]
    big = cat.check_model("kendt", 8 * 1024 ** 3, "vm-16")                 # samme id, men en meget større fil
    assert not big["fits"] and big["peak_mb"] == estimate_peak_mb(8 * 1024 ** 3)
    assert cat.check_model("ond", 1000, "vm-16")["peak_estimated"]         # ugyldige tal i kataloget giver ikke en fejl
    assert cat.entries("x86_64", "vm-16", None)                            # og vælter ikke listen


def test_not_listed_profile_is_refused_with_reason(tmp_path):
    p = tmp_path / "k.json"
    p.write_text(json.dumps({"llama": {"build": "b1"}, "models": {
        "lille": {"name": "L", "size": 100, "peak_mb": 100, "profiles": ["vm-8"], "published": ["x86_64"]}}}))
    e = LlmCatalog(p, REPO).entries("x86_64", "vm-16", None)[0]
    assert not e["fits"] and "vm-16" in e["reason"]


def test_real_catalog_8b_and_9b_only_fit_vm32():
    vm16, vm32 = real_entries("vm-16"), real_entries("vm-32")
    for mid in ("ministral-3-8b-q4_k_m", "qwen3.5-9b-q4_k_m"):
        assert not vm16[mid]["fits"] and "Kræver ca." in vm16[mid]["reason"] and "profilen giver 9,0 GB" in vm16[mid]["reason"]
        assert vm32[mid]["fits"] and vm32[mid]["reason"] == ""
    assert "10,2 GB" in vm16["ministral-3-8b-q4_k_m"]["reason"]
    assert vm16["qwen3.5-2b-q4_k_m"]["fits"] and vm16["qwen3.5-4b-q4_k_m"]["fits"]
    pi5 = real_entries("pi5", "aarch64")
    assert pi5["qwen3.5-2b-q4_k_m"]["fits"] and pi5["qwen3.5-4b-q4_k_m"]["fits"]        # 5,4 GB mod loft 6,0 GB
    assert LlmCatalog(CATALOG, REPO).check_model("qwen3-4b-2507-q4_k_m", 2497281120, "vm-8")["fits"]                         # skøn ca. 5,0 GB


def test_catalog_file_is_consistent_with_profile_limits():
    models = json.loads(CATALOG.read_text(encoding="utf-8"))["models"]
    assert models["ministral-3-8b-q4_k_m"]["profiles"] == ["vm-32"] and models["qwen3.5-9b-q4_k_m"]["profiles"] == ["vm-32"]
    assert {k: v["peak_mb"] for k, v in models.items() if "peak_mb" in v} == {
        "qwen3.5-2b-q4_k_m": 2700, "qwen3.5-4b-q4_k_m": 5400, "ministral-3-8b-q4_k_m": 10200, "qwen3.5-9b-q4_k_m": 9400}
    for mid, m in models.items():   # en model må aldrig stå på en profil, den ikke kan passe til
        for prof in m["profiles"]:
            assert prof in PROFILES
            peak = m.get("peak_mb") or estimate_peak_mb(m["size"])
            assert peak <= PROFILES[prof]["llm_mem_mb"], (mid, prof)   # alle profiler


@pytest.fixture
def api(tmp_path, monkeypatch):
    state = tmp_path / "net-state"
    state.mkdir()
    settings = Settings(data_dir=tmp_path / "data", net_state_dir=state, frontend_dir=tmp_path / "nope",
                        admin_password=ADMIN_PW, backup_hours=0, start_runtimes=False, llm_catalog=CATALOG)
    monkeypatch.setattr("app.api.assist.platform.machine", lambda: "x86_64")
    monkeypatch.setattr("app.services.assistant.subprocess.run", lambda *a, **k: (_ for _ in ()).throw(OSError("ingen systemctl")))
    with TestClient(create_app(settings)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        c.app.state.hw_profile.detector = hw()   # vm-16
        c.state, c.dir = state, tmp_path / "data" / "llm"
        (state / "llm-enabled").touch()
        yield c


def stage(api, model_id, size, name="Testmodel"):
    api.dir.mkdir(parents=True, exist_ok=True)
    (api.dir / "incoming.tar").write_bytes(b"x")
    (api.dir / "incoming.tar.sig").write_text("x")       # (signaturen kontrolleres ved upload og af root-hjælperen, SIK-4)
    (api.dir / "staged.json").write_text(json.dumps({"sha256": "a" * 64, "size": 1, "manifest": {
        "model": {"id": model_id, "name": name, "size": size}}}))


def test_download_of_too_big_model_is_refused_with_reason(api):
    r = api.post("/api/assist/download", json={"model": "ministral-3-8b-q4_k_m"})
    assert r.status_code == 409 and "Kræver ca. 10,2 GB — profilen giver 9,0 GB" in r.json()["error"]
    assert api.put("/api/assist/profile", json={"profile": "vm-32"}).status_code == 200
    e = {x["id"]: x for x in api.get("/api/assist/catalog").json()["entries"]}
    assert e["ministral-3-8b-q4_k_m"]["fits"] and e["ministral-3-8b-q4_k_m"]["peak_mb"] == 10200


def test_install_of_uploaded_package_is_checked_against_profile(api):
    stage(api, "ministral-3-8b-q4_k_m", 5198911904, "Ministral")      # kendt model: målt spids 10,2 GB
    r = api.post("/api/assist/service", json={"action": "install"})
    assert r.status_code == 409 and "Kræver ca. 10,2 GB" in r.json()["error"] and not (api.dir / "llm.request").exists()
    stage(api, "ukendt-model", 8 * 1024 ** 3)                           # ukendt: skøn 8 GB x 2,1 = 17,2 GB
    r = api.post("/api/assist/service", json={"action": "install"})
    assert r.status_code == 409 and "Kræver ca. 17,2 GB" in r.json()["error"]
    stage(api, "ukendt-lille", 1024 ** 3)                               # skøn 2,1 GB passer
    assert api.post("/api/assist/service", json={"action": "install"}).status_code == 200
    (api.dir / "llm.request").unlink()
    api.put("/api/assist/profile", json={"profile": "vm-32"})
    stage(api, "ministral-3-8b-q4_k_m", 5198911904, "Ministral")
    assert api.post("/api/assist/service", json={"action": "install"}).status_code == 200


def _installed(api, model_id, size):
    (api.state / "llm.json").write_text(json.dumps({"state": "running", "message": "", "action": "start", "by": "x", "ts": 1,
                                                   "model": {"id": model_id, "name": "Ministral", "size": size}}))


def test_installed_model_that_does_not_fit_warns_but_may_start(api):
    _installed(api, "ministral-3-8b-q4_k_m", 5198911904)
    st = api.get("/api/assist/status").json()
    assert st["installed_fit"]["fits"] is False and "10,2 GB" in st["installed_fit"]["reason"]
    assert api.post("/api/assist/service", json={"action": "start"}).status_code == 200   # kører videre: start tilladt
    _installed(api, "qwen3.5-4b-q4_k_m", 2740937888)
    assert api.get("/api/assist/status").json()["installed_fit"]["fits"] is True


def test_assess_warns_about_installed_model_and_given_up_service():
    assert assess({})["problems"] == []
    d = {"assist_fit": {"fits": False, "reason": "Kræver ca. 10,2 GB — profilen giver 9,0 GB", "name": "Ministral"},
         "assist_unit": {"active": "failed", "result": "oom-kill", "gave_up": True}}
    res = assess(d)
    codes = {p["code"]: p for p in res["problems"]}
    assert codes["llm_mem"]["level"] == "warn" and "10,2 GB" in codes["llm_mem"]["message"]
    assert codes["llm_down"]["level"] == "warn" and "gentagne nedbrud" in codes["llm_down"]["message"]
    assert res["level"] == "warn"
    ok = assess({"assist_fit": {"fits": True}, "assist_unit": {"active": "active", "gave_up": False}})
    assert ok["problems"] == []


def test_service_unit_parses_systemd_state_and_caches(api, monkeypatch):
    from types import SimpleNamespace
    svc = api.app.state.assistant
    calls = []

    def fake(out):
        def run(cmd, **kw):
            calls.append(cmd)
            return SimpleNamespace(stdout=out)
        return run

    _installed(api, "qwen3.5-4b-q4_k_m", 2740937888)    # state = running
    monkeypatch.setattr("app.services.assistant.subprocess.run", fake("ActiveState=failed\nResult=start-limit-hit\n"))
    svc._unit_cache = None
    u = svc.service_unit()
    assert u == {"active": "failed", "result": "start-limit-hit", "gave_up": True}
    assert svc.service_unit() is u and len(calls) == 1                  # huskes i 10 s
    svc._unit_cache = None
    monkeypatch.setattr("app.services.assistant.subprocess.run", fake("ActiveState=active\nResult=success\n"))
    assert svc.service_unit()["gave_up"] is False
    (api.state / "llm.json").write_text(json.dumps({"state": "stopped", "model": {"id": "x"}}))   # slået fra med vilje
    svc._unit_cache = None
    monkeypatch.setattr("app.services.assistant.subprocess.run", fake("ActiveState=failed\nResult=exit-code\n"))
    assert svc.service_unit()["gave_up"] is False
    svc._unit_cache = None
    monkeypatch.setattr("app.services.assistant.subprocess.run", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    assert svc.service_unit() is None
