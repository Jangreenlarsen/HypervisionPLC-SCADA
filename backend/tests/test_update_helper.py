"""SIK-1: root-hjælperen til OTA (deploy/apply-update.sh) — felt-validering, flytning af anmodning og pakke ind i en root-ejet
mappe, ingen skrivning i tjenestens mappe — og at tjenesten læser status fra både den nye og den gamle placering.

Scriptet køres med mapper i tmp_path (DATA, STATE, APP overstyres) og standses før install.sh, så intet på maskinen røres.
Symlink-testene springes over på Windows (kræver rettigheder); de er kørt i WSL (se rapporten)."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import updates
from app.services.updates import latest_status
from tests.test_updates import make_tar

REPO = Path(__file__).resolve().parents[2]
SHA = "a" * 64


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sh() -> str | None:
    git_sh = Path("C:/Program Files/Git/usr/bin/sh.exe")
    return str(git_sh) if git_sh.exists() else shutil.which("sh")


class Helper:
    def __init__(self, tmp_path: Path):
        self.sh = _sh()
        if self.sh is None:
            pytest.skip("sh findes ikke på denne maskine")
        probe = subprocess.run([self.sh, "-c", 'id -u; stat -c %u "$0"', tmp_path.as_posix()], capture_output=True, text=True)
        ids = probe.stdout.split()
        if probe.returncode != 0 or len(ids) != 2 or ids[0] != ids[1]:
            pytest.skip("sh kan ikke afgøre filejerskab her (testes i WSL/Linux)")
        self.data = tmp_path / "data"
        self.updates = self.data / "updates"
        self.state = tmp_path / "state"
        self.app = tmp_path / "app"
        self.updates.mkdir(parents=True)
        self.app.mkdir()
        (self.app / "version.json").write_text('{"version": "1.0.0", "build": "0001"}', encoding="utf-8")

    def run(self) -> subprocess.CompletedProcess:
        env = {"PATH": os.environ["PATH"], "DATA": self.data.as_posix(), "STATE": self.state.as_posix(), "APP": self.app.as_posix()}
        return subprocess.run([self.sh, str(REPO / "deploy" / "apply-update.sh")], capture_output=True, text=True, timeout=60, env=env)

    def request(self, text: str) -> None:
        (self.updates / "apply.request").write_bytes(text.encode("utf-8"))

    def status(self) -> dict:
        return json.loads((self.state / "status.json").read_text(encoding="utf-8"))

    def log(self) -> str:
        return (self.state / "update.log").read_text(encoding="utf-8")


@pytest.fixture
def helper(tmp_path):
    return Helper(tmp_path)


def req(sha=SHA, by="admin", version="1.2.3", build="0001") -> str:
    return f"SHA256={sha}\nBY={by}\nVERSION={version}\nBUILD={build}\n"


@pytest.mark.parametrize("bad,raw", [
    (req(sha="a" * 63), "aaaaaaaa"),                                     # for kort kontrolsum
    (req(sha="A" * 64), "AAAAAAAA"),                                     # store bogstaver
    (req(version="1.2"), "1.2"),                                         # ikke semver
    (req(version="1.2.3; rm -rf /"), "rm -rf"),                          # shell-injektion
    (req(version="1.2.3.4.5"), "1.2.3.4.5"),
    (req(build="12x"), "12x"),
    (req(build="1234567"), "1234567"),                                   # for mange cifre
    (req(by="a b"), "a b"),                                              # mellemrum i brugernavn
    (req(by="$(touch /tmp/x)"), "touch"),
    (req(by='x","ts":1,"by":"y'), '"ts":1'),                             # JSON-injektion i status.json
    (req(by="a" * 65), "a" * 65),
    (f"SHA256={SHA}\nBY=admin\nBUILD=0001\n", "zzz"),                    # manglende felt
    ("", "zzz"),
])
def test_an_invalid_field_rejects_the_request_with_a_fixed_text_and_is_never_echoed(helper, bad, raw):
    (helper.updates / "staged.tar").write_bytes(b"x")
    helper.request(bad)
    helper.run()
    st = helper.status()
    assert st["state"] == "failed" and "ugyldig" in st["message"]
    assert st["to"] == "? build ?" and st["by"] == "ukendt"
    assert raw not in helper.log() + json.dumps(st)
    assert not (helper.updates / "apply.request").exists()               # fjernet fra tjenestens mappe (ellers udløses .path igen)
    assert not (helper.state / "request.work").exists()


def test_valid_fields_pass_validation_and_the_checksum_is_checked_on_the_roots_own_copy(helper):
    pkg = make_tar(helper.updates / "staged.tar", "1.2.3.4", "123456", drop=("deploy/install.sh",))
    helper.request(req(sha256_of(pkg), by="Jan.Green@x-1_2", version="1.2.3.4", build="123456"))
    helper.run()
    st = helper.status()
    # kontrolsummen passede og pakken blev udpakket — standsningen kommer først ved den manglende install.sh
    assert st["state"] == "failed" and "install.sh" in st["message"], st
    assert st["by"] == "Jan.Green@x-1_2" and st["to"] == "1.2.3.4 build 123456"
    # begge filer er flyttet ud af tjenestens mappe, og root har intet skrevet dér
    assert not (helper.updates / "apply.request").exists() and not (helper.updates / "staged.tar").exists()
    assert not (helper.updates / "status.json").exists() and not (helper.updates / "update.log").exists()
    assert not list(helper.updates.glob("*.tmp"))
    assert not list(helper.state.glob("*.tar")) and not (helper.state / "request.work").exists()


def test_a_checksum_that_differs_from_the_approved_one_stops_before_unpacking(helper):
    make_tar(helper.updates / "staged.tar", "1.2.3", "0001")
    helper.request(req("b" * 64))
    helper.run()
    st = helper.status()
    assert st["state"] == "failed" and "kontrolsum" in st["message"]
    assert not any(p.name.startswith("work.") for p in helper.state.iterdir())      # ingen udpakning/arbejdsmappe
    assert not list(helper.state.glob("*.tar"))


def test_a_swapped_package_is_caught_because_the_checksum_is_of_the_bytes_the_root_copied(helper):
    """Tjenesten bytter filen EFTER at have bedt om installation af en anden pakke: kontrolsummen i anmodningen svarer ikke."""
    good = make_tar(helper.updates / "good.tar", "1.2.3", "0001")
    sha_good = sha256_of(good)
    make_tar(helper.updates / "staged.tar", "9.9.9", "9999")             # en anden pakke ligger i stedet
    helper.request(req(sha_good))
    helper.run()
    assert "kontrolsum" in helper.status()["message"]


def test_a_missing_package_is_reported(helper):
    helper.request(req())
    helper.run()
    assert helper.status()["state"] == "failed" and "findes ikke" in helper.status()["message"]


def test_a_request_that_is_not_a_regular_file_is_refused(helper):
    (helper.updates / "apply.request").mkdir()
    helper.run()
    st = helper.status()
    assert st["state"] == "failed" and "almindelig fil" in st["message"]
    assert not (helper.updates / "apply.request").exists()


def test_a_symlinked_request_or_package_is_refused_and_never_followed(helper, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text(req(), encoding="utf-8")
    try:
        (helper.updates / "apply.request").symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks kræver rettigheder her (testet i WSL)")
    helper.run()
    st = helper.status()
    assert st["state"] == "failed" and "almindelig fil" in st["message"]
    assert secret.read_text(encoding="utf-8") == req()
    target = make_tar(tmp_path / "t.tar", "1.2.3", "0001")
    (helper.updates / "staged.tar").symlink_to(target)
    helper.request(req(sha256_of(target)))
    helper.run()
    assert "almindelig fil" in helper.status()["message"] and target.exists()


def test_a_hardlinked_request_is_refused(helper, tmp_path):
    other = tmp_path / "other.txt"
    other.write_text(req(), encoding="utf-8")
    try:
        os.link(other, helper.updates / "apply.request")
    except (OSError, NotImplementedError):
        pytest.skip("hardlinks kan ikke oprettes her")
    helper.run()
    assert "hardlink" in helper.status()["message"]


def test_the_helper_only_writes_status_and_log_in_its_own_directory():
    text = (REPO / "deploy" / "apply-update.sh").read_text(encoding="utf-8")
    assert "STATUS=$W/status.json" in text and "LOG=$W/update.log" in text
    assert "$U/status" not in text and "$U/update.log" not in text and '"$U/' not in text.replace('"$U/staged.json"', "")
    install = (REPO / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "install -d -o root -g scada -m 2750 /var/lib/hypervisionplc-scada-update" in install
    unit = (REPO / "deploy" / "hypervisionplc-scada-update.service").read_text(encoding="utf-8")
    assert "PrivateTmp=yes" in unit


# ------------------------------------------------------------------ tjenesten læser status fra ny og gammel placering

def _status(path: Path, state: str, ts: float, message: str = "x") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "status.json").write_text(json.dumps({"state": state, "message": message, "from": "a", "to": "b", "by": "u", "ts": ts}), encoding="utf-8")


def _svc(tmp_path) -> updates.UpdateService:
    return updates.UpdateService(tmp_path / "data", backups=None, current=lambda: {"version": "5.0.0", "build": "0100"},
                                 state_dir=tmp_path / "state")


def test_status_is_read_from_the_root_directory(tmp_path):
    svc = _svc(tmp_path)
    _status(svc.state, "done", 9e9, "ny placering")
    (svc.state / "update.log").write_text("fra roden\n", encoding="utf-8")
    s = svc.status()
    assert s["state"] == "done" and s["last"]["message"] == "ny placering" and s["log"] == ["fra roden"]


def test_status_falls_back_to_the_old_location_for_an_update_run_by_an_older_helper(tmp_path):
    svc = _svc(tmp_path)
    _status(svc.dir, "rolled_back", 9e9, "gammel placering")
    (svc.dir / "update.log").write_text("fra den gamle\n", encoding="utf-8")
    s = svc.status()
    assert s["state"] == "rolled_back" and s["last"]["message"] == "gammel placering" and s["log"] == ["fra den gamle"]


def test_the_newest_status_wins_when_both_locations_have_one(tmp_path):
    svc = _svc(tmp_path)
    _status(svc.state, "done", 9e9 - 100, "gammel i roden")
    _status(svc.dir, "queued", 9e9, "ny anmodning fra tjenesten")      # tjenesten har lige bedt om en ny opdatering
    assert svc.status()["last"]["message"] == "ny anmodning fra tjenesten"
    _status(svc.state, "applying", 9e9 + 5, "hjælperen arbejder")
    assert svc.status()["last"]["message"] == "hjælperen arbejder"
    (svc.state / "status.json").write_text("ikke json", encoding="utf-8")          # ødelagt fil ignoreres
    assert svc.status()["last"]["message"] == "ny anmodning fra tjenesten"


def test_status_without_any_status_file_is_idle_and_latest_status_handles_missing_dirs(tmp_path):
    s = _svc(tmp_path).status()
    assert s["state"] == "idle" and s["last"] is None and s["log"] == []
    assert latest_status(tmp_path / "findes-ikke") == (None, None)


def test_queued_is_written_with_an_integer_ts_so_the_helpers_status_wins_in_the_same_second(tmp_path, monkeypatch):
    """Hjælperen skriver `date +%s` (heltal). Skrives 'queued' med en float (1000.7) vinder den over hjælperens fejl (1000)
    i samme sekund, og UI'et hænger på 'i gang'. Nu: heltal, og ved lige ts vinder den root-ejede mappe."""
    svc = _svc(tmp_path)
    monkeypatch.setattr(updates.time, "time", lambda: 1_000_000.7)
    svc.state.mkdir(parents=True)
    (svc.dir / "staged.json").write_text(json.dumps({"version": "9.9.9", "build": "0001", "sha256": "a" * 64}), encoding="utf-8")
    (svc.dir / "staged.tar").write_bytes(b"x")
    (svc.dir / "enabled").write_text("")

    class Backups:
        def save_to_server(self, *_a):
            return "scada-pre-update-x.json"
    svc.backups = Backups()
    svc.apply("a" * 64, "admin", reinstall=True)
    queued = json.loads((svc.dir / "status.json").read_text(encoding="utf-8"))
    assert queued["ts"] == 1_000_000 and isinstance(queued["ts"], int)
    # hjælperen melder en fejl i samme sekund (heltal): den skal vinde
    (svc.dir / "apply.request").unlink()
    (svc.state / "status.json").write_text(json.dumps({"state": "failed", "message": "fejlede", "from": "a", "to": "b", "by": "u", "ts": 1_000_000}), encoding="utf-8")
    assert svc.status()["state"] == "failed" and not svc.status()["busy"]


def test_a_symlinked_updates_directory_is_refused_and_nothing_is_moved_or_deleted(helper, tmp_path):
    real = tmp_path / "andetsteds"
    real.mkdir()
    (real / "apply.request").write_text(req(), encoding="utf-8")
    (real / "staged.tar").write_bytes(b"pakke")
    (real / "staged.json").write_text("{}", encoding="utf-8")
    helper.updates.rmdir()
    try:
        helper.updates.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks kræver rettigheder her (testet i WSL)")
    helper.run()
    assert helper.status()["state"] == "failed" and "symlink" in helper.status()["message"]
    assert sorted(p.name for p in real.iterdir()) == ["apply.request", "staged.json", "staged.tar"]      # intet flyttet eller slettet


def test_the_staged_marker_is_removed_as_soon_as_the_package_is_taken_and_kept_when_the_request_is_invalid(helper):
    pkg = make_tar(helper.updates / "staged.tar", "1.2.3", "0001", drop=("deploy/install.sh",))
    (helper.updates / "staged.json").write_text("{}", encoding="utf-8")
    helper.request(req(SHA + "x"))                                       # ugyldig anmodning: pakke OG markør bevares
    helper.run()
    assert (helper.updates / "staged.tar").exists() and (helper.updates / "staged.json").exists()
    helper.request(req(sha256_of(pkg), version="1.2.3"))                 # gyldig, men pakken mangler install.sh: den er forbrugt
    helper.run()
    assert not (helper.updates / "staged.tar").exists() and not (helper.updates / "staged.json").exists()


def test_the_helper_checks_the_checksum_of_its_own_copy_again_because_sh_has_no_pipefail():
    text = (REPO / "deploy" / "apply-update.sh").read_text(encoding="utf-8")
    assert text.count('sha256sum "$PKG"') == 1 and text.index('sha256sum "$PKG"') < text.index('tar --force-local -xf "$PKG"')
