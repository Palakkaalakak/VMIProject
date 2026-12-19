"""Ledger: replay == live engine, admin back-dated edits, audit, expiry rows, legacy migration."""
from datetime import datetime, timedelta, timezone

import pytest

from vmi import store
from vmi.data.models import OptionQuote, Quote
from vmi.paper import engine, ledger


def q(px):
    return Quote("X", last=px, avg_volume=1e7, source="yahoo")


@pytest.fixture
def pid(temp_db):
    return engine.create_portfolio("T", "growth", cash=10_000)["id"]


@pytest.fixture
def fake_options(monkeypatch):
    from vmi.data import market
    from vmi.options import chain

    monkeypatch.setattr(chain, "option_quote", lambda s, e, k, r: OptionQuote(s, e, k, r, bid=1.9, ask=2.1, iv=0.3))
    monkeypatch.setattr(market, "last_price", lambda s: 95.0)


def test_replay_matches_live_engine(pid, fake_options):
    engine.trade_stock(pid, "AAA", "BUY", 10, quote=q(100))
    engine.trade_stock(pid, "AAA", "BUY", 5, quote=q(90))
    engine.trade_stock(pid, "AAA", "SELL", 8, quote=q(120), fees=1.5)
    engine.trade_option(pid, "AAA", "20991219", 80, "P", "SELL", 1)
    engine.trade_option(pid, "AAA", "20991219", 80, "P", "BUY", 1)
    v = ledger.verify(pid)
    assert v["ok"], v


def _undo(pid, fill, **kw):
    return ledger.undo_trade(pid, fill["id"], ledger.undo_token(fill), "mistaken fill", **kw)


def test_undo_trim_replays_cash_and_removes_cooldown(pid):
    initial = engine.trade_stock(pid, "AAA", "BUY", 10, quote=q(100))
    trim = engine.trade_stock(pid, "AAA", "SELL", quote=q(120), trim_percent=25, fees=1.5)["trade"]
    with pytest.raises(engine.TradeError, match="no-buy period"):
        engine.trade_stock(pid, "AAA", "BUY", 1, quote=q(100))
    assert _undo(pid, trim)["cash"] == pytest.approx(initial["cash"])
    assert ledger.verify(pid)["ok"]
    assert ledger.ledger(pid)[-1]["position_after"] == 10
    audit = ledger.audit(pid)[0]
    assert audit["action"] == "undo" and audit["reason"] == "mistaken fill"
    assert audit["before"]["source"] == "rebalance" and audit["before"]["fees"] == 1.5
    assert audit["after"] is None
    with pytest.raises(ledger.LedgerError, match="already have been undone"):
        _undo(pid, trim)
    # A repeat request must not undo a different order, even if SQLite reuses the ID.
    replacement = engine.trade_stock(pid, "AAA", "BUY", 1, quote=q(100))["trade"]
    assert replacement["id"] == trim["id"]
    with pytest.raises(ledger.LedgerError, match="changed since"):
        _undo(pid, trim)
    assert ledger.ledger(pid)[-1]["position_after"] == 11


def test_undo_rejects_dependent_stock_sale_without_changing_ledger(pid):
    buy = engine.trade_stock(pid, "AAA", "BUY", 100, quote=q(40))["trade"]
    engine.trade_stock(pid, "AAA", "SELL", 50, quote=q(50))
    before = ledger.ledger(pid)
    with pytest.raises(ledger.LedgerError, match="but only .* held"):
        _undo(pid, buy, allow_negative_cash=True)
    assert ledger.ledger(pid) == before and ledger.audit(pid) == []
    assert ledger.verify(pid)["ok"]


def test_undo_sale_requires_explicit_negative_cash_override(pid):
    engine.trade_stock(pid, "AAA", "BUY", 100, quote=q(10))
    sale = engine.trade_stock(pid, "AAA", "SELL", 100, quote=q(50))["trade"]
    engine.trade_stock(pid, "BBB", "BUY", 100, quote=q(110))
    with pytest.raises(ledger.LedgerError, match="cash goes negative"):
        _undo(pid, sale)
    assert ledger.audit(pid) == []
    assert _undo(pid, sale, allow_negative_cash=True)["cash"] < 0
    assert ledger.verify(pid)["ok"]


def test_undo_protects_covered_calls_and_later_contract_fills(pid, fake_options):
    stock = engine.trade_stock(pid, "AAA", "BUY", 100, quote=q(40))["trade"]
    opening = engine.trade_option(pid, "AAA", "20991219", 80, "C", "SELL", 1)["trade"]
    with pytest.raises(ledger.LedgerError, match="shares to cover"):
        _undo(pid, stock)
    closing = engine.trade_option(pid, "AAA", "20991219", 80, "C", "BUY", 1)["trade"]
    with pytest.raises(ledger.LedgerError, match="later trade"):
        _undo(pid, opening)
    _undo(pid, closing)
    assert ledger.ledger(pid)[-1]["position_after"] == -1
    _undo(pid, opening)
    assert ledger.verify(pid)["ok"]


def test_undo_protects_cash_secured_put_collateral(pid, fake_options):
    engine.trade_stock(pid, "AAA", "BUY", 100, quote=q(50))
    sale = engine.trade_stock(pid, "AAA", "SELL", 50, quote=q(90))["trade"]
    engine.trade_option(pid, "AAA", "20991219", 80, "P", "SELL", 1)
    with pytest.raises(ledger.LedgerError, match="cash collateral"):
        _undo(pid, sale, allow_negative_cash=True)
    assert ledger.verify(pid)["ok"]


def test_backdated_buy_changes_cost_and_cash_and_is_audited(pid):
    engine.trade_stock(pid, "AAA", "BUY", 10, quote=q(100))
    ts = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    res = ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 10, "price": 50, "ts": ts, "fees": 2},
                           reason="missed fill")
    assert res["state"]["ok"]
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        pos = [x for x in p.positions if x.key == "AAA"][0]
        assert pos.qty == 20 and pos.avg_cost == pytest.approx((10 * 50 + 10 * 100.05) / 20)
        assert p.cash == pytest.approx(10_000 - 500 - 2 - 10 * 100.05)
    acts = [a["action"] for a in ledger.audit(pid)]
    assert "add" in acts and "rebuild" in acts


def test_sell_before_the_shares_existed_is_rejected(pid):
    engine.trade_stock(pid, "AAA", "BUY", 10, quote=q(100))
    early = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    with pytest.raises(ledger.LedgerError, match="only 0"):
        ledger.add_trade(pid, {"symbol": "AAA", "side": "SELL", "qty": 5, "price": 100, "ts": early}, reason="x")


def test_update_and_delete_rebuild_and_keep_before_after(pid):
    t = engine.trade_stock(pid, "AAA", "BUY", 10, quote=q(100))["trade"]
    ledger.update_trade(t["id"], {"price": 80}, reason="wrong fill")
    with store.session() as s:
        assert s.get(store.Portfolio, pid).cash == pytest.approx(10_000 - 800)
        assert s.get(store.Trade, t["id"]).edited
    ledger.delete_trade(t["id"], reason="never happened")
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        assert p.cash == pytest.approx(10_000) and not p.positions
    log = ledger.audit(pid)
    upd = next(a for a in log if a["action"] == "update")
    assert upd["before"]["price"] == pytest.approx(100.05) and upd["after"]["price"] == 80


def test_reason_is_required(pid):
    with pytest.raises(ledger.LedgerError):
        ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 1, "price": 1}, reason=" ")


def test_expired_option_leaves_a_closing_row(pid, monkeypatch):
    from vmi.data import market
    from vmi.options import chain

    monkeypatch.setattr(market, "last_price", lambda s: 120.0)
    with pytest.raises(engine.TradeError, match="expired"):
        engine.trade_option(pid, "AAA", "20200117", 100, "P", "SELL", 1)
    ledger.add_trade(pid, {"symbol": "AAA", "sec_type": "OPT", "side": "SELL", "qty": 1, "price": 2,
                           "expiry": "20200117", "strike": 100, "right": "P", "ts": "2020-01-15T16:00:00Z"},
                     reason="historical fill")
    engine.settle_expired(pid)
    kinds = [t["kind"] for t in engine.trades(pid)]
    assert "expiry" in kinds
    assert ledger.verify(pid)["ok"]


def test_running_ledger_view(pid):
    engine.trade_stock(pid, "AAA", "BUY", 10, quote=q(100))
    engine.trade_stock(pid, "AAA", "SELL", 4, quote=q(110))
    rows = ledger.ledger(pid)
    assert [r["position_after"] for r in rows] == [10, 6]


def test_legacy_database_gets_new_columns(tmp_path, monkeypatch):
    import sqlite3

    from vmi import config

    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("create table trades (id integer primary key, portfolio_id int, ts text, key text, symbol text, "
              "sec_type text, side text, qty float, price float, mid float, slippage float, liquidity text, "
              "multiplier int, note text)")
    c.execute("insert into trades values (1,1,'2026-01-01 00:00:00','A','A','STK','BUY',1,1,1,0,'liquid',1,'')")
    c.commit()
    c.close()
    monkeypatch.setattr(config.Settings, "database_url", property(lambda self: f"sqlite:///{db}"))
    monkeypatch.setattr(store, "_engine", None)
    monkeypatch.setattr(store, "_Session", None)
    with store.session() as s:
        t = s.get(store.Trade, 1)
        assert t.kind == "fill" and t.source == "paper" and t.fees == 0 and t.context == {}


def test_journal_records_daily_marks_and_exports(pid, monkeypatch):
    from vmi.data import market
    from vmi.paper import journal

    monkeypatch.setattr(market, "last_price", lambda s: 110.0)
    engine.trade_stock(pid, "AAA", "BUY", 10, quote=q(100))
    journal.record(pid, day="2026-11-10", analyse=False)
    journal.record(pid, day="2026-11-10", analyse=False)          # same day: upsert, not duplicate
    rows = journal.marks(pid)
    assert len(rows) == 2
    port = next(r for r in rows if r["key"] == journal.PORTFOLIO_KEY)
    assert port["value"] == pytest.approx(10_000 - 1000.5 + 1100)
    ex = journal.export(pid)
    assert ex["verify"]["ok"] and len(ex["ledger"]) == 1 and ex["daily_marks"]



def test_portfolio_mark_cache_survives_weekend_and_refreshes_when_session_opens(pid, monkeypatch):
    from vmi.data import market, market_hours

    class Clock(datetime):
        instant = datetime(2026, 11, 27, 20, 10, tzinfo=market_hours.ET)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    calls = []
    monkeypatch.setattr(engine, "datetime", Clock)
    monkeypatch.setattr(market, "last_price", lambda sym: calls.append(sym) or (100 + len(calls)))
    engine.trade_stock(pid, "AAA", "BUY", 2, quote=q(100))
    first = engine.summary(pid)["positions"][0]
    Clock.instant += timedelta(days=2)
    assert engine.summary(pid)["positions"][0]["price"] == first["price"] == 101
    engine.trade_stock(pid, "AAA", "BUY", 1, quote=q(100))
    assert engine.summary(pid)["positions"][0]["market_value"] == 3 * 101
    assert len(calls) == 1
    Clock.instant = datetime(2026, 11, 30, 9, 30, tzinfo=market_hours.ET)
    assert engine.summary(pid)["positions"][0]["price"] == 102
    assert len(calls) == 2


def test_option_capture_replays_corrected_legs_without_changing_manual_what_if(pid, fake_options):
    from vmi.options import book

    result = engine.trade_option(pid, "AAA", "20991219", 80, "P", "SELL", 1)
    tid, sid = result["trade"]["id"], result["snapshot_id"]
    old = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    added = ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 2, "price": 90, "ts": old}, "missed fill")
    cap = book.get(sid)["inputs"]
    assert {p["type"]: p["qty"] for p in cap["legs"]} == {"OPT": -1, "STK": 2}
    manual = book.snapshot_legs("AAA", cap["legs"], 95, pid=pid)
    ledger.delete_trade(added["trade_id"], "wrong portfolio")
    ledger.delete_trade(tid, "cancelled")
    assert book.get(sid)["inputs"]["legs"] == []
    assert book.recompute(sid)["result"]["net_entry_cost"] == 0
    assert len(book.get(manual)["inputs"]["legs"]) == 2


def test_deposit_is_effective_dated_but_not_profit(pid):
    from datetime import date

    from vmi.paper import autotrade, journal

    at = datetime.fromisoformat("2026-01-06T15:00:00+00:00")
    ledger.add_deposit(pid, 10_000, at, "Savings")
    cutoff = autotrade._future_deposits(pid)
    assert cutoff(at - timedelta(seconds=1)) == 10_000
    assert cutoff(at) == 0
    assert journal.snapshot(pid, "2026-01-06T14:59:00Z")["cash"] == 10_000
    assert journal.snapshot(pid, "2026-01-06T15:00:00Z")["cash"] == 20_000
    before = engine.summary(pid, quotes=False)
    assert before["total_return"] == before["investment_pnl"] == 0
    assert before["capital_contributed"] == 20_000
    assert ledger.ledger(pid) == [] and ledger.verify(pid)["ok"]
    history = journal.history(pid, start=date(2026, 1, 5), end=date(2026, 1, 7), include_performance=True)
    assert history["period_return"] == 0 and history["range_trades"] == 0
    opt = {"symbol": "AAA", "sec_type": "OPT", "qty": 1, "expiry": "20260220", "strike": 80, "right": "P"}
    ledger.add_trade(pid, {**opt, "side": "SELL", "price": 3, "ts": "2026-01-07T15:00:00Z", "fees": 1}, reason="open")
    ledger.add_trade(pid, {**opt, "side": "BUY", "price": 1, "ts": "2026-01-08T15:00:00Z", "fees": 1}, reason="close")
    after = engine.summary(pid, quotes=False)
    assert after["investment_pnl"] == pytest.approx(198) and after["total_return"] == pytest.approx(198 / 20_000)
    assert len(journal.export(pid)["cash_deposits"]) == 1


def test_deposit_reopens_only_equity_sized_allocation(pid):
    from vmi.paper import autotrade

    autotrade.update_settings(pid, {"target_positions": 10})
    invested = 1000
    lvl = {"fraction": .25}

    def room():
        equity = engine.summary(pid, quotes=False)["equity"]
        return autotrade._buy_amount(pid, None, lvl, 100, equity, autotrade.settings(pid), invested)[0]

    assert room() == 0
    ledger.add_deposit(pid, 10_000)
    assert room() == 500
    autotrade.update_settings(pid, {"sizing_mode": "manual", "manual_allocation": 1000})
    assert room() == 0
    assert engine.size_for(pid, "AAA", price=100)["full_allocation"] == 1000
    engine.delete_portfolio(pid)
    with store.session() as db:
        assert not db.query(store.CashDeposit).count()


def test_live_fills_preserve_cash_and_share_collateral(pid, fake_options, monkeypatch):
    from vmi.options import book

    monkeypatch.setattr(book, "snapshot_portfolio", lambda *a, **kw: None)
    engine.trade_option(pid, "AAA", "20991219", 80, "P", "SELL", 1)
    with pytest.raises(engine.TradeError, match="free cash"):
        engine.trade_stock(pid, "BBB", "BUY", 25, quote=q(100))
    engine.trade_option(pid, "AAA", "20991219", 80, "P", "BUY", 1)
    engine.trade_stock(pid, "AAA", "BUY", 100, quote=q(50))
    engine.trade_option(pid, "AAA", "20991219", 80, "C", "SELL", 1)
    with pytest.raises(engine.TradeError, match="shares are reserved"):
        engine.trade_stock(pid, "AAA", "SELL", 1, quote=q(55))
    engine.trade_option(pid, "AAA", "20991219", 80, "C", "BUY", 1)
    assert engine.trade_stock(pid, "AAA", "SELL", 1, quote=q(55))["position"]["qty"] == 99


def test_cagr_annualises_deposit_adjusted_return_and_ignores_prefunding_days(pid):
    from datetime import date

    import pandas as pd

    from vmi.paper import journal

    ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 100, "price": 100,
                           "ts": "2023-01-03T15:00:00Z"}, reason="seed holding")
    ledger.add_deposit(pid, 5_000, datetime.fromisoformat("2024-06-01T15:00:00+00:00"), "Added savings")
    prices = pd.DataFrame({"close": [100, 121]}, index=pd.to_datetime(["2023-01-03", "2024-01-03"]))
    end = date(2025, 1, 3)
    result = journal.history(pid, date(2020, 1, 1), end, history_fn=lambda s: prices)
    days = (end - date(2023, 1, 3)).days
    assert result["cagr_days"] == days
    assert result["period_return"] == pytest.approx(.21)
    assert result["cagr"] == pytest.approx(1.21 ** (365.2425 / days) - 1)
    assert result["range_investment_pnl"] == pytest.approx(2100)
    assert result["range_deposits"] == 5000
    short = journal.history(pid, date(2024, 12, 1), end, history_fn=lambda s: prices)
    assert short["cagr"] is None
