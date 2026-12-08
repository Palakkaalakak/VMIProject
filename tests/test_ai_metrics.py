"""Portfolio figures and the answer guard, with stubs."""
import pandas as pd

import math

import pytest

from vmi import ai_calc, ai_metrics


def test_guard_retries_placeholders_then_removes_them():
    bad = "Benchmark drawdown: [Significantly Higher]\nLikely a fraction of SPY's volatility."
    assert ai_metrics.problems(bad)
    assert not ai_metrics.problems("Drawdown 12.1% vs 18.9%. See [source](https://x.com) [https://x.com/data]")
    seen = []
    assert ai_metrics.guarded(lambda c: seen.append(c) or ("fine 3%" if c else bad)) == "fine 3%" and len(seen) == 2
    assert "[Significantly" not in ai_metrics.guarded(lambda c: bad)


def test_compare_computes_the_same_days(monkeypatch):
    days = pd.bdate_range("2024-01-01", periods=5)
    report = {"points": [{"day": str(d.date()), "period_return": r, "positions": []}
                         for d, r in zip(days[1:], (0.1, -0.01, 0.0, 0.05))], "stocks": []}
    monkeypatch.setattr(ai_metrics.journal, "history", lambda *a, **k: report)
    spy = dict(zip((d.date() for d in days), (100, 110, 99, 99, 120)))
    monkeypatch.setattr(ai_metrics.journal, "_closes", lambda syms, fn: {s: (list(spy), spy) for s in syms})
    out = ai_metrics.compare(1)
    assert out["portfolio"]["total_return_pct"] == 5.0 and out["benchmarks"]["SPY"]["total_return_pct"] == 20.0
    assert out["benchmarks"]["SPY"]["max_drawdown_pct"] == 10.0 and out["benchmarks"]["SPY"]["beta"] == 1.0
    assert out["portfolio"]["max_drawdown_pct"] == 10.0


@pytest.mark.parametrize("expression, expected", [
    ("(57.91 - 20) / 2 % 7", ((57.91 - 20) / 2) % 7), ("sin(pi/2) + ln(e) + log(8, 2) + root(27, 3)", 8),
    ("factorial(5) + comb(5, 2) + floor(2.7) + ceil(2.2)", 135), ("mean([1, 2, 6]) + median(1, 2, 6)", 5),
    ("correlation([1,2,3], [2,4,6])", 1), ("cagr(100, 121, 2)", 0.1), ("irr([-100, 110])", 0.1), ("npv(0.1, [-100, 110])", 0),
])
def test_calculator(expression, expected):
    assert math.isclose(ai_calc.calculate(expression), expected, abs_tol=1e-6)


@pytest.mark.parametrize("expression", ["__import__('os')", "(1).real", "open('x')", "9**9**9", "factorial(100000)", "x + 1",
                                        "[1]*100000000", "'a'*9"])
def test_calculator_refuses(expression):
    assert ai_calc.run({"expression": expression}).startswith("Calculator error")


def test_period_risk_needs_enough_days(monkeypatch):
    monkeypatch.setattr(ai_metrics.journal, "history", lambda *a, **k: {"first_day": "2024-01-02"})
    monkeypatch.setattr(ai_metrics, "compare", lambda *a, **k: {"trading_days": 3})
    assert "Not enough data" in ai_metrics.period_risk(1)["note"]
