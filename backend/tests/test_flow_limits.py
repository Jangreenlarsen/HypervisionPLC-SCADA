"""PERF-5: grænser for den live flowberegning — en for stor eller for langsom tegning bevarer sit sidste resultat, og der advares
én gang (log, tæller, Status), ikke pr. runde."""
from __future__ import annotations

import logging

import pytest

from app.services import flow_calc
from app.services.flow_calc import FlowBudgetExceeded, FlowEngine, parse_topology, solve
from app.services.live_cache import LiveCache, LiveValue

from .flow_synth import SET, grid_net
from .test_flow_calc import loop

CFG = {"op": "view", "flow": {"pump": True, "capacity": 80, "rate": {"src": "P_run"}}}


def _engine() -> tuple[FlowEngine, LiveCache]:
    cache = LiveCache()
    eng = FlowEngine(cache)
    eng.reload({"d": loop()}, None)
    cache.update({"P_run": LiveValue(value=True, quality="good", ts=0)})
    return eng, cache


def _flip(cache: LiveCache, on: bool) -> None:
    cache.update({"P_run": LiveValue(value=on, quality="good", ts=0)})


def test_a_drawing_over_the_element_limit_keeps_its_last_result_and_warns_once(monkeypatch, caplog):
    eng, cache = _engine()
    eng.evaluate({("d", "p"): CFG}, {}, 1.0)
    assert cache.get("flow:d:r1").value == 80
    monkeypatch.setattr(flow_calc, "MAX_LIVE_ELEMENTS", 2)
    eng.reload({"d": loop()}, None)
    with caplog.at_level(logging.WARNING, logger="scada.flow"):
        for i in range(4):                                  # flere runder: ÉN advarsel og ÉN tæller
            _flip(cache, i % 2 == 0)
            eng.evaluate({("d", "p"): CFG}, {}, 2.0 + i)
    assert sum("over grænsen" in r.getMessage() for r in caplog.records) == 1
    st = eng.status()
    assert st["over_limit"] == 1 and "d" in st["limited"] and st["notes"]["d"]
    assert cache.get("flow:d:r1").value == 80               # det sidste resultat bevares
    assert st["runs"] == 1


def test_too_many_pumps_is_over_the_limit(monkeypatch):
    eng, cache = _engine()
    monkeypatch.setattr(flow_calc, "MAX_LIVE_PUMPS", 0)
    eng.evaluate({("d", "p"): CFG}, {}, 1.0)
    assert eng.status()["over_limit"] == 1 and eng.status()["runs"] == 0


def test_a_calculation_over_budget_is_cut_off_rests_and_then_tries_again(caplog):
    eng, cache = _engine()
    now = [1000.0]
    eng.clock = lambda: now[0]
    eng.evaluate({("d", "p"): CFG}, {}, 1.0)
    assert cache.get("flow:d:r1").value == 80
    eng.budget_s = -1.0                                     # ethvert tjek efter start er for sent
    big = {"op": "view", "flow": {**CFG["flow"], "capacity": 90}}
    with caplog.at_level(logging.WARNING, logger="scada.flow"):
        eng.evaluate({("d", "p"): big}, {}, 2.0)
        eng.evaluate({("d", "p"): {"op": "view", "flow": {**CFG["flow"], "capacity": 95}}}, {}, 3.0)   # i hvile: ingen ny beregning
    assert eng.status()["over_budget"] == 1 and eng.status()["runs"] == 1
    assert sum("afbrudt" in r.getMessage() for r in caplog.records) == 1
    assert cache.get("flow:d:r1").value == 80               # uændret
    eng.budget_s = 2.0
    now[0] += eng.cooldown_s + 1
    eng.evaluate({("d", "p"): big}, {}, 4.0)                 # hvilen er forbi: regner med de input, der gælder nu
    assert cache.get("flow:d:r1").value == 90
    assert eng.status()["runs"] == 2 and eng.status()["limited"] == {}


def test_the_solver_stops_at_its_deadline_but_is_unlimited_without_one():
    svg, configs, values = grid_net(seed=1, **SET["mellem"])
    topo = parse_topology(svg, flow_calc.piece_types(flow_calc.merged(None)))
    n, edges, pumps, _ = flow_calc.build(topo, flow_calc.merged(None), configs, {}, values.get)
    es = [(e.u, e.v, e.g) for e in edges]
    p = pumps[0]
    inj = {p.out_v: 1.0, p.in_v: -1.0}
    with pytest.raises(FlowBudgetExceeded):
        solve(n, es, inj, p.in_v, deadline=0.0)
    assert len(solve(n, es, inj, p.in_v)) == n
