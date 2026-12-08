"""Explicit, workspace-scoped research tools for the local portfolio assistant."""
from __future__ import annotations

import json
import math
from collections import Counter
import re
from datetime import date, datetime, time, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select

from vmi import ai_calc, ai_workflows, store
from vmi.api.jsonsafe import clean
from vmi.data.market_hours import ET

SECTIONS = (
    "portfolios", "holdings", "trades", "audit", "snapshot", "performance", "compare", "review", "plans",
    "watchlists", "alerts", "touches", "scanner", "option_book", "option_chain", "analysis",
    "fundamentals", "quote", "prices", "judgements", "rules", "composition", "deposits", "daily_marks",
    "history", "saved_scans", "scan_status", "run_scanner", "course", *ai_workflows.SECTIONS,
)
TOOL = {"type": "function", "function": {
    "name": "read_app_data",
    "description": "Read or run VMI workflows in the signed-in workspace. If no portfolio is selected, call portfolios to find IDs. "
                   "Use record_id for a watchlist, saved scanner run or option capture. "
                   "Use an ISO date/time for snapshot, dates for trade or performance ranges, and ticker for market data. Course accepts a topic query or excerpt record_id. "
                   "run_scanner starts one bounded list or S&P 500 scan; retrieve results with scanner and its run ID. "
                   "analysis runs the Analysis tab; analyse_batch compares up to five tickers. company_overview takes query=statements/trends/metrics/snapshot/dividends/earnings. "
                   "Run valuation_preview, position_sizing, trade_what_if, option_scan or option_payoff for simulations without trading. "
                   "For accepted inputs, call tool_inputs with view set to the section name. Use view for a result path and offset to paginate.",
    "parameters": {"type": "object", "properties": {
        "query": {"type": "string", "maxLength": 240, "description": "Course topic, company_overview tab, heatmap metric, or tool_inputs schema path."},
        "view": {"type": "string", "maxLength": 100, "description": "Analysis report path (e.g. valuation.methods), fundamentals path (e.g. annual.revenue), or composition grouping."},
        "symbols": {"type": "string", "maxLength": 210, "description": "Comma-separated tickers: up to ten for run_scanner or five for analyse_batch."},
        "preset": {"type": "string", "maxLength": 32, "description": "For run_scanner: scanner preset key. Defaults to current."},
        "section": {"type": "string", "enum": list(SECTIONS)},
        "portfolio_id": {"type": "integer", "minimum": 1},
        "period": {"type": "string", "enum": ["annual", "quarterly"]},
        "inputs": {"type": "object", "description": "Workflow options: analysis modes, valuation assumptions (rates as decimals), option scan filters, chart interval or simulation inputs. Use tool_inputs for the schema."},
        "benchmark": {"type": "string", "enum": ["SPY", "QQQ", "VTI"],
                      "description": "For performance: compare with the benchmark in the same date range."},
        "record_id": {"type": "integer", "minimum": 1},
        "ticker": {"type": "string", "maxLength": 20},
        "start": {"type": "string", "description": "YYYY-MM-DD, New York time"},
        "end": {"type": "string", "description": "YYYY-MM-DD, New York time"},
        "as_of": {"type": "string", "description": "ISO date or timestamp; accepts New York local time"},
        "offset": {"type": "integer", "minimum": 0, "maximum": 10000},
    }, "required": ["section"], "additionalProperties": False},
}}


WEB_SEARCH = {"type": "function", "function": {
    "name": "web_search",
    "description": "Search public web sources using your own short query. Returns titles, URLs and excerpts. "
                   "Use public tickers, company names, dates, events or market terms only; omit private data.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string", "maxLength": 200}},
                   "required": ["query"], "additionalProperties": False},
}}


READ_BENCHMARK_SOURCE = {"type": "function", "function": {
    "name": "read_benchmark_source",
    "description": "Read a public SEC, ETF issuer, or index provider source to verify dated benchmark holdings and weights. "
                   "Use the source URL from a search result. Never include private data.",
    "parameters": {"type": "object", "properties": {"url": {"type": "string", "maxLength": 500},
                   "offset": {"type": "integer", "minimum": 0, "maximum": 60000}},
                   "required": ["url"], "additionalProperties": False},
}}
_BENCHMARK_HOSTS = {"www.sec.gov", "www.ishares.com", "www.spglobal.com", "www.invesco.com", "investor.vanguard.com",
                    "institutional.vanguard.com", "www.ssga.com", "www.ssga-funds.com", "www.nasdaq.com", "indexes.nasdaqomx.com"}


def assistant_tools(pid: int | None, *, app_data: bool, web_research: bool, deep: bool = False, start_scans: bool = False):
    """Grant only requested capabilities and record the lookups the model actually makes."""
    tools = []
    if app_data:
        if start_scans:
            tools.append(TOOL)
        else:
            from copy import deepcopy
            tool = deepcopy(TOOL)
            tool["function"]["parameters"]["properties"]["section"]["enum"].remove("run_scanner")
            tools.append(tool)
    if web_research:
        tools.extend([WEB_SEARCH, READ_BENCHMARK_SOURCE] if deep else [WEB_SEARCH])
    tools.append(ai_calc.TOOL)
    app_run, app_lookups = runner(pid, enabled=app_data, max_calls=200, start_scans=start_scans)
    searches: list[dict] = []
    seen: set[str] = set()
    read_sources: set[tuple] = set()
    activity = {}
    if app_data:
        activity["app_lookups"] = app_lookups
    if web_research:
        activity["public_research"] = searches

    def run(name: str, args) -> str:
        if name == "calculator":
            return ai_calc.run(args)
        if name not in {"web_search", "read_benchmark_source"}:
            return app_run(name, args)
        if not web_research:
            return "Refused: web research is not enabled."
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, RecursionError):
                return "Invalid search arguments."
        if name == "read_benchmark_source":
            if not deep:
                return "Refused: source reading is available in Deep analysis."
            if not isinstance(args, dict) or args.keys() - {"url", "offset"}:
                return "Supply a public benchmark source URL."
            url, offset = args.get("url"), args.get("offset", 0)
            if not isinstance(url, str) or len(url) > 500 or type(offset) is not int or not 0 <= offset <= 60000:
                return "Invalid benchmark URL or offset."
            try:
                parsed = urlsplit(url)
                # Do not accept arbitrary destinations, embedded credentials, ports or custom query payloads.
                if parsed.scheme != "https" or parsed.netloc not in _BENCHMARK_HOSTS or parsed.query or parsed.fragment:
                    return "Use a direct HTTPS page on an approved issuer, index or SEC website (without query or fragment)."
            except ValueError:
                return "Invalid benchmark URL."
            key = (url, offset)
            if key in read_sources:
                return "Source was already read."
            read_sources.add(key)
            from vmi.ai_tools import read_page

            try:
                raw = read_page(url, offset)
                excerpts = raw[:3200]
                if len(raw) > 3200:
                    excerpts += f"\n[Read the next excerpt with offset {offset + 3200}.]"
            except Exception:
                excerpts = "This public source could not be read."
            searches.append({"url": url, "offset": offset, "excerpts": excerpts})
            return f"Source: {url}\n{excerpts}"
        if not isinstance(args, dict) or args.keys() != {"query"}:
            return "Supply only a short public search query."
        raw_query = args["query"]
        if not isinstance(raw_query, str) or not 1 <= len(raw_query.strip()) <= 200:
            return "Supply a public query between 1 and 200 characters."
        query = " ".join(raw_query.split())
        key = query.casefold()
        if key in seen:
            return "Search already run; use the previous result."
        seen.add(key)
        from vmi.ai_tools import web_search

        try:
            excerpts = web_search(query, n=6 if deep else 4)
            if excerpts.startswith("no relevant results"):
                excerpts = "No relevant results. Try a different public query or report the gap."
        except Exception:
            excerpts = "Public search could not be completed."
        searches.append({"query": query, "excerpts": excerpts[:2500]})
        return searches[-1]["excerpts"]

    return tools, run, activity


COURSE_SOURCES = ("VMI_VERBATIM_MASTER_DOCUMENT.md", "VMI_MASTER_DOCUMENT.txt")
_SYMBOL = re.compile(r"[A-Z0-9^][A-Z0-9.^=-]{0,19}")


def _terms(text):
    stop = {"the", "this", "and", "for", "that", "with", "what", "does", "how", "from", "about", "would", "should", "course", "vmi"}
    return [word for word in re.findall(r"[a-z0-9]{2,}", text.lower()) if word not in stop]


@lru_cache(maxsize=1)
def _course_index():
    """Index both complete local references; overlapping excerpts preserve boundary context."""
    rows, postings, frequencies = [], [], Counter()
    docs = Path(__file__).resolve().parent.parent / "docs"
    for source in COURSE_SOURCES:
        try:
            lines = (docs / source).read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        i, title = 0, source
        while i < len(lines):
            start, size = i, 0
            while i < len(lines) and (i == start or size + len(lines[i]) <= 1850):
                if source.endswith(".md") and lines[i].startswith("### "):
                    if i > start:
                        break
                    title = lines[i][4:]
                size += len(lines[i]) + 1
                i += 1
            for j in range(0, max(1, size), 1850):
                text = "\n".join(lines[start:i])[j:j + 1850].strip()
                if not text:
                    continue
                counts = Counter(_terms(text))
                headings = set(_terms(title))
                frequencies.update(counts.keys() | headings)
                postings.append((counts, headings))
                rows.append({"record_id": len(rows) + 1, "source": source, "lesson": title,
                             "lines": [start + 1, i], "excerpt": text})
            # Overlap two lines, except at a lesson boundary.
            if i < len(lines) and not lines[i].startswith("### "):
                i = max(start + 1, i - 2)
    return rows, postings, frequencies


def course_evidence(query="", *, record=None, offset=0, limit=2):
    rows, postings, frequencies = _course_index()
    if record is not None:
        if not 1 <= record <= len(rows):
            raise ValueError("Course excerpt not found.")
        return rows[record - 1]
    words = set(_terms(query))
    if not words:
        return _page(rows, offset, 1)
    weights = {word: math.log1p(len(rows) / (1 + frequencies[word])) for word in sorted(words)}
    found = []
    for row, (counts, headings) in zip(rows, postings):
        score = sum(weight * (math.log1p(counts[word]) + (word in headings)) for word, weight in weights.items())
        if score:
            found.append((score, row))
    found.sort(key=lambda item: -item[0])
    return _page([row for _, row in found], offset, limit)


def portfolio_evidence(pid):
    """Seed the first model turn without asking providers or settling expired options."""
    from vmi.paper import engine

    result = engine.summary(pid, quotes=False, settle=False)
    positions = result["positions"]
    stocks = [p for p in positions if p["sec_type"] == "STK"]
    return {"id": pid, "name": result["name"], "style": result["style"], "cash_usd": result["cash"],
            "target_positions": result["target_positions"], "linked_watchlist_id": (result["settings"] or {}).get("watchlist_id"),
            "free_cash_usd": result["free_cash"], "reserved_cash_usd": result["reserved_cash"],
            "capital_contributed_usd": result["capital_contributed"], "realized_pnl_usd": result["realized_pnl"],
            "stock_count": len(stocks), "open_position_count": len(positions),
            "stock_tickers": [p["symbol"] for p in stocks[:100]], "ticker_list_truncated": len(stocks) > 100,
            "positions": _page([{k: p[k] for k in ("key", "symbol", "sec_type", "qty", "avg_cost")} for p in positions], 0, 10),
            "note": "Current stored positions, not the historical chart end. Average cost is not a quote. "
                    "For all positions and marked weights call holdings; for a date call snapshot. "
                    "estimated_positions counts cost-based marks, not holdings."}


def _page(rows, offset: int, size: int = 8) -> dict:
    return {"total": len(rows), "offset": offset, "rows": rows[offset:offset + size],
            "next_offset": offset + size if offset + size < len(rows) else None}


def _records(model, offset, *conditions, order=None, omit=()):
    query = select(model).where(*conditions).order_by(*(order or (model.id.desc(),)))
    with store.session() as s:
        rows = [{k: v for k, v in store.to_dict(r).items() if k not in omit}
                for r in s.scalars(query.offset(offset).limit(9))]
    return {"offset": offset, "rows": rows[:8], "next_offset": offset + 8 if len(rows) > 8 else None}


def _analysis(symbol, technicals=True, ten_year_only=False, normalise=None):
    from vmi.api.app import analyse

    return analyse(symbol, technicals, ten_year_only, normalise)


def _symbols(value, limit):
    symbols = list(dict.fromkeys(s.strip().upper() for s in value.split(",")))
    if not 1 <= len(symbols) <= limit or not all(_SYMBOL.fullmatch(s) for s in symbols):
        raise ValueError(f"Supply one to {limit} valid comma-separated tickers.")
    return symbols


def _analysis_summary(result, symbol):
    fields = ("ticker", "name", "price", "intrinsic_value", "margin_of_safety", "sector", "industry", "category", "moat_reviewed", "vmi_pass", "error")
    return {"ticker": symbol, **{k: result[k] for k in fields if k in result},
            "steps": [{k: step.get(k) for k in ("title", "step", "passed")} for step in result.get("steps", [])]}


def _drill(data, path):
    for key in path.split("."):
        if isinstance(data, dict) and key in data:
            data = data[key]
        elif isinstance(data, list) and key.isascii() and key.isdecimal() and int(key) < len(data):
            data = data[int(key)]
        else:
            raise ValueError("No data at that path.")
    return data


def _detail(data, offset, size=4):
    if isinstance(data, dict):
        data = list(data.items())
    if isinstance(data, str) and len(data) > 280:
        data = [data[i:i + 280] for i in range(0, len(data), 280)]
    return _page(data, offset, size) if isinstance(data, list) else data


def read(default_pid: int | None, args: dict, *, analyse=_analysis, cache=None):
    from vmi.paper import engine, journal

    section = args["section"]
    pid = args.get("portfolio_id", default_pid)
    record = args.get("record_id")
    offset = args.get("offset", 0)
    symbol = args.get("ticker", "").strip().upper()
    if symbol and not _SYMBOL.fullmatch(symbol):
        raise ValueError("Invalid ticker.")
    start = date.fromisoformat(args["start"]) if args.get("start") else None
    end = date.fromisoformat(args["end"]) if args.get("end") else None
    if start and end and start > end:
        raise ValueError("Start must be on or before end.")
    if section in ai_workflows.SECTIONS:
        return ai_workflows.execute(section, pid, symbol, args, analyse, page=_page, drill=_drill,
                                    detail=_detail, summary=_analysis_summary, symbols=_symbols, cache={} if cache is None else cache)
    if pid is None and section in {"holdings", "composition", "trades", "audit", "deposits", "daily_marks",
                                    "snapshot", "performance", "history", "review", "plans"}:
        raise ValueError("Use portfolios to find a portfolio ID, then supply portfolio_id.")
    if section == "course":
        return course_evidence(args.get("query", ""), record=record, offset=offset, limit=1)
    if section == "portfolios":
        return _records(store.Portfolio, offset)
    if section == "holdings":
        result = engine.summary(pid, settle=False)
        positions = [p for p in result.pop("positions") if not symbol or p["symbol"] == symbol]
        return {"portfolio": result, "positions": _page(positions, offset)}
    if section == "composition":
        from vmi.paper import breakdown
        from vmi.paper.profiles import profiles

        by = args.get("view", "sector")
        if by not in breakdown.BY:
            raise ValueError("Choose sector, country, category or strategy.")
        summary = engine.summary(pid, settle=False)
        positions = summary["positions"]
        tags = breakdown.get_tags(pid)
        metadata = {} if by == "strategy" else profiles(sorted({p["symbol"] for p in positions if p["sec_type"] == "STK"}))
        result = breakdown.breakdown(by, positions, summary["cash"], metadata, tags)
        return {**result, "slices": _page(result["slices"], offset),
                "note": "Slice weights use positive stock and cash values and absolute options values, not net equity."}
    if section in {"trades", "audit", "deposits", "daily_marks"}:
        model = {"trades": store.Trade, "audit": store.TradeAudit,
                 "deposits": store.CashDeposit, "daily_marks": store.DailyMark}[section]
        where = [model.portfolio_id == pid]
        if section in {"trades", "daily_marks"} and symbol:
            where.append(model.symbol == symbol)
        if record:
            where.append(model.id == record)
        if section == "daily_marks":
            if start:
                where.append(model.day >= start.isoformat())
            if end:
                where.append(model.day <= end.isoformat())
            result = _records(model, 0 if record else offset, *where, order=(model.day.desc(), model.id.desc()), omit=() if record else ("data",))
            if record and args.get("view") and result["rows"]:
                return {"record_id": record, "detail": _detail(_drill(result["rows"][0], args["view"]), offset)}
            return result
        if start:
            where.append(model.ts >= datetime.combine(start, time.min, ET).astimezone(timezone.utc))
        if end:
            where.append(model.ts <= datetime.combine(end, time.max, ET).astimezone(timezone.utc))
        result = _records(model, 0 if record else offset, *where, order=(model.ts.desc(), model.id.desc()),
                          omit=() if record else ("context", "before", "after"))
        if record and args.get("view") and result["rows"]:
            return {"record_id": record, "detail": _detail(_drill(result["rows"][0], args["view"]), offset)}
        return result
    if section == "snapshot":
        at = args.get("as_of") or (end.isoformat() if end else datetime.now(ET).date().isoformat())
        result = journal.snapshot(pid, at)
        result["positions"] = _page([p for p in result["positions"] if not symbol or p["symbol"] == symbol], offset)
        return result
    if section == "compare":
        from datetime import date as day
        from vmi import ai_metrics

        when = {k: day.fromisoformat(args[k]) if args.get(k) else None for k in ("start", "end")}
        tickers = _symbols(args["symbols"], 8) if args.get("symbols") else []
        return ai_metrics.compare(default_pid if args.get("portfolio_id") is None else args["portfolio_id"],
                                  when["start"], when["end"], tuple(tickers))
    if section in {"performance", "history"}:
        end = end or datetime.now(ET).date()
        if start and (end - start).days > 3660:
            raise ValueError("Select at most ten years per lookup.")
        detailed = section == "performance"
        result = journal.history(pid, start, end, include_performance=detailed, benchmark=args.get("benchmark") if detailed else None, include_attribution=detailed)
        if not detailed:
            return {**result, "points": _page(result["points"][::-1], offset, 5)}
        points = result.pop("points")
        start = date.fromisoformat(points[0]["day"])
        benchmark = result.pop("benchmark")
        if benchmark:
            benchmark_return = benchmark["price_return"][-1]
            fund = {"ticker": benchmark["symbol"], "first_price_day": benchmark["base_day"],
                    "price_return": benchmark_return, "starting_value": benchmark["starting_value"],
                    "ending_value_if_fully_invested": benchmark["value"][-1], "holdings_and_weights": "Not supplied by historical price data."}
            if benchmark_return is not None and result["period_return"] is not None and benchmark["base_day"] < start.isoformat():
                fund["portfolio_minus_benchmark_pct_points"] = 100 * (result["period_return"] - benchmark_return)
            else:
                fund["coverage_note"] = "No eligible starting close before the requested range; not an aligned comparison."
            result["benchmark"] = fund
        stocks = [{**{k: v for k, v in row.items() if k not in {"pnl", "price_return"}},
                   "contribution_usd": row["pnl"][-1], "stock_price_return": row["price_return"][-1]}
                  for row in result.pop("stocks") if not symbol or row["symbol"] == symbol]
        stocks.sort(key=lambda row: -abs(row["contribution_usd"]))
        fields = ("day", "equity", "cash", "free_cash", "market_value", "n_positions", "n_stocks", "estimated_positions", "realized_pnl", "unrealized_pnl")
        return {**result, "start": start, "end": end, "last": {k: points[-1][k] for k in fields},
                "stocks_by_absolute_contribution": _page(stocks, offset, 6)}
    if section == "review":
        from vmi.paper import review

        result = review.summary(pid)
        result["lots"] = _page([lot for lot in result["lots"] if not symbol or lot.get("symbol") == symbol], offset, 3)
        return result
    if section == "plans":
        from vmi.paper import autotrade

        rows = [p for p in autotrade.get_plans(pid) if not symbol or p["symbol"] == symbol]
        return {"settings": autotrade.settings(pid), **_page(rows, offset)}
    if section == "watchlists":
        if not record and not symbol:
            return _records(store.Watchlist, offset)
        where = []
        if record:
            where.append(store.WatchItem.watchlist_id == record)
        if symbol:
            where.append(store.WatchItem.symbol == symbol)
        return _records(store.WatchItem, offset, *where)
    if section in {"alerts", "touches"}:
        model = store.Alert if section == "alerts" else store.SupportTouch
        return _records(model, offset, *([model.symbol == symbol] if symbol else []))
    if section in {"scanner", "saved_scans", "scan_status", "run_scanner"}:
        from vmi.scanner import funnel, presets

        if section == "saved_scans":
            return _page(funnel.list_saved(), offset)
        if section == "scan_status":
            return funnel.status_dict()
        if section == "run_scanner":
            inputs = ai_workflows.StockScanInputs.model_validate(args.get("inputs", {}))
            preset = args.get("preset", "current")
            if preset not in presets.PRESETS:
                raise ValueError("Choose a known preset from scanner_presets.")
            symbols = []
            if inputs.universe == "list":
                if record:
                    from vmi.watchlist.service import get
                    items = get(record)["items"]
                    if len(items) > 30:
                        raise ValueError("This watchlist is too large; supply up to ten tickers explicitly.")
                    symbols = _symbols(",".join(item["symbol"] for item in items), 30)
                else:
                    symbols = _symbols(args.get("symbols", ""), 10)
            elif record or args.get("symbols"):
                raise ValueError("A watchlist or ticker list cannot be combined with the S&P 500 universe.")
            params = inputs.model_dump(exclude_unset=True, exclude_none=True, exclude={"universe", "deep_limit"})
            ceiling = len(symbols) if inputs.universe == "list" else 30
            return funnel.start_background({"universe": inputs.universe, "symbols": symbols, "preset": preset,
                                            "deep_limit": min(inputs.deep_limit or ceiling, ceiling), "workers": 2, **params})

        result = funnel.latest_results(record)
        rows = [r for r in (result.pop("results") or []) if not symbol or symbol in (r.get("ticker"), r.get("symbol"))]
        if symbol and result["run_id"] is not None and result["run_id"] == funnel.status_dict()["run_id"]:
            result["drop_reason"] = funnel.dropped_reasons().get(symbol)
        return {**result, **_page(rows, offset, 4)}
    if section == "option_book":
        from vmi.options import book

        if record:
            capture = book.get(record)
            return {"record_id": record, "detail": _detail(_drill(capture, args["view"]), offset)} if args.get("view") else capture
        where = [store.OptionSnapshot.portfolio_id == pid] if pid is not None else []
        if symbol:
            where.append(store.OptionSnapshot.symbol == symbol)
        return _records(store.OptionSnapshot, offset, *where, omit=("result",))
    if section == "rules":
        from vmi.settings import schema

        return _page(schema(), offset)
    if section == "judgements":
        return store.get_override(symbol) if symbol else _page(list(store.all_overrides().items()), offset)
    if not symbol:
        raise ValueError("Supply a ticker for this lookup.")
    if section == "option_chain":
        from vmi.options.chain import chain

        result = chain(symbol, expiry=end.strftime("%Y%m%d") if end else None, width=0.10)
        return {**result, "rows": _page(result["rows"], offset, 4)}
    if section == "analysis":
        mode = ai_workflows.AnalysisMode.model_validate(args.get("inputs", {}))
        result = analyse(symbol, mode.technicals, mode.ten_year_only, mode.normalise)
        view = args.get("view")
        if view:
            return {"ticker": symbol, "view": view, "detail": _detail(_drill(result, view), offset, 2)}
        summary = _analysis_summary(result, symbol)
        return {**summary, "mode": result.get("mode"), "available_views": [key for key in result if key not in summary]}
    if section == "fundamentals":
        from vmi.data.fundamentals import resolve

        fundamentals = resolve(symbol)
        if fundamentals is None:
            return {"ticker": symbol, "available": False}
        data = fundamentals.to_dict()
        view = args.get("view", "annual")
        if view.split(".")[0] not in {"annual", "quarterly", "ttm", "latest", "ratios", "provenance", "warnings"}:
            raise ValueError("Choose annual, quarterly, ttm, latest, ratios, provenance or warnings.")
        detail = _drill(data, view)
        if view in {"annual", "quarterly", "ratios"}:
            detail = {name: points[-5:] for name, points in detail.items()}
        return {"ticker": symbol, "source": data["source"], "currency": data["currency"],
                "latest_date": data["latest_date"], "view": view, "detail": _detail(detail, offset)}
    from vmi.data import market

    if section == "quote":
        return market.quote(symbol).to_dict()
    if section == "prices":
        frame = market.history(symbol, "10y" if start or end else "1mo")
        if start:
            frame = frame.loc[start.isoformat():]
        if end:
            frame = frame.loc[:end.isoformat()]
        rows = [{"day": str(day), **values} for day, values in frame.iloc[::-1].iterrows()]
        return _page(rows, offset)
    raise ValueError("Unknown app section.")


def _compact(value, depth=0):
    if depth > 8:
        return "[nested detail omitted]"
    if isinstance(value, dict):
        return {k: _compact(v, depth + 1) for k, v in list(value.items())[:30]}
    if isinstance(value, (list, tuple)):
        return [_compact(v, depth + 1) for v in value[:12]]
    return value[:280] if isinstance(value, str) else value


def runner(pid: int | None, *, enabled: bool = True, max_calls: int = 5, start_scans: bool = True):
    used: list[dict] = []
    seen: set[str] = set()
    scan_started = False
    analyse = lru_cache(maxsize=12)(_analysis)
    workflow_cache = {}

    def run(name: str, args) -> str:
        nonlocal scan_started
        if not enabled or name != "read_app_data":
            return "Refused: this tool is not enabled."
        if isinstance(args, str):
            try:
                args = json.loads(args) if len(args) <= 4000 else None
            except (ValueError, RecursionError):
                return "Invalid arguments."
        properties = TOOL["function"]["parameters"]["properties"]
        if not isinstance(args, dict) or args.keys() - properties.keys():
            return "Invalid arguments."
        if not isinstance(args.get("section"), str) or args["section"] not in SECTIONS:
            return "Choose an available app section."
        for key, value in args.items():
            spec = properties[key]
            if spec["type"] == "integer":
                if type(value) is not int or not spec["minimum"] <= value <= spec.get("maximum", 2**63 - 1):
                    return "Invalid ID or offset."
            elif spec["type"] == "object":
                try:
                    if not isinstance(value, dict) or len(json.dumps(value, allow_nan=False)) > 2000:
                        return "Invalid workflow inputs."
                except (TypeError, ValueError, RecursionError):
                    return "Invalid workflow inputs."
            elif not isinstance(value, str) or len(value) > spec.get("maxLength", 40) or ("enum" in spec and value not in spec["enum"]):
                return "Invalid text argument."
        section = args["section"]
        if section == "run_scanner" and not start_scans:
            return "Refused: enable Start background stock scans for this turn to launch a scan."
        if section == "run_scanner" and scan_started:
            return "One new scanner run per question. Use scanner with the returned run ID to read results."
        key = json.dumps(args, sort_keys=True)
        if key in seen and section not in {"scan_status", "scanner"}:
            return "Already looked up; use the previous result."
        if len(used) >= max_calls:
            return "Lookup budget exhausted. Answer from the evidence already returned."
        try:
            result = clean(read(pid, args, analyse=analyse, cache=workflow_cache))
            scan_started = scan_started or section == "run_scanner"
            text = json.dumps(result if section in {"course", "tool_inputs"} else _compact(result), ensure_ascii=False, default=str, separators=(",", ":"))
            if len(text) > 3850 and isinstance(result, dict):
                page = next((p for p in [result, *result.values()] if isinstance(p, dict) and
                             isinstance(p.get("rows"), list) and "offset" in p and "next_offset" in p), None)
                while page and len(page["rows"]) > 1 and len(text) > 3850:
                    page["rows"].pop()
                    page["next_offset"] = page["offset"] + len(page["rows"])
                    text = json.dumps(_compact(result), ensure_ascii=False, default=str, separators=(",", ":"))
            if len(text) > 3850:
                text = json.dumps({"excerpt": text[:1800], "truncated": True,
                                   "hint": "Narrow by ticker, date, record_id, offset or view."}, ensure_ascii=False)
            used.append({**args, "status": "started", "run_id": result.get("run_id")} if section == "run_scanner" else {**args, "status": "read"})
        except Exception:
            text = "Lookup unavailable. Check the ticker, ID or date and try a narrower query."
            used.append({**args, "status": "unavailable"})
        seen.add(key)
        return text

    return run, used
