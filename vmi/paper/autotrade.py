"""UIP automation for paper portfolios: sizing modes, tranche plans, automatic (or alert-only) tranche fills, and
backfill of levels that were hit while the app / IBKR was not running. Never sends anything to a broker.

Portfolio settings (store.Portfolio.settings, see DEFAULTS):
  sizing_mode        "watchlist" (equity ÷ stocks in the linked watchlist; default when one is linked) | "target"
                     (equity ÷ target_positions) | "manual" (manual_allocation $ per stock)
  auto_trade         True = levels fill automatically; False = alert only (owner's choice per portfolio)
  market_hours_only  live fills only in the regular US session (backfill uses regular-session daily bars)
  backfill           fill levels touched while offline, back-dated to the day they were touched
Per stock (store.TranchePlan): buy levels [{price, fraction}], sell levels [{price | over_iv, fraction}], intrinsic
value, require_below_iv, allocation override ($), category multiplier, auto override.

run()  one pass over every active plan: backfill since the plan's last check (completed daily bars), then live prices.
Each level fires once; every decision is written to the plan's history and raised as an alert.

Gap rule (owner, 2026-11-11): when one price check finds SEVERAL unfilled buy levels already reached (a gap down through
tranches 1-3), only the highest is filled now; the others are "scheduled" `gap_stagger_days` trading days apart, a buffer
in case the price keeps falling (a lower level reached meanwhile fills on its own). When a scheduled tranche falls due it
is released to the normal check: it fills if the price is still at/below its level and below IV, otherwise it waits.
Alert-only plans follow the same schedule (only the alert, not the fill, is staggered).

backdate()  the "Run backdater now" button: first creates / fills missing plans from the linked watchlist's supports, then
walks ONE timeline over all plans, oldest day first: sells, then buys in the order the supports were hit. No gap
staggering there. A rejected buy (cash, IV, ledger, minimum order) leaves the level open and is reported.
"""
from __future__ import annotations

import math
import threading
from bisect import bisect_right
from collections import defaultdict
from vmi.workspaces import WorkspaceExecutor
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select

from vmi import store
from vmi.data.models import Quote
from vmi.paper import fills, ledger
from vmi.rules import RULES

ET = ZoneInfo("America/New_York")
DEFAULTS: dict[str, Any] = {"sizing_mode": None, "watchlist_id": None, "manual_allocation": None,
                            "tranches": RULES.portfolio.tranches, "dynamic_tranches": RULES.portfolio.dynamic_tranches, "auto_trade": False, "market_hours_only": True,
                            "backfill": True, "fill_tolerance": 0.0, "alert_tolerance": RULES.technical.near_level_pct,
                            "max_backfill_days": 120,
                            "gap_stagger_days": 3}   # price through several unfilled levels: 1 now, the rest this many trading days apart (0 = all at once)
SIZING_MODES = ("watchlist", "target", "manual")
MIN_ORDER = 25.0          # $: smaller remaining amounts are skipped, not bought
OPEN = ("pending", "alerted", "scheduled")
_HISTORY_WORKERS = 8     # bound concurrent requests to IB / Yahoo
_LOCK = threading.RLock()  # the background minute loop and the manual run / backdater never overlap


class PlanError(ValueError):
    pass


# --------------------------------------------------------------------------------------------- settings
def settings(pid: int) -> dict:
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            raise PlanError("portfolio not found")
        out = {**DEFAULTS, **(p.settings or {}), "target_positions": p.target_positions or RULES.portfolio.default_target_stocks}
    if not out["sizing_mode"]:
        out["sizing_mode"] = "watchlist" if out.get("watchlist_id") else "target"
    return out


def update_settings(pid: int, changes: dict) -> dict:
    changes = dict(changes)
    target = changes.pop("target_positions", None)
    if target is not None and (type(target) is not int or target <= 0):
        raise PlanError("target positions must be a positive whole number")
    bad = set(changes) - set(DEFAULTS)
    if bad:
        raise PlanError(f"unknown settings: {sorted(bad)}")
    if changes.get("sizing_mode") not in (None, *SIZING_MODES):
        raise PlanError(f"sizing_mode must be one of {SIZING_MODES}")
    if changes.get("watchlist_id") == 0:
        changes = {**changes, "watchlist_id": None}
    with _LOCK, store.session() as s:
        p = s.get(store.Portfolio, pid)
        if not p:
            raise PlanError("portfolio not found")
        if target is not None:
            p.target_positions = target
        p.settings = {**(p.settings or {}), **changes}
        s.commit()
    return settings(pid)


def watchlist_size(wid: int | None) -> int | None:
    if not wid:
        return None
    with store.session() as s:
        n = len(list(s.scalars(select(store.WatchItem).where(store.WatchItem.watchlist_id == wid, store.WatchItem.stage != "review"))))
    return n or None


def full_allocation(pid: int, equity: float, plan: store.TranchePlan | None = None, cfg: dict | None = None) -> dict:
    """$ full position for one stock, and how it was decided (shown on every auto order)."""
    cfg = cfg or settings(pid)
    mult = plan.multiplier if plan is not None and plan.multiplier else 1.0
    if plan is not None and plan.allocation:
        return {"full": plan.allocation * mult, "basis": f"plan override ${plan.allocation:,.0f} × {mult:g}"}
    mode = cfg["sizing_mode"]
    if mode == "manual" and cfg.get("manual_allocation"):
        return {"full": float(cfg["manual_allocation"]) * mult, "basis": f"manual ${cfg['manual_allocation']:,.0f} × {mult:g}"}
    if mode == "watchlist":
        n = watchlist_size(cfg.get("watchlist_id"))
        if n:
            return {"full": equity / n * mult, "basis": f"equity ${equity:,.0f} ÷ {n} watchlist stocks × {mult:g}"}
    with store.session() as s:
        n = s.get(store.Portfolio, pid).target_positions or RULES.portfolio.default_target_stocks
    return {"full": equity / n * mult, "basis": f"equity ${equity:,.0f} ÷ {n} target positions × {mult:g}"}


# ------------------------------------------------------------------------------------------------ plans
def _levels(raw: list | None, kind: str) -> list[dict]:
    out = []
    for x in raw or []:
        if isinstance(x, (int, float)):
            x = {"price": float(x)}
        d = {"price": float(x["price"]) if x.get("price") is not None else None,
             "over_iv": float(x["over_iv"]) if x.get("over_iv") is not None else None,
             "fraction": float(x["fraction"]) if x.get("fraction") is not None else None,
             "status": x.get("status", "pending"), "trade_id": x.get("trade_id"), "filled_at": x.get("filled_at"),
             "fill_price": x.get("fill_price"), "note": x.get("note", "")}
        if not all(math.isfinite(v) for v in (d["price"], d["over_iv"], d["fraction"]) if v is not None):
            raise PlanError("level values must be finite")
        if d["price"] is not None and d["price"] <= 0:
            raise PlanError("level prices must be positive")
        if d["fraction"] is not None and not 0 < d["fraction"] <= 1:
            raise PlanError("level fraction must be greater than 0 and at most 1")
        if d["price"] is None and (kind == "buy" or d["over_iv"] is None):
            raise PlanError(f"{kind} level needs a price" + (" or over_iv" if kind == "sell" else ""))
        out.append(d)
    if kind == "buy":
        out.sort(key=lambda d: -d["price"])
    missing = [d for d in out if d["fraction"] is None]
    if missing:
        rest = max(0.0, 1.0 - sum(d["fraction"] for d in out if d["fraction"] is not None))
        for d in missing:
            d["fraction"] = rest / len(missing)
    return out


def _log(plan: store.TranchePlan, event: str, **data) -> None:
    plan.history = [*(plan.history or []), {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **data}]


def upsert_plan(pid: int, symbol: str, **fields) -> dict:
    """fields: buy_levels, sell_levels, intrinsic_value, require_below_iv, allocation, multiplier, auto, status,
    notes, source. Levels: [{price, fraction}] (fractions default to an equal split of what is left)."""
    symbol = symbol.upper().strip()
    allowed = {"buy_levels", "sell_levels", "intrinsic_value", "require_below_iv", "allocation", "multiplier", "auto",
               "status", "notes", "source"}
    bad = set(fields) - allowed
    if bad:
        raise PlanError(f"unknown plan fields: {sorted(bad)}")
    with _LOCK, store.session() as s:
        if not s.get(store.Portfolio, pid):
            raise PlanError("portfolio not found")
        plan = s.scalar(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid,
                                                        store.TranchePlan.symbol == symbol))
        plan = _write_plan(s, plan, pid, symbol, fields)
        s.commit()
        return store.to_dict(plan)


def _write_plan(s, plan, pid: int, symbol: str, fields: dict) -> store.TranchePlan:
    new = plan is None
    before = {k: getattr(plan, k) for k in fields} if not new else None
    if new:
        plan = store.TranchePlan(portfolio_id=pid, symbol=symbol, buy_levels=[], sell_levels=[], history=[],
                                 last_checked=datetime.now(timezone.utc))
        s.add(plan)
    for k, v in fields.items():
        if k in ("buy_levels", "sell_levels"):
            v = _levels(v, "buy" if k == "buy_levels" else "sell")
            # Changing notes or sizing must not re-arm a completed tranche.
            prior = list(getattr(plan, k) or [])
            for level in v:
                match = next((i for i, old in enumerate(prior) if
                              (old.get("price"), old.get("over_iv")) == (level["price"], level["over_iv"])), None)
                if match is not None:
                    old = prior.pop(match)
                    level.update({name: old[name] for name in ("status", "trade_id", "filled_at", "fill_price", "note", "fill_after") if name in old})
        setattr(plan, k, v)
    plan.updated_at = datetime.now(timezone.utc)
    _log(plan, "created" if new else "updated", changes=fields, before=before)
    return plan


def get_plans(pid: int) -> list[dict]:
    with store.session() as s:
        return [store.to_dict(p) for p in s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid)
                                                    .order_by(store.TranchePlan.symbol))]


def delete_plan(pid: int, symbol: str) -> None:
    with _LOCK, store.session() as s:
        p = s.scalar(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid,
                                                     store.TranchePlan.symbol == symbol.upper()))
        if p:
            s.delete(p)
            s.commit()


def plans_from_watchlist(pid: int, wid: int, overwrite: bool = False, *, auto_supports: bool = False) -> dict:
    """Import stated supports; explicit auto creation never overwrites existing plans."""
    with _LOCK, store.session() as s:
        if not wid or not s.get(store.Watchlist, wid):
            raise PlanError("watchlist not found: choose a watchlist")
        items = list(s.scalars(select(store.WatchItem).where(store.WatchItem.watchlist_id == wid, store.WatchItem.stage != "review")))
        if not items:
            raise PlanError("that watchlist has no stocks")
        portfolio = s.get(store.Portfolio, pid)
        if not portfolio:
            raise PlanError("portfolio not found")
        cfg = {**DEFAULTS, **(portfolio.settings or {})}
        if not auto_supports and not cfg.get("watchlist_id"):
            portfolio.settings = {**(portfolio.settings or {}), "watchlist_id": wid}
        existing = {p.symbol: p for p in s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid))}
        made, skipped = [], {}
        for it in items:
            symbol = it.symbol.upper().strip()
            plan = existing.get(symbol)
            if auto_supports:
                if plan is not None:
                    skipped[symbol] = "plan exists; edit it to change execution"
                    continue
                supports = sorted({float(x) for x in (it.supports or []) if x and math.isfinite(float(x)) and float(x) > 0}, reverse=True)
                if not supports:
                    skipped[symbol] = "no stated supports"
                    continue
                fields = {"source": "watchlist", "status": "active", "buy_levels": supports, "sell_levels": [], "auto": True}
                if it.iv_source == "manual" and it.intrinsic_value:
                    fields["intrinsic_value"] = it.intrinsic_value
            elif plan is not None and not overwrite:
                if not (cfg.get("dynamic_tranches") and it.supports and not plan.buy_levels):
                    skipped[it.symbol] = "plan exists"
                    continue
                fields = {"buy_levels": [float(x) for x in it.supports if x]}
            else:
                # The stock's own stated supports are its equally split buy levels in dynamic mode.
                sup = [float(x) for x in (it.supports or []) if x] if cfg.get("dynamic_tranches") else []
                fields = {"source": "watchlist", "status": "active", "buy_levels": sup, "sell_levels": []}
                if it.iv_source == "manual" and it.intrinsic_value:
                    fields["intrinsic_value"] = it.intrinsic_value
            existing[symbol] = _write_plan(s, plan, pid, symbol, fields)
            made.append(it.symbol)
        s.commit()
    return {"created": made, "skipped": skipped, "settings": settings(pid),
            "note": "Buy levels come from each stock's supports in the watchlist (one tranche per support, equal split); stocks without supports start empty: set their levels yourself."}


def match_manual_fill(pid: int, trade_id: int) -> str | None:
    """An order entered by hand (admin/manual) at a plan's level counts as that level's fill, so automation does not
    buy it a second time: match the nearest level at or above the fill price without spilling into other levels."""
    with store.session() as s:
        t = s.get(store.Trade, trade_id)
        if t is None or t.portfolio_id != pid or t.sec_type != "STK" or t.side != "BUY":
            return None
        plan = s.scalar(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid,
                                                        store.TranchePlan.symbol == t.symbol,
                                                        store.TranchePlan.status == "active"))
        if plan is None:
            return None
        levels = [dict(l) for l in plan.buy_levels or []]
        cands = [(l["price"], i) for i, l in enumerate(levels) if l["price"] >= t.price * (1 - 1e-9)]
        if not cands:
            return None
        price, i = min(cands)
        if levels[i]["status"] not in OPEN:
            return None
        levels[i].update(status="filled", trade_id=trade_id, filled_at=ledger._ts(t.ts), fill_price=t.price,
                         note=f"matched to {t.source} order #{trade_id}")
        plan.buy_levels = levels
        _log(plan, "matched_order", trade_id=trade_id, level=price)
        s.commit()
        return f"{t.symbol} level {price:g}"


def reconcile_linked_fill(s, pid: int, tid: int, trade: store.Trade | None) -> None:
    """An admin correction moves or removes the fill in its plan as well as in the portfolio."""
    plans = s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid))
    for plan in plans:
        for field, side in (("buy_levels", "BUY"), ("sell_levels", "SELL")):
            levels = [dict(level) for level in getattr(plan, field) or []]
            changed = False
            for level in levels:
                if level.get("trade_id") != tid:
                    continue
                if (trade is not None and trade.sec_type == "STK" and trade.kind == "fill"
                        and trade.symbol == plan.symbol and trade.side == side):
                    level.update(filled_at=ledger._ts(trade.ts), fill_price=trade.price)
                else:
                    level.update(status="pending", trade_id=None, filled_at=None, fill_price=None, note="")
                    if plan.status == "done":
                        plan.status = "active"
                changed = True
            if changed:
                setattr(plan, field, levels)


# ------------------------------------------------------------------------------------------------- run
def _default_quote(symbol: str):
    from vmi.data import market
    return market.quote(symbol)


def _default_history(symbol: str, *, force: bool = False) -> pd.DataFrame:
    from vmi.data import market
    return market.history(symbol, "1y", force=True) if force else market.history(symbol, "1y")


def _in_session() -> bool:
    from vmi.data import market_hours
    return market_hours.session_now() == market_hours.REGULAR


def _held(pid: int, symbol: str, at: datetime | None = None) -> float:
    with store.session() as s:
        p = s.get(store.Portfolio, pid)
        rows = ledger._rows(s, pid)
        start = p.starting_cash
    if at is not None:
        rows = [r for r in rows if ledger._ts(r["ts"]) <= ledger._ts(at)]
    return ledger.replay(start, rows)["positions"].get(symbol, {}).get("qty", 0.0)


def _portfolio_summary(pid: int, *, settle: bool = True) -> dict:
    from vmi.paper import engine
    try:
        return engine.summary(pid, settle=settle)
    except Exception:
        return engine.summary(pid, quotes=False, settle=False)


def _equity(pid: int) -> float:
    return _portfolio_summary(pid)["equity"]


def _sell_trigger(level: dict, iv: float | None) -> float | None:
    if level.get("price"):
        return level["price"]
    return iv * (1 + level["over_iv"]) if iv and level.get("over_iv") is not None else None


def _plan_ctx(plan: store.TranchePlan, idx: int, kind: str, alloc: dict, how: str, extra: dict | None = None) -> dict:
    return {"plan": {"plan_id": plan.id, "level": idx, "side": kind, "levels": plan.buy_levels if kind == "buy"
                     else plan.sell_levels, "intrinsic_value": plan.intrinsic_value, "allocation": alloc,
                     "trigger": how, **(extra or {})}}


def _alert(symbol: str, kind: str, msg: str, price: float | None) -> None:
    store.add_alert(symbol, kind, msg, price)


def _buy_amount(pid: int, plan, lvl: dict, px: float, equity: float, cfg: dict, held_qty: float,
                *, alloc: dict | None = None, current: tuple[float, float] | None = None) -> tuple[float, dict, str]:
    if alloc is None:
        alloc = full_allocation(pid, equity, plan, cfg)
    have = held_qty * px
    remaining = alloc["full"] - have
    amount = min(alloc["full"] * lvl["fraction"], remaining)
    why = ""
    if remaining <= MIN_ORDER:
        why = f"full allocation reached (${have:,.0f} of ${alloc['full']:,.0f})"
    elif current is not None:
        qty, mark = current
        # Limit newly bought shares at today's mark, not at the cheaper historical price.
        current_have = qty * mark
        amount = min(amount, (alloc["full"] - current_have) / mark * px)
        if amount < MIN_ORDER:
            why = f"insufficient room in current allocation (${current_have:,.0f} of ${alloc['full']:,.0f})"
    if not why and amount < MIN_ORDER:
        why = f"order below ${MIN_ORDER:.0f}"
    return amount, alloc, why


def _backfill_execution(symbol: str, side: str, day: date, open_px: float,
                        trigger: float) -> tuple[fills.Fill, datetime, bool, float]:
    gap = open_px <= trigger if side == "BUY" else open_px >= trigger
    ref = open_px if gap else trigger
    f = fills.stock_fill(side, Quote(symbol, last=ref, avg_volume=None, source="history"))
    # owner: a back-dated fill is made a little worse than the level, scaled to the share price (nobody gets the exact print)
    debuff = f.mid * RULES.execution.backfill_debuff_bps / 10_000
    f.price = round(f.price + (debuff if side == "BUY" else -debuff), 4)
    f.slippage_per_share = round(f.slippage_per_share + debuff, 6)
    return f, datetime.combine(day, dtime(9, 30) if gap else dtime(12, 0), ET), gap, debuff


def _fill_backfill(pid: int, plan, idx: int, side: str, bar_day: date, open_px: float, trigger: float,
                   amount_or_qty: float, alloc: dict, is_qty: bool, *, recovery: bool = False,
                   execution: tuple[fills.Fill, datetime, bool, float] | None = None) -> int:
    """Back-dated fill through the ledger at the level (or the open if it gapped through), plus normal slippage."""
    f, when, gap, debuff = execution or _backfill_execution(plan.symbol, side, bar_day, open_px, trigger)
    ref = f.mid
    qty = amount_or_qty if is_qty else round(amount_or_qty / f.price, 4)
    if recovery:
        qty = math.floor(amount_or_qty / f.price * 10_000) / 10_000
    if recovery and qty * f.price < MIN_ORDER:
        raise ledger.LedgerError(f"order below ${MIN_ORDER:.0f} after rounding")
    note = (f"auto-backfill: {'gapped through' if gap else 'touched'} {trigger:.2f} on {bar_day} while offline "
            f"(daily bar; intraday time unknown, {'open' if gap else 'level'} used, filled {debuff:.2f}/share worse for realism)")
    ctx = _plan_ctx(plan, idx, "buy" if side == "BUY" else "sell", alloc, "backfill",
                    {"bar_day": str(bar_day), "gap": gap, "fill": f.to_dict()})
    res = ledger.add_trade(pid, {"symbol": plan.symbol, "side": side, "qty": qty, "price": f.price, "mid": ref,
                                 "ts": when.isoformat(), "note": note, "context": ctx, "kind": "fill"},
                           reason=f"auto-backfill {plan.symbol} level {idx + 1}", match_plan=False,
                           protect_cash_reserves=recovery)
    with store.session() as s:
        t = s.get(store.Trade, res["trade_id"])
        t.source = "auto-backfill"
        t.liquidity = "backfill"
        s.commit()
    return res["trade_id"]


def run(pid: int | None = None, *, quote_fn: Callable | None = None, history_fn: Callable | None = None,
        in_session: Callable[[], bool] | None = None, now: datetime | None = None, backdate_days: int | None = None) -> list[dict]:
    """One automation pass. Returns the events (also stored in plan history + alerts).
    backdate_days: run backdate() instead (live prices are not touched) and return its events."""
    from vmi.paper import engine

    if backdate_days:
        return backdate(pid, backdate_days, history_fn=history_fn, now=now)["events"]
    quote_fn, history_fn, in_session = quote_fn or _default_quote, history_fn or _default_history, in_session or _in_session
    now = now or datetime.now(timezone.utc)
    events: list[dict] = []
    with _LOCK:
        for plan_id in _active_plans(pid):
            try:
                events += _run_plan(plan_id, engine, quote_fn, history_fn, in_session, now)
            except Exception as exc:
                events.append({"plan_id": plan_id, "event": "error", "error": f"{type(exc).__name__}: {exc}"[:300]})
    return events


def _active_plans(pid: int | None) -> list[int]:
    with store.session() as s:
        q = select(store.TranchePlan).where(store.TranchePlan.status == "active")
        if pid is not None:
            q = q.where(store.TranchePlan.portfolio_id == pid)
        return [p.id for p in s.scalars(q.order_by(store.TranchePlan.portfolio_id, store.TranchePlan.symbol))]


# --------------------------------------------------------------------------------------------- backdater
def backdate(pid: int | None, days: int, *, mode: str = "full", history_fn: Callable | None = None,
             now: datetime | None = None) -> dict:
    """Full: original explicit replay. Additive: auto buys only. Update: additive since the last scan."""
    if mode not in ("full", "additive", "update") or (mode == "update" and pid is None):
        raise PlanError("invalid backdater mode")
    history_fn = history_fn or (lambda symbol: _default_history(symbol, force=True))
    days = max(1, min(365, int(days)))
    out: dict = {"events": [], "days": days, "mode": mode, "plans_checked": 0, "plans_created": [], "buys": 0, "sells": 0,
                 "filled_at_window_open": 0, "reasons": {}, "warnings": []}
    with _LOCK:
        now = now or datetime.now(timezone.utc)
        today = now.astimezone(ET).date()
        out["through_exclusive"] = str(today)
        if pid is None:
            with store.session() as s:
                pids = [p.id for p in s.scalars(select(store.Portfolio))]
        else:
            pids = [pid]
        for one in pids:
            cfg = settings(one)
            start = today - timedelta(days=days)
            checkpoint = cfg.get("backdater_checkpoint")
            if mode == "update" and checkpoint:
                start = date.fromisoformat(checkpoint)
                if (today - start).days > 365:
                    start = today - timedelta(days=365)
                    out["warnings"].append("Checkpoint is older than available history; checked at most 365 days.")
            out.update(start=str(start), days=max(0, (today - start).days), previous_checkpoint=checkpoint)
            if start >= today:
                out["warnings"].append("No new completed daily bars since the last scan. Use Add missed buys to rescan a date range.")
                continue
            errors_before = len(out["events"])
            checked_before = out["plans_checked"]
            complete = _backdate_portfolio(one, start, history_fn, now, out, mode=mode)
            complete = complete and not any(e["event"] == "error" for e in out["events"][errors_before:])
            continuous = not checkpoint or start <= date.fromisoformat(checkpoint) or mode == "update"
            if complete and continuous and out["plans_checked"] > checked_before and (not checkpoint or checkpoint < str(today)):
                with store.session() as s:
                    portfolio = s.get(store.Portfolio, one)
                    portfolio.settings = {**(portfolio.settings or {}), "backdater_checkpoint": str(today)}
                    s.commit()
            elif not continuous:
                out["warnings"].append("Checkpoint not advanced: this lookback starts after the last checkpoint. Run Update to cover the gap.")
            elif not complete:
                out["warnings"].append("Checkpoint not advanced: history coverage or execution was incomplete. You can retry safely.")
    out["buys"] = sum(e["event"] == "backfill_buy" for e in out["events"])
    out["sells"] = sum(e["event"] == "backfill_sell" for e in out["events"])
    _track_timing(out["events"])
    return out


def _reason(out: dict, sym: str, text: str) -> None:
    got = out["reasons"].setdefault(sym, [])
    kind = text.split(": ", 1)[-1] if text[:4].isdigit() else text       # same rejection on later days: listed once
    if not any(g.endswith(kind) for g in got):
        got.append(text)


def _match_trades(plan: store.TranchePlan, trades: list[store.Trade], *, preserve_closed: bool = False) -> None:
    """Buys already in the ledger (since the position was last flat) count as their level's fill."""
    levels = [dict(l) for l in plan.buy_levels or []]
    trades = sorted(trades, key=lambda t: (ledger._ts(t.ts), t.id))
    held, buys, tagged = 0.0, [], []
    for t in trades:
        held += t.qty if t.side == "BUY" else -t.qty
        if t.side == "BUY" and (t.kind or "fill") == "fill":
            buys.append(t)
            if preserve_closed and ((t.context or {}).get("plan") or {}).get("plan_id") == plan.id:
                tagged.append(t)
        if held <= 1e-6:
            buys = []
    linked = {l.get("trade_id") for l in levels}
    changed = False
    for t in {t.id: t for t in tagged + buys}.values():
        if t.id in linked:
            continue
        ref = None
        try:                      # an automatic fill remembers the level it was for (its price includes slippage)
            ctx = t.context["plan"]
            ref = ctx["levels"][ctx["level"]]["price"] if ctx["side"] == "buy" else None
        except (KeyError, IndexError, TypeError):
            pass
        cands = [(l["price"], i) for i, l in enumerate(levels) if (preserve_closed or l["status"] in OPEN) and (
            abs(l["price"] - ref) <= ref * 0.005 if ref else l["price"] >= t.price * 0.99)]
        if cands:
            price, i = min(cands, key=lambda c: abs(c[0] - ref) if ref else c[0])
            if levels[i]["status"] not in OPEN:
                continue  # several buys at one support must not consume an unrelated level
            levels[i].update(status="filled", trade_id=t.id, filled_at=ledger._ts(t.ts), fill_price=t.price,
                             note=f"matched to {t.source} order #{t.id}")
            _log(plan, "matched_order", trade_id=t.id, level=price)
            changed = True
    if changed:
        plan.buy_levels = levels


class _BackdateHoldings:
    """Index ledger quantities and exits per symbol; the ledger still validates every proposed fill."""

    def __init__(self, pid: int):
        self.pid = pid
        self._timelines: dict[str, tuple[list[str], list[float], list[str]]] = {}

    def invalidate(self, symbol: str) -> None:
        self._timelines.pop(symbol, None)

    def _timeline(self, symbol: str) -> tuple[list[str], list[float], list[str]]:
        if symbol not in self._timelines:
            t = store.Trade
            with store.session() as s:
                rows = [(ledger._ts(ts), tid, side, qty) for ts, tid, side, qty in s.execute(
                    select(t.ts, t.id, t.side, t.qty).where(t.portfolio_id == self.pid, t.key == symbol))]
            dates, quantities, exits, qty = [], [0.0], [], 0.0
            for ts, _, side, size in sorted(rows):
                side = side.upper()
                if side in ("BUY", "SELL") and size > 0:
                    qty = round(qty + (size if side == "BUY" else -size), 6)
                    dates.append(ts)
                    if quantities[-1] > ledger.EPS and qty <= ledger.EPS:
                        exits.append(ts)
                    quantities.append(qty)
            self._timelines[symbol] = dates, quantities, exits
        return self._timelines[symbol]

    def at(self, symbol: str, cutoff: str) -> float:
        dates, quantities, _ = self._timeline(symbol)
        return quantities[bisect_right(dates, cutoff)]

    def exited_since(self, symbol: str, cutoff: str, now: str) -> bool:
        _, _, exits = self._timeline(symbol)
        return bisect_right(exits, now) > bisect_right(exits, cutoff)


def _backdate_bars(history_fn: Callable, symbol: str, start: date, today: date) -> tuple[dict, str | None]:
    try:
        bars = history_fn(symbol)
        if bars is not None and not bars.empty:
            # Compare timestamps in pandas, and avoid building a Series per daily bar.
            dates = pd.to_datetime(bars.index).tz_localize(None).normalize()
            mask = (dates >= pd.Timestamp(start)) & (dates < pd.Timestamp(today))
            prices = bars.reindex(columns=["open", "high", "low", "close"])
            rows = dict(zip(dates[mask].date, prices.loc[mask].itertuples(index=False)))
            valid = {day: bar for day, bar in rows.items()
                     if all(math.isfinite(price) and price > 0 for price in bar[:3]) and bar.low <= bar.open <= bar.high}
            return valid, "invalid OHLC bars skipped" if len(valid) < len(rows) else None
    except Exception as exc:
        return {}, f"price history failed: {exc}"[:200]
    return {}, None


def _save_levels(st: dict, event: dict) -> None:
    """Persisted right after each fill, so a crash cannot lead to buying the level twice."""
    with store.session() as s:
        plan = s.get(store.TranchePlan, st["id"])
        plan.buy_levels = [dict(l) for l in st["buys"]]
        plan.sell_levels = [dict(l) for l in st["sells"]]
        _log(plan, "backdate", events=[event])
        s.commit()


def _backdate_portfolio(pid: int, start: date, history_fn: Callable, now: datetime, out: dict, *, mode: str) -> bool:
    cfg = settings(pid)
    wid = cfg.get("watchlist_id")
    if mode == "full" and wid:
        try:
            out["plans_created"] += plans_from_watchlist(pid, wid)["created"]
        except PlanError as exc:
            out["warnings"].append(f"linked watchlist: {exc}")
    elif mode == "full":
        out["warnings"].append("no linked watchlist: choose one under Sizing & automation to create plans automatically")
    today = now.astimezone(ET).date()
    complete = True
    holdings = _BackdateHoldings(pid)
    recovery = mode != "full"
    now_ts = ledger._ts(now)
    states: list[dict] = []
    checked: dict[int, bool] = {}  # plan id → finished?
    with store.session() as s:
        plans = list(s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid,
                             store.TranchePlan.status == "active").order_by(store.TranchePlan.symbol)))
        if mode != "full":
            plans = [p for p in plans if p.buy_levels and (cfg["auto_trade"] if p.auto is None else p.auto)]
        if not plans:
            out["warnings"].append("no active plans: nothing was checked" if mode == "full" else "No active automatic plans with buy levels to check.")
            return True
        if recovery:
            snapshot = _portfolio_summary(pid, settle=False)  # recovery must not settle unrelated options
            equity = snapshot["equity"]
            positions = {p["symbol"]: p for p in snapshot["positions"] if p["sec_type"] == "STK"}
        else:
            equity = _equity(pid)
            positions = {}
        # Match existing buys once, before deciding which symbols need a price history.
        matchable = [p.symbol for p in plans if any(l["status"] in OPEN for l in p.buy_levels or [])]
        trades_by_symbol: dict[str, list[store.Trade]] = defaultdict(list)
        if matchable:
            for t in s.scalars(select(store.Trade).where(store.Trade.portfolio_id == pid,
                               store.Trade.sec_type == "STK", store.Trade.symbol.in_(matchable))):
                trades_by_symbol[t.symbol].append(t)
        for plan in plans:
            out["plans_checked"] += 1
            buys, sells = plan.buy_levels or [], plan.sell_levels or []
            if not buys and not sells:
                _reason(out, plan.symbol, "plan has no levels (no supports in the watchlist, or none set)")
                continue
            if plan.symbol in trades_by_symbol:
                _match_trades(plan, trades_by_symbol[plan.symbol], preserve_closed=mode != "full")
                buys = plan.buy_levels
            if not any(l["status"] in OPEN for l in buys + (sells if mode == "full" else [])):
                _reason(out, plan.symbol, "no open buy levels left (already filled or skipped)")
                checked[plan.id] = bool(buys) and all(l["status"] in ("filled", "skipped") for l in buys + sells)
                continue
            states.append({"id": plan.id, "plan": plan, "sym": plan.symbol, "buys": [dict(l) for l in buys],
                           "sells": [dict(l) for l in sells], "bars": {}, "fills": 0, "alloc": None})
        s.commit()

    # Only market-data reads run in the pool. Consuming results in plan order keeps the replay deterministic.
    timeline: dict[date, list[tuple]] = defaultdict(list)
    if states:
        with WorkspaceExecutor(max_workers=min(_HISTORY_WORKERS, len(states))) as pool:
            futures = [pool.submit(_backdate_bars, history_fn, st["sym"], start, today) for st in states]
            for st, future in zip(states, futures):
                bars, reason = future.result()
                if reason:
                    _reason(out, st["sym"], reason)
                if reason or not bars:
                    complete = False
                if not bars:
                    _reason(out, st["sym"], "no price history for the period")
                    continue
                st["bars"] = bars
                st["first_day"] = min(bars)
                p = positions.get(st["sym"], {})
                mark = p.get("price")
                if not mark:
                    # Use the latest completed close; fall back to cost when no usable close exists.
                    mark = next((bars[d].close for d in sorted(bars, reverse=True)
                                 if pd.notna(bars[d].close) and math.isfinite(bars[d].close) and bars[d].close > 0),
                                p.get("avg_cost"))
                st["mark"] = mark
                for day, bar in bars.items():
                    timeline[day].append((st, bar))

    def fill(st, i, side, day, bar, trigger, amount, alloc, level, execution=None) -> None:
        sym, ref = st["sym"], (min if side == "BUY" else max)(float(bar.open), trigger)
        try:
            tid = _fill_backfill(pid, st["plan"], i, side, day, float(bar.open), trigger, amount, alloc, side == "SELL",
                                 recovery=recovery, execution=execution)
        except ledger.LedgerError:  # rejected by the dry run; no new trade to index
            raise
        except Exception:
            holdings.invalidate(sym)  # a trade may have committed before a later write failed
            raise
        holdings.invalidate(sym)
        level.update(status="filled", trade_id=tid, filled_at=str(day), fill_price=ref)
        ev = {"symbol": sym, "event": f"backfill_{side.lower()}", "day": str(day), "trade_id": tid, "level": trigger, "px": ref}
        _save_levels(st, ev)
        st["fills"] += 1
        out["events"].append(ev)
        _alert(sym, "tranche_filled", f"{sym} {side.lower()} level {trigger:.2f} back-filled at {ref:.2f} on {day}.", ref)

    def error(st, exc) -> None:
        msg = f"{type(exc).__name__}: {exc}"[:300]
        _reason(out, st["sym"], msg)
        out["events"].append({"symbol": st["sym"], "plan_id": st["id"], "event": "error", "error": msg})

    for day in sorted(timeline):
        today_states = timeline[day]
        end_of_day = ledger._ts(datetime.combine(day, dtime(23, 59), ET))
        for st, bar in today_states:                                       # sells first: they free cash
            for i, lvl in enumerate(st["sells"] if mode == "full" else []):
                trig = _sell_trigger(lvl, st["plan"].intrinsic_value)
                if lvl["status"] not in OPEN or trig is None or bar.high < trig:
                    continue
                try:
                    qty = round(holdings.at(st["sym"], end_of_day) * lvl["fraction"], 4)
                    if qty > 0:
                        fill(st, i, "SELL", day, bar, trig, qty, {}, lvl)
                except ledger.LedgerError as exc:
                    _reason(out, st["sym"], f"{day}: sell {trig:.2f} rejected: {exc}"[:250])
                except Exception as exc:
                    error(st, exc)
        hits = []   # daily bars cannot order intraday: gaps at the open first, then the smallest drop open -> level, then symbol
        for st, bar in today_states:
            for i, lvl in enumerate(st["buys"]):
                if lvl["status"] not in OPEN or bar.low > lvl["price"]:
                    continue
                if recovery and lvl["status"] == "scheduled" and str(lvl.get("fill_after") or "") > str(day):
                    _reason(out, st["sym"], f"level {lvl['price']:.2f}: scheduled for {lvl['fill_after']}")
                    continue
                op = float(bar.open)
                gap = op <= lvl["price"]
                hits.append(((not gap, 0.0 if gap else (op - lvl["price"]) / op, st["sym"], -lvl["price"]), st, bar, i, gap))
        for _, st, bar, i, gap in sorted(hits, key=lambda h: h[0]):
            lvl, plan, sym = st["buys"][i], st["plan"], st["sym"]
            ref = min(float(bar.open), lvl["price"])
            iv = plan.intrinsic_value
            try:
                execution, current, sizing_price = None, None, ref
                held = holdings.at(sym, end_of_day)
                if recovery:
                    execution = _backfill_execution(sym, "BUY", day, float(bar.open), lvl["price"])
                    sizing_price, when = execution[0].price, ledger._ts(execution[1])
                    if holdings.exited_since(sym, when, now_ts):
                        _reason(out, sym, f"level {lvl['price']:.2f}: position was closed after this touch")
                        continue
                    held = max(held, holdings.at(sym, when))
                    current = holdings.at(sym, now_ts), st["mark"] or sizing_price
                if plan.require_below_iv and iv and sizing_price >= iv:
                    _reason(out, sym, f"level {lvl['price']:.2f}: not below IV {iv:.2f}")
                    continue
                if st["alloc"] is None:
                    st["alloc"] = full_allocation(pid, equity, plan, cfg)
                amount, alloc, why = _buy_amount(pid, plan, lvl, sizing_price, equity, cfg, held,
                                                 alloc=st["alloc"], current=current)
                if why:
                    _reason(out, sym, f"level {lvl['price']:.2f}: {why}")
                    continue
                fill(st, i, "BUY", day, bar, lvl["price"], amount, alloc, lvl, execution)
                if gap and day == st["first_day"]:
                    out["filled_at_window_open"] += 1
            except ledger.LedgerError as exc:
                what = "no cash" if "cash goes negative" in str(exc) else f"ledger rejected: {exc}"[:200]
                _reason(out, sym, f"level {lvl['price']:.2f}: {what}")
            except Exception as exc:
                error(st, exc)

    for st in states:
        if not st["bars"]:
            continue
        if not st["fills"] and st["sym"] not in out["reasons"]:
            open_buys = [l["price"] for l in st["buys"] if l["status"] in OPEN]
            low = min(float(b.low) for b in st["bars"].values())
            _reason(out, st["sym"], f"no open level touched (lowest price {low:.2f}, highest open level {max(open_buys):.2f})"
                    if open_buys else "no open buy levels left (already filled or skipped)")
        checked[st["id"]] = bool(st["buys"]) and all(l["status"] in ("filled", "skipped") for l in st["buys"] + st["sells"])
    if checked and mode == "full":
        with store.session() as s:
            for plan in s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid,
                                  store.TranchePlan.status == "active")):
                if plan.id in checked:
                    plan.last_checked = now
                    if checked[plan.id]:
                        plan.status = "done"
            s.commit()

    return complete


def _stagger_days(day, n: int):
    import numpy as np
    return str(np.busday_offset(str(day), n, roll="forward"))


def _release_and_stagger(buys: list[dict], day, reached: Callable[[dict], bool], cfg: dict, auto: bool, sym: str,
                         events: list[dict]) -> None:
    """Gap rule. 1) scheduled tranches that fell due go back to pending; 2) of the pending levels reached right now keep
    only the highest, schedule the rest `gap_stagger_days` trading days apart."""
    n = int(cfg.get("gap_stagger_days") or 0)
    if n <= 0:                      # alert-only plans are staggered too (owner 2026-11-25): one level alerts now, the rest on their dates
        return
    for l in buys:
        if l["status"] == "scheduled" and str(l.get("fill_after") or "") <= str(day):
            l.update(status="pending", note=f"{l.get('note', '')} released {day}".strip())
    hit = sorted((i for i, l in enumerate(buys) if l["status"] in ("pending", "alerted") and reached(l)),
                 key=lambda i: -buys[i]["price"])
    if len(hit) < 2:
        return
    sched = []
    for k, i in enumerate(hit[1:], start=1):
        when = _stagger_days(day, n * k)
        buys[i].update(status="scheduled", fill_after=when, note=f"gap through {len(hit)} levels on {day}: scheduled {when}")
        sched.append((buys[i]["price"], when))
    msg = (f"{sym} gapped through {len(hit)} unfilled tranches on {day}: tranche at {buys[hit[0]]['price']:g} now, then "
           + ", ".join(f"{p:g} on {w}" for p, w in sched) + f" ({n} trading days apart, buffer in case it falls further).")
    _alert(sym, "tranche_stagger", msg, buys[hit[0]]["price"])
    events.append({"symbol": sym, "event": "gap_stagger", "day": str(day), "scheduled": sched})


def _run_plan(plan_id, engine, quote_fn, history_fn, in_session, now) -> list[dict]:
    events: list[dict] = []
    with store.session() as s:
        plan = s.get(store.TranchePlan, plan_id)
        pid, sym = plan.portfolio_id, plan.symbol
        cfg = settings(pid)
        auto = cfg["auto_trade"] if plan.auto is None else plan.auto
        equity = _equity(pid)
        buys, sells = [dict(l) for l in plan.buy_levels or []], [dict(l) for l in plan.sell_levels or []]
        iv = plan.intrinsic_value

        def done(lvl, status, **kw):
            lvl.update(status=status, **kw)

        # ---- 1. backfill: completed regular-session daily bars since the last check
        last = plan.last_checked or plan.created_at or now
        last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
        start = max(last.astimezone(ET).date(), (now - timedelta(days=cfg["max_backfill_days"])).astimezone(ET).date())
        today = now.astimezone(ET).date()
        if cfg["backfill"] and start < today:
            try:
                bars = history_fn(sym)
            except Exception:
                bars = None
            if bars is not None and not bars.empty:
                bars = bars.copy()
                bars.index = pd.to_datetime(bars.index).tz_localize(None).normalize()
                bars = bars[(bars.index.date >= start) & (bars.index.date < today)]
                for d, bar in bars.iterrows():
                    day = d.date()
                    _release_and_stagger(buys, day, lambda l, b=bar: b["low"] <= l["price"], cfg, auto, sym, events)
                    for i, lvl in enumerate(buys):
                        if lvl["status"] not in ("pending", "alerted") or bar["low"] > lvl["price"]:
                            continue
                        fill_ref = min(float(bar["open"]), lvl["price"])
                        if plan.require_below_iv and iv and fill_ref >= iv:
                            done(lvl, "skipped", note=f"{day}: touched but not below IV {iv:.2f}")
                            continue
                        if not auto:
                            if lvl["status"] != "alerted":
                                msg = f"{sym} touched buy level {lvl['price']:.2f} on {day} while offline (alert only)."
                                _alert(sym, "tranche_level", msg, fill_ref)
                                events.append({"symbol": sym, "event": "backfill_alert", "day": str(day), "level": lvl["price"], "px": fill_ref})
                                done(lvl, "alerted", note=msg)
                            continue
                        held = _held(pid, sym, datetime.combine(day, dtime(23, 59), ET))
                        amount, alloc, why = _buy_amount(pid, plan, lvl, fill_ref, equity, cfg, held)
                        if why:
                            done(lvl, "skipped", note=f"{day}: {why}")
                            _alert(sym, "tranche_skipped", f"{sym} level {lvl['price']:.2f} skipped: {why}", fill_ref)
                            continue
                        try:
                            tid = _fill_backfill(pid, plan, i, "BUY", day, float(bar["open"]), lvl["price"], amount, alloc, False)
                        except ledger.LedgerError as exc:
                            done(lvl, "skipped", note=f"{day}: {exc}")
                            _alert(sym, "tranche_skipped", f"{sym} backfill skipped: {exc}", fill_ref)
                            continue
                        done(lvl, "filled", trade_id=tid, filled_at=str(day), fill_price=fill_ref)
                        _alert(sym, "tranche_filled", f"{sym} tranche {i + 1} back-filled at {fill_ref:.2f} on {day} "
                                                      f"(${amount:,.0f}; app was offline).", fill_ref)
                        events.append({"symbol": sym, "event": "backfill_buy", "day": str(day), "trade_id": tid, "level": lvl["price"], "px": fill_ref})
                    for i, lvl in enumerate(sells):
                        trig = _sell_trigger(lvl, iv)
                        if lvl["status"] not in ("pending", "alerted") or trig is None or bar["high"] < trig:
                            continue
                        held = _held(pid, sym, datetime.combine(day, dtime(23, 59), ET))
                        qty = round(held * lvl["fraction"], 4)
                        if qty <= 0:
                            continue
                        if not auto:
                            if lvl["status"] != "alerted":
                                _alert(sym, "sell_level", f"{sym} reached sell level {trig:.2f} on {day} (alert only).", trig)
                                done(lvl, "alerted")
                            continue
                        tid = _fill_backfill(pid, plan, i, "SELL", day, float(bar["open"]), trig, qty, {}, True)
                        done(lvl, "filled", trade_id=tid, filled_at=str(day), fill_price=max(trig, float(bar["open"])))
                        _alert(sym, "tranche_filled", f"{sym} sell level {trig:.2f} back-filled on {day}.", trig)
                        events.append({"symbol": sym, "event": "backfill_sell", "day": str(day), "trade_id": tid})

        # ---- 2. live price
        session_ok = (not cfg["market_hours_only"]) or in_session()
        try:
            qt = quote_fn(sym)
            px = qt.last or qt.close
        except Exception:
            qt, px = None, None
        if px:
            _release_and_stagger(buys, today, lambda l: px <= l["price"] * (1 + cfg["fill_tolerance"]), cfg, auto and session_ok,
                                 sym, events)
            for i, lvl in enumerate(buys):
                if lvl["status"] not in ("pending", "alerted"):
                    continue
                if px > lvl["price"] * (1 + cfg["alert_tolerance"]):
                    continue
                below_iv = not (plan.require_below_iv and iv and px >= iv)
                fill_now = px <= lvl["price"] * (1 + cfg["fill_tolerance"]) and below_iv
                if auto and fill_now and session_ok:
                    held = _held(pid, sym)
                    amount, alloc, why = _buy_amount(pid, plan, lvl, px, equity, cfg, held)
                    if why:
                        done(lvl, "skipped", note=why)
                        _alert(sym, "tranche_skipped", f"{sym} level {lvl['price']:.2f} skipped: {why}", px)
                        continue
                    try:
                        res = engine.trade_stock(pid, sym, "BUY", dollars=amount, quote=qt, journal={
                            "source": "auto", "tags": "auto-tranche", "entry_type": "on_touch",
                            "context": _plan_ctx(plan, i, "buy", alloc, "live price")})
                    except Exception as exc:
                        done(lvl, "skipped", note=str(exc)[:200])
                        _alert(sym, "tranche_skipped", f"{sym} auto-buy failed: {exc}", px)
                        continue
                    done(lvl, "filled", trade_id=res["trade"]["id"], filled_at=now.isoformat(),
                         fill_price=res["trade"]["price"])
                    _alert(sym, "tranche_filled", f"{sym} tranche {i + 1} auto-filled at {res['trade']['price']:.2f} "
                                                  f"(${amount:,.0f}; {alloc['basis']}).", px)
                    events.append({"symbol": sym, "event": "auto_buy", "trade_id": res["trade"]["id"]})
                elif lvl["status"] == "pending":
                    why = ("not below IV" if not below_iv else "outside regular hours" if auto and fill_now else
                           "alert only" if not auto else "near level")
                    _alert(sym, "tranche_level", f"{sym} at {px:.2f} is at/near buy level {lvl['price']:.2f} ({why}).", px)
                    done(lvl, "alerted", note=why)
                    events.append({"symbol": sym, "event": "level_alert", "why": why, "level": lvl["price"], "px": px})
            for i, lvl in enumerate(sells):
                trig = _sell_trigger(lvl, iv)
                if lvl["status"] not in ("pending", "alerted") or trig is None or px < trig:
                    continue
                held = _held(pid, sym)
                qty = round(held * lvl["fraction"], 4)
                if qty <= 0:
                    continue
                if auto and session_ok:
                    res = engine.trade_stock(pid, sym, "SELL", qty=qty, quote=qt, journal={
                        "source": "auto", "tags": "auto-sell", "context": _plan_ctx(plan, i, "sell", {}, "live price")})
                    done(lvl, "filled", trade_id=res["trade"]["id"], filled_at=now.isoformat(),
                         fill_price=res["trade"]["price"])
                    _alert(sym, "tranche_filled", f"{sym} sell level {trig:.2f} auto-filled ({qty:g} shares).", px)
                    events.append({"symbol": sym, "event": "auto_sell", "trade_id": res["trade"]["id"]})
                elif lvl["status"] == "pending":
                    _alert(sym, "sell_level", f"{sym} at {px:.2f} reached sell level {trig:.2f}"
                                              f" ({'alert only' if not auto else 'outside regular hours'}).", px)
                    done(lvl, "alerted")

        plan = s.get(store.TranchePlan, plan_id)          # re-read: ledger/engine used their own sessions
        plan.buy_levels, plan.sell_levels = buys, sells
        plan.last_checked = now
        if buys and all(l["status"] in ("filled", "skipped") for l in buys) and \
                all(l["status"] in ("filled", "skipped") for l in sells):
            plan.status = "done"
        if events:
            _log(plan, "run", events=events)
        s.commit()
    _track_timing(events)
    return events


def _track_timing(events: list[dict]) -> None:
    """Entry-timing tracker (vmi/paper/entry_timing.py): a level that alerted is a touch; a back-filled buy is an on-touch entry.
    Live auto-buys are linked by the engine (journal entry_type). Runs after the plan session closed (SQLite: one writer)."""
    from vmi.paper import entry_timing
    for e in events:
        try:
            if e["event"] in ("level_alert", "backfill_alert"):
                entry_timing.record_touch(e["symbol"], e["level"], e["px"], "plan")
            elif e["event"] == "backfill_buy":
                entry_timing.link_backdated_entry(e["trade_id"], e["level"], e["px"])
        except Exception:              # tracking must never break trading
            pass
