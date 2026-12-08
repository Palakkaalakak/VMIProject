"""Past SPY crashes applied to today's holdings under margin. View only; an estimate, not a prediction."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from vmi.paper import margin

# (name, SPY peak is searched from, to, trough is searched up to)
CRASHES = [("2000-02 dot-com", "2000-01-01", "2000-12-31", "2002-12-31"),
           ("2008-09 financial crisis", "2007-07-01", "2007-12-31", "2009-12-31"),
           ("2011 debt ceiling", "2011-04-01", "2011-07-31", "2011-12-31"),
           ("Late 2018", "2018-08-01", "2018-10-31", "2018-12-31"),
           ("2020 Covid", "2020-01-01", "2020-03-01", "2020-04-30"),
           ("2022 bear market", "2021-12-01", "2022-01-15", "2022-12-31"),
           ("2025 April", "2025-01-01", "2025-03-15", "2025-05-31")]


def downside_beta(stock: dict, spy: dict, days: int = 756) -> tuple[float | None, int]:
    """Beta on the days SPY fell, over the latest `days` shared sessions. bars: {day: (open, low, close)}."""
    shared = sorted(set(stock) & set(spy))[-days - 1:]
    pairs = [(stock[b][2] / stock[a][2] - 1, spy[b][2] / spy[a][2] - 1) for a, b in zip(shared, shared[1:])]
    down = [(x, m) for x, m in pairs if m < 0]
    if len(down) < 60:
        return None, len(down)
    mx, mm = (sum(v) / len(down) for v in zip(*down))
    var = sum((m - mm) ** 2 for _, m in down)
    return (sum((x - mx) * (m - mm) for x, m in down) / var if var else None), len(down)


def window(spy: dict, first: str, last: str, end: str) -> dict | None:
    peaks = [d for d in spy if first <= d <= last]
    if not peaks or min(spy) > first[:8] + "15":
        return None
    peak = max(peaks, key=lambda d: spy[d][2])
    after = [d for d in spy if peak < d <= end]
    if not after:
        return None
    trough = min(after, key=lambda d: spy[d][1])
    back = next((d for d in sorted(spy) if d > trough and spy[d][2] >= spy[peak][2]), None)
    return {"peak": peak, "trough": trough, "recovered": back, "end": back or max(spy),
            "spy_fall": 1 - spy[trough][1] / spy[peak][2]}


def scaled_path(spy: dict, days: list[str], beta: float) -> dict:
    out, price, prev = {days[0]: (100.0, 100.0, 100.0)}, 100.0, spy[days[0]][2]
    for d in days[1:]:
        o, low, c = (max(1e-6, price * (1 + beta * (v / prev - 1))) for v in spy[d])
        out[d], price, prev = (o, min(o, low, c), c), c, spy[d][2]
    return out


def actual_path(bars: dict, weights: dict, days: list[str]) -> dict:
    """Buy-and-hold of the holdings in today's weights; every stock at its low at once."""
    out, latest = {}, {s: bars[s][days[0]] for s in weights}
    base = {s: latest[s][2] for s in weights}
    for d in days:
        for s in weights:
            latest[s] = bars[s].get(d) or (latest[s][2],) * 3
        out[d] = tuple(100 * sum(w * latest[s][i] / base[s] for s, w in weights.items()) for i in range(3))
    out[days[0]] = (100.0, 100.0, 100.0)
    return out


def simulate(equity: float, path: dict, leverage: float, **args) -> dict:
    first, last = min(path), max(path)
    start = date.fromisoformat(first)
    days = [str(start + timedelta(n)) for n in range((date.fromisoformat(last) - start).days + 1)]
    buy = {"key": "P", "symbol": "P", "sec_type": "STK", "side": "BUY", "qty": equity / 100, "price": 100.0,
           "ts": f"{first}T20:00:00", "fees": 0}
    r = margin.replay(equity, [(datetime.fromisoformat(buy["ts"]), buy)], days, {"P": path}, leverage, **args)
    low = min(r["points"], key=lambda p: p["equity"])
    back = next((p["day"] for p in r["points"] if p["day"] > low["day"] and p["equity"] >= equity), None)
    return {"fall": r["max_drawdown"], "end_value": r["ending_equity"], "blown": r["blown"],
            "liquidations": len(r["liquidations"]), "closest": r["closest_call"],
            "recovery_days": 0 if low["equity"] >= equity - 1e-6 else
            (date.fromisoformat(back) - start).days if back else None}


def max_safe_leverage(equity: float, path: dict, top: float, **args) -> float:
    def safe(level):
        r = simulate(equity, path, level, **args)
        return not r["liquidations"] and not r["blown"]
    if safe(top):
        return top
    lo, hi = 1.0, top
    while hi - lo > 0.01:
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if safe(mid) else (lo, mid)
    return lo


def run(now: dict, bars: dict, spy: dict, **rate) -> dict:
    """now: margin.snapshot(); bars/spy: full daily history as {day: (open, low, close)}."""
    if not spy:
        return {"error": "No SPY history."}
    weights = {p["symbol"]: p["shares"] * p["price"] / now["gross"] for p in now["positions"]}
    betas = {s: downside_beta(bars.get(s) or {}, spy) for s in weights}
    beta = sum(w * (betas[s][0] if betas[s][0] is not None else 1.0) for s, w in weights.items())
    sample = [n for b, n in betas.values() if b is not None]
    args = dict(initial=sum(weights[p["symbol"]] * p["initial"] for p in now["positions"]),
                maintenance=sum(weights[p["symbol"]] * p["maintenance"] for p in now["positions"]), **rate)
    equity, level = now["equity"], now["leverage"]
    rows = []
    for name, first, last, end in CRASHES:
        w = window(spy, first, last, end)
        if not w:
            continue
        days = [d for d in sorted(spy) if w["peak"] <= d <= w["end"]]
        path = scaled_path(spy, days, beta)
        missing = sorted(s for s in weights if w["peak"] not in (bars.get(s) or {}))
        actual = None
        if not missing:
            real = actual_path(bars, weights, days)
            actual = {"levered": simulate(equity, real, level, **args), "unlevered": simulate(equity, real, 1, **args)}
        rows.append({"name": name, **w, "levered": simulate(equity, path, level, **args),
                     "unlevered": simulate(equity, path, 1, **args), "actual": actual, "missing": missing,
                     "safe_leverage": max_safe_leverage(equity, path, now["max_leverage"], **args)})
    drop = now["liquidation_drop"]
    return {"beta": beta, "down_days": min(sample, default=0), "assumed_beta_1": sorted(s for s in weights if betas[s][0] is None),
            "spy_drop_to_sale": drop / beta if drop is not None and beta > 0 and drop / beta <= 1 else None,
            "safe_leverage_all": min((r["safe_leverage"] for r in rows), default=None), "rows": rows}
