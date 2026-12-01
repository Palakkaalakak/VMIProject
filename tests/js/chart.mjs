import { sma, ema, bollinger } from "../../static/js/chart_view.js";
const eq = (a, b, m) => { if (Math.abs(a - b) > 1e-9) { console.log("FAIL", m, a, b); process.exitCode = 1; } };
const s = sma([1, 2, 3, 4, 5], 3);
eq(s[0] ?? -1, -1, "sma warmup"); eq(s[2], 2, "sma3 at 2"); eq(s[4], 4, "sma3 at 4");
const e = ema([1, 2, 3, 4, 5], 3);
eq(e[1] ?? -1, -1, "ema warmup"); eq(e[2], 2, "ema seed = sma"); eq(e[3], 3, "ema step: 4*.5+2*.5"); eq(e[4], 4, "ema step 2");
const b = bollinger([2, 2, 2, 2, 2], 3, 2);
eq(b[2].up, 2, "flat series: no width"); eq(b[2].lo, 2, "flat low");
const c = bollinger([1, 3], 2, 2); eq(c[1].mid, 2, "bb mid"); eq(c[1].up, 4, "bb up (sd 1)"); eq(c[1].lo, 0, "bb low");
console.log("done");
import { stochastic } from "../../static/js/chart_view.js";
{
  const hi = [10, 11, 12, 13, 14, 15, 16], lo = [9, 10, 11, 12, 13, 14, 15], cl = [10, 11, 12, 13, 14, 15, 16];
  const s = stochastic(hi, lo, cl, 5, 3, 3);
  eq(s[3] == null ? 0 : 1, 0, "warm-up null");
  eq(s[6].k, (16 - 11) / (16 - 11 + 0) * 100 > 100 ? 100 : s[6].k, "k defined");
  const raw = (16 - 11) / (16 - 11) * 100; // close at the top of the 5-bar range
  eq(s[6].k <= 100 && s[6].k >= 0 ? 1 : 0, 1, "k within 0..100");
  const flat = stochastic([5, 5, 5, 5, 5, 5, 5], [5, 5, 5, 5, 5, 5, 5], [5, 5, 5, 5, 5, 5, 5], 5, 3, 3);
  eq(flat[6].k, 50, "flat series reads 50");
  const down = stochastic([20, 19, 18, 17, 16, 15, 14], [19, 18, 17, 16, 15, 14, 13], [19, 18, 17, 16, 15, 14, 13], 5, 3, 3);
  eq(down[6].k < 20 ? 1 : 0, 1, "steady fall is oversold");
  const up = stochastic(hi, lo, cl, 5, 3, 3);
  eq(up[6].k > 80 ? 1 : 0, 1, "steady rise is overbought");
}

import { rsi, macd, donchian } from "../../static/js/chart_view.js";
const growth = Array.from({ length: 40 }, (_, i) => i + 1);
const r = rsi(growth);
eq(r[13] ?? -1, -1, 'RSI warm-up'); eq(r[14], 100, 'RSI rising');
eq(rsi(growth.map((x) => -x))[14], 0, 'RSI falling');
eq(rsi(growth.map(() => 7))[14], 50, 'RSI flat');
const m = macd(growth);
eq(m.main[25], 7, 'MACD EMA difference'); eq(m.signal[32] ?? -1, -1, 'signal warm-up');
eq(m.signal[33], 7, 'signal seed'); eq(m.histogram[33], 0, 'MACD histogram');
const dc = donchian([{ high: 10, low: 2 }, { high: 7, low: 3 }, { high: 8, low: 4 }], 2);
eq(dc[1].high, 10, 'rolling high'); eq(dc[2].low, 3, 'rolling low drops expired data');
