"""Single-ticker VMI analysis: data → classification → Steps 1–5 → valuation (Step 6) → technicals (Step 7).

The one function the API, scanner deep-pass, watchlists and calibration all call, so behaviour is identical
everywhere. Per-ticker judgement overrides come in `overrides`; every key is declared in vmi/overrides.py.
"""
from __future__ import annotations

from typing import Any

from vmi.analysis.iv_confidence import iv_confidence
from vmi.analysis.consistency import consistent, is_turnaround
from vmi.analysis import steps as S
from vmi.analysis import technicals as T
from vmi.analysis.classify import BizType, classify, sector_bucket
from vmi.analysis.valuation.growth import GrowthControls, collect_sources
from vmi.analysis.valuation.methods import ValuationContext
from vmi.analysis.valuation.selector import value_company
from vmi.data import market
from vmi.data.estimates import get_estimates
from vmi.data.fundamentals import resolve
from vmi.overrides import describe
from vmi.rules import RULES, VMIRules


def growth_rate(f, est) -> float | None:
    """Growth used for portfolio buckets: consensus 5y EPS growth, else revenue CAGR."""
    if est.eps_growth_5y is not None:
        return est.eps_growth_5y
    rev = f.series("revenue")[-6:]
    if len(rev) >= 3 and rev[0] > 0 and rev[-1] > 0:
        return (rev[-1] / rev[0]) ** (1 / (len(rev) - 1)) - 1
    return None


def displayed_growth(est, controls, ov_growth, val, f) -> float | None:
    """Growth shown in the scanner and used for the category/style: the LOWEST usable analyst estimate (the owner's
    default, one outlier source cannot inflate it), or the human's own growth input when one is set. Falls back to the
    growth the valuation used, then to the plain consensus / revenue CAGR."""
    if ov_growth is not None:
        return ov_growth
    srcs = collect_sources(est, controls)
    if srcs:
        return min(srcs.values())
    sel = (val.methods or {}).get(val.selected) if val else None
    g = ((sel.inputs if sel else {}) or {}).get("growth_1_5")
    return g if g is not None else growth_rate(f, est)


def _growth_spread(est, controls) -> dict:
    """Lowest / average / highest usable 5-year growth estimate and each source (scanner growth-profile filters)."""
    srcs = collect_sources(est, controls)
    if not srcs:
        return {"low": None, "avg": None, "high": None, "n": 0, "sources": {}}
    v = list(srcs.values())
    return {"low": min(v), "avg": sum(v) / len(v), "high": max(v), "n": len(v), "sources": srcs}


def displayed_roe(f) -> tuple[float | None, str]:
    """Latest ROE for display. Negative equity from buybacks (MCD, YUM, BKNG): ROE is not meaningful ("effectively
    infinite, very good", Master doc l.1230), so show nothing instead of a stale or absurd number."""
    equity = f.latest.get("equity")
    if equity is not None and equity <= 0:
        return None, "negative equity from buybacks: ROE not meaningful (Adam: effectively infinite)"
    roe = f.ratios.get("roe", [])
    return (roe[-1].value if roe else None), ""


def category(biz: BizType, growth: float | None, f, rules: VMIRules = RULES) -> str:
    """Lesson 8 portfolio categories."""
    if biz == BizType.SPECULATIVE:
        return "speculative_growth"
    if biz == BizType.REIT:
        return "dividend"
    if biz == BizType.CYCLICAL and not (consistent(f, "net_income", rules) and consistent(f, "cfo", rules)):
        # Adam's deep cyclicals are defined by profits that swing ("make money, lose money", l.2871); an industry
        # code alone is not enough (Linde is basic materials yet "pretty predictable", l.2740).
        return "deep_cyclical"
    if is_turnaround(f, rules):
        return "turnaround"
    if growth is not None and growth >= rules.growth.large_growth_threshold:
        return "large_growth"
    if growth is not None and growth >= rules.growth.growth_stock_threshold:
        return "growth"
    return "predictable"


def failed_checks(step: dict) -> list[str]:
    """Names of the checks that failed in one step dict ([] when the step passed)."""
    return [c["name"] for c in step.get("checks", []) if c.get("passed") is False] or ([] if step.get("passed") else ["failed"])


def classify_business(f, est, ov: dict, rules: VMIRules = RULES) -> BizType:
    """Business type from the statements, estimates and the optional `biz_type` override."""
    rev = f.series("revenue")
    rg = (rev[-1] / rev[-2] - 1) if len(rev) >= 2 and rev[-2] > 0 else None
    prof = sum(1 for v in f.series("net_income")[-5:] if v > 0)
    return classify(f.sic, f.sic_description, est.sector or f.sector, est.industry or f.industry, rg, prof,
                    override=ov.get("biz_type"), rules=rules)


def build_context(f, est, price: float, hist, ov: dict, rules: VMIRules = RULES) -> ValuationContext:
    """The valuation inputs for one stock: statements + estimates + price, with every per-ticker override applied."""
    return ValuationContext(f, est, price, hist, rules,
                            growth_override=ov.get("growth"), growth_controls=growth_controls(ov),
                            growth_6_10_override=ov.get("growth_6_10"),
                            growth_11_20_override=ov.get("growth_11_20"), discount_override=ov.get("discount_rate"),
                            base_cf_override=ov.get("base_cf"), base_period=ov.get("base_period"),
                            beta_override=ov.get("beta"), shares_override=ov.get("shares"),
                            cash_override=ov.get("cash"), debt_override=ov.get("debt"),
                            haircut_override=ov.get("iv_haircut"))


def analyse_ticker(ticker: str, *, with_technicals: bool = True, overrides: dict | None = None,
                   rules: VMIRules = RULES, quick_reject: tuple[list[int], int] | None = None,
                   strict_screen: bool = False) -> dict[str, Any]:
    """The full 7-step report. `quick_reject=(required_steps, allowed_misses)` is the scanner's speed-up: the steps that need only
    the statements and estimates (1, 2, 4, 5) are judged first and, when the required ones miss by more than `allowed_misses`
    checks, a short {"quick_rejected": True, "steps": [...]} is returned before any price, chart or valuation work is done.
    Never used for a stock with a judgement override (those always get the full analysis)."""
    ticker = ticker.upper().strip()
    ov = overrides or {}
    f = resolve(ticker)
    if f is None:
        raise ValueError(f"No fundamentals found for {ticker} from any source")
    est = get_estimates(ticker)
    biz = classify_business(f, est, ov, rules)
    if quick_reject and not ov:
        required, allowed = quick_reject
        early = {1: S.step1_track_record(f, biz, rules), 2: S.step2_growth(est, f, rules),
                 4: S.step4_profitability(f, biz, rules), 5: S.step5_debt(f, biz, est, rules)}
        judged = [early[n].to_dict() for n in sorted(early) if n in [int(x) for x in required]]
        if sum(len(failed_checks(d)) for d in judged if not d["passed"]) > allowed:
            return {"ticker": ticker, "quick_rejected": True, "steps": judged}
    price = market.last_price(ticker) or 0.0
    hist = market.history(ticker, "10y")  # always: historical P/B, P/S valuations need it (cached)

    close = hist["close"].dropna() if hist is not None and not hist.empty else ()
    chart_days = (close.index[-1] - close.index[0]).days if len(close) >= 2 else 0
    sl = T.ten_year_slope(hist, rules.moat.chart_aspect) if hist is not None and not hist.empty else None
    ten_up = sl["angle_deg"] >= rules.moat.ten_year_min_degrees if sl else None

    s1 = S.step1_track_record(f, biz, rules)
    s2 = S.step2_growth(est, f, rules)
    s3 = S.step3_moat(f, est, ten_up, biz, ov, rules, ten_year_return=_ten_year_return(hist),
                      ten_year_angle=sl["angle_deg"] if sl else None)
    s4 = S.step4_profitability(f, biz, rules)
    s5 = S.step5_debt(f, biz, est, rules)

    ctx = build_context(f, est, price, hist, ov, rules)
    val = value_company(ctx, biz, ov.get("method"))
    iv = ov.get("iv_override") or val.intrinsic_value
    if ov.get("conservative_override"):
        val.conservative_value = ov["conservative_override"]
    s6 = S.step6_price(price, iv, val.conservative_value)

    tech_dict = None
    if with_technicals and hist is not None and not hist.empty:
        tech = T.analyse(hist, intrinsic_value=iv, rules=rules.technical, moat_rules=rules.moat)   # buy levels must sit below IV
        tech_dict = tech.to_dict()
        tech_dict.pop("levels", None)
        if ov.get("buy_levels"):
            tech_dict["buy_levels"] = [{"tranche": i, "price": p, "source": "judgement override", "touches": None,
                                        "confirmed": True} for i, p in enumerate(ov["buy_levels"], 1)]
    s7 = S.step7_entry(tech_dict or {})
    g = displayed_growth(est, ctx.growth_controls, ov.get("growth"), val, f)
    cat = ov.get("category") or category(biz, g, f, rules)
    s1.notes += [w for w in f.warnings if w.startswith("revenue restated")]  # evidence for the reviewer
    if not strict_screen:
        _turnaround_exception(s1, s3, cat)
    if rules.normalise.enabled:                      # make it unmistakable on every normalised step
        for st in (s1, s4, s5):
            st.extra["normalised"] = rules.normalise.years
    step_ov = {k: v for k, v in ov.items() if not (strict_screen and k in {"step1", "step2", "step4", "step5"} and v == "pass")}
    steps = _apply_step_overrides([s1, s2, s3, s4, s5, s6, s7], step_ov)
    s1, s2, s3, s4, s5, s6, s7 = steps

    great = all(s.passed for s in (s1, s2, s3, s4, s5))
    moat_reviewed = bool(s3.extra.get("reviewed")) or ov.get("step3") in ("pass", "fail")
    moat = S.moat_grade(s3)
    alloc = 1.0
    if cat in ("speculative_growth", "turnaround"):
        alloc = rules.portfolio.speculative_multiplier
    elif moat == "narrow":
        alloc = rules.portfolio.narrow_moat_multiplier
    if ov.get("allocation_multiplier") is not None:
        alloc = ov["allocation_multiplier"]
    roe, roe_note = displayed_roe(f)
    # One number, one meaning: the scanner row and the analysis page show the SAME value the steps judged (the multi-year average when
    # normalise is on, else the latest fiscal year), with its basis named in `metrics["basis"]`.
    def judged(step, name):
        return next((c.value for c in step.checks if c.name == name and isinstance(c.value, (int, float))), None)
    basis = "avg" if rules.normalise.enabled else "latest"
    roe_latest = roe
    if (j := judged(s4, "roe")) is not None:
        roe = j
    roic_latest = (f.ratios.get("roic") or [None])[-1]
    roic_latest = roic_latest.value if roic_latest else None
    net_margin_judged = judged(s1, "net_margin_stable")
    roe_hist = [x.value for x in f.ratios.get("roe", [])][-5:]       # what a normalised Step 4 averages over
    roic = f.ratios.get("roic", [])
    metrics = {
        "growth": g, "growth_sources": _growth_spread(est, ctx.growth_controls), "eps_growth_5y": est.eps_growth_5y, "revenue_cagr": s1.checks[0].value,
        "roe": roe, "roe_latest": roe_latest, "roe_note": roe_note,
        "basis": {"label": f"{rules.normalise.years}-year average" if basis == "avg" else "latest fiscal year", "kind": basis},
        "roe_avg5": (sum(roe_hist) / len(roe_hist)) if len(roe_hist) >= 3 else None,
        "roe_loss_years": sum(1 for v in roe_hist if v < 0), "roic": judged(s4, "roic") if judged(s4, "roic") is not None else (roic[-1].value if roic else None), "roic_latest": roic_latest,
        "pe": est.pe, "peg": est.peg, "dividend_yield": est.dividend_yield, "beta": est.beta,
        "margin_of_safety": (iv - price) / iv if iv and price else None,
        "net_margin": net_margin_judged if net_margin_judged is not None else ((f.last("net_income") / f.last("revenue")) if f.last("revenue") else None),
        "market_cap": (est.extra.get("yahoo") or {}).get("market_cap"),
    }
    return {
        "ticker": ticker, "name": f.name or (est.extra.get("yahoo") or {}).get("name", ""), "price": price,
        "sector": est.sector or f.sector, "industry": est.industry or f.industry,
        "sector_bucket": sector_bucket(est.sector or f.sector), "biz_type": biz.value, "category": cat,
        "style": "growth" if (g or 0) >= rules.growth.growth_stock_threshold else "defensive",
        "moat": moat, "allocation_multiplier": alloc,
        "great_business": great, "undervalued": s6.passed, "entry_ok": s7.passed,
        # the moat is discretionary: a buy signal needs a reviewed moat (verdict or forced step-3 verdict)
        "moat_reviewed": moat_reviewed,
        "vmi_pass": great and s6.passed and s7.passed and moat_reviewed,
        "watchlist_candidate": great and not s6.passed,
        "steps": [s.to_dict() for s in (s1, s2, s3, s4, s5, s6, s7)],
        "normalised": {"enabled": rules.normalise.enabled, "years": rules.normalise.years},
        "valuation": val.to_dict(), "iv_confidence": _iv_confidence(val, g, f, ov, rules),
        "intrinsic_value": iv, "volatility": T.volatility_profile(hist, est.beta) if hist is not None and not hist.empty else None, "technicals": tech_dict, "metrics": metrics,
        "screen_evidence": {"ten_year_uptrend": ten_up, "chart_days": chart_days,
                            "chart_months": sl["months"] if sl else 0,
                            "no_moat_industry": s3.checks[0].passed is False},
        "estimates": {k: v for k, v in est.to_dict().items() if k != "extra"},
        "data": {"provenance": f.provenance, "completeness": f.meta.get("completeness"), "warnings": f.warnings,
                 "latest_date": f.latest_date, "currency": f.currency},
        "overrides": ov,
        "overrides_applied": describe(ov),
    }


def _iv_confidence(val, growth, f, ov, rules) -> dict:
    """The low-confidence flag; meaningless once the owner has typed the IV himself."""
    if ov.get("iv_override"):
        return {"low": False, "ratio": None, "reasons": []}
    return iv_confidence({k: r.to_dict() for k, r in val.methods.items()}, val.selected, growth,
                         f.ttm.get("fcf") or f.last("fcf"), f.ttm.get("net_income") or f.last("net_income"),
                         (f.series("net_income") or [None])[-1], rules.valuation)


def growth_controls(ov: dict) -> GrowthControls:
    """Per-ticker growth-input choices from the overrides (vmi/overrides.py: Growth group)."""
    return GrowthControls(source=ov.get("growth_source") or None, blend=ov.get("growth_blend") or None,
                          exclude=tuple(ov.get("exclude_sources") or ()), extra=dict(ov.get("extra_sources") or {}))


def _turnaround_exception(s1, s3, cat: str) -> None:
    """Adam's Category 7 (turnaround): a great business whose profits fell temporarily; the one requirement he
    states is that 'the economic moat must remain intact'. So Step 1's profit-consistency checks are waived when
    the reviewer has confirmed the moat. The category's reduced position size (½ or ⅓) applies separately."""
    if s1.passed or cat != "turnaround":
        return
    verdict = s3.extra.get("verdict") or {}
    if verdict.get("passes"):
        s1.passed = True
        s1.notes.append("Turnaround (Adam, Category 7): profits fell temporarily and the reviewed moat is intact, so the "
                        "profit-consistency checks are waived. Buy only at ½–⅓ of a normal position.")


def _ten_year_return(hist) -> float | None:
    if hist is None or hist.empty:
        return None
    close = hist["close"].dropna()
    if len(close) < 2 or (close.index[-1] - close.index[0]).days < 9 * 365 or close.iloc[0] <= 0:
        return None
    return float(close.iloc[-1] / close.iloc[0] - 1)


def _apply_step_overrides(steps: list, ov: dict) -> list:
    """`stepN: pass|fail` overrides force a step's verdict; the reason lives in the override note."""
    for s in steps:
        forced = ov.get(f"step{s.step}")
        if forced in ("pass", "fail"):
            s.passed = forced == "pass"
            s.notes.append(f"verdict forced to {forced.upper()} by judgement override"
                           + (f": {ov['note']}" if ov.get("note") else ""))
    return steps
