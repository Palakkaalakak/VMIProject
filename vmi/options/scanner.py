"""Configurable screening for the supported income strategies (CSP and covered calls)."""
from __future__ import annotations

import logging
import math
import threading
from uuid import uuid4
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vmi.options import chain
from vmi.workspaces import WorkspaceExecutor, workspace

_BATCH_LOCK = threading.RLock()
_BATCH_POOL = WorkspaceExecutor(max_workers=3, thread_name_prefix="custom-option-scan")
_BATCH: dict = {}
MAX_EXPIRIES = 8

log = logging.getLogger(__name__)
Strategy = Literal["CSP", "CC"]
Preset = Literal["extremely_constrained", "balanced", "flexible"]
Percent = Annotated[float, Field(ge=0, le=100)]
Nonnegative = Annotated[float, Field(ge=0)]
Positive = Annotated[float, Field(gt=0)]
DTE = Annotated[int, Field(ge=1, le=1095)]


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    min_dte: DTE | None = Field(None, title="Minimum DTE")
    max_dte: DTE | None = Field(None, title="Maximum DTE")
    max_target_distance: Percent | None = Field(None, title="Max spot distance above buy target (%) · puts")
    min_otm: Percent | None = Field(None, title="Minimum strike distance OTM (%)")
    max_otm: Percent | None = Field(None, title="Maximum strike distance OTM (%)")
    min_delta: Percent | None = Field(None, title="Minimum absolute delta (0–100)")
    max_delta: Percent | None = Field(None, title="Maximum absolute delta (0–100)")
    min_premium: Nonnegative | None = Field(None, title="Minimum bid per share ($)")
    min_strike: Nonnegative | None = Field(None, title="Minimum strike ($)")
    max_strike: Nonnegative | None = Field(None, title="Maximum strike ($)")
    min_monthly_yield: Nonnegative | None = Field(None, title="Minimum 30-day premium yield (%)")
    min_iv_rank: Percent | None = Field(None, title="Minimum 52-week underlying IV rank (0–100)")
    min_price: Nonnegative | None = Field(None, title="Minimum stock price ($)")
    min_market_cap_bn: Nonnegative | None = Field(None, title="Minimum market cap ($ billions)")
    min_avg_volume: Nonnegative | None = Field(None, title="Minimum average daily share volume")
    max_spread: Nonnegative | None = Field(None, title="Maximum bid/ask spread (% of mid)")
    min_open_interest: Nonnegative | None = Field(None, title="Minimum contract open interest")
    limit_strike_to_target: bool = Field(False, title="Require put strike at or below buy target")
    require_valuation: bool = Field(False, title="Require spot vs. intrinsic value")
    allow_stale: bool = Field(False, title="Include stale contracts")

    @model_validator(mode="after")
    def check_ranges(self):
        for low, high in (("min_dte", "max_dte"), ("min_delta", "max_delta"), ("min_otm", "max_otm"), ("min_strike", "max_strike")):
            lo, hi = getattr(self, low), getattr(self, high)
            if lo is not None and hi is not None and lo > hi:
                raise ValueError(f"{low} cannot exceed {high}")
        return self


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    strategy: Strategy = "CSP"
    preset: Preset = "balanced"
    expiry: str | None = Field(None, pattern=r"^\d{8}$")
    filters: Filters = Field(default_factory=Filters)
    buy_target: Positive | None = None
    intrinsic_value: Positive | None = None
    iv_rank: Percent | None = None
    watchlist_id: int | None = Field(None, gt=0)


class WatchlistScanRequest(ScanRequest):
    watchlist_id: int = Field(gt=0)
    portfolio_id: int | None = Field(None, gt=0)
    min_contracts: Annotated[int, Field(ge=1, le=100)] = 1
    above_cost: bool = False

    @model_validator(mode="after")
    def valid_expiry(self):
        if self.expiry:
            datetime.strptime(self.expiry, "%Y%m%d")
        return self


# Options Master Document, Level 1 CC/CSP rule summaries and advanced CC Q&A
# (preferred IV >50). For strict only, the updated BPSX scanner contributes
# the $50 / $30bn / 1m stock gates as an explicitly labeled cross-strategy blend.
PRESETS = {
    "extremely_constrained": (
        "Extremely Constrained",
        "Uses the tighter income rules and makes preferred IV mandatory; adds the course’s updated stock liquidity gates.",
    ),
    "balanced": (
        "Balanced",
        "Core income rules: 30–45 DTE, a 2% monthly premium floor, and a 10% buy-target window for puts. IV is optional.",
    ),
    "flexible": (
        "Flexible",
        "Broader expiry and delta ranges, 1% monthly premium, and no required buy target, valuation, or IV rank.",
    ),
}


def preset_filters(preset: Preset, strategy: Strategy) -> Filters:
    put = strategy == "CSP"
    if preset == "extremely_constrained":
        return Filters(min_dte=40 if put else 30, max_dte=45, max_target_distance=5 if put else None,
                       min_delta=None if put else 40, max_delta=30 if put else 45, min_monthly_yield=3,
                       min_iv_rank=40 if put else 50, min_price=50, min_market_cap_bn=30,
                       min_avg_volume=1_000_000, require_valuation=True, limit_strike_to_target=put)
    if preset == "balanced":
        return Filters(min_dte=30, max_dte=45, max_target_distance=10 if put else None,
                       min_delta=None if put else 35, max_delta=30 if put else 45, min_monthly_yield=2,
                       require_valuation=True, limit_strike_to_target=put)
    return Filters(min_dte=14, max_dte=60, min_delta=None if put else 20, max_delta=50 if put else 60,
                   min_monthly_yield=1)


def catalog() -> dict:
    return {
        "presets": {key: {"label": label, "description": text,
                          "filters": {s: preset_filters(key, s).model_dump() for s in ("CSP", "CC")}}
                    for key, (label, text) in PRESETS.items()},
        "fields": [{"key": key, "label": val["title"], "boolean": val.get("type") == "boolean"}
                   for key, val in Filters.model_json_schema()["properties"].items()],
    }


def effective_filters(req: ScanRequest) -> Filters:
    # An omitted field inherits the preset; an explicit null removes a numeric gate.
    return Filters.model_validate(preset_filters(req.preset, req.strategy).model_dump()
                                  | req.filters.model_dump(exclude_unset=True))


def _number(value) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _positive(value) -> float | None:
    n = _number(value)
    return n if n is not None and n > 0 else None


def _rank(symbol: str) -> float | None:
    from vmi.data.cache import get_cache
    from vmi.data.ib import gateway

    def fetch():
        gw = gateway()
        if not gw.connected:
            return None
        vals = [n for v in gw.implied_vol_history(symbol) if (n := _positive(v)) is not None]
        if len(vals) < 200 or max(vals) == min(vals):
            return None
        return 100 * (vals[-1] - min(vals)) / (max(vals) - min(vals))

    try:
        return get_cache().get_or_set(f"opt:iv-rank:{symbol}", 3600, fetch)
    except Exception:
        log.debug("IV rank unavailable for %s", symbol, exc_info=True)
        return None


def scan(symbol: str, req: ScanRequest, filters: Filters, *, buy_levels: list[float],
         watchlist_iv: float | None, all_expiries: bool = False, bid_only: bool = False,
         capacity: dict | None = None) -> dict:
    from vmi.data import market
    from vmi.data.estimates import from_yahoo

    out = {"symbol": symbol, "strategy": req.strategy, "preset": req.preset,
           "filters": filters.model_dump(), "picks": [], "notes": [], "expiry": None, "checked": 0}

    def reject(note: str) -> dict:
        out["notes"].append(note)
        return out

    if req.strategy == "CC" and (filters.max_target_distance is not None or filters.limit_strike_to_target):
        raise ValueError("Buy-target filters only apply to cash-secured puts")

    today = date.today()
    listed = chain.expirations(symbol)
    if req.expiry and req.expiry not in listed:
        return reject("The selected expiration is not listed for this ticker.")
    allowed = []
    for exp in ([req.expiry] if req.expiry else listed):
        try:
            dte = (datetime.strptime(exp, "%Y%m%d").date() - today).days
        except ValueError:
            continue
        if dte >= max(1, filters.min_dte or 1) and (filters.max_dte is None or dte <= filters.max_dte):
            allowed.append((dte, exp))
    if not allowed:
        out["incomplete"] = not listed
        return reject("No listed expiration meets the DTE filters.")
    allowed = sorted(set(allowed), key=lambda pair: (abs(pair[0] - 37), pair[0]))
    dte, expiry = allowed[0]
    out.update(expiry=None if all_expiries else expiry, dte=None if all_expiries else dte,
               eligible_expirations=[exp for _, exp in sorted(allowed)], checked_expirations=0, incomplete=False)

    spot = _positive(market.last_price(symbol))
    if spot is None:
        out["incomplete"] = True
        return reject("Underlying price unavailable.")
    out["spot"] = spot
    if filters.min_price is not None and spot < filters.min_price:
        return reject("Underlying price is below the minimum.")

    put = req.strategy == "CSP"
    intrinsic = req.intrinsic_value or _positive(watchlist_iv)
    out["intrinsic_value"] = intrinsic
    if filters.require_valuation:
        if intrinsic is None:
            return reject("Intrinsic value unavailable. Enter a value, use a matching watchlist, or disable valuation.")
        if (put and spot >= intrinsic) or (not put and spot <= intrinsic):
            return reject("Spot must be below intrinsic value for puts or above it for covered calls.")

    levels = [n for v in buy_levels if (n := _positive(v)) is not None and n <= spot]
    target = (req.buy_target or max(levels, default=None)) if put else None
    out["buy_target"] = target
    if target is None and (filters.limit_strike_to_target or filters.max_target_distance is not None):
        return reject("Buy target unavailable. Enter one, use a matching watchlist, or disable the buy-target filters.")
    if target is not None and filters.max_target_distance is not None:
        distance = 100 * (spot - target) / target
        out["target_distance_pct"] = distance
        if distance < 0 or distance > filters.max_target_distance + 1e-9:
            return reject(f"Spot is {distance:+.1f}% from the buy target, outside the allowed window above it.")

    if filters.min_market_cap_bn is not None or filters.min_avg_volume is not None:
        info = from_yahoo(symbol) or {}
        for name, raw, threshold in (
            ("Market cap", _number(info.get("market_cap")), filters.min_market_cap_bn),
            ("Average daily share volume", _number(info.get("avg_volume")), filters.min_avg_volume),
        ):
            if threshold is None:
                continue
            if raw is None:
                return reject(f"{name} unavailable; clear the filter to scan without it.")
            if raw < threshold * (1e9 if name == "Market cap" else 1):
                return reject(f"{name} is below the minimum.")

    rank = req.iv_rank if req.iv_rank is not None else (_rank(symbol) if filters.min_iv_rank is not None else None)
    out["iv_rank"] = rank
    if filters.min_iv_rank is not None:
        if rank is None:
            return reject("52-week IV rank unavailable. Connect IB with IV history, enter IV rank, or clear the filter.")
        if rank < filters.min_iv_rank:
            return reject("52-week IV rank is below the minimum.")

    near = (filters.min_otm or 0) / 100
    far = filters.max_otm / 100 if filters.max_otm is not None else None
    if put:
        low, high = spot * (1 - far) if far is not None else 0, spot * (1 - near)
        if filters.limit_strike_to_target and target is not None:
            high = min(high, target)
    else:
        low, high = spot * (1 + near), spot * (1 + far) if far is not None else math.inf
    if filters.min_strike is not None:
        low = max(low, filters.min_strike)
    if filters.max_strike is not None:
        high = min(high, filters.max_strike)
    if capacity is not None:
        if put:
            high = min(high, capacity["free_cash"] / (100 * capacity["min_contracts"]))
        elif capacity["contracts"] < capacity["min_contracts"]:
            return reject("Not enough unreserved shares for the requested contracts.")
        elif capacity["above_cost"]:
            if not capacity["cost"]:
                return reject("Covered share cost basis unavailable.")
            low = max(low, capacity["cost"])
    if low > high + 1e-9:
        return reject("No strikes fit the strike, buy-target, or collateral limits.")
    expiries = allowed[:MAX_EXPIRIES] if all_expiries else allowed[:1]
    if all_expiries and len(allowed) > MAX_EXPIRIES:
        out["notes"].append(f"Checked up to {MAX_EXPIRIES} expiries nearest 37 DTE; narrow the DTE range to cover more precisely.")
        out["incomplete"] = True
    sources = set()
    for dte, expiry in expiries:
        try:
            snapshot = chain.chain(symbol, expiry, scope=(low - 1e-9, high + 1e-9, "P" if put else "C"))
        except Exception:
            if not all_expiries:
                raise
            log.debug("Option chain unavailable for %s %s", symbol, expiry, exc_info=True)
            out["notes"].append(f"Quotes unavailable for expiry {expiry}.")
            out["incomplete"] = True
            continue
        out["checked_expirations"] += 1
        sources.add(snapshot["source"])
        if snapshot["source"] == "cache" or not snapshot["rows"]:
            out["incomplete"] = True
        for row in snapshot["rows"]:
            if row.get("right") != ("P" if put else "C"):
                continue
            out["checked"] += 1
            strike, bid, ask = (_positive(row.get(k)) for k in ("strike", "bid", "ask"))
            premium = bid if bid_only else _positive(row.get("mid"))
            if not strike or not premium or not _in_range(strike, low, high) or (row.get("stale") and not filters.allow_stale):
                continue
            if bid_only and (ask is None or ask < bid or (row.get("book_fresh") is False and not filters.allow_stale)):
                continue
            otm = 100 * (spot - strike if put else strike - spot) / spot
            if otm <= 0 or (filters.limit_strike_to_target and target is not None and strike > target):
                continue
            monthly = 100 * premium / (strike if put else spot) * 30 / dte
            delta, spread = _number(row.get("delta")), _number(row.get("spread_pct"))
            if bid_only:
                spread = (ask - bid) / ((ask + bid) / 2)
            checks = (
                (otm, filters.min_otm, filters.max_otm),
                (abs(delta) * 100 if delta is not None else None, filters.min_delta, filters.max_delta),
                (monthly, filters.min_monthly_yield, None),
                (bid, filters.min_premium, None),
                (spread * 100 if spread is not None and spread >= 0 else None, None, filters.max_spread),
                (_number(row.get("open_interest")), filters.min_open_interest, None),
            )
            if all(_in_range(*check) for check in checks):
                count = (int(capacity["free_cash"] // (100 * strike)) if put else capacity["contracts"]) if capacity else None
                if count is not None and count < capacity["min_contracts"]:
                    continue
                out["picks"].append({**row, "symbol": symbol, "expiry": expiry, "dte": dte, "spot": spot, "otm_pct": otm / 100,
                                     "monthly_yield": monthly / 100, "max_contracts": count, "strategy": req.strategy,
                                     "source": snapshot["source"], "spread_pct": spread})
    out["source"] = ", ".join(sorted(sources))
    out["picks"].sort(key=lambda r: r["monthly_yield"], reverse=True)
    if "ib" in sources:
        if all_expiries:
            out["incomplete"] = True
        out["notes"].append("IB checks up to 80 strikes per expiry; add OTM or strike bounds to narrow the search.")
    if not out["picks"]:
        return reject("No quoted contracts matched the strike, premium, liquidity, and delta filters." if out["checked"] else "No contract quotes returned for the checked range.")
    return out


def watchlist_status(job_id: str) -> dict | None:
    with _BATCH_LOCK:
        job = _BATCH.get(workspace.get())
        return dict(job) if job and job["id"] == job_id else None


def start_watchlist(req: WatchlistScanRequest) -> dict:
    from vmi import store
    from vmi.paper import engine

    filters = effective_filters(req)
    if req.buy_target is not None or req.intrinsic_value is not None or req.iv_rank is not None:
        raise ValueError("Use individual watchlist values; ticker overrides do not apply to a whole list.")
    if req.above_cost and (req.strategy != "CC" or req.portfolio_id is None):
        raise ValueError("Above-cost strikes require a paper portfolio and covered calls.")
    if req.strategy == "CC" and (filters.max_target_distance is not None or filters.limit_strike_to_target):
        raise ValueError("Buy-target filters only apply to cash-secured puts.")
    with store.session() as db:
        watchlist = db.get(store.Watchlist, req.watchlist_id)
        if not watchlist:
            raise LookupError("Watchlist not found in this workspace.")
        if req.portfolio_id and not db.get(store.Portfolio, req.portfolio_id):
            raise LookupError("Paper portfolio not found in this workspace.")
        name = watchlist.name
        items = [(item.symbol, item.supports or [], item.intrinsic_value) for item in watchlist.items]
    portfolio = engine.summary(req.portfolio_id, quotes=False, settle=False) if req.portfolio_id else None
    owner = workspace.get()
    with _BATCH_LOCK:
        if _BATCH.get(owner, {}).get("state") == "running":
            raise RuntimeError("A custom scan is already running in this workspace.")
        if sum(job["state"] == "running" for job in _BATCH.values()) >= 6:
            raise RuntimeError("The options scanner is busy. Try again shortly.")
        if len(_BATCH) >= 64 and owner not in _BATCH:
            oldest = next(key for key, job in _BATCH.items() if job["state"] != "running")
            del _BATCH[oldest]
        job = {"id": uuid4().hex, "state": "running", "watchlist": name, "strategy": req.strategy,
               "total": len(items), "scanned": 0, "checked": 0, "current": None}
        _BATCH[owner] = job

    def work():
        results = []
        for symbol, levels, iv in sorted(items):
            with _BATCH_LOCK:
                job["current"] = symbol
            try:
                capacity = None
                if portfolio:
                    positions = [p for p in portfolio["positions"] if p["symbol"] == symbol]
                    stock = next((p for p in positions if p["sec_type"] == "STK"), {})
                    reserved = sum(-p["qty"] for p in positions if p.get("right") == "C" and p["qty"] < 0)
                    capacity = {"free_cash": portfolio["free_cash"], "contracts": max(0, int(stock.get("qty", 0) // 100 - reserved)),
                                "cost": stock.get("avg_cost"), "min_contracts": req.min_contracts, "above_cost": req.above_cost}
                if capacity and req.strategy == "CC" and capacity["contracts"] < req.min_contracts:
                    result = {"checked": 0, "picks": [], "notes": ["Not enough unreserved shares for the requested contracts."]}
                else:
                    result = scan(symbol, req, filters, buy_levels=levels, watchlist_iv=iv,
                                  all_expiries=True, bid_only=True, capacity=capacity)
            except Exception:
                log.exception("Custom watchlist option scan failed for %s", symbol)
                result = {"checked": 0, "picks": [], "notes": ["Market data could not be checked."], "incomplete": True}
            results.append({"symbol": symbol, "matches": len(result["picks"]), "checked": result["checked"],
                            "expiries": result.get("checked_expirations", 0), "notes": result["notes"],
                            "incomplete": result.get("incomplete", False), "top": result["picks"][:100]})
            with _BATCH_LOCK:
                job["scanned"] += 1
                job["checked"] += result["checked"]
        picks = sorted((row for r in results for row in r.pop("top")), key=lambda r: -r["monthly_yield"])[:500]
        with _BATCH_LOCK:
            job.update(state="done", current=None, picks=picks, coverage=results, matches=sum(r["matches"] for r in results))

    def run_job():
        try:
            work()
        except Exception:
            log.exception("Custom watchlist job failed")
            with _BATCH_LOCK:
                job.update(state="error", current=None, error="Could not finish the custom watchlist scan.")

    _BATCH_POOL.submit(run_job)
    with _BATCH_LOCK:
        return dict(job)


def _in_range(value, low, high) -> bool:
    if low is None and high is None:
        return True
    return (value is not None and (low is None or value >= low - 1e-9)
            and (high is None or value <= high + 1e-9))
