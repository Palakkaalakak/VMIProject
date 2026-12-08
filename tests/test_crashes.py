from datetime import date, timedelta

import pytest

from vmi.paper import crashes, margin


def bars(closes, start=date(2020, 1, 2)):
    return {str(start + timedelta(i)): (c, c, c) for i, c in enumerate(closes)}


def test_downside_beta_and_window():
    spy, stock = [100.0], [100.0]
    for i in range(200):
        move = -0.01 - (i % 3) / 200 if i % 2 else 0.01
        spy.append(spy[-1] * (1 + move))
        stock.append(stock[-1] * (1 + 2 * move))
    beta, n = crashes.downside_beta(bars(stock), bars(spy))
    assert beta == pytest.approx(2) and n == 100
    w = crashes.window(bars([100, 110, 70, 90, 111]), "2020-01-01", "2020-01-03", "2020-01-31")
    assert w["peak"] == "2020-01-03" and w["trough"] == "2020-01-04" and w["recovered"] == "2020-01-06"


def test_crash_run_liquidates_blows_and_finds_safe_leverage():
    spy = {**bars([101]), **bars([100, 60, 80, 102], date(2020, 3, 1))}
    pos = {"sec_type": "STK", "symbol": "A", "qty": 100, "price": 100.0, "market_value": 10_000}
    out = crashes.run(margin.snapshot(10_000, [pos], 2.0), {"A": spy}, spy)
    row = next(r for r in out["rows"] if r["name"] == "2020 Covid")
    assert out["beta"] == 1 and out["assumed_beta_1"] == ["A"]
    assert row["levered"]["liquidations"] == 1 and row["levered"]["end_value"] < row["unlevered"]["end_value"]
    assert row["actual"]["levered"]["liquidations"] == 1 and not row["unlevered"]["liquidations"]
    assert 1.3 < row["safe_leverage"] < 2 and out["spy_drop_to_sale"] == pytest.approx(1 / 3)
