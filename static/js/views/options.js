// Options: chain (calls/puts around spot) with greeks + yields, VMI covered-call / cash-secured-put suggestions,
// paper orders. Rows never disappear: the backend merges with the last good snapshot (stale rows are flagged).
import { api } from "../api.js";
import { $, esc, fmt, loading, modal, run, table, toast } from "../ui.js";
import { state, refreshPortfolios } from "../state.js";

export async function render(root, params = {}) {
  if (!state.portfolios.length) await refreshPortfolios();
  root.innerHTML = `
    <header class="card options-header"><div class="inline"><div><p class="options-eyebrow">PAPER TRADING</p><h2>Options</h2></div><span class="spacer"></span>
      <a href="#/optionbook">Saved payoffs →</a></div>
      <div class="options-nav" role="group" aria-label="Options workspace">
        <button type="button" data-option-view="screen">Find contracts</button>
        <button type="button" data-option-view="chain">Option chain</button>
        <button type="button" data-option-view="monitor">Portfolio monitor</button>
      </div></header>
    <section class="card" data-option-panel="screen">
      <h3>Find contracts that fit your rules</h3>
      <p class="muted">Pick a watchlist and define the puts or calls you would sell. This screen does not change alerts or place trades.</p>
      <div id="opt-scan-controls"></div><div id="opt-scan-results" aria-live="polite"></div>
    </section>
    <div data-option-panel="chain" hidden>
      <section class="card"><h3>Option chain</h3>
        <form id="opt-form" class="inline options-chain-form">
          <label>Ticker <input id="opt-symbol" placeholder="e.g. AAPL" value="${esc(params.symbol || "")}" required></label>
          <label>Expiration <select id="opt-exp"><option value="">Nearest ~30 days</option></select></label>
          <label>Side <select id="opt-right"><option value="P">Puts</option><option value="C">Calls</option><option value="">Both</option></select></label>
          <label>Strike window <select id="opt-width"><option value="0.15">±15%</option><option value="0.3" selected>±30%</option><option value="0.5">±50%</option></select></label>
          <button class="primary">Load chain</button>
          <label>Paper portfolio <select id="opt-review-portfolio">${portfolioChoices(Number(params.portfolio_id))}</select></label>
          <button type="button" id="opt-suggest" class="secondary">Check sell eligibility</button>
        </form>
      </section><section id="opt-suggestions"></section>
      <section class="card"><div id="opt-chain" class="muted">Enter a ticker to browse available contracts.</div></section>
    </div>
    <section class="card" id="opt-watchlists" data-option-panel="monitor" hidden>
      <h3>Portfolio monitor</h3>
      <p class="muted">Run the portfolio’s saved income screen or monitor it during US market hours. This is separate from your custom rules.</p>
      <div data-controls></div><div data-results aria-live="polite"></div>
    </section>`;
  let scannerReady, monitorReady;
  function show(view) {
    root.querySelectorAll("[data-option-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.optionView === view)));
    root.querySelectorAll("[data-option-panel]").forEach((p) => { p.hidden = p.dataset.optionPanel !== view; });
    if (view === "screen") scannerReady ||= setupScanner(root, params, (r) => {
      $("#opt-symbol", root).value = r.symbol;
      $("#opt-right", root).value = r.right;
      $("#opt-suggestions", root).replaceChildren();
      root._reviewGeneration = (root._reviewGeneration || 0) + 1;
      root._selectedStrike = r.strike;
      show("chain");
      loadChain(root, r.symbol, r.expiry);
      $("#opt-symbol", root).focus();
    }).catch((e) => {
      scannerReady = null; $("#opt-scan-controls", root).textContent = `${e.message}. Switch views and return to retry.`;
    });
    if (view === "monitor") monitorReady ||= setupWatchlistScan(root, params).catch((e) => {
      monitorReady = null; $("[data-results]", root).textContent = `${e.message}. Switch views and return to retry.`;
    });
  }
  root.querySelectorAll("[data-option-view]").forEach((b) => { b.onclick = () => show(b.dataset.optionView); });
  show(params.symbol ? "chain" : "screen");
  const form = $("#opt-form", root);
  const sym = () => $("#opt-symbol", root).value.trim().toUpperCase();
  form.addEventListener("submit", (e) => { e.preventDefault(); run(e.submitter, () => loadChain(root, sym())); });
  $("#opt-symbol", root).addEventListener("change", () => {
    root._chain = null;
    root._selectedStrike = null;
    root._chainGeneration = (root._chainGeneration || 0) + 1;
    $("#opt-exp", root).innerHTML = '<option value="">Nearest ~30 days</option>';
    $("#opt-chain", root).textContent = "Load the chain for this ticker.";
    $("#opt-suggestions", root).replaceChildren();
    root._reviewGeneration = (root._reviewGeneration || 0) + 1;
    loadExpirations(root, sym());
  });
  for (const id of ["#opt-exp", "#opt-width"]) $(id, root).addEventListener("change", () => { if (sym()) loadChain(root, sym()); });
  $("#opt-right", root).addEventListener("change", () => root._chain && drawChain(root, root._chain));
  $("#opt-suggest", root).addEventListener("click", (e) => run(e.target, () => loadSuggestions(root, sym())));
  if (params.symbol && params.portfolio_id) {
    const contract = params.expiry && params.strategy && params.strike
      ? { expiry: params.expiry, strategy: params.strategy, strike: params.strike } : {};
    if (params.watchlist_id) contract.watchlist_id = params.watchlist_id;
    if (contract.strategy) $("#opt-right", root).value = contract.strategy === "CSP" ? "P" : "C";
    loadSuggestions(root, params.symbol, Number(params.portfolio_id), contract).catch((e) => toast(e.message, "error"));
    loadExpirations(root, params.symbol).then(() => {
      const exp = $("#opt-exp", root);
      if (contract.expiry && [...exp.options].some((o) => o.value === contract.expiry)) exp.value = contract.expiry;
    });
  } else if (params.symbol) {
    if (Number(params.strike) > 0) root._selectedStrike = Number(params.strike);
    if (params.strategy) $("#opt-right", root).value = params.strategy === "CC" ? "C" : "P";
    loadChain(root, params.symbol.toUpperCase(), /^\d{8}$/.test(params.expiry || "") ? params.expiry : null).catch((e) => toast(e.message, "error"));
  }
}

const STRATEGIES = { CSP: "Cash-secured puts", CC: "Covered calls" };
const CONTRACT_FIELDS = ["min_dte", "max_dte", "min_otm", "max_otm", "min_delta", "max_delta"];
const INCOME_FIELDS = ["min_strike", "max_strike", "min_premium", "min_monthly_yield", "max_spread", "min_open_interest"];
const STOCK_FIELDS = ["max_target_distance", "limit_strike_to_target", "require_valuation", "min_iv_rank", "min_price", "min_market_cap_bn", "min_avg_volume", "allow_stale"];
const LABELS = {
  min_dte: "Min days to expiry", max_dte: "Max days to expiry", min_otm: "Min out of the money (%)", max_otm: "Max out of the money (%)",
  min_delta: "Min absolute delta (0–100)", max_delta: "Max absolute delta (0–100)", min_monthly_yield: "Min 30-day yield (%)",
  min_open_interest: "Min open interest", max_spread: "Max bid/ask spread (%)", min_premium: "Min bid per share ($)",
};

async function setupScanner(root, params, openChain) {
  const controls = $("#opt-scan-controls", root), box = $("#opt-scan-results", root);
  controls.innerHTML = loading("Loading watchlists and presets…");
  const [catalog, lists] = await Promise.all([api.optionScanPresets(), api.watchlists()]);
  controls.innerHTML = `<form id="opt-scan-form" class="option-builder">
    <fieldset><legend>1. Choose what to sell</legend><div class="option-field-grid">
      <label>Watchlist <select name="watchlist_id" required><option value="">Choose a watchlist…</option>${lists.map((w) =>
        `<option value="${esc(w.id)}" ${String(w.id) === params.watchlist_id ? "selected" : ""}>${esc(w.name)} (${esc((w.count ?? 0) + (w.review_count ?? 0))})</option>`).join("")}</select></label>
      <label>Strategy <select name="strategy">${Object.entries(STRATEGIES).map(([key, text]) => `<option value="${key}">${text}</option>`).join("")}</select></label>
      <label>Starting preset <select name="preset"><option value="custom">Custom · no preset limits</option>${Object.entries(catalog.presets).map(([key, p]) =>
        `<option value="${esc(key)}" ${key === "flexible" ? "selected" : ""}>${esc(p.label)}</option>`).join("")}</select></label>
      <label>Exact expiration (optional) <input name="expiry" type="date"></label>
    </div><p id="opt-scan-desc" class="small muted"></p>${lists.length ? "" : '<p>Create a <a href="#/watchlists">watchlist</a> to start screening.</p>'}</fieldset>
    <fieldset><legend>2. Set your contract requirements</legend>
      <div class="option-field-grid" data-contract></div>
      <p class="small muted">Blank = no limit. Enter 30 for a delta of 0.30. The screen only looks for out-of-the-money contracts.</p>
      <div class="option-field-grid" data-income></div>
      <p class="small muted">Yield uses the bid, not the midpoint: bid ÷ put strike or stock price × 30 ÷ days to expiry. This is not a guaranteed fill or return.</p>
      <details><summary>Stock, valuation &amp; quote filters</summary><div class="option-field-grid" data-stock></div></details>
    </fieldset>
    <fieldset><legend>3. Check paper collateral (optional)</legend><div class="option-field-grid">
      <label>Paper portfolio <select name="portfolio_id"><option value="">No collateral check</option>${portfolioChoices(Number(params.portfolio_id))}</select></label>
      <label data-min-contracts hidden>Minimum contracts <input type="number" name="min_contracts" min="1" max="100" value="1" required></label>
      <label data-above-cost hidden><input type="checkbox" name="above_cost"> Require call strike at or above share cost</label>
    </div><p class="small muted" data-collateral-hint></p></fieldset>
    <div class="inline option-submit"><button type="submit" class="primary" ${lists.length ? "" : "disabled"}>Scan watchlist</button>
      <button type="button" name="reset" class="secondary">Reset to preset</button><span class="small muted">Matches are candidates for review, not recommendations.</span></div>
  </form>`;
  const form = $("#opt-scan-form", controls), input = (key) => form.elements.namedItem(key);
  const fields = () => catalog.fields.filter((f) => input("strategy").value === "CSP" || !["max_target_distance", "limit_strike_to_target"].includes(f.key));
  const collateral = () => {
    const enabled = !!input("portfolio_id").value, calls = input("strategy").value === "CC";
    $("[data-min-contracts]", form).hidden = input("min_contracts").disabled = !enabled;
    $("[data-above-cost]", form).hidden = !(enabled && calls);
    $("[data-collateral-hint]", form).textContent = !enabled ? "Without a portfolio, matches do not verify cash or shares." : calls ?
      "Counts shares not already reserved by short calls. Each standard contract requires 100 shares." :
      "Checks free cash against strike × 100 per contract, before fees. Each match is assessed independently.";
  };
  function populate() {
    const preset = catalog.presets[input("preset").value], values = preset?.filters[input("strategy").value] || {};
    $("#opt-scan-desc", form).textContent = preset?.description || "Start with blank limits. Stale quotes remain excluded unless you enable them.";
    const byKey = new Map(fields().map((f) => [f.key, f]));
    const make = (key) => {
      const f = byKey.get(key);
      if (!f) return "";
      const dte = key.endsWith("_dte"), pct = ["min_otm", "max_otm", "min_delta", "max_delta", "min_iv_rank", "max_target_distance"].includes(key);
      const text = esc(LABELS[key] || f.label);
      return f.boolean ? `<label class="option-check"><input name="${key}" type="checkbox" ${values[key] ? "checked" : ""}>${text}</label>` :
        `<label>${text}<input name="${key}" type="number" min="${dte ? 1 : 0}" ${dte || pct ? `max="${dte ? 1095 : 100}"` : ""} step="${dte ? 1 : "any"}" value="${esc(values[key] ?? "")}" placeholder="No limit"></label>`;
    };
    for (const [group, keys] of [["contract", CONTRACT_FIELDS], ["income", INCOME_FIELDS], ["stock", STOCK_FIELDS]]) $(`[data-${group}]`, form).innerHTML = keys.map(make).join("");
    collateral();
  }
  input("strategy").onchange = populate;
  input("preset").onchange = populate;
  input("portfolio_id").onchange = collateral;
  input("reset").onclick = populate;
  populate();
  let running = false;
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (running) return;
    const btn = event.submitter, pid = Number(input("portfolio_id").value) || null;
    const filters = Object.fromEntries(fields().map(({ key, boolean }) => [key, boolean ? input(key).checked : (input(key).value === "" ? null : input(key).valueAsNumber)]));
    for (const pair of [["dte", "Days to expiry"], ["delta", "Delta"], ["otm", "Strike distance"], ["strike", "Strike"]]) {
      const lo = filters[`min_${pair[0]}`], hi = filters[`max_${pair[0]}`];
      if (lo != null && hi != null && lo > hi) { box.textContent = `${pair[1]}: minimum cannot exceed maximum.`; return; }
    }
    const body = { strategy: input("strategy").value, preset: input("preset").value === "custom" ? "flexible" : input("preset").value,
      watchlist_id: Number(input("watchlist_id").value), portfolio_id: pid, expiry: input("expiry").value.replaceAll("-", "") || null,
      filters, min_contracts: pid ? input("min_contracts").valueAsNumber : 1,
      above_cost: !!pid && input("strategy").value === "CC" && input("above_cost").checked };
    running = true; btn.disabled = true;
    box.textContent = "Starting watchlist scan…";
    try {
      let job = await api.customWatchlistScan(body);
      while (job.state === "running" && root.isConnected) {
        box.textContent = `Scanned ${job.scanned} of ${job.total} tickers${job.current ? ` · checking ${job.current}` : ""}…`;
        await new Promise((resolve) => setTimeout(resolve, 1100));
        if (!root.isConnected) return;
        job = await api.customWatchlistStatus(job.id);
      }
      if (job.state === "error") throw new Error(job.error);
      if (root.isConnected) drawScan(box, job, pid, openChain);
    } catch (e) { box.textContent = e.message; }
    finally { running = false; btn.disabled = false; }
  };
}

function drawScan(box, scan, pid, openChain) {
  const matched = scan.coverage.filter((r) => r.matches).length, incomplete = scan.coverage.filter((r) => r.incomplete).length;
  box.innerHTML = `<div class="option-results"><h3>${esc(scan.watchlist)} · ${STRATEGIES[scan.strategy]}</h3>
    <div class="kpis"><div class="kpi"><span>Stocks with matches</span><b>${matched} / ${scan.total}</b></div>
    <div class="kpi"><span>Matching contracts</span><b>${scan.matches}</b></div><div class="kpi"><span>Contracts checked</span><b>${scan.checked}</b></div></div>
    ${incomplete ? `<p class="note">Incomplete quote or expiration coverage for ${incomplete} ticker(s). See coverage below.</p>` : ""}
    ${scan.picks.length < scan.matches ? `<p class="small muted">Showing up to 100 contracts per ticker and 500 overall, ranked by bid yield.</p>` : ""}
    ${!pid ? '<p class="small muted">No paper collateral check was requested.</p>' : ""}<p class="small muted option-scroll-hint">Scroll the table to see all columns and open the chain.</p><div data-match-table></div></div>`;
  $("[data-match-table]", box).appendChild(table([
    { key: "symbol", label: "Stock" }, { key: "expiry", label: "Expiry", render: (r) => fmt.expiry(r.expiry) }, { key: "dte", label: "Days" },
    { key: "strike", label: "Strike", render: (r) => fmt.money(r.strike) + (r.stale ? ' <span class="badge na">stale</span>' : "") },
    { key: "otm_pct", label: "OTM", render: (r) => fmt.pct(r.otm_pct) }, { key: "delta", label: "Delta", render: (r) => fmt.num(r.delta, 2) },
    { key: "bid", label: "Bid / share", render: (r) => fmt.money(r.bid) }, { key: "monthly_yield", label: "30-day bid yield", render: (r) => fmt.pct(r.monthly_yield, 2) },
    { key: "spread_pct", label: "Spread", render: (r) => fmt.pct(r.spread_pct) }, { key: "open_interest", label: "Open interest", render: (r) => fmt.num(r.open_interest, 0) },
    ...(pid ? [{ key: "max_contracts", label: "Capacity" }] : []),
    { key: "source", label: "Source" }, { key: "actions", label: "", render: () => '<button type="button" class="secondary small" data-action="chain">Open chain</button>' },
  ], scan.picks, { actions: { chain: openChain }, initialSort: { key: "monthly_yield", desc: true }, empty: scan.total ? "No contracts matched your rules." : "This watchlist is empty." }));
  box.insertAdjacentHTML("beforeend", `<details class="option-coverage" ${scan.matches ? "" : "open"}><summary>Ticker-by-ticker coverage</summary><ul>${scan.coverage.map((r) =>
    `<li><strong>${esc(r.symbol)}</strong> · ${r.matches} matches · ${r.expiries} expiries checked${r.notes.length ? ` · ${r.notes.map(esc).join(" ")}` : ""}</li>`).join("")}</ul></details>`);
}

async function loadExpirations(root, symbol) {
  if (!symbol) return;
  const exps = await api.expirations(symbol).catch(() => []);
  if ($("#opt-symbol", root).value.trim().toUpperCase() !== symbol.toUpperCase() || root._chain?.symbol === symbol.toUpperCase()) return;
  $("#opt-exp", root).innerHTML = `<option value="">Nearest ~30 days</option>` +
    exps.map((e) => `<option value="${e}">${fmt.expiry(e)}</option>`).join("");
}

async function loadChain(root, symbol, selectedExpiry = null) {
  const box = $("#opt-chain", root);
  box.innerHTML = loading(`Loading ${symbol} chain…`);
  root._chain = null;
  const generation = root._chainGeneration = (root._chainGeneration || 0) + 1;
  const expiry = selectedExpiry || $("#opt-exp", root).value || null;
  let c;
  try { c = await api.chain(symbol, expiry, $("#opt-width", root).value); }
  catch (e) { if (generation === root._chainGeneration) box.textContent = e.message; return; }
  if (generation !== root._chainGeneration) return;
  root._chain = c;
  if (c.expirations?.length) {
    const available = [...new Set([...c.expirations, c.expiry].filter(Boolean))].sort();
    $("#opt-exp", root).innerHTML = '<option value="">Nearest ~30 days</option>' + available.map((e) =>
      `<option value="${esc(e)}" ${e === c.expiry ? "selected" : ""}>${fmt.expiry(e)}</option>`).join("");
  }
  drawChain(root, c);
}

function drawChain(root, c) {
  const right = $("#opt-right", root).value;
  const rows = (c.rows || []).filter((r) => !right || r.right === right);
  const box = $("#opt-chain", root);
  box.innerHTML = `<h3>${esc(c.symbol)} <span class="muted">${fmt.money(c.spot)}</span></h3><p class="small muted"><b>${fmt.expiry(c.expiry)}</b> · ${c.dte} days to expiry · ${rows.length} contracts · ${esc(c.source)}</p>
    <label class="small"><input type="checkbox" data-chain-greeks ${root._chainGreeks ? "checked" : ""}> Show greeks &amp; pricing details</label>`;
  $("[data-chain-greeks]", box).onchange = (e) => { root._chainGreeks = e.target.checked; drawChain(root, c); };
  const columns = chainCols().filter((col) => root._chainGreeks || !["theta", "prob_itm", "yield_pct", "annualized_pct", "breakeven", "iv", "mid", "spread_pct"].includes(col.key));
  const selected = rows.find((r) => r.strike === root._selectedStrike);
  if (selected) box.insertAdjacentHTML("beforeend", `<p class="note">From your scan: <strong>${fmt.money(selected.strike)} ${selected.right === "P" ? "put" : "call"}</strong> · bid ${fmt.money(selected.bid)} · ask ${fmt.money(selected.ask)}</p>`);
  else if (root._selectedStrike) box.insertAdjacentHTML("beforeend", `<p class="note">The ${fmt.money(root._selectedStrike)} strike from your scan is not shown. Try widening the strike window or reloading quotes.</p>`);
  box.appendChild(table(columns, rows, {
    initialSort: { key: "strike", desc: false },
    actions: { sell: (r, b) => order(r, "SELL", b), buy: (r, b) => order(r, "BUY", b) },
  }));
}

const chainCols = () => [
  { key: "right", label: "", render: (r) => (r.right === "P" ? "Put" : "Call") },
  { key: "strike", label: "Strike", cls: "num", render: (r) => `<b>${fmt.num(r.strike)}</b>${r.stale ? ' <span class="badge na" title="kept from last good snapshot">stale</span>' : ""}` },
  { key: "otm_pct", label: "OTM", cls: "num", render: (r) => fmt.pct(r.otm_pct) },
  { key: "bid", label: "Bid", cls: "num", render: (r) => fmt.num(r.bid) },
  { key: "ask", label: "Ask", cls: "num", render: (r) => fmt.num(r.ask) },
  { key: "mid", label: "Mid", cls: "num", render: (r) => fmt.num(r.mid) },
  { key: "spread_pct", label: "Spread", cls: "num", render: (r) => fmt.pct(r.spread_pct) },
  { key: "iv", label: "IV", cls: "num", render: (r) => fmt.pct(r.iv) },
  { key: "delta", label: "Δ", cls: "num", render: (r) => fmt.num(r.delta, 3) },
  { key: "theta", label: "Θ", cls: "num", render: (r) => fmt.num(r.theta, 3) },
  { key: "prob_itm", label: "P(ITM)", cls: "num", render: (r) => fmt.pct(r.prob_itm) },
  { key: "yield_pct", label: "Yield", cls: "num", render: (r) => fmt.pct(r.yield_pct, 2) },
  { key: "annualized_pct", label: "Annualised", cls: "num", render: (r) => fmt.pct(r.annualized_pct) },
  { key: "breakeven", label: "Breakeven", cls: "num", render: (r) => fmt.money(r.breakeven) },
  { key: "open_interest", label: "OI", cls: "num", render: (r) => fmt.num(r.open_interest, 0) },
  { key: "_a", label: "", render: () => `<button class="small primary" data-action="sell">Sell</button> <button class="small secondary" data-action="buy">Buy</button>` },
];

function portfolioChoices(selected) {
  return state.portfolios.map((p) => `<option value="${p.id}" ${p.id === selected ? "selected" : ""}>${esc(p.name)}</option>`).join("");
}

function showOpportunities(box, result, pid, review) {
  box.innerHTML = `<p>${result.watchlist_id ? "Selected watchlist" : ""}${result.watchlist_id ? " · " : ""}${result.picks.length} qualifying contracts · ${result.scanned} tickers checked.</p>`;
  box.appendChild(table([
    { key: "symbol", label: "Ticker" }, { key: "strategy", label: "Setup" },
    { key: "expiry", label: "Expiry", render: (r) => fmt.expiry(r.expiry) },
    { key: "dte", label: "DTE" }, { key: "strike", label: "Strike", render: (r) => fmt.money(r.strike) },
    { key: "target_level", label: "Buy target", render: (r) => fmt.money(r.target_level) },
    { key: "delta", label: "Delta", render: (r) => fmt.num(r.delta, 2) },
    { key: "bid", label: "Bid", render: (r) => fmt.money(r.bid, 2) },
    { key: "monthly_yield", label: "30-day bid yield", render: (r) => fmt.pct(r.monthly_yield, 2) },
    { key: "max_contracts", label: "Capacity per row" },
    { key: "actions", label: "", render: (r) => review
      ? '<button class="small secondary" data-action="sell">Review paper sell</button>'
      : `<a href="#/options/${encodeURIComponent(r.symbol)}?${esc(new URLSearchParams({ portfolio_id: pid,
        expiry: r.expiry, strategy: r.strategy, strike: r.strike,
        ...(result.watchlist_id ? { watchlist_id: result.watchlist_id } : {}) }).toString())}">Review contract</a>` },
  ], result.picks, { empty: "No qualifying setups", actions: { sell: (r, b) => order(r, "SELL", b, pid) } }));
  const skipped = Object.entries(result.skips);
  if (skipped.length) box.insertAdjacentHTML("beforeend", `<details><summary>Why tickers were skipped (${skipped.length})</summary><ul>${
    skipped.map(([sym, reason]) => `<li>${esc(sym)}: ${esc(reason)}</li>`).join("")}</ul></details>`);
}

const PRESET_LABELS = {
  dte_min: "Min days to expiry", dte_max: "Max days to expiry", max_spread: "Max bid/ask spread %",
  put_below_min: "Put target min % below spot", put_below_max: "Put target max % below spot",
  put_under_target: "Put strike max % under target", put_delta_max: "Put max delta", put_yield: "Put min yield % / 30 days",
  call_above_min: "Call strike min % above spot", call_above_max: "Call strike search max % above spot",
  call_delta_min: "Call min delta", call_delta_max: "Call max delta", call_yield: "Call min yield % / 30 days",
  call_yield_index: "Index call min yield % / 30 days",
};

async function setupWatchlistScan(root, params) {
  const controls = $("[data-controls]", root), box = $("[data-results]", root);
  if (!state.portfolios.length) { controls.textContent = "Create a paper portfolio first."; return; }
  const lists = await api.watchlists();
  controls.innerHTML = `<form class="inline"><label>Portfolio <select name="portfolio">${portfolioChoices(Number(params.portfolio_id))}</select></label>
    <label>Watchlist <select name="watchlist"><option value="">All watchlists</option>${lists.map((w) =>
      `<option value="${w.id}">${esc(w.name)}</option>`).join("")}</select></label>
    <button class="primary">Scan watchlist(s)</button>
    <button type="button" class="secondary" data-monitor>Save alert scope</button>
    <label><input type="checkbox" name="monitor" disabled> Monitor during US market hours</label>
    <span data-monitor-status class="small muted" role="status"></span></form>
    <details><summary>Screen presets · saved per portfolio</summary><form class="inline" data-presets>${
      Object.entries(PRESET_LABELS).map(([key, label]) =>
        `<label>${label} <input type="number" name="${key}" min="0" step="any" required></label>`).join("")}
      <button class="secondary">Save presets</button>
      <button type="button" class="secondary" data-reset>Reset to defaults</button></form></details>`;
  const form = $("form", controls), presetForm = $("[data-presets]", controls);
  const fillPresets = (values) => Object.entries(values).forEach(([k, v]) => { presetForm.elements.namedItem(k).value = v; });
  const [portfolio, watchlist, monitor] = ["portfolio", "watchlist", "monitor"].map((name) => form.elements.namedItem(name));
  const pid = () => Number(portfolio.value), wid = () => Number(watchlist.value) || null;
  const hint = $("[data-monitor-status]", form), alertButton = $("[data-monitor]", form);
  let generation = 0;
  const alive = (id) => root.isConnected && id === generation;
  async function follow(job, id, selected) {
    while (alive(id) && job.state === "running") {
      box.textContent = "Scan is running in the background…";
      await new Promise((resolve) => setTimeout(resolve, 1500));
      if (!alive(id)) return;
      job = await api.watchlistOptionStatus(selected);
    }
    if (!alive(id)) return;
    if (job.state === "done") showOpportunities(box, job, selected, false);
    else box.textContent = job.error || "Run a scan to see results.";
  }
  async function refresh() {
    const id = ++generation, selected = pid();
    monitor.disabled = alertButton.disabled = true;
    box.textContent = "Loading scanner status…";
    try {
      const job = await api.watchlistOptionStatus(selected);
      if (!alive(id)) return;
      fillPresets(job.presets);
      monitor.checked = job.alerts_enabled;
      watchlist.value = job.alert_watchlist_id ?? "";
      hint.textContent = job.alerts_enabled && watchlist.selectedIndex === -1
        ? "Saved watchlist was deleted; choose a new scope or turn alerts off." : "";
      monitor.disabled = alertButton.disabled = false;
      await follow(job, id, selected);
    } catch (e) { if (alive(id)) box.textContent = e.message; }
  }
  portfolio.onchange = refresh;
  const savePresets = (button, values) => run(button, async () => {
    const selected = pid(), job = await api.watchlistOptionPresets(selected, values);
    if (selected !== pid()) return;
    fillPresets(job.presets);
    toast("Screen presets saved. Scan again to apply them.");
  });
  presetForm.onsubmit = (e) => {
    e.preventDefault();
    savePresets(e.submitter, Object.fromEntries([...new FormData(presetForm)].map(([k, v]) => [k, Number(v)])));
  };
  $("[data-reset]", presetForm).onclick = (e) => savePresets(e.target, null);
  alertButton.onclick = (e) => run(e.target, async () => {
    if (watchlist.selectedIndex === -1 && monitor.checked) throw new Error("Select an alert scope first.");
    const selected = pid();
    await api.watchlistOptionAlerts(selected, monitor.checked, wid());
    if (selected === pid()) hint.textContent = monitor.checked ? "Monitoring scope saved." : "Monitoring is off.";
  });
  form.onsubmit = (e) => {
    e.preventDefault();
    if (watchlist.selectedIndex === -1) return toast("Select a watchlist scope first.", "error");
    const id = ++generation, selected = pid();
    run(e.submitter, async () => {
      try { const job = await api.watchlistOptionScan(selected, wid()); await follow(job, id, selected); }
      catch (error) { if (alive(id)) box.textContent = error.message; }
    });
  };
  await refresh();
}

async function loadSuggestions(root, symbol, pid = Number($("#opt-review-portfolio", root)?.value), contract = {}) {
  if (!symbol || !pid) return toast("Enter a ticker and select a paper portfolio", "error");
  if (!state.portfolios.some((p) => p.id === pid)) return toast("This paper portfolio no longer exists", "error");
  const box = $("#opt-suggestions", root);
  const generation = root._reviewGeneration = (root._reviewGeneration || 0) + 1;
  box.className = "card";
  box.innerHTML = loading("Checking current portfolio capacity and quotes…");
  try {
    const result = await api.optionReview(symbol.toUpperCase(), pid, contract);
    if (generation !== root._reviewGeneration) return;
    showOpportunities(box, result, pid, true);
    box.insertAdjacentHTML("afterbegin", `<h3>${esc(symbol.toUpperCase())} · Portfolio review</h3>
      <p class="muted">Check the chart, earnings date, assignment price and available collateral before placing an order. Each row is evaluated independently.</p>`);
  } catch (e) { if (generation === root._reviewGeneration) box.textContent = e.message; }
}

function order(r, side, btn, pid) {
  if (!state.portfolios.length) return toast("Create a portfolio first", "error");
  const m = modal("Confirm paper order", `<form class="grid">
    <p>${esc(side)} ${esc(r.symbol)} ${fmt.expiry(r.expiry)} ${fmt.money(r.strike)} ${r.right === "P" ? "put" : "call"}.
    Fill simulated from a usable quote. No order is sent to IBKR.</p>
    <label>Portfolio <select name="portfolio" ${pid ? "disabled" : ""}>${portfolioChoices(pid)}</select></label>
    <label>Contracts <input name="count" type="number" min="1" step="1" ${pid ? `max="${r.max_contracts}"` : ""} value="1" required></label>
    <button class="primary">Place paper order</button>
    <p role="status" class="neg"></p></form>`);
  const form = $("form", m.el), status = $("[role=status]", m.el), submit = $("button.primary", form);
  form.onsubmit = async (e) => {
    e.preventDefault();
    submit.disabled = true;
    const n = form.elements.namedItem("count").valueAsNumber;
    try {
      const res = await api.optionOrder(Number(form.elements.namedItem("portfolio").value),
        { symbol: r.symbol, expiry: r.expiry, strike: r.strike, right: r.right, side, contracts: n });
      m.close();
      toast(`Paper fill: ${side} ${n}× ${r.strike}${r.right} @ ${fmt.money(res.trade.price, 2)}`, "ok");
    } catch (error) { status.textContent = error.message; }
    finally { submit.disabled = false; }
  };
}
