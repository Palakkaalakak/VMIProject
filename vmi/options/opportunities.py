"""Portfolio-aware, review-only options opportunities. This module never submits an order."""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime, time as clock, timezone

from sqlalchemy import select

from vmi import store
from vmi.config import get_settings
from vmi.data import market
from vmi.data.market_hours import ET, REGULAR, session_now
from vmi.options import chain
from vmi.paper import autotrade, engine
from vmi.rules import RULES
from vmi.watchlist.metrics import compact_cached
from vmi.workspaces import WorkspaceExecutor, workspace

_INDEX = {"SPY", "QQQ", "DIA", "IWM", "VOO", "IVV", "VTI"}
_LOCK = threading.RLock()
_JOBS: dict = {}
_POOL = WorkspaceExecutor(max_workers=2, thread_name_prefix="options-scan")
_TICKERS = WorkspaceExecutor(max_workers=4, thread_name_prefix="options-ticker")
_KIND = "option_opportunity"


def _positive(value):
    return isinstance(value, (float, int)) and math.isfinite(value) and value > 0


def screen(snapshot: dict, ctx: dict, kinds: set[str]) -> list[dict]:
    """Score actually quoted, standard contracts conservatively using the bid, not the mid."""
    spot, dte = ctx["spot"], snapshot["dte"]
    picks = []
    if not 30 <= dte <= 45 or not _positive(spot):
        return picks
    for row in snapshot["rows"]:
        bid, ask, strike = (row.get(k) for k in ("bid", "ask", "strike"))
        if not row.get("signal_fresh") or not all(map(_positive, (bid, ask, strike))) or ask < bid:
            continue
        if (ask - bid) / ((ask + bid) / 2) > 0.10:
            continue
        delta, support = row.get("delta"), None
        if row["right"] == "P" and "CSP" in kinds:
            support = next((b for b in ctx["targets"] if b * .97 <= strike <= b), None)
            if support is None or not -0.30 <= (delta or 0) < 0 or not .87 * spot <= strike < spot:
                continue
            count = int(ctx["put_room"] // (100 * strike))
            monthly, threshold, strategy = bid / strike * 30 / dte, .02, "CSP"
        elif row["right"] == "C" and "CC" in kinds:
            if strike < ctx["call_floor"] or not .35 <= (delta or 0) <= .45:
                continue
            count = int(ctx["shares"] // 100)
            monthly, threshold, strategy = bid / spot * 30 / dte, .015 if ctx["index"] else .02, "CC"
        else:
            continue
        if count > 0 and monthly >= threshold:
            picks.append({**row, "strategy": strategy, "target_level": support, "spot": spot, "dte": dte,
                          "monthly_yield": monthly, "max_contracts": count, "watchlists": ctx["watchlists"],
                          "source": snapshot.get("source")})
    return picks


def _validate(db, pid, wid):
    if not db.get(store.Portfolio, pid):
        raise ValueError("Portfolio not found")
    if wid is not None and not db.get(store.Watchlist, wid):
        raise ValueError("Watchlist not found")


def _scope(pid, wid, symbol=None):
    with store.session() as db:
        _validate(db, pid, wid)
        q = (select(store.WatchItem, store.Watchlist.name).join(store.Watchlist)
             .where(store.WatchItem.stage != "review").order_by(store.WatchItem.watchlist_id))
        if wid is not None:
            q = q.where(store.WatchItem.watchlist_id == wid)
        if symbol:
            q = q.where(store.WatchItem.symbol == symbol)
        items = {}
        for item, name in db.execute(q):
            v = items.setdefault(item.symbol, {"levels": set(), "ivs": [], "watchlists": []})
            v["levels"].update(b for b in (item.supports or []) if _positive(b))
            if _positive(item.intrinsic_value):
                v["ivs"].append(item.intrinsic_value)
            v["watchlists"].append(name)
        if symbol:
            items.setdefault(symbol, {"levels": set(), "ivs": [], "watchlists": []})
        plans = {p.symbol: p for p in db.scalars(select(store.TranchePlan).where(store.TranchePlan.portfolio_id == pid))}
        for sym, item in items.items():
            item["plan"] = p = plans.get(sym)
            if p is not None and p.buy_levels:
                item["levels"] = {b["price"] for b in p.buy_levels if _positive(b.get("price"))}
            if p is not None and _positive(p.intrinsic_value):
                item["ivs"] = [p.intrinsic_value]
        return items


def _ticker(symbol, item, portfolio, cfg, contract=None):
    positions = [p for p in portfolio["positions"] if p["symbol"] == symbol]
    stock = next((p for p in positions if p["sec_type"] == "STK"), {})
    calls = sum(-p["qty"] for p in positions if p["right"] == "C" and p["qty"] < 0)
    puts = sum(-p["qty"] * p["strike"] * 100 for p in positions if p["right"] == "P" and p["qty"] < 0)
    shares = stock.get("qty", 0) - calls * 100
    full = autotrade.full_allocation(portfolio["id"], portfolio["equity"], item["plan"], cfg)["full"]
    budget = full - puts
    if shares < 100 and (budget <= 0 or portfolio["free_cash"] <= 0 or not item["levels"]):
        return [], "No available covered shares or put allocation at a saved buy level."
    spot = market.last_price(symbol)
    if not _positive(spot):
        return [], "No usable underlying price."
    iv = min(item["ivs"], default=None)
    targets = sorted((b for b in item["levels"] if .90 * spot <= b <= .95 * spot and b <= (iv or math.inf)), reverse=True)
    room = min(budget - stock.get("qty", 0) * spot, portfolio["free_cash"])
    kinds = set()
    if targets and room >= min(targets) * .97 * 100:
        kinds.add("CSP")
    if shares >= 100:
        kinds.add("CC")
    if contract:
        kinds &= {contract["strategy"]}
    if not kinds:
        return [], "No target 5–10% below spot with enough cash and allocation, or no uncovered shares."

    index = symbol in _INDEX
    if not index:
        facts = compact_cached(symbol)
        if not (facts.get("great_business") and facts.get("moat_reviewed")):
            return [], "Business quality and a reviewed moat are required."
        growth = facts.get("growth")
        if growth is None or growth >= RULES.growth.growth_stock_threshold:
            kinds.discard("CC")
    if not kinds:
        return [], "Growth is high or unknown; covered calls may give away too much upside."
    close = market.history(symbol, period="3mo").get("close")
    if close is None or len(close := close.dropna()) < 20:
        return [], "Not enough price history to review the stock setup."
    average = close.tail(20).mean()
    # Programmatic wave proxies: weakness near a put target, or strength near the recent range high.
    if spot > average or spot > close.iloc[-6]:
        kinds.discard("CSP")
    if spot < average or spot < close.tail(20).max() * .97:
        kinds.discard("CC")
    floor = max(spot * 1.01, close.tail(20).max(), stock.get("avg_cost", 0), iv or 0)
    if not kinds:
        return [], "Price action does not meet the stock setup screen."
    ctx = {"spot": spot, "targets": targets, "put_room": room, "shares": shares,
           "index": index, "call_floor": floor, "watchlists": item["watchlists"]}
    today = datetime.now(ET).date()
    exps = [contract["expiry"]] if contract else chain.expirations(symbol)
    available = [e for e in exps if 30 <= (datetime.strptime(e, "%Y%m%d").date() - today).days <= 45]
    best = {}
    for expiry in sorted(available, key=lambda e: abs((datetime.strptime(e, "%Y%m%d").date() - today).days - 37))[:3]:
        for kind in sorted(kinds):
            low, high = ((min(targets) * .97, max(targets)) if kind == "CSP" else (floor, spot * 1.20))
            if contract:
                low = high = contract["strike"]
            if low > high:
                continue
            snapshot = chain.chain(symbol, expiry, scope=(low, high, "P" if kind == "CSP" else "C"), spot=spot)
            for pick in screen(snapshot, ctx, {kind}):
                key = (kind, pick["target_level"])
                if key not in best or pick["monthly_yield"] > best[key]["monthly_yield"]:
                    best[key] = pick
    return list(best.values()), "No liquid contract met the expiry, target, delta and bid-yield rules."


def scan(pid: int, wid: int | None = None, *, symbol=None, contract=None) -> dict:
    items = _scope(pid, wid, symbol)
    if not items:
        return {"picks": [], "skips": {}, "scanned": 0}
    portfolio = engine.summary(pid, settle=False)
    cfg = autotrade.settings(pid)

    def check(entry):
        sym, item = entry
        try:
            picks, why = _ticker(sym, item, portfolio, cfg, contract)
            return sym, picks, why
        except Exception as exc:
            return sym, [], str(exc)[:180] or "Market data unavailable."

    picks, skips = [], {}
    for sym, rows, why in _TICKERS.map(check, items.items()):
        picks.extend(rows)
        if not rows:
            skips[sym] = why
    return {"picks": sorted(picks, key=lambda p: -p["monthly_yield"]), "skips": skips, "scanned": len(items)}


def _publish(pid, picks, wid=None):
    now = datetime.now(ET)
    if session_now(now) != REGULAR:
        return
    day_start = datetime.combine(now.date(), clock.min, ET).astimezone(timezone.utc)
    with _LOCK, store.session() as db:
        cfg = autotrade.settings(pid)
        if not cfg["option_alerts"] or cfg["option_alert_watchlist_id"] != wid:
            return
        existing = {(a.symbol, a.payload.get("strategy")) for a in db.scalars(
            select(store.Alert).where(store.Alert.kind == _KIND, store.Alert.ts >= day_start))
            if a.payload and a.payload.get("portfolio_id") == pid}
        for row in picks:
            if time.time() - row.get("ts", 0) > min(300, get_settings().ttl_option_chain):
                continue
            key = row["symbol"], row["strategy"]
            if key in existing:
                continue
            existing.add(key)
            payload = {k: row[k] for k in ("strategy", "expiry", "strike")}
            payload["portfolio_id"] = pid
            if wid is not None:
                payload["watchlist_id"] = wid
            db.add(store.Alert(symbol=row["symbol"], kind=_KIND, price=row["spot"], payload=payload,
                               message=f"{row['strategy']} ${row['strike']:g}, expiry {row['expiry']} · {row['monthly_yield']:.1%} per 30 days at the bid. Review before placing a paper order."))
        db.commit()


def status(pid):
    cfg = autotrade.settings(pid)
    with _LOCK:
        job = _JOBS.get((workspace.get(), pid), {"state": "idle"})
        return {**job, "alerts_enabled": cfg["option_alerts"], "alert_watchlist_id": cfg["option_alert_watchlist_id"]}


def start(pid, wid, *, monitored=False):
    with store.session() as db:
        _validate(db, pid, wid)
    key = workspace.get(), pid
    with _LOCK:
        old = _JOBS.get(key, {})
        if old.get("state") == "running":
            if old["watchlist_id"] != wid and not monitored:
                raise ValueError("A different watchlist scan is already running for this portfolio.")
            return status(pid)
        if monitored and time.time() - old.get("updated_at", 0) < 15 * 60:
            return status(pid)
        if sum(j["state"] == "running" for j in _JOBS.values()) >= 8:
            raise ValueError("Options scanner is busy; please try again shortly.")
        _JOBS[key] = {"state": "running", "watchlist_id": wid}

    def work():
        try:
            result = scan(pid, wid)
            if result["picks"]:
                _publish(pid, result["picks"], wid)
            result["state"] = "done"
        except Exception as exc:
            result = {"state": "error", "error": str(exc)[:300]}
        with _LOCK:
            _JOBS[key] = {**result, "watchlist_id": wid, "updated_at": time.time()}
            if len(_JOBS) > 100:
                oldest = min((k for k in _JOBS if _JOBS[k]["state"] != "running"), key=lambda k: _JOBS[k]["updated_at"])
                del _JOBS[oldest]

    _POOL.submit(work)
    return status(pid)


def set_alerts(pid, enabled, wid):
    with _LOCK:
        with store.session() as db:
            _validate(db, pid, wid if enabled else None)
        autotrade.update_settings(pid, {"option_alerts": enabled, "option_alert_watchlist_id": wid})
    return status(pid)


def schedule():
    if session_now() != REGULAR:
        return
    with store.session() as db:
        enabled = [(pid, cfg.get("option_alert_watchlist_id")) for pid, cfg in db.execute(
            select(store.Portfolio.id, store.Portfolio.settings)) if cfg and cfg.get("option_alerts")]
    for pid, wid in enabled:
        try:
            start(pid, wid, monitored=True)
        except ValueError:
            continue  # deleted list or full worker queue; don't silently widen the scope
