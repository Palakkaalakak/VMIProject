// Market and portfolio charts built on vendored TradingView Lightweight Charts (Apache 2.0).
//
// Adam's set (master document §6.2-6.4): SMA 50 blue, 100 orange, 150 green, 200 red (thick); EMA 20 red, 40 blue (thin).
// Daily charts use the SMAs only; the 20/40 EMAs "come into service" on weekly and monthly candles, so they start ON there
// and OFF on daily. Bollinger bands are NOT from Adam (neither course document mentions them): shown as an owner extra.
import { api } from "./api.js";
import { esc } from "./ui.js";
import { drawingToolbar, mountDrawings } from "./chart_drawings.js";

const LIB = "/static/vendor/lightweight-charts.standalone.production.js";
export const TIMEFRAMES = [["5m", "5m"], ["15m", "15m"], ["1h", "1h"], ["1d", "Daily"], ["1wk", "Weekly"], ["1mo", "Monthly"]];
const RANGES = [["1M", 31], ["3M", 92], ["6M", 183], ["1Y", 365], ["5Y", 1826], ["All", 0]];
const UP = "#26a69a", DOWN = "#f05b69", BLUE = "#60a5fa";
const HISTORY_TYPES = [["line", "Line"], ["step", "Step line"], ["area", "Area"], ["baseline", "Baseline"], ["columns", "Columns"]];
const MARKET_TYPES = [["candles", "Candles"], ["hollow", "Hollow candles"], ["bars", "OHLC bars"], ["heikin", "Heikin Ashi"], ...HISTORY_TYPES];
const typePicker = (types, label = "Chart type") => `<label class="chart-control">${label} <select data-chart-type>${types.map(([id, text]) => `<option value="${id}">${text}</option>`).join("")}</select></label>`;
const rgba = (hex, alpha) => `rgba(${[1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(",")},${alpha})`;

function chartOptions() {
  const css = getComputedStyle(document.body);
  const color = (token) => css.getPropertyValue(token).trim();
  const axis = { borderColor: color("--line"), minimumWidth: 86 };
  const crosshair = { color: "#758197", labelBackgroundColor: "#354258", style: 2 };
  return {
    autoSize: true, layout: { background: { color: color("--bg") }, textColor: "#a4afbf", fontFamily: color("--font"), fontSize: 12, attributionLogo: true },
    grid: { vertLines: { color: "#202832" }, horzLines: { color: "#242d38" } },
    crosshair: { mode: 0, vertLine: crosshair, horzLine: crosshair },
    rightPriceScale: { ...axis, scaleMargins: { top: .12, bottom: .12 } }, leftPriceScale: axis,
    timeScale: { borderColor: axis.borderColor, lockVisibleTimeRangeOnResize: true, rightOffset: 2, minBarSpacing: .2, secondsVisible: false },
  };
}

function bindChartControls(box, chart, onReset) {
  const full = box.querySelector("[data-full]");
  const setFull = (on) => {
    box.classList.toggle("chart-full", on);
    full.setAttribute("aria-pressed", String(on));
    full.textContent = on ? "Exit fullscreen" : "Fullscreen";
    document.body.classList.toggle("chart-full-open", on);
  };
  full.onclick = () => setFull(!box.classList.contains("chart-full"));
  box.querySelector("[data-fit]").onclick = onReset;
  box.querySelector("[data-grid]").onchange = ({ target }) => chart.applyOptions({ grid: {
    vertLines: { visible: target.checked }, horzLines: { visible: target.checked },
  } });
  const onEsc = (e) => { if (e.key === "Escape" && box.classList.contains("chart-full")) setFull(false); };
  document.addEventListener("keydown", onEsc);
  return () => { document.removeEventListener("keydown", onEsc); if (box.classList.contains("chart-full")) setFull(false); };
}

// Views may replace the chart host without calling a route-level destroy (e.g. a new analysis).
function untilRemoved(canvas, cleanup) {
  const observer = new MutationObserver(() => { if (!canvas.isConnected) destroy(); });
  const destroy = () => {
    if (destroyed) return;
    destroyed = true; observer.disconnect(); cleanup();
  };
  let destroyed = false;
  observer.observe(document.body, { childList: true, subtree: true });
  return destroy;
}

function inspectBar(chart, series, time, value) {
  if (!series || !Number.isFinite(value)) return;
  const scale = chart.timeScale(), range = scale.getVisibleLogicalRange();
  const x = scale.timeToCoordinate(time);
  const i = x == null ? null : scale.coordinateToLogical(x);
  if (range && i != null && (i < range.from || i > range.to)) {
    const shift = i < range.from ? i - range.from - 1 : i - range.to + 1;
    scale.setVisibleLogicalRange({ from: range.from + shift, to: range.to + shift });
  }
  chart.setCrosshairPosition(value, time, series);
}

function addValueSeries(chart, type, data, color, options = {}) {
  const base = data.find((p) => Number.isFinite(p.value))?.value ?? 0;
  let series;
  if (type === "area") series = chart.addAreaSeries({ ...options, lineColor: color, topColor: rgba(color, .35), bottomColor: rgba(color, .02) });
  else if (type === "baseline") series = chart.addBaselineSeries({ ...options, baseValue: { type: "price", price: base },
    topLineColor: UP, bottomLineColor: DOWN, topFillColor1: rgba(UP, .32), topFillColor2: rgba(UP, .025),
    bottomFillColor1: rgba(DOWN, .025), bottomFillColor2: rgba(DOWN, .32) });
  else if (type === "columns") series = chart.addHistogramSeries({ ...options, color, base: 0 });
  else series = chart.addLineSeries({ ...options, color, lineType: type === "step" ? 1 : 0 });
  series.setData(data);
  return series;
}

export function heikinAshi(bars) {
  let previous;
  return bars.map(({ time, open, high, low, close }) => {
    const o = previous ? (previous.open + previous.close) / 2 : (open + close) / 2;
    const c = (open + high + low + close) / 4;
    return previous = { time, open: o, high: Math.max(high, o, c), low: Math.min(low, o, c), close: c };
  });
}

export function hollowCandles(bars, background) {
  return bars.map(({ time, open, high, low, close }, i) => {
    const direction = close >= (bars[i - 1]?.close ?? open) ? UP : DOWN;
    return { time, open, high, low, close, color: close > open ? background : direction, borderColor: direction, wickColor: direction };
  });
}

export function normalizeMarketBars(rows, intraday) {
  const unique = new Map();
  for (const b of rows) {
    if (!b || (intraday ? (!Number.isInteger(b.time) || Math.abs(b.time) > 8.64e12) : !isDay(b.time)) ||
        ![b.open, b.high, b.low, b.close].every(Number.isFinite) ||
        b.high < Math.max(b.open, b.close) || b.low > Math.min(b.open, b.close)) continue;
    unique.set(b.time, { ...b, volume: Number.isFinite(b.volume) && b.volume >= 0 ? b.volume : null });
  }
  return [...unique.values()].sort((a, b) => a.time < b.time ? -1 : 1);
}

const isDay = (time) => typeof time === "string" && /^\d{4}-\d{2}-\d{2}$/.test(time);
const dayKey = (time) => typeof time === "string" ? time : time &&
  `${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}`;
const timeKey = (time) => typeof time === "number" ? time : dayKey(time);
const displayTime = (time) => typeof time === "number" ? `${new Date(time * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC` : time;

const SMAS = [[50, "#3b82f6", 3], [100, "#f59e0b", 3], [150, "#22c55e", 3], [200, "#ef4444", 3]];
const EMAS = [[20, "#ef4444", 1], [40, "#3b82f6", 1]];

let loading = null;
function ensureLib() {
  if (window.LightweightCharts) return Promise.resolve();
  loading ||= new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = LIB; s.onload = res; s.onerror = () => {
      s.remove(); loading = null; rej(new Error("Could not load the chart library. Reload to try again."));
    };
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
  if (!box.isConnected) return { destroy() {} };
  const L = window.LightweightCharts;
  const st = { interval, type: "candles", indicators: { sma: new Set([50, 100, 150, 200]), ema: new Set(), bb: true, vol: true, donchian: false, oscillator: "stoch" } };
  const KEY = () => `vmi.chart.draw.${symbol}.${st.interval}`;

  box.classList.add("chart-workspace");
  box.innerHTML = `<div class="chart-bar inline">
      <b class="chart-symbol">${esc(symbol)}</b>
      <span class="seg" id="ch-tf" role="group" aria-label="Bar interval">${TIMEFRAMES.map(([v, l]) => `<button type="button" class="small secondary" data-tf="${v}">${l}</button>`).join("")}</span>
      ${typePicker(MARKET_TYPES)}
      <label class="chart-control">Scale <select id="ch-scale"><option value="linear">Linear</option><option value="log">Log</option></select></label>
      <span class="spacer"></span>
      <button type="button" class="small secondary" id="ch-ind-toggle" aria-controls="ch-ind-panel" aria-expanded="false">Indicators</button>
      <button type="button" class="small secondary" data-full aria-pressed="false">Fullscreen</button></div>
    <div id="ch-ind-panel" class="chart-ind small inline" hidden>
      ${SMAS.map(([n, c]) => `<label><input type="checkbox" data-sma="${n}" ${st.indicators.sma.has(n) ? "checked" : ""}> <b style="color:${c}">SMA ${n}</b></label>`).join(" ")}
      ${EMAS.map(([n, c]) => `<label><input type="checkbox" data-ema="${n}"> <b style="color:${c}">EMA ${n}</b></label>`).join(" ")}
      <label title="Not from Adam (neither course document mentions Bollinger bands): an owner extra. SMA basis, length 20, 2 standard deviations"><input type="checkbox" id="ch-bb" checked> Bollinger (SMA 20, 2σ) <span class="muted">(owner)</span></label>
      <label><input type="checkbox" id="ch-donchian"> Donchian channel (20)</label>
      <label><input type="checkbox" id="ch-vol" checked> Volume</label>
      <label>Lower panel <select id="ch-study"><option value="">None</option>${Object.entries(STUDIES).map(([id, study]) => `<option value="${id}" ${id === 'stoch' ? 'selected' : ''}>${study.name}</option>`).join('')}</select></label>
      <p class="muted chart-ind-note">VMI: daily SMA 50/100/150/200; weekly and monthly EMA 20/40. The other studies are optional chart tools.</p>
    </div>
    <div class="chart-read small" id="ch-read">&nbsp;</div><div class="chart-study-values small" hidden></div>
    <div class="small muted drawing-help" role="status"></div>
    <div class="drawing-layout stock-drawing-layout">${drawingToolbar}
      <div id="ch-canvas" class="drawing-canvas" tabindex="0" aria-label="Price chart. Use arrow keys to inspect bars."></div>
    </div>
    <div class="small chart-study-label" id="ch-stoch-read">&nbsp;</div>
    <div id="ch-stoch-box" class="chart-study-canvas"></div>
    <div class="chart-foot inline">
      <span class="seg" role="group" aria-label="Visible date range">${RANGES.map(([l, d]) => `<button type="button" class="small secondary" data-rg="${d}">${l}</button>`).join("")}</span>
      <button type="button" class="small secondary" data-fit>Reset zoom</button>
      <label class="chart-control"><input type="checkbox" data-grid checked> Grid</label>
      <span class="spacer"></span><span class="small muted" id="ch-src" role="status"></span>
    </div>`;
  const canvas = box.querySelector("#ch-canvas"), read = box.querySelector("#ch-read"), source = box.querySelector("#ch-src");
  const studyStrip = box.querySelector(".chart-study-values");
  const theme = chartOptions();
  const chart = L.createChart(canvas, { ...theme, timeScale: { ...theme.timeScale, timeVisible: false } });
  const volume = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", priceLineVisible: false, lastValueVisible: false });
  chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  const sbox = box.querySelector("#ch-stoch-box");
  const sc = L.createChart(sbox, { ...theme, layout: { ...theme.layout, attributionLogo: false },
    grid: { vertLines: theme.grid.vertLines, horzLines: { visible: false } }, rightPriceScale: { ...theme.rightPriceScale, scaleMargins: { top: .08, bottom: .08 } },
    timeScale: { ...theme.timeScale, visible: false }, handleScale: { axisPressedMouseMove: { price: false } },
  });
  const sizeOptions = { priceLineVisible: false, lastValueVisible: false, priceFormat: { type: 'price', precision: 2, minMove: .01 } };
  const hist = sc.addHistogramSeries(sizeOptions);
  const lines = ['#38bdf8', '#f59e0b'].map((color) => sc.addLineSeries({ ...sizeOptions, color, lineWidth: 2,
    autoscaleInfoProvider: (original) => st.indicators.oscillator === 'macd' ? original() : ({ priceRange: { minValue: 0, maxValue: 100 } }) }));
  const backdrop = sc.addLineSeries({ visible: false }); // same bar indices through indicator warm-up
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
  let bars = [], indices = new Map(), overlays = [], price, levelLines = [], keyboardIndex;
  let displayed = [], phase = "loading", syncingCursor = false, inspecting = false;
  const drawings = mountDrawings({ chart, canvas, container: box, status: box.querySelector(".drawing-help"),
    idleText: "Drag to pan · Scroll or pinch to zoom · Choose a tool to annotate." });

  function paintReadout(i) {
    const b = displayed[i], raw = bars[i], prev = bars[i - 1];
    if (!b || phase !== "ready") return;
    const chg = prev?.close ? (raw.close / prev.close - 1) : null, cls = b.close >= b.open ? "chart-up" : "chart-down";
    const metrics = [["O", b.open], ["H", b.high], ["L", b.low], ["C", b.close]];
    read.innerHTML = `<b>${esc(displayTime(b.time))}</b>${st.type === "heikin" ? '<span class="chart-tag">Heikin Ashi · synthetic</span>' : ""}
      <span class="chart-ohlc ${cls}">${metrics.map(([key, value]) => `<span>${key} <strong>${value.toFixed(2)}</strong></span>`).join("")}</span>
      ${chg == null ? "" : `<span class="${chg >= 0 ? "chart-up" : "chart-down"}" title="Change in actual close from previous bar">${chg >= 0 ? "+" : ""}${(chg * 100).toFixed(2)}%</span>`}
      <span>Vol <strong>${raw.volume == null ? "—" : Math.round(raw.volume).toLocaleString()}</strong></span>`;
    studyRead(i);
    studyStrip.hidden = !overlays.length;
    studyStrip.innerHTML = overlays.map(({ color, title, values }) => `<span><i style="background:${color}"></i>${title} <strong>${values[i]?.toFixed(2) ?? "—"}</strong></span>`).join("");
  }
  function follow(time, fromStudy) {
    if (syncingCursor) return;
    const i = indices.get(timeKey(time));
    paintReadout(i ?? bars.length - 1);
    const target = fromStudy ? chart : sc;
    if (fromStudy || st.indicators.oscillator) {
      const value = fromStudy ? displayed[i]?.close : studyValues[0]?.[i];
      syncingCursor = true;
      try {
        if (i != null && Number.isFinite(value)) target.setCrosshairPosition(value, bars[i].time, fromStudy ? price : lines[0]);
        else target.clearCrosshairPosition();
      } finally { syncingCursor = false; }
    }
  }
  const hover = (fromStudy) => ({ time, sourceEvent }) => {
    if (sourceEvent) inspecting = false;
    if (!inspecting) follow(time, fromStudy);
  };
  chart.subscribeCrosshairMove(hover(false));
  sc.subscribeCrosshairMove(hover(true));
  for (const plot of [canvas, sbox]) plot.addEventListener("pointermove", () => { inspecting = false; }, true);
  canvas.onfocus = () => { keyboardIndex = bars.length - 1; };
  canvas.onkeydown = (e) => {
    if (!bars.length || drawings.active || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    inspecting = true;
    const i = keyboardIndex = e.key === "Home" ? 0 : e.key === "End" ? bars.length - 1 :
      Math.max(0, Math.min(bars.length - 1, (keyboardIndex ?? bars.length - 1) + (e.key === "ArrowLeft" ? -1 : 1)));
    inspectBar(chart, price, bars[i].time, displayed[i].close);
    follow(bars[i].time, false);
  };

  function renderPrice(preserve = false) {
    const range = preserve && chart.timeScale().getVisibleLogicalRange();
    const type = st.type, previous = price;
    const options = { lastValueVisible: true, priceLineVisible: true, priceLineStyle: 1, lineWidth: 2, pointMarkersVisible: bars.length === 1 };
    displayed = type === "heikin" ? heikinAshi(bars) : bars;
    if (["candles", "hollow", "bars", "heikin"].includes(type)) {
      const colors = { upColor: UP, downColor: DOWN };
      price = type === "bars" ? chart.addBarSeries({ ...options, ...colors }) : chart.addCandlestickSeries({
        ...options, ...colors, wickUpColor: UP, wickDownColor: DOWN, borderVisible: type === "hollow",
      });
      price.setData(type === "hollow" ? hollowCandles(bars, theme.layout.background.color) : displayed.map(({ time, open, high, low, close }) => ({ time, open, high, low, close })));
    } else price = addValueSeries(chart, type, bars.map(({ time, close: value, open }) => type === "columns" ?
      { time, value, color: rgba(value >= open ? UP : DOWN, .7) } : { time, value }), BLUE, options);
    drawings.setData(bars.length ? price : null, bars.map((b) => b.time), KEY());
    if (previous) chart.removeSeries(previous);
    levelLines = [];
    renderLevels();
    if (range && bars.length) chart.timeScale().setVisibleLogicalRange(range);
    paintReadout(bars.length - 1);
  }

  function drawIndicators() {
    overlays.forEach(({ series }) => chart.removeSeries(series)); overlays = [];
    const closes = bars.map((b) => b.close);
    const add = (values, color, lineWidth, title) => {
      const series = chart.addLineSeries({ color, lineWidth, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      const data = pairs(bars, values);
      if (!data.length) { chart.removeSeries(series); return; }
      series.setData(data); overlays.push({ series, color, title, values });
    };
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
    if (!study) { paintReadout(bars.length - 1); return; }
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
    if (bars.length) paintReadout(bars.length - 1);
    else studyRead(-1);
  }

  // Tranche levels and studies always refer to actual market prices, not synthetic candles.
  function renderLevels() {
    levelLines.forEach((line) => price.removePriceLine(line)); levelLines = [];
    if (bars.length) levels.forEach((b, i) => {
      if (b?.price > 0) levelLines.push(price.createPriceLine({ price: b.price, color: UP, lineWidth: 1, lineStyle: 1, title: `T${b.tranche ?? i + 1}` }));
    });
  }
  let loadVersion = 0;
  const setRangePressed = (days) => box.querySelectorAll("[data-rg]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.rg === days)));
  function showBars(next) {
    inspecting = false;
    studyStrip.hidden = true;
    bars = next; indices = new Map(bars.map((b, i) => [b.time, i])); keyboardIndex = bars.length - 1;
    chart.applyOptions({ timeScale: { timeVisible: typeof bars[0]?.time === "number" } });
    volume.setData(bars.map(({ time, open, close, volume: value }) => value == null ? { time } : { time, value, color: rgba(close >= open ? UP : DOWN, .3) }));
    renderPrice(); drawIndicators();
  }
  async function load() {
    const version = ++loadVersion, interval = st.interval;
    phase = "loading";
    box.querySelectorAll("[data-tf]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tf === interval)));
    setRangePressed(null);
    source.textContent = "Loading price history…";
    read.textContent = "Loading bars…";
    showBars([]);
    let res;
    try { res = await api.bars(symbol, interval); } catch (e) {
      if (version === loadVersion && box.isConnected) {
        source.textContent = "Price history unavailable";
        read.textContent = `Could not load bars: ${e.message}. Select an interval to retry.`;
      }
      return;
    }
    if (version !== loadVersion || !box.isConnected) return;
    const intraday = interval !== "1d" && interval !== "1wk" && interval !== "1mo";
    const next = normalizeMarketBars(Array.isArray(res?.bars) ? res.bars : [], intraday);
    phase = next.length ? "ready" : "empty";
    source.textContent = `${res?.source || "Unknown source"} · ${next.length.toLocaleString()} bars${intraday ? " · UTC" : ""}`;
    if (!next.length) read.textContent = "No valid price bars for this interval.";
    st.indicators.ema = new Set(interval === "1wk" || interval === "1mo" ? [20, 40] : []);
    box.querySelectorAll("[data-ema]").forEach((c) => { c.checked = st.indicators.ema.has(+c.dataset.ema); });
    showBars(next);
    setRange(intraday ? 0 : 365);
  }
  function setRange(days) {
    if (!bars.length) return;
    const scale = chart.timeScale();
    chart.priceScale("right").applyOptions({ autoScale: true });
    if (!days || bars.length === 1) scale.fitContent();
    else {
      const last = bars.at(-1).time;
      const from = typeof last === "number" ? last - days * 86400 : new Date(Date.parse(last) - days * 864e5).toISOString().slice(0, 10);
      const start = bars.findIndex((b) => b.time >= from);
      scale.setVisibleLogicalRange({ from: Math.min(start, bars.length - 2) - .5, to: bars.length + 1 });
    }
    setRangePressed(days);
    inspecting = false;
    paintReadout(bars.length - 1);
  }

  const unbind = bindChartControls(box, chart, () => setRange(0));
  for (const plot of [canvas, sbox]) {
    plot.addEventListener("pointerdown", () => setRangePressed(null));
    plot.addEventListener("wheel", () => setRangePressed(null), { passive: true });
  }
  box.querySelector("[data-chart-type]").onchange = ({ target }) => { st.type = target.value; renderPrice(true); };
  box.querySelector("#ch-scale").onchange = ({ target }) => chart.priceScale("right").applyOptions({ mode: target.value === "log" ? L.PriceScaleMode.Logarithmic : L.PriceScaleMode.Normal, autoScale: true });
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
  const grid = box.querySelector("[data-grid]");
  grid.addEventListener("change", () => sc.applyOptions({ grid: { vertLines: { visible: grid.checked } } }));
  load();
  const destroy = untilRemoved(canvas, () => { loadVersion++; drawings.destroy(); unbind(); chart.remove(); sc.remove(); });
  return { setLevels(l) { if (canvas.isConnected) { levels = l || []; renderLevels(); } }, destroy };
}

const HISTORY_COLORS = [BLUE, "#fb923c"];
// The chart library parses hex colors for crosshair markers; use the golden angle for many distinct series.
export function stockChartColor(i) {
  const hue = ((34 + i * 137.508) % 360) / 60;
  const chroma = .546, x = chroma * (1 - Math.abs(hue % 2 - 1));
  const rgb = [[chroma, x, 0], [x, chroma, 0], [0, chroma, x], [0, x, chroma], [x, 0, chroma], [chroma, 0, x]][Math.floor(hue)];
  return `#${rgb.map((v) => Math.round((v + .377) * 255).toString(16).padStart(2, "0")).join("")}`;
}
const historyColor = (entry, i) => entry.color || HISTORY_COLORS[i] || stockChartColor(i);
/** A historical chart with exact-date readout and browser-local annotations. */
export async function mountHistoryChart(box, onSelect, { initialType = "line", title = "Daily history" } = {}) {
  await ensureLib();
  if (!box.isConnected) return null;
  box.classList.add("chart-workspace");
  box.innerHTML = `<div class="inline chart-bar ph-tools" aria-label="Chart tools">
      <b class="chart-symbol">${esc(title)}</b>${typePicker(HISTORY_TYPES, "Primary series")}
      <span class="spacer"></span><label class="chart-control"><input type="checkbox" data-grid checked> Grid</label>
      <button type="button" class="secondary small" data-fit>Reset zoom</button>
      <button type="button" class="secondary small" data-full aria-pressed="false">Fullscreen</button>
    </div>
    <div class="ph-readout"></div><div class="small muted drawing-help" role="status"></div>
    <div class="drawing-layout history-drawing-layout">${drawingToolbar}
      <div class="ph-canvas drawing-canvas" tabindex="0" aria-label="Daily chart. Use arrow keys to inspect dates.${onSelect ? ' Enter opens a snapshot.' : ''}"></div>
    </div>
    <div class="chart-foot inline"><span class="small muted" data-history-meta></span></div>`;
  const canvas = box.querySelector(".ph-canvas"), read = box.querySelector(".ph-readout"), help = box.querySelector(".drawing-help");
  const meta = box.querySelector("[data-history-meta]"), picker = box.querySelector("[data-chart-type]");
  picker.value = initialType;
  const chart = window.LightweightCharts.createChart(canvas, chartOptions());
  const fit = () => {
    chart.priceScale("left").applyOptions({ autoScale: true });
    chart.priceScale("right").applyOptions({ autoScale: true });
    chart.timeScale().fitContent();
  };
  const unbind = bindChartControls(box, chart, fit);
  let series = [], configs = [], days = [], selected, keyboardDay, formatter = String, key, main, events = [];
  const readDate = (day) => {
    if (!day) { read.textContent = "No data for this date range."; return; }
    read.innerHTML = `<b>${esc(day)}${selected === day ? " · Selected" : ""}</b>` + configs.map(({ name, values, estimates, color, format }, i) => {
      const value = values.get(day);
      const count = estimates?.get(day);
      const baseline = i === main && picker.value === "baseline" && value != null;
      const swatch = baseline ? (value >= configs[i].data[0].value ? UP : DOWN) : historyColor({ color }, i);
      return `<span><i style="background:${swatch}"></i>${esc(name)} <strong>${value == null ? "No data" : esc((format || formatter)(value))}</strong>${count ? ` <small class="muted">${count} at cost</small>` : ""}</span>`;
    }).join("") + events.filter((event) => event.time === day).map((event) => `<span class="chart-down">${esc(event.text)}</span>`).join("");
  };
  const choose = (day) => { selected = keyboardDay = day; readDate(day); onSelect?.(day); };
  const drawings = mountDrawings({ chart, canvas, container: box, status: help,
    idleText: `Drag to pan · Scroll or pinch to zoom · ${onSelect ? "Click a date to open its snapshot." : "Choose a tool to annotate."}`,
    onPlotClick(time) { const day = dayKey(time); if (day && onSelect) choose(day); },
  });
  chart.subscribeCrosshairMove(({ time }) => readDate(dayKey(time) || selected || days.at(-1)));
  canvas.addEventListener("focus", () => { keyboardDay = selected || days.at(-1); });
  canvas.addEventListener("keydown", (e) => {
    if (drawings.active) return;
    if (e.key === "Enter" && keyboardDay && onSelect) { e.preventDefault(); choose(keyboardDay); }
    if (!days.length || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const previous = keyboardDay || selected || days.at(-1);
    const next = e.key === "Home" ? 0 : e.key === "End" ? days.length - 1 :
      Math.max(0, Math.min(days.length - 1, days.indexOf(previous) + (e.key === "ArrowLeft" ? -1 : 1)));
    const day = keyboardDay = days[next];
    const index = configs.findIndex((c) => c.values.has(day));
    if (index !== -1) inspectBar(chart, series[index], day, configs[index].values.get(day));
    readDate(day);
  });
  function renderSeries(preserve = false) {
    const range = preserve && chart.timeScale().getVisibleLogicalRange();
    drawings.setData(null, [], key);
    series.forEach((s) => chart.removeSeries(s));
    main = configs.findIndex((e) => e.data.length);
    const left = configs.some((e) => e.data.length && e.priceScaleId === "left");
    const right = configs.some((e) => e.data.length && e.priceScaleId !== "left");
    chart.applyOptions({ leftPriceScale: { visible: left }, rightPriceScale: { visible: right },
      crosshair: { horzLine: { labelVisible: !(left && right) } },
    });
    series = configs.map((e, i) => addValueSeries(chart, i === main ? picker.value : "line", e.data, historyColor(e, i), {
      lineWidth: e.lineWidth || 2, priceLineVisible: false, lastValueVisible: i === main, priceScaleId: e.priceScaleId || "right",
      priceFormat: { type: "custom", minMove: e.minMove, formatter: e.format || formatter },
      pointMarkersVisible: e.data.length === 1, lineStyle: e.lineStyle ?? (i ? 2 : 0),
    }));
    const markedDates = configs[main]?.values;
    series[main]?.setMarkers(events.filter((event) => markedDates.has(event.time)).map((event) => ({ ...event })));
    drawings.setData(series[main], days, key);
    readDate(selected || keyboardDay || days.at(-1));
    const base = configs[main]?.data[0];
    meta.textContent = !days.length ? "No recorded points" : `${days.length.toLocaleString()} dates · ${days[0]} → ${days.at(-1)}` +
      (picker.value === "baseline" && base ? ` · Baseline ${(configs[main].format || formatter)(base.value)} on ${base.time}` : "");
    if (range && days.length) chart.timeScale().setVisibleLogicalRange(range);
    else if (days.length) fit();
    if (preserve && keyboardDay) {
      const index = configs.findIndex((c) => c.values.has(keyboardDay));
      if (index >= 0) chart.setCrosshairPosition(configs[index].values.get(keyboardDay), keyboardDay, series[index]);
    }
  }
  picker.onchange = () => renderSeries(true);
  const destroy = untilRemoved(canvas, () => { drawings.destroy(); unbind(); chart.remove(); });
  return {
    setData({ entries, format, minMove, drawingKey, markers = [] }) {
      events = [...markers].sort((a, b) => a.time.localeCompare(b.time));
      key = `vmi.portfolio.draw.${document.body.dataset.workspace || "local"}.${drawingKey}`;
      formatter = format || String;
      configs = entries.map((e) => {
        const values = new Map(e.data.filter((p) => Number.isFinite(p.value) && isDay(p.time)).map((p) => [p.time, p.value]));
        const data = [...values.keys()].sort().map((time) => ({ time, value: values.get(time) }));
        return { ...e, minMove: e.minMove ?? minMove ?? .01, data, values };
      });
      days = [...new Set(configs.flatMap((e) => e.data.map((p) => p.time)))].sort();
      if (!days.includes(selected)) selected = undefined;
      keyboardDay = selected || days.at(-1);
      renderSeries();
    },
    selectDay(day) { selected = days.includes(day) ? day : undefined; keyboardDay = selected || days.at(-1); readDate(keyboardDay); },
    destroy,
  };
}
