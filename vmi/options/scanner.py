"""Configurable screening for the supported income strategies (CSP and covered calls)."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vmi.options import chain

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
        for low, high in (("min_dte", "max_dte"), ("min_delta", "max_delta"), ("min_otm", "max_otm")):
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
         watchlist_iv: float | None) -> dict:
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
        return reject("No listed expiration meets the DTE filters.")
    dte, expiry = min(allowed, key=lambda pair: (abs(pair[0] - 37), pair[0]))
    out.update(expiry=expiry, dte=dte, eligible_expirations=[exp for _, exp in sorted(allowed)])

    spot = _positive(market.last_price(symbol))
    if spot is None:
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
    if low > high + 1e-9:
        return reject("No strikes can satisfy both the strike-distance and buy-target filters.")
    snapshot = chain.chain(symbol, expiry, scope=(low - 1e-9, high + 1e-9, "P" if put else "C"))
    out["source"] = snapshot["source"]
    for row in snapshot["rows"]:
        if row.get("right") != ("P" if put else "C"):
            continue
        out["checked"] += 1
        strike, premium = _positive(row.get("strike")), _positive(row.get("mid"))
        if strike is None or premium is None or (row.get("stale") and not filters.allow_stale):
            continue
        otm = 100 * (spot - strike if put else strike - spot) / spot
        if otm <= 0 or (filters.limit_strike_to_target and target is not None and strike > target):
            continue
        monthly = 100 * premium / (strike if put else spot) * 30 / dte
        delta, spread = _number(row.get("delta")), _number(row.get("spread_pct"))
        checks = (
            (otm, filters.min_otm, filters.max_otm),
            (abs(delta) * 100 if delta is not None else None, filters.min_delta, filters.max_delta),
            (monthly, filters.min_monthly_yield, None),
            (spread * 100 if spread is not None and spread >= 0 else None, None, filters.max_spread),
            (_number(row.get("open_interest")), filters.min_open_interest, None),
        )
        if all(_in_range(*check) for check in checks):
            out["picks"].append({**row, "monthly_yield": monthly / 100})
    out["picks"].sort(key=lambda r: r["monthly_yield"], reverse=True)
    if not out["picks"]:
        return reject("No quoted contracts matched the strike, premium, liquidity, and delta filters.")
    if snapshot["source"] == "ib":
        out["notes"].append("IB checks up to 80 strikes across the selected range; add OTM bounds to narrow the search.")
    return out


def _in_range(value, low, high) -> bool:
    if low is None and high is None:
        return True
    return (value is not None and (low is None or value >= low - 1e-9)
            and (high is None or value <= high + 1e-9))
