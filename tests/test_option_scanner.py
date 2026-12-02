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
