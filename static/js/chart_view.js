// A small TradingView-style chart: candles with an O/H/L/C readout, Adam's moving averages, Bollinger bands, volume,
// timeframes, ranges and simple drawing tools. Built on the vendored TradingView lightweight-charts (Apache 2.0).
//
// Adam's set (master document §6.2-6.4): SMA 50 blue, 100 orange, 150 green, 200 red (thick); EMA 20 red, 40 blue (thin).
// Daily charts use the SMAs only; the 20/40 EMAs "come into service" on weekly and monthly candles, so they start ON there
// and OFF on daily. Bollinger bands are NOT from Adam (neither course document mentions them): shown as an owner extra, off by default.
import { api } from "./api.js";
import { esc } from "./ui.js";
import { drawingToolbar, mountDrawings } from "./chart_drawings.js";

const LIB = "/static/vendor/lightweight-charts.standalone.production.js";
export const TIMEFRAMES = [["5m", "5m"], ["15m", "15m"], ["1h", "1h"], ["1d", "Daily"], ["1wk", "Weekly"], ["1mo", "Monthly"]];
const RANGES = [["3M", 92], ["6M", 183], ["1Y", 365], ["5Y", 1826], ["All", 0]];
const SMAS = [[50, "#3b82f6", 3], [100, "#f59e0b", 3], [150, "#22c55e", 3], [200, "#ef4444", 3]];
const EMAS = [[20, "#ef4444", 1], [40, "#3b82f6", 1]];

let loading = null;
function ensureLib() {
  if (window.LightweightCharts) return Promise.resolve();
  loading ||= new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = LIB; s.onload = res; s.onerror = () => rej(new Error("could not load the chart library"));
    document.head.appendChild(s);
  });
  return loading;
}

// ---- indicators (pure; exported for the Node tests) ---------------------------------------------------------------
export function sma(values, n) {
  const out = []; let sum = 0;
  values.forEach((v, i) => { sum += v; if (i >= n) sum -= values[i - n]; out.push(i >= n - 1 ? sum / n : null); });
  return out;
}
export function ema(values, n) {
  const k = 2 / (n + 1), out = []; let prev = null;
  values.forEach((v, i) => {
    if (i < n - 1) { out.push(null); return; }
    prev = i === n - 1 ? values.slice(0, n).reduce((a, b) => a + b, 0) / n : v * k + prev * (1 - k);
    out.push(prev);
  });
  return out;
}
export function bollinger(values, n = 20, mult = 2) {
  const mid = sma(values, n);
  return values.map((_, i) => {
    if (mid[i] == null) return null;
    const w = values.slice(i - n + 1, i + 1), sd = Math.sqrt(w.reduce((a, v) => a + (v - mid[i]) ** 2, 0) / n);
    return { mid: mid[i], up: mid[i] + mult * sd, lo: mid[i] - mult * sd };
  });
}
/** Stochastic oscillator (owner spec, not Adam): raw %K over `k` bars, %K smoothed by `smoothK`, %D = SMA of %K over `d`. Returns [{k, d}|null]. */
export function stochastic(highs, lows, closes, k = 5, smoothK = 3, d = 3) {
  const raw = closes.map((c, i) => {
    if (i < k - 1) return null;
    const hi = Math.max(...highs.slice(i - k + 1, i + 1)), lo = Math.min(...lows.slice(i - k + 1, i + 1));
    return hi === lo ? 50 : ((c - lo) / (hi - lo)) * 100;
  });
  const smooth = (xs, n) => xs.map((_, i) => {
    const w = xs.slice(i - n + 1, i + 1);
    return i < n - 1 || w.some((v) => v == null) ? null : w.reduce((a, b) => a + b, 0) / n;
  });
  const kk = smooth(raw, smoothK), dd = smooth(kk, d);
  return kk.map((v, i) => (v == null ? null : { k: v, d: dd[i] }));
}
export function rsi(values, n = 14) {
  let gain = 0, loss = 0;
  return values.map((value, i) => {
    if (!i) return null;
    const change = value - values[i - 1], up = Math.max(0, change), down = Math.max(0, -change);
    gain = i <= n ? gain + up / n : (gain * (n - 1) + up) / n;
    loss = i <= n ? loss + down / n : (loss * (n - 1) + down) / n;
    return i < n ? null : loss ? 100 - 100 / (1 + gain / loss) : gain ? 100 : 50;
  });
}
export function macd(values) {
  const slow = ema(values, 26), fast = ema(values, 12);
  const main = slow.map((value, i) => value == null ? null : fast[i] - value);
  const signal = [...Array(Math.min(values.length, 25)).fill(null), ...ema(main.slice(25), 9)];
  return { main, signal, histogram: main.map((value, i) => signal[i] == null ? null : value - signal[i]) };
}
export function donchian(bars, n = 20) {
  return bars.map((_, i) => {
    if (i < n - 1) return null;
    const window = bars.slice(i - n + 1, i + 1);
    return { high: Math.max(...window.map((b) => b.high)), low: Math.min(...window.map((b) => b.low)) };
  });
}
const STUDIES = {
  stoch: { name: 'Stochastic (5, 3, 3)', labels: ['%K', '%D'], guides: [20, 80] },
  rsi: { name: 'RSI (14)', labels: ['RSI'], guides: [30, 70] },
  macd: { name: 'MACD (12, 26, 9)', labels: ['MACD', 'Signal'], guides: [0] },
};
const pairs = (bars, vals) => bars.map((b, i) => (vals[i] == null ? null : { time: b.time, value: vals[i] })).filter(Boolean);

// ---- the widget ---------------------------------------------------------------------------------------------------
/** Mount a chart for `symbol` into `box`. Returns { destroy }. */
export async function mountChart(box, symbol, { interval = "1d", levels: initialLevels = [] } = {}) {
  let levels = initialLevels;
  box.innerHTML = `<p class="small muted">Loading the chart …</p>`;
  try { await ensureLib(); } catch (e) { box.innerHTML = `<p class="small neg">${esc(e.message)}</p>`; return { destroy() {} }; }
  const L = window.LightweightCharts;
  const st = { interval, indicators: { sma: new Set([50, 100, 150, 200]), ema: new Set(), bb: true, vol: true, donchian: false, oscillator: "stoch" } };
  const KEY = () => `vmi.chart.draw.${symbol}.${st.interval}`;

  box.innerHTML = `<div class="chart-bar inline">
      <span class="seg" id="ch-tf">${TIMEFRAMES.map(([v, l]) => `<button type="button" class="small secondary" data-tf="${v}">${l}</button>`).join("")}</span>
      <span class="seg" id="ch-rg">${RANGES.map(([l, d]) => `<button type="button" class="small secondary" data-rg="${d}">${l}</button>`).join("")}</span>
      <span class="spacer"></span><span class="small muted" id="ch-src"></span>
      <button type="button" class="small secondary" id="ch-ind-toggle" aria-controls="ch-ind-panel" aria-expanded="false">Indicators</button>
      <button type="button" class="small secondary" id="ch-full" title="Fill the whole screen (Esc to leave)">⛶ Fullscreen</button></div>
    <div id="ch-ind-panel" class="chart-ind small inline" hidden>
      ${SMAS.map(([n, c]) => `<label><input type="checkbox" data-sma="${n}" ${st.indicators.sma.has(n) ? "checked" : ""}> <b style="color:${c}">SMA ${n}</b></label>`).join(" ")}
      ${EMAS.map(([n, c]) => `<label><input type="checkbox" data-ema="${n}"> <b style="color:${c}">EMA ${n}</b></label>`).join(" ")}
      <label title="Not from Adam (neither course document mentions Bollinger bands): an owner extra. SMA basis, length 20, 2 standard deviations"><input type="checkbox" id="ch-bb" checked> Bollinger (SMA 20, 2σ) <span class="muted">(owner)</span></label>
      <label><input type="checkbox" id="ch-donchian"> Donchian channel (20)</label>
      <label><input type="checkbox" id="ch-vol" checked> Volume</label>
      <label>Lower panel <select id="ch-study"><option value="">None</option>${Object.entries(STUDIES).map(([id, study]) => `<option value="${id}" ${id === 'stoch' ? 'selected' : ''}>${study.name}</option>`).join('')}</select></label>
      <p class="muted chart-ind-note">VMI: daily SMA 50/100/150/200; weekly and monthly EMA 20/40. The other studies are optional chart tools.</p>
    </div>
    <div class="chart-read small" id="ch-read">&nbsp;</div>
    <div class="small muted drawing-help" role="status"></div>
    <div class="drawing-layout stock-drawing-layout">${drawingToolbar}
      <div id="ch-canvas" class="drawing-canvas" tabindex="0" aria-label="Price chart"></div>
    </div>
    <div class="small" id="ch-stoch-read">&nbsp;</div>
    <div id="ch-stoch-box" style="height:130px;position:relative"></div>`;
  const canvas = box.querySelector("#ch-canvas");
  const chart = L.createChart(canvas, { autoSize: true, layout: { background: { color: "transparent" }, textColor: getComputedStyle(document.body).color },
    grid: { vertLines: { color: "rgba(128,128,128,.15)" }, horzLines: { color: "rgba(128,128,128,.15)" } }, crosshair: { mode: 0 }, rightPriceScale: { borderVisible: false },
    timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false } });
  const candles = chart.addCandlestickSeries({ upColor: "#22c55e", downColor: "#ef4444", wickUpColor: "#22c55e", wickDownColor: "#ef4444", borderVisible: false });
  const volume = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", color: "rgba(128,128,128,.4)" });
  chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  const sbox = box.querySelector("#ch-stoch-box");
  const sc = L.createChart(sbox, { autoSize: true, layout: { background: { color: "transparent" }, textColor: getComputedStyle(document.body).color },
    grid: { vertLines: { color: "rgba(128,128,128,.15)" }, horzLines: { visible: false } }, rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.08, bottom: 0.08 } },
    timeScale: { visible: false }, crosshair: { mode: 0 } });
  const sizeOptions = { priceLineVisible: false, lastValueVisible: false, priceFormat: { type: 'price', precision: 2, minMove: .01 } };
  const hist = sc.addHistogramSeries(sizeOptions);
  const lines = ['#38bdf8', '#f59e0b'].map((color) => sc.addLineSeries({ ...sizeOptions, color, lineWidth: 2,
    autoscaleInfoProvider: (original) => st.indicators.oscillator === 'macd' ? original() : ({ priceRange: { minValue: 0, maxValue: 100 } }) }));
  const backdrop = sc.addLineSeries({ visible: false }); // same bar indices through indicator warm-up
  chart.priceScale('right').applyOptions({ minimumWidth: 76 });
  sc.priceScale('right').applyOptions({ minimumWidth: 76 });
  let syncing = false;
  const link = (from, to) => from.timeScale().subscribeVisibleLogicalRangeChange((r) => {
    if (!r || syncing || !st.indicators.oscillator) return;
    syncing = true;
    try { to.timeScale().setVisibleLogicalRange(r); } finally { syncing = false; }
  });
  link(chart, sc); link(sc, chart);
  let studyValues = [], guides = [];
  const studyRead = (i) => {
    const study = STUDIES[st.indicators.oscillator];
    if (!study) return;
    box.querySelector('#ch-stoch-read').textContent = [study.name, ...study.labels.map((label, line) =>
      `${label} ${studyValues[line]?.[i]?.toFixed(2) ?? '—'}`)].join(' · ');
  };
  sc.subscribeCrosshairMove(({ time }) => studyRead(time == null ? bars.length - 1 : bars.findIndex((b) => b.time === time)));
  let bars = [], overlays = [];
  const drawings = mountDrawings({ chart, canvas, container: box, status: box.querySelector(".drawing-help"),
    idleText: "Choose a drawing tool on the left, or click a drawing to edit it." });

  const readout = (b, prev) => {
    if (!b) return "&nbsp;";
    const chg = prev ? (b.close / prev.close - 1) : null, cls = b.close >= b.open ? "pos" : "neg";
    return `<b>${esc(symbol)}</b> · O <b>${b.open.toFixed(2)}</b> H <b>${b.high.toFixed(2)}</b> L <b>${b.low.toFixed(2)}</b> C <b class="${cls}">${b.close.toFixed(2)}</b>${chg == null ? "" : ` <span class="${chg >= 0 ? "pos" : "neg"}">${(chg * 100).toFixed(2)}%</span>`} · vol ${Math.round(b.volume).toLocaleString()}`;
  };
  const lastBar = () => { const r = box.querySelector("#ch-read"); r.innerHTML = readout(bars[bars.length - 1], bars[bars.length - 2]); };
  chart.subscribeCrosshairMove((p) => {
    if (p.time == null || !bars.length) { studyRead(bars.length - 1); return lastBar(); }
    const i = bars.findIndex((b) => b.time === p.time);
    if (i >= 0) studyRead(i);
    if (i >= 0) box.querySelector("#ch-read").innerHTML = readout(bars[i], bars[i - 1]);
  });

  function drawIndicators() {
    overlays.forEach((s) => chart.removeSeries(s)); overlays = [];
    const closes = bars.map((b) => b.close);
    const add = (vals, color, w, title) => { const s = chart.addLineSeries({ color, lineWidth: w, priceLineVisible: false, lastValueVisible: false, title }); s.setData(pairs(bars, vals)); overlays.push(s); };
    for (const [n, c, w] of SMAS) if (st.indicators.sma.has(n)) add(sma(closes, n), c, w, `SMA ${n}`);
    for (const [n, c, w] of EMAS) if (st.indicators.ema.has(n)) add(ema(closes, n), c, w, `EMA ${n}`);
    if (st.indicators.bb) {
      const bb = bollinger(closes);
      add(bb.map((x) => x && x.up), "#a78bfa", 1, "BB up"); add(bb.map((x) => x && x.mid), "#a78bfa80", 1, "BB mid"); add(bb.map((x) => x && x.lo), "#a78bfa", 1, "BB low");
    }
    if (st.indicators.donchian) {
      const channel = donchian(bars);
      for (const side of ['high', 'low']) add(channel.map((x) => x?.[side]), '#2dd4bf', 1, `Donchian ${side}`);
    }
    volume.applyOptions({ visible: st.indicators.vol });
    const id = st.indicators.oscillator, study = STUDIES[id];
    box.querySelector('#ch-stoch-read').hidden = sbox.hidden = !study;
    if (!study) return;
    const range = chart.timeScale().getVisibleLogicalRange();
    syncing = true;
    try {
      backdrop.setData(bars.map(({ time }) => ({ time })));
      let histogram = [];
      if (id === 'rsi') studyValues = [rsi(closes)];
      else if (id === 'macd') {
        const m = macd(closes);
        studyValues = [m.main, m.signal];
        histogram = pairs(bars, m.histogram).map((b) => ({ ...b, color: b.value >= 0 ? '#22c55e80' : '#ef444480' }));
      } else {
        const osc = stochastic(bars.map((b) => b.high), bars.map((b) => b.low), closes);
        studyValues = [osc.map((x) => x?.k), osc.map((x) => x?.d)];
      }
      for (const guide of guides) lines[0].removePriceLine(guide);
      guides = study.guides.map((price) => lines[0].createPriceLine({ price, color: '#94a3b8', lineWidth: 1, lineStyle: 2 }));
      lines.forEach((line, i) => line.setData(pairs(bars, studyValues[i] || [])));
      hist.setData(histogram);
      if (range && bars.length) sc.timeScale().setVisibleLogicalRange(range);
    } finally { syncing = false; }
    studyRead(bars.length - 1);
  }

  // tranche buy levels (set for this stock): one green dotted line each, T1 = highest price
  let levelLines = [];
  function renderLevels() {
    levelLines.forEach((l) => candles.removePriceLine(l)); levelLines = [];
    levels.forEach((b, i) => { if (b && b.price > 0) levelLines.push(candles.createPriceLine({ price: b.price, color: "#22c55e", lineWidth: 1, lineStyle: 1, axisLabelVisible: true, title: `T${b.tranche ?? i + 1}` })); });
  }
  // ---- data ---------------------------------------------------------------------------------------------------------
  let loadVersion = 0;
  async function load() {
    const version = ++loadVersion;
    box.querySelector("#ch-read").textContent = "Loading …";
    let res;
    try { res = await api.bars(symbol, st.interval); } catch (e) {
      if (version === loadVersion) box.querySelector("#ch-read").innerHTML = `<span class="neg">${esc(e.message)}</span>`;
      return;
    }
    if (version !== loadVersion) return;
    bars = res.bars || [];
    box.querySelector("#ch-src").textContent = `${res.source} · ${bars.length} bars`;
    candles.setData(bars.map(({ time, open, high, low, close }) => ({ time, open, high, low, close })));
    volume.setData(bars.map((b) => ({ time: b.time, value: b.volume, color: b.close >= b.open ? "rgba(34,197,94,.35)" : "rgba(239,68,68,.35)" })));
    // Adam: the 20/40 EMAs are for weekly and monthly. They start ON there (and off elsewhere) but can be switched on for any timeframe.
    const higher = st.interval === "1wk" || st.interval === "1mo";
    st.indicators.ema = new Set(higher ? [20, 40] : []);
    box.querySelectorAll("[data-ema]").forEach((c) => { c.checked = st.indicators.ema.has(+c.dataset.ema); });
    drawIndicators(); drawings.setData(candles, bars.map((b) => b.time), KEY()); renderLevels(); lastBar();
    setRange(typeof bars[0]?.time === "number" ? 0 : 365);
    box.querySelectorAll("[data-tf]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tf === st.interval)));
  }
  function setRange(days) {
    if (!bars.length) return;
    box.querySelectorAll("[data-rg]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.rg === days)));
    if (!days) return chart.timeScale().fitContent();
    const last = bars.at(-1).time;
    const from = typeof last === "number" ? last - days * 86400 : new Date(Date.parse(last) - days * 864e5).toISOString().slice(0, 10);
    const first = bars.find((b) => b.time >= from) || bars[0];
    chart.timeScale().setVisibleRange({ from: first.time, to: bars[bars.length - 1].time });
  }

  // Fullscreen: the chart box becomes a fixed full-window layer (CSS .chart-full); both charts autoSize, so they refill by themselves.
  const fullBtn = box.querySelector("#ch-full");
  const setFull = (on) => { box.classList.toggle("chart-full", on); fullBtn.textContent = on ? "✕ Exit fullscreen" : "⛶ Fullscreen"; document.body.classList.toggle("chart-full-open", on); };
  const onEsc = (e) => { if (e.key === "Escape" && box.classList.contains("chart-full")) setFull(false); };
  fullBtn.addEventListener("click", () => setFull(!box.classList.contains("chart-full")));
  document.addEventListener("keydown", onEsc);
  box.querySelectorAll("[data-tf]").forEach((b) => b.addEventListener("click", () => { st.interval = b.dataset.tf; load(); }));
  box.querySelectorAll("[data-rg]").forEach((b) => b.addEventListener("click", () => setRange(+b.dataset.rg)));
  box.querySelectorAll("[data-sma]").forEach((c) => c.addEventListener("change", () => { c.checked ? st.indicators.sma.add(+c.dataset.sma) : st.indicators.sma.delete(+c.dataset.sma); drawIndicators(); }));
  box.querySelectorAll("[data-ema]").forEach((c) => c.addEventListener("change", () => { c.checked ? st.indicators.ema.add(+c.dataset.ema) : st.indicators.ema.delete(+c.dataset.ema); drawIndicators(); }));
  box.querySelector("#ch-bb").addEventListener("change", (e) => { st.indicators.bb = e.target.checked; drawIndicators(); });
  box.querySelector('#ch-ind-toggle').addEventListener('click', (e) => {
    const panel = box.querySelector('#ch-ind-panel');
    panel.hidden = !panel.hidden;
    e.currentTarget.setAttribute('aria-expanded', String(!panel.hidden));
  });
  box.querySelector('#ch-study').addEventListener('change', (e) => { st.indicators.oscillator = e.target.value; drawIndicators(); });
  box.querySelector('#ch-donchian').addEventListener('change', (e) => { st.indicators.donchian = e.target.checked; drawIndicators(); });
  box.querySelector("#ch-vol").addEventListener("change", (e) => { st.indicators.vol = e.target.checked; drawIndicators(); });
  await load();
  return { setLevels(l) { levels = l || []; renderLevels(); }, destroy() { loadVersion++; drawings.destroy(); document.removeEventListener("keydown", onEsc); document.body.classList.remove("chart-full-open"); chart.remove(); sc.remove(); } };
}

const HISTORY_COLORS = ["#60a5fa", "#fb923c"];
// The chart library parses hex colors for crosshair markers; use the golden angle for many distinct series.
export function stockChartColor(i) {
  const hue = ((34 + i * 137.508) % 360) / 60;
  const chroma = .546, x = chroma * (1 - Math.abs(hue % 2 - 1));
  const rgb = [[chroma, x, 0], [x, chroma, 0], [0, chroma, x], [0, x, chroma], [x, 0, chroma], [chroma, 0, x]][Math.floor(hue)];
  return `#${rgb.map((v) => Math.round((v + .377) * 255).toString(16).padStart(2, "0")).join("")}`;
}
const historyColor = (entry, i) => entry.color || HISTORY_COLORS[i] || stockChartColor(i);
const dayKey = (time) => typeof time === "string" ? time : time &&
  `${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}`;

/** A historical chart with exact-date readout and browser-local annotations. */
export async function mountHistoryChart(box, onSelect) {
  await ensureLib();
  if (!box.isConnected) return null;
  box.innerHTML = `<div class="inline ph-tools" aria-label="Chart tools">
      <span class="spacer"></span><label class="small"><input type="checkbox" data-grid checked> Grid</label>
      <button type="button" class="secondary small" data-fit>Reset zoom</button>
    </div>
    <div class="small muted drawing-help" role="status"></div><div class="ph-readout"></div>
    <div class="drawing-layout">${drawingToolbar}
      <div class="ph-canvas drawing-canvas" tabindex="0" aria-label="Daily chart. Use arrow keys to inspect dates; Enter opens a snapshot."></div>
    </div>`;
  const canvas = box.querySelector(".ph-canvas"), read = box.querySelector(".ph-readout"), help = box.querySelector(".drawing-help");
  const chart = window.LightweightCharts.createChart(canvas, { autoSize: true,
    layout: { background: { color: "transparent" }, textColor: getComputedStyle(document.body).color },
    grid: { vertLines: { color: "rgba(128,128,128,.13)" }, horzLines: { color: "rgba(128,128,128,.16)" } },
    crosshair: { mode: 0 }, rightPriceScale: { borderVisible: false, minimumWidth: 80 }, timeScale: { borderVisible: false },
  });
  const fit = () => chart.timeScale().fitContent();
  let series = [], configs = [], days = [], selected, keyboardDay, formatter = String;
  const readDate = (day) => {
    if (!day) { read.textContent = "No data for this date range."; return; }
    read.innerHTML = `<b>${esc(day)}${selected === day ? " · Selected" : ""}</b>` + configs.map(({ name, values, estimates, color, format }, i) => {
      const value = values.get(day);
      const count = estimates?.get(day);
      return `<span><i style="background:${historyColor({ color }, i)}"></i>${esc(name)} <strong>${value == null ? "No data" : esc((format || formatter)(value))}</strong>${count ? ` <small class="muted">${count} at cost</small>` : ""}</span>`;
    }).join("");
  };
  const drawings = mountDrawings({ chart, canvas, container: box, status: help,
    idleText: "Choose a drawing tool on the left. Click a date for its snapshot, or drag the chart to pan.",
    onPlotClick(time) { const day = dayKey(time); if (day) { selected = day; readDate(day); onSelect(day); } },
  });
  box.querySelector("[data-fit]").onclick = fit;
  box.querySelector("[data-grid]").onchange = (e) => chart.applyOptions({ grid: {
    vertLines: { visible: e.target.checked }, horzLines: { visible: e.target.checked },
  } });
  chart.subscribeCrosshairMove(({ time }) => readDate(dayKey(time) || selected || days.at(-1)));
  canvas.addEventListener("focus", () => { keyboardDay = selected || days.at(-1); });
  canvas.addEventListener("keydown", (e) => {
    if (drawings.active) return;
    if (e.key === "Enter" && keyboardDay) { selected = keyboardDay; readDate(selected); onSelect(selected); }
    if (!days.length || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    const previous = keyboardDay || selected || days.at(-1);
    const next = Math.max(0, Math.min(days.length - 1, days.indexOf(previous) + (e.key === "ArrowLeft" ? -1 : 1)));
    const day = keyboardDay = days[next];
    const index = configs.findIndex((c) => c.values.has(day));
    if (index !== -1) chart.setCrosshairPosition(configs[index].values.get(day), day, series[index]);
    readDate(day);
  });
  return {
    setData({ entries, format, minMove, drawingKey }) {
      const key = `vmi.portfolio.draw.${document.body.dataset.workspace || "local"}.${drawingKey}`;
      drawings.setData(null, [], key);
      series.forEach((s) => chart.removeSeries(s));
      formatter = format || String;
      chart.applyOptions({
        leftPriceScale: { visible: entries.some((e) => e.priceScaleId === "left"), borderVisible: false },
        rightPriceScale: { visible: entries.some((e) => e.priceScaleId !== "left") },
      });
      configs = entries.map((e) => ({ ...e, values: new Map(e.data.map((p) => [p.time, p.value])) }));
      days = [...new Set(entries.flatMap((e) => e.data.map((p) => p.time)))].sort();
      series = entries.map((e, i) => {
        const s = chart.addLineSeries({ color: historyColor(e, i), lineWidth: e.lineWidth || 2, priceLineVisible: false,
          lastValueVisible: false, priceScaleId: e.priceScaleId || "right",
          priceFormat: { type: "custom", minMove: e.minMove ?? minMove, formatter: e.format || formatter }, pointMarkersVisible: e.data.length === 1, lineStyle: e.lineStyle ?? (i ? 2 : 0) });
        s.setData(e.data);
        return s;
      });
      const main = entries.findIndex((e) => e.data.length);
      drawings.setData(series[main], days, key);
      if (!days.includes(selected)) selected = undefined;
      keyboardDay = selected || days.at(-1);
      readDate(selected || days.at(-1));
      if (days.length) fit();
    },
    selectDay(day) { selected = days.includes(day) ? day : undefined; readDate(selected || days.at(-1)); },
    destroy() { drawings.destroy(); chart.remove(); },
  };
}
