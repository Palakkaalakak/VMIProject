"""Allowlisted VMI tab workflows for the assistant, with validated inputs and no arbitrary API access."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Inputs(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AnalysisMode(Inputs):
    technicals: bool = True
    ten_year_only: bool = False
    normalise: bool | None = None


class ChartInputs(Inputs):
    interval: Literal["5m", "15m", "1h", "1d", "1wk", "1mo"] = "1d"


class SizingInputs(Inputs):
    multiplier: float = Field(default=1, gt=0, le=10)
    price: float | None = Field(default=None, gt=0, le=1e8)


class WhatIfInputs(Inputs):
    name: Literal["hold_instead", "exit_over_iv", "exit_tranches", "stop_target", "hold_days",
                  "entry_all_at_once", "covered_calls", "benchmark"]
    pct: float | None = Field(default=None, ge=0, le=10)
    levels: str | None = Field(default=None, max_length=140, pattern=r"^\d+(\.\d+)?:\d+(\.\d+)?(,\d+(\.\d+)?:\d+(\.\d+)?)*$")
    stop: float | None = Field(default=None, gt=0, le=1)
    target: float | None = Field(default=None, gt=0, le=10)
    days: int | None = Field(default=None, ge=1, le=3650)
    otm: float | None = Field(default=None, ge=0, le=1)
    dte: int | None = Field(default=None, ge=1, le=365)
    iv: float | None = Field(default=None, gt=0, le=5)
    fallback: Literal["today", "actual"] | None = None


class ValuationInputs(Inputs):
    growth: float | None = Field(default=None, gt=-1, le=3)
    growth_6_10: float | None = Field(default=None, gt=-1, le=3)
    growth_11_20: float | None = Field(default=None, gt=-1, le=3)
    discount_rate: float | None = Field(default=None, gt=0, le=2)
    base_cf: float | None = Field(default=None, ge=-1e16, le=1e16)
    shares: float | None = Field(default=None, gt=0, le=1e16)
    cash: float | None = Field(default=None, ge=0, le=1e16)
    debt: float | None = Field(default=None, ge=0, le=1e16)
    method: str | None = Field(default=None, max_length=40)


class StockScanInputs(Inputs):
    universe: Literal["list", "sp500"] = "list"
    deep_limit: int | None = Field(default=None, ge=1, le=30)
    min_market_cap: float | None = Field(default=None, ge=0, le=1e15)
    min_price: float | None = Field(default=None, ge=0, le=1e7)
    min_roe: float | None = Field(default=None, ge=-1, le=5)
    require_ten_year_uptrend: bool | None = None
    require_steps: list[Literal[1, 2, 4, 5]] | None = Field(default=None, max_length=4)
    include_speculative: bool | None = None
    runner_ups: bool | None = None


class OptionContractInputs(Inputs):
    expiry: str | None = Field(default=None, pattern=r"^\d{8}$")
    strategy: Literal["CSP", "CC"] | None = None
    strike: float | None = Field(default=None, gt=0, lt=1e7)


class PayoffInputs(Inputs):
    spot: float | None = Field(default=None, gt=0, le=1e8)
    iv_shift: float = Field(default=0, ge=-5, le=5)


OVERVIEW = ("statements", "trends", "metrics", "snapshot", "dividends", "earnings")
SECTIONS = (
    "analyse_batch", "company_overview", "moat_evidence", "valuation_preview", "chart", "watchlist_stats",
    "watchlist_metrics", "heatmap", "position_sizing", "trade_what_if", "option_expirations", "option_scan",
    "option_review", "option_opportunities", "option_payoff", "scanner_presets", "tool_inputs",
)


def execute(section, pid, symbol, args, analyse, *, page, drill, detail, summary, symbols, cache):
    # These named handlers are shared with the UI; there is no generic method/path execution.
    from vmi.api import app as api
    from vmi.options import opportunities, scanner

    offset, record, view = args.get("offset", 0), args.get("record_id"), args.get("view")
    inputs = args.get("inputs", {})
    # Keep pages of expensive workflows consistent and avoid re-running provider calls.
    data_key = json.dumps({k: v for k, v in args.items() if k not in {"view", "offset"}}, sort_keys=True)

    def load(fn, *pos, **kw):
        if data_key not in cache:
            cache[data_key] = fn(*pos, **kw)
        return cache[data_key]

    if section == "tool_inputs":
        models = {"analysis": AnalysisMode, "analyse_batch": AnalysisMode, "chart": ChartInputs,
                  "position_sizing": SizingInputs, "trade_what_if": WhatIfInputs, "valuation_preview": ValuationInputs,
                  "option_scan": scanner.ScanRequest, "option_payoff": PayoffInputs, "option_review": OptionContractInputs,
                  "run_scanner": StockScanInputs}
        if view == "option_scan_presets":
            result = scanner.catalog()
        elif view in models:
            schema = models[view].model_json_schema()
            result = {"inputs": schema.get("properties", {}), "definitions": schema.get("$defs", {})}
        else:
            return {"available": [*models, "option_scan_presets"]}
        return {"tool": view, "detail": detail(drill(result, args["query"]) if args.get("query") else result, offset, 3)}
    if section == "scanner_presets":
        from vmi.scanner import presets
        result = presets.PRESETS
        return {"presets": list(result), "detail": detail(drill(result, view) if view else result, offset, 2)}
    if section == "analyse_batch":
        mode = AnalysisMode.model_validate(inputs)
        tickers = symbols(args.get("symbols", ""), 5)
        rows = []
        for ticker in tickers:
            try:
                rows.append(summary(analyse(ticker, mode.technicals, mode.ten_year_only, mode.normalise), ticker))
            except Exception:
                rows.append({"ticker": ticker, "error": "Analysis unavailable"})
        return page(rows, offset, 5)
    if section in {"watchlist_stats", "watchlist_metrics", "option_payoff"} and record is None:
        raise ValueError("Supply a watchlist or option snapshot record ID.")
    if section in {"position_sizing", "trade_what_if", "option_review", "option_opportunities"} and pid is None:
        raise ValueError("Use portfolios to find a portfolio ID, then supply portfolio_id.")
    if section not in {"watchlist_stats", "watchlist_metrics", "heatmap", "trade_what_if", "option_opportunities", "option_payoff"} and not symbol:
        raise ValueError("Supply a ticker for this workflow.")

    rows_key = None
    if section == "company_overview":
        tab = args.get("query", "snapshot")
        if tab not in OVERVIEW:
            raise ValueError("Choose statements, trends, metrics, snapshot, dividends or earnings as query.")
        handlers = {"statements": api.overview_statements, "trends": api.overview_trends, "metrics": api.overview_metrics,
                    "snapshot": api.overview_snapshot, "dividends": api.overview_dividends, "earnings": api.overview_earnings}
        handler = handlers[tab]
        result = load(handler, symbol, args.get("period", "annual")) if tab in {"statements", "trends"} else load(handler, symbol)
        if tab in {"statements", "trends", "metrics"} and not view:
            return {"ticker": symbol, "tab": tab, "fields": list(result), "detail": detail(result, offset, 3)}
    elif section == "moat_evidence":
        result = load(api.moat_evidence, symbol)
    elif section == "valuation_preview":
        edits = ValuationInputs.model_validate(inputs).model_dump(exclude_none=True)
        result = load(api.valuation_preview, symbol, api.ValuationPreviewIn(**edits))
    elif section == "chart":
        result = load(api.chart_bars, symbol, ChartInputs.model_validate(inputs).interval)
        result = {**result, "bars": result["bars"][::-1]}
        rows_key = "bars"
    elif section == "watchlist_stats":
        result = load(api.wl_stats, record)
    elif section == "watchlist_metrics":
        result = load(api.wl_metrics, record)
        if symbol and not view:
            return {"watchlist_id": record, "ticker": symbol, "metrics": result["metrics"].get(symbol)}
    elif section == "heatmap":
        result = api.heatmap(args.get("query", "change_1d"))
        if symbol:
            result["tiles"] = [t for t in result["tiles"] if t["symbol"] == symbol]
        else:
            result["tiles"] = sorted((t for t in result["tiles"] if t["value"] is not None), key=lambda t: -t["value"])
        rows_key = "tiles"
    elif section == "position_sizing":
        from vmi.paper.engine import size_for
        result = size_for(pid, symbol, **SizingInputs.model_validate(inputs).model_dump(), as_of=args.get("as_of"), settle=False)
    elif section == "trade_what_if":
        params = WhatIfInputs.model_validate(inputs).model_dump(exclude_none=True)
        result = load(api.pf_what_if, pid, **params, symbol=symbol or None)
        rows_key = "lots"
    elif section == "option_expirations":
        return {"ticker": symbol, "expirations": page(load(api.opt_exps, symbol), offset, 8)}
    elif section == "option_scan":
        result = load(api.opt_scan, symbol, scanner.ScanRequest.model_validate(inputs))
        rows_key = "picks"
    elif section == "option_review":
        contract = OptionContractInputs.model_validate(inputs).model_dump()
        result = load(api.opt_review, symbol, portfolio_id=pid, watchlist_id=record, **contract)
        rows_key = "picks"
    elif section == "option_opportunities":
        result = opportunities.status(pid)
        rows_key = "picks"
    elif section == "option_payoff":
        result = load(api.ob_recompute, record, api.RecomputeIn(**PayoffInputs.model_validate(inputs).model_dump(), as_of=args.get("as_of")))
        if not view:
            omit = {"spots", "curves", "scenarios"}
            return {**result, "result": {k: v for k, v in result["result"].items() if k not in omit},
                    "available_views": ["result.curves", "result.spots", "result.scenarios"]}
    else:
        raise ValueError("Unknown workflow.")
    if view:
        return {"section": section, "ticker": symbol or None, "view": view, "detail": detail(drill(result, view), offset)}
    if rows_key and isinstance(result.get(rows_key), list):
        return {**result, rows_key: page(result[rows_key], offset, 5)}
    if section in {"moat_evidence", "watchlist_metrics", "watchlist_stats"}:
        return {"section": section, "fields": list(result), "detail": detail(result, offset, 3)}
    return result
