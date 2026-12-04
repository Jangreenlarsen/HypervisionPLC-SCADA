"""Skriveplan, positioner og driftsart (manuel/auto) for et symbol. Del af symbolstandarden (lag 3); udgives via `services/symbols.py`."""

from __future__ import annotations

import math
from typing import Any, Callable



def targets(cfg: dict[str, Any], k: int) -> dict[str, float]:
    """Hvad position k sætter: {signal-id: værdi} fra kontaktplanerne (første plan pr. signal; tomme celler røres ikke)."""
    out: dict[str, float] = {}
    sigs = {s["id"] for s in cfg.get("signals", [])}
    for p in cfg.get("planes", []):
        if p["signal"] in sigs and p["signal"] not in out and k < len(p["values"]) and p["values"][k] is not None:
            out[p["signal"]] = p["values"][k]
    return out


def positions_between(cfg: dict[str, Any], origin: int | None, target: int) -> set[int]:
    """Positionerne på vejen fra `origin` til `target`: dem hvor hvert signal har enten udgangspositionens eller målets værdi
    (et binært symbol skrives bit for bit, så PLC'en kan passere mellemkoder). Altid med `origin` og `target`. Ukendt
    udgangsposition → kun målet. Signaler, en position ikke rører, giver ingen begrænsning."""
    if origin is None:
        return {target}
    a, b = targets(cfg, origin), targets(cfg, target)
    allowed = {sid: [v for v in (a.get(sid), b.get(sid)) if v is not None] for sid in {*a, *b}}
    out = {origin, target}
    for j in range(len(cfg.get("positions", []))):
        t = targets(cfg, j)
        if all(sid not in t or any(math.isclose(float(t[sid]), float(v), abs_tol=1e-9) for v in vals)
               for sid, vals in allowed.items() if vals):
            out.add(j)
    return out


def write_plan(cfg: dict[str, Any], k: int, current: Callable[[str], Any] | None = None) -> list[dict[str, Any]]:
    """Skriveplanen for et skift til position k (prototypens `plannedWrites`):
    - sat-signaler springes over hvis kommando-tagget allerede har værdien (`current(tag)`; None = ukendt → skriv);
    - pulssignaler skrives altid (værdi, så hvileværdi efter `ms`);
    - break-before-make: skrivninger mod 0/Fra først, derefter resten — i planernes rækkefølge.
    → [{"signal", "tag", "value", "pulse": bool, "ms", "rest"}]"""
    sigs = {s["id"]: s for s in cfg.get("signals", [])}
    plan = []
    for sid, value in targets(cfg, k).items():
        s = sigs[sid]
        if not s.get("tag"):
            continue
        pulse = s.get("write") == "pulse"
        if not pulse and current is not None:
            now = current(s["tag"])
            if now is not None and not isinstance(now, str) and math.isclose(float(now), float(value), abs_tol=1e-9):
                continue
        plan.append({"signal": sid, "tag": s["tag"], "value": value, "pulse": pulse,
                     "ms": s.get("ms", 500) if pulse else None, "rest": s.get("rest") if pulse else None})
    return sorted(plan, key=lambda w: 0 if float(w["value"]) == 0 else 1)


def needs_pin(cfg: dict[str, Any], shown: int | None, to: int) -> bool:
    """Nøglelås: låst mål, eller (med "kode for at forlade") en låst vist position der forlades."""
    lock = cfg.get("lock") or {}
    locked = lock.get("positions") or []
    is_locked = lambda j: j is not None and 0 <= j < len(locked) and bool(locked[j])  # noqa: E731
    return is_locked(to) or (bool(lock.get("leave")) and is_locked(shown) and shown != to)


def mode_info(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """NY-7: symbolets driftsart-signal → {signal, read (tagget der aflæses: tilbagemelding, ellers kommando), write (kommando-tagget),
    auto_high (1 = auto)}. None = symbolet har ingen driftsart (eller signalet findes ikke). Valideringen kræver et kommando-tag på
    driftsart-signalet, så `write` er altid sat; en opsætning uden (manipuleret) giver ingen driftsart i stedet for et skift, der ikke kan udføres."""
    sid = cfg.get("mode_signal")
    if not sid or cfg.get("op") != "positions" or cfg.get("passive"):
        return None
    sig = next((s for s in cfg.get("signals", []) if s.get("id") == sid), None)
    if sig is None:
        return None
    write = str(sig.get("tag") or "")
    read = str(sig.get("fb") or write)
    if not write or not read:
        return None
    return {"signal": str(sid), "read": read, "write": write, "auto_high": cfg.get("mode_auto_high", True) is not False}


def mode_of(info: dict[str, Any], value: Any, quality: str, age_s: float | None = None, max_age_s: float | None = None) -> str:
    """'auto', 'manual' eller 'unknown' (ingen frisk værdi). Til/fra: sandt = auto, hvis `auto_high`. Er `age_s` og `max_age_s`
    givet, er en værdi ældre end `max_age_s` (eller uden tidspunkt) heller ikke frisk — et tag der ikke længere polles, må ikke
    blive stående som "manuel"."""
    if quality != "good" or value is None:
        return "unknown"
    if max_age_s is not None and (age_s is None or age_s > max_age_s):
        return "unknown"
    return "auto" if bool(value) == info["auto_high"] else "manual"


def needs_pin_mode(cfg: dict[str, Any], shown: int | None) -> bool:
    """NY-7: skift af driftsart kræver koden, når symbolet har "kode for at forlade" og den VISTE position er låst — samme regel som
    når positionen forlades. Er den viste position ukendt, kræves koden, hvis nogen position er låst (fail-closed). Driftsarten og fejl/låst-tagget blokerer aldrig skiftet; koden er den eneste ekstra betingelse."""
    lock = cfg.get("lock") or {}
    locked = lock.get("positions") or []
    if not lock.get("leave"):
        return False
    if shown is None:   # fail-closed: kendes den viste position ikke (komm.fejl, mellemstilling), kan den være en låst — koden kræves
        return any(bool(x) for x in locked)
    return 0 <= shown < len(locked) and bool(locked[shown])
