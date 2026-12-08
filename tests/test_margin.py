from datetime import datetime

import pytest

from vmi.paper import margin


def pos(price=100.0, qty=100):
    return {"sec_type": "STK", "symbol": "A", "qty": qty, "price": price, "market_value": price * qty}


def test_tiered_interest_is_blended_on_360_days():
    assert margin.daily_interest(200_000, 0.04) == pytest.approx((100_000 * .055 + 100_000 * .05) / 360)
    assert margin.daily_interest(36_000, flat=0.10) == pytest.approx(10)
    assert margin.daily_interest(-5) == 0


def test_snapshot_liquidation_drop_stress_and_cap():
    s = margin.snapshot(10_000, [pos()], 3.0)
    assert s["capped"] and s["leverage"] == 2 and s["borrowed"] == 10_000
    assert s["liquidation_drop"] == pytest.approx(1 / 3)
    assert s["positions"][0]["price_alone"] == pytest.approx(200 / 3)
    assert s["buying_power"] == 0 and s["excess_liquidity"] == 5_000
    last = s["stress"][-1]                                   # -50%: equity 0
    assert last["blown"] and last["margin_call"] and not s["stress"][2]["margin_call"]
    assert margin.snapshot(1_500, [pos()], 2)["max_leverage"] == 1
    assert margin.snapshot(10_000, [pos()], 2, overrides={"A": 1.0})["max_leverage"] == 1


def run(day2, leverage=2.0):
    rows = [(datetime(2026, 1, 5, 10), {"key": "A", "symbol": "A", "sec_type": "STK", "side": "BUY", "qty": 100,
                                         "price": 100.0, "ts": "2026-01-05T15:00:00", "fees": 0})]
    bars = {"A": {"2026-01-05": (100, 100, 100), "2026-01-06": day2}}
    return margin.replay(10_000, rows, ["2026-01-05", "2026-01-06"], bars, leverage)


def test_replay_forced_sale_at_low_even_when_close_recovers():
    r = run((90, 62, 100))
    event, = r["liquidations"]
    assert event["when"] == "daily low" and r["blown"] is None
    sold = event["sold"][0]
    assert sold["price"] == 62 and sold["shares"] == pytest.approx(45.26, abs=0.01)
    assert event["loss"] == pytest.approx(sold["shares"] * 38)
    assert r["ending_equity"] < 10_000                       # reduced position carried into the recovery


def test_replay_gap_through_zero_blows_account_and_leaves_debt():
    r = run((40, 40, 90))
    assert r["blown"]["date"] == "2026-01-06" and r["liquidations"][0]["when"] == "gap open"
    assert r["blown"]["debt"] == pytest.approx(2_000, abs=5) and r["return"] == -1 and r["max_drawdown"] == 1


def test_replay_unlevered_has_no_loan():
    r = run((40, 40, 50), leverage=1)
    assert not r["liquidations"] and r["interest"] == 0 and r["ending_equity"] == 5_000


def test_what_if_end_to_end_does_not_touch_ledger(temp_db, monkeypatch):
    import pandas as pd

    from vmi.data import market
    from vmi.paper import engine

    pid = engine.create_portfolio("m", "growth", cash=10_000)["id"]
    monkeypatch.setattr(market, "history", lambda *a, **k: pd.DataFrame(columns=["open", "high", "low", "close"]))
    r = margin.what_if(pid, 2.0)
    assert r["replay"]["ending_equity"] == 10_000 and "error" in r["now"] and not engine.trades(pid)


def test_replay_continues_after_liquidation_and_blow_out():
    def buy(day, qty, price):
        return (datetime(2026, 1, day, 10), {"key": "A", "symbol": "A", "sec_type": "STK", "side": "BUY", "qty": qty,
                                             "price": price, "ts": f"2026-01-{day:02}T15:00:00", "fees": 0})
    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    bars = {"A": dict(zip(days, [(100, 100, 100), (90, 62, 80), (80, 80, 90)]))}
    r = margin.replay(10_000, [buy(5, 100, 100.0), buy(7, 1, 80.0)], days, bars, 2.0)
    assert len(r["liquidations"]) == 1 and r["blown"] is None and r["liquidation_loss"] > 0
    assert r["ending_equity"] > r["points"][1]["equity"]          # reduced position still moves
    bars["A"][days[1]] = (55, 55, 55)                              # equity 1,000: below the minimum
    r = margin.replay(10_000, [buy(5, 100, 100.0), buy(7, 1, 80.0)], days, bars, 2.0)
    assert r["blown"]["date"] == days[1] and len(r["liquidations"]) == 1
    assert r["ending_equity"] > r["blown"]["equity"]               # remaining cash still buys, without margin
