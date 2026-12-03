"""install.sh: trinene, der rører <data> som tjenestens bruger (as_scada), skal være idempotente på en EKSISTERENDE installation, hvor
filer fra en ældre version er ejet af root (her simuleret med skrivebeskyttede filer og en falsk `runuser`). En fejl her må ikke
vælte en OTA-opdatering halvvejs."""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _sh() -> str | None:
    git_sh = Path("C:/Program Files/Git/usr/bin/sh.exe")
    return str(git_sh) if git_sh.exists() else shutil.which("sh")


def _functions() -> str:
    text = (REPO / "deploy" / "install.sh").read_text(encoding="utf-8")
    start = text.index("# >>> as_scada")
    end = text.index("# <<< as_scada")
    return text[start:end]


@pytest.fixture
def box(tmp_path):
    sh = _sh()
    if sh is None:
        pytest.skip("sh findes ikke")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "runuser"
    fake.write_text('#!/bin/sh\n# falsk runuser: runuser -u scada -- kommando ...\nshift 3\nexec "$@"\n', encoding="utf-8", newline="\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "functions.sh").write_text(_functions(), encoding="utf-8", newline="\n")
    data = tmp_path / "data"
    data.mkdir()

    def run(script: str, stdin: str = "") -> subprocess.CompletedProcess:
        env = {**os.environ, "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ['PATH']}"}
        return subprocess.run([sh, "-eu", "-c", f'. "{(tmp_path / "functions.sh").as_posix()}"\nDATA="{data.as_posix()}"\n{script}'],
                              input=stdin, capture_output=True, text=True, timeout=30, env=env)
    run.data = data
    return run


def readonly(path: Path, text: str) -> None:
    """En fil, scada ikke må skrive i (som en root-ejet fra en ældre installation): skrivebeskyttet."""
    path.write_text(text, encoding="utf-8")
    path.chmod(0o444)


def test_the_marker_is_only_created_when_missing_and_an_existing_unwritable_one_is_left_alone(box):
    (box.data / "updates").mkdir()
    marker = box.data / "updates" / "enabled"
    r = box('scada_marker "$DATA/updates/enabled"')
    assert r.returncode == 0, r.stderr
    assert marker.exists()
    marker.unlink()
    readonly(marker, "fra-en-aeldre-version")
    r = box('scada_marker "$DATA/updates/enabled"')
    assert r.returncode == 0, r.stderr                                   # ingen EACCES, `set -e` stopper ikke
    assert marker.read_text(encoding="utf-8") == "fra-en-aeldre-version"


def test_the_hardware_profile_replaces_an_existing_unwritable_file(box):
    (box.data / "config").mkdir()
    hw = box.data / "config" / "hw.json"
    readonly(hw, '{"profile": "gammel"}')
    r = box('printf \'{"profile": "%s"}\\n\' vm-16 | scada_write "$DATA/config/hw.json"')
    assert r.returncode == 0, r.stderr
    assert hw.read_text(encoding="utf-8").strip() == '{"profile": "vm-16"}'
    r = box('printf "ny\\n" | scada_write "$DATA/config/findes-ikke.json"')                 # ny fil
    assert r.returncode == 0 and (box.data / "config" / "findes-ikke.json").read_text(encoding="utf-8").strip() == "ny"


def test_directories_that_already_exist_are_fine(box):
    for name in ("updates", "config", "llm"):
        (box.data / name).mkdir()
    r = box('scada_dir "$DATA/updates"; scada_dir "$DATA/config"; scada_dir "$DATA/llm"')
    assert r.returncode == 0, r.stderr
    if os.name != "nt":                      # (mkdir -m kan ikke sætte rettigheder på NTFS under Git Bash)
        r = box('scada_dir "$DATA/ny/under"')
        assert r.returncode == 0, r.stderr
        assert (box.data / "ny" / "under").is_dir()


def test_install_uses_the_idempotent_steps_and_never_writes_under_data_as_root():
    text = (REPO / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert 'scada_marker "$DATA/updates/enabled" ||' in text and "scada_write" in text
    for line in text.splitlines():
        stripped = line.strip()
        if "$DATA" in stripped and not stripped.startswith("#"):
            # hver linje, der rører $DATA, er enten en as_scada-/scada_*-linje, en variabeldefinition, en opret af selve $DATA
            # (navnet ligger i /var/lib) eller en udskrift/ADVARSEL
            assert any(k in stripped for k in ("as_scada", "scada_dir", "scada_marker", "scada_write", "hw_is_admin_choice", "DATA=", 'install -d -o scada -g scada -m 0750 "$DATA"',
                                              "useradd", "SCADA_DATA_DIR", "ADVARSEL", "echo", "ELSEIF")), stripped


def test_deploy_scripts_are_valid_shell_after_the_changes():
    sh = _sh()
    if sh is None:
        pytest.skip("sh findes ikke")
    for name in ("install.sh", "apply-update.sh"):
        assert subprocess.run([sh, "-n", str(REPO / "deploy" / name)], capture_output=True).returncode == 0
