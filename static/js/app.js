// App shell: hash router (#/view/param), view lifecycle (render/destroy), header status + alert polling.
// To add a view: create static/js/views/<name>.js exporting render(root, params) [and optional destroy()],
// then add one entry to ROUTES and one <a data-view> in index.html.
import { api } from "./api.js";
import { $, $$, esc, toast } from "./ui.js";
import { refreshPortfolios } from "./state.js";
import { loginForm } from "./login.js";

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
  "ai-settings": { load: () => import("./views/ai_settings.js") },
  admin: { load: () => import("./views/admin.js") },
  settings: { load: () => import("./views/settings.js") },
};
const DEFAULT = "analysis";
let current = null, account, navigation = 0;

function parse() {
  const [path] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, arg] = path.split("/");
  const route = ROUTES[name] ? name : DEFAULT;
  const params = arg && ROUTES[route].param ? { [ROUTES[route].param]: decodeURIComponent(arg) } : {};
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
    const mod = await ROUTES[route].load();
    if (id !== navigation || !account) return;
    current = mod;
    const root = $("#view");
    root.innerHTML = "";
    await mod.render(root, params);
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

let lastAlertId = 0;
async function pollAlerts() {
  try {
    const unseen = await api.alerts();
    const fresh = unseen.filter((a) => !a.seen);
    const badge = $("#alert-count");
    badge.hidden = !fresh.length;
    badge.textContent = fresh.length;
    for (const a of fresh.filter((a) => a.id > lastAlertId).reverse()) {
      if (lastAlertId) notify(a);            // don't spam on first load
    }
    lastAlertId = Math.max(lastAlertId, ...unseen.map((a) => a.id), 0);
  } catch { /* server offline — health poll reports it */ }
}

function notify(a) {
  toast(`🔔 ${a.symbol}: ${a.message}`, "ok", 10000);
  if ("Notification" in window && Notification.permission === "granted") new Notification(`VMI: ${a.symbol}`, { body: a.message });
}

$("#quick-search").addEventListener("submit", (e) => {
  e.preventDefault();
  const s = $("#quick-symbol").value.trim().toUpperCase();
  if (s) { location.hash = `#/analysis/${s}`; $("#quick-symbol").value = ""; }
});
window.addEventListener("hashchange", navigate);
function showLogin(message) {
  account = null;
  navigation++;
  current?.destroy?.();
  current = null;
  $("#app-header").hidden = true;
  loginForm($("#view"), enter, message);
}

async function enter(user) {
  account = user;
  lastAlertId = 0;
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
try { await enter(await api.session()); }
catch (e) { showLogin(e.status === 401 ? "" : e.message); }
