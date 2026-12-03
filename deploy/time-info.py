#!/usr/bin/python3 -I
"""Skriv tidsserverens status (chrony) til <state>/time.json, så SCADA-tjenesten kan vise den uden root.

Køres som ROOT af DHCP-vagtens timer (hvert 30. sekund, ExecStartPre) og af apply-time.sh og install.sh. chronyc kræver root til
klientlisten og serverstatistikken; tjenesten (brugeren 'scada') læser kun den ferdige fil (root-ejet, 0644).

Intet i filen stammer fra brugerinput: alt er chronyc's/systemd's eget output, parset her og lagt i en fast form (tal, ord fra en
fast mængde, eller tekst renset til en sikker tegnmængde). Kun læsning — intet ændres på maskinen.

Til test kan kommandoer og mapper overstyres: STATE, CHRONYC, TIMEDATECTL, SYSTEMCTL, DROPIN, CHRONYD.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

STATE = Path(os.environ.get("STATE", "/var/lib/hypervisionplc-scada-net"))
CHRONYC = os.environ.get("CHRONYC", "chronyc")
CHRONYD = os.environ.get("CHRONYD", "chronyd")
TIMEDATECTL = os.environ.get("TIMEDATECTL", "timedatectl")
SYSTEMCTL = os.environ.get("SYSTEMCTL", "systemctl")
DROPIN = Path(os.environ.get("DROPIN", "/etc/chrony/conf.d/hypervisionplc-scada.conf"))
CHRONYCONF = Path(os.environ.get("CHRONYCONF", "/etc/chrony/chrony.conf"))
TIMEOUT_S = 5
BUDGET_S = 20          # samlet tidsgrænse for ét gennemløb (timeren kører hvert 30. s): en hængende chronyc må ikke stable kørsler op
START = time.monotonic()
SAFE = re.compile(r"[^A-Za-z0-9_.:/ -]")


def run(argv: list[str]) -> str | None:
    """Kør en kommando uden shell; None ved fejl (findes ikke, tidsgrænse, afslutningskode ≠ 0)."""
    left = BUDGET_S - (time.monotonic() - START)
    if left <= 0.5:
        return None
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=min(TIMEOUT_S, left), check=False,
                             env={"PATH": "/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def _f(text: str) -> float | None:
    try:
        v = float(text)
    except ValueError:
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def _i(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def _octal(text: str) -> int | None:
    """chronyc skriver reach-registret oktalt (377 = de seneste 8 forespørgsler svarede)."""
    try:
        return int(text, 8)
    except ValueError:
        return None


def clean(text: str, limit: int = 80) -> str:
    return SAFE.sub("", text)[:limit]


def parse_tracking(text: str) -> dict[str, Any] | None:
    """`chronyc -c tracking` (CSV): refid-hex, refnavn, stratum, reftid, systemtid-offset, sidste offset, rms, frekvens, resterende frekvens,
    skew, rod-forsinkelse, rod-spredning, opdateringsinterval, leap-status."""
    line = next((ln for ln in text.splitlines() if ln.strip()), "")
    f = line.split(",")
    if len(f) < 14:
        return None
    leap = clean(f[13], 40)
    stratum = _i(f[2])
    ref = clean(f[1], 60) or clean(f[0], 16)
    refid = f[0].strip().upper()
    synced = leap == "Normal" and stratum is not None and 0 < stratum < 16
    return {"ref": ref, "ref_id": clean(refid, 16), "stratum": stratum, "offset_s": _f(f[4]), "last_offset_s": _f(f[5]),
            "rms_offset_s": _f(f[6]), "root_delay_s": _f(f[10]), "update_interval_s": _f(f[12]), "leap": leap, "synced": synced,
            "local": refid == "7F7F0101"}      # chrony's `local`-kilde: serveren bruger sit eget ur som reference (nødkilde)


def parse_sources(text: str) -> list[dict[str, Any]]:
    """`chronyc -n -c sources` (CSV): mode, tilstand, adresse, stratum, poll, reach (oktal), sidst modtaget, offset, fejl."""
    out = []
    for line in text.splitlines():
        f = line.split(",")
        if len(f) < 10 or f[0] not in ("^", "="):
            continue
        out.append({"mode": f[0], "state": f[1] if f[1] in ("*", "+", "-", "?", "x", "~") else "?", "address": clean(f[2], 64),
                    "stratum": _i(f[3]), "reach": _octal(f[5]), "last_rx_s": _i(f[6]), "offset_s": _f(f[7])})
        if len(out) >= 16:
            break
    return out


def parse_dropin(text: str) -> dict[str, Any]:
    """Det, SCADA's drop-in indeholder nu (kun optælling)."""
    allow = servers = 0
    local = False
    for line in text.splitlines():
        word = line.strip().split(None, 1)[0] if line.strip() and not line.strip().startswith("#") else ""
        if word == "allow":
            allow += 1
        elif word in ("server", "pool"):
            servers += 1
        elif word == "local":
            local = True
    return {"allow": allow, "servers": servers, "local": local}


def count_disabled(text: str) -> int:
    """Antal linjer i chrony.conf, som 'Brug kun disse servere' har kommenteret ud (#hv-disabled#)."""
    return sum(1 for line in text.splitlines() if line.startswith("#hv-disabled# "))


def parse_effective_sources(text: str) -> list[str]:
    """Kildelinjer (server/pool/peer/sourcedir) fra `chronyd -p`: det chrony FAKTISK bruger — også administratorens egne servere i conf.d."""
    out = []
    for line in text.splitlines():
        words = line.split()
        if words and words[0].lower() in ("server", "pool", "peer", "sourcedir"):
            out.append(clean(" ".join(words[:6]), 100))
            if len(out) >= 16:
                break
    return out


def firewall() -> str:
    """Er der en aktiv firewall, der kan spærre UDP 123 ind? 'ufw' | 'nftables' | 'none' (kun en indikation — intet ændres)."""
    out = run(["ufw", "status"]) if shutil.which("ufw") else None
    if out and re.search(r"^Status:\s+active", out, re.M):
        return "ufw"
    out = run(["nft", "list", "ruleset"]) if shutil.which("nft") else None
    if out and re.search(r"hook input", out):
        return "nftables"
    return "none"


def gather() -> dict[str, Any]:
    installed = shutil.which(CHRONYD) is not None or shutil.which(CHRONYC) is not None
    info: dict[str, Any] = {"ts": int(time.time()), "chrony_installed": installed, "chrony_active": False, "tracking": None, "sources": [],
                            "clients": None, "ntp_packets": None, "dropin": None, "serving": False, "firewall": "none",
                            "ntp_synchronized": None, "timezone": None, "timesyncd_active": False, "conf_disabled": 0, "effective_sources": []}
    active = run([SYSTEMCTL, "is-active", "chrony"])
    info["chrony_active"] = bool(active and active.strip() == "active")
    if installed and info["chrony_active"]:
        tr = run([CHRONYC, "-n", "-c", "tracking"])
        info["tracking"] = parse_tracking(tr) if tr else None
        src = run([CHRONYC, "-n", "-c", "sources"])
        info["sources"] = parse_sources(src) if src else []
        cl = run([CHRONYC, "-n", "-c", "clients"])
        info["clients"] = sum(1 for ln in cl.splitlines() if ln.strip()) if cl is not None else None
        st = run([CHRONYC, "-n", "-c", "serverstats"])
        if st:
            n = _i(st.split(",")[0].strip())
            info["ntp_packets"] = n
    try:
        if DROPIN.is_file() and not DROPIN.is_symlink():
            info["dropin"] = parse_dropin(DROPIN.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    info["serving"] = bool(info["dropin"] and info["dropin"]["allow"] > 0)
    try:
        if CHRONYCONF.is_file() and not CHRONYCONF.is_symlink():
            info["conf_disabled"] = count_disabled(CHRONYCONF.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    if info["conf_disabled"] and installed:      # "Brug kun disse servere" er aktiv: vis de effektive kilder (også egne servere i conf.d)
        eff = run([CHRONYD, "-p"])
        info["effective_sources"] = parse_effective_sources(eff) if eff else []
    if info["serving"]:
        info["firewall"] = firewall()
    sync = run([TIMEDATECTL, "show", "-p", "NTPSynchronized", "--value"])
    if sync is not None:
        info["ntp_synchronized"] = {"yes": True, "no": False}.get(sync.strip().lower())
    tz = run([TIMEDATECTL, "show", "-p", "Timezone", "--value"])
    if tz is not None and re.fullmatch(r"[A-Za-z0-9_+/-]{1,64}", tz.strip() or "-"):
        info["timezone"] = tz.strip()
    ts = run([SYSTEMCTL, "is-active", "systemd-timesyncd"])
    info["timesyncd_active"] = bool(ts and ts.strip() == "active")
    return info


def main() -> int:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 1
    tmp = STATE / "time.json.tmp"
    try:
        tmp.write_text(json.dumps(gather()) + "\n", encoding="utf-8", newline="\n")
        tmp.chmod(0o644)
        tmp.replace(STATE / "time.json")
    except OSError as exc:
        print(f"time-info: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
