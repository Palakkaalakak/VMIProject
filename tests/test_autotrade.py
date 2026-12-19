"""Tranche plans: sizing modes, live auto-fill vs alert-only, backfill of levels hit while offline."""
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from types import SimpleNamespace

from vmi import store
from vmi.data.models import Quote
from vmi.paper import autotrade, engine, ledger


def quote(px):
    return lambda sym: Quote(sym, last=px, avg_volume=1e7, source="yahoo")


def no_history(sym):
    return pd.DataFrame()


@pytest.fixture
def pid(temp_db, monkeypatch):
    from vmi.data import market
    monkeypatch.setattr(market, "last_price", lambda s: 100.0)
    return engine.create_portfolio("A", "growth", cash=100_000, target_positions=10)["id"]


def _trades(pid):
    return engine.trades(pid)


def test_sizing_modes(pid, temp_db):
    with store.session() as s:
        w = store.Watchlist(name="Growth")
        s.add(w)
        s.flush()
        for sym in ("A", "B", "C", "D"):
            s.add(store.WatchItem(watchlist_id=w.id, symbol=sym, supports=[]))
        s.commit()
        wid = w.id
    assert autotrade.full_allocation(pid, 100_000)["full"] == pytest.approx(10_000)        # target: 10 positions
    autotrade.update_settings(pid, {"watchlist_id": wid})
    assert autotrade.full_allocation(pid, 100_000)["full"] == pytest.approx(25_000)        # default: watchlist size
    autotrade.update_settings(pid, {"sizing_mode": "manual", "manual_allocation": 5_000})
    assert autotrade.full_allocation(pid, 100_000)["full"] == pytest.approx(5_000)
    plan = autotrade.upsert_plan(pid, "AAA", buy_levels=[90], allocation=8_000, multiplier=0.5)
    with store.session() as s:
        assert autotrade.full_allocation(pid, 1, s.get(store.TranchePlan, plan["id"]))["full"] == 4_000


def test_alert_only_by_default(pid):
    autotrade.upsert_plan(pid, "AAA", buy_levels=[{"price": 95}, {"price": 85}], intrinsic_value=120)
    ev = autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True)
    assert [e["event"] for e in ev] == ["level_alert"] and not _trades(pid)
    assert autotrade.get_plans(pid)[0]["buy_levels"][0]["status"] == "alerted"


def test_auto_fill_respects_iv_hours_and_allocation(pid):
    autotrade.update_settings(pid, {"auto_trade": True})
    autotrade.upsert_plan(pid, "AAA", buy_levels=[{"price": 95, "fraction": 0.5}, {"price": 85, "fraction": 0.5}],
                          intrinsic_value=120)
    ev = autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: False)
    assert not _trades(pid) and ev[0]["why"] == "outside regular hours"
    ev = autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True)
    t = _trades(pid)
    assert len(t) == 1 and t[0]["source"] == "auto"
    assert t[0]["qty"] * t[0]["price"] == pytest.approx(5_000, rel=1e-3)                    # half of 10k
    assert t[0]["context"]["plan"]["allocation"]["full"] == pytest.approx(10_000)
    autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True)  # fires once
    assert len(_trades(pid)) == 1


def test_not_below_iv_is_not_bought(pid):
    autotrade.update_settings(pid, {"auto_trade": True})
    autotrade.upsert_plan(pid, "AAA", buy_levels=[95], intrinsic_value=90)
    autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True)
    assert not _trades(pid)


def test_backfill_while_offline_and_gap_down(pid):
    autotrade.update_settings(pid, {"auto_trade": True})
    autotrade.upsert_plan(pid, "AAA", buy_levels=[{"price": 95, "fraction": 0.5}, {"price": 85, "fraction": 0.5}],
                          intrinsic_value=120)
    from sqlalchemy import select                    # last check 10 days ago
    with store.session() as s:
        p = s.scalar(select(store.TranchePlan))
        p.last_checked = datetime.now(timezone.utc) - timedelta(days=21)
        s.commit()
    days = pd.bdate_range(date.today() - timedelta(days=20), date.today() - timedelta(days=1))   # >= 6 bars any weekday
    bars = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}, index=days)
    bars.iloc[2, :] = [97.0, 98.0, 94.0, 96.0]       # touches 95 intraday → fill at 95
    bars.iloc[5, :] = [82.0, 84.0, 80.0, 83.0]       # gaps below 85 → fill at the open 82
    ev = autotrade.run(pid, quote_fn=quote(100), history_fn=lambda s: bars, in_session=lambda: True)
    t = sorted(_trades(pid), key=lambda r: r["ts"])
    assert [e["event"] for e in ev] == ["backfill_buy"] * 2
    assert [round(r["mid"], 2) for r in t] == [95.0, 82.0] and all(r["source"] == "auto-backfill" for r in t)
    assert t[0]["ts"][:10] == str(days[2].date()) and "gapped" in t[1]["note"]
    assert sum(r["qty"] for r in t) * 82 <= 10_000.01
    assert ledger.verify(pid)["ok"]
    assert autotrade.get_plans(pid)[0]["status"] == "active"


@pytest.mark.parametrize("mode", ["full", "update"])
def test_backdate_fetches_history_beyond_one_year(pid, monkeypatch, mode):
    from vmi.data import market

    now = datetime(2026, 12, 5, 17, tzinfo=timezone.utc)
    start = date(2023, 12, 5)
    autotrade.update_settings(pid, {"auto_trade": True})
    autotrade.upsert_plan(pid, "AAA", buy_levels=[95], intrinsic_value=110)
    if mode == "update":
        with store.session() as s:
            p = s.get(store.Portfolio, pid)
            p.settings = {**p.settings, "backdater_checkpoint": str(start)}
            s.commit()

    calls = []

    def history(symbol, period, *, force):
        calls.append((symbol, period, force))
        return pd.DataFrame({"open": [94.], "high": [96.], "low": [90.], "close": [94.]},
                            index=pd.to_datetime([start]))

    monkeypatch.setattr(market, "history", history)
    result = autotrade.backdate(pid, 1096 if mode == "full" else 30, mode=mode, now=now)
    assert calls == [("AAA", "5y", True)]
    assert result["days"] == 1096 and result["start"] == str(start)
    assert result["buys"] == 1 and _trades(pid)[0]["ts"].startswith(str(start))
    assert ledger.verify(pid)["ok"]


@pytest.mark.parametrize("mode, days", [("full", 1827), ("additive", 1828), ("update", 30)])
def test_backdate_five_year_limit(pid, monkeypatch, mode, days):
    from vmi.data import market

    now = datetime(2024, 3, 1, 17, tzinfo=timezone.utc)
    start = date(2019, 3, 1)  # exactly five calendar years, spanning two leap days
    earlier = start - timedelta(days=1)
    autotrade.update_settings(pid, {"auto_trade": True})
    autotrade.upsert_plan(pid, "AAA", buy_levels=[95], intrinsic_value=110)
    if mode == "update":
        with store.session() as s:
            p = s.get(store.Portfolio, pid)
            p.settings = {**p.settings, "backdater_checkpoint": str(earlier)}
            s.commit()

    calls = []

    def history(symbol, period, *, force):
        calls.append((symbol, period, force))
        return pd.DataFrame({"open": 94., "high": 96., "low": 90., "close": 94.},
                            index=pd.to_datetime([earlier, start]))

    monkeypatch.setattr(market, "history", history)
    result = autotrade.backdate(pid, days, mode=mode, now=now)
    assert calls == [("AAA", "10y", True)]
    assert result["days"] == 1827 and result["start"] == str(start)
    assert result["buys"] == 1 and _trades(pid)[0]["ts"].startswith(str(start))
    if mode == "update":
        assert any("Checkpoint predates the supported window" in warning for warning in result["warnings"])
    assert ledger.verify(pid)["ok"]


def test_sell_level_over_iv(pid):
    autotrade.update_settings(pid, {"auto_trade": True})
    engine.trade_stock(pid, "AAA", "BUY", 30, quote=Quote("AAA", last=100, avg_volume=1e7, source="yahoo"))
    autotrade.upsert_plan(pid, "AAA", buy_levels=[], sell_levels=[{"over_iv": 0.5, "fraction": 1 / 3}],
                          intrinsic_value=100)
    autotrade.run(pid, quote_fn=quote(151), history_fn=no_history, in_session=lambda: True)
    sells = [t for t in _trades(pid) if t["side"] == "SELL"]
    assert len(sells) == 1 and sells[0]["qty"] == pytest.approx(10)


def test_plans_from_watchlist_use_the_stated_supports_as_tranches(pid):
    with store.session() as s:
        w = store.Watchlist(name="W")
        s.add(w)
        s.flush()
        s.add(store.WatchItem(watchlist_id=w.id, symbol="AAA", intrinsic_value=100, iv_source="manual", supports=[110, 95, 80, 70, 60]))
        s.add(store.WatchItem(watchlist_id=w.id, symbol="BBB", intrinsic_value=50, iv_source="auto", supports=[40, 35, 30]))
        s.add(store.WatchItem(watchlist_id=w.id, symbol="CCC", supports=[]))
        s.commit()
        wid = w.id
    res = autotrade.plans_from_watchlist(pid, wid)
    assert sorted(res["created"]) == ["AAA", "BBB", "CCC"]
    plans = {p["symbol"]: p for p in autotrade.get_plans(pid)}
    assert [l["price"] for l in plans["AAA"]["buy_levels"]] == [110, 95, 80, 70, 60]      # the number of tranches follows the stated supports
    assert [round(l["fraction"], 3) for l in plans["AAA"]["buy_levels"]] == [0.2] * 5
    assert len(plans["BBB"]["buy_levels"]) == 3 and plans["CCC"]["buy_levels"] == []
    assert plans["AAA"]["intrinsic_value"] == 100 and plans["BBB"]["intrinsic_value"] is None   # only a typed IV is copied
    assert res["settings"]["sizing_mode"] == "watchlist"


def test_hand_entered_order_at_a_level_fills_it_so_automation_does_not_double_buy(pid):
    autotrade.update_settings(pid, {"auto_trade": True})
    autotrade.upsert_plan(pid, "AAA", buy_levels=[{"price": 95, "fraction": 0.5}, {"price": 85, "fraction": 0.5}],
                          intrinsic_value=120)
    res = ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 20, "price": 94.0,
                                 "ts": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()}, reason="done by hand")
    assert res["plan_level"] == "AAA level 95"
    lv = autotrade.get_plans(pid)[0]["buy_levels"]
    assert lv[0]["status"] == "filled" and lv[0]["trade_id"] == res["trade_id"] and lv[1]["status"] == "pending"
    autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True)
    assert len(_trades(pid)) == 1                                   # level 95 not bought again


def test_live_cooldown_is_per_tranche_and_done_plans_can_repeat(pid):
    autotrade.update_settings(pid, {"auto_trade": True, "backfill": False})
    autotrade.upsert_plan(pid, "AAA", allocation=10_000, buy_levels=[110, 100, 90, 80], status="done")
    for price in [110, 100, 80]:
        ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 1, "price": price,
                               "ts": "2026-11-16T18:00:00Z"}, reason="earlier tranche")

    def run(day, price):
        return autotrade.run(pid, quote_fn=quote(price), history_fn=no_history, in_session=lambda: True,
                             now=datetime(2026, 11, day, 18, tzinfo=timezone.utc))

    # Yesterday's buy at 80 holds the higher levels back for the wait.
    assert not run(17, 90)
    assert [e["event"] for e in run(19, 90)] == ["auto_buy"]
    assert _trades(pid)[0]["context"]["plan"]["level"] == 2
    assert not run(20, 90)
    assert len([t for t in _trades(pid) if t["source"] == "auto"]) == 1
    run(24, 90)
    assert len([t for t in _trades(pid) if t["source"] == "auto"]) == 2   # one more, after the wait
    assert autotrade.get_plans(pid)[0]["status"] == "active"


@pytest.mark.parametrize("mode", ["additive", "update", "full"])
def test_backdate_fills_distinct_levels_and_repeats_only_after_configured_wait(pid, mode):
    autotrade.update_settings(pid, {"tranche_cooldown_days": 2})
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=8_000, buy_levels=[
        {"price": 95, "fraction": .15}, {"price": 85, "fraction": .15}])
    bars = pd.DataFrame([{"open": 84, "high": 90, "low": 80}] * 3,
                        index=["2026-11-16", "2026-11-17", "2026-11-18"])
    kwargs = dict(mode=mode, now=datetime(2026, 11, 19, 18, tzinfo=timezone.utc), history_fn=lambda _: bars)
    result = autotrade.backdate(pid, 10, **kwargs)
    assert [(e["day"], e["level"]) for e in result["events"]] == [
        ("2026-11-16", 95), ("2026-11-18", 85)]
    assert "same-tranche cooldown" in result["reasons"]["AAA"][0]
    assert autotrade.backdate(pid, 10, **kwargs)["buys"] == 0


@pytest.mark.parametrize("mode", ["additive", "update", "full"])
def test_first_tranche_twice(pid, mode):
    autotrade.update_settings(pid, {"tranche_cooldown_days": 0, "first_tranche_twice": True})
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=20_000, buy_levels=[{"price": 95, "fraction": .1}])
    bars = pd.DataFrame([{"open": 94, "high": 94, "low": 93}] * 4,
                        index=["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19"])
    kwargs = dict(mode=mode, now=datetime(2026, 11, 20, 18, tzinfo=timezone.utc), history_fn=lambda _: bars)
    assert autotrade.backdate(pid, 10, **kwargs)["buys"] == 2
    assert autotrade.backdate(pid, 10, **kwargs)["buys"] == 0
    assert autotrade.get_plans(pid)[0]["buy_levels"][0]["used_up"]
    assert autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True) == []


def test_first_tranche_count_resets_on_full_exit():
    levels = [{"price": 95}, {"price": 85}]
    cfg = {**autotrade.DEFAULTS, "first_tranche_twice": True}
    trade = lambda i, side, qty: SimpleNamespace(id=i, side=side, qty=qty, kind="fill", mid=94, price=94, context=None,
                                                 ts=datetime(2026, 11, i, 15, tzinfo=timezone.utc))
    buys = [trade(2, "BUY", 1), trade(3, "BUY", 1)]
    day = datetime(2026, 11, 30).date()
    assert autotrade._BuyCooldown(levels, buys, cfg).blocks(95, day)
    assert not autotrade._BuyCooldown(levels, buys, cfg).blocks(85, day)
    assert autotrade._BuyCooldown(levels, buys + [trade(4, "SELL", 1)], cfg).blocks(95, day)
    assert not autotrade._BuyCooldown(levels, buys + [trade(4, "SELL", 2)], cfg).blocks(95, day)


def test_second_last_tranche_has_its_own_wait(pid):
    autotrade.update_settings(pid, {"tranche_cooldown_days": 1, "second_last_cooldown_days": 3})
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=20_000, buy_levels=[
        {"price": p, "fraction": .1} for p in (95, 85, 75)])
    bars = pd.DataFrame([{"open": 70, "high": 72, "low": 69}] * 5,
                        index=["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"])
    result = autotrade.backdate(pid, 10, mode="additive", now=datetime(2026, 11, 23, 18, tzinfo=timezone.utc),
                                history_fn=lambda _: bars)
    # a 3-level gap buys one tranche at a time, in order: 95, then 85 after its 3-day wait, then 75
    assert [(e["level"], e["day"]) for e in result["events"]] == [
        (95, "2026-11-16"), (85, "2026-11-19"), (75, "2026-11-20")]


def test_paused_plan_stays_out_of_live_and_recovery_until_resumed(pid):
    autotrade.upsert_plan(pid, "AAA", auto=True, buy_levels=[95])
    paused = autotrade.upsert_plan(pid, "AAA", status="paused")
    assert autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True) == []
    assert autotrade.backdate(pid, 10, mode="additive", history_fn=lambda _: pytest.fail("paused plan was scanned"))["buys"] == 0
    resumed = autotrade.upsert_plan(pid, "AAA", status="active")
    assert resumed["buy_levels"] == paused["buy_levels"]
    assert resumed["last_checked"] >= paused["last_checked"]


def test_alert_only_levels_can_alert_independently_without_buying(pid):
    autotrade.upsert_plan(pid, "AAA", buy_levels=[95, 90, 85], intrinsic_value=150)
    ev = autotrade.run(pid, quote_fn=quote(84), history_fn=no_history, in_session=lambda: True)
    assert not _trades(pid)
    assert [e["level"] for e in ev] == [95, 90, 85]


def test_manual_sized_tranche_uses_same_cooldown(pid, monkeypatch):
    autotrade.upsert_plan(pid, "AAA", buy_levels=[95, 85], allocation=4_000)
    mark = [85]
    monkeypatch.setattr(engine, "_stock_quote", lambda s: quote(mark[0])(s))
    buy = lambda: autotrade.buy_manual_tranche(pid, "AAA", 1.0, "", 0.0, {"source": "manual"})
    assert buy()["trade"]["context"]["plan"]["level"] == 1
    with pytest.raises(autotrade.PlanError, match="same-tranche cooldown"):
        buy()
    mark[0] = 95
    with pytest.raises(autotrade.PlanError, match="same-tranche cooldown"):
        buy()


def test_one_click_sizing_follows_the_stated_levels(pid):
    from vmi.paper import engine
    with store.session() as s:
        w = store.Watchlist(name="W2")
        s.add(w)
        s.flush()
        s.add(store.WatchItem(watchlist_id=w.id, symbol="ZZZ", supports=[50, 45, 40, 35, 30, 25]))
        s.commit()
    assert engine.stated_tranches(pid, "ZZZ") == 6                     # six stated supports = six tranches
    assert engine.stated_tranches(pid, "NOPE") is None                 # nothing stated: the fixed rule (4)
    autotrade.upsert_plan(pid, "ZZZ", buy_levels=[50, 45, 40])
    assert engine.stated_tranches(pid, "ZZZ") == 3                     # the portfolio's own plan wins over the watchlist


def test_size_for_takes_an_explicit_price(pid):
    from vmi.paper import engine
    s = engine.size_for(pid, "ZZZ", 1.0, 50.0)
    assert s["price"] == 50.0 and abs(s["shares_next_tranche"] - s["tranche_value"] / 50) < 0.01


def test_run_backdater_executes_missed_levels_once_even_when_alert_only(pid):
    now = datetime.now(timezone.utc)
    day = pd.bdate_range(end=now.date() - timedelta(days=3), periods=1)[0]
    bars = pd.DataFrame({"open": [105.0], "high": [106.0], "low": [89.0], "close": [95.0]}, index=[day])
    autotrade.upsert_plan(pid, "AAA", buy_levels=[100, 50], require_below_iv=False)
    kw = dict(quote_fn=quote(200), history_fn=lambda s: bars, in_session=lambda: True)
    ev = autotrade.run(pid, backdate_days=20, **kw)                    # alert-only portfolio, plan made after the bar
    assert [e["event"] for e in ev] == ["backfill_buy"] and len(_trades(pid)) == 1
    assert autotrade.run(pid, backdate_days=20, **kw) == [] and len(_trades(pid)) == 1       # never twice


def test_premarket_view_needs_ib_and_revalues(pid, monkeypatch):
    from vmi.data import ib
    engine.trade_stock(pid, "AAA", "BUY", qty=10, quote=quote(100)("AAA"))

    class GW:
        connected = False

        def quote(self, s, wait=2.0):
            return Quote(s, last=110, bid=None, ask=None, close=100, source="ib")

        def after_hours(self, s):
            return self.ah

    gw = GW()
    monkeypatch.setattr(ib, "gateway", lambda: gw)
    monkeypatch.setattr(engine, "_mark", lambda pos, quotes=True: 100.0)
    with pytest.raises(engine.TradeError):
        engine.premarket_view(pid)
    gw.connected = True
    gw.ah = (110.0, "2026-11-25")                                     # the quote's undated `last` must not count
    v = engine.premarket_view(pid)
    assert v["change"] == pytest.approx(100) and v["positions"][0]["move"] == pytest.approx(0.10) and v["missing"] == []
    assert v["positions"][0]["source"] == "previous after-hours 2026-11-25"
    gw.ah = None
    v = engine.premarket_view(pid)
    assert v["missing"] == ["AAA"] and v["change"] == pytest.approx(0)


def test_premarket_price_and_previous_after_hours():
    from types import SimpleNamespace as NS
    from vmi.data.ib import last_after_hours
    from vmi.data.market_hours import ET
    from vmi.paper import engine
    at = lambda d, h, m=0: datetime(2026, 11, d, h, m, tzinfo=ET)
    now = at(24, 8)                                                   # Tuesday pre-market
    q = lambda ts: Quote("AAA", last=110, last_ts=ts.timestamp(), source="ib")
    assert engine.premarket_price(q(at(24, 7)), now) == 110
    assert engine.premarket_price(q(at(23, 15, 59)), now) is None and engine.premarket_price(q(at(23, 19)), now) is None
    assert engine.premarket_price(q(at(24, 7)), at(24, 11)) is None   # regular session
    bars = [NS(date=at(20, 19), close=1), NS(date=at(23, 15, 55), close=2), NS(date=at(23, 19, 55), close=3), NS(date=at(24, 7), close=4)]
    assert last_after_hours(bars, now) == (3.0, "2026-11-23")
    assert last_after_hours(bars[:2], now) is None                    # no after-hours trade: never the regular close


def _day_bars(rows):
    """rows: [(open, low)] for consecutive business days ending a few days ago."""
    days = pd.bdate_range(end=date.today() - timedelta(days=3), periods=len(rows))
    return pd.DataFrame([{"open": o, "high": o + 1, "low": lo, "close": o} for o, lo in rows], index=days)


def _watchlist(items):
    with store.session() as s:
        w = store.Watchlist(name="W")
        s.add(w)
        s.flush()
        for sym, sup in items.items():
            s.add(store.WatchItem(watchlist_id=w.id, symbol=sym, supports=sup))
        s.commit()
        return w.id


def test_backdater_one_timeline_in_order_of_hits_with_limited_cash(pid):
    autotrade.update_settings(pid, {"sizing_mode": "manual", "manual_allocation": 40_000})    # cash: 2.5 positions
    for sym in ("AAA", "BBB", "CCC", "DDD"):
        autotrade.upsert_plan(pid, sym, buy_levels=[100], require_below_iv=False)
    hist = {"AAA": _day_bars([(110, 105), (110, 105), (110, 99)]),     # last day, 9% drop to the level
            "BBB": _day_bars([(110, 105), (110, 99), (110, 105)]),     # first to be hit
            "CCC": _day_bars([(110, 105), (110, 105), (99, 98)]),      # last day, gap at the open
            "DDD": _day_bars([(110, 105), (110, 105), (101, 99)])}     # last day, 1% drop
    r = autotrade.backdate(pid, 30, history_fn=hist.get)
    assert [e["symbol"] for e in r["events"]] == ["BBB", "CCC", "DDD"]
    ddd = next(t for t in _trades(pid) if t["symbol"] == "DDD")
    assert ddd["qty"] * ddd["price"] == pytest.approx(20_000, abs=0.04)
    assert next(p for p in autotrade.get_plans(pid) if p["symbol"] == "AAA")["buy_levels"][0]["status"] == "pending"
    ledger.correct_starting_cash(pid, 500_000, "correct starting balance")
    r = autotrade.backdate(pid, 30, history_fn=hist.get)
    assert [e["symbol"] for e in r["events"]] == ["AAA"]


def test_backdater_creates_plans_and_fills_each_support_when_first_hit(pid):
    autotrade.update_settings(pid, {"watchlist_id": _watchlist({"AAA": [95, 90, 85], "BBB": []}), "gap_stagger_days": 3})
    bars = _day_bars([(100, 99), (88, 87), (86, 84)])
    r = autotrade.backdate(pid, 30, history_fn=lambda s: bars)
    assert sorted(r["plans_created"]) == ["AAA", "BBB"] and r["plans_checked"] == 2 and r["buys"] == 2
    assert [(e["level"], e["px"], e["day"]) for e in r["events"]] == [
        (95, 88, str(bars.index[1].date())), (85, 85, str(bars.index[2].date()))]
    assert "no levels" in r["reasons"]["BBB"][0] and r["filled_at_window_open"] == 0
    assert autotrade.backdate(pid, 30, history_fn=lambda s: bars)["buys"] == 0 and len(_trades(pid)) == 2
    autotrade.delete_plan(pid, "AAA")                                   # recreated plan: ledger buys count, no double buy
    assert autotrade.backdate(pid, 30, history_fn=lambda s: bars)["buys"] == 0 and len(_trades(pid)) == 2


def test_backdater_keeps_user_levels_and_warns_without_plans(pid):
    r = autotrade.backdate(pid, 30, history_fn=no_history)
    assert r["plans_checked"] == 0 and any("no active plans" in w for w in r["warnings"])
    wid = _watchlist({"AAA": [95]})
    autotrade.upsert_plan(pid, "AAA", buy_levels=[70])
    autotrade.update_settings(pid, {"watchlist_id": wid})
    r = autotrade.backdate(pid, 30, history_fn=no_history)
    assert autotrade.get_plans(pid)[0]["buy_levels"][0]["price"] == 70 and "no price history" in r["reasons"]["AAA"][0]
    for bad in (0, 999):
        with pytest.raises(autotrade.PlanError):
            autotrade.plans_from_watchlist(pid, bad)


def test_backdater_fetches_histories_in_parallel_and_isolates_provider_errors(pid):
    from threading import Barrier

    autotrade.upsert_plan(pid, "AAA", buy_levels=[100])
    autotrade.upsert_plan(pid, "BBB", buy_levels=[100])
    autotrade.upsert_plan(pid, "CCC", buy_levels=[])
    barrier = Barrier(2, timeout=5)
    bars = _day_bars([(99, 98)])
    calls = []

    def history(sym):
        calls.append(sym)
        barrier.wait()
        if sym == "AAA":
            raise RuntimeError("provider unavailable")
        return bars

    r = autotrade.backdate(pid, 30, history_fn=history)
    assert sorted(calls) == ["AAA", "BBB"]
    assert [e["symbol"] for e in r["events"]] == ["BBB"]
    assert r["reasons"]["AAA"] == ["price history failed: provider unavailable", "no price history for the period"]
    assert r["plans_checked"] == 3
    assert ledger.verify(pid)["ok"]


def test_backdater_retries_after_sell_and_uses_updated_holdings(pid):
    bars = _day_bars([(90, 88), (110, 89)])
    initial = datetime.combine(bars.index[0].date() - timedelta(days=3), datetime.min.time(), timezone.utc)
    ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 700, "price": 100, "ts": initial}, reason="seed")
    autotrade.upsert_plan(pid, "AAA", sell_levels=[{"price": 100, "fraction": 0.5}, {"price": 105, "fraction": 0.5}])
    autotrade.upsert_plan(pid, "BBB", buy_levels=[100], allocation=50_000)

    buy_bars = bars.copy()
    buy_bars.iloc[0] = [102, 104, 101, 102]  # no buy on the first day
    r = autotrade.backdate(pid, 30, history_fn=lambda sym: bars if sym == "AAA" else buy_bars)
    assert [e["event"] for e in r["events"]] == ["backfill_sell", "backfill_sell", "backfill_buy"]
    assert all(e["day"] == str(bars.index[1].date()) for e in r["events"])
    assert sorted(t["qty"] for t in _trades(pid) if t["side"] == "SELL") == [175, 350]
    assert ledger.verify(pid)["ok"]



def test_backdated_trade_updates_history_and_does_not_consume_todays_touch(pid):
    from sqlalchemy import select

    from vmi.paper import entry_timing, journal

    entry_timing.record_touch("AAA", 100, 99)
    autotrade.upsert_plan(pid, "AAA", buy_levels=[100], allocation=1000)
    bars = _day_bars([(99, 98)])
    event = autotrade.backdate(pid, 30, history_fn=lambda _: bars)["events"][0]
    day = event["day"]
    assert journal.snapshot(pid, f"{day}T09:29:59", history_fn=lambda _: bars)["positions"] == []
    assert journal.snapshot(pid, f"{day}T09:30:00", history_fn=lambda _: bars)["trade_count"] == 1
    assert len(entry_timing.open_touches()) == 1
    tid = event["trade_id"]
    with store.session() as s:
        touch = s.scalar(select(store.SupportTouch).where(store.SupportTouch.trade_id == tid))
        assert touch.entered_at == touch.touched_at == s.get(store.Trade, tid).ts
    ledger.update_trade(tid, {"ts": f"{day}T10:00:00-05:00"}, "time correction")
    assert autotrade.get_plans(pid)[0]["buy_levels"][0]["filled_at"].endswith("15:00:00+00:00")
    trade = next(row for row in ledger.ledger(pid) if row["id"] == tid)
    ledger.undo_trade(pid, tid, ledger.undo_token(trade), "cancelled")
    assert journal.snapshot(pid, f"{day}T16:00:00", history_fn=lambda _: bars)["trade_count"] == 0
    with store.session() as s:
        assert s.scalar(select(store.SupportTouch).where(store.SupportTouch.trade_id == tid)) is None
    plan = autotrade.get_plans(pid)[0]
    assert plan["status"] == "active" and plan["buy_levels"][0]["status"] == "pending"


def test_auto_support_creator_skips_existing_plans_and_works_with_fixed_sizing(pid):
    wid = _watchlist({"NEW": [100, 80, 100], "OLD": [95], "EMPTY": []})
    autotrade.update_settings(pid, {"dynamic_tranches": False, "target_positions": 20})
    autotrade.upsert_plan(pid, "OLD", auto=False, buy_levels=[55])
    result = autotrade.plans_from_watchlist(pid, wid, overwrite=True, auto_supports=True)
    assert result["created"] == ["NEW"]
    assert set(result["skipped"]) == {"OLD", "EMPTY"}
    plans = {p["symbol"]: p for p in autotrade.get_plans(pid)}
    assert plans["NEW"]["auto"] is True and plans["NEW"]["sell_levels"] == []
    assert [(l["price"], l["fraction"]) for l in plans["NEW"]["buy_levels"]] == [(100, .5), (80, .5)]
    assert plans["OLD"]["auto"] is False and plans["OLD"]["buy_levels"][0]["price"] == 55
    assert autotrade.settings(pid)["auto_trade"] is False
    assert autotrade.full_allocation(pid, 100000)["full"] == 5000


def test_additive_backdater_appends_buys_and_leaves_existing_rows_and_sells(pid):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    bars = pd.DataFrame([{"open": 100, "high": 130, "low": 80}], index=["2026-11-18"])
    tid = ledger.add_trade(pid, {"symbol": "OLD", "side": "BUY", "qty": 10, "price": 100,
                                 "ts": "2026-11-17T18:00:00Z"}, reason="existing order")["trade_id"]
    autotrade.upsert_plan(pid, "OLD", auto=True, sell_levels=[120])
    autotrade.upsert_plan(pid, "NEW", auto=True, buy_levels=[95])
    autotrade.upsert_plan(pid, "ALERT", auto=False, buy_levels=[95])
    before = {t["id"]: t for t in _trades(pid)}
    first = autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars)
    assert (first["buys"], first["sells"], first["plans_created"]) == (1, 0, [])
    assert [e["symbol"] for e in first["events"]] == ["NEW"]
    assert {t["id"]: t for t in _trades(pid)}[tid] == before[tid]
    new = next(p for p in autotrade.get_plans(pid) if p["symbol"] == "NEW")
    edited = autotrade.upsert_plan(pid, "NEW", notes="revised", buy_levels=[{"price": 95, "fraction": 1}])
    assert edited["buy_levels"] == new["buy_levels"]
    assert autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars)["buys"] == 0
    assert len(_trades(pid)) == 2


@pytest.mark.parametrize("mode", ["additive", "update"])
@pytest.mark.parametrize("held", [40, 50])
def test_recovery_sizes_against_money_invested(pid, mode, held):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": held, "price": 110,
                           "ts": "2026-11-19T18:00:00Z"}, reason="later buy")
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=10_000, multiplier=.5,
                          buy_levels=[{"price": 50, "fraction": .25}])
    bars = pd.DataFrame([{"open": 55, "high": 60, "low": 48}], index=["2026-11-18"])
    result = autotrade.backdate(pid, 10, mode=mode, now=now, history_fn=lambda _: bars)
    fills = [t for t in _trades(pid) if t["source"] == "auto-backfill"]
    if held == 50:
        assert result["buys"] == 0 and not fills
        assert "full allocation" in result["reasons"]["AAA"][0]
    else:
        assert result["buys"] == 1
        assert fills[0]["qty"] * fills[0]["price"] == pytest.approx(600, abs=1)   # 5,000 less the 4,400 invested


def test_remainder_below_min_order_counts_as_full(pid):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 9.9, "price": 99,
                           "ts": "2026-11-19T18:00:00Z"}, reason="position nearly full")
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=1_000, buy_levels=[95])
    bars = pd.DataFrame([{"open": 100, "high": 105, "low": 94}], index=["2026-11-18"])
    out = autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars)
    assert out["buys"] == 0
    plan = autotrade.get_plans(pid)[0]
    assert plan["position_full"] and plan["buy_levels"][0]["status"] == "pending"   # derived, never written
    ledger.add_trade(pid, {"symbol": "AAA", "side": "SELL", "qty": 5, "price": 99,
                           "ts": "2026-11-20T18:00:00Z"}, reason="trim")
    assert not autotrade.get_plans(pid)[0]["position_full"]


@pytest.mark.parametrize("create_plan_first", [True, False])
def test_recovery_matches_repeated_buys_to_one_support_and_leaves_other_levels_open(pid, create_plan_first):
    now = datetime(2026, 11, 23, 20, tzinfo=timezone.utc)
    if create_plan_first:
        autotrade.upsert_plan(pid, "AAA", auto=True, allocation=2_000, buy_levels=[95, 85])
    for day in (16, 17):
        ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 5, "price": 85,
                               "ts": f"2026-11-{day}T18:00:00Z"}, reason="partial order")
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=2_000, buy_levels=[95, 85])
    bars = pd.DataFrame([{"open": 100, "high": 105, "low": 94}], index=["2026-11-20"])
    result = autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars)
    assert result["buys"] == 1
    high, low = autotrade.get_plans(pid)[0]["buy_levels"]
    assert high["trade_id"] == result["events"][0]["trade_id"]
    assert low["trade_id"] != high["trade_id"] and low["fill_price"] == 85


def test_recovery_blocks_insertion_too_close_to_later_buy_at_same_level(pid):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    ledger.add_trade(pid, {"symbol": "AAA", "side": "BUY", "qty": 5, "price": 85,
                           "ts": "2026-11-19T18:00:00Z"}, reason="later fourth tranche")
    autotrade.upsert_plan(pid, "AAA", auto=True, buy_levels=[95, 85])
    bars = pd.DataFrame([{"open": 100, "high": 105, "low": 84}], index=["2026-11-18"])
    result = autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars)
    assert not result["events"]   # the later buy at 85 holds both levels
    assert any("85.00: same-tranche cooldown" in x for x in result["reasons"]["AAA"])


def test_recovery_does_not_spend_reserved_cash_or_settle_options(pid, monkeypatch):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    ledger.add_trade(pid, {"symbol": "PUT", "sec_type": "OPT", "right": "P", "strike": 960,
                           "expiry": "20261218", "side": "SELL", "qty": 1, "price": 1,
                           "ts": "2026-11-19T18:00:00Z"}, reason="cash secured put")
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=5_000, buy_levels=[95])
    monkeypatch.setattr(engine, "settle_expired", lambda _: pytest.fail("recovery must not settle options"))
    monkeypatch.setattr(engine, "_mark", lambda *args: 100)
    bars = pd.DataFrame([{"open": 100, "high": 105, "low": 94}], index=["2026-11-18"])
    result = autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars)
    assert result["buys"] == 1
    buy = next(t for t in _trades(pid) if t["symbol"] == "AAA")
    assert buy["qty"] * buy["price"] == pytest.approx(4100, abs=0.01)
    assert 96_000 <= ledger.verify(pid)["cash_stored"] < 96_000.01


def test_recovery_clears_old_gap_schedule_and_checks_execution_price_iv(pid):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    plan = autotrade.upsert_plan(pid, "AAA", auto=True, intrinsic_value=95.01, buy_levels=[95])
    with store.session() as s:
        row = s.get(store.TranchePlan, plan["id"])
        row.buy_levels = [{**row.buy_levels[0], "status": "scheduled", "fill_after": "2026-11-19"}]
        s.commit()
    bars = pd.DataFrame([{"open": 94, "high": 100, "low": 93}, {"open": 100, "high": 103, "low": 94}],
                        index=["2026-11-18", "2026-11-19"])
    result = autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars)
    assert result["buys"] == 1 and result["events"][0]["day"] == "2026-11-18"
    # With the legacy schedule gone, a separate symbol still must pass the execution-price IV gate.
    autotrade.upsert_plan(pid, "BBB", auto=True, intrinsic_value=95.01, buy_levels=[95])
    result = autotrade.backdate(pid, 10, mode="additive", now=now, history_fn=lambda _: bars.tail(1))
    assert result["buys"] == 0 and "not below IV" in result["reasons"]["BBB"][0]


def test_backdater_update_retries_incomplete_scan_and_excludes_today(pid):
    now = datetime(2026, 11, 19, 20, tzinfo=timezone.utc)
    autotrade.upsert_plan(pid, "OLD", auto=True, buy_levels=[60])
    clean = pd.DataFrame([{"open": 100, "high": 110, "low": 80}], index=["2026-11-18"])
    assert autotrade.backdate(pid, 10, now=now, history_fn=lambda _: clean)["buys"] == 0
    assert autotrade.settings(pid)["backdater_checkpoint"] == "2026-11-19"
    autotrade.upsert_plan(pid, "NEW", auto=True, buy_levels=[95])
    now += timedelta(days=1)
    failed = autotrade.backdate(pid, 10, mode="update", now=now, history_fn=no_history)
    assert failed["start"] == "2026-11-19" and failed["through_exclusive"] == "2026-11-20"
    assert autotrade.settings(pid)["backdater_checkpoint"] == "2026-11-19"
    bars = pd.DataFrame([{"open": 100, "high": 110, "low": low} for low in [80, 85, 70]],
                        index=["2026-11-18", "2026-11-19", "2026-11-20"])
    updated = autotrade.backdate(pid, 10, mode="update", now=now, history_fn=lambda _: bars)
    assert [(e["symbol"], e["day"]) for e in updated["events"]] == [("NEW", "2026-11-19")]
    assert autotrade.settings(pid)["backdater_checkpoint"] == "2026-11-20"
    assert autotrade.backdate(pid, 10, mode="update", now=now, history_fn=lambda _: bars)["events"] == []


@pytest.mark.parametrize("reserved", [False, True])
def test_cashless_update_skips_market_data_and_keeps_checkpoint(pid, reserved):
    now = datetime(2026, 11, 19, 20, tzinfo=timezone.utc)
    autotrade.upsert_plan(pid, "AAA", auto=True, buy_levels=[60])
    bars = pd.DataFrame([{"open": 100, "high": 110, "low": 80}], index=["2026-11-18"])
    autotrade.backdate(pid, 1, mode="update", now=now, history_fn=lambda _: bars)
    order = ({"symbol": "PUT", "sec_type": "OPT", "right": "P", "strike": 1000,
              "expiry": "20261218", "side": "SELL", "qty": 1, "price": 1, "fees": 100} if reserved
             else {"symbol": "BBB", "side": "BUY", "qty": 1000, "price": 100})
    ledger.add_trade(pid, {**order, "ts": now.isoformat()}, reason="use all free cash")
    result = autotrade.backdate(pid, 1, mode="update", now=now + timedelta(days=1),
                                history_fn=lambda _: pytest.fail("no price fetch needed"))
    assert result["events"] == [] and result["plans_checked"] == 0
    assert any("No free cash" in warning for warning in result["warnings"])
    assert autotrade.settings(pid)["backdater_checkpoint"] == "2026-11-19"


def test_rebalance_cooldown_uses_the_proposed_fill_time(pid):
    trimmed_at = datetime(2026, 11, 17, 15, tzinfo=timezone.utc)
    engine.trade_stock(pid, "AAA", "BUY", qty=10, quote=quote(100)("AAA"), ts=trimmed_at - timedelta(days=7))
    engine.trade_stock(pid, "AAA", "SELL", trim_percent=50, quote=quote(100)("AAA"), ts=trimmed_at)
    autotrade.upsert_plan(pid, "AAA", auto=True, buy_levels=[95])
    autotrade.update_settings(pid, {"rebalance_cooldown_days": 2, "tranche_cooldown_days": 0})
    now = trimmed_at + timedelta(days=1)
    assert not autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True, now=now)
    bars = pd.DataFrame([{"open": 100, "high": 110, "low": 90}] * 2, index=["2026-11-16", "2026-11-17"])
    replay = autotrade.backdate(pid, 5, mode="update", now=now, history_fn=lambda _: bars)
    assert [event["day"] for event in replay["events"]] == ["2026-11-16"]
    assert any("no-buy period" in reason for reason in replay["reasons"]["AAA"])
    engine.trade_stock(pid, "AAA", "BUY", qty=1, quote=quote(94)("AAA"), ts=trimmed_at + timedelta(days=2))
    assert ledger.verify(pid)["ok"]


@pytest.mark.parametrize("path", ["live", "routine", "full", "additive", "update"])
@pytest.mark.parametrize("cash_mode, expected", [("first", {"BBB": 1000}), ("split", {"AAA": 500, "BBB": 500})])
def test_auto_buys_use_residual_after_previous_fills(pid, path, cash_mode, expected):
    from sqlalchemy import select

    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    autotrade.update_settings(pid, {"auto_trade": True, "leftover_cash_mode": cash_mode})
    assert autotrade.settings(pid)["leftover_cash_mode"] == cash_mode
    for sym, support in (("AAA", 95), ("BBB", 98), ("ABOVE_IV", 100)):
        autotrade.upsert_plan(pid, sym, allocation=5_000, intrinsic_value=80 if sym == "ABOVE_IV" else 120,
                              buy_levels=[{"price": support, "fraction": .25}, {"price": 85, "fraction": .25}])
    for sym, qty, price in (("AAA", 12.5, 100), ("BBB", 12.5, 100), ("OTHER", 955, 100)):
        ledger.add_trade(pid, {"symbol": sym, "side": "BUY", "qty": qty, "price": price,
                               "ts": "2026-11-06T18:00:00Z"}, reason="seed existing portfolio")
    for sym, support in (("AAA", 95), ("BBB", 98)):
        for price, stamp in ((support, "2026-11-09T18:00:00Z"), (85, "2026-11-10T18:00:00Z")):
            # Keep both levels already marked filled while leaving room below the position cap.
            ledger.add_trade(pid, {"symbol": sym, "side": "BUY", "qty": 250 / price, "price": price, "ts": stamp},
                             reason="seed an earlier support fill")
    with store.session() as s:
        for plan in s.scalars(select(store.TranchePlan)):
            plan.last_checked = datetime(2026, 11, 19, 18, tzinfo=timezone.utc)
        s.commit()
    bars = pd.DataFrame([{"open": 100, "high": 102, "low": 90, "close": 94}], index=["2026-11-19"])
    if path == "live":
        events = autotrade.run(pid, quote_fn=quote(94), history_fn=no_history, in_session=lambda: True, now=now)
        if cash_mode == "first":  # simultaneous live hits use symbol order; replay uses distance from the open
            expected = {"AAA": 1000}
    elif path == "routine":
        events = autotrade.run(pid, quote_fn=quote(105), history_fn=lambda _: bars, in_session=lambda: True, now=now)
    else:
        events = autotrade.backdate(pid, 1, mode=path, history_fn=lambda _: bars, now=now)["events"]
    trades = {t["symbol"]: t["qty"] * t["price"] for t in _trades(pid) if t["source"] in ("auto", "auto-backfill")}
    assert [e for e in events if e["event"] == "error"] == []
    assert trades == pytest.approx(expected, abs=0.01)
    result = ledger.verify(pid)
    assert result["ok"] and -1e-8 <= result["cash_stored"] < 0.02


def test_split_redistributes_unused_share_and_rejects_invalid_mode(pid):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    with pytest.raises(autotrade.PlanError, match="Leftover cash"):
        autotrade.update_settings(pid, {"leftover_cash_mode": "invalid"})
    autotrade.update_settings(pid, {"auto_trade": True, "backfill": False, "leftover_cash_mode": "split"})
    ledger.add_trade(pid, {"symbol": "OTHER", "side": "BUY", "qty": 990, "price": 100,
                           "ts": "2026-11-06T18:00:00Z"}, reason="seed existing portfolio")
    autotrade.upsert_plan(pid, "AAA", allocation=1250, buy_levels=[95])
    autotrade.upsert_plan(pid, "BBB", allocation=200, buy_levels=[95])
    autotrade.upsert_plan(pid, "CCC", allocation=1250, buy_levels=[95], status="paused")
    autotrade.run(pid, quote_fn=quote(94), in_session=lambda: True, now=now)
    assert {t["symbol"]: t["qty"] * t["price"] for t in _trades(pid) if t["source"] == "auto"} == pytest.approx(
        {"AAA": 800, "BBB": 200}, abs=0.01)


def test_backdater_residual_respects_later_ledger_low_before_deposit(pid):
    now = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
    ledger.add_trade(pid, {"symbol": "OTHER", "side": "BUY", "qty": 990, "price": 100,
                           "ts": "2026-11-18T18:00:00Z"}, reason="existing buy after missed support")
    ledger.add_deposit(pid, 10_000, datetime(2026, 11, 19, 18, tzinfo=timezone.utc))
    autotrade.upsert_plan(pid, "AAA", auto=True, allocation=1250, buy_levels=[95])
    bars = pd.DataFrame([{"open": 100, "high": 102, "low": 94, "close": 95}], index=["2026-11-17"])
    result = autotrade.backdate(pid, 5, mode="additive", now=now, history_fn=lambda _: bars)
    assert result["buys"] == 1
    buy = next(t for t in _trades(pid) if t["symbol"] == "AAA")
    assert buy["qty"] * buy["price"] == pytest.approx(1000, abs=0.01)
    assert ledger.verify(pid)["lowest_cash"]["cash"] >= 0
