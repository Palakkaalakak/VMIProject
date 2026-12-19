import assert from 'node:assert/strict';
import { mountDrawings } from '../../static/js/chart_drawings.js';

const node = () => Object.assign(new EventTarget(), { dataset: {}, setAttribute() {} });
const buttons = ['cursor', 'trend', 'level', 'ray', 'vertical', 'box', 'fib', 'measure', 'undo', 'redo', 'delete', 'clear'].map((draw) => Object.assign(node(), { dataset: { draw } }));
const button = (id) => buttons.find((b) => b.dataset.draw === id);
const clickTool = (id) => button(id).dispatchEvent(new Event('click'));
const container = Object.assign(node(), { querySelectorAll: () => buttons });
let capture;
const canvas = Object.assign(node(), {
  classList: { toggle() {} }, focus() {}, getBoundingClientRect: () => ({ left: 10, top: 20, height: 200 }),
  setPointerCapture(id) { capture = id; }, hasPointerCapture: (id) => capture === id, releasePointerCapture() { capture = null; },
});
function pointer(type, x, y) {
  canvas.dispatchEvent(Object.assign(new Event(`pointer${type}`, { cancelable: true }), {
    clientX: x + 10 + 50, clientY: y + 20, button: 0, isPrimary: true, pointerId: 1, pointerType: 'mouse',
  }));
}
const click = (x, y) => { pointer('down', x, y); pointer('up', x, y); };
const times = ['2026-11-27', '2026-11-30'];
const scale = {
  width: () => 200, height: () => 20, options: () => ({ barSpacing: 10 }),
  coordinateToLogical: (x) => Math.round((x - 70) / 10), logicalToCoordinate: (i) => Number.isInteger(i) ? 70 + 10 * i : 0,
  coordinateToTime: () => times[0],
};
let primitive, snapshot;
const series = {
  attachPrimitive(p) { primitive = p; p.attached({ requestUpdate() {} }); }, detachPrimitive(p) { p.detached(); primitive = null; },
  coordinateToPrice: (y) => 200 - y, priceToCoordinate: (p) => 200 - p, priceFormatter: () => ({ format: String }),
};
const store = new Map([['test', JSON.stringify([{ kind: 'hline', price: 145 }, { kind: 'trend', a: { day: times[0], value: 100 }, b: { day: times[1], value: 120 } }])]]);
globalThis.localStorage = { getItem: (k) => store.get(k), setItem: (k, v) => store.set(k, v) };
const saved = () => JSON.parse(store.get('test'));
const status = {};
const tools = mountDrawings({ chart: { timeScale: () => scale, priceScale: () => ({ width: () => 50 }) },
  canvas, container, status, onPlotClick: (day) => { snapshot = day; }, idleText: 'Choose a drawing tool' });
const renderedLines = () => {
  const lines = [];
  const context = { save() {}, restore() {}, setLineDash() {}, beginPath() {}, stroke() {},
    moveTo(x, y) { lines.push([x, y]); }, lineTo(x, y) { lines.push([x, y]); }, arc() {}, fill() {},
    measureText: () => ({ width: 12 }), fillRect() {}, fillText() {} };
  primitive.paneViews()[0].renderer().draw({ useMediaCoordinateSpace: (draw) => draw({ context, mediaSize: { width: 200, height: 180 } }) });
  return lines;
};
assert.equal(button('trend').disabled, true, 'without data');
tools.setData(series, times, 'test');
assert.deepEqual(renderedLines(), [[0, 55], [200, 55], [70, 100], [80, 80]], 'legacy drawings load');
clickTool('trend');
click(-1, 30); click(76, 195); // Ignore both scales.
assert.match(status.textContent, /start of the trend line/);
click(76, 25); pointer('move', 79, 45);
assert.match(status.textContent, /end to finish/);
assert.deepEqual(renderedLines().slice(-2), [[76, 25], [79, 45]], 'live preview follows exact pointer');
click(79, 45);
assert.equal(saved()[2].a.time, saved()[2].b.time, 'same-bar endpoints');
assert.equal(snapshot, undefined, 'drawing does not activate chart');
pointer('down', 79, 45); pointer('move', 105, 60); pointer('up', 105, 60);
assert.deepEqual(renderedLines().slice(-2), [[76, 25], [105, 60]], 'drag one handle into empty margin');
pointer('down', 90, 42); pointer('move', 100, 52); pointer('up', 100, 52);
assert.deepEqual(renderedLines().slice(-2), [[86, 35], [115, 70]], 'dragging the body translates both endpoints');
clickTool('delete'); assert.equal(saved().length, 2);
clickTool('undo'); assert.equal(saved().length, 3);
clickTool('clear'); assert.equal(saved().length, 0);
clickTool('undo'); assert.equal(saved().length, 3);
clickTool('redo'); assert.equal(saved().length, 0);
click(60, 100); assert.equal(snapshot, times[0]);
tools.setData(series, times, 'another chart');
assert.equal(button('undo').disabled, true, 'undo cannot cross drawing contexts');
for (const kind of ['ray', 'vertical', 'box', 'fib', 'measure']) {
  clickTool(kind); click(74, 50);
  if (kind !== 'vertical') click(114, 100);
}
assert.deepEqual(JSON.parse(store.get('another chart')).map(({ kind }) => kind), ['ray', 'vertical', 'box', 'fib', 'measure']);
assert.equal(renderedLines().length, 36, 'ray, marker, two boxes, and seven Fibonacci levels render');
clickTool('undo'); assert.equal(renderedLines().length, 28);
clickTool('redo'); assert.equal(renderedLines().length, 36);
tools.setData(series, times, 'other');
tools.setData(series, times, 'another chart');
assert.equal(renderedLines().length, 36, 'new shapes survive storage round-trip');
tools.setData(series, times, 'rectangle');
clickTool('box'); click(60, 30); assert.match(status.textContent, /opposite corner/);
click(100, 90); assert.match(status.textContent, /any corner to resize/);
pointer('down', 100, 30); pointer('move', 120, 20); pointer('up', 120, 20);
let rect = JSON.parse(store.get('rectangle'))[0];
assert.equal(rect.a.price, 180, 'top edge follows the diagonal corner');
assert.equal(rect.b.price, 110, 'opposite edge does not move');
assert.equal(renderedLines().at(-1)[0], 120, 'right edge follows the diagonal corner');
clickTool('box'); pointer('down', 75, 42); pointer('move', 145, 130); pointer('up', 145, 130);
assert.equal(JSON.parse(store.get('rectangle')).length, 2, 'drag creates a rectangle');
clickTool('undo'); assert.equal(JSON.parse(store.get('rectangle')).length, 1);
tools.destroy(); assert.equal(primitive, null);
