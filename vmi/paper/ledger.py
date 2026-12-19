"""The trade ledger is the source of truth: positions and cash are a replay of every trade in time order.

    step(...)                 one fill applied to a position (average cost, realised P&L) — shared with engine._apply
    replay(start_cash, rows)  pure: rebuild positions + cash from trade rows, report impossible states
    rebuild(pid)              write the replay back to the portfolio (after admin edits)
    verify(pid)               compare stored positions/cash with the replay (drift check)
    add_trade / update_trade / delete_trade   admin edits (back-dated orders, typo fixes) — validated by a dry-run
                              replay first, then applied, rebuilt and written to the audit log (before/after rows).

Nothing here talks to a broker.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from json import dumps
from math import inf, isfinite
from typing import Any, Iterable

from sqlalchemy import select, text, update

from vmi import store

EPS = 1e-9
REBALANCE_SOURCE = "rebalance"
DEFAULT_REBALANCE_COOLDOWN_DAYS = 30
EDITABLE = ("ts", "side", "qty", "price", "mid", "fees", "note", "tags", "thesis", "kind", "symbol", "sec_type",
            "expiry", "strike", "right", "multiplier", "context")


class LedgerError(ValueError):
    pass


@dataclass
class PosState:
    key: str
    symbol: str
    sec_type: str = "STK"
    multiplier: int = 1
    expiry: str | None = None
    strike: float | None = None
    right: str | None = None
    qty: float = 0.0
    avg_cost: float = 0.0
    realized_pnl: float = 0.0
    tranches_filled: int = 0
    first_ts: str | None = None
    last_ts: str | None = None


def step(qty: float, avg: float, realized: float, side: str, trade_qty: float, price: float,
         mult: int) -> tuple[float, float, float]:
    """Average-cost accounting for one fill. Returns (new qty, new avg cost, new realised P&L)."""
    signed = trade_qty if side.upper() == "BUY" else -trade_qty
    if abs(qty) < EPS or (qty > 0) == (signed > 0):                  # opening / adding
        avg = (abs(qty) * avg + trade_qty * price) / (abs(qty) + trade_qty)
    else:                                                          # reducing / closing / flipping
        closing = min(abs(signed), abs(qty))
        pnl_per = (price - avg) if qty > 0 else (avg - price)
        realized += pnl_per * closing * mult
        if abs(signed) > abs(qty):
            avg = price
    new = round(qty + signed, 6)
    return (0.0 if abs(new) < EPS else new), avg, realized


def cash_delta(side: str, qty: float, price: float, mult: int, fees: float = 0.0) -> float:
    signed = qty if side.upper() == "BUY" else -qty
    return -signed * price * mult - (fees or 0.0)


def option_key(symbol: str, expiry: str, strike: float, right: str) -> str:
    return f"{symbol.upper()} {expiry} {float(strike):g} {right.upper()}"


def _ts(v: Any) -> str:
    """Comparable UTC ISO string for a datetime or ISO string (naive = UTC, as SQLite returns them)."""
    dt = v
    if isinstance(v, str):
        try:
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return v
    if not isinstance(dt, datetime):
        return str(v or "")
    dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def rebalance_buy_block(s, portfolio: store.Portfolio, symbol: str, when: datetime) -> str | None:
    """Use the most recent trim at the proposed fill time, not at the time of the replay."""
    days = (portfolio.settings or {}).get("rebalance_cooldown_days", DEFAULT_REBALANCE_COOLDOWN_DAYS)
    if not days:
        return None
    at = datetime.fromisoformat(_ts(when)).replace(tzinfo=None)  # stored trade times are naive UTC
    t = store.Trade
    cutoff = s.scalar(select(t.ts).where(
        t.portfolio_id == portfolio.id, t.symbol == symbol, t.sec_type == "STK", t.side == "SELL",
        t.kind == "fill", t.source == REBALANCE_SOURCE, t.ts <= at, t.ts > at - timedelta(days=days),
    ).order_by(t.ts.desc()).limit(1))
    if cutoff is not None:
        until = cutoff + timedelta(days=days)
        return f"{symbol} is on a rebalancing no-buy period until {until:%Y-%m-%d %H:%M} UTC"
    return None


def _order(rows: Iterable[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (_ts(r.get("ts")), "deposit" not in r, r.get("id") or 10**12))


class Replay:
    """Incremental ledger state. Feed rows in effective timestamp and trade ID order."""

    def __init__(self, starting_cash: float, allow_negative_cash: bool = True):
        self.cash = float(starting_cash)
        self.low = (self.cash, None)
        self.positions: dict[str, PosState] = {}
        self.errors: list[str] = []
        self.allow_negative_cash = allow_negative_cash
        self.fees = 0.0
        self.deposits = 0.0
        self.trade_count = 0

    def apply(self, r: dict) -> None:
        if "deposit" in r:
            self.cash += r["deposit"]
            self.deposits += r["deposit"]
            return
        ts = _ts(r.get("ts"))
        key, side, qty, price = r["key"], r["side"].upper(), float(r["qty"]), float(r["price"])
        mult = int(r.get("multiplier") or (100 if r.get("sec_type") == "OPT" else 1))
        p = self.positions.get(key)
        if p is None:
            p = self.positions[key] = PosState(key, r["symbol"], r.get("sec_type") or "STK", mult, r.get("expiry"),
                                    r.get("strike"), r.get("right"), first_ts=ts)
            if p.sec_type == "OPT" and not p.expiry:                         # recover from the key
                parts = key.split()
                if len(parts) == 4:
                    p.expiry, p.strike, p.right = parts[1], float(parts[2]), parts[3]
        if side not in ("BUY", "SELL") or qty <= 0:
            self.errors.append(f"trade {r.get('id')}: side must be BUY/SELL and qty > 0")
            return
        if p.sec_type == "STK" and side == "SELL" and qty > p.qty + 1e-6:
            self.errors.append(f"trade {r.get('id')} {ts[:16]}: sells {qty:g} {key} but only {p.qty:g} held then")
        p.qty, p.avg_cost, p.realized_pnl = step(p.qty, p.avg_cost, p.realized_pnl, side, qty, price, mult)
        if p.sec_type == "STK" and side == "BUY" and (r.get("kind") or "fill") == "fill":
            p.tranches_filled += 1
        p.last_ts = ts
        fees = float(r.get("fees") or 0.0)
        self.fees += fees
        self.trade_count += 1
        self.cash += cash_delta(side, qty, price, mult, fees)
        if self.cash < self.low[0]:
            self.low = (self.cash, ts)
        if self.cash < -1e-6 and not self.allow_negative_cash:
            self.errors.append(f"trade {r.get('id')} {ts[:16]}: cash goes negative ({self.cash:,.2f})")

    def result(self) -> dict:
        return {"cash": self.cash, "positions": {k: asdict(v) for k, v in self.positions.items()}, "errors": self.errors,
                "lowest_cash": {"cash": self.low[0], "at": self.low[1]}}


def replay(starting_cash: float, rows: Iterable[dict], allow_negative_cash: bool = True) -> dict:
    """Rebuild the portfolio from trade rows. Never writes to the database."""
    state = Replay(starting_cash, allow_negative_cash)
    for row in _order(rows):
        state.apply(row)
    return state.result()


# ----------------------------------------------------------------------------------------------- DB side
def _rows(s, pid: int) -> list[dict]:
    return [_row(t) for t in s.scalars(select(store.Trade).where(store.Trade.portfolio_id == pid))]


def _replay_rows(s, pid: int) -> list[dict]:
    # Candidate validation only needs accounting fields, not journal context or notes.
    t = store.Trade
    q = select(t.id, t.ts, t.key, t.symbol, t.sec_type, t.side, t.qty, t.price, t.multiplier, t.fees, t.kind)
    return [dict(row) for row in s.execute(q.where(t.portfolio_id == pid)).mappings()] + _deposit_entries(s, pid)


def buy_cash_budget(s, portfolio: store.Portfolio, when: datetime | None = None) -> float:
    """Cash available for an added buy, without borrowing against later ledger entries or open puts."""
    from vmi.paper.engine import reserved_cash

    free = portfolio.cash - reserved_cash(portfolio)
    if when is None or free <= 0:
        return max(0.0, free)
    cutoff = _ts(when)
    cash = portfolio.starting_cash
    lowest = inf
    for row in _order(_replay_rows(s, portfolio.id)):
        if _ts(row["ts"]) > cutoff:
            lowest = min(lowest, cash)  # also check the balance immediately before the first later entry
        cash += row["deposit"] if "deposit" in row else cash_delta(
            row["side"], row["qty"], row["price"], row["multiplier"], row["fees"])
    return max(0.0, min(free, lowest, cash))


def deposits(pid: int) -> list[dict]:
    with store.session() as s:
        _portfolio(s, pid)
        d = store.CashDeposit
        return [store.to_dict(x) for x in s.scalars(select(d).where(d.portfolio_id == pid).order_by(d.ts, d.id))]


def _deposit_entries(s, pid: int) -> list[dict]:
    d = store.CashDeposit
    return [{"id": ident, "ts": ts, "deposit": amount, "sec_type": "CASH"} for ident, ts, amount in
            s.execute(select(d.id, d.ts, d.amount).where(d.portfolio_id == pid))]


def add_deposit(pid: int, amount: float, ts: datetime | None = None, note: str = "") -> dict:
    amount = round(amount, 2)
    now = datetime.now(timezone.utc)
    at = ts or now
    if not isfinite(amount) or not .01 <= amount <= 1e12:
        raise LedgerError("Enter a positive deposit of at least $0.01")
    if at.tzinfo is None or at > now:
        raise LedgerError("Use a timezone-aware time no later than now")
    with store.session() as s:
        _portfolio(s, pid)
        row = store.CashDeposit(portfolio_id=pid, amount=amount, ts=at.astimezone(timezone.utc), note=note.strip())
        s.add(row)
        s.execute(update(store.Portfolio).where(store.Portfolio.id == pid).values(cash=store.Portfolio.cash + amount))
        s.commit()
        return store.to_dict(row)


def _row(t: store.Trade) -> dict:
    d = store.to_dict(t)
    if t.sec_type == "OPT":
        parts = t.key.split()
        if len(parts) == 4:
            d.update(expiry=parts[1], strike=float(parts[2]), right=parts[3])
    return d


def _portfolio(s, pid: int) -> store.Portfolio:
    p = s.get(store.Portfolio, pid)
    if not p:
        raise LedgerError("portfolio not found")
    return p


def verify(pid: int) -> dict:
    """Stored state vs replay. `ok` is False when positions or cash drifted (e.g. edited outside the ledger)."""
    with store.session() as s:
        p = _portfolio(s, pid)
        rep = replay(p.starting_cash, _replay_rows(s, pid))
        diffs = []
        stored = {x.key: x for x in p.positions}
        for k in sorted(set(stored) | set(rep["positions"])):
            a, b = stored.get(k), rep["positions"].get(k)
            sq, rq = (a.qty if a else 0.0), (b["qty"] if b else 0.0)
            sa, ra = (a.avg_cost if a else 0.0), (b["avg_cost"] if b else 0.0)
            sr, rr = (a.realized_pnl if a else 0.0), (b["realized_pnl"] if b else 0.0)
            if abs(sq - rq) > 1e-6 or (abs(rq) > EPS and abs(sa - ra) > 1e-4) or abs(sr - rr) > 0.01:
                diffs.append({"key": k, "stored": {"qty": sq, "avg_cost": sa, "realized_pnl": sr},
                              "replay": {"qty": rq, "avg_cost": ra, "realized_pnl": rr}})
        cash_diff = p.cash - rep["cash"]
        return {"ok": not diffs and abs(cash_diff) < 0.01 and not rep["errors"], "position_diffs": diffs,
                "cash_stored": p.cash, "cash_replay": rep["cash"], "cash_diff": cash_diff, "errors": rep["errors"],
                "lowest_cash": rep["lowest_cash"]}


def _apply_replay(s, p: store.Portfolio, rep: dict) -> None:
    stored = {x.key: x for x in p.positions}
    for k, st in rep["positions"].items():
        x = stored.get(k)
        if x is None:
            x = store.Position(portfolio_id=p.id, key=k, symbol=st["symbol"], sec_type=st["sec_type"],
                               expiry=st["expiry"], strike=st["strike"], right=st["right"],
                               multiplier=st["multiplier"], meta={})
            s.add(x)
        x.qty, x.avg_cost, x.realized_pnl = st["qty"], st["avg_cost"], st["realized_pnl"]
        x.tranches_filled = st["tranches_filled"]
    for k, x in stored.items():                       # positions with no trades left
        if k not in rep["positions"]:
            s.delete(x)
    p.cash = rep["cash"]


def correct_starting_cash(pid: int, amount: float, reason: str, allow_negative_cash: bool = False) -> dict:
    """Correct the opening baseline, not current cash; commit only a valid replay and its audit."""
    if not isfinite(amount) or amount < 0 or not reason.strip():
        raise LedgerError("A finite nonnegative starting cash amount and a reason are required.")
    with store.session() as s:
        p = _portfolio(s, pid)
        before = {"starting_cash": p.starting_cash, "cash": p.cash}
        rep = replay(amount, _replay_rows(s, pid), allow_negative_cash)
        if rep["errors"]:
            raise LedgerError("; ".join(rep["errors"][:5]))
        p.starting_cash = amount
        _apply_replay(s, p, rep)
        after = {"starting_cash": p.starting_cash, "cash": p.cash}
        s.add(store.TradeAudit(portfolio_id=pid, action="starting_cash", reason=reason.strip(), before=before, after=after))
        s.commit()
    return after


def rebuild(pid: int, reason: str = "rebuild") -> dict:
    """Overwrite positions + cash with the replay (keeps each position's meta). Audited."""
    with store.session() as s:
        p = _portfolio(s, pid)
        before = verify(pid)
        rep = replay(p.starting_cash, _replay_rows(s, pid))
        _apply_replay(s, p, rep)
        s.add(store.TradeAudit(portfolio_id=pid, action="rebuild", reason=reason,
                               before={"cash": before["cash_stored"], "diffs": before["position_diffs"]},
                               after={"cash": rep["cash"], "errors": rep["errors"]}))
        s.commit()
    return {**verify(pid), "replay_errors": rep["errors"]}


def _normalise(d: dict, base: dict | None = None) -> dict:
    """Validated trade fields for an admin add/update (base = current row on update)."""
    out = dict(base or {})
    for k in EDITABLE:
        if k in d and d[k] is not None:
            out[k] = d[k]
    out["side"] = str(out.get("side", "")).upper()
    out["sec_type"] = (out.get("sec_type") or "STK").upper()
    out["symbol"] = str(out.get("symbol", "")).upper().strip()
    if not out["symbol"]:
        raise LedgerError("symbol is required")
    if out["side"] not in ("BUY", "SELL"):
        raise LedgerError("side must be BUY or SELL")
    try:
        out["qty"], out["price"] = float(out["qty"]), float(out["price"])
    except (KeyError, TypeError, ValueError):
        raise LedgerError("qty and price must be numbers")
    if not all(isfinite(out[k]) for k in ("qty", "price")) or out["qty"] <= 0 or out["price"] < 0:
        raise LedgerError("qty must be > 0 and price >= 0")
    if out["sec_type"] == "OPT":
        if not (out.get("expiry") and out.get("strike") and out.get("right")):
            raise LedgerError("options need expiry (YYYYMMDD), strike and right (C/P)")
        out["key"] = option_key(out["symbol"], str(out["expiry"]), float(out["strike"]), str(out["right"]))
        out["multiplier"] = int(out.get("multiplier") or 100)
    else:
        out["key"], out["multiplier"] = out["symbol"], 1
    ts = out.get("ts")
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            raise LedgerError("ts must be an ISO date/time, e.g. 2026-03-02T15:31:00-05:00")
    ts = ts or datetime.now(timezone.utc)
    out["ts"] = (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)  # stored as UTC
    out["fees"] = float(out.get("fees") or 0.0)
    out["mid"] = float(out.get("mid") if out.get("mid") is not None else out["price"])
    if not all(isfinite(out[k]) for k in ("fees", "mid")):
        raise LedgerError("fees and mid must be finite")
    if isinstance(out.get("tags"), list):
        out["tags"] = ",".join(t.strip() for t in out["tags"] if t.strip())
    return out


def _apply_row(t: store.Trade, d: dict) -> None:
    for k in ("ts", "key", "symbol", "sec_type", "side", "qty", "price", "mid", "multiplier", "fees", "note", "tags",
              "thesis", "kind", "context"):
        if k in d and d[k] is not None:
            setattr(t, k, d[k])
    t.slippage = abs(t.price - t.mid) * t.qty * t.multiplier


def _dry_run(s, p: store.Portfolio, rows: list[dict], allow_negative_cash: bool) -> dict:
    rep = replay(p.starting_cash, rows, allow_negative_cash)
    if rep["errors"]:
        raise LedgerError("; ".join(rep["errors"][:5]))
    return rep


def add_trade(pid: int, data: dict, reason: str, allow_negative_cash: bool = False, match_plan: bool = True,
              *, protect_cash_reserves: bool = False, respect_rebalance: bool = False) -> dict:
    """Back-dated / missing order. data: symbol, side, qty, price, ts (ISO), optional sec_type/expiry/strike/right,
    fees, mid, note, tags, thesis, kind, context."""
    if not reason.strip():
        raise LedgerError("a reason is required for every admin change")
    d = _normalise({"kind": "fill", **data})
    with store.session() as s:
        p = _portfolio(s, pid)
        if respect_rebalance and d["sec_type"] == "STK" and d["side"] == "BUY":
            if blocked := rebalance_buy_block(s, p, d["symbol"], d["ts"]):
                raise LedgerError(blocked)
        rep = _dry_run(s, p, _replay_rows(s, pid) + [{**d, "id": None}], allow_negative_cash)
        if protect_cash_reserves:
            reserved = sum(-x["qty"] * x["strike"] * x["multiplier"] for x in rep["positions"].values()
                           if x["sec_type"] == "OPT" and x["right"] == "P" and x["qty"] < 0 and x["strike"])
            if rep["cash"] < reserved - EPS:
                raise LedgerError("insufficient free cash after reserving collateral for open puts")
        t = store.Trade(portfolio_id=pid, source="admin", edited=True, liquidity="admin", slippage=0.0,
                        context=d.get("context") or {}, note=d.get("note") or "", tags=d.get("tags") or "",
                        thesis=d.get("thesis") or "", kind=d.get("kind") or "fill", key=d["key"], symbol=d["symbol"],
                        side=d["side"], qty=d["qty"], price=d["price"], mid=d["mid"])
        _apply_row(t, d)
        s.add(t)
        s.flush()
        s.add(store.TradeAudit(portfolio_id=pid, trade_id=t.id, action="add", reason=reason, before=None,
                               after=_row(t)))
        s.commit()
        tid = t.id
    out = {"trade_id": tid, "state": rebuild(pid, f"after add #{tid}: {reason}")}
    if d["kind"] == "fill" and match_plan:
        try:                                   # a real order at a plan level fills that level (no double buy)
            from vmi.paper import autotrade
            out["plan_level"] = autotrade.match_manual_fill(pid, tid)
        except Exception:
            out["plan_level"] = None
    return out


def _reconcile_links(s, pid: int, tid: int, trade: store.Trade | None) -> None:
    from vmi.paper import autotrade, entry_timing

    autotrade.reconcile_linked_fill(s, pid, tid, trade)
    entry_timing.reconcile_linked_entry(s, tid, trade)


def update_trade(trade_id: int, changes: dict, reason: str, allow_negative_cash: bool = False) -> dict:
    if not reason.strip():
        raise LedgerError("a reason is required for every admin change")
    with store.session() as s:
        t = s.get(store.Trade, trade_id)
        if not t:
            raise LedgerError("trade not found")
        p = _portfolio(s, t.portfolio_id)
        before = _row(t)
        d = _normalise(changes, before)
        others = [r for r in _replay_rows(s, p.id) if "deposit" in r or r["id"] != trade_id]
        _dry_run(s, p, others + [{**d, "id": trade_id}], allow_negative_cash)
        _apply_row(t, d)
        t.edited = True
        _reconcile_links(s, p.id, t.id, t)
        s.add(store.TradeAudit(portfolio_id=p.id, trade_id=trade_id, action="update", reason=reason, before=before,
                               after=_row(t)))
        s.commit()
        pid = p.id
    return {"trade_id": trade_id, "state": rebuild(pid, f"after update #{trade_id}: {reason}")}


def delete_trade(trade_id: int, reason: str, allow_negative_cash: bool = False) -> dict:
    if not reason.strip():
        raise LedgerError("a reason is required for every admin change")
    with store.session() as s:
        t = s.get(store.Trade, trade_id)
        if not t:
            raise LedgerError("trade not found")
        p = _portfolio(s, t.portfolio_id)
        _dry_run(s, p, [r for r in _replay_rows(s, p.id) if "deposit" in r or r["id"] != trade_id], allow_negative_cash)
        s.add(store.TradeAudit(portfolio_id=p.id, trade_id=trade_id, action="delete", reason=reason, before=_row(t),
                               after=None))
        _reconcile_links(s, p.id, t.id, None)
        s.delete(t)
        s.commit()
        pid = p.id
    return {"trade_id": trade_id, "state": rebuild(pid, f"after delete #{trade_id}: {reason}")}


def undo_token(row: dict) -> str:
    """Identify the exact fill shown for confirmation, even when SQLite reuses a trade ID."""
    fields = {c.name: row[c.name] for c in store.Trade.__table__.columns}
    fields["ts"] = _ts(fields["ts"])
    for key in ("qty", "price", "mid", "fees", "slippage"):
        fields[key] = float(fields[key])
    return sha256(dumps(fields, sort_keys=True).encode()).hexdigest()


def _option_shortfalls(state: Replay, symbol: str) -> tuple[float, float]:
    puts = calls = 0.0
    for pos in state.positions.values():
        if pos.sec_type == "OPT" and pos.qty < 0:
            if pos.right == "P" and pos.strike:
                puts -= pos.qty * pos.multiplier * pos.strike
            elif pos.right == "C" and pos.symbol == symbol:
                calls -= pos.qty * pos.multiplier
    stock = state.positions.get(symbol)
    return (max(0.0, puts - state.cash) if puts else 0.0,
            max(0.0, calls - (stock.qty if stock else 0.0)) if calls else 0.0)


def _replay_undo(p: store.Portfolio, rows: list[dict], trade: store.Trade, allow_negative_cash: bool) -> dict:
    original = Replay(p.starting_cash)
    corrected = Replay(p.starting_cash, allow_negative_cash)
    check_collateral = any(row.get("sec_type") == "OPT" for row in rows)
    removed = False
    for row in _order(rows):
        is_target = "deposit" not in row and row["id"] == trade.id
        if check_collateral:
            original.apply(row)
        if is_target:
            removed = True
        else:
            if removed and trade.sec_type == "OPT" and row.get("key") == trade.key:
                raise LedgerError(f"Cannot undo this option order while later trade #{row['id']} exists for the same contract.")
            corrected.apply(row)
        if removed and check_collateral:
            old_cash, old_shares = _option_shortfalls(original, trade.symbol)
            cash, shares = _option_shortfalls(corrected, trade.symbol)
            if cash > old_cash + 1e-6:
                raise LedgerError("Undo would leave insufficient cash collateral for a cash-secured put.")
            if shares > old_shares + 1e-6:
                raise LedgerError(f"Undo would leave insufficient {trade.symbol} shares to cover an open call.")
    if corrected.errors:
        raise LedgerError("; ".join(corrected.errors[:5]))
    return corrected.result()


def undo_trade(pid: int, trade_id: int, token: str, reason: str, allow_negative_cash: bool = False) -> dict:
    """Remove a mistaken order, replay the ledger and reconcile links in one transaction."""
    if not reason.strip():
        raise LedgerError("A reason is required to undo an order.")
    with store.session() as s:
        # Hold SQLite's write reservation from validation through commit.
        s.execute(text("BEGIN IMMEDIATE"))
        t = s.get(store.Trade, trade_id)
        if t is None or t.portfolio_id != pid:
            raise LedgerError("Trade not found in this portfolio; it may already have been undone.")
        if t.kind != "fill":
            raise LedgerError("Only order fills can be undone; settlement and adjustment rows are not orders.")
        before = _row(t)
        if undo_token(before) != token:
            raise LedgerError("This order changed since it was displayed. Refresh and review it before trying again.")
        p = _portfolio(s, pid)
        rep = _replay_undo(p, _replay_rows(s, pid), t, allow_negative_cash)
        _reconcile_links(s, pid, trade_id, None)
        _apply_replay(s, p, rep)
        s.add(store.TradeAudit(portfolio_id=pid, trade_id=trade_id, action="undo", reason=reason.strip(), before=before))
        s.delete(t)
        s.commit()
    return {"trade_id": trade_id, "cash": rep["cash"]}


def ledger(pid: int) -> list[dict]:
    """Every trade with its running position and cash after it (oldest first)."""
    with store.session() as s:
        p = _portfolio(s, pid)
        rows = _order(_rows(s, pid) + _deposit_entries(s, pid))
        start = p.starting_cash
    out = []
    state = Replay(start)
    for r in rows:
        state.apply(r)
        if "deposit" in r:
            continue
        st = state.positions[r["key"]]
        out.append({**r, "position_after": st.qty, "avg_cost_after": st.avg_cost,
                    "realized_after": st.realized_pnl, "cash_after": state.cash})
    return out


def audit(pid: int, limit: int = 500) -> list[dict]:
    with store.session() as s:
        q = (select(store.TradeAudit).where(store.TradeAudit.portfolio_id == pid)
             .order_by(store.TradeAudit.id.desc()).limit(limit))
        return [store.to_dict(a) for a in s.scalars(q)]
