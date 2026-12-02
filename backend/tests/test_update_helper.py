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
from tests import sigkeys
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
        self.keys = sigkeys.install_key(tmp_path / "keys")          # udgiverens nøgle (SIK-4): engangsnøglen fra tests/sigkeys.py

    def sign(self, pkg: Path, key=sigkeys.KEY, kind: str = "ota") -> str:
        """Læg signaturen ved siden af den klargjorte pakke, som tjenesten gør (staged.tar.sig)."""
        sig = sigkeys.ota_signature(pkg, key, kind=kind)
        (self.updates / "staged.tar.sig").write_text(sig + "\n", encoding="ascii")
        return sig

    def run(self, **extra: str) -> subprocess.CompletedProcess:
        env = {"PATH": os.environ["PATH"], "DATA": self.data.as_posix(), "STATE": self.state.as_posix(), "APP": self.app.as_posix(),
               "KEYS": self.keys.as_posix(), **extra}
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
    helper.sign(pkg)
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
    assert "Signaturen er godkendt" in helper.log() and not (helper.updates / "staged.tar.sig").exists()
    assert not list(helper.state.glob("*.sig*")) and not list(helper.state.glob("*.sigmsg"))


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
    (svc.dir / "staged.tar.sig").write_text("x")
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


# ------------------------------------------------------------------ signatur og nedgraderingsværn i root-hjælperen (SIK-4)

def _signed_case(helper, variant: str) -> dict:
    """Pakke uden install.sh: når signaturen godkendes, standser hjælperen først ved 'mangler deploy/install.sh' (intet køres)."""
    pkg = make_tar(helper.updates / "staged.tar", "1.2.3", "0002", drop=("deploy/install.sh",))
    if variant == "signed":
        helper.sign(pkg)
    elif variant == "other_key":
        helper.sign(pkg, sigkeys.OTHER)
    elif variant == "kind_llm":
        helper.sign(pkg, kind="llm")
    elif variant == "changed":
        helper.sign(make_tar(helper.state.parent / "andet.tar", "1.2.3", "0002"))     # signatur for en anden pakke
    elif variant == "garbage":
        (helper.updates / "staged.tar.sig").write_text("$(touch /tmp/x)", encoding="ascii")
    helper.request(req(sha256_of(pkg), version="1.2.3", build="0002"))
    helper.run()
    return helper.status()


def test_a_signed_package_passes_the_signature_check(helper):
    st = _signed_case(helper, "signed")
    assert st["state"] == "failed" and "install.sh" in st["message"], st
    assert f"udgivernøgle {sigkeys.KEY_NAME}" in helper.log()


@pytest.mark.parametrize("variant", ["unsigned", "other_key", "kind_llm", "changed", "garbage"])
def test_a_package_without_a_valid_signature_is_refused_before_anything_is_unpacked(helper, variant):
    st = _signed_case(helper, variant)
    assert st["state"] == "failed" and "ikke signeret af udgiveren" in st["message"], (variant, st)
    assert "install.sh" not in st["message"] and "touch" not in json.dumps(st) + helper.log()
    assert not any(p.name.startswith("work.") for p in helper.state.iterdir())          # intet pakket ud
    assert not list(helper.state.glob("*.tar")) and not (helper.updates / "staged.tar.sig").exists()


def test_a_key_directory_that_is_missing_or_empty_refuses_everything(helper, tmp_path):
    pkg = make_tar(helper.updates / "staged.tar", "1.2.3", "0002", drop=("deploy/install.sh",))
    helper.sign(pkg)
    helper.request(req(sha256_of(pkg), version="1.2.3", build="0002"))
    helper.run(KEYS=(tmp_path / "ingen").as_posix())
    assert "nøglemappen findes ikke" in helper.status()["message"]


def test_a_lower_build_than_the_running_one_is_refused_even_when_signed(helper):
    (helper.app / "version.json").write_text('{"version": "1.2.3", "build": "0005"}', encoding="utf-8")
    pkg = make_tar(helper.updates / "staged.tar", "1.2.4", "0004")
    helper.sign(pkg)
    helper.request(req(sha256_of(pkg), version="1.2.4", build="0004"))
    helper.run()
    st = helper.status()
    assert st["state"] == "failed" and "nedgradering afvises" in st["message"] and "rollback" in st["message"]
    assert not any(p.name.startswith("work.") for p in helper.state.iterdir())


def _sign_text(helper, version: str, build: str, sha: str) -> None:
    """Signér hjælperens tekst for netop disse felter (som udgiveren gør for version/build i pakken)."""
    from app.services import signing
    (helper.updates / "staged.tar.sig").write_text(sigkeys.sign(signing.ota_message(version, build, sha)), encoding="ascii")


def test_a_package_whose_version_json_differs_from_the_signed_version_is_refused_after_unpacking(helper):
    """Signaturen binder anmodningens version/build; siger pakkens version.json noget andet, afvises den, før noget køres."""
    pkg = make_tar(helper.updates / "staged.tar", "1.2.4", "0002")
    _sign_text(helper, "1.2.3", "0002", sha256_of(pkg))
    helper.request(req(sha256_of(pkg), version="1.2.3", build="0002"))
    helper.run()
    st = helper.status()
    assert "Signaturen er godkendt" in helper.log() and "svarer ikke til den godkendte" in st["message"], st


def test_a_request_with_another_build_than_the_signed_one_is_refused(helper):
    pkg = make_tar(helper.updates / "staged.tar", "1.2.3", "0002")
    helper.sign(pkg)                                                     # signeret for build 0002
    helper.request(req(sha256_of(pkg), version="1.2.3", build="0003"))  # tjenesten beder om "0003"
    helper.run()
    assert "ikke signeret af udgiveren" in helper.status()["message"]


def _unix_modes(tmp_path) -> bool:
    """Kan sh se en fils rettigheder (0600)? Ikke i Git Bash på Windows — dér springes testene over (kørt i WSL og CI)."""
    sh = Helper.__init__.__globals__["_sh"]()
    f = tmp_path / "mode-probe"
    f.write_text("x")
    os.chmod(f, 0o600)
    r = subprocess.run([sh, "-c", 'stat -c %a "$0"', f.as_posix()], capture_output=True, text=True)
    return r.stdout.strip() == "600"


def _allow(helper, sha: str, until: int | None = None, mode: int = 0o600) -> Path:
    import time as _t
    helper.state.mkdir(exist_ok=True)
    m = helper.state / "allow-unsigned"
    m.write_text(f"{until if until is not None else int(_t.time()) + 600} {sha}\n", encoding="ascii")
    os.chmod(m, mode)
    (helper.state / "allow-unsigned.info").write_text(m.read_text(), encoding="ascii")
    return m


def _unsigned_sha() -> str:
    """SHA256 af pakken, _signed_case lægger klar (make_tar er deterministisk)."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        return sha256_of(make_tar(Path(d) / "x.tar", "1.2.3", "0002", drop=("deploy/install.sh",)))


def test_allow_unsigned_lets_exactly_this_one_package_through_once_and_is_logged(helper, tmp_path):
    if not _unix_modes(tmp_path):
        pytest.skip("sh kan ikke se filrettigheder her (testes i WSL/CI)")
    _allow(helper, _unsigned_sha())
    st = _signed_case(helper, "unsigned")
    assert "install.sh" in st["message"], st                                            # forbi signaturkontrollen
    assert "IKKE godkendt af en udgivernøgle" in helper.log() and "allow-unsigned" in helper.log()
    assert not (helper.state / "allow-unsigned").exists() and not (helper.state / "allow-unsigned.info").exists()
    st = _signed_case(helper, "unsigned")                                               # næste gang: afvist igen
    assert "ikke signeret" in st["message"]


def test_allow_unsigned_for_another_package_is_not_used_but_deleted(helper, tmp_path):
    if not _unix_modes(tmp_path):
        pytest.skip("sh kan ikke se filrettigheder her (testes i WSL/CI)")
    _allow(helper, "f" * 64)
    st = _signed_case(helper, "unsigned")
    assert "ikke signeret" in st["message"] and "gælder en anden pakke" in helper.log()
    assert not (helper.state / "allow-unsigned").exists()


def test_allow_unsigned_is_deleted_even_when_the_package_is_signed(helper, tmp_path):
    _allow(helper, _unsigned_sha())
    st = _signed_case(helper, "signed")
    assert "install.sh" in st["message"] and not (helper.state / "allow-unsigned").exists()


@pytest.mark.parametrize("bad", ["mode_644", "expired", "far_future", "garbage", "symlink"])
def test_a_bogus_allow_unsigned_marker_is_deleted_and_not_used(helper, tmp_path, bad):
    import time as _t
    sha = _unsigned_sha()
    if bad == "mode_644":
        _allow(helper, sha, mode=0o644)                                 # (også: ikke root-ejet → samme gren i hjælperen)
    elif bad == "expired":
        _allow(helper, sha, until=int(_t.time()) - 5)
    elif bad == "far_future":
        _allow(helper, sha, until=int(_t.time()) + 99999)
    elif bad == "garbage":
        _allow(helper, sha).write_text("$(touch /tmp/x)", encoding="ascii")
    else:
        target = tmp_path / "andet"
        target.write_text(f"{int(_t.time()) + 600} {sha}\n")
        helper.state.mkdir(exist_ok=True)
        try:
            (helper.state / "allow-unsigned").symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks kræver rettigheder her (testet i WSL)")
    st = _signed_case(helper, "unsigned")
    assert "ikke signeret" in st["message"] and not (helper.state / "allow-unsigned").exists()
    assert "touch" not in helper.log()


@pytest.mark.parametrize("kind", ["symlink", "fifo", "hardlink", "dir"])
def test_a_signature_file_that_is_not_a_plain_file_is_refused(helper, tmp_path, kind):
    pkg = make_tar(helper.updates / "staged.tar", "1.2.3", "0002", drop=("deploy/install.sh",))
    real = tmp_path / "rigtig.sig"
    good = sigkeys.ota_signature(pkg)
    real.write_text(good, encoding="ascii")
    sig = helper.updates / "staged.tar.sig"
    try:
        if kind == "symlink":
            sig.symlink_to(real)
        elif kind == "fifo":
            os.mkfifo(sig)
        elif kind == "hardlink":
            os.link(real, sig)
        else:
            sig.mkdir()
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip(f"{kind} kan ikke oprettes her (testet i WSL)")
    helper.request(req(sha256_of(pkg), version="1.2.3", build="0002"))
    helper.run()
    st = helper.status()
    assert st["state"] == "failed" and "signatur" in st["message"] and ("almindelig fil" in st["message"] or "hardlink" in st["message"]), st
    assert real.read_text(encoding="ascii") == good                                     # intet fulgt eller ændret
    assert not any(p.name.startswith("work.") for p in helper.state.iterdir())


def test_the_signature_and_downgrade_checks_come_before_root_reads_anything_in_the_package():
    text = (REPO / "deploy" / "apply-update.sh").read_text(encoding="utf-8")
    sha_check = text.index('[ "$GOT" = "$SHA" ] || fail "Pakkens kopi har ikke den godkendte kontrolsum')
    first_tar = text.index("tar --force-local")
    assert sha_check < text.index("if verify_sig; then") < first_tar and text.index("nedgradering afvises") < first_tar
    assert "-xOf" not in text                                            # root læser intet i pakken før signaturen
    assert "SCADA_KEYS_TRUSTED=1" in text and "openssl pkeyutl -verify -pubin" in text
    llm = (REPO / "deploy" / "apply-llm.sh").read_text(encoding="utf-8")
    assert llm.index('LLM-pakkens SHA256 passer ikke') < llm.index("openssl pkeyutl -verify") < llm.index("tar --force-local")
    assert "-xOf" not in llm
