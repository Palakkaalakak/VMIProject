"""Visual PDF report for the phone update: charts, tables and rule-based commentary. No AI, no network.

render(d) takes the dict from phone_update.analyse() and returns PDF bytes.
"""
from __future__ import annotations

import io
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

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
    t, ports = d["total"], d["ports"]
    s = [f"Across {len(ports)} portfolios the combined value is {money(t['eq'])}, with {_tone(t['day_pct'])} "
         f"({signed(t['dday'])}). " + _total_line(t, "The total")]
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


def history_chart(ports):
    series = [(p["name"], p["history"] + [(None, p["eq"])]) for p in ports if len(p["history"]) >= 2]
    if not series:
        return None
    fig, ax = plt.subplots(figsize=(8, 3))
    for name, h in series:
        xs = [datetime.fromisoformat(dd) for dd, _ in h[:-1]]
        xs.append(datetime.now())
        ax.plot(xs, [v for _, v in h], lw=1.4, label=name)
    ax.set_title("Value over time", fontsize=9, loc="left")
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"${v/1000:,.0f}k"))
    ax.legend(fontsize=7, frameon=False)
    _style(ax)
    fig.autofmt_xdate()
    return _png(fig)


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


def positions_table(p):
    data = [["Position", "Qty", "Price", "Day", "Value", "P/L $", "P/L %", "Weight"]]
    for r in p["rows"]:
        price = f"${r['price']:,.2f}" + ("" if r["how"] == "live" else f" ({r['how']})")
        data.append([r["key"], f"{r['qty']:g}", price, _color_pct(r["day"]) if r["how"] == "live" else "-",
                     money(r["mv"]), signed(r["pnl"]), _color_pct(r["gain"]), f"{r['weight']:.1f}%"])
    return _table(data, [38, 16, 26, 15, 22, 20, 17, 16], num_cols=range(1, 8))


# ------------------------------------------------------------------ document
def render(d: dict) -> bytes:
    buf = io.BytesIO()
    when = d["now"].astimezone(BKK)
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
                            title=f"VMI report {when:%Y-%m-%d %H:%M}")
    t = d["total"]
    story = [Paragraph("VMI portfolio report", H1),
             Paragraph(f"{when:%A %-d %B %Y, %-I:%M %p} Bangkok · {d['label']}", SMALL), Spacer(1, 4 * mm)]
    summary = [["Portfolio", "Value", "Cash", "Today", "Today $", "Since start", "CAGR"]]
    for p in d["ports"] + [dict(t, name="Total", cash=sum(x["cash"] for x in d["ports"]))]:
        summary.append([p["name"], money(p["eq"]), money(p["cash"]), _color_pct(p["day_pct"]), signed(p["dday"]),
                        _color_pct(p["total_pct"]), _color_pct(p.get("cagr"))])
    tbl = _table(summary, [36, 26, 22, 18, 22, 22, 18], num_cols=range(1, 7))
    tbl.setStyle(TableStyle([("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 7.5),
                             ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.HexColor("#d0d7de"))]))
    story += [tbl, Spacer(1, 4 * mm), Paragraph("Overview", H2), Paragraph(overview_comment(d), BODY)]
    for chart in (history_chart(d["ports"]), movers_chart(d["movers"])):
        if chart:
            story += [Spacer(1, 3 * mm), chart]
    if d["trades"]:
        story += [Paragraph("Orders filled since last update", H2),
                  _table([["Portfolio", "Side", "Qty", "Position", "Price"]] +
                         [[o["port"], o["side"], f"{o['qty']:g}", o["key"], f"${o['price']:,.2f}"] for o in d["trades"]],
                         [34, 16, 18, 60, 26], num_cols=(2, 4))]
    if d["hits"]:
        story += [Paragraph("Buy levels reached", H2),
                  _table([["Ticker", "Price", "Levels at or above price", "Portfolios"]] +
                         [[s, f"${h['price']:,.2f}", ", ".join(f"{l:g}" for l in sorted(h["levels"], reverse=True)), ", ".join(h["in"])]
                          for s, h in sorted(d["hits"].items())], [20, 24, 50, 80], num_cols=(1,))]
    for p in d["ports"]:
        story += [PageBreak(), Paragraph(p["name"], H1),
                  Paragraph(f"{money(p['eq'])} · cash {money(p['cash'])} · today {pct(p['day_pct'])} ({signed(p['dday'])}) · "
                            f"since start {pct(p['total_pct'])}" + (f" ({pct(p['cagr'])} CAGR)" if p["cagr"] is not None else ""), SMALL),
                  Spacer(1, 2 * mm), Paragraph(portfolio_comment(p), BODY), Spacer(1, 3 * mm)]
        hist = history_chart([p])
        if hist:
            story.append(hist)
        a, b = allocation_chart(p), pnl_chart(p)
        if a or b:
            story.append(Table([[a or "", b or ""]], colWidths=[88 * mm, 88 * mm]))
        if p["rows"]:
            story += [Spacer(1, 2 * mm), positions_table(p)]
        else:
            story.append(Paragraph("No open positions.", BODY))
    notes = []
    if d["any_opt"]:
        notes.append("Options are valued at the last price the app saved, or at cost where none exists.")
    if d["unpriced"]:
        notes.append("No quote was available for " + ", ".join(sorted(d["unpriced"])) + "; those lines use the app price or cost.")
    notes.append("Prices from Yahoo's free feed. CAGR is annualised from each portfolio's start date and money paid in.")
    story += [Spacer(1, 4 * mm), KeepTogether([Paragraph(n, SMALL) for n in notes])]
    doc.build(story)
    return buf.getvalue()
