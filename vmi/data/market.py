"""Market data facade: quotes + OHLCV history. IB first (when connected), Yahoo fallback.

All callers use this module — never ib.py / yfinance directly — so providers can be swapped.
"""
from __future__ import annotations

import logging
import time

import pandas as pd

from vmi.config import get_settings
from vmi.data.cache import get_cache
from vmi.data.ib import gateway
from vmi.data import market_hours
from vmi.data.models import Quote

log = logging.getLogger("vmi.market")


def _yf_symbol(sym: str) -> str:
    return sym.upper().replace(".", "-")


def history(symbol: str, period: str = "10y", interval: str = "1d", *, force: bool = False) -> pd.DataFrame:
    """Daily OHLCV (adjusted for splits; NOT dividend-adjusted — per Lesson 6 §4.7 single-stock view)."""
    key = f"hist:{symbol.upper()}:{period}:{interval}"
    ttl = get_settings().ttl_history

    def fetch():
        gw = gateway()
        if gw.connected and interval == "1d":
            try:
                dur = {"max": "30 Y", "10y": "10 Y", "5y": "5 Y", "2y": "2 Y", "1y": "1 Y", "3mo": "3 M"}.get(period, "10 Y")
                rows = gw.history(symbol, dur, "1 day")
                if rows:
                    return rows
            except Exception as exc:
                log.debug("IB history failed for %s: %s", symbol, exc)
        import yfinance as yf

        df = yf.Ticker(_yf_symbol(symbol)).history(period=period, interval=interval, auto_adjust=False,
                                                   actions=False)
        if df is None or df.empty:
            return []
        df = df.reset_index()
        dcol = "Date" if "Date" in df.columns else df.columns[0]
        return [{"date": str(r[dcol])[:10], "open": float(r["Open"]), "high": float(r["High"]),
                 "low": float(r["Low"]), "close": float(r["Close"]), "volume": float(r["Volume"])}
                for _, r in df.iterrows()]

    cache = get_cache()
    rows = (fetch() if force else cache.get_or_set(key, ttl, fetch)) or []
    if force and rows:
        cache.set(key, rows)
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date").sort_index()


def bulk_history(symbols: list[str], period: str = "2y", *, timeout: float = 10) -> dict[str, pd.DataFrame]:
    """Batch download (yfinance threads) for the scanner's technical pass. Cached per symbol."""
    cache = get_cache()
    ttl = get_settings().ttl_history
    out: dict[str, pd.DataFrame] = {}
    missing = []
    for s in symbols:
        rows = cache.get(f"hist:{s.upper()}:{period}:1d", ttl)
        if rows:
            df = pd.DataFrame(rows)
            df["date"] = pd.to_datetime(df["date"])
            out[s] = df.set_index("date").sort_index()
        else:
            missing.append(s)
    if missing:
        import yfinance as yf

        for i in range(0, len(missing), 100):
            chunk = missing[i:i + 100]
            try:
                data = yf.download([_yf_symbol(s) for s in chunk], period=period, interval="1d",
                                   group_by="ticker", auto_adjust=False, threads=12, progress=False, timeout=timeout)
            except Exception as exc:
                log.warning("bulk download failed: %s", exc)
                continue
            for s in chunk:
                ys = _yf_symbol(s)
                try:
                    sub = data[ys] if isinstance(data.columns, pd.MultiIndex) else data
                    df = sub.rename(columns=str.lower).dropna(subset=["close"]).copy()
                    if df.empty:
                        continue
                    df["volume"] = df["volume"].fillna(0)
                    df.index = pd.to_datetime(df.index.strftime("%Y-%m-%d"))
                    df = df.sort_index()
                    rows = df[["open", "high", "low", "close", "volume"]].assign(date=df.index.strftime("%Y-%m-%d"))
                    cache.set(f"hist:{s.upper()}:{period}:1d", rows.to_dict("records"))
                    out[s] = df
                except Exception:
                    continue
    return out


def quote(symbol: str) -> Quote:
    symbol = symbol.upper()
    cache = get_cache()
    key = f"quote:{symbol}"
    cached = cache.get(key, get_settings().ttl_quote)
    if cached:
        cached.pop("mid", None)
        return Quote(**cached)
    q: Quote | None = None
    gw = gateway()
    if gw.connected:
        try:
            q = gw.quote(symbol)
            if not (q.last or q.bid or q.close):
                q = None
        except Exception as exc:
            log.debug("IB quote failed %s: %s", symbol, exc)
    if q is None:
        q = _yahoo_quote(symbol)
    cache.set(key, q.to_dict())
    return q


def _yahoo_quote(symbol: str) -> Quote:
    import yfinance as yf

    t = yf.Ticker(_yf_symbol(symbol))
    last = bid = ask = close = vol = avgv = state = None
    try:
        fi = t.fast_info
        last = float(fi["lastPrice"]) if fi.get("lastPrice") else None
        close = float(fi["previousClose"]) if fi.get("previousClose") else None
        avgv = float(fi["threeMonthAverageVolume"]) if fi.get("threeMonthAverageVolume") else None
        vol = float(fi["lastVolume"]) if fi.get("lastVolume") else None
    except Exception:
        pass
    try:
        info = t.info or {}
        bid = info.get("bid") or None
        ask = info.get("ask") or None
        state = info.get("marketState")
        last = last or info.get("regularMarketPrice") or info.get("currentPrice")
        avgv = avgv or info.get("averageVolume")
    except Exception:
        pass
    return Quote(symbol=symbol, last=last, bid=bid, ask=ask, close=close, volume=vol, avg_volume=avgv,
                 ts=time.time(), source="yahoo", session=market_hours.session_from_provider(state))


def last_price(symbol: str) -> float | None:
    q = quote(symbol)
    return q.mid or q.last or q.close


# ------------------------------------------------------------------------------------------ chart bars
CHART_INTERVALS = {            # interval -> (yfinance period, is intraday). Yahoo limits: 5m/15m 60 days, 1h 730 days.
    "5m": ("60d", True), "15m": ("60d", True), "1h": ("730d", True),
    "1d": ("10y", False), "1wk": ("20y", False), "1mo": ("max", False),
}


def bars(symbol: str, interval: str = "1d") -> dict:
    """OHLCV bars for the chart: {"source", "interval", "bars": [{time, open, high, low, close, volume}]}.
    time = "YYYY-MM-DD" for daily and above, unix seconds for intraday. Daily comes from IB when connected, everything else from Yahoo."""
    if interval not in CHART_INTERVALS:
        raise ValueError(f"interval must be one of {sorted(CHART_INTERVALS)}")
    period, intraday = CHART_INTERVALS[interval]
    if interval == "1d":
        df = history(symbol, period, "1d")
        source = "IB (live)" if gateway().connected else "Yahoo"
        rows = [{"time": i.strftime("%Y-%m-%d"), **{k: float(r[k]) for k in ("open", "high", "low", "close", "volume")}}
                for i, r in df.iterrows()]
        return {"source": source, "interval": interval, "bars": rows}

    def fetch():
        import yfinance as yf

        df = yf.Ticker(_yf_symbol(symbol)).history(period=period, interval=interval, auto_adjust=False, actions=False)
        if df is None or df.empty:
            return []
        out = []
        for ts, r in df.iterrows():
            t = int(ts.timestamp()) if intraday else ts.strftime("%Y-%m-%d")
            out.append({"time": t, "open": float(r["Open"]), "high": float(r["High"]), "low": float(r["Low"]),
                        "close": float(r["Close"]), "volume": float(r["Volume"])})
        return out

    ttl = 120 if intraday else get_settings().ttl_history
    rows = get_cache().get_or_set(f"bars:{symbol.upper()}:{interval}", ttl, fetch) or []
    return {"source": "Yahoo", "interval": interval, "bars": rows}


# ------------------------------------------------------------------------------------------ dividends & calendar
def dividends(symbol: str) -> list[dict]:
    """Cash dividend history [{date, amount}], oldest first (Yahoo; empty for non-payers). Cached like prices."""
    def fetch():
        import yfinance as yf

        s = yf.Ticker(_yf_symbol(symbol)).dividends
        if s is None or len(s) == 0:
            return []
        return [{"date": str(idx)[:10], "amount": float(v)} for idx, v in s.items() if v == v and v > 0]

    try:
        return get_cache().get_or_set(f"divs:{symbol.upper()}", get_settings().ttl_history, fetch) or []
    except Exception as exc:
        log.debug("dividends failed for %s: %s", symbol, exc)
        return []


def calendar(symbol: str) -> dict:
    """Upcoming events from Yahoo: {earnings_date, ex_dividend_date, dividend_date} as ISO strings (None when unknown)."""
    def fetch():
        import yfinance as yf

        cal = yf.Ticker(_yf_symbol(symbol)).calendar or {}
        first = lambda v: (v[0] if isinstance(v, (list, tuple)) and v else v)  # noqa: E731 (Yahoo gives a list of dates)
        iso = lambda v: str(v)[:10] if v else None  # noqa: E731
        return {"earnings_date": iso(first(cal.get("Earnings Date"))), "ex_dividend_date": iso(cal.get("Ex-Dividend Date")),
                "dividend_date": iso(cal.get("Dividend Date"))}

    try:
        return get_cache().get_or_set(f"cal:{symbol.upper()}", 6 * 3600, fetch) or {}
    except Exception as exc:
        log.debug("calendar failed for %s: %s", symbol, exc)
        return {}


def earnings_dates(symbol: str, limit: int = 12) -> list[dict]:
    """Earnings dates, newest first: [{date, eps_estimate, eps_actual, surprise_pct}] (actual is None for future dates)."""
    def fetch():
        import yfinance as yf

        df = yf.Ticker(_yf_symbol(symbol)).get_earnings_dates(limit=limit)
        if df is None or df.empty:
            return []
        num = lambda v: float(v) if v == v and v is not None else None  # noqa: E731 (NaN -> None)
        return [{"date": str(idx)[:10], "eps_estimate": num(r.get("EPS Estimate")),
                 "eps_actual": num(r.get("Reported EPS")), "surprise_pct": num(r.get("Surprise(%)"))}
                for idx, r in df.iterrows()]

    try:
        return get_cache().get_or_set(f"earn:{symbol.upper()}:{limit}", 6 * 3600, fetch) or []
    except Exception as exc:
        log.debug("earnings dates failed for %s: %s", symbol, exc)
        return []
