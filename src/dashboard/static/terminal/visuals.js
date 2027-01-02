// Larger visuals for the Overview and the Signals & Trades workspace. Every one shows its numbers as text too.
import { h, percent, tone } from './core.js';
import { svg } from './chart.js';

const INK = { grid: '#1a1e25', axis: '#868c98', accent: '#e3bd72', text: '#f3f1ec', surface: '#0d0f13', cross: '#7d8490' };
const FONT = '12.5px Bahnschrift, "DIN Alternate", "Roboto Condensed", Inter, "Segoe UI", sans-serif';
const still = () => document.hidden || matchMedia('(prefers-reduced-motion: reduce)').matches;
const date = (t, o) => new Intl.DateTimeFormat('en-IN', { timeZone: 'UTC', ...o }).format(new Date(t * 1000));

/**
 * Lines on one shared scale. series: [{ name, color, points: [[seconds, value]] }]; the first is filled and sets the dates.
 * read(i) gives the words above the chart for a position, so the page decides what is said.
 */
export function areaChart(series, { format, height = 260, label, line, read }) {
  const canvas = h('canvas', {}), words = h('div', { class: 'read' }), box = h('div', { class: 'chart area', tabIndex: 0, role: 'img', 'aria-label': label, style: { height: `${height}px` } }, canvas, words);
  const main = series[0].points, others = series.slice(1).map((s) => { const at = new Map(s.points); let last = null; return { ...s, values: main.map(([t]) => (last = at.get(t) ?? last)) }; });
  let at = null, grown = still() ? 1 : 0, started = null;
  const paint = () => {
    const W = box.clientWidth, H = box.clientHeight, k = devicePixelRatio || 1; if (!W || !H) return;
    canvas.width = W * k; canvas.height = H * k; const g = canvas.getContext('2d'); g.scale(k, k); g.font = FONT; g.textBaseline = 'middle';
    const all = main.map((p) => p[1]).concat(...others.map((o) => o.values.filter((v) => v !== null)), line ?? []); let low = Math.min(...all), high = Math.max(...all); const pad = (high - low || Math.abs(high) * 0.02 || 1) * 0.08; low -= pad; high += pad;
    const right = W - 62, top = 34, bottom = H - 24, n = main.length, X = (i) => (n > 1 ? 6 + (i / (n - 1)) * (right - 12) : right / 2), Y = (v) => top + ((high - v) / (high - low)) * (bottom - top);
    const rough = (high - low) / Math.max(2, Math.floor((bottom - top) / 48)), power = 10 ** Math.floor(Math.log10(rough)), step = [1, 2, 2.5, 5, 10].map((x) => x * power).find((x) => x >= rough);
    g.strokeStyle = INK.grid; g.fillStyle = INK.axis; g.beginPath(); for (let v = Math.ceil(low / step) * step; v < high; v += step) { const y = Math.round(Y(v)) + 0.5; g.moveTo(0, y); g.lineTo(right, y); g.fillText(format(v), right + 8, y); } g.stroke();
    g.textAlign = 'center'; const gaps = Math.max(2, Math.min(7, Math.floor(right / 120))), long = main.at(-1)[0] - main[0][0] > 86400 * 200; for (let j = 0; n > 1 && j < gaps; j++) { const i = Math.round(((j + 0.5) / gaps) * (n - 1)); g.fillText(date(main[i][0], long ? { month: 'short', year: '2-digit' } : { day: 'numeric', month: 'short' }), X(i), H - 9); } g.textAlign = 'left';
    if (line !== undefined) { g.strokeStyle = '#4a515d'; g.setLineDash([4, 4]); g.beginPath(); g.moveTo(0, Y(line)); g.lineTo(right, Y(line)); g.stroke(); g.setLineDash([]); }
    g.save(); g.beginPath(); g.rect(0, 0, right * grown + (grown === 1 ? 8 : 0), H); g.clip();
    const trace = (values) => { let on = false; values.forEach((v, i) => { if (v === null) { on = false; return; } if (on) g.lineTo(X(i), Y(v)); else g.moveTo(X(i), Y(v)); on = true; }); };
    const shade = g.createLinearGradient(0, top, 0, bottom); shade.addColorStop(0, `${series[0].color}3a`); shade.addColorStop(1, `${series[0].color}00`); g.fillStyle = shade; g.beginPath(); trace(main.map((p) => p[1])); g.lineTo(X(n - 1), bottom); g.lineTo(X(0), bottom); g.fill();
    g.lineJoin = 'round'; for (const o of others) { g.strokeStyle = o.color; g.lineWidth = 2; g.beginPath(); trace(o.values); g.stroke(); }
    g.strokeStyle = series[0].color; g.lineWidth = 2.2; g.beginPath(); trace(main.map((p) => p[1])); g.stroke(); g.restore();
    const i = at ?? n - 1; if (at !== null) { g.strokeStyle = INK.cross; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(Math.round(X(i)) + 0.5, top - 6); g.lineTo(Math.round(X(i)) + 0.5, bottom); g.stroke(); g.setLineDash([]); }
    if (grown === 1) for (const [v, c] of [...others.map((o) => [o.values[i], o.color]), [main[i][1], series[0].color]]) if (v !== null) { g.fillStyle = INK.surface; g.beginPath(); g.arc(X(i), Y(v), 6, 0, 7); g.fill(); g.fillStyle = c; g.beginPath(); g.arc(X(i), Y(v), 4, 0, 7); g.fill(); }
    words.replaceChildren(h('span', {}, date(main[i][0], { day: 'numeric', month: 'short', year: 'numeric' })), ...(read ? read(i, main[0], main[i]) : [[series[0].color, series[0].name, main[i][1]], ...others.map((o) => [o.color, o.name, o.values[i]])].map(([c, name, v]) => h('span', {}, h('i', { class: 'key', style: { background: c } }), name, ' ', h('b', {}, v === null ? '–' : format(v))))));
  };
  const grow = (now) => { started ??= now; grown = Math.min(1, 1 - (1 - (now - started) / 700) ** 3); if (now - started >= 700) grown = 1; paint(); if (grown < 1) requestAnimationFrame(grow); };
  if (grown < 1) { requestAnimationFrame(grow); setTimeout(() => { if (grown < 1) { grown = 1; paint(); } }, 900); }
  const seek = (i) => { at = Math.max(0, Math.min(main.length - 1, i)); paint(); };
  canvas.addEventListener('pointermove', (e) => seek(Math.round(((e.offsetX - 6) / (box.clientWidth - 74)) * (main.length - 1)))); canvas.addEventListener('pointerleave', () => { at = null; paint(); });
  box.addEventListener('keydown', (e) => { const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (d) { seek((at ?? main.length - 1) + d * (e.shiftKey ? 10 : 1)); e.preventDefault(); } }); box.addEventListener('blur', () => { at = null; paint(); });
  new ResizeObserver(paint).observe(box); return box;
}

/** Colour of a day's change: red and green around a neutral grey, full strength from 3%. The signed number is always printed too. */
const mix = (a, b, k) => `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * k)).join(' ')})`;
export const heat = (v, full = 0.03) => (v === null ? '#1b1f27' : mix([36, 40, 48], v > 0 ? [14, 122, 91] : [176, 48, 62], Math.min(1, Math.abs(v) / full) ** 0.8));

/** Rectangles that fill a box, each as large as its weight and as square as possible. items: largest first. */
export function squares(items, W, H) {
  const total = items.reduce((a, x) => a + x.size, 0), out = []; let x = 0, y = 0, w = W, t = H, rest = items.map((i) => ({ ...i, area: (i.size / total) * W * H }));
  while (rest.length) {
    const side = Math.min(w, t); let row = [], sum = 0, worst = Infinity;
    for (const i of rest) { const s = sum + i.area, next = Math.max(...[...row, i].map((r) => Math.max((side * side * r.area) / (s * s), (s * s) / (side * side * r.area)))); if (next > worst) break; row.push(i); sum = s; worst = next; }
    const deep = sum / side; let along = 0;
    for (const r of row) { const long = r.area / deep; out.push(w >= t ? { ...r, x, y: y + along, w: deep, h: long } : { ...r, x: x + along, y, w: long, h: deep }); along += long; }
    if (w >= t) { x += deep; w -= deep; } else { y += deep; t -= deep; }
    rest = rest.slice(row.length);
  }
  return out;
}
/** items: [{ id, name, change, size, hint }] */
export function heatmap(items, open, label) {
  const box = h('div', { class: 'heat', role: 'group', 'aria-label': label });
  const draw = () => {
    const W = box.clientWidth, H = box.clientHeight; if (!W || !H) return;
    box.replaceChildren(...squares(items, W, H).map((i) => { const big = i.w > 120 && i.h > 76, room = i.w > 44 && i.h > 34;
      return h('button', { class: big ? 'big' : room ? '' : 'tiny', title: `${i.name || i.id}: ${percent(i.change)}${i.hint ? `\n${i.hint}` : ''}`, 'aria-label': `${i.name || i.id} ${percent(i.change)}`, style: { left: `${i.x}px`, top: `${i.y}px`, width: `${Math.max(1, i.w - 2)}px`, height: `${Math.max(1, i.h - 2)}px`, background: heat(i.change) }, onclick: () => open(i) }, room && h('b', {}, i.short || i.id), room && h('span', {}, percent(i.change, i.w > 62 ? 2 : 1))); }));
  };
  new ResizeObserver(draw).observe(box); return box;
}

/** Half a dial with a needle-free arc. share: 0 to 1. */
export function dial(share, text, sub, color = INK.accent) {
  const arc = (from, to) => { const p = (k) => [60 - 50 * Math.cos(Math.PI * k), 58 - 50 * Math.sin(Math.PI * k)].map((v) => v.toFixed(2)).join(' '); return `M${p(from)}A50 50 0 0 1 ${p(to)}`; };
  return svg('svg', { viewBox: '0 0 120 70', class: 'dial', role: 'img', 'aria-label': `${sub}: ${text}` }, svg('path', { d: arc(0, 1), class: 'back' }), share > 0.005 ? svg('path', { d: arc(0, Math.min(1, share)), stroke: color }) : '', svg('text', { x: 60, y: 53 }, text), svg('text', { x: 60, y: 67, class: 'sub' }, sub));
}

/** Where the price stands between stop and target. All prices of one trade. */
export function ladder({ stop, entry, target, price }, show) {
  if (!stop) return h('span', { class: 'faint' }, 'No stop');
  const top = target ?? Math.max(price, entry) * 1.02, at = (v) => `${Math.max(0, Math.min(1, (v - stop) / (top - stop))) * 100}%`;
  return h('div', { class: 'rungs', role: 'img', 'aria-label': `Stop ${show(stop)}, entry ${show(entry)}, now ${show(price)}${target ? `, target ${show(target)}` : ''}`, title: `Stop ${show(stop)}\nEntry ${show(entry)}\nNow ${show(price)}${target ? `\nTarget ${show(target)}` : ''}` },
    h('i', { class: 'lose', style: { left: 0, width: at(entry) } }), h('i', { class: 'win', style: { left: at(entry), right: 0 } }), h('i', { class: 'start', style: { left: at(entry) } }), h('i', { class: 'now', style: { left: at(price) } }));
}

/** Counts in equal steps, lost on the left and won on the right of zero. */
export function spread(values, step, format, label) {
  const low = Math.floor(Math.min(...values, 0) / step), high = Math.ceil(Math.max(...values, 0) / step), bins = Array.from({ length: Math.max(1, high - low) }, (_, i) => ({ from: (low + i) * step, n: 0 }));
  for (const v of values) bins[Math.max(0, Math.min(bins.length - 1, Math.floor(v / step) - low))].n += 1;
  const most = Math.max(...bins.map((b) => b.n));
  return h('div', { class: 'spread', role: 'img', 'aria-label': label }, bins.map((b) => h('div', { title: `${format(b.from)} to ${format(b.from + step)}: ${b.n}` }, h('span', {}, b.n || ''), h('i', { class: b.from < 0 ? 'neg' : 'pos', style: { height: `${(b.n / most) * 100}%` } }), h('small', { class: tone(b.from) ? '' : 'strong' }, format(b.from)))));
}
