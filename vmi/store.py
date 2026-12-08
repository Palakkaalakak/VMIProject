"""Persistence (SQLite via SQLAlchemy 2.0). Portfolios, positions, trades, watchlists, alerts,
per-ticker valuation overrides and scan results. One module = one schema; business logic lives elsewhere.
"""
from __future__ import annotations

from functools import lru_cache
from threading import RLock

from vmi.workspaces import workspace

import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
                        create_engine, select, text)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from vmi.config import get_settings


log = logging.getLogger(__name__)


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Portfolio(Base):
    __tablename__ = "portfolios"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    style: Mapped[str] = mapped_column(String(30), default="balanced")   # growth|defensive|balanced|dividend|speculative
    cash: Mapped[float] = mapped_column(Float, default=100_000.0)
    starting_cash: Mapped[float] = mapped_column(Float, default=100_000.0)
    target_positions: Mapped[int] = mapped_column(Integer, default=20)
    # sizing_mode: "target" (equity ÷ target_positions) | "watchlist" (equity ÷ size of `watchlist_id`) | "manual"
    # (`manual_allocation` $ per stock); tranches; auto_trade (tranche plans fill without a click); market_hours_only.
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    positions: Mapped[list["Position"]] = relationship(back_populates="portfolio", cascade="all, delete-orphan")
    trades: Mapped[list["Trade"]] = relationship(back_populates="portfolio", cascade="all, delete-orphan")


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("portfolio_id", "key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    key: Mapped[str] = mapped_column(String(80))            # "AAPL" or "AAPL 20261218 250 P"
    symbol: Mapped[str] = mapped_column(String(20))
    sec_type: Mapped[str] = mapped_column(String(5), default="STK")   # STK | OPT
    expiry: Mapped[str | None] = mapped_column(String(8), nullable=True)
    strike: Mapped[float | None] = mapped_column(Float, nullable=True)
    right: Mapped[str | None] = mapped_column(String(1), nullable=True)
    multiplier: Mapped[int] = mapped_column(Integer, default=1)
    qty: Mapped[float] = mapped_column(Float, default=0.0)          # negative = short (options)
    avg_cost: Mapped[float] = mapped_column(Float, default=0.0)     # per share / per option share
    realized_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    tranches_filled: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)          # category, IV at entry, plan …
    portfolio: Mapped[Portfolio] = relationship(back_populates="positions")


class Trade(Base):
    __tablename__ = "trades"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    key: Mapped[str] = mapped_column(String(80))
    symbol: Mapped[str] = mapped_column(String(20))
    sec_type: Mapped[str] = mapped_column(String(5), default="STK")
    side: Mapped[str] = mapped_column(String(4))                    # BUY | SELL
    qty: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)                     # fill price per share
    mid: Mapped[float] = mapped_column(Float)
    slippage: Mapped[float] = mapped_column(Float, default=0.0)     # $ total
    liquidity: Mapped[str] = mapped_column(String(10), default="liquid")
    multiplier: Mapped[int] = mapped_column(Integer, default=1)
    note: Mapped[str] = mapped_column(Text, default="")
    # --- journal / audit (the Trade table is the ledger: positions and cash can be rebuilt from it, vmi/paper/ledger.py)
    kind: Mapped[str] = mapped_column(String(12), default="fill")      # fill | assignment | expiry | adjustment
    source: Mapped[str] = mapped_column(String(10), default="paper")   # paper | admin
    fees: Mapped[float] = mapped_column(Float, default=0.0)            # $ total, reduces cash
    tags: Mapped[str] = mapped_column(String(200), default="")         # comma separated, free vocabulary
    thesis: Mapped[str] = mapped_column(Text, default="")              # why the trade was made (reviewed later)
    context: Mapped[dict] = mapped_column(JSON, default=dict)          # snapshot at the time: IV, MOS, steps, plan, …
    edited: Mapped[bool] = mapped_column(Boolean, default=False)       # changed by an admin edit after creation
    portfolio: Mapped[Portfolio] = relationship(back_populates="trades")


class CashDeposit(Base):
    __tablename__ = "cash_deposits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    amount: Mapped[float] = mapped_column(Float)
    note: Mapped[str] = mapped_column(String(500), default="")


class TradeAudit(Base):
    """Every admin change to the ledger, with the full before/after row, so nothing is ever silently rewritten."""
    __tablename__ = "trade_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    portfolio_id: Mapped[int] = mapped_column(Integer, index=True)
    trade_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(12))                    # add | update | delete | rebuild
    reason: Mapped[str] = mapped_column(Text, default="")
    before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class OptionSnapshot(Base):
    """Saved option payoff profile: the inputs (legs, spot, IV, rate, date) plus the computed curves and scenario grid,
    so the position can be analysed later without IBKR or a live quote."""
    __tablename__ = "option_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    portfolio_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    reason: Mapped[str] = mapped_column(String(20), default="manual")  # manual | trade | daily
    inputs: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    notes: Mapped[str] = mapped_column(Text, default="")


class TranchePlan(Base):
    """Buy (and optional sell) levels for one stock in one portfolio. The automation loop (vmi/paper/autotrade.py)
    fills a level when the price reaches it (or only alerts, when auto is off). Every fill links back here."""
    __tablename__ = "tranche_plans"
    __table_args__ = (UniqueConstraint("portfolio_id", "symbol"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    symbol: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(12), default="active")   # active | paused | done | cancelled
    auto: Mapped[bool | None] = mapped_column(Boolean, nullable=True)    # None = follow the portfolio setting
    intrinsic_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    require_below_iv: Mapped[bool] = mapped_column(Boolean, default=True)
    allocation: Mapped[float | None] = mapped_column(Float, nullable=True)  # $ full allocation override (else sizing mode)
    multiplier: Mapped[float] = mapped_column(Float, default=1.0)          # category multiplier (½ speculative …)
    # [{"price": 180.0, "fraction": 0.25, "status": "pending|filled|skipped", "trade_id": None, "filled_at": None,
    #   "note": ""}] buy levels high → low; sell levels: {"price" | "over_iv": 0.5, "fraction": 0.33, …}
    buy_levels: Mapped[list] = mapped_column(JSON, default=list)
    sell_levels: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(20), default="manual")      # manual | watchlist | analysis
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    history: Mapped[list] = mapped_column(JSON, default=list)              # every change / trigger, for review
    last_checked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # backfill start


class DailyMark(Base):
    """One row per portfolio per day (key="__portfolio__") and per held/planned instrument: the raw material for equity
    curves and later what-if studies (price, value, IV, MOS, option implied vol, trend …)."""
    __tablename__ = "daily_marks"
    __table_args__ = (UniqueConstraint("day", "portfolio_id", "key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[str] = mapped_column(String(10), index=True)               # YYYY-MM-DD
    portfolio_id: Mapped[int] = mapped_column(Integer, index=True)
    key: Mapped[str] = mapped_column(String(80))
    symbol: Mapped[str] = mapped_column(String(20), default="")
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class PositionTag(Base):
    """Owner's strategy tag per portfolio holding (Growth, Dividend, ...); feeds the portfolio Breakdown card."""
    __tablename__ = "position_tags"
    __table_args__ = (UniqueConstraint("portfolio_id", "symbol"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(Integer, index=True)
    symbol: Mapped[str] = mapped_column(String(20))
    tag: Mapped[str] = mapped_column(String(30))


class Watchlist(Base):
    __tablename__ = "watchlists"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    items: Mapped[list["WatchItem"]] = relationship(back_populates="watchlist", cascade="all, delete-orphan")


class WatchItem(Base):
    __tablename__ = "watch_items"
    __table_args__ = (UniqueConstraint("watchlist_id", "symbol"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    watchlist_id: Mapped[int] = mapped_column(ForeignKey("watchlists.id"))
    symbol: Mapped[str] = mapped_column(String(20))
    intrinsic_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    iv_source: Mapped[str] = mapped_column(String(20), default="manual")   # manual | auto
    supports: Mapped[list] = mapped_column(JSON, default=list)             # buy levels, high → low
    notes: Mapped[str] = mapped_column(Text, default="")
    last_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_checked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    triggered: Mapped[list] = mapped_column(JSON, default=list)            # levels already alerted
    # "watching" = in the watchlist; "review" = a candidate that still needs a full review (not counted in sizing, plans,
    # stats or price alerts until it is promoted)
    stage: Mapped[str] = mapped_column(String(10), default="watching")
    watchlist: Mapped[Watchlist] = relationship(back_populates="items")


class SupportTouch(Base):
    """One touch of a buy level / support: lets the owner learn whether buying ON the touch or WAITING for confirmation works
    better (vmi/paper/entry_timing.py). Open until a buy is linked to it (entered) or price leaves / 30 days pass (lapsed)."""
    __tablename__ = "support_touches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    level: Mapped[float] = mapped_column(Float)
    touch_price: Mapped[float] = mapped_column(Float)
    touched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    source: Mapped[str] = mapped_column(String(12), default="watchlist")   # watchlist | plan | manual (a buy with no prior touch)
    status: Mapped[str] = mapped_column(String(10), default="open")        # open | entered | lapsed
    waiting: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # None = never answered = assumed waiting for confirmation
    last_asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    answers: Mapped[list] = mapped_column(JSON, default=list)              # [{"at": iso, "waiting": bool}]
    entry_type: Mapped[str | None] = mapped_column(String(12), nullable=True)   # on_touch | special | confirmed
    trade_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    entered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    symbol: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(30))       # buy_level | below_iv | parabolic | exit_rule
    message: Mapped[str] = mapped_column(Text)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    seen: Mapped[bool] = mapped_column(Boolean, default=False)
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False)  # cleared; row kept so de-dup still sees it


class Override(Base):
    """Per-ticker human-in-the-loop valuation overrides (growth, method, biz type, moat, IV …)."""
    __tablename__ = "overrides"
    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class ScanRun(Base):
    __tablename__ = "scan_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    universe: Mapped[str] = mapped_column(String(30))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    funnel: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="running")
    results: Mapped[list] = mapped_column(JSON, default=list)


# Every table with a portfolio_id; alerts keep it inside their JSON payload. SQLite reuses ids, so none may outlive its row.
_PORTFOLIO_ID = {m.__tablename__: "portfolio_id" for m in (Position, Trade, CashDeposit, TradeAudit, OptionSnapshot,
                                                           TranchePlan, DailyMark, PositionTag)}
_PORTFOLIO_ID[Alert.__tablename__] = "json_extract(payload, '$.portfolio_id')"


def purge_portfolio(s: Session, pid: int) -> None:
    """Delete every row that belongs to one portfolio id (not the portfolio itself)."""
    for table, col in _PORTFOLIO_ID.items():
        s.execute(text(f"DELETE FROM {table} WHERE {col} = :pid"), {"pid": pid})


def orphan_conditions() -> dict[str, str]:
    """Per table, the rows left behind by a deleted portfolio: no owner, or recorded before the current owner existed.
    Only record-creation times count (all UTC). Trade and deposit times can be back-dated, so they never prove it."""
    born = "(SELECT {} FROM portfolios p WHERE p.id = {})"
    made = {"tranche_plans": "created_at", "trade_audit": "ts", "option_snapshots": "ts", "alerts": "ts"}
    out = {}
    for table, col in _PORTFOLIO_ID.items():
        owner = col if table == "alerts" else f"{table}.{col}"
        cond = f"{owner} NOT IN (SELECT id FROM portfolios)"
        if table in made:
            cond += f" OR {table}.{made[table]} < " + born.format("p.created_at", owner)
        elif table == "daily_marks":   # `day` is the New York date the mark was taken
            cond += " OR daily_marks.day < " + born.format("date(p.created_at, '-5 hours')", owner)
        out[table] = f"{owner} IS NOT NULL AND ({cond})"
    return out


def _repair_orphans(eng) -> None:
    """Once per database (PRAGMA user_version): back it up, then drop rows inherited from deleted portfolios."""
    path = eng.url.database
    if not path or path == ":memory:":
        return
    with eng.connect() as conn:
        # No portfolios at all: nothing can have inherited anything, and create_portfolio purges a reused id.
        if (conn.exec_driver_sql("PRAGMA user_version").scalar()
                or not conn.exec_driver_sql("SELECT count(*) FROM portfolios").scalar()):
            return
        conds = orphan_conditions()
        counts = {t: n for t, c in conds.items()
                  if (n := conn.exec_driver_sql(f"SELECT count(*) FROM {t} WHERE {c}").scalar())}
        early = conn.exec_driver_sql("SELECT count(*) FROM trades t JOIN portfolios p ON p.id = t.portfolio_id "
                                     "WHERE t.ts < p.created_at").scalar()
    if counts:
        backup = f"{path}.{now():%Y%m%d-%H%M%S}.bak"
        with closing(sqlite3.connect(path)) as src, closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
        log.warning("portfolio repair of %s: removing %s (backup: %s)", path, counts, backup)
    if early:
        log.warning("portfolio repair of %s: kept %d trades dated before their portfolio (may be back-dated)", path, early)
    with eng.begin() as conn:
        for table in counts:
            conn.exec_driver_sql(f"DELETE FROM {table} WHERE {conds[table]}")
        conn.exec_driver_sql("PRAGMA user_version = 1")


_engine = None
_Session: sessionmaker | None = None


_workspace_lock = RLock()


@lru_cache(maxsize=None)
def _workspace_db(path):
    from sqlalchemy.engine import URL

    eng = create_engine(URL.create("sqlite", database=str(path)), future=True,
                        connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(eng)
    _add_missing_columns(eng)
    _repair_orphans(eng)
    return eng, sessionmaker(eng, expire_on_commit=False)


def _scoped_db(path):
    with _workspace_lock:
        return _workspace_db(path)


def engine():
    global _engine, _Session
    if (path := workspace.get()) is not None:
        return _scoped_db(path)[0]
    if _engine is None:
        _engine = create_engine(get_settings().database_url, future=True,
                                connect_args={"check_same_thread": False, "timeout": 30})
        Base.metadata.create_all(_engine)
        _add_missing_columns(_engine)
        _repair_orphans(_engine)
        _Session = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def _add_missing_columns(eng) -> None:
    """create_all never alters existing tables: add columns introduced after a database was first created."""
    from sqlalchemy import inspect

    insp = inspect(eng)
    with eng.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                kind = col.type.compile(dialect=eng.dialect)
                arg = getattr(col.default, "arg", None)
                if isinstance(arg, bool):
                    default = "1" if arg else "0"
                elif isinstance(arg, (int, float)):
                    default = repr(arg)
                elif isinstance(arg, str):
                    default = "'" + arg.replace("'", "''") + "'"
                else:                                  # callables (dict/list factories) and no default
                    default = {"JSON": "'{}'", "String": "''", "Text": "''"}.get(type(col.type).__name__, "NULL")
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {kind} DEFAULT {default}'))


def session() -> Session:
    if (path := workspace.get()) is not None:
        return _scoped_db(path)[1]()
    engine()
    assert _Session is not None
    return _Session()


# ------------------------------------------------------------------------------------- overrides
JUDGEMENTS_FILE = Path(__file__).resolve().parents[1] / "config" / "judgements.json"


def judgements() -> dict[str, dict]:
    """Committed per-ticker judgement overrides (config/judgements.json) — survive DB wipes."""
    try:
        raw = json.loads(JUDGEMENTS_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return {k.upper(): v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}


def get_override(symbol: str) -> dict:
    """Effective overrides = committed judgement (if any) ⊕ DB override (DB wins). `note` explains provenance."""
    j = dict(judgements().get(symbol.upper(), {}))
    with session() as s:
        o = s.get(Override, symbol.upper())
        db = dict(o.data) if o else {}
        if o and o.note:
            db["note"] = o.note
    out = {**j, **db}
    if out:
        out["source"] = "db" if db and not j else "judgement" if j and not db else "judgement+db" if out else ""
    return out


def _stamped(data: dict | None) -> dict | None:
    from vmi.overrides import stamp_review  # local import: vmi.overrides imports nothing from the store at load time
    return stamp_review(data) if data else data


def _merge(current: dict, changes: dict | None, clear_all: bool) -> dict:
    """Apply changes to stored overrides: a None value removes that key; clear_all empties everything."""
    out = {} if clear_all else dict(current)
    for k, v in (changes or {}).items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


def set_override(symbol: str, data: dict | None, note: str = "", clear_all: bool = False) -> dict:
    """Merge validated changes into the DB override for one ticker (see vmi.overrides.validate)."""
    with session() as s:
        o = s.get(Override, symbol.upper())
        merged = _merge(dict(o.data) if o else {}, _stamped(data), clear_all)
        if o is None:
            o = Override(symbol=symbol.upper(), data=merged, note=note)
            s.add(o)
        else:
            o.data, o.note = merged, ("" if clear_all else note or o.note)
        if not o.data and not o.note:
            s.delete(o)
        s.commit()
    return get_override(symbol)


def set_judgement(symbol: str, data: dict | None, note: str = "", clear_all: bool = False) -> dict:
    """Same as set_override, but writes the committed config/judgements.json (survives DB resets)."""
    try:
        raw = json.loads(JUDGEMENTS_FILE.read_text())
    except (OSError, ValueError):
        raw = {}
    sym = symbol.upper()
    entry = _merge({k: v for k, v in raw.get(sym, {}).items() if k != "note"}, _stamped(data), clear_all)
    note = "" if clear_all else (note or raw.get(sym, {}).get("note", ""))
    if entry or note:
        raw[sym] = {**entry, **({"note": note} if note else {})}
    else:
        raw.pop(sym, None)
    JUDGEMENTS_FILE.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
    return get_override(symbol)


def all_overrides() -> dict[str, dict]:
    out = {k: {"data": {x: y for x, y in v.items() if x != "note"}, "note": v.get("note", ""), "source": "judgement"}
           for k, v in judgements().items()}
    with session() as s:
        for o in s.scalars(select(Override)):
            out[o.symbol] = {"data": {**out.get(o.symbol, {}).get("data", {}), **o.data}, "note": o.note, "source": "db"}
    return out


def add_alert(symbol: str, kind: str, message: str, price: float | None = None, payload: dict | None = None) -> None:
    with session() as s:
        s.add(Alert(symbol=symbol, kind=kind, message=message, price=price, payload=payload or {}))
        s.commit()


def to_dict(obj: Any) -> dict:
    out = {}
    for c in obj.__table__.columns:
        v = getattr(obj, c.name)
        out[c.name] = v.isoformat() if isinstance(v, datetime) else v
    return out


def rename_owned(model: type[Portfolio] | type[Watchlist], row_id: int, name: str) -> dict | None:
    """Update a display name in the current workspace without changing its ID or relationships."""
    name = name.strip()
    if not 1 <= len(name) <= 80:
        raise ValueError("Enter a name from 1 to 80 characters")
    with session() as s:
        row = s.get(model, row_id)
        if row is None:
            return None
        row.name = name
        try:
            s.commit()
        except IntegrityError as exc:
            raise ValueError("That name is already in use") from exc
        return to_dict(row)
