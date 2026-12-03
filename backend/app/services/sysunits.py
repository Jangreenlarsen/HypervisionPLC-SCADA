"""Driftsmålinger til Status og /metrics (lag 3, DRI-8): systemd-enhedernes tilstand (automatiske genstarter, fejlede enheder,
LLM-tjenestens hukommelse og OOM-drab), fri plads på de mounts, SCADA skriver til, og databasernes (WAL-)størrelse.

Kun læsning, og kun det en almindelig bruger må se: `systemctl show`/`list-units` og cgroup-filerne under /sys/fs/cgroup. Uden systemd
(Windows, test) er alt `None`/tomt — en måling, der ikke kan tages, er ukendt, aldrig "i orden". Svaret huskes i `CACHE_S` sekunder
(Status og /metrics spørger tit, og hvert kald er en proces).
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

UNIT_SCADA = "hypervisionplc-scada.service"
UNIT_LLM = "hypervisionplc-scada-llm.service"
OWN_UNITS = "hypervisionplc-*"
CACHE_S = 30.0
TIMEOUT_S = 5
CGROUP_ROOT = Path("/sys/fs/cgroup")
_UNIT_NAME = re.compile(r"\b(hypervisionplc-[A-Za-z0-9@:._-]+\.(?:service|timer|path|socket))\b")

Runner = Callable[[list[str]], str | None]


def _run(cmd: list[str]) -> str | None:
    """Standardudgangen fra en kommando, eller None hvis den ikke findes/fejler/tager for lang tid."""
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode in (0, 3) else None   # (list-units/show svarer 3 ved inaktive enheder)


def parse_show(text: str) -> dict[str, str]:
    """`systemctl show`-linjer (NØGLE=værdi) → ordbog."""
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def parse_show_blocks(text: str) -> list[dict[str, str]]:
    """`systemctl show A B` skriver én blok pr. enhed (adskilt af en tom linje), i den rækkefølge enhederne blev bedt om."""
    return [parse_show(block) for block in text.strip("\n").split("\n\n") if block.strip()]


def _int(value: str | None) -> int | None:
    """Et heltal fra systemd; "[not set]", "infinity" og tomt er ukendt/ubegrænset → None."""
    return int(value) if value is not None and value.strip().isdigit() else None


def parse_failed(text: str) -> list[str]:
    """Navnene på fejlede egne enheder ud fra `systemctl list-units --failed --plain --no-legend`."""
    names: list[str] = []
    for line in text.splitlines():
        m = _UNIT_NAME.search(line)
        if m and m.group(1) not in names:
            names.append(m.group(1))
    return names


LONG_RUNNING = frozenset({UNIT_SCADA, "hypervisionplc-mock-plc.service"})


def _long_running(name: str) -> bool:
    """Kun langtkørende tjenester og timere/stier tæller som "fejlet". Root-hjælperne (opdatering, netværk, certifikat …) er oneshot-tjenester:
    en kontrolleret afvisning eller tilbagerulning afslutter dem med en fejlkode og lader dem stå som failed til næste kørsel — det er
    et udfald, der vises på Opdatering/Konfiguration, ikke en defekt enhed."""
    return name in LONG_RUNNING or name.endswith((".timer", ".path", ".socket"))


def read_oom_kills(control_group: str | None, root: Path = CGROUP_ROOT) -> int | None:
    """`oom_kill` i en cgroups memory.events (antal processer dræbt af hukommelsesloftet, så længe enheden har kørt)."""
    if not control_group or ".." in control_group.split("/"):
        return None
    try:
        for line in (root / control_group.lstrip("/") / "memory.events").read_text().splitlines():
            key, _, val = line.partition(" ")
            if key == "oom_kill" and val.strip().isdigit():
                return int(val)
    except OSError:
        pass
    return None


def read_units(run: Runner = _run, root: Path = CGROUP_ROOT) -> dict[str, Any] | None:
    """{"scada": {...}, "llm": {...}|None, "failed": [...]}; None uden systemd.

    scada.restarts = NRestarts: automatiske genstarter siden sidste manuelle start/stop (nulstilles af en opdatering eller en
    manuel genstart) — et nedbrud, et OOM-drab eller watchdog'en. llm er None, hvis hjælperens enhed ikke er installeret."""
    # ét kald for begge enheder (en blok pr. enhed); `Result=oom-kill` er systemd's egen notering af, at enheden sidst blev dræbt af OOM
    out = run(["systemctl", "show", UNIT_SCADA, UNIT_LLM, "-p", "Id", "-p", "LoadState", "-p", "NRestarts", "-p", "ActiveState", "-p", "Result",
               "-p", "ControlGroup", "-p", "MemoryCurrent", "-p", "MemoryPeak", "-p", "MemoryMax"])
    if out is None:
        return None
    blocks = {b.get("Id", ""): b for b in parse_show_blocks(out)}
    kv = blocks.get(UNIT_SCADA, {})
    scada = {"restarts": _int(kv.get("NRestarts")), "active": kv.get("ActiveState", ""), "result": kv.get("Result", "")}
    llm: dict[str, Any] | None = None
    lk = blocks.get(UNIT_LLM, {})
    if lk.get("LoadState") == "loaded":
        kills = read_oom_kills(lk.get("ControlGroup"), root) if lk.get("ActiveState") == "active" else None
        llm = {"active": lk.get("ActiveState", ""), "restarts": _int(lk.get("NRestarts")), "result": lk.get("Result", ""),
               "mem_current": _int(lk.get("MemoryCurrent")), "mem_peak": _int(lk.get("MemoryPeak")), "mem_max": _int(lk.get("MemoryMax")),
               "oom_kills": kills, "oom": lk.get("Result") == "oom-kill" or (kills or 0) > 0}
    failed_out = run(["systemctl", "list-units", "--failed", "--plain", "--no-legend", "--no-pager", OWN_UNITS])
    failed = [n for n in parse_failed(failed_out or "") if n != UNIT_LLM and _long_running(n)]    # LLM-tjenesten har sin egen besked (llm_down)
    return {"scada": scada, "llm": llm, "failed": failed}


_cache: tuple[float, dict[str, Any] | None] | None = None


def units(now: float | None = None) -> dict[str, Any] | None:
    """`read_units`, huskes i CACHE_S sekunder."""
    global _cache
    t = time.monotonic() if now is None else now
    if _cache is not None and t - _cache[0] < CACHE_S:
        return _cache[1]
    try:
        val = read_units()
    except Exception:       # en måling må aldrig vælte Status
        log.warning("Måling af systemd-enheder fejlede", exc_info=True)
        val = None
    _cache = (t, val)
    return val


# ------------------------------------------------------------------------------------------------- mounts og databaser

def _usage(path: Path) -> dict[str, int] | None:
    try:
        import shutil
        du = shutil.disk_usage(path)
    except OSError:
        return None
    return {"total": du.total, "used": du.used, "free": du.free}


def fstype_of(path: Path, mounts_file: Path = Path("/proc/self/mounts")) -> str | None:
    """Filsystemtypen (ext4, tmpfs …) for den mount, stien ligger på — længste mount-punkt, der er et præfiks. None hvis ukendt (Windows)."""
    try:
        target = os.path.realpath(path)
        best: tuple[int, str] | None = None
        for line in mounts_file.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            point = parts[1].replace("\\040", " ")
            if (target == point or target.startswith(point.rstrip("/") + "/")) and (best is None or len(point) > best[0]):
                best = (len(point), parts[2])
        return best[1] if best else None
    except OSError:
        return None


def read_mounts(paths: list[tuple[str, Path]]) -> list[dict[str, Any]]:
    """Fri plads for hver (navn, sti) — hver fysiske disk kun én gang (første navn vinder). Stier, der ikke findes, springes over.
    Første sti er altid datadisken; den vurderes af den eksisterende `disk`-måling, så dubletter undgås i `assess`."""
    seen: dict[int, str] = {}
    out: list[dict[str, Any]] = []
    for label, path in paths:
        try:
            dev = os.stat(path).st_dev
        except OSError:
            continue
        if dev in seen:
            continue
        seen[dev] = label
        du = _usage(path)
        if du is not None:
            out.append({"label": label, "path": str(path), "fstype": fstype_of(path), **du})
    return out


def read_db_files(db_path: Path, trend_path: Path | None) -> dict[str, dict[str, int | None]]:
    """Filstørrelse og WAL-størrelse for scada.db og trends.db (None = filen findes ikke)."""
    def size(p: Path) -> int | None:
        try:
            return p.stat().st_size
        except OSError:
            return None
    out = {"config": {"bytes": size(db_path), "wal_bytes": size(db_path.with_name(db_path.name + "-wal"))}}
    if trend_path is not None:
        out["trends"] = {"bytes": size(trend_path), "wal_bytes": size(trend_path.with_name(trend_path.name + "-wal"))}
    return out
