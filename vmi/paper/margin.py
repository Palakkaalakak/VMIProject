"""View-only margin (leverage) what-if for an IBKR US Reg T account. Never writes the ledger or places orders.

Rules checked 2026-12-08 against IBKR's pages:
  https://www.interactivebrokers.com/en/trading/margin-stocks.php  (Reg T 50% overnight, 25% long maintenance,
      USD 2,000 minimum, house requirements may be higher, 100% for market cap <= USD 250m)
  https://www.interactivebrokers.com/en/trading/margin-rates.php  (blended USD tiers, daily accrual, monthly posting)
  https://www.interactivebrokers.com/en/trading/margin-calculation-details.php  (USD: actual/360)
  https://www.interactivebrokers.com/support/faq/content/did-ibkr-liquidate-some-positions-29079634
      (no margin calls: IBKR liquidates automatically, in real time)

Assumptions: Reg T account, not Portfolio Margin; no intraday day-trading leverage; USD loan only; non-US IBKR
entities have different requirements and rates. Options carry no loan value and are never scaled.
"""
from __future__ import annotations

from datetime import date, timedelta

from vmi.paper import ledger

INITIAL, MAINTENANCE, MIN_EQUITY = 0.50, 0.25, 2000.0
BENCHMARK = 0.0389          # implied by the rates page (BM + 1.5% = 5.39%); editable in the UI
TIERS = {"pro": [(100_000, .015), (1_000_000, .01), (50_000_000, .0075), (float("inf"), .005)],
         "lite": [(float("inf"), .025)]}
DROPS = (.10, .20, .30, .50)
NOTE = ("IBKR liquidates automatically, usually with no margin call and no grace period. IBKR chooses what to sell; "
        "this model sells every stock pro rata.")


def daily_interest(debit: float, benchmark: float = BENCHMARK, plan: str = "pro", flat: float | None = None) -> float:
    if debit <= 0:
        return 0.0
    if flat is not None:
        return debit * flat / 360
    total, low = 0.0, 0.0
    for high, spread in TIERS[plan]:
        total += max(0.0, min(debit, high) - low) * (max(benchmark, 0) + spread)
        low = high
    return total / 360


def requirements(symbol: str, overrides: dict, initial: float, maintenance: float) -> tuple[float, float]:
    """(initial, maintenance). A per-stock override is a maintenance rate; initial is never below it."""
    m = overrides.get(symbol, maintenance)
    return max(initial, m), m


def parse_overrides(text: str) -> dict:
    """'TSLA=40, GME=100' (maintenance %)."""
    out = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        symbol, _, value = part.partition("=")
        rate = float(value) / 100
        if not 0 < rate <= 1:
            raise ValueError("Requirements must be above 0% and at most 100%.")
        out[symbol.strip().upper()] = rate
    return out


def snapshot(equity: float, positions: list[dict], leverage: float, *, overrides: dict | None = None,
             initial: float = INITIAL, maintenance: float = MAINTENANCE, **rate) -> dict:
    """Today's portfolio with stock exposure = leverage x equity (options excluded), in current stock weights."""
    overrides = overrides or {}
    stocks = [p for p in positions if p["sec_type"] == "STK" and p["qty"] > 0 and p.get("price")]
    value = sum(p["qty"] * p["price"] for p in stocks)
    equity -= sum(p["market_value"] for p in positions if p["sec_type"] == "OPT")
    if value <= 0 or equity <= 0:
        return {"error": "Needs positive equity and at least one priced stock position."}
    legs = [(p["symbol"], p["price"], p["qty"] * p["price"] / value,
             *requirements(p["symbol"], overrides, initial, maintenance)) for p in stocks]
    initial_rate = sum(w * i for _, _, w, i, _ in legs)
    maint_rate = sum(w * m for _, _, w, _, m in legs)
    max_leverage = max(1.0, 1 / initial_rate) if equity >= MIN_EQUITY else 1.0
    used = min(max(leverage, 1.0), max_leverage)
    gross = used * equity
    borrowed = max(0.0, gross - equity)
    excess = equity - maint_rate * gross
    drop = 1 - borrowed / (gross * (1 - maint_rate)) if borrowed and maint_rate < 1 else None
    rows = []
    for symbol, price, w, i, m in legs:
        fall = excess / (gross * w * (1 - m)) if borrowed and m < 1 else None
        rows.append({"symbol": symbol, "price": price, "shares": gross * w / price, "initial": i, "maintenance": m,
                     "price_all_fall": price * (1 - drop) if drop is not None else None,
                     "price_alone": price * (1 - fall) if fall is not None and fall <= 1 else None})
    stress = []
    for d in DROPS:
        v, e = gross * (1 - d), equity - gross * d
        call = borrowed > 0 and e < maint_rate * v - 1e-9
        blown = borrowed > 0 and (e <= 0 or e < MIN_EQUITY)
        sold = 1.0 if blown else (1 - e / (maint_rate * v) if call else 0.0)
        stress.append({"drop": d, "equity": e, "return": e / equity - 1, "margin_call": call, "blown": blown,
                       "debt": max(0.0, -e), "sold_value": sold * v, "loss": equity - e,
                       "sold": [{"symbol": r["symbol"], "shares": sold * r["shares"], "price": r["price"] * (1 - d)}
                                for r in rows] if sold else []})
    day = daily_interest(borrowed, **rate)
    return {"equity": equity, "leverage": used, "max_leverage": max_leverage, "capped": leverage > max_leverage,
            "gross": gross, "borrowed": borrowed, "buying_power": max(0.0, equity - initial_rate * gross) / initial,
            "interest_day": day, "interest_year": day * 365, "excess_liquidity": excess,
            "liquidation_drop": drop, "positions": rows, "stress": stress, "note": NOTE}


def cagr(nav: float, days: list[str]) -> float | None:
    years = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days / 365.2425
    return max(0.0, nav) ** (1 / years) - 1 if years >= 1 else None


def replay(starting_cash: float, rows: list, days: list[str], bars: dict, leverage: float, *,
           option_values: dict | None = None, overrides: dict | None = None, initial: float = INITIAL,
           maintenance: float = MAINTENANCE, **rate) -> dict:
    """Same stock trades at `leverage` x the size, funded by margin.

    rows: [(datetime, ledger row)] in order. bars: {symbol: {"YYYY-MM-DD": (open, low, close)}}.
    Breaches are tested at the open (gaps) and with every stock at its daily low at once; forced sales fill at
    that open/low, so both the test and the fill are on the pessimistic side.
    """
    overrides, option_values = overrides or {}, option_values or {}
    book = ledger.Replay(starting_cash)                 # unlevered
    i = 0
    while i < len(rows) and rows[i][0].date().isoformat() < days[0]:
        book.apply(rows[i][1])
        i += 1
    last = {s: next((b[d][2] for d in sorted(b, reverse=True) if d < days[0]), None) for s, b in bars.items()}
    qty, cost = {}, {}
    for p in book.positions.values():
        if p.sec_type == "STK" and p.qty > 0:
            last[p.symbol] = last.get(p.symbol) or p.avg_cost
            qty[p.symbol], cost[p.symbol] = p.qty, last[p.symbol]
    opening_options = option_values.get("opening", 0.0)
    req = lambda s: requirements(s, overrides, initial, maintenance)
    value = sum(q * last[s] for s, q in qty.items())
    opening = book.cash + value + opening_options
    own = book.cash + value                             # equity that can carry stock
    need = sum(q * last[s] * req(s)[0] for s, q in qty.items())
    scale = 1.0
    if need and own >= MIN_EQUITY:
        scale = max(1.0, min(leverage, own / need))
    cash = book.cash - (scale - 1) * value
    qty = {s: q * scale for s, q in qty.items()}

    events, points, accrued, interest, reduced = [], [], 0.0, 0.0, 0
    blown, previous, nav, peak, options = None, opening, 1.0, 1.0, opening_options
    closest, borrowed = None, {"date": days[0], "amount": max(0.0, -cash)}

    def equity(px):
        return cash - accrued + options + sum(q * px[s] for s, q in qty.items())

    def check(day, px, when):
        nonlocal cash, blown, closest
        if blown:
            return
        debit = accrued - cash
        if debit <= 1e-9:
            return
        total = equity(px)
        own_equity = total - options
        required = sum(q * px[s] * req(s)[1] for s, q in qty.items())
        wiped = total <= 0 or total < MIN_EQUITY
        gross = sum(q * px[s] for s, q in qty.items())
        if gross > 0 and when != "gap open":        # further fall in all stocks before a forced sale
            room = max(0.0, own_equity - required) / (gross - required) if gross > required else 0.0
            if closest is None or room < closest["drop"]:
                closest = {"date": day, "drop": room}
        if not wiped and own_equity >= required - 1e-6:
            return
        fraction = 1.0 if wiped or required <= 0 else min(1.0, 1 - own_equity / required)
        sold = []
        for s in list(qty):
            n = qty[s] * fraction
            if n <= 0:
                continue
            cash += n * px[s]
            qty[s] -= n
            sold.append({"symbol": s, "shares": n, "price": px[s], "loss": n * (cost[s] - px[s])})
        if sold:
            events.append({"date": day, "when": when, "sold": sold, "loss": sum(x["loss"] for x in sold)})
        if wiped:
            blown = {"date": day, "equity": total, "debt": max(0.0, -total)}

    for day in days:
        today = {s: b[day] for s, b in bars.items() if day in b}
        deposits = 0.0
        due = []
        while i < len(rows) and rows[i][0].date().isoformat() <= day:
            due.append(rows[i][1])
            i += 1
        if points and day[:7] != points[-1]["day"][:7]:     # interest posts monthly
            cash -= accrued
            accrued = 0.0
        if today:
            last.update({s: b[0] for s, b in today.items()})
            check(day, last, "gap open")
        options = option_values.get(day, options)
        for row in due:
            before_cash = book.cash
            held = {p.symbol: p.qty for p in book.positions.values() if p.sec_type == "STK"}
            book.apply(row)
            deposits += row.get("deposit", 0.0)
            if "deposit" in row or row.get("sec_type") != "STK":
                cash += book.cash - before_cash
                continue
            s, side, n, price = row["symbol"], row["side"].upper(), float(row["qty"]), float(row["price"])
            fees = float(row.get("fees") or 0.0)
            last.setdefault(s, price)
            last[s] = last[s] or price
            have = qty.get(s, 0.0)
            if side == "BUY":
                want = n * leverage
                px = {**last, s: price}
                free = equity(px) - options - sum(q * px[k] * req(k)[0] for k, q in qty.items())
                allowed = max(0.0, free) / (req(s)[0] * price)
                if blown or equity(px) < MIN_EQUITY:       # no more borrowing: cash only
                    allowed = max(0.0, cash - accrued) / price
                size = min(want, allowed)
                reduced += size < want - 1e-9
                if size > 0:
                    cost[s] = (have * cost.get(s, 0.0) + size * price) / (have + size)
                    qty[s] = have + size
                    cash -= size * price + fees * size / n
            elif held.get(s, 0) > 0 and have > 0:
                size = have * min(1.0, n / held[s])
                qty[s] = have - size
                cash += size * price - fees * size / n
        if today:
            last.update({s: b[1] for s, b in today.items()})
            check(day, last, "daily low")
            last.update({s: b[2] for s, b in today.items()})
        check(day, last, "close")
        if not blown:                                       # a remaining debt after a blow-out is frozen
            debit = accrued - cash
            if debit > borrowed["amount"]:
                borrowed = {"date": day, "amount": debit}
            charge = daily_interest(debit, **rate)
            accrued += charge
            interest += charge
        end = equity(last)
        if (base := previous + deposits) > 0:
            nav *= max(0.0, end) / base
        previous, peak = end, max(peak, nav)
        points.append({"day": day, "equity": end, "drawdown": 1 - nav / peak})
    return {"opening_equity": opening, "ending_equity": points[-1]["equity"], "return": nav - 1,
            "max_drawdown": max(p["drawdown"] for p in points), "interest": interest, "liquidations": events,
            "blown": blown, "reduced_buys": reduced, "points": points,
            "closest_call": closest, "peak_borrowing": borrowed, "cagr": cagr(nav, days),
            "liquidation_loss": sum(e["loss"] for e in events)}


def what_if(pid: int, leverage: float = 2.0, start: date | None = None, end: date | None = None, *,
            overrides: str = "", initial: float = INITIAL, maintenance: float = MAINTENANCE,
            benchmark: float = BENCHMARK, plan: str = "pro", flat: float | None = None) -> dict:
    from vmi.data import market
    from vmi.paper import engine, journal

    if not (1 <= leverage <= 10 and 0 < maintenance <= initial <= 1 and plan in TIERS):
        raise ValueError("Check leverage (1x or more), requirements (maintenance <= initial <= 100%) and plan.")
    args = dict(overrides=parse_overrides(overrides), initial=initial, maintenance=maintenance,
                benchmark=benchmark, plan=plan, flat=flat)
    now = engine.summary(pid, settle=False)
    base = journal.history(pid, start, end, include_positions=True)
    points = base["points"]
    days = [p["day"] for p in points]
    port, rows, _ = journal._load(pid, journal._end_of_day(date.fromisoformat(days[-1])))
    bars = {}
    for symbol in {r["symbol"] for _, r in rows if r.get("sec_type") == "STK"}:
        df = market.history(symbol, "10y")
        bars[symbol] = {str(d)[:10]: (float(o), float(l), float(c))
                        for d, o, l, c in zip(df.index, df["open"], df["low"], df["close"]) if o > 0 and l > 0 and c > 0}
    options = {p["day"]: sum(x["market_value"] for x in p["positions"] if x["sec_type"] != "STK") for p in points}
    before = journal.history(pid, None, date.fromisoformat(days[0]) - timedelta(days=1), include_positions=True) \
        if days[0] > base["first_day"] else None
    if before:
        options["opening"] = sum(x["market_value"] for x in before["points"][-1]["positions"] if x["sec_type"] != "STK")
    levered = replay(port["starting_cash"], rows, days, bars, leverage, option_values=options, **args)
    curve = levered.pop("points")
    for point, mine in zip(curve, points):
        point["unlevered"], point["unlevered_drawdown"] = mine["equity"], mine["drawdown"]
    levels = []
    for level in (1.25, 1.5, 1.75, 2.0):
        r = replay(port["starting_cash"], rows, days, bars, level, option_values=options, **args)
        levels.append({"leverage": level, "return": r["return"], "max_drawdown": r["max_drawdown"],
                       "liquidations": len(r["liquidations"]), "blown": r["blown"]})
    today = snapshot(now["equity"], now["positions"], leverage, **args)
    past = None
    if "error" not in today:
        from vmi.paper import crashes

        def full(symbol):
            df = market.history(symbol, "max")
            return {str(d)[:10]: (float(o), float(l), float(c))
                    for d, o, l, c in zip(df.index, df["open"], df["low"], df["close"]) if o > 0 and l > 0 and c > 0}

        past = crashes.run(today, {p["symbol"]: full(p["symbol"]) for p in today["positions"]}, full("SPY"),
                           benchmark=benchmark, plan=plan, flat=flat)
    return {"now": today, "crashes": past, "replay": levered, "curve": curve,
            "levels": levels,
            "unlevered": {"return": base["period_return"], "cagr": base["cagr"], "max_drawdown": base["max_drawdown"],
                          "ending_equity": points[-1]["equity"]},
            "start": days[0], "end": days[-1], "no_prices": sorted(s for s, b in bars.items() if not b),
            "note": NOTE}
