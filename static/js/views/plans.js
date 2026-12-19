// Plans (#/plans/ID): sizing + automation settings of a portfolio and the tranche plan of every stock (buy levels,
// sell levels, auto or alert-only). Levels hit while the app/IBKR was off are back-filled from daily bars.
import { api } from "../api.js";
import { $, esc, fmt, loading, modal, run, table, toast } from "../ui.js";
import { refreshPortfolios, state } from "../state.js";
import { sizeSelect } from "../sizes.js";

export async function render(root, params = {}) {
  await refreshPortfolios();
  const id = params.id ? +params.id : state.portfolios[0]?.id;
  if (!id) { root.innerHTML = `<div class="card">Create a portfolio first.</div>`; return; }
  root.innerHTML = `<div class="card"><div class="inline"><h2>Plans &amp; order sizing</h2>
      <select id="pl-pf">${state.portfolios.map((p) => `<option value="${p.id}" ${p.id === id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
      <a href="#/portfolios/${id}">← portfolio</a> <a href="#/ledger/${id}">Ledger</a></div></div><div id="pl-body">${loading()}</div>`;
  $("#pl-pf", root).addEventListener("change", (e) => (location.hash = `#/plans/${e.target.value}`));
  await draw(root, id);
}

async function draw(root, id) {
  const [d, wls] = await Promise.all([api.plans(id), api.watchlists()]);
  const c = d.settings;
  const maxBackdate = d.max_backdate_days;
  const options = (selected = null) => wls.map((w) => `<option value="${w.id}" ${selected === w.id ? "selected" : ""}>${esc(w.name)} (${w.count ?? "—"})</option>`).join("");
  $("#pl-body", root).innerHTML = `
    <div class="plan-paths">
      <section class="card plan-path">
        <span class="plan-kicker">MANUAL ORDERS</span><h3>Calculate my order size</h3>
        <p class="muted">VMI suggests shares and tranche sizes on the stock’s Analysis page. You decide when to submit the paper order.</p>
        <div class="plan-allocation"><strong>${fmt.money(d.full_allocation.full, 0)}</strong><span>per full position · ${esc(d.full_allocation.basis)}</span></div>
        <button type="button" class="secondary" id="pl-size-open">Set sizing defaults</button>
      </section>
      <section class="card plan-path plan-path-auto">
        <span class="plan-kicker">AUTOMATIC PAPER ORDERS</span><h3>Buy at support levels</h3>
        <p class="muted">Turn a watchlist’s saved supports into buy tranches. Or enter your own prices for a single stock.</p>
        <div class="inline plan-actions"><button type="button" class="primary" id="pl-auto">Open auto-plan creator</button><button type="button" class="secondary" id="pl-new">Set my own levels</button></div>
        <p class="small muted">Plans that follow the portfolio default: <b>${c.auto_trade ? "Auto-fill" : "Alert only"}</b>. Individual plans can override it.</p>
      </section>
    </div>
    <section class="card"><details id="pl-size"><summary><b>Sizing and automation defaults</b></summary>
      <form id="pl-set" class="plan-settings">
        <fieldset><legend>Order sizing</legend><p class="small muted">Shared by manual order suggestions and automatic plans unless the plan overrides allocation.</p>
        <div class="grid">
          <label>Position size from <select name="sizing_mode">
            <option value="watchlist" ${c.sizing_mode === "watchlist" ? "selected" : ""}>Equity ÷ watchlist stocks</option>
            <option value="target" ${c.sizing_mode === "target" ? "selected" : ""}>Equity ÷ target positions</option>
            <option value="manual" ${c.sizing_mode === "manual" ? "selected" : ""}>Fixed dollar amount</option></select></label>
          <label data-sizing="target">Target positions <input name="target_positions" type="number" min="1" required value="${c.target_positions}"></label>
          <label data-sizing="manual">Dollars per full position <input name="manual_allocation" type="number" min="0.01" step="any" value="${c.manual_allocation ?? ""}"></label>
          <label>Linked watchlist <select name="watchlist_id"><option value="">None</option>${options(c.watchlist_id)}</select></label>
          <label>Tranche count <select name="dynamic_tranches"><option value="true" ${c.dynamic_tranches !== false ? "selected" : ""}>Follow the stock’s levels</option><option value="false" ${c.dynamic_tranches === false ? "selected" : ""}>Fixed count</option></select></label>
          <label>Default count (also used without levels) <input name="tranches" type="number" min="1" max="10" required value="${c.tranches}"></label>
        </div></fieldset>
        <fieldset><legend>Automation defaults</legend><div class="grid">
          <label>When a plan follows the portfolio <select name="auto_trade"><option value="false" ${c.auto_trade ? "" : "selected"}>Notify me only</option><option value="true" ${c.auto_trade ? "selected" : ""}>Fill eligible paper orders</option></select></label>
          <label>When cash is below a planned tranche <select name="leftover_cash_mode">
            <option value="first" ${c.leftover_cash_mode !== "split" ? "selected" : ""}>Use it on the first eligible support</option>
            <option value="split" ${c.leftover_cash_mode === "split" ? "selected" : ""}>Split it equally among eligible stocks</option></select>
            <small>For automatic buys and the Backdater. The split uses one support per stock in the same check or historical session. Position limits and put collateral still apply.</small></label>
          <label>Live checks during regular hours only <select name="market_hours_only"><option value="true" ${c.market_hours_only ? "selected" : ""}>Yes</option><option value="false" ${c.market_hours_only ? "" : "selected"}>No</option></select></label>
          <label>Weekdays between buys at the same tranche <input name="tranche_cooldown_days" type="number" min="0" max="30" required value="${c.tranche_cooldown_days ?? 3}"><small>0 allows buys on consecutive sessions. The same level can fill at most once per session.</small></label>
          <label>Weekdays between buys at the second-last tranche <input name="second_last_cooldown_days" type="number" min="0" max="30" value="${c.second_last_cooldown_days ?? ""}"><small>Blank uses the wait above. Applies to each stock's second-lowest buy level (3rd of 4, 4th of 5).</small></label>
          <label><input name="first_tranche_twice" type="checkbox" ${c.first_tranche_twice ? "checked" : ""}> Fill the first tranche only twice<small>Each stock's highest buy level can be bought at most 2 times until the position is fully sold.</small></label>
          <label>Calendar days with no buys after a rebalance trim <input name="rebalance_cooldown_days" type="number" min="0" max="365" required value="${c.rebalance_cooldown_days}"><small>Applies to the trimmed ticker only. 0 disables the window.</small></label>
          <label>Recover offline fills routinely <select name="backfill"><option value="true" ${c.backfill ? "selected" : ""}>Yes (backdated)</option><option value="false" ${c.backfill ? "" : "selected"}>No</option></select></label>
        </div></fieldset>
        <button class="primary">Save defaults</button>
      </form>
    </details></section>
    <section class="card">
      <div class="inline"><h3>Stock plans <span class="muted">(${d.plans.length})</span></h3><span class="spacer"></span>
        <button type="button" id="pl-import" class="small secondary">Import using defaults</button>
        <button type="button" id="pl-run" class="small secondary">Check plans now</button></div>
      <div id="pl-table"></div>
    </section>
    <section class="card plan-recovery"><span class="plan-kicker">OFFLINE RECOVERY</span><h3>Backdater</h3>
      <p class="muted">Recover missed automatic paper buys from completed daily bars without editing or deleting any existing order. No sells in these two modes.</p>
      <p class="small">${c.backdater_checkpoint ? `Last checkpoint: <b>${esc(c.backdater_checkpoint)}</b> (New York date, exclusive).` : "No checkpoint yet. The first update uses the lookback below."}</p>
      <div class="inline plan-actions"><label>Lookback (days) <input id="pl-bd-days" type="number" min="1" max="${maxBackdate}" value="30"><small>Up to 5 years (${maxBackdate} days).</small></label>
        <button type="button" id="pl-update" class="primary">Update since last run</button>
        <button type="button" id="pl-add" class="secondary">Add missed buys</button></div>
      <details><summary>Advanced: full Backdater</summary><p class="small muted">The original scan runs over the selected lookback. It can add both buys and sells, including on alert-only plans, and import missing plans from the linked watchlist.</p>
        <button type="button" id="pl-bd" class="secondary">Run full Backdater</button></details>
    </section>
    <section class="card"><details id="pl-entry-timing">
      <summary><b>Entry timing: buy on the touch or wait for confirmation?</b></summary>
      ${c.auto_trade ? `<p class="small muted">Manual entry timing is paused while automatic paper orders are enabled for this portfolio.</p>`
        : `<div data-timing-prompts></div><div data-timing-stats></div>`}
    </details></section>`;
  if (!c.auto_trade) bindEntryTiming($("#pl-entry-timing", root), id);
  $("#pl-table", root).appendChild(table([
    { key: "symbol", label: "Stock", render: (r) => `<a href="#/analysis/${esc(r.symbol)}"><b>${esc(r.symbol)}</b></a>` },
    { key: "status", label: "Status", render: (r) => `${esc(r.status)}${r.position_full ? ` <b class="pos">· 100% filled</b>` : ""}` },
    { key: "auto", label: "Execution", render: (r) => `<b>${(r.auto ?? c.auto_trade) ? "Auto-fill" : "Alert only"}</b>${r.auto == null ? ` <span class="small muted">· default</span>` : ""}` },
    { key: "intrinsic_value", label: "IV", cls: "num", render: (r) => fmt.money(r.intrinsic_value) },
    { key: "buy", label: "Buy levels", render: (r) => levels(r.buy_levels, "buy", r.position_full) },
    { key: "sell", label: "Sell levels", render: (r) => levels(r.sell_levels, "sell") },
    { key: "last_checked", label: "Checked", render: (r) => esc(String(r.last_checked || "").slice(0, 16).replace("T", " ")) },
    { key: "_a", label: "", render: (r) => `<button class="small secondary" data-action="edit">Edit</button> <button class="small secondary" data-action="pause">${r.status === "paused" ? "Resume" : "Pause"}</button> <button class="small secondary" data-action="hist">History</button> <button class="small danger" data-action="del">Delete</button>` },
  ], d.plans, { empty: "No stock plans yet. Use the auto-plan creator or set your own levels.", actions: {
    edit: (r) => editModal(root, id, r), hist: (r) => modal(`${r.symbol} history`, `<pre class="small">${esc(JSON.stringify(r.history, null, 1))}</pre>`),
    pause: (r, b) => run(b, async () => {
      const status = r.status === "paused" ? "active" : "paused";
      await api.savePlan(id, { symbol: r.symbol, status });
      toast(status === "paused" ? "Plan paused" : "Plan resumed", "ok");
      await draw(root, id);
    }),
    del: (r, b) => confirm(`Delete the plan for ${r.symbol}?`) && run(b, async () => { await api.deletePlan(id, r.symbol); draw(root, id); }) } }));
  const settingsForm = $("#pl-set", root);
  const sizing = () => {
    const mode = settingsForm.sizing_mode.value;
    for (const field of settingsForm.querySelectorAll("[data-sizing]")) {
      field.hidden = field.dataset.sizing !== mode;
      field.querySelector("input").disabled = field.hidden;
    }
    settingsForm.manual_allocation.required = mode === "manual";
    settingsForm.watchlist_id.required = mode === "watchlist";
  };
  sizing();
  settingsForm.sizing_mode.addEventListener("change", sizing);
  $("#pl-size-open", root).addEventListener("click", () => {
    $("#pl-size", root).open = true;
    settingsForm.sizing_mode.focus();
  });
  settingsForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const f = e.target, num = (v) => (v === "" ? null : +v);
    run(e.submitter, async () => {
      await api.savePfSettings(id, { auto_trade: f.auto_trade.value === "true", sizing_mode: f.sizing_mode.value, watchlist_id: num(f.watchlist_id.value),
        ...(f.manual_allocation.disabled ? {} : { manual_allocation: num(f.manual_allocation.value) }),
        ...(f.target_positions.disabled ? {} : { target_positions: +f.target_positions.value }),
        leftover_cash_mode: f.leftover_cash_mode.value,
        rebalance_cooldown_days: f.rebalance_cooldown_days.valueAsNumber,
        tranches: +f.tranches.value, dynamic_tranches: f.dynamic_tranches.value === "true", market_hours_only: f.market_hours_only.value === "true", backfill: f.backfill.value === "true", first_tranche_twice: f.first_tranche_twice.checked, tranche_cooldown_days: +f.tranche_cooldown_days.value, second_last_cooldown_days: f.second_last_cooldown_days.value === "" ? null : +f.second_last_cooldown_days.value });
      toast("Defaults saved", "ok"); await draw(root, id);
    });
  });
  const startRecovery = (mode) => {
    const days = mode === "update" && c.backdater_checkpoint ? 30 : $("#pl-bd-days", root).valueAsNumber;
    if (!(Number.isInteger(days) && days >= 1 && days <= maxBackdate)) return toast(`Enter 1 to ${maxBackdate} whole days`, "error");
    confirmBackdate(id, mode, days, c.backdater_checkpoint, () => draw(root, id));
  };
  for (const [selector, mode] of [["#pl-update", "update"], ["#pl-add", "additive"], ["#pl-bd", "full"]]) {
    $(selector, root).addEventListener("click", () => startRecovery(mode));
  }
  $("#pl-new", root).addEventListener("click", () => editModal(root, id, null));
  const openCreator = (auto) => creator(id, options(c.watchlist_id), wls.length, auto, c.backdater_checkpoint, () => draw(root, id));
  $("#pl-auto", root).addEventListener("click", () => openCreator(true));
  $("#pl-import", root).addEventListener("click", () => openCreator(false));
  $("#pl-run", root).addEventListener("click", (e) => run(e.currentTarget, async () => { const ev = await api.runPlans(id); toast(ev.length ? `${ev.length} event(s): ${ev.map((x) => x.event).join(", ")}` : "Nothing to do", "ok"); await draw(root, id); }));
}

const pct = (v, d = 1) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);
const GROUP_NAMES = { on_touch: "Bought on the touch", confirmed: "Bought after confirmation", special: "Bought for another reason",
  untyped: "Bought (no type recorded)", waited_no_entry: "Waited, never bought" };

function timingPrompts(prompts) {
  return prompts.length ? `<div class="note"><b>Still waiting for confirmation?</b> (asked at most every 2 days; no answer counts as waiting)
    ${prompts.map((t) => `<div class="inline" data-touch="${t.id}"><a href="#/analysis/${esc(t.symbol)}"><b>${esc(t.symbol)}</b></a> touched ${fmt.money(t.level)} on ${esc(String(t.touched_at).slice(0, 10))} (price ${fmt.money(t.touch_price)})
      <button class="small" data-wait="1">Yes, waiting</button><button class="small secondary" data-wait="0">No</button></div>`).join("")}</div>` : `<p class="small muted">No manual confirmations are due.</p>`;
}

function timingStats(st) {
  const rows = Object.entries(st.groups).filter(([, g]) => g.n).map(([k, g]) => `<tr><td>${esc(GROUP_NAMES[k] || k)}</td><td class="num">${g.n}</td>
    <td class="num">${pct(g.avg_cost_vs_touch)}</td><td class="num">${pct(g.avg_ret20)}</td><td class="num">${pct(g.avg_ret60)}</td>
    <td class="num">${pct(g.breakdown_rate, 0)}</td><td class="num">${pct(g.missed_rate, 0)}</td></tr>`).join("");
  return `<p class="small">${esc(st.verdict)}</p>
    ${rows ? `<table class="compact"><thead><tr><th></th><th>Touches</th><th>Paid vs touch price</th><th>20-bar return</th><th>60-bar return</th><th>Broke down</th><th>Rallied unbought</th></tr></thead><tbody>${rows}</tbody></table>`
      : `<p class="muted small">No finished touches yet. Touches are recorded when a watchlist support or a plan level is reached; when you buy, say how (on touch / confirmed / special) in the trade form.</p>`}
    <p class="small muted">${esc(Object.entries(st.definitions || {}).map(([k, v]) => `${k.replace("_", " ")}: ${v}`).join(" · "))}. Evidence for you, not an Adam rule. ${st.open_now} touch(es) still open across the workspace.</p>`;
}

function bindEntryTiming(details, id) {
  details.addEventListener("toggle", () => {
    if (!details.open || !details.isConnected || details.dataset.loaded) return;
    details.dataset.loaded = "1";
    const prompts = $("[data-timing-prompts]", details), stats = $("[data-timing-stats]", details);
    prompts.innerHTML = loading();
    stats.innerHTML = loading();
    api.touchPrompts(id).then((rows) => {
      prompts.innerHTML = timingPrompts(rows);
      prompts.querySelectorAll("[data-wait]").forEach((b) => b.addEventListener("click", () => run(b, async () => {
        const row = b.closest("[data-touch]");
        await api.touchAnswer(row.dataset.touch, b.dataset.wait === "1", id);
        row.remove();
        if (!prompts.querySelector("[data-touch]")) prompts.innerHTML = timingPrompts([]);
      })));
    }).catch(() => {
      prompts.innerHTML = `<p class="small muted">Could not load manual confirmations. Reload Plans to retry.</p>`;
    });
    api.touchStats().then((result) => { stats.innerHTML = timingStats(result); }).catch(() => {
      stats.innerHTML = `<p class="small muted">Could not load entry-timing statistics. Reload Plans to retry.</p>`;
    });
  });
}

function creator(id, options, hasLists, auto, checkpoint, refresh) {
  const title = auto ? "Auto-plan creator" : "Import watchlist plans";
  if (!hasLists) return modal(title, `<p>Create a <a href="#/watchlists">watchlist</a> and save support prices for its stocks first.</p>`);
  const m = modal(title, `<form class="plan-dialog">
    <p>${auto ? "Create automatic paper buy plans from saved supports, with an equal tranche per support. Existing plans and stocks without supports are skipped. Eligible plans can fill automatically after creation. Any manually entered intrinsic value is copied; without one, there is no intrinsic-value cap." : "Import watchlist stocks using the portfolio defaults. Dynamic tranches use saved supports. Plans without levels do not place orders."}</p>
    <label>Watchlist <select name="watchlist" required><option value="">Choose a watchlist</option>${options}</select></label>
    <button class="primary">${auto ? "Create automatic plans" : "Import plans"}</button></form>`);
  $("form", m.el).addEventListener("submit", (e) => {
    e.preventDefault();
    run(e.submitter, async () => {
      const r = await api.plansFromWatchlist(id, +e.target.watchlist.value, false, auto);
      m.close();
      await refresh();
      const skips = Object.entries(r.skipped).map(([sym, why]) => `<li><b>${esc(sym)}</b>: ${esc(why)}</li>`).join("");
      const result = modal(title, `<div class="plan-dialog"><p><b>${r.created.length} plans created or updated.</b> ${r.created.map(esc).join(", ")}</p>
        ${skips ? `<details><summary>${Object.keys(r.skipped).length} skipped</summary><ul>${skips}</ul></details>` : ""}
        ${auto && r.created.length ? `<p>Already missed support touches? Run a buy-only update across this portfolio. It does not edit old orders or add sells.</p><button type="button" class="primary" data-catchup>Update since last run</button>` : ""}</div>`);
      $("[data-catchup]", result.el)?.addEventListener("click", () => { result.close(); confirmBackdate(id, "update", 30, checkpoint, refresh); });
    });
  });
}

const RECOVERY = { update: "Update since last run", additive: "Add missed buys", full: "Run full Backdater" };
function confirmBackdate(id, mode, days, checkpoint, refresh) {
  const window = mode === "update" && checkpoint ? `since the ${esc(checkpoint)} checkpoint` : `over the last ${days} calendar days`;
  const m = modal(RECOVERY[mode], `<div class="plan-dialog">
    <p>Scan completed daily bars ${window}.</p>
    <p>${mode === "full" ? "This can add buys and sells, even for plans set to Alert only. It can also import plans from your linked watchlist." : "Add eligible paper buys for automatic plans only. The scan checks prior buys, available cash, and remaining position size. After a gap, only one tranche is bought per wait. No sells or edits to existing orders; added fills can change historical totals."}</p>
    <button type="button" class="primary" data-confirm>Scan and add paper fills</button></div>`);
  $("[data-confirm]", m.el).addEventListener("click", (e) => run(e.currentTarget, async () => {
    const result = await api.runPlans(id, days, mode);
    m.close(); await refresh(); showBackdate(result);
  }));
}

function showBackdate(r) {
  const errors = r.events.filter((x) => x.event === "error").length;
  const why = Object.keys(r.reasons).sort().map((s) => `<li><b>${esc(s)}</b>: ${r.reasons[s].map(esc).join("; ")}</li>`).join("");
  const fills = r.events.filter((event) => event.trade_id).map((e) => `<li>${esc(e.day)} · ${esc(e.symbol)} · ${e.event === "backfill_sell" ? "Sell" : "Buy"} · level ${fmt.money(e.level)}</li>`).join("");
  modal("Backdater result", `<div class="plan-dialog"><p><b>${r.buys} buys added · ${r.sells} sells added</b></p>
    <p class="small muted">${r.plans_checked} plans checked · ${r.plans_created.length} plans created or updated${errors ? ` · ${errors} errors` : ""}${r.days ? ` · ${esc(r.start)} to ${esc(r.through_exclusive)} (exclusive)` : ""}.</p>
    ${r.warnings.map((w) => `<p class="muted">${esc(w)}</p>`).join("")}
    ${r.filled_at_window_open ? `<p>${r.filled_at_window_open} buys used the first available session’s open because price was already below support.</p>` : ""}
    ${fills ? `<details open><summary>Added orders</summary><ul>${fills}</ul></details>` : ""}
    ${why ? `<details ${fills ? "" : "open"}><summary>Skipped or unavailable, by stock</summary><ul>${why}</ul></details>` : ""}</div>`);
}

const COLOR = { filled: "pos", skipped: "muted", alerted: "", pending: "", scheduled: "" };
const levels = (ls, side, full) => (ls || []).map((l) => { const off = full && l.status !== "filled"; const html = `<span class="small ${COLOR[l.status] || ""}" title="${esc(l.note || "")}">${l.price != null ? fmt.money(l.price) : `IV+${(l.over_iv * 100).toFixed(0)}%`} × ${(l.fraction * 100).toFixed(0)}% <i>${off ? "position full" : l.used_up ? "used 2 of 2" : esc(l.status)}${!off && l.fill_after ? " " + esc(l.fill_after) : ""}</i></span>`; return off ? `<s class="muted">${html}</s>` : html; }).join("<br>") || "<span class='muted'>—</span>";

// one level per line: "price fraction" or for sells "+50% fraction" (percent over the plan's IV)
const toText = (ls) => (ls || []).map((l) => `${l.price != null ? l.price : "+" + l.over_iv * 100 + "%"} ${l.fraction}`).join("\n");
function parse(text) {
  return text.split("\n").map((s) => s.trim()).filter(Boolean).map((line) => {
    const [a, b] = line.split(/\s+/);
    const x = a.endsWith("%") ? { over_iv: parseFloat(a) / 100 } : { price: parseFloat(a) };
    if (b) x.fraction = parseFloat(b);
    return x;
  });
}

function editModal(root, id, r) {
  const m = modal(r ? `Plan: ${r.symbol}` : "New plan", `<form class="grid">
    <label>Stock <input name="symbol" required value="${esc(r?.symbol || "")}" ${r ? "readonly" : ""}></label>
    <label>Intrinsic value <input name="iv" type="number" step="any" value="${r?.intrinsic_value ?? ""}"></label>
    <label>Only buy below IV when set <select name="below"><option value="true" ${r?.require_below_iv === false ? "" : "selected"}>Yes</option><option value="false" ${r?.require_below_iv === false ? "selected" : ""}>No</option></select></label>
    <label>Full allocation $ (blank = portfolio sizing) <input name="alloc" type="number" step="any" value="${r?.allocation ?? ""}"></label>
    <label>Position size (fraction of a full position; speculative 1/2 down to 1/14) ${sizeSelect("mult", r?.multiplier ?? 1)}</label>
    <label>When a price level is reached <select name="auto"><option value="false" ${!r || r.auto === false ? "selected" : ""}>Alert only — I submit orders</option><option value="true" ${r?.auto === true ? "selected" : ""}>Fill eligible paper orders automatically</option><option value="" ${r && r.auto == null ? "selected" : ""}>Use portfolio default</option></select></label>
    <label class="wide">Buy levels (one per line: <code>price fraction</code>, fractions of the full allocation; blank fraction = equal split)<textarea name="buy" rows="4">${esc(toText(r?.buy_levels))}</textarea></label>
    <label class="wide">Sell levels (<code>price fraction</code> or <code>+50% fraction</code> = 50% over IV; fraction of shares held)<textarea name="sell" rows="3">${esc(toText(r?.sell_levels))}</textarea></label>
    <label class="wide">Notes <input name="notes" value="${esc(r?.notes || "")}"></label>
    <button class="primary">Save plan</button></form>`);
  $("form", m.el).addEventListener("submit", (e) => {
    e.preventDefault();
    const f = e.target, num = (v) => (v === "" ? null : +v);
    run(e.submitter, async () => {
      await api.savePlan(id, { symbol: f.symbol.value, intrinsic_value: num(f.iv.value), require_below_iv: f.below.value === "true", allocation: num(f.alloc.value),
        multiplier: +f.mult.value || 1, auto: f.auto.value === "" ? null : f.auto.value === "true", buy_levels: parse(f.buy.value), sell_levels: parse(f.sell.value),
        notes: f.notes.value, ...(!r ? { status: "active" } : {}) });
      m.close(); toast("Plan saved", "ok"); draw(root, id);
    });
  });
}
