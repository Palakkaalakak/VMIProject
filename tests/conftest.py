"""Shared offline fixtures. Tests never touch the network: they build Fundamentals objects directly."""
from __future__ import annotations

import pytest

from vmi.data.models import Fundamentals, Point


def make_fund(ticker: str = "TEST", years: tuple[int, ...] = tuple(range(2016, 2026)), ttm: dict | None = None,
              latest: dict | None = None, **series: list[float]) -> Fundamentals:
    """Build a Fundamentals with annual series aligned to `years` (oldest → newest)."""
    f = Fundamentals(ticker=ticker)
    for concept, vals in series.items():
        ys = years[-len(vals):]
        f.annual[concept] = [Point(end=f"{y}-12-31", value=float(v), fy=y) for y, v in zip(ys, vals)]
    f.ttm = dict(ttm or {})
    f.latest = dict(latest or {})
    return f


@pytest.fixture
def fund_factory():
    return make_fund


@pytest.fixture(autouse=True)
def no_autosync(monkeypatch):
    """Tests must never open the IBKR login window."""
    from vmi.config import get_settings

    monkeypatch.setattr(get_settings(), "ib_portal_autosync", False)


@pytest.fixture(autouse=True)
def offline_api(monkeypatch, request):
    """Legacy API unit tests exercise the endpoints without a server lifecycle or login."""
    if not request.node.get_closest_marker("with_login"):
        from vmi.api import accounts

        monkeypatch.setattr(accounts, "protected_path", lambda _path: False)


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    """Every test gets its own empty cache; tests never read or write the real data/cache."""
    from vmi.data import cache

    monkeypatch.setattr(cache, "_cache", cache.TTLCache(tmp_path / "cache.sqlite"))
    yield cache._cache


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    """Fresh SQLite database for one test (store engine/session reset, settings.database_url pointed at tmp)."""
    from vmi import config, store

    url = f"sqlite:///{tmp_path / 'test.db'}"
    monkeypatch.setattr(config.Settings, "database_url", property(lambda self: url))
    monkeypatch.setattr(config.get_settings(), "capture_trade_context", False)
    monkeypatch.setattr(store, "_engine", None)
    monkeypatch.setattr(store, "_Session", None)
    store.engine()
    yield url
