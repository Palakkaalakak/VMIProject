from datetime import timedelta

import pytest
from sqlalchemy import func, select

from vmi import store
from vmi.paper import engine
from vmi.workspaces import workspace


@pytest.fixture
def db(tmp_path):
    token = workspace.set(tmp_path / "t.db")
    yield tmp_path / "t.db"
    workspace.reset(token)


def _rows(pid, when):
    level = {"price": 10.0, "fraction": 0.5, "status": "filled", "trade_id": 1, "filled_at": "2026-01-02"}
    return [store.TranchePlan(portfolio_id=pid, symbol="AZO", buy_levels=[level], status="done", created_at=when,
                              history=[{"x": 1}]),
            store.DailyMark(portfolio_id=pid, day=when.date().isoformat(), key="__portfolio__"),
            store.Alert(symbol="AZO", kind="k", message="m", payload={"portfolio_id": pid}, ts=when)]


def _count(model):
    with store.session() as s:
        return s.scalar(select(func.count()).select_from(model))


def _add(rows):
    with store.session() as s:
        s.add_all(rows)
        s.commit()


def test_delete_and_create_leave_nothing(db):
    pid = engine.create_portfolio("a")["id"]
    _add(_rows(pid, store.now()))
    engine.delete_portfolio(pid)
    assert [_count(m) for m in (store.TranchePlan, store.DailyMark, store.Alert)] == [0, 0, 0]
    _add(_rows(pid, store.now()))
    assert engine.create_portfolio("b")["id"] == pid
    assert _count(store.TranchePlan) == 0


def test_reset_keeps_plan_but_clears_fills(db, monkeypatch):
    monkeypatch.setattr(engine, "summary", lambda pid: {})
    pid = engine.create_portfolio("a")["id"]
    _add(_rows(pid, store.now()))
    engine.reset_portfolio(pid)
    with store.session() as s:
        plan = s.scalar(select(store.TranchePlan))
    assert (plan.status, plan.history, plan.buy_levels[0]["status"]) == ("active", [], "pending")
    assert _count(store.DailyMark) == 0


def test_repair_backs_up_and_removes_only_orphans(db):
    pid = engine.create_portfolio("a")["id"]
    old = store.now() - timedelta(days=3)
    keep = store.TranchePlan(portfolio_id=pid, symbol="OK")
    backdated = store.Trade(portfolio_id=pid, ts=old, key="OK", symbol="OK", side="BUY", qty=1, price=1, mid=1)
    unowned = store.OptionSnapshot(portfolio_id=None, symbol="OK")
    _add(_rows(pid, old) + _rows(99, store.now()) + [keep, backdated, unowned])
    with store.engine().begin() as conn:
        conn.exec_driver_sql("PRAGMA user_version = 0")
    store._repair_orphans(store.engine())
    with store.session() as s:
        assert [p.symbol for p in s.scalars(select(store.TranchePlan))] == ["OK"]
    assert [_count(m) for m in (store.Trade, store.OptionSnapshot, store.DailyMark, store.Alert)] == [1, 1, 0, 0]
    assert len(list(db.parent.glob("t.db.*.bak"))) == 1


def test_identical_plans_in_two_portfolios_are_independent(db, monkeypatch):
    from vmi.data import market
    from vmi.data.models import Quote
    from vmi.paper import autotrade

    def quote(symbol):
        return Quote(symbol, last=94, avg_volume=1e7, source="yahoo")

    monkeypatch.setattr(market, "quote", quote)
    monkeypatch.setattr(market, "last_price", lambda s: 94.0)
    a, b = (engine.create_portfolio(n)["id"] for n in ("a", "b"))
    levels = [{"price": 95.0, "fraction": 0.5}, {"price": 90.0, "fraction": 0.5}]
    for pid in (a, b):
        autotrade.upsert_plan(pid, "AAA", buy_levels=levels, auto=True, require_below_iv=False)

    def state(pid):
        with store.session() as s:
            plan = s.scalar(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid))
            trades = s.scalars(select(store.Trade).where(store.Trade.portfolio_id == pid)).all()
            alerts = [x for x in s.scalars(select(store.Alert)) if x.payload.get("portfolio_id") == pid]
            return plan.buy_levels, plan.history, plan.status, len(trades), len(alerts)

    def run(pid):
        autotrade.run(pid, quote_fn=quote, history_fn=lambda s: None, in_session=lambda: True)

    untouched = state(b)
    run(a)
    assert state(a)[3] == 1 and state(a)[4] >= 1
    assert state(b) == untouched
    run(b)   # a's fill and its cooldown wait do not block b
    assert state(b)[3] == 1 and state(b)[4] >= 1

    # A copy of a's filled levels starts unfilled in a third portfolio.
    c = engine.create_portfolio("c")["id"]
    copy = autotrade.upsert_plan(c, "AAA", buy_levels=state(a)[0])
    assert [(x["status"], x["trade_id"]) for x in copy["buy_levels"]] == [("pending", None)] * 2

    kept = state(b)
    engine.delete_portfolio(a)
    assert state(b) == kept
