// Small building blocks shared by every page. Text always goes in as text, never as HTML.

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key === 'style') for (const [k, v] of Object.entries(value)) el.style.setProperty(k, v);
    else if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (key in el && !key.startsWith('aria') && typeof value !== 'string') el[key] = value;
    else el.setAttribute(key, value === true ? '' : value);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== undefined && c !== null && c !== false));
  return el;
}

const PATHS = {
  signals: 'M3 17l5-6 4 3 8-9M15 5h5v5M3 21h18', plus: 'M12 5v14M5 12h14', play: 'M7 5l11 7-11 7z', down: 'M6 9l6 6 6-6', spark: 'M12 3l1.8 5.2L19 10l-5.200 1.800L12 17l-1.800-5.200L5 10l5.200-1.800z', lock: 'M6 11h12v9H6zM8.500 11V8a3.500 3.500 0 0 1 7 0v3',
  overview: 'M3 3h7v8H3zM14 3h7v5h-7zM14 12h7v9h-7zM3 15h7v6H3z', market: 'M6 4v3M6 15v5M4 7h4v8H4zM13 3v5M13 17v4M11 8h4v9h-4zM20 6v2M20 13v4M18 8h4v5h-4z',
  quant: 'M18 5H6l7 7-7 7h12', scanner: 'M3 5h18M6 12h12M10 19h4', company: 'M4 21V5l8-2v18M12 9l8 2v10M2 21h20M7.5 8v0M7.5 12v0M7.5 16v0M16 14.5v0M16 18v0', claude: 'M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9',
  portfolio: 'M3 8h18v12H3zM8 8V5h8v3M3 13h18', risk: 'M12 3l8 3v6c0 4.5-3.2 7.6-8 9-4.8-1.4-8-4.5-8-9V6z', experiment: 'M9 3h6M10 3v6l-5.5 9.5A1.7 1.7 0 0 0 6 21h12a1.7 1.7 0 0 0 1.5-2.5L14 9V3M7.5 15h9',
  lab: 'M4 20V10M10 20V4M16 20v-7M21 20H3', journal: 'M5 3h12a2 2 0 0 1 2 2v16H7a2 2 0 0 1-2-2zM5 18h14M9 8h6M9 12h6', system: 'M4 5h16v5H4zM4 14h16v5H4zM8 7.5v0M8 16.5v0',
  settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4', search: 'M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM20 20l-4.7-4.7', bell: 'M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 21h4',
  star: 'M12 4l2.4 5 5.6.7-4.1 3.8 1.1 5.5-5-2.8-5 2.8 1.100-5.500L4 9.700l5.600-.700z', close: 'M6 6l12 12M18 6L6 18', left: 'M14 6l-6 6 6 6', columns: 'M4 4h16v16H4zM10 4v16M15 4v16', warning: 'M12 4l9 16H3zM12 10v4M12 17v0',
  info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8v0', full: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5', file: 'M12 4v11M7.500 11L12 15.500 16.500 11M4 20h16', copy: 'M9 9h11v11H9zM5 15H4V4h11v1', out: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6', wait: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2',
};
export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('class', 'i'); svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(svg.namespaceURI, 'path');
  path.setAttribute('d', PATHS[name] || PATHS.info); svg.append(path);
  return svg;
}

// ---- data ----
const kept = new Map();
async function call(url, wait, options) {
  let response;
  try { response = await fetch(url, { ...options, signal: AbortSignal.timeout(wait) }); } catch { throw new Error("TradeVex isn't answering. Check that the server is still running."); }
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof body?.detail === 'string' ? body.detail : response.status === 422 ? 'Check the numbers you entered' : `The server had a problem (${response.status})`);
  return body;
}
/** The only way a page writes. It can add to the paper record: scan, paper trade, Claude's view. */
export async function send(action, body = {}) {
  const answer = await call(`/api/terminal/desk/${action}`, 660000, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-TradeVex': '1' }, body: JSON.stringify(body) });
  kept.clear(); return answer;
}
export async function api(name, params = {}, { fresh = 20000 } = {}) {
  const url = `/api/terminal/${name}${Object.keys(params).length ? `?${new URLSearchParams(params)}` : ''}`;
  const old = kept.get(url);
  if (old && performance.now() - old.at < fresh) return old.answer;
  const answer = call(url, 60000);
  kept.set(url, { at: performance.now(), answer });
  answer.catch(() => kept.delete(url));
  return answer;
}

// ---- preferences, kept only in this browser ----
const DEFAULTS = { density: 'comfortable', nav: 'open', start: 'overview', symbol: 'RELIANCE', frame: '1D', kind: 'candles', averages: [50, 200], compare: false, marks: true,
  quant: { bands: true, vwap: true, signals: true, levels: false, lower: 'rsi' }, quantTab: 'indicators', quantPanels: { left: true, side: true, foot: true }, quantSizes: {},
  panels: { left: true, side: true, foot: true }, sizes: {}, watch: ['RELIANCE', 'HDFCBANK', 'TCS', 'INFY', 'ICICIBANK'], columns: null, views: {}, notes: {}, ticks: {}, capital: 100000, seen: '', notify: false, deskView: 'all', deskColumns: {}, heat: 'shares', hero: '1Y' };
let saved = {};
try { saved = JSON.parse(localStorage.getItem('tradevex') || '{}'); } catch { /* start clean */ }
export const prefs = { ...DEFAULTS, ...saved };
export function save(change) {
  Object.assign(prefs, change);
  try { localStorage.setItem('tradevex', JSON.stringify(prefs)); } catch { toast("This browser isn't saving your settings"); }
}
export function resetLayout() { save({ panels: DEFAULTS.panels, sizes: {}, quantPanels: DEFAULTS.quantPanels, quantSizes: {}, quant: DEFAULTS.quant, columns: null, nav: 'open', density: 'comfortable' }); }
export function toggleWatch(symbol) {
  const on = !prefs.watch.includes(symbol);
  save({ watch: on ? [...prefs.watch, symbol] : prefs.watch.filter((s) => s !== symbol) });
  toast(on ? `${symbol} added to your watchlist` : `${symbol} removed from your watchlist`);
  return on;
}
export function star(symbol) {
  const button = h('button', { class: 'star', 'aria-pressed': String(prefs.watch.includes(symbol)), 'aria-label': `Watch ${symbol}`, title: 'Watchlist' }, icon('star'));
  button.addEventListener('click', (e) => { e.stopPropagation(); button.setAttribute('aria-pressed', String(toggleWatch(symbol))); });
  return button;
}

// ---- numbers ----
const bad = (v) => v === null || v === undefined || Number.isNaN(v);
const nf = (digits) => new Intl.NumberFormat('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
const two = nf(2), zero = nf(0), one = nf(1);
export const NONE = '–';
export const price = (v) => (bad(v) ? NONE : two.format(v));
export const whole = (v) => (bad(v) ? NONE : zero.format(v));
export const rupees = (v, digits = 0) => (bad(v) ? NONE : `${v < 0 ? '−' : ''}₹${nf(digits).format(Math.abs(v))}`);
export const crore = (v) => (bad(v) ? NONE : `₹${(v >= 1e9 ? zero : one).format(v / 1e7)} cr`);
export const lakh = (v) => (bad(v) ? NONE : v >= 1e7 ? `${two.format(v / 1e7)} cr` : v >= 1e5 ? `${two.format(v / 1e5)} L` : zero.format(v));
export const percent = (v, digits = 2, sign = true) => (bad(v) ? NONE : `${v > 0 && sign ? '+' : v < 0 ? '−' : ''}${nf(digits).format(Math.abs(v * 100))}%`);
export const times = (v) => (bad(v) ? NONE : `${one.format(v)}×`);
export const tone = (v) => (bad(v) || v === 0 ? '' : v > 0 ? 'up' : 'down');
export const change = (v, digits) => h('span', { class: tone(v) }, percent(v, digits));
const dayFormat = new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' });
const momentFormat = new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' });
export const day = (v) => (v ? dayFormat.format(new Date(v.length === 10 ? `${v}T12:00:00+05:30` : v)) : NONE);
export const moment = (v) => (v ? momentFormat.format(new Date(v)) : NONE);

// ---- parts ----
const TONES = { delayed: 'info', eod: 'good', stale: 'warning', unavailable: 'critical', off: 'off', loading: 'off', checked: 'good', done: 'good', todo: 'off', problem: 'critical', you: 'info', ok: 'good', near: 'warning', breached: 'critical', unknown: 'off' };
export const tag = (state, text) => h('span', { class: `tag ${TONES[state] || state || ''}` }, text);
export const fresh = (f, date) => h('span', { class: `tag ${TONES[f.state]}`, title: date ? `Newest data: ${day(date)}` : '' }, f.state === 'stale' || f.state === 'eod' ? `${day(date)} · ${f.label}` : f.label);
export const panel = (title, { right, flush, attrs } = {}, ...body) => h('section', { class: 'panel', ...attrs }, h('header', {}, h('h2', {}, title), right && h('div', { class: 'right' }, right)), h('div', { class: flush ? 'flush' : 'body' }, body));
export const note = (level, text, right) => h('div', { class: `note ${level}` }, icon(level === 'info' ? 'info' : 'warning'), h('div', {}, text), right && h('div', { class: 'right' }, right));
export const empty = (title, text, action) => h('div', { class: 'empty' }, h('b', {}, title), text && h('div', {}, text), action);
export const bones = (n = 5) => h('div', { class: 'bones', 'aria-label': 'Loading' }, Array.from({ length: n }, (_, i) => h('i', { style: { width: `${92 - ((i * 23) % 46)}%` } })));
export const facts = (rows) => h('dl', { class: 'facts' }, rows.filter(Boolean).map(([k, v, extra]) => h('div', {}, h('dt', {}, k), h('dd', {}, v, extra && h('small', {}, ' ', extra)))));
export const pairs = (rows) => h('dl', { class: 'pairs' }, rows.filter(Boolean).map(([k, v]) => h('div', {}, h('dt', {}, k), h('dd', {}, v))));
export const segments = (options, value, pick, label) => {
  const box = h('div', { class: 'seg', role: 'group', 'aria-label': label });
  const draw = (now) => box.replaceChildren(...options.map(([id, text]) => h('button', { 'aria-pressed': String(id === now), onclick: () => { draw(id); pick(id); } }, text)));
  draw(value); return box;
};
export const tabs = (options, value, pick) => {
  const box = h('div', { class: 'tabs', role: 'tablist' });
  const draw = (now) => box.replaceChildren(...options.map(([id, text]) => h('button', { role: 'tab', 'aria-selected': String(id === now), onclick: () => { draw(id); pick(id); } }, text)));
  draw(value); return box;
};
export function table(columns, rows, { open, caption } = {}) {
  return h('table', { class: 'table' }, caption && h('caption', { class: 'skip' }, caption),
    h('thead', {}, h('tr', {}, columns.map((c) => h('th', { class: c.num && 'num', scope: 'col' }, c.label)))),
    h('tbody', {}, rows.map((r) => {
      const tr = h('tr', { class: open && 'go', tabIndex: open ? 0 : undefined }, columns.map((c) => h('td', { class: `${c.num ? 'num' : ''} ${c.class || ''}` }, c.cell(r))));
      if (open) { tr.addEventListener('click', () => open(r)); tr.addEventListener('keydown', (e) => e.key === 'Enter' && open(r)); }
      return tr;
    })));
}

/** Like replaceChildren, but skips parts that don't apply. */
export const put = (box, ...parts) => box.replaceChildren(...parts.flat(Infinity).filter((p) => p || p === 0));

/** Show bones, then the page part; on failure an explanation and a way to try again. */
export async function fill(box, load, draw, lines) {
  box.replaceChildren(bones(lines));
  const slow = setTimeout(() => box.append(h('p', { class: 'faint', style: { padding: '0 14px 14px' } }, 'Still loading. Just after a start, reading the NSE files takes about 15 seconds.')), 2500);
  try { const made = draw(await load()); put(box, made); } catch (error) {
    console.error(error);
    box.replaceChildren(empty("This couldn't load", error.message, h('button', { class: 'btn', onclick: () => fill(box, load, draw, lines) }, 'Try again')));
  } finally { clearTimeout(slow); }
}

// ---- layers ----
export const layer = () => document.getElementById('layer');
let before = null;
export function openLayer(...nodes) {
  if (!layer().childElementCount) before = document.activeElement;
  layer().replaceChildren(...nodes);
  (nodes.at(-1).querySelector('input, button, [tabindex]') || nodes.at(-1)).focus();
}
export function closeLayer() {
  if (!layer().childElementCount) return false;
  layer().replaceChildren(); before?.focus?.(); before = null; return true;
}
export function drawer(title, body, actions) {
  openLayer(h('div', { class: 'shade', onclick: closeLayer }), h('aside', { class: 'drawer', role: 'dialog', 'aria-modal': 'true', 'aria-label': typeof title === 'string' ? title : 'Details' },
    h('header', {}, title, h('div', { class: 'right' }, actions, h('button', { class: 'btn plain', 'aria-label': 'Close', onclick: closeLayer }, icon('close')))), h('div', { class: 'scroll' }, body)));
}
export function menu(anchor, ...items) {
  const spot = anchor.getBoundingClientRect(), box = h('div', { class: 'menu' }, items);
  openLayer(h('div', { class: 'shade', style: { background: 'transparent' }, onclick: closeLayer }), box);
  box.style.top = `${spot.bottom + 5}px`; box.style.left = `${Math.max(8, Math.min(spot.right - box.offsetWidth, innerWidth - box.offsetWidth - 8))}px`;
}
let clearing;
export function toast(text) {
  document.querySelector('.toast')?.remove(); clearTimeout(clearing);
  const box = h('div', { class: 'toast' }, text); document.body.append(box); document.getElementById('announce').textContent = text;
  clearing = setTimeout(() => box.remove(), 2600);
}
export async function copy(text, done = 'Copied') { try { await navigator.clipboard.writeText(text); toast(done); } catch { toast("The browser didn't allow copying. Select the text instead."); } }
export function keepFile(name, text, type = 'text/csv') {
  const link = h('a', { href: URL.createObjectURL(new Blob([text], { type })), download: name }); link.click(); setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
