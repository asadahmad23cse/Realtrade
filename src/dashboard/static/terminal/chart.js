// Price chart on a canvas. Written here so the terminal needs no outside script and can't go blank because one is unreachable.
import { h, price, lakh, percent } from './core.js';

const INK = { grid: '#1a1e25', axis: '#868c98', up: '#17b98b', down: '#ee5261', accent: '#e3bd72', text: '#f3f1ec', surface: '#0d0f13', cross: '#7d8490', plate: '#2b313b' };
const AVERAGE = { 20: '#9a7bf0', 50: '#c48a28', 200: '#5a9bf6' };
const FONT = '13px Bahnschrift, "DIN Alternate", "Roboto Condensed", Inter, "Segoe UI", sans-serif';
const EXTRA = { band: '#7f8794', vwap: '#3fb6c9', lower: '#9a7bf0', second: '#c48a28' };
const AXIS = 66, FOOT = 24;
const zone = (intraday) => ({ timeZone: intraday ? 'Asia/Kolkata' : 'UTC' });

export class PriceChart {
  constructor(box) {
    this.box = box; this.bars = []; this.view = [0, 1]; this.hover = null; this.options = { kind: 'candles', averages: [], marks: true };
    this.canvas = h('canvas', {}); this.read = h('div', { class: 'read' }); this.cover = h('div', { class: 'cover', hidden: true });
    box.replaceChildren(this.canvas, this.read, this.cover); box.tabIndex = 0; box.setAttribute('role', 'img');
    this.watch = new ResizeObserver(() => this.draw()); this.watch.observe(box);
    this.pointers = new Map(); this.listen();
  }

  destroy() { this.watch.disconnect(); }

  say(node) { this.cover.hidden = !node; this.cover.replaceChildren(...(node ? [node] : [])); }

  set({ candles, actions = [], intraday = false, benchmark = null, span }) {
    this.bars = candles.map(([t, o, hi, l, c, v]) => ({ t, o, h: hi, l, c, v })); this.intraday = intraday; this.benchmark = null; this.means = {};
    for (const n of [20, 50, 200]) { // each average uses only the bars up to that day
      let sum = 0; this.means[n] = this.bars.map((b, i) => { sum += b.c; if (i >= n) sum -= this.bars[i - n].c; return i >= n - 1 ? sum / n : null; });
    }
    if (benchmark) { const at = new Map(benchmark); let last = null; this.benchmark = this.bars.map((b) => (last = at.get(b.t) ?? last)); }
    this.marks = []; this.extras();
    for (const a of actions) { const i = this.bars.findIndex((b) => b.t >= a.time); if (i >= 0 && a.time >= this.bars[0].t && a.kind !== 'other') this.marks.push({ i, ...a }); }
    this.show(span || (intraday ? 150 : 180)); this.say(null);
    const last = this.bars.at(-1);
    if (last) this.box.setAttribute('aria-label', `Price chart. Last close ${price(last.c)}. Use the arrow keys to read each bar, plus and minus to zoom.`);
  }

  /** Bollinger bands, day-by-day VWAP, RSI and MACD, each from the bars up to that point. Same formulas as the server's table. */
  extras() {
    const B = this.bars, n = B.length, ema = (values, span) => { const k = 2 / (span + 1); let e = values[0]; return values.map((v, i) => (e = i ? v * k + e * (1 - k) : v)); };
    this.band = B.map((_, i) => { if (i < 19) return null; const part = B.slice(i - 19, i + 1).map((b) => b.c), m = part.reduce((a, v) => a + v, 0) / 20, sd = Math.sqrt(part.reduce((a, v) => a + (v - m) ** 2, 0) / 19); return [m - 2 * sd, m + 2 * sd]; });
    this.rsi = B.map((_, i) => { if (i < 14) return null; let up = 0, down = 0; for (let j = i - 13; j <= i; j++) { const d = B[j].c - B[j - 1].c; if (d > 0) up += d; else down -= d; } return up + down ? (100 * up) / (up + down) : null; });
    const close = B.map((b) => b.c), fast = ema(close, 12), slow = ema(close, 26); this.macd = fast.map((v, i) => v - slow[i]); const signal = n ? ema(this.macd, 9) : []; this.macdSignal = signal.map((v, i) => (i < 25 ? null : v)); this.macd = this.macd.map((v, i) => (i < 25 ? null : v));
    let today = null, paid = 0, traded = 0; this.vwap = this.intraday ? B.map((b) => { const d = Math.floor((b.t + 19800) / 86400); if (d !== today) { today = d; paid = traded = 0; } paid += ((b.h + b.l + b.c) / 3) * b.v; traded += b.v; return traded ? paid / traded : null; }) : [];
  }

  /** The model's signal changes and its daily score, drawn only on the daily chart. */
  study({ marks = [], scores = [] }) { const at = new Map(this.bars.map((b, i) => [b.t, i])); this.signals = marks.map((m) => ({ i: at.get(m.time), side: m.side })).filter((m) => m.i !== undefined); const line = new Map(scores); this.score = this.bars.map((b) => line.get(b.t) ?? null); this.draw(); }

  /** Signal, purchase and sale of paper trades: [{ time, letter, text }]. */
  trades(marks) { const at = new Map(this.bars.map((b, i) => [b.t, i])); this.fills = marks.map((m) => ({ ...m, i: at.get(m.time) })).filter((m) => m.i !== undefined); this.draw(); }

  show(count) { const end = this.bars.length + 3; this.view = [Math.max(-2, end - count), end]; this.draw(); }

  change(options) { Object.assign(this.options, options); this.draw(); }

  listen() {
    const c = this.canvas, spot = (e) => { const r = c.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    c.addEventListener('pointerdown', (e) => { c.setPointerCapture(e.pointerId); this.pointers.set(e.pointerId, spot(e)); });
    c.addEventListener('pointermove', (e) => {
      const now = spot(e), old = this.pointers.get(e.pointerId);
      if (old && this.pointers.size === 2) { // two fingers zoom
        const other = [...this.pointers.entries()].find(([id]) => id !== e.pointerId)[1];
        this.zoom(Math.abs(old[0] - other[0]) / Math.max(20, Math.abs(now[0] - other[0])), (now[0] + other[0]) / 2);
      } else if (old) { const shift = ((old[0] - now[0]) / this.width) * (this.view[1] - this.view[0]); this.move(shift); }
      if (old) this.pointers.set(e.pointerId, now);
      this.hover = { i: this.index(now[0]), y: now[1] }; this.draw();
    });
    for (const name of ['pointerup', 'pointercancel']) c.addEventListener(name, (e) => this.pointers.delete(e.pointerId));
    c.addEventListener('pointerleave', () => { this.hover = null; this.draw(); });
    c.addEventListener('wheel', (e) => { e.preventDefault(); if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) this.move((e.deltaX / this.width) * (this.view[1] - this.view[0])); else this.zoom(Math.exp(Math.max(-60, Math.min(60, e.deltaY)) * 0.0035), spot(e)[0]); }, { passive: false });
    c.addEventListener('dblclick', () => this.show(this.intraday ? 150 : 180));
    this.box.addEventListener('keydown', (e) => {
      const last = this.bars.length - 1, at = this.hover?.i ?? last, step = e.shiftKey ? 10 : 1;
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { this.hover = { i: Math.max(0, Math.min(last, at + (e.key === 'ArrowLeft' ? -step : step))), y: null }; if (this.hover.i < this.view[0]) this.move(this.hover.i - this.view[0]); if (this.hover.i > this.view[1]) this.move(this.hover.i - this.view[1]); } else if (e.key === '+' || e.key === '=') this.zoom(0.8); else if (e.key === '-') this.zoom(1.25); else return;
      e.preventDefault(); this.draw();
    });
    this.box.addEventListener('blur', () => { this.hover = null; this.draw(); });
  }

  index(x) { return Math.max(0, Math.min(this.bars.length - 1, Math.floor(this.view[0] + (x / this.width) * (this.view[1] - this.view[0])))); }

  move(shift) { const wide = this.view[1] - this.view[0], start = Math.max(-wide * 0.5, Math.min(this.bars.length - wide * 0.3, this.view[0] + shift)); this.view = [start, start + wide]; this.draw(); }

  zoom(by, x = this.width * 0.8) {
    const [a, b] = this.view, wide = Math.max(15, Math.min(this.bars.length + 10, (b - a) * by)), at = a + (x / this.width) * (b - a), start = at - (x / this.width) * wide;
    this.view = [start, start + wide]; this.draw();
  }

  draw() { if (document.hidden) { this.paint(); return; } cancelAnimationFrame(this.pending); this.pending = requestAnimationFrame(() => this.paint()); }

  paint() {
    const W = this.box.clientWidth, H = this.box.clientHeight, scale = devicePixelRatio || 1, { canvas } = this;
    if (!W || !H) return;
    if (canvas.width !== Math.round(W * scale) || canvas.height !== Math.round(H * scale)) { canvas.width = Math.round(W * scale); canvas.height = Math.round(H * scale); }
    const g = canvas.getContext('2d'); g.setTransform(scale, 0, 0, scale, 0, 0); g.clearRect(0, 0, W, H); g.font = FONT; g.textBaseline = 'middle';
    this.width = W - AXIS; if (!this.bars.length) return;
    const [a, b] = this.view, first = Math.max(0, Math.floor(a)), last = Math.min(this.bars.length - 1, Math.ceil(b)), seen = this.bars.slice(first, last + 1); if (!seen.length) return;
    const unit = this.width / (b - a), X = (i) => (i + 0.5 - a) * unit, deep = H - FOOT, lower = { rsi: this.rsi, macd: this.macd, score: this.score }[this.options.lower], lowerH = lower ? Math.max(58, Math.min(120, deep * 0.22)) : 0, floor = deep - lowerH, volumeTop = floor - Math.min(90, floor * 0.17), top = Math.max(34, this.read.offsetHeight + 12);
    const compare = this.options.compare && this.benchmark, base = this.bars[first].c, baseMark = compare && this.benchmark.slice(first).find((v) => v);
    const own = (v) => (compare ? v / base - 1 : v), against = (v) => (v && baseMark ? v / baseMark - 1 : null);
    const line = this.options.kind === 'line' || compare;
    let low = Infinity, high = -Infinity; const meet = (v) => { if (v !== null && v !== undefined) { if (v < low) low = v; if (v > high) high = v; } };
    for (const bar of seen) { meet(own(line ? bar.c : bar.l)); meet(own(line ? bar.c : bar.h)); }
    if (compare) for (let i = first; i <= last; i++) meet(against(this.benchmark[i]));
    const bands = this.options.bands && !compare, vwap = this.options.vwap && !compare && this.intraday, levels = !compare && this.options.levels ? this.options.levels : [];
    if (bands) for (let i = first; i <= last; i++) if (this.band[i]) { meet(this.band[i][0]); meet(this.band[i][1]); }
    for (const l of levels) meet(l.price);
    const pad = (high - low || Math.abs(high) * 0.02 || 1) * 0.06; low -= pad; high += pad;
    const bottom = volumeTop - 8, Y = (v) => top + ((high - v) / (high - low)) * (bottom - top), label = (v) => (compare ? percent(v, 1) : price(v));
    if (this.options.name) { g.save(); g.font = `600 ${Math.round(Math.min(120, this.width / 7))}px Bahnschrift, Inter, sans-serif`; g.fillStyle = '#ffffff07'; g.textAlign = 'center'; g.fillText(this.options.name, this.width / 2, (top + bottom) / 2); g.restore(); }
    // grid and price scale
    const rough = (high - low) / Math.max(3, Math.floor((bottom - top) / 52)), power = 10 ** Math.floor(Math.log10(rough)), step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough);
    g.strokeStyle = INK.grid; g.fillStyle = INK.axis; g.lineWidth = 1; g.setLineDash([2, 4]); g.beginPath();
    for (let v = Math.ceil(low / step) * step; v < high; v += step) { const y = Math.round(Y(v)) + 0.5; g.moveTo(0, y); g.lineTo(this.width, y); g.fillText(label(v), this.width + 8, y); }
    g.stroke(); g.setLineDash([]); this.dates(g, X, first, last, deep);
    g.save(); g.beginPath(); g.rect(0, 0, this.width, floor); g.clip();
    // volume
    if (bands) { g.fillStyle = '#aab2c00d'; g.beginPath(); let started = false; for (let i = first; i <= last; i++) if (this.band[i]) { if (started) g.lineTo(X(i), Y(this.band[i][1])); else g.moveTo(X(i), Y(this.band[i][1])); started = true; } for (let i = last; i >= first; i--) if (this.band[i]) g.lineTo(X(i), Y(this.band[i][0])); g.fill(); }
    const most = Math.max(...seen.map((s) => s.v), 1), body = Math.max(1, Math.min(14, unit * 0.68));
    for (let i = first; i <= last; i++) { const s = this.bars[i], tall = (s.v / most) * (floor - volumeTop); g.fillStyle = s.c >= s.o ? '#17b98b4d' : '#ee52614d'; g.fillRect(X(i) - body / 2, floor - tall, body, tall); }
    const path = (get, color, wide = 1.5) => { g.strokeStyle = color; g.lineWidth = wide; g.lineJoin = 'round'; g.beginPath(); let on = false; for (let i = first; i <= last; i++) { const v = get(i); if (v === null || v === undefined) { on = false; continue; } if (on) g.lineTo(X(i), Y(v)); else g.moveTo(X(i), Y(v)); on = true; } g.stroke(); };
    if (line && !compare) { const shade = g.createLinearGradient(0, top, 0, bottom); shade.addColorStop(0, '#e3bd7238'); shade.addColorStop(1, '#e3bd7200'); g.fillStyle = shade; g.beginPath(); g.moveTo(X(first), bottom); for (let i = first; i <= last; i++) g.lineTo(X(i), Y(this.bars[i].c)); g.lineTo(X(last), bottom); g.fill(); }
    if (line) path((i) => own(this.bars[i].c), compare ? INK.text : INK.accent, 2);
    else for (let i = first; i <= last; i++) { // the legend gives each bar's change as a signed number, so direction never depends on colour alone
      const s = this.bars[i], x = Math.round(X(i)) + 0.5, rise = s.c >= s.o, y1 = Y(Math.max(s.o, s.c)), y2 = Y(Math.min(s.o, s.c)); g.strokeStyle = g.fillStyle = rise ? INK.up : INK.down; g.lineWidth = 1;
      g.beginPath(); g.moveTo(x, Y(s.h)); g.lineTo(x, y1); g.moveTo(x, y2); g.lineTo(x, Y(s.l)); g.stroke();
      g.fillRect(x - body / 2, y1, body, Math.max(1, y2 - y1));
    }
    if (compare) path((i) => against(this.benchmark[i]), INK.accent, 2); else for (const n of this.options.averages) path((i) => this.means[n][i], AVERAGE[n]);
    if (bands) for (const side of [0, 1]) path((i) => this.band[i]?.[side], EXTRA.band, 1);
    if (vwap) path((i) => this.vwap[i], EXTRA.vwap);
    for (const l of levels) { const y = Math.round(Y(l.price)) + 0.5; g.strokeStyle = { stop: INK.down, target: INK.up, entry: INK.accent }[l.kind] || INK.axis; g.setLineDash([6, 4]); g.lineWidth = 1; g.beginPath(); g.moveTo(0, y); g.lineTo(this.width, y); g.stroke(); g.setLineDash([]); const words = `${l.name} ${price(l.price)}`; g.fillStyle = 'rgba(12,14,18,.82)'; g.fillRect(4, y - 17, g.measureText(words).width + 8, 16); g.fillStyle = INK.text; g.textAlign = 'left'; g.fillText(words, 8, y - 9); }
    if (this.options.signals && !compare) for (const s of this.signals || []) if (s.i >= first && s.i <= last) { // triangle below the bar for BUY, above it for SELL
      const b = this.bars[s.i], x = X(s.i), y = s.side > 0 ? Y(line ? b.c : b.l) + 9 : Y(line ? b.c : b.h) - 9, d = s.side > 0 ? 1 : -1; g.beginPath(); g.moveTo(x, y - 4 * d); g.lineTo(x + 5, y + 5 * d); g.lineTo(x - 5, y + 5 * d); g.closePath(); g.lineWidth = 3; g.strokeStyle = INK.surface; g.stroke(); g.fillStyle = s.side > 0 ? INK.up : INK.down; g.fill(); }
    for (const [k, m] of (this.fills || []).entries()) if (m.i >= first && m.i <= last && !compare) { // gold letters: S signal, B bought, X sold
      const same = this.fills.slice(0, k).filter((x) => x.i === m.i).length, x = X(m.i), y = Math.max(top + 10, Y(line ? this.bars[m.i].c : this.bars[m.i].h) - 17 - same * 20); g.fillStyle = INK.surface; g.beginPath(); g.arc(x, y, 10.5, 0, 7); g.fill(); g.fillStyle = m.letter === 'S' ? '#3a2f17' : INK.accent; g.beginPath(); g.arc(x, y, 8.5, 0, 7); g.fill(); g.fillStyle = m.letter === 'S' ? INK.accent : '#17120a'; g.textAlign = 'center'; g.fillText(m.letter, x, y + 0.5); g.textAlign = 'left'; }
    if (this.options.marks) for (const m of this.marks) if (m.i >= first && m.i <= last) { const x = X(m.i); g.fillStyle = INK.plate; g.beginPath(); g.arc(x, volumeTop - 4, 8, 0, 7); g.fill(); g.fillStyle = INK.text; g.textAlign = 'center'; g.fillText({ dividend: 'D', split: 'S', scheme: 'R' }[m.kind], x, volumeTop - 3.5); g.textAlign = 'left'; }
    g.restore();
    if (lower) this.lower(g, { lower, X, first, last, from: floor, to: deep });
    const plate = (v, color, ink = '#fff') => { const y = Math.max(8, Math.min(bottom + 6, Y(v))); g.fillStyle = color; g.beginPath(); g.roundRect(this.width + 2, y - 10, AXIS - 5, 20, 4); g.fill(); g.fillStyle = ink; g.fillText(label(v), this.width + 8, y); };
    const newest = this.bars.at(-1), rose = newest.c >= newest.o; if (own(newest.c) > low && own(newest.c) < high) { const y = Math.round(Y(own(newest.c))) + 0.5; g.strokeStyle = rose ? '#17b98b88' : '#ee526188'; g.lineWidth = 1; g.setLineDash([2, 3]); g.beginPath(); g.moveTo(0, y); g.lineTo(this.width, y); g.stroke(); g.setLineDash([]); plate(own(newest.c), rose ? '#0d7a5b' : '#b23541'); }
    // crosshair
    const at = this.hover && this.bars[this.hover.i] ? this.hover.i : this.bars.length - 1;
    if (this.hover) {
      g.strokeStyle = INK.cross; g.lineWidth = 1; g.setLineDash([3, 3]); g.beginPath(); const x = Math.round(X(at)) + 0.5; g.moveTo(x, 0); g.lineTo(x, deep);
      if (this.hover.y !== null && this.hover.y < bottom) { const y = Math.round(this.hover.y) + 0.5; g.moveTo(0, y); g.lineTo(this.width, y); g.stroke(); g.setLineDash([]); plate(high - ((y - top) / (bottom - top)) * (high - low), INK.plate); } else g.stroke();
      g.setLineDash([]);
    }
    const before = this.read.offsetHeight; this.describe(at, compare, own, against); if (this.read.offsetHeight !== before) this.draw(); // the legend took another line
  }

  lower(g, { lower, X, first, last, from, to }) {
    const name = this.options.lower, second = name === 'macd' ? this.macdSignal : null, marks = { rsi: [30, 70], macd: [0], score: [-0.3, 0.3] }[name], values = lower.slice(first, last + 1).concat(second ? second.slice(first, last + 1) : []).filter((v) => v !== null);
    let low = Math.min(...values, ...marks), high = Math.max(...values, ...marks); if (name === 'rsi') { low = 0; high = 100; } const top = from + 24, y = (v) => top + ((high - v) / (high - low || 1)) * (to - 6 - top), show = (v) => (name === 'rsi' ? v.toFixed(0) : v.toFixed(2));
    g.strokeStyle = '#303641'; g.lineWidth = 1; g.beginPath(); g.moveTo(0, from + 0.5); g.lineTo(this.width + AXIS, from + 0.5); g.stroke();
    g.save(); g.beginPath(); g.rect(0, from, this.width, to - from); g.clip(); if (name !== 'macd') { g.fillStyle = '#9a7bf012'; g.fillRect(0, y(marks[1]), this.width, y(marks[0]) - y(marks[1])); } g.strokeStyle = INK.grid; g.beginPath(); for (const m of marks) { g.moveTo(0, Math.round(y(m)) + 0.5); g.lineTo(this.width, Math.round(y(m)) + 0.5); } g.stroke();
    for (const [list, color] of [[second, EXTRA.second], [lower, EXTRA.lower]]) { if (!list) continue; g.strokeStyle = color; g.lineWidth = 1.5; g.beginPath(); let on = false; for (let i = first; i <= last; i++) { const v = list[i]; if (v === null || v === undefined) { on = false; continue; } if (on) g.lineTo(X(i), y(v)); else g.moveTo(X(i), y(v)); on = true; } g.stroke(); }
    g.restore(); g.fillStyle = INK.axis; marks.forEach((m, k) => { if (!k || Math.abs(y(m) - y(marks[0])) > 13) g.fillText(show(m), this.width + 8, y(m)); });
    const i = this.hover && this.bars[this.hover.i] ? this.hover.i : this.bars.length - 1, v = lower[i], text = { rsi: 'RSI (14)', macd: 'MACD (12, 26)', score: 'Model score' }[name]; let x = 12;
    for (const [words, color] of [[`${text}  ${v === null || v === undefined ? '–' : show(v)}`, EXTRA.lower], second && [`Signal (9)  ${second[i] === null ? '–' : show(second[i])}`, EXTRA.second]].filter(Boolean)) { g.fillStyle = color; g.fillRect(x, from + 11, 12, 2); g.fillStyle = INK.text; g.fillText(words, x + 17, from + 12.5); x += g.measureText(words).width + 34; }
  }

  dates(g, X, first, last, floor) {
    const gap = 92, short = last - first < 90, placed = []; g.fillStyle = INK.axis; g.textAlign = 'center'; let before = null;
    const format = (t, o) => new Intl.DateTimeFormat('en-IN', { ...o, ...zone(this.intraday), hour12: false }).format(new Date(t * 1000));
    const put = (i, text) => { const x = X(i); if (x < 24 || x > this.width - 24 || placed.some((p) => Math.abs(p - x) < gap)) return; placed.push(x); g.fillText(text, x, floor + FOOT / 2 + 1); };
    const turns = []; for (let i = first; i <= last; i++) { const t = this.bars[i].t, key = this.intraday ? Math.floor((t + 19800) / 86400) : new Date(t * 1000).getUTCMonth(); if (key !== before && before !== null) turns.push(i); before = key; }
    // new days, months and years are named first, and plain times fill the space between them
    if (!this.intraday) for (const i of turns) { const d = new Date(this.bars[i].t * 1000); if (d.getUTCMonth() === 0) put(i, String(d.getUTCFullYear())); }
    for (const i of turns) put(i, format(this.bars[i].t, this.intraday || short ? { day: 'numeric', month: 'short' } : { month: 'short', year: '2-digit' }));
    if (this.intraday || short) for (let i = first; i <= last; i++) put(i, format(this.bars[i].t, this.intraday ? { hour: '2-digit', minute: '2-digit' } : { day: 'numeric', month: 'short' }));
    g.textAlign = 'left';
  }

  describe(i, compare, own, against) {
    const s = this.bars[i], old = this.bars[i - 1], move = old ? s.c / old.c - 1 : null, when = new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric', ...(this.intraday ? { hour: '2-digit', minute: '2-digit', hour12: false } : {}), ...zone(this.intraday) }).format(new Date(s.t * 1000));
    const item = (name, value, tone) => h('span', {}, name, ' ', h('b', { class: tone }, value)), key = (color, name, value) => h('span', {}, h('i', { class: 'key', style: { background: color } }), name, ' ', h('b', {}, value));
    const mark = this.options.marks && this.marks.find((m) => m.i === i);
    this.read.replaceChildren(h('b', {}, when), ...(compare ? [key(INK.text, 'Share', percent(own(s.c), 1)), key(INK.accent, 'Nifty 500', percent(against(this.benchmark[i]), 1)), h('span', {}, 'since the left edge')]
      : [item('O', price(s.o)), item('H', price(s.h)), item('L', price(s.l)), item('C', price(s.c)), h('b', { class: move > 0 ? 'up' : move < 0 ? 'down' : '' }, percent(move)), item('Vol', lakh(s.v)), ...this.options.averages.map((n) => key(AVERAGE[n], `${n}-bar`, price(this.means[n][i]))), this.options.bands && this.band[i] ? key(EXTRA.band, 'Bollinger', `${price(this.band[i][0])} to ${price(this.band[i][1])}`) : '', this.options.vwap && this.intraday ? key(EXTRA.vwap, 'VWAP', price(this.vwap[i])) : '', this.options.signals && this.signals?.some((m) => m.i === i) ? h('b', {}, `Model turned to ${this.signals.find((m) => m.i === i).side > 0 ? 'BUY' : 'SELL'}`) : '']), mark ? h('b', {}, mark.text) : '', ...(this.fills || []).filter((m) => m.i === i && !compare).map((m) => h('b', { class: 'gold' }, m.text)));
  }
}

export const svg = (tag, props, ...kids) => { const el = document.createElementNS('http://www.w3.org/2000/svg', tag); for (const [k, v] of Object.entries(props)) el.setAttribute(k, v); el.append(...kids); return el; };
export function spark(values) {
  const low = Math.min(...values), high = Math.max(...values), x = (i) => (i / (values.length - 1)) * 72 + 1, y = (v) => 22 - ((v - low) / (high - low || 1)) * 20, d = values.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(''), color = values.at(-1) >= values[0] ? INK.up : INK.down;
  return svg('svg', { viewBox: '0 0 74 24', preserveAspectRatio: 'none', class: 'spark', 'aria-hidden': 'true' }, svg('path', { d: `${d}L73 24L1 24Z`, fill: color, opacity: 0.14 }), svg('path', { d, fill: 'none', stroke: color, 'stroke-width': 1.6, 'vector-effect': 'non-scaling-stroke' }));
}

/** One line over time with a readable hover. points: [seconds, value]. against: a second line of values on the same scale. */
export function lineChart(points, { format, label, middle, against, names, height = 132 }) {
  const box = h('div', { class: 'chart', style: { height: `${height}px` } }), canvas = h('canvas', {}), read = h('div', { class: 'read' }); box.append(canvas, read); box.setAttribute('role', 'img'); box.setAttribute('aria-label', `${label}: latest ${format(points.at(-1)[1])}`);
  let at = null;
  const paint = () => {
    const W = box.clientWidth, H = box.clientHeight, s = devicePixelRatio || 1; if (!W) return; canvas.width = W * s; canvas.height = H * s; const g = canvas.getContext('2d'); g.scale(s, s); g.font = FONT; g.textBaseline = 'middle';
    const all = points.map((p) => p[1]).concat(middle ?? [], against ?? []), low = Math.min(...all), high = Math.max(...all), X = (i) => 2 + (i / (points.length - 1)) * (W - 52), Y = (v) => 30 + ((high - v) / (high - low || 1)) * (H - 44);
    g.strokeStyle = INK.grid; g.fillStyle = INK.axis; g.beginPath(); for (const v of middle === undefined ? [low, high] : [low, middle, high]) { g.moveTo(0, Y(v)); g.lineTo(W - 48, Y(v)); g.fillText(format(v), W - 42, Y(v)); } g.stroke();
    if (against) { g.strokeStyle = INK.axis; g.lineWidth = 2; g.beginPath(); against.forEach((v, i) => (i ? g.lineTo(X(i), Y(v)) : g.moveTo(X(i), Y(v)))); g.stroke(); }
    g.strokeStyle = INK.accent; g.lineWidth = 2; g.lineJoin = 'round'; g.beginPath(); points.forEach((p, i) => (i ? g.lineTo(X(i), Y(p[1])) : g.moveTo(X(i), Y(p[1])))); g.stroke();
    const i = at ?? points.length - 1; g.fillStyle = INK.surface; g.beginPath(); g.arc(X(i), Y(points[i][1]), 6, 0, 7); g.fill(); g.fillStyle = INK.accent; g.beginPath(); g.arc(X(i), Y(points[i][1]), 4, 0, 7); g.fill();
    read.replaceChildren(h('span', {}, new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: against ? 'numeric' : undefined, timeZone: 'UTC' }).format(new Date(points[i][0] * 1000))), ...(against ? [[INK.accent, names[0], points[i][1]], [INK.axis, names[1], against[i]]].map(([c, n, v]) => h('span', {}, h('i', { class: 'key', style: { background: c } }), n, ' ', h('b', {}, format(v)))) : [h('b', {}, format(points[i][1]))]));
  };
  canvas.addEventListener('pointermove', (e) => { at = Math.max(0, Math.min(points.length - 1, Math.round(((e.offsetX - 2) / (box.clientWidth - 52)) * (points.length - 1)))); paint(); }); canvas.addEventListener('pointerleave', () => { at = null; paint(); });
  new ResizeObserver(paint).observe(box); return box;
}
