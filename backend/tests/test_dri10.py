"""DRI-10: kontrol før bekræftelse af en netværksændring — gateway i subnettet, ARP-svar fra gatewayen og PLC'ernes nåbarhed.
Hjælperen (deploy/apply-config.sh) tester det nye netværk; tjenesten viser resultatet og kræver et aktivt valg ved en fejl."""

import json

import pytest

from app.services import netconfig
from app.services.errors import ServiceError
from tests.test_ifupdown import box, calls, needs_sh, request, start, status, wait_for_state  # noqa: F401 — fixture

FAKE_IP = """#!/bin/sh
echo "ip $@" >> "$FAKE_LOG"
case "$*" in
  *"neigh show"*) [ -f "$FAKE_ARP" ] && echo "10.1.1.1 dev ens3 lladdr 00:11:22:33:44:55 REACHABLE" ;;
  *"route show default"*) [ -f "$FAKE_DEFROUTE" ] && echo "default via 10.1.1.1 dev ens3" ;;
  *"addr show dev"*) echo "2: ens3    inet 10.1.1.50/24 brd 10.1.1.255 scope global ens3" ;;
esac
exit 0
"""
# fake python3: `-c <kode> vært [port]` — en TCP-forbindelse til de adresser, der står i FAKE_BAD, fejler
FAKE_PY = """#!/bin/sh
echo "py3 $3 $4" >> "$FAKE_LOG"
case " $FAKE_BAD " in *" $3:$4 "*) exit 1 ;; esac
exit 0
"""


@pytest.fixture
def net(box):
    tmp, env = box
    for name, body in (("fake-ip", FAKE_IP), ("fake-py3", FAKE_PY)):
        (tmp / name).write_text(body, newline="\n")
        (tmp / name).chmod(0o755)
    env = {**env, "PY3": str(tmp / "fake-py3"), "FAKE_ARP": str(tmp / "arp"), "FAKE_BAD": ""}
    return tmp, env


def run_to_wait(tmp, env, **req):
    request(tmp, **req)
    p = start(env)
    wait_for_state(tmp, "waiting_confirm")
    checks = json.loads((tmp / "state" / "netcheck.json").read_text(encoding="utf-8"))
    (tmp / "config" / "network.revert").write_text("ok")
    p.wait(timeout=30)
    return checks


# ------------------------------------------------------------------ hjælperen

@needs_sh
def test_everything_ok_when_the_gateway_answers_arp_and_the_plcs_can_be_reached(net):
    tmp, env = net
    (tmp / "arp").write_text("x")
    c = run_to_wait(tmp, env, PLCS="10.1.1.34:80,plc.lokal:443")
    assert c["ok"] is True and c["gateway"] == "10.1.1.1" and c["gateway_source"] == "request"
    assert c["in_subnet"] == "ok" and c["arp"] == "ok"
    assert c["plcs"] == [{"endpoint": "10.1.1.34:80", "ok": True}, {"endpoint": "plc.lokal:443", "ok": True}]


@needs_sh
def test_a_silent_gateway_and_an_unreachable_plc_are_reported_and_the_rollback_still_applies(net):
    tmp, env = net                                                   # (ingen /arp-fil: ingen ARP-svar)
    env = {**env, "FAKE_BAD": "10.1.1.34:80"}
    c = run_to_wait(tmp, env, PLCS="10.1.1.34:80,10.1.1.35:80")
    assert c["ok"] is False and c["arp"] == "fail"
    assert c["plcs"] == [{"endpoint": "10.1.1.34:80", "ok": False}, {"endpoint": "10.1.1.35:80", "ok": True}]
    assert status(tmp)["state"] == "reverted"                         # uændret mekanisme: Fortryd/frist gendanner den gamle opsætning


@needs_sh
def test_dhcp_gateway_is_found_from_the_default_route(net):
    tmp, env = net
    (tmp / "arp").write_text("x")
    (tmp / "defroute").write_text("x")
    c = run_to_wait(tmp, env, MODE="dhcp", IP="", PREFIX="", GATEWAY="", DNS="")
    assert c["gateway"] == "10.1.1.1" and c["gateway_source"] == "dhcp" and c["in_subnet"] == "skipped" and c["arp"] == "ok"


@needs_sh
def test_static_without_gateway_skips_the_gateway_checks(net):
    tmp, env = net
    c = run_to_wait(tmp, env, IP="10.1.1.51", GATEWAY="")      # en ny adresse (ellers er det en ren DNS-ændring uden kontrol)
    assert c["gateway"] == "" and c["gateway_source"] == "none" and c["arp"] == "skipped" and c["ok"] is True


@needs_sh
def test_invalid_probe_entries_are_dropped_and_at_most_ten_are_tested(net):
    tmp, env = net
    (tmp / "arp").write_text("x")
    many = ",".join(f"10.9.9.{i}:80" for i in range(1, 15))
    c = run_to_wait(tmp, env, PLCS="evil;rm -rf /:80,$(x):80,host:0,host:70000,-bad:80,ok.host:8080," + many)
    eps = [p["endpoint"] for p in c["plcs"]]
    assert eps[0] == "ok.host:8080" and len(eps) == 10 and all(";" not in e and "$" not in e for e in eps)


@needs_sh
@pytest.mark.parametrize("gateway", ["10.1.2.1", "192.168.0.1"])
def test_a_gateway_outside_the_subnet_is_rejected_by_the_helper_too(net, gateway):
    tmp, env = net
    request(tmp, GATEWAY=gateway)
    p = start(env)
    p.wait(timeout=30)
    st = status(tmp)
    assert st["state"] == "failed" and "ligger ikke i subnettet" in st["message"]
    assert not any(c.startswith("fake-ifup -i") and "interfaces.new" in c for c in calls(tmp))      # intet blev anvendt


@needs_sh
def test_subnet_arithmetic_handles_prefixes_across_octets(net):
    tmp, env = net
    request(tmp, IP="10.1.5.20", PREFIX="22", GATEWAY="10.1.7.1")          # /22: 10.1.4.0 - 10.1.7.255
    p = start(env)
    wait_for_state(tmp, "waiting_confirm")
    (tmp / "config" / "network.revert").write_text("ok")
    p.wait(timeout=30)
    request(tmp, IP="10.1.5.20", PREFIX="22", GATEWAY="10.1.8.1")
    p = start(env)
    p.wait(timeout=30)
    assert status(tmp)["state"] == "failed"


# ------------------------------------------------------------------ tjenesten

def _service(tmp_path, endpoints=None):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "enabled").write_text("")
    (state / "capabilities").write_text("backend=ifupdown\ndhcp=1\n")
    (tmp_path / "data" / "config").mkdir(parents=True, exist_ok=True)
    svc = netconfig.NetworkService(tmp_path / "data", state, (lambda: endpoints) if endpoints is not None else None)
    return svc, state


def _wait(state, check=None):
    (state / "status.json").write_text(json.dumps({"state": "waiting_confirm", "message": "", "deadline": 9e12, "ts": 9e12}))
    if check is not None:
        (state / "netcheck.json").write_text(json.dumps(check))


GOOD = {"ts": 1, "gateway": "10.1.1.1", "gateway_source": "request", "in_subnet": "ok", "arp": "ok", "plcs": [{"endpoint": "10.1.1.34:80", "ok": True}], "ok": True}


def test_probe_endpoints_come_from_enabled_plcs_with_valid_addresses():
    got = netconfig.plc_probe_endpoints([
        {"key": "a", "name": "Varme", "enabled": 1, "base_url": "http://10.1.1.34"},
        {"key": "b", "name": "Vand", "enabled": 1, "base_url": "https://plc.lokal:8443/api"},
        {"key": "c", "name": "Slukket", "enabled": 0, "base_url": "http://10.1.1.99"},
        {"key": "d", "name": "Fra", "enabled": 1, "base_url": "http://10.1.1.34:80"},          # samme adresse som a
        {"key": "e", "name": "Ugyldig", "enabled": 1, "base_url": "ikke en adresse"}])
    assert got == {"10.1.1.34:80": ["Varme", "Fra"], "plc.lokal:8443": ["Vand"]}


def test_plcs_that_cannot_be_probed_are_reported_as_unchecked(tmp_path):
    plcs = [{"key": "a", "name": "Varme", "enabled": 1, "base_url": "http://10.1.1.34"},
            {"key": "v6", "name": "Vand", "enabled": 1, "base_url": "http://[fd00::5]/"},
            {"key": "x", "name": "Slukket", "enabled": 0, "base_url": "http://[fd00::6]/"}]
    assert netconfig.plc_unchecked(plcs) == ["Vand"]
    svc, state = _service(tmp_path, netconfig.plc_probe_endpoints(plcs))
    svc.plc_unchecked_names = lambda: netconfig.plc_unchecked(plcs)
    _wait(state, GOOD)
    assert svc.status()["checks"]["unchecked"] == ["Vand"]
    # en adresse, der er over loftet og derfor ikke nåede til hjælperen, tæller også som ikke kontrolleret
    svc2, state2 = _service(tmp_path / "b", {"10.1.1.34:80": ["Varme"], "10.9.9.9:80": ["Ekstra"]})
    _wait(state2, GOOD)
    assert svc2.status()["checks"]["unchecked"] == ["Ekstra"]


def test_request_carries_only_valid_probe_entries(tmp_path):
    cfg = netconfig.validate_network({"interface": "ens3", "mode": "static", "ip": "10.1.1.50", "prefix": 24, "gateway": "10.1.1.1"})
    text = netconfig.build_request(cfg, "admin", "1", ["10.1.1.34:80", "evil;x:80", "plc.lokal:443"])
    assert "PLCS=10.1.1.34:80,plc.lokal:443\n" in text
    svc, state = _service(tmp_path, {"10.1.1.34:80": ["Varme"]})
    svc.request_apply(cfg, "admin")
    assert "PLCS=10.1.1.34:80\n" in (tmp_path / "data" / "config" / "network.request").read_text(encoding="utf-8")


def test_status_shows_the_checks_with_plc_names_only_while_waiting(tmp_path):
    svc, state = _service(tmp_path, {"10.1.1.34:80": ["Varme"]})
    _wait(state, GOOD)
    c = svc.status()["checks"]
    assert c["ok"] is True and c["problems"] == [] and c["plcs"] == [{"endpoint": "10.1.1.34:80", "ok": True, "names": ["Varme"]}]
    (state / "status.json").write_text(json.dumps({"state": "confirmed", "message": "", "ts": 1}))
    assert svc.status()["checks"] is None


def test_confirm_needs_an_active_choice_when_the_checks_failed(tmp_path):
    svc, state = _service(tmp_path, {"10.1.1.34:80": ["Varme"]})
    bad = {**GOOD, "ok": False, "arp": "fail", "plcs": [{"endpoint": "10.1.1.34:80", "ok": False}]}
    _wait(state, bad)
    st = svc.status()
    assert st["checks"]["ok"] is False and any("ARP" in p for p in st["checks"]["problems"]) and any("Varme" in p for p in st["checks"]["problems"])
    with pytest.raises(ServiceError) as exc:
        svc.confirm()
    assert exc.value.status == 409 and "ARP" in exc.value.message and "Varme" in exc.value.message
    assert not (tmp_path / "data" / "config" / "network.confirm").exists()
    svc.confirm(override=True)
    assert (tmp_path / "data" / "config" / "network.confirm").exists()


def test_confirm_without_problems_or_without_a_check_needs_no_override(tmp_path):
    svc, state = _service(tmp_path)
    _wait(state, GOOD)
    svc.confirm()
    (tmp_path / "data" / "config" / "network.confirm").unlink()
    (state / "netcheck.json").unlink()                          # en ældre hjælper uden kontrol
    assert svc.status()["checks"] is None
    svc.confirm()
    assert (tmp_path / "data" / "config" / "network.confirm").exists()


def test_a_corrupt_check_file_never_blocks_or_crashes(tmp_path):
    svc, state = _service(tmp_path)
    _wait(state)
    (state / "netcheck.json").write_text("{ikke json")
    assert svc.status()["checks"] is None


def test_api_confirm_requires_override_and_audits_it(tmp_path):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    state = tmp_path / "net"
    state.mkdir()
    (state / "enabled").write_text("")
    s = Settings(data_dir=tmp_path / "d", net_state_dir=state, poll_fast_s=0.05, poll_slow_s=0.2, frontend_dir=tmp_path / "nope",
                 admin_password="test-admin-pw-1", backup_hours=0)
    with TestClient(create_app(s)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pw-1"})
        _wait(state, {**GOOD, "ok": False, "arp": "fail"})
        r = c.post("/api/system/config/network/confirm")
        assert r.status_code == 409 and "ARP" in r.json()["error"]
        assert c.post("/api/system/config/network/confirm", json={"override": "ja"}).status_code == 422
        r = c.post("/api/system/config/network/confirm", json={"override": True})
        assert r.status_code == 200, r.text
        rows = c.app.state.audit_service.list(50, "system.config.network.confirm")
        assert rows and rows[0]["detail"].get("override") is True and rows[0]["detail"]["problems"]
