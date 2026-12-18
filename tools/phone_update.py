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


def money(x: float) -> str:
    return f"-${abs(x):,.0f}" if x < 0 else f"${x:,.0f}"


def pct(x) -> str:
    return "n/a" if x is None else f"{x:+.1f}%"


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


def build(db: sqlite3.Connection, skip: set[str], mode: str, now: datetime, quote=yahoo, since: datetime | None = None) -> str:
    cache: dict[str, tuple] = {}

    def px(sym):
        if sym not in cache:
            cache[sym] = quote(sym, mode)
        return cache[sym]

    since = since or now - timedelta(hours=24)
    tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    label = {"live": "market open", "pre": "pre-market", "close": "after close"}[mode]
    ports, hits, trades, movers, unpriced = [], {}, [], {}, set()
    for p in db.execute("select * from portfolios order by id"):
        if p["name"].strip().lower() in skip:
            continue
        pid, cash = p["id"], float(p["cash"] or 0)
        marks = {}
        if "daily_marks" in tables:
            for m in db.execute("select key, qty, price from daily_marks where portfolio_id=? order by day", (pid,)):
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
            rows.append(dict(key=r["key"], sym=r["symbol"], stk=stk, qty=qty, price=last, mv=mv, how=how, day=day,
                             gain=(mv - cost) / abs(cost) * 100 if cost else None, dday=mv - (ref or last) * qty * mult))
            if stk and day is not None and how == "live":
                movers[r["symbol"]] = (day, last)
        deposits = sum(float(x[0] or 0) for x in db.execute(
            "select amount from cash_deposits where portfolio_id=?", (pid,))) if "cash_deposits" in tables else 0.0
        eq, paid = cash + value, float(p["starting_cash"] or 0) + deposits
        ports.append(dict(name=p["name"], eq=eq, cash=cash, dday=value - prev, paid=paid, rows=rows))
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
            trades.append(f"- {p['name']}: {t['side'].title()} {float(t['qty']):g} {t['key']} @ ${float(t['price']):,.2f}"
                          + (f" ({_bkk(t['ts'])})" if t["ts"] else ""))

    tot = sum(x["eq"] for x in ports)
    tday = sum(x["dday"] for x in ports)
    tpaid = sum(x["paid"] for x in ports)
    base = tot - tday
    out = [f"**VMI update · {now.astimezone(BKK):%a %-d %b, %-I:%M %p} Bangkok · {label}**",
           f"Total {money(tot)} · today {pct(tday / base * 100 if base else None)} ({signed(tday)}) · "
           f"since start {pct((tot / tpaid - 1) * 100 if tpaid else None)}", ""]
    for x in ports:
        b = x["eq"] - x["dday"]
        out.append(f"**{x['name']}** {money(x['eq'])} · cash {money(x['cash'])} · today {pct(x['dday'] / b * 100 if b else None)} "
                   f"({signed(x['dday'])}) · since start {pct((x['eq'] / x['paid'] - 1) * 100 if x['paid'] else None)}")
        if not x["rows"]:
            out.append("- No positions")
        for r in sorted(x["rows"], key=lambda r: -abs(r["mv"])):
            w = r["mv"] / x["eq"] * 100 if x["eq"] else 0
            if r["stk"]:
                tail = f"day {pct(r['day'])}" if r["how"] == "live" else r["how"]
                out.append(f"- {r['key']} {r['qty']:g} sh @ ${r['price']:,.2f} · {tail} · {money(r['mv'])} · "
                           f"P/L {pct(r['gain'])} · {w:.1f}%")
            else:
                out.append(f"- {r['key']} ×{r['qty']:g} · {money(r['mv'])} ({r['how']}) · P/L {pct(r['gain'])} · {w:.1f}%")
        out.append("")
    if movers:
        ranked = sorted(movers.items(), key=lambda kv: kv[1][0])
        up = [f"{s} {pct(d)}" for s, (d, _) in reversed(ranked) if d > 0][:3]
        down = [f"{s} {pct(d)}" for s, (d, _) in ranked if d < 0][:3]
        out.append("**Top movers today**")
        out.append("- Up: " + (", ".join(up) or "none"))
        out.append("- Down: " + (", ".join(down) or "none"))
        out.append("")
    levels_out = [f"**VMI buy levels hit · {now.astimezone(BKK):%a %-d %b, %-I:%M %p} Bangkok · {label}**"]
    for sym in sorted(hits):
        h = hits[sym]
        lv = ", ".join(f"{l:g}" for l in sorted(h["levels"], reverse=True))
        levels_out.append(f"- {sym} ${h['price']:,.2f} ≤ {lv} ({', '.join(h['in'])})")
    if not hits:
        levels_out.append("- None")
    while out and out[-1] == "":
        out.pop()
    notes = []
    if any(not r["stk"] for x in ports for r in x["rows"]):
        notes.append("options at the last app price or at cost, as labelled")
    if unpriced:
        notes.append("no quote for " + ", ".join(sorted(unpriced)) + ", shown at app price or cost")
    if mode == "pre":
        notes.append("stocks at the latest extended-hours price vs last close")
    if notes:
        out += ["", "_Notes: " + "; ".join(notes) + "._"]
    if trades:  # orders that went through, last, only when there are any
        out += ["", f"**Orders filled since last update** ({since.astimezone(BKK):%a %-d %b %-I:%M %p})"] + trades
    text = "\n".join(out) if ports else out[0] + "\nNo portfolios to report."
    return text, "\n".join(levels_out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("account")
    ap.add_argument("--skip", action="append", default=[])
    ap.add_argument("--mode", choices=["auto", "live", "pre", "close"], default="auto")
    ap.add_argument("--out", default=str(ROOT / "az3"))
    ap.add_argument("--levels-out", default=str(ROOT / "az4"), help="buy levels hit, same encoding")
    a = ap.parse_args(argv)
    key = os.environ.get("VMI_KEY", "")
    if not key:
        sys.exit("VMI_KEY is not set")
    now = datetime.now(timezone.utc)
    text, levels = build(load(a.account, key), {s.strip().lower() for s in a.skip}, session(now) if a.mode == "auto" else a.mode, now,
                 since=last_update(now - timedelta(hours=24)))
    Path(a.out).write_text(base64.b64encode(text.encode()).decode() + "\n")
    Path(a.levels_out).write_text(base64.b64encode(levels.encode()).decode() + "\n")
    print(f"Wrote az3: {len(text.splitlines())} lines")


if __name__ == "__main__":
    main()
