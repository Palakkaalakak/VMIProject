"""Dividends a portfolio's stocks paid while it held them, worked out from the trade ledger (read-only: nothing is booked
into cash, so the ledger, positions and backups stay as they are).

Shares held on each ex-date come from the trades before it. Yahoo's dividend history is split-adjusted, so when today's
quantity is a whole multiple (≥1.5×) of the traded shares, the trades are scaled to today's share count (a split after the
trades). Shares with no trade on record count as held since the start. Options and other non-stock keys are skipped."""
from __future__ import annotations

from datetime import date, datetime
from typing import Callable

from sqlalchemy import select

from vmi import store


def _day(v) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def received(pid: int, divs: Callable[[str], list[dict]] | None = None) -> dict:
    """{"total", "by_symbol", "since"} for portfolio `pid`; `divs(symbol)` returns [{date, amount}] (market.dividends)."""
    if divs is None:
        from vmi.data import market
        divs = market.dividends
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            return {"total": 0.0, "by_symbol": {}, "since": None}
        trades = list(s.scalars(select(store.Trade).where(store.Trade.portfolio_id == pid).order_by(store.Trade.ts)))
        now_qty: dict[str, float] = {}
        for pos in p.positions:
            if pos.sec_type == "STK" and pos.qty:
                now_qty[pos.symbol] = now_qty.get(pos.symbol, 0.0) + pos.qty
        created = _day(p.created_at)
    lots: dict[str, list[tuple[date, float]]] = {}
    for t in trades:
        if (t.sec_type or "STK") != "STK" or not t.key or " " in t.key:
            continue
        when = _day(t.ts) or created
        q = float(t.qty or 0) * (-1 if str(t.side).upper().startswith("S") else 1)
        lots.setdefault(t.symbol or t.key, []).append((when, q))
    starts = [d for d in [created, *(e[0][0] for e in lots.values() if e)] if d]
    start = min(starts) if starts else None
    if start is None:
        return {"total": 0.0, "by_symbol": {}, "since": None}
    by_symbol: dict[str, float] = {}
    for sym in sorted(set(lots) | set(now_qty)):
        events = lots.get(sym, [])
        net = sum(q for _, q in events)
        qty = now_qty.get(sym, 0.0)
        r = qty / net if qty and net and qty * net > 0 else None
        split = r is not None and r >= 1.5 and abs(r - round(r)) < 0.01
        f = r if split else 1.0
        base = 0.0 if split else qty - net
        paid = 0.0
        for d in divs(sym) or []:
            ex = _day(d.get("date"))
            if not ex or ex <= start:
                continue
            held = base + f * sum(q for when, q in events if when < ex)
            if held > 0:
                paid += held * float(d.get("amount") or 0)
        if paid:
            by_symbol[sym] = round(paid, 2)
    return {"total": round(sum(by_symbol.values()), 2), "by_symbol": by_symbol, "since": start.isoformat()}
