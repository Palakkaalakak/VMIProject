# VMI Toolkit — Adam Khoo's Value Momentum Investing, all in one

A local investing workstation built from the VMI Master Document (`docs/VMI_MASTER_DOCUMENT.pdf`):
7-step stock analysis with auto-selected valuation methods, a full-US-market superscanner, watchlists with
intrinsic values, buy levels and alerts, multi-portfolio **paper trading** (stocks plus covered calls and
cash-secured puts), and an options chain.

**Source documents** (both in `docs/`): `VMI_MASTER_DOCUMENT.pdf` / `.txt` (the structured master document the rules cite by
line number) and `VMI_VERBATIM_MASTER_DOCUMENT.md` (a lecture-order, near-verbatim record of 55 course videos, added 2026-11-19;
Adam's wording, examples and qualifiers; neither document mentions Bollinger bands, so the chart's Bollinger option is marked as an owner extra).

> **Paper trading only.** No order is ever sent to IBKR. IB is used for market data only.

## Run it

**Windows (one click):** double-click `Start VMI.bat`. First time it creates its own Python environment and installs the
packages (a few minutes, needs Python 3.11+ from python.org with "Add to PATH"), then it starts the app and opens
http://localhost:8000; close the window to stop it. `Update VMI.bat` pulls the latest code from GitHub. (Logic: `vmi/launch.py`.)

**macOS (one click, Apple Silicon or Intel):** install a current Python 3.11 or newer from [python.org](https://www.python.org/downloads/macos/) or Homebrew, and clone this repository with Git. Double-click **Start VMI.command** in Finder. It installs the same packages into a private `.venv`, starts VMI, and opens your default browser. Close the launcher’s Terminal window or press Ctrl+C to stop VMI. Double-click **Update VMI.command** to pull `main` and refresh packages, then restart VMI. For an existing Mac clone that predates these launchers, run `git pull --ff-only origin main` once first. If you copied a Windows checkout to your Mac, do not copy `.venv`; copy or sync your app data separately.

**Linux/development:**

```bash
bash tools/setup_env.sh        # idempotent: installs deps, starts autocommit watchdog + PM2 server
open http://localhost:8000     # web UI   ·   http://localhost:8000/docs  → interactive API docs
python3 -m pytest -q tests     # offline test suite (no network)
```

Run the server on the same machine as **TWS or IB Gateway** with the API enabled (default port 7497, client id
17; see "IB setup" below for the recommended live-login + Read-Only API setup). Cloud hosting such as Cloudflare can't open a TCP connection to TWS, which is why this is a local FastAPI
server rather than a Workers app. Without IB the app still works, falling back to Yahoo for quotes and options.

Settings come from environment variables or `.env` with the `VMI_` prefix (see `vmi/config.py`): `VMI_IB_HOST`,
`VMI_IB_PORT`, `VMI_IB_CLIENT_ID`, `VMI_IB_PORTAL_WORKERS`, `VMI_SEC_USER_AGENT`, `VMI_PORT`, …

Under **Plans → Sizing and automation defaults**, set what happens when free cash falls below the next eligible
paper tranche: use it on the first support (default), or split it across eligible stocks in the same live check or
historical session. This also applies to the Backdater. Position limits, cooldowns, and reserved put collateral still apply.

## Accounts and shared data

VMI asks you to sign in or create an account every time you open it. The browser remembers only the last username;
refreshing the same session does not require another sign-in. Use **Rename portfolio** or **Rename list** without changing their contents or links. Accounts own their portfolios, watchlists, overrides,
alerts and saved scans. In **Portfolio history**, select **Equity** and **Free cash** together (or other metrics).

**First installation:** open VMI on localhost. The setup screen links to GitHub, where you can create a fine-grained
access token for `Palakkaalakak/VMIProject` with **Contents: Read and write**. The repository can be public or private.
Paste the token into VMI and click **Check repository**. The first completed setup sets the two passwords for the shared `admin` user, signs it
in, and offers to copy any legacy local database. Save the generated team recovery key privately; it stays off GitHub.
The app does not require `.env` changes, commands or hardcoded login passwords.

**Other installations:** in the same setup screen, enter a GitHub token scoped to the same repository and the team
recovery key from the original setup. These give the installation write access and the ability to decrypt workspace
backups, so set up only trusted computers. You can also connect ordinary members to an already configured VMI server
over a trusted HTTPS connection, where they need only their VMI login. Do not expose the app to the public internet.
After setup, use **Reconnect GitHub** on the sign-in screen to replace an expired token. New sign-ins and signups need
GitHub access; established sessions can continue locally during a temporary outage.

Administrator authentication requires both configured passwords. Under **Admin → Allow new account registration**, administrators can close or reopen signup across connected installations without affecting existing logins. The Admin tab can open and copy workspaces, reset member
passwords, or disable accounts. Administrators can also correct starting cash and approve negative cash during ledger replay. Encrypted backups and the shared fundamentals cache sync periodically
and can be triggered from **Admin → Sync now**. Keep one writer per workspace; conflicting backup updates are reported
rather than overwritten. If the repository is public, anyone can see the unencrypted fundamentals cache and the filenames
of encrypted backups, which can include VMI usernames. Only share market data your provider agreement permits.

## Interactive charts

Analysis and Moat use the vendored, open-source TradingView Lightweight Charts engine. Switch between candles, hollow candles,
OHLC bars, Heikin Ashi, line, step, area, baseline and columns from **Chart type**. The indicator panel keeps VMI's moving averages,
volume and optional studies. Heikin Ashi uses synthetic OHLC for display only; the studies, volume and tranche levels still use
actual market data. Intraday chart times are in UTC.

Portfolio History, Holdings & Benchmark, Trade Review equity and the margin replay use the same chart tools. Select a primary
series style without changing the values or comparison lines. Baseline shading is relative to the primary series' first loaded
value. Focus a chart and use the arrow keys (or Home/End) to inspect points; where snapshots are available, press Enter or click
on a date to open one. Drawings are browser-local. **Rectangle** shades a price/time zone: click two opposite corners or drag across the chart, then drag any corner to resize. **Reset zoom** fits the loaded range, and Escape exits fullscreen.

## Temporary Streamlit portfolio viewer

This read-only browser viewer uses the existing encrypted backups in the deployed Git checkout. It shows saved paper portfolios, positions, equity history, recent trades and watchlists for the signed-in VMI account only. Admin still needs both passwords and can view only the admin workspace here. No samples, live quotes, IBKR, AI, or trading. New backups appear after the deployment picks up the updated `main` branch; changes that never synced can't be shown.

For [Streamlit Community Cloud](https://share.streamlit.io/), deploy `Palakkaalakak/VMIProject`, branch `main`, entrypoint `preview/streamlit.py`, Python 3.12. Set **App settings → Sharing** to **Only specific people can view this app** before connecting data. Then add the existing VMI team recovery key in **App settings → Secrets** (no additional GitHub token is needed by the viewer):

```toml
[vmi_preview]
recovery_key = "YOUR_EXISTING_VMI_TEAM_RECOVERY_KEY"
```

For a trusted self-hosted temporary instance, the equivalent server-side environment variable is `VMI_PREVIEW_RECOVERY_KEY`. The team recovery key can decrypt all account backups, so never put it in Git, chat, or a public setup form. Account passwords cannot replace it. Invite only intended viewers and remove the deployment and its secret when finished.

## AI Assistant and saved chats

In **AI Settings → Download built-in model**, Windows and macOS use the same Gemma model (about 7.5 GB on disk). Built-in AI on Mac requires macOS 13.3 or newer and enough available RAM; 16 GB or more of system memory is recommended. Apple Silicon uses Metal; Intel uses the upstream CPU build and will be slower. Ollama remains an alternative.

Open **AI Assistant** from the navigation, or **Ask local AI** in Portfolio History to include the displayed chart as context. A tool-capable local model can run the same company analysis as the Analysis tab, compare up to five stocks, inspect statement and valuation inputs, test alternative valuations, screen options, recalculate option payoffs, run portfolio what-ifs, and inspect watchlist, chart, heatmap, and portfolio data. For example, ask it to analyse MSFT and GOOGL, compare their weakest VMI checks, and rerun a valuation under a lower growth assumption. Use **Deep analysis** for more lookups. Background stock scans require their own per-question toggle; the assistant cannot place orders, save valuation overrides, or edit workspace settings. Public web research is off by default.

Use **Save to GitHub** after an answer to keep the conversation and its source/lookup notes. On another VMI installation connected to the same repository and recovery key, sign in to the same account and workspace and choose **Saved chats → Open**. Saving updates the open chat; use **Save as copy** to keep a separate version. A stale revision cannot overwrite a newer save. Unsaved drafts live only in the current browser session, and saving requires GitHub to be reachable. The repository stores encrypted transcripts, not plaintext; these are accessible to anyone with the team recovery key and the corresponding backup file. Removal hides the chat from the library but does not purge its encrypted copies from Git history.

## Features (status)

| Area | Status | Where |
|---|---|---|
| 7-step analysis (track record, growth, moat, profitability, debt, price, entry) | ✅ | `vmi/analysis/steps.py`, `pipeline.py` |
| Valuation auto-selection: DCF FCF / normalised capex / CFO, DNI, P/B (banks, distressed), P/NAV, P/S, PSG | ✅ | `vmi/analysis/valuation/` |
| Adam's cash-flow normalisation (TTM jump → prior FY, plunge → average) | ✅ | `methods.steady_base` |
| Split-adjusted per-share history · single reporting currency for 20-F filers | ✅ | `data/splits.py`, `data/sec.py` |
| Negative equity from buybacks (MCD, AZO, YUM…) — doc §3.5 / §5.1 | ✅ | `vmi/analysis/negative_equity.py` |
| Technicals: trend states, MAs, swing levels, 10-year uptrend, tranche buy levels | ✅ | `vmi/analysis/technicals.py` |
| Superscanner (cheap/broad filters first → deep 7-step; judged tickers pinned) | ✅ (list run verified; full-market run pending) | `vmi/scanner/funnel.py` |
| Paper trading: mid + flat slippage, illiquid debuff, tranches, multi-portfolio, CSP/CC, assignment | ✅ | `vmi/paper/` |
| Watchlists: import (Adam pipe / CSV / TradingView), auto-fill IV + levels, 60s alerts | ✅ | `vmi/watchlist/service.py` |
| Options chain (IB → Yahoo, rows never disappear), VMI CSP/CC suggestions | ✅ | `vmi/options/chain.py` |
| Web UI (analysis, scanner, watchlists, portfolios, options, alerts) | ✅ | `static/` |
| IB fundamentals via a browser login on the portal site (Fundamentals Explorer backend), parallel bulk `sync` | ✅ verified live: full S&P 500 `sync` in ~6 min (497/503) | `vmi/data/ibportal/`, `vmi/data/ib_fundamentals.py` |
| Settings screen: every rule editable in the UI (no code), saved to `config/rules_settings.json` | ✅ | `vmi/settings.py`, `static/js/views/settings.js` |
| Moat = reviewer's verdict; the app gathers the evidence + Adam's 5-source checklist; VMI buy needs a reviewed moat | ✅ | `vmi/analysis/steps.py` |
| Judgement overrides for every input (growth, blend, sources, method, beta, shares, cash/debt, haircut, IV, steps, buy levels, sizing, scanner pin/exclude): UI card, API, CLI | ✅ | `vmi/overrides.py`, `config/judgements.json` |

**Not done yet:** the calibration re-run with the new IB data; full-market
scanner run benchmark; judgement-only calibration cases (BKNG and UNH growth input, NKE/LVMUY on P/S), see
`docs/CALIBRATION.md`; companies with a short history. Progress and reasoning for every change: `Log.md`.

## Paper portfolio contributions

In **Portfolios → Record cash deposit**, enter the USD amount, effective date/time and optional note. Contributions
increase available cash and equity-based sizing room from that time onward; manual dollar allocations and fixed plan
overrides do not change. Headline return is investment gain or loss divided by total paid-in capital. Daily period return
and drawdown adjust for deposits as beginning-of-day flows; exact as-of snapshots use the actual deposit timestamp.
Cash deposits are separate from trades and listed separately in the ledger export.

## Paper portfolio rebalancing

In **Portfolios → Positions**, choose **Rebalance** next to a stock and enter the percentage to sell. The proceeds stay in the portfolio as cash; no replacement order is placed. Shares reserved for covered calls cannot be sold.

New manual and automated stock buys for the trimmed ticker are blocked for 30 calendar days by default. Change this per portfolio under **Plans & sizing → Sizing and automation defaults**, or set it to `0` to disable it. **Update since last run** skips price checks when there is no free cash and keeps its checkpoint so you can retry later.

Admins can choose **Undo trim** or **Undo order** in **Portfolios → Trades** or in the **Ledger**. Enter a reason to remove the mistaken paper fill and replay cash, positions and history without placing a new order. Undoing a trim removes the no-buy period from that trim, and any linked plan level returns to pending. The original fill and reason remain in the audit trail. Undo is blocked if later trades would become invalid, an option would lose collateral, or the same option contract has a later trade. Automatic expiry and assignment entries are not undoable orders.

## Options scanner

In **Options → Portfolio monitor**, pick a portfolio and one watchlist or **All watchlists**.
The scan checks saved put entry levels near spot against free cash and assignment allocation, and screens covered calls
on slower-growth holdings with uncommitted shares. It uses 30–45 DTE, bid-based premium, spread and delta checks, plus
rule-based approximations for price action. Review the chart, earnings and assignment risk yourself. To receive alerts,
check **Monitor during US market hours** and click **Save alert scope**. Recent opportunities show a blocking alert with
**Review in Options**. Neither scanning nor opening an alert places an order.

The complete original options-course attachment is archived at `docs/OPTIONS_MASTER_DOCUMENT.md.fernet`. This public
repository contains only authenticated ciphertext; keep the owner-provided key private. In a local Python environment
with `cryptography` installed, set `OPTIONS_ARCHIVE_KEY_FILE` to your private key file and `OPTIONS_ARCHIVE_OUTPUT` to a private output path outside the repository, then run:

```bash
python -c 'import os, sys; from pathlib import Path; from cryptography.fernet import Fernet; sys.stdout.buffer.write(Fernet(Path(os.environ["OPTIONS_ARCHIVE_KEY_FILE"]).read_bytes().strip()).decrypt(Path("docs/OPTIONS_MASTER_DOCUMENT.md.fernet").read_bytes()))' > "$OPTIONS_ARCHIVE_OUTPUT"
```

Keep the decrypted file outside version control. Its SHA-256 is
`a529ff9cfcdf6151929fcef234e993fbfbebf68e071af56003b0a05e74608d00` (1,706,357 bytes).

In **Options → Find contracts**, choose a watchlist and **Cash-secured puts** or **Covered calls**. Start with a preset or
choose **Custom**. Set expiration, strike, delta, premium at the bid, spread, open interest, and any valuation requirements.
Blank numeric filters are off. To verify cash or share coverage, select a paper portfolio and enter the minimum contract count.
Covered calls can also require the strike to be at or above your share cost. Results show matching contracts and coverage for
individual tickers. **Open chain** takes you to the contract's ticker and expiry. The custom scan never changes alerts or orders.

- **Extremely Constrained:** 3% minimum 30-day premium yield, 5% put buy-target window, and mandatory 52-week IV rank (40 for puts, 50 for calls). It also borrows the updated course stock scanner's $50 price, $30bn market cap, and one million average daily share volume minimums.
- **Balanced:** 2% minimum 30-day premium yield, 30–45 DTE, and a 10% put buy-target window; no minimum IV rank.
- **Flexible:** 1% minimum 30-day premium yield, 14–60 DTE, wider deltas, and no required buy target, valuation or IV rank.

The first two presets use strategy-specific entry thresholds from the [Options Master Document](https://github.com/Palakkaalakak/paper-desk/blob/main/OPTIONS_MASTER_DOCUMENT.md). The strict preset deliberately makes the course's preferred, normally optional IV condition a gate. The custom scan checks up to eight eligible expirations per ticker (nearest 37 days first); narrow the days-to-expiry range or choose an exact date if needed. IB also limits strikes per expiry. IV rank needs underlying IV history; contract IV is not a substitute. Verify earnings, ownership, assignment risk and quote availability independently.

## Data sources (fundamentals)

TWS API 10.47 removed `reqFundamentalData`, and current TWS builds refuse it locally (error 10358) unless your login
has IB's fundamentals-for-API permission. IB still serves the same LSEG data, free, through its Fundamentals Explorer.
The app tries IB first (`vmi/data/ib_fundamentals.py`, each path behind a circuit breaker), then falls back:

0. **IB**:
   - **TWS XML**, which works automatically wherever IB still allows it.
   - **IB's portal site** (`vmi/data/ibportal/`): financial statements plus analyst growth from the Fundamentals
     Explorer backend, read after a browser login. Routes taken from IB's own portal code (`Log.md`). Read-only,
     cached for 14 days, filled by a parallel bulk `sync`; the app only reads the cache.

1. **SEC EDGAR XBRL**: official statements for every US filer. Companyfacts serve deep analysis; frames serve cheap cross-market scans.
2. **stockanalysis.com**: gap fill, ratio histories, newer fiscal years.
3. **Yahoo**: last resort for core items.
4. **FinViz / Zacks / Yahoo / stockanalysis**: consensus growth (plain average, Adam's rule).
5. **FDIC BankFind**: bank CET1.
6. **NASDAQ screener / Wikipedia / GitHub**: universe lists.

Coverage audit: `python3 -m vmi.data.coverage` writes `data/coverage_sp500.json`.

### IB setup (reasoning, evidence and the dead ends are in `Log.md`, 2026-11-05 and 2026-11-06)

Two separate things, using two usernames:

1. **Live quotes: IB Gateway (or TWS) on your live login**, API port 7496 / 4001, with Read-Only API ticked. The app finds
   the port itself (tries 7496, 7497, 4001, 4002; set `VMI_IB_PORT` only to force one). It only reads market data; its
   paper trading is simulated locally. It also resolves ticker → IB contract id (cached 180 days).
2. **Fundamentals + analyst growth: a browser login on your PAPER username** (no gateway, no Java). IBKR's Client Portal
   Gateway cannot carry these routes (it redirects them; verified 2026-11-06), so the app drives your installed Edge/Chrome. On macOS, VMI installs Playwright Chromium on first IB browser login if neither can be opened. For the CLI commands below, use the launcher's Python environment (`.venv/bin/python` on macOS or `.venv\Scripts\python.exe` on Windows):
   ```bash
   pip install playwright
   ```
   ```bash
   python3 -m vmi.data.ib_fundamentals check AAPL MSFT --no-tws
   ```
   ```bash
   python3 -m vmi.data.ib_fundamentals sync --sp500
   ```
   Start IB Gateway first (step 1): `sync` resolves contract ids before opening the browser. After the login it copies the
   browser's cookies into a fast HTTP client (8 tickers in parallel); if the portal refuses that, the browser does the work. Log in with the paper username in
   the window that opens; the command continues by itself. Results are cached 14 days, so repeat about every two weeks.
   `check` saves raw JSON to `data/ib_portal_samples/`. `/api/health` shows the TWS path state.


## Ledger, journal, option book, automation (paper portfolios)
- **Ledger** (`#/ledger/ID`, `vmi/paper/ledger.py`): the trade list is the source of truth; cash and positions are a replay of it.
  An order added or edited by hand is a genuine order, exactly as if executed that way at that date and time (not a what-if);
  every change needs a reason and is kept in the audit trail (before/after rows). Drift check + rebuild, JSON export of everything.
- **Journal**: each trade stores what was known (trimmed VMI analysis, portfolio state, quote, plan level, tags, thesis); daily
  marks per portfolio/position/plan (`vmi/paper/journal.py`).
- **Review** (`#/review/ID`, `vmi/paper/review.py`): FIFO lots with path stats and what happened after the sale, behaviour flags,
  breakdowns and what-ifs (keep, sell at X over IV, tranche exits, stop/target, hold N days, all-at-once entry, covered calls, benchmark).
- **Option book** (`#/optionbook/ID`, `vmi/options/payoff.py`, `book.py`): payoff curves, breakevens, greeks and price x IV x date
  grids, saved after every option trade and daily, recomputable with no IBKR connection.
- **Plans** (`#/plans/ID`, `vmi/paper/autotrade.py`): tranche levels per stock, sizing by watchlist size (default) / target count /
  manual $, auto-fill or alert-only per portfolio, regular hours only, offline backfill from daily bars (dated that day). Buy levels can repeat if allocation remains; the default three-weekday cooldown applies only to the same level (editable in Plans).
- Design and backend entry points: `docs/LEDGER_AUTOMATION_PLAN.md`.

## Calibration vs Adam

`python3 -m vmi.analysis.calibrate [--judged]` compares our IVs with Adam's (`tests/fixtures/adam_reference.txt`).
Policy (from `docs/CALIBRATION.md`):

- Stay near Adam's numbers, and err conservative.
- Only flat, fixed adjustments are allowed (currently IV −10%); no fitted transforms.
- Distorted cases go in per-ticker judgements, never into the general formula.

`tools/growth_vs_adam.py` isolates growth-input error from model error.

## Architecture (how to change things)

```
vmi/
  rules.py            every VMI threshold as frozen dataclasses — change a rule HERE, nowhere else
  config.py           environment settings
  data/               providers → provider-agnostic models (models.py). Analysis never imports a provider.
    fundamentals.py   resolve(ticker): IB → SEC → stockanalysis → Yahoo merge + TTM reconciliation
    ib_fundamentals.py  IB coordinator: TWS XML → Client Portal Gateway; CLI `check` / `sync`
    ibportal/         portal client: routes.py (all URLs) · browser.py (login) · client.py (read-only HTTP) · parse.py · service.py (cache, sync)
    breaker.py        circuit breakers for optional sources (state shown by /api/health)
    market.py, ib.py  quotes / history / options (IB first, Yahoo fallback); market_hours.py = session logic
  analysis/
    consistency.py    single definition of "consistently increasing" (Step 1 AND valuation use it)
    negative_equity.py, steps.py, technicals.py, classify.py, pipeline.py
    valuation/        core.py (DCF math) · growth.py · methods.py (REGISTRY of methods) · selector.py
  paper/              fills.py (fill model) · sizing.py · engine.py (portfolios, orders, expiry)
  options/ scanner/ watchlist/
  store.py            SQLite (SQLAlchemy); judgement overrides merged from config/judgements.json
  api/                FastAPI app; jsonsafe.py makes every response JSON-safe (numpy/NaN)
static/               no-build ES-module UI: api.js (only HTTP client) · ui.js (helpers, sortable table)
  js/views/*.js       one module per screen exporting render(root, params) [+ destroy()]
tests/                offline pytest (golden examples from the doc)
tools/                autocommit watchdog, save.sh, setup_env.sh, diagnostics, experiments
```

Recipes:

- **New valuation method:** write `fn(ctx) -> ValuationResult` in `methods.py`, add it to `REGISTRY`, then list it in `selector.candidate_methods`.
- **New data provider:** return a `Fundamentals` / `Estimates` from `vmi/data/<provider>.py`, then merge it in `fundamentals.resolve` or `estimates.SOURCES`.
- **New UI screen:** create `static/js/views/<name>.js`, then add one entry to `ROUTES` in `app.js` and one nav link in `index.html`.
- **Override anything for one stock:** `python3 -m vmi.overrides schema` lists every key; `set TICKER key=value --note "why" [--commit]` applies it (the UI's Judgement overrides card does the same). New key: one line in `vmi/overrides.py` plus the line that applies it.
- **Change a threshold:** Settings screen in the UI (or `PUT /api/settings`); the defaults live in `vmi/rules.py`. For experiments: `RULES.with_overrides(...)` or `tools/haircut_sweep.py <section.key> <levels…>`.
- **IB changed a route or field:** edit `vmi/data/ibportal/routes.py`. To map another IB row label, add it to `LABELS` in `vmi/data/ibportal/parse.py`.

## Ground rules for contributors

See `docs/GROUND_RULES.md`. In short:

- Commit constantly (the watchdog runs every 30s).
- Log every change in `Log.md`: what, why, files, verification, open items.
- Never stop to wait.
- Research first.
- No patch-over-patch: restructure instead.

## Deployment

A local server (FastAPI + PM2, port 8000) running next to TWS. Not deployable to Cloudflare, because TWS needs a
local TCP connection.

Repo: https://github.com/Palakkaalakak/VMIProject (branch `main`). Last updated: 2026-11-04.
