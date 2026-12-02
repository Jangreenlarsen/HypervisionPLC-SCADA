"""SIK-4: signerede pakker — signaturteksten, nøglerne, signeringsværktøjet (deploy/sign-package.sh), install.sh's nøgleblok og
scada-tool (allow-unsigned, status, apply med .sig). Engangsnøgler fra tests/sigkeys.py; aldrig udgiverens rigtige nøgle."""

import base64
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from app import tool
from app.services import signing
from app.services.errors import ServiceError
from tests import sigkeys
from tests.test_tool import env, make_db, package  # noqa: F401  (fixture)
from tests.test_updates import make_tar

REPO = Path(__file__).resolve().parents[2]


def _sh() -> str | None:
    git_sh = Path("C:/Program Files/Git/usr/bin/sh.exe")
    return str(git_sh) if git_sh.exists() else shutil.which("sh")


needs_openssl = pytest.mark.skipif(_sh() is None or shutil.which("openssl") is None and not Path("C:/Program Files/Git/usr/bin/openssl.exe").exists(),
                                   reason="sh/openssl findes ikke")


# ------------------------------------------------------------------ teksten og nøglerne

def test_the_signed_texts_are_exactly_as_documented():
    assert signing.ota_message("6.34.0", "0482", "a" * 64) == (
        b"HVSCADA-SIG-1\nkind=ota\nname=scada-6.34.0-b0482.tar\nsha256=" + b"a" * 64 + b"\nversion=6.34.0\nbuild=0482\n")
    assert signing.llm_message("x86_64", "qwen-4b", "b6000", "b" * 64) == (
        b"HVSCADA-SIG-1\nkind=llm\nname=scada-llm-x86_64-qwen-4b-b6000.tar\nsha256=" + b"b" * 64 + b"\nmodel=qwen-4b\nllama_build=b6000\n")
    doc = (REPO / "docs" / "UDGIVELSESPROCES.md").read_text(encoding="utf-8")
    assert "HVSCADA-SIG-1" in doc and "kind=llm" in doc and "llama_build=" in doc


def test_only_safe_regular_ed25519_pem_files_are_keys(tmp_path):
    d = sigkeys.install_key(tmp_path / "keys")
    (d / "ikke-en-nøgle.pem").write_text("x")          # ugyldigt navn (ø)
    (d / "skrald.pem").write_text("-----BEGIN PUBLIC KEY-----\nxx\n-----END PUBLIC KEY-----\n")
    (d / "README.txt").write_text("ignoreres")
    keys, skipped = signing.read_keys(d)
    assert [k.name for k in keys] == [sigkeys.KEY_NAME] and len(skipped) == 2
    assert signing.read_keys(tmp_path / "findes-ikke") == ([], [])
    msg = signing.ota_message("1.0.0", "0001", "c" * 64)
    assert signing.verify(msg, base64.b64decode(sigkeys.sign(msg)), keys).name == sigkeys.KEY_NAME
    assert signing.verify(msg, base64.b64decode(sigkeys.sign(msg, sigkeys.OTHER)), keys) is None
    assert signing.verify(msg + b"x", base64.b64decode(sigkeys.sign(msg)), keys) is None


@pytest.mark.parametrize("raw", ["", "ikke base64!", "QUJD", "A" * 2000, b"\xff\xfe"])
def test_an_invalid_signature_file_gives_a_clear_error(raw):
    with pytest.raises(ServiceError) as e:
        signing.parse_signature(raw)
    assert e.value.status == 400 and ".sig" in e.value.message


def test_check_requires_a_signature_unless_root_allowed_one(tmp_path):
    keys = sigkeys.install_key(tmp_path / "keys")
    state = tmp_path / "state"
    state.mkdir()
    msg = signing.ota_message("1.0.0", "0001", "c" * 64)
    with pytest.raises(ServiceError, match="ikke signeret af udgiveren — vælg også signaturfilen"):
        signing.check(msg, None, keys, state, "x.sig")
    with pytest.raises(ServiceError, match="passer ikke"):
        signing.check(msg, sigkeys.sign(msg, sigkeys.OTHER), keys, state, "x.sig")
    assert signing.check(msg, sigkeys.sign(msg), keys, state, "x.sig")["signed"] is True
    (state / signing.ALLOW_UNSIGNED_INFO).write_text(signing.marker_text(int(time.time()) + 600, "c" * 64))
    assert signing.check(msg, None, keys, state, "x.sig", "c" * 64) == {"signed": False, "key": None, "fingerprint": None,
                                                                       "unsigned_allowed": True}
    with pytest.raises(ServiceError):                     # tilladelsen gælder kun pakken med den SHA256
        signing.check(msg, None, keys, state, "x.sig", "d" * 64)
    with pytest.raises(ServiceError):                     # uden SHA: ingen tilladelse
        signing.check(msg, None, keys, state, "x.sig")
    with pytest.raises(ServiceError):                     # ingen nødudgang, når state_dir er None (LLM-pakker)
        signing.check(msg, None, keys, None, "x.sig")


@needs_openssl
def test_the_short_fingerprint_is_the_same_as_the_documented_openssl_command(tmp_path):
    d = sigkeys.install_key(tmp_path / "keys")
    keys, _ = signing.read_keys(d)
    r = subprocess.run([_sh(), "-c", 'openssl pkey -pubin -in "$1" -outform DER | sha256sum | cut -c1-16', "sh",
                        (d / sigkeys.KEY_NAME).as_posix()], capture_output=True, text=True, timeout=30)
    assert r.stdout.strip() == keys[0].fingerprint


def test_the_publishers_public_key_in_the_repo_is_a_valid_ed25519_key_and_no_private_key_is_committed():
    keys, skipped = signing.read_keys(REPO / "deploy" / "keys")
    assert [k.name for k in keys] == ["udgiver-1.pem"] and skipped == []
    for f in (REPO / "deploy" / "keys").iterdir():
        assert "PRIVATE KEY" not in f.read_text(encoding="utf-8", errors="replace")


# ------------------------------------------------------------------ deploy/sign-package.sh

def _sign_pkg(tmp_path: Path, pkg: Path, kind: str, key: bytes | None = None, any_key: bool = True) -> subprocess.CompletedProcess:
    k = tmp_path / "engang.key"
    k.write_bytes(key or sigkeys.private_pem())
    env = {**os.environ, "SCADA_SIGNING_KEY": k.as_posix(), "PY": shutil.which("python") or shutil.which("python3") or "python"}
    if any_key:
        env["SCADA_SIGN_ANY_KEY"] = "1"
    return subprocess.run([_sh(), (REPO / "deploy" / "sign-package.sh").as_posix(), pkg.name, kind], cwd=pkg.parent,
                          capture_output=True, text=True, timeout=60, env=env)


@needs_openssl
def test_sign_package_makes_a_signature_the_service_accepts_for_ota(tmp_path):
    pkg = make_tar(tmp_path / "scada-6.34.0-b0482.tar", "6.34.0", "0482")
    r = _sign_pkg(tmp_path, pkg, "ota")
    assert r.returncode == 0, r.stderr
    sig = (tmp_path / "scada-6.34.0-b0482.tar.sig").read_text(encoding="ascii")
    assert re.fullmatch(r"[A-Za-z0-9+/=]{88}\n", sig)
    assert "PRIVATE" not in r.stdout + r.stderr
    keys, _ = signing.read_keys(sigkeys.install_key(tmp_path / "keys"))
    from app.services.updates import inspect_package
    info = inspect_package(pkg)
    assert signing.verify(signing.ota_message("6.34.0", "0482", info["sha256"]), signing.parse_signature(sig), keys)


@needs_openssl
def test_sign_package_signs_llm_packages_from_the_manifest(tmp_path):
    from tests.test_assist import package as llm_package
    data = llm_package()
    pkg = tmp_path / "hvad-som-helst.tar"                 # navnet i signaturen kommer fra manifestet, ikke fra filnavnet
    pkg.write_bytes(data)
    r = _sign_pkg(tmp_path, pkg, "llm")
    assert r.returncode == 0, r.stderr
    assert "scada-llm-x86_64-test-4b-b1.tar" in r.stdout
    keys, _ = signing.read_keys(sigkeys.install_key(tmp_path / "keys"))
    import hashlib
    msg = signing.llm_message("x86_64", "test-4b", "b1", hashlib.sha256(data).hexdigest())
    assert signing.verify(msg, signing.parse_signature((tmp_path / "hvad-som-helst.tar.sig").read_bytes()), keys)


@needs_openssl
def test_sign_package_refuses_a_key_that_is_not_in_deploy_keys(tmp_path):
    pkg = make_tar(tmp_path / "p.tar", "6.34.0", "0482")
    r = _sign_pkg(tmp_path, pkg, "ota", any_key=False)
    assert r.returncode != 0 and "passer ikke med nogen af deploy/keys" in r.stderr
    assert not (tmp_path / "p.tar.sig").exists()


# ------------------------------------------------------------------ install.sh: nøgleblokken

def _keys_block() -> str:
    text = (REPO / "deploy" / "install.sh").read_text(encoding="utf-8")
    return text[text.index("# >>> keys"):text.index("# <<< keys")]


@needs_openssl
@pytest.mark.parametrize("trusted,existing,expect", [
    (1, [], {"udgiver-1.pem", "udgiver-2.pem"}),                 # ny installation / godkendt pakke
    (0, [], {"udgiver-1.pem", "udgiver-2.pem"}),                 # første gang (tom mappe): overgangen
    (0, ["gammel.pem"], {"gammel.pem"}),                         # ikke godkendt og der er nøgler: intet tilføjes
    (1, ["gammel.pem"], {"gammel.pem", "udgiver-1.pem", "udgiver-2.pem"}),   # godkendt: tilføjes, intet fjernes
    (1, ["gammel.pem", "udgiver-1.pem.revoked"], {"gammel.pem", "udgiver-1.pem.revoked", "udgiver-2.pem"}),  # tilbagekaldt: aldrig igen
    (0, ["udgiver-1.pem.revoked"], {"udgiver-1.pem.revoked", "udgiver-2.pem"}),   # (tom for .pem: overgangsreglen, men ikke den tilbagekaldte)
])
def test_install_keys_adds_but_never_removes(tmp_path, trusted, existing, expect):
    src = tmp_path / "src"
    sigkeys.install_key(src, sigkeys.KEY, "udgiver-1.pem")
    sigkeys.install_key(src, sigkeys.OTHER, "udgiver-2.pem")
    (src / "dårligt navn.pem").write_bytes(sigkeys.public_pem())
    (src / "skrald.pem").write_text("ikke en nøgle")
    dst = tmp_path / "etc" / "keys"
    for name in existing:
        sigkeys.install_key(dst, sigkeys.OTHER, name)
    before = {n: (dst / n).read_bytes() for n in existing}
    script = "chown() { :; }\n" + _keys_block() + f'install_keys "{src.as_posix()}" "{dst.as_posix()}" {trusted}\n'
    r = subprocess.run([_sh(), "-c", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert {p.name for p in dst.iterdir()} == expect
    if any(n.endswith(".revoked") for n in existing):
        assert "tilbagekaldt" in r.stderr
    assert all((dst / n).read_bytes() == b for n, b in before.items())          # aldrig overskrevet


@pytest.mark.parametrize("trusted", [0, 1])
def test_an_empty_key_file_after_power_loss_is_replaced(tmp_path, trusted):
    """Strømsvigt lige efter installationen kan efterlade en tom nøglefil; den må ikke låse anlægget for alle opdateringer."""
    src = tmp_path / "src"
    sigkeys.install_key(src, sigkeys.KEY, "udgiver-1.pem")
    dst = tmp_path / "etc" / "keys"
    dst.mkdir(parents=True)
    (dst / "udgiver-1.pem").write_bytes(b"")
    script = "chown() { :; }\n" + _keys_block() + f'install_keys "{src.as_posix()}" "{dst.as_posix()}" {trusted}\n'
    r = subprocess.run([_sh(), "-c", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert (dst / "udgiver-1.pem").read_bytes() == (src / "udgiver-1.pem").read_bytes()


def test_install_sh_trusts_keys_only_for_a_new_install_or_the_new_helper():
    text = (REPO / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert '[ "$UPDATE" -eq 0 ] && TRUST_KEYS=1' in text
    assert '[ "${SCADA_KEYS_TRUSTED:-}" = 1 ] && [ "$OTA_HELPER" = 2 ] && TRUST_KEYS=1' in text
    assert 'install_keys "$SRC/deploy/keys" "$KEYDIR" "$TRUST_KEYS"' in text and "openssl" in text


# ------------------------------------------------------------------ scada-tool

def test_allow_unsigned_requires_root_and_exactly_one_package(env, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(tool, "_is_root", lambda: False)
    assert tool.main(["--yes", "update", "allow-unsigned", "--sha256", "a" * 64]) == 1
    assert "Kun root" in capsys.readouterr().out
    state = env / "ustate"
    state.mkdir()
    monkeypatch.setenv("SCADA_UPDATE_STATE_DIR", str(state))
    monkeypatch.setattr(tool, "_is_root", lambda: True)
    assert tool.main(["--yes", "update", "allow-unsigned"]) == 2                              # ingen pakke
    assert tool.main(["--yes", "update", "allow-unsigned", "x.tar", "--sha256", "a" * 64]) == 2   # begge
    assert tool.main(["--yes", "update", "allow-unsigned", "--sha256", "xyz"]) == 2           # ugyldig SHA
    assert not list(state.iterdir())


def test_allow_unsigned_binds_a_one_hour_marker_to_the_package_and_off_removes_it(env, monkeypatch, capsys):  # noqa: F811
    import hashlib
    state = env / "ustate"
    state.mkdir()
    monkeypatch.setenv("SCADA_UPDATE_STATE_DIR", str(state))
    monkeypatch.setattr(tool, "_is_root", lambda: True)
    logged = []
    monkeypatch.setattr(tool, "audit", logged.append)
    pkg = package(env / "test.tar", "5.1.0", "0101")
    sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
    assert tool.main(["--yes", "update", "allow-unsigned", str(pkg)]) == 0
    text = (state / signing.ALLOW_UNSIGNED).read_text()
    until, got = text.split()
    assert got == sha and 3500 < int(until) - time.time() <= 3600 and text.endswith("\n")
    assert (state / signing.ALLOW_UNSIGNED_INFO).read_text() == text
    if hasattr(os, "geteuid"):
        assert (state / signing.ALLOW_UNSIGNED).stat().st_mode & 0o777 == 0o600
    assert signing.allow_unsigned_until(state, sha) == int(until) and signing.allow_unsigned_until(state, "0" * 64) is None
    assert logged and sha in logged[0]
    assert tool.main(["update", "status"]) == 0
    assert f"kun pakken med SHA256 {sha}" in capsys.readouterr().out
    assert tool.main(["--yes", "update", "allow-unsigned", "--off"]) == 0
    assert not (state / signing.ALLOW_UNSIGNED).exists() and not (state / signing.ALLOW_UNSIGNED_INFO).exists()
    assert tool.main(["--yes", "update", "allow-unsigned", "--sha256", "A" * 64]) == 0
    assert (state / signing.ALLOW_UNSIGNED).read_text().split()[1] == "a" * 64


def test_update_status_lists_the_publisher_keys(env, monkeypatch, capsys):  # noqa: F811
    keys = sigkeys.install_key(env / "keys")
    monkeypatch.setenv("SCADA_KEYS_DIR", str(keys))
    assert tool.main(["update", "status"]) == 0
    out = capsys.readouterr().out
    fp = signing.read_keys(keys)[0][0].fingerprint
    assert sigkeys.KEY_NAME in out and fp in out
    monkeypatch.setenv("SCADA_KEYS_DIR", str(env / "ingen"))
    tool.main(["update", "status"])
    assert "INGEN" in capsys.readouterr().out


def test_update_apply_needs_the_signature_next_to_the_package(env, monkeypatch, capsys):  # noqa: F811
    make_db(env)
    d = env / "data" / "updates"
    (d / "enabled").write_text("", encoding="utf-8")
    pkg = package(env / "pkg.tar", "5.1.0", "0101")
    assert tool.main(["--yes", "update", "apply", str(pkg)]) == 1
    assert "ikke signeret" in capsys.readouterr().out and not (d / "apply.request").exists()
    (env / "pkg.tar.sig").write_text(sigkeys.ota_signature(pkg, sigkeys.OTHER), encoding="ascii")
    assert tool.main(["--yes", "update", "apply", str(pkg)]) == 1          # forkert nøgle
    (env / "pkg.tar.sig").write_text(sigkeys.ota_signature(pkg), encoding="ascii")

    def helper(_seconds):
        if (d / "apply.request").exists():
            (d / "status.json").write_text(json.dumps({"state": "done", "message": "Opdateret"}), encoding="utf-8")
    monkeypatch.setattr(tool.time, "sleep", helper)
    assert tool.main(["--yes", "update", "apply", str(pkg)]) == 0
    assert (d / "staged.tar.sig").read_text(encoding="ascii").strip() == sigkeys.ota_signature(pkg)
    assert json.loads((d / "staged.json").read_text())["signed"] is True
