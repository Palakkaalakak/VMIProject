"""Phone update on one account's portfolios, written to az3 (base64 of plain text, not encryption);
buy levels hit go to az4, encoded the same way.

Runs in GitHub Actions (.github/workflows/phone-update.yml). Read-only: decrypts the account's backup with the
VMI_KEY secret exactly as the app does, prices stocks with Yahoo's free chart endpoint, and writes only az3.

    VMI_KEY=... python tools/phone_update.py pinga011 --skip Balanced --skip Mimmi
"""
from __future__ import annotations

import argparse, base64, gzip, json, os, sqlite3, sys, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = ROOT / "backups" / "vmi" / "v1" / "accounts"
ET, BKK = ZoneInfo("America/New_York"), ZoneInfo("Asia/Bangkok")


def load(account: str, key: str) -> sqlite3.Connection:
    snap = json.loads(gzip.decompress(Fernet(key.strip().encode("ascii")).decrypt((ACCOUNTS / f"{account}.fernet").read_bytes())))
    if not snap.get("db"):
        sys.exit(f"No workspace in the {account} backup")
    data = base64.b64decode(snap["db"])
    db = sqlite3.connect(":memory:")
    db.deserialize(data[:18] + b"\x01\x01" + data[20:])  # same as vmi.portfolio_preview: ignore WAL sidecar
    db.row_factory = sqlite3.Row
    return db


def session(now: datetime) -> str:
    et = now.astimezone(ET)
    mins = et.hour * 60 + et.minute
    if et.weekday() < 5 and 570 <= mins < 960:
        return "live"
    return "pre" if et.weekday() < 5 and mins < 570 else "close"


def _get(url: str):
    for host in ("query1", "query2"):
        try:
            req = urllib.request.Request(url.replace("query1", host), headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)["chart"]["result"][0]
        except Exception as e:
            err = e
    raise err


def yahoo(symbol: str, mode: str):
    """(price, reference) where reference is the previous close the day change is measured from."""
    base = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
    try:
        res = _get(base + "?range=5d&interval=1d")
        meta = res["meta"]
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        last = meta.get("regularMarketPrice") or (closes[-1] if closes else None)
        if mode == "pre":
            ref, px = last, last
            try:
                ext = _get(base + "?range=1d&interval=5m&includePrePost=true")
                bars = [c for c in ext["indicators"]["quote"][0]["close"] if c is not None]
                px = bars[-1] if bars else last
            except Exception:
                pass
            return px, ref
        return last, (closes[-2] if len(closes) > 1 else None)
    except Exception:
        return None, None


def yahoo_ext(symbol: str):
    """(extended-hours price, "pre-market" | "after-hours", regular-session price) from the latest pre/post bar, else None.
    Shown beside the official figures; it never replaces them."""
    try:
        res = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
                   "?range=1d&interval=5m&includePrePost=true")
        meta, ts = res["meta"], res.get("timestamp") or []
        closes = res["indicators"]["quote"][0]["close"]
        bars = [(t, c) for t, c in zip(ts, closes) if c is not None]
        reg = meta.get("regularMarketPrice")
        tp = meta.get("currentTradingPeriod") or {}
        start, end = (tp.get("regular") or {}).get("start"), (tp.get("regular") or {}).get("end")
        if not bars or not reg or not start or not end:
            return None
        t, px = bars[-1]
        pre_start = (tp.get("pre") or {}).get("start") or start
        if start <= t < end:
            return None  # regular session: no extended-hours price
        if pre_start <= t < start:
            return px, "pre-market", reg
        return px, "after-hours", reg  # after today's close, or the last session's after-hours before today's pre-market
    except Exception:
        return None


def yahoo_divs(symbol: str):
    """Cash dividends per share as [(ex-date, amount)] over the past five years, or None when the fetch fails."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           "?range=5y&interval=1mo&events=div")
    try:
        res = _get(url)
    except Exception:
        return None
    return [(datetime.fromtimestamp(int(v["date"]), timezone.utc), float(v["amount"]))
            for v in (res.get("events", {}).get("dividends") or {}).values()]


def dividends_received(db, pid: int, rows: list, start, divs) -> float | None:
    """Dividends the portfolio's stocks paid while it held them, from its trades (cash kept, not reinvested).
    Shares held on each ex-date come from the trades before it, scaled so they end at today's quantity (covers splits).
    A stock with no trades is treated as held at today's quantity since the start. None when any fetch fails."""
    if not start:
        return None
    cols = {r[1] for r in db.execute("pragma table_info(trades)")}
    lots: dict[str, list] = {}
    for t in db.execute("select * from trades where portfolio_id=? order by ts", (pid,)):
        key = t["key"]
        if not key or " " in str(key):  # options and other non-stock keys
            continue
        sym = t["symbol"] if "symbol" in cols and t["symbol"] else key
        q = float(t["qty"] or 0) * (-1 if str(t["side"]).lower().startswith("s") else 1)
        lots.setdefault(sym, []).append((_date(t["ts"]) or start, q))
    now_qty = {}
    for r in rows:
        if r["stk"]:
            now_qty[r["sym"]] = now_qty.get(r["sym"], 0.0) + r["qty"]
    total = 0.0
    for sym in set(lots) | set(now_qty):
        paid = divs(sym)
        if paid is None:
            return None
        events = lots.get(sym, [])
        net = sum(q for _, q in events)
        qty = now_qty.get(sym, 0.0)
        r = qty / net if qty and net and qty * net > 0 else None
        split = r is not None and r >= 1.5 and abs(r - round(r)) < 0.01  # e.g. 4:1 split after the trades
        f = r if split else 1.0
        base = 0.0 if split else qty - net  # shares with no trade on record: held since the start
        held = lambda t, ev=events, f=f, base=base: base + f * sum(q for d, q in ev if d < t)
        total += sum(held(d) * a for d, a in paid if d > start)
    return total


def money(x: float) -> str:
    return f"-${abs(x):,.0f}" if x < 0 else f"${x:,.0f}"


def pct(x) -> str:
    return "n/a" if x is None else f"{(0.0 if abs(x) < 0.05 else x):+.1f}%"


def signed(x: float) -> str:
    return ("+" if x >= 0 else "-") + f"${abs(x):,.0f}"


def last_update(default: datetime) -> datetime:
    """Commit time of the previous az3, from GitHub's public API; falls back to 24 hours."""
    repo = os.environ.get("GITHUB_REPOSITORY", "Palakkaalakak/VMIProject")
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/commits?path=az3&per_page=1",
                                     headers={"User-Agent": "vmi-phone-update", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return datetime.fromisoformat(json.load(r)[0]["commit"]["committer"]["date"].replace("Z", "+00:00"))
    except Exception:
        return default


def _bkk(ts) -> str:
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(BKK).strftime("%a %-I:%M %p")
    except ValueError:
        return str(ts)[:16]


def _date(v):
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def cagr(eq: float, paid: float, start: datetime | None, now: datetime):
    if not (paid and start and eq > 0):
        return None
    years = (now - start).total_seconds() / 31_557_600
    return ((eq / paid) ** (1 / years) - 1) * 100 if years >= 0.25 else None  # under 3 months, annualising misleads


_CLOSE_CACHE: dict = {}


def yahoo_close_on(symbol: str, day: str):
    """Last daily close on or before day (YYYY-MM-DD), split-adjusted as Yahoo serves it; None when the fetch fails."""
    k = (symbol, day)
    if k in _CLOSE_CACHE:
        return _CLOSE_CACHE[k]
    end = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(days=1)
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?period1={int((end - timedelta(days=12)).timestamp())}&period2={int(end.timestamp())}&interval=1d")
    try:
        res = _get(url)
        pts = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        v = float(pts[-1]) if pts else None
    except Exception:
        v = None
    _CLOSE_CACHE[k] = v
    return v


def ytd_return(db, pid: int, rows: list, start, eq: float, cash: float, history: list, now, close_on) -> tuple:
    """(YTD %, basis) for the current calendar year. Basis: 'since start' if the portfolio began this year,
    'marks' from the app's last daily mark of last year, or 'rebuilt' from today's holdings minus this year's trades
    priced at last year's final close. (None, None) when it can't be worked out."""
    y = now.year
    if start and start.year >= y:
        return None, "since start"
    cutoff = f"{y - 1}-12-31"
    base = [v for d, v in history if str(d)[:10] <= cutoff and str(d)[:10] >= f"{y - 1}-12-20"]
    if base:
        return (eq / base[-1] - 1) * 100, "marks"
    tcols = {r[1] for r in db.execute("pragma table_info(trades)")}
    qty: dict[str, float] = {}
    for r in rows:
        if not r["stk"]:
            return None, None  # options make a rebuilt value unreliable
        qty[r["sym"]] = qty.get(r["sym"], 0.0) + r["qty"]
    c = cash
    for t in db.execute("select * from trades where portfolio_id=? and substr(replace(ts,'T',' '),1,10) > ?", (pid, cutoff)):
        key = t["key"]
        if not key or " " in str(key):
            return None, None
        sym = t["symbol"] if "symbol" in tcols and t["symbol"] else key
        sgn = -1 if str(t["side"]).lower().startswith("s") else 1
        q, pr = float(t["qty"] or 0), float(t["price"] or 0)
        qty[sym] = qty.get(sym, 0.0) - sgn * q
        c += sgn * q * pr
    later = 0.0
    dcols = {r[1] for r in db.execute("pragma table_info(cash_deposits)")} if "cash_deposits" in {
        r[0] for r in db.execute("select name from sqlite_master where type='table'")} else set()
    dc = next((x for x in ("ts", "day", "date", "created_at") if x in dcols), None)
    if dc:
        later = sum(float(x[0] or 0) for x in db.execute(
            f"select amount from cash_deposits where portfolio_id=? and substr({dc},1,10) > ?", (pid, cutoff)))
    c -= later
    total = c
    for sym, q in qty.items():
        if abs(q) < 1e-9:
            continue
        px = close_on(sym, cutoff)
        if px is None:
            return None, None
        total += q * px
    return ((eq - later) / total - 1) * 100 if total > 0 else None, "rebuilt"


def analyse(db: sqlite3.Connection, skip: set[str], mode: str, now: datetime, quote=yahoo, since: datetime | None = None,
            divs=yahoo_divs, close_on=yahoo_close_on, ext_quote=yahoo_ext) -> dict:
    """All numbers the chat text, az4 and the PDF report need. No formatting here."""
    cache: dict[str, tuple] = {}

    def px(sym):
        if sym not in cache:
            cache[sym] = quote(sym, mode)
        return cache[sym]

    ext_cache: dict[str, tuple | None] = {}

    def ext(sym):
        """Pre-market / after-hours quote, outside the regular session only."""
        if mode == "live" or not ext_quote:
            return None
        if sym not in ext_cache:
            try:
                ext_cache[sym] = ext_quote(sym)
            except Exception:
                ext_cache[sym] = None
        return ext_cache[sym]

    since = since or now - timedelta(hours=24)
    tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    cols = {r[1] for r in db.execute("pragma table_info(portfolios)")}
    ports, hits, trades, movers, unpriced = [], {}, [], {}, set()
    # Intrinsic values: the portfolio's own tranche plan first, else the first watchlist that has one
    plan_iv, watch_iv, watch = {}, {}, []
    if "tranche_plans" in tables and "intrinsic_value" in {r[1] for r in db.execute("pragma table_info(tranche_plans)")}:
        for r in db.execute("select portfolio_id, symbol, intrinsic_value from tranche_plans where intrinsic_value > 0"):
            plan_iv[(r[0], r[1])] = float(r[2])
    if "watch_items" in tables and "watchlists" in tables:
        for r in db.execute("select w.name, i.symbol, i.intrinsic_value from watch_items i join watchlists w "
                            "on w.id = i.watchlist_id order by w.id, i.symbol"):
            iv = float(r[2]) if r[2] and float(r[2]) > 0 else None
            if iv:
                watch_iv.setdefault(r[1], iv)
            watch.append(dict(list=r[0].strip(), sym=r[1], iv=iv, wid=None))
        for w, r in zip(watch, db.execute("select i.watchlist_id from watch_items i join watchlists w "
                                          "on w.id = i.watchlist_id order by w.id, i.symbol")):
            w["wid"] = r[0]
    wl_ids = {r[1].strip().lower(): r[0] for r in db.execute("select id, name from watchlists")} if "watchlists" in tables else {}

    def port_watchlist(p):
        """The watchlist a portfolio is sized from (settings), else the one its name points to (Growth / Defensive)."""
        try:
            wid = json.loads(p["settings"] or "{}").get("watchlist_id") if "settings" in p.keys() else None
        except (ValueError, AttributeError):
            wid = None
        if wid:
            return wid
        n = p["name"].strip().lower()
        for name, i in wl_ids.items():
            if name and (name in n or (name.startswith("def") and "def" in n)):
                return i
        return None
    for p in db.execute("select * from portfolios order by id"):
        if p["name"].strip().lower() in skip:
            continue
        pid, cash = p["id"], float(p["cash"] or 0)
        marks, history = {}, []
        if "daily_marks" in tables:
            for m in db.execute("select day, key, qty, price, value from daily_marks where portfolio_id=? order by day", (pid,)):
                if m["key"] == "__portfolio__":
                    if m["value"] is not None:
                        history.append((m["day"], float(m["value"])))
                else:
                    marks[m["key"]] = (m["qty"], m["price"])
        rows, value, prev = [], 0.0, 0.0
        for r in db.execute("select * from positions where portfolio_id=? and qty != 0 order by symbol, key", (pid,)):
            qty, mult = float(r["qty"]), int(r["multiplier"] or 1)
            cost = float(r["avg_cost"] or 0) * qty * mult
            stk = r["sec_type"] == "STK"
            last, ref = px(r["symbol"]) if stk else (None, None)
            how = "live"
            if last is None:
                mq, mp = marks.get(r["key"], (None, None))
                if mp is not None and mq == qty:
                    last, how = mp, "app price"
                else:
                    last, how = float(r["avg_cost"] or 0), "at cost"
                ref = last
                if stk:
                    unpriced.add(r["symbol"])
            mv = last * qty * mult
            day = (last / ref - 1) * 100 if ref else None
            value += mv
            prev += (ref or last) * qty * mult
            rows.append(dict(key=r["key"], sym=r["symbol"], stk=stk, qty=qty, price=last, mv=mv, cost=cost, how=how,
                             day=day, gain=(mv - cost) / abs(cost) * 100 if cost else None, pnl=mv - cost,
                             realized=float(r["realized_pnl"] or 0) if "realized_pnl" in r.keys() else 0.0,
                             dday=mv - (ref or last) * qty * mult))
            iv = (plan_iv.get((pid, r["symbol"])) or watch_iv.get(r["symbol"])) if stk else None
            rows[-1].update(iv=iv, val=(last / iv - 1) * 100 if iv and last else None)
            e = ext(r["symbol"]) if stk and how == "live" else None
            if e:
                rows[-1].update(ext=e[0], ext_kind=e[1], ext_reg=e[2], ext_pct=(e[0] / e[2] - 1) * 100,
                                ext_dd=(e[0] - e[2]) * qty * mult, ext_shift=(last - e[2]) * qty * mult)
            if stk and day is not None and how == "live":
                movers[r["symbol"]] = (day, last)
        deposits = sum(float(x[0] or 0) for x in db.execute(
            "select amount from cash_deposits where portfolio_id=?", (pid,))) if "cash_deposits" in tables else 0.0
        eq, paid = cash + value, float(p["starting_cash"] or 0) + deposits
        # Start = earliest of creation, first trade (backdated trades count) and first daily mark.
        first_trade = db.execute("select min(replace(ts,'T',' ')) from trades where portfolio_id=?", (pid,)).fetchone()[0]
        cands = [_date(p["created_at"]) if "created_at" in cols else None, _date(first_trade),
                 _date(history[0][0]) if history else None]
        start = min((c for c in cands if c), default=None)
        for r in rows:
            r["weight"] = r["mv"] / eq * 100 if eq else 0.0
        rows.sort(key=lambda r: -abs(r["mv"]))
        b = eq - (value - prev)
        try:
            dv = dividends_received(db, pid, rows, start, divs) if divs else None
        except Exception as e:  # dividends must never stop the update
            print(f"Dividends skipped for {p['name']}: {e}")
            dv = None
        tr = eq + dv if dv is not None else None
        try:
            ytd, ytd_how = ytd_return(db, pid, rows, start, eq, cash, history, now, close_on)
        except Exception as e:  # YTD must never stop the update
            print(f"YTD skipped for {p['name']}: {e}")
            ytd, ytd_how = None, None
        if ytd_how == "since start":
            ytd = (eq / paid - 1) * 100 if paid else None
        ext_rows = [r for r in rows if r.get("ext") is not None]
        ext_dd = sum(r["ext_dd"] for r in ext_rows)
        eq_reg = eq - sum(r["ext_shift"] for r in ext_rows)  # equity at regular-session prices
        ext_info = dict(ext_kind=ext_rows[0]["ext_kind"], ext_dd=ext_dd, ext_pct=ext_dd / eq_reg * 100 if eq_reg else None,
                        ext_n=len(ext_rows)) if ext_rows else {}
        ports.append(dict(name=p["name"], wid=port_watchlist(p), **ext_info, eq=eq, cash=cash, dday=value - prev, day_pct=(value - prev) / b * 100 if b else None,
                          paid=paid, total_pct=(eq / paid - 1) * 100 if paid else None, start=start,
                          cagr=cagr(eq, paid, start, now), rows=rows, history=history, divs=dv, ytd=ytd, ytd_how=ytd_how,
                          tr_pct=(tr / paid - 1) * 100 if tr is not None and paid else None,
                          tr_cagr=cagr(tr, paid, start, now) if tr is not None else None))
        if "tranche_plans" in tables:
            for plan in db.execute("select symbol, buy_levels from tranche_plans where portfolio_id=? and status='active'", (pid,)):
                last, _ = px(plan["symbol"])
                try:
                    levels = json.loads(plan["buy_levels"] or "[]")
                except ValueError:
                    levels = []
                for lv in levels:
                    lp = lv.get("price") if isinstance(lv, dict) else lv
                    st = lv.get("status", "pending") if isinstance(lv, dict) else "pending"
                    if last and lp and st in ("pending", "alerted", "scheduled") and last <= float(lp):
                        h = hits.setdefault(plan["symbol"], {"price": last, "levels": set(), "in": []})
                        h["levels"].add(float(lp))
                        if p["name"] not in h["in"]:
                            h["in"].append(p["name"])
        cut = since.strftime("%Y-%m-%d %H:%M:%S")
        for t in db.execute("select ts, side, qty, key, price from trades where portfolio_id=? "
                            "and replace(ts,'T',' ')>=? order by ts", (pid, cut)):
            trades.append(dict(port=p["name"], side=t["side"].title(), qty=float(t["qty"]), key=t["key"],
                               price=float(t["price"]), ts=t["ts"]))
    tot = sum(x["eq"] for x in ports)
    tday = sum(x["dday"] for x in ports)
    tpaid = sum(x["paid"] for x in ports)
    starts = [x["start"] for x in ports if x["start"]]
    bench_ytd, bench_day, bench_ext = {}, {}, {}
    for b in ("SPY", "QQQ"):
        e = ext(b)
        bench_ext[b] = (e[1], (e[0] / e[2] - 1) * 100, e[0]) if e else None
        try:
            last, ref = px(b)
            bench_day[b] = (last / ref - 1) * 100 if last and ref else None
        except Exception:
            bench_day[b] = None
        try:
            last, base = px(b)[0], close_on(b, f"{now.year - 1}-12-31")
            bench_ytd[b] = (last / base - 1) * 100 if last and base else None
        except Exception:
            bench_ytd[b] = None
    for w in watch:  # price vs intrinsic value for every watchlist stock with one
        last = px(w["sym"])[0] if w["iv"] else None
        w.update(price=last, val=(last / w["iv"] - 1) * 100 if last and w["iv"] else None)
    for x in ports:  # each portfolio's valuations: its holdings (position) plus its watchlist stocks it doesn't hold
        held = {r["sym"] for r in x["rows"] if r["stk"]}
        x["vals"] = sorted([dict(sym=r["sym"], price=r["price"], iv=r["iv"], val=r["val"], src="position")
                            for r in x["rows"] if r["stk"] and r.get("val") is not None] +
                           [dict(sym=w["sym"], price=w["price"], iv=w["iv"], val=w["val"], src="watchlist")
                            for w in watch if w["wid"] == x["wid"] and w["sym"] not in held and w["val"] is not None],
                           key=lambda v: v["val"])
    return dict(now=now, mode=mode, bench_ytd=bench_ytd, bench_day=bench_day, bench_ext=bench_ext, watch=watch, label={"live": "market open", "pre": "pre-market", "close": "after close"}[mode],
                since=since, ports=ports, hits=hits, trades=trades, movers=movers, unpriced=unpriced,
                any_opt=any(not r["stk"] for x in ports for r in x["rows"]),
                total=dict(eq=tot, dday=tday, day_pct=tday / (tot - tday) * 100 if tot - tday else None, paid=tpaid,
                           total_pct=(tot / tpaid - 1) * 100 if tpaid else None,
                           cagr=cagr(tot, tpaid, min(starts) if starts else None, now)))


def since_start(x: dict) -> str:
    s = f"since start {pct(x['total_pct'])}" + (f" ({pct(x['cagr'])} CAGR)" if x.get("cagr") is not None else "")
    if x.get("ytd") is not None:
        s += f" · YTD {pct(x['ytd'])}"
    if x.get("divs") and x.get("tr_pct") is not None:
        s += f" · with dividends {pct(x['tr_pct'])}" + (f" ({pct(x['tr_cagr'])} CAGR)" if x.get("tr_cagr") is not None else "")
    return s


def chat_text(d: dict) -> str:
    now = d["now"]
    out = [f"**VMI update · {now.astimezone(BKK):%a %-d %b, %-I:%M %p} Bangkok · {d['label']}**", ""]
    for x in d["ports"]:
        out.append(f"**{x['name']}** {money(x['eq'])} · cash {money(x['cash'])} · today {pct(x['day_pct'])} "
                   f"({signed(x['dday'])}) · {since_start(x)}"
                   + (f" · {x['ext_kind']} {pct(x['ext_pct'])} ({signed(x['ext_dd'])})" if x.get("ext_kind") else ""))
        if not x["rows"]:
            out.append("- No positions")
        for r in x["rows"]:
            if r["stk"]:
                tail = f"day {pct(r['day'])}" if r["how"] == "live" else r["how"]
                out.append(f"- {r['key']} {r['qty']:g} sh @ ${r['price']:,.2f} · {tail} · {money(r['mv'])} · "
                           f"P/L {pct(r['gain'])} · {r['weight']:.1f}%"
                           + (f" · {r['ext_kind']} ${r['ext']:,.2f} ({pct(r['ext_pct'])})" if r.get("ext") is not None else ""))
            else:
                out.append(f"- {r['key']} ×{r['qty']:g} · {money(r['mv'])} ({r['how']}) · P/L {pct(r['gain'])} · {r['weight']:.1f}%")
        out.append("")
    if d["movers"]:
        ranked = sorted(d["movers"].items(), key=lambda kv: kv[1][0])
        up = [f"{s} {pct(v[0])}" for s, v in reversed(ranked) if v[0] > 0][:3]
        down = [f"{s} {pct(v[0])}" for s, v in ranked if v[0] < 0][:3]
        out += ["**Top movers today**", "- Up: " + (", ".join(up) or "none"), "- Down: " + (", ".join(down) or "none")]
    while out and out[-1] == "":
        out.pop()
    notes = []
    if d["any_opt"]:
        notes.append("options at the last app price or at cost, as labelled")
    if d["unpriced"]:
        notes.append("no quote for " + ", ".join(sorted(d["unpriced"])) + ", shown at app price or cost")
    if d["mode"] == "pre":
        notes.append("stocks at the latest extended-hours price vs last close")
    be = [f"{b} {v[0]} {pct(v[1])}" for b, v in (d.get("bench_ext") or {}).items() if v]
    if any(x.get("ext_kind") for x in d["ports"]) or be:
        notes.append("pre-market / after-hours figures are the latest extended-hours price vs the regular-session price, "
                     "shown beside the official values, which they don't change" + (f" ({', '.join(be)})" if be else ""))
    if notes:
        out += ["", "_Notes: " + "; ".join(notes) + "._"]
    if d["trades"]:  # orders that went through, last, only when there are any
        out += ["", f"**Orders filled since last update** ({d['since'].astimezone(BKK):%a %-d %b %-I:%M %p})"]
        out += [f"- {o['port']}: {o['side']} {o['qty']:g} {o['key']} @ ${o['price']:,.2f}" + (f" ({_bkk(o['ts'])})" if o["ts"] else "")
                for o in d["trades"]]
    return "\n".join(out) if d["ports"] else out[0] + "\nNo portfolios to report."


def levels_text(d: dict) -> str:
    out = [f"**VMI buy levels hit · {d['now'].astimezone(BKK):%a %-d %b, %-I:%M %p} Bangkok · {d['label']}**"]
    for sym in sorted(d["hits"]):
        h = d["hits"][sym]
        out.append(f"- {sym} ${h['price']:,.2f} ≤ {', '.join(f'{l:g}' for l in sorted(h['levels'], reverse=True))} ({', '.join(h['in'])})")
    return "\n".join(out + ([] if d["hits"] else ["- None"]))


def val_word(v) -> str:
    """Price vs intrinsic value: +12% over / 8% under."""
    return "" if v is None else (f"{v:.0f}% over IV" if v >= 0.5 else f"{-v:.0f}% under IV" if v <= -0.5 else "at IV")


def valuation_text(d: dict) -> str:
    """Price vs intrinsic value per portfolio: its holdings (position) and its watchlist's other stocks (watchlist)."""
    out = ["", "**Valuation (price vs intrinsic value)**"]
    linked = set()
    for x in d["ports"]:
        linked.add(x.get("wid"))
        if x.get("vals"):
            out.append(f"_{x['name'].strip()}_")
            out += [f"- {v['sym']} ({v['src']}): ${v['price']:,.2f} vs IV {v['iv']:g}, {val_word(v['val'])}" for v in x["vals"]]
    lists: dict[str, list] = {}
    for w in d.get("watch", []):
        if w["wid"] not in linked:
            lists.setdefault(w["list"], []).append(w)
    for name, items in lists.items():
        out.append(f"_{name} watchlist (no portfolio)_")
        for w in sorted(items, key=lambda w: (w["val"] is None, w["val"] or 0)):
            out.append(f"- {w['sym']} (watchlist): " + (f"${w['price']:,.2f} vs IV {w['iv']:g}, {val_word(w['val'])}"
                                                        if w["val"] is not None else "no IV or price"))
    return "\n".join(out)


def supports_text(db, skip: set[str]) -> str:
    """Full support/buy levels per portfolio and the watchlists, for az3 (not the PDF)."""
    tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    out = ["", "**Supports (buy levels) by portfolio**"]
    def lv(raw):
        try:
            x = json.loads(raw or "[]")
        except ValueError:
            return str(raw)
        return ", ".join(f"{v.get('price'):g} ({v.get('status', 'pending')})" if isinstance(v, dict) else f"{float(v):g}" for v in x)
    if "tranche_plans" in tables:
        for p in db.execute("select id, name from portfolios order by id"):
            if p["name"].strip().lower() in skip:
                continue
            plans = list(db.execute("select * from tranche_plans where portfolio_id=? and status='active' order by symbol", (p["id"],)))
            if not plans:
                continue
            out.append(f"_{p['name'].strip()}_")
            for r in plans:
                iv = r["intrinsic_value"] if "intrinsic_value" in r.keys() else None
                out.append(f"- {r['symbol']}: {lv(r['buy_levels'])}" + (f" · IV {iv:g}" if iv else ""))
    if "watchlists" in tables and "watch_items" in tables:
        out += ["", "**Watchlists**"]
        for w in db.execute("select id, name from watchlists order by id"):
            items = list(db.execute("select * from watch_items where watchlist_id=? order by symbol", (w["id"],)))
            out.append(f"_{w['name'].strip()}_ ({len(items)})")
            for r in items:
                iv = r["intrinsic_value"]
                out.append(f"- {r['symbol']}: supports {lv(r['supports'])}" + (f" · IV {iv:g}" if iv else "") + (f" · {r['stage']}" if r["stage"] else ""))
    return "\n".join(out)


def build(db, skip, mode, now, quote=yahoo, since=None):
    d = analyse(db, skip, mode, now, quote, since)
    return chat_text(d), levels_text(d)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("account")
    ap.add_argument("--skip", action="append", default=[])
    ap.add_argument("--mode", choices=["auto", "live", "pre", "close"], default="auto")
    ap.add_argument("--out", default=str(ROOT / "az3"))
    ap.add_argument("--report-out", default="", help="PDF report, base64 (e.g. az5)")
    ap.add_argument("--brief-out", default="", help="one-page bite-sized PDF, base64 (e.g. az6)")
    ap.add_argument("--levels-out", default=str(ROOT / "az4"), help="buy levels hit, same encoding")
    a = ap.parse_args(argv)
    key = os.environ.get("VMI_KEY", "")
    if not key:
        sys.exit("VMI_KEY is not set")
    now = datetime.now(timezone.utc)
    db = load(a.account, key)
    d = analyse(db, {s.strip().lower() for s in a.skip}, session(now) if a.mode == "auto" else a.mode, now,
                since=last_update(now - timedelta(hours=24)))
    text, levels = chat_text(d), levels_text(d)
    text += "\n" + valuation_text(d) + "\n" + supports_text(db, {s.strip().lower() for s in a.skip})
    Path(a.out).write_text(base64.b64encode(text.encode()).decode() + "\n")
    Path(a.levels_out).write_text(base64.b64encode(levels.encode()).decode() + "\n")
    if a.report_out:
        from phone_report import render  # matplotlib + reportlab, only needed for the PDF
        Path(a.report_out).write_text(base64.b64encode(render(d)).decode() + "\n")
    if a.brief_out:
        from phone_report import render_brief
        Path(a.brief_out).write_text(base64.b64encode(render_brief(d)).decode() + "\n")
    for x in d["ports"]:
        print(f"{x['name']}: start {x['start']:%Y-%m-%d}" if x["start"] else f"{x['name']}: no start date")
    print(f"Wrote az3: {len(text.splitlines())} lines")


if __name__ == "__main__":
    main()
