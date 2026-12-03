"""The VMI 7-step formula (Part VI) as composable, individually testable checks.

Each step returns a StepResult(passed, score 0..1, checks[], notes[]). Business-type exceptions are
applied inside each step (banks ignore CFO in Step 1, no ROIC for banks/insurers/utilities in Step 4,
CET1 for banks / gearing for REITs in Step 5 …). The moat (Step 3) is a discretionary judgement: the code
gathers the evidence Adam's grade table looks at and a reviewer checklist; the verdict is recorded by a person
or an AI via the overrides moat_grade / moat_sources / moat_score (vmi/overrides.py). Until then the step shows
a clearly labelled data hint, and the final "VMI buy" signal requires a reviewed moat.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

from vmi.analysis.classify import BizType, is_no_moat_industry
from vmi.analysis import moat_evidence as ME
from vmi.analysis.consistency import series_trend
from vmi.analysis import negative_equity
from vmi.analysis.trends import falling_streak, mean
from vmi.data.models import Estimates, Fundamentals
from vmi.rules import RULES, VMIRules


@dataclass
class Check:
    name: str
    passed: bool | None          # None = not applicable / informational
    value: Any = None
    threshold: Any = None
    note: str = ""
    help: str = ""               # plain-language guidance: what Adam says and how to read this row

    def to_dict(self):
        return asdict(self)


@dataclass
class StepResult:
    step: int
    title: str
    passed: bool
    score: float
    checks: list[Check] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # step-specific structured data (e.g. the moat review)

    def to_dict(self):
        d = asdict(self)
        return d


def _finish(step: int, title: str, checks: list[Check], notes: list[str] | None = None,
            required: set[str] | None = None) -> StepResult:
    applicable = [c for c in checks if c.passed is not None]
    score = sum(1 for c in applicable if c.passed) / len(applicable) if applicable else 0.0
    req = [c for c in applicable if required is None or c.name in required]
    passed = bool(req) and all(c.passed for c in req)
    return StepResult(step, title, passed, round(score, 3), checks, notes or [])


MOAT_HELP = {
    "industry_structure": "Adam never invests in commodity businesses, airlines, auto makers, property developers, construction, shipping or "
                          "oil & gas (no moat: customers buy on price). PASS only means the industry is not on that list; it says nothing "
                          "about this company's moat.",
    "ten_year_chart": "Adam's quick sign: a clear uptrend on the 10-year chart usually means a strong moat, a downtrend means no competitive "
                      "advantage. We draw the straight line through the log price chart and measure how steeply it slopes; a degree or two "
                      "is noise, the bar is set in Settings (moat.ten_year_min_degrees).",
    "margins": "Adam: a WIDE moat has very high profit margins and a consistent rise in sales and profits; NARROW has average margins; NO moat "
               "has low margins because customers buy on price. He gives no numbers, so read the shape: high and steady or rising = good; "
               "big swings = a cycle or unstable pricing, not a moat. Compare with the closest competitors in the peer table.",
    "pricing_power_through_inflation": "Pricing power = it can raise prices without losing customers (wide moat). Test: did the margin hold "
                                       "through the 2021-23 cost inflation compared with the years before. Held = evidence for pricing power.",
    "recurring_revenue": "Switching costs are one of Adam's five moat sources: customers locked in by contracts, data or habit. Deferred "
                         "revenue or backlog that is large and growing against sales hints at it.",
    "reinvestment_intensity": "Economies of scale (another of the five sources): R&D, SG&A and capex shrinking as a share of sales while revenue "
                              "grows means the company spreads fixed costs better than rivals.",
    "scale": "Adam wants the TOP DOG of its industry, not a minor player. Compare revenue and market cap with the closest competitors in "
             "the peer table below; if there is no clear leader, he says forget it.",
}


def _margin_reading(series: dict) -> str:
    """One factual sentence about the shape of a margin history (no invented thresholds)."""
    vals = [series[y] for y in sorted(series)][-6:]
    if len(vals) < 3:
        return ""
    lo, hi, last = min(vals), max(vals), vals[-1]
    swing = (hi - lo) * 100
    shape = ("swung widely (a cycle or unstable pricing, hard to call a moat)" if swing > 20 else
             "moved moderately" if swing > 8 else "stayed steady")
    trend_word = "rising" if vals[-1] > vals[0] + 0.02 else "falling" if vals[-1] < vals[0] - 0.02 else "about flat"
    return f"Reading: ranged {lo:.0%} to {hi:.0%} over {len(vals)} years ({swing:.0f} points), {shape}; overall {trend_word}, latest {last:.0%}."


def _ratio_vals(f: Fundamentals, name: str, n: int = 6) -> list[float]:
    return [p.value for p in f.ratios.get(name, []) if p.end != "TTM"][-n:]


def _ratio_now(f: Fundamentals, name: str, rules: VMIRules = RULES) -> float | None:
    """Latest ratio, or (rules.normalise) the average of the last N fiscal years' ratios."""
    pts = f.ratios.get(name, [])
    if not pts:
        return None
    n = rules.normalise
    if n.enabled:
        vals = _ratio_vals(f, name, n.years)
        if vals:
            return mean(vals)
    return pts[-1].value


def _level(f: Fundamentals, concept: str, rules: VMIRules = RULES, balance: bool = False) -> float | None:
    """Latest value of a statement line, or (rules.normalise) its average over the last N fiscal years."""
    n = rules.normalise
    if n.enabled:
        vals = f.series(concept)[-n.years:]
        if vals:
            return mean(vals)
    return f.latest.get(concept) if balance else f.last(concept)


def _norm_note(rules: VMIRules) -> str:
    n = rules.normalise
    return f"(NORMALISED) average of the last {n.years} fiscal years, not the latest year" if n.enabled else ""


# ------------------------------------------------------------------------------------------ STEP 1
def step1_track_record(f: Fundamentals, biz: BizType, rules: VMIRules = RULES) -> StepResult:
    r = rules.track
    checks: list[Check] = []
    notes: list[str] = []
    rev = series_trend(f, "revenue", rules)
    checks.append(Check("revenue_consistent", rev.consistent, rev.cagr, "uptrend ≥5y", rev.reason))
    ni = series_trend(f, "net_income", rules)
    oi = series_trend(f, "operating_income", rules)
    ni_ok = ni.consistent or oi.consistent
    checks.append(Check("earnings_consistent", ni_ok, ni.cagr if ni.consistent else oi.cagr,
                        "NI (or operating income) uptrend",
                        ni.reason if ni.consistent else f"NI: {ni.reason}; operating income: {oi.reason}"))
    ignore_cfo = biz in (BizType.BANK, BizType.CYCLICAL, BizType.INSURANCE, BizType.ASSET_MANAGER)
    cfo = series_trend(f, "cfo", rules)
    checks.append(Check("cfo_consistent", None if ignore_cfo else cfo.consistent, cfo.cagr, "uptrend ≥5y",
                        ("ignored for " + biz.value) if ignore_cfo else cfo.reason))
    # margins
    rev_s = {p.end: p.value for p in f.annual.get("revenue", [])}
    for label, concept in (("gross_margin", "gross_profit"), ("net_margin", "net_income")):
        pts = [(p.end, p.value / rev_s[p.end]) for p in f.annual.get(concept, []) if rev_s.get(p.end)]
        m = [v for _, v in pts][-6:]
        strict = r.margin_tolerance == 0 and (label == "net_margin" or bool(pts))
        if len(m) < (6 if strict else 3) or (strict and pts[-1][0] != max(rev_s)):
            checks.append(Check(f"{label}_stable", False if strict else None, None, "",
                                "needs latest FY and five prior margins" if strict else "not reported (n/a for this business)"))
            continue
        avg5 = mean(m[-6:-1])
        cur = mean(m[-rules.normalise.years:]) if rules.normalise.enabled else m[-1]
        streak = falling_streak(m)
        holds = cur >= avg5 if strict else (avg5 <= 0 or cur >= avg5 * (1 - r.margin_tolerance))
        ok = streak < r.reject_if_margin_falls_n_years - 1 and holds
        checks.append(Check(f"{label}_stable", ok, round(cur, 4), f"≥ 5y avg {avg5:.1%} (−{r.margin_tolerance:.0%} tol)",
                            "; ".join(x for x in (f"falling {streak} yrs in a row" if streak >= 2 else "", _norm_note(rules)) if x)))
    # Speculative-growth exception (half allocation)
    if biz == BizType.SPECULATIVE and rules.speculative.step1_exception:
        q_cfo = [p.value for p in f.quarterly.get("cfo", [])[-2:]]
        q_ni = [p.value for p in f.quarterly.get("net_income", [])[-2:]]
        turned = bool(q_cfo and q_cfo[-1] > 0) and bool(q_ni and q_ni[-1] > 0)
        checks.append(Check("speculative_turned_positive", turned, {"cfo_q": q_cfo, "ni_q": q_ni},
                            "latest quarter CFO & NI > 0", "speculative exception → half allocation"))
        notes.append("Speculative growth exception: needs strong moat; size at ½ normal allocation.")
        return _finish(1, "Consistent track record", checks, notes,
                       required={"revenue_consistent", "speculative_turned_positive"})
    required = {"revenue_consistent", "earnings_consistent", "cfo_consistent", "gross_margin_stable", "net_margin_stable"}
    return _finish(1, "Consistent track record", checks, notes, required)


# ------------------------------------------------------------------------------------------ STEP 2
HIGH_GROWTH_THEMES = {
    "AI & robotics": ("semiconductor", "software", "robot", "artificial intelligence", "cloud", "internet content"),
    "AI energy infrastructure": ("utilities - independent power", "electrical equipment", "nuclear", "renewable",
                                 "power producers"),
    "Healthcare (aging)": ("medical", "health", "biotech", "drug manufacturers", "diagnostics", "healthcare"),
    "Digital payments": ("credit services", "transaction", "payment", "financial data"),
    "Cybersecurity": ("software - infrastructure", "security", "cyber"),
    "New space economy": ("aerospace", "satellite", "space"),
}


def themes_for(industry: str, sector: str = "") -> list[str]:
    blob = f"{industry} {sector}".lower()
    return [t for t, keys in HIGH_GROWTH_THEMES.items() if any(k in blob for k in keys)]


def step2_growth(est: Estimates, f: Fundamentals, rules: VMIRules = RULES) -> StepResult:
    g5, g1 = est.eps_growth_5y, est.eps_growth_next_year
    rg = est.revenue_growth_next_year
    checks = [Check("projected_growth_positive", (g5 if g5 is not None else g1 if g1 is not None else rg or -1) > rules.growth.min_projected_growth,
                    g5 if g5 is not None else g1, "> 0", f"sources: {est.sources}"),
              Check("next_year_growth", None if g1 is None else g1 > 0, g1, "> 0 (informational)")]
    th = themes_for(est.industry or f.industry, est.sector or f.sector)
    notes = [f"High-growth theme(s): {', '.join(th)}"] if th else []
    return _finish(2, "Positive projected growth", checks, notes, {"projected_growth_positive"})


# ------------------------------------------------------------------------------------------ STEP 3
MOAT_SOURCES = {
    "brand": "Strong brand / brand monopoly: first name people think of; loyal even when pricier",
    "pricing_power": "Pricing power (use this instead of brand when 'brand' does not fit the company): can raise prices every year without losing customers or share. Counts as the SAME first source as brand",
    "switching_costs": "High switching costs: costly or risky to leave (ecosystems, embedded enterprise software)",
    "network_effect": "Network effect: more users make it better for every user (marketplaces, social, payments)",
    "barriers": "High barriers to entry: regulation, licences, patents, security clearances",
    "scale": "Economies of scale: so big that competing is almost impossible",
}
MOAT_QUESTIONS = (
    "Pricing power: can it raise prices every year without losing customers or market share? Yes = wide; no / must discount = narrow at best.",
    "Are the closest competitors clearly weaker? Invest in the top dog of the industry; no clear leader = forget it.",
    "Could a bigger competitor kill it within 1–3 years (no moat), is it safe for 10+ years (narrow), or 20 years (wide)?",
    "Adam wants at least 3 of the 5 sources and an overall score of 7/10 or more (6/10 is not strong enough).",
)


def moat_verdict(review: dict | None, rules: VMIRules = RULES) -> dict | None:
    """The reviewer's verdict from the overrides (moat_grade / moat_sources / moat_score, or the legacy `moat`).

    Adam's tests, all of which must hold for whatever the reviewer supplied: grade wide or narrow (never none),
    at least `min_sources` of the five sources, score at least `min_ai_score` (6/10 is 'not strong enough').
    Wide vs narrow is the reviewer's own call (the pricing-power test); sources and scores never imply it."""
    r = dict(review or {})
    legacy = r.get("moat") if isinstance(r.get("moat"), dict) else {}
    grade = r.get("moat_grade") or legacy.get("grade")
    sources = list(r.get("moat_sources") or legacy.get("sources") or [])
    score = r.get("moat_score")
    if not (grade or sources or score is not None):
        return None
    m = rules.moat
    slots = {"brand" if x == "pricing_power" else x for x in sources}     # brand OR pricing power is ONE source (owner 2026-11-19)
    tests = [t for t in (grade in ("wide", "narrow") if grade else None,
                         len(slots) >= m.min_sources if sources else None,
                         score >= m.min_ai_score if score is not None else None) if t is not None]
    return {"grade": grade, "sources": sources, "score": score, "passes": all(tests)}


def step3_moat(f: Fundamentals, est: Estimates, ten_year_uptrend: bool | None, biz: BizType,
               review: dict | None = None, rules: VMIRules = RULES,
               ten_year_return: float | None = None, ten_year_angle: float | None = None) -> StepResult:
    """Step 3 as Adam teaches it. The moat is a judgement, so the PASS comes from the reviewer's verdict.

    Until a verdict exists, only his two stated shortcuts decide the provisional result: never a no-moat industry
    (commodities, airlines, autos, developers, construction, shipping, oil & gas) and no 10-year downtrend. Every
    other signal is shown as information (no pass/fail) because he gives no thresholds for them."""
    no_moat_ind = is_no_moat_industry(est.industry, f.industry, f.sic_description, rules=rules)
    mcap = ((est.extra or {}).get("yahoo") or {}).get("market_cap")
    history, switching, intens = ME.margin_history(f), ME.switching_costs(f), ME.intensity(f)
    pricing = ME.pricing_power(f, rules)
    checks = [
        Check("industry_structure", not no_moat_ind, est.industry or f.industry or f.sic_description,
              "not a structurally no-moat industry (Adam's list)", "", MOAT_HELP["industry_structure"]),
        Check("ten_year_chart", ten_year_uptrend, None if ten_year_return is None else round(ten_year_return, 3),
              "clear 10-year uptrend = moat present; downtrend = no competitive advantage (Adam)",
              "value = 10-year price return" + ("" if ten_year_angle is None else
                  f"; the straight line through the log chart slopes {ten_year_angle:.1f} degrees (needs {rules.moat.ten_year_min_degrees:g}+)"),
              MOAT_HELP["ten_year_chart"]),
    ]
    for label, series in history.items():  # information: Adam gives no numbers for 'very high' vs 'average' margins
        values = [series[y] for y in sorted(series)]
        checks.append(Check(label.replace(" ", "_").replace("-", "_"), None, round(values[-1], 3),
                            "wide: very high margins · narrow: average · none: low (Adam, no figures)",
                            ", ".join(f"{y}: {v:.1%}" for y, v in list(series.items())[-6:]),
                            (_margin_reading(series) + " " if _margin_reading(series) else "") + MOAT_HELP["margins"]))
    checks += [
        Check("pricing_power_through_inflation", pricing["held"], pricing["stress_min"],
              f"{pricing['measure']} in {rules.moat.pricing_stress_years[0]}–{rules.moat.pricing_stress_years[-1]} within "
              f"{rules.moat.pricing_tolerance:.0%} of the years before (evidence; Adam's pricing-power test has no numbers)",
              "" if pricing["baseline"] is None else f"baseline {pricing['baseline']:.1%} → worst stress year "
              f"{pricing['stress_min']:.1%}, latest {pricing['latest']:.1%}", MOAT_HELP["pricing_power_through_inflation"]),
        Check("recurring_revenue", None, switching["deferred_revenue_pct"][-1:] or None,
              "deferred revenue / backlog relative to sales (switching costs)",
              f"deferred {switching['deferred_trend'] or 'n/a'}, backlog {switching['rpo_trend'] or 'n/a'}"
              if switching["available"] else "not reported", MOAT_HELP["recurring_revenue"]),
        Check("reinvestment_intensity", None, {k: v["latest"] for k, v in intens.items()},
              "R&D, SG&A and capex as a share of sales (economies of scale)",
              ", ".join(f"{k} {v['trend']}" for k, v in intens.items() if v["trend"]), MOAT_HELP["reinvestment_intensity"]),
        Check("scale", None, {"revenue": f.last("revenue"), "market_cap": mcap}, "size vs the closest competitors",
              "see the peer comparison", MOAT_HELP["scale"]),
    ]
    verdict = moat_verdict(review, rules)
    review_info = ME.review_status((review or {}).get("moat_reviewed_on"), f, rules, reviewed=verdict is not None)
    extra = {"reviewed": verdict is not None, "sources": MOAT_SOURCES, "questions": list(MOAT_QUESTIONS),
             "verdict": verdict, "review": review_info,
             "evidence": {"margins": history, "pricing_power": pricing, "switching_costs": switching,
                          "intensity": intens}}
    if verdict:
        label = verdict["grade"] or ("passes" if verdict["passes"] else "fails")
        passed = verdict["passes"]
        checks.append(Check("reviewer_verdict", passed, label,
                            f"grade wide/narrow · ≥{rules.moat.min_sources} of 5 sources · score ≥{rules.moat.min_ai_score}/10",
                            f"sources: {', '.join(verdict['sources']) or '—'}; "
                            f"score: {verdict['score'] if verdict['score'] is not None else '—'}"))
        notes = [f"Moat reviewed: {label}."]
        if review_info["due"]:
            notes.append("MOAT REVIEW DUE: " + "; ".join(review_info["reasons"]))
    else:
        passed = not no_moat_ind and ten_year_uptrend is not False
        label = "unreviewed"
        notes = ["UNREVIEWED — provisional result from Adam's two shortcuts only (industry list, 10-year chart). Record a "
                 "verdict (grade, sources, score) after checking the five sources and the pricing-power test; a VMI buy "
                 "needs it."]
    support = [c for c in checks if c.passed is not None]
    res = StepResult(3, "Economic moat", passed, sum(c.passed for c in support) / len(support) if support else 0.0,
                     checks, notes, extra)
    res.notes.insert(0, f"moat_grade={label}")
    return res


def moat_grade(res: StepResult) -> str:
    for n in res.notes:
        if n.startswith("moat_grade="):
            return n.split("=", 1)[1]
    return "none"


# ------------------------------------------------------------------------------------------ STEP 4
def step4_profitability(f: Fundamentals, biz: BizType, rules: VMIRules = RULES) -> StepResult:
    p = rules.profitability
    checks: list[Check] = []
    roe_hist = _ratio_vals(f, "roe")
    roe = _ratio_now(f, "roe", rules)
    if roe is not None:
        avg = mean(roe_hist[:-1]) if len(roe_hist) > 1 else roe
        checks.append(Check("roe", roe >= p.min_roe, round(roe, 4), f"≥{p.min_roe:.0%} (>15% exceptional)",
                            "; ".join(x for x in (f"5y avg {avg:.1%}" if avg is not None else "", _norm_note(rules)) if x)))
        if len(roe_hist) >= 4:
            declining = falling_streak(roe_hist) >= 3
            checks.append(Check("roe_not_declining", not declining, [round(v, 3) for v in roe_hist], "not consistently declining"))
    else:
        ne = negative_equity.assess(f)
        if ne.applies:
            # Doc §5.1: ROE from negative (buyback-driven) equity is "effectively infinite" → pass if §3.5 holds
            checks.append(Check("roe", ne.passes, "∞ (negative equity)", f"≥{p.min_roe:.0%}",
                                "negative equity — " + "; ".join(ne.reasons)))
        else:
            checks.append(Check("roe", False, None, f"≥{p.min_roe:.0%}", "ROE unavailable"))
    skip_roic = biz in (BizType.BANK, BizType.INSURANCE, BizType.UTILITY)
    roic = _ratio_now(f, "roic", rules)
    checks.append(Check("roic", None if skip_roic else (roic is not None and roic >= p.min_roic),
                        round(roic, 4) if roic is not None else None, f"≥{p.min_roic:.0%}",
                        f"n/a for {biz.value}" if skip_roic else _norm_note(rules)))
    # revenue growing faster than receivables
    revenue = f.annual.get("revenue", [])[-4:]
    ar_by_date = {pt.end: pt.value for pt in f.annual.get("receivables", [])}
    rev, ar = [pt.value for pt in revenue], [ar_by_date.get(pt.end) for pt in revenue]
    if len(rev) == 4 and None not in ar and rev[0] > 0 and ar[0] > 0 and min(rev[-1], ar[-1]) >= 0:
        rg, ag = (rev[-1] / rev[-4]) ** (1 / 3) - 1, (ar[-1] / ar[-4]) ** (1 / 3) - 1
        checks.append(Check("revenue_vs_receivables", rg >= ag - (0.0 if p.require_efficiency_checks else 0.02), {"rev_cagr": round(rg, 4), "ar_cagr": round(ag, 4)},
                            "revenue growing ≥ receivables"))
    else:
        checks.append(Check("revenue_vs_receivables", None, None, "", "receivables not reported"))
    ccc = _ratio_vals(f, "ccc")
    if len(ccc) >= 3:
        rising = ccc[-1] - min(ccc[:-1]) > p.ccc_max_increase_days
        checks.append(Check("cash_conversion_cycle", not rising, [round(v, 1) for v in ccc],
                            f"not rising >{p.ccc_max_increase_days:.0f} days (negative = fantastic)"))
    req = {"roe", "roic"}
    if p.require_efficiency_checks:
        efficiency = ("roe_not_declining", "revenue_vs_receivables", "cash_conversion_cycle")
        by_name = {c.name: c for c in checks}
        for name in efficiency:
            if name not in by_name:
                checks.append(Check(name, False, note="insufficient fiscal-year history"))
            elif by_name[name].passed is None:
                by_name[name].passed = False
        req.update(efficiency)
    return _finish(4, "Profitable & efficient", checks, [], req)


# ------------------------------------------------------------------------------------------ STEP 5
def _reported_debt(f: Fundamentals, rules: VMIRules) -> float | None:
    total = _level(f, "total_debt", rules, True)
    if total is not None:
        return abs(total)
    lt, st = (_level(f, key, rules, True) for key in ("lt_debt", "st_debt"))
    return abs(lt) + abs(st) if lt is not None and st is not None else None


def step5_debt(f: Fundamentals, biz: BizType, est: Estimates | None = None, rules: VMIRules = RULES) -> StepResult:
    d = rules.debt
    checks: list[Check] = []
    if biz == BizType.BANK:
        cet1 = f.meta.get("cet1")
        checks.append(Check("cet1", cet1 is not None and cet1 > d.min_bank_cet1, cet1, f">{d.min_bank_cet1:.0%}",
                            f.meta.get("cet1_source", "")))
        return _finish(5, "Conservative debt", checks, [], {"cet1"})
    if biz == BizType.REIT:
        assets = f.latest.get("total_assets")
        debt = _reported_debt(f, rules)
        g = debt / assets if assets and assets > 0 and debt is not None else None
        checks.append(Check("gearing", g is not None and g <= d.max_reit_gearing, round(g, 4) if g is not None else None,
                            f"≤{d.max_reit_gearing:.0%} (<40% safest)"))
        return _finish(5, "Conservative debt", checks, [], {"gearing"})
    if biz in (BizType.INSURANCE, BizType.ASSET_MANAGER):
        # "The three core debt ratios do not apply to banks, insurance/financial companies" (Step 5 table)
        if d.require_interest_coverage or d.min_core_ratios_passed >= 3:
            checks.append(Check("balance_sheet_review", False, note="standard ratios not applicable; qualitative debt review required"))
            return _finish(5, "Conservative debt", checks)
        return StepResult(5, "Conservative debt", True, 1.0, [],
                          ["Debt ratios do not apply to insurance/financial companies (Adam's Step 5 exception) — "
                           "judge the balance sheet qualitatively (reserves, leverage vs peers)."])
    cr = _ratio_now(f, "current_ratio", rules)
    ca, cl = _level(f, "current_assets", rules, True), _level(f, "current_liabilities", rules, True)
    if cr is None and ca and cl:
        cr = ca / cl
    deferred_ok = False
    if d.min_core_ratios_passed < 3 and cr is not None and cr < d.min_current_ratio:
        # subscription / upfront-collection exception: big deferred revenue or very strong FCF
        cfo, cl_v = _level(f, "cfo", rules), cl or 0
        deferred_ok = bool(cfo and cl_v and cfo > 0.5 * cl_v)
    checks.append(Check("current_ratio", None if cr is None else (cr > d.min_current_ratio or deferred_ok),
                        round(cr, 3) if cr else None, f">{d.min_current_ratio}",
                        "; ".join(x for x in ("below 1 but upfront-collection/strong CFO exception" if deferred_ok else "",
                                              _norm_note(rules)) if x)))
    de = _ratio_now(f, "debt_ebitda", rules)
    debt = _reported_debt(f, rules)
    ebitda = _level(f, "ebitda", rules)
    if de is None and debt is not None and ebitda and ebitda > 0:
        de = debt / ebitda
    if debt == 0:
        de = 0.0
    checks.append(Check("debt_to_ebitda", None if de is None else de <= d.max_debt_to_ebitda,
                        round(de, 3) if de is not None else None, f"≤{d.max_debt_to_ebitda}"))
    interest, cfo = _level(f, "interest_expense", rules), _level(f, "cfo", rules)
    interest = abs(interest) if interest is not None else (0.0 if debt == 0 else None)
    if interest is not None and cfo and cfo > 0:
        dsr = interest / cfo
        checks.append(Check("debt_servicing", dsr < d.max_debt_servicing, round(dsr, 4), f"<{d.max_debt_servicing:.0%}"))
    else:
        checks.append(Check("debt_servicing", False, None, f"<{d.max_debt_servicing:.0%}", "interest or positive CFO unavailable"))
    oi = _level(f, "operating_income", rules)
    if interest is not None and interest > 0 and oi is not None:
        icr = oi / interest
        checks.append(Check("interest_coverage", icr > d.min_interest_coverage, round(icr, 2), f">{d.min_interest_coverage} (>5 very safe)"))
    else:
        checks.append(Check("interest_coverage", True if interest == 0 else (False if d.require_interest_coverage else None),
                            None, f">{d.min_interest_coverage:g}", "no interest expense" if interest == 0 else "coverage unavailable"))
    core = [c for c in checks if c.name in ("current_ratio", "debt_to_ebitda", "debt_servicing")]
    for check in core:
        if check.passed is None:
            check.passed = False
            check.note = check.note or "ratio unavailable"
    res = _finish(5, "Conservative debt", checks, [])
    res.passed = sum(c.passed is True for c in core) >= d.min_core_ratios_passed
    if rules.normalise.enabled:
        res.notes.append(_norm_note(rules) + " for current ratio, debt/EBITDA, debt servicing and interest coverage")
    if d.require_interest_coverage:
        ic = next((c for c in checks if c.name == "interest_coverage"), None)
        ic_ok = bool(ic and ic.passed is True)
        res.passed = res.passed and ic_ok
        res.notes.append(f"Strict: interest coverage must pass (above {d.min_interest_coverage:g}): {'ok' if ic_ok else 'NOT met'}")
    res.notes.append(f"{sum(c.passed is True for c in core)}/{len(core)} core ratios pass (≥{d.min_core_ratios_passed} required)")
    return res


# ------------------------------------------------------------------------------------------ STEP 6/7
def step6_price(price: float, iv: float | None, conservative: float | None) -> StepResult:
    checks = [Check("below_intrinsic_value", iv is not None and price < iv, round(price, 2),
                    round(iv, 2) if iv else None,
                    f"margin of safety {(iv - price) / iv:.1%}" if iv else "no intrinsic value"),
              Check("below_conservative_value", None if conservative is None else price < conservative,
                    round(price, 2), round(conservative, 2) if conservative else None, "extra safety (informational)")]
    return _finish(6, "Great price (below intrinsic value)", checks, [], {"below_intrinsic_value"})


def step7_entry(tech: dict) -> StepResult:
    checks = [Check("entry_signal", bool(tech.get("entry_ok")), tech.get("scenario"), "wave-down into support",
                    tech.get("entry_reason", "")),
              Check("not_parabolic", not tech.get("signals", {}).get("parabolic_up"), None, "never chase a wave up")]
    return _finish(7, "Great point of entry", checks, [], {"entry_signal", "not_parabolic"})
