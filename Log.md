# Engineering log

**For every future change (AI or human):** add an entry at the top of "Entries" (newest first) with what
changed, why, the files touched, how it was verified, and what is left open. Update "Current state" when an
entry changes it. Keep the evidence (links, versions, dates) for any claim about an outside system, because
those claims go stale and the next person has to be able to re-check them.

Related docs: `README.md` (overview, architecture, recipes), `docs/GROUND_RULES.md` (owner's rules),
`docs/CALIBRATION.md` (intrinsic-value calibration against Adam's numbers).

---

## Current state (2026-11-05)

- Offline test suite: `python3 -m pytest -q tests`, 89 passing.
- Fundamentals: SEC EDGAR → stockanalysis → Yahoo, merged in `vmi/data/fundamentals.py`. IB is tried first:
  TWS XML (works only if IB still permits it for your login), then the Client Portal Gateway
  (`vmi/data/ibportal/`). **The gateway path is implemented and offline-tested, but it has not been run
  against a real logged-in gateway yet.** The first live run is the `check` command below.
- **NEXT TASK (owner, 2026-11-07): the handoff is `docs/WATCHLIST_TASK.md` (repo root > docs; read it first).** The local session must use the scanner (with IB data) to
  build one stock watchlist per configuration (Growth 4%/5%, Balanced 5.5%/3%, Withdrawal Max 7.5%/1%). It is NOT asked to
  predict whether the targets are achievable; the two-sleeve simulation below went beyond the brief and is background only.
  Owner: every chosen company's moat must be re-reviewed manually with outside information, following Adam's Step 3 method
  (`docs/WATCHLIST_TASK.md`, moat section); saved through the Moat evaluation page. Owner: watchlists hold WIDE-moat companies only (narrow and none are dropped).
  Owner: the scanner does not account for moat, so a large steps 1-5 count is expected; no rule changes (see the size note in
  `docs/WATCHLIST_TASK.md`).
- **Separate research track (not part of the app):** two-sleeve withdrawal study in `vmi/research/` + `tools/two_sleeve_*.py`,
  `tools/scanner_baskets.py`, report `docs/TWO_SLEEVE_RESEARCH.md`. Nothing in `vmi/` (scanner, pipeline, API, UI) imports it
  or was changed for it. To continue locally: `PYTHONPATH=. python tools/two_sleeve_study.py`, then
  `tools/two_sleeve_reserve_sweep.py`, `tools/two_sleeve_report.py`; run the scanner (S&P 500) with IB fundamentals synced and
  re-run `tools/scanner_baskets.py` (it reads `data/research/scan_sp500.json`, git-ignored, produced by a scanner run).
  First open item: review moats of the 110 steps-1-5 names, then re-run with IB data. See the 2026-11-07 research entry.
- Open items: a live gateway check on the owner's PC; full-market scanner benchmark; judgement-only
  calibration cases (BKNG/UNH growth input, NKE/LVMUY on P/S); companies with a short history.

### Where to change what

| To change… | Edit |
|---|---|
| an IB route, gateway path or IB field name | `vmi/data/ibportal/routes.py` (only there) |
| how an IB row label maps to our concepts | `LABELS` in `vmi/data/ibportal/parse.py` |
| IB cache keys / TTL / sync behaviour | `vmi/data/ibportal/service.py`, `ttl_ib_portal` in `vmi/config.py` |
| the order IB sources are tried, breaker pauses | `vmi/data/ib_fundamentals.py` |
| a VMI threshold | Settings screen in the UI (stored in `config/rules_settings.json`); defaults in `vmi/rules.py` |
| a data provider or the merge order | `vmi/data/<provider>.py`, `vmi/data/fundamentals.py` |
| business-type classification | `vmi/analysis/classify.py` |
| a per-stock judgement (any input) | `python -m vmi.overrides …`, the UI card, or `config/judgements.json`; new keys in `vmi/overrides.py` |
| how analyst growth sources are combined | `blend` in `vmi/rules.py` (`GrowthRules`) |

---

**Handoff for the local session: `docs/WATCHLIST_TASK.md`** (scanner watchlists per withdrawal configuration; wide-moat only, manual moat re-review).

## Entries

### 2026-12-09 — macOS launcher, IB browser and built-in AI

- Added Finder start/update launchers alongside the Windows batch files. Both start paths use `vmi.launch`; dependency stamps are scoped to the venv, local listener replacement no longer needs a system-wide socket list, and macOS Terminal hangup stops the app.
- IB browser login still tries Edge and Chrome first, and can install Playwright Chromium on a Mac without either browser. No deployment, account format, portfolio rules or IB market-data routes changed.
- The AI settings now install the native llama.cpp archive while sharing the Gemma model and assistant code with Windows. The [b13084 release](https://github.com/ggml-org/llama.cpp/releases/tag/b13084) and its [build configuration](https://github.com/ggml-org/llama.cpp/blob/b13084/.github/workflows/release.yml#L97) confirm ARM64 Metal, Intel CPU and macOS 13.3; the published archives were inspected for the executable and relative dylib links. macOS uses system memory readings rather than NVIDIA telemetry.
- Checked the scripts and cross-platform regressions in the Linux sandbox. Finder, actual Metal inference, and authenticated IBKR connections on a Mac remain unverified.

### 2026-12-05 — Portfolio CAGR and grounded local research

- Portfolio history and printable reports now show time-weighted CAGR (one year of funded history with positive equity), deposit totals and investment P&L excluding contributions. The same figures feed the assistant.
- `ai_portfolio.py` and `/history/ask` seed current positions from the signed-in workspace rather than relying on browser chart summaries. The local assistant can page composition, history, deposits, daily marks and ledger detail, run the seven-step analyser, and start a bounded stock list scan or read saved results. App tools default on in the portfolio UI; public web research remains optional.
- Both complete VMI core-course reference files are indexed locally. Relevant excerpts with source and line ranges are attached to chat, with a tool for additional excerpts.
- Verified: 383 offline tests passed, including portfolio/price replay, analyzer and scanner dispatch, and a mocked local-model regression for actual holdings even when `estimated_positions` is zero. Live local model and market data were not exercised in the sandbox.


### 2026-12-05 — Three-year Backdater

- Raised the explicit replay limit to 1,096 calendar days (three years including a leap day). The Plans API provides the same maximum to the UI. Long explicit runs and checkpoint updates request five years of daily data, then slice to the requested dates; routine automation still uses its original one-year feed.
- Added regression coverage for a first-day fill three calendar years back in full and checkpoint-update modes. The Backdater still applies configured levels to historical bars; it does not reconstruct point-in-time investment decisions.

### 2026-12-03 — Superscanner passes require evidence; zero results replace the old run
- ALL exposed a distinction lost in the scanner: ordinary Analysis allows the course's qualitative insurer debt exception, but Ultra needs verifiable evidence. Missing efficiency inputs, fabricated zero debt/interest, and fewer than the configured number of debt ratios no longer qualify. Ultra requires ten consecutive fiscal years, not nine plus a TTM observation, and does not accept forced passes on its mandatory data steps.
- Final shared screening verifies required steps, chart history, size and exclusions after prefilters. Preset-specific category/growth/yield/PEG conditions run server-side; each scan owns a rules snapshot and a versioned cache. The results screen shows the originating run and preset, including zero-match runs and explicitly labeled older snapshots and runner-ups.
- Evidence: scanner, fiscal-record, normalisation and valuation regressions. Live market-wide hit count and the original ALL scan snapshot have not been verified.


### 2026-12-02 — Paper cash contributions and watchlist options review

- **Cash ledger:** Added effective-dated external contributions, cash-inclusive replay and exports, and flow-adjusted performance. Contributions expand equity-based sizing without inflating investment P&L; manual and plan-fixed dollars are unchanged, and later cash cannot fund an earlier recovery buy. Changes span `vmi/paper/`, `vmi/store.py`, the portfolio API and UI.
- **Options:** Added workspace-scoped background scans for one or all watchlists and opt-in US-hours monitoring. The portfolio-aware screen checks entry targets, conservative bid yield, business/growth, price action, and uncommitted cash or shares. Preserved editable ticker presets. Blocking alerts and historical alert links open an exact-contract review, not an order. Scoped quote caching and one-contract refresh preserve stale display rows without using stale books for fills. Live paper fills protect reserved cash/shares and reject expired contracts.
- **Archive:** Committed the original course as authenticated ciphertext only; the privately supplied key decrypted to the original recorded byte count and SHA-256. README includes recovery instructions.
- **Verification:** 365 offline test cases passed (including five Node scripts), plus edited ES module syntax and `git diff --check`. New regressions cover contribution timing and returns, option gains, fixed sizing, collateral, scoped options scanning/review and alert deduplication. No live provider latency benchmark was run. The Chromium smoke test could not start because the sandbox lacks `libatk-1.0.so.0`.

### 2026-12-02 — Independent tranche cooldown, tidy names, and admin signup controls

- **Paper trading:** Replaced cross-tranche gap staggering and permanent buy-level completion with a configurable weekday cooldown per support, using actual ledger fills. Applies to live, offline and explicit recovery and plan-matched one-click buys. Sizing still uses remaining allocation; removed the flat $25 minimum and round shares down. No change to one-shot sell levels. Added pause/resume without deleting a plan or silently catching up the paused interval on resume.
- **Workspace and accounts:** Added in-place portfolio and watchlist renaming (keeps IDs, links and contents) and an administrator-only signup switch stored in the shared encrypted GitHub settings. Closing signup leaves existing logins unaffected.
- **Verification:** 352 offline Python tests and all five JavaScript scripts passed; edited JavaScript syntax and `git diff --check` passed. Live provider, live GitHub account configuration and browser behavior were not exercised.

### 2026-12-02 — Size missed buys against the ledger and current holdings

- **What / why:** Add missed buys and Update since last run now cap each buy at its planned tranche and the room left in both the historical and current positions. Current exposure uses a market mark when available, rather than the possibly much lower historical trigger. Recovery links prior fills without treating repeated fills at one support as hits at other supports, skips touches before a later full exit, and respects existing tranche schedules and below-IV requirements at the simulated execution price.
- **Files:** `vmi/paper/autotrade.py`, `vmi/paper/ledger.py`, `static/js/views/plans.js`, and `tests/test_autotrade.py`. Buy-only recovery no longer settles options as a side effect and rejects fills that would draw on current put collateral.
- **Verification:** 346 offline Python tests passed, including recovery regressions. JavaScript syntax and `git diff --check` passed. No live provider or browser session was exercised.

### 2026-12-01 — Support public GitHub repositories for VMI sign-in and sync

- Removed the repository visibility requirement from `vmi/github_sync.py`, keeping GitHub token/API error handling, VMI credentials, and backup encryption unchanged. Updated `README.md` to explain which synced data is visible in a public repository.
- `tests/test_accounts.py` runs setup, registration, sign-in, encrypted backup restore, cache sync, and access revocation against both public and private mock repositories. Offline suite: 337 passed. Live sign-in was not tested.

### 2026-12-01 — Chart tools, guided Plans, and additive recovery

- **What / why:** Expanded the shared chart rail with rays, vertical markers, zones, Fibonacci retracements and measurements; added an Indicators picker with RSI, MACD and Donchian without replacing the existing moving averages or stochastic. Split manual sizing from automatic paper execution and added an explicit watchlist-support creator, so sizing a manual order does not opt the user into unattended fills.
- **Recovery:** Added an explicit date-window buy-only scan and a checkpoint-based update. Both reuse ledger validation and preserve existing order rows; the original buy/sell scan is still available under Advanced. Explicit scans refresh provider history, exclude today's New York bar, report incomplete runs, and leave the checkpoint retryable on data failure. Unchanged plan levels retain their saved fills after edits.
- **Files:** `static/css/app.css`, `static/js/{api,chart_drawings,chart_view}.js`, `static/js/views/plans.js`, `vmi/api/app.py`, `vmi/data/market.py`, `vmi/paper/autotrade.py`, chart and automation tests, and `Learning_doc.md` (owner rules, implied handoff log convention, and reusable lessons).
- **Verification:** Offline Python suite: 325 passed. All five `tests/js/*.mjs` scripts passed using Node ES-module mode, including drawing persistence/undo and indicator warm-up. `git diff --check` passed. Chromium smoke was attempted but the sandbox lacks GTK/AT-SPI/X11 runtime libraries (`libatk-1.0.so.0` first); browser layout/interaction and live provider behavior remain unverified in this session. No outside-system behavior was assumed to be live-verified.


### 2026-11-26 — Heatmap uses Price vs IV too
- Heatmap metric `discount_to_iv` became `price_vs_iv` = (price - IV) / IV: -20% = price 20% below IV (undervalued, drawn green), +20% = overvalued (red); labels and legend follow. Tests updated; suite passes. Not re-checked in the browser.


### 2026-11-26 — "Price vs IV" replaces the margin-of-safety display (sign inverted)
- Owner: show how far the price is from intrinsic value with undervalued NEGATIVE: IV 100, price 80 = -20% (undervalued); price 120 = +20% (overvalued). Same number as the margin of safety with the opposite sign (price/IV - 1), so only the DISPLAY changed (`fmt.gap` in ui.js): scanner column, watchlist column and picker, Analysis KPI, overview calculator, review table, and the scanner's condition builder ("Price vs IV %"). Stored field `margin_of_safety` and Adam's rules unchanged (a 10-15% margin of safety = price 10-15% below IV = -10% to -15% here); the older "Min/Max margin of safety %" filters keep their original meaning and say so.
- Evidence: tests/js/lists.mjs (IV 100: price 80 -> -20.0%, price 120 -> +20.0%, at IV 0.0%); suite passes. Not re-checked in the browser.


### 2026-11-26 — Stock Oracle features, step 5: watchlist columns, portfolio breakdown, S&P 500 heatmap (Sonnet-built, Opus-reviewed)
- **Watchlist columns:** "Columns" picker (growth, ROE, ROIC, margin, MOS, PEG, yield, steps, moat, distance to level, cap, beta...), saved per watchlist in the browser, green/yellow/red flags from one table (`vmi/watchlist/flags.py`) using the app's rule thresholds; `GET /api/watchlists/{id}/metrics` (cached analyses, 6 h). Flag cut-offs with no course rule (chosen by the builder, change freely in flags.py): MOS green above 0; steps green at 5+, yellow 3-4; yield green at the 5% rule, yellow at the 3% screen; distance to level green within the near-level rule, yellow within 3x; net margin red only for a loss.
- **Portfolio Breakdown card:** donut pies by sector, country, category, strategy tag (by market value, cash and an "Options" slice at absolute leg value); strategy tag per holding (new table `position_tags`, deleted with the portfolio). `GET /api/portfolios/{pid}/breakdown`, `POST .../tags`.
- **Heatmap page** (nav "Heatmap"): S&P 500 treemap by sector, tile size = market cap, colour = 1-day / 1-month / YTD change or discount to IV (grey where the latest scan has no IV); `GET /api/heatmap`. First load about 55 s (500 price histories), then cached.
- Evidence: 285 tests pass (tests/test_lists.py, tests/js/lists.mjs); Chromium: columns and flags, four pies, tag persists, 501 tiles, tile click opens the analysis; no console errors. Unverified: sector/category pies only on a one-stock portfolio; discount-to-IV only has tiles for stocks in the last scan; heatmap prices are cached daily closes (up to 6 h old).


### 2026-11-26 — Stock Oracle features, steps 2-4: "More detailed overview" tab (Sonnet-built, Opus-reviewed)
- Analysis page now has two tabs: **Analysis** (the old page inside `#an-pane-analysis`, unchanged apart from the wrapper) and **More detailed overview** (lazy-loaded, choice remembered in the browser): sticky sub-menu with Snapshot, Financial trends (line/bar, annual/quarterly, 5y/10y, price overlay), Statements (income, balance, cash flow in millions with a TTM column), Company metrics (latest, 5y and 10y average, trend, sparkline), Efficiency charts (revenue vs receivables, cash conversion cycle), Valuation calculator (live preview, green/yellow/red gauge, reset, save as my override), Dividends, Earnings. Files: `static/js/views/overview*.js`, `charts.js` (`barChart`, `sparkline`, pure helpers), `tests/js/charts.mjs`.
- Bug found and fixed on the way (backend): `/metrics` failed for every ticker because ratio series end with a point labelled "TTM" (`int("TTM"[:4])`); annual labels now use the calendar year of the period end (JPM showed "2025" three times).
- Evidence: 274 tests pass; Chromium on MSFT, KO, JPM, RDDT: all 8 sections load, no console errors, no NaN/undefined text; growth edit in the calculator moved the gauge. NOT exercised: Save as override, quarterly mode and the Lines toggle in the browser. Observations: KO yield history has a one-month dip (2.1% in 2025-08, likely the 12-month window), JPM free cash flow is large and negative (bank data), Analysis-tab DOM only compared by text length, not diffed.


### 2026-11-26 — Stock Oracle features, step 1: data endpoints for the "More detailed overview" tab
- Owner picked from the Stock Oracle research (Sonnet sub-agent over the course docs, stockoracle.com and a review): financial trends chart, statements tables, company metrics, preset ratio charts, overview snapshot, live IV calculator + gauge, dividends tab, earnings tab, watchlist metric columns, portfolio visualizer, S&P 500 heatmap. Built by Sonnet sub-agents, orchestrated and reviewed by Opus; the current analyser stays unchanged.
- Backend (`vmi/analysis/overview.py`, routes under `/api/analysis/{symbol}`): `statements` (millions, TTM column on annual), `trends` (+ month-end price), `metrics` (margins, ROE, ROIC: latest, 5y/10y average, trend word; revenue vs receivables; cash conversion cycle), `snapshot`, `valuation/preview` (POST, saves nothing, uses the SAME `classify_business` / `build_context` now extracted from `analyse_ticker`, so unchanged inputs give the analysis IV), `dividends` (history, yield history, payout, 3/5/10y growth, next dates), `earnings` (next date, EPS actual vs estimate, quarters, SEC 8-K Item 2.02 releases; call transcripts are paid data and not included). New cached helpers in `market.py` (dividends, calendar, earnings dates) and `filings.recent_8k`.
- Evidence: tests/test_overview.py (19), full suite 272 pass; live check for KO of calendar, dividends, earnings dates and 8-K releases. UNVERIFIED live: valuation preview, trends, metrics, snapshot routes; ROIC and cash-conversion series only on fixtures.


### 2026-11-25 — Explainer: logical conclusions need no source
- Owner: things that are logically derived need no source. The explainer prompt now says web facts about the company need a URL (or "not found in the sources"), while conclusions that follow from the app's own figures or plain reasoning are stated without one, marked as reasoning. tests/test_ai_explain.py checks the rule is in every section prompt.


### 2026-11-25 — AI "Explain this company" (deeper read with context and links)
- `vmi/ai_explain.py` + `POST /api/analysis/{symbol}/ai-explain?level=quick|deep&fresh=` + an "Explain this company" card at the bottom of the Analysis page (shown only when the built-in AI is ready). Reuses the moat AI's research helpers (code searches and reads pages, the local model extracts and writes). Sections: How it makes money, Industry and competitors, History, Management and capital use, What moves the business, Recent events and risks, then one section per metric group (Returns: ROE and ROIC, Margins, Growth and consistency, Debt and balance sheet, Cash flow and efficiency, Valuation), Glossary, Further reading (links found in the sources, the SEC filings page, Wikipedia search).
- Each metric section is handed the app's OWN numbers (latest, judged basis, 5-year average, loss years, rules and PASS/FAIL, margin history) and asked: what it measures, why it is at this level (which business or trait), how it compares with the company's own average and what is usual and why, and the reasons found if it is below usual. Prompts: app figures are facts, every cause cites a URL or says "not found in the sources", general background labelled "(general knowledge)", no advice. Cached 3 days; never a verdict.
- Evidence: tests/test_ai_explain.py (5, fake model and fake research: sections, links, figures in prompts, no-guessing rules, cache, endpoint needs the built-in AI); card render checked in Chromium with a MOCKED answer. NOT run against the real model (owner asked not to test the AI yet): quality, speed (about 20 model calls at quick) and source quality are UNVERIFIED.


### 2026-11-25 — Entry-timing tracker (buy on the touch or wait for confirmation?) and alert-only gap stagger
- **Tracker** (`vmi/paper/entry_timing.py`, table `support_touches`, `/api/touches`): every touch of a watchlist support or plan level is recorded once per level; the owner is asked "still waiting for confirmation?" on the Alerts page at most once per 2 days (showing the prompt counts as asking; **no answer = assumed waiting** until a buy). Every BUY carries an entry type: on touch / confirmed / special (required select in the Analysis trade form; automatic plan fills and back-fills are on touch); stored in the trade context and tag `entry:<type>` and linked to the open touch. A touch lapses when price leaves the zone (3x the alert tolerance) or after 42 days.
- **Evidence** (Alerts page card): per group (on touch, confirmed, special, waited and never bought): count, price paid vs the touch price, 20- and 60-bar return, breakdown rate (fell >5% below the level within 20 bars) and unbought-then-rallied rate, plus a one-line verdict once 10 touches have finished. Owner evidence only: no trading rule changed.
- **Gap rule** (already built 2026-11-11: highest tranche now, the others `gap_stagger_days` trading days apart, each fills only if price is still at/below its level and below IV): alert-only plans were not staggered; now they are (one alert now, the rest on their dates).
- Evidence: tests/test_entry_timing.py (7), test_autotrade alert-only gap test; browser check of the prompt, answer and the "choose how you are entering" guard. 248 tests pass.


### 2026-11-19 — Update VMI.bat no longer stops on local changes
- The owner's PC folder had local modifications they did not make, so the old script refused to pull. Now it sets any changes aside with `git stash push --include-untracked`, pulls (fast-forward only), and puts them back with `git stash pop`; if the pull or the pop fails it says the changes are safe in the stash. New `.gitattributes` (`* text=auto`, `*.bat` CRLF) so Windows line-ending rewrites stop showing up as changes.
- Evidence: the exact git sequence tested in a temp repo (modified tracked file + untracked file: pulled, both restored, stash empty). The .bat itself UNVERIFIED on Windows (cannot run here); the file keeps CRLF endings (checked).
- I cannot reach the owner's folder from here (no computer attached), so they need to run the update once themselves.


### 2026-11-19 — Built-in AI (no Ollama / LM Studio needed)
- `vmi/ai_runtime.py`: Settings > "AI helper" > Download fetches, into `data/ai/`, the newest Windows CUDA build of llama.cpp's `llama-server` (Vulkan fallback; asset chosen from the latest GitHub release at run time) with its CUDA runtime, plus the GGUF model Qwen3-14B Q4_K_M (about 9 GB, Hugging Face). Resumable. The server starts only when an opinion is requested (all layers on the GPU) and stops after 10 idle minutes. An already-running Ollama is used first if it has the model.
- `vmi/ai_helper.py` picks the backend; `/api/ai/status|download`, `DELETE /api/ai/model`; the moat-page AI card appears when either backend is ready.
- Verified here: asset selection, resumable download, status, Settings card (shows "Windows + NVIDIA only" on this Linux container). UNVERIFIED (no GPU/Windows here): the actual download from GitHub (the API is blocked in this container), server start-up on the RTX 5070 Ti (Blackwell needs a CUDA 12.8+ build; the newest is picked), answer quality and speed. Use Settings to try it and report what it says.
- Tests: tests/test_ai_runtime.py (4); 213 tests pass.


### 2026-11-19 — One number one meaning (scanner vs analysis); chart indicators
- **Parity audit (MSFT, RDDT):** MOS, IV, growth, steps were already identical; ROE/ROIC differed under normalise (row = latest year, Step 4 = average) and **net margin differed even un-normalised** (row 41.2% / RDDT 32.1% = latest TTM-style NI/revenue; Step 1 judged 40.3% / 24.1% = fiscal-year). Fix in `analyse_ticker`: `metrics.roe`, `roic`, `net_margin` now ARE the values the steps judged (average when normalise is on, else latest fiscal year), `metrics.basis` names which, `roe_latest` / `roic_latest` keep the other number. Scanner columns and the Analysis header show the basis in parentheses ("(FY)" / "(avg)", "latest FY 4%" underneath when they differ).
- Evidence: tests/test_parity.py (2, full pipeline with faked data); 209 tests pass.
- **Chart:** Bollinger (SMA 20, 2 sigma) ON by default; new Stochastic (5, 3, 3) pane with 80/20 lines and an overbought/oversold readout (not in either course document: tagged owner); 20/40 EMAs can be ticked on any timeframe, with the note that Adam means them for weekly and monthly. Verified in Chromium on MSFT. Tests: tests/js/chart.mjs stochastic cases.


### 2026-11-19 — Deep pass in a real browser (phase 8)
- Server run in the container, Chromium sweep of every route (scanner, settings, watchlists, portfolios, alerts, options, analysis, moat): no console errors, no failed requests (IB offline, Yahoo fallback).
- Checked live: moat page (at-first-sight table, 5/5 guided questions and final screen, chart with weekly EMAs, horizontal-line drawing), analysis page (per-stock normalised and 10-year switches change the header and Step labels for RDDT, chart inside Technicals, the valuation now shows rate 10.0%), scanner (size line in the preset note, operator condition "ROE between 25 and 40" filtered 4 rows to 3, runner-ups toggle, save and reopen a scan, readable titles with (?) in Settings).
- Live scan of 10 names with the ULTRA preset and runner-ups: 8 reached the deep stage, 0 pass every bar (the preset is meant to be that strict), 4 runner-ups listed with what each missed (MSFT, AAPL, FAST, COST); WST dropped cheaply on "net margin fell 4 years in a row", ODFL on 3 down revenue years. Deep stage of 8 names took about 7 s.
- Layout fixes found: runner-up / fresh tick boxes stacked above their text (now `label.check`), conditions builder moved to the top of the filters panel.
- NOT verified: IB live data (IB was offline here), Ollama AI opinion, a full S&P 500 / full-market scan timing.


### 2026-11-19 — Optional local AI second opinion on the moat page (phase 5b)
- `vmi/ai_helper.py` talks to a local Ollama server (default `http://127.0.0.1:11434`, model `qwen3:14b`, change with `VMI_AI_URL` / `VMI_AI_MODEL` in `.env`). The card on the moat page appears ONLY when that server answers; it sends Adam's moat rules (his words) plus this company's at-first-sight signals, peers and annual-report passages, and shows a 150-word opinion labelled "minor help", never saved, nothing leaves the PC. The paragraph under "At first sight" works without it.
- UNVERIFIED on the owner's PC: no Ollama here, so only the prompt, the reply parsing and the "unavailable" path are tested (tests/test_ai_helper.py).


### 2026-11-19 — Chart view and the second document (phases 6 and 7)
- **Chart** (`static/js/chart_view.js`, vendored TradingView lightweight-charts 4.2.3, Apache 2.0, in `static/vendor/`): candles, O/H/L/C + change + volume readout on hover, timeframes 5m / 15m / 1h / Daily / Weekly / Monthly, ranges 3M-All, volume, Adam's set (SMA 50 blue, 100 orange, 150 green, 200 red thick; EMA 20 red, 40 blue thin; doc 1 section 6.2), the 20/40 EMAs start ON only on weekly and monthly (his timeframe rule, 6.4), Bollinger 20,2 marked "owner" (in neither document), trend-line and horizontal-line drawing kept per ticker and timeframe in the browser. Shown under "Your verdict" on the moat page and inside Technicals on the Analysis page. Daily bars come from IB when connected (label "IB (live)"), everything else from Yahoo; `/api/bars/{symbol}?interval=`.
- **Second document** `docs/VMI_VERBATIM_MASTER_DOCUMENT.md` added and listed in README. Read for: technicals (50/150 crossover plus slope on DAILY candles only; 200 SMA alone; MAs as support: matches doc 1), pricing power (raise prices every year without losing share; used in the new brand-or-pricing-power source).
- Evidence: tests/js/chart.mjs (SMA/EMA/Bollinger maths), tests/test_api_ledger.py bars endpoint; 204 tests pass. Chart look UNVERIFIED until the browser pass.


### 2026-11-19 — Moat page: brand OR pricing power, Guided evaluation, "At first sight" (phase 5)
- **Brand OR pricing power:** new source `pricing_power` shares the first slot with `brand`; ticking both counts once (`moat_verdict`), so the 3-of-5 rule is unchanged. Verdict form labels them 1a / 1b.
- **Guided evaluation** (button on the moat page; `static/js/moat_guide.js`): seven questions in Adam's order (brand or pricing power, switching costs, network effect, barriers, scale, competitors, how long the advantage lasts), each with Adam's words, search links for the company, the app's own evidence where it has some, your yes/partly/no and a note; ends with the sources count, the verdict, score and an optional overall comment, saved like the manual form (`moat_grade` / `moat_sources` / `moat_score` + note).
- **At first sight** (`vmi/analysis/first_sight.py`, shown above Evidence): margin level, 5-year margin trend, versus competitors, industry position, pricing power, track record, and one paragraph. Each signal says `adam` (a test he states) or `inferred` (he gives no bar; bands read off his examples: Visa 78% / Microsoft 68% gross = very high, Singapore Airlines 16% = low; the constants are at the top of the file). UNVERIFIED as a judge: the bands are inference, the paragraph is a screen, not the verdict.
- Evidence: tests/test_first_sight.py (5), moat source test; 202 tests pass. Browser look UNVERIFIED until the deep pass.


### 2026-11-19 — Analysis tab: per-stock "10-year record only" and "normalised"; RDDT mismatch explained (phase 4)
- Two tick boxes in the Analysis tab toolbar (not Settings), remembered per ticker in the browser: **10-year record only** (`track.min_years` 10 for this analysis) and **normalised (this stock)**. `/api/analysis/{symbol}?ten_year_only=&normalise=` builds a per-request rules copy (`RULES.with_overrides`), Settings are never touched (test asserts it). The header shows "10-YEAR ONLY" / normalise state.
- **RDDT:** the scanner row showed the LATEST ROE (32%) and its scan ran un-normalised, while the analysis page ran normalised: the 5-year ROE average includes loss years (-13, -10, -6, -27, +21 => -7%). Scan rows now show "N loss yr · avg X%" under ROE when any of the last 5 years was negative, so a flattering latest value can no longer hide it.
- Evidence: tests/test_api_ledger.py::test_analysis_modes_become_per_request_rules; 196 tests pass. Browser look UNVERIFIED until the deep pass.


### 2026-11-19 — Scanner: size floors everywhere, cheaper layers, cache, saved scans, runner-ups (phase 3)
- **Size:** `min_market_cap` / `min_price` were ignored for the S&P 500 and custom-list universes; now enforced for every universe (sizes from the same cached NASDAQ screener; a ticker it does not list is kept). The preset note shows the size line for every preset (Adam's ≥$10B is his stated preference, l.235).
- **Cheaper layers, cheapest first:** universe + size -> NEW no-moat industries (Adam's list, local, on in the Adam presets) -> SEC frames track record, now also rejecting 4+ falling net-margin years in a row (Adam's REJECT rule) -> ROE proxy -> 10-year chart -> deep. Inside the deep stage, steps 1, 2, 4, 5 are judged first (`analyse_ticker(quick_reject=...)`) and a stock that misses the required steps skips the price, chart and valuation work. Stocks with a judgement override always get the full analysis.
- **Cache:** a ticker's deep analysis is reused for 8 hours when the rules, override and required steps are the same ("Ignore cached analyses" tick box forces fresh). Biggest companies are analysed first so the deep limit keeps them.
- **Saved scans:** "Save this scan…", a Saved scans list with Open and remove (names ride in the run's params; nothing is deleted).
- **Runner-ups:** a tick box in the scanner tab (not Settings): the closest misses (at most 2 failed checks in the required steps, best 15) are kept, marked "runner-up" with what they missed, never counted as results; a "show runner-ups" tick hides them again.
- Evidence: tests/test_scan_layers.py (6 cases), 195 tests pass. Real-data timing and the browser look UNVERIFIED until the deep pass.


### 2026-11-19 — Default discount rate is now a fixed 10%
- Before: Adam's beta table, interpolated: beta 0.28 → 5.8%, 0.83 → 6.1%, 1.10 → 6.6%, 1.40 → 7.4%, 1.49 → 7.7%, minimum 5.8%, extrapolated upward to a maximum of 11%.
- Now: `valuation.discount_mode` = "fixed" (default) uses `valuation.fixed_discount_rate` = 10% for every stock; set the mode to "beta" in Settings to get Adam's table back. Both are owner rules in rules_sources.py; CRITERIA_AUDIT.md regenerated.
- Intrinsic values of DCF/DNI valuations therefore drop for low-beta stocks. Evidence: tests/test_dcf.py (fixed 10%; the table tests now run in beta mode); 189 tests pass.


### 2026-11-19 — Ultra excellent returned nothing: cause found and fixed
- Cause (reproduced on MSFT, AZO, COST, ODFL, FAST): `track.min_years = 10` was compared with the 6-point recent window in `analysis/consistency.py::series_trend`, so a 10-year record could never be satisfied ("only 6 years of data (<10)") and Step 1 failed for every company.
- Fix: a min_years above the recent window now means the WHOLE record (default 10 points) must be that long, the last 5 years still judged on their own, and the full record gets the scaled down-year allowance (10 points: 3). Also what the analysis tab's coming "10-year only" switch uses.
- Evidence: tests/test_ten_year_record.py (3 cases); live re-check: COST and FAST now pass Step 1 under ultra; they fail on other strict rules (receivables growth, gross margin tolerance 0), which is the preset working as designed. 188 tests pass.


### 2026-11-19 — Filter operators (phase 2)
- Results Filters panel: new "Conditions" builder: any numeric column (steps, MOS, growth low/avg/high, ROE, ROIC, margin, PEG, yield, cap, price, IV, beta, industry rank/share) with above, at least, below, at most, equals, between. Saved with the other filters; the "Add a filter" picker has a "Condition on any column" entry that opens it.
- Old min/max fields stay as they are (presets still use them).
- Evidence: tests/js/filters.mjs (run by tests/test_js.py). Browser look UNVERIFIED until the deep pass.


### 2026-11-19 — Readable parameter names with (?) help (phase 1 of the big request)
- New `vmi/labels.py` turns technical keys (`valuation.reit_pnav_max`) into titles ("REIT maximum price / NAV"); `settings.schema()` now carries `title` and `section_title`.
- Settings, the scanner's Custom rule editor and the "every filter" picker show the title plus a (?) hover with the help and source; the technical key stays in small print.
- Evidence: tests/test_labels.py; 184 tests pass. Browser look UNVERIFIED until the deep pass.


### 2026-11-16 - "Adam: ULTRA excellent" preset and three strict-mode rules

- Preset `adam_ultra` (course defaults + every step-up bar he mentions): ROE and ROIC >= 15% (l.1237); ALL 3 core debt ratios
  (`debt.min_core_ratios_passed` 3; he says ideally all three, l.1140); interest coverage must pass and be > 5, his "very safe" (l.1136);
  REIT gearing <= 40% (safest); 10 years of record (`track.min_years` 10: "5 to 10, 10 better", l.2065); margins not below the 5-year average
  (`track.margin_tolerance` 0); ROE not falling, sales growing at least as fast as receivables and a non-rising cash conversion cycle become
  REQUIRED; no speculative shortcut in Step 1; steps 1, 2, 4, 5 enforced; 10-year uptrend; market cap >= $10B. Moat stays a manual wide-only
  review (cannot be scanned). Expect very few names.
- New rules (all default OFF/ON = old behaviour): `debt.require_interest_coverage`, `profitability.require_efficiency_checks`,
  `speculative.step1_exception` (default True = Adam's rule; the SNDK-type shortcut can now be switched off). Tests in tests/test_normalise.py.
- Not done: Adam gives no stricter number for the current ratio (>1) or for "wide" moat beyond the manual review.

### 2026-11-16 - The 7-step card in plain language

- New `static/js/steps_view.js` replaces the raw dump: each check has a plain name and a one-line "what it asks", values are shown as
  people read them (0.212 -> 21.2%, ratios as 1.02x, debt as years of earnings, money as $7.13B, lists as 47% -> 39% -> 37%, objects as
  sentences), "needs:" shows the bar, failing rows are tinted and listed first, information-only rows are folded into their own
  group, every step has a one-line verdict ("Fails: 4 of 6 tests ok. Failing: ..."), and the old raw JSON sits under "raw data". Banner
  counts steps 1-5 passed. Checked in Chromium with real SNDK data. Backend values unchanged (raw numbers still in the API).

### 2026-11-16 - Position-size steps 1/2 to 1/14, large-growth preset fix, normalise chip, "speculative turned positive"

- Sizing: a shared fraction picker (`static/js/sizes.js`: full, 3/4 narrow moat, 1/2 ... 1/14) in the Plans editor (per-stock position size)
  and in the analysis trade panel ("Position size": automatic by category, or a fraction), used for the auto-sized tranche. Backend
  already took any multiplier; test covers 1/2..1/14.
- Large growth preset showed stocks under 20% because it filtered on the AVERAGE estimate while the Growth column shows the LOWEST.
  It now filters on the lowest estimate (growth conservative, 20%); the note says how to switch to average/highest.
- Analysis header chip "normalise: ON (3y) / off" so the state is visible; settings-page save path tested end to end
  (live rules change at once; "(NORMALISED)" shows on Step 4). If the owner's app shows nothing: it is running code older than 40d2ee4 (check the footer version).
- `speculative_turned_positive` (Step 1) = Adam's speculative-growth exception (Palantir case, l.2095/2118/2860): a company with revenue growing
  50%+ may skip the 5-year earnings record if its latest quarterly CFO and net income are positive. It is why SNDK passed Step 1.

### 2026-11-16 - Years 1-5 growth cap is now an explicit switch

- A 40% cap on years 1-5 growth already existed silently (`growth.max_years_1_5`, "not in the course"). New boolean
  `growth.cap_years_1_5` (default ON = unchanged behaviour; Settings page, also in the scanner's rule picker) applies it to every valuation
  method (`growth_path` and `choose_growth`); OFF uses the raw estimates. When it bites, the valuation card shows
  "(CAPPED at 40%: the lowest estimate says 57%)". The cap level stays editable. The scanner's growth COLUMN still shows the raw
  estimates (57%) while the valuation uses 40%. Test in tests/test_valuation_rules.py.

### 2026-11-16 - "(NORMALISED)" labels

- When `normalise.enabled` is on: a banner "(NORMALISED)" at the top of the analysis page, a "(NORMALISED)" badge on Steps 1, 4 and 5,
  "(NORMALISED)" in the note of every check that uses an average (margins, ROE, ROIC, current ratio, debt ratios), and a
  "(NORMALISED)" badge beside the Steps count of each scanner result (`normalised` field on scan rows). Test in tests/test_normalise.py.

### 2026-11-16 - Simplified filter list in the scanner

- Research: the full rule list is 114 rules in 13 sections (valuation 30, technical 12, growth 11, moat 11, debt 9, execution 9,
  portfolio 8, track 6 ...). Most are valuation/technical/execution internals; the ones that decide whether a stock is shown are few.
- The "Filters" box on the scanner has a mode drop-down: "Simplified" (29 named filters in groups: growth, quality, debt, track
  record, chart, normalise, steps, size, value, income, risk, niche) or "Every filter and rule" (135). Growth is condensed into
  lowest / average / highest estimate and the valuation blend (min and max forms). Two kinds of rows: scan rules/options (sent with the
  scan) and "display" filters (only change which saved results are shown, live; a "display" badge marks them). New results filters:
  growth lowest/average/highest at least/at most. Checked in Chromium (add, change, remove, scan payload).

### 2026-11-16 - Moat 10-year chart as a fitted slope; plain-language help on the moat page

- Step 3's 10-year chart check (and the scanner's 10-year pre-filter) now draw the straight least-squares line through the LOG price
  chart and measure its slope in degrees (chart scaled to the period's price range, 2:1 aspect); needs `moat.ten_year_min_degrees`
  (default 10, our number, owner: "1 degree is noise"; `moat.chart_aspect` 0.5 only scales). Replaces "slope > 0 and +50% return".
  Real 10-year charts: AAPL 25, MSFT 26, BKNG 22, UNH 19, META 21, NKE -0.8, BABA -11 degrees. Scan option `ten_year_min_return` removed.
- Moat evaluation page: a "How to review the moat (Adam, Step 3)" box (wide/narrow/none, the five sources, be the customer, trouble
  signs, cross-checks) and, under every evidence row, what Adam says and how to read it; margin rows get a factual "Reading:" sentence
  (range, swing, trend). New `Check.help`. No new pass/fail rules. Test: slope angles in tests/test_scan_presets.py.

### 2026-11-16 - BUG: doomsday value above the base value for fast growers

- Owner spotted SNDK: base 3,742, conservative 3,502, doomsday 4,139. Cause: the doomsday years 6-10 rate was the UNcapped lowest
  growth halved (40% -> 20%) while the base case caps years 6-10 at 15%, so "doomsday" was more optimistic than base for any company
  with growth above 30%. Fix (`methods.py`): halve the base case's capped rate (min(growth, 15%) x 0.5 = 7.5%). Regression test
  checks doomsday <= conservative <= base for growth 4/10/25/40% (fails on the old code). Applies to every DCF/DNI scenario table.
- Also found while researching the "too high" scanner rows (not changed, owner to decide): ROIC shown is the provider's, which nets all
  cash against capital (PLTR 387%, AMP 549%); SNDK's IV rests on one boom year of FCF after three negative years.

### 2026-11-16 - Five more scanner presets (all from Adam's document)

- Added: Adam predictable (l.2822), large growth 20%+ (l.2846), dividend (l.2789), turnaround (l.2898; steps 2, 4, 5 required, not 1),
  his Finviz screen (l.3002; ROE >= 10%, growth >= 10%, PEG <= 2). A preset may now carry `filters` for the RESULTS panel (growth
  profile, yield, category, PEG ...); choosing the preset applies them (display only, all results stay saved). Dividend yield bars use
  the 3% US screen; the 5% figure is his Singapore one. None of these is a new criterion of ours. Not added (no scanner-checkable rule):
  deep cyclical, deep value, ETF. Test: tests/test_scan_presets.py; checked in Chromium (10 presets, filters applied).

### 2026-11-16 - Stale cached UI modules made impossible

- The server now stamps every relative import in served JS (and the script/css links in index.html) with `?v=<token>`, a value that
  changes whenever any file under `static/` changes, so a browser can never reuse an old cached copy of a script. Verified in
  Chromium: edit a file, plain reload, the change shows; all 11 views load with no console errors. (The owner reported it fixed
  on their side before this landed; this is the permanent fix for the cause we could only infer.)

### 2026-11-16 - Footer showed the new version but the scanner page was still the old one: stale cached JS module

- Evidence (owner screenshot): footer "version 62067e8", Review-mode button present (new app.js), yet the scanner form was the
  pre-preset one ("Min ROE", no preset, no "+ Review"). The served `static/js/views/scanner.js` is the new file (checked), so the
  browser used a cached copy made before the no-cache header existed (heuristic freshness ~10% of file age, so up to about a day).
  UNVERIFIED but the only explanation that fits (server code new, one module stale).
- Fix: `/` sends `Clear-Site-Data: "cache"` once per code version (cookie `vmi_ui`); static files already `no-cache`. Immediate
  workaround for the owner: hard reload (Ctrl+Shift+R) or restart the app and reload once.

### 2026-11-16 - Root cause of "Update VMI.bat then still the old screen": an old server kept the port

- The owner's Update printed commit 62067e8 (pull fine) yet the page stayed old: an OLD copy of the app was still running on port 8000
  (older server, started before the launcher existed or never closed), and `Start VMI.bat` just opened it ("already running").
- Fix: the launcher compares the running app's `/api/health` `version` with this folder's commit; if it differs or is missing it
  stops the old listener (psutil, terminate then kill) and starts the new app; only an identical version is reused. `vmi/version.py`
  (shared), `psutil` added to requirements. Verified on Linux with a fake old server on the port (replaced, new version served);
  tests/test_launch.py. UNVERIFIED on Windows: stopping a process there needs the same Windows user; if it cannot be stopped the window
  says to close the other VMI window or restart the PC.

### 2026-11-16 - Owner still saw the old scanner after Update VMI.bat

- Likely causes: the app was not restarted (a running server keeps old code), the browser cached the JS modules, or the pull did not
  happen (Update VMI.bat refuses with local changes). Fixes: static files and index.html are served with `Cache-Control: no-cache`;
  the footer shows the running code version (`/api/health` -> `version`); Update VMI.bat prints the commit it ended on and says to
  close and restart the app. UNVERIFIED which cause hit the owner: the screenshot showed the version from before the presets
  (several updates old), which points to the pull not having happened.

### 2026-11-16 - Scanner filters are an "add a filter" searchable list

- The fixed scan fields (market cap, price, 10y return, uptrend, speculative, steps, limit) and the long rule list are replaced by one
  searchable box: type to search every scan option and every rule (`section.key`, help text shown), pick one and it appears as a row
  with the preset's value to edit (or remove with the X). Only the filters you add are sent; everything else uses the preset's
  values. Rows you did not edit follow the preset if you change it. Universe, symbols and preset stay on top. Checked in Chromium
  (119 searchable filters; values sent as `rules` / scan params).

### 2026-11-16 - Scanner "+ Review": candidates go to a watchlist's review queue

- Each scanner result has a "+ Review" button; the target watchlist is a drop-down in the results corner (remembered in the
  browser). It adds the stock as `WatchItem.stage = "review"` with a note (steps passed, growth range, industry, date); a stock already
  in that list is not moved (says which stage). Watchlists page: a "Review queue" card (Promote to watchlist / Moat review / Remove)
  and a "N to review" badge on the tab. Review items are NOT counted in watchlist sizing, plans-from-watchlist, watchlist stats or
  price alerts until promoted. Tests: tests/test_watchlist_review.py; checked in Chromium. Scans and "re-run scan on list" are unchanged.

### 2026-11-16 - Watchlist re-scan drops failures; normalised (average) mode for Step 1/4/5 numbers

- Re-running the VMI scan on a watchlist (`POST /api/watchlists/{id}/scan`) now drops every stock failing a step the scan can verify
  from data: 1, 2, 4, 5 (3 is judged by hand, 6/7 are price and chart). Reasons are listed under "Why dropped?" ("Step 1:
  earnings_consistent, net_margin_stable"). The watchlist itself is NOT edited (nothing is deleted automatically). Same option on the
  scanner page ("drop stocks failing steps 1, 2, 4, 5", on in the Adam presets): `ScanParams.require_steps`.
- New rule section `normalise` (Settings page, also editable per scan): `enabled` (default off) and `years` (default 3). When on, the
  "current" value of the Step 1 margin tests, Step 4 ROE/ROIC and Step 5 current ratio, debt/EBITDA, debt servicing and interest
  coverage is the average of the last N fiscal years instead of the latest year; each check's note says so. Not covered (said
  plainly): analyst growth estimates (Step 2), the cheap scanner pre-filter ROE (one calendar year), valuation base cash flow (has its
  own jump/plunge normalisation) and the technical steps. Tests: tests/test_normalise.py; full suite 167 passing.

### 2026-11-16 - Watchlist stats; why a stock failing steps 1-5 can sit in a growth list

- Watchlists page: "Watchlist stats" (`GET /api/watchlists/{id}/stats`, `vmi/watchlist/stats.py`): average of the LOWEST / AVERAGE /
  HIGHEST growth estimates (and how many stocks clear a threshold by each), mean/median/min/max of ROE, ROIC, net margin, MOS, P/E,
  PEG, beta, yield, steps passed, per-step pass counts, sector/industry/style/category/moat/method mix, concentration, and the list of
  stocks that FAIL steps 1-5 (first failed step) so a failing stock cannot sit unnoticed. Analysis errors are listed, never hidden.
- Why WST was in a growth list (read from the code, not from the owner's database): the scanner's deep stage keeps every candidate and
  only labels it (`great_business`, `steps_passed`); the growth filters only look at growth; "Save shown list as a watchlist" and
  manual adds do not check steps 1-5. A scan option / save guard to stop this was planned (`docs` plan, not built): owner to decide.

### 2026-11-16 - Growth / defensive profiles in the scanner filters

- Each scan row now stores the lowest / average / highest usable 5-year growth estimate and every source (`growth_low`, `growth_avg`,
  `growth_high`, `growth_sources`); the Growth column shows them. Filter "Growth profile" (threshold default 15% = Adam's line):
  Growth conservative (lowest >= t), balanced (average >= t), optimistic (highest >= t); Defensive conservative (highest < t),
  balanced (average < t), optimistic (lowest < t). Scans saved before this change lack the fields (they fall back to `growth`,
  the lowest estimate): re-run the scan to get them. Test: tests/test_scan_presets.py.

### 2026-11-16 - Narrowing scan results by industry; tranche levels are never auto-calculated

- Scanner results stay saved in full; the filter panel now also has search (name/ticker/industry), Industry (niche), "top N by
  market cap within its industry" (1 = the leader), share of the industry's market cap, industry size, plus an Industry column
  (rank, count, share). Button "Save shown list as a watchlist". The industry stats are computed among ALL saved results, so
  they describe the saved scan only (not the whole market). "Market" (country/exchange) is not in the scan rows: not added.
- Owner: tranche levels are never auto-calculated. "Add plans for a watchlist" now creates EMPTY plans (levels are set by hand;
  only a typed IV is copied); a plan without levels does nothing. Test updated.
- Answer to "what is WST": West Pharmaceutical Services (Medical Instruments & Supplies: injectable drug containment such as
  stoppers and seals). Not a UNH (Healthcare Plans) competitor, not named in Adam's document or any config: it is only in the
  scan output because it is an S&P 500 stock that reached the deep stage (4 of 7 steps, moat unreviewed, category growth).

### 2026-11-16 - Scanner presets and a full per-scan rule editor

- Scanner page: Preset selector (Current settings, Adam: great business, Adam: excellent ROE+ROIC >= 15%, Adam: speculative growth,
  Custom) + every scan option (market cap, price, 10y return bar, uptrend, speculative, limit) + "Every rule for this scan": ALL rules
  of `vmi/rules.py` (ROIC, debt ratios, track record, moat, growth, ... with help text and source badge), edited for this scan only.
- Backend: `vmi/scanner/presets.py`, `settings.temporary()` (in-memory overrides restored after the run; nothing saved),
  `GET /api/scan/presets`, `POST /api/scan/start` takes `preset` + `rules`; the run records preset and overrides in `ScanRun.params`.
  Min ROE in the cheap stage now follows rule `profitability.min_roe`. Shared `static/js/rule_fields.js` (Settings page uses it too).
- "Adam" presets apply the course defaults for that scan and ignore Settings changes; market cap >= $10B is his personal preference
  (l.235), ROE/ROIC 15% his "excellent" bar (l.1237), speculative = l.2095. Tests: tests/test_scan_presets.py; checked in Chromium.
- Caveat: rule overrides are process-wide while a scan runs, so another screen analysing at that moment sees them.

### 2026-11-16 - "Review mode" button (fundamental review, no IB pestering)

- Header button toggles fundamental review mode (`vmi/data/mode.py`, `GET/PUT /api/mode`, persisted in the cache DB; default OFF =
  the app keeps listening for IB Gateway as before). On: the gateway watchdog disconnects and stops probing ports (status
  "paused"), startup autosync no longer opens the IBKR sign-in window, quotes use Yahoo; the Settings IB sync button still works.
  Off ("Resume IB"): the gateway reconnects within seconds. Tests: tests/test_mode.py; checked in Chromium.

### 2026-11-15 - One-click launcher

- `Start VMI.bat` (create `.venv` once, install requirements when `requirements.txt` changes, start the app, open the browser;
  already running = just open the browser), `Update VMI.bat` (`git pull --ff-only` + dependency check, refuses with local
  changes), logic in `vmi/launch.py` (`python -m vmi.launch [--no-browser] [--no-install] [--port N]`), log in `data/launcher.log`.
  `playwright` added to `requirements.txt` (IB sign-in window).
- Verified on Linux: tests/test_launch.py, real start, second launch detects the running app, SIGTERM stops the child.
  UNVERIFIED on Windows: the .bat files themselves (plain `cd /d`, `where`, `py -3`/`python`, `if exist`, `pause`); first double-click
  on the owner's PC is the test, report any message it shows.

### 2026-11-11 - Ledger, deep journal, what-ifs, option payoff book, UIP automation (backend)

- Plan and status: `docs/LEDGER_AUTOMATION_PLAN.md` (owner-approved; owner answers recorded there).
- Ledger (`vmi/paper/ledger.py`): trades are the source of truth; replay/verify/rebuild; admin add/edit/delete of past
  orders need a reason, are dry-run validated (no overselling at that time, cash) and audited (`TradeAudit`, before/after).
  Expiries now write a closing row so a replay matches the live engine. Timestamps stored in UTC.
- Journal: every trade stores a context snapshot (`vmi/paper/context.py`: trimmed VMI analysis, portfolio state, quote,
  plan/level); `DailyMark` rows per portfolio/position/plan (valuation, trend, ATM option IV); full JSON export.
- Review (`vmi/paper/review.py`): FIFO lots, MFE/MAE, price after exit, behaviour flags, breakdowns; what-ifs: hold
  instead, exit at X% over IV, tranche exits, stop/target, hold N days, all-at-once entry, covered calls (BS on realised
  vol, approximate), benchmark; equity curve.
- Option book (`vmi/options/payoff.py`, `book.py`): curves today/+N days/expiry, breakevens, greeks, spot x IV grids,
  snapshots on every option trade + daily, recomputable offline.
- Automation (`vmi/paper/autotrade.py`): sizing watchlist (default) / target / manual + per-stock override; tranche plans;
  auto-fill (owner chooses per portfolio, default off) in regular hours; levels hit while offline are back-filled from daily
  bars, dated that day, at the level or the open on a gap (noted UNVERIFIED intraday timing); each level fires once; alerts.
- API + UI (phases 6-7): `/api/portfolios/{id}/ledger|verify|rebuild|audit|export|marks|review|equity-curve|settings|plans`,
  `/api/ledger/{trade_id}`, `/api/optionbook/snapshots`; views `ledger.js`, `review.js`, `optionbook.js`, `plans.js`, `charts.js`;
  portfolio creation asks auto-trade and the watchlist to size from. Orders accept fees/tags/thesis. Checked in Chromium with
  screenshots (no JS errors). Owner: an admin-entered order is a genuine order as if executed that day (not a what-if); a
  hand-entered buy at a plan level marks that level filled so automation does not buy it again. Review labels these "entered later".
- Tests: test_ledger/test_payoff/test_review/test_autotrade/test_api_ledger; full suite 143 passing.
- Gap rule (owner, 2026-11-11): price through several unfilled tranches at once (e.g. gap to tranche 3 with 1 and 2 unfilled) =>
  fill the highest now, then the others `gap_stagger_days` (default 3) trading days apart, a buffer in case it falls further; a
  lower level reached meanwhile fills on its own; a due tranche fills only if the price is still at/below its level and below IV,
  else it waits as pending. 0 days = all at once. Setting in Plans. Applies to live checks and offline backfill; auto-trade only.
- UNVERIFIED: backfill uses daily bars (intraday order unknown); what-if covered calls are Black-Scholes estimates.

### 2026-11-07 - Two-sleeve withdrawal system research (growth sleeve + reserve)

- New `vmi/research/` (long-history data, strategy series, vectorised two-sleeve simulator), study scripts in `tools/`,
  report `docs/TWO_SLEEVE_RESEARCH.md`. Data: Ken French factors, Shiller CPI/10y Treasury (1926-2023), real terms.
- Findings: required real return 7.0-7.8% vs market 6.2-6.8%; a cash/bond reserve never improved P(target) and rarely
  reduced depletion (small 1-2 year reserve only); quality+momentum(+trend) sleeves are the only designs near the targets
  (decayed assumption); Withdrawal Max (7.5%/+1%) is not dependable (30% depletion). VMI stock selection itself is NOT
  back-tested (no point-in-time fundamentals); S&P 500 scanner run used for basket risk only.
- UNVERIFIED: the 50% factor-premium decay and the mapping of VMI steps to factors are judgements. IB data not used.
- Open: guardrail (variable withdrawal) rule; scanner on IB fundamentals (needs local or shared-folder session); moat reviews.

### 2026-11-07 — "IV unlikely Adam-like" flag + scanner filter panel

- `vmi/analysis/iv_confidence.py` (our heuristic, not Adam): flags an IV that is probably too HIGH: the selected IV is
  >= 1.3x the lowest *credible* alternative (DNI only if FCF <= 2x net income and TTM net income <= 1.5x last FY; P/S only if
  growth < 15%; cash-flow DCF if another method was selected). Version 1 (any two methods differ 1.5x) had ~40% false alarms
  (CRWD, PANW, NOW), version 2 (credible comparators, ratio 1.5) 5 of 7 / 1 false. Final, on the 42 reference stocks with
  Adam's growth: 9 flagged, 7 of them >30% off Adam (6 of the 7 we value too high: BKNG, VEEV, DSGX, ACGL, NVO, UNH; missed NKE),
  2 within ~18% (AZO, LVMUY). Ratio 1.5 would give 6 flagged / 5 caught / 1 false: set `iv_flag_ratio` for a stricter flag.
  Thresholds were read off the same 42 stocks: expect it to be weaker on new ones. A turnaround trigger caught NKE too but
  added 3 false alarms (CNSWF, LVMUY, PANW), so it was left out. Too-low values are not flagged.
  On/off: `rules.valuation.iv_flag_enabled` (Settings page, with the thresholds). Warning only, never changes IV or steps;
  off when the owner typed an `iv_override`. Live BKNG (own growth 15.2%, no P/S) is 352 vs DNI 272 = 1.29x: just under the line.
- Scanner results filters (`static/js/views/scanner_filters.js`, client-side, remembered in the browser): each step 1–7
  any/must pass/must fail, min steps, MOS, growth, ROE, ROIC, net margin, PEG, yield, market cap, beta, sector, method, moat,
  style, category, trend, great business, below IV, chart entry, buy signal, moat reviewed, low-confidence IV, has judgement.
- Verified: new tests + valuation tests pass (28); JS syntax-checked. UNVERIFIED in a real browser; full suite was not finished.

### 2026-11-07 — Why Adam's IVs differ for BKNG/VEEV/MELI/NVO/DSGX/EVVTY/CNSWF: no single rule found

Question: with Adam's own growth (`tests/fixtures/adam_growth_reference.tsv`) our DCF is still 1.5–5.8× his on his core stocks.
Tests on all 42 stocks (scratch `combo.py`, Adam growth fed in, ratio = ours/Adam):
- dcf_fcf median 1.03, sd(ln) 0.52, 19 within ±15%; dni 0.97 / 0.71 / 12; dcf_normalized 1.05 / 0.43 / 20.
- min(fcf, dni): median 0.82, sd 0.68 (worse). min of all four: 0.79 / 0.63.
- median(fcf, dni, ps_mean): 1.02 / 0.31 / 22 (best spread), but P/S is price-anchored, so it fits Adam's IVs
  (which sit near price) by construction. Not evidence of his method; NOT adopted.
- GOOGL 2026 worked numbers (doc l.2365-2373) reproduce exactly with our engine when years 6-10 use Stock Oracle's *LT*
  rate (14.3/10.13 → 292.41). Using 14.3 flat gives 332. So Adam's tool uses the LT rate for years 6-10, which we lack for
  most stocks (only Stock Oracle shows it). For BKNG/VEEV/EVVTY even negative years 6-10 growth would not close the gap.
- Earlier: no global bias (implied discount rate median 6.5% vs ours 6.4%); no base rule fits all (9 bases tried).
Conclusion: UNVERIFIED which base/shares/LT-rate Adam's Stock Oracle used for these names; the gap is per-company data,
not a formula bug. Needs his Stock Oracle screen (FCF, shares, LT growth, discount rate) for BKNG, VEEV, MELI to settle.
No code change. Open: optional pin of Adam's IVs for the 6 core outliers via `iv_override` (awaiting owner approval).

### 2026-11-07 — Cash flow vs earnings: a pattern, but no rule
- Our FCF DCF at Adam's growth overshoots more as FCF/NI rises: median ratio to Adam 0.95 (FCF/NI<0.9), 1.04 (0.9-1.15), 1.17
  (1.15-1.5), 1.51 (>1.5: CNSWF DSGX MELI NOW VEEV). Capping the base at k×NI (k 1.0-2.0), averaging FCF and NI, or NI only does NOT
  improve the fit (sd(ln) 0.65-0.82 vs 0.45; CRWD/PANW/NOW with FCF/NI 3-27 match Adam on plain FCF). So no mechanical rule from
  the financials; Adam's treatment is stock-specific. Open: his calculator inputs for BKNG VEEV MELI NVO DSGX EVVTY CNSWF.

### 2026-11-07 — Is something systematically wrong? Diagnostics (42 stocks, Adam's growth fed in, dcf_fcf)
- Engine: reproduces Adam's 7 worked examples within 0.2 % (tests/test_adam_worked_examples.py). Not the maths.
- No global bias: median ours/Adam 1.06 on the TTM FCF base; implied discount rate median 6.5 % vs ours 6.4 %; implied base / our
  base median 0.97. Our beta equals Finviz's for almost every stock (NVO .37/.71, DSGX .22/.65 differ, too little to matter).
  Rate needed to explain the big misses (BKNG 14 %, VEEV 13 %, MELI 30 %) is absurd, so it is not the discount rate.
- Dispersion is stock-specific: ~10 stocks have Adam's IV 1.5-6x BELOW an FCF DCF at his own growth (MELI 5.8, NVO 2.3, ACGL 2.3,
  BKNG 2.0, EVVTY 1.8, VEEV 1.7, DSGX/CNSWF 1.5). No single alternative base explains Adam's IVs: best candidate (CFO TTM) still
  has sd(ln) 0.42, FCF TTM 0.45, NI avg4 0.65, so ±40 % of unexplained scatter against any mechanical base.
- Years 6-10 growth (Stock Oracle's lower long-term rate, e.g. MSFT 19.6→8.9 %) explains some (IDXX/NFLX/NKE/UNH need 0.4-0.8× the
  year 1-5 rate) but not BKNG/VEEV/EVVTY (would need negative growth). We do not have Stock Oracle's long-term growth.
- Conclusion: no bug found; the remaining variation comes from inputs/method choices in Adam's Stock Oracle valuations that are
  not in our files. Needed to close it: Adam's calculator inputs (base cash flow, debt, cash, shares, growth 1-5 and 6-10, rate)
  for the ~10 outliers.

### 2026-11-07 — Fed Adam's own growth (tests/fixtures/adam_growth_reference.tsv): residual gap is base/method, not growth
- Adam's growth into our full model (42 stocks): median ours/Adam 1.04, within ±15 % 21 (17 with our growth). Growth is
  part of it (ASML 1.6 → 1.0, AVGO: single-source Finviz 65 % / 42 % vs Adam 26 / 21 %), not most.
- Growth trend, lowest source vs Adam (40 stocks): mean diff −1.2 pt, median |err| 2.8 pt (same for median/average), corr 0.60,
  slope 0.92; single-source tickers overshoot (+4.3 pt mean), two-source undershoot (−3.5 pt). Sandbox has no IB source.
- Base fit per stock (best of FCF/CFO/NI × TTM/FY/4y-avg): 9 different bases each fit a few stocks within 10 %, no single rule;
  with ~10 candidates a ±10 % hit is partly chance, so the BKNG net-income-average judgement is weaker evidence than it looked.
- Turnaround "4-year average base" REMOVED: with Adam's growth the plain TTM FCF base fits UNH (1.07) and NKE (1.18) while the
  average overshoots (1.47 / 2.32). Turnaround keeps DCF-first with consistency waived.

### 2026-11-07 — BKNG explained: Adam's growth is 14.9 % (owner), so the base differs
- With his growth (14.9 %, ours 15.2 %), reproducing his 188.08 needs a base of ~4.7B (ours: FCF 9.2B). Shares would have to be
  ~1.6B or the discount rate 14 %, so neither is the cause. Candidate bases: FCF FY25 9.09B → 368; FCF − SBC → 349; NI TTM
  7.18B → 289; NI FY25 5.40B → 216; 5y avg FCF → 263; **4y average net income (2022–25) 4.66B → 186**: the only match.
- `config/judgements.json` BKNG: method dni + base_period average (Adam l.2502, l.1568), flagged INFERRED/please verify. Judged
  calibration: ours 175 vs Adam 188 (0.93, slightly conservative with the 7.5 % haircut). Pure formula still 0.95-1.9x on the FCF base.
- Open: why Adam averages NI for BKNG (FY25 NI dipped on one-offs; 2022 was a COVID-recovery year) is not stated anywhere I read.

### 2026-11-07 — Scanner growth = lowest analyst estimate; BKNG gap analysis
- Scanner "Growth" (and the category/style that use it) = the LOWEST usable source estimate
  (`pipeline.displayed_growth`, same filters as the valuation: excluded sources and impossible values dropped), or the
  human's growth override when set. Supersedes `used_growth` from the entry below.
- BKNG vs Adam (ours 352-370 vs his 188.08), engine verified: it reproduces Adam's other worked examples. On our FCF base
  (TTM 9.24B, FY 9.09B, 816M diluted shares, debt 20.1B, cash 15.8B, rate 6.74 % for beta 1.153) Adam's 188 needs a flat
  ~5.5 % growth for 20 years, or net income TTM (7.18B) at ~9.4 %, or a base FCF of ~4.6B at consensus growth. Our doomsday
  case (growth halves after year 5, 2 % tail) is still 266, so his figure is NOT a pessimistic variant of the same inputs.
  No Adam rule explains the gap: FCF is the right base (CFO 9.4B > 1.5x NI so the AMZN rule applies, float share 12-29 % <
  the 50 % test), capex is tiny and steady, shares are post-split consistent (25:1, SEC data split-adjusted). Consensus
  EPS growth is 15-16 % (Finviz 15.9, Zacks 15.2; Yahoo/stockanalysis next-year 18/59 %, the 59 % is a one-off EPS rebound
  after the FY2025 charge and not used). UNVERIFIED which inputs Adam used (his reference file has only IV and levels).

### 2026-11-07 — BKNG scanner oddities: growth 65.8 % and ROE 22,573 %
- Growth: the displayed growth, the category and the style used `est.eps_growth_5y`, the plain AVERAGE of all sources, so one
  outlier source (BKNG: very likely IB's EPSTRENDGR on a small base; UNVERIFIED, no IB data in the sandbox) inflated them
  while the DCF itself used the lowest source (15.2 %). Now `pipeline.used_growth()` = the growth the valuation used.
  Adam's rule for an outlier site: ignore it and use the ones that agree (Master doc l.2437).
- ROE: the data source's ROE series ends at FY2023 with 225.7 (equity ≈ 0 that year); BKNG's equity is now −$10.4B from
  buybacks. `pipeline.displayed_roe()` shows nothing when equity ≤ 0 (Adam: ROE from buyback-driven negative equity is
  "effectively infinite, very good", l.1230); Step 4 already passes such companies via `negative_equity.assess`.

### 2026-11-07 — Calibration after the Adam-rule fixes (sandbox, no IB data, pure formula)
- Before → after: median ours/Adam 0.861 → 0.898; within ±15% 13 → 17 of 43; 0.85–1.02 band 8 → 9; below 0.75 8 → 6;
  above 1.05 14 → 14.
- Per stock: PLTR 0.28 → 0.72 (DCF, profitable), NKE 0.67 → 0.90 and LVMUY 0.57 → 0.68 (turnaround, 4y average base),
  CNSWF 0.79 → 1.03, EVVTY 1.72 → 1.04 and TMO 0.67 → 1.07 (P/S reference / DCF), UNH 1.22 → 1.67 (turnaround average
  base above the trough with 13% consensus growth; the committed UNH judgement pins DCF on TTM FCF, so the judged run is
  unaffected). Turnaround selection takes the first method with a value (preconditions waived), fix in 2a72b7e.

### 2026-11-07 — Valuation rules re-checked against Adam's full Master document
- Read the whole VMI_VERBATIM_MASTER_DOCUMENT.md (3,495 lines); every rule with its line number is summarised in the
  session notes (kept out of the repo). Engine check: Adam's own inputs reproduce his worked examples (MA 655.97, AMZN 206,
  AAPL 256, SGX 17.67, BLK 795) within 0.2% and his beta table rows exactly → `tests/test_adam_worked_examples.py`.
  The gaps vs his IVs therefore come from inputs (growth, base cash flow, method choice), not the maths.
- Changes, each tied to a line of the document:
  - Speculative growth that is already profitable with positive CFO/FCF → DCF, not PSG (P/S growth only "for companies
    without consistent profits and cash flow", l.2264/l.2858). PLTR 0.28 → 0.72 of Adam.
  - Turnarounds (Adam's test l.2898, now `consistency.is_turnaround`, shared with the category) → DCF/DNI on the 3–4 year
    average base (abnormal latest year → "average of the last three or four years", l.2502). Replaces my
    "middle of P/S, DCF, DNI" fallback.
  - Neither CFO nor NI consistent and not a turnaround → fails Step 1; P/S shown for reference ("the only method", l.1510).
  - Working-capital/float rule kept (MELI) but now cited to l.1568 (finance-type cash flow → discounted net income);
    removing it put MELI at 5.9× Adam.
  - BKNG and IDXX moat grade wide → narrow (Adam names both as narrow-moat large growth, l.2852).
  - `deep_cyclical` category only when profits/CFO are actually inconsistent (LIN is "pretty predictable", l.2740).
  - Zacks: a page without the EPS fields raises instead of being cached as "no data" for 3 days.
- Not Adam (owner's call): uncertainty haircut 7.5%, 40% cap on years 1–5 growth. Unexplained by his rules: BKNG (his 188
  implies ~4% growth vs 15% consensus), ASML/AVGO/NVDA (cap). Calibration numbers for this change: see the next entry.

### 2026-11-07 — Moat evaluation page
- New view `static/js/views/moat.js` (route `#/moat/SYMBOL`), opened in its own tab from the "Open Moat evaluation" button in
  Step 3. One place for: Adam's pass/fail tests, the evidence rows (N/A = no numbers from Adam, reviewer judges), the peer
  comparison and annual-report excerpts (loaded automatically), Adam's 5 sources as a checklist + his questions, and the
  verdict form (grade, sources, score /10, note; DB or config/judgements.json). Saves through the existing override keys,
  so Step 3 and the pipeline need no change. The inline loader/peer/filing code moved out of analysis.js.
- Verified in Chromium against the running app (AAPL): page renders, peers + 10-K load, no console errors.

### 2026-11-07 — Review pass on the IB path
- One flow: `service.login_and_sync()` (contract ids → browser login → parallel sync) is used by both the CLI and the app's
  job; the duplicated copy in the CLI is gone. `--no-statements` passes through.
- Robustness: an unexpected exception on one ticker (parser surprise) is recorded as that ticker's failure instead of
  ending a 500-ticker run. IB's 404 MISSING_DATA is reported as `NO_IB_DATA` ("other sources cover it"), not as an error.
- `check` resolves contract ids once for all tickers (was one 15 s TWS wait per ticker when TWS is down).
- Contract-id progress now reaches the caller's `say` (the app's Settings card), not just the console.
- Removed a dead `except PortalError: raise` in `Portal._send`. Tests: 94 pass (new: one bad stock never ends the sync).

### 2026-11-07 — IB sync inside the app; app listens on localhost by default
- `vmi/data/ibportal/job.py`: one background job (S&P 500 → contract ids via the app's IB Gateway connection → browser login
  window → parallel fetch → `ibportal:last_sync`). Settings page card "IB fundamentals" (last sync, fresh/stale, "Sync now",
  live progress); `GET/POST /api/ib/sync`. At app start `job.autosync()` opens the login window only when the IB data is
  older than `ttl_ib_portal` (14 d) or was never synced; turn off with `VMI_IB_PORTAL_AUTOSYNC=0`. Tests never open it
  (conftest `no_autosync`). The window opens on the machine running the app.
- Default `host` is now 127.0.0.1 (was 0.0.0.0, i.e. reachable from the LAN, which now matters because a POST can open a
  window on this PC). `VMI_HOST=0.0.0.0` restores LAN access (ecosystem.config.cjs still sets it for the Linux/PM2 setup).
  Browsers on Windows cannot open http://0.0.0.0:8000: use http://localhost:8000.

### 2026-11-06 — `sync` stalled ~20 min before the browser opened
- Suspect: contract-id lookup via TWS ran 11 batches with a 120 s timeout each against a connected-but-silent IB Gateway.
  Now bounded (20 s per batch, 60 s total, `IBGateway.conids`), `prefetch_conids` never raises and `sync` continues with the
  cached ids (tickers without one are listed and skipped). Every step prints a line first ("Loading the S&P 500 list",
  "Looking up contract ids", "Opening the browser"), so a stall shows where. UNVERIFIED that this was the cause: with a
  full conid cache the lookup is skipped entirely, so the next stall report needs the last printed line.

### 2026-11-06 — First full `sync --sp500` (VERIFIED on a real login)
- 503 tickers, fast mode (copied browser cookies accepted by the portal), 8 workers: 350 s. Result: 503 conids, 496 analyst
  records, 497 statement sets. That is ≈ 10 requests/s, i.e. bound by `ib_portal_max_rps` (10), not by the workers; raising
  it is untested against IBKR's real limit (no 429 was seen at 10/s).
- 6 stocks have no IB data (HTTP 404 `{"type":"MISSING_DATA","message":"No estimates data for isin …"}`): FOX, KKR, L, MPC, NWS, ZTS.
  This is IBKR's side; the other sources (SEC, stockanalysis, Yahoo) cover them as before.
- Next: re-run the calibration (docs/CALIBRATION.md) with the new IB growth source before trusting it.

### 2026-11-06 — Speed + cleanup: parallel `sync`, gateway path removed
- Cost model of `sync --sp500`: ~500 tickers x 7 requests (6 statements + key metrics) + 10 batched data_list calls
  ≈ 3,500 requests, previously one at a time through the browser and capped at 5/s (≥ 12 min, realistically more).
- Fast mode (`browser.login`): after the browser login, the browser's cookies and user agent are copied into an httpx
  client, which is checked with one real request; if it answers, `sync` runs `ib_portal_workers` (8) tickers in
  parallel under one shared, thread-safe rate limit (`ib_portal_max_rps` 10; IBKR documents ~10 req/s per session for
  its Web API, the portal's own limit is unpublished) and retries 429/502/503/504 with backoff (Retry-After honoured).
  If the copied cookies are refused, the browser sends every request serially, as before. Verified locally: the cookie
  copy (browser cookie + UA reach the server via httpx; local HTTP server, Chromium). UNVERIFIED on IBKR: whether the
  portal accepts the copied session (the run prints which mode it used, `check` reports `mode`).
- Removed the Client Portal Gateway path (proven unable to carry fundamentals): gateway fallbacks and base chains,
  self-redirect retry, `probe.py`, `tools/start_cp_gateway.cmd`, `/trsrv` contract lookup (`parse.pick_conid`),
  settings `ib_cp_url/ib_cp_verify/ib_cp_max_rps`, the PORTAL breaker. The app now READS the IB portal cache only
  (`cached_fundamentals/estimates`); before, every uncached analysis tried https://localhost:5000 first.
- CLI: the browser is the only path, so `--browser` is accepted but no longer needed; `sync --workers N`;
  ib_async's per-port "API connection failed" log spam is silenced in the CLI (the error message lists every port).
- `check` trimmed to route status, parsed counts, analyst values, unmapped labels and raw dump (the one-off
  investigation outputs are recorded in the entries below).
- Tests: 90 pass (gateway-only tests removed; new: parallel sync on >1 thread, 429 retry, cross-thread rate limit,
  401 abort, cache-only app reads, browser fallback is serial).

### 2026-11-06 — Contract-id lookup in batches
- First `sync --sp500 --browser` took ~10 min before the login window opened: `_tws_conids` qualified one symbol per round
  trip (~500). Now `IBGateway.conids()` qualifies 50 per call and prints progress. UNVERIFIED on a live Gateway (tests
  have no TWS); ids are cached 180 days, so only the first run pays.

### 2026-11-06 — `sync --browser` fails fast without IB Gateway
- `sync --sp500 --browser` died after the browser login because contract ids need the TWS API (IB Gateway was closed).
  `service.prefetch_conids()` now resolves and caches uncached ids BEFORE the browser opens; if TWS is down the command
  exits with a clear message. Cached ids (180 days) make later runs independent of IB Gateway.

### 2026-11-06 — Real run #3: growth source wired (EPSTRENDGR), MSFT gaps are IBKR's
- MSFT short series (EPS, normalised EPS, shares outstanding, short-term debt, CFO): IBKR's own table has null cells for
  most years in those rows (e.g. EPS only FY2025, CFO FY2023 and FY2025). Source-side gaps, not a parser bug; the SEC series
  fills them in the merge.
- fin_trends (I/B/E/S consensus, FY actual + estimates to +5y): AAPL pretax income FY2025 132.7B → FY2029 194.8B =
  10.1 %/yr (FY2030 184.5B is thinly covered); MSFT FY2026 159.4B → FY2030 314.7B = 18.5 %/yr. `key_metrics.EPSTRENDGR`
  = AAPL 9.85 %, MSFT 17.38 %: same ballpark, so it behaves as a forward consensus growth rate. Its meaning is still
  not documented anywhere I could read, so it is registered as UNVERIFIED-but-cross-checked.
- Implemented: `routes.KEY_METRIC_FIELDS` + `parse.parse_key_metrics`; `service._fetch_analyst` makes one key_metrics call
  per stock and stores EPSTRENDGR as `eps_growth_5y` (the IB source in `est.sources`). It enters the growth blend
  like any source, so with the default "lowest" blend it can lower growth; exclude it per stock with the
  `exclude_sources` override. Run the calibration (docs/CALIBRATION.md) after the first full sync before trusting it.
- Not done: CAGR from fin_trends as a second source (pretax income is not EPS; would double count one forecast).

### 2026-11-06 — Real run #2 (AAPL, MSFT) and what is still open
- Verified: with the new LABELS AAPL parses 29 concepts x 4 annual years (net income, CFO, EPS, SG&A, R&D, ...). MSFT parses
  the same but with short series: eps_diluted 1, eps_diluted_norm 1, shares_outstanding 1, st_debt 1, cfo 2 (cause
  unknown: `check` now prints `short_series_rows`, the raw cells of those rows).
- Verified shapes: `fin_trends` (Refinitiv I/B/E/S consensus) = `{name, search_id, forecast_id, value, source,
  periods:[{title, fiscal_year, fiscal_period_number, search_id, actual, estimate, suprise…}]}`; only Revenue, Net Income
  bf/Tax and Dividend Per Share have estimates (no EPS row). `key_metrics` has `EPSTRENDGR` (AAPL 9.85%, MSFT 17.38%),
  TARGET_PRICE, ANALYST_CONSENSUS; meaning of EPSTRENDGR is UNVERIFIED (not in portal JS). `check` now prints the
  fin_trends digest `[fiscal_year, actual, estimate]` per row and saves the full answers in the raw JSON.
- Symbol → conid needs the TWS API (IB Gateway running); without it only AAPL/MSFT (KNOWN_CONIDS) work in `check`.
- Open: choose the growth source from the digest (candidates: CAGR of consensus pretax income / revenue from
  fin_trends; EPSTRENDGR once its meaning is confirmed). Wire it into `parse_analyst`/`estimates` only then.

### 2026-11-06 — Real AAPL labels mapped; symbol lookup via TWS; growth-field hunt
- Real run (AAPL, MSFT): `/iserver/secdef/search` on the portal site answered `400 {"error":"Bad Request: no bridge"}`
  (needs a trading/brokerage session, which a browser login does not open). The secdef code and its read-only exception
  were REMOVED (unverifiable). Symbol → conid in browser mode now uses the TWS API connection (`IBGateway.conid`, needs
  the live IB Gateway running), cached 180 days. `KNOWN_CONIDS` only feeds `check`.
- Row names from the real income/balance/cash answers added to `parse.LABELS` (net income = "Net Inc. Incl. Ex. Items",
  CFO = "Cash from Op. Act.", plus cost of revenue, SG&A, R&D, pretax income, diluted EPS, DPS, shares outstanding).
  Still unmapped on purpose: "Interest Inc.(Exp.),Net-Non-Op." (net, sign ambiguous), "Total Debt", PP&E rows.
- Growth: `data_list` returned BETA only. `LONG_TERM_GROWTH` is a real IBKR column name (portal i18n
  `col_LONG_TERM_GROWTH`, "Long Term Growth") but not returned for AAPL via data_list. `key_metrics` fields seen:
  ADIVSHR ANALYST_CONSENSUS APR2TANBK APRICE2BK AQUICKRATI AREVPS AROEPCT DIVNQXDT DivYield_CurTTM EPSTRENDGR MKTCAP
  PEEXCLXOR QREV TARGET_PRICE TARGET_TO_PRICE_PCT TICKER. `EPSTRENDGR` is not in the portal JS, so its meaning is
  UNVERIFIED. `check` now prints key_metrics values, key_ratios head and `fin_trends` answers for the estimate rows
  (hasEsimates + search_id) so the growth source is chosen from real data.

### 2026-11-06 — Browser path VERIFIED; conid lookup via secdef search; evidence lists in `check`
- Real run `check AAPL --no-tws --browser`: all 9 fundamentals routes answered via `/tws.proxy` on the portal site;
  20 line items x 4 annual years parsed; `data_list` returned BETA only (1.09), not LONG_TERM_GROWTH. Contract route
  `/portal.proxy/v1/portal/trsrv/stocks` answered 401 (not a portal route).
- Evidence for symbol lookup (portal JS in the 2026-11-05 research dump): `PORTAL_BASE_URL:"/portal.proxy/v1/portal"`,
  `getSearchBySym` → `/iserver/secdef/search?symbol=`. `fundamentals/search/{conid}?query=` is a search INSIDE a
  contract, not symbol → conid. Implemented: `Portal.conids` in direct mode calls secdef search per symbol;
  `parse.pick_secdef_conid` picks the US-listed STK whose symbol matches. `routes.READ_ONLY_EXCEPTIONS` allows only that
  one /iserver route (contract search, not trading). UNVERIFIED on a real login: the exact answer shape (documented
  shape used: conid, symbol, description, sections[].secType).
- Direct mode uses single bases (`DIRECT_*`), no fallback chains.
- `check` now prints `unmapped_rows` (IB row labels not in parse.LABELS), `data_list_values` and `key_metrics_fields`,
  so missing items (net income, CFO, interest, LONG_TERM_GROWTH) are fixed from the real labels, not guessed.
- Ground rule added: research before building (docs/GROUND_RULES.md).

### 2026-11-06 — Browser login replaces the gateway for fundamentals (`--browser`)
- Real run after the correction below: every gateway route 404s or 302s, so the gateway cannot carry fundamentals.
- New `vmi/data/ibportal/browser.py`: `browser_portal()` opens Edge/Chrome (Playwright, `pip install playwright`, no
  download needed), the owner logs in with the PAPER username, and `BrowserHttp` sends the GETs through that browser's
  cookies to https://ndcdyn.interactivebrokers.com (`/tws.proxy/fundamentals/...`). `Portal(http=…)` is the same
  client as before (same parse/cache code), `session()` is skipped because the login wait already proved the routes answer.
- CLI: `python -m vmi.data.ib_fundamentals check AAPL --no-tws --browser`, `sync … --browser`. Results land in the
  14-day cache, so a sync is needed about every two weeks, and the browser is closed afterwards.
- UNVERIFIED on a real login: whether the portal site serves `/tws.proxy/fundamentals/*` to this client, and the
  contract route (`/portal.proxy/v1/portal/trsrv/stocks`, `check` falls back to the AAPL conid if it fails).
- The gateway path stays as is but is known not to work for fundamentals; remove it if the browser path is confirmed.

### 2026-11-06 — Correction: the gateway REDIRECTS unknown paths, it does not proxy them
- Disassembly of GatewayHttpProxy (router setup): only `^/(v1|qa|ci|alpha|local)/(portal|am|api|tws)/…` is proxied
  (`generalHandler`, "api" is mapped to "portal"; "tws" has no registered service). The final `/*` route is
  `handleRedirect`: 302 to `proxyRemoteHost + path`, generated by the gateway itself (hence no Set-Cookie).
  So `/tws.proxy/...` and `/portal.proxy/...` can never be served through the gateway; the earlier belief
  (Log entry below, "forwards every unrecognised path") was wrong. The self-redirect retry cannot help.
- Only `/v1/api/*` and `/v1/portal/*` can carry data, forwarded to `proxyRemoteHost + portalBaseURL`. Both 404'd
  for the session/contract routes on a real run; fundamentals under `/v1/portal` is untested. `FUNDAMENTALS_BASES`
  is now (/tws.proxy, /v1/portal, /v1/api); `/v1/tws` removed.
- If `/v1/portal/fundamentals/...` also fails: the gateway cannot reach the Fundamentals Explorer; the remaining
  routes are a direct client with the portal login cookies (no gateway), or a small patched/own proxy.

### 2026-11-06 — `probe` command (raw gateway answers)
- `python -m vmi.data.ib_fundamentals probe [conid]` (vmi/data/ibportal/probe.py) prints status, key headers, Set-Cookie
  names and the body start for every candidate route, following redirects by hand. Added because the gateway log shows
  its own calls to ndcdyn failing ("Access Denied" on get user, "ssodh failed"), so our 302s need the raw reply to explain.
- `ssodh` = the gateway's Diffie-Hellman handshake that opens a brokerage session after login. It fails for the tws
  profile. We never need it (read-only), but it shows ndcdyn rejects the gateway's own follow-up requests.

### 2026-11-06 — Self-redirect retry, gateway /v1/portal and /v1/tws routes
- Real run: `/portal.proxy/...` and `/tws.proxy/...` answered 302 → the SAME path on ndcdyn.interactivebrokers.com.
  I read this as IBKR setting a cookie and expecting a retry. The gateway passes such redirects through
  (HttpProxy only strips its own host from Location), so `_send` now retries a same-path redirect twice with
  the cookie jar. Error messages also say whether the 302 carried a Set-Cookie.
- The disassembled GatewayHttpProxy routes `^/(v1|qa|ci|alpha|local)/(portal|am|api|tws)/(.*)` to its own services. With
  conf.tws.yaml, `portalBaseURL: "/portal.proxy"`, so `/v1/portal` is now tried for the session and contract
  routes, and `/v1/tws` for the fundamentals routes.
- If this still fails, the next step is to drop the portal path: SEC/stockanalysis/Yahoo already cover the
  statements. The only unique IB field was LONG_TERM_GROWTH.

### 2026-11-06 — Gateway on conf.tws.yaml: Web API routes moved to /portal.proxy
- Real run with the launcher: login succeeded ("authenticated to cp"), but `/v1/api/sso/validate` returned 404.
  The tws profile forwards to the portal website, which doesn't serve `/v1/api`. The gateway's own brokerage init
  also logged "Access Denied / ssodh failed". That's harmless here because we never use brokerage routes.
- `client._routed(group, bases, …)` is now one fallback mechanism for both route groups. It remembers the
  working base per (gateway, group). `routes.API_BASES = ("/v1/api", "/portal.proxy/v1/portal")`.
  `/portal.proxy/v1/portal` is the prefix the portal web app uses for Web API routes. It is unverified on a real
  run, so check `check` output.
- `check()` now continues after a non-401 session error. It uses cached conids and falls back to `KNOWN_CONIDS`
  (AAPL), so the fundamentals routes get probed even when contract lookup fails.
- Fixed the SyntaxWarning (`\c` in the routes.py docstring): it is now a raw string.
- Test: `test_web_api_routes_fall_back_to_portal_proxy_on_the_tws_profile`.

### 2026-11-06 — Gateway launcher script (PowerShell quoting)
- On the owner's PC, typing the java line in PowerShell failed with "Could not find or load main class
  .disableDnsResolver=true": PowerShell splits unquoted `-Dname=value` arguments at the dot.
- Added `tools/start_cp_gateway.cmd [clientportal.gw folder]`. It quotes the `-D` args and runs `--conf conf.tws.yaml`,
  and it works from cmd and PowerShell. README and `routes.GATEWAY_CONFIG_HINT` now point to it.
- Open: confirm on a real run that `/tws.proxy/fundamentals/...` returns data with this profile.

### 2026-11-06 — Why conf.tws.yaml had no effect (and how to start the gateway)
Real run: a 302 redirect to `api.ibkr.com` showed the gateway was still on `conf.yaml` even after
`bin\run.bat root\conf.tws.yaml`. Cause (read from IBKR's scripts): `run.bat` only uses its argument to derive the
folder and never passes the file to Java, whose `--conf` option defaults to `conf.yaml`. Fix for the owner: start Java
directly with `--conf conf.tws.yaml` (command in README and in the error hint). Not yet verified: that the portal
profile then authenticates and serves `/tws.proxy/fundamentals/...`.

### 2026-11-06 — First real IB gateway run: route fix
Owner's run: login and ticker lookup worked (`session ok`, AAPL conid 265598). Every fundamentals request failed:
`/v1/tws/...` gave "Unknown service tws", and `/v1/api/tws.proxy/...` gave 404.
- Cause (from the gateway's own code, build a27ed42): `TwsService` is never registered, so `/v1/tws` can never work.
  The gateway forwards any unrecognised path unchanged, with the login cookies, to `proxyRemoteHost`. The default
  `conf.yaml` points at IB's public Web API (no fundamentals); `conf.tws.yaml` points at the portal website host,
  which serves `/tws.proxy/fundamentals/...`.
- Fix: fundamentals bases are now `/tws.proxy` then `/v1/api`. When every route fails, the error tells the user to
  restart the gateway with `root/conf.tws.yaml`. Non-JSON 200 answers fall back instead of crashing.
- Unverified until the next run: whether login and conid lookup also work under `conf.tws.yaml`.

### 2026-11-06 — IB connections need no configuration
Owner: having to set `VMI_IB_CP_URL` by hand makes no sense, so the app now finds both IB programs itself.
- Client Portal Gateway: `ib_cp_url` defaults to `https://localhost:5000`. If it isn't running or logged in the app
  skips it and rechecks every minute (breaker 60 s, was 30 min). `VMI_IB_CP_URL=` (empty) disables it.
- TWS / IB Gateway: `ib_port` defaults to 0 = try 7496, 7497, 4001, 4002 in turn (`vmi/data/ib.py`
  `candidate_ports`); a configured port is used alone. The port in use is shown in `/api/health`.
- Verified: 90 tests; with no gateway running the check fails fast with a clear message.

### 2026-11-05 — Correction: approved moat items restored (I had removed too much)
The owner clarified that things they explicitly said to leave, or that I proposed and they approved, stay. My criteria
audit wrongly removed three approved moat-proposal items. Restored as evidence (they never change a verdict):
- *Pricing-power test:* margin in 2021–23 vs the three years before (operating margin when gross margin is missing).
  The 2021–23 window is approved; the 2018–20 baseline and 2-point tolerance are labelled interpretation.
- *Review age:* a stored verdict older than 365 days, or with no date, is "review due".
- *Decline alert:* gross/operating/net margin or ROIC falling 2 years in a row (no minimum size). The 1-point minimum
  stays removed.

Also restored the earlier values I had changed unasked: narrow-moat size 0.75 and the 60-position cap (flagged for
the owner to confirm). New provenance kind `approved` in `vmi/rules_sources.py`. 89 tests pass.

**Observation:** with the 2-year rule, 17 of 43 reference stocks show "review due", including V for a 0.1-point
gross-margin dip. That is what the approved rule does; options are 3 years or a minimum size (both are Settings).

### 2026-11-05 — Criteria audit against Adam's text; invented thresholds removed
**Owner instruction:** reread what Adam says and fix the criteria; do not invent.

**What I did:** compared every rule in `vmi/rules.py` with the master document and recorded the basis in
`vmi/rules_sources.py`. Each setting is exactly one of: *Adam states it* (60 of them, with line numbers), *interpretation*
of his words (16: he gives a rule but no number), *owner*, *calibration* (owner-approved fits) or *software*. A test
fails when a rule has no entry, the Settings screen shows the badge beside each setting, and
`docs/CRITERIA_AUDIT.md` is generated from the registry.

**Removed because Adam does not say it (I had invented these):**
- the pricing-power stress window (2018–20 vs 2021–23) and its 2-point tolerance
- the 1-point minimum margin move, the 365-day review age
- margin cut-offs (40% gross, 20% operating, 10% net/FCF), the 3-point stability limit
- the "≥80% supportive signals = wide moat" hint
- "≥4 sources = wide" and "score ≥8 = wide"
- narrow-moat position multiplier 0.75 (now 1.0: he says "smaller positions" with no figure)
- the 60-position cap (now his 30)

**Fixed to his words:**
- *Step 3.* Pass/fail only from what he states:
  - never a no-moat industry
  - no 10-year downtrend
  - the reviewer's verdict: grade wide/narrow, ≥3 of 5 sources, score ≥7/10
  
  Wide vs narrow comes from the reviewer's pricing-power judgement, never inferred. Margins, recurring revenue and
  reinvestment are shown as information, with no thresholds. Unreviewed = provisional result from his two
  shortcuts only.
- *Moat deterioration signal.* His signal is profit margins declining for "at least 2–3 years". It flags gross,
  operating and net margins falling 3 years in a row, with no size filter (he gives none). 3 is an interpretation,
  because Step 1 accepts 1–2 down years. It's editable (Settings → moat). Free-cash-flow margin is not a profit
  margin, so it doesn't trigger it. 5 of 43 reference stocks flag.
- *Turnaround (Category 7).* His one requirement is "the moat must remain intact". Step 1's profit checks are now waived
  whenever a reviewer confirms the moat, with nothing added. My earlier "sales still rising" condition is gone.
- Moat reviews recorded with a score below 7 (BABA 6, NKE 6) now fail Step 3, as Adam says 6/10 is "not strong enough".

**Not touched, flagged for the owner:** the owner-directed growth blends and haircuts (`calibration`) stay as approved;
interpretation numbers (e.g. margin tolerance 15% for "close to the 5-year average", capex spike 1.5×) are now labelled
so they can be changed.

**Fixed on the way:** a circular import in the settings loader (importing `vmi.settings` before `vmi.rules` crashed).

**Verified:** 89 offline tests; 0 unspecified settings; moat flags and verdicts re-run on Adam's 43 stocks.

### 2026-11-05 — Moat evidence expanded (no AI scorer, by decision)
**Why:** the owner approved every proposed helper except the AI moat scorer, which isn't trustworthy enough.

**Added to Step 3** (evidence only; the verdict stays with the reviewer):
- `pricing_power_through_inflation`: margin before (2018–20) vs during (2021–23) the cost-inflation window. It uses
  gross margin and falls back to operating margin when gross profit is missing or too short (e.g. Visa).
  Thresholds are in `MoatRules` / Settings.
- `recurring_revenue` (deferred revenue and contracted backlog vs sales) and `reinvestment_intensity` (R&D,
  SG&A, capex vs sales). New SEC concepts: `rd`, `sga`, `deferred_revenue`, `rpo`.
- Review dates and staleness: saving a moat verdict stamps `moat_reviewed_on`. "Review due" is flagged when the
  verdict is older than 365 days, has no date, or a margin fell 2 years in a row by ≥1 point.
- Peer comparison (`vmi/analysis/moat_peers.py`): S&P 500 sub-industry, or your own list in the `peers`
  override. Size, share, margins, 3-year growth, ranks and a "looks like the leader" hint, from SEC frames.
- Annual-report excerpts (`vmi/data/filings.py`): the 10-K competition passage and customer-concentration
  sentences, verbatim with the filing date. Both network pieces load on demand (button in Step 3) via
  `GET /api/analysis/{symbol}/moat-evidence`, so analysis stays fast.

**Oversight findings:**
- Visa's gross-profit history starts in 2022 → operating-margin fallback.
- A 0.1-point margin wobble was flagged as "falling" → added the 1-point minimum.
- The 42 earlier AI reviews had no dates → backfilled to 2026-11-05.
- A review question still mentioned an AI scorer → reworded.
- Flags that look right: UNH operating margin 8.7% → 4.2%; MSFT gross margin down (AI depreciation); LVMUY, MELI,
  POOL margins down.

**Verified:** 90 offline tests; live SEC data (V peer table, NVDA 10-K excerpts); browser run with no errors.

**Open:** IB ratings (#8) once the gateway works. Many peers lack gross margin in SEC frames (shown as "—").

### 2026-11-05 — More control, an oversight run (AI reviewer), rules fixes found by reviewing
**More per-stock control** (UI card / API / CLI; registry `vmi/overrides.py`):
- `growth_source`: use exactly one source.
- `extra_sources`: your own estimates, e.g. `factset=0.15`, which join the blend.
- `growth_blend`: lowest / second_lowest / median / average / highest (also global in Settings).
- `base_period`: auto / ttm / last_fy / average.
- Code: `GrowthControls` in `vmi/analysis/valuation/growth.py` replaces separate parameters, and
  `steady_base(mode=…)` in `methods.py`.

**Oversight run.** I reviewed every verdict for Adam's 43 stocks, not only the IVs, and acted on what I found.
Each item is either a rule mismatch with the doc (fixed in code) or a per-stock judgement (recorded with a reason):
1. *Step 5 vs Adam's table.* "Passing 2 out of 3 is acceptable" and the ratios don't apply to insurance or
   financial companies. Code required all three: fixed (`DebtRules.min_core_ratios_passed`, insurer/asset-manager
   exemption).
2. *No-moat industry matching used substrings.* "Fire, Marine & Casualty Insurance" and "Security & Commodity
   Exchanges" were flagged, and "gold" would hit Goldman. Fixed: whole-word phrases with plurals.
3. *Turnaround category.* Adam's Category 7 says profits fall temporarily while the moat stays intact. Now Step 1
   passes when the reviewed moat is intact and sales still rise (`_turnaround_exception` in `pipeline.py`); the
   category's ½ size applies. UNH became a buy at ½ size; NKE, POOL and LVMUY still fail (sales falling).
4. *SEC restatements.* GE's history mixed bases (pre/post HealthCare and Vernova spin-offs).
   `sec.restated_years()` now flags years restated by more than 15% within the 10-year window (warning on Step 1,
   `data.warnings`). GE got the judgement step1=pass with the reason.
5. *Moat reviews.* AI verdicts (grade, sources, score, reason) for 42 reference stocks, saved in
   `config/judgements.json` and marked "please verify". MBGL was skipped (company not identified).
6. *Scanner.* Moat reviews alone no longer pin a ticker past the pre-filters (`overrides.pins_in_scanner`).

**Data gaps found (not judgements):** CNSWF has only 4 years of data (no SEC filing; Yahoo only), so Step 1
can't pass yet. ADR names need re-checking on the owner's PC (Yahoo is blocked in the sandbox).

**Moat-evaluation proposals:** the next entry or `docs/MOAT_PROPOSALS.md`.

### 2026-11-05 — Structural calibration, discretionary moat, Settings screen (everything editable in the UI)
**Asked:**
- conservative growth (lowest source) with per-stock overrides
- understand and fix the valuation gaps vs Adam, looking at every company feature, with structural reasons only
- the moat must be the reviewer's call
- every nuance must be editable from the UI, not in code or GitHub

**Done:**
- *Growth.* Rules in `vmi/rules.py` `GrowthRules` (`blend`, `blend_defensive`, `disagreement_ratio`,
  `blend_when_disagree`), logic in `vmi/analysis/valuation/growth.py`:
  - growth stocks: lowest source
  - defensives: median source
  - sources disagree ≥1.5×: median
- *Haircuts.* Base 0; `uncertainty_haircut` = 7.5% for growth stocks and single-source estimates
  (`ValuationContext.haircut`). Evidence: `docs/CALIBRATION.md` (2026-11-05, later).
- *Step-1-fail reference.* The middle of P/S, DCF and DNI (`selector.REFERENCE_ONLY`).
- *Moat (Step 3).* Evidence only:
  - industry, 10-year chart and return
  - gross/operating/net/FCF margins with history, gross-margin stability
  - ROIC/ROE persistence, consistency, scale
  - Adam's five sources and the review questions

  The verdict comes from the overrides `moat_grade` / `moat_sources` / `moat_score`. An unreviewed moat shows a
  labelled data hint, and VMI buy requires a reviewed moat (`moat_reviewed` in the report).
- *Settings screen* (`static/js/views/settings.js`, `vmi/settings.py`, `/api/settings`):
  - every rule, with help taken from the code comments
  - saved to `config/rules_settings.json` (differences only) and applied immediately in place
  - lists every per-stock override with edit and clear
- *Overrides.* The registry (`vmi/overrides.py`) now has the moat review keys; the earlier entry covers the rest.
- *Tools.* `tools/segment_analysis.py` (segments by every feature), `tools/haircut_sweep.py` (sweeps any
  setting through the full model).
- *Judgements* (`config/judgements.json`): removed NVDA, MELI and AMZN (the rule covers them); VEEV → lowest;
  added UNH method dcf_fcf.

**Verified:**
- 79 offline tests.
- Calibration with judgements: median 0.851, 15 within ±15%, 10 in band, 11 >1.05, 7 <0.75.
- UI screenshots of Settings and the NVDA analysis (overrides card and moat review).

**Open:**
- The remaining outliers listed in `docs/CALIBRATION.md`.
- The sandbox lacks Yahoo (market cap, a third growth source), so ADR names and blends should be re-checked on
  the owner's PC.

### 2026-11-05 — Growth = lowest analyst source by default; full judgement-override layer
**Why:** owner directive: be conservative by default (lowest source, not the average), and make every input
easy for a human or an AI to override per stock (interventionist strategy).

**Growth blend:**
- `rules.growth.blend = "lowest"` is the default. The other choices are "average" (Adam's literal rule) and "median".
- It can be changed per ticker with `growth_blend`. Code: `vmi/analysis/valuation/growth.py` (`BLENDS`, `choose_growth`).
- The Step 2 and category growth still use the averaged consensus (`est.eps_growth_5y`). Only the valuation input changed.

**Override registry:**
- `vmi/overrides.py` declares every key once. Validation, `GET /api/overrides/schema`, the UI card and the CLI are
  all generated from it.
- Keys: growth, growth_blend, exclude_sources, growth_6_10, growth_11_20, method, base_cf, discount_rate, beta,
  shares, cash, debt, iv_haircut, iv_override, conservative_override, biz_type, category, moat, step1–step7
  (force pass/fail), buy_levels, allocation_multiplier, scan (pin/exclude).
- Storage: the database (UI/API/CLI) or the committed `config/judgements.json` (`--commit`). Edits merge, and a
  null value removes that key.
- Reports list what was overridden (`overrides_applied`).
- To add a key: one `Field(...)` line in `vmi/overrides.py`, plus the line that applies it (`vmi/analysis/pipeline.py`
  or `ValuationContext` in `vmi/analysis/valuation/methods.py`).

**CLI:**
```bash
python3 -m vmi.overrides set NKE growth_blend=average step1=pass --note "temporary dip" --commit
```

**Files:**
- New: `vmi/overrides.py`, `tests/test_overrides.py`.
- Changed: `vmi/store.py` (merge, clear, `set_judgement`), `vmi/api/app.py`, `vmi/analysis/pipeline.py`,
  `vmi/analysis/valuation/{methods,growth}.py`, `vmi/scanner/funnel.py` (pin/exclude), `static/js/{api.js,views/analysis.js}`,
  `static/css/app.css`, `vmi/rules.py`, `config/judgements.json` (`_doc`).

**Verified:** 73 offline tests.

### 2026-11-05 — UI fix: "Personality" showed `[object Object]`
- `static/js/views/analysis.js`: technicals personality is a map of moving average → bounce count; the card now
  shows the one the stock respects most (e.g. "daily sma50 (14 bounces)"). Found by screenshotting the running app
  (Playwright, sandbox, SEC data, IB disabled). Screenshots are written to `data/ui_preview/` (git-ignored).

### 2026-11-05 — IB fundamentals through the Client Portal Gateway (read-only), replacing the guessed version

**Problem.** The owner wants fundamentals from IBKR. `reqFundamentalData` no longer works in TWS, the earlier
attempt (`vmi/data/ib_portal.py`, same day) used guessed routes, and the owner can't run two sessions on one
username.

**Research (evidence, all checked 2026-11-05):**
1. *TWS API.* The TWS API 10.47 release notes list `reqFundamentalData`, its callbacks and tick type 47 as
   removed ("De-Supported Fundamentals Data Request"):
   https://www.ibkrguides.com/releasenotes/prod-2026.htm. Current builds are Stable 10.50.1f (2026-10-05) and
   Latest 10.51.1e (2026-10-26), per IB's `download2.interactivebrokers.com/installers/{tws,ibgateway}/{stable,latest}-standalone/version.json`.
2. *Where the refusal happens.* The ibx project's gateway investigation found that 10.51 refuses fundamentals
   **locally** with error 10358 unless the login's feature list contains `ALLOW_FNDT_SOMEAPI` ("Nothing is sent
   to the farm"). An older 10.40 still forwarded the request and received ratios on a paper account on
   2026-10-07: https://github.com/deepentropy/ibx/issues/639, /674, /634. So the old README line "IB servers
   refuse older clients" was wrong: the gate is per login and sits in new builds. Running an outdated build to
   get around an entitlement check is fragile and against IB's intent, so it is **not** used.
3. *IB still serves fundamentals.* The Fundamentals Explorer "provides comprehensive, worldwide fundamentals
   data to all IBKR clients, at no cost" (LSEG data): https://www.interactivebrokers.com/en/trading/fundamentals-explorer.php
4. *Exact routes and response shapes.* These were read from IB's own portal JavaScript (public files under
   https://ndcdyn.interactivebrokers.com/portal/: `index.js`, `part.5012.js` financials, `part.2663.js` key
   metrics, `part.9665.js` key ratios, `part.7109.js` data_list). The portal calls `/tws.proxy/fundamentals/…`.
   They are recorded with their shapes in `vmi/data/ibportal/routes.py`. IB's field dictionary includes
   `LONG_TERM_GROWTH` ("Long Term Growth"), the analyst consensus input Adam's DCF needs.
5. *How the gateway reaches them.* IB's Client Portal Gateway (`clientportal.gw.zip`, disassembled with
   `javap`) routes `^/(v1|…)/(portal|am|api|tws)/(.*)`. Its `TwsService` rewrites `/v1/tws/<route>` to
   `/tws.proxy/<route>` (`twsBaseURL`). So the local URL is `https://localhost:5000/v1/tws/fundamentals/…`.
   The `PossibleIBFundamentalFix` note's claims (that TWS has a local REST server, and the `/mofw/` route) are
   wrong.
6. *Sessions.* One brokerage session per username across TWS, Client Portal and Mobile, and a second username
   is the documented fix: https://www.interactivebrokers.com/docs/web-api/authentication/multiple-sessions.md.
   The gateway itself opens a brokerage session after login (`ClientPortalService`: `iserver/auth/ssodh/init`,
   "iserver init"). Therefore **the gateway must use a different username than TWS.** Paper usernames are
   valid gateway logins: https://interactivebrokers.com/docs/web-api/authentication/paper.md.
7. *Paper/live market data.* IB's FAQ "Market data considerations for the paper trading account"
   (https://www.interactivebrokers.com/lib/cstools/faq/content/1136176599, rendered with Playwright) says:
   - With sharing on, a paper session gets live data alongside the live session only when both run on the
     same device. Otherwise the paper session shows "No Data".
   - The live session always keeps real-time data.

   This is an exchange-licensing rule about market data. Fundamentals are not exchange market data.
   https://www.interactivebrokers.com/docs/tws-api/doc/connectivity/logging-into-multiple-applications.md adds
   that a username used in Client Portal while TWS runs stops TWS auto-reconnecting after the next reset.

**Decision (recommended setup on the owner's PC):**
- TWS (or IB Gateway) on the **live** login, `VMI_IB_PORT=7496` (IB Gateway: 4001), with TWS → Global
  Configuration → API → Settings → **Read-Only API** ticked. The app only reads market data and connects with
  `readonly=True`; its paper trading is simulated locally.
- IBKR **Client Portal Gateway** on the **paper** login, `VMI_IB_CP_URL=https://localhost:5000`. That's a
  different username, so it doesn't compete with TWS, and it only reads fundamentals.
- Fallback if the paper login cannot read fundamentals: one login at a time. Log the gateway in (with any
  login) while TWS is closed, run `sync`, and the cache serves the app for 14 days (`ttl_ib_portal`).

**What was built:**
- `vmi/data/ibportal/` package:
  - `routes.py`: all URLs and fields.
  - `client.py`: HTTP. Refuses any `/iserver` path, rate-limited (`ib_cp_max_rps`), and remembers which
    fundamentals base answers.
  - `parse.py`: pure functions. Exact table schema, with a generic fallback. Estimate columns ("2025E") never
    become history. `harmonize()` snaps units to SEC by a power of 1000 and fills fiscal-year ends.
  - `service.py`: cache-first `fundamentals()` and `estimates()`, bulk `sync()` (analyst fields 50 conids
    per call), and `check()` diagnostics.
- `vmi/data/breaker.py`: shared circuit breaker, replacing ad-hoc dicts.
- `vmi/data/ib_fundamentals.py`: coordinator (TWS XML, then gateway) and the CLI. A per-security 430 no longer
  pauses the TWS path; only 10358/"not allowed"/timeouts do.
- `vmi/data/fundamentals.py`: `MERGED_KEY` and `invalidate()`, which sync calls so merged data picks up IB.
- `vmi/config.py`: `ib_cp_max_rps`, `ttl_ib_portal`; `ib_cp_url` is now the gateway root.
- Tests: `tests/test_ibportal.py`, with a mock gateway. It proves no `/iserver` call is ever made.
  `tests/conftest.py` gives every test an isolated cache. Removed: `vmi/data/ib_portal.py`,
  `tests/test_ib_portal.py`.

**How to use (owner's PC):**
```bash
python3 -m vmi.data.ib_fundamentals check AAPL MSFT    # TWS probe + every gateway route; raw JSON → data/ib_portal_samples/
python3 -m vmi.data.ib_fundamentals sync --sp500       # fill the IB cache (add --no-statements for analyst growth only)
```

**Verified:** offline tests (66 pass). Probing IB's endpoints from the cloud sandbox was blocked, correctly,
so nothing here has seen a real IB response yet.

**Unverified, to be settled by the first `check` run:**
- `/v1/tws/fundamentals/*` answers through the gateway. The code falls back to `/v1/api/tws.proxy`.
- The paper login can read fundamentals.
- Exact `metric_name` strings and number formats. If `parsed_annual` is sparse, extend `LABELS` from the
  saved JSON.
- The `LONG_TERM_GROWTH` units.

### 2026-11-05 — Managed care (SIC 6324) classified as normal companies
- `vmi/analysis/classify.py`: SIC 6324 and text "healthcare plans"/"managed care" map to `normal` (DCF), not
  `insurance`. The master doc files managed care under Healthcare. Test in `tests/test_valuation_rules.py`.
- Effect: UNH is now DCF IV 638 vs Adam 438 (ratio 1.46; it was 1.35 on P/B). The gap is the growth input
  (13–18% rebound consensus vs ~6% implied by Adam). This is a judgement case; details in `docs/CALIBRATION.md`.
  BKNG was re-checked the same way: the data matches filings and the gap is Adam's growth.

### 2026-11-05 — FDIC CET1 holding-company matching
- `vmi/data/fdic.py`:
  - Canonical tokens on both sides (FINL/SVC/BCORP/NY abbreviations, split initials "U S" → "US").
  - Exact holding matches rank above bank-name matches.
  - Single-token keys must match exactly.
  - Fallback to the bank's own name for banks without a holding company (Zions).
- Verified live against api.fdic.gov with the final code: 25 large bank holding companies resolve to their
  main bank (JPM, USB, MTB, BK, FCNCA, ZION, WFC, PNC, EWBC, C, BAC, GS, MS, SCHW, WAL, CFR, KEY, TFC, FITB,
  HBAN, CFG, RF, COF, STT, NTRS). A name search finds no active FDIC bank for Comerica or Webster, so they
  return none rather than a wrong bank. Test in `tests/test_parsing.py`.

### 2026-11-05 — First Client Portal provider (superseded the same day)
- `vmi/data/ib_portal.py` implemented the `PossibleIBFundamentalFix` idea with guessed routes and a
  schema-agnostic parser. It was replaced by the `vmi/data/ibportal/` entry above once the real routes were
  found in IB's code.

### Before 2026-11-05
See `git log`, `docs/CALIBRATION.md` (valuation calibration history) and `docs/GROUND_RULES.md`.


## 2026-11-30 — Heatmap, portfolio overlays and accounts

- Fixed the heatmap renderer’s undefined tile-label flag. A single background refresh publishes a fast price/cap
  snapshot and progressively fills daily history; transient provider failures keep the available data. Workspace
  intrinsic values are not included in the shared market snapshot. Stock Analysis source markup was checked for
  `marketCap`, `price` and `change` at `https://stockanalysis.com/list/sp-500-stocks/`.
- Portfolio history now overlays selected metrics, with separate percent and dollar scales as needed, preserving
  peer comparisons, daily readouts, and range controls.
- Added scoped SQLite workspaces, local sign-in and an admin challenge. Added optional GitHub Contents API backup
  and timestamp-merged provider fundamentals. GitHub reported `Palakkaalakak/VMIProject` as public; runtime backup
  refuses public targets. No live account data was uploaded. API reference: https://docs.github.com/en/rest/repos/contents.
- Offline regression coverage includes access isolation, challenge replay, session revocation, encrypted backup/restore,
  and heatmap behavior during refresh and provider failure. GitHub backup integration is exercised with mocked HTTP.


## 2026-11-30 — GUI-only shared account setup

- Verified the code repository now reports private. Localhost setup connects to it and uses a create-only GitHub Contents
  write to choose one administrator across installations; no built-in or environment-based admin password.
- The initial UI generates the recovery key, and later installations join rather than choosing their own passwords.
  Member sign-ins read the same encrypted identity records; workspace and fundamentals backups retain their existing sync.
- The launcher always opens the sign-in UI, even if it reuses the server. Tests simulate simultaneous enrollment, joining
  and backup/restore without writing to the live GitHub repository.

## 2026-12-01 — Workspace-targeted administration and engineering handbook

- Ordinary sign-in no longer reveals the administrator shortcut. Both configured passwords are still required, and the
  challenge binds administration to the intended existing workspace without changing its owner or credentials.
- Added confirmed admin workspace replacement with a private encrypted pre-copy checkpoint, and audited opening-cash
  correction through ledger replay. A negative-cash override now requires admin; ordinary valid ledger edits still work.
- `Learning_doc.md` consolidates source contracts, dated findings, provider fallbacks, math and bookkeeping invariants,
  pitfalls, testing, architecture and migration notes for future market apps.

## 2026-12-05 — Workspace AI workflows and cross-device chat library

- Added the AI Assistant navigation tab and shared the chat panel with Portfolio History. The local model can run company analysis (including five-ticker batches and per-run rules), then use the returned report to drill into checks, valuation, statements, earnings, dividends and other evidence. It can also simulate valuations, sizing, trade reviews and option payoffs; run option scans; inspect watchlists, charts and the heatmap; and use existing portfolio, course and scanner data. An explicit per-turn opt-in is required to start a bounded background stock scan. No paper orders, settings edits, or arbitrary API calls are exposed.
- Added explicit chat saves encrypted with the existing VMI recovery key, in a dedicated GitHub Contents record per VMI login/workspace. GitHub blob SHA and per-chat revision checks prevent stale overwrites. The library can reopen, continue, copy or remove saved transcripts from either device. Removal is not deletion from Git history.
- Main components: `vmi/ai_workflows.py`, `vmi/ai_portfolio.py`, `vmi/ai_chats.py`, API routes in `vmi/api/app.py`, and `static/js/views/assistant.js`. Reused the existing Analysis/Options/Portfolio handlers and the app's GitHub transport (`entry` with raw revision and `write` with the previous blob SHA); tested with mocked GitHub Contents responses and a tool-calling local model. No live GPU or market-data provider test performed in the sandbox.
