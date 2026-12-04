"""QA-5 (Q-16): regler der findes i både backend og frontend læser samme testvektorer (shared/testvectors/rules.json).
Frontend-siden: frontend/src/lib/sharedVectors.test.ts. Uenighed betyder, at den ene side er ændret uden den anden."""
import json
import math
from pathlib import Path

import pytest

from app.services.expression import ExpressionError, evaluate, validate_expression
from app.services.tags import rationale_minutes, rationale_text

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "shared" / "testvectors" / "rules.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", VECTORS["expression"]["eval"], ids=lambda c: f"{c['src']}@{c['x']}")
def test_expression_eval(case):
    got = evaluate(case["src"], case["x"])
    if case["expect"] is None:
        assert got is None
    else:
        assert got is not None and math.isclose(got, case["expect"], rel_tol=1e-9, abs_tol=1e-12)


@pytest.mark.parametrize("src", VECTORS["expression"]["invalid"])
def test_expression_invalid(src):
    with pytest.raises(ExpressionError):
        validate_expression(src)


def test_expression_too_long():
    with pytest.raises(ExpressionError):
        validate_expression("1" * VECTORS["expression"]["too_long"])


@pytest.mark.parametrize("case", VECTORS["rationale_text"]["cases"])
def test_rationale_text(case):
    text = case.get("input", case["repeat"] * case.get("count", 0) if "repeat" in case else None)
    if case.get("expect") == "error":
        with pytest.raises(ValueError):
            rationale_text(text, "alarm_action")
    else:
        want = text if case.get("expect_same") else case["expect"]
        assert rationale_text(text, "alarm_action") == want


@pytest.mark.parametrize("value", VECTORS["rationale_minutes"]["valid"])
def test_rationale_minutes_valid(value):
    assert rationale_minutes(value) == value


@pytest.mark.parametrize("value", VECTORS["rationale_minutes"]["invalid"])
def test_rationale_minutes_invalid(value):
    with pytest.raises(ValueError):
        rationale_minutes(value)
