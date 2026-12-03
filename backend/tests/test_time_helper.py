"""TID-3: root-hjælperne deploy/apply-time.sh (chrony-drop-in og tidszone) og deploy/time-info.py (status), kørt med falske chronyd,
systemctl, timedatectl og chronyc. Hjælperen skal validere STRENGT: intet fra anmodningen når chrony's opsætning uden at være gyldigt."""

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SH = shutil.which("sh")
DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
APPLY = DEPLOY / "apply-time.sh"
needs_sh = pytest.mark.skipif(SH is None, reason="sh findes ikke")

FAKE_CHRONYD = """#!/bin/sh
echo "chronyd $@" >> "$FAKE_LOG"
if [ "$1" = "-p" ]; then
    [ -n "${FAKE_NO_P:-}" ] && exit 1
    [ "$3" = "/dev/null" ] && exit 0
    [ -n "${FAKE_BAD_SYNTAX:-}" ] && { echo "Invalid directive" >&2; exit 1; }
    cat "$3"
    d=$(sed -n 's/^confdir[[:space:]]*//p' "$3" | head -n 1)
    [ -n "$d" ] && [ -z "${FAKE_HIDE_DROPIN:-}" ] && cat "$d"/*.conf 2>/dev/null
    exit 0
fi
exit 0
"""
FAKE_SYSTEMCTL = """#!/bin/sh
echo "systemctl $@" >> "$FAKE_LOG"
case "$1" in
  restart)
      if [ -n "${FAKE_RESTART_FAIL_ONCE:-}" ] && [ ! -f "$FAKE_LOG.failed" ]; then : > "$FAKE_LOG.failed"; exit 1; fi
      [ -n "${FAKE_RESTART_FAIL:-}" ] && exit 1
      exit 0 ;;
esac
exit 0
"""
FAKE_TIMEDATECTL = """#!/bin/sh
echo "timedatectl $@" >> "$FAKE_LOG"
case "$1" in
  show) case "$3" in Timezone) cat "$FAKE_TZ" 2>/dev/null || echo UTC ;; esac ;;
  set-timezone) printf '%s\\n' "$2" > "$FAKE_TZ" ;;
esac
exit 0
"""


@pytest.fixture
def box(tmp_path):
    for d in ("config", "state", "etc/chrony/conf.d", "zoneinfo/Europe", "zoneinfo/America"):
        (tmp_path / d).mkdir(parents=True)
    for z in ("Europe/Copenhagen", "Europe/London", "America/New_York", "UTC"):
        (tmp_path / "zoneinfo" / z).write_bytes(b"TZif2")
    posix = tmp_path.as_posix()          # (MSYS-sh på Windows forstår skråstreger, ikke omvendte)
    (tmp_path / "etc/chrony/chrony.conf").write_text(f"pool 2.debian.pool.ntp.org iburst\nconfdir {posix}/etc/chrony/conf.d\n", newline="\n")
    for name, body in (("fake-chronyd", FAKE_CHRONYD), ("fake-systemctl", FAKE_SYSTEMCTL), ("fake-timedatectl", FAKE_TIMEDATECTL)):
        p = tmp_path / name
        p.write_text(body, newline="\n")
        p.chmod(0o755)
    env = {**os.environ, "DATA": posix, "STATE": f"{posix}/state", "CHRONYD": f"{posix}/fake-chronyd",
           "SYSTEMCTL": f"{posix}/fake-systemctl", "TIMEDATECTL": f"{posix}/fake-timedatectl",
           "DROPIN": f"{posix}/etc/chrony/conf.d/hypervisionplc-scada.conf", "CHRONYCONF": f"{posix}/etc/chrony/chrony.conf",
           "ZONEINFO": f"{posix}/zoneinfo", "FAKE_LOG": f"{posix}/calls.log", "FAKE_TZ": f"{posix}/tz", "INFO": f"{posix}/nope.py"}
    return tmp_path, env


def request(tmp, **kw):
    v = {"ID": "abc123", "BY": "admin", "SERVERS": "", "ONLY": "0", "SERVE": "0", "ALLOW": "", "EMERGENCY": "0", "TIMEZONE": "Europe/Copenhagen", **kw}
    (tmp / "config" / "time.request").write_text("".join(f"{k}={x}\n" for k, x in v.items()), newline="\n")


def run(tmp, env, **extra):
    subprocess.run([SH, str(APPLY)], env={**env, **extra}, check=False, timeout=60)
    return json.loads((tmp / "state" / "time-apply.json").read_text(encoding="utf-8", errors="replace"))


def calls(tmp):
    p = tmp / "calls.log"
    return p.read_text().splitlines() if p.exists() else []


def dropin(tmp):
    p = tmp / "etc/chrony/conf.d/hypervisionplc-scada.conf"
    return p.read_text(encoding="utf-8") if p.exists() else None


@needs_sh
def test_gyldig_opsaetning_skriver_dropin_genstarter_chrony_og_saetter_tidszone(box):
    tmp, env = box
    request(tmp, SERVERS="ntp1.example.dk,10.1.1.5", SERVE="1", ALLOW="10.1.1.0/24,192.168.7.0/24", EMERGENCY="1")
    res = run(tmp, env)
    assert res["state"] == "ok" and res["id"] == "abc123" and res["by"] == "admin" and res["chrony"] == "ok" and res["timezone"] == "changed"
    text = dropin(tmp)
    lines = [ln for ln in text.splitlines() if not ln.startswith("#")]
    assert lines == ["server ntp1.example.dk iburst prefer", "server 10.1.1.5 iburst prefer", "allow 10.1.1.0/24", "allow 192.168.7.0/24", "ratelimit interval 3 burst 8 leak 2",
                     "local stratum 10 orphan"]
    assert "systemctl restart chrony" in calls(tmp)
    assert (tmp / "tz").read_text().strip() == "Europe/Copenhagen"
    assert not (tmp / "config" / "time.request").exists() and not (tmp / "state" / "time.request.work").exists()
    assert "\r" not in text


@needs_sh
def test_uden_servere_og_uden_tilbud_staar_der_ingen_server_eller_allow(box):
    tmp, env = box
    request(tmp)
    res = run(tmp, env)
    assert res["state"] == "ok"
    assert [ln for ln in dropin(tmp).splitlines() if not ln.startswith("#")] == []   # distributionens pool gælder


@needs_sh
def test_allow_skrives_kun_naar_tilbud_er_slaaet_til(box):
    tmp, env = box
    request(tmp, SERVE="0", ALLOW="10.1.1.0/24", SERVERS="a.example.dk")
    assert run(tmp, env)["state"] == "ok"
    assert "allow" not in dropin(tmp) and "server a.example.dk iburst prefer" in dropin(tmp)


@needs_sh
def test_uaendret_opsaetning_genstarter_ikke_chrony(box):
    tmp, env = box
    request(tmp, SERVERS="a.example.dk")
    run(tmp, env)
    n = calls(tmp).count("systemctl restart chrony")
    request(tmp, SERVERS="a.example.dk", ID="zzz")
    res = run(tmp, env)
    assert res["chrony"] == "unchanged" and res["timezone"] == "unchanged" and res["id"] == "zzz"
    assert calls(tmp).count("systemctl restart chrony") == n


@needs_sh
@pytest.mark.parametrize("field, value", [
    ("SERVERS", "a.example.dk;touch /tmp/x"), ("SERVERS", "-evil"), ("SERVERS", "127.0.0.1"), ("SERVERS", "999.1.1.1"), ("SERVERS", "0.0.0.0"),
    ("SERVERS", "a..b"), ("SERVERS", "localhost"), ("SERVERS", "224.0.0.1"), ("SERVERS", "a b$(id).dk"), ("SERVERS", "x" * 64 + ".dk"),
    ("SERVERS", ",".join(f"s{i}.example.dk" for i in range(9))),
    ("ALLOW", "10.0.0.0/7"), ("ALLOW", "10.0.0.0"), ("ALLOW", "10.0.0.0/24;x"), ("ALLOW", "0.0.0.0/8"), ("ALLOW", "127.0.0.0/8"),
    ("ALLOW", "300.1.1.0/24"), ("ALLOW", "10.0.0.0/33"), ("ALLOW", "10.0.0.0/08"), ("ALLOW", ",".join(f"10.{i}.0.0/16" for i in range(9))),
    ("TIMEZONE", "../etc/passwd"), ("TIMEZONE", "Findes/Ikke"), ("TIMEZONE", "Europe/Copenhagen;x"), ("TIMEZONE", ""), ("TIMEZONE", "Europe/Copenhagen/"),
    ("SERVE", "yes"), ("EMERGENCY", "2"),
])
def test_ugyldig_vaerdi_afvises_foer_noget_roeres(box, field, value):
    tmp, env = box
    serve = "1" if field == "ALLOW" else "0"
    request(tmp, **{"SERVE": serve, "ALLOW": "10.1.1.0/24" if field != "ALLOW" else "", field: value})
    res = run(tmp, env)
    assert res["state"] == "failed" and res["message"]
    assert dropin(tmp) is None
    assert not any(c.startswith("systemctl restart") or c.startswith("timedatectl set") for c in calls(tmp))
    assert not (tmp / "x").exists() and not Path("/tmp/x").exists()


@needs_sh
def test_tilbud_kraever_et_net_og_nodkilde_kraever_tilbud(box):
    tmp, env = box
    request(tmp, SERVE="1", ALLOW="")
    assert run(tmp, env)["state"] == "failed"
    request(tmp, SERVE="0", EMERGENCY="1")
    res = run(tmp, env)
    assert res["state"] == "failed" and "SCADA tilbyder tid" in res["message"]
    assert dropin(tmp) is None


@needs_sh
def test_chrony_der_ikke_kan_starte_gendanner_den_forrige_opsaetning(box):
    tmp, env = box
    request(tmp, SERVERS="gammel.example.dk")
    run(tmp, env)
    before = dropin(tmp)
    request(tmp, SERVERS="ny.example.dk", ID="n2")
    res = run(tmp, env, FAKE_RESTART_FAIL_ONCE="1")
    assert res["state"] == "failed" and res["chrony"] == "failed" and "gendannet" in res["message"]
    assert dropin(tmp) == before
    assert calls(tmp).count("systemctl restart chrony") >= 3     # første kørsel + fejlen + gendannelsen


@needs_sh
def test_gendannelse_uden_forrige_fjerner_dropin(box):
    tmp, env = box
    request(tmp, SERVERS="ny.example.dk")
    res = run(tmp, env, FAKE_RESTART_FAIL="1")
    assert res["state"] == "failed" and dropin(tmp) is None


@needs_sh
def test_syntaksfejl_fra_chrony_afviser_uden_at_roere_noget(box):
    tmp, env = box
    request(tmp, SERVERS="a.example.dk")
    res = run(tmp, env, FAKE_BAD_SYNTAX="1")
    assert res["state"] == "failed" and "afviste" in res["message"] and dropin(tmp) is None
    assert not any(c.startswith("systemctl restart") for c in calls(tmp))


@needs_sh
def test_chronyd_uden_p_springer_syntakstjek_over(box):
    tmp, env = box
    request(tmp, SERVERS="a.example.dk")
    assert run(tmp, env, FAKE_NO_P="1")["state"] == "ok"


@needs_sh
def test_chrony_mangler_men_kun_tidszone_aendres_er_ok(box):
    tmp, env = box
    request(tmp, TIMEZONE="Europe/London")
    res = run(tmp, env, CHRONYD=f"{tmp.as_posix()}/findes-ikke")
    assert res["state"] == "ok" and res["chrony"] == "missing" and res["timezone"] == "changed"


@needs_sh
def test_chrony_mangler_og_tilbud_er_oenske_giver_fejl_med_raad(box):
    tmp, env = box
    request(tmp, SERVE="1", ALLOW="10.1.1.0/24")
    res = run(tmp, env, CHRONYD=f"{tmp.as_posix()}/findes-ikke")
    assert res["state"] == "failed" and res["chrony"] == "missing" and "apt install chrony" in res["message"]
    assert res["timezone"] == "changed" and (tmp / "tz").read_text().strip() == "Europe/Copenhagen"      # tidszonen er uafhængig af chrony


@needs_sh
def test_confdir_tilfoejes_hvis_den_mangler_med_sikkerhedskopi(box):
    tmp, env = box
    (tmp / "etc/chrony/chrony.conf").write_text("pool 2.debian.pool.ntp.org iburst\n", newline="\n")
    request(tmp, SERVERS="a.example.dk")
    assert run(tmp, env)["state"] == "ok"
    conf = (tmp / "etc/chrony/chrony.conf").read_text()
    assert f"confdir {tmp.as_posix()}/etc/chrony/conf.d" in conf and conf.startswith("pool 2.debian.pool.ntp.org iburst\n")
    assert (tmp / "state" / "chrony.conf.bak").read_text() == "pool 2.debian.pool.ntp.org iburst\n"
    request(tmp, SERVERS="b.example.dk", ID="2")
    run(tmp, env)
    lines = (tmp / "etc/chrony/chrony.conf").read_text().splitlines()
    assert sum(1 for ln in lines if ln.startswith("confdir ")) == 1      # ikke tilføjet igen


@needs_sh
def test_symlink_som_anmodning_afvises(box):
    tmp, env = box
    target = tmp / "andet"
    target.write_text("SERVERS=a.example.dk\nSERVE=0\nEMERGENCY=0\nTIMEZONE=Europe/London\n")
    try:
        (tmp / "config" / "time.request").symlink_to(target)
    except OSError:
        pytest.skip("symlinks kan ikke oprettes her")
    res = run(tmp, env)
    assert res["state"] == "failed" and dropin(tmp) is None and not (tmp / "tz").exists()


@needs_sh
def test_ingen_anmodning_goer_intet(box):
    tmp, env = box
    subprocess.run([SH, str(APPLY)], env=env, check=False, timeout=30)
    assert not (tmp / "state" / "time-apply.json").exists() and calls(tmp) == []


@needs_sh
def test_selve_scriptet_er_lf_og_har_ingen_syntaksfejl():
    assert b"\r" not in APPLY.read_bytes() and b"\r" not in (DEPLOY / "time-info.py").read_bytes()
    assert subprocess.run([SH, "-n", str(APPLY)], check=False).returncode == 0


# ---------------------------------------------------------------- time-info.py
def _info():
    spec = importlib.util.spec_from_file_location("time_info", DEPLOY / "time-info.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tracking_parses_og_synkroniseret_kraever_normal_og_stratum():
    ti = _info()
    ok = ti.parse_tracking("C0A80101,192.168.1.1,3,1700000000.1,-0.000012345,0.0000001,0.00001,1.5,0.0,0.1,0.03,0.01,64.5,Normal\n")
    assert ok["synced"] is True and ok["stratum"] == 3 and ok["ref"] == "192.168.1.1" and ok["offset_s"] == pytest.approx(-0.000012345)
    assert ok["local"] is False
    no = ti.parse_tracking("00000000,,0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,Not synchronised\n")
    assert no["synced"] is False and no["stratum"] == 0
    local = ti.parse_tracking("7F7F0101,LOCL,10,1700000000.1,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,Normal\n")
    assert local["local"] is True and local["synced"] is True
    assert ti.parse_tracking("") is None and ti.parse_tracking("a,b,c") is None


def test_sources_og_dropin_parses_og_renser():
    ti = _info()
    src = ti.parse_sources("^,*,10.1.1.1,2,6,377,12,-0.0001,-0.0001,0.0002\n^,+,evil;rm,3,6,377,5,0.001,0.001,0.002\n#,-,x\nstøj\n")
    assert [s["state"] for s in src] == ["*", "+"] and src[1]["address"] == "evilrm" and src[0]["reach"] == 0o377
    d = ti.parse_dropin("# kommentar\nserver a iburst\nallow 10.0.0.0/24\nallow 10.1.0.0/16\nlocal stratum 10 orphan\n")
    assert d == {"allow": 2, "servers": 1, "local": True}


def test_info_skriver_time_json_med_fast_form(tmp_path, monkeypatch):
    ti = _info()
    outputs = {
        ("chronyc", "-n", "-c", "tracking"): "C0A80101,192.168.1.1,3,1700000000.1,-0.0001,0,0,0,0,0,0.03,0.01,64.5,Normal\n",
        ("chronyc", "-n", "-c", "sources"): "^,*,192.168.1.1,2,6,377,12,-0.0001,-0.0001,0.0002\n",
        ("chronyc", "-n", "-c", "clients"): "10.1.1.34,5,0,6,-,-,-,-,-,-\n10.1.1.35,3,0,6,-,-,-,-,-,-\n",
        ("chronyc", "-n", "-c", "serverstats"): "42,0,0,0,0,0,0,0\n",
        ("systemctl", "is-active", "chrony"): "active\n", ("systemctl", "is-active", "systemd-timesyncd"): "inactive\n",
        ("timedatectl", "show", "-p", "NTPSynchronized", "--value"): "yes\n",
        ("timedatectl", "show", "-p", "Timezone", "--value"): "Europe/Copenhagen\n",
    }
    monkeypatch.setattr(ti, "run", lambda argv: outputs.get(tuple(argv)))
    monkeypatch.setattr(ti.shutil, "which", lambda name: "/usr/sbin/" + name)
    monkeypatch.setattr(ti, "CHRONYC", "chronyc")
    monkeypatch.setattr(ti, "CHRONYD", "chronyd")
    monkeypatch.setattr(ti, "SYSTEMCTL", "systemctl")
    monkeypatch.setattr(ti, "TIMEDATECTL", "timedatectl")
    drop = tmp_path / "drop.conf"
    drop.write_text("allow 10.1.1.0/24\n")
    monkeypatch.setattr(ti, "STATE", tmp_path)
    monkeypatch.setattr(ti, "DROPIN", drop)
    monkeypatch.setattr(ti, "firewall", lambda: "none")
    assert ti.main() == 0
    data = json.loads((tmp_path / "time.json").read_text(encoding="utf-8"))
    assert data["chrony_installed"] and data["chrony_active"] and data["serving"] and data["clients"] == 2 and data["ntp_packets"] == 42
    assert data["tracking"]["synced"] is True and data["tracking"]["stratum"] == 3 and data["sources"][0]["state"] == "*"
    assert data["ntp_synchronized"] is True and data["timezone"] == "Europe/Copenhagen" and data["dropin"]["allow"] == 1
    assert not (tmp_path / "time.json.tmp").exists()


def test_info_uden_chrony_melder_ikke_installeret(tmp_path, monkeypatch):
    ti = _info()
    monkeypatch.setattr(ti, "run", lambda argv: None)
    monkeypatch.setattr(ti.shutil, "which", lambda name: None)
    monkeypatch.setattr(ti, "STATE", tmp_path)
    monkeypatch.setattr(ti, "DROPIN", tmp_path / "findes-ikke.conf")
    assert ti.main() == 0
    data = json.loads((tmp_path / "time.json").read_text(encoding="utf-8"))
    assert data["chrony_installed"] is False and data["chrony_active"] is False and data["serving"] is False and data["tracking"] is None


# ---------------------------------------------------------------- reviewer-rettelser
@needs_sh
def test_kun_disse_servere_kommenterer_pool_ud_og_gendanner_den(box):
    tmp, env = box
    conf = tmp / "etc/chrony/chrony.conf"
    posix = tmp.as_posix()
    conf.write_text(f"pool 2.debian.pool.ntp.org iburst\nsourcedir /run/chrony-dhcp\nsourcedir /etc/chrony/sources.d\nkeyfile /etc/chrony/chrony.keys\nconfdir {posix}/etc/chrony/conf.d\n", newline="\n")
    original = conf.read_text()
    request(tmp, SERVERS="intern.example.dk", ONLY="1")
    res = run(tmp, env)
    assert res["state"] == "ok"
    text = conf.read_text()
    assert "#hv-disabled# pool 2.debian.pool.ntp.org iburst" in text and "#hv-disabled# sourcedir /run/chrony-dhcp" in text
    assert "#hv-disabled# sourcedir /etc/chrony/sources.d" in text
    assert "keyfile /etc/chrony/chrony.keys" in text and f"\nconfdir {posix}/etc/chrony/conf.d" in text            # resten røres ikke
    assert (tmp / "state" / "chrony.conf.bak").read_text() == original
    request(tmp, SERVERS="intern.example.dk", ONLY="0", ID="2")
    assert run(tmp, env)["state"] == "ok"
    assert conf.read_text() == original                                           # slås det fra, er chrony.conf præcis som før


@needs_sh
def test_kun_disse_servere_kraever_en_server(box):
    tmp, env = box
    request(tmp, SERVERS="", ONLY="1")
    res = run(tmp, env)
    assert res["state"] == "failed" and dropin(tmp) is None
    assert "#hv-disabled#" not in (tmp / "etc/chrony/chrony.conf").read_text()


@needs_sh
def test_fejlet_genstart_gendanner_ogsaa_chrony_conf(box):
    tmp, env = box
    conf = tmp / "etc/chrony/chrony.conf"
    original = conf.read_text()
    request(tmp, SERVERS="intern.example.dk", ONLY="1")
    res = run(tmp, env, FAKE_RESTART_FAIL_ONCE="1")
    assert res["state"] == "failed" and res["chrony"] == "failed"
    assert conf.read_text() == original and dropin(tmp) is None                  # begge gendannet
    assert not (tmp / "etc/chrony/.chrony.conf.hv-new").exists()


@needs_sh
def test_dropin_der_ikke_laeses_i_den_samlede_opsaetning_giver_fejl_og_gendanner(box):
    tmp, env = box
    conf = tmp / "etc/chrony/chrony.conf"
    conf.write_text("pool 2.debian.pool.ntp.org iburst\n", newline="\n")      # ingen confdir: hjælperen tilføjer den …
    original = conf.read_text()
    request(tmp, SERVERS="a.example.dk")
    res = run(tmp, env, FAKE_HIDE_DROPIN="1")                                    # … men chrony læser alligevel ikke drop-in'en (fx et symlink)
    assert res["state"] == "failed" and "læser ikke" in res["message"]
    assert conf.read_text() == original and dropin(tmp) is None


@needs_sh
def test_tidszonen_sættes_selv_om_chrony_fejler(box):
    tmp, env = box
    request(tmp, SERVERS="a.example.dk", TIMEZONE="Europe/London")
    res = run(tmp, env, FAKE_RESTART_FAIL="1")
    assert res["state"] == "failed" and res["chrony"] == "failed" and res["timezone"] == "changed"
    assert (tmp / "tz").read_text().strip() == "Europe/London"


@needs_sh
def test_169_er_kun_link_local_for_169_254(box):
    tmp, env = box
    request(tmp, SERVERS="169.10.1.1")                                           # 169.x uden for 169.254 er en almindelig adresse
    assert run(tmp, env)["state"] == "ok"
    request(tmp, SERVERS="169.254.1.1", ID="2")
    assert run(tmp, env)["state"] == "failed"


@needs_sh
def test_atomisk_conf_skrivning_efterlader_ingen_midlertidig_fil(box):
    tmp, env = box
    (tmp / "etc/chrony/chrony.conf").write_text("pool x iburst\n", newline="\n")
    request(tmp, SERVERS="a.example.dk")
    run(tmp, env)
    assert not (tmp / "etc/chrony/.chrony.conf.hv-new").exists() and not list((tmp / "etc/chrony/conf.d").glob("*.hv-new"))


FAKE_CHRONYC = """#!/bin/sh
echo "chronyc $@" >> "$FAKE_LOG"
cat "$FAKE_SOURCES" 2>/dev/null
exit 0
"""


def _with_chronyc(tmp, env, sources):
    p = tmp / "fake-chronyc"
    p.write_text(FAKE_CHRONYC, newline="\n")
    p.chmod(0o755)
    (tmp / "sources.txt").write_text(sources, newline="\n")
    return {"CHRONYC": f"{tmp.as_posix()}/fake-chronyc", "FAKE_SOURCES": f"{tmp.as_posix()}/sources.txt", "SOURCES_WAIT": "0"}


@needs_sh
def test_kun_disse_servere_uden_en_naaet_kilde_gendanner_pool(box):
    tmp, env = box
    conf = tmp / "etc/chrony/chrony.conf"
    original = conf.read_text()
    extra = _with_chronyc(tmp, env, "^,?,intern.example.dk,0,6,0,-,0.0,0.0,0.0\n^,x,andet.example.dk,0,6,0,-,0.0,0.0,0.0\n")
    request(tmp, SERVERS="intern.example.dk", ONLY="1")
    res = run(tmp, env, **extra)
    assert res["state"] == "failed" and res["chrony"] == "failed" and "ingen af de angivne servere" in res["message"] and "forrige opsætning er sat tilbage" in res["message"]
    assert conf.read_text() == original and dropin(tmp) is None
    assert "chronyc -n -c sources" in calls(tmp)


@needs_sh
def test_kun_disse_servere_med_en_naaet_kilde_er_ok(box):
    tmp, env = box
    extra = _with_chronyc(tmp, env, "^,?,a.example.dk,0,6,0,-,0.0,0.0,0.0\n^,*,intern.example.dk,2,6,377,5,0.0,0.0,0.0\n")
    request(tmp, SERVERS="intern.example.dk,a.example.dk", ONLY="1")
    assert run(tmp, env, **extra)["state"] == "ok"
    extra = _with_chronyc(tmp, env, "^,+,intern.example.dk,2,6,377,5,0.0,0.0,0.0\n")
    request(tmp, SERVERS="intern.example.dk", ONLY="1", ID="2")
    assert run(tmp, env, **extra)["state"] == "ok"


@needs_sh
def test_uden_kun_disse_servere_ventes_der_ikke_paa_en_kilde(box):
    tmp, env = box
    extra = _with_chronyc(tmp, env, "^,?,a.example.dk,0,6,0,-,0.0,0.0,0.0\n")
    request(tmp, SERVERS="a.example.dk", ONLY="0")
    assert run(tmp, env, **extra)["state"] == "ok"
    assert "chronyc -n -c sources" not in calls(tmp)


@needs_sh
def test_udkommentering_ser_bort_fra_store_og_smaa_bogstaver(box):
    tmp, env = box
    posix = tmp.as_posix()
    conf = tmp / "etc/chrony/chrony.conf"
    conf.write_text(f"POOL 2.debian.pool.ntp.org iburst\n  Server x.example.dk\nSourceDir /run/chrony-dhcp\nconfdir {posix}/etc/chrony/conf.d\n", newline="\n")
    request(tmp, SERVERS="a.example.dk", ONLY="1")
    assert run(tmp, env)["state"] == "ok"
    text = conf.read_text()
    assert "#hv-disabled# POOL 2." in text and "#hv-disabled#   Server x.example.dk" in text and "#hv-disabled# SourceDir /run" in text


@needs_sh
def test_kontrollen_matcher_hele_direktiver_ikke_delstrenge(box):
    tmp, env = box
    posix = tmp.as_posix()
    (tmp / "etc/chrony/chrony.conf").write_text(f"server xa.example.dk iburst\nconfdir {posix}/etc/chrony/conf.d\n", newline="\n")
    request(tmp, SERVERS="a.example.dk")
    res = run(tmp, env, FAKE_HIDE_DROPIN="1")           # chrony ser kun 'server xa.example.dk' — 'a.example.dk' er en delstreng af den
    assert res["state"] == "failed" and "læser ikke" in res["message"] and dropin(tmp) is None


def test_info_tael_udkommenterede_linjer_og_vis_effektive_kilder(tmp_path, monkeypatch):
    ti = _info()
    assert ti.count_disabled("#hv-disabled# pool x\n#hv-disabled# sourcedir y\nserver z\n# kommentar\n") == 2
    assert ti.parse_effective_sources("server intern.example.dk iburst prefer\nPOOL 2.debian.pool.ntp.org iburst\nallow 10.0.0.0/24\nkeyfile x\n") == [
        "server intern.example.dk iburst prefer", "POOL 2.debian.pool.ntp.org iburst"]
    conf = tmp_path / "chrony.conf"
    conf.write_text("#hv-disabled# pool x iburst\nconfdir /etc/chrony/conf.d\n")
    monkeypatch.setattr(ti, "run", lambda argv: "server intern.example.dk iburst prefer\n" if "-p" in argv else None)
    monkeypatch.setattr(ti.shutil, "which", lambda name: "/usr/sbin/" + name)
    monkeypatch.setattr(ti, "STATE", tmp_path)
    monkeypatch.setattr(ti, "DROPIN", tmp_path / "nope.conf")
    monkeypatch.setattr(ti, "CHRONYCONF", conf)
    assert ti.main() == 0
    data = json.loads((tmp_path / "time.json").read_text(encoding="utf-8"))
    assert data["conf_disabled"] == 1 and data["effective_sources"] == ["server intern.example.dk iburst prefer"]
    conf.write_text("pool x iburst\n")
    assert ti.main() == 0
    assert json.loads((tmp_path / "time.json").read_text(encoding="utf-8"))["conf_disabled"] == 0


def test_info_stopper_efter_den_samlede_tidsgraense(monkeypatch):
    ti = _info()
    monkeypatch.setattr(ti, "START", ti.time.monotonic() - ti.BUDGET_S - 1)
    assert ti.run(["echo", "x"]) is None
