"""Visual PDF report for the phone update: charts, tables and rule-based commentary. No AI, no network.

render(d) takes the dict from phone_update.analyse() and returns PDF bytes.
"""
from __future__ import annotations

import io
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates  # noqa: F401
import matplotlib.ticker  # noqa: F401
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
                                CondPageBreak)
from reportlab.platypus import Paragraph as _RLParagraph
import math
import re as _re


def Paragraph(text, *a, **k):  # escape a bare & (e.g. S&P) so reportlab does not read it as an entity
    return _RLParagraph(_re.sub(r"&(?!#?\w+;)", "&amp;", text), *a, **k)

from phone_update import BKK, money, pct, signed

GREEN, RED, GREY, BLUE = "#1a7f37", "#cf222e", "#6e7781", "#0969da"
WARN, ALERT = 15.0, 25.0   # position weight thresholds, % of portfolio
BIG_MOVE = 3.0              # % day move worth calling out

S = getSampleStyleSheet()
H1 = ParagraphStyle("h1", parent=S["Title"], fontSize=18, spaceAfter=4)
H2 = ParagraphStyle("h2", parent=S["Heading2"], textColor=colors.HexColor("#24292f"), spaceBefore=8)
BODY = ParagraphStyle("b", parent=S["BodyText"], fontSize=9.5, leading=13)
SMALL = ParagraphStyle("s", parent=BODY, fontSize=8, textColor=colors.HexColor(GREY))


# ------------------------------------------------------------------ commentary templates
def _tone(day):
    if day is None:
        return "no day change is available"
    a = abs(day)
    if a < 0.3:
        return f"a flat session at {pct(day)}"
    word = ("a strong" if a >= 1.5 else "a mild") + (" gain" if day > 0 else " decline")
    if a >= 3:
        word = "a sharp rally" if day > 0 else "a heavy sell-off"
    return f"{word} of {abs(day):.1f}%"


def _total_line(x, who):
    if x["total_pct"] is None:
        return ""
    t = x["total_pct"]
    if t >= 50:
        s = f"{who} is up {t:.1f}% since start, a large cumulative gain"
    elif t >= 10:
        s = f"{who} is up {t:.1f}% since start"
    elif t > -2:
        s = f"{who} is roughly where it started ({pct(t)})"
    elif t > -15:
        s = f"{who} is down {abs(t):.1f}% since start"
    else:
        s = f"{who} is down {abs(t):.1f}% since start, a deep loss"
    if x.get("cagr") is not None:
        s += f", which annualises to {pct(x['cagr'])} a year"
        if x.get("start") and (datetime.now(x["start"].tzinfo) - x["start"]).days < 180:
            s += " (short history, so the annual rate can swing a lot)"
    if x.get("divs") and x.get("tr_pct") is not None:
        s += (f". Counting the {money(x['divs'])} of dividends its stocks paid, it is "
              f"{'up' if x['tr_pct'] >= 0 else 'down'} {abs(x['tr_pct']):.1f}%"
              + (f" ({pct(x['tr_cagr'])} a year)" if x.get("tr_cagr") is not None else ""))
    return s + "."


def _drawdown(x):
    hist = [v for _, v in x["history"]] + [x["eq"]]
    if len(hist) < 3:
        return ""
    peak = max(hist)
    dd = (x["eq"] / peak - 1) * 100 if peak else 0
    if dd >= -0.1:
        return "It is at its highest recorded value."
    if dd > -5:
        return f"It sits {abs(dd):.1f}% below its recorded high of {money(peak)}, a shallow pullback."
    if dd > -15:
        return f"It is {abs(dd):.1f}% below its recorded high of {money(peak)}, a meaningful drawdown."
    return f"It is {abs(dd):.1f}% below its recorded high of {money(peak)}, a deep drawdown worth reviewing."


def _cash(x):
    share = x["cash"] / x["eq"] * 100 if x["eq"] else 0
    if share < 0:
        return f"Cash is negative ({money(x['cash'])}), so the portfolio is using margin."
    if share < 2:
        return f"It is fully invested, with only {money(x['cash'])} in cash ({share:.1f}%)."
    if share < 10:
        return f"Cash of {money(x['cash'])} ({share:.1f}%) leaves a small buffer for new buys."
    if share < 25:
        return f"Cash of {money(x['cash'])} ({share:.1f}%) gives room to add on weakness."
    return f"A large cash position of {money(x['cash'])} ({share:.1f}%) is waiting to be deployed."


def _concentration(x):
    big = [r for r in x["rows"] if r["weight"] >= WARN]
    if not big:
        top = x["rows"][0] if x["rows"] else None
        return f"No position exceeds {WARN:.0f}% of the portfolio" + (f"; the largest is {top['sym']} at {top['weight']:.1f}%." if top else ".")
    parts = []
    for r in big:
        lvl = "a heavy concentration" if r["weight"] >= ALERT else "above the comfort threshold"
        parts.append(f"{r['sym']} is {r['weight']:.1f}% of the portfolio, {lvl}")
    return "; ".join(parts) + "."


def _leaders(x):
    stk = [r for r in x["rows"] if r["gain"] is not None]
    if len(stk) < 2:
        return ""
    best, worst = max(stk, key=lambda r: r["gain"]), min(stk, key=lambda r: r["gain"])
    s = f"The best performer is {best['sym']} ({pct(best['gain'])}, {signed(best['pnl'])})"
    if worst["gain"] < 0:
        s += f", while {worst['sym']} is the weakest ({pct(worst['gain'])}, {signed(worst['pnl'])})"
    return s + "."


def _movers(x):
    big = [r for r in x["rows"] if r["day"] is not None and abs(r["day"]) >= BIG_MOVE and r["how"] == "live"]
    if not big:
        return ""
    return "Big moves today: " + ", ".join(f"{r['sym']} {pct(r['day'])}" for r in big) + "."


def portfolio_comment(x):
    lines = [f"{x['name']} had {_tone(x['day_pct'])} today ({signed(x['dday'])}). " + _total_line(x, "It"),
             _drawdown(x), _cash(x), _concentration(x), _leaders(x), _movers(x)]
    return " ".join(l for l in lines if l)


def overview_comment(d):
    ports = d["ports"]
    s = []
    if len(ports) > 1 and all(p["day_pct"] is not None for p in ports):
        best = max(ports, key=lambda p: p["day_pct"]); worst = min(ports, key=lambda p: p["day_pct"])
        if best is not worst:
            s.append(f"{best['name']} did best today ({pct(best['day_pct'])}) and {worst['name']} worst ({pct(worst['day_pct'])}).")
    conc = [f"{r['sym']} in {p['name']} ({r['weight']:.0f}%)" for p in ports for r in p["rows"] if r["weight"] >= ALERT]
    if conc:
        s.append("Heavy concentrations: " + ", ".join(conc) + ".")
    s.append(f"{len(d['trades'])} order{'s' if len(d['trades']) != 1 else ''} filled since the last update." if d["trades"]
             else "No orders were filled since the last update.")
    s.append(f"Buy levels are reached on {len(d['hits'])} ticker{'s' if len(d['hits']) != 1 else ''}." if d["hits"]
             else "No buy levels are reached.")
    if d["mode"] == "pre":
        s.append("Prices are extended-hours quotes, compared with the last regular close.")
    return " ".join(s)


# ------------------------------------------------------------------ charts
def _png(fig, w=170, h=70):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return Image(buf, width=w * mm, height=h * mm)


def _style(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(labelsize=7)
    ax.grid(axis="y", alpha=0.25)


PCOLS = ["#0b5394", "#c27c0e", "#2e7d32", "#8e24aa", "#00838f", "#ad1457", "#5d4037", "#455a64"]


def pcolor(i):
    return PCOLS[i % len(PCOLS)]


def history_chart(ports, colors_=None):
    """One panel per portfolio, each on its own scale and colour, so portfolios of different sizes stay readable."""
    colors_ = colors_ or [pcolor(i) for i in range(len(ports))]
    series = [(p["name"], p["history"] + [(None, p["eq"])], c) for p, c in zip(ports, colors_) if len(p["history"]) >= 2]
    if not series:
        return None
    n = len(series)
    cols = 1 if n == 1 else 2
    rows = (n + cols - 1) // cols
    fig, axes = plt.subplots(rows, cols, figsize=(8, 2.3 * rows if n > 1 else 3), squeeze=False)
    for ax, (name, h, c) in zip(axes.flat, series):
        xs = [datetime.fromisoformat(dd) for dd, _ in h[:-1]] + [datetime.now()]
        ys = [v for _, v in h]
        ax.plot(xs, ys, lw=1.6, color=c)
        ax.fill_between(xs, ys, min(ys), color=c, alpha=0.08)
        ax.set_title(f"{name}: value over time" if n > 1 else "Value over time", fontsize=8.5, loc="left", color=c)
        nd = 0 if max(ys) - min(ys) >= 20000 else 1 if max(ys) - min(ys) >= 2000 else 2
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _, nd=nd: f"${v/1000:,.{nd}f}k"))
        ax.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%d %b"))
        ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(5))
        _style(ax)
    for ax in list(axes.flat)[n:]:
        ax.axis("off")
    fig.tight_layout()
    return _png(fig, 170, 60 * rows if n > 1 else 70)


def overview_chart(ports, ex):
    """Side-by-side bars per portfolio: today, since start against SPY and QQQ over the same period, and CAGR."""
    names = [p["name"] for p in ports]
    cols = [pcolor(i) for i in range(len(ports))]
    fig, (a1, a2, a3) = plt.subplots(1, 3, figsize=(8.4, 2.8), gridspec_kw={"width_ratios": [1, 1.6, 1]})
    x = list(range(len(ports)))
    a1.bar(x, [p["day_pct"] or 0 for p in ports], color=cols)
    a1.set_title("Today (%)", fontsize=8.5, loc="left")
    w = 0.26
    a2.bar([i - w for i in x], [p["total_pct"] or 0 for p in ports], w, color=cols, label="Portfolio")
    if ex:
        for k, (b, shade) in enumerate((("SPY", "#9aa4ad"), ("QQQ", "#c9d1d9"))):
            vals = [(ex["port"][p["name"]]["bench"].get(b) or {}).get("total") or 0 for p in ports]
            a2.bar([i + k * w for i in x], vals, w, color=shade, label=f"{b}, same period")
        a2.legend(fontsize=6, frameon=False)
    a2.set_title("Since start vs SPY and QQQ (%)", fontsize=8.5, loc="left")
    a3.bar(x, [p.get("cagr") or 0 for p in ports], color=cols)
    a3.set_title("CAGR (% a year)", fontsize=8.5, loc="left")
    for ax in (a1, a2, a3):
        ax.set_xticks(x)
        ax.set_xticklabels(names, fontsize=6.5, rotation=20, ha="right")
        ax.axhline(0, color="#57606a", lw=0.6)
        _style(ax)
    fig.tight_layout()
    return _png(fig, 180, 62)


def short_line(p, st, ex):
    """One plain line about one portfolio, built from fixed rules."""
    s = []
    dp = p["day_pct"] or 0
    s.append("Flat today" if abs(dp) < 0.1 else f"{'Up' if dp > 0 else 'Down'} {abs(dp):.1f}% today ({signed(p['dday'])})")
    if p["total_pct"] is not None:
        since = f"{pct(p['total_pct'])} since {p['start']:%b %Y}" if p.get("start") else f"{pct(p['total_pct'])} since start"
        if p.get("cagr") is not None:
            since += f" ({pct(p['cagr'])} a year)"
        b = (ex["port"][p["name"]]["bench"].get("SPY") if ex else None)
        if b:
            gap = p["total_pct"] - b["total"]
            since += f", {abs(gap):.1f} points {'ahead of' if gap >= 0 else 'behind'} the S&P 500"
        s.append(since)
    top = max(p["rows"], key=lambda r: r["mv"], default=None)
    if top and p["eq"]:
        s.append(f"Largest holding {top['sym']} at {top['mv'] / p['eq'] * 100:.0f}%, cash {st['cash_pct']:.0f}%")
    return ". ".join(s) + "."


def portfolio_card(p, st, g, ex, color):
    b = ex["port"][p["name"]]["bench"] if ex else {}
    vs = lambda k: (pts(p["total_pct"] - b[k]["total"]) if b.get(k) and p["total_pct"] is not None else "n/a")
    since = pct(p["total_pct"]) + (f" ({pct(p['cagr'])})" if p.get("cagr") is not None else "")
    head = Paragraph(f'<font size="11.5" color="{color}"><b>{p["name"]}</b></font>'
                     f'<font size="8" color="{GREY}">&nbsp;&nbsp;Grade {g[0]} ({g[1]})'
                     + (f' · since {p["start"]:%b %Y}' if p.get("start") else "") + "</font>", BODY)
    lab = lambda k, v, c=None: Paragraph(f'<font size="6.5" color="{GREY}">{k.upper()}</font><br/>'
                                         f'<font size="10" color="{c or "#24292f"}"><b>{v}</b></font>', BODY)
    col = lambda v: GREEN if (v or 0) >= 0 else RED
    started = f"Since {p['start']:%b %Y}" if p.get("start") else "Since start"
    kp = [lab("Value, $", money(p["eq"])), lab("Today, $ (%)", day_txt(p["day_pct"], p["dday"]), col(p["day_pct"])),
          lab(f"{started}, % (CAGR)", since, col(p["total_pct"])),
          lab("vs SPY, same period", vs("SPY"), col(p["total_pct"] - b["SPY"]["total"]) if b.get("SPY") and p["total_pct"] is not None else None),
          lab("vs QQQ, same period", vs("QQQ"), col(p["total_pct"] - b["QQQ"]["total"]) if b.get("QQQ") and p["total_pct"] is not None else None)]
    line = Paragraph(f'<font size="8.5">{short_line(p, st, ex)}</font>', BODY)
    t = Table([[head, "", "", "", ""], kp, [line, "", "", "", ""]], colWidths=[34 * mm, 28 * mm, 44 * mm, 36 * mm, 36 * mm])
    t.setStyle(TableStyle([("SPAN", (0, 0), (-1, 0)), ("SPAN", (0, 2), (-1, 2)),
                           ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#d0d7de")),
                           ("LINEBEFORE", (0, 0), (0, -1), 4, colors.HexColor(color)),
                           ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#f6f8fa")),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                           ("LEFTPADDING", (0, 0), (-1, -1), 7)]))
    return KeepTogether([t, Spacer(1, 2.5 * mm)])


def allocation_chart(p):
    rows = [r for r in p["rows"] if r["mv"] > 0][:12]
    other = sum(r["mv"] for r in p["rows"] if r["mv"] > 0) - sum(r["mv"] for r in rows)
    labels = [r["sym"] for r in rows] + (["Other"] if other > 0 else []) + (["Cash"] if p["cash"] > 0 else [])
    vals = [r["mv"] for r in rows] + ([other] if other > 0 else []) + ([p["cash"]] if p["cash"] > 0 else [])
    if not vals:
        return None
    fig, ax = plt.subplots(figsize=(4, 3))
    ax.pie(vals, labels=labels, textprops={"fontsize": 6}, startangle=90, counterclock=False,
           wedgeprops={"linewidth": 0.6, "edgecolor": "white"})
    ax.set_title("Allocation", fontsize=9, loc="left")
    return _png(fig, 82, 62)


def pnl_chart(p):
    rows = sorted([r for r in p["rows"] if r["cost"]], key=lambda r: r["pnl"])
    if not rows:
        return None
    fig, ax = plt.subplots(figsize=(4, 3))
    ax.barh([r["sym"] for r in rows], [r["pnl"] for r in rows], color=[GREEN if r["pnl"] >= 0 else RED for r in rows])
    ax.set_title("Profit / loss by position", fontsize=9, loc="left")
    ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"${v/1000:,.0f}k"))
    ax.tick_params(axis="y", labelsize=5.5)
    _style(ax)
    return _png(fig, 82, 62)


def movers_chart(movers):
    if not movers:
        return None
    ranked = sorted(movers.items(), key=lambda kv: kv[1][0])
    pick = ranked[:5] + [kv for kv in ranked[-5:] if kv not in ranked[:5]]
    fig, ax = plt.subplots(figsize=(8, 2.6))
    ax.bar([s for s, _ in pick], [v[0] for _, v in pick], color=[GREEN if v[0] >= 0 else RED for _, v in pick])
    ax.set_title("Top movers today (%)", fontsize=9, loc="left")
    ax.axhline(0, color=GREY, lw=0.6)
    _style(ax)
    return _png(fig, 170, 55)


# ------------------------------------------------------------------ tables
def _table(data, widths, num_cols=()):
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    style = [("FONT", (0, 0), (-1, -1), "Helvetica", 7.5), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
             ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f6f8fa")),
             ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#d0d7de")),
             ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#fbfcfd")]),
             ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
             ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
    for c in num_cols:
        style.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    t.setStyle(TableStyle(style))
    return t


def _color_pct(v):
    if v is None:
        return "n/a"
    return Paragraph(f'<font color="{GREEN if v >= 0 else RED}">{pct(v)}</font>', ParagraphStyle("c", fontSize=7.5, alignment=2))


def _val_cell(v):
    """Price vs intrinsic value: red when above (overvalued), green when below."""
    if v is None:
        return "-"
    word = "over" if v >= 0 else "under"
    return Paragraph(f'<font color="{RED if v >= 0 else GREEN}">{abs(v):.0f}% {word}</font>', ParagraphStyle("v", fontSize=7.5, alignment=2))


def valuation_line(p):
    """One sentence: each valued stock, (position) or (watchlist), and how far its price is above or below intrinsic value."""
    vals = p.get("vals") or []
    if not vals:
        return None
    tag = lambda v: f"{v['sym']} ({v['src']}) {abs(v['val']):.0f}%"
    under = [tag(v) for v in vals if v["val"] < 0]
    over = [tag(v) for v in vals if v["val"] >= 0]
    parts = ([f"Undervalued (price below intrinsic value): {', '.join(under)}."] if under else []) + \
            ([f"Overvalued (price above intrinsic value): {', '.join(over)}."] if over else [])
    missing = sum(1 for r in p["rows"] if r["stk"] and r.get("val") is None)
    if missing:
        parts.append(f"{missing} holding{'s' if missing > 1 else ''} with no intrinsic value on record.")
    return " ".join(parts)


def _ext_cell(r):
    if r.get("ext") is None:
        return "-"
    return Paragraph(f'${r["ext"]:,.2f} <font color="{GREEN if r["ext_pct"] >= 0 else RED}">{pct(r["ext_pct"])}</font>',
                     ParagraphStyle("e", fontSize=7, leading=8, alignment=2))


def ext_line(p, bench_ext=None):
    """One sentence on pre-market / after-hours moves, beside the official values."""
    if not p.get("ext_kind"):
        return None
    b = [f"{k} {pct(v[1])}" for k, v in (bench_ext or {}).items() if v]
    return (f"{p['ext_kind'].capitalize()}: {pct(p['ext_pct'])} ({signed(p['ext_dd'])}) at the latest extended-hours prices "
            f"for {p['ext_n']} holding{'s' if p['ext_n'] != 1 else ''}" + (f"; {', '.join(b)}" if b else "")
            + ". The official values above use regular-session prices.")


def positions_table(p):
    ext = any(r.get("ext") is not None for r in p["rows"])
    kind = next((r["ext_kind"] for r in p["rows"] if r.get("ext_kind")), "")
    data = [["Position", "Qty", "Price", "Day", "Value", "P/L $", "P/L %", "Weight", "vs IV"]
            + ([Paragraph(f"<b>{kind.capitalize()}</b>", ParagraphStyle("eh", fontSize=7, leading=8, alignment=2))] if ext else [])]
    for r in p["rows"]:
        price = f"${r['price']:,.2f}" + ("" if r["how"] == "live" else f" ({r['how']})")
        data.append([r["key"], f"{r['qty']:g}", price, _color_pct(r["day"]) if r["how"] == "live" else "-",
                     money(r["mv"]), signed(r["pnl"]), _color_pct(r["gain"]), f"{r['weight']:.1f}%", _val_cell(r.get("val"))]
                    + ([_ext_cell(r)] if ext else []))
    if ext:
        return _table(data, [27, 12, 22, 13, 19, 17, 15, 13, 15, 29], num_cols=range(1, 10))
    return _table(data, [32, 14, 25, 14, 21, 19, 16, 14, 17], num_cols=range(1, 9))


# ------------------------------------------------------------------ analytics for the formal report
NAVY = "#0b2545"


def daily_returns(history):
    vals = [v for _, v in history]
    return [(b / a - 1) for a, b in zip(vals, vals[1:]) if a]


def risk_stats(p):
    rets = daily_returns(p["history"] + [(None, p["eq"])])
    hist = [v for _, v in p["history"]] + [p["eq"]]
    peak, mdd = hist[0] if hist else 0, 0.0
    for v in hist:
        peak = max(peak, v)
        if peak:
            mdd = min(mdd, v / peak - 1)
    vol = None
    if len(rets) >= 10:
        m = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252) * 100
    w = [r["weight"] / 100 for r in p["rows"] if r["mv"] > 0]
    hhi = sum(x * x for x in w)
    top5 = sum(sorted((r["weight"] for r in p["rows"]), reverse=True)[:5])
    return dict(vol=vol, mdd=mdd * 100 if len(hist) >= 3 else None, hhi=hhi, eff_n=(1 / hhi) if hhi else None, top5=top5,
                n=len(p["rows"]), winners=sum(1 for r in p["rows"] if r["pnl"] > 0),
                unreal=sum(r["pnl"] for r in p["rows"]), realized=sum(r.get("realized", 0) for r in p["rows"]),
                cash_pct=p["cash"] / p["eq"] * 100 if p["eq"] else 0, obs=len(rets))


def combined(d):
    """Every stock held, with its weight inside each portfolio. Nothing is added across portfolios."""
    agg = {}
    for p in d["ports"]:
        for r in p["rows"]:
            if not r["stk"]:
                continue
            a = agg.setdefault(r["sym"], dict(sym=r["sym"], price=r["price"], day=r["day"], ports=[], w={}))
            if p["name"] not in a["w"]:
                a["ports"].append(p["name"])
            a["w"][p["name"]] = a["w"].get(p["name"], 0.0) + r["weight"]
    return sorted(agg.values(), key=lambda a: (-len(a["ports"]), -max(a["w"].values())))


def _hhi_word(eff):
    if eff is None:
        return "not measurable"
    if eff >= 15:
        return "well diversified"
    if eff >= 8:
        return "reasonably diversified"
    if eff >= 4:
        return "concentrated"
    return "highly concentrated"


def _vol_word(v):
    if v is None:
        return "not yet measurable (too little history)"
    if v < 10:
        return f"low at {v:.1f}% a year"
    if v < 20:
        return f"moderate at {v:.1f}% a year"
    if v < 35:
        return f"elevated at {v:.1f}% a year"
    return f"high at {v:.1f}% a year"


def executive_summary(d, comb):
    ports = d["ports"]
    s = [f"This report covers {len(ports)} separate portfolios. Each one is run and measured on its own, "
         "so the report never adds their figures together."]
    for p in ports:
        n = len(p["rows"]); win = sum(1 for r in p["rows"] if r["pnl"] > 0)
        s.append(f"{p['name']} is worth {money(p['eq'])}, with {money(p['cash'])} "
                 f"({p['cash'] / p['eq'] * 100 if p['eq'] else 0:.1f}%) in cash and {n} position{'s' if n != 1 else ''}, "
                 f"{win} of them in gain.")
    shared = [a for a in comb if len(a["ports"]) >= 3]
    if shared:
        s.append(f"{len(shared)} stock{'s are' if len(shared) != 1 else ' is'} held in three or more portfolios "
                 f"({', '.join(a['sym'] for a in shared[:6])}{'…' if len(shared) > 6 else ''}), so a move in "
                 f"{'them' if len(shared) != 1 else 'it'} shows up in several portfolios at once.")
    return " ".join(s)


def attribution(d):
    rows = [(p["name"], r) for p in d["ports"] for r in p["rows"] if r["how"] == "live" and r["dday"]]
    rows.sort(key=lambda x: x[1]["dday"])
    return rows[-5:][::-1], rows[:5]


# ------------------------------------------------------------------ document
def _h(text, level=1):
    st = ParagraphStyle(f"hh{level}", parent=S["Heading1" if level == 1 else "Heading3"], textColor=colors.HexColor(NAVY),
                        fontSize=15 if level == 1 else 11, spaceBefore=6 if level == 1 else 8, spaceAfter=3)
    out = [Paragraph(text, st)]
    if level == 1:
        rule = Table([[""]], colWidths=[182 * mm], rowHeights=[1.2])
        rule.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(NAVY))]))
        out += [rule, Spacer(1, 3 * mm)]
    return out


def _kpis(items):
    cells = [[Paragraph(f'<font size="7" color="{GREY}">{k.upper()}</font><br/><font size="12"><b>{v}</b></font>', BODY)
              for k, v in items]]
    t = Table(cells, colWidths=[182 / len(items) * mm] * len(items))
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#d0d7de")),
                           ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d0d7de")),
                           ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f6f8fa")),
                           ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return t


def _ref(d):
    return f"VMI-{d['now'].astimezone(BKK):%Y%m%d-%H%M}"


# ------------------------------------------------------------------ extra charts and wording (market, benchmarks)
def _fmt(v, suf="%", nd=1):
    return "n/a" if v is None else f"{v:+.{nd}f}{suf}"


def vix_word(v):
    if v is None:
        return "unavailable"
    if v < 15:
        return f"{v:.1f}, a calm market"
    if v < 20:
        return f"{v:.1f}, normal conditions"
    if v < 30:
        return f"{v:.1f}, elevated nervousness"
    return f"{v:.1f}, a stressed market"


def market_comment(ex):
    out = []
    spy = ex.get("spy")
    if spy:
        trend = "above" if spy["above200"] else "below" if spy["above200"] is not None else None
        out.append(f"The S&P 500 (SPY) moved {_fmt(spy['day'])} in its latest session and is {_fmt(spy['ytd'])} this year"
                   + (f", trading {trend} its 200-day average, which {'supports an uptrend' if trend == 'above' else 'points to a weaker trend'}." if trend else "."))
    out.append(f"The VIX volatility index stands at {vix_word(ex.get('vix'))}.")
    sec = ex.get("sectors") or []
    if sec:
        up = sum(1 for x in sec if x["day"] > 0)
        lead = max(sec, key=lambda x: x["day"]); lag = min(sec, key=lambda x: x["day"])
        breadth = "broad strength" if up >= 8 else "broad weakness" if up <= 3 else "a mixed picture"
        out.append(f"{up} of {len(sec)} sectors rose, showing {breadth}; {lead['name']} led ({_fmt(lead['day'])}) and "
                   f"{lag['name']} lagged ({_fmt(lag['day'])}).")
        ylead = max(sec, key=lambda x: x["ytd"] or -999)
        out.append(f"So far this year the strongest sector is {ylead['name']} ({_fmt(ylead['ytd'])}).")
    m = {x["sym"]: x for x in ex.get("macro") or []}
    if "^TNX" in m:
        out.append(f"The 10-year Treasury yield is {m['^TNX']['last']:.2f}%"
                   + (f", {'up' if m['^TNX']['r1m'] > 0 else 'down'} {abs(m['^TNX']['r1m']):.1f}% in relative terms over a month." if m['^TNX']['r1m'] is not None else "."))
    if "GC=F" in m and "BTC-USD" in m:
        out.append(f"Gold is {_fmt(m['GC=F']['ytd'])} and Bitcoin {_fmt(m['BTC-USD']['ytd'])} year to date.")
    return " ".join(out)


def sector_chart(sec):
    if not sec:
        return None
    sec = sorted(sec, key=lambda x: x["day"])
    fig, ax = plt.subplots(figsize=(8, 2.8))
    ax.barh([x["name"] for x in sec], [x["day"] for x in sec], color=[GREEN if x["day"] >= 0 else RED for x in sec])
    ax.set_title("Sector performance, latest session (%)", fontsize=9, loc="left")
    ax.axvline(0, color=GREY, lw=0.6)
    _style(ax)
    return _png(fig, 170, 60)


def lookback_chart(look, title):
    fig, ax = plt.subplots(figsize=(8, 2.8))
    ax.plot(look["dates"], look["port"], lw=1.6, color=NAVY, label="Portfolio (today's weights)")
    ax.plot(look["dates"], look["spy"], lw=1.1, color="#d4a017", label="SPY")
    if look.get("qqq"):
        ax.plot(look["dates"], look["qqq"], lw=1.1, color="#8250df", label="QQQ")
    ax.set_title(title, fontsize=9, loc="left")
    ax.legend(fontsize=7, frameon=False)
    _style(ax)
    fig.autofmt_xdate()
    return _png(fig, 170, 60)


def corr_chart(top, m):
    fig, ax = plt.subplots(figsize=(5.2, 4.2))
    vals = [[v if v is not None else 0 for v in row] for row in m]
    im = ax.imshow(vals, cmap="RdYlGn_r", vmin=-1, vmax=1)
    ax.set_xticks(range(len(top))); ax.set_yticks(range(len(top)))
    ax.set_xticklabels(top, fontsize=6, rotation=45); ax.set_yticklabels(top, fontsize=6)
    for i, row in enumerate(m):
        for j, v in enumerate(row):
            if v is not None:
                ax.text(j, i, f"{v:.2f}", ha="center", va="center", fontsize=5)
    ax.set_title("Correlation of daily returns, 6 months", fontsize=9, loc="left")
    fig.colorbar(im, ax=ax, fraction=0.04)
    return _png(fig, 120, 96)


def heatmap_chart(comb):
    items = [a for a in comb if a["day"] is not None][:30]
    if not items:
        return None
    cols = 6
    rows = math.ceil(len(items) / cols)
    fig, ax = plt.subplots(figsize=(8, 0.75 * rows + 0.4))
    for i, a in enumerate(items):
        r, c = divmod(i, cols)
        v = max(-3, min(3, a["day"])) / 3
        col = (0.85 - 0.6 * v, 0.85, 0.85 - 0.6 * v) if v >= 0 else (0.85, 0.85 + 0.6 * v, 0.85 + 0.6 * v)
        ax.add_patch(matplotlib.patches.Rectangle((c, rows - r - 1), 0.95, 0.9, color=col))
        ax.text(c + 0.47, rows - r - 0.45, f"{a['sym']}\n{a['day']:+.1f}%", ha="center", va="center", fontsize=6.5)
    ax.set_xlim(0, cols); ax.set_ylim(0, rows); ax.axis("off")
    ax.set_title("Stocks held, today's move (held in most portfolios first)", fontsize=9, loc="left")
    return _png(fig, 170, (0.75 * rows + 0.4) * 21)


def grade(p, st, ex):
    """Simple rule-based report card: 0-100 points mapped to A-E."""
    pts = 50
    b = ex["port"].get(p["name"], {}).get("bench", {}).get("SPY") if ex else None
    if b and p["total_pct"] is not None:
        pts += max(-20, min(20, (p["total_pct"] - b["total"]) / 2))
    if st["mdd"] is not None:
        pts += 10 if st["mdd"] > -5 else 0 if st["mdd"] > -15 else -10
    if st["eff_n"]:
        pts += 10 if st["eff_n"] >= 10 else 0 if st["eff_n"] >= 5 else -10
    pts += 5 if st["n"] and st["winners"] / st["n"] >= 0.6 else -5 if st["n"] and st["winners"] / st["n"] < 0.4 else 0
    pts += 5 if 2 <= st["cash_pct"] <= 20 else -5 if st["cash_pct"] > 40 else 0
    letter = "A" if pts >= 75 else "B" if pts >= 60 else "C" if pts >= 45 else "D" if pts >= 30 else "E"
    return letter, round(pts)


def bench_comment(p, ex):
    pe = ex["port"].get(p["name"]) if ex else None
    if not pe or not pe["bench"].get("SPY") or p["total_pct"] is None:
        return ""
    spy = pe["bench"]["SPY"]; qqq = pe["bench"].get("QQQ")
    diff = p["total_pct"] - spy["total"]
    s = (f"Since it started, {p['name']} returned {_fmt(p['total_pct'])} against {_fmt(spy['total'])} for SPY"
         + (f" and {_fmt(qqq['total'])} for QQQ" if qqq else "") + ", ")
    if diff > 10:
        s += f"beating the S&P 500 by a wide {diff:.1f} points."
    elif diff > 0:
        s += f"ahead of the S&P 500 by {diff:.1f} points."
    elif diff > -10:
        s += f"trailing the S&P 500 by {abs(diff):.1f} points."
    else:
        s += f"well behind the S&P 500, by {abs(diff):.1f} points."
    if pe["beta"] is not None:
        b = pe["beta"]
        s += (f" Its beta of {b:.2f} means it tends to move {'more' if b > 1.05 else 'less' if b < 0.95 else 'about as much'} than the market"
              f"; a 10% market fall would imply roughly {money(-0.1 * b * sum(r['mv'] for r in p['rows'] if r['stk']))}.")
    return s


def tech_rows(ex, comb):
    rows = []
    for a in comb:
        x = ex["pos"].get(a["sym"])
        if not x:
            continue
        flags = []
        if x["range_pos"] is not None and x["range_pos"] >= 95:
            flags.append("at 52-week high")
        elif x["range_pos"] is not None and x["range_pos"] <= 5:
            flags.append("at 52-week low")
        if x["rsi"] is not None and x["rsi"] >= 70:
            flags.append("overbought (RSI)")
        elif x["rsi"] is not None and x["rsi"] <= 30:
            flags.append("oversold (RSI)")
        last = x["series"]["close"][-1]
        if x["dma200"] and last < x["dma200"]:
            flags.append("below 200-day average")
        if x["dma50"] and x["dma200"] and x["dma50"] > x["dma200"] and last > x["dma50"]:
            flags.append("uptrend")
        if flags:
            rows.append([a["sym"], f"${last:,.2f}", f"{x['rsi']:.0f}" if x["rsi"] is not None else "n/a",
                         f"{x['range_pos']:.0f}%" if x["range_pos"] is not None else "n/a", ", ".join(flags)])
    return rows



def day_txt(pc, dollars):
    """Today's change that never reads as a bare +0.0%: small moves get two decimals and the dollar amount."""
    if pc is None:
        return "n/a"
    p_ = f"{pc:+.2f}%" if abs(pc) < 0.1 else pct(pc)
    return f"{signed(dollars)} ({p_})"


def pct_small(x):
    return "n/a" if x is None else (f"{x:+.2f}%" if abs(x) < 0.1 else pct(x))


def pts(x):
    return "n/a" if x is None else f"{(0.0 if abs(x) < 0.05 else x):+.1f} pts"


def asof_line(d, when):
    sess = {"pre": "pre-market prices", "live": "prices during US market hours", "close": "US closing prices"}.get(d["mode"], "latest prices")
    return (f"As of {when:%-I:%M %p} Bangkok time on {when:%-d %B %Y}, using {sess}. "
            "\"Today\" is the change since the last US market close.")


def compare_table(ports, pcol, bench=None):
    """One row per portfolio, side by side. The portfolios are separate, so there is no total row."""
    hs = ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=7, leading=8, alignment=2)
    head = ["Portfolio", "Started", "Value, $", "Today, $", "Today, %", "Since start, %", "CAGR, % a year",
            "With dividends, %", "CAGR with dividends", "This year (YTD), %"]
    rows = [head[:2] + [Paragraph(h, hs) for h in head[2:]]]
    na = lambda v: _color_pct(v) if v is not None else "n/a"
    for p in ports:
        rows.append([p["name"], f"{p['start']:%b %Y}" if p.get("start") else "n/a", money(p["eq"]), signed(p["dday"]),
                     _color_pct(p["day_pct"]), _color_pct(p["total_pct"]), na(p.get("cagr")),
                     na(p.get("tr_pct")), na(p.get("tr_cagr")), na(p.get("ytd"))])
    tb = _table(rows, [22, 13, 21, 17, 15, 17, 18, 18, 19, 16], num_cols=range(2, 10))
    tb.setStyle(TableStyle([("TEXTCOLOR", (0, i + 1), (0, i + 1), colors.HexColor(pcol[p["name"]])) for i, p in enumerate(ports)]
                           + [("FONT", (0, 1), (0, -1), "Helvetica-Bold", 7.5)]))
    ext = [p for p in ports if p.get("ext_kind")]
    ext_par = [Paragraph(f"<b>{ext[0]['ext_kind'].capitalize()}</b> (latest extended-hours prices, beside the official values): "
                         + "; ".join(f"{p['name'].strip()} {pct(p['ext_pct'])} ({signed(p['ext_dd'])})" for p in ext) + ".", BODY)] if ext else []
    return [tb] + ext_par + [Paragraph("The portfolios are separate and are never added together. Each is measured from its own start date; "
                          "CAGR is shown once a portfolio is at least three months old. \"With dividends\" adds the cash dividends "
                          "each portfolio's stocks paid while it held them; the VMI app's values leave them out. \"This year\" is the change since "
                          "the last close of last year (since the start for a portfolio that began this year), before dividends."
                          + (" Same measure for the benchmarks: " + ", ".join(f"{k} {pct(v)}" for k, v in bench.items() if v is not None) + "."
                             if bench and any(v is not None for v in bench.values()) else ""), SMALL)]


def weights_table(items, ports, price=False):
    """Stocks down the side, one column per portfolio with the stock's weight in that portfolio."""
    head = ["Stock"] + (["Price", "Today, %"] if price else []) + [f"{p['name']}, %" for p in ports]
    rows = [head]
    for a in items:
        rows.append([a["sym"]] + ([f"${a['price']:,.2f}", _color_pct(a["day"])] if price else [])
                    + [f"{a['w'][p['name']]:.1f}" if p["name"] in a["w"] else "–" for p in ports])
    lead = [20] + ([24, 20] if price else [])
    w = (170 - sum(lead)) / max(1, len(ports))
    tb = _table(rows, lead + [w] * len(ports), num_cols=range(1, len(head)))
    tb.setStyle(TableStyle([("TEXTCOLOR", (len(lead) + i, 0), (len(lead) + i, 0), colors.HexColor(pcolor(i))) for i in range(len(ports))]))
    return tb


def render(d: dict, extras: dict | None = None, fetch=None) -> bytes:
    if extras is None:
        try:
            from report_extras import gather, fetch_series
            extras = gather(d, fetch or fetch_series)
        except Exception as e:  # never lose the report over market data
            print(f"Market data skipped: {e}")
            extras = None
    ex = extras
    buf = io.BytesIO()
    when = d["now"].astimezone(BKK)
    ref = _ref(d)

    def frame(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor(GREY))
        if doc.page > 1:
            canvas.drawString(14 * mm, A4[1] - 8 * mm, f"VMI Portfolio Performance Report · {when:%-d %B %Y}")
            canvas.drawRightString(A4[0] - 14 * mm, A4[1] - 8 * mm, ref)
            canvas.setStrokeColor(colors.HexColor("#d0d7de"))
            canvas.line(14 * mm, A4[1] - 9.5 * mm, A4[0] - 14 * mm, A4[1] - 9.5 * mm)
        else:
            canvas.setFillColor(colors.HexColor(NAVY))
            canvas.rect(0, A4[1] - 18 * mm, A4[0], 18 * mm, fill=1, stroke=0)
            canvas.setFillColor(colors.white)
            canvas.setFont("Helvetica-Bold", 11)
            canvas.drawString(14 * mm, A4[1] - 11 * mm, "VMI · Portfolio Reporting")
            canvas.setFillColor(colors.HexColor(GREY))
            canvas.setFont("Helvetica", 7)
        canvas.drawString(14 * mm, 7 * mm, "Paper portfolios · for information only · not investment advice")
        canvas.drawRightString(A4[0] - 14 * mm, 7 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=13 * mm,
                            title=f"VMI Portfolio Performance Report {when:%Y-%m-%d %H:%M}", author="VMI automated reporting")
    # A combined CAGR mixes portfolios that started years apart, so the total shows the dollar gain instead
    t = d["total"] = dict(d["total"], cagr=None)
    ports = d["ports"]
    comb = combined(d)
    stats = {p["name"]: risk_stats(p) for p in ports}
    for p in ports:  # short app history: use the one-year look-back of today's holdings for volatility and drawdown
        st, e = stats[p["name"]], (ex["port"].get(p["name"]) if ex else None)
        lk = (e or {}).get("look") and e["look"]["stats"].get("port")
        st["risk_src"] = "app"
        if lk and (st["vol"] is None or st["obs"] < 60):
            st.update(vol=lk["vol"], mdd=lk["mdd"], risk_src="1y")
    grades = {p["name"]: grade(p, stats[p["name"]], ex) for p in ports}
    order = ["OlderGrowth", "OlderDef", "Growth", "Defensive"]
    ports = sorted(ports, key=lambda p: order.index(p["name"]) if p["name"] in order else len(order))
    pcol = {p["name"]: pcolor(i) for i, p in enumerate(ports)}
    has_mkt = bool(ex and ex["macro"])
    # (title, has a per-portfolio breakdown)
    sections = [("Summary", True)] + ([("Market conditions", False)] if has_mkt else []) + \
               [("Performance vs SPY and QQQ" if ex else "Performance", True), ("Today's attribution", True), ("Risk and exposure", True)] + \
               ([("Income", True), ("Technical watchlist", True)] if ex else []) + \
               [("Holdings", True), ("Orders and buy levels", True), ("Methodology and notes", False)]
    num = {name: i + 1 for i, (name, _) in enumerate(sections)}
    sec_title = {k: k for k in num}
    perf = "Performance vs SPY and QQQ" if ex else "Performance"

    def H(name, level=1):
        return _h(f"{num[name]}. {name}" if level == 1 else name, level)

    def SUB(sec, i, name=None):
        """Numbered subheading: x.0 All portfolios, then x.1, x.2 ... one per portfolio in its own colour."""
        label = name or "All portfolios, side by side"
        c = pcol.get(name, NAVY)
        st = ParagraphStyle("sub", parent=S["Heading3"], fontSize=12, spaceBefore=7, spaceAfter=2, textColor=colors.HexColor(c),
                            keepWithNext=1)
        bar = Table([[""]], colWidths=[182 * mm], rowHeights=[0.8])
        bar.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(c))]))
        bar.keepWithNext = True
        gap = Spacer(1, 2 * mm)
        gap.keepWithNext = True
        return [CondPageBreak(50 * mm), Paragraph(f"{num[sec]}.{i} {label}", st), bar, gap]

    def color_names(tbl, first_row=1):
        tbl.setStyle(TableStyle([("TEXTCOLOR", (0, first_row + i), (0, first_row + i), colors.HexColor(pcol[p["name"]]))
                                 for i, p in enumerate(ports)] + [("FONT", (0, first_row), (0, first_row + len(ports) - 1), "Helvetica-Bold", 7.5)]))
        return tbl

    def bench(p, k):
        return (ex["port"][p["name"]]["bench"].get(k) if ex else None)

    # Cover
    cover_title = ParagraphStyle("ct", parent=H1, fontSize=26, leading=30, textColor=colors.HexColor(NAVY), alignment=0)
    story = [Spacer(1, 12 * mm), Paragraph("Portfolio Performance Report", cover_title), Spacer(1, 3 * mm),
             Paragraph(f'<font size="12">{when:%A %-d %B %Y} · {when:%-I:%M %p} Bangkok time · {d["label"].capitalize()}</font>', BODY),
             Spacer(1, 5 * mm),
             Paragraph("<b>The portfolios side by side</b>", BODY), Spacer(1, 1 * mm)]
    story += compare_table(ports, pcol, d.get("bench_ytd")) + [Spacer(1, 1 * mm), Paragraph(asof_line(d, when), SMALL)]
    meta = [["Report reference", ref], ["Portfolios covered", ", ".join(p["name"] for p in ports)],
            ["Reporting session", d["label"].capitalize()], ["Benchmarks", "SPY (S&P 500), QQQ (Nasdaq 100)"],
            ["Price source", "Yahoo Finance public quotes"], ["Prepared by", "VMI automated reporting (rule-based, no manual input)"]]
    mt = Table(meta, colWidths=[45 * mm, 125 * mm])
    mt.setStyle(TableStyle([("FONT", (0, 0), (0, -1), "Helvetica-Bold", 9), ("FONT", (1, 0), (1, -1), "Helvetica", 9),
                            ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#d0d7de")),
                            ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]))
    story += [Spacer(1, 4 * mm), mt, Spacer(1, 5 * mm), Paragraph("<b>Contents</b>", BODY)]
    toc_sub = ParagraphStyle("tocs", parent=SMALL, leftIndent=12, fontSize=7.5, leading=9)
    toc_main = ParagraphStyle("tocm", parent=BODY, fontSize=9, leading=11.5)
    for name, split in sections:
        story.append(Paragraph(f"<b>{num[name]}. {name}</b>", toc_main))
        if split:
            subs = [f"{num[name]}.0 Side by side"] + [f'<font color="{pcol[p["name"]]}">{num[name]}.{i + 1} {p["name"]}</font>'
                                                         for i, p in enumerate(ports)]
            story.append(Paragraph(" · ".join(subs), toc_sub))
    story += [PageBreak()]

    # 1. Summary
    sec = "Summary"
    story += H(sec) + SUB(sec, 0)
    story += compare_table(ports, pcol, d.get("bench_ytd")) + [Paragraph(asof_line(d, when), SMALL), 
              Spacer(1, 3 * mm),
              Paragraph(executive_summary(d, comb), BODY), Spacer(1, 2 * mm), Paragraph(overview_comment(d), BODY)]
    if ex and ex.get("spy"):
        story += [Spacer(1, 2 * mm), Paragraph(f"Market backdrop: {market_comment(ex)}", BODY)]
    try:
        story += [Spacer(1, 2 * mm), overview_chart(ports, ex)]
    except Exception as exc:  # a chart must never stop the report
        print("overview chart skipped:", exc)
    story += H("Report card", 2)
    gdata = [["Portfolio", "Grade", "Score", "Since start", "vs SPY", "Max drawdown", "Effective N"]]
    for p in ports:
        st, (g, sc) = stats[p["name"]], grades[p["name"]]
        b = bench(p, "SPY")
        gdata.append([p["name"], g, str(sc), _color_pct(p["total_pct"]),
                      _color_pct(p["total_pct"] - b["total"]) if b and p["total_pct"] is not None else "n/a",
                      f"{st['mdd']:.1f}%" if st["mdd"] is not None else "n/a", f"{st['eff_n']:.1f}" if st["eff_n"] else "n/a"])
    story += [color_names(_table(gdata, [34, 16, 16, 26, 24, 28, 24], num_cols=range(1, 7))),
              Paragraph("Grades combine return against the S&P 500, drawdown, diversification, the share of winning positions and the cash level. "
                        "See the methodology section.", SMALL)]
    for i, p in enumerate(ports):
        story += SUB(sec, i + 1, p["name"]) + [portfolio_card(p, stats[p["name"]], grades[p["name"]], ex, pcol[p["name"]]),
                                               Paragraph(portfolio_comment(p), BODY)]

    # 2. Market conditions (one market for all portfolios)
    if has_mkt:
        story += [PageBreak()] + H("Market conditions")
        story += [Paragraph(market_comment(ex), BODY), Spacer(1, 3 * mm)]
        mdata = [["Market", "Ticker", "Last", "Day", "1 month", "Year to date", "Trend"]]
        for m in ex["macro"]:
            last = f"{m['last']:,.2f}" + ("%" if m["sym"] == "^TNX" else "")
            mdata.append([m["name"], m["sym"], last, _color_pct(m["day"]), _color_pct(m["r1m"]), _color_pct(m["ytd"]),
                          "above 200-day" if m["above200"] else "below 200-day" if m["above200"] is not None else "n/a"])
        story += [_table(mdata, [36, 22, 24, 18, 20, 24, 28], num_cols=range(2, 6)), Spacer(1, 3 * mm)]
        sc_ = sector_chart(ex["sectors"])
        if sc_:
            story.append(sc_)
        if ex["sectors"]:
            sdata = [["Sector", "ETF", "Day", "1 month", "Year to date"]] + [
                [x["name"], x["sym"], _color_pct(x["day"]), _color_pct(x["r1m"]), _color_pct(x["ytd"])]
                for x in sorted(ex["sectors"], key=lambda x: -(x["ytd"] or -999))]
            story += [Spacer(1, 2 * mm), _table(sdata, [40, 20, 22, 22, 26], num_cols=(2, 3, 4))]

    # 3. Performance vs SPY and QQQ
    sec = perf
    story += [PageBreak()] + H(sec) + SUB(sec, 0)
    summary = [["Portfolio", "Value", "Cash", "Today", "Today $", "Since start", "CAGR", "Since"]]
    for p in ports:
        summary.append([p["name"], money(p["eq"]), money(p["cash"]), _color_pct(p["day_pct"]), signed(p["dday"]),
                        _color_pct(p["total_pct"]), _color_pct(p.get("cagr")), f"{p['start']:%b %Y}" if p.get("start") else ""])
    tbl = color_names(_table(summary, [32, 25, 20, 17, 21, 21, 17, 18], num_cols=range(1, 8)))
    story += [tbl]
    if ex:
        bdata = [["Portfolio", "Since start", "SPY same period", "QQQ same period", "vs SPY", "vs QQQ", "CAGR", "SPY CAGR"]]
        for p in ports:
            spy, qqq = bench(p, "SPY"), bench(p, "QQQ")
            ok = p["total_pct"] is not None
            bdata.append([p["name"], _color_pct(p["total_pct"]), _color_pct(spy["total"]) if spy else "n/a",
                          _color_pct(qqq["total"]) if qqq else "n/a",
                          _color_pct(p["total_pct"] - spy["total"]) if spy and ok else "n/a",
                          _color_pct(p["total_pct"] - qqq["total"]) if qqq and ok else "n/a",
                          _color_pct(p["cagr"]), _color_pct(spy["cagr"]) if spy else "n/a"])
        story += H("Against the benchmarks since each portfolio started", 2) + [
            color_names(_table(bdata, [28, 21, 24, 24, 19, 19, 17, 20], num_cols=range(1, 8)))]
        pdata = [["Portfolio", "1 month", "3 months", "Year to date", "1 year"]]
        for p in ports:
            e = ex["port"][p["name"]]
            pdata.append([p["name"]] + [_color_pct(e[k]) for k in ("r1m", "r3m", "ytd", "r1y")])
        from report_extras import _ret, _ytd
        for name, key in (("SPY (benchmark)", "spy_series"), ("QQQ (benchmark)", "qqq_series")):
            s_ = ex.get(key)
            if s_:
                pdata.append([name, _color_pct(_ret(s_, 30)), _color_pct(_ret(s_, 91)), _color_pct(_ytd(s_)), _color_pct(_ret(s_, 365))])
        story += H("Returns of current holdings by period", 2) + [
            color_names(_table(pdata, [44, 26, 26, 26, 26], num_cols=range(1, 5))),
            Paragraph("Weighted price returns of the stocks each portfolio holds today, so they show how the current line-up has behaved, "
                      "not the portfolio's own history.", SMALL)]
        ldata = [["Portfolio", "1y return", "Volatility", "Sharpe", "Max drawdown"]]
        rf = ex["rf"] * 100
        done_bench = False
        for p in ports:
            look = ex["port"][p["name"]]["look"]
            if not look:
                continue
            for key, label in [("port", p["name"])] + ([] if done_bench else [("spy", "SPY"), ("qqq", "QQQ")]):
                st = look["stats"].get(key)
                if st:
                    ldata.append([label, _color_pct(st["ret"]), f"{st['vol']:.1f}%",
                                  f"{(st['ann'] - rf) / st['vol']:.2f}" if st["vol"] else "n/a", f"{st['mdd']:.1f}%"])
            done_bench = True
        if len(ldata) > 1:
            lt = _table(ldata, [40, 26, 26, 22, 28], num_cols=range(1, 5))
            lt.setStyle(TableStyle([("TEXTCOLOR", (0, r), (0, r), colors.HexColor(pcol[row[0]])) for r, row in enumerate(ldata) if row[0] in pcol]))
            story += H("One-year look-back of today's holdings", 2) + [
                lt, Paragraph("What each portfolio would have done over the past year if it had held today's positions and cash throughout. "
                              f"Sharpe uses the 10-year Treasury yield ({rf:.2f}%) as the risk-free rate.", SMALL)]
    for i, p in enumerate(ports):
        e = ex["port"][p["name"]] if ex else None
        spy, qqq = bench(p, "SPY"), bench(p, "QQQ")
        vs = lambda b: pts(p["total_pct"] - b["total"]) if b and p["total_pct"] is not None else "n/a"
        started = f"Since {p['start']:%b %Y}, %" if p.get("start") else "Since start, %"
        story += SUB(sec, i + 1, p["name"]) + [
            _kpis([("Value, $", money(p["eq"])), ("Today, %", pct_small(p["day_pct"])), (started, pct(p["total_pct"])),
                   ("CAGR, % a year", pct(p["cagr"])), ("vs SPY, same period", vs(spy)), ("vs QQQ, same period", vs(qqq))]),
            Spacer(1, 2 * mm)]
        bc = bench_comment(p, ex)
        if bc:
            story += [Paragraph(bc, BODY), Spacer(1, 1.5 * mm)]
        if e and e["n"]:
            story += [Paragraph(f"{e['above200']} of {e['n']} stocks trade above their 200-day average. The current line-up returned "
                                f"{_fmt(e['r1m'])} over a month and {_fmt(e['ytd'])} this year.", BODY), Spacer(1, 1.5 * mm)]
        charts = []
        if e and e["look"]:
            charts.append(lookback_chart(e["look"], f"{p['name']}: today's holdings vs SPY and QQQ, past year (indexed to 100)"))
        hist = history_chart([p], [pcol[p["name"]]])
        if hist:
            charts.append(hist)
        story += [KeepTogether(charts)] if charts else []

    # 4. Today's attribution
    sec = "Today's attribution"
    story += [PageBreak()] + H(sec) + SUB(sec, 0)
    story.append(Paragraph("Today's change for each portfolio, with the stock that added the most and the one that took away "
                           "the most in that portfolio.", BODY))
    adat = [["Portfolio", "Today, $", "Today, %", "Best stock", "Added, $", "Worst stock", "Took away, $"]]
    for p in ports:
        rows = sorted([r for r in p["rows"] if r["how"] == "live" and r["dday"]], key=lambda r: r["dday"])
        up = rows[-1] if rows and rows[-1]["dday"] > 0 else None
        dn = rows[0] if rows and rows[0]["dday"] < 0 else None
        adat.append([p["name"], signed(p["dday"]), _color_pct(p["day_pct"]), up["sym"] if up else "none",
                     signed(up["dday"]) if up else "", dn["sym"] if dn else "none", signed(dn["dday"]) if dn else ""])
    story += [Spacer(1, 2 * mm), color_names(_table(adat, [32, 24, 20, 24, 24, 24, 26], num_cols=(1, 2, 4, 6)))]
    for chart in (movers_chart(d["movers"]), heatmap_chart(comb)):
        if chart:
            story += [Spacer(1, 3 * mm), chart]
    for i, p in enumerate(ports):
        rows = sorted([r for r in p["rows"] if r["how"] == "live" and r["dday"]], key=lambda r: r["dday"])
        up, down = [r for r in rows[::-1] if r["dday"] > 0][:5], [r for r in rows if r["dday"] < 0][:5]
        story += SUB(sec, i + 1, p["name"])
        dp = p["day_pct"] or 0
        story.append(Paragraph(f"{p['name']} {'gained' if p['dday'] > 0 else 'lost' if p['dday'] < 0 else 'was flat at'} "
                               f"{money(abs(p['dday'])) if p['dday'] else '$0'} today ({pct(dp)}). "
                               + (f"{up[0]['sym']} added the most ({signed(up[0]['dday'])}). " if up else "")
                               + (f"{down[0]['sym']} took away the most ({signed(down[0]['dday'])})." if down else ""), BODY))
        if up or down:
            adata = [["Contributors", "$", "%", "Detractors", "$", "%"]]
            for k in range(max(len(up), len(down))):
                u = up[k] if k < len(up) else None
                w = down[k] if k < len(down) else None
                adata.append([u["sym"] if u else "", signed(u["dday"]) if u else "", _color_pct(u["day"]) if u else "",
                              w["sym"] if w else "", signed(w["dday"]) if w else "", _color_pct(w["day"]) if w else ""])
            story += [Spacer(1, 1.5 * mm), _table(adata, [30, 30, 25, 30, 30, 25], num_cols=(1, 2, 4, 5))]

    # 5. Risk and exposure
    sec = "Risk and exposure"
    story += [PageBreak()] + H(sec) + SUB(sec, 0)
    rdata = [["Portfolio", "Positions", "In gain", "Top 5", "Eff. N", "Cash %", "Beta", "Vol.", "Max DD"]]
    for p in ports:
        st = stats[p["name"]]
        beta = ex["port"][p["name"]]["beta"] if ex else None
        rdata.append([p["name"], str(st["n"]), f"{st['winners']}/{st['n']}", f"{st['top5']:.1f}%",
                      f"{st['eff_n']:.1f}" if st["eff_n"] else "n/a", f"{st['cash_pct']:.1f}%",
                      f"{beta:.2f}" if beta is not None else "n/a",
                      f"{st['vol']:.1f}%" if st["vol"] is not None else "n/a", f"{st['mdd']:.1f}%" if st["mdd"] is not None else "n/a"])
    story += [color_names(_table(rdata, [30, 18, 17, 18, 16, 17, 16, 18, 20], num_cols=range(1, 9)))]
    if any(stats[p["name"]].get("risk_src") == "1y" for p in ports):
        story.append(Paragraph("Volatility and max drawdown use today's holdings over the past year, because the app's own "
                               "history is still short.", SMALL))
    stress = {}
    if ex:
        sdata = [["Portfolio", "Beta", "Market -5%", "Market -10%", "Market -20%", "Market +10%"]]
        for p in ports:
            beta = ex["port"][p["name"]]["beta"]
            stk = sum(r["mv"] for r in p["rows"] if r["stk"])
            if beta is None:
                continue
            stress[p["name"]] = [m * beta * stk for m in (-0.05, -0.10, -0.20, 0.10)]
            sdata.append([p["name"], f"{beta:.2f}"] + [signed(v) for v in stress[p["name"]]])
        if len(sdata) > 1:
            st_t = _table(sdata, [34, 18, 28, 28, 28, 28], num_cols=range(1, 6))
            st_t.setStyle(TableStyle([("TEXTCOLOR", (0, r), (0, r), colors.HexColor(pcol[row[0]])) for r, row in enumerate(sdata) if row[0] in pcol]))
            story += H("Stress test", 2) + [st_t, Paragraph("Estimated change in value if the S&P 500 moved by the amount shown, "
                                                           "using each stock's one-year beta.", SMALL)]
        if ex.get("corr"):
            top, m = ex["corr"]
            story += [Spacer(1, 3 * mm), corr_chart(top, m),
                      Paragraph("Pairs near 1 move together and add little diversification; pairs near 0 or below offset each other.", SMALL)]
    overlap = [a for a in comb if len(a["ports"]) >= 2]
    if overlap:
        story += [CondPageBreak(45 * mm)] + H("Shared holdings", 2)
        story += [Paragraph("Stocks held in two or more portfolios, with their share of each portfolio's value.", SMALL),
                  weights_table(overlap[:15], ports)]
    for i, p in enumerate(ports):
        st = stats[p["name"]]
        beta = ex["port"][p["name"]]["beta"] if ex else None
        story += SUB(sec, i + 1, p["name"]) + [
            _kpis([("Effective holdings", f"{st['eff_n']:.1f}" if st["eff_n"] else "n/a"), ("Top 5 weight", f"{st['top5']:.0f}%"),
                   ("Beta vs S&P 500", f"{beta:.2f}" if beta is not None else "n/a"),
                   ("Volatility, % a year", f"{st['vol']:.1f}%" if st["vol"] is not None else "n/a"),
                   ("Max drawdown", f"{st['mdd']:.1f}%" if st["mdd"] is not None else "n/a"),
                   ("If S&P 500 falls 10%", signed(stress[p["name"]][1]) if p["name"] in stress else "n/a")]), Spacer(1, 2 * mm)]
        txt = (f"{p['name']} is {_hhi_word(st['eff_n'])}: its {st['n']} positions behave like about "
               f"{st['eff_n']:.0f} equal-sized holdings, and the five largest make up {st['top5']:.0f}% of value. " if st["eff_n"] else
               f"{p['name']} holds no positions. ")
        basis = " based on today's holdings over the past year" if st.get("risk_src") == "1y" else ""
        txt += f"Volatility is {_vol_word(st['vol'])}{basis}. "
        if st["mdd"] is not None:
            txt += (f"Over that year the deepest fall from a high would have been {abs(st['mdd']):.1f}%. " if basis else
                    f"The deepest fall from a recorded high is {abs(st['mdd']):.1f}%. ")
        story.append(Paragraph(txt + _concentration(p), BODY))

    # 6. Income
    if ex:
        sec = "Income"
        story += [PageBreak()] + H(sec) + SUB(sec, 0)
        idata = [["Portfolio", "Yield on value", "Est. annual dividends", "Per month"]]
        for p in ports:
            e = ex["port"][p["name"]]
            idata.append([p["name"], f"{e['yld']:.2f}%", money(e["income"]), money(e["income"] / 12)])
        it = color_names(_table(idata, [40, 30, 40, 30], num_cols=(1, 2, 3)))
        story += [Paragraph("Expected dividends for each portfolio at today's holdings, based on what each stock paid over the past "
                            "twelve months. Each portfolio collects its own dividends.", BODY), Spacer(1, 2 * mm), it]
        payers = sorted([(a["sym"], ex["pos"][a["sym"]]["yld"], a["ports"]) for a in comb
                         if a["sym"] in ex["pos"] and ex["pos"][a["sym"]]["yld"] > 0], key=lambda x: -x[1])[:10]
        if payers:
            story += H("Highest-yielding stocks held", 2) + [
                _table([["Stock", "Yield", "Held in"]] + [[s_, f"{y:.2f}%", ", ".join(ps)] for s_, y, ps in payers], [25, 22, 120], num_cols=(1,))]
        for i, p in enumerate(ports):
            e = ex["port"][p["name"]]
            pp = sorted([(r["sym"], ex["pos"][r["sym"]]["yld"], r["mv"] * ex["pos"][r["sym"]]["yld"] / 100) for r in p["rows"]
                         if r["stk"] and r["sym"] in ex["pos"] and ex["pos"][r["sym"]]["yld"] > 0], key=lambda x: -x[2])
            story += SUB(sec, i + 1, p["name"]) + [Paragraph(
                f"{p['name']} yields {e['yld']:.2f}% on its value, about {money(e['income'])} a year or {money(e['income'] / 12)} a month. "
                + (f"Since it started, its stocks have paid about {money(p['divs'])} in dividends, which adds "
                   f"{(p['tr_cagr'] or 0) - (p['cagr'] or 0):.1f} points a year to its CAGR. "
                   if p.get("divs") and p.get("tr_cagr") is not None and p.get("cagr") is not None else "")
                + (f"{len(pp)} of its holdings pay a dividend; the largest payer is {pp[0][0]} ({money(pp[0][2])} a year)." if pp
                   else "None of its holdings paid a dividend in the past year."), BODY)]
            if pp:
                story += [Spacer(1, 1.5 * mm), _table([["Stock", "Yield", "Est. annual income"]] +
                                                      [[s_, f"{y:.2f}%", money(v)] for s_, y, v in pp[:5]], [30, 30, 40], num_cols=(1, 2))]

    # 7. Technical watchlist
    if ex:
        sec = "Technical watchlist"
        story += [PageBreak()] + H(sec) + SUB(sec, 0)
        rows = tech_rows(ex, comb)
        story.append(Paragraph("Holdings showing a notable technical signal: near a 52-week extreme, an RSI reading above 70 or below 30, "
                               "trading below the 200-day average, or in a confirmed uptrend.", BODY))
        if rows:
            cnt = {}
            for r in rows:
                for f in r[4].split(", "):
                    cnt[f] = cnt.get(f, 0) + 1
            story += [Spacer(1, 2 * mm), _table([["Signal", "Stocks"]] + [[k, str(v)] for k, v in sorted(cnt.items(), key=lambda x: -x[1])],
                                                [60, 25], num_cols=(1,))]
        else:
            story.append(Paragraph("No holding shows a notable technical signal.", BODY))
        for i, p in enumerate(ports):
            seen, held = set(), []
            for r in p["rows"]:
                if r["stk"] and r["sym"] not in seen:
                    seen.add(r["sym"]); held.append(r)
            prow = tech_rows(ex, held)
            story += SUB(sec, i + 1, p["name"])
            story.append(_table([["Stock", "Price", "RSI", "52-wk range", "Signals"]] + prow, [18, 24, 14, 22, 104], num_cols=(1, 2, 3))
                         if prow else Paragraph("No holding shows a notable technical signal.", BODY))

    # 8. Holdings
    sec = "Holdings"
    story += [PageBreak()] + H(sec) + SUB(sec, 0)
    story.append(Paragraph("Every stock held, with its share of each portfolio's value. A dash means that portfolio does not hold it. "
                           "Stocks held in more portfolios come first.", BODY))
    story += [Spacer(1, 2 * mm), weights_table(comb, ports, price=True)]
    for i, p in enumerate(ports):
        st = stats[p["name"]]
        story += [PageBreak()] + SUB(sec, i + 1, p["name"])
        story += [_kpis([("Value, $", money(p["eq"])), ("Cash, $", money(p["cash"])), ("Open positions", str(st["n"])),
                         ("Unrealised P/L, $", signed(st["unreal"])), ("Realised P/L, $", signed(st["realized"]))]), Spacer(1, 2 * mm)]
        a_, b_ = allocation_chart(p), pnl_chart(p)
        if a_ or b_:
            story.append(Table([[a_ or "", b_ or ""]], colWidths=[91 * mm, 91 * mm]))
        if p["rows"]:
            story += H("Positions", 2) + [positions_table(p)]
            el = ext_line(p, d.get("bench_ext"))
            if el:
                story += [Spacer(1, 1.5 * mm), Paragraph(el, BODY)]
            vl = valuation_line(p)
            if vl:
                story += [Spacer(1, 1.5 * mm), Paragraph(vl, BODY)]
            if ex:
                adata = [["Stock", "1 month", "YTD", "1 year", "52-wk range", "vs 200-day", "RSI", "Beta", "Yield"]]
                for r in p["rows"]:
                    x = ex["pos"].get(r["sym"]) if r["stk"] else None
                    if not x:
                        continue
                    last = x["series"]["close"][-1]
                    adata.append([r["sym"], _color_pct(x["r1m"]), _color_pct(x["ytd"]), _color_pct(x["r1y"]),
                                  f"{x['range_pos']:.0f}%" if x["range_pos"] is not None else "n/a",
                                  _color_pct((last / x["dma200"] - 1) * 100) if x["dma200"] else "n/a",
                                  f"{x['rsi']:.0f}" if x["rsi"] is not None else "n/a",
                                  f"{x['beta']:.2f}" if x["beta"] is not None else "n/a", f"{x['yld']:.2f}%"])
                if len(adata) > 1:
                    story += [CondPageBreak(30 * mm)] + H("Position analytics", 2) + [
                        _table(adata, [20, 20, 20, 20, 22, 22, 14, 16, 18], num_cols=range(1, 9))]
        else:
            story.append(Paragraph("No open positions.", BODY))

    # 9. Orders and buy levels
    sec = "Orders and buy levels"
    story += [PageBreak()] + H(sec) + SUB(sec, 0)
    since_txt = f"{d['since'].astimezone(BKK):%-d %B, %-I:%M %p}"
    story += H("Orders filled since the last update", 2)
    if d["trades"]:
        story.append(_table([["Portfolio", "Side", "Qty", "Position", "Price"]] +
                            [[o["port"], o["side"], f"{o['qty']:g}", o["key"], f"${o['price']:,.2f}"] for o in d["trades"]],
                            [34, 16, 18, 70, 26], num_cols=(2, 4)))
    else:
        story.append(Paragraph(f"No orders were filled since {since_txt}.", BODY))
    story += H("Buy levels reached", 2)
    if d["hits"]:
        story.append(Paragraph("These tickers trade at or below one or more active buy levels in the app's plans.", BODY))
        story.append(_table([["Ticker", "Price", "Levels at or above price", "Portfolios"]] +
                            [[s_, f"${h['price']:,.2f}", ", ".join(f"{l:g}" for l in sorted(h["levels"], reverse=True)), ", ".join(h["in"])]
                             for s_, h in sorted(d["hits"].items())], [20, 24, 50, 88], num_cols=(1,)))
    else:
        story.append(Paragraph("No active buy level has been reached.", BODY))
    for i, p in enumerate(ports):
        tr = [o for o in d["trades"] if o["port"] == p["name"]]
        hits = sorted((s_, h) for s_, h in d["hits"].items() if p["name"] in h["in"])
        story += SUB(sec, i + 1, p["name"])
        story.append(Paragraph((f"{len(tr)} order{'s' if len(tr) != 1 else ''} filled since {since_txt}: "
                                + "; ".join(f"{o['side']} {o['qty']:g} {o['key']} at ${o['price']:,.2f}" for o in tr) + ". ")
                               if tr else f"No orders filled since {since_txt}. ", BODY))
        story.append(Paragraph(("Buy levels reached on " + ", ".join(f"{s_} (${h['price']:,.2f})" for s_, h in hits) + ".")
                               if hits else "No buy levels reached.", BODY))


    # Methodology
    story += [PageBreak()] + H("Methodology and notes")
    method = [
        "<b>Value</b> is cash plus every open position at its latest price. Stocks use Yahoo Finance public quotes; "
        + ("in the pre-market session these are extended-hours prices, compared with the last regular close. " if d["mode"] == "pre" else
           "during market hours these are current prices; otherwise the last close. "),
        "<b>Options</b> are valued at the last price the VMI app saved, or at cost where none exists.",
        "<b>Since start</b> compares value with the money paid in (starting cash plus deposits). <b>CAGR</b> annualises that from the "
        "portfolio's first trade; it is hidden for portfolios younger than three months. Benchmarks are measured over the same dates. "
        "<b>With dividends</b> adds the cash dividends each stock paid on its ex-dates while the portfolio held it (shares held come "
        "from the trades, scaled for splits), kept as cash and not reinvested. Benchmark figures are price-only.",
        "<b>Effective N</b> is the inverse of the Herfindahl index of position weights. <b>Volatility</b> and <b>max drawdown</b> in the "
        "risk table come from daily values the app recorded; deposits can distort them. <b>Beta</b> is each stock's one-year sensitivity "
        "to SPY, weighted by position. The <b>one-year look-back</b> holds today's weights and cash fixed over the past year.",
        f"<b>Concentration flags</b> trigger at {WARN:.0f}% and {ALERT:.0f}% of a portfolio. <b>Big moves</b> are day changes of "
        f"{BIG_MOVE:.0f}% or more. <b>RSI</b> is the 14-day relative strength index. <b>Dividend income</b> uses the last twelve months "
        "of payouts.",
        "<b>Grades</b> start at 50 points: up to ±20 for return against SPY since start, ±10 for drawdown, ±10 for diversification, "
        "±5 for the share of winning positions and ±5 for the cash level. A is 75 or more, B 60, C 45, D 30, E below.",
        "<b>Separate portfolios.</b> Each portfolio is run on its own, so the report compares them side by side and never adds "
        "their values, returns, income or risk together.",
        "<b>Commentary</b> is generated from fixed rules applied to these figures; no person or AI reviews it.",
        "These are paper portfolios kept in the VMI app. This report is for information only and is not investment advice.",
    ]
    if d["unpriced"]:
        method.append("No quote was available for " + ", ".join(sorted(d["unpriced"])) + "; those lines use the app price or cost.")
    if not ex:
        method.append("Market data for benchmarks and analytics was unavailable for this run, so those sections are left out.")
    story += [Paragraph(m, BODY) for m in method]
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return buf.getvalue()


# ------------------------------------------------------------------ bite-sized one-page report (az6)
def _left(t):
    t.hAlign = "LEFT"
    return t


def render_brief(d: dict) -> bytes:
    """One page: today's move per portfolio with SPY and QQQ, the biggest movers, and price vs intrinsic value."""
    buf = io.BytesIO()
    when = d["now"].astimezone(BKK)
    order = ["OlderGrowth", "OlderDef", "Growth", "Defensive"]
    ports = sorted(d["ports"], key=lambda p: order.index(p["name"]) if p["name"] in order else len(order))
    title = ParagraphStyle("t", parent=BODY, fontSize=14, leading=18, fontName="Helvetica-Bold", textColor=colors.HexColor(NAVY))
    head = ParagraphStyle("h", parent=BODY, fontSize=10.5, leading=14, fontName="Helvetica-Bold", spaceBefore=6)
    story = [Paragraph("VMI · Today in brief", title),
             Paragraph(f"{when:%a %-d %B %Y, %-I:%M %p} Bangkok · {d['label']}", SMALL), Spacer(1, 3 * mm)]
    # 1. Today's moves
    be = d.get("bench_ext") or {}
    kinds = [p.get("ext_kind") for p in ports if p.get("ext_kind")] + [v[0] for v in be.values() if v]
    rows = [["", "Today, %", "Today, $"] + ([f"{kinds[0].capitalize()}, %", f"{kinds[0].capitalize()}, $"] if kinds else [])]
    for p in ports:
        rows.append([p["name"].strip(), _color_pct(p["day_pct"]), signed(p["dday"])]
                    + ([_color_pct(p.get("ext_pct")) if p.get("ext_kind") else "-", signed(p["ext_dd"]) if p.get("ext_kind") else ""] if kinds else []))
    for b in ("SPY", "QQQ"):
        rows.append([b, _color_pct((d.get("bench_day") or {}).get(b)), ""]
                    + ([_color_pct(be[b][1]) if be.get(b) else "-", ""] if kinds else []))
    story += [Paragraph("Today's moves", head), _left(_table(rows, [40, 24, 26, 30, 30][:len(rows[0])], num_cols=range(1, len(rows[0]))))]
    if kinds:
        story.append(Paragraph(f"{kinds[0].capitalize()} columns use the latest extended-hours prices; the official values use regular-session prices.", SMALL))
    # 2. Biggest movers among the holdings
    mv = sorted(d["movers"].items(), key=lambda kv: -abs(kv[1][0]))[:8]
    if mv:
        held = {}
        for p in ports:
            for r in p["rows"]:
                if r["stk"]:
                    held.setdefault(r["sym"], []).append(p["name"].strip())
        exts = {r["sym"]: r for p in ports for r in p["rows"] if r.get("ext") is not None}
        rows = [["Stock", "Today, %", "Price"] + (["Pre/after-hours"] if exts else []) + ["Held in"]]
        for sym, (day, last) in mv:
            rows.append([sym, _color_pct(day), f"${last:,.2f}"] + ([_ext_cell(exts[sym]) if sym in exts else "-"] if exts else [])
                        + [", ".join(held.get(sym, []))])
        w = [22, 20, 24] + ([30] if exts else []) + [64 if exts else 70]
        story += [Paragraph("Biggest movers", head), _left(_table(rows, w, num_cols=range(1, 4 if exts else 3)))]
    # 3. Valuation of every holding, most undervalued first, one compact paragraph per portfolio
    story.append(Paragraph("Price vs intrinsic value", head))
    for p in ports:
        vals = p.get("vals") or []
        if not vals:
            continue
        mark = lambda v: f" ({v['src']})"
        under = ", ".join(f'<font color="{GREEN}">{v["sym"]}{mark(v)} {-v["val"]:.0f}%</font>' for v in vals if v["val"] < 0)
        over = ", ".join(f'<font color="{RED}">{v["sym"]}{mark(v)} {v["val"]:.0f}%</font>' for v in vals if v["val"] >= 0)
        txt = f"<b>{p['name'].strip()}</b>. " + (f"Under: {under}. " if under else "") + (f"Over: {over}." if over else "")
        story += [Paragraph(txt, ParagraphStyle("vb", parent=BODY, fontSize=8, leading=10.5)), Spacer(1, 1.5 * mm)]
    story.append(Paragraph("Under (green) means the price is below the stock's intrinsic value in the app, by that much; over (red) means above. "
                           "(position) means the portfolio holds it; (watchlist) means it's on the portfolio's watchlist but not held. "
                           "For information only, not investment advice.", SMALL))
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=12 * mm,
                            title=f"VMI Today in brief {when:%Y-%m-%d %H:%M}", author="VMI automated reporting")
    doc.build(story)
    return buf.getvalue()
