import { h, api, prefs, save, icon, tag, day, price, change, moment, closeLayer, openLayer, menu, empty, layer, toast } from './core.js';
import { overviewPage } from './overview.js';
import { signalsPage } from './signals.js';
import { marketPage, quantPage, scannerPage, companyPage, openShare, go, shares } from './pages-market.js';
import { portfolioPage, riskPage, experimentPage, researchPage, journalPage, systemPage, settingsPage } from './pages-work.js';
import { claudePage } from './claude.js';

const PAGES = [['Workspace'], ['overview', 'Overview', overviewPage], ['signals', 'Signals & Trades', signalsPage], ['market', 'Market', marketPage], ['quant', 'Quant terminal', quantPage], ['scanner', 'Scanner', scannerPage], ['Intelligence'], ['company', 'Company', companyPage], ['claude', 'Claude', claudePage], ['Paper trading'], ['portfolio', 'Paper account', portfolioPage], ['risk', 'Risk', riskPage], ['Research'], ['experiment', 'Results experiment', experimentPage], ['lab', 'Research lab', researchPage], ['journal', 'Journal', journalPage], ['System'], ['system', 'Data and health', systemPage], ['settings', 'Settings', settingsPage]];
const real = PAGES.filter((p) => p.length > 1), $ = (id) => document.getElementById(id);
let leave = null, status = null;

const apply = () => { document.documentElement.dataset.density = prefs.density; document.documentElement.dataset.nav = prefs.nav; };
function route() {
  const [id, arg] = location.hash.replace(/^#\/?/, '').split('/'), entry = real.find((p) => p[0] === id);
  if (!entry) { history.replaceState(null, '', `#/${real.some((p) => p[0] === prefs.start) ? prefs.start : 'overview'}`); return route(); }
  $('tape').hidden = id === 'overview'; closeLayer(); leave?.(); leave = null; const page = $('page'); page.scrollTop = 0; document.title = `${entry[1]} · TradeVex`;
  for (const a of document.querySelectorAll('.nav-item[href]')) if (a.hash === `#/${id}`) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  const symbol = arg ? (id === 'signals' ? decodeURIComponent(arg) : decodeURIComponent(arg).toUpperCase()) : undefined;
  leave = (id === 'settings' ? settingsPage(page, { apply, pages: real }) : entry[2](page, symbol)) || null; return undefined;
}

function nav() {
  $('nav').replaceChildren(...PAGES.map(([id, name]) => (name ? h('a', { class: 'nav-item', href: `#/${id}`, title: name }, icon(id), h('span', {}, name)) : h('div', { class: 'nav-group' }, id))),
    h('div', { class: 'nav-end' }, h('button', { class: 'nav-item', 'aria-label': 'Collapse or expand the menu', onclick: () => { save({ nav: prefs.nav === 'open' ? 'closed' : 'open' }); apply(); } }, icon('left'), h('span', {}, 'Collapse'))));
}

function header() {
  const clock = h('b', {}), time = new Intl.DateTimeFormat('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }), tickNow = () => { clock.textContent = time.format(new Date()); };
  tickNow(); setInterval(tickNow, 5000);
  $('header').replaceChildren(h('a', { class: 'brand', href: '#/overview' }, h('img', { src: '/static/terminal/mark.svg', alt: '' }), h('span', {}, 'Trade', h('b', {}, 'Vex'))), h('button', { class: 'search', onclick: palette }, icon('search'), h('span', {}, 'Search shares and pages'), h('kbd', {}, 'Ctrl K')),
    h('div', { class: 'head-right' }, h('div', { class: 'head-item head-mid', id: 'phase' }), h('div', { class: 'head-item head-mid' }, clock, 'IST'), h('div', { class: 'head-item head-wide', title: 'Real orders are blocked in code' }, h('span', { class: 'chip' }, 'Paper only')), h('button', { class: 'head-item head-mid', id: 'data', onclick: (e) => sources(e.currentTarget) }, tag('off', 'Checking data')), h('button', { class: 'head-item', id: 'alerts', 'aria-label': 'Alerts', onclick: (e) => alerts(e.currentTarget) }, icon('bell'))));
}
/** Latest index values, standing still. The overview has its own, larger set. */
async function tape() {
  try { const d = await api('indices', {}, { fresh: 60000 }); if (d.error) throw new Error(d.error); $('tape').replaceChildren(...d.indices.map((q) => h('span', { title: `${q.source}, ${day(q.date)}` }, q.name, h('b', {}, price(q.value)), change(q.change))), tag('off', `Yahoo, ${day(d.indices[0].date)}`)); } catch { $('tape').replaceChildren(tag('off', 'Index prices aren’t available now')); }
}
async function refresh() {
  try {
    status = await api('status', {}, { fresh: 0 }); const m = status.market, tone = { open: 'good', auction: 'info', 'pre-open': 'info' }[m.phase] || 'off';
    $('phase').replaceChildren(tag(tone, h('span', {}, 'NSE ', h('b', {}, m.label.toLowerCase())))); $('phase').title = `Next open: ${moment(m.next_open)}`;
    const used = status.sources.filter((s) => s.date || s.state === 'loading' || s.state === 'unavailable').slice(0, 2), worst = ['unavailable', 'stale', 'loading', 'delayed', 'eod'].map((s) => used.find((x) => x.state === s)).find(Boolean);
    $('data').replaceChildren(tag({ unavailable: 'critical', stale: 'warning', loading: 'off', delayed: 'info', eod: 'good' }[worst?.state], worst ? { unavailable: 'Data missing', stale: `Data ${worst.label}`, loading: 'Loading data', delayed: 'Delayed prices', eod: `Prices to ${day(worst.date)}` }[worst.state] : 'No data'));
    const unread = status.events.filter((e) => e.at > prefs.seen), n = status.alerts.length + unread.length; $('alerts').replaceChildren(icon('bell'), n ? h('span', { class: 'count' }, n) : ''); $('alerts').setAttribute('aria-label', `${status.alerts.length} alerts, ${unread.length} new events`); announce(unread);
    return used.some((s) => s.state === 'loading');
  } catch { $('data').replaceChildren(tag('critical', 'Server not answering')); status = null; return true; }
}
const sources = (at) => status && menu(at, h('div', { class: 'text' }, 'No live prices are connected. Each source keeps its own date.'), status.sources.map((s) => h('button', { onclick: () => go('system') }, h('span', { style: { flex: 1 } }, s.name), tag({ delayed: 'info', eod: 'good', stale: 'warning', unavailable: 'critical' }[s.state] || 'off', s.date ? `${day(s.date)}` : s.label))));
/** Desktop notices for new signals and trades, only after a person turned them on. */
let told = null;
function announce(unread) { const fresh = unread.filter((e) => told && !told.has(e.id)); told = new Set(unread.map((e) => e.id)); if (prefs.notify && 'Notification' in window && Notification.permission === 'granted') for (const e of fresh.slice(0, 3)) { const n = new Notification(`TradeVex: ${e.text}`, { body: `${e.detail}. Paper only.`, tag: e.id }); n.onclick = () => { focus(); go(e.signal ? `signals/${encodeURIComponent(e.signal)}` : 'signals'); }; } }
const notices = () => h('label', {}, h('input', { type: 'checkbox', checked: prefs.notify, onchange: async (e) => { const box = e.target, on = box.checked && 'Notification' in window && await Notification.requestPermission() === 'granted'; if (box.checked && !on) toast('The browser didn’t allow notifications'); box.checked = on; save({ notify: on }); } }), 'Desktop notices for signals and trades');
const happened = () => { const since = prefs.seen; if (status.events.length) save({ seen: status.events[0].at }); setTimeout(refresh, 0); return status.events.slice(0, 6).map((e) => h('button', { class: e.at > since ? 'unread' : '', onclick: () => go(e.signal ? `signals/${encodeURIComponent(e.signal)}` : 'signals') }, h('div', {}, e.text, h('div', { class: 'faint' }, `${e.detail} · ${moment(e.at)}`)))); };
const alerts = (at) => status && menu(at, status.alerts.length ? status.alerts.map((a) => h('button', { onclick: () => go(a.page) }, h('div', {}, tag(a.level, a.text), h('div', { class: 'faint', style: { 'max-width': '320px' } }, a.detail)))) : empty('No alerts'), h('button', { onclick: () => go(status.next_action.page) }, h('div', {}, tag('info', `Next: ${status.next_action.text}`), status.next_action.when && h('div', { class: 'faint' }, moment(status.next_action.when)))), ...happened(), notices());

function palette() {
  if (document.querySelector('.palette')) return;
  const input = h('input', { type: 'text', placeholder: 'Share, company or page', role: 'combobox', 'aria-expanded': 'true', 'aria-controls': 'found', 'aria-label': 'Search' }), list = h('ul', { id: 'found', role: 'listbox' }); let rows = [], found = [], at = 0;
  const commands = [...real.map(([id, name]) => ({ name, hint: 'Page', icon: id, run: () => go(id) })), { name: prefs.density === 'compact' ? 'Use comfortable spacing' : 'Use compact spacing', hint: 'Display', icon: 'settings', run: () => { save({ density: prefs.density === 'compact' ? 'comfortable' : 'compact' }); apply(); closeLayer(); route(); } }];
  const draw = () => {
    const q = input.value.trim().toUpperCase(), score = (r) => (r.symbol === q ? 0 : r.symbol.startsWith(q) ? 1 : r.name.toUpperCase().startsWith(q) ? 2 : 3);
    const match = q ? rows.filter((r) => r.symbol.includes(q) || r.name.toUpperCase().includes(q)).sort((a, b) => score(a) - score(b) || a.turnover_rank - b.turnover_rank).slice(0, 8) : prefs.watch.slice(0, 5).map((s) => rows.find((r) => r.symbol === s)).filter(Boolean);
    found = [...match.map((r) => ({ name: r.symbol, sub: r.name, hint: 'Chart', icon: 'market', run: () => openShare(r.symbol), other: () => go(`company/${encodeURIComponent(r.symbol)}`) })), ...commands.filter((c) => !q || c.name.toUpperCase().includes(q))]; at = 0; paint();
  };
  const choose = (f, other) => { closeLayer(); (other && f.other ? f.other : f.run)(); };
  const paint = () => { list.replaceChildren(...(found.length ? found.map((f, i) => h('li', { role: 'option', id: `f${i}`, 'aria-selected': String(i === at), onclick: () => choose(f), onpointermove: () => { if (at !== i) { at = i; for (const [n, el] of [...list.children].entries()) el.setAttribute('aria-selected', String(n === at)); } } }, icon(f.icon), h('span', {}, f.name, ' ', h('span', { class: 'faint' }, f.sub)), h('span', { class: 'right' }, f.hint))) : [empty('Nothing found', 'Use an NSE symbol, such as TATASTEEL.')])); input.setAttribute('aria-activedescendant', `f${at}`); list.children[at]?.scrollIntoView({ block: 'nearest' }); };
  input.addEventListener('input', draw); input.addEventListener('keydown', (e) => { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { at = (at + (e.key === 'ArrowDown' ? 1 : -1) + found.length) % (found.length || 1); paint(); e.preventDefault(); } else if (e.key === 'Enter' && found[at]) { e.preventDefault(); choose(found[at], e.shiftKey); } });
  openLayer(h('div', { class: 'shade', onclick: closeLayer }), h('div', { class: 'palette', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Search' }, input, list, h('div', { class: 'foot' }, h('span', {}, 'Enter: chart'), h('span', {}, 'Shift + Enter: company page')))); input.focus(); draw(); shares().then((d) => { rows = d.rows; draw(); }).catch(() => {});
}

addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); palette(); } else if (e.key === 'Escape') closeLayer(); else if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); palette(); } else if (e.key === 'Tab' && layer().childElementCount) { // keep the focus inside an open dialog
    const all = [...layer().querySelectorAll('button, input, a[href], select, textarea, [tabindex="0"]')]; if (!all.length) return; const first = all[0], last = all.at(-1); if (e.shiftKey && document.activeElement === first) { last.focus(); e.preventDefault(); } else if (!e.shiftKey && document.activeElement === last) { first.focus(); e.preventDefault(); }
  }
});
addEventListener('hashchange', route);
apply(); nav(); header(); route(); tape(); setInterval(tape, 300000);
(async function watch() { const soon = document.hidden && status ? false : await refresh(); setTimeout(watch, soon ? 3000 : 60000); }());
