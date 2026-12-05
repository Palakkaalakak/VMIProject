// Paper portfolios: summaries, positions (marked to market), trade log, create / reset / delete.
import { api } from "../api.js";
import { $, esc, fmt, loading, run, table, toast, signClass, answerMarkdown, renameDialog, modal } from "../ui.js";
import { refreshPortfolios, state } from "../state.js";
import { pieChart, bindChartTips } from "../charts.js";
import { mountHistoryChart, stockChartColor } from "../chart_view.js";

let disposeHistory;
export function destroy() { disposeHistory?.(); disposeHistory = undefined; }

export async function render(root, params = {}) {
  root.innerHTML = loading("Loading portfolios…");
  await refreshPortfolios();
  const sel = params.id ? +params.id : state.portfolios[0]?.id;
  root.innerHTML = `
    <section class="card">
      <div class="tabs" id="pf-tabs">${state.portfolios.map((p) => `
        <a href="#/portfolios/${p.id}" class="tab ${p.id === sel ? "active" : ""}"><span data-pf-name="${p.id}">${esc(p.name)}</span>
          <span data-pf-badge="${p.id}" title="Loading unrealised return">…</span></a>`).join("")}
        <button id="pf-new" class="secondary">+ New</button></div>
    </section>
    <div id="pf-detail"></div>`;
  $("#pf-new", root).addEventListener("click", (e) => run(e.target, () => createPortfolio()));
  const tabs = $("#pf-tabs", root);
  if (sel) detail($("#pf-detail", root), sel).catch((error) => {
    paintBadge(tabs, { id: sel });
    const box = $("#pf-detail", root);
    if (tabs.isConnected && box) box.textContent = error.message;
  });
  if (state.portfolios.some((p) => p.id !== sel)) {
    api.portfolioTabValuations(sel).then((rows) => {
      if (!tabs.isConnected) return;
      rows.forEach((row) => paintBadge(tabs, row));
    }).catch(() => tabs.querySelectorAll("[data-pf-badge]").forEach((badge) => {
      if (+badge.dataset.pfBadge !== sel) paintBadge(tabs, { id: +badge.dataset.pfBadge });
    }));
  }
}

function paintBadge(tabs, p) {
  const badge = tabs?.querySelector(`[data-pf-badge="${p.id}"]`);
  if (!badge) return;
  const value = p.unrealized_return;
  badge.className = value == null ? "muted" : signClass(value);
  badge.textContent = value == null ? "—" : `${p.unpriced_positions ? "~" : ""}${fmt.pct(value, 2)}`;
  badge.title = "Unrealised P&L ÷ contributed capital (excludes realised gains and losses)" +
    (p.unpriced_positions ? ` · ${p.unpriced_positions} open position(s) missing prices` : value == null ? " · unavailable" : "");
}

async function createPortfolio() {
  const name = prompt("Portfolio name (e.g. Growth 2, Dividend)");
  if (!name) return;
  const style = (prompt("Style: growth | defensive | balanced", "balanced") || "balanced").toLowerCase();
  const cash = parseFloat(prompt("Starting cash", "100000") || "100000");
  const wls = await api.watchlists().catch(() => []);
  const wl = wls.length ? prompt(`Size positions from which watchlist? Type its number, or leave empty for a target count.\n${wls.map((w) => `${w.id}: ${w.name} (${w.count})`).join("\n")}`, "") : "";
  const auto = confirm("Fill tranche levels automatically (paper)?\nOK = auto-buy when a level is hit, Cancel = alert only. You can change this later in Plans.");
  const p = await api.createPortfolio({ name, style, cash, watchlist_id: wl ? +wl : null, auto_trade: auto });
  toast(`Created ${p.name}`, "ok");
  location.hash = `#/portfolios/${p.id}`;
}

async function detail(box, id) {
  destroy();
  box.innerHTML = loading("Marking positions to market…");
  const [p, trades, lists] = await Promise.all([api.portfolio(id), api.trades(id), api.watchlists().catch(() => [])]);
  if (!box.isConnected) return;
  paintBadge(box.parentElement.querySelector("#pf-tabs"), p);
  const wl = lists.find((w) => w.id === p.settings?.watchlist_id);   // the watchlist this portfolio is sized from
  box.innerHTML = `
    <section class="card">
      <div class="kpis">
        <div class="kpi"><span>Equity</span><b>${fmt.money(p.equity)}</b></div>
        <div class="kpi"><span>Cash</span><b>${fmt.money(p.cash)}</b></div>
        <div class="kpi"><span>Free cash</span><b>${fmt.money(p.free_cash)}</b></div>
        <div class="kpi"><span>CSP collateral</span><b>${fmt.money(p.reserved_cash)}</b></div>
        <div class="kpi"><span>Unrealised</span><b class="${signClass(p.unrealized_pnl)}">${fmt.money(p.unrealized_pnl)}</b></div>
        <div class="kpi"><span>Realised</span><b class="${signClass(p.realized_pnl)}">${fmt.money(p.realized_pnl)}</b></div>
        <div class="kpi"><span>External deposits</span><b>${fmt.money(p.external_deposits)}</b></div>
        <div class="kpi"><span>Investment P&amp;L</span><b>${fmt.money(p.investment_pnl)}</b></div>
        <div class="kpi"><span>Return on paid-in capital</span><b class="${signClass(p.total_return)}">${fmt.pct(p.total_return)}</b></div>
        <div class="kpi"><span>Full allocation</span><b>${fmt.money(p.full_allocation, 0)}</b><small>${p.target_positions} positions · ${esc(p.style)}</small></div>
      </div>
      <div class="inline">
        ${wl ? `<a class="button" href="#/watchlists/${wl.id}" title="The watchlist this portfolio is sized from">Watchlist: ${esc(wl.name)} (${wl.count})</a>` : ""}
        <a class="button" href="#/plans/${id}">Plans &amp; sizing</a> <a class="button" href="#/ledger/${id}">Ledger (edit orders)</a>
        <a class="button" href="#/review/${id}">Review &amp; what-ifs</a> <a class="button" href="#/optionbook/${id}">Option book</a>
        <button type="button" id="pf-history-jump" class="secondary">History &amp; charts</button>
        <button type="button" id="pf-pre" class="secondary" title="Value the portfolio as if the market opened at the current pre-market prices. Needs IBKR connected.">View with pre-market levels</button>
        <button type="button" id="pf-deposit" class="secondary">Record cash deposit</button>
        <button type="button" id="pf-rename" class="secondary">Rename portfolio</button>
        <button id="pf-reset" class="secondary">Reset</button>
        <button id="pf-delete" class="danger">Delete</button>
      </div>
    </section>
    <section class="card" id="pf-pre-box" hidden></section>
    <section class="card" id="pf-history"></section>
    <section class="card"><h3>Positions</h3><div id="pf-pos"></div></section>
    <section class="card" id="pf-break"><h3>Breakdown <span class="muted small">by market value · cash is its own slice · option positions are one "Options" slice (absolute market value of the legs)</span></h3>
      <div class="inline"><span class="seg" id="pf-by">${BY.map(([k, l]) => `<button type="button" class="secondary small ${k === "sector" ? "on" : ""}" data-v="${k}">${esc(l)}</button>`).join("")}</span></div>
      <div class="pf-break"><div id="pf-pie"></div><div id="pf-tags"></div></div></section>
    <section class="card"><h3>Trades</h3><div id="pf-trades"></div></section>`;
  $("#pf-pos", box).appendChild(table(POS_COLS, p.positions || [], { actions: posActions(id, () => detail(box, id)), empty: "No positions — analyse a stock and buy a tranche.", initialSort: { key: "market_value" } }));
  $("#pf-trades", box).appendChild(table(TRADE_COLS, trades || [], { empty: "No trades yet", initialSort: { key: "ts" } }));
  breakdownCard(box, id, p.equity);
  const history = $("#pf-history", box);
  disposeHistory = historyCard(history, p);
  $("#pf-history-jump", box).onclick = () => history.scrollIntoView({ block: "start", behavior: "smooth" });
  $("#pf-pre", box).addEventListener("click", async (e) => {
    const out = $("#pf-pre-box", box), btn = e.currentTarget;
    out.hidden = false; btn.disabled = true; out.innerHTML = loading("Asking IBKR for extended-hours prices…");
    try {
      const v = await api.premarket(id);
      const k = (label, val, cls = "") => `<div class="kpi"><span>${label}</span><b class="${cls}">${val}</b></div>`;
      out.innerHTML = `<h3>Pre-market view <span class="muted small">if the market opened at these prices · view only</span></h3>
        ${v.session === "extended" ? "" : `<p class="small neg">The market is not in an extended session right now (${esc(v.session)}): there are no live pre-market prices, so stocks use the previous trading day's after-hours price.</p>`}
        <div class="kpis">${k("Equity at these prices", fmt.money(v.equity))}${k("Equity now", fmt.money(v.equity_now))}
          ${k("Change", `${fmt.money(v.change)} (${fmt.pct(v.change_pct, 2)})`, signClass(v.change))}${k("Unrealised", fmt.money(v.unrealized_pnl), signClass(v.unrealized_pnl))}</div>
        ${v.missing.length ? `<p class="small muted">Neither a pre-market nor a previous after-hours price (kept at the current mark): ${esc(v.missing.join(", "))}</p>` : ""}
        <table class="compact"><thead><tr><th>Position</th><th>Qty</th><th>Previous close</th><th>Extended price</th><th>Source</th><th>Move</th><th>Value</th><th>Value change</th><th>Weight</th></tr></thead><tbody>${v.positions.map((r) => `<tr><td>${esc(r.sec_type === "OPT" ? r.key : r.symbol)}</td><td class="num">${fmt.num(r.qty, 4)}</td><td class="num">${fmt.money(r.prev_close)}</td><td class="num">${r.pre_price ? fmt.money(r.pre_price) : "—"}</td><td class="small">${esc(r.source || (r.sec_type === "OPT" ? "current mark" : "neither"))}</td><td class="num ${signClass(r.move)}">${r.move == null ? "—" : fmt.pct(r.move, 2)}</td><td class="num">${fmt.money(r.value)}</td><td class="num ${signClass(r.value_change)}">${fmt.money(r.value_change)}</td><td class="num">${fmt.pct(r.weight)}</td></tr>`).join("")}</tbody></table>`;
    } catch (err) { out.innerHTML = `<p class="small neg">${esc(err.message)}</p>`; }
    btn.disabled = false;
  });
  $("#pf-deposit", box).onclick = () => depositDialog(id, () => detail(box, id));
  $("#pf-rename", box).onclick = () => renameDialog("portfolio", p.name, (name) => api.renamePortfolio(id, name), ({ name }) => {
    p.name = name;
    const tab = $(`[data-pf-name="${id}"]`, box.parentElement);
    if (tab) tab.textContent = name;
    const cached = state.portfolios.find((row) => row.id === id);
    if (cached) cached.name = name;
    toast("Portfolio renamed", "ok");
  });
  $("#pf-reset", box).addEventListener("click", (e) => confirm(`Reset ${p.name} to ${fmt.money(p.starting_cash, 0)}? All positions, trades and deposits are deleted.`) &&
    run(e.target, async () => { await api.resetPortfolio(id); detail(box, id); }));
  $("#pf-delete", box).addEventListener("click", (e) => confirm(`Delete ${p.name}?`) &&
    run(e.target, async () => { await api.deletePortfolio(id); location.hash = "#/portfolios"; }));
}

function depositDialog(id, refresh) {
  const m = modal("Record external cash deposit", `<form class="grid">
    <p>Add paper cash and increase equity-based allocations without counting it as profit.</p>
    <label>USD <input name="amount" type="number" min="0.01" max="1000000000000" step="0.01" required></label>
    <label>Effective date and time (local; blank = now) <input name="ts" type="datetime-local"></label>
    <label>Note <input name="note" maxlength="500" placeholder="Annual savings contribution"></label>
    <button class="primary">Record deposit</button><p data-history class="muted"></p></form>`);
  const form = $("form", m.el);
  api.deposits(id).then((rows) => { $("[data-history]", form).textContent = rows.slice(-5).reverse().map((r) =>
    `${r.ts.slice(0, 10)}: ${fmt.money(r.amount)}${r.note ? ` · ${r.note}` : ""}`).join(" / ") || "No previous deposits."; })
    .catch(() => { $("[data-history]", form).textContent = "Could not load previous deposits."; });
  form.onsubmit = (e) => {
    e.preventDefault();
    run(e.submitter, async () => {
      const { amount, ts, note } = form.elements;
      await api.depositCash(id, {amount: amount.valueAsNumber, ts: ts.value ? new Date(ts.value).toISOString() : null, note: note.value});
      m.close(); toast("Deposit recorded", "ok"); await refresh();
    });
  };
}

const HISTORY_METRICS = {
  equity: ["Equity", "Cash plus the net value of positions. This is the total account value."],
  cash: ["Cash", "Uninvested cash, including any cash reserved as option collateral."],
  market_value: ["Net market value", "Value of open positions only. Short positions subtract from this figure. Cash is excluded."],
  free_cash: ["Free cash", "Cash after subtracting cash-secured put collateral."],
  realized_pnl: ["Realised P&L", "Profit or loss already locked in by closing trades."],
  unrealized_pnl: ["Unrealised P&L", "Paper profit or loss on open positions at the historical mark."],
  total_return: ["Total return", "Investment gain or loss divided by paid-in capital. Deposits are not earnings."],
  drawdown: ["Drawdown", "How far equity is below its highest point in this date range. Zero means a peak."],
};
const historyKpi = (label, value) => `<div class="kpi"><span>${label}</span><b>${value}</b></div>`;
const numCol = (key, label, render = fmt.money) => ({ key, label, cls: "num", render: (r) => render(r[key]) });
const pct2 = (x) => fmt.pct(x, 2);

function download(data, name, type) {
  const url = URL.createObjectURL(new Blob([data], { type }));
  Object.assign(document.createElement("a"), { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const portfolioChats = new Map(); // transient, scoped by portfolio; nothing stored on disk
const HISTORY_PRESETS = ["1W", "1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y", "ALL"];

export function historyPreset(preset, today = new Date()) {
  if (preset === "ALL") return {};
  const et = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" });
  const parts = Object.fromEntries(et.formatToParts(today).map(({ type, value }) => [type, value]));
  const end = `${parts.year}-${parts.month}-${parts.day}`;
  const start = new Date(`${end}T00:00:00Z`);
  if (preset === "YTD") start.setUTCMonth(0, 1);
  else if (preset === "1W") start.setUTCDate(start.getUTCDate() - 6);
  else {
    const months = parseInt(preset, 10) * (preset.endsWith("Y") ? 12 : 1);
    const day = start.getUTCDate();
    start.setUTCDate(1);
    start.setUTCMonth(start.getUTCMonth() - months);
    const max = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)).getUTCDate();
    start.setUTCDate(Math.min(day, max));
    start.setUTCDate(start.getUTCDate() + 1); // opening value is the preceding close
  }
  return { start: start.toISOString().slice(0, 10), end };
}

function historyCard(box, portfolio) {
  const { id, name } = portfolio;
  const peers = state.portfolios.filter((p) => p.id !== id);
  box.innerHTML = `<h3>Portfolio history</h3>
    <p class="small muted ph-subtitle">Admin edits and Backdater fills count on the original trade dates. Daily valuations are historical marks, not live quotes.</p>
    <div id="ph-presets" class="inline ph-metrics" role="group" aria-label="History range presets">
      ${HISTORY_PRESETS.map((key) => `<button type="button" class="secondary small" data-preset="${key}" aria-pressed="${key === "ALL"}">${key === "ALL" ? "All" : key}</button>`).join("")}
    </div>
    <form id="ph-range" class="inline">
      <label>From <input type="date" name="start"></label><label>Through <input type="date" name="end"></label>
      <button class="secondary">Apply custom range</button>
      <span class="spacer"></span><button type="button" class="secondary" id="ph-csv">Download CSV</button>
      <button type="button" class="secondary" id="ph-json">Export portfolio JSON</button>
      <a class="button" id="ph-report" target="_blank" rel="noopener">Printable report</a>
    </form>
    <div id="ph-stats"></div>
    <div class="ph-section">
      <h4>Chart metrics</h4><div id="ph-metrics" class="inline ph-metrics" role="group" aria-label="Chart metrics (select one or more)">
        ${Object.entries(HISTORY_METRICS).map(([key, [label]]) => `<button type="button" class="secondary small" data-metric="${key}" aria-pressed="${key === "equity"}">${label}</button>`).join("")}
      </div><p class="small muted ph-subtitle" id="ph-definition"></p>
      <div class="inline"><label>Compare with <select id="ph-compare" ${peers.length ? "" : "disabled"}><option value="">${peers.length ? "No comparison" : "No other portfolio"}</option>${peers.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select></label>
        <label id="ph-scale-label" hidden>Equity comparison <select id="ph-scale"><option value="relative">% change from common start</option><option value="absolute">Dollar values</option></select></label>
        <span id="ph-compare-status" class="small muted" aria-live="polite"></span></div>
      <div id="ph-chart">${loading("Loading chart…")}</div><div id="ph-compare-stats"></div>
    </div>
    <details class="ph-section" id="ph-holdings"><summary>Performance vs holdings &amp; benchmark</summary>
      <p class="small muted ph-subtitle">Compare the portfolio and any number of stocks held during this range, including positions that were sold.</p>
      <div class="inline"><label>Show <select id="ph-units"><option value="percent">% · price returns</option><option value="dollars">$ · account and benchmark value</option><option value="contributions">$ · stock contributions</option></select></label>
        <label>Benchmark <select id="ph-benchmark"><option value="">None</option><option>SPY</option><option>QQQ</option><option>VTI</option></select></label>
        <details id="ph-stock-menu"><summary>Choose stocks <span id="ph-count"></span></summary><div class="inline">
          <button type="button" class="small secondary" id="ph-stock-all">All</button><button type="button" class="small secondary" id="ph-stock-none">None</button></div>
          <div id="ph-stock-list"></div></details></div>
      <p class="small muted" id="ph-units-help"></p><div id="ph-performance-status" class="small" aria-live="polite"></div>
      <div id="ph-performance-chart"></div><div id="ph-benchmark-summary"></div><div id="ph-performance-ranking"></div>
    </details>
    <div class="ph-section"><h4>Find a point in time</h4>
      <form id="ph-at" class="inline">
        <label>Date (ET) <input type="date" name="day" required></label>
        <label>Time (ET, optional) <input type="time" name="time" step="1"></label>
        <button class="primary">Look up value</button>
      </form><p class="small muted ph-subtitle">Leave time blank for end of day. Cash and holdings are exact to the trade timestamp; values use eligible daily closes or recorded quotes. Missing prices are estimated at cost.</p>
      <div id="ph-snapshot" aria-live="polite"></div>
    </div>
    <details class="ph-section"><summary>Daily history data (primary portfolio)</summary><div id="ph-days"></div></details>
    <div class="ph-section"><h4>Ask local AI <small class="muted" id="ph-ai-mode">Assistant</small></h4>
      <p class="small muted ph-subtitle">The local AI uses the VMI course and, by default, your workspace data. It can analyse stocks, read historical holdings and run shortlist scans. Public web research is optional.</p>
      <div id="ph-conversation" role="log" aria-label="Portfolio conversation"></div>
      <div id="ph-suggestions" class="inline" aria-label="Suggested questions"></div>
      <form id="ph-ai">
        <div class="inline"><label class="grow">Question <textarea name="question" rows="3" required placeholder="Why did I underperform SPY from April through October 2025? Compare my actual holdings with the benchmark."></textarea></label>
          <button class="secondary" id="ph-ask">Ask</button><button type="button" class="secondary" id="ph-new-chat" hidden>New conversation</button><a href="#/ai-settings" class="small">AI Settings</a></div>
        <div class="ph-ai-options">
          <label title="Read workspace data and run analysis or shortlist scans. Cannot place trades or change portfolio settings."><input type="checkbox" name="app_data" checked> Use app data &amp; tools</label>
          <label><input type="checkbox" name="web_research"> Web research</label>
          <label title="Use more evidence lookups and a longer synthesis pass"><input type="checkbox" name="deep_research"> Deep analysis</label>
        </div>
        <p id="ph-public" class="small muted" hidden>Search providers receive the queries the model writes. The model is instructed to keep private details out of searches. Leave web research off to prevent public web searches.</p>
      </form>
      <p id="ph-ask-status" class="small" aria-live="polite"></p>
    </div>`;
  const range = $("#ph-range", box), atForm = $("#ph-at", box), chart = $("#ph-chart", box),
    stats = $("#ph-stats", box), days = $("#ph-days", box), snapshot = $("#ph-snapshot", box),
    compare = $("#ph-compare", box), scale = $("#ph-scale", box), compareStatus = $("#ph-compare-status", box);
  const start = range.elements.start, end = range.elements.end, atDay = atForm.elements.day, atTime = atForm.elements.time;
  let data, peerData, widget, snapshotData, peerSnapshot, activeAt, activeRange = {}, metrics = new Set(["equity"]);
  let rangeRequest = 0, compareRequest = 0, snapshotRequest = 0, destroyed = false;
  const peer = () => peers.find((p) => p.id === +compare.value);
  const selectDay = (day) => { atDay.value = day; atTime.value = ""; showSnapshot(); };
  const layout = () => {
    const comparison = peerData && peer();
    const rel = !!comparison && metrics.has("equity") && scale.value === "relative";
    const left = data?.points.filter((p) => p.day >= data.first_day) || [];
    const right = peerData?.points.filter((p) => p.day >= peerData.first_day) || [];
    const common = left.length && right.length ? [left[0].day, right[0].day].sort().at(-1) : null;
    const a = rel && left.find((p) => p.day === common), b = rel && right.find((p) => p.day === common);
    const comparable = a?.equity > 0 && b?.equity > 0;
    const keys = Object.keys(HISTORY_METRICS).filter((key) => metrics.has(key));
    const percent = (key) => ["total_return", "drawdown"].includes(key) || (rel && key === "equity");
    const mixed = keys.some(percent) && keys.some((key) => !percent(key));
    const groups = keys.map((key) => {
      const relative = rel && key === "equity", pct = percent(key), format = pct ? pct2 : fmt.money;
      const series = (points, base, label, dashed) => ({ name: `${comparison ? `${label} · ` : ""}${HISTORY_METRICS[key][0]}`,
        data: points.flatMap((p) => (relative && (!comparable || p.day < common)) || !Number.isFinite(p[key]) ? [] :
          [{ time: p.day, value: relative ? (1 + p.period_return) / (1 + base.period_return) - 1 : key === "drawdown" ? -p[key] : p[key] }]),
        estimates: new Map(points.map((p) => [p.day, p.estimated_positions])), format,
        minMove: pct ? 0.0001 : 0.01, priceScaleId: pct && mixed ? "left" : "right",
        color: key === "equity" && !dashed ? "#60a5fa" : stockChartColor(Object.keys(HISTORY_METRICS).indexOf(key) + (dashed ? 0 : 1)),
        lineStyle: dashed ? 2 : 0,
      });
      return { key, format, entries: [series(left, a, name, false), ...(comparison ? [series(right, b, comparison.name, true)] : [])] };
    });
    const entries = groups.flatMap((g) => g.entries).sort((x, y) => Number(x.priceScaleId === "left") - Number(y.priceScaleId === "left"));
    return { rel, mixed, common: comparable ? common : null, entries, groups, format: entries[0].format, minMove: entries[0].minMove,
      drawingKey: `${id}.${comparison?.id || "solo"}.${keys.join("+")}.${rel ? `relative.${common}` : "absolute"}` };
  };
  const paintChart = () => {
    const view = layout();
    const summary = $("#ph-compare-stats", box);
    $("#ph-scale-label", box).hidden = !compare.value || !metrics.has("equity");
    $("#ph-definition", box).textContent = [...metrics].map((key) => HISTORY_METRICS[key][1]).join(" ") +
      (view.rel && view.common ? ` Equity lines start at 0% on ${view.common}.` : "") + (view.mixed ? " Percentages use the left axis; dollar values use the right." : "");
    summary.replaceChildren();
    if (!data) return;
    widget?.setData(view);
    if (activeAt) widget?.selectDay(activeAt.slice(0, 10));
    if (!peerData) return;
    summary.innerHTML = view.groups.map(({ key, format, entries: [left, right] }) => {
      if (!right) return "";
      const rightLast = right.data.at(-1), leftLast = left.data.at(-1);
      if (!leftLast || !rightLast || leftLast.time !== rightLast.time) return `<p class="small muted">${HISTORY_METRICS[key][0]}: no same-date ending values.</p>`;
      const diff = leftLast.value - rightLast.value;
      return `<p class="small muted">${HISTORY_METRICS[key][0]} · same-date comparison · ${esc(leftLast.time)}</p><div class="kpis">
        ${historyKpi(esc(name), format(leftLast.value))}${historyKpi(esc(peer()?.name), format(rightLast.value))}
        ${historyKpi("Difference (first minus second)", format === pct2 ? `${(diff * 100).toFixed(2)} pp` : fmt.money(diff))}</div>`;
    }).join("");
  };
  const loadComparison = async () => {
    const request = ++compareRequest, target = peer();
    peerData = null; peerSnapshot = null;
    compareStatus.textContent = target ? "Loading comparison…" : "";
    paintChart();
    if (!target || !data) return;
    try {
      const result = await api.portfolioHistory(target.id, { start: data.points[0].day, end: data.points.at(-1).day });
      if (destroyed || request !== compareRequest) return;
      peerData = result;
      compareStatus.textContent = "Same date range · dashed line is the comparison";
      paintChart();
      if (activeAt) showSnapshot(activeAt);
    } catch (e) { if (!destroyed && request === compareRequest) compareStatus.textContent = e.message; }
  };
  const load = async (params = {}, preset = "ALL") => {
    const request = ++rangeRequest;
    stats.innerHTML = loading("Replaying orders and loading daily prices…");
    try {
      const response = await api.portfolioHistory(id, params);
      if (destroyed || request !== rangeRequest) return;
      data = response; activeRange = params;
      box.querySelectorAll("[data-preset]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.preset === preset)));
      const [first, last] = [data.points[0], data.points.at(-1)];
      start.value = first.day; end.value = last.day; atDay.value ||= last.day;
      performance.setRange({ start: first.day, end: last.day });
      stats.innerHTML = `<div class="kpis">${historyKpi("Ending equity", fmt.money(last.equity))}
        ${historyKpi("Range return", pct2(data.period_return))}${historyKpi("CAGR (time-weighted)", pct2(data.cagr))}
        ${historyKpi("Investment P&L (excl. deposits)", fmt.money(data.range_investment_pnl))}
        ${historyKpi("Deposits (range)", fmt.money(data.range_deposits))}${historyKpi("Max drawdown (range)", pct2(data.max_drawdown))}
        ${historyKpi("Days with cost estimates", data.estimated_days)}</div>
        <p class="small muted">CAGR annualises the deposit-adjusted return. Shown for at least one year of funded history with positive equity.</p>`;
      days.replaceChildren(table([
        { key: "day", label: "Date (ET)", render: (p) => `<button type="button" class="small secondary" data-action="snapshot">${esc(p.day)}</button>` },
        numCol("equity", "Equity"), numCol("cash", "Cash"), numCol("free_cash", "Free cash"), numCol("market_value", "Market value"),
        numCol("realized_pnl", "Realised"), numCol("unrealized_pnl", "Unrealised"), numCol("total_return", "Return", pct2),
        numCol("drawdown", "Drawdown", pct2), { key: "estimated_positions", label: "Estimated marks", cls: "num" },
      ], data.points.slice(-1000), { initialSort: { key: "day", desc: true }, actions: { snapshot: (p) => selectDay(p.day) } }));
      if (data.points.length > 1000) days.insertAdjacentHTML("afterbegin", `<p class="small muted">Showing the latest 1,000 rows. Narrow the range or download CSV for all rows.</p>`);
      loadComparison();
    } catch (e) { if (!destroyed && request === rangeRequest) stats.textContent = e.message; }
  };
  const showSnapshot = async (at = atDay.value + (atTime.value ? `T${atTime.value}` : "")) => {
    const request = ++snapshotRequest, target = peer();
    snapshotData = peerSnapshot = undefined;
    snapshot.innerHTML = loading("Looking up portfolio values…");
    try {
      const [p, matched] = await Promise.all([api.portfolioSnapshot(id, at),
        target && (!peerData || at.slice(0, 10) >= peerData.first_day)
          ? api.portfolioSnapshot(target.id, at).catch((e) => ({ error: e.message })) : null]);
      if (destroyed || request !== snapshotRequest) return;
      snapshotData = p; peerSnapshot = matched?.error ? null : matched; activeAt = at;
      widget?.selectDay(p.day);
      snapshot.innerHTML = `<h4>${esc(p.as_of.slice(0, 19).replace("T", " "))} ET · ${esc(name)}</h4>
        <div class="kpis">${historyKpi("Equity", fmt.money(p.equity))}${historyKpi("Cash", fmt.money(p.cash))}
          ${historyKpi("Net market value", fmt.money(p.market_value))}${historyKpi("Free cash", fmt.money(p.free_cash))}
          ${historyKpi("Realised P&L", fmt.money(p.realized_pnl))}${historyKpi("Unrealised P&L", fmt.money(p.unrealized_pnl))}</div>`;
      if (target) {
        if (!peerSnapshot) snapshot.insertAdjacentHTML("beforeend", `<p class="small muted">${esc(target.name)}: ${esc(matched?.error || "No history on this date.")}</p>`);
        else snapshot.appendChild(table([
          { key: "name", label: "Same-time values" }, numCol("equity", "Equity"), numCol("cash", "Cash"), numCol("free_cash", "Free cash"), numCol("market_value", "Net market value"),
          numCol("total_return", "Total return", pct2), { key: "estimated_positions", label: "Estimated marks" },
        ], [{ name, ...p }, { name: target.name, ...peerSnapshot }]));
      }
      snapshot.appendChild(table([
        { key: "key", label: "Position" }, numCol("qty", "Quantity", (n) => fmt.num(n, 4)), numCol("avg_cost", "Avg cost"),
        numCol("price", "Marked price"), { key: "price_day", label: "Price date" }, { key: "price_source", label: "Price source" },
        numCol("market_value", "Value"), numCol("unrealized_pnl", "Unrealised"), numCol("weight", "Weight", pct2),
      ], p.positions, { initialSort: { key: "market_value" }, empty: "Cash only at that time." }));
    } catch (e) { if (!destroyed && request === snapshotRequest) { activeAt = undefined; snapshot.textContent = e.message; } }
  };
  range.onsubmit = (e) => { e.preventDefault(); load({ start: start.value, end: end.value }, null); };
  $("#ph-presets", box).onclick = (e) => {
    const preset = e.target.dataset.preset;
    if (preset) load(historyPreset(preset), preset);
  };
  $("#ph-metrics", box).onclick = (e) => {
    const key = e.target.dataset.metric;
    if (!key || (metrics.has(key) && metrics.size === 1)) return;
    if (metrics.has(key)) metrics.delete(key); else metrics.add(key);
    box.querySelectorAll("[data-metric]").forEach((b) => b.setAttribute("aria-pressed", String(metrics.has(b.dataset.metric))));
    paintChart();
  };
  scale.onchange = paintChart;
  compare.onchange = () => { loadComparison(); if (!peer() && activeAt) showSnapshot(activeAt); };
  atForm.onsubmit = (e) => { e.preventDefault(); showSnapshot(); };
  $("#ph-csv", box).onclick = (e) => run(e.target, async () => {
    download(await api.portfolioHistoryCsv(id, activeRange), `portfolio-${id}-history.csv`, "text/csv");
  });
  $("#ph-json", box).onclick = (e) => run(e.target, async () => {
    const all = await api.exportAll(id, { history: true, as_of: activeAt });
    download(JSON.stringify(all, null, 2), `portfolio-${id}-export.json`, "application/json");
  });
  const aiForm = $("#ph-ai", box), chatLog = $("#ph-conversation", box), suggestions = $("#ph-suggestions", box);
  const input = aiForm.elements.question, ask = $("#ph-ask", box), newChat = $("#ph-new-chat", box);
  const askStatus = $("#ph-ask-status", box), benchmarkChoice = $("#ph-benchmark", box);
  const conversation = portfolioChats.get(id) || { turns: [], pending: null, error: "" };
  portfolioChats.set(id, conversation);
  const suggest = () => {
    const benchmark = benchmarkChoice.value || "SPY";
    const prompts = conversation.turns.length ? [
      "Which holdings mattered most, and by how much?", "Show me the trades and dates behind that.",
      "Which parts of that answer are verified, and what is still uncertain?",
    ] : [
      `How did my portfolio compare with ${benchmark} over the displayed range?`,
      "Which holdings helped or hurt my returns the most over this range?", "What caused the largest drawdown in this range?",
      "Review my current holdings and concentration using the VMI course.",
    ];
    suggestions.replaceChildren(...prompts.map((prompt) => {
      const button = document.createElement("button");
      button.type = "button"; button.className = "secondary small"; button.textContent = prompt;
      button.onclick = () => { input.value = prompt; input.focus(); };
      return button;
    }));
  };
  const chatMessage = (label, text, reply) => {
    const panel = document.createElement("article");
    panel.className = "ph-chat-message";
    const title = document.createElement("strong"); title.textContent = label; panel.append(title);
    const body = document.createElement("div");
    body.className = reply ? "ph-answer ph-chat-response" : "ph-answer";
    if (reply) body.innerHTML = answerMarkdown(text);
    else body.textContent = text;
    panel.append(body);
    if (reply?.research || reply?.lookups) {
      const sources = document.createElement("details"), title = document.createElement("summary"), content = document.createElement("p");
      title.textContent = "Sources and app lookups"; content.className = "ph-answer small";
      const research = reply.research?.map(({ query, url, excerpts }) => `${url ? `Source read: ${url}` : `Public search: ${query}`}\n${excerpts}`);
      const lookups = reply.lookups?.map(({ section, status, ...args }) =>
        `${section} (${status})${Object.keys(args).length ? ` · ${JSON.stringify(args)}` : ""}`);
      content.textContent = [research && (research.join("\n\n") || "No public searches used."),
        lookups && `App lookups:\n${lookups.join("\n") || "None used."}`].filter(Boolean).join("\n\n");
      sources.append(title, content); panel.append(sources);
    }
    return panel;
  };
  function renderChat() {
    const pending = conversation.pending;
    const turns = conversation.turns.flatMap((turn) => [chatMessage("You", turn.question), chatMessage(`Local AI · ${turn.model}`, turn.answer, turn)]);
    if (pending) turns.push(chatMessage("You", pending.question));
    chatLog.replaceChildren(...turns);
    ask.disabled = Boolean(pending);
    newChat.hidden = !conversation.turns.length;
    newChat.disabled = Boolean(pending);
    ask.textContent = conversation.turns.length ? "Send follow-up" : "Ask";
    askStatus.textContent = pending ? (pending.deep ? "Researching and comparing evidence…" : "Asking the local model…") : conversation.error;
    suggest();
  }
  conversation.onchange = renderChat;
  newChat.onclick = () => {
    if (conversation.pending) return;
    conversation.turns = []; conversation.error = ""; input.value = "";
    renderChat(); input.focus();
  };
  benchmarkChoice.addEventListener("change", suggest);
  aiForm.onchange = () => {
    const { app_data, web_research, deep_research } = aiForm.elements;
    $("#ph-public", aiForm).hidden = !web_research.checked;
    $("#ph-ai-mode", box).textContent = deep_research.checked ? "Deep" : app_data.checked || web_research.checked ? "Assistant" : "Quick";
  };
  aiForm.onsubmit = async (e) => {
    e.preventDefault();
    const fields = aiForm.elements, question = input.value.trim();
    if (!question || conversation.pending) return;
    const use_app_data = fields.app_data.checked, use_web_research = fields.web_research.checked, deep_research = fields.deep_research.checked;
    conversation.pending = { question, deep: deep_research }; conversation.error = "";
    input.value = ""; renderChat();
    try {
      const askedDays = [...new Set(question.match(/\b\d{4}-\d{2}-\d{2}\b/g) || [])].slice(0, 2);
      const res = await api.portfolioAsk(id, { question, use_app_data, use_web_research, deep_research,
        conversation: conversation.turns.map(({ question, answer }) => ({ question, answer })),
        context: JSON.stringify({ metrics: [...metrics], range: activeRange, benchmark: benchmarkChoice.value || null,
          primary: data ? quickFacts(name, data, snapshotData, askedDays) : { name }, comparison: peerData && quickFacts(peer()?.name, peerData, peerSnapshot, askedDays) }) });
      conversation.turns.push({ question, answer: res.answer, model: res.model, research: res.public_research, lookups: res.app_lookups });
    } catch (error) {
      conversation.error = error.message;
      if (!input.value) input.value = question;
    } finally {
      conversation.pending = null;
      conversation.onchange?.();
    }
  };
  renderChat();
  const performance = holdingsPerformance(box, id, name, selectDay);
  mountHistoryChart(chart, selectDay).then((mounted) => {
    if (destroyed) { mounted?.destroy(); return; }
    widget = mounted;
    paintChart();
  }).catch((e) => { if (!destroyed) chart.textContent = e.message; });
  paintChart(); load();
  return () => { destroyed = true; delete conversation.onchange; widget?.destroy(); performance.destroy(); };
}

function holdingsPerformance(box, id, name, selectDay) {
  const section = $("#ph-holdings", box), chart = $("#ph-performance-chart", box), list = $("#ph-stock-list", box);
  const units = $("#ph-units", box), benchmark = $("#ph-benchmark", box), status = $("#ph-performance-status", box);
  const reportLink = $("#ph-report", box);
  let params, report, widget, mounted, request = 0, stopped = false, selected = new Set(), all = false;
  const updateLink = () => {
    reportLink.href = api.portfolioReportUrl(id, { ...params, benchmark: benchmark.value });
  };
  const paint = () => {
    if (!report) return;
    const dollar = units.value === "dollars", contributions = units.value === "contributions";
    const bm = report.benchmark;
    const div = report.opening_equity;
    $("#ph-units-help", box).textContent = dollar
      ? "Actual account equity versus investing the entire opening balance in the benchmark, with fractional shares. Price changes only; no dividends or fees."
      : contributions ? "Stock lines show their contributions through price changes, trades and fees. The portfolio line shows its investment gain or loss, excluding deposits."
      : "The portfolio line is its account return. Stock and benchmark lines show price changes, not your trade returns or dividends.";
    benchmark.disabled = contributions;
    $("#ph-stock-menu", box).hidden = dollar;
    $("#ph-count", box).textContent = `(${report.stocks.filter((s) => selected.has(s.symbol)).length} of ${report.stocks.length})`;
    const visible = report.stocks.filter((s) => selected.has(s.symbol));
    const points = report.points;
    const chartData = (values) => values.flatMap((value, i) => Number.isFinite(value) ? [{ time: points[i].day, value }] : []);
    const entries = [{ name, lineWidth: 3, data: chartData(points.map((p) => dollar ? p.equity : contributions ? p.equity - div - (p.external_deposits - (points[0].external_deposits - points[0].deposits_today)) : p.period_return)) }];
    if (!dollar) for (const stock of visible) {
      const index = report.stocks.indexOf(stock);
      entries.push({ name: stock.symbol, color: stockChartColor(index), lineStyle: 0,
        data: chartData(contributions ? stock.pnl : stock.price_return) });
    }
    if (!contributions && bm) entries.push({ name: dollar ? `100% ${bm.symbol}` : `${bm.symbol} benchmark`, color: "#a7b0be", lineStyle: 2,
      data: chartData(dollar ? bm.value : bm.price_return) });
    widget?.setData({ entries, format: dollar || contributions ? fmt.money : pct2, minMove: dollar || contributions ? .01 : .0001,
      drawingKey: `${id}.holding-performance.${units.value}.${points[0].day}` });
    const comparison = $("#ph-benchmark-summary", box);
    comparison.replaceChildren();
    if (dollar && bm) {
      const end = bm.value.at(-1), equity = points.at(-1).equity;
      const note = document.createElement("p"); note.className = "small muted";
      note.textContent = `Benchmark baseline close: ${bm.base_day || "unavailable"}.` +
        (bm.base_day >= points[0].day ? " The benchmark line starts when its first eligible price becomes available." : "");
      if (Number.isFinite(end)) {
        const kpis = document.createElement("div"); kpis.className = "kpis";
        kpis.innerHTML = historyKpi("Starting balance (both)", fmt.money(bm.starting_value)) +
          historyKpi("Portfolio ending equity", fmt.money(equity)) + historyKpi(`100% ${esc(bm.symbol)} ending value`, fmt.money(end)) +
          historyKpi("Portfolio minus benchmark", fmt.money(equity - end));
        comparison.append(kpis);
      } else note.textContent += " No dollar benchmark value is available for this range.";
      comparison.append(note);
    }
    $("#ph-performance-ranking", box).replaceChildren(table([
      { key: "symbol", label: "Stock" }, numCol("pnl", "Range contribution ($)"), numCol("return", "Price return", pct2),
      { key: "base_day", label: "Price baseline" },
    ], report.stocks.map((s) => ({ symbol: s.symbol, pnl: s.pnl.at(-1), return: s.price_return.at(-1), base_day: s.base_day })),
    { initialSort: { key: "pnl" }, empty: "No stocks were held or traded in this range." }));
  };
  const sync = () => {
    list.querySelectorAll("input").forEach((input) => { input.checked = selected.has(input.value); });
    paint();
  };
  const load = async () => {
    if (!section.open || !params) return;
    const mine = ++request;
    status.textContent = "Loading holdings performance…";
    try {
      const data = await api.portfolioPerformance(id, { ...params, benchmark: benchmark.value });
      if (stopped || mine !== request) return;
      report = data;
      if (all) selected = new Set(report.stocks.map((s) => s.symbol));
      list.innerHTML = report.stocks.map(({ symbol }) => `<label><input type="checkbox" value="${esc(symbol)}"> ${esc(symbol)}</label>`).join("");
      sync(); status.textContent = "";
      mounted ||= mountHistoryChart(chart, selectDay).then((result) => {
        if (stopped) { result?.destroy(); return; }
        widget = result; paint();
      }).catch((e) => { if (!stopped) status.textContent = e.message; });
    } catch (e) { if (!stopped && mine === request) status.textContent = e.message; }
  };
  section.ontoggle = () => { if (!report && section.open) load(); };
  benchmark.onchange = () => { updateLink(); load(); };
  units.onchange = paint;
  list.onchange = (e) => {
    if (!e.target.matches("input")) return;
    all = false;
    if (e.target.checked) selected.add(e.target.value); else selected.delete(e.target.value);
    paint();
  };
  $("#ph-stock-all", box).onclick = () => { all = true; selected = new Set(report?.stocks.map((s) => s.symbol)); sync(); };
  $("#ph-stock-none", box).onclick = () => { all = false; selected.clear(); sync(); };
  updateLink();
  return { setRange(range) { ++request; report = null; params = range; updateLink(); if (section.open) load(); },
    destroy() { stopped = true; widget?.destroy(); } };
}

function quickFacts(name, report, snapshot, askedDays) {
  const fields = ["day", "equity", "cash", "market_value", "realized_pnl", "unrealized_pnl", "n_positions", "n_stocks", "estimated_positions"];
  const brief = (p) => Object.fromEntries(fields.map((k) => [k, typeof p[k] === "number" ? +p[k].toFixed(2) : p[k]]));
  const points = report.points.filter((p) => p.day >= report.first_day);
  const changes = points.slice(1).map((p, i) => ({ day: p.day, cash_delta: +(p.cash - points[i].cash).toFixed(2),
    equity_delta: +(p.equity - points[i].equity).toFixed(2), market_value_delta: +(p.market_value - points[i].market_value).toFixed(2) }));
  const major = (key) => [...changes].sort((a, b) => Math.abs(b[key]) - Math.abs(a[key])).filter((d) => d[key]).slice(0, 2);
  return { name: name?.slice(0, 80), first: points.length ? brief(points[0]) : null, last: points.length ? brief(points.at(-1)) : null,
    requested_days: points.filter((p) => askedDays.includes(p.day)).map(brief),
    range_return_pct: report.period_return == null ? null : +(report.period_return * 100).toFixed(2),
    cagr_pct: report.cagr == null ? null : +(report.cagr * 100).toFixed(2),
    range_deposits: report.range_deposits, range_investment_pnl: report.range_investment_pnl,
    max_drawdown_pct: +(report.max_drawdown * 100).toFixed(2), largest_cash_moves: major("cash_delta"), largest_equity_moves: major("equity_delta"),
    snapshot: snapshot && { ...brief(snapshot), as_of: snapshot.as_of,
      positions: snapshot.positions.slice(0, 5).map((p) => ({ key: p.key.slice(0, 80), quantity: p.qty, market_value: +p.market_value.toFixed(2) })) } };
}

const BY = [["sector", "Sector"], ["country", "Country"], ["category", "Category"], ["strategy", "Strategy"]];

function breakdownCard(box, id, equity) {
  const pie = $("#pf-pie", box), tags = $("#pf-tags", box);
  let by = "sector", n = 0;
  const load = async () => {
    const mine = ++n;
    pie.innerHTML = loading(by === "strategy" ? "Loading…" : "Looking up sector, country and category (cached after the first time)…");
    let d;
    try { d = await api.breakdown(id, by); }
    catch (e) { if (mine === n) pie.innerHTML = `<p class="note neg">Breakdown unavailable: ${esc(e.message)}</p>`; return; }
    if (mine !== n) return;
    pie.innerHTML = pieChart({ slices: d.slices, fmtValue: (v) => fmt.money(v, 0), centre: d.total ? fmt.money(d.total, 0) : "" });
    bindChartTips(pie);
    tags.innerHTML = d.holdings.length ? `<table class="compact"><thead><tr><th>Holding</th><th class="num">Value</th><th>Strategy tag</th></tr></thead><tbody>
      ${d.holdings.map((h) => `<tr><td><b>${esc(h.symbol)}</b></td><td class="num">${fmt.money(h.value, 0)}</td><td><select data-sym="${esc(h.symbol)}">
        <option value="">— none —</option>${d.strategies.map((s) => `<option ${s === h.tag ? "selected" : ""}>${esc(s)}</option>`).join("")}</select></td></tr>`).join("")}</tbody></table>
      <p class="small muted">Your own label per holding; the Strategy pie groups by it.</p>` : `<p class="muted">No stock holdings to tag.</p>`;
  };
  $("#pf-by", box).addEventListener("click", (e) => {
    const b = e.target.closest("button[data-v]");
    if (!b) return;
    by = b.dataset.v;
    $("#pf-by", box).querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    load();
  });
  tags.addEventListener("change", (e) => {
    const sel = e.target.closest("select[data-sym]");
    if (sel) run(null, async () => { await api.setTag(id, sel.dataset.sym, sel.value || null); toast(`${sel.dataset.sym}: ${sel.value || "tag cleared"}`, "ok"); if (by === "strategy") load(); });
  });
  load();
}

const label = (r) => (r.sec_type === "OPT" ? `${r.symbol} ${fmt.expiry(r.expiry)} ${r.strike}${r.right}` : r.symbol);

const POS_COLS = [
  { key: "symbol", label: "Position", render: (r) => `<a href="#/analysis/${esc(r.symbol)}"><b>${esc(label(r))}</b></a>` },
  { key: "qty", label: "Qty", cls: "num", render: (r) => fmt.num(r.qty, 4) },
  { key: "avg_cost", label: "Avg cost", cls: "num", render: (r) => fmt.money(r.avg_cost) },
  { key: "price", label: "Price", cls: "num", render: (r) => fmt.money(r.price) },
  { key: "market_value", label: "Value", cls: "num", render: (r) => fmt.money(r.market_value) },
  { key: "unrealized_pnl", label: "P&L", cls: "num", render: (r) => `<span class="${signClass(r.unrealized_pnl)}">${fmt.money(r.unrealized_pnl)}</span>` },
  { key: "return_pct", label: "Return", cls: "num", render: (r) => `<span class="${signClass(r.return_pct)}">${fmt.pct(r.return_pct)}</span>` },
  { key: "weight", label: "Weight", cls: "num", render: (r) => fmt.pct(r.weight) },
  { key: "tranches_filled", label: "Tranches", cls: "num" },
  { key: "_act", label: "", render: (r) => r.sec_type === "STK" ? `<button class="small secondary" data-action="sellAll">Sell all</button>` : "" },
];

const posActions = (pid, refresh) => ({
  sellAll: (r, btn) => run(btn, async () => {
    const res = await api.stockOrder(pid, { symbol: r.symbol, side: "SELL", qty: r.qty });
    toast(`Sold ${fmt.num(r.qty, 4)} ${r.symbol} @ ${fmt.money(res.trade.price)}`, "ok");
    refresh();
  }),
});

const TRADE_COLS = [
  { key: "ts", label: "Effective time (UTC)", render: (r) => esc(String(r.ts).replace("T", " ").slice(0, 19)) },
  { key: "side", label: "Side" },
  { key: "symbol", label: "Instrument", render: (r) => esc(label(r)) },
  { key: "qty", label: "Qty", cls: "num", render: (r) => fmt.num(r.qty, 4) },
  { key: "price", label: "Fill", cls: "num", render: (r) => fmt.money(r.price, 4) },
  { key: "mid", label: "Mid", cls: "num", render: (r) => fmt.money(r.mid, 4) },
  { key: "slippage", label: "Slippage", cls: "num", render: (r) => fmt.money(r.slippage, 4) },
  { key: "liquidity", label: "Liquidity" },
  { key: "note", label: "Note" },
];
