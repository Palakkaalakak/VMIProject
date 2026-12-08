// Alerts: watchlist notifications (price reached a buy level, dropped below IV). Polled by app.js.
import { api } from "../api.js";
import { esc, fmt, loading, optionAlertHref, run, table } from "../ui.js";

export async function render(root) {
  root.innerHTML = loading();
  const rows = await api.alerts();
  root.innerHTML = `<section class="card"><div class="inline"><h3>Alerts</h3><span class="spacer"></span>
    <button id="al-check" class="secondary">Check now</button><button id="al-seen" class="secondary">Mark all seen</button><button id="al-clear" class="secondary">Clear all</button></div><div id="al-list"></div></section>`;
  root.querySelector("#al-list").appendChild(table([
    { key: "ts", label: "Time", render: (r) => esc(String(r.ts || "").replace("T", " ").slice(0, 19)) },
    { key: "symbol", label: "Ticker", render: (r) => `<a href="${r.kind === "option_opportunity" ? esc(optionAlertHref(r)) : `#/analysis/${encodeURIComponent(r.symbol)}`}"><b>${esc(r.symbol)}</b></a>` },
    { key: "kind", label: "Kind" },
    { key: "message", label: "Message" },
    { key: "price", label: "Price", cls: "num", render: (r) => fmt.money(r.price) },
    { key: "seen", label: "", render: (r) => (r.seen ? "" : '<span class="badge ok">new</span>') },
    { key: "id", label: "", render: (r) => `<button class="secondary" data-clear="${r.id}">Clear</button>` },
  ], rows, { empty: "No alerts yet. Add tickers with IV/supports to a watchlist — checks run every 60s while the app is open.", initialSort: { key: "ts" } }));
  root.querySelector("#al-list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-clear]");
    if (b) run(b, () => api.clearAlerts([Number(b.dataset.clear)]));
  });
  root.querySelector("#al-clear").addEventListener("click", (e) => run(e.target, () => api.clearAlerts(null)));
  root.querySelector("#al-check").addEventListener("click", (e) => run(e.target, async () => { await api.checkAlerts(); await render(root); }));
  root.querySelector("#al-seen").addEventListener("click", (e) => run(e.target, async () => { await api.markSeen(null); await render(root); }));
}
