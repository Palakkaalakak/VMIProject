"""Dividends received, from the trade ledger (read-only)."""
from datetime import datetime, timedelta, timezone

import pytest

from vmi import store
from vmi.data.models import Quote
from vmi.paper import dividends, engine, ledger


def q(px):
    return Quote("X", last=px, avg_volume=1e7, source="yahoo")


@pytest.fixture
def pid(temp_db):
    return engine.create_portfolio("D", "defensive", cash=10_000)["id"]


def _ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days))


def test_only_shares_held_before_each_ex_date_earn_the_dividend(pid):
    ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 10, "price": 50, "ts": _ago(100).isoformat()}, reason="t")
    ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 10, "price": 50, "ts": _ago(40).isoformat()}, reason="t")
    pay = [{"date": _ago(200).date().isoformat(), "amount": 9.0},   # before the portfolio held anything
           {"date": _ago(60).date().isoformat(), "amount": 1.0},    # 10 shares
           {"date": _ago(10).date().isoformat(), "amount": 0.5}]    # 20 shares
    res = dividends.received(pid, lambda s: pay if s == "AAA" else [])
    assert res["total"] == pytest.approx(10 * 1.0 + 20 * 0.5)
    assert res["by_symbol"] == {"AAA": pytest.approx(20.0)}


def test_split_after_trades_scales_to_todays_shares(pid):
    ledger.add_trade(pid, {"symbol": "BBB", "side": "BUY", "qty": 5, "price": 100, "ts": _ago(100).isoformat()}, reason="t")
    with store.session() as s:
        pos = [x for x in s.get(store.Portfolio, pid).positions if x.key == "BBB"][0]
        pos.qty = 20                                   # 4:1 split recorded on the position
        s.commit()
    pay = [{"date": _ago(30).date().isoformat(), "amount": 0.25}]   # split-adjusted per-share amount
    assert dividends.received(pid, lambda s: pay)["total"] == pytest.approx(20 * 0.25)


def test_sold_shares_stop_earning_and_summary_reports_return_with_dividends(pid, monkeypatch):
    engine.trade_stock(pid, "CCC", "BUY", 10, quote=q(100))
    ledger.add_trade(pid, {"symbol": "CCC", "side": "SELL", "qty": 10, "price": 100,
                           "ts": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()}, reason="t")
    from vmi.data import market
    monkeypatch.setattr(market, "dividends", lambda s: [{"date": (_ago(-5)).date().isoformat(), "amount": 3.0}])
    assert dividends.received(pid)["total"] == 0
    summ = engine.summary(pid, quotes=False, dividends=True)
    assert summ["dividends_received"] == 0
    assert summ["total_return_with_dividends"] == pytest.approx(summ["total_return"])
    assert "dividends_received" not in engine.summary(pid, quotes=False)
