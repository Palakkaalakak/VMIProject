"""Market data and analytics for the PDF report: benchmarks, market conditions, per-position analytics,
risk (beta, stress, correlation), income and a one-year look-back of today's weights. Free Yahoo data only.

gather(d) -> dict. Every part is optional: when a fetch fails, that part is None and the report skips it.
"""
from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

MACRO = [("S&P 500", "SPY"), ("Nasdaq 100", "QQQ"), ("Dow Jones", "DIA"), ("Russell 2000", "IWM"), ("Volatility (VIX)", "^VIX"),
         ("US 10-year yield", "^TNX"), ("US dollar index", "DX-Y.NYB"), ("Gold", "GC=F"), ("Oil (WTI)", "CL=F"), ("Bitcoin", "BTC-USD")]
SECTORS = [("Technology", "XLK"), ("Communication", "XLC"), ("Consumer discr.", "XLY"), ("Consumer staples", "XLP"),
           ("Financials", "XLF"), ("Health care", "XLV"), ("Industrials", "XLI"), ("Energy", "XLE"), ("Materials", "XLB"),
           ("Utilities", "XLU"), ("Real estate", "XLRE")]


def fetch_series(symbol: str, rng: str = "1y") -> dict | None:
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?range={rng}&interval=1d&events=div")
    for host in ("query1", "query2"):
        try:
            req = urllib.request.Request(url.replace("query1", host), headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.load(r)["chart"]["result"][0]
            pts = [(datetime.fromtimestamp(t, timezone.utc).date(), c) for t, c in
                   zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if c is not None]
            divs = [(datetime.fromtimestamp(int(v["date"]), timezone.utc).date(), float(v["amount"]))
                    for v in (res.get("events", {}).get("dividends") or {}).values()]
            return {"dates": [p[0] for p in pts], "close": [p[1] for p in pts], "divs": divs,
                    "last": res["meta"].get("regularMarketPrice") or (pts[-1][1] if pts else None)}
        except Exception:
            continue
    return None


def _ret(s, days):
    if not s or len(s["close"]) < 2:
        return None
    cut = s["dates"][-1] - timedelta(days=days)
    base = next((c for d, c in zip(s["dates"], s["close"]) if d >= cut), None)
    return (s["close"][-1] / base - 1) * 100 if base else None


def _ytd(s):
    if not s:
        return None
    y = s["dates"][-1].year
    prev = [c for d, c in zip(s["dates"], s["close"]) if d.year < y]
    return (s["close"][-1] / prev[-1] - 1) * 100 if prev else None


def _rets(s):
    return {d: c / p - 1 for (d, c), p in zip(list(zip(s["dates"], s["close"]))[1:], s["close"]) if p}


def _rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for a, b in zip(closes[-n - 1:], closes[-n:]):
        ch = b - a
        gains += max(ch, 0); losses += max(-ch, 0)
    return 100.0 if losses == 0 else 100 - 100 / (1 + gains / losses)


def _beta(r, m):
    common = [d for d in r if d in m]
    if len(common) < 30:
        return None
    x = [m[d] for d in common]; y = [r[d] for d in common]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    var = sum((a - mx) ** 2 for a in x)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / var if var else None


def _corr(a, b):
    common = [d for d in a if d in b][-126:]
    if len(common) < 30:
        return None
    x = [a[d] for d in common]; y = [b[d] for d in common]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sx = math.sqrt(sum((v - mx) ** 2 for v in x)); sy = math.sqrt(sum((v - my) ** 2 for v in y))
    return sum((u - mx) * (v - my) for u, v in zip(x, y)) / (sx * sy) if sx and sy else None


def _price_on(s, day):
    for d, c in zip(s["dates"], s["close"]):
        if d >= day:
            return c
    return None


def _stats(series):
    rets = [b / a - 1 for a, b in zip(series, series[1:]) if a]
    if len(rets) < 20:
        return None
    m = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252)
    peak, mdd = series[0], 0.0
    for v in series:
        peak = max(peak, v); mdd = min(mdd, v / peak - 1)
    total = series[-1] / series[0] - 1
    return dict(ret=total * 100, vol=vol * 100, mdd=mdd * 100, ann=((1 + m) ** 252 - 1) * 100)


def gather(d: dict, fetch=fetch_series) -> dict:
    held = sorted({r["sym"] for p in d["ports"] for r in p["rows"] if r["stk"]})
    want = {s: "1y" for s in held} | {s: "1y" for _, s in MACRO + SECTORS} | {"SPY": "5y", "QQQ": "5y"}
    with ThreadPoolExecutor(8) as ex:
        data = dict(zip(want, ex.map(lambda kv: fetch(kv[0], kv[1]), want.items())))
    spy, qqq = data.get("SPY"), data.get("QQQ")
    spy_r = _rets(spy) if spy else {}
    today = date.today()
    pos = {}
    for s in held:
        x = data.get(s)
        if not x or len(x["close"]) < 30:
            continue
        c = x["close"]
        hi, lo = max(c[-252:]), min(c[-252:])
        divs12 = sum(a for dd, a in x["divs"] if dd >= x["dates"][-1] - timedelta(days=365))
        pos[s] = dict(r1m=_ret(x, 30), r3m=_ret(x, 91), ytd=_ytd(x), r1y=_ret(x, 365), hi=hi, lo=lo,
                      range_pos=(c[-1] - lo) / (hi - lo) * 100 if hi > lo else None,
                      dma50=sum(c[-50:]) / min(50, len(c)), dma200=sum(c[-200:]) / min(200, len(c)) if len(c) >= 120 else None,
                      rsi=_rsi(c), beta=_beta(_rets(x), spy_r) if spy_r else None, yld=divs12 / c[-1] * 100 if c[-1] else 0.0,
                      vol=(_stats(c[-252:]) or {}).get("vol"), rets=_rets(x), series=x)
    # macro + sectors
    def snap(name, s):
        x = data.get(s)
        if not x or len(x["close"]) < 2:
            return None
        c = x["close"]
        return dict(name=name, sym=s, last=c[-1], day=(c[-1] / c[-2] - 1) * 100, r1m=_ret(x, 30), ytd=_ytd(x),
                    above200=c[-1] > sum(c[-200:]) / min(200, len(c)) if len(c) >= 120 else None)
    macro = [m for m in (snap(n, s) for n, s in MACRO) if m]
    sectors = [m for m in (snap(n, s) for n, s in SECTORS) if m]
    # per portfolio
    port = {}
    for p in d["ports"]:
        eq = p["eq"] or 1
        stk = [r for r in p["rows"] if r["stk"] and r["sym"] in pos]
        w = {r["sym"]: 0.0 for r in stk}
        for r in stk:
            w[r["sym"]] += r["mv"] / eq
        beta = sum(w[s] * pos[s]["beta"] for s in w if pos[s]["beta"] is not None) if w else None
        wsum = lambda k: (sum(w[s] * (pos[s][k] or 0) for s in w) if w else None)
        income = sum(r["mv"] * pos[r["sym"]]["yld"] / 100 for r in stk)
        bench = {}
        if p.get("start"):
            sd = p["start"].date()
            for name, x in (("SPY", spy), ("QQQ", qqq)):
                if x:
                    base = _price_on(x, sd)
                    if base:
                        tot = (x["close"][-1] / base - 1) * 100
                        yrs = (x["dates"][-1] - sd).days / 365.25
                        bench[name] = dict(total=tot, cagr=((1 + tot / 100) ** (1 / yrs) - 1) * 100 if yrs >= 0.25 else None)
        # one-year look-back of today's weights (cash flat)
        look = None
        if spy and w:
            days = spy["dates"][-252:]
            idx = {s: dict(zip(pos[s]["series"]["dates"], pos[s]["series"]["close"])) for s in w}
            vals, lastp = [], {s: None for s in w}
            cash_w = max(0.0, 1 - sum(w.values()))
            first = {}
            for dd in days:
                v = cash_w
                ok = True
                for s in w:
                    pr = idx[s].get(dd, lastp[s])
                    if pr is None:
                        ok = False; break
                    lastp[s] = pr
                    first.setdefault(s, pr)
                    v += w[s] * pr / first[s]
                if ok:
                    vals.append((dd, v))
            if len(vals) > 40:
                bd = [dd for dd, _ in vals]
                look = dict(dates=bd, port=[v / vals[0][1] * 100 for _, v in vals],
                            spy=[_price_on(spy, dd) / _price_on(spy, bd[0]) * 100 for dd in bd],
                            qqq=[_price_on(qqq, dd) / _price_on(qqq, bd[0]) * 100 for dd in bd] if qqq else None)
                look["stats"] = {k: _stats(look[k]) for k in ("port", "spy", "qqq") if look.get(k)}
        port[p["name"]] = dict(beta=beta, r1m=wsum("r1m"), r3m=wsum("r3m"), ytd=wsum("ytd"), r1y=wsum("r1y"),
                               income=income, yld=income / eq * 100, bench=bench, look=look,
                               above200=sum(1 for s in w if pos[s]["dma200"] and pos[s]["series"]["close"][-1] > pos[s]["dma200"]),
                               n=len(w))
    # correlation of the ten largest combined holdings
    comb = {}
    for p in d["ports"]:
        for r in p["rows"]:
            if r["stk"] and r["sym"] in pos:
                comb[r["sym"]] = comb.get(r["sym"], 0) + r["mv"]
    top = [s for s, _ in sorted(comb.items(), key=lambda kv: -kv[1])[:10]]
    corr = [[_corr(pos[a]["rets"], pos[b]["rets"]) if a != b else 1.0 for b in top] for a in top] if len(top) >= 3 else None
    vix = next((m["last"] for m in macro if m["sym"] == "^VIX"), None)
    tnx = next((m["last"] for m in macro if m["sym"] == "^TNX"), None)
    spy_m = next((m for m in macro if m["sym"] == "SPY"), None)
    return dict(pos=pos, macro=macro, sectors=sectors, port=port, corr=(top, corr) if corr else None, vix=vix,
                rf=(tnx / 100 if tnx and tnx < 20 else tnx / 1000 if tnx else 0.04), spy=spy_m,
                spy_series=spy, qqq_series=qqq, today=today)
