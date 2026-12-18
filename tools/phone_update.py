"""Short phone update on one account's portfolios, written to az3 (base64 of plain text, not encryption).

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
MAX_WORDS = 120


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
    return f"${x:,.0f}"


def pct(x) -> str:
    return "n/a" if x is None else f"{x:+.1f}%"


def build(db: sqlite3.Connection, skip: set[str], mode: str, now: datetime, quote=yahoo) -> str:
    cache: dict[str, tuple] = {}

    def px(sym):
        if sym not in cache:
            cache[sym] = quote(sym, mode)
        return cache[sym]

    tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    since = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")
    label = {"live": "live", "pre": "pre-market", "close": "last close"}[mode]
    head = f"VMI {now.astimezone(BKK):%a %-d %b %-I:%M %p} ({label})"
    blocks, any_opt, unpriced = [], False, set()
    for p in db.execute("select * from portfolios order by id"):
        if p["name"].strip().lower() in skip:
            continue
        pid, cash = p["id"], float(p["cash"] or 0)
        marks = {}
        if "daily_marks" in tables:
            for m in db.execute("select key, qty, price from daily_marks where portfolio_id=? order by day", (pid,)):
                marks[m["key"]] = (m["qty"], m["price"])
        value = prev = 0.0
        for r in db.execute("select * from positions where portfolio_id=? and qty != 0", (pid,)):
            qty, mult = float(r["qty"]), int(r["multiplier"] or 1)
            last, ref = px(r["symbol"]) if r["sec_type"] == "STK" else (None, None)
            if last is None:
                any_opt = any_opt or r["sec_type"] != "STK"
                if r["sec_type"] == "STK":
                    unpriced.add(r["symbol"])
                mq, mp = marks.get(r["key"], (None, None))
                last = mp if mp is not None and mq == qty else float(r["avg_cost"] or 0)
                ref = last
            value += last * qty * mult
            prev += (ref or last) * qty * mult
        deposits = sum(float(x[0] or 0) for x in db.execute(
            "select amount from cash_deposits where portfolio_id=?", (pid,))) if "cash_deposits" in tables else 0.0
        eq, paid = cash + value, float(p["starting_cash"] or 0) + deposits
        day = (value - prev) / (eq - (value - prev)) * 100 if eq - (value - prev) else None
        line = f"{p['name']} {money(eq)}, day {pct(day)}, total {pct((eq / paid - 1) * 100 if paid else None)}."
        hits = []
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
                        hits.append(f"{plan['symbol']} {float(lp):g}")
        if hits:
            line += " Buy level hit: " + ", ".join(sorted(set(hits))) + "."
        trades = [f"{t['side'].title()} {float(t['qty']):g} {t['key']}" for t in db.execute(
            "select side, qty, key from trades where portfolio_id=? and replace(ts,'T',' ')>=? order by ts desc limit 3",
            (pid, since))]
        blocks.append((line, trades))
    text = [head] + [l + (" Trades: " + "; ".join(t) + "." if t else "") for l, t in blocks]
    if any_opt:
        text.append("Options at last app price or cost.")
    if unpriced:
        text.append("No price for " + ", ".join(sorted(unpriced)[:5]) + (" and others" if len(unpriced) > 5 else "") + ", shown at last app price or cost.")
    out = "\n".join(text)
    if len(out.split()) > MAX_WORDS:  # drop trades first, then cut
        out = "\n".join([head] + [l for l, _ in blocks])
        out = " ".join(out.split(" ")[:MAX_WORDS])
    return out if blocks else head + "\nNo portfolios to report."


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("account")
    ap.add_argument("--skip", action="append", default=[])
    ap.add_argument("--mode", choices=["auto", "live", "pre", "close"], default="auto")
    ap.add_argument("--out", default=str(ROOT / "az3"))
    a = ap.parse_args(argv)
    key = os.environ.get("VMI_KEY", "")
    if not key:
        sys.exit("VMI_KEY is not set")
    now = datetime.now(timezone.utc)
    text = build(load(a.account, key), {s.strip().lower() for s in a.skip}, session(now) if a.mode == "auto" else a.mode, now)
    Path(a.out).write_text(base64.b64encode(text.encode()).decode() + "\n")
    print(f"Wrote az3: {len(text.split())} words")


if __name__ == "__main__":
    main()
