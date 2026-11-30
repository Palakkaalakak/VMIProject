"""S&P 500 heatmap data: one tile per constituent with its market cap (tile area) and every colour metric.

`build_tiles` is pure (rows in, tiles out, no network). `get_heatmap` assembles the live data - constituents, market caps,
daily history, and the current workspace’s saved scan intrinsic values. Market data refreshes in the background.
Tile metrics are fractions (0.012 = +1.2 %). Missing -> None (the tile is drawn grey).
"""
from __future__ import annotations

import logging
import threading
import time

import pandas as pd

from vmi.data import market, universe
from vmi.data.cache import get_cache

log = logging.getLogger("vmi.heatmap")
METRICS = ("change_1d", "change_1m", "ytd", "price_vs_iv")
TTL = 15 * 60
MONTH_ROWS = 21            # trading days in about a month


def price_changes(df: pd.DataFrame | None) -> dict:
    """{price, as_of, change_1d, change_1m, ytd} from a daily close series (all None without enough rows)."""
    none = {"price": None, "as_of": None, "change_1d": None, "change_1m": None, "ytd": None}
    if df is None or df.empty or "close" not in df:
        return none
    close = df["close"].dropna()
    if close.empty:
        return none
    last, last_day = float(close.iloc[-1]), close.index[-1]
    ratio = lambda base: (last / float(base) - 1) if base and base == base else None  # noqa: E731
    prior = close[close.index.year < last_day.year]            # YTD: from the last close of the previous year
    return {"price": last, "as_of": str(last_day)[:10],
            "change_1d": ratio(close.iloc[-2]) if len(close) >= 2 else None,
            "change_1m": ratio(close.iloc[-1 - MONTH_ROWS]) if len(close) > MONTH_ROWS else None,
            "ytd": ratio(prior.iloc[-1]) if len(prior) else None}


def build_tiles(constituents: list[dict], caps: dict[str, float], histories: dict[str, pd.DataFrame], ivs: dict[str, float]) -> list[dict]:
    """Tiles for the stocks with a market cap (no cap = no area, so no tile). `ivs`: symbol -> latest scan intrinsic value."""
    tiles = []
    for c in constituents:
        sym = c["symbol"]
        cap = caps.get(sym)
        if not cap or cap <= 0:
            continue
        ch = price_changes(histories.get(sym))
        iv = ivs.get(sym)
        tiles.append({"symbol": sym, "name": c.get("name", ""), "sector": c.get("sector") or "Other", "market_cap": cap,
                      **ch, "intrinsic_value": iv,
                      "price_vs_iv": (ch["price"] - iv) / iv if iv and ch["price"] else None})   # -20% = price 20% below IV (undervalued)
    return tiles


def _latest_scan_ivs() -> tuple[dict[str, float], int | None]:
    from vmi.scanner import funnel
    try:
        res = funnel.latest_results()
    except Exception as exc:
        log.info("no scan results: %s", exc)
        return {}, None
    return {r["symbol"]: r["intrinsic_value"] for r in res.get("results", []) if r.get("intrinsic_value")}, res.get("run_id")


SNAPSHOT = "heatmap:sp500:v2"
_refresh_lock = threading.Lock()
_retry_after = 0.0
_refresh_error = None


def _market_snapshot() -> dict:
    from vmi.data import http
    from vmi.data.jsobj import find_objects

    def fetch():
        html = http.get("https://stockanalysis.com/list/sp-500-stocks/", retries=0, expect_json=False)
        rows = {r["s"].replace(".", "-"): r for r in find_objects(html, "{no:")
                if isinstance(r, dict) and r.get("s") and r.get("marketCap")}
        if len(rows) < 450:
            raise RuntimeError("Incomplete cap snapshot")
        return rows

    try:
        return get_cache().get_or_set("heatmap:market-snapshot", TTL, fetch)
    except Exception as exc:
        log.info("S&P 500 market snapshot unavailable: %s", exc)
        return {r["symbol"]: {"marketCap": r["market_cap"]} for r in universe.us_market()}


def _refresh(cache):
    global _retry_after, _refresh_error
    try:
        snapshot = _market_snapshot()
        caps = {s: r["marketCap"] for s, r in snapshot.items()}
        # Use the cached sector metadata (if available). A slow constituent feed must not block a cold map.
        members = cache.get("universe:sp500", allow_stale=True)
        if not members and sum(bool(r.get("n")) for r in snapshot.values()) >= 450:
            members = [{"symbol": s, "name": r["n"], "sector": r.get("sector") or "Other"}
                       for s, r in snapshot.items() if r.get("n")]
        if not members:
            members = universe.sp500()
        symbols = sorted((m["symbol"] for m in members if caps.get(m["symbol"], 0) > 0),
                         key=caps.__getitem__, reverse=True)
        if not symbols:
            raise RuntimeError("No constituent market caps returned")
        prior = cache.get(SNAPSHOT, allow_stale=True) or cache.get("heatmap:sp500", allow_stale=True) or {}
        history = {}

        def publish(complete):
            tiles = build_tiles(members, caps, history, {})
            previous = {t["symbol"]: t for t in prior.get("tiles", []) if t["price"] is not None}
            for tile in tiles:
                if tile["price"] is not None:
                    continue
                symbol = tile["symbol"]
                if symbol in previous:
                    old = previous[symbol]
                    tile.update({k: old.get(k) for k in ("price", "as_of", "change_1d", "change_1m", "ytd")})
                else:
                    tile["price"] = snapshot.get(symbol, {}).get("price")
                    change = snapshot.get(symbol, {}).get("change")
                    if isinstance(change, (float, int)):
                        tile["change_1d"] = change / 100
            cache.set(SNAPSHOT, {"tiles": tiles, "n_members": len(members),
                                 "n_priced": sum(t["price"] is not None for t in tiles),
                                 "complete": complete, "snapshot_only": not history})

        if not prior.get("tiles"):
            publish(False)
        if not cache.get("universe:sp500", universe.get_settings().ttl_universe):
            try:
                members = universe.sp500()
                if not prior.get("tiles"):
                    publish(False)
            except Exception:
                log.info("S&P 500 sectors unavailable; keeping market snapshot")
        for i in range(0, len(symbols), 64):
            history.update(market.bulk_history(symbols[i:i + 64], "2y", timeout=5))
            if history:
                publish(False)
        if not history:
            raise RuntimeError("No daily prices returned")
        publish(True)
        _refresh_error = None
    except Exception:
        log.exception("Heatmap data refresh failed")
        _refresh_error = "The market-data provider did not return enough data. Retrying shortly."
        _retry_after = time.monotonic() + 60
    finally:
        _refresh_lock.release()


def get_heatmap(metric: str) -> dict:
    if metric not in METRICS:
        raise ValueError(f"metric must be one of {', '.join(METRICS)}")
    cache = get_cache()
    data = cache.get(SNAPSHOT, allow_stale=True) or cache.get("heatmap:sp500", allow_stale=True) or {"tiles": [], "n_members": 0, "n_priced": 0}
    stale = not data.get("complete") or (cache.age(SNAPSHOT) or 0) >= TTL
    if stale and time.monotonic() >= _retry_after and _refresh_lock.acquire(blocking=False):
        threading.Thread(target=_refresh, args=(cache,), daemon=True, name="vmi-heatmap").start()
    ivs, run_id = _latest_scan_ivs()
    tiles = []
    for tile in data["tiles"]:
        iv, price = ivs.get(tile["symbol"]), tile["price"]
        t = {**tile, "intrinsic_value": iv, "price_vs_iv": (price - iv) / iv if iv and price else None}
        tiles.append({**t, "value": t.get(metric)})
    return {**data, "metric": metric, "tiles": tiles, "scan_run_id": run_id,
            "refreshing": _refresh_lock.locked(), "stale": stale,
            "error": _refresh_error, "n_iv": sum(bool(t["intrinsic_value"]) for t in tiles)}
