// Single HTTP client for the FastAPI backend. Every view imports from here — never calls fetch directly.
async function request(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body !== undefined ? { "content-type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const msg = (data && data.detail) ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : res.statusText;
    if (res.status === 401 && !path.startsWith("/api/auth/")) window.dispatchEvent(new Event("vmi:session-expired"));
    throw Object.assign(new Error(msg), { status: res.status });
  }
  return data;
}

// AI runs go through the server queue: they carry on if this tab moves away, and the result is kept.
function progressText(job) {
  const time = `${Math.floor(job.elapsed / 60)}:${String(job.elapsed % 60).padStart(2, "0")}`;
  const steps = job.steps || [];
  const now = job.paused ? `Paused by a safeguard: ${job.paused}. Retries ${new Date(job.resume_at * 1000).toLocaleTimeString()}`
    : job.status === "queued" ? (job.position ? `Waiting in the queue, ${job.position} ahead` : "Starting soon")
    : [steps.at(-1) || "Starting", job.live].filter(Boolean).join(": ");
  const done = steps.slice(0, -1).slice(-8).map((s) => `  done: ${s}`);
  return [`${now} (${time}${steps.length ? `, step ${steps.length}` : ""})`, ...done].join("\n");
}

async function queued(kind, symbol, params = {}, portfolio_id, onProgress) {
  const { id } = await request("POST", "/api/ai/queue", { kind, symbol, params, portfolio_id });
  for (;;) {
    await new Promise((done) => setTimeout(done, 2000));
    const job = await request("GET", `/api/ai/queue/${id}`);
    if (job.status === "done") return job.result;
    if (job.status === "failed" || job.status === "cancelled") throw new Error(job.error);
    onProgress?.(progressText(job));
  }
}

const qs = (params = {}) => {
  const p = Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "");
  return p.length ? "?" + new URLSearchParams(p).toString() : "";
};

export const api = {
  setupStatus: () => request("GET", "/api/auth/setup"),
  checkSetup: (token) => request("POST", "/api/auth/setup/check", { token }),
  joinSetup: (body) => request("POST", "/api/auth/setup/join", body),
  enrollAdmin: (body) => request("POST", "/api/auth/setup/admin", body),
  session: () => request("GET", "/api/auth/me"),
  login: (username, password) => request("POST", "/api/auth/login", { username, password }),
  register: (username, password) => request("POST", "/api/auth/register", { username, password }),
  adminChallenge: (username, password) => request("POST", "/api/auth/admin-challenge", { username, password }),
  adminLogin: (challenge, password) => request("POST", "/api/auth/admin-login", { challenge, password }),
  logout: () => request("POST", "/api/auth/logout"),
  members: () => request("GET", "/api/auth/members"),
  setSignupEnabled: (enabled) => request("PUT", "/api/auth/signup-policy", { enabled }),
  updateMember: (name, changes) => request("PATCH", `/api/auth/members/${encodeURIComponent(name)}`, changes),
  copyWorkspace: (body) => request("POST", "/api/auth/workspace-copy", body),
  openWorkspace: (name) => request("POST", `/api/auth/workspace/${encodeURIComponent(name)}`),
  syncAccounts: () => request("POST", "/api/auth/sync"),
  health: () => request("GET", "/api/health"),
  setMode: (fundamental_review) => request("PUT", "/api/mode", { fundamental_review }),
  ibSync: () => request("GET", "/api/ib/sync"),
  startIbSync: () => request("POST", "/api/ib/sync"),
  quote: (s) => request("GET", `/api/quote/${s}`),
  // analysis
  analyse: (s, technicals = true, mode = {}) => request("GET", `/api/analysis/${s}${qs({ technicals, ...mode })}`),
  override: (s) => request("GET", `/api/analysis/${s}/override`),
  setOverride: (s, body) => request("PUT", `/api/analysis/${s}/override`, body),
  clearOverride: (s, commit = false) => request("DELETE", `/api/analysis/${s}/override${qs({ commit })}`),
  // "More detailed overview" tab (vmi/analysis/overview.py)
  ovStatements: (s, period = "annual") => request("GET", `/api/analysis/${s}/statements${qs({ period })}`),
  ovTrends: (s, period = "annual") => request("GET", `/api/analysis/${s}/trends${qs({ period })}`),
  ovMetrics: (s) => request("GET", `/api/analysis/${s}/metrics`),
  ovSnapshot: (s) => request("GET", `/api/analysis/${s}/snapshot`),
  ovValuationPreview: (s, body) => request("POST", `/api/analysis/${s}/valuation/preview`, body),
  ovDividends: (s) => request("GET", `/api/analysis/${s}/dividends`),
  ovEarnings: (s) => request("GET", `/api/analysis/${s}/earnings`),
  moatEvidence: (s) => request("GET", `/api/analysis/${s}/moat-evidence`),
  overrideSchema: () => request("GET", "/api/overrides/schema"),
  overridesAll: () => request("GET", "/api/overrides"),
  // settings (vmi/rules.py values, editable)
  settings: () => request("GET", "/api/settings"),
  saveSettings: (changes) => request("PUT", "/api/settings", { changes }),
  resetSettings: () => request("DELETE", "/api/settings"),
  size: (s, portfolio_id, multiplier, price, as_of) => request("GET", `/api/analysis/${s}/size${qs({ portfolio_id, multiplier, price, as_of })}`),
  // scanner
  scanPresets: () => request("GET", "/api/scan/presets"),
  scanStart: (body) => request("POST", "/api/scan/start", body),
  scanStatus: () => request("GET", "/api/scan/status"),
  scanResults: (params) => request("GET", `/api/scan/results${qs(params)}`),
  bars: (s, interval = "1d") => request("GET", `/api/bars/${s}${qs({ interval })}`),
  aiStatus: () => request("GET", "/api/ai/status"),
  aiSettings: () => request("GET", "/api/ai/settings"),
  saveAiSettings: (settings) => request("PUT", "/api/ai/settings", settings),
  aiExplain: (s, level, fresh, mode = {}, onProgress) => queued("overview", s, { level, fresh, ...mode }, undefined, onProgress),
  aiQueue: () => request("GET", "/api/ai/queue"),
  aiJob: (id) => request("GET", `/api/ai/queue/${id}`),
  aiCancel: (job_id) => request("DELETE", `/api/ai/queue${qs({ job_id })}`),
  aiDownload: () => request("POST", "/api/ai/download"),
  aiRemove: () => request("DELETE", "/api/ai/model"),
  aiOpinion: (s, level = "quick", checker = false, onProgress) => queued("moat", s, { level, checker }, undefined, onProgress),
  aiCheck: (s, onProgress) => queued("check", s, {}, undefined, onProgress),
  aiSaved: async (kind, label) => {
    const job = (await request("GET", "/api/ai/queue")).jobs.filter((j) => j.kind === kind && j.label === label && j.status === "done").pop();
    return job ? (await request("GET", `/api/ai/queue/${job.id}`)).result : null;
  },
  touches: () => request("GET", "/api/touches"),
  touchPrompts: (portfolio_id) => request("GET", `/api/touches/prompts${qs({ portfolio_id })}`),
  touchAnswer: (id, waiting, portfolio_id) => request("POST", `/api/touches/${id}/answer${qs({ portfolio_id })}`, { waiting }),
  touchStats: () => request("GET", "/api/touches/stats"),
  scanSaved: () => request("GET", "/api/scan/saved"),
  scanSave: (id, name) => request("POST", `/api/scan/runs/${id}/save`, { name }),
  scanUnsave: (id) => request("DELETE", `/api/scan/runs/${id}/save`),
  scanDropped: () => request("GET", "/api/scan/dropped"),
  // portfolios
  portfolios: () => request("GET", "/api/portfolios"),
  portfolioTabValuations: (exclude) => request("GET", `/api/portfolios/tab-valuations${exclude ? `?exclude=${exclude}` : ""}`),
  portfolio: (id) => request("GET", `/api/portfolios/${id}`),
  createPortfolio: (body) => request("POST", "/api/portfolios", body),
  renamePortfolio: (id, name) => request("PATCH", `/api/portfolios/${id}`, { name }),
  deposits: (id) => request("GET", `/api/portfolios/${id}/deposits`),
  depositCash: (id, body) => request("POST", `/api/portfolios/${id}/deposits`, body),
  deletePortfolio: (id) => request("DELETE", `/api/portfolios/${id}`),
  resetPortfolio: (id) => request("POST", `/api/portfolios/${id}/reset`),
  breakdown: (id, by) => request("GET", `/api/portfolios/${id}/breakdown${qs({ by })}`),
  setTag: (id, symbol, tag) => request("POST", `/api/portfolios/${id}/tags`, { symbol, tag }),
  heatmap: (metric) => request("GET", `/api/heatmap${qs({ metric })}`),
  premarket: (id) => request("GET", `/api/portfolios/${id}/premarket`),
  trades: (id) => request("GET", `/api/portfolios/${id}/trades`),
  undoOrder: (id, tid, body) => request("POST", `/api/portfolios/${id}/trades/${tid}/undo`, body),
  stockOrder: (id, body) => request("POST", `/api/portfolios/${id}/orders/stock`, body),
  optionOrder: (id, body) => request("POST", `/api/portfolios/${id}/orders/option`, body),
  // watchlists
  watchlists: () => request("GET", "/api/watchlists"),
  watchlist: (id) => request("GET", `/api/watchlists/${id}`),
  createWatchlist: (name) => request("POST", "/api/watchlists", { name }),
  renameWatchlist: (id, name) => request("PATCH", `/api/watchlists/${id}`, { name }),
  deleteWatchlist: (id) => request("DELETE", `/api/watchlists/${id}`),
  addItem: (id, body) => request("POST", `/api/watchlists/${id}/items`, body),
  removeItem: (id, s) => request("DELETE", `/api/watchlists/${id}/items/${s}`),
  addReview: (id, s, notes) => request("POST", `/api/watchlists/${id}/review/${s}`, { notes }),
  promote: (id, s) => request("POST", `/api/watchlists/${id}/items/${s}/promote`),
  autofill: (id, s) => request("POST", `/api/watchlists/${id}/items/${s}/autofill`),
  importList: (id, text, auto_fill, update) => request("POST", `/api/watchlists/${id}/import`, { text, auto_fill, update }),
  copyList: (id, body) => request("POST", `/api/watchlists/${id}/copy`, body),
  duplicateList: (id, name) => request("POST", `/api/watchlists/${id}/duplicate`, { name }),
  watchlistStats: (id, threshold) => request("GET", `/api/watchlists/${id}/stats${qs({ threshold })}`),
  watchlistMetrics: (id) => request("GET", `/api/watchlists/${id}/metrics`),
  scanWatchlist: (id) => request("POST", `/api/watchlists/${id}/scan`),
  // alerts
  alerts: () => request("GET", "/api/alerts"),
  markSeen: (ids) => request("POST", "/api/alerts/seen", ids ?? null),
  clearAlerts: async (ids) => {  // ids null = clear all
    await request("POST", "/api/alerts/clear", ids ?? null);
    window.dispatchEvent(new CustomEvent("alerts-cleared", { detail: ids }));
  },
  checkAlerts: () => request("POST", "/api/alerts/check"),
  // ledger (admin edits), journal, review, automation, option book
  ledger: (id) => request("GET", `/api/portfolios/${id}/ledger`),
  ledgerAdd: (id, body) => request("POST", `/api/portfolios/${id}/ledger`, body),
  ledgerUpdate: (tid, body) => request("PUT", `/api/ledger/${tid}`, body),
  ledgerDelete: (tid, body) => request("POST", `/api/ledger/${tid}/delete`, body),
  verify: (id) => request("GET", `/api/portfolios/${id}/verify`),
  correctStartingCash: (id, body) => request("PUT", `/api/portfolios/${id}/starting-cash`, body),
  rebuild: (id, reason) => request("POST", `/api/portfolios/${id}/rebuild`, { reason }),
  audit: (id) => request("GET", `/api/portfolios/${id}/audit`),
  exportAll: (id, params) => request("GET", `/api/portfolios/${id}/export${qs(params)}`),
  portfolioRisk: (id, params) => request("GET", `/api/portfolios/${id}/history/risk${qs(params)}`),
  marginWhatIf: (id, params) => request("GET", `/api/portfolios/${id}/margin${qs(params)}`),
  portfolioHistory: (id, params) => request("GET", `/api/portfolios/${id}/history${qs(params)}`),
  portfolioPerformance: (id, params) => request("GET", `/api/portfolios/${id}/history/performance${qs(params)}`),
  portfolioReportUrl: (id, params) => `/api/portfolios/${id}/history/report${qs(params)}`,
  askAi: (body, onProgress) => queued("ask", "", body, undefined, onProgress),
  aiChats: () => request("GET", "/api/ai/chats"),
  aiChat: (id) => request("GET", `/api/ai/chats/${encodeURIComponent(id)}`),
  saveAiChat: (chat, body, portfolio_id) => chat
    ? request("PUT", `/api/ai/chats/${encodeURIComponent(chat.id)}`, { ...body, revision: chat.revision })
    : request("POST", `/api/ai/chats${qs({ portfolio_id })}`, body),
  deleteAiChat: (chat) => request("DELETE", `/api/ai/chats/${encodeURIComponent(chat.id)}${qs({ revision: chat.revision })}`),
  portfolioAsk: (id, body, onProgress) => queued("ask", "", body, id, onProgress),
  portfolioSnapshot: (id, at) => request("GET", `/api/portfolios/${id}/history/as-of${qs({ at })}`),
  portfolioHistoryCsv: (id, params) => request("GET", `/api/portfolios/${id}/history/csv${qs(params)}`),
  recordMarks: (id) => request("POST", `/api/portfolios/${id}/marks`),
  review: (id) => request("GET", `/api/portfolios/${id}/review`),
  whatIf: (id, name, params) => request("GET", `/api/portfolios/${id}/review/what-if/${name}${qs(params)}`),
  equityCurve: (id) => request("GET", `/api/portfolios/${id}/equity-curve`),
  pfSettings: (id) => request("GET", `/api/portfolios/${id}/settings`),
  savePfSettings: (id, changes) => request("PUT", `/api/portfolios/${id}/settings`, { changes }),
  plans: (id) => request("GET", `/api/portfolios/${id}/plans`),
  savePlan: (id, body) => request("PUT", `/api/portfolios/${id}/plans`, body),
  deletePlan: (id, symbol) => request("DELETE", `/api/portfolios/${id}/plans/${symbol}`),
  plansFromWatchlist: (id, wid, overwrite = false, auto_supports = false) => request("POST", `/api/portfolios/${id}/plans/from-watchlist/${wid}${qs({ overwrite, auto_supports })}`),
  runPlans: (id, backdate_days, mode) => request("POST", `/api/portfolios/${id}/plans/run${qs({ backdate_days, mode })}`),
  snapshots: (params) => request("GET", `/api/optionbook/snapshots${qs(params)}`),
  snapshot: (sid) => request("GET", `/api/optionbook/snapshots/${sid}`),
  createSnapshot: (body) => request("POST", "/api/optionbook/snapshots", body),
  recompute: (sid, body) => request("POST", `/api/optionbook/snapshots/${sid}/recompute`, body),
  deleteSnapshot: (sid) => request("DELETE", `/api/optionbook/snapshots/${sid}`),
  // options
  expirations: (s) => request("GET", `/api/options/${encodeURIComponent(s)}/expirations`),
  watchlistOptionScan: (id, watchlist_id) => request("POST", `/api/options/watchlist-scan/${id}`, { watchlist_id }),
  watchlistOptionStatus: (id) => request("GET", `/api/options/watchlist-scan/${id}`),
  watchlistOptionPresets: (id, presets) => request("PUT", `/api/options/watchlist-scan/${id}/presets`, { presets }),
  watchlistOptionAlerts: (id, enabled, watchlist_id) => request("PUT", `/api/options/watchlist-scan/${id}/alerts`, { enabled, watchlist_id }),
  optionReview: (s, portfolio_id, contract = {}) => request("GET", `/api/options/${encodeURIComponent(s)}/review${qs({ portfolio_id, ...contract })}`),
  chain: (s, expiry, width) => request("GET", `/api/options/${encodeURIComponent(s)}/chain${qs({ expiry, width })}`),
  suggest: (s, strategy, expiry, watchlist_id) => request("GET", `/api/options/${s}/suggest${qs({ strategy, expiry, watchlist_id })}`),
  customWatchlistScan: (body) => request("POST", "/api/options/custom-watchlist", body),
  customWatchlistStatus: (id) => request("GET", `/api/options/custom-watchlist/${encodeURIComponent(id)}`),
  optionScanPresets: () => request("GET", "/api/options/presets"),
  scanOptions: (s, body) => request("POST", `/api/options/${encodeURIComponent(s)}/scan`, body),
};
