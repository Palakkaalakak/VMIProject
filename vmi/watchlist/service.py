"""Tracked watchlists (Lesson 9 §3): great businesses (Steps 1–5 passed) waiting for the right price.

Each item carries an intrinsic value (manual or auto from the valuation engine) and 3–4 buy levels
(manual or auto from technicals). `check_all()` runs while the app is open (background loop in the API)
and raises in-app alerts when BOTH entry conditions are met (Lesson 9 §3.1):
    1. price below intrinsic value, AND
    2. price has waved down to an identified support / buy level.
Also flags: price crossing below IV, and parabolic moves (covered-call opportunity / don't chase).

Import formats accepted:
  * one ticker per line / comma-separated
  * "TICKER|s1,s2,s3|IV"  (same format as Adam's reference list)
  * CSV with columns symbol[,iv][,supports]  (supports separated by ; or space)
  * TradingView / IBKR exports (lines like "NASDAQ:AAPL" — the exchange prefix is stripped)
"""
from __future__ import annotations

import csv
import io
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import select

from vmi import store
from vmi.data import market
from vmi.paper import entry_timing
from vmi.rules import RULES

log = logging.getLogger("vmi.watchlist")
_SYM = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def _clean_symbol(raw: str) -> str | None:
    s = raw.strip().upper()
    if ":" in s:
        s = s.split(":", 1)[1]
    s = s.replace(" ", "")
    return s if _SYM.match(s) else None


# --------------------------------------------------------------------------------------- CRUD
def create(name: str) -> dict:
    with store.session() as s:
        if s.scalar(select(store.Watchlist).where(store.Watchlist.name == name)):
            raise ValueError(f"watchlist '{name}' exists")
        w = store.Watchlist(name=name)
        s.add(w)
        s.commit()
        return store.to_dict(w)


def list_all() -> list[dict]:
    with store.session() as s:
        out = []
        for w in s.scalars(select(store.Watchlist).order_by(store.Watchlist.id)):
            out.append({**store.to_dict(w), "count": sum(1 for i in w.items if i.stage != "review"),
                        "review_count": sum(1 for i in w.items if i.stage == "review")})
        return out


def get(wid: int) -> dict:
    with store.session() as s:
        w = s.get(store.Watchlist, wid)
        if not w:
            raise ValueError("watchlist not found")
        items = [enrich(store.to_dict(i)) for i in w.items]
        return {**store.to_dict(w), "items": sorted(items, key=lambda i: i.get("distance_to_level") or 9e9)}


def delete(wid: int) -> None:
    with store.session() as s:
        w = s.get(store.Watchlist, wid)
        if w:
            s.delete(w)
            s.commit()


def upsert_item(wid: int, symbol: str, intrinsic_value: float | None = None, supports: list[float] | None = None,
                notes: str | None = None, iv_source: str | None = None, stage: str | None = None) -> dict:
    sym = _clean_symbol(symbol)
    if not sym:
        raise ValueError(f"bad symbol '{symbol}'")
    with store.session() as s:
        it = s.scalar(select(store.WatchItem).where(store.WatchItem.watchlist_id == wid, store.WatchItem.symbol == sym))
        if it is None:
            it = store.WatchItem(watchlist_id=wid, symbol=sym, supports=[], triggered=[])
            s.add(it)
        if intrinsic_value is not None:
            it.intrinsic_value = float(intrinsic_value)
            it.iv_source = iv_source or "manual"
        if supports is not None:
            it.supports = sorted({round(float(x), 4) for x in supports if x}, reverse=True)
            it.triggered = []
        if notes is not None:
            it.notes = notes
        if stage is not None:
            if stage not in ("watching", "review"):
                raise ValueError("stage must be 'watching' or 'review'")
            it.stage = stage
        s.commit()
        return store.to_dict(it)


def add_to_review(wid: int, symbol: str, notes: str = "") -> dict:
    """Candidate for a full review: lands in the watchlist's review queue unless the stock is already in the list (any stage)."""
    sym = _clean_symbol(symbol)
    if not sym:
        raise ValueError(f"bad symbol '{symbol}'")
    with store.session() as s:
        have = s.scalar(select(store.WatchItem).where(store.WatchItem.watchlist_id == wid, store.WatchItem.symbol == sym))
        if have is not None:
            return {**store.to_dict(have), "already": have.stage}
    return {**upsert_item(wid, sym, notes=notes, stage="review"), "already": None}


def promote(wid: int, symbol: str) -> dict:
    """Review done: the stock joins the watchlist proper."""
    return upsert_item(wid, symbol, stage="watching")


def remove_item(wid: int, symbol: str) -> None:
    with store.session() as s:
        it = s.scalar(select(store.WatchItem).where(store.WatchItem.watchlist_id == wid,
                                                    store.WatchItem.symbol == symbol.upper()))
        if it:
            s.delete(it)
            s.commit()


def parse_import(text: str, bad: list[str] | None = None) -> list[dict]:
    """→ [{symbol, iv, supports}] from any supported format. Unreadable rows are skipped and described in `bad`."""
    bad = [] if bad is None else bad
    rows: list[dict] = []
    text = text.lstrip("\ufeff").strip()
    if not text:
        return rows
    first = text.splitlines()[0]
    delim = "\t" if "\t" in first else ","
    if {h.strip().strip('"').lower() for h in first.split(delim)} & {"symbol", "ticker"}:
        rdr = csv.DictReader(io.StringIO(text), delimiter=delim)
        for r in rdr:
            r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
            if not any(r.values()):
                continue
            sym = _clean_symbol(r.get("symbol") or r.get("ticker") or "")
            iv = r.get("iv") or r.get("intrinsic_value") or r.get("intrinsic value")
            sup = [x for x in re.split(r"[;\s/]+", r.get("supports") or r.get("buy_levels") or "") if x]
            try:
                if not sym:
                    raise ValueError("bad symbol")
                rows.append({"symbol": sym, "iv": float(iv) if iv else None, "supports": [float(x) for x in sup]})
            except ValueError as exc:
                bad.append(f"line {rdr.line_num}: {r.get('symbol') or r.get('ticker') or '?'} ({exc})")
        return rows
    # ";" separates entries in plain lists
    for line in text.replace(";", "\n").splitlines():
        line = line.strip().strip('"')
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            parts = line.split("|")
            sym = _clean_symbol(parts[0])
            try:
                if not sym:
                    raise ValueError("bad symbol")
                sup = [float(x) for x in (parts[1].split(",") if len(parts) > 1 else []) if x.strip()]
                iv = float(parts[2]) if len(parts) > 2 and parts[2].strip() else None
                rows.append({"symbol": sym, "iv": iv, "supports": sup})
            except ValueError as exc:
                bad.append(f"{line} ({exc})")
        else:
            for tok in re.split(r"[,\s]+", line):
                sym = _clean_symbol(tok)
                if sym:
                    rows.append({"symbol": sym, "iv": None, "supports": []})
                elif tok:
                    bad.append(f"{tok} (bad symbol)")
    return rows


def _merge(wid: int, symbol: str, update: bool, iv: float | None = None, supports: list[float] | None = None,
           notes: str | None = None, iv_source: str | None = None, stage: str | None = None,
           add_missing: bool = True) -> str:
    """Add or update one item from an import / copy → "added" | "updated" | "skipped". Blanks never erase, and values
    that did not change are left alone (keeps iv_source and the already-alerted levels). `stage` is for new items only."""
    with store.session() as s:
        it = s.scalar(select(store.WatchItem).where(store.WatchItem.watchlist_id == wid, store.WatchItem.symbol == symbol))
        have = None if it is None else store.to_dict(it)
    if (have is None and not add_missing) or (have is not None and not update):
        return "skipped"
    supports = supports or None
    notes = notes or None
    if have is not None:
        stage = None
        if iv == have["intrinsic_value"] and iv_source in (None, have["iv_source"]):
            iv = None
        if supports and sorted({round(float(x), 4) for x in supports if x}, reverse=True) == have["supports"]:
            supports = None
        if notes == have["notes"]:
            notes = None
        if iv is None and supports is None and notes is None:
            return "skipped"
    upsert_item(wid, symbol, iv, supports, notes, iv_source, stage)
    return "added" if have is None else "updated"


def import_text(wid: int, text: str, auto_fill: bool = False, update: bool = True) -> dict:
    bad: list[str] = []
    rows = parse_import(text, bad)
    out: dict = {"added": [], "updated": [], "skipped": []}
    for r in rows:
        out[_merge(wid, r["symbol"], update, r["iv"], r["supports"])].append(r["symbol"])
    if auto_fill:
        touched = set(out["added"] + out["updated"])
        for r in rows:
            if r["symbol"] in touched and (r["iv"] is None or not r["supports"]):
                try:
                    autofill(wid, r["symbol"], only_missing=True)
                except Exception as exc:
                    log.info("autofill %s failed: %s", r["symbol"], exc)
    return {"imported": len(out["added"]) + len(out["updated"]), "symbols": [r["symbol"] for r in rows], **out, "bad": bad}


# --------------------------------------------------------------------------------------- copy
COPY_FIELDS = ("iv", "supports", "notes")


def copy_from(wid: int, source_id: int, symbols: list[str] | None = None, fields: list[str] | None = None,
              update: bool = False, add_missing: bool = True) -> dict:
    """Copy stocks from another watchlist. symbols / fields None = all. New items keep the source's review stage."""
    if wid == source_id:
        raise ValueError("pick a different source watchlist")
    fields = COPY_FIELDS if fields is None else fields
    wanted = None if symbols is None else {x.upper() for x in symbols}
    with store.session() as s:
        src = s.get(store.Watchlist, source_id)
        if not src or not s.get(store.Watchlist, wid):
            raise ValueError("watchlist not found")
        items = [store.to_dict(i) for i in src.items if wanted is None or i.symbol in wanted]
    out: dict = {"added": [], "updated": [], "skipped": []}
    for i in items:
        iv = i["intrinsic_value"] if "iv" in fields else None
        result = _merge(wid, i["symbol"], update, iv, i["supports"] if "supports" in fields else None,
                        i["notes"] if "notes" in fields else None, i["iv_source"] if iv is not None else None,
                        i["stage"], add_missing)
        out[result].append(i["symbol"])
    return out


def duplicate(wid: int, name: str) -> dict:
    """New watchlist with every item of `wid`."""
    name_ = name.strip()
    if not name_:
        raise ValueError("name required")
    with store.session() as s:
        if not s.get(store.Watchlist, wid):
            raise ValueError("watchlist not found")
    new = create(name_)
    copy_from(new["id"], wid)
    return new


def autofill(wid: int, symbol: str, only_missing: bool = False) -> dict:
    """Fill IV + buy levels from the analysis pipeline (respecting per-ticker overrides)."""
    from vmi.analysis.pipeline import analyse_ticker

    rep = analyse_ticker(symbol, with_technicals=True, overrides=store.get_override(symbol))
    with store.session() as s:
        it = s.scalar(select(store.WatchItem).where(store.WatchItem.watchlist_id == wid,
                                                    store.WatchItem.symbol == symbol.upper()))
        cur_iv = it.intrinsic_value if it else None
        cur_sup = list(it.supports) if it else []
    iv = rep.get("intrinsic_value")
    levels = [b["price"] for b in (rep.get("technicals") or {}).get("buy_levels", [])]
    return upsert_item(wid, symbol,
                       intrinsic_value=None if (only_missing and cur_iv) else iv,
                       supports=None if (only_missing and cur_sup) else (levels or None),
                       iv_source="auto")


# --------------------------------------------------------------------------------------- monitoring
def enrich(item: dict, price: float | None = None) -> dict:
    px = price if price is not None else item.get("last_price")
    iv = item.get("intrinsic_value")
    sup = item.get("supports") or []
    item["price"] = px
    item["margin_of_safety"] = (iv - px) / iv if iv and px else None
    below = [l for l in sup if px and l <= px]
    above = [l for l in sup if px and l > px]
    nxt = max(below) if below else None
    item["next_level"] = nxt
    item["distance_to_level"] = (px - nxt) / px if nxt and px else None
    item["levels_hit"] = len(above)
    item["in_buy_zone"] = bool(px and iv and px < iv and (
        any(abs(px - l) / l <= RULES.technical.near_level_pct for l in sup) or above))
    return item


def check_all() -> list[dict]:
    """Refresh prices for every watched symbol and create alerts for newly triggered conditions."""
    new_alerts: list[dict] = []
    touches: list[tuple] = []
    moves: list[tuple] = []
    with store.session() as s:
        items = [i for i in s.scalars(select(store.WatchItem)) if i.stage != "review"]
        symbols = sorted({i.symbol for i in items})
        prices: dict[str, float | None] = {}
        for sym in symbols:
            try:
                prices[sym] = market.last_price(sym)
            except Exception:
                prices[sym] = None
        tol = RULES.technical.near_level_pct
        for it in items:
            px = prices.get(it.symbol)
            if not px:
                continue
            prev = it.last_price
            it.last_price, it.last_checked = px, datetime.now(timezone.utc)
            iv = it.intrinsic_value
            trig = set(it.triggered or [])
            for lvl in it.supports or []:
                key = f"L{lvl}"
                hit = px <= lvl * (1 + tol)
                if hit and key not in trig and (iv is None or px < iv):
                    msg = (f"{it.symbol} at {px:.2f} reached buy level {lvl:g}"
                           + (f" — {((iv - px) / iv):.0%} below IV {iv:.2f}" if iv else "")
                           + ". Consider a tranche (Step 7).")
                    s.add(store.Alert(symbol=it.symbol, kind="buy_level", message=msg, price=px))
                    touches.append((it.symbol, lvl, px))
                    new_alerts.append({"symbol": it.symbol, "kind": "buy_level", "message": msg})
                    trig.add(key)
                elif px > lvl * (1 + 3 * tol) and key in trig:
                    trig.discard(key)          # re-arm once price has moved well away
            if iv and prev and prev >= iv > px and "IV" not in trig:
                msg = f"{it.symbol} crossed below intrinsic value {iv:.2f} (now {px:.2f}) — Step 6 satisfied."
                s.add(store.Alert(symbol=it.symbol, kind="below_iv", message=msg, price=px))
                new_alerts.append({"symbol": it.symbol, "kind": "below_iv", "message": msg})
                trig.add("IV")
            elif iv and px > iv * 1.03:
                trig.discard("IV")
            it.triggered = sorted(trig)
            moves.append((it.symbol, px))
        s.commit()
    for sym, lvl, px in touches:                 # after the commit: these use their own sessions (SQLite allows one writer)
        entry_timing.record_touch(sym, lvl, px, "watchlist")
    for sym, px in moves:
        entry_timing.on_price(sym, px)
    return new_alerts


def alerts(unseen_only: bool = False, limit: int = 100) -> list[dict]:
    with store.session() as s:
        q = select(store.Alert).where(store.Alert.dismissed.is_not(True)).order_by(store.Alert.id.desc()).limit(limit)
        if unseen_only:
            q = q.where(store.Alert.seen.is_(False))
        return [store.to_dict(a) for a in s.scalars(q)]


def clear(ids: list[int] | None = None) -> None:
    """Dismiss alerts (all when ids is None)."""
    with store.session() as s:
        for a in s.scalars(select(store.Alert)):
            if ids is None or a.id in ids:
                a.seen = a.dismissed = True
        s.commit()


def mark_seen(ids: list[int] | None = None) -> None:
    with store.session() as s:
        q = select(store.Alert).where(store.Alert.seen.is_(False))
        for a in s.scalars(q):
            if ids is None or a.id in ids:
                a.seen = True
        s.commit()
