"""Superscanner — the whole US market through Adam's filters, broadest/cheapest first.

Stage order is chosen so each stage removes the most companies for the least cost:

  0. universe        NASDAQ screener (~6,600 listings, 1 request): common stocks, market cap ≥ min,
                     price ≥ min, excludes funds/warrants/units/SPACs.                         [free, local]
  1. track_record    SEC XBRL *frames* — one request returns a concept for ALL filers, so revenue / net
                     income / operating income / CFO for 6 calendar years ≈ 24 requests for the whole
                     market. Step 1 "consistently increasing" (Adam: eliminates ~95%).          [~24 requests]
  2. profitability   ROE proxy from frames (NI ÷ equity) ≥ 12% (Step 4) — banks/insurers judged later.
  3. long_term_chart 10-year monthly uptrend (Lesson 6 §3.3 hard filter) via one batched download.
  4. deep            full 7-step analysis + auto-selected valuation per survivor (vmi.analysis.pipeline),
                     parallel, with per-ticker overrides applied.

Every stage records its in/out counts (the funnel) and why each ticker was dropped, so the result is
auditable. Stages are plain functions in STAGES — add/reorder without touching the runner.
"""
from __future__ import annotations

import logging
import math
import operator
import threading
import time
import traceback
from concurrent.futures import as_completed
from contextvars import copy_context

from vmi.workspaces import WorkspaceExecutor, workspace
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from vmi import settings, store
from vmi.analysis.trends import falling_streak, trend
from vmi.data import sec, universe
from vmi.rules import RULES, VMIRules
from vmi.scanner import presets

log = logging.getLogger("vmi.scanner")
SCREEN_VERSION = 2
# Tolerate market-data boundaries and the unfinished current month.
MIN_LONG_CHART_MONTHS = 117
MIN_LONG_CHART_DAYS = 3550


@dataclass
class ScanParams:
    universe: str = "us"                 # "us" | "sp500" | "list"
    symbols: list[str] = field(default_factory=list)   # for universe="list" (imported watchlist etc.)
    min_market_cap: float = 2e9
    min_price: float = 5.0
    min_roe: float | None = None         # None = the Step-4 rule profitability.min_roe at run time
    require_ten_year_uptrend: bool = True
    require_steps: list = field(default_factory=list)   # e.g. [1, 2, 4, 5]: drop every stock failing one of these steps
    preset: str = "current"              # which preset the owner chose (recorded with the run)
    rules: dict = field(default_factory=dict)   # scan-only rule overrides {section: {key: value}} (nothing is saved)
    deep_limit: int = 400                # safety cap on deep analyses per run
    workers: int = 4
    include_speculative: bool = True     # keep 50%+ revenue growers even if NI not yet consistent
    skip_no_moat_industries: bool = False  # drop Adam's no-moat industries (airlines, oil & gas, autos ...) before any data is fetched
    runner_ups: bool = False             # also keep the closest misses (they are marked "runner-up", ranked after the real results)
    runner_up_count: int = 15            # how many runner-ups to keep
    runner_up_misses: int = 2            # a runner-up misses at most this many checks of the required steps
    use_cache: bool = True               # reuse a ticker's deep analysis from an earlier scan with the same rules
    cache_hours: float = 8.0             # how old a cached deep analysis may be

    @classmethod
    def from_dict(cls, d: dict | None) -> "ScanParams":
        d = d or {}
        d = presets.resolved_params(d.get("preset", "current"), d)
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class Candidate:
    symbol: str
    name: str = ""
    cik: int | None = None
    market_cap: float = 0.0
    sector: str = ""
    industry: str = ""
    notes: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanState:
    run_id: int | None = None
    stage: str = "idle"
    progress: float = 0.0
    message: str = ""
    funnel: list[dict] = field(default_factory=list)
    dropped: dict[str, str] = field(default_factory=dict)
    results: list[dict] = field(default_factory=list)
    running: bool = False
    started: float = 0.0
    finished: float = 0.0
    error: str = ""


STATE = ScanState()
_lock = threading.Lock()
_workspace_states = {}


def _state():
    key = workspace.get()
    if key is None:
        return STATE
    return _workspace_states.get(key) or _workspace_states.setdefault(key, ScanState())


# ------------------------------------------------------------------------------------------ stages
def _apply_size(cands: list[Candidate], p: ScanParams) -> list[Candidate]:
    """Market-cap and price floors for the S&P 500 and custom-list universes (the full-market list applies them itself).
    Sizes come from the same NASDAQ screener list (one cached request); a ticker it does not know is kept, it cannot be judged."""
    if not cands or (p.min_market_cap <= 0 and p.min_price <= 0):
        return cands
    try:
        known = {r["symbol"].upper(): r for r in universe.us_market()}
    except Exception as exc:                                  # screener down: keep everything rather than scan nothing
        log.warning("size lookup failed (%s): size floors not applied", exc)
        return cands
    out = []
    for c in cands:
        r = known.get(c.symbol.upper()) or known.get(c.symbol.upper().replace("-", "."))
        if r is None:
            out.append(c)
            continue
        c.market_cap = c.market_cap or r.get("market_cap") or 0.0
        if (r.get("market_cap") or 0) < p.min_market_cap:
            _state().dropped[c.symbol] = f"Size: market cap ${(r.get('market_cap') or 0) / 1e9:.1f}B < ${p.min_market_cap / 1e9:g}B"
        elif (r.get("price") or 0) < p.min_price:
            _state().dropped[c.symbol] = f"Size: price ${r.get('price') or 0:.2f} < ${p.min_price:g}"
        else:
            out.append(c)
    return out


def stage_universe(cands: list[Candidate], p: ScanParams, rules: VMIRules = RULES) -> list[Candidate]:
    if p.universe == "list":
        tm = sec.ticker_map()
        return _apply_size([Candidate(s.upper(), (tm.get(s.upper()) or {}).get("name", ""), (tm.get(s.upper()) or {}).get("cik"))
                            for s in p.symbols], p)
    tm = sec.ticker_map()
    if p.universe == "sp500":
        return _apply_size([Candidate(r["symbol"], r["name"], r.get("cik") or (tm.get(r["symbol"]) or {}).get("cik"),
                                      0.0, r.get("sector", ""), r.get("sub_industry", "")) for r in universe.sp500()], p)
    out = []
    for r in universe.us_market():
        if not universe.is_common_stock(r):
            _state().dropped[r["symbol"]] = "not a common stock"
            continue
        if r["market_cap"] < p.min_market_cap or r["price"] < p.min_price:
            continue
        rec = tm.get(r["symbol"]) or tm.get(r["symbol"].replace("-", "."))
        if not rec:
            _state().dropped[r["symbol"]] = "no SEC filer record (foreign/OTC) — use universe=list to force"
            continue
        out.append(Candidate(r["symbol"], r["name"], rec["cik"], r["market_cap"], r["sector"], r["industry"]))
    return out


def stage_no_moat_industry(cands: list[Candidate], p: ScanParams, rules: VMIRules = RULES) -> list[Candidate]:
    """Adam: commodity, airline, auto, shipping, oil & gas ... businesses have no moat. Free and local: runs before any request."""
    if not p.skip_no_moat_industries:
        return cands
    from vmi.analysis.classify import is_no_moat_industry

    out = []
    for c in cands:
        if c.industry and is_no_moat_industry(c.sector, c.industry, rules=rules):
            _state().dropped[c.symbol] = f"Industry: no moat ({c.industry})"
        else:
            out.append(c)
    return out


def _calendar_years(n: int = 6) -> list[int]:
    last_full = date.today().year - 1
    # frames for the latest calendar year fill in through Q1; fall back one year early in the year
    if date.today().month < 4:
        last_full -= 1
    return list(range(last_full - n + 1, last_full + 1))


def _frame_series(concept: str, years: list[int]) -> dict[int, list[float | None]]:
    per_year = {y: sec.frame_concept(concept, f"CY{y}") for y in years}
    ciks = set().union(*[set(d) for d in per_year.values()])
    return {c: [per_year[y].get(c) for y in years] for c in ciks}


def stage_track_record(cands: list[Candidate], p: ScanParams, rules: VMIRules = RULES) -> list[Candidate]:
    if not cands or (1 not in p.require_steps and p.preset not in ("current", "custom")):
        return cands
    years = _calendar_years(6)
    _state().message = f"SEC frames {years[0]}–{years[-1]} (revenue, NI, operating income, CFO, equity)"
    rev = _frame_series("revenue", years)
    ni = _frame_series("net_income", years)
    oi = _frame_series("operating_income", years)
    cfo = _frame_series("cfo", years)
    r = rules.track
    out = []
    for c in cands:
        if c.cik is None:
            out.append(c)          # no frame data path — let the deep stage decide
            continue
        rv = [v for v in rev.get(c.cik, []) if v is not None]
        if len(rv) < 4:
            out.append(c)          # frames incomplete (fiscal-year filers, tag gaps) — defer to deep stage
            c.notes["track"] = "frames incomplete — deferred"
            continue
        rt = trend(rv, r.max_down_years_5y, 4)
        if not rt.consistent:
            growth = (rv[-1] / rv[-2] - 1) if len(rv) >= 2 and rv[-2] > 0 else 0
            _state().dropped[c.symbol] = f"Step 1: revenue {rt.reason}"
            continue
        nv = [v for v in ni.get(c.cik, []) if v is not None]
        ov = [v for v in oi.get(c.cik, []) if v is not None]
        earn_ok = (len(nv) >= 4 and trend(nv, r.max_down_years_5y, 4).consistent) or \
                  (len(ov) >= 4 and trend(ov, r.max_down_years_5y, 4).consistent)
        if not earn_ok:
            growth = (rv[-1] / rv[0]) ** (1 / max(1, len(rv) - 1)) - 1 if rv[0] > 0 else 0
            if p.include_speculative and growth >= rules.speculative.min_revenue_growth:
                c.notes["speculative"] = True
            elif len(nv) >= 4 or len(ov) >= 4:
                _state().dropped[c.symbol] = "Step 1: net income / operating income not consistently increasing"
                continue
        margins = [n / r_ for r_, n in zip(rev.get(c.cik, []), ni.get(c.cik, [])) if r_ and n is not None and r_ > 0]
        if len(margins) >= 5 and falling_streak(margins) >= r.reject_if_margin_falls_n_years - 1:   # Adam: REJECT if margins fell 5 straight years
            _state().dropped[c.symbol] = f"Step 1: net margin fell {falling_streak(margins)} years in a row"
            continue
        c.notes["revenue_cagr"] = rt.cagr
        cv = [v for v in cfo.get(c.cik, []) if v is not None]
        c.notes["cfo_consistent"] = len(cv) >= 4 and trend(cv, r.max_down_years_5y, 4).consistent
        out.append(c)
    return out


def stage_profitability(cands: list[Candidate], p: ScanParams, rules: VMIRules = RULES) -> list[Candidate]:
    if not cands or rules.normalise.enabled or (
        4 not in p.require_steps and p.min_roe is None and p.preset not in ("current", "custom")
    ):
        return cands
    y = _calendar_years(1)[0]
    ni = sec.frame_concept("net_income", f"CY{y}")
    eq = sec.frame_concept("equity", f"CY{y}Q4I")
    out = []
    for c in cands:
        n, e = ni.get(c.cik or -1), eq.get(c.cik or -1)
        if n is None or e is None or e <= 0 or c.notes.get("speculative"):
            out.append(c)          # can't judge cheaply (negative equity from buybacks, banks …) → deep stage
            continue
        roe = n / e
        c.notes["roe_proxy"] = roe
        floor = rules.profitability.min_roe if p.min_roe is None else p.min_roe
        if roe < floor:
            _state().dropped[c.symbol] = f"Step 4: ROE {roe:.1%} < {floor:.0%}"
            continue
        out.append(c)
    return out


def stage_long_term_chart(cands: list[Candidate], p: ScanParams, rules: VMIRules = RULES) -> list[Candidate]:
    if not p.require_ten_year_uptrend or not cands:
        return cands
    import numpy as np
    import yfinance as yf

    out = []
    syms = [c.symbol for c in cands]
    by = {c.symbol: c for c in cands}
    for i in range(0, len(syms), 150):
        chunk = syms[i:i + 150]
        _state().message = f"10-year monthly charts {i + len(chunk)}/{len(syms)}"
        try:
            data = yf.download([s.replace(".", "-") for s in chunk], period="10y", interval="1mo",
                               group_by="ticker", auto_adjust=True, threads=True, progress=False)
        except Exception as exc:
            log.warning("monthly download failed: %s", exc)
            out.extend(by[s] for s in chunk)
            continue
        for s in chunk:
            try:
                sub = data[s.replace(".", "-")] if len(chunk) > 1 else data
                closes = sub["Close"]
                if closes.ndim == 2:
                    closes = closes.iloc[:, 0]
                closes = closes.dropna()
            except Exception:
                out.append(by[s])
                continue
            if len(closes) < MIN_LONG_CHART_MONTHS:   # defer until actual close history can be verified
                by[s].notes["ten_year"] = "insufficient history"
                out.append(by[s])
                continue
            from vmi.analysis.technicals import chart_slope

            sl = chart_slope(closes.values, rules.moat.chart_aspect)
            if sl is None:             # fewer than 60 monthly points: cannot judge, keep it for the deep stage
                by[s].notes["ten_year"] = "insufficient history"
                out.append(by[s])
                continue
            by[s].notes["ten_year_angle"] = sl["angle_deg"]
            by[s].notes["ten_year_return"] = float(closes.iloc[-1] / closes.iloc[0] - 1)
            if sl and sl["angle_deg"] >= rules.moat.ten_year_min_degrees:
                out.append(by[s])
            else:
                _state().dropped[s] = (f"Lesson 6: 10-year chart not in a clear uptrend (fitted line {sl['angle_deg']:.1f} degrees, "
                                    f"needs {rules.moat.ten_year_min_degrees:g})")
    return out


def _step_failures(rep: dict, required: list) -> dict[int, list[str]]:
    from vmi.analysis.pipeline import failed_checks

    steps = {st["step"]: st for st in rep.get("steps", [])}
    return {n: failed_checks(steps[n]) if n in steps else ["not evaluated"]
            for n in dict.fromkeys(map(int, required)) if not steps.get(n, {}).get("passed")}


def failed_required_steps(rep: dict, required: list) -> str | None:
    return "; ".join(f"Step {n}: " + ", ".join(reason.replace("_", " ") for reason in reasons)
                     for n, reasons in _step_failures(rep, required).items()) or None


def misses(rep: dict, required: list) -> int:
    return sum(map(len, _step_failures(rep, required).values()))


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _failed_screen(rep: dict, row: dict, p: ScanParams, rules: VMIRules = RULES) -> str | None:
    """Confirm admission after data fallbacks and pins; the cheap funnel is not evidence of a pass."""
    from vmi.analysis.classify import is_no_moat_industry

    evidence = rep.get("screen_evidence") or {}
    for key, floor in (("market_cap", p.min_market_cap), ("price", p.min_price), ("roe", p.min_roe)):
        value = row.get(key)
        if floor is not None and (key == "roe" or floor > 0) and (not _number(value) or value < floor):
            return f"{'Profitability' if key == 'roe' else 'Size'}: {key.replace('_', ' ')} below {floor:g} or unavailable"
    if p.require_ten_year_uptrend:
        if (evidence.get("chart_months", 0) < MIN_LONG_CHART_MONTHS
                or evidence.get("chart_days", 0) < MIN_LONG_CHART_DAYS):
            return "Chart: insufficient data to verify a 10-year uptrend"
        if evidence.get("ten_year_uptrend") is not True:
            return "Chart: no clear 10-year uptrend"
    if p.skip_no_moat_industries and (evidence.get("no_moat_industry") or is_no_moat_industry(row["sector"], row["industry"], rules=rules)):
        return "Industry: structurally no moat"
    if not p.include_speculative and (row.get("biz_type") == "speculative" or row.get("category") == "speculative_growth"):
        return "Classification: speculative growth excluded"
    if p.preset == "adam_ultra" and row.get("moat_reviewed"):
        st = next((st for st in rep.get("steps", []) if st["step"] == 3), {})
        verdict = (st.get("extra", {}).get("verdict") or {})
        if row.get("moat") != "wide" or verdict.get("passes") is not True or st.get("passed") is not True:
            return "Moat: no passing wide-moat verdict"
    ops = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "=": operator.eq}
    for key, op, target in presets.PRESETS[p.preset].get("criteria", ()):
        value = row.get(key)
        if (op != "=" and not _number(value)) or not ops[op](value, target):
            return f"Preset: {key.replace('_', ' ')} must be {op} {target}"
    return None


def _deep_report(c: Candidate, ov: dict | None, p: ScanParams, rules: VMIRules) -> tuple[dict, bool]:
    """(report, from_cache). The cache key holds everything that changes the answer: ticker, the rules in force, the
    judgement override, which steps are required and how many misses may still get the full analysis."""
    import hashlib
    import json

    from vmi.analysis.pipeline import analyse_ticker
    from vmi.data.cache import get_cache

    allowed = p.runner_up_misses if p.runner_ups else 0
    quick = (list(p.require_steps), allowed) if p.require_steps else None
    strict = p.preset == "adam_ultra"
    key = f"scan:deep:v{SCREEN_VERSION}:" + hashlib.sha1(
        f"{c.symbol}|{rules!r}|{json.dumps(ov, sort_keys=True, default=str)}|{quick}|{strict}".encode()).hexdigest()
    cache = get_cache()
    if p.use_cache:
        hit = cache.get(key, p.cache_hours * 3600)
        if hit:
            return hit, True
    rep = analyse_ticker(c.symbol, with_technicals=True, overrides=ov, rules=rules, quick_reject=quick, strict_screen=strict)
    if p.use_cache:
        try:
            cache.set(key, rep)
        except Exception as exc:                       # an unserialisable report is simply not cached
            log.debug("deep report for %s not cached: %s", c.symbol, exc)
    return rep, False


def stage_deep(cands: list[Candidate], p: ScanParams, rules: VMIRules = RULES) -> list[Candidate]:
    overrides = store.all_overrides()
    todo = [c for c in cands if _scan_flag(overrides, c.symbol) != "exclude"]
    todo.sort(key=lambda c: -(c.market_cap or 0))     # the deep_limit cut keeps the biggest companies
    todo = todo[: p.deep_limit]
    done = hits = 0
    results: list[dict] = []
    near: list[tuple[int, dict, str]] = []

    def work(c: Candidate):
        return c, *_deep_report(c, (overrides.get(c.symbol) or {}).get("data"), p, rules)

    with WorkspaceExecutor(max_workers=p.workers) as ex:
        futs = [ex.submit(work, c) for c in todo]
        for fut in as_completed(futs):
            done += 1
            _state().progress = 0.6 + 0.4 * done / max(1, len(todo))
            try:
                c, rep, cached = fut.result()
            except Exception as exc:
                _state().message = f"deep analysis error: {exc}"
                continue
            hits += cached
            _state().message = f"deep analysis {done}/{len(todo)} — {c.symbol}" + (f" ({hits} from cache)" if hits else "")
            why = failed_required_steps(rep, p.require_steps)
            if rep.get("quick_rejected"):
                _state().dropped[c.symbol] = why or "Deep: incomplete analysis"
                continue
            row = compact(rep, c)
            gate = _failed_screen(rep, row, p, rules)
            if gate:
                _state().dropped[c.symbol] = why or gate
                continue
            if why:
                _state().dropped[c.symbol] = why
                if p.runner_ups and misses(rep, p.require_steps) <= p.runner_up_misses:
                    row.update(runner_up=True, missed=why, misses=misses(rep, p.require_steps))
                    near.append((row["misses"], row, c.symbol))
                continue
            results.append(row)
    results.sort(key=lambda r: (not r["great_business"], -(r.get("margin_of_safety") or -9)))
    kept = {r["symbol"] for r in results}
    near.sort(key=lambda t: (t[0], -t[1]["steps_passed"], -(t[1].get("margin_of_safety") or -9)))
    _state().results = results + [row for _, row, _ in near[: p.runner_up_count]]
    return [c for c in todo if c.symbol in kept]


STAGES: list[tuple[str, Callable[[list[Candidate], ScanParams, VMIRules], list[Candidate]]]] = [
    ("universe", stage_universe),
    ("no_moat_industry", stage_no_moat_industry),
    ("track_record", stage_track_record),
    ("profitability", stage_profitability),
    ("long_term_chart", stage_long_term_chart),
    ("deep", stage_deep),
]


def compact(rep: dict, c: Candidate | None = None) -> dict:
    """Flat, sortable row for the results table (growth, ROE, MOS, category …)."""
    m = rep.get("metrics", {})
    steps = {s["step"]: s["passed"] for s in rep.get("steps", [])}
    tech = rep.get("technicals") or {}
    return {
        "symbol": rep["ticker"], "name": rep.get("name", ""), "sector": rep.get("sector", ""),
        "industry": rep.get("industry", ""), "price": rep.get("price"), "intrinsic_value": rep.get("intrinsic_value"),
        "conservative_value": (rep.get("valuation") or {}).get("conservative_value"),
        "method": (rep.get("valuation") or {}).get("selected"), "margin_of_safety": m.get("margin_of_safety"),
        "projected_growth_5y": (rep.get("estimates") or {}).get("eps_growth_5y"),
        "growth": m.get("growth"), "growth_low": (m.get("growth_sources") or {}).get("low"),
        "growth_avg": (m.get("growth_sources") or {}).get("avg"), "growth_high": (m.get("growth_sources") or {}).get("high"),
        "growth_n_sources": (m.get("growth_sources") or {}).get("n"), "growth_sources": (m.get("growth_sources") or {}).get("sources"), "roe": m.get("roe"), "roe_latest": m.get("roe_latest"), "roic_latest": m.get("roic_latest"), "basis": (m.get("basis") or {}).get("label"), "basis_kind": (m.get("basis") or {}).get("kind"), "roe_avg5": m.get("roe_avg5"), "roe_loss_years": m.get("roe_loss_years"), "roic": m.get("roic"), "net_margin": m.get("net_margin"),
        "pe": m.get("pe"), "peg": m.get("peg"), "dividend_yield": m.get("dividend_yield"), "beta": m.get("beta"),
        "market_cap": m.get("market_cap") or (c.market_cap if c else None), "category": rep.get("category"),
        "style": rep.get("style"), "biz_type": rep.get("biz_type"), "moat": rep.get("moat"), "moat_reviewed": rep.get("moat_reviewed"),
        "great_business": rep.get("great_business"), "undervalued": rep.get("undervalued"),
        "entry_ok": rep.get("entry_ok"), "vmi_pass": rep.get("vmi_pass"),
        "steps_passed": sum(1 for v in steps.values() if v), "steps": steps,
        "normalised": bool((rep.get("normalised") or {}).get("enabled")),
        "trend": (tech.get("daily") or {}).get("state"), "buy_levels": [b["price"] for b in tech.get("buy_levels", [])],
        "entry_reason": tech.get("entry_reason"), "allocation_multiplier": rep.get("allocation_multiplier"),
        "pinned": (c.notes.get("pinned") if c else None),
        "iv_low_confidence": (rep.get("iv_confidence") or {}).get("low"),
        "iv_note": "; ".join((rep.get("iv_confidence") or {}).get("reasons") or []),
    }



# ------------------------------------------------------------------------------------- judgement pins
def _pinned_candidates(cands: list[Candidate]) -> dict[str, Candidate]:
    """Tickers with a human judgement / DB override (e.g. TMO: distorted consensus, Adam keeps it).
    The cheap pre-filters work on raw data and would drop them, so they always reach the deep stage,
    where the full 7-step report (with the override applied) is the honest verdict."""
    from vmi.overrides import pins_in_scanner

    ov = store.all_overrides()
    return {c.symbol: c for c in cands if pins_in_scanner((ov.get(c.symbol) or {}).get("data") or {})}


def _scan_flag(overrides: dict, symbol: str) -> str:
    """Override `scan`: "pin" (always deep-analyse), "exclude" (never show) or ""."""
    return ((overrides.get(symbol) or {}).get("data") or {}).get("scan", "")


def _restore_pinned(cands: list[Candidate], pinned: dict[str, Candidate]) -> list[Candidate]:
    have = {c.symbol for c in cands}
    back = [c for sym, c in pinned.items() if sym not in have]
    for c in back:
        why = _state().dropped.pop(c.symbol, "")
        c.notes["pinned"] = f"judgement override — kept despite pre-filter ({why})" if why else "judgement override"
    return back + cands


# ------------------------------------------------------------------------------------------ runner
def _begin(params: dict | None) -> tuple[ScanParams, VMIRules]:
    p = ScanParams.from_dict(params)
    changes, course = presets.rule_changes(p.preset, p.rules)
    rules = settings.snapshot(changes, course_defaults=course)
    customized = any(getattr(p, k) != v for k, v in presets.PRESETS[p.preset]["params"].items()) or bool(p.rules)
    with _lock:
        if _state().running:
            raise RuntimeError("a scan is already running")
        with store.session() as s:
            row = store.ScanRun(universe=p.universe, params={**p.__dict__, "screen_version": SCREEN_VERSION,
                                "customized": customized}, status="running")
            s.add(row)
            s.commit()
            run_id = row.id
        _state().__init__()
        _state().run_id = run_id
        _state().running, _state().started = True, time.time()
    return p, rules


def run(params: dict | None = None) -> dict:
    return _execute(*_begin(params))


def _execute(p: ScanParams, rules: VMIRules) -> dict:
    cands: list[Candidate] = []
    pinned: dict[str, Candidate] = {}
    try:
        for i, (name, fn) in enumerate(STAGES):
            _state().stage = name
            _state().progress = min(0.6, i / max(1, len(STAGES) - 1) * 0.6)
            t0 = time.time()
            n_in = len(cands)
            if name == "deep":
                cands = _restore_pinned(cands, pinned)
            cands = fn(cands, p, rules)
            if name == "universe":
                pinned = _pinned_candidates(cands)
            _state().funnel.append({"stage": name, "in": n_in, "out": len(cands), "secs": round(time.time() - t0, 1)})
        status = "done"
    except Exception as exc:
        _state().error = f"{type(exc).__name__}: {exc}"
        log.error("scan failed: %s", traceback.format_exc())
        status = "error"
    finally:
        _state().finished = time.time()
        _state().stage = status
        _state().progress = 1.0
        with store.session() as s:
            row = s.get(store.ScanRun, _state().run_id)
            row.finished_at, row.status, row.funnel, row.results = store.now(), status, \
                {"stages": _state().funnel, "dropped_count": len(_state().dropped), "error": _state().error}, _state().results
            s.commit()
        _state().running = False
    return status_dict()


def start_background(params: dict | None = None) -> dict:
    args = _begin(params)
    status = status_dict()
    threading.Thread(target=copy_context().run, args=(_execute, *args), daemon=True, name="vmi-scan").start()
    return status


def status_dict() -> dict:
    return {"run_id": _state().run_id, "running": _state().running, "stage": _state().stage, "progress": round(_state().progress, 3),
            "message": _state().message, "funnel": _state().funnel, "n_results": sum(not row.get("runner_up") for row in _state().results), "error": _state().error,
            "elapsed": round(((time.time() if _state().running else (_state().finished or time.time())) - _state().started), 1) if _state().started else 0}


def latest_results(run_id: int | None = None) -> dict:
    with store.session() as s:
        from sqlalchemy import select
        q = select(store.ScanRun).order_by(store.ScanRun.id.desc())
        if run_id:
            q = select(store.ScanRun).where(store.ScanRun.id == run_id)
        row = s.scalar(q.limit(1))
        if not row:
            return {"run_id": None, "results": [], "funnel": []}
        return {"run_id": row.id, "results": row.results, "funnel": (row.funnel or {}).get("stages", []),
                "params": row.params, "status": row.status}


# ------------------------------------------------------------------------------------------ saved scans
def save_run(run_id: int, name: str) -> dict:
    """Keep a finished scan under a name (its results stay loadable from the scanner page). The name rides in the run's params."""
    with store.session() as s:
        row = s.get(store.ScanRun, run_id)
        if row is None:
            raise ValueError(f"no scan run {run_id}")
        row.params = {**(row.params or {}), "saved_name": name.strip() or f"Scan {run_id}"}
        s.commit()
        return {"run_id": run_id, "name": row.params["saved_name"]}


def unsave_run(run_id: int) -> None:
    with store.session() as s:
        row = s.get(store.ScanRun, run_id)
        if row is not None:
            row.params = {k: v for k, v in (row.params or {}).items() if k != "saved_name"}
            s.commit()


def list_saved() -> list[dict]:
    with store.session() as s:
        from sqlalchemy import select
        rows = s.scalars(select(store.ScanRun).order_by(store.ScanRun.id.desc())).all()
        return [{"run_id": r.id, "name": r.params["saved_name"], "preset": r.params.get("preset"), "universe": r.universe,
                 "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                 "n_results": sum(1 for x in (r.results or []) if not x.get("runner_up")),
                 "n_runner_ups": sum(1 for x in (r.results or []) if x.get("runner_up"))}
                for r in rows if (r.params or {}).get("saved_name")]


def dropped_reasons(limit: int = 2000) -> dict[str, str]:
    return dict(list(_state().dropped.items())[:limit])
