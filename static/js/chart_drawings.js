// Interactive drawings for Lightweight Charts. Draw as a pane primitive, not as price data:
// annotations must not add time slots, move the price scale, or require unique candle dates.
const ICONS = {
  cursor: '<path d="M5 3l13 9-6 1-2 6z"/>',
  trend: '<path d="M6.5 15.5l11-9"/><circle cx="5" cy="17" r="2"/><circle cx="19" cy="5" r="2"/>',
  level: '<path d="M3 12h7m4 0h7"/><circle cx="12" cy="12" r="2"/>',
  ray: '<path d="M4 18l15-13m-6 0h6v6"/>',
  vertical: '<path d="M12 3v18m-4-9h8"/>',
  box: '<path d="M5 5h14v14H5zM5 12h14"/><circle cx="5" cy="5" r="2" fill="currentColor"/><circle cx="19" cy="19" r="2" fill="currentColor"/>',
  fib: '<path d="M4 4h16M4 9h12M4 14h16M4 20h12"/>',
  measure: '<path d="M4 17L17 4l4 4L8 21zM8 13l2 2m2-6l2 2m2-6l2 2"/>',
  undo: '<path d="M9 5l-5 5 5 5m-5-5h10a5 5 0 010 10h-3"/>',
  redo: '<path d="M15 5l5 5-5 5m5-5H10a5 5 0 000 10h3"/>',
  delete: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5"/>',
  clear: '<path d="M4 6h12M4 12h8M4 18h5m6-4l5 6m0-6l-5 6"/>',
};
const TOOLS = {
  cursor: ['Select / pan', 'Esc', 'Select'], trend: ['Trend line', 'Alt+T', 'Trend'],
  level: ['Horizontal line', 'Alt+H', 'Horizontal'], ray: ['Trend ray', '', 'Ray'], vertical: ['Vertical line', '', 'Vertical'],
  box: ['Rectangle', '', 'Rectangle'], fib: ['Fibonacci retracement', '', 'Fibonacci'], measure: ['Price & bar range', '', 'Measure'],
};
const TWO_POINTS = new Set(['trend', 'ray', 'box', 'fib', 'measure']);
const ACTIONS = { undo: ['Undo', 'Ctrl/⌘+Z'], redo: ['Redo', 'Ctrl/⌘+Shift+Z'], delete: ['Delete selected', 'Delete', 'Delete'], clear: ['Clear drawings', 'Undo available', 'Clear'] };
const STEPS = {
  trend: ['Click the start of the trend line.', 'Click the end to finish the line.'],
  ray: ['Click where the ray should start.', 'Click a second point to set the direction.'],
  box: ['Highlight a price and time zone: click one corner or drag across the chart.', 'Click the opposite corner to finish the rectangle.'],
  fib: ['Click the start of the price swing.', 'Click the end of the swing to plot retracement levels.'],
  measure: ['Click the point to measure from.', 'Click a second point to measure the price change and bars.'],
  level: ['Click the chart at the price you want to mark.'],
  vertical: ['Click the date or bar you want to mark.'],
};
const group = (label, ids, actions = false) => `<div role="group" aria-label="${label}">${ids.map((id) => {
  const [name, shortcut, short = name] = (actions ? ACTIONS : TOOLS)[id];
  return `<button type="button" class="small secondary" data-draw="${id}" aria-label="${name}" title="${name}${shortcut ? ` (${shortcut})` : ''}"${actions ? '' : ' aria-pressed="false"'}><svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${ICONS[id]}</svg><span aria-hidden="true">${short}</span></button>`;
}).join('')}</div>`;
export const drawingToolbar = `<div class="drawing-rail" role="group" aria-label="Drawing tools">
  ${group('Pointer', ['cursor'])}${group('Lines', ['trend', 'level', 'ray', 'vertical'])}
  ${group('Shapes and measurements', ['box', 'fib', 'measure'])}${group('Drawing history', Object.keys(ACTIONS), true)}</div>`;

const stamp = (time) => typeof time === 'number' ? time : typeof time === 'string' ? Date.parse(time) / 1000 : NaN;
const validPoint = (p) => p && Number.isFinite(stamp(p.time)) && Number.isFinite(p.price);
function readStored(key) {
  try {
    const data = JSON.parse(localStorage.getItem(key));
    if (!Array.isArray(data)) return [];
    return data.flatMap((d) => {
      if (d?.kind === 'hline' || d?.kind === 'level') {
        const price = d.price ?? d.value;
        return Number.isFinite(price) ? [{ kind: 'level', price }] : [];
      }
      if (!TWO_POINTS.has(d?.kind) && d?.kind !== 'vertical') return [];
      const point = (p) => ({ time: p?.time ?? p?.day, price: p?.price ?? p?.value, offset: Number.isFinite(p?.offset) ? p.offset : 0 });
      const a = point(d.a), b = point(d.b);
      if (d.kind === 'vertical') return validPoint(a) ? [{ kind: d.kind, a }] : [];
      return validPoint(a) && validPoint(b) ? [{ kind: d.kind, a, b }] : [];
    });
  } catch { return []; }
}

const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
function segmentDistance(p, a, b) {
  const dx = b.x - a.x, dy = b.y - a.y;
  const t = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / (dx * dx + dy * dy || 1)));
  return distance(p, { x: a.x + t * dx, y: a.y + t * dy });
}

export function mountDrawings({ chart, canvas, container, status, onPlotClick, idleText }) {
  const buttons = Object.fromEntries([...container.querySelectorAll('[data-draw]')].map((b) => [b.dataset.draw, b]));
  const scope = new AbortController();
  const on = (node, event, handler, capture = false) => node.addEventListener(event, handler, { capture, signal: scope.signal });
  const scale = chart.timeScale();
  let series, times = [], indices, stamps, key, requestUpdate;
  let drawings = [], undo = [], redo = [], tool = 'cursor', pending, preview, selected = -1, hover, gesture, touchingDrawing;

  function logical(p) {
    const exact = indices.get(p.time);
    if (exact != null) return exact + (p.offset || 0);
    if (times.length < 2) return null;
    // Portfolio ranges may omit stored dates. Project against adjacent timestamps without inserting new time slots.
    const value = stamp(p.time);
    let lo = 0, hi = stamps.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (stamps[mid] < value) lo = mid + 1; else hi = mid;
    }
    const i = Math.max(0, Math.min(stamps.length - 2, lo - 1));
    return i + (value - stamps[i]) / (stamps[i + 1] - stamps[i]) + (p.offset || 0);
  }
  function anchor({ x, y }) {
    const price = series?.coordinateToPrice(y);
    const bar = scale.coordinateToLogical(x);
    const spacing = scale.options().barSpacing;
    if (!Number.isFinite(price) || !Number.isFinite(bar) || !spacing || !times.length) return null;
    const index = Math.max(0, Math.min(times.length - 1, bar));
    // Keep the sub-bar offset so two points on one candle (or in the chart margin) work.
    return { time: times[index], price, offset: (x - scale.logicalToCoordinate(index)) / spacing };
  }
  function screen(p) {
    const i = logical(p), y = series.priceToCoordinate(p.price);
    // Lightweight Charts 4.2 only accepts integer logical indices here.
    const bar = Math.round(i);
    const x = i == null ? null : scale.logicalToCoordinate(bar) + (i - bar) * scale.options().barSpacing;
    return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null;
  }
  function geometry(d, width, height) {
    const line = (a, b) => ({ segments: [[a, b]], handles: [] });
    if (d.kind === 'level') {
      const y = series.priceToCoordinate(d.price);
      return Number.isFinite(y) ? line({ x: 0, y }, { x: width, y }) : null;
    }
    const a = screen(d.a);
    if (!a) return null;
    if (d.kind === 'vertical') return line({ x: a.x, y: 0 }, { x: a.x, y: height });
    const b = screen(d.b);
    if (!b) return null;
    const g = { ...line(a, b), handles: [a, b], labels: [] };
    if (d.kind === 'ray') {
      const dx = b.x - a.x, dy = b.y - a.y;
      const tx = dx ? ((dx > 0 ? width : 0) - a.x) / dx : Infinity;
      const ty = dy ? ((dy > 0 ? height : 0) - a.y) / dy : Infinity;
      const t = Math.max(1, Math.min(tx, ty));
      if (Number.isFinite(t)) g.segments = [[a, { x: a.x + t * dx, y: a.y + t * dy }]];
    } else if (d.kind === 'box' || d.kind === 'measure') {
      const c = { x: b.x, y: a.y }, e = { x: a.x, y: b.y };
      g.segments = [[a, c], [c, b], [b, e], [e, a]];
      g.zone = [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(b.x - a.x), Math.abs(b.y - a.y)];
      if (d.kind === 'box') {
        g.handles = [a, b, c, e];
        g.midline = (a.y + b.y) / 2;
      }
      if (d.kind === 'measure') {
        const delta = d.b.price - d.a.price;
        const pct = d.a.price ? ` (${(delta / Math.abs(d.a.price) * 100).toFixed(2)}%)` : '';
        g.labels.push([`${delta >= 0 ? '+' : ''}${series.priceFormatter().format(delta)}${pct} · ${Math.round(Math.abs(logical(d.b) - logical(d.a)))} bars`, g.zone[0], g.zone[1]]);
      }
    } else if (d.kind === 'fib') {
      const left = Math.min(a.x, b.x), right = Math.max(a.x, b.x);
      g.segments = [0, .236, .382, .5, .618, .786, 1].flatMap((r) => {
        const y = series.priceToCoordinate(d.b.price + r * (d.a.price - d.b.price));
        if (!Number.isFinite(y)) return [];
        g.labels.push([`${+(100 * r).toFixed(1)}%`, left, y]);
        return [[{ x: left, y }, { x: right, y }]];
      });
    }
    return g;
  }
  const renderer = { draw(target) {
    target.useMediaCoordinateSpace(({ context: ctx, mediaSize: { width, height } }) => {
      function paint(d, active, draft, highlight) {
        const g = geometry(d, width, height);
        if (!g) return;
        const color = d.kind === 'box' ? '#c084fc' : active || highlight ? '#60a5fa' : '#eab308';
        if (g.zone) { ctx.fillStyle = `${color}22`; ctx.fillRect(...g.zone); }
        ctx.strokeStyle = ctx.fillStyle = color;
        ctx.lineWidth = active || highlight ? 2.5 : 2;
        ctx.setLineDash(draft || ['level', 'vertical'].includes(d.kind) ? [6, 4] : []);
        ctx.beginPath();
        for (const [a, b] of g.segments) { ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); }
        ctx.stroke(); ctx.setLineDash([]);
        if (g.midline != null) {
          ctx.save(); ctx.globalAlpha = .6; ctx.lineWidth = 1; ctx.setLineDash([4, 4]);
          ctx.beginPath(); ctx.moveTo(g.zone[0], g.midline); ctx.lineTo(g.zone[0] + g.zone[2], g.midline); ctx.stroke(); ctx.restore();
        }
        for (const p of active ? g.handles : draft ? g.handles.slice(0, 1) : []) {
          ctx.beginPath(); ctx.arc(p.x, p.y, active ? 5 : 4, 0, 2 * Math.PI);
          ctx.save(); ctx.fillStyle = '#131722'; ctx.fill(); ctx.lineWidth = 2; ctx.stroke(); ctx.restore();
        }
        function label(text, x, y) {
          if (y < 0 || y >= height) return;
          ctx.font = '12px system-ui, sans-serif'; ctx.textBaseline = 'middle';
          const w = ctx.measureText(text).width + 12;
          x = Math.max(0, Math.min(width - w, x));
          ctx.fillStyle = color; ctx.fillRect(x, y - 9, w, 18);
          ctx.fillStyle = '#111827'; ctx.fillText(text, x + 6, y);
        }
        if (d.kind === 'level') label(series.priceFormatter().format(d.price), width, g.segments[0][0].y);
        for (const args of g.labels || []) label(...args);
      }
      ctx.save();
      for (let i = 0; i < drawings.length; i++) {
        paint(gesture?.index === i && gesture.draft ? gesture.draft : drawings[i], i === selected, false, i === hover?.index);
      }
      if (TWO_POINTS.has(tool) && pending) paint({ kind: tool, a: pending, b: preview || pending }, false, true, false);
      if (tool === 'level' && preview) paint({ kind: 'level', price: preview.price }, false, true, false);
      if (tool === 'vertical' && preview) paint({ kind: 'vertical', a: preview }, false, true, false);
      ctx.restore();
    });
  } };
  const view = { zOrder: () => 'top', renderer: () => renderer };
  const primitive = { attached: (info) => { requestUpdate = info.requestUpdate; }, detached: () => { requestUpdate = null; }, paneViews: () => [view] };

  function update() {
    for (const mode of Object.keys(TOOLS)) {
      if (!buttons[mode]) continue;
      buttons[mode].disabled = !series || !times.length;
      buttons[mode].setAttribute('aria-pressed', String(tool === mode));
    }
    buttons.undo.disabled = !undo.length;
    buttons.redo.disabled = !redo.length;
    buttons.delete.disabled = selected < 0;
    buttons.clear.disabled = !drawings.length;
    const selectedKind = drawings[selected]?.kind;
    const message = !series || !times.length ? 'Drawing tools are available when chart data is loaded.'
      : tool !== 'cursor' ? `${TOOLS[tool][0]} · ${STEPS[tool][pending ? 1 : 0]} Esc cancels.`
        : selectedKind === 'box' ? 'Rectangle · Drag an edge to move it or any corner to resize. Delete removes it.'
          : selectedKind ? `${TOOLS[selectedKind][0]} · Drag to move.${TWO_POINTS.has(selectedKind) ? ' Drag a handle to reshape.' : ''} Delete removes it.` : idleText;
    if (status.textContent !== message) status.textContent = message;
    canvas.dataset.drawingCursor = gesture?.index != null && gesture.moved ? 'grabbing' : tool !== 'cursor' ? 'crosshair' : hover?.part ? 'grab' : '';
    canvas.classList.toggle('drawing-touch', tool !== 'cursor' || selected >= 0);
    requestUpdate?.();
  }
  function persist() {
    try { if (key) localStorage.setItem(key, JSON.stringify(drawings)); } catch { /* storage unavailable */ }
  }
  function change(next, selection = -1) {
    undo.push(drawings);
    if (undo.length > 100) undo.shift();
    redo = []; drawings = next; selected = selection;
    persist(); update();
  }
  function resetGesture() {
    const id = gesture?.id;
    gesture = null;
    if (id != null && canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
  }
  function setTool(next) {
    resetGesture(); tool = next; pending = preview = hover = null; selected = -1; update();
  }
  function action(id) {
    if (Object.hasOwn(TOOLS, id)) { setTool(id === tool ? 'cursor' : id); return; }
    const index = selected;
    setTool('cursor');
    if (id === 'delete' && index >= 0) change(drawings.filter((_, i) => i !== index));
    if (id === 'clear' && drawings.length) change([]);
    if (id === 'undo' || id === 'redo') {
      const [from, to] = id === 'undo' ? [undo, redo] : [redo, undo];
      if (!from.length) return;
      to.push(drawings); drawings = from.pop(); persist(); update();
    }
  }
  for (const [id, button] of Object.entries(buttons)) on(button, 'click', () => { action(id); canvas.focus({ preventScroll: true }); });

  function plotPoint(e) {
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left - chart.priceScale('left').width(), y = e.clientY - rect.top;
    const width = scale.width(), height = rect.height - scale.height();
    return { x, y, width, height, inside: x >= 0 && x < width && y >= 0 && y < height };
  }
  function hit(p, touch) {
    const tolerance = touch ? 14 : 7;
    const active = selected < 0 ? null : geometry(drawings[selected], p.width, p.height);
    for (const [i, point] of (active?.handles || []).entries()) {
      if (distance(p, point) <= tolerance) return { index: selected, part: ['a', 'b', 'ab', 'ba'][i] };
    }
    for (let i = drawings.length - 1; i >= 0; i--) {
      const shape = geometry(drawings[i], p.width, p.height);
      if (shape?.segments.some((line) => segmentDistance(p, ...line) <= tolerance)) return { index: i, part: 'line' };
    }
    return null;
  }
  on(canvas, 'pointerdown', (e) => {
    if (e.button !== 0 || !e.isPrimary || !series || !times.length) return;
    const p = plotPoint(e);
    if (!p.inside) return;
    const target = tool === 'cursor' ? hit(p, e.pointerType === 'touch') : null;
    const owned = tool !== 'cursor' || !!target;
    gesture = { id: e.pointerId, start: p, ...target };
    if (owned) {
      e.preventDefault(); // no compatibility mouse drag on the underlying chart
      canvas.focus({ preventScroll: true });
      canvas.setPointerCapture(e.pointerId);
      if (e.pointerType === 'touch') touchingDrawing = true;
    }
    if (target) selected = target.index;
    update();
  }, true);
  // Lightweight Charts also listens to native TouchEvents, independently of PointerEvents.
  for (const type of ['touchstart', 'touchmove', 'touchend', 'touchcancel']) on(canvas, type, (e) => {
    if (!touchingDrawing) return;
    e.stopPropagation();
    if (!e.touches.length) touchingDrawing = false;
  }, true);
  on(canvas, 'pointermove', (e) => {
    if (!e.isPrimary || !series || !times.length) return;
    const p = plotPoint(e);
    if (gesture?.id === e.pointerId) {
      if (tool === 'box' && !pending && distance(p, gesture.start) > 7) pending = anchor(gesture.start);
      if (distance(p, gesture.start) > (e.pointerType === 'touch' ? 7 : 3)) gesture.moved = true;
      if (gesture.index != null && gesture.moved) {
        const d = drawings[gesture.index];
        const dx = p.x - gesture.start.x, dy = p.y - gesture.start.y;
        if (d.kind === 'level') {
          const y = series.priceToCoordinate(d.price);
          const price = y == null ? null : series.coordinateToPrice(y + dy);
          if (Number.isFinite(price)) gesture.draft = { ...d, price };
        } else {
          const shift = (point) => { const s = screen(point); return s && anchor({ x: s.x + dx, y: s.y + dy }); };
          if (d.kind === 'vertical') {
            const a = shift(d.a);
            if (a) gesture.draft = { ...d, a };
          } else if (d.kind === 'box' && ['ab', 'ba'].includes(gesture.part)) {
            const a = screen(d.a), b = screen(d.b);
            if (a && b) {
              const ab = gesture.part === 'ab';
              const nextA = anchor({ x: a.x + (ab ? 0 : dx), y: a.y + (ab ? dy : 0) });
              const nextB = anchor({ x: b.x + (ab ? dx : 0), y: b.y + (ab ? 0 : dy) });
              if (nextA && nextB) gesture.draft = { ...d, a: nextA, b: nextB };
            }
          } else {
            const a = gesture.part === 'b' ? d.a : shift(d.a), b = gesture.part === 'a' ? d.b : shift(d.b);
            if (a && b) gesture.draft = { ...d, a, b };
          }
        }
      }
    }
    const previousHover = hover;
    preview = p.inside && tool !== 'cursor' ? anchor(p) : null;
    hover = p.inside && tool === 'cursor' ? hit(p, e.pointerType === 'touch') : null;
    if (tool !== 'cursor' || gesture?.draft || previousHover?.index !== hover?.index) update();
  }, true);
  on(canvas, 'pointerup', (e) => {
    if (gesture?.id !== e.pointerId) return;
    const { index, draft, moved, start } = gesture;
    const p = plotPoint(e);
    resetGesture();
    if (draft) { change(drawings.map((d, i) => i === index ? draft : d), index); return; }
    if (tool === 'box' && moved && pending && p.inside) {
      const end = anchor(p);
      if (end && distance(screen(pending) || p, p) >= 7) {
        const d = { kind: 'box', a: pending, b: end };
        setTool('cursor'); change([...drawings, d], drawings.length); return;
      }
    }
    if (index != null || moved || !p.inside || distance(p, start) > 7) { update(); return; }
    if (tool === 'cursor') {
      if (selected >= 0) { selected = -1; update(); }
      else onPlotClick?.(scale.coordinateToTime(p.x));
      return;
    }
    const point = anchor(p);
    if (!point) return;
    if (TWO_POINTS.has(tool) && !pending) { pending = preview = point; update(); return; }
    if (TWO_POINTS.has(tool) && distance(screen(pending) || p, p) < 2) return;
    const line = TWO_POINTS.has(tool) ? { kind: tool, a: pending, b: point }
      : tool === 'vertical' ? { kind: tool, a: point } : { kind: tool, price: point.price };
    setTool('cursor'); change([...drawings, line], drawings.length);
  }, true);
  for (const type of ['pointercancel', 'lostpointercapture']) on(canvas, type, (e) => {
    if (gesture?.id === e.pointerId) { resetGesture(); pending = preview = hover = null; update(); }
  });
  on(canvas, 'pointerleave', () => { hover = preview = null; if (gesture && !canvas.hasPointerCapture(gesture.id)) gesture = null; update(); });
  on(container, 'keydown', (e) => {
    if (e.target !== canvas && !Object.values(buttons).includes(e.target)) return;
    const k = e.key.toLowerCase();
    let id;
    if (k === 'escape' && (tool !== 'cursor' || selected >= 0)) id = 'cursor';
    if (e.altKey && !e.ctrlKey && !e.metaKey && k === 't') id = 'trend';
    if (e.altKey && !e.ctrlKey && !e.metaKey && k === 'h') id = 'level';
    if ((k === 'delete' || k === 'backspace') && selected >= 0) id = 'delete';
    if ((e.ctrlKey || e.metaKey) && k === 'z') id = e.shiftKey ? 'redo' : 'undo';
    if ((e.ctrlKey || e.metaKey) && k === 'y') id = 'redo';
    if (!id || buttons[id].disabled) return;
    e.preventDefault(); e.stopPropagation(); action(id); canvas.focus({ preventScroll: true });
  }, true);
  update();
  return {
    get active() { return tool !== 'cursor' || selected >= 0; },
    setData(next, nextTimes, nextKey) {
      if (series !== next) { series?.detachPrimitive(primitive); series = next; series?.attachPrimitive(primitive); }
      times = nextTimes; indices = new Map(times.map((t, i) => [t, i])); stamps = times.map(stamp);
      if (key !== nextKey) { key = nextKey; drawings = key ? readStored(key) : []; undo = []; redo = []; }
      setTool('cursor');
    },
    destroy() { scope.abort(); resetGesture(); series?.detachPrimitive(primitive); },
  };
}
