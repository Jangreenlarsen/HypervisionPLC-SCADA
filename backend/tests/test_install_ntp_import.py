"""install.sh: overførsel af en egen tidsserver fra systemd-timesyncd til chrony (TID-3). Funktionerne udtrækkes mellem markørerne `ntp_import`
og køres med sh på filer i en tmp-mappe — samme mønster som test_install_scada_steps.py."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _sh() -> str | None:
    git_sh = Path("C:/Program Files/Git/usr/bin/sh.exe")
    return str(git_sh) if git_sh.exists() else shutil.which("sh")


def _functions() -> str:
    text = (REPO / "deploy" / "install.sh").read_text(encoding="utf-8")
    return text[text.index("# >>> ntp_import"):text.index("# <<< ntp_import")]


@pytest.fixture
def box(tmp_path):
    sh = _sh()
    if sh is None:
        pytest.skip("sh findes ikke")
    (tmp_path / "functions.sh").write_text(_functions(), encoding="utf-8", newline="\n")
    (tmp_path / "d").mkdir()

    def servers(main: str | None = None, **dropins: str) -> list[str]:
        files = []
        if main is not None:
            (tmp_path / "timesyncd.conf").write_text(main, encoding="utf-8", newline="\n")
            files.append((tmp_path / "timesyncd.conf").as_posix())
        for name, text in sorted(dropins.items()):
            (tmp_path / "d" / name).write_text(text, encoding="utf-8", newline="\n")
            files.append((tmp_path / "d" / name).as_posix())
        script = f'. "{(tmp_path / "functions.sh").as_posix()}"\nTSD_FILES="{" ".join(files)}"\ntimesyncd_servers\n'
        out = subprocess.run([sh, "-e", "-c", script], capture_output=True, text=True, check=True, timeout=30).stdout
        return out.split()

    servers.tmp = tmp_path
    servers.sh = sh
    return servers


def test_ntp_og_fallback_overfoeres_og_dubletter_fjernes(box):
    assert box("[Time]\nNTP=ntp.lan 10.1.1.1\nFallbackNTP=ntp.lan fb.example.dk\n") == ["ntp.lan", "10.1.1.1", "fb.example.dk"]


def test_kommentarer_og_uden_opsaetning_giver_ingen(box):
    assert box("[Time]\n#NTP=ntp.lan\n#FallbackNTP=x.dk\n") == []
    assert box() == []


def test_flere_tildelinger_laegges_sammen_og_tom_nulstiller(box):
    # timesyncd.conf(5): "may be specified more than once, in which case the lists are merged. If the empty string is assigned, the list is reset."
    assert box("[Time]\nNTP=gammel.lan\n", **{"10-egen.conf": "[Time]\nNTP=ny.lan\n"}) == ["gammel.lan", "ny.lan"]
    assert box("[Time]\nNTP=gammel.lan\n", **{"10-a.conf": "[Time]\nNTP=a.lan\n", "20-b.conf": "[Time]\nNTP=b.lan\n"}) == ["gammel.lan", "a.lan", "b.lan"]
    assert box("[Time]\nNTP=gammel.lan\n", **{"10-a.conf": "[Time]\nNTP=\nNTP=a.lan\n"}) == ["a.lan"]   # tom nulstiller, senere tilføjer igen
    assert box("[Time]\nNTP=gammel.lan\nFallbackNTP=fb.lan\n", **{"99-nul.conf": "[Time]\nNTP=\nFallbackNTP=\n"}) == []      # tom = nulstil


def test_ugyldige_og_ubrugelige_adresser_afvises(box):
    bad = "127.0.0.1 0.1.2.3 169.254.1.1 224.0.0.1 255.255.255.255 300.1.1.1 1.2.3 1.2.3.4.5 localhost a..b -x.dk bad;x $(id) ok.example.dk 8.8.8.8"
    assert box(f"[Time]\nNTP={bad}\n") == ["ok.example.dk", "8.8.8.8"]


def test_hoejst_otte(box):
    names = " ".join(f"s{i}.example.dk" for i in range(12))
    assert box(f"[Time]\nNTP={names}\n") == [f"s{i}.example.dk" for i in range(8)]


def test_import_skriver_sources_filen_og_meddeler_det(box):
    tmp = box.tmp
    target = tmp / "sources.d"
    script = f'. "{(tmp / "functions.sh").as_posix()}"\nCHRONY_SRC_DIR="{target.as_posix()}"\nimport_timesyncd_servers "ntp.lan 10.1.1.1"\nimport_timesyncd_servers ""\n'
    res = subprocess.run([box.sh, "-e", "-c", script], capture_output=True, text=True, check=True, timeout=30)
    text = (target / "hypervisionplc-timesyncd.sources").read_text(encoding="utf-8")
    assert [ln for ln in text.splitlines() if not ln.startswith("#")] == ["server ntp.lan iburst", "server 10.1.1.1 iburst"]
    assert "ntp.lan" in res.stderr and not (target / "hypervisionplc-timesyncd.sources.new").exists()
