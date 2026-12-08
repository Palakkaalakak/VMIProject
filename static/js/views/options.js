// Options: chain (calls/puts around spot) with greeks + yields, VMI covered-call / cash-secured-put suggestions,
// paper orders. Rows never disappear: the backend merges with the last good snapshot (stale rows are flagged).
import { api } from "../api.js";
import { $, esc, fmt, loading, modal, run, table, toast } from "../ui.js";
import { state, refreshPortfolios } from "../state.js";

export async function render(root, params = {}) {
  if (!state.portfolios.length) await refreshPortfolios();
  root.innerHTML = `
    <section class="card">
      <form id="opt-form" class="inline">
        <input id="opt-symbol" placeholder="Ticker" value="${esc(params.symbol || "")}" required>
        <select id="opt-exp"><option value="">nearest ~30 DTE</option></select>
        <select id="opt-right"><option value="P">Puts (CSP)</option><option value="C">Calls (CC)</option><option value="">Both</option></select>
        <label>Strike window <select id="opt-width"><option value="0.15">±15%</option><option value="0.3" selected>±30%</option><option value="0.5">±50%</option></select></label>
        <button class="primary">Load chain</button>
        <button type="button" id="opt-suggest" class="secondary">Review this ticker</button>
        <a class="button" href="#/optionbook">Option book (saved payoff graphs)</a>
      </form>
      <p class="small muted">VMI rules: sell cash-secured puts at strikes on your buy levels / below IV on stocks you want to own; covered calls only above your cost and IV-relevant resistance.</p>
    </section>
    <section class="card" id="opt-watchlists">
      <h3>Options opportunities · paper portfolio</h3>
      <p class="muted">Review liquid contracts at planned stock entry prices or on slower-growing holdings with shares available. A scan or alert never places an order.</p>
      <div data-controls></div><div data-results aria-live="polite"></div>
    </section>
    <details id="opt-scan-panel" class="card">
      <summary>Options scanner · editable presets</summary>
      <div id="opt-scan-controls" class="muted"></div>
      <div id="opt-scan-results" aria-live="polite"></div>
    </details>
    <section id="opt-suggestions"></section>
    <section class="card"><div id="opt-chain" class="muted">Enter a ticker.</div></section>`;
  const form = $("#opt-form", root);
  const sym = () => $("#opt-symbol", root).value.trim().toUpperCase();
  form.addEventListener("submit", (e) => { e.preventDefault(); run(e.submitter, () => loadChain(root, sym())); });
  $("#opt-symbol", root).addEventListener("change", () => {
    $("#opt-exp", root).value = "";
    loadExpirations(root, sym());
  });
  $("#opt-right", root).addEventListener("change", () => root._chain && drawChain(root, root._chain));
  $("#opt-suggest", root).addEventListener("click", (e) => run(e.target, () => loadSuggestions(root, sym())));
  const panel = $("#opt-scan-panel", root);
  panel.addEventListener("toggle", async () => {
    if (panel.open && !panel.dataset.ready) {
      panel.dataset.ready = "loading";
      try { await setupScanner(root, sym); panel.dataset.ready = "yes"; }
      catch (e) {
        delete panel.dataset.ready;
        $("#opt-scan-controls", root).textContent = `Could not load presets: ${e.message}. Close and reopen to retry.`;
      }
    }
  });
  setupWatchlistScan(root, params).catch((e) => { $("[data-results]", root).textContent = e.message; });
  if (params.symbol && params.portfolio_id) {
    const contract = params.expiry && params.strategy && params.strike
      ? { expiry: params.expiry, strategy: params.strategy, strike: params.strike } : {};
    if (params.watchlist_id) contract.watchlist_id = params.watchlist_id;
    if (contract.strategy) $("#opt-right", root).value = contract.strategy === "CSP" ? "P" : "C";
    loadSuggestions(root, params.symbol, Number(params.portfolio_id), contract).catch((e) => toast(e.message, "error"));
    loadExpirations(root, params.symbol).then(() => {
      if (contract.expiry) $("#opt-exp", root).value = contract.expiry;
    });
  } else if (params.symbol) {
    loadChain(root, params.symbol.toUpperCase()).catch((e) => toast(e.message, "error"));
  }
}

async function setupScanner(root, symbol) {
  const controls = $("#opt-scan-controls", root);
  controls.innerHTML = loading("Loading scanner presets…");
  const [catalog, watchlists] = await Promise.all([api.optionScanPresets(), api.watchlists().catch(() => [])]);
  controls.innerHTML = `<form id="opt-scan-form">
    <div class="inline">
      <label>Strategy <select name="strategy"><option value="CSP">Cash-secured puts</option><option value="CC">Covered calls</option></select></label>
      <label>Preset <select name="preset">${Object.entries(catalog.presets).map(([key, p]) =>
        `<option value="${esc(key)}" ${key === "balanced" ? "selected" : ""}>${esc(p.label)}</option>`).join("")}</select></label>
      <button type="button" name="reset" class="secondary">Reset filters to preset</button>
      <button class="primary">Scan ticker</button>
    </div>
    <p class="small" id="opt-scan-desc"></p>
    <div class="inline">
      <label>Expiry <select name="expiry_mode"><option value="auto">Auto: one expiry near 37 DTE</option><option value="selected">Use chain expiry above</option></select></label>
      <label>Watchlist <select name="watchlist_id"><option value="">First matching watchlist</option>${watchlists.map((w) =>
        `<option value="${esc(w.id)}">${esc(w.name)}</option>`).join("")}</select></label>
      <label id="opt-buy-target">Buy target ($) <input name="buy_target" type="number" min="0" step="any" placeholder="Watchlist"></label>
      <label>Intrinsic value ($) <input name="intrinsic_value" type="number" min="0" step="any" placeholder="Watchlist"></label>
      <label>IV rank override <input name="iv_rank" type="number" min="0" max="100" step="any" placeholder="IB history"></label>
    </div>
    <p class="small">Edit any filter below. Clear a numeric field to turn that filter off. IV rank is based on the underlying’s 52-week implied-volatility range, not a contract’s IV.</p>
    <div class="inline" id="opt-scan-fields"></div>
    <p class="small">Screens quoted contracts only. Check the chart setup, company quality, earnings, cash or shares and call cost basis separately. Results are not orders.</p>
  </form>`;
  const form = $("#opt-scan-form", root);
  const input = (key) => form.elements.namedItem(key);
  const putOnly = (key) => ["max_target_distance", "limit_strike_to_target"].includes(key);
  const fields = () => catalog.fields.filter((f) => input("strategy").value === "CSP" || !putOnly(f.key));
  function populate() {
    const preset = catalog.presets[input("preset").value];
    const values = preset.filters[input("strategy").value];
    $("#opt-scan-desc", root).textContent = preset.description;
    $("#opt-buy-target", root).hidden = input("strategy").value !== "CSP";
    $("#opt-scan-fields", root).innerHTML = fields().map(({ key, label, boolean }) => `<label>${esc(label)} <input
      name="${esc(key)}" ${boolean ? `type="checkbox" ${values[key] ? "checked" : ""}` :
        `type="number" min="0" step="${key.endsWith("_dte") ? "1" : "any"}" value="${esc(values[key] ?? "")}" placeholder="Off"`}></label>`).join("");
  }
  input("strategy").addEventListener("change", populate);
  input("preset").addEventListener("change", populate);
  input("reset").addEventListener("click", populate);
  populate();
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const ticker = symbol();
    if (!ticker) return toast("Enter a ticker above", "error");
    const box = $("#opt-scan-results", root);
    const number = (key) => input(key).value === "" ? null : input(key).valueAsNumber || Number(input(key).value);
    const expiry = input("expiry_mode").value === "selected" ? $("#opt-exp", root).value : null;
    if (expiry === "") return toast("Choose a chain expiration above or use Auto", "error");
    const body = {
      strategy: input("strategy").value, preset: input("preset").value, expiry,
      watchlist_id: input("watchlist_id").value ? Number(input("watchlist_id").value) : null,
      buy_target: input("strategy").value === "CSP" ? number("buy_target") : null,
      intrinsic_value: number("intrinsic_value"), iv_rank: number("iv_rank"),
      filters: Object.fromEntries(fields().map(({ key, boolean }) => [key, boolean ? input(key).checked : number(key)])),
    };
    run(event.submitter, async () => {
      box.innerHTML = loading(`Scanning ${ticker}…`);
      try { drawScan(box, await api.scanOptions(ticker, body)); }
      catch (e) { box.textContent = e.message; }
    });
  });
}

function drawScan(box, scan) {
  box.innerHTML = `<h3>${esc(scan.symbol)} · ${esc(scan.strategy)}${scan.expiry ? ` · ${fmt.expiry(scan.expiry)} (${scan.dte} DTE)` : ""}</h3>
    <p class="small">${scan.picks.length} matches / ${scan.checked} contracts checked${scan.source ? ` · ${esc(scan.source)}` : ""}
    ${scan.iv_rank != null ? ` · underlying IV rank ${fmt.num(scan.iv_rank, 1)}` : ""}
    ${scan.target_distance_pct != null ? ` · ${fmt.num(scan.target_distance_pct, 1)}% above buy target` : ""}</p>
    ${scan.notes.map((note) => `<p class="note">${esc(note)}</p>`).join("")}`;
  if (!scan.picks.length) return;
  const cols = chainCols();
  cols.splice(cols.findIndex((c) => c.key === "annualized_pct"), 0,
    { key: "monthly_yield", label: "30-day yield", cls: "num", render: (r) => fmt.pct(r.monthly_yield, 2) });
  box.appendChild(table(cols, scan.picks, {
    initialSort: { key: "monthly_yield", desc: true },
    actions: { sell: (r, b) => order(r, "SELL", b), buy: (r, b) => order(r, "BUY", b) },
  }));
}

async function loadExpirations(root, symbol) {
  if (!symbol) return;
  const exps = await api.expirations(symbol).catch(() => []);
  $("#opt-exp", root).innerHTML = `<option value="">nearest ~30 DTE</option>` +
    exps.map((e) => `<option value="${e}">${fmt.expiry(e)}</option>`).join("");
}

async function loadChain(root, symbol) {
  const box = $("#opt-chain", root);
  box.innerHTML = loading(`Loading ${symbol} chain…`);
  const t0 = performance.now();
  const c = await api.chain(symbol, $("#opt-exp", root).value || null, $("#opt-width", root).value);
  c._clientMs = Math.round(performance.now() - t0);
  root._chain = c;
  if (!$("#opt-exp", root).value && c.expirations?.length && $("#opt-exp", root).options.length <= 1) {
    $("#opt-exp", root).innerHTML = c.expirations.map((e) => `<option value="${e}" ${e === c.expiry ? "selected" : ""}>${fmt.expiry(e)}</option>`).join("");
  }
  drawChain(root, c);
}

function drawChain(root, c) {
  const right = $("#opt-right", root).value;
  const rows = (c.rows || []).filter((r) => !right || r.right === right);
  const box = $("#opt-chain", root);
  box.innerHTML = `<p class="small">${esc(c.symbol)} spot <b>${fmt.money(c.spot)}</b> · expiry <b>${fmt.expiry(c.expiry)}</b> (${c.dte} DTE) ·
    source ${esc(c.source)} · ${rows.length} rows · server ${c.ms} ms / total ${c._clientMs} ms</p>`;
  box.appendChild(table(chainCols(), rows, {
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

async function loadSuggestions(root, symbol, pid = Number($("[name=portfolio]", root)?.value), contract = {}) {
  if (!symbol || !pid) return toast("Enter a ticker and select a paper portfolio", "error");
  if (!state.portfolios.some((p) => p.id === pid)) return toast("This paper portfolio no longer exists", "error");
  const box = $("#opt-suggestions", root);
  box.className = "card";
  box.innerHTML = loading("Checking current portfolio capacity and quotes…");
  try {
    const result = await api.optionReview(symbol.toUpperCase(), pid, contract);
    showOpportunities(box, result, pid, true);
    box.insertAdjacentHTML("afterbegin", `<h3>${esc(symbol.toUpperCase())} · Portfolio review</h3>
      <p class="muted">Check the chart, earnings date, assignment price and available collateral before placing an order. Each row is evaluated independently.</p>`);
  } catch (e) { box.textContent = e.message; }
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
