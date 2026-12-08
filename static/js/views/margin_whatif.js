// View-only margin what-if (IBKR Reg T). Reads only; nothing is traded or saved.
import { api } from "../api.js";
import { $, esc, fmt, loading } from "../ui.js";

const kpi = (label, value, cls = "") => `<div class="kpi"><span>${label}</span><b class="${cls}">${value}</b></div>`;
const pct = (x) => x == null ? "—" : fmt.pct(x, 1);
const table = (head, rows) => `<table class="compact"><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
const sold = (rows) => rows.map((s) => `${esc(s.symbol)} ${fmt.num(s.shares, 2)} @ ${fmt.money(s.price)}`).join(", ");
const blownBanner = (title) => `<p class="neg" style="font-size:1.4em"><b>ACCOUNT BLOWN${title}</b></p>`;

function show({ now: n, replay: r, unlevered: u, start, end, note, no_prices }) {
  const today = n.error ? `<p class="small neg">${esc(n.error)}</p>` : `
    ${n.capped ? `<p class="small neg">Capped at the ${fmt.num(n.max_leverage, 2)}x allowed by the initial requirement.</p>` : ""}
    <div class="kpis">${kpi("Leverage (max)", `${fmt.num(n.leverage, 2)}x (${fmt.num(n.max_leverage, 2)}x)`)}${kpi("Stock exposure", fmt.money(n.gross))}
      ${kpi("Borrowed", fmt.money(n.borrowed))}${kpi("Buying power left", fmt.money(n.buying_power))}
      ${kpi("Interest per day / year", `${fmt.money(n.interest_day)} / ${fmt.money(n.interest_year)}`)}${kpi("Excess liquidity", fmt.money(n.excess_liquidity))}
      ${kpi("Market drop to liquidation", n.liquidation_drop == null ? "none (no loan)" : pct(n.liquidation_drop), "neg")}</div>
    ${table(["Stock", "Price", "Shares", "Initial / maint.", "Liquidation price (all fall)", "Liquidation price (this one only)"],
      n.positions.map((p) => [esc(p.symbol), fmt.money(p.price), fmt.num(p.shares, 2), `${pct(p.initial)} / ${pct(p.maintenance)}`,
        p.price_all_fall == null ? "—" : fmt.money(p.price_all_fall), p.price_alone == null ? "—" : fmt.money(p.price_alone)]))}
    <h4>Stress test (every stock falls together)</h4>
    ${table(["Drop", "Equity", "Return", "Result", "Forced sales", "Debt owed"], n.stress.map((s) => [pct(-s.drop), fmt.money(s.equity), pct(s.return),
      s.blown ? `<b class="neg">ACCOUNT BLOWN</b>` : s.margin_call ? `<b class="neg">Forced liquidation ${fmt.money(s.sold_value)}</b>` : "OK",
      sold(s.sold) || "—", s.debt ? fmt.money(s.debt) : "—"]))}`;
  return `${today}
    <h4>Historical replay ${esc(start)} to ${esc(end)}</h4>
    ${r.blown ? blownBanner(` on ${esc(r.blown.date)}: equity ${fmt.money(r.blown.equity)}, debt still owed ${fmt.money(r.blown.debt)}`) : ""}
    ${table(["", "Return", "Max drawdown", "Ending equity"], [["Levered", pct(r.return), pct(r.max_drawdown), fmt.money(r.ending_equity)],
      ["Unlevered", pct(u.return), pct(u.max_drawdown), fmt.money(u.ending_equity)]])}
    <p class="small">Interest paid or accrued ${fmt.money(r.interest)} · forced liquidations ${r.liquidations.length} · buys cut by margin limits ${r.reduced_buys}</p>
    ${r.liquidations.length ? table(["Margin call date", "Trigger", "Sold", "Realised loss"],
      r.liquidations.map((e) => [esc(e.date), esc(e.when), sold(e.sold), fmt.money(e.loss)])) : ""}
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
      <button class="secondary">Run</button>
    </form>
    <p class="small muted">Today: stock exposure = leverage × equity in current weights. Replay: your trades at leverage × size over the history range above.
      IBKR's real requirement can be higher (volatile, concentrated, small-cap names) and differs by country of residence: check TWS and override.</p>
    <div data-out></div>`;
  const form = $("form", box), out = $("[data-out]", box);
  form.onsubmit = async (e) => {
    e.preventDefault();
    const f = form.elements, share = (x) => x === "" ? undefined : Number(x) / 100;
    out.innerHTML = loading("Replaying with margin…");
    try {
      out.innerHTML = show(await api.marginWhatIf(id, {
        leverage: f.leverage.value, initial: share(f.initial.value), maintenance: share(f.maintenance.value),
        overrides: f.overrides.value, plan: f.plan.value, benchmark: share(f.benchmark.value), flat: share(f.flat.value),
        start: document.querySelector('#pf-history [name="start"]')?.value, end: document.querySelector('#pf-history [name="end"]')?.value,
      }));
    } catch (err) { out.innerHTML = `<p class="small neg">${esc(err.message)}</p>`; }
  };
}
