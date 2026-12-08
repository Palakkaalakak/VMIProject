// App shell: hash router (#/view/param), view lifecycle (render/destroy), header status + alert polling.
// To add a view: create static/js/views/<name>.js exporting render(root, params) [and optional destroy()],
// then add one entry to ROUTES and one <a data-view> in index.html.
import { api } from "./api.js";
import { $, $$, esc, optionAlertHref, run, toast } from "./ui.js";
import { refreshPortfolios } from "./state.js";
import { loginForm, setupForm } from "./login.js";

const ROUTES = {
  analysis: { load: () => import("./views/analysis.js"), param: "symbol" },
  moat: { load: () => import("./views/moat.js"), param: "symbol" },
  scanner: { load: () => import("./views/scanner.js") },
  watchlists: { load: () => import("./views/watchlists.js"), param: "id" },
  heatmap: { load: () => import("./views/heatmap.js") },
  portfolios: { load: () => import("./views/portfolios.js"), param: "id" },
  options: { load: () => import("./views/options.js"), param: "symbol" },
  ledger: { load: () => import("./views/ledger.js"), param: "id" },
  review: { load: () => import("./views/review.js"), param: "id" },
  optionbook: { load: () => import("./views/optionbook.js"), param: "id" },
  plans: { load: () => import("./views/plans.js"), param: "id" },
  alerts: { load: () => import("./views/alerts.js") },
  assistant: { load: () => import("./views/assistant.js") },
  "ai-settings": { load: () => import("./views/ai_settings.js") },
  admin: { load: () => import("./views/admin.js") },
  settings: { load: () => import("./views/settings.js") },
};
const DEFAULT = "analysis";
let current = null, account, navigation = 0;

function parse() {
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, arg] = path.split("/");
  const route = ROUTES[name] ? name : DEFAULT;
  const params = arg && ROUTES[route].param ? { [ROUTES[route].param]: decodeURIComponent(arg) } : {};
  if (route === "options") {
    const search = new URLSearchParams(query);
    for (const key of ["portfolio_id", "watchlist_id", "expiry", "strategy", "strike"]) {
      if (search.has(key)) params[key] = search.get(key);
    }
  }
  return { route, params };
}

async function navigate() {
  if (!account) return;
  const id = ++navigation;
  const { route, params } = parse();
  if (route === "admin" && !account.admin) { location.hash = "#/analysis"; return; }
  $$("#main-nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === route));
  try {
    current?.destroy?.();
    current = null;
    // Detach the previous view so its pending requests can't overwrite the next tab.
    const root = document.createElement("div");
    $("#view").replaceChildren(root);
    const mod = await ROUTES[route].load();
    if (id !== navigation || !account) return;
    current = mod;
    await mod.render(root, params, account);
  } catch (e) {
    if (id === navigation && account) $("#view").innerHTML = `<div class="card error">Failed to load view: ${esc(e.message)}</div>`;
  }
}

$("#mode-btn")?.addEventListener("click", async (e) => {
  await api.setMode(!e.currentTarget.dataset.on).catch(() => {});
  pollHealth();
});

async function pollHealth() {
  const el = $("#conn-status");
  try {
    const h = await api.health();
    const ok = h.ib?.connected, review = h.fundamental_review;
    el.textContent = review ? "Review mode: IB paused (Yahoo prices)" : ok ? "IB connected" : "IB offline (Yahoo fallback)";
    el.className = `status ${review ? "" : ok ? "ok" : "warn"}`;
    el.title = review ? "Fundamental review mode: IB Gateway is not looked for" : ok ? `${h.ib.host}:${h.ib.port}` : (h.ib?.last_error || "TWS / IB Gateway not reachable");
    const v = $("#app-version"); if (v && h.version) v.textContent = `· version ${h.version.slice(0, 60)}`;
    const b = $("#mode-btn");
    b.textContent = review ? "Resume IB" : "Review mode";
    b.dataset.on = review ? "1" : "";
  } catch {
    el.textContent = "server offline"; el.className = "status bad";
  }
}

let lastAlertId = 0, alertsInitialized = false, opportunityDialog;
const acknowledged = new Set();

function showOpportunity(a) {
  if (opportunityDialog) return;
  const dialog = document.createElement("dialog");
  dialog.className = "opportunity-alert";
  dialog.setAttribute("aria-labelledby", "opportunity-title");
  dialog.innerHTML = `<h2 id="opportunity-title">Options opportunity: ${esc(a.symbol)}</h2>
    <p>${esc(a.message)}</p><p class="muted">An alert only. No paper or live order was placed.</p>
    <div class="inline"><a class="button primary" href="${esc(optionAlertHref(a))}">Review in Options</a>
    <button class="secondary" type="button">Dismiss</button>
    <button class="secondary" type="button" data-clear="one">Clear</button>
    <button class="secondary" type="button" data-clear="all">Clear all</button></div>`;
  const finish = () => {
    acknowledged.add(a.id);
    dialog.close();
    dialog.remove();
    opportunityDialog = null;
    api.markSeen([a.id]).catch(() => {});
  };
  $("button", dialog).onclick = finish;
  dialog.dataset.alert = a.id;
  for (const b of dialog.querySelectorAll("[data-clear]")) b.onclick = () => run(b, () => api.clearAlerts(b.dataset.clear === "all" ? null : [a.id]));
  $("a", dialog).onclick = (event) => {
    event.preventDefault();
    const href = optionAlertHref(a);
    finish();
    if (location.hash === href) navigate();
    else location.hash = href;
  };
  dialog.addEventListener("cancel", (e) => { e.preventDefault(); finish(); });
  document.body.appendChild(dialog);
  dialog.showModal();
  opportunityDialog = dialog;
}

async function pollAlerts() {
  try {
    const owner = account;
    const unseen = await api.alerts();
    if (!account || owner !== account) return;
    const fresh = unseen.filter((a) => !a.seen);
    const badge = $("#alert-count");
    badge.hidden = !fresh.length;
    badge.textContent = fresh.length;
    const opportunity = fresh.find((a) => {
      if (a.kind !== "option_opportunity" || acknowledged.has(a.id) || !a.ts) return false;
      const ts = Date.parse(/(?:Z|[+-]\d{2}:\d{2})$/.test(a.ts) ? a.ts : `${a.ts}Z`);
      return Date.now() - ts <= 60 * 60 * 1000;
    });
    if (opportunity) showOpportunity(opportunity);
    if (alertsInitialized) {
      for (const a of fresh.filter((a) => a.id > lastAlertId && a.kind !== "option_opportunity").reverse()) notify(a);
    }
    alertsInitialized = true;
    lastAlertId = Math.max(lastAlertId, ...unseen.map((a) => a.id), 0);
  } catch { /* server offline — health poll reports it */ }
}

function notify(a) {
  const el = toast(`🔔 ${a.symbol}: ${a.message}`, "ok", 10000);
  el.dataset.alert = a.id;
  for (const [label, ids] of [["Clear", [a.id]], ["Clear all", null]]) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "secondary"; b.textContent = label;
    b.onclick = () => run(b, () => api.clearAlerts(ids));
    el.append(" ", b);
  }
  if ("Notification" in window && Notification.permission === "granted") new Notification(`VMI: ${a.symbol}`, { body: a.message });
}

$("#quick-search").addEventListener("submit", (e) => {
  e.preventDefault();
  const s = $("#quick-symbol").value.trim().toUpperCase();
  if (s) { location.hash = `#/analysis/${s}`; $("#quick-symbol").value = ""; }
});
window.addEventListener("hashchange", navigate);
window.addEventListener("alerts-cleared", ({ detail: ids }) => {
  const hit = (el) => !ids || ids.includes(Number(el.dataset.alert));
  document.querySelectorAll(".toast[data-alert]").forEach((el) => hit(el) && el.remove());
  if (opportunityDialog && hit(opportunityDialog)) {
    opportunityDialog.close();
    opportunityDialog.remove();
    opportunityDialog = null;
  }
  pollAlerts();
  if (location.hash.startsWith("#/alerts")) navigate();
});
async function showLogin(message) {
  account = null;
  opportunityDialog?.remove();
  opportunityDialog = null;
  acknowledged.clear();
  navigation++;
  current?.destroy?.();
  current = null;
  $("#app-header").hidden = true;
  const root = $("#view"), id = navigation;
  try {
    const settings = await api.setupStatus();
    if (id !== navigation) return;
    const signIn = () => loginForm(root, enter, message, { ...settings, onSetup: connect });
    const connect = () => setupForm(root, settings, { onLogin: enter, onConnected: () => showLogin("Connected. Sign in or create an account."),
      onCancel: settings.connected ? signIn : null });
    if (settings.connected) signIn(); else connect();
  } catch (e) {
    if (id !== navigation) return;
    root.innerHTML = `<section class="card login-card"><h2>Cannot reach VMI</h2><p>${esc(e.message)}</p><button class="secondary">Try again</button></section>`;
    $("button", root).onclick = () => showLogin(message);
  }
}

async function enter(user) {
  account = user;
  lastAlertId = 0;
  alertsInitialized = false;
  document.body.dataset.user = user.username;
  document.body.dataset.workspace = user.workspace;
  $("#account-label").textContent = user.username === user.workspace ? user.username : `${user.username} · ${user.workspace}`;
  $("#mode-btn").hidden = !user.admin;
  $("[data-view=admin]").hidden = !user.admin;
  $("#app-header").hidden = false;
  await refreshPortfolios();
  navigate(); pollHealth(); pollAlerts();
}

$("#logout-btn").onclick = async () => {
  try { await api.logout(); location.reload(); }
  catch (e) { if (e.status === 401) showLogin(); else toast(e.message, "error"); }
};
window.addEventListener("vmi:session-expired", () => { if (account) showLogin("Your session ended. Sign in again."); });
setInterval(() => { if (account) pollHealth(); }, 15000);
setInterval(() => { if (account) pollAlerts(); }, 30000);
const launchUrl = new URL(location.href);
const freshLaunch = launchUrl.searchParams.has("sign-in") || performance.getEntriesByType("navigation")[0]?.type === "navigate";
try {
  if (freshLaunch) {
    launchUrl.searchParams.delete("sign-in");
    history.replaceState(null, "", launchUrl);
    await api.logout();
    await showLogin();
  } else {
    await enter(await api.session());
  }
} catch (e) { await showLogin(e.status === 401 ? "" : e.message); }
