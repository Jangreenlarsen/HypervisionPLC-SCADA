"""PERF-5: flowberegningen giver præcis de samme tal efter optimeringen af løseren (heap til pivotvalg) som før.

`fixtures/flow_golden.json` er genereret med løseren FØR ændringen (lineær søgning efter laveste grad) på de syntetiske net
(`flow_synth.py`) og på demoens tegninger. Testen kræver lighed med de gemte tal (afrundet som motoren selv gør: 0,1 l/min), og at
den rå løsning stadig er den samme som en reference-løser med den gamle pivotregel."""
from __future__ import annotations

import glob
import json
from pathlib import Path

import pytest

from app.services import flow_calc
from app.services.flow_calc import compute, parse_topology, solve
from app.services.flow_defs import kind_of, merged, piece_types

from .flow_synth import SET, grid_net

GOLDEN = Path(__file__).parent / "fixtures" / "flow_golden.json"
DEMO = Path(__file__).resolve().parents[2] / "demo"
DEFS = merged(None)
PUMP = {"op": "view", "flow": {"pump": True, "capacity": 100, "rate": {"src": "@val:1", "max": 1}}}


def _result(svg: str, configs: dict, values: dict) -> dict:
    topo = parse_topology(svg, piece_types(DEFS))
    ports: dict[str, dict[str, float]] = {}
    flows, notes, stats = compute(topo, DEFS, configs, {}, values.get, ports)
    return {"flows": dict(sorted(flows.items())), "notes": notes, "stats": stats,
            "ports": {k: dict(sorted(v.items())) for k, v in sorted(ports.items())}}


def cases() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name, kw in SET.items():
        for seed in ((1,) if name == "stor" else (1, 2, 3)):     # stor tager sekunder: ét net
            svg, configs, values = grid_net(seed=seed, **kw)
            out[f"{name}-{seed}"] = _result(svg, configs, values)
    for f in sorted(glob.glob(str(DEMO / "**" / "*.svg"), recursive=True)):
        svg = Path(f).read_text(encoding="utf-8")
        topo = parse_topology(svg, piece_types(DEFS))
        configs = {e.id: PUMP for e in topo.elements.values() if e.kind == "symbol" and kind_of(DEFS, e.type) == "pump"}
        out["demo-" + Path(f).stem] = _result(svg, configs, {})
    return out


@pytest.fixture(scope="module")
def fresh() -> dict[str, dict]:
    return cases()


def test_golden_file_covers_every_case(fresh):
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert set(golden) == set(fresh)


def test_the_flow_results_are_unchanged_since_before_the_solver_optimisation(fresh):
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name, res in fresh.items():
        assert json.loads(json.dumps(res)) == golden[name], name


def _solve_reference(n, edges, inject, ground, deadline=None):
    """Den gamle løser: laveste grad først med lineær søgning — præcis som før PERF-5 (referencen til sammenligning)."""
    rows: dict[int, dict[int, float]] = {}
    for u, v, g in edges:
        if u == v or g <= 0:
            continue
        for a, b in ((u, v), (v, u)):
            r = rows.setdefault(a, {})
            r[a] = r.get(a, 0.0) + g
            r[b] = r.get(b, 0.0) - g
    reach = {ground}
    stack = [ground]
    while stack:
        x = stack.pop()
        for y in rows.get(x, {}):
            if y not in reach:
                reach.add(y)
                stack.append(y)
    A = {i: {j: w for j, w in rows[i].items() if j in reach and j != ground} for i in reach if i != ground and i in rows}
    b = {i: inject.get(i, 0.0) for i in A}
    order, pivots, rhs, alive = [], {}, {}, set(A)
    while alive:
        k = min(alive, key=lambda i: (len(A[i]), i))
        alive.discard(k)
        row = A.pop(k)
        piv = row.get(k, 0.0)
        if abs(piv) < flow_calc.EPS:
            pivots[k], rhs[k] = {}, 0.0
            order.append(k)
            for j in row:
                if j in A:
                    A[j].pop(k, None)
            continue
        bk = b.pop(k)
        for j, _ in list(row.items()):
            if j == k or j not in A:
                continue
            f = A[j].get(k, 0.0) / piv
            if f == 0.0:
                continue
            for m, akm in row.items():
                if m == k:
                    continue
                A[j][m] = A[j].get(m, 0.0) - f * akm
            A[j].pop(k, None)
            b[j] -= f * bk
        pivots[k], rhs[k] = row, bk
        order.append(k)
    V = [0.0] * n
    for k in reversed(order):
        row = pivots[k]
        piv = row.get(k, 0.0)
        if abs(piv) < flow_calc.EPS:
            continue
        V[k] = (rhs[k] - sum(w * V[j] for j, w in row.items() if j != k)) / piv
    return V


@pytest.mark.parametrize("name,seed", [("realistisk", 1), ("mellem", 2), ("stor", 3)])
def test_the_raw_potentials_are_bit_identical_to_the_old_pivot_rule(name, seed):
    svg, configs, values = grid_net(seed=seed, **SET[name])
    topo = parse_topology(svg, piece_types(DEFS))
    n, edges, pumps, _ = flow_calc.build(topo, DEFS, configs, {}, values.get)
    assert pumps
    es = [(e.u, e.v, e.g) for e in edges]
    p = pumps[0]
    inj = {p.out_v: 1.0, p.in_v: -1.0}
    assert solve(n, es, inj, p.in_v) == _solve_reference(n, es, inj, p.in_v)
