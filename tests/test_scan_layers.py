"""Scanner: runner-ups, deep-analysis cache, size floors for every universe, no-moat layer, quick reject."""
import pytest

from vmi.scanner import funnel


def _rep(sym, fail=()):
    steps = [{"step": k, "passed": k not in fail, "checks": [{"name": f"c{k}", "passed": k not in fail}]} for k in range(1, 8)]
    return {"ticker": sym, "name": sym, "steps": steps, "price": 100, "metrics": {"margin_of_safety": 0.1, "market_cap": 20e9},
            "screen_evidence": {"chart_months": 120, "chart_days": 3620, "ten_year_uptrend": True}, "great_business": not fail, "valuation": {}}


def _patch(monkeypatch, plan, calls):
    import vmi.analysis.pipeline as pl

    def fake(sym, with_technicals=True, overrides=None, **_):
        calls.append(sym)
        return _rep(sym, plan[sym])
    monkeypatch.setattr(pl, "analyse_ticker", fake)
    funnel.STATE.__init__()


def test_runner_ups_are_the_closest_misses_and_never_counted_as_results(monkeypatch):
    calls = []
    _patch(monkeypatch, {"OK": (), "NEAR": (1,), "FAR": (1, 2, 4), "NEAR2": (4,)}, calls)
    cands = [funnel.Candidate(s, s, None) for s in ("OK", "NEAR", "FAR", "NEAR2")]
    p = funnel.ScanParams(universe="list", require_steps=[1, 2, 4, 5], workers=1, runner_ups=True, runner_up_misses=1, use_cache=False)
    kept = funnel.stage_deep(cands, p)
    assert [c.symbol for c in kept] == ["OK"]
    rows = funnel.STATE.results
    assert [r["symbol"] for r in rows if not r.get("runner_up")] == ["OK"]
    assert {r["symbol"] for r in rows if r.get("runner_up")} == {"NEAR", "NEAR2"}      # FAR misses 3 checks: not a runner-up
    assert all(r["missed"] for r in rows if r.get("runner_up"))


def test_runner_ups_off_by_default(monkeypatch):
    calls = []
    _patch(monkeypatch, {"OK": (), "NEAR": (1,)}, calls)
    funnel.stage_deep([funnel.Candidate("OK", "", None), funnel.Candidate("NEAR", "", None)],
                      funnel.ScanParams(universe="list", require_steps=[1, 2, 4, 5], workers=1, use_cache=False))
    assert [r["symbol"] for r in funnel.STATE.results] == ["OK"]


def test_deep_cache_reuses_an_analysis_with_the_same_rules(monkeypatch):
    calls = []
    _patch(monkeypatch, {"OK": ()}, calls)
    p = funnel.ScanParams(universe="list", require_steps=[1, 2, 4, 5], workers=1)
    funnel.stage_deep([funnel.Candidate("OK", "", None)], p)
    funnel.STATE.__init__()
    funnel.stage_deep([funnel.Candidate("OK", "", None)], p)
    assert calls == ["OK"]                                           # second scan: no new analysis
    from vmi import settings
    with settings.temporary({"profitability": {"min_roe": 0.2}}):    # other rules: analysed again
        funnel.stage_deep([funnel.Candidate("OK", "", None)], p)
    assert calls == ["OK", "OK"]
    funnel.stage_deep([funnel.Candidate("OK", "", None)], funnel.ScanParams(universe="list", require_steps=[1, 2, 4, 5], workers=1, use_cache=False))
    assert len(calls) == 3


def test_size_floor_applies_to_sp500_and_custom_lists(monkeypatch):
    monkeypatch.setattr(funnel.universe, "us_market", lambda *a, **k: [
        {"symbol": "BIG", "market_cap": 50e9, "price": 100}, {"symbol": "SMALL", "market_cap": 1e9, "price": 20},
        {"symbol": "PENNY", "market_cap": 20e9, "price": 2}])
    funnel.STATE.__init__()
    cands = [funnel.Candidate(s, s, None) for s in ("BIG", "SMALL", "PENNY", "UNKNOWN")]
    out = funnel._apply_size(cands, funnel.ScanParams(universe="list", min_market_cap=10e9, min_price=5))
    assert [c.symbol for c in out] == ["BIG", "UNKNOWN"]              # a ticker the screener does not list is kept
    assert "Size" in funnel.STATE.dropped["SMALL"] and "Size" in funnel.STATE.dropped["PENNY"]


def test_no_moat_industry_layer():
    funnel.STATE.__init__()
    cands = [funnel.Candidate("DAL", "Delta", None, industry="Air Freight/Delivery Services airline"),
             funnel.Candidate("MSFT", "", None, industry="Computer Software: Prepackaged Software")]
    assert [c.symbol for c in funnel.stage_no_moat_industry(cands, funnel.ScanParams(skip_no_moat_industries=False))] == ["DAL", "MSFT"]
    assert [c.symbol for c in funnel.stage_no_moat_industry(cands, funnel.ScanParams(skip_no_moat_industries=True))] == ["MSFT"]


def test_saved_scans_round_trip(temp_db):
    from vmi import store
    from vmi.scanner import funnel

    with store.session() as s:
        row = store.ScanRun(universe="list", params={"preset": "adam"}, status="done",
                            results=[{"symbol": "A"}, {"symbol": "B", "runner_up": True}])
        s.add(row)
        s.commit()
        rid = row.id
    assert funnel.list_saved() == []
    funnel.save_run(rid, "My ultra run")
    saved = funnel.list_saved()
    assert saved[0]["name"] == "My ultra run" and saved[0]["n_results"] == 1 and saved[0]["n_runner_ups"] == 1
    assert [r["symbol"] for r in funnel.latest_results(rid)["results"]] == ["A", "B"]
    funnel.unsave_run(rid)
    assert funnel.list_saved() == []


@pytest.mark.parametrize("preset,good,bad", [
    ("adam_predictable", {"growth_avg": .07}, {"growth_avg": .15}),
    ("adam_large_growth", {"growth_low": .20}, {"growth_low": None, "growth": .30}),
    ("adam_dividend", {"dividend_yield": .03}, {"dividend_yield": .029}),
    ("adam_turnaround", {"category": "turnaround"}, {"category": "predictable"}),
    ("adam_speculative", {"biz_type": "speculative"}, {"biz_type": "normal"}),
    ("adam_finviz", {"roe": .11, "projected_growth_5y": .11, "peg": 1}, {"peg": 2}),
])
def test_preset_criteria_are_not_just_display_filters(preset, good, bad):
    p = funnel.ScanParams.from_dict({"preset": preset})
    rep = _rep("OK")
    row = funnel.compact(rep) | good
    assert funnel._failed_screen(rep, row, p) is None
    assert funnel._failed_screen(rep, row | bad, p).startswith("Preset:")


def test_final_gate_rejects_missing_evidence_and_does_not_let_pins_bypass_it():
    p = funnel.ScanParams.from_dict({"preset": "adam"})
    rep = _rep("OK")
    row = funnel.compact(rep) | {"pinned": "judged"}
    assert funnel._failed_screen(rep, row, p) is None
    assert funnel._failed_screen(rep, row | {"market_cap": None}, p).startswith("Size:")
    assert funnel._failed_screen(rep, row | {"biz_type": "speculative"}, p).startswith("Classification:")
    assert funnel._failed_screen(rep, row | {"industry": "airlines"}, p).startswith("Industry:")
    rep["screen_evidence"]["chart_months"] = 60
    assert funnel._failed_screen(rep, row, p).startswith("Chart:")


def test_empty_ultra_run_keeps_its_own_preset_and_never_returns_older_rows(temp_db, monkeypatch):
    from vmi.analysis import pipeline, steps
    from vmi.analysis.classify import BizType
    from vmi.data.models import Fundamentals
    from vmi.rules import RULES

    insurer = Fundamentals("ALL", industry="Insurance - Property & Casualty")
    assert steps.step5_debt(insurer, BizType.INSURANCE).passed  # ordinary Analysis keeps Adam's exception

    def analyse(sym, **kw):
        rep = _rep(sym)
        if sym == "ALL":
            assert kw["strict_screen"] and kw["rules"].track.min_years == 10
            assert RULES.track.min_years == 5  # in-flight scanner does not modify Analysis
            rep["steps"][4] = steps.step5_debt(insurer, BizType.INSURANCE, rules=kw["rules"]).to_dict()
        return rep

    monkeypatch.setattr(pipeline, "analyse_ticker", analyse)
    monkeypatch.setattr(funnel.store, "all_overrides", lambda: {})
    monkeypatch.setattr(funnel, "STAGES", [("universe", lambda _, p, _rules: [funnel.Candidate(s) for s in p.symbols]),
                                         ("deep", funnel.stage_deep)])
    first = funnel.run({"preset": "adam_ultra", "symbols": ["OK", "ALL"], "universe": "list"})
    assert first["stage"] == "done" and first["n_results"] == 1
    assert "balance sheet review" in funnel.dropped_reasons()["ALL"]
    second = funnel.run({"preset": "adam_ultra", "symbols": ["ALL"], "universe": "list", "runner_ups": True})
    latest = funnel.latest_results()
    assert second["n_results"] == 0 and latest["run_id"] == second["run_id"]
    assert latest["params"]["preset"] == "adam_ultra" and latest["params"]["require_steps"] == [1, 2, 4, 5]
    assert all(row.get("runner_up") for row in latest["results"])
    assert [row["symbol"] for row in funnel.latest_results(first["run_id"])["results"]] == ["OK"]
