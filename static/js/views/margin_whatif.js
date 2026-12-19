// View-only margin what-if (IBKR Reg T). Reads only; nothing is traded or saved.
import { api } from "../api.js";
import { $, esc, fmt, loading } from "../ui.js";
import { mountHistoryChart } from "../chart_view.js";

const kpi = (label, value, cls = "") => `<div class="kpi"><span>${label}</span><b class="${cls}">${value}</b></div>`;
const pct = (x) => x == null ? "—" : fmt.pct(x, 1);
const table = (head, rows) => `<table class="compact"><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
const sold = (rows) => rows.map((s) => `${esc(s.symbol)} ${fmt.num(s.shares, 2)} @ ${fmt.money(s.price)}`).join(", ");
const blownBanner = (title) => `<p class="neg" style="font-size:1.4em"><b>ACCOUNT BLOWN${title}</b></p>`;

const dead = (b) => `<b class="neg">ACCOUNT BLOWN IN SIM</b> <span class="small">${esc(b.date)}, debt owed ${fmt.money(b.debt)}</span>`;

function crashSection(c) {
  if (!c) return "";
  if (c.error) return `<h4>Past crashes</h4><p class="small neg">${esc(c.error)}</p>`;
  const outcome = (x) => x.blown ? dead(x.blown) : x.liquidations ? `<b class="neg">Liquidated ${x.liquidations}x</b>` : "No forced sale";
  const recover = (x) => x.blown ? "—" : x.recovery_days == null ? "not by SPY's recovery" : `${x.recovery_days} days`;
  const line = (name, x, u) => [name, pct(-x.fall), x.closest ? `${pct(x.closest.drop)} more fall` : "no loan", outcome(x),
    x.blown ? dead(x.blown) : fmt.money(x.end_value), fmt.money(u.end_value), recover(x)];
  const rows = c.rows.flatMap((r) => [
    line(`<b>${esc(r.name)}</b><br><span class="small">SPY ${pct(-r.spy_fall)}, ${esc(r.peak)} to ${esc(r.trough)}, ${r.recovered ? `recovered ${esc(r.recovered)}` : "not recovered"}</span>`, r.levered, r.unlevered),
    r.actual ? line(`<span class="small">same crash, your stocks' actual prices</span>`, r.actual.levered, r.actual.unlevered)
      : [`<span class="small muted">actual prices: no data then for ${esc(r.missing.join(", "))}</span>`, "", "", "", "", "", ""]]);
  return `<h4>Past crashes <span class="muted small">estimate for today's holdings at the chosen leverage</span></h4>
    <p class="small">Your stocks moved ${fmt.num(c.beta, 2)}x SPY on SPY's down days (downside beta; at least ${c.down_days} down days from the last 3 years)${c.assumed_beta_1.length ? `; assumed 1.0 for ${esc(c.assumed_beta_1.join(", "))}` : ""}.</p>
    <ul class="small"><li>SPY fall that triggers a forced sale today: <b>${c.spy_drop_to_sale == null ? "none estimated" : pct(c.spy_drop_to_sale)}</b></li>
      <li>Highest leverage with no forced sale in any crash below: <b>${c.safe_leverage_all == null ? "—" : `${fmt.num(c.safe_leverage_all, 2)}x`}</b></li>
      <li>Per crash: ${c.rows.map((r) => `${esc(r.name)} ${fmt.num(r.safe_leverage, 2)}x`).join(" · ")}</li></ul>
    ${table(["Crash", "Account fall", "Closest to a sale", "Result", "End value (margin)", "End value (no margin)", "Back to start"], rows)}
    <p class="small muted">Estimate only: past beta may not hold, and price gaps or IBKR raising house margin in a crash can make it worse. Values are at SPY's recovery date; interest uses today's rate. Not advice.</p>`;
}

function show({ crashes, now: n, replay: r, unlevered: u, curve, levels, start, end, note, no_prices }) {
  const count = r.liquidations.length;
  const verdict = r.blown ? blownBanner(` on ${esc(r.blown.date)}: equity ${fmt.money(r.blown.equity)}, debt still owed ${fmt.money(r.blown.debt)}`)
    : `<p class="${count ? "neg" : "pos"}" style="font-size:1.4em"><b>${count ? `LIQUIDATED ${count} time${count > 1 ? "s" : ""}, account survived` : "SURVIVED: never liquidated"}</b></p>`;
  const moves = curve.slice(1).map((p, i) => ({ day: p.day, move: curve[i].equity > 0 ? p.equity / curve[i].equity - 1 : 0 }));
  const worst = moves.reduce((a, b) => b.move < a.move ? b : a, { move: 0 });
  const deepest = curve.reduce((a, b) => b.drawdown > a.drawdown ? b : a);
  const moments = r.liquidations.map((e) => [e.date, `Forced sale (${e.when}), loss ${fmt.money(e.loss)}: ${sold(e.sold)}`]);
  if (r.blown) moments.push([r.blown.date, "Account blown: no more borrowing"]);
  if (worst.day) moments.push([worst.day, `Worst day: account value ${pct(worst.move)}`]);
  if (deepest.drawdown > 0) moments.push([deepest.day, `Deepest drawdown: ${pct(-deepest.drawdown)} from the peak`]);
  if (r.closest_call && !count) moments.push([r.closest_call.date, `Closest to a forced sale: a further ${pct(r.closest_call.drop)} fall would have triggered it`]);
  if (r.peak_borrowing.amount > 0) moments.push([r.peak_borrowing.date, `Most borrowed: ${fmt.money(r.peak_borrowing.amount)}`]);
  moments.sort((a, b) => a[0].localeCompare(b[0]));

  const today = n.error ? `<p class="small neg">${esc(n.error)}</p>` : `
    ${n.capped ? `<p class="small neg">Capped at the ${fmt.num(n.max_leverage, 2)}x allowed by the initial requirement.</p>` : ""}
    <div class="kpis">${kpi("Leverage (max)", `${fmt.num(n.leverage, 2)}x (${fmt.num(n.max_leverage, 2)}x)`)}${kpi("Stock exposure", fmt.money(n.gross))}
      ${kpi("Borrowed", fmt.money(n.borrowed))}${kpi("Buying power left", fmt.money(n.buying_power))}
      ${kpi("Interest per day / year", `${fmt.money(n.interest_day)} / ${fmt.money(n.interest_year)}`)}${kpi("Spare margin", fmt.money(n.excess_liquidity))}
      ${kpi("Fall that forces a sale", n.liquidation_drop == null ? "none (no loan)" : pct(n.liquidation_drop), "neg")}</div>
    ${table(["If every stock falls", "Account value", "Liquidated?", "Blown?", "Forced sales", "Debt owed"], n.stress.map((s) => [pct(-s.drop), fmt.money(s.equity),
      s.margin_call || s.blown ? `<b class="neg">Yes, ${fmt.money(s.sold_value)} sold</b>` : "No", s.blown ? `<b class="neg">YES</b>` : "No",
      sold(s.sold) || "—", s.debt ? fmt.money(s.debt) : "—"]))}
    ${table(["Stock", "Price", "Shares", "Initial / maint.", "Sale price if all fall", "Sale price if only this falls"],
      n.positions.map((p) => [esc(p.symbol), fmt.money(p.price), fmt.num(p.shares, 2), `${pct(p.initial)} / ${pct(p.maintenance)}`,
        p.price_all_fall == null ? "—" : fmt.money(p.price_all_fall), p.price_alone == null ? "—" : fmt.money(p.price_alone)]))}`;

  return `${verdict}<p class="small muted">${esc(start)} to ${esc(end)}</p>
    ${table(["", "Total return", "CAGR (per year)", "Max drawdown", "Final value"], [["With margin", r.blown ? dead(r.blown) : pct(r.return), r.blown ? dead(r.blown) : pct(r.cagr), pct(r.max_drawdown), fmt.money(r.ending_equity)],
      ["Without margin", pct(u.return), pct(u.cagr), pct(u.max_drawdown), fmt.money(u.ending_equity)]])}
    <p class="small">Interest ${fmt.money(r.interest)} · losses from forced sales ${fmt.money(r.liquidation_loss)} · buys cut by margin limits ${r.reduced_buys}${r.cagr == null && !r.blown ? " · CAGR needs at least one year" : ""}</p>
    <div data-margin-plot></div>
    <h4>Important moments</h4>${moments.length ? table(["Date", "What happened"], moments.map(([d, t]) => [esc(d), t])) : `<p class="small muted">None.</p>`}
    <h4>Other leverage levels over the same history</h4>
    ${table(["Leverage", "Blown?", "Forced sales", "Total return", "Max drawdown"], levels.map((l) => [`${l.leverage}x`,
      l.blown ? `<b class="neg">YES, ${esc(l.blown.date)}</b>` : "No", l.liquidations, l.blown ? dead(l.blown) : pct(l.return), pct(l.max_drawdown)]))}
    <h4>If the market fell from today</h4>${today}
    ${crashSection(crashes)}
    ${no_prices.length ? `<p class="small neg">No daily prices (trade price used, no breach checks): ${esc(no_prices.join(", "))}</p>` : ""}
    <p class="small muted">${esc(note)}</p>`;
}

export function mountMargin(box, id) {
  box.innerHTML = `<h3>Margin what-if <span class="muted small">IBKR Reg T, not Portfolio Margin · view only</span></h3>
    <form class="inline">
      <label>Leverage <input name="leverage" type="number" min="1" max="10" step="0.05" value="1.5"></label>
      <label>Initial % <input name="initial" type="number" min="1" max="100" value="50"></label>
      <label>Maintenance % <input name="maintenance" type="number" min="1" max="100" value="25"></label>
      <label>Per-stock maintenance % <input name="overrides" placeholder="TSLA=40, GME=100"></label>
      <label>Plan <select name="plan"><option value="pro">IBKR Pro</option><option value="lite">IBKR Lite</option></select></label>
      <label>USD benchmark % <input name="benchmark" type="number" step="0.01" value="3.89"></label>
      <label>Flat rate % (optional) <input name="flat" type="number" min="0" step="0.01"></label>
      <label>From <input name="start" type="date"></label>
      <label>Through <input name="end" type="date"></label>
      <button class="secondary">Run</button>
    </form>
    <p class="small muted">Today: stock exposure = leverage × equity in current weights. Replay: your trades at leverage × size over the dates chosen (blank = all history).
      IBKR's real requirement can be higher (volatile, concentrated, small-cap names) and differs by country of residence: check TWS and override.</p>
    <div data-out></div>`;
  const form = $("form", box), out = $("[data-out]", box);
  let request = 0;
  form.onsubmit = async (e) => {
    const version = ++request;
    e.preventDefault();
    const f = form.elements, share = (x) => x === "" ? undefined : Number(x) / 100;
    out.innerHTML = loading("Replaying with margin…");
    try {
      const result = await api.marginWhatIf(id, {
        leverage: f.leverage.value, initial: share(f.initial.value), maintenance: share(f.maintenance.value),
        overrides: f.overrides.value, plan: f.plan.value, benchmark: share(f.benchmark.value), flat: share(f.flat.value),
        start: f.start.value, end: f.end.value,
      });
      if (!out.isConnected || version !== request) return;
      out.innerHTML = show(result);
      const plot = $("[data-margin-plot]", out);
      try {
        const chart = await mountHistoryChart(plot, null, { title: "Margin replay" });
        if (!chart || version !== request) return;
        const marker = (time, text, color) => ({ time, text, color, position: "aboveBar", shape: "arrowDown" });
        const markers = result.replay.liquidations.map(({ date }) => marker(date, "Forced sale", "#fb923c"));
        if (result.replay.blown) markers.push(marker(result.replay.blown.date, "Account blown", "#f05b69"));
        chart.setData({ entries: [["With margin", "equity"], ["Without margin", "unlevered"]].map(([name, key]) => ({
          name, data: result.curve.map((p) => ({ time: p.day, value: p[key] })),
        })), markers, format: (v) => fmt.money(v), drawingKey: `${id}.margin.${result.start}.${result.end}.${f.leverage.value}` });
      } catch (err) { plot.textContent = err.message; }
    } catch (err) { if (version === request) out.innerHTML = `<p class="small neg">${esc(err.message)}</p>`; }
  };
}
