"""Portfolio-versus-benchmark figures computed in code, and the guard against answers that hand-wave instead of quoting them."""
from __future__ import annotations

import math
import re
from datetime import date

from vmi.paper import journal


def _stats(days: list[str], values: list[float], bench: list[float] | None) -> dict:
    """`values[0]` is the starting value on `days[0]`; every later entry is one trading day."""
    rets = [b / a - 1 for a, b in zip(values, values[1:])]
    n = len(rets)
    total = values[-1] / values[0] - 1
    span = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days
    peak, peak_day, worst, window = values[0], days[0], 0.0, (None, None)
    for day, v in zip(days, values):
        if v > peak:
            peak, peak_day = v, day
        if 1 - v / peak > worst:
            worst, window = 1 - v / peak, (peak_day, day)
    mean = sum(rets) / n if n else 0.0
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (n - 1)) if n > 1 else 0.0
    down = math.sqrt(sum(min(r, 0) ** 2 for r in rets) / n) if n else 0.0
    months, last = {}, values[0]
    for day, v in zip(days[1:], values[1:]):
        months.setdefault(day[:7], [last, v])[1] = v
        last = v
    month = min(months, key=lambda m: months[m][1] / months[m][0]) if months else None
    annual = (values[-1] / values[0]) ** (365.25 / span) - 1 if span >= 365 and values[-1] > 0 else None

    def pct(x):
        return None if x is None else round(100 * x, 2)

    out = {"total_return_pct": pct(total), "annualised_return_pct": pct(annual), "max_drawdown_pct": pct(worst),
           "drawdown_peak_date": window[0], "drawdown_trough_date": window[1],
           "volatility_pct": pct(sd * math.sqrt(252)) if n > 1 else None,
           "sharpe": round(mean / sd * math.sqrt(252), 2) if sd else None,
           "sortino": round(mean / down * math.sqrt(252), 2) if down else None,
           "return_over_max_drawdown": round(total / worst, 2) if worst else None,
           "worst_month": month, "worst_month_return_pct": pct(months[month][1] / months[month][0] - 1) if month else None}
    if bench:
        b = [y / x - 1 for x, y in zip(bench, bench[1:])]
        mb = sum(b) / len(b) if b else 0.0
        var = sum((x - mb) ** 2 for x in b)
        out["beta"] = round(sum((x - mean) * (y - mb) for x, y in zip(rets, b)) / var, 2) if var else None
        for key, side in (("up_capture_pct", 1), ("down_capture_pct", -1)):
            picked = [(r, x) for r, x in zip(rets, b) if x * side > 0]
            out[key] = pct(sum(r for r, _ in picked) / sum(x for _, x in picked)) if picked else None
    return out


def compare(pid: int, start: date | None = None, end: date | None = None, tickers: tuple[str, ...] = (), *,
            history_fn=None, now=None) -> dict:
    """The portfolio, SPY and any other ticker over exactly the same trading days."""
    report = journal.history(pid, start, end, history_fn=history_fn, now=now, include_performance=True, include_attribution=True)
    points = report["points"]
    first, last = points[0]["day"], points[-1]["day"]
    symbols = list(dict.fromkeys(["SPY", *(t.upper() for t in tickers)]))
    closes = journal._closes(set(symbols), history_fn)
    dates, spy = closes["SPY"]
    days = [d for d in dates if first <= str(d) <= last]
    before = [d for d in dates if str(d) < first]
    if not before or not days:
        return {"unavailable": f"No SPY closes covering {first} to {last}, so no aligned comparison is possible."}
    axis = [str(before[-1]), *map(str, days)]
    nav = {p["day"]: 1 + p["period_return"] for p in points}
    bench = [spy[before[-1]], *(spy[d] for d in days)]
    out = {"basis": "Same trading days for every series. Percent units. Sharpe/Sortino use a 0% risk-free rate. "
                    "Portfolio is time-weighted; tickers are price only (no dividends).",
           "start": axis[0], "end": axis[-1], "trading_days": len(days),
           "portfolio": _stats(axis, [1.0, *(nav[str(d)] for d in days)], bench), "benchmarks": {}}
    for sym in symbols:
        own_dates, values = closes[sym]
        series = [values.get(date.fromisoformat(d)) for d in axis]
        out["benchmarks"][sym] = ({"unavailable": f"{sym} has no price on every day of this window."} if None in series
                                  else _stats(axis, series, bench))
    if out["portfolio"]["annualised_return_pct"] is None:
        out["annualised_note"] = "Not annualised: the window is shorter than one year."
    weights = {p["symbol"]: p["weight"] for p in points[-1].get("positions", []) if p.get("weight") is not None}
    ranked = sorted((abs(w) for w in weights.values()), reverse=True)
    out["concentration_pct"] = {"positions": len(ranked), "largest": round(100 * sum(ranked[:1]), 2),
                                "top3": round(100 * sum(ranked[:3]), 2), "hhi_0_to_1": round(sum(w * w for w in ranked), 3)}
    rows = sorted(report["stocks"], key=lambda r: -abs(r["pnl"][-1]))
    out["holdings_by_contribution"] = [
        {"symbol": r["symbol"], "contribution_usd": round(r["pnl"][-1], 2),
         "contribution_pct_points": None if r["contribution_pct_points"] is None else round(r["contribution_pct_points"], 2),
         "weight_now_pct": round(100 * weights.get(r["symbol"], 0), 2)} for r in rows[:12]]
    if len(rows) > 12:
        out["holdings_omitted"] = f"{len(rows) - 12} smaller contributors; use the performance section with a ticker."
    return out


MIN_RISK_DAYS = 20


def period_risk(pid: int, start: date | None = None, end: date | None = None, benchmark: str = "SPY", *,
                history_fn=None, now=None) -> dict:
    """Volatility and drawdown for the portfolio tab; deposits are already excluded from the time-weighted returns."""
    first = date.fromisoformat(journal.history(pid, end=end, history_fn=history_fn, now=now)["first_day"])
    out = compare(pid, max(start or first, first), end, (benchmark,), history_fn=history_fn, now=now)
    if "unavailable" in out or out["trading_days"] < MIN_RISK_DAYS:
        return {"note": out.get("unavailable") or f"Not enough data: {out['trading_days']} trading days, at least {MIN_RISK_DAYS} needed."}
    return {"benchmark_symbol": benchmark, "portfolio": out["portfolio"], "benchmark": out["benchmarks"][benchmark]}


RULES = (" Never write a placeholder such as [higher] or [value], and never put 'likely', 'significantly' or 'a fraction of' "
         "where a number belongs: look the number up with a tool, or name exactly which data is unavailable and why. "
         "No cheerleading: if the portfolio returned less than the benchmark, say that plainly first; lower risk may only be "
         "claimed from measured drawdown, volatility or beta. Compare the same dates and the same kind of figure. "
         "Work out every derived number (differences, ratios, growth, averages) with the calculator tool, never in your head. "
         "Every number must appear in the supplied figures or tool results.")

_PLACEHOLDER = re.compile(r"\[(?![^\]\n]*https?:)[^\]\n]*\b(?:higher|lower|insert|value|number|amount|percent(?:age)?|significant(?:ly)?|"
                          r"tbd|unknown|n/a|x+%?|data|calculate[d]?)\b[^\]\n]*\](?!\()|\[\s*(?:X+%?|\?+|\.\.\.)\s*\]", re.I)
_HANDWAVE = re.compile(r"(?:\b(?:likely|probably|presumably)\b[^.|\n]{0,60}\b(?:fraction|volatil\w*|drawdown|beta|risk|lower|higher|less|more)\b"
                       r"|\b(?:significantly|considerably|substantially|much)\s+(?:higher|lower|less|more)\b(?![^.|\n]*\d)"
                       r"|\ba fraction of\b(?![^.|\n]*\d))", re.I)


def problems(answer: str) -> list[str]:
    return [m.group(0) for pattern in (_PLACEHOLDER, _HANDWAVE) for m in pattern.finditer(answer)]


def guarded(answer_once, evidence: str = "", tries: int = 2) -> str:
    """`answer_once(correction)` -> answer. Retry while it hand-waves; finally cut the offending lines and say so."""
    answer = answer_once("")
    for _ in range(tries):
        bad = problems(answer)
        if not bad:
            return answer
        answer = answer_once("Your previous answer was rejected because it contained: " + "; ".join(bad[:6])
                             + ". Answer again with measured numbers from tools, or name the unavailable data." + evidence)
    if not problems(answer):
        return answer
    kept = "\n".join(line for line in answer.splitlines() if not problems(line))
    return kept + "\n\n> Lines that gave a placeholder or an unmeasured comparison in place of a number were removed."
