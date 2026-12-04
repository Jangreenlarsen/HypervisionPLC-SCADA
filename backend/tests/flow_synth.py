"""Syntetiske flow-tegninger til golden-test (PERF-5) og benchmark: et gitter af kryds med ventiler, kontraventiler og pumper.

Deterministisk (fast frø), så en beregning før og efter en ændring af løseren kan sammenlignes tal for tal.
"""
from __future__ import annotations

import random
from typing import Any

IN, OUT = "0,0.5", "1,0.5"


def _sym(i: str, typ: str, links: list[str]) -> str:
    return f'<g id="{i}" data-hv-type="{typ}" data-hv-name="{i.upper()}" data-hv-links="{";".join(links)}"><rect width="10" height="10"/></g>'


def grid_net(w: int, h: int, pumps: int, valves: int, checks: int = 0, meters: int = 0,
             seed: int = 1) -> tuple[str, dict[str, dict[str, Any]], dict[str, Any]]:
    """w×h kryds (4 punkter hver: n/e/s/w) forbundet i et gitter. Hver vandret og lodret kant er en direkte forbindelse eller
    (tilfældigt) en ventil (radiator med restriktion), en kontraventil eller en pumpe. → (svg, configs, værdier)."""
    rnd = random.Random(seed)
    edges: list[tuple[str, str, str, str]] = []        # (kryds, punkt, kryds, punkt)
    for x in range(w):
        for y in range(h):
            if x + 1 < w:
                edges.append((f"j{x}_{y}", "e", f"j{x + 1}_{y}", "w"))
            if y + 1 < h:
                edges.append((f"j{x}_{y}", "s", f"j{x}_{y + 1}", "n"))
    rnd.shuffle(edges)
    roles: dict[int, str] = {}
    free = list(range(len(edges)))
    for role, count in (("pump", pumps), ("check", checks), ("valve", valves), ("meter", meters)):
        for _ in range(min(count, len(free))):
            roles[free.pop(rnd.randrange(len(free)))] = role
    links: dict[str, list[str]] = {f"j{x}_{y}": [] for x in range(w) for y in range(h)}
    extra: list[str] = []
    configs: dict[str, dict[str, Any]] = {}
    values: dict[str, Any] = {}
    for k, (a, ka, b, kb) in enumerate(edges):
        role = roles.get(k)
        if role is None:
            links[a].append(f"{ka}>{b}:{kb}")
            continue
        sid = f"{role}{k}"
        typ = {"pump": "pumpe", "check": "kontraventil", "valve": "radiator", "meter": "radiator"}[role]
        pin, pout = (IN, OUT) if typ != "radiator" else ("0,0.5", "1,0.5")
        links[a].append(f"{ka}>{sid}:{pin}")
        links[b].append(f"{kb}>{sid}:{pout}")
        extra.append(_sym(sid, typ, [f"{pin}>{a}:{ka}", f"{pout}>{b}:{kb}"]))
        if role == "pump":
            tag = f"P{k}_rate"
            values[tag] = rnd.choice([0.5, 1.0, 1.0, 0.0])
            configs[sid] = {"op": "view", "flow": {"pump": True, "capacity": rnd.choice([60, 100, 250]), "rate": {"src": tag, "max": 1}}}
        elif role == "valve":
            tag = f"V{k}_pos"
            values[tag] = rnd.choice([0.2, 0.5, 1.0, 1.0, 0.0])
            configs[sid] = {"op": "view", "flow": {"restrict": {"src": tag, "max": 1}}}
        elif role == "meter":
            tag = f"M{k}_q"
            values[tag] = rnd.choice([30.0, 80.0])
            configs[sid] = {"op": "view", "flow": {"measured": {"src": tag, "low": 0, "high": 100}}}
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">']
    for jid, lk in links.items():
        parts.append(_sym(jid, "kryds", lk))
    parts.extend(extra)
    parts.append("</svg>")
    return "".join(parts), configs, values


# realistisk og stor, som benchmarken og golden-testen bruger
SET = {
    "lille": dict(w=3, h=3, pumps=1, valves=2),
    "realistisk": dict(w=8, h=8, pumps=3, valves=14, checks=2, meters=1),
    "mellem": dict(w=15, h=15, pumps=8, valves=60, checks=6, meters=2),
    "stor": dict(w=30, h=30, pumps=20, valves=200, checks=20, meters=4),
}
