"""UIP automation for paper portfolios: sizing modes, tranche plans, automatic (or alert-only) tranche fills, and
backfill of levels that were hit while the app / IBKR was not running. Never sends anything to a broker.

Portfolio settings (store.Portfolio.settings, see DEFAULTS):
  sizing_mode        "watchlist" (equity ÷ stocks in the linked watchlist; default when one is linked) | "target"
                     (equity ÷ target_positions) | "manual" (manual_allocation $ per stock)
  auto_trade         True = levels fill automatically; False = alert only (owner's choice per portfolio)
  market_hours_only  live fills only in the regular US session (backfill uses regular-session daily bars)
  backfill           fill levels touched while offline, back-dated to the day they were touched
  leftover_cash_mode "first" eligible support or "split" between eligible stocks when cash is short
Per stock (store.TranchePlan): buy levels [{price, fraction}], sell levels [{price | over_iv, fraction}], intrinsic
value, require_below_iv, allocation override ($), category multiplier, auto override.

run()  one pass over every active plan: backfill since the plan's last check (completed daily bars), then live prices.
Buy levels can repeat while the allocation has room; a buy holds back its own level and every level at or above the price paid.
Sell levels still fire once. Every fill is written to the plan history and raised as an alert.

backdate()  the "Run backdater now" button: first creates / fills missing plans from the linked watchlist's supports, then
walks ONE timeline over all plans, oldest day first: sells, then buys in the order the supports were hit. A rejected buy (cash, IV, ledger, minimum order) leaves the level open and is reported.
"""
from __future__ import annotations

import math
import threading
from bisect import bisect_right, insort
from collections import defaultdict
from vmi.workspaces import WorkspaceExecutor
from dataclasses import dataclass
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
                            "backfill": True, "leftover_cash_mode": "first", "fill_tolerance": 0.0, "alert_tolerance": RULES.technical.near_level_pct,
                            "max_backfill_days": 120, "rebalance_cooldown_days": ledger.DEFAULT_REBALANCE_COOLDOWN_DAYS,
                            "tranche_cooldown_days": 3, "second_last_cooldown_days": None, "first_tranche_twice": False, "option_alerts": False, "option_alert_watchlist_id": None}
SIZING_MODES = ("watchlist", "target", "manual")
OPEN = ("pending", "alerted", "scheduled")
MIN_ORDER = 25.0
MAX_BACKDATE_DAYS = 1827  # five years in days, allowing for two leap days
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
        saved = p.settings or {}
        out = {**DEFAULTS, **saved, "target_positions": p.target_positions or RULES.portfolio.default_target_stocks}
        out["tranche_cooldown_days"] = saved.get("tranche_cooldown_days", saved.get("gap_stagger_days", 3))
    if not out["sizing_mode"]:
        out["sizing_mode"] = "watchlist" if out.get("watchlist_id") else "target"
    return out


def update_settings(pid: int, changes: dict) -> dict:
    changes = dict(changes)
    target = changes.pop("target_positions", None)
    if "gap_stagger_days" in changes:  # older clients
        changes.setdefault("tranche_cooldown_days", changes.pop("gap_stagger_days"))
    if "tranche_cooldown_days" in changes:
        days = changes["tranche_cooldown_days"]
        if type(days) is not int or not 0 <= days <= 30:
            raise PlanError("same-tranche cooldown must be a whole number from 0 to 30")
    if "rebalance_cooldown_days" in changes:
        days = changes["rebalance_cooldown_days"]
        if type(days) is not int or not 0 <= days <= 365:
            raise PlanError("rebalancing cooldown must be a whole number from 0 to 365")
    days = changes.get("second_last_cooldown_days")  # None follows the normal wait
    if days is not None and (type(days) is not int or not 0 <= days <= 30):
        raise PlanError("second-last tranche cooldown must be a whole number from 0 to 30")
    if type(changes.get("first_tranche_twice", False)) is not bool:
        raise PlanError("first-tranche limit must be true or false")
    if target is not None and (type(target) is not int or target <= 0):
        raise PlanError("target positions must be a positive whole number")
    bad = set(changes) - set(DEFAULTS)
    if bad:
        raise PlanError(f"unknown settings: {sorted(bad)}")
    if changes.get("sizing_mode") not in (None, *SIZING_MODES):
        raise PlanError(f"sizing_mode must be one of {SIZING_MODES}")
    if "leftover_cash_mode" in changes and changes["leftover_cash_mode"] not in ("first", "split"):
        raise PlanError("Leftover cash must go to the first opportunity or be split equally")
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
                # Fill state copied in from another portfolio's (or stock's) plan is not this plan's.
                if level["trade_id"] is not None:
                    trade = s.get(store.Trade, level["trade_id"])
                    if trade is None or (trade.portfolio_id, trade.symbol) != (pid, symbol):
                        level.update(status="pending", trade_id=None, filled_at=None, fill_price=None, note="")
        setattr(plan, k, v)
    plan.updated_at = datetime.now(timezone.utc)
    if before and before.get("status") == "paused" and plan.status == "active":
        plan.last_checked = plan.updated_at  # do not automatically replay the paused interval
    _log(plan, "created" if new else "updated", changes=fields, before=before)
    return plan


def get_plans(pid: int) -> list[dict]:
    from vmi.paper import engine

    full = {r["symbol"] for r in engine.summary(pid, quotes=False, settle=False)["positions"] if r.get("position_full")}
    cfg = settings(pid)
    today = datetime.now(ET).date()
    with store.session() as s:
        out = [{**store.to_dict(p), "position_full": p.symbol in full}
               for p in s.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid)
                                  .order_by(store.TranchePlan.symbol))]
        for plan in out if cfg["first_tranche_twice"] else []:
            levels = plan["buy_levels"] or []
            if levels:
                used = _BuyCooldown(levels, s.scalars(_stock_trades(pid, [plan["symbol"]])), cfg).first_used(today)
                top = max(l["price"] for l in levels)
                plan["buy_levels"] = [{**l, "used_up": True} if l["price"] == top and used >= 2 else l for l in levels]
    return out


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
    with _LOCK, store.session() as s:
        t = s.get(store.Trade, trade_id)
        if t is None or t.portfolio_id != pid or t.sec_type != "STK" or t.side != "BUY":
            return None
        plan = s.scalar(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid,
                                                        store.TranchePlan.symbol == t.symbol,
                                                        store.TranchePlan.status == "active"))
        if plan is None:
            return None
        levels = [dict(l) for l in plan.buy_levels or []]
        i = _buy_level_index(levels, t)
        if i is None:
            return None
        price = levels[i]["price"]
        if levels[i].get("filled_at") and ledger._ts(t.ts) < ledger._ts(levels[i]["filled_at"]):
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


def _default_history(symbol: str) -> pd.DataFrame:
    from vmi.data import market
    return market.history(symbol, "1y")


def _replay_history(symbol: str, days: int) -> pd.DataFrame:
    from vmi.data import market
    # Near the five-year limit, fetch extra history so the provider's 5y range
    # doesn't truncate the first requested days. The replay still clips to its own window.
    period = "10y" if days >= 5 * 365 else "5y" if days > 365 else "1y"
    return market.history(symbol, period, force=True)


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


def _invested(pid: int, symbol: str, at: datetime | None = None) -> float:
    """Cost basis of the open position."""
    with store.session() as s:
        start = s.get(store.Portfolio, pid).starting_cash
        rows = ledger._rows(s, pid)
    if at is not None:
        rows = [r for r in rows if ledger._ts(r["ts"]) <= ledger._ts(at)]
    pos = ledger.replay(start, rows)["positions"].get(symbol, {})
    return pos.get("qty", 0.0) * pos.get("avg_cost", 0.0)


def is_full(invested: float, full: float) -> bool:
    """Money invested has reached the allocation, give or take less than a minimum order."""
    return invested > 0 and full - invested < MIN_ORDER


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


def _alert(pid: int, symbol: str, kind: str, msg: str, price: float | None) -> None:
    store.add_alert(symbol, kind, msg, price, {"portfolio_id": pid})


def _buy_amount(pid: int, plan, lvl: dict, px: float, equity: float, cfg: dict, invested: float,
                *, alloc: dict | None = None, current: float | None = None) -> tuple[float, dict, str]:
    if alloc is None:
        alloc = full_allocation(pid, equity, plan, cfg)
    # `current` is today's cost basis, so a recovery fill can't overfill the position as it stands now
    have = max(invested, current or 0.0)
    if is_full(have, alloc["full"]):
        return 0.0, alloc, f"full allocation reached (${have:,.0f} of ${alloc['full']:,.0f})"
    amount = min(alloc["full"] * lvl["fraction"], alloc["full"] - have)
    return amount, alloc, "" if amount > 0 else "tranche has no allocation"


def _buy_quantity(amount: float, fill_price: float) -> float:
    """Never round a fill up past the allocation; $25 is not a minimum for a paper tranche."""
    if fill_price > 0:
        qty = math.floor(amount / fill_price * 10_000) / 10_000
        if qty > 0:
            return qty
    raise PlanError("Remaining allocation is too small for 0.0001 share")


@dataclass(frozen=True)
class _BuyOrder:
    # Priority: day, historical before live, then the support hit order (symbol breaks ties).
    priority: tuple
    amount: float
    price: float
    historical_time: datetime | None = None


def _check_rebalance(pid: int, symbol: str, when: datetime) -> None:
    with store.session() as s:
        if blocked := ledger.rebalance_buy_block(s, s.get(store.Portfolio, pid), symbol, when):
            raise PlanError(blocked)


def _execute_buys(pid: int, mode: str, streams: dict, on_error: Callable) -> None:
    """Merge buy opportunities, one pending support per stock. Send back its safe spending limit.

    Full tranches follow the existing hit order. At the first shortfall, split across the other
    eligible stocks in that session/pass, redistributing dollars a stock cannot use.
    """
    pending: dict = {}

    def advance(key, amount=None):
        try:
            pending[key] = streams[key].send(amount)
        except StopIteration:
            pending.pop(key, None)
        except Exception as exc:
            pending.pop(key, None)
            on_error(key, exc)

    def available(order):
        with store.session() as s:
            return ledger.buy_cash_budget(s, s.get(store.Portfolio, pid), order.historical_time)

    for key in streams:
        advance(key)
    while pending:
        key, first = min(pending.items(), key=lambda entry: entry[1].priority)
        cash = available(first)
        if mode != "split" or cash >= first.amount or cash < first.price / 10_000:
            advance(key, min(cash, first.amount))
            continue
        batch = sorted(((k, order) for k, order in pending.items() if order.priority[:2] == first.priority[:2]),
                       key=lambda entry: entry[1].priority)
        caps = {k: min(order.amount, cash if k == key else available(order)) for k, order in batch}
        allocations, remaining = {}, cash
        # Allocate the capped opportunities first, then split what remains evenly.
        eligible = sorted(((k, order) for k, order in batch if caps[k] >= order.price / 10_000),
                          key=lambda entry: caps[entry[0]])
        for n, (k, _) in enumerate(eligible):
            allocations[k] = min(caps[k], remaining / (len(eligible) - n))
            remaining -= allocations[k]
        for k, order in batch:
            amount = allocations.get(k, 0.0)
            advance(k, min(amount, available(order)) if amount > 0 else 0.0)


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
                   amount_or_qty: float, alloc: dict, is_qty: bool, *,
                   execution: tuple[fills.Fill, datetime, bool, float] | None = None) -> int:
    """Back-dated fill through the ledger at the level (or the open if it gapped through), plus normal slippage."""
    f, when, gap, debuff = execution or _backfill_execution(plan.symbol, side, bar_day, open_px, trigger)
    ref = f.mid
    qty = amount_or_qty if is_qty else _buy_quantity(amount_or_qty, f.price)
    note = (f"auto-backfill: {'gapped through' if gap else 'touched'} {trigger:.2f} on {bar_day} while offline "
            f"(daily bar; intraday time unknown, {'open' if gap else 'level'} used, filled {debuff:.2f}/share worse for realism)")
    ctx = _plan_ctx(plan, idx, "buy" if side == "BUY" else "sell", alloc, "backfill",
                    {"bar_day": str(bar_day), "gap": gap, "fill": f.to_dict()})
    res = ledger.add_trade(pid, {"symbol": plan.symbol, "side": side, "qty": qty, "price": f.price, "mid": ref,
                                 "ts": when.isoformat(), "note": note, "context": ctx, "kind": "fill"},
                           reason=f"auto-backfill {plan.symbol} level {idx + 1}", match_plan=False,
                           protect_cash_reserves=(side == "BUY"), respect_rebalance=True)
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
        for one, plan_ids in _active_plan_groups(pid).items():
            cfg = settings(one)
            equity = _equity(one)
            streams = {plan_id: _run_plan(plan_id, engine, quote_fn, history_fn, in_session, now, cfg, equity, events)
                       for plan_id in plan_ids}

            def report_error(plan_id, exc):
                events.append({"plan_id": plan_id, "event": "error", "error": f"{type(exc).__name__}: {exc}"[:300]})

            _execute_buys(one, cfg["leftover_cash_mode"], streams, report_error)
    return events


def _runnable_plans():
    # Older versions marked buy plans done once each support filled. Their buy levels can repeat now.
    return select(store.TranchePlan).where(store.TranchePlan.status.in_(("active", "done")))


def _active_plan_groups(pid: int | None) -> dict[int, list[int]]:
    groups = defaultdict(list)
    with store.session() as s:
        q = _runnable_plans()
        if pid is not None:
            q = q.where(store.TranchePlan.portfolio_id == pid)
        for plan in s.scalars(q.order_by(store.TranchePlan.portfolio_id, store.TranchePlan.symbol)):
            if plan.status == "active" or plan.buy_levels:
                groups[plan.portfolio_id].append(plan.id)
    return groups


# --------------------------------------------------------------------------------------------- backdater
def backdate(pid: int | None, days: int, *, mode: str = "full", history_fn: Callable | None = None,
             now: datetime | None = None) -> dict:
    """Full: original explicit replay. Additive: auto buys only. Update: additive since the last scan."""
    if mode not in ("full", "additive", "update") or (mode == "update" and pid is None):
        raise PlanError("invalid backdater mode")
    days = max(1, min(MAX_BACKDATE_DAYS, int(days)))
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
                if (today - start).days > MAX_BACKDATE_DAYS:
                    start = today - timedelta(days=MAX_BACKDATE_DAYS)
                    out["warnings"].append(f"Checkpoint predates the supported window; checked at most {MAX_BACKDATE_DAYS} days.")
            out.update(start=str(start), days=max(0, (today - start).days), previous_checkpoint=checkpoint)
            if start >= today:
                out["warnings"].append("No new completed daily bars since the last scan. Use Add missed buys to rescan a date range.")
                continue
            errors_before = len(out["events"])
            checked_before = out["plans_checked"]
            window_days = (today - start).days
            load_history = history_fn or (lambda symbol: _replay_history(symbol, window_days))
            complete = _backdate_portfolio(one, start, load_history, now, out, mode=mode)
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


def _match_trades(plan: store.TranchePlan, trades: list[store.Trade]) -> None:
    """Show the most recent matching ledger buy on each level; status does not gate repeat buys."""
    levels = [dict(l) for l in plan.buy_levels or []]
    matched = set()
    for trade in sorted(trades, key=lambda t: (ledger._ts(t.ts), t.id), reverse=True):
        if trade.side != "BUY" or (trade.kind or "fill") != "fill":
            continue
        i = _buy_level_index(levels, trade)
        if i is None or i in matched:
            continue
        matched.add(i)
        level = levels[i]
        if level.get("trade_id") != trade.id:
            level.update(status="filled", trade_id=trade.id, filled_at=ledger._ts(trade.ts), fill_price=trade.price,
                         note=f"matched to {trade.source} order #{trade.id}")
            level.pop("fill_after", None)
    if levels != plan.buy_levels:
        plan.buy_levels = levels


class _BackdateHoldings:
    """Index ledger quantities per symbol; the ledger still validates every proposed fill."""

    def __init__(self, pid: int):
        self.pid = pid
        self._timelines: dict[str, tuple[list[str], list[float], list[float]]] = {}

    def invalidate(self, symbol: str) -> None:
        self._timelines.pop(symbol, None)

    def _timeline(self, symbol: str) -> tuple[list[str], list[float], list[float]]:
        if symbol not in self._timelines:
            t = store.Trade
            with store.session() as s:
                rows = [(ledger._ts(ts), tid, side, qty, price) for ts, tid, side, qty, price in s.execute(
                    select(t.ts, t.id, t.side, t.qty, t.price).where(t.portfolio_id == self.pid, t.key == symbol))]
            dates, quantities, costs, qty, avg = [], [0.0], [0.0], 0.0, 0.0
            for ts, _, side, size, price in sorted(rows):
                side = side.upper()
                if side in ("BUY", "SELL") and size > 0:
                    qty, avg, _ = ledger.step(qty, avg, 0.0, side, size, price, 1)
                    dates.append(ts)
                    quantities.append(qty)
                    costs.append(qty * avg)
            self._timelines[symbol] = dates, quantities, costs
        return self._timelines[symbol]

    def at(self, symbol: str, cutoff: str) -> float:
        dates, quantities, _ = self._timeline(symbol)
        return quantities[bisect_right(dates, cutoff)]

    def cost(self, symbol: str, cutoff: str) -> float:
        dates, _, costs = self._timeline(symbol)
        return costs[bisect_right(dates, cutoff)]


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


def _future_deposits(pid: int):
    rows = sorted((ledger._ts(d["ts"]), d["amount"]) for d in ledger.deposits(pid))
    stamps, totals = [], [0.0]
    for stamp, amount in rows:
        stamps.append(stamp)
        totals.append(totals[-1] + amount)
    return lambda cutoff: totals[-1] - totals[bisect_right(stamps, ledger._ts(cutoff))]


def _backdate_portfolio(pid: int, start: date, history_fn: Callable, now: datetime, out: dict, *, mode: str) -> bool:
    from vmi.paper import engine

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
    with store.session() as s:
        plans = [p for p in s.scalars(_runnable_plans().where(store.TranchePlan.portfolio_id == pid)
                                     .order_by(store.TranchePlan.symbol)) if p.status == "active" or p.buy_levels]
        if mode != "full":
            plans = [p for p in plans if p.buy_levels and (cfg["auto_trade"] if p.auto is None else p.auto)]
        if not plans:
            out["warnings"].append("no active plans: nothing was checked" if mode == "full" else "No active automatic plans with buy levels to check.")
            return True
        if recovery:
            portfolio = s.get(store.Portfolio, pid)
            if portfolio.cash - engine.reserved_cash(portfolio) <= ledger.EPS:
                out["warnings"].append("No free cash to add buys. No prices were fetched and the checkpoint was left unchanged.")
                return True
            snapshot = _portfolio_summary(pid, settle=False)  # recovery must not settle unrelated options
            equity = snapshot["equity"]
            positions = {p["symbol"]: p for p in snapshot["positions"] if p["sec_type"] == "STK"}
        else:
            equity = _equity(pid)
            positions = {}
        # Match existing buys once, before deciding which symbols need a price history.
        matchable = [p.symbol for p in plans if p.buy_levels]
        trades_by_symbol: dict[str, list[store.Trade]] = defaultdict(list)
        if matchable:
            for t in s.scalars(_stock_trades(pid, matchable)):
                trades_by_symbol[t.symbol].append(t)
        for plan in plans:
            out["plans_checked"] += 1
            buys, sells = plan.buy_levels or [], plan.sell_levels or []
            if not buys and not sells:
                _reason(out, plan.symbol, "plan has no levels (no supports in the watchlist, or none set)")
                continue
            if plan.symbol in trades_by_symbol:
                _match_trades(plan, trades_by_symbol[plan.symbol])
                buys = plan.buy_levels
            if not buys and (mode != "full" or not any(l["status"] in OPEN for l in sells)):
                continue
            buys = [dict(l) for l in buys]
            _clear_legacy_schedules(buys)
            plan.buy_levels = buys
            if buys and plan.status == "done":
                plan.status = "active"
            states.append({"id": plan.id, "plan": plan, "sym": plan.symbol, "buys": buys,
                           "cooldown": _BuyCooldown(buys, trades_by_symbol[plan.symbol], cfg),
                           "sells": [dict(l) for l in sells], "bars": {}, "fills": 0, "allocations": {}})
        s.commit()

    future_deposits = _future_deposits(pid)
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
                                 execution=execution)
        except ledger.LedgerError:  # rejected by the dry run; no new trade to index
            raise
        except Exception:
            holdings.invalidate(sym)  # a trade may have committed before a later write failed
            raise
        holdings.invalidate(sym)
        if side == "SELL" or not level.get("filled_at") or str(level["filled_at"])[:10] <= str(day):
            level.update(status="filled", trade_id=tid, filled_at=str(day), fill_price=ref)
        ev = {"symbol": sym, "event": f"backfill_{side.lower()}", "day": str(day), "trade_id": tid, "level": trigger, "px": ref}
        _save_levels(st, ev)
        st["fills"] += 1
        out["events"].append(ev)
        _alert(pid, sym, "tranche_filled", f"{sym} {side.lower()} level {trigger:.2f} back-filled at {ref:.2f} on {day}.", ref)

    def error(st, exc) -> None:
        msg = f"{type(exc).__name__}: {exc}"[:300]
        _reason(out, st["sym"], msg)
        out["events"].append({"symbol": st["sym"], "plan_id": st["id"], "event": "error", "error": msg})

    def buy_hits(st, bar, day, end_of_day):
        hits = [i for i, lvl in enumerate(st["buys"]) if bar.low <= lvl["price"]]
        for i in hits:
            op = float(bar.open)
            gap = op <= st["buys"][i]["price"]
            lvl, plan, sym = st["buys"][i], st["plan"], st["sym"]
            if st["cooldown"].blocks(lvl["price"], day):
                _reason(out, sym, f"level {lvl['price']:.2f}: same-tranche cooldown")
                continue
            ref = min(float(bar.open), lvl["price"])
            iv = plan.intrinsic_value
            try:
                execution = _backfill_execution(sym, "BUY", day, float(bar.open), lvl["price"])
                when = ledger._ts(execution[1])
                current, sizing_price = None, ref
                invested = holdings.cost(sym, end_of_day)
                if recovery:
                    sizing_price = execution[0].price
                    invested = max(invested, holdings.cost(sym, when))
                    current = holdings.cost(sym, now_ts)
                if plan.require_below_iv and iv and sizing_price >= iv:
                    _reason(out, sym, f"level {lvl['price']:.2f}: not below IV {iv:.2f}")
                    continue
                later = future_deposits(when)
                sizing_equity = max(0.0, equity - later)
                if later not in st["allocations"]:
                    st["allocations"][later] = full_allocation(pid, sizing_equity, plan, cfg)
                amount, alloc, why = _buy_amount(pid, plan, lvl, sizing_price, sizing_equity, cfg, invested,
                                                 alloc=st["allocations"][later], current=current)
                if why:
                    _reason(out, sym, f"level {lvl['price']:.2f}: {why}")
                    continue
                _check_rebalance(pid, sym, execution[1])
                priority = (day, False, not gap, 0.0 if gap else (op - lvl["price"]) / op, sym, -lvl["price"])
                amount = yield _BuyOrder(priority, amount, execution[0].price, execution[1])
                if amount <= 0:
                    _reason(out, sym, f"level {lvl['price']:.2f}: no cash available for this fill")
                    continue
                fill(st, i, "BUY", day, bar, lvl["price"], amount, alloc, lvl, execution)
                st["cooldown"].record(lvl["price"], day, execution[0].mid)
                if gap and day == st["first_day"]:
                    out["filled_at_window_open"] += 1
            except PlanError as exc:
                _reason(out, sym, f"level {lvl['price']:.2f}: {exc}")
            except ledger.LedgerError as exc:
                what = "no cash" if "cash goes negative" in str(exc) else f"ledger rejected: {exc}"[:200]
                _reason(out, sym, f"level {lvl['price']:.2f}: {what}")
            except Exception as exc:
                error(st, exc)

    by_symbol = {st["sym"]: st for st in states}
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
                        if holdings.at(st["sym"], end_of_day) <= 1e-6:
                            st["cooldown"].exit(datetime.combine(day, dtime(23, 58), ET))
                except ledger.LedgerError as exc:
                    _reason(out, st["sym"], f"{day}: sell {trig:.2f} rejected: {exc}"[:250])
                except Exception as exc:
                    error(st, exc)
        streams = {st["sym"]: buy_hits(st, bar, day, end_of_day) for st, bar in today_states}
        _execute_buys(pid, cfg["leftover_cash_mode"], streams, lambda sym, exc: error(by_symbol[sym], exc))

    for st in states:
        if not st["bars"]:
            continue
        if not st["fills"] and st["sym"] not in out["reasons"]:
            levels = [l["price"] for l in st["buys"]]
            if levels:
                low = min(float(b.low) for b in st["bars"].values())
                _reason(out, st["sym"], f"no buy level touched (lowest price {low:.2f}, highest level {max(levels):.2f})")
    if states and mode == "full":
        with store.session() as s:
            for st in states:
                if st["bars"]:
                    s.get(store.TranchePlan, st["id"]).last_checked = now
            s.commit()

    return complete


def _buy_level_index(levels: list[dict], trade: store.Trade) -> int | None:
    linked = next((i for i, lvl in enumerate(levels) if lvl.get("trade_id") == trade.id), None)
    if linked is not None:
        return linked
    ctx = (trade.context or {}).get("plan") or {}
    if ctx.get("side") == "buy":
        try:
            price = ctx["levels"][ctx["level"]]["price"]
            return next((i for i, lvl in enumerate(levels) if lvl["price"] == price), None)
        except (KeyError, IndexError, TypeError):
            pass
    return _nearest_buy_level(levels, (trade.mid or trade.price) * (1 - 1e-9))


def _nearest_buy_level(levels: list[dict], price: float) -> int | None:
    return min((i for i, lvl in enumerate(levels) if lvl["price"] >= price),
               key=lambda i: levels[i]["price"], default=None)


class _BuyCooldown:
    def __init__(self, levels: list[dict], trades, cfg: dict):
        self.days = cfg["tranche_cooldown_days"]
        prices = sorted(l["price"] for l in levels)
        self.prices = prices
        self.second_last = prices[1] if len(prices) > 1 else None  # tranches fill from the highest price down
        late = cfg["second_last_cooldown_days"]
        self.late_days = self.days if late is None else late
        self.by_price: dict[float, set[date]] = defaultdict(set)
        self.paid: list[tuple[date, float]] = []
        self.capped = cfg["first_tranche_twice"]
        self.first_buys: list[str] = []  # first-tranche buy times
        self.exits: list[str] = []       # times the position went flat, sorted
        held = 0.0
        for trade in sorted(trades, key=lambda t: (ledger._ts(t.ts), t.id)):
            before, held = held, held + (trade.qty if trade.side == "BUY" else -trade.qty)
            if before > 1e-6 and held <= 1e-6:
                self.exits.append(ledger._ts(trade.ts))
            if trade.side == "BUY" and (trade.kind or "fill") == "fill":
                idx = _buy_level_index(levels, trade)
                day = datetime.fromisoformat(ledger._ts(trade.ts)).astimezone(ET).date()
                self.record(levels[idx]["price"] if idx is not None else None, day, trade.mid or trade.price,
                            ledger._ts(trade.ts))

    def exit(self, when: datetime) -> None:
        insort(self.exits, ledger._ts(when))

    def first_used(self, day: date) -> int:
        """First-tranche buys in the position that is open on `day`."""
        position = bisect_right(self.exits, ledger._ts(datetime.combine(day, dtime(23, 59), ET)))
        return sum(bisect_right(self.exits, t) == position for t in self.first_buys)

    def record(self, level: float | None, day: date, paid: float, when: str | None = None) -> None:
        if self.prices and level == self.prices[-1]:
            self.first_buys.append(when or ledger._ts(datetime.combine(day, dtime(23, 59), ET)))
        if level is not None:
            self.by_price[level].add(day)
        self.paid.append((day, paid))

    def blocks(self, price: float, day: date) -> bool:
        from numpy import busday_count

        if self.capped and price == self.prices[-1] and self.first_used(day) >= 2:
            return True
        # Also protect later fills during recovery: inserting an order cannot violate their wait.
        # Daily bars know only one touch per level/session, even with a zero-day cooldown.
        days = self.late_days if price == self.second_last else self.days
        # Levels a gap passed but never bought are owed: they come first, highest first, before any repeat.
        lowest = min((paid for _, paid in self.paid), default=None)
        if lowest is not None and lowest <= price * (1 + 1e-6):
            owed = [p for p in self.prices if lowest <= p * (1 + 1e-6) and not self.by_price.get(p)]
            if owed and price != max(owed):
                return True
        # One tranche per wait: a buy made at or below this level (a gap) holds it back too.
        reached = {d for d, paid in self.paid if paid <= price * (1 + 1e-6)}
        return any(other == day or (abs((other - day).days) <= 2 * days + 2
                                     and busday_count(min(other, day), max(other, day)) < days)
                   for other in self.by_price[price] | reached)


def _stock_trades(pid, symbols):
    return select(store.Trade).where(store.Trade.portfolio_id == pid, store.Trade.sec_type == "STK",
                                    store.Trade.symbol.in_(symbols))


def _clear_legacy_schedules(levels: list[dict]) -> None:
    for level in levels:
        if level["status"] == "scheduled":
            level.update(status="pending", note="")
            level.pop("fill_after", None)


def buy_manual_tranche(pid: int, symbol: str, multiplier: float, note: str, fees: float, journal: dict) -> dict:
    """Size a one-click paper tranche; use the matching plan level's cooldown and allocation when defined."""
    from vmi.paper import engine

    sym = symbol.strip().upper()
    with _LOCK:
        now = datetime.now(timezone.utc)
        q = engine._stock_quote(sym)
        px = q.mid or q.last or q.close
        with store.session() as s:
            plan = s.scalar(_runnable_plans().where(store.TranchePlan.portfolio_id == pid, store.TranchePlan.symbol == sym))
            levels = (plan.buy_levels or []) if plan else []
            idx = _nearest_buy_level(levels, px)
            if idx is not None:
                cfg = settings(pid)
                level = levels[idx]
                cooldown = _BuyCooldown(levels, s.scalars(_stock_trades(pid, [sym])), cfg)
                if cooldown.blocks(level["price"], now.astimezone(ET).date()):
                    raise PlanError(f"Buy level ${level['price']:g} is on its same-tranche cooldown" if not (
                        cooldown.capped and level["price"] == cooldown.prices[-1]
                        and cooldown.first_used(now.astimezone(ET).date()) >= 2) else
                        f"Buy level ${level['price']:g} has been used 2 of 2 times")
                dollars, alloc, why = _buy_amount(pid, plan, level, px, _equity(pid), cfg, _invested(pid, sym))
                if why:
                    raise PlanError(why)
                journal = {**journal, "context": _plan_ctx(plan, idx, "buy", alloc, "manual tranche")}
            else:
                if is_full(_invested(pid, sym), full_allocation(pid, _equity(pid), plan, settings(pid))["full"]):
                    raise PlanError("full allocation reached")
                sizing = engine.size_for(pid, sym, multiplier, price=px)
                if sizing["remaining_value"] <= 0:
                    raise PlanError(sizing["warning"] or "full allocation reached")
                dollars = min(sizing["tranche_value"], sizing["remaining_value"])
        qty = _buy_quantity(dollars, fills.stock_fill("BUY", q).price)
        result = engine.trade_stock(pid, sym, "BUY", qty=qty, note=note, quote=q, fees=fees, journal=journal, ts=now)
        if idx is not None:
            match_manual_fill(pid, result["trade"]["id"])
        return result


def _run_plan(plan_id, engine, quote_fn, history_fn, in_session, now, cfg, equity, all_events):
    events: list[dict] = []
    with store.session() as s:
        plan = s.get(store.TranchePlan, plan_id)
        pid, sym = plan.portfolio_id, plan.symbol
        auto = cfg["auto_trade"] if plan.auto is None else plan.auto
        buys, sells = [dict(l) for l in plan.buy_levels or []], [dict(l) for l in plan.sell_levels or []]
        iv = plan.intrinsic_value
        _clear_legacy_schedules(buys)
        cooldown = _BuyCooldown(buys, s.scalars(_stock_trades(pid, [sym])) if buys else (), cfg)
        s.expunge(plan)
        s.rollback()  # do not hold a connection while this plan waits for its buy budget

        def emit(event):
            events.append(event)
            all_events.append(event)

        def done(lvl, status, **kw):
            lvl.update(status=status, **kw)

        def skipped(lvl, why, px):
            if lvl.get("note") != why:
                _alert(pid, sym, "tranche_skipped", f"{sym} buy level {lvl['price']:.2f}: {why}", px)
                lvl.update(note=why)

        # ---- 1. backfill: completed regular-session daily bars since the last check
        last = plan.last_checked or plan.created_at or now
        last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
        start = max(last.astimezone(ET).date(), (now - timedelta(days=cfg["max_backfill_days"])).astimezone(ET).date())
        today = now.astimezone(ET).date()
        if cfg["backfill"] and start < today:
            future_deposits = _future_deposits(pid)
            try:
                bars = history_fn(sym)
            except Exception:
                bars = None
            if bars is not None and not bars.empty:
                bars = bars.copy()
                bars.index = pd.to_datetime(bars.index).tz_localize(None).normalize()
                bars = bars[(bars.index.date >= start) & (bars.index.date < today)]
                for d, bar in bars.sort_index().iterrows():
                    day = d.date()
                    for i, lvl in enumerate(buys):
                        if bar["low"] > lvl["price"] or cooldown.blocks(lvl["price"], day):
                            continue
                        day_end = datetime.combine(day, dtime(23, 59), ET)
                        if is_full(_invested(pid, sym, day_end), full_allocation(pid, equity, plan, cfg)["full"]):
                            continue  # not written to the level: a later sell reopens it
                        fill_ref = min(float(bar["open"]), lvl["price"])
                        if plan.require_below_iv and iv and fill_ref >= iv:
                            done(lvl, "skipped", note=f"{day}: touched but not below IV {iv:.2f}")
                            continue
                        if not auto:
                            if lvl["status"] == "pending":
                                msg = f"{sym} touched buy level {lvl['price']:.2f} on {day} while offline (alert only)."
                                _alert(pid, sym, "tranche_level", msg, fill_ref)
                                emit({"symbol": sym, "event": "backfill_alert", "day": str(day), "level": lvl["price"], "px": fill_ref})
                                done(lvl, "alerted", note=msg)
                            continue
                        execution = _backfill_execution(sym, "BUY", day, float(bar["open"]), lvl["price"])
                        historical_equity = max(0.0, equity - future_deposits(ledger._ts(execution[1])))
                        amount, alloc, why = _buy_amount(pid, plan, lvl, fill_ref, historical_equity, cfg, _invested(pid, sym, day_end))
                        if why:
                            skipped(lvl, why, fill_ref)
                            continue
                        try:
                            _check_rebalance(pid, sym, execution[1])
                            op = float(bar["open"])
                            gap = op <= lvl["price"]
                            priority = (day, False, not gap, 0.0 if gap else (op - lvl["price"]) / op, sym, -lvl["price"])
                            amount = yield _BuyOrder(priority, amount, execution[0].price, execution[1])
                            if amount <= 0:
                                raise PlanError("no cash available for this fill")
                            tid = _fill_backfill(pid, plan, i, "BUY", day, op, lvl["price"], amount, alloc, False,
                                                 execution=execution)
                        except (ledger.LedgerError, PlanError) as exc:
                            skipped(lvl, str(exc), fill_ref)
                            continue
                        cooldown.record(lvl["price"], day, fill_ref)
                        done(lvl, "filled", trade_id=tid, filled_at=str(day), fill_price=fill_ref)
                        _alert(pid, sym, "tranche_filled", f"{sym} tranche {i + 1} back-filled at {fill_ref:.2f} on {day} "
                                                      f"(${amount:,.0f}; app was offline).", fill_ref)
                        emit({"symbol": sym, "event": "backfill_buy", "day": str(day), "trade_id": tid, "level": lvl["price"], "px": fill_ref})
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
                                _alert(pid, sym, "sell_level", f"{sym} reached sell level {trig:.2f} on {day} (alert only).", trig)
                                done(lvl, "alerted")
                            continue
                        tid = _fill_backfill(pid, plan, i, "SELL", day, float(bar["open"]), trig, qty, {}, True)
                        done(lvl, "filled", trade_id=tid, filled_at=str(day), fill_price=max(trig, float(bar["open"])))
                        _alert(pid, sym, "tranche_filled", f"{sym} sell level {trig:.2f} back-filled on {day}.", trig)
                        if held - qty <= 1e-6:
                            cooldown.exit(datetime.combine(day, dtime(23, 59, 30), ET))
                        emit({"symbol": sym, "event": "backfill_sell", "day": str(day), "trade_id": tid})

        # ---- 2. live price
        session_ok = (not cfg["market_hours_only"]) or in_session()
        try:
            qt = quote_fn(sym)
            px = qt.last or qt.close
        except Exception:
            qt, px = None, None
        if px:
            for i, lvl in enumerate(buys):
                if cooldown.blocks(lvl["price"], today):
                    continue
                if px > lvl["price"] * (1 + cfg["alert_tolerance"]):
                    continue
                if is_full(_invested(pid, sym), full_allocation(pid, equity, plan, cfg)["full"]):
                    continue
                below_iv = not (plan.require_below_iv and iv and px >= iv)
                fill_now = px <= lvl["price"] * (1 + cfg["fill_tolerance"]) and below_iv
                if auto and fill_now and session_ok:
                    amount, alloc, why = _buy_amount(pid, plan, lvl, px, equity, cfg, _invested(pid, sym))
                    if why:
                        skipped(lvl, why, px)
                        continue
                    try:
                        _check_rebalance(pid, sym, now)
                        price = fills.stock_fill("BUY", qt).price
                        amount = yield _BuyOrder((today, True, sym, -lvl["price"]), amount, price)
                        if amount <= 0:
                            raise PlanError("no cash available for this fill")
                        qty = _buy_quantity(amount, price)
                        res = engine.trade_stock(pid, sym, "BUY", qty=qty, quote=qt, ts=now, journal={
                            "source": "auto", "tags": "auto-tranche", "entry_type": "on_touch",
                            "context": _plan_ctx(plan, i, "buy", alloc, "live price")})
                    except Exception as exc:
                        skipped(lvl, str(exc)[:200], px)
                        continue
                    cooldown.record(lvl["price"], today, px)
                    done(lvl, "filled", trade_id=res["trade"]["id"], filled_at=now.isoformat(),
                         fill_price=res["trade"]["price"], note="")
                    _alert(pid, sym, "tranche_filled", f"{sym} tranche {i + 1} auto-filled at {res['trade']['price']:.2f} "
                                                  f"(${amount:,.0f}; {alloc['basis']}).", px)
                    emit({"symbol": sym, "event": "auto_buy", "trade_id": res["trade"]["id"]})
                elif lvl["status"] == "pending":
                    why = ("not below IV" if not below_iv else "outside regular hours" if auto and fill_now else
                           "alert only" if not auto else "near level")
                    _alert(pid, sym, "tranche_level", f"{sym} at {px:.2f} is at/near buy level {lvl['price']:.2f} ({why}).", px)
                    done(lvl, "alerted", note=why)
                    emit({"symbol": sym, "event": "level_alert", "why": why, "level": lvl["price"], "px": px})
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
                    _alert(pid, sym, "tranche_filled", f"{sym} sell level {trig:.2f} auto-filled ({qty:g} shares).", px)
                    emit({"symbol": sym, "event": "auto_sell", "trade_id": res["trade"]["id"]})
                elif lvl["status"] == "pending":
                    _alert(pid, sym, "sell_level", f"{sym} at {px:.2f} reached sell level {trig:.2f}"
                                              f" ({'alert only' if not auto else 'outside regular hours'}).", px)
                    done(lvl, "alerted")

        plan = s.get(store.TranchePlan, plan_id)          # re-read: ledger/engine used their own sessions
        if buys and plan.status == "done":
            plan.status = "active"
        plan.buy_levels, plan.sell_levels = buys, sells
        plan.last_checked = now
        if events:
            _log(plan, "run", events=events)
        s.commit()
    _track_timing(events)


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
