from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from vmi.data import estimates, market
from vmi.data.models import OptionQuote
from vmi.options import chain, scanner
from vmi.watchlist import service


def expiry(days):
    return (date.today() + timedelta(days=days)).strftime("%Y%m%d")


def test_course_preset_distinguishes_strategies():
    strict = scanner.catalog()["presets"]["extremely_constrained"]["filters"]
    assert strict["CSP"]["max_target_distance"] == 5
    assert strict["CSP"]["min_dte"] == 40
    assert strict["CSP"]["min_iv_rank"] == 40
    assert strict["CC"]["min_iv_rank"] == 50
    assert strict["CC"]["min_delta"] == 40
    assert strict["CC"]["max_target_distance"] is None
    for rules in strict.values():
        assert rules["min_price"] == 50
        assert rules["min_monthly_yield"] == 3
        assert rules["min_market_cap_bn"] == 30


@pytest.fixture
def quotes(monkeypatch):
    monkeypatch.setattr(market, "last_price", lambda _s: 118.0)
    monkeypatch.setattr(chain, "expirations", lambda _s: [expiry(15), expiry(37), expiry(44)])
    monkeypatch.setattr(service, "list_all", lambda: [{"id": 1}])
    monkeypatch.setattr(service, "get", lambda _id: {"items": [
        {"symbol": "TEST", "supports": [95, 100], "intrinsic_value": 130},
    ]})
    monkeypatch.setattr(estimates, "from_yahoo", lambda _s: {"market_cap": 35e9, "avg_volume": 1_100_000})
    rows = [
        {"right": "P", "strike": 100, "mid": 4.5, "delta": -.26, "open_interest": 90},
        {"right": "P", "strike": 101, "mid": 7, "delta": -.28, "open_interest": 90},
        {"right": "P", "strike": 98, "mid": 4.6, "delta": None},
        {"right": "P", "strike": 99, "mid": 6, "delta": -.27, "stale": True},
        {"right": "P", "strike": 97, "mid": 1, "delta": -.24},
        {"right": "C", "strike": 120, "mid": 4, "delta": .42},
    ]
    calls = []

    def snapshot(symbol, exp, *, scope):
        calls.append((symbol, exp, scope))
        return {"rows": rows, "source": "mock"}

    monkeypatch.setattr(chain, "chain", snapshot)
    return calls


def test_api_buy_target_override_changes_actual_filter(quotes):
    from vmi.api.app import app

    client = TestClient(app)
    defaults = client.get("/api/options/presets").json()
    assert defaults["presets"]["balanced"]["filters"]["CSP"]["max_target_distance"] == 10
    url = "/api/options/test/scan"
    blocked = client.post(url, json={}).json()
    assert blocked["target_distance_pct"] == 18 and not blocked["picks"]
    assert not quotes
    result = client.post(url, json={"filters": {"max_target_distance": 20, "max_otm": 20}}).json()
    assert result["filters"]["max_target_distance"] == 20
    assert [r["strike"] for r in result["picks"]] == [100]
    assert result["picks"][0]["monthly_yield"] == pytest.approx(.045 * 30 / 37)
    assert quotes[0][2][2] == "P"
    assert quotes[0][2][:2] == pytest.approx((94.4, 100.0))
    cleared = client.post(url, json={"filters": {
        "max_target_distance": None, "max_delta": None, "allow_stale": True,
        "limit_strike_to_target": False,
    }}).json()
    assert [r["strike"] for r in cleared["picks"]] == [101, 99, 98, 100]


def test_api_rejects_unknown_and_inverted_effective_ranges(quotes):
    from vmi.api.app import app

    client = TestClient(app)
    url = "/api/options/test/scan"
    for filters in ({"min_dte": 46}, {"max_target_distance": -1}, {"typo": 5}):
        assert client.post(url, json={"filters": filters}).status_code == 422
    assert not quotes


def test_optional_iv_rank_is_not_contract_iv(quotes, monkeypatch):
    monkeypatch.setattr(scanner, "_rank", lambda _s: None)
    body = {"preset": "extremely_constrained", "buy_target": 116, "intrinsic_value": 130}
    req = scanner.ScanRequest(**body)
    result = scanner.scan("TEST", req, scanner.effective_filters(req), buy_levels=[], watchlist_iv=None)
    assert result["expiry"] == expiry(44)
    assert "IV rank unavailable" in result["notes"][0]
    assert not quotes
    req = scanner.ScanRequest(**body, iv_rank=65)
    result = scanner.scan("TEST", req, scanner.effective_filters(req), buy_levels=[], watchlist_iv=None)
    assert [row["strike"] for row in result["picks"]] == [101, 100]
    assert result["iv_rank"] == 65


def test_covered_call_filters_and_explicit_expiry(quotes):
    req = scanner.ScanRequest(strategy="CC", expiry=expiry(44), intrinsic_value=110)
    result = scanner.scan("TEST", req, scanner.effective_filters(req), buy_levels=[], watchlist_iv=None)
    assert result["dte"] == 44
    assert [r["strike"] for r in result["picks"]] == [120]
    assert result["picks"][0]["monthly_yield"] == pytest.approx(4 / 118 * 30 / 44)
    assert quotes[0][2][2] == "C"


def test_ib_rank_uses_position_in_yearly_iv_range(monkeypatch):
    from vmi.data import ib

    monkeypatch.setattr(ib, "gateway", lambda: SimpleNamespace(
        connected=True, implied_vol_history=lambda _s: [.15, .60] * 110 + [.30],
    ))
    assert scanner._rank("TEST") == pytest.approx(100 / 3)


def test_scoped_refresh_preserves_other_chain_rows(monkeypatch):
    monkeypatch.setattr(chain, "_snapshots", {})
    exp = expiry(30)
    put = OptionQuote(symbol="TEST", expiry=exp, strike=90, right="P", bid=1, ask=1.2)
    call = OptionQuote(symbol="TEST", expiry=exp, strike=110, right="C", bid=1, ask=1.2)
    chain._merge("TEST", exp, [put, call], 100)
    assert chain._merge("TEST", exp, [put], 100, (80, 100, "P"))[0]["right"] == "P"
    assert chain._snapshots[f"TEST:{exp}"]["110C"]["stale"] is False


def test_opportunity_screen_rejects_deep_stale_illiquid_and_unfunded_quotes():
    from vmi.options import opportunities

    ctx = dict(spot=100, targets=[94], put_room=9_400, shares=100, index=False, call_floor=104, watchlists=["Core"])
    put = dict(right="P", strike=94, bid=2.45, ask=2.5, delta=-.27, signal_fresh=True)
    call = dict(right="C", strike=105, bid=2.6, ask=2.65, delta=.40, signal_fresh=True)
    rows = [put, call, {**put, "strike": 80}, {**put, "strike": 93, "signal_fresh": False},
            {**put, "strike": 92, "ask": 4}, {**put, "strike": 91.5, "delta": -.45},
            {**put, "strike": 93, "bid": 2.2, "ask": 2.3}]
    snap = {"dte": 37, "rows": rows}
    assert [(r["strategy"], r["strike"], r["max_contracts"]) for r in opportunities.screen(snap, ctx, {"CSP", "CC"})] == [
        ("CSP", 94, 1), ("CC", 105, 1)]
    assert not opportunities.screen(snap, {**ctx, "put_room": 9000, "shares": 99}, {"CSP", "CC"})
    assert not opportunities.screen({**snap, "dte": 29}, ctx, {"CSP", "CC"})


def test_opportunity_scan_scope_review_and_alert_without_order(temp_db, monkeypatch):
    import time

    import pandas as pd

    from vmi.api.app import app
    from vmi.options import opportunities
    from vmi.paper import engine

    monkeypatch.setattr(opportunities, "_JOBS", {})
    monkeypatch.setattr(opportunities, "session_now", lambda *_: opportunities.REGULAR)
    monkeypatch.setattr(market, "last_price", lambda _: 100.)
    monkeypatch.setattr(market, "history", lambda *a, **kw: pd.DataFrame({"close": [104.] * 20}))
    monkeypatch.setattr(opportunities, "compact_cached", lambda _: {"great_business": True, "moat_reviewed": True, "growth": .08})
    exp = expiry(37)
    monkeypatch.setattr(chain, "expirations", lambda _: [exp])
    monkeypatch.setattr(chain, "chain", lambda sym, *a, **kw: {"dte": 37, "source": "test", "rows": [dict(
        symbol=sym, expiry=exp, right="P", strike=94., bid=2.5, ask=2.55, delta=-.27, signal_fresh=True, ts=time.time())]})
    pid = engine.create_portfolio("Options", cash=100_000, target_positions=10)["id"]
    core, other = (service.create(name)["id"] for name in ("Core", "Other"))
    for wid, sym in [(core, "AAA"), (other, "AAA"), (other, "BBB")]:
        service.upsert_item(wid, sym, supports=[94], intrinsic_value=110)
    service.upsert_item(other, "CCC", supports=[94], stage="review")
    client = TestClient(app)
    url = f"/api/options/watchlist-scan/{pid}"
    assert client.post(url, json={"watchlist_id": 999}).status_code == 404
    assert client.put(url + "/alerts", json={"watchlist_id": core, "enabled": True}).status_code == 200

    def completed(wid):
        assert client.post(url, json={"watchlist_id": wid}).status_code == 202
        for _ in range(200):
            result = client.get(url).json()
            if result["state"] != "running":
                assert result["state"] == "done", result
                return result
            time.sleep(.01)
        pytest.fail("Options scan did not finish")

    for _ in range(2):
        assert [p["symbol"] for p in completed(core)["picks"]] == ["AAA"]
    rows = completed(None)["picks"]
    assert [r["symbol"] for r in rows] == ["AAA", "BBB"]
    assert rows[0]["watchlists"] == ["Core", "Other"]
    alert, = service.alerts()
    params = alert["payload"]
    assert alert["kind"] == "option_opportunity" and params == {
        "portfolio_id": pid, "watchlist_id": core, "expiry": exp, "strike": 94., "strategy": "CSP"}
    result = client.get("/api/options/AAA/review", params=params)
    assert result.status_code == 200 and result.json()["picks"][0]["strike"] == 94.
    assert engine.trades(pid) == []


def test_scoped_chain_reuses_book_then_rejects_stale_fallback(monkeypatch):
    from collections import OrderedDict

    monkeypatch.setattr(chain, "_snapshots", {})
    monkeypatch.setattr(chain, "_results", OrderedDict())
    monkeypatch.setattr(chain, "gateway", lambda: SimpleNamespace(connected=True))
    monkeypatch.setattr(market, "last_price", lambda _: 100.)
    ex = expiry(37)
    calls = []
    monkeypatch.setattr(chain, "_from_ib", lambda *a: [OptionQuote("TEST", ex, 94, "P", last=2.5)])

    def yahoo(sym, exp, spot, width, scope):
        calls.append(scope)
        return [OptionQuote(sym, exp, 94, "P", bid=2.4, ask=2.5, iv=.3)] if len(calls) == 1 else []

    monkeypatch.setattr(chain, "_from_yahoo", yahoo)
    for _ in range(2):
        assert chain.chain("TEST", ex, scope=(94, 94, "P"))["rows"][0]["signal_fresh"]
    assert calls == [(94, 94, "P")]
    chain._results.clear()
    chain._snapshots[f"TEST:{ex}"]["94P"]["ts"] = 0
    assert chain.option_quote("TEST", ex, 94, "P") is None
    display = chain._merge("TEST", ex, [], 100, (94, 94, "P"))[0]
    assert display["bid"] == 2.4 and display["stale"] and not display["signal_fresh"]


def test_portfolio_screen_presets_save_widen_and_reset(temp_db):
    from vmi.options import opportunities
    from vmi.paper import engine

    pid = engine.create_portfolio("screen presets", cash=100_000)["id"]
    saved = opportunities.set_presets(pid, {"put_below_max": 20})["presets"]
    assert saved["put_below_max"] == 20 and saved["dte_min"] == 30
    row = {"right": "P", "strike": 80, "bid": 2.5, "ask": 2.6, "delta": -.2, "signal_fresh": True}
    ctx = {"spot": 100, "targets": [82], "put_room": 50_000, "shares": 0, "index": False,
           "call_floor": 101, "watchlists": []}
    snapshot = {"dte": 37, "rows": [row]}
    assert not opportunities.screen(snapshot, ctx, {"CSP"})
    assert opportunities.screen(snapshot, {**ctx, "presets": saved}, {"CSP"})
    with pytest.raises(ValueError):
        opportunities.set_presets(pid, {"put_below_min": 30})
    assert opportunities.set_presets(pid, None)["presets"] == opportunities.PRESETS


def test_custom_watchlist_scans_other_expiries_and_explains_rejections(temp_db, monkeypatch):
    import time

    from vmi.api.app import app
    from vmi.paper import engine
    from vmi.workspaces import workspace

    monkeypatch.setattr(scanner, "_BATCH", {})
    wid = service.create("First list")["id"]
    other = service.create("Other list")["id"]
    service.upsert_item(wid, "AAA", supports=[95], intrinsic_value=130)
    service.upsert_item(wid, "BBB", supports=[95], intrinsic_value=130, stage="review")
    service.upsert_item(other, "CCC")
    pid = engine.create_portfolio("Cash", cash=10_000)["id"]
    near, far = expiry(37), expiry(43)
    calls = []
    monkeypatch.setattr(chain, "expirations", lambda _: [near, far])
    monkeypatch.setattr(market, "last_price", lambda sym: 100. if sym == "AAA" else None)

    def snapshot(sym, exp, *, scope):
        calls.append((sym, exp))
        return {"source": "fixture", "rows": [
            {"right": "P", "strike": 95., "bid": 1. if exp == near else 2., "ask": 2.1, "mid": 9., "delta": -.25},
            {"right": "P", "strike": 90., "bid": 8., "ask": 8.1, "delta": -.25, "stale": True},
            {"right": "P", "strike": 89., "bid": 3., "ask": 2.9, "delta": -.25},
        ]}

    monkeypatch.setattr(chain, "chain", snapshot)
    client = TestClient(app)
    url = "/api/options/custom-watchlist"
    assert client.post(url, json={"watchlist_id": 999}).status_code == 404
    assert client.post(url, json={"watchlist_id": wid, "strategy": "CC", "above_cost": True}).status_code == 422
    assert client.post(url, json={"watchlist_id": wid, "filters": {"min_strike": 99, "max_strike": 95}}).status_code == 422

    def completed(**kwargs):
        body = {"watchlist_id": wid, "portfolio_id": pid, "filters": {"min_premium": 1.80, "min_monthly_yield": 1}, **kwargs}
        start = client.post(url, json=body)
        assert start.status_code == 202, start.text
        job_id = start.json()["id"]
        for _ in range(300):
            job = client.get(f"{url}/{job_id}").json()
            if job["state"] == "done":
                return job
            time.sleep(.01)
        pytest.fail("Custom scan did not finish")

    result = completed()
    assert calls == [("AAA", near), ("AAA", far)]
    assert result["total"] == 2 and result["matches"] == 1
    row, = result["picks"]
    assert row["expiry"] == far and row["max_contracts"] == 1
    assert row["monthly_yield"] == pytest.approx(2 / 95 * 30 / 43)
    assert "price unavailable" in result["coverage"][1]["notes"][0]
    token = workspace.set("other-account")
    try:
        assert scanner.watchlist_status(result["id"]) is None
    finally:
        workspace.reset(token)
    assert not completed(min_contracts=2)["picks"]
    assert not completed(expiry=near)["picks"]
    assert not engine.trades(pid) and not service.alerts()


def test_custom_covered_calls_require_shares_and_respect_cost(quotes, monkeypatch):
    monkeypatch.setattr(chain, "chain", lambda *a, **kw: {"source": "fixture", "rows": [
        dict(right="C", strike=120, bid=2, ask=2.1, delta=.3),
        dict(right="C", strike=125, bid=2.5, ask=2.6, delta=.25),
    ]})
    req = scanner.WatchlistScanRequest(strategy="CC", watchlist_id=1, filters={"min_delta": None, "min_monthly_yield": None})
    capacity = dict(contracts=2, cost=122, min_contracts=2, above_cost=True)
    args = dict(buy_levels=[], watchlist_iv=110, all_expiries=True, bid_only=True)
    result = scanner.scan("TEST", req, scanner.effective_filters(req), capacity=capacity, **args)
    assert {r["strike"] for r in result["picks"]} == {125}
    assert all(r["max_contracts"] == 2 for r in result["picks"])
    result = scanner.scan("TEST", req, scanner.effective_filters(req), capacity={**capacity, "contracts": 1}, **args)
    assert not result["picks"] and "unreserved shares" in result["notes"][0]
