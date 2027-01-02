import { h, api, fill, put, prefs, save, star, icon, panel, table, change, percent, price, whole, crore, lakh, times, rupees, day, moment, tag, fresh, empty, bones, note, facts, pairs, segments, tabs, drawer, menu, toast, keepFile, tone, NONE } from './core.js';
import { PriceChart, lineChart, spark } from './chart.js';
import { askClaude } from './claude.js';
import { QUANT_TABS, signalConsole, indicatorsTab, quantTab, levelLines } from './quant.js';

export const go = (path) => { location.hash = `#/${path}`; };
export const openShare = (symbol) => { save({ symbol }); go(`market/${encodeURIComponent(symbol)}`); };
export const shares = async () => api('scanner', {}, { fresh: 600000 });

// ---- overview ----
const mover = (title, rows, third = 'change') => panel(title, { flush: true }, rows.length ? table([
  { label: 'Share', cell: (r) => [h('span', { class: 'sym', title: r.flags.join(', ') }, r.symbol), ' ', r.flags.length ? h('small', { class: 'warn' }, 'Check') : h('small', {}, r.name)], class: 'cut' }, { label: 'Close', num: true, cell: (r) => price(r.close) },
  third === 'change' ? { label: 'Volume', num: true, cell: (r) => times(r.relative_volume) } : { label: 'Volume', num: true, cell: (r) => h('b', { class: 'strong' }, times(r.relative_volume)) }, { label: 'Change', num: true, cell: (r) => change(r.change) }], rows, { open: (r) => openShare(r.symbol) }) : empty('No prices'));

export function overviewPage(page) {
  const strip = h('div', { class: 'grid strip' }), rest = h('div', {}), sectors = h('div', {}), when = h('span', {});
  page.replaceChildren(h('div', { class: 'top' }, h('h1', {}, 'Overview'), when), strip, rest);
  strip.append(...Array.from({ length: 6 }, () => h('div', { class: 'quote' }, bones(3))));
  const indices = api('indices', {}, { fresh: 60000 });
  indices.then((d) => {
    when.replaceChildren(d.error ? '' : h('span', { class: 'faint' }, `Indices: Yahoo, ${d.old_answer ? 'last good answer, ' : ''}${d.indices[0]?.source || ''}`));
    strip.replaceChildren(...(d.error ? [h('div', { class: 'quote', style: { 'grid-column': '1/-1' } }, empty('Index prices aren’t available', d.error, h('button', { class: 'btn', onclick: () => overviewPage(page) }, 'Try again')))] : d.indices.map((q) => h('div', { class: 'quote', title: `${q.source}, ${day(q.date)}` }, h('div', { class: 'soft' }, q.name), h('div', { class: 'line' }, h('div', {}, h('div', { class: 'v' }, price(q.value)), change(q.change)), spark(q.recent)), q.fresh.state === 'stale' && fresh(q.fresh, q.date)))));
  }).catch((e) => strip.replaceChildren(h('div', { class: 'quote', style: { 'grid-column': '1/-1' } }, empty('Index prices aren’t available', e.message))));
  fill(sectors, () => indices, (d) => { if (!d.sectors.length) return empty('Sector prices aren’t available', d.error); const most = Math.max(...d.sectors.map((s) => Math.abs(s.change)), 0.005); return h('div', { class: 'bars' }, d.sectors.map((s) => [h('span', {}, s.name), h('div', { class: 'track', title: `${s.name}: ${percent(s.change)} on the day, ${percent(s.month)} in a month` }, h('i', { class: s.change < 0 ? 'neg' : 'pos', style: { width: `${(Math.abs(s.change) / most) * 48}%` } })), h('span', { class: `num ${tone(s.change)}` }, percent(s.change))])); });
  fill(rest, () => api('overview', {}, { fresh: 60000 }), (d) => {
    const b = d.breadth, total = b.up + b.down + b.flat, p = d.portfolio, r = d.routine, study = d.experiment;
    const shown = r.running ? r.items.filter((i) => i.today) : r.items.slice(0, 6);
    return [h('div', { class: 'grid c3' },
      panel(r.running ? 'Do today' : 'Before the experiment can start', { right: h('a', { href: '#/experiment' }, 'Open') }, shown.length ? h('ul', { class: 'list' }, shown.map((i) => h('li', {}, tag(i.status || 'todo', ''), h('div', { class: 'grow' }, i.item, h('small', {}, i.when || i.detail))))) : empty('Nothing to do today')),
      panel('Market breadth', { right: fresh(d.fresh, d.date) }, h('div', { class: 'split', role: 'img', 'aria-label': `${b.up} rose, ${b.down} fell, ${b.flat} unchanged` }, h('i', { style: { flex: b.up, background: 'var(--up-mark)' } }), h('i', { style: { flex: b.flat || 0.01, background: 'var(--line-strong)' } }), h('i', { style: { flex: b.down, background: 'var(--down-mark)' } })),
        h('p', {}, h('b', { class: 'up' }, `${b.up} rose`), h('span', { class: 'faint' }, `  ·  ${b.flat} unchanged  ·  `), h('b', { class: 'down' }, `${b.down} fell`), h('span', { class: 'faint' }, ` of the ${total} most traded`)), lineChart(b.history.map(([t, v]) => [t, v]), { format: (v) => percent(v, 0, false), label: 'Share of companies rising each day', middle: 0.5 }), pairs([['Above their 200-day average', percent(b.above_200, 0, false)], ['New 1-year highs / lows', `${b.new_highs} / ${b.new_lows}`]])),
      panel('Sectors', { right: 'NSE indices, latest day' }, sectors)),
    h('div', { class: 'grid c3' }, mover('Largest rises', d.gainers), mover('Largest falls', d.losers), mover('Unusual volume', d.active, 'volume')),
    h('div', { class: 'grid c3' },
      panel('Paper account', { right: h('a', { href: '#/portfolio' }, 'Open') }, p.traded ? facts([['Value', rupees(p.value)], ['Today', percent(p.daily_pnl_pct / 100)], ['Total', percent(p.total_return_pct / 100)], ['Open positions', whole(p.open_positions)], ['Drawdown', percent(p.current_drawdown_pct / 100)], ['Invested', percent(p.invested_pct / 100, 1, false)]]) : [h('p', { class: 'strong' }, p.message), h('p', { class: 'soft' }, p.connected ? `${rupees(p.starting_capital)} of paper money, all in cash. No trading rule has passed testing, so nothing trades.` : 'Start the dashboard with main.py to load it.')]),
      panel('Results experiment', { right: h('a', { href: '#/experiment' }, 'Open') }, h('p', { class: 'strong' }, study.state === 'not registered' ? 'Not registered' : { running: 'Running on paper', ended: 'Finished', problem: 'Stopped' }[study.state]), h('p', { class: 'soft' }, study.message), study.seasons.length ? pairs(study.seasons.slice(-2).map((s) => [`Quarter to ${day(s.season)}`, `${s.recorded} of ${s.companies} recorded`])) : null),
      panel('Coming ex-dates', { right: 'Most traded shares' }, d.coming.length ? h('ul', { class: 'list' }, d.coming.map((a) => h('li', {}, h('a', { class: 'sym', href: `#/company/${encodeURIComponent(a.symbol)}` }, a.symbol), h('div', { class: 'grow soft cut', title: a.text }, a.text), h('span', { class: 'faint nowrap' }, day(a.ex_date))))) : empty('None in the saved files', `The files end on ${day(d.date)}, so later dates are missing.`), h('p', { class: 'faint', style: { 'margin-top': '6px' } }, 'Results dates need an allowed source. None is connected.')))];
  }, 9);
}

// ---- market terminal ----
/** The market page and the quant terminal share one workspace. The quant terminal swaps in its own side panel, tabs and chart tools. */
export const quantPage = (page, symbol) => marketPage(page, symbol, true);
export function marketPage(page, symbol = prefs.symbol, quant = false) {
  const panels = quant ? 'quantPanels' : 'panels', sizes = quant ? 'quantSizes' : 'sizes'; let study = null, signals = {}, frameStudy = null;
  const on = { ...prefs[panels] }, work = h('div', { class: `work ${quant ? 'quant' : ''}` }); let now = symbol, list = prefs.list || 'watch', query = '', lower = quant ? prefs.quantTab : 'actions', details = null, ask = 0, rows = [];
  const hero = h('section', { class: 'w-hero' }), recent = {};
  const layout = () => { for (const n of ['left', 'side', 'foot']) { work.classList.toggle(`no-${n}`, !on[n]); if (prefs[sizes][n] && on[n]) work.style.setProperty(`--${n}`, `${prefs[sizes][n]}px`); else work.style.removeProperty(`--${n}`); } };
  const grip = (name, axis, sign, low, high) => {
    const el = h('div', { class: `grip ${axis}`, role: 'separator', tabIndex: 0, 'aria-label': `Resize ${name} panel`, 'aria-orientation': axis === 'x' ? 'vertical' : 'horizontal' });
    const size = (v) => { save({ [sizes]: { ...prefs[sizes], [name]: Math.round(Math.max(low, Math.min(high, v))) } }); layout(); }, current = () => (axis === 'x' ? el.parentElement.offsetWidth : el.parentElement.offsetHeight);
    el.addEventListener('pointerdown', (e) => { el.setPointerCapture(e.pointerId); const from = axis === 'x' ? e.clientX : e.clientY, was = current(), move = (m) => size(was + sign * ((axis === 'x' ? m.clientX : m.clientY) - from)); el.addEventListener('pointermove', move); el.addEventListener('pointerup', () => el.removeEventListener('pointermove', move), { once: true }); });
    el.addEventListener('keydown', (e) => { const d = { ArrowLeft: -16, ArrowRight: 16, ArrowUp: -16, ArrowDown: 16 }[e.key]; if (d) { size(current() + sign * d); e.preventDefault(); } }); return el;
  };
  // left: list of shares
  const picks = h('div', { class: 'scroll', role: 'listbox', 'aria-label': 'Shares' }), find = h('input', { type: 'search', placeholder: 'Filter shares', 'aria-label': 'Filter shares' });
  const drawPicks = () => {
    const q = query.toUpperCase(), chosen = q ? rows.filter((r) => r.symbol.includes(q) || r.name.toUpperCase().includes(q)) : list === 'watch' ? prefs.watch.map((s) => rows.find((r) => r.symbol === s) || { symbol: s, name: 'Not in the newest file', flags: [] }) : rows.filter((r) => r.studied).sort(list === 'rise' ? (a, b) => b.change - a.change : (a, b) => a.turnover_rank - b.turnover_rank);
    picks.replaceChildren(...(chosen.length ? chosen.slice(0, 120).map((r) => h('button', { class: 'pick', role: 'option', 'aria-selected': String(r.symbol === now), 'data-symbol': r.symbol, onclick: () => choose(r.symbol) }, h('span', { class: 'sym cut' }, r.symbol), recent[r.symbol]?.length > 1 && spark(recent[r.symbol]), h('span', { class: 'num' }, price(r.close)), h('span', { class: 'sub cut' }, quant && signals[r.symbol] && h('small', { class: `mark ${signals[r.symbol]}`, title: 'The model’s latest signal. It hasn’t passed testing.' }, signals[r.symbol]), r.name || crore(r.turnover_median)), h('span', { class: `num ${tone(r.change)}` }, percent(r.change)))) : [empty(q ? 'No share matches' : 'Your watchlist is empty', q ? 'Search uses NSE symbols and the names known here.' : 'Use the star beside any share.')]));
    readSignals(chosen.slice(0, 20).map((r) => r.symbol).filter((s) => !(s in signals)));
  };
  const readSignals = (names) => { if (!names.length) return; for (const s of names) signals[s] = null; api('signals', { symbols: names.join(',') }, { fresh: 600000 }).then((d) => { Object.assign(signals, d.signals); Object.assign(recent, d.recent); drawPicks(); }).catch(() => {}); };
  find.addEventListener('input', () => { query = find.value.trim(); drawPicks(); });
  picks.addEventListener('keydown', (e) => { const d = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (!d) return; const all = [...picks.querySelectorAll('.pick')], next = all[all.indexOf(document.activeElement) + d]; if (next) { next.focus(); choose(next.dataset.symbol); } e.preventDefault(); });
  const left = h('section', { class: 'w-left' }, h('div', { class: 'w-head' }, segments([['watch', 'Watchlist'], ['busy', 'Most traded'], ['rise', 'Rising']], list, (v) => { list = v; save({ list: v }); find.value = query = ''; drawPicks(); }, 'List'), find), picks, grip('left', 'x', 1, 180, 460));
  // centre: chart
  const box = h('div', { class: 'chart' }), chart = new PriceChart(box), origin = h('div', { class: 'faint cut w-origin' });
  chart.change({ kind: prefs.kind, averages: prefs.averages, marks: prefs.marks, ...(quant ? { ...prefs.quant, levels: null } : {}) });
  const frames = segments([['5m', '5m'], ['15m', '15m'], ['1h', '1h'], ['1D', '1D'], ['1W', '1W']], prefs.frame, (v) => { save({ frame: v }); loadChart(); }, 'Bar length');
  const tools = h('button', { class: 'btn plain', onclick: () => menu(tools, ...[['Candles', 'kind'], ['Compare with Nifty 500', 'compare'], ['Dividends and splits', 'marks']].map(([text, key]) => h('label', {}, h('input', { type: 'checkbox', checked: key === 'kind' ? prefs.kind === 'candles' : prefs[key], onchange: (e) => { const v = key === 'kind' ? (e.target.checked ? 'candles' : 'line') : e.target.checked; save({ [key]: v }); if (key === 'compare') loadChart(); else chart.change({ [key]: v }); } }), text)),
    ...(quant ? [['Bollinger bands', 'bands'], ['VWAP (intraday bars)', 'vwap'], ['Model signals (daily)', 'signals'], ['Stop and target', 'levels']] : []).map(([text, key]) => h('label', {}, h('input', { type: 'checkbox', checked: prefs.quant[key], onchange: (e) => { save({ quant: { ...prefs.quant, [key]: e.target.checked } }); dress(); } }), text)), ...[20, 50, 200].map((n) => h('label', {}, h('input', { type: 'checkbox', checked: prefs.averages.includes(n), onchange: (e) => { const v = e.target.checked ? [...prefs.averages, n].sort((a, b) => a - b) : prefs.averages.filter((x) => x !== n); save({ averages: v }); chart.change({ averages: v }); } }), `${n}-bar average`))) }, 'Indicators');
  const dress = () => chart.change({ ...prefs.quant, signals: prefs.quant.signals && prefs.frame === '1D', lower: prefs.quant.lower === 'score' && prefs.frame !== '1D' ? 'rsi' : prefs.quant.lower, levels: prefs.quant.levels && study ? levelLines(study) : null });
  const below = quant && h('select', { 'aria-label': 'Chart below the price', onchange: (e) => { save({ quant: { ...prefs.quant, lower: e.target.value } }); dress(); } }, [['rsi', 'RSI'], ['macd', 'MACD'], ['score', 'Model score (daily)'], ['none', 'Nothing below']].map(([v, t]) => h('option', { value: v, selected: v === prefs.quant.lower }, t)));
  const toggle = (name, text) => h('button', { class: 'btn plain', 'aria-pressed': String(on[name]), title: `Show or hide ${text}`, onclick: (e) => { on[name] = !on[name]; save({ [panels]: { ...on } }); e.currentTarget.setAttribute('aria-pressed', String(on[name])); layout(); } }, text);
  const middle = h('section', { class: 'w-chart' }, h('div', { class: 'w-head' }, frames, below, tools, h('span', { style: { flex: 1 } }), toggle('left', 'List'), toggle('side', quant ? 'Signal' : 'Details'), toggle('foot', quant ? 'Analysis' : 'Records'), h('button', { class: 'btn plain', 'aria-label': 'Full screen', title: 'Full screen', onclick: () => (document.fullscreenElement ? document.exitFullscreen() : middle.requestFullscreen()) }, icon('full'))), origin, box);
  const side = h('section', { class: 'w-side' }), sideBody = h('div', { class: 'scroll' }); side.append(grip('side', 'x', -1, 220, 520), sideBody);
  const footBody = h('div', { class: 'scroll' }), foot = h('section', { class: 'w-foot' }, grip('foot', 'y', -1, 110, 520), tabs(quant ? [...QUANT_TABS, ['actions', 'Dividends and splits'], ['notes', 'My notes']] : [['actions', 'Dividends and splits'], ['trades', 'Paper trades'], ['notes', 'My notes']], lower, (v) => { lower = v; if (quant) save({ quantTab: v }); drawFoot(); }), footBody);
  async function loadChart() {
    const mine = ++ask, frame = prefs.frame, daily = frame.startsWith('1D') || frame === '1W'; chart.say(h('div', { style: { width: '260px' } }, bones(4))); origin.textContent = '';
    try {
      const [d, bench] = await Promise.all([api('candles', { symbol: now, frame }, { fresh: daily ? 600000 : 60000 }), prefs.compare && frame === '1D' ? api('benchmark', {}, { fresh: 3600000 }).catch(() => null) : null]);
      if (mine !== ask) return;
      if (!d.candles.length) { chart.say(empty(`No ${frame} prices for ${now}`, d.error, h('div', { style: { display: 'flex', gap: '8px' } }, h('button', { class: 'btn', onclick: loadChart }, 'Try again'), !daily && h('button', { class: 'btn main', onclick: () => frames.children[3].click() }, 'Show daily chart')))); return; }
      chart.change({ compare: !!bench?.line }); chart.set({ candles: d.candles, actions: d.actions, intraday: !daily, benchmark: bench?.line }); if (quant) { frameStudy = null; dress(); if (study) chart.study(lines(study)); if (lower === 'indicators') drawFoot(); } origin.replaceChildren(fresh(d.fresh, d.date), h('span', { title: d.source }, `  ${d.source}`));
      if (prefs.compare && !bench?.line) toast(frame === '1D' ? 'Nifty 500 prices aren’t available now' : 'Comparing works on the 1D chart');
    } catch (e) { if (mine === ask) chart.say(empty('The chart couldn’t load', e.message, h('button', { class: 'btn', onclick: loadChart }, 'Try again'))); }
  }
  const lines = (d) => ({ marks: d.console.marks, scores: d.console.score_line });
  function drawFoot() {
    if (quant && QUANT_TABS.some(([id]) => id === lower)) {
      const mine = now, frame = prefs.frame;
      if (lower === 'indicators') { frameStudy ||= api('indicators', { symbol: mine, frame }, { fresh: 120000 }); fill(footBody, () => frameStudy, (d) => (mine === now && frame === prefs.frame ? indicatorsTab(d) : null), 4); return; }
      fill(footBody, () => api('quant', { symbol: mine }, { fresh: 600000 }), (d) => (mine === now ? quantTab(lower, d) : null), 4); return;
    }
    if (lower === 'notes') { const text = h('textarea', { rows: 6, 'aria-label': `Notes on ${now}`, placeholder: `Notes on ${now}. Saved only in this browser.` }); text.value = prefs.notes[now] || ''; text.addEventListener('input', () => save({ notes: { ...prefs.notes, [now]: text.value } })); footBody.replaceChildren(h('div', { style: { padding: '10px 12px' } }, text)); return; }
    if (!details) { footBody.replaceChildren(bones(3)); return; }
    footBody.replaceChildren(lower === 'actions' ? actionsTable(details.actions) : tradesTable(details.paper));
  }
  const range = (name, low, high, at) => h('div', { class: 'stat span-bar' }, h('span', {}, name), h('div', { class: 'rail', role: 'img', 'aria-label': `${name}: ${price(low)} to ${price(high)}, now ${price(at)}` }, h('i', { style: { left: `${high > low ? Math.max(0, Math.min(1, (at - low) / (high - low))) * 100 : 50}%` } })), h('div', { class: 'ends' }, h('span', {}, price(low)), h('span', {}, price(high))));
  const stat = (name, value, wide) => h('div', { class: `stat ${wide ? 'wide' : ''}` }, h('span', {}, name), h('b', {}, value));
  function drawHero(d) {
    const who = h('div', { class: 'who' }, star(d.symbol), h('div', {}, h('h1', {}, d.symbol), h('small', {}, d.close ? `${d.name || 'NSE share'} · NSE ${d.series}` : 'NSE')));
    if (!d.close) { hero.replaceChildren(who, h('div', { class: 'last' }, h('b', { class: 'faint' }, NONE))); return; }
    const moved = d.close - d.close / (1 + d.change);
    put(hero, who, h('div', { class: 'last' }, h('b', {}, price(d.close)), h('span', { class: `move ${tone(d.change)}` }, `${moved < 0 ? '▼ −' : moved > 0 ? '▲ +' : ''}${price(Math.abs(moved))}  ${percent(d.change)}`)), range('Day', d.low, d.high, d.close), d.from_low !== null && d.from_high !== null && range('1 year of closes', d.close / (1 + d.from_low), d.close / (1 + d.from_high), d.close),
      stat('Volume', `${lakh(d.volume)} (${times(d.relative_volume)})`), stat('Traded value', crore(d.turnover)), stat('Volatility', percent(d.volatility, 0, false), true), stat('1 month', change(d.month, 1), true), stat('Size rank', whole(d.turnover_rank), true));
  }
  function drawSide(d) {
    put(sideBody,
      d.flags.length ? h('div', { class: 'sidebox' }, h('h2', {}, 'Check first'), d.flags.map((f) => h('div', {}, tag('stale', f)))) : null,
      h('div', { class: 'sidebox' }, h('h2', {}, 'Experiment group'), checkList(d.checks)),
      h('div', { class: 'sidebox' }, h('h2', {}, 'Measured'), pairs([['1 month', change(d.month)], ['1 year', change(d.year)], ['From 1-year high', percent(d.from_high, 1)], ['Volume vs normal', times(d.relative_volume)], ['Yearly swing (volatility)', percent(d.volatility, 0, false)], ['Normal daily value', crore(d.turnover_median)]])),
      h('div', { class: 'sidebox' }, h('h2', {}, 'Claude'), h('p', { class: 'soft' }, 'No saved opinion. Claude isn’t connected.'), h('button', { class: 'btn', style: { 'margin-top': '8px' }, onclick: () => askClaude(d.name || d.symbol) }, icon('claude'), 'Get a prompt')),
      h('div', { class: 'sidebox', style: { display: 'flex', gap: '8px', 'flex-wrap': 'wrap' } }, h('a', { class: 'btn main', href: `#/quant/${encodeURIComponent(d.symbol)}` }, 'Quant terminal'), h('a', { class: 'btn', href: `#/company/${encodeURIComponent(d.symbol)}` }, 'Company page'), h('a', { class: 'btn', href: `#/risk/${encodeURIComponent(d.symbol)}` }, 'Plan size')));
  }
  function choose(next) {
    now = next; save({ symbol: next }); study = frameStudy = null; history.replaceState(null, '', `#/${quant ? 'quant' : 'market'}/${encodeURIComponent(next)}`); document.title = `${next} · TradeVex`; details = null;
    drawHero({ symbol: next }); chart.change({ name: next }); for (const b of picks.querySelectorAll('.pick')) b.setAttribute('aria-selected', String(b.dataset.symbol === next));
    loadChart(); drawFoot(); sideBody.replaceChildren(bones(8));
    api('company', { symbol: next }, { fresh: 600000 }).then((d) => { if (now !== next) return; details = d; drawHero(d); if (!quant) drawSide(d); if (!quant || lower === 'actions') drawFoot(); }).catch((e) => { if (now !== next) return; if (!quant) sideBody.replaceChildren(empty(`No details for ${next}`, e.message)); details = { actions: [], paper: [] }; if (!quant || lower === 'actions') drawFoot(); });
    if (quant) fill(sideBody, () => api('quant', { symbol: next }, { fresh: 600000 }), (d) => { if (now !== next) return null; study = d; if (chart.bars.length) chart.study(lines(d)); dress(); return signalConsole(d); }, 8);
  }
  work.append(hero, left, middle, side, foot); layout(); page.replaceChildren(work); choose(symbol); picks.replaceChildren(bones(8));
  shares().then((d) => { rows = d.rows; drawPicks(); }).catch((e) => picks.replaceChildren(empty('Shares couldn’t load', e.message)));
  return () => chart.destroy();
}
const checkList = (checks) => h('ul', { class: 'list' }, checks.map((c) => h('li', {}, tag(c.passed === null ? 'you' : c.passed ? 'done' : 'problem', ''), h('div', { class: 'grow' }, c.rule, h('small', {}, `${c.passed === null ? 'Unknown' : c.passed ? 'Yes' : 'No'}. ${c.detail}`)))));
const actionsTable = (rows) => (rows.length ? table([{ label: 'Ex-date', cell: (r) => day(r.ex_date), class: 'nowrap' }, { label: 'Type', cell: (r) => ({ dividend: 'Dividend', split: 'Split or bonus', scheme: 'Restructuring', other: 'Other' })[r.kind] }, { label: 'Notice', cell: (r) => r.text }, { label: 'Per share', num: true, cell: (r) => (r.dividend ? rupees(r.dividend, 2) : NONE) }], rows) : empty('None in the saved NSE bulletins', 'The files cover the last three calendar years.'));
export const tradesTable = (rows) => (rows.length ? table([{ label: 'Opened', cell: (r) => moment(r.timestamp) }, { label: 'Share', cell: (r) => r.asset }, { label: 'Side', cell: (r) => r.signal }, { label: 'Entry', num: true, cell: (r) => price(r.entry_price) }, { label: 'Exit', num: true, cell: (r) => price(r.close_price) }, { label: 'Result', num: true, cell: (r) => (r.pnl_pct === null ? 'Open' : change(r.pnl_pct / 100)) }], rows) : empty('No paper trades yet', 'No trading rule has passed testing, so nothing trades.'));

// ---- scanner ----
const COLUMNS = {
  close: ['Close', (r) => price(r.close)], change: ['Day', (r) => change(r.change)], week: ['1 week', (r) => change(r.week, 1)], month: ['1 month', (r) => change(r.month, 1)], quarter: ['3 months', (r) => change(r.quarter, 1)], year: ['1 year', (r) => change(r.year, 1)],
  momentum: ['Momentum', (r) => change(r.momentum, 1), 'Return from 12 months ago to 1 month ago'], relative_volume: ['Volume', (r) => times(r.relative_volume), 'Today’s volume against the median of the 20 days before'], volume: ['Shares traded', (r) => lakh(r.volume)],
  turnover_median: ['Daily value', (r) => crore(r.turnover_median), 'Median value traded per day, six months'], turnover_rank: ['Rank', (r) => whole(r.turnover_rank), 'By median daily value'], volatility: ['Volatility', (r) => percent(r.volatility, 0, false), 'Yearly, from the last 60 days'], from_high: ['From high', (r) => percent(r.from_high, 1), 'Below the highest close of one year'], from_low: ['From low', (r) => percent(r.from_low, 1)],
};
const USUAL = ['close', 'change', 'relative_volume', 'month', 'momentum', 'from_high', 'turnover_median'];
const START = { q: '', group: 'studied', flags: 'all', value: 0, sort: 'turnover_rank', up: true };
export function scannerPage(page) {
  let view = { ...START, ...prefs.scan }, all = [], shown = [], height = 0; const columns = () => prefs.columns || USUAL;
  const count = h('span', { class: 'faint', role: 'status' }), when = h('span', {}), scroll = h('div', { class: 'scroll', tabIndex: -1 }), q = h('input', { type: 'search', placeholder: 'Symbol or name', 'aria-label': 'Search shares', value: view.q });
  const body = h('tbody', {}), head = h('tr', {}), note_ = h('div', {});
  const keep = (c) => { view = { ...view, ...c }; save({ scan: view }); apply(); };
  const group = segments([['studied', 'Top 500'], ['watch', 'Watchlist'], ['all', 'All shares']], view.group, (v) => keep({ group: v }), 'Group');
  const checks = h('select', { 'aria-label': 'Warnings', onchange: (e) => keep({ flags: e.target.value }) }, [['all', 'With or without warnings'], ['clean', 'No warnings'], ['flagged', 'Only with warnings']].map(([v, t]) => h('option', { value: v, selected: v === view.flags }, t)));
  const value = h('select', { 'aria-label': 'Daily value', onchange: (e) => keep({ value: +e.target.value }) }, [[0, 'Any daily value'], [1e8, 'Over ₹10 cr a day'], [1e9, 'Over ₹100 cr a day'], [5e9, 'Over ₹500 cr a day']].map(([v, t]) => h('option', { value: v, selected: v === view.value }, t)));
  q.addEventListener('input', () => keep({ q: q.value }));
  function apply() {
    const s = view.q.trim().toUpperCase();
    shown = all.filter((r) => (view.group === 'all' || (view.group === 'watch' ? prefs.watch.includes(r.symbol) : r.studied)) && (!s || r.symbol.includes(s) || r.name.toUpperCase().includes(s)) && (view.flags === 'all' || (view.flags === 'clean') === !r.flags.length) && (r.turnover_median ?? 0) >= view.value);
    const k = view.sort, sign = view.up ? 1 : -1; shown.sort((a, b) => (a[k] ?? null) === null ? 1 : (b[k] ?? null) === null ? -1 : sign * (typeof a[k] === 'string' ? a[k].localeCompare(b[k]) : a[k] - b[k]));
    count.textContent = `${whole(shown.length)} shares`; header(); scroll.scrollTop = 0; rows();
  }
  function header() {
    const th = (key, text, hint, num) => h('th', { class: num && 'num', scope: 'col', title: hint, 'aria-sort': view.sort === key ? (view.up ? 'ascending' : 'descending') : undefined }, h('button', { onclick: () => keep({ sort: key, up: view.sort === key ? !view.up : key === 'symbol' || key === 'turnover_rank' }) }, text, view.sort === key ? (view.up ? ' ↑' : ' ↓') : ''));
    head.replaceChildren(h('th', { scope: 'col' }, h('span', { class: 'skip' }, 'Watch')), th('symbol', 'Share'), ...columns().map((c) => th(c, COLUMNS[c][0], COLUMNS[c][2], true)), h('th', { scope: 'col' }, 'Status'));
  }
  const make = (r) => h('tr', { class: 'go', tabIndex: 0, onclick: () => inspect(r), onkeydown: (e) => {
    if (e.target !== e.currentTarget) return; if (e.key === 'Enter') inspect(r); const to = { ArrowDown: 'nextElementSibling', ArrowUp: 'previousElementSibling' }[e.key]; if (to) { e.preventDefault(); const at = shown.indexOf(r) + (e.key === 'ArrowDown' ? 1 : -1); if (shown[at]) { const y = at * height; if (y < scroll.scrollTop) scroll.scrollTop = y; if (y + height * 2.5 > scroll.scrollTop + scroll.clientHeight) scroll.scrollTop = y + height * 2.5 - scroll.clientHeight; rows(); body.querySelector(`[data-i="${at}"]`)?.focus({ preventScroll: true }); } } }, 'data-i': shown.indexOf(r) },
    h('td', { style: { width: '34px' } }, star(r.symbol)), h('td', { class: 'nowrap' }, h('span', { class: 'sym' }, r.symbol), ' ', h('small', {}, r.name)), columns().map((c) => h('td', { class: 'num' }, COLUMNS[c][1](r))), h('td', { class: 'nowrap' }, r.flags.length ? tag('stale', r.flags[0] + (r.flags.length > 1 ? ` +${r.flags.length - 1}` : '')) : r.studied ? tag('you', 'Can be studied') : tag('off', 'Outside the top 500')));
  function rows() { // only the visible rows exist, so 2,600 shares stay quick
    if (!shown.length) { body.replaceChildren(h('tr', {}, h('td', { colSpan: columns().length + 3 }, empty(view.group === 'watch' && !prefs.watch.length ? 'Your watchlist is empty' : 'No shares match', 'That can be a correct answer. Loosen a filter to see more.', h('button', { class: 'btn', onclick: () => { view = { ...START }; save({ scan: view }); scannerPage(page); } }, 'Clear filters'))))); return; }
    if (!height) { body.replaceChildren(make(shown[0])); height = body.firstChild.getBoundingClientRect().height || 34; }
    const from = Math.max(0, Math.floor(scroll.scrollTop / height) - 8), to = Math.min(shown.length, from + Math.ceil(scroll.clientHeight / height) + 20), space = (n) => h('tr', { 'aria-hidden': 'true' }, h('td', { colSpan: columns().length + 3, style: { height: `${n * height}px`, padding: 0, border: 0 } }));
    body.replaceChildren(...[from && space(from), ...shown.slice(from, to).map(make), to < shown.length && space(shown.length - to)].filter(Boolean));
  }
  let waiting; scroll.addEventListener('scroll', () => { cancelAnimationFrame(waiting); waiting = requestAnimationFrame(() => { const held = document.activeElement?.dataset?.i; rows(); if (held) body.querySelector(`[data-i="${held}"]`)?.focus({ preventScroll: true }); }); });
  const resized = new ResizeObserver(() => { if (shown.length) { height = 0; rows(); } }); resized.observe(scroll);
  const pick = h('button', { class: 'btn', onclick: () => menu(pick, Object.entries(COLUMNS).map(([k, [t, , hint]]) => h('label', { title: hint }, h('input', { type: 'checkbox', checked: columns().includes(k), onchange: (e) => { save({ columns: Object.keys(COLUMNS).filter((c) => (c === k ? e.target.checked : columns().includes(c))) }); header(); rows(); } }), t))) }, icon('columns'), 'Columns');
  const views = h('button', { class: 'btn', onclick: () => { const name = h('input', { placeholder: 'Name this view', 'aria-label': 'View name' }); const keepIt = () => { if (!name.value.trim()) return; save({ views: { ...prefs.views, [name.value.trim()]: { view, columns: columns() } } }); toast('View saved'); document.querySelector('.shade')?.click(); }; name.addEventListener('keydown', (e) => e.key === 'Enter' && keepIt());
    menu(views, h('div', { class: 'text', style: { display: 'flex', gap: '6px' } }, name, h('button', { class: 'btn', style: { width: 'auto' }, onclick: keepIt }, 'Save')), Object.entries(prefs.views).map(([n, v]) => h('div', { style: { display: 'flex' } }, h('button', { onclick: () => { save({ scan: v.view, columns: v.columns }); document.querySelector('.shade')?.click(); scannerPage(page); } }, n), h('button', { style: { width: 'auto' }, 'aria-label': `Delete ${n}`, onclick: (e) => { const rest = { ...prefs.views }; delete rest[n]; save({ views: rest }); e.currentTarget.parentElement.remove(); } }, icon('close'))))); } }, 'Saved views');
  const out = h('button', { class: 'btn', title: 'For your own use. NSE doesn’t allow passing its prices on.', onclick: () => { const keys = ['symbol', 'name', ...columns()], cell = (v) => { const t = String(v ?? ''); return /[",\n]/.test(t) || /^[=+@-]/.test(t) && Number.isNaN(+t) ? `"${t.replace(/"/g, '""')}"` : t; }; keepFile(`tradevex-${when.dataset.day}.csv`, [keys.concat('warnings').join(','), ...shown.map((r) => [...keys.map((k) => cell(r[k])), cell(r.flags.join('; '))].join(','))].join('\n')); } }, icon('file'), 'Save CSV');
  page.replaceChildren(h('div', { class: 'scan' }, h('div', { class: 'top' }, h('h1', {}, 'Scanner'), count, when, h('div', { class: 'right' }, views, pick, out)), h('div', { class: 'filters' }, group, q, checks, value), note_, scroll)); scroll.append(bones(14));
  shares().then((d) => { all = d.rows; when.dataset.day = d.date; when.replaceChildren(fresh(d.fresh, d.date)); note_.replaceChildren(note('info', d.notice)); scroll.replaceChildren(h('table', { class: 'table' }, h('caption', { class: 'skip' }, 'NSE shares'), h('thead', {}, head), body)); apply(); }).catch((e) => scroll.replaceChildren(empty('Shares couldn’t load', e.message, h('button', { class: 'btn', onclick: () => scannerPage(page) }, 'Try again'))));
  return () => resized.disconnect();
}
function inspect(r) {
  const box = h('div', {}); drawer(h('div', {}, h('h2', { style: { margin: 0 } }, r.symbol), h('span', { class: 'faint' }, r.name)), box, star(r.symbol));
  fill(box, () => api('company', { symbol: r.symbol }, { fresh: 600000 }), (d) => [h('section', {}, h('span', { style: { 'font-size': '20px', 'font-weight': 600 } }, price(d.close)), ' ', change(d.change), h('div', {}, fresh(d.fresh, d.date))), d.flags.length ? h('section', {}, h('h2', {}, 'Check first'), d.flags.map((f) => h('div', {}, tag('stale', f)))) : null, h('section', {}, h('h2', {}, 'Could the experiment study it?'), checkList(d.checks)),
    h('section', {}, h('h2', {}, 'Returns'), pairs([['1 week', change(d.week)], ['1 month', change(d.month)], ['3 months', change(d.quarter)], ['1 year', change(d.year)], ['Momentum (12 to 1 months)', change(d.momentum)]])), h('section', { style: { display: 'flex', gap: '8px', 'flex-wrap': 'wrap' } }, h('button', { class: 'btn main', onclick: () => { document.querySelector('.shade').click(); openShare(r.symbol); } }, 'Open chart'), h('a', { class: 'btn', href: `#/company/${encodeURIComponent(r.symbol)}` }, 'Company page'), h('button', { class: 'btn', onclick: () => askClaude(r.name || r.symbol) }, 'Ask Claude'))]);
}

// ---- company ----
export function companyPage(page, symbol = prefs.symbol) {
  save({ symbol }); const box = h('div', { class: 'chart', style: { height: '300px', flex: 'none' } }), chart = new PriceChart(box), head = h('div', { class: 'top' }, star(symbol), h('h1', {}, symbol)), figures = h('div', { class: 'body' }), profile = h('div', {}), about = h('div', {}), actions = h('div', { class: 'flush' }), paper = h('div', {}); chart.change({ kind: 'line', averages: [200], marks: true });
  const title = (t, right) => h('header', {}, h('h2', {}, t), right && h('div', { class: 'right' }, right));
  page.replaceChildren(head, h('div', { class: 'grid c21' }, h('section', { class: 'panel' }, title('Price', h('a', { href: `#/market/${encodeURIComponent(symbol)}` }, 'Open full chart')), box), h('section', { class: 'panel' }, title('Measured', 'NSE files'), figures)), h('div', { class: 'grid c21' }, h('section', { class: 'panel' }, title('Quarterly results', 'Yahoo, unofficial'), h('div', { class: 'flush' }, profile)), h('section', { class: 'panel' }, title('About'), h('div', { class: 'body' }, about))), h('div', { class: 'grid c21' }, h('section', { class: 'panel' }, title('Dividends, splits and bonuses', 'NSE bulletins'), actions), h('section', { class: 'panel' }, title('TradeVex records'), h('div', { class: 'body' }, paper))));
  const load = () => { chart.say(h('div', { style: { width: '240px' } }, bones(4))); api('candles', { symbol, frame: '1D' }, { fresh: 600000 }).then((d) => chart.set({ candles: d.candles, actions: d.actions, span: 260 })).catch((e) => chart.say(empty('No daily prices', e.message))); }; load();
  const main = api('company', { symbol }, { fresh: 600000 });
  main.then((d) => head.append(h('span', { class: 'soft' }, d.name), h('span', { style: { 'font-size': '16.5px', 'font-weight': 600 } }, price(d.close)), change(d.change), fresh(d.fresh, d.date))).catch(() => {});
  head.append(h('div', { class: 'right', style: { order: 9 } }, h('a', { class: 'btn', href: `#/quant/${encodeURIComponent(symbol)}` }, 'Quant terminal'), h('a', { class: 'btn', href: `#/risk/${encodeURIComponent(symbol)}` }, 'Plan size'), h('button', { class: 'btn', onclick: () => askClaude(symbol) }, icon('claude'), 'Ask Claude')));
  fill(figures, () => main, (d) => [pairs([['1 month', change(d.month)], ['1 year', change(d.year)], ['From 1-year high', percent(d.from_high, 1)], ['Volatility, yearly', percent(d.volatility, 0, false)], ['Normal daily value', `${crore(d.turnover_median)}, rank ${whole(d.turnover_rank)}`], ['Above 200-day average', d.above_200 === null ? 'Unknown' : d.above_200 ? 'Yes' : 'No']]), d.flags.map((f) => h('div', { style: { 'margin-top': '8px' } }, tag('stale', f)))]);
  fill(actions, () => main, (d) => actionsTable(d.actions)); fill(paper, () => main, (d) => [h('h3', {}, 'Experiment group'), checkList(d.checks), h('h3', { style: { 'margin-top': '12px' } }, 'Paper trades'), d.paper.length ? tradesTable(d.paper) : h('p', { class: 'soft' }, 'None'), prefs.notes[symbol] && [h('h3', { style: { 'margin-top': '12px' } }, 'My notes'), h('p', { style: { 'white-space': 'pre-wrap' } }, prefs.notes[symbol])]]);
  const yahoo = api('profile', { symbol }, { fresh: 3600000 }).then((d) => { if (d.error) throw new Error(d.error); return d; });
  fill(profile, () => yahoo, (d) => { const money = d.currency === 'INR' ? crore : whole; return d.quarters.length ? [table([{ label: 'Quarter to', cell: (r) => day(r.period_end) }, { label: 'Revenue', num: true, cell: (r) => money(r.revenue) }, { label: 'Operating profit', num: true, cell: (r) => money(r.operating_income) }, { label: 'Margin', num: true, cell: (r) => (r.revenue && r.operating_income !== null ? percent(r.operating_income / r.revenue, 1, false) : NONE) }, { label: 'Net profit', num: true, cell: (r) => money(r.net_income) }, { label: 'EPS', num: true, cell: (r) => price(r.eps) }], d.quarters), h('p', { class: 'faint', style: { padding: '9px 14px' } }, `Read on ${moment(d.fetched_at)}. Quarters can be missing. Yahoo doesn’t say when each figure became public, so don’t use them in a past-date test.`)] : empty('No quarterly figures', 'Yahoo has none for this company.'); });
  fill(about, () => yahoo, (d) => { const f = d.figures, site = /^https?:\/\//.test(d.website || '') ? d.website : null; return [h('p', { class: 'strong' }, d.name), h('p', { class: 'soft' }, [d.sector, d.industry].filter(Boolean).join(' · ') || 'Sector unknown'), pairs([['Market value', crore(f.market_cap)], ['Price / earnings', price(f.pe)], ['Price / book', price(f.pb)], ['Return on equity', percent(f.roe, 1, false)], ['Debt / equity', f.debt_to_equity === null ? NONE : percent(f.debt_to_equity / 100, 0, false)], ['Dividend yield', f.dividend_yield_percent === null ? NONE : percent(f.dividend_yield_percent / 100, 2, false)], ['Held by promoters and insiders', percent(f.promoters_and_insiders, 1, false)], ['Held by institutions', percent(f.institutions, 1, false)]]), d.summary && h('details', { style: { 'margin-top': '8px' } }, h('summary', {}, 'Business description'), h('p', { class: 'soft', style: { 'margin-top': '6px' } }, d.summary)), h('p', { class: 'faint', style: { 'margin-top': '8px' } }, `Yahoo, ${moment(d.fetched_at)}. `, h('a', { href: `https://www.nseindia.com/get-quotes/equity?symbol=${encodeURIComponent(symbol)}`, target: '_blank', rel: 'noopener noreferrer' }, 'Official filings on NSE'), site && [' · ', h('a', { href: site, target: '_blank', rel: 'noopener noreferrer' }, 'Company site')])]; });
  return () => chart.destroy();
}
