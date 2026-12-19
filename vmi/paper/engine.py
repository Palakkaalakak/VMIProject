"""Paper-trading engine: multiple portfolios (growth / defensive / balanced / dividend / speculative),
default $100k cash, stocks + options (CSP / CC / long options). NEVER sends orders to IBKR.

Fill model: vmi.paper.fills (mid + flat slippage; illiquid ⇒ mid debuff). Option assignment/expiry is
settled lazily by `settle_expired()` (called on every portfolio read) using the underlying's last price.
"""
from __future__ import annotations

from vmi.workspaces import WorkspaceExecutor
from math import floor, isfinite
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select

from vmi import store
from vmi.data import market, market_hours
from vmi.paper import fills, ledger, sizing
from vmi.rules import RULES

STYLES = ("growth", "defensive", "balanced", "dividend", "speculative")


class TradeError(ValueError):
    pass


option_key = ledger.option_key


# --------------------------------------------------------------------------------------- portfolios
def create_portfolio(name: str, style: str = "balanced", cash: float | None = None,
                     target_positions: int | None = None) -> dict:
    if style not in STYLES:
        raise TradeError(f"style must be one of {STYLES}")
    cash = RULES.execution.default_cash if cash is None else float(cash)
    with store.session() as s:
        if s.scalar(select(store.Portfolio).where(store.Portfolio.name == name)):
            raise TradeError(f"portfolio '{name}' already exists")
        p = store.Portfolio(name=name, style=style, cash=cash, starting_cash=cash,
                            target_positions=target_positions or RULES.portfolio.default_target_stocks)
        s.add(p)
        s.flush()
        store.purge_portfolio(s, p.id)   # a reused id must start clean
        s.commit()
        return store.to_dict(p)


def ensure_default_portfolios() -> None:
    with store.session() as s:
        if s.scalar(select(store.Portfolio).limit(1)):
            return
    for name, style, n in (("Growth", "growth", 15), ("Defensive", "defensive", 15), ("Balanced", "balanced", 20)):
        create_portfolio(name, style, target_positions=n)


def list_portfolios() -> list[dict]:
    with store.session() as s:
        return [summary(p.id, quotes=False) for p in s.scalars(select(store.Portfolio).order_by(store.Portfolio.id))]


def delete_portfolio(pid: int) -> None:
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if p:
            store.purge_portfolio(s, pid)
            s.expire(p)   # its positions and trades are already gone
            s.delete(p)
            s.commit()


def reset_portfolio(pid: int) -> dict:
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            raise TradeError("portfolio not found")
        # Plans and tags are setup and stay; everything recording past activity goes.
        for model in (store.Position, store.Trade, store.CashDeposit, store.TradeAudit, store.DailyMark):
            s.execute(delete(model).where(model.portfolio_id == pid))
        s.execute(delete(store.OptionSnapshot).where(store.OptionSnapshot.portfolio_id == pid,
                                                     store.OptionSnapshot.reason != "manual"))
        for plan in s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid)):
            for side in ("buy_levels", "sell_levels"):
                setattr(plan, side, [{**lv, "status": "pending", "trade_id": None, "filled_at": None,
                                      "fill_price": None, "note": ""} if lv.get("status") == "filled" else lv
                                     for lv in getattr(plan, side)])
            if plan.status == "done":
                plan.status = "active"
            plan.history = []
            plan.last_checked = plan.updated_at = store.now()   # never replay days before the reset
        p.cash = p.starting_cash
        s.commit()
    return summary(pid)


# --------------------------------------------------------------------------------------- pricing
def _stock_quote(symbol: str):
    q = market.quote(symbol)
    if not (q.mid or q.last or q.close):
        raise TradeError(f"no price for {symbol}")
    return q


def _closed_mark_session(now: datetime) -> str | None:
    """An overnight/weekend price is reusable until the next extended session opens."""
    now = now.astimezone(market_hours.ET)
    if market_hours.session_now(now) != market_hours.CLOSED:
        return None
    day = now.date() - timedelta(days=now.time() < time(4))
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day.isoformat()


def _mark(pos: store.Position, quotes: bool = True) -> float | None:
    if not quotes:
        return None
    from vmi.data.cache import get_cache

    closed = _closed_mark_session(datetime.now(market_hours.ET))
    key = f"portfolio-mark:v1:{pos.key}"
    cache = get_cache() if closed else None
    if cache is not None:
        saved = cache.get(key)
        if saved and saved["session"] == closed:
            return saved["price"]
    try:
        if pos.sec_type == "STK":
            px = market.last_price(pos.symbol)
        else:
            from vmi.options.chain import option_quote
            oq = option_quote(pos.symbol, pos.expiry, pos.strike, pos.right)
            px = oq.mid if oq else None
    except Exception:
        return None
    if px is None or not isfinite(px) or px < 0 or (pos.sec_type == "STK" and px == 0):
        return None
    if cache is not None:
        cache.set(key, {"session": closed, "price": float(px)})
    return px


# --------------------------------------------------------------------------------------- trading
def _apply(s, p: store.Portfolio, key: str, symbol: str, sec_type: str, side: str, qty: float, fill: fills.Fill,
           multiplier: int, extra: dict | None = None, note: str = "", *, fees: float = 0.0, journal: dict | None = None,
           ts: datetime | None = None) -> dict:
    """Apply one fill to the stored position + cash (same accounting as ledger.replay) and write the Trade row.
    journal: optional kind / source / tags / thesis / context for the ledger (vmi/paper/ledger.py)."""
    side = side.upper()
    if qty <= 0:
        raise TradeError("quantity must be positive")
    cash_delta = ledger.cash_delta(side, qty, fill.price, multiplier, fees)
    pos = s.scalar(select(store.Position).where(store.Position.portfolio_id == p.id, store.Position.key == key))
    if pos is None:
        pos = store.Position(portfolio_id=p.id, key=key, symbol=symbol, sec_type=sec_type, qty=0.0, avg_cost=0.0,
                             multiplier=multiplier, meta={}, **(extra or {}))
        s.add(pos)
    if sec_type == "STK" and side == "SELL" and qty > pos.qty + 1e-9:
        raise TradeError(f"cannot sell {qty} — only {pos.qty} held (no shorting stocks)")
    if sec_type == "STK" and side == "SELL":
        reserved_shares = -sum(x.qty * 100 for x in p.positions if x.sec_type == "OPT" and x.symbol == symbol
                               and x.right == "C" and x.qty < 0)
        if pos.qty - qty < reserved_shares - 1e-9:
            raise TradeError(f"{reserved_shares:g} shares are reserved by open covered calls")
    if side == "BUY":
        collateral = reserved_cash(p)
        if sec_type == "OPT" and pos.right == "P" and pos.qty < 0:
            collateral -= min(qty, -pos.qty) * pos.strike * 100
        if p.cash + cash_delta < collateral - 1e-6:
            raise TradeError(f"insufficient free cash: need ${-cash_delta:,.2f}, have ${p.cash - collateral:,.2f} after reserving put collateral")
    if sec_type == "OPT" and side == "SELL" and pos.qty - qty < 0:   # opening/adding a short option
        _check_short_option_cover(s, p, pos, symbol, qty - max(pos.qty, 0), extra or {})
    j = journal or {}
    pos.qty, pos.avg_cost, pos.realized_pnl = ledger.step(pos.qty or 0.0, pos.avg_cost or 0.0, pos.realized_pnl or 0.0,
                                                          side, qty, fill.price, multiplier)
    if sec_type == "STK" and side == "BUY" and j.get("kind", "fill") == "fill":
        pos.tranches_filled = (pos.tranches_filled or 0) + 1
    p.cash += cash_delta
    t = store.Trade(portfolio_id=p.id, key=key, symbol=symbol, sec_type=sec_type, side=side, qty=qty,
                    price=fill.price, mid=fill.mid, slippage=fill.slippage_per_share * qty * multiplier,
                    liquidity=fill.liquidity, multiplier=multiplier, note=note, fees=fees,
                    kind=j.get("kind", "fill"), source=j.get("source", "paper"), tags=j.get("tags", ""),
                    thesis=j.get("thesis", ""), context=j.get("context") or {"fill": fill.to_dict()})
    if ts is not None:
        t.ts = ts
    s.add(t)
    s.commit()
    return {"trade": store.to_dict(t), "fill": fill.to_dict(), "cash": p.cash, "position": store.to_dict(pos)}


def _check_short_option_cover(s, p, pos, symbol: str, new_short: float, extra: dict) -> None:
    """Only covered calls and cash-secured puts (Lesson 12) — no naked shorts."""
    right = extra.get("right") or pos.right
    if right == "C":
        shares = sum(x.qty for x in p.positions if x.sec_type == "STK" and x.symbol == symbol)
        short_calls = -sum(min(0, x.qty) for x in p.positions if x.sec_type == "OPT" and x.symbol == symbol
                           and x.right == "C")
        if (short_calls + new_short) * 100 > shares + 1e-9:
            raise TradeError(f"covered call needs {int((short_calls + new_short) * 100)} shares; you hold {shares:g}")
    else:
        strike = extra.get("strike") or pos.strike
        reserved = reserved_cash(p)
        need = new_short * strike * 100
        if p.cash - reserved < need - 1e-6:
            raise TradeError(f"cash-secured put needs ${need:,.0f} free cash; free cash is ${p.cash - reserved:,.0f}")


def reserved_cash(p: store.Portfolio) -> float:
    """Collateral reserved for open short puts."""
    return sum(-x.qty * (x.strike or 0) * 100 for x in p.positions if x.sec_type == "OPT" and x.right == "P" and x.qty < 0)


def _journal(base: dict | None, symbol: str, kind: str, quote, p, pos, extra: dict) -> dict:
    """kind/source/tags/thesis from the caller + the context snapshot (vmi/paper/context.py)."""
    from vmi.paper import context

    j = dict(base or {})
    ctx = context.build(symbol, kind=kind, quote=quote, extra=extra, analyse=j.pop("analyse", None))
    ctx["portfolio"] = context.portfolio_context(p, pos)
    ctx.update(j.pop("context", None) or {})          # caller additions win (plan, tranche level, origin …)
    if isinstance(j.get("tags"), list):
        j["tags"] = ",".join(t.strip() for t in j["tags"] if str(t).strip())
    j["context"] = ctx
    return j


def _position(s, pid: int, key: str):
    return s.scalar(select(store.Position).where(store.Position.portfolio_id == pid, store.Position.key == key))


def trade_stock(pid: int, symbol: str, side: str, qty: float | None = None, dollars: float | None = None,
                note: str = "", quote=None, *, fees: float = 0.0, journal: dict | None = None,
                ts: datetime | None = None, trim_percent: float | None = None) -> dict:
    """Execute a paper stock order; a trim sells a percentage of the current holding to raise cash."""
    symbol = symbol.upper().strip()
    side = side.upper()
    q = quote or _stock_quote(symbol)
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            raise TradeError("portfolio not found")
        pos = _position(s, pid, symbol)
        if trim_percent is not None:
            if side != "SELL" or qty is not None or dollars is not None or not 0 < trim_percent < 100:
                raise TradeError("a rebalance trim must sell a percentage greater than 0 and less than 100")
            if pos is None or pos.qty <= 0:
                raise TradeError(f"no {symbol} shares to trim")
            qty = floor(pos.qty * (trim_percent / 100) * 10_000) / 10_000
            if not 0 < qty < pos.qty:
                raise TradeError("trim must sell at least 0.0001 share and leave shares in the position")
            journal = {**(journal or {}), "source": ledger.REBALANCE_SOURCE}
            note = f"Rebalance trim ({trim_percent:g}%)" + (f": {note}" if note else "")
        ts = ts or datetime.now(timezone.utc)
        if side == "BUY" and (blocked := ledger.rebalance_buy_block(s, p, symbol, ts)):
            raise TradeError(blocked)
        f = fills.stock_fill(side, q)
        if qty is None:
            if not dollars:
                raise TradeError("give qty or dollars")
            qty = round(dollars / f.price, 4)   # fractional shares allowed (Lesson 8 §4.3)
        j = _journal(journal, symbol, "stock", q, p, pos,
                     {"order": {"side": side, "qty": qty, "dollars": dollars}, "fill": f.to_dict()})
        entry_type = j.pop("entry_type", None)             # kept in the trade context + tags, linked to the touch below
        if entry_type:
            j["context"]["entry_type"] = entry_type
            j["tags"] = ",".join(x for x in (j.get("tags") or "", f"entry:{entry_type}") if x)
        res = _apply(s, p, symbol, symbol, "STK", side, float(qty), f, 1, note=note, fees=fees, journal=j, ts=ts)
    if side.upper() == "BUY":                         # entry-timing tracker: on_touch / special / confirmed (vmi/paper/entry_timing.py)
        try:
            from vmi.paper import entry_timing
            entry_timing.link_entry(symbol, res["trade"]["id"], res["trade"]["price"], entry_type)
        except Exception:                             # tracking must never break trading
            pass
    return res


def trade_option(pid: int, symbol: str, expiry: str, strike: float, right: str, side: str, contracts: int,
                 note: str = "", *, fees: float = 0.0, journal: dict | None = None) -> dict:
    from vmi.options.chain import option_quote

    try:
        expiration = datetime.strptime(expiry, "%Y%m%d").date()
        if expiration.strftime("%Y%m%d") != expiry:
            raise ValueError
    except ValueError as exc:
        raise TradeError("use a valid option expiry in YYYYMMDD format") from exc
    if expiration < datetime.now(market_hours.ET).date():
        raise TradeError("cannot trade an expired option")
    if right.upper() not in {"P", "C"} or side.upper() not in {"BUY", "SELL"} or not isfinite(strike) or strike <= 0 or contracts <= 0:
        raise TradeError("enter a valid option side, strike, right and contract count")
    oq = option_quote(symbol, expiry, strike, right)
    if oq is None:
        raise TradeError("no option quote available")
    f = fills.option_fill(side, oq.bid, oq.ask, oq.last)
    key = option_key(symbol, expiry, strike, right)
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            raise TradeError("portfolio not found")
        try:
            spot = market.last_price(symbol)
        except Exception:
            spot = None
        quote_d = {k: getattr(oq, k, None) for k in ("bid", "ask", "last", "volume", "open_interest", "iv", "delta",
                                                     "gamma", "theta", "vega")}
        j = _journal(journal, symbol.upper(), "option", None, p, _position(s, pid, key),
                     {"order": {"side": side.upper(), "contracts": contracts}, "fill": f.to_dict(),
                      "option": {"key": key, "expiry": expiry, "strike": float(strike), "right": right.upper(),
                                 "underlying": spot, "quote": quote_d}})
        res = _apply(s, p, key, symbol.upper(), "OPT", side, float(contracts), f, 100,
                     extra={"expiry": expiry, "strike": float(strike), "right": right.upper()}, note=note, fees=fees,
                     journal=j)
    try:                                   # payoff snapshot of the whole position on this underlying
        from vmi.options import book
        res["snapshot_id"] = book.snapshot_portfolio(pid, symbol, reason="trade", label=f"after {side.upper()} {key}")
    except Exception as exc:
        res["snapshot_error"] = str(exc)[:200]
    return res


def settle_expired(pid: int) -> list[dict]:
    """Expire / assign options past expiry using the underlying's last price (intrinsic-value settlement)."""
    events = []
    today = date.today().strftime("%Y%m%d")
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            return events
        for pos in list(p.positions):
            if pos.sec_type != "OPT" or not pos.expiry or pos.expiry >= today or pos.qty == 0:
                continue
            try:
                und = market.last_price(pos.symbol) or 0.0
            except Exception:
                continue
            itm = (und > pos.strike) if pos.right == "C" else (und < pos.strike)
            n = pos.qty
            if itm:
                shares = n * 100 * (1 if pos.right == "C" else -1)   # long call/short put ⇒ receive shares
                stk = s.scalar(select(store.Position).where(store.Position.portfolio_id == p.id,
                                                            store.Position.key == pos.symbol))
                if stk is None:
                    stk = store.Position(portfolio_id=p.id, key=pos.symbol, symbol=pos.symbol, sec_type="STK",
                                         qty=0.0, avg_cost=0.0, multiplier=1, meta={})
                    s.add(stk)
                if shares > 0:
                    stk.avg_cost = (stk.qty * stk.avg_cost + shares * pos.strike) / (stk.qty + shares)
                else:
                    stk.realized_pnl += (pos.strike - stk.avg_cost) * (-shares)
                stk.qty += shares
                p.cash -= shares * pos.strike
                pos.realized_pnl += ((-pos.avg_cost) if n > 0 else pos.avg_cost) * abs(n) * 100
                events.append({"key": pos.key, "event": "assigned/exercised", "shares": shares, "underlying": und})
                s.add(store.Trade(portfolio_id=p.id, key=pos.symbol, symbol=pos.symbol, sec_type="STK",
                                  side="BUY" if shares > 0 else "SELL", qty=abs(shares), price=pos.strike,
                                  mid=pos.strike, note=f"assignment {pos.key}", kind="assignment",
                                  context={"option": pos.key, "underlying": und}))
            else:
                pos.realized_pnl += ((-pos.avg_cost) if n > 0 else pos.avg_cost) * abs(n) * 100
                events.append({"key": pos.key, "event": "expired worthless", "underlying": und})
            # the option leaves the book at 0 (its premium is already in cash): an explicit closing row lets
            # ledger.replay reproduce the expiry exactly
            s.add(store.Trade(portfolio_id=p.id, key=pos.key, symbol=pos.symbol, sec_type="OPT",
                              side="SELL" if n > 0 else "BUY", qty=abs(n), price=0.0, mid=0.0, multiplier=100,
                              kind="expiry", note=f"{'assigned/exercised' if itm else 'expired worthless'} "
                                                  f"(underlying {und:.2f})",
                              context={"underlying": und, "itm": itm, "expiry": pos.expiry}))
            pos.qty = 0.0
        s.commit()
    return events


# --------------------------------------------------------------------------------------- reporting
def _unrealized_return(starting_cash: float, pnl: float, missing: int, count: int) -> dict:
    return {"unrealized_return": pnl / starting_cash if starting_cash and (not count or missing < count) else None,
            "unpriced_positions": missing}


def tab_valuations(exclude: int | None = None) -> list[dict]:
    """Mark each distinct instrument once, without settling options or replaying trades."""
    with store.session() as s:
        portfolios = select(store.Portfolio.id, store.Portfolio.starting_cash).order_by(store.Portfolio.id)
        positions = select(store.Position).where(store.Position.qty != 0)
        if exclude is not None:
            portfolios = portfolios.where(store.Portfolio.id != exclude)
            positions = positions.where(store.Position.portfolio_id != exclude)
        starting = dict(s.execute(portfolios).all())
        d = store.CashDeposit
        for pid, contributed in s.execute(select(d.portfolio_id, func.sum(d.amount)).group_by(d.portfolio_id)):
            if pid in starting:
                starting[pid] += contributed
        rows = list(s.scalars(positions))
    instruments = {pos.key: pos for pos in rows}
    with WorkspaceExecutor(max_workers=8) as pool:
        marks = dict(zip(instruments, pool.map(_mark, instruments.values())))
    totals = {pid: [0.0, 0, 0] for pid in starting}
    for pos in rows:
        if pos.portfolio_id not in totals:
            continue
        tally = totals[pos.portfolio_id]
        px = marks[pos.key]
        tally[2] += 1
        if px is None:
            tally[1] += 1
        else:
            tally[0] += (px - pos.avg_cost) * pos.qty * pos.multiplier
    return [{"id": pid, **_unrealized_return(cash, *totals[pid])} for pid, cash in starting.items()]


def summary(pid: int, quotes: bool = True, *, settle: bool = True, dividends: bool = False) -> dict[str, Any]:
    if quotes and settle:
        settle_expired(pid)
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            raise TradeError("portfolio not found")
        rows, mv, unreal, realized = [], 0.0, 0.0, 0.0
        for pos in p.positions:
            realized += pos.realized_pnl
            if pos.qty == 0:
                continue
            px = _mark(pos, quotes)
            value = (px if px is not None else pos.avg_cost) * pos.qty * pos.multiplier
            u = ((px - pos.avg_cost) * pos.qty * pos.multiplier) if px is not None else 0.0
            mv += value
            unreal += u
            rows.append({**store.to_dict(pos), "price": px, "market_value": value, "unrealized_pnl": u,
                         "return_pct": (px / pos.avg_cost - 1) if px and pos.avg_cost and pos.qty > 0 else None})
        equity = p.cash + mv
        d = store.CashDeposit
        deposits = s.scalar(select(func.sum(d.amount)).where(d.portfolio_id == pid)) or 0.0
        paid_in = p.starting_cash + deposits
        investment_pnl = equity - paid_in
        for r in rows:
            r["weight"] = r["market_value"] / equity if equity else 0
        full_alloc = equity / max(1, p.target_positions)
        from vmi.paper import autotrade
        cfg = autotrade.settings(pid)
        plans = {x.symbol: x for x in s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid))}
        for r in rows:
            if r["sec_type"] == "STK":
                r["full_allocation"] = full_alloc
                r["allocation_used"] = r["market_value"] / full_alloc if full_alloc else None
                target = autotrade.full_allocation(pid, equity, plans.get(r["symbol"]), cfg)["full"]
                r["position_full"] = autotrade.is_full(r["qty"] * r["avg_cost"], target)
                if r["position_full"]:
                    r["allocation_used"] = 1.0
        extra = {}
        if dividends:
            from vmi.paper import dividends as divs_mod
            dv = divs_mod.received(pid)
            gain = investment_pnl + dv["total"]
            extra = {"dividends_received": dv["total"], "dividends_by_symbol": dv["by_symbol"], "dividends_since": dv["since"],
                     "investment_pnl_with_dividends": gain, "total_return_with_dividends": gain / paid_in if paid_in else None}
        return {**store.to_dict(p), **extra, "equity": equity, "market_value": mv, "unrealized_pnl": unreal,
                **_unrealized_return(paid_in, unreal, sum(r["price"] is None for r in rows), len(rows)),
                "realized_pnl": realized, "total_return": investment_pnl / paid_in if paid_in else None,
                "external_deposits": deposits, "capital_contributed": paid_in, "investment_pnl": investment_pnl,
                "reserved_cash": reserved_cash(p), "free_cash": p.cash - reserved_cash(p),
                "rebalance_cooldown_days": cfg["rebalance_cooldown_days"], "full_allocation": full_alloc, "positions": sorted(rows, key=lambda r: -abs(r["market_value"])),
                "n_stocks": sum(1 for r in rows if r["sec_type"] == "STK")}


def premarket_price(q, now: datetime | None = None) -> float | None:
    """The live extended-hours price in an IB quote: the mid of a tight bid/ask (it moves even when nothing trades), else a
    last trade made in the current extended session. None outside extended hours or when `last` is an older trade."""
    from vmi.data import market_hours
    now = (now or datetime.now(market_hours.ET)).astimezone(market_hours.ET)
    if market_hours.session_now(now) != market_hours.EXTENDED:
        return None
    if q.bid and q.ask and q.bid > 0 and q.ask >= q.bid and (q.ask - q.bid) / q.ask <= 0.02:
        return (q.bid + q.ask) / 2
    if not (q.last and q.last_ts):
        return None
    t = datetime.fromtimestamp(q.last_ts, market_hours.ET)
    same = t.date() == now.date() and market_hours.session_now(t) == market_hours.EXTENDED and (t.hour < 12) == (now.hour < 12)
    return q.last if same else None


def premarket_view(pid: int) -> dict:
    """The portfolio as if the market opened at the current IBKR extended-hours prices (view only, nothing is saved).
    A stock without one uses its after-hours price of the previous trading day (IBKR history).
    Needs IBKR: no Yahoo fallback. Options keep their normal mark (they do not trade pre-market)."""
    from vmi.data.ib import gateway
    from vmi.data import market_hours
    gw = gateway()
    if not gw.connected:
        raise TradeError("IBKR is not connected: the pre-market view only works with IBKR connected")
    base = summary(pid)
    syms = sorted({r["symbol"] for r in base["positions"] if r["sec_type"] == "STK"})

    def one(sym):
        try:
            return sym, gw.quote(sym, wait=4.0)               # asked fresh: the cached quote may be old
        except Exception:
            return sym, None

    with WorkspaceExecutor(max_workers=8) as ex:
        quotes = dict(ex.map(one, syms))
    live = "pre-market" if datetime.now(market_hours.ET).hour < 12 else "after-hours today"
    prices = {s: (px, live) for s, q in quotes.items() if q and (px := premarket_price(q))}

    def previous(sym):                                        # history only for the stocks without a live price
        try:
            ah = gw.after_hours(sym)
        except Exception:
            ah = None
        return sym, (ah[0], f"previous after-hours {ah[1]}") if ah else None

    with WorkspaceExecutor(max_workers=8) as ex:
        prices.update({s: v for s, v in ex.map(previous, [s for s in syms if s not in prices]) if v})
    rows, mv, missing = [], 0.0, []
    for r in base["positions"]:
        q = quotes.get(r["symbol"]) if r["sec_type"] == "STK" else None
        pm, source = prices.get(r["symbol"], (None, None)) if r["sec_type"] == "STK" else (None, None)
        if r["sec_type"] == "STK" and not pm:
            missing.append(r["symbol"])
        value = pm * r["qty"] * r["multiplier"] if pm else r["market_value"]
        prev = (q.close if q else None) or r["price"]
        mv += value
        rows.append({"key": r["key"], "symbol": r["symbol"], "sec_type": r["sec_type"], "qty": r["qty"], "prev_close": prev,
                     "pre_price": pm, "source": source, "move": (pm / prev - 1) if pm and prev else None, "value": value,
                     "value_change": value - r["market_value"],
                     "unrealized_pnl": (pm - r["avg_cost"]) * r["qty"] * r["multiplier"] if pm else r["unrealized_pnl"]})
    equity = base["cash"] + mv
    for r in rows:
        r["weight"] = r["value"] / equity if equity else 0
    return {"session": market_hours.session_now(), "equity": equity, "equity_now": base["equity"], "change": equity - base["equity"],
            "change_pct": equity / base["equity"] - 1 if base["equity"] else 0, "unrealized_pnl": sum(r["unrealized_pnl"] for r in rows),
            "positions": sorted(rows, key=lambda r: -abs(r["value"])), "missing": missing}


def trades(pid: int, limit: int = 200) -> list[dict]:
    with store.session() as s:
        q = select(store.Trade).where(store.Trade.portfolio_id == pid).order_by(store.Trade.ts.desc(), store.Trade.id.desc()).limit(limit)
        return [store.to_dict(t) for t in s.scalars(q)]


def size_for(pid: int, symbol: str, multiplier: float = 1.0, price: float | None = None,
             as_of: str | None = None, *, settle: bool = True) -> dict:
    """Auto order sizing per VMI rules, using historical balances for a backdated order."""
    from vmi.paper import autotrade

    if as_of:
        from vmi.paper import journal

        summ = journal.snapshot(pid, as_of)
        with store.session() as s:
            summ["target_positions"] = ledger._portfolio(s, pid).target_positions
        price = price or next((p["price"] for p in summ["positions"] if p["key"] == symbol.upper()), 0)
    else:
        summ = summary(pid, settle=settle)
        price = price or market.last_price(symbol) or 0       # an explicit price (the admin order form) beats the live quote
    cur = sum(r["market_value"] for r in summ["positions"] if r["symbol"] == symbol.upper() and r["sec_type"] == "STK")
    cfg = autotrade.settings(pid)
    with store.session() as s:
        t = store.TranchePlan
        plan = s.scalar(select(t).where(t.portfolio_id == pid, t.symbol == symbol.upper(), t.status.in_(("active", "done"))))
    fixed = None
    if plan is not None and plan.allocation:
        multiplier = plan.multiplier or 1.0
        fixed = plan.allocation * multiplier
    elif cfg["sizing_mode"] == "manual" and cfg["manual_allocation"]:
        fixed = float(cfg["manual_allocation"]) * multiplier
    return sizing.plan(summ["equity"], price, cur, summ["target_positions"], multiplier,
                       tranches=stated_tranches(pid, symbol), cash=summ["free_cash"], full_allocation=fixed).to_dict()


def stated_tranches(pid: int, symbol: str) -> int | None:
    """Dynamic tranche count (rule portfolio.dynamic_tranches): the number of buy levels stated for the stock, in the
    portfolio's plan first, else on a watchlist. None = use the fixed rule (3-4)."""
    from vmi.paper import autotrade
    if not autotrade.settings(pid).get("dynamic_tranches"):
        return None
    sym = symbol.upper()
    with store.session() as s:
        plan = s.scalar(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid, store.TranchePlan.symbol == sym,
                                                        store.TranchePlan.status == "active"))
        n = len(plan.buy_levels or []) if plan else 0
        if not n:
            n = max((len(i.supports or []) for i in s.scalars(select(store.WatchItem).where(store.WatchItem.symbol == sym))), default=0)
    return n if 1 <= n <= 10 else None
