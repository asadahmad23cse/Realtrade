// Signals & Trades: every automatic signal and paper trade, with its evidence, costs and outcome.
import { h, api, send, put, prefs, save, icon, tag, panel, note, empty, bones, pairs, segments, tabs, menu, toast, keepFile, change, percent, price, whole, rupees, day, moment, tone, star, NONE } from './core.js';
import { PriceChart } from './chart.js';
import { areaChart, ladder, spread } from './visuals.js';
import { deskData, RULE, TRADE, STANCE, stateOf, soon, chartMarks, chartLevels, assessment, askDesk, newTrade, closeTrade } from './desk.js';
import { openShare } from './pages-market.js';

const GOLD = '#e3bd72', GREY = '#8d94a1';
const taken = (r) => r.trade === 'accepted' && r.status !== 'expired';
const VIEWS = {
  all: ['All signals', () => true, ['state', 'trade', 'day', 'at', 'price', 'stop', 'target', 'rr', 'net', 'claude']],
  active: ['Opportunities', (r) => r.status === 'waiting' && r.to_open, ['trade', 'day', 'at', 'price', 'path', 'stop', 'target', 'rr', 'quantity', 'capital', 'risk', 'claude']],
  auto: ['Automatic trades', (r) => r.origin === 'auto' && taken(r), ['state', 'entry', 'price', 'path', 'quantity', 'capital', 'money', 'net', 'r', 'sessions']],
  manual: ['My paper trades', (r) => r.origin === 'manual', ['state', 'entry', 'price', 'path', 'quantity', 'capital', 'money', 'net', 'r', 'sessions']],
  open: ['Open positions', (r) => r.status === 'open' && r.trade === 'accepted', ['entry', 'price', 'path', 'stop', 'target', 'quantity', 'capital', 'money', 'net', 'r', 'sessions']],
  closed: ['Closed trades', (r) => r.status === 'closed' && r.trade === 'accepted', ['state', 'entry', 'exit', 'reason', 'quantity', 'gross', 'costs', 'money', 'net', 'r', 'sessions', 'ahead']],
  not: ['Not taken', (r) => r.trade !== 'accepted' || r.status === 'expired', ['trade', 'why', 'day', 'at', 'price', 'state', 'net', 'r']],
};
const sum = (r, k) => r.money?.[k] ?? null, cost = (r) => (r.money ? r.money.charges + r.money.slippage : null);
const COLUMNS = {
  state: ['State', (r) => tag(...stateOf(r)), (r) => stateOf(r)[1]], trade: ['Paper money', (r) => tag(...TRADE[r.trade]), (r) => r.trade], day: ['Signal', (r) => day(r.day), (r) => r.day], why: ['Why not', (r) => r.entry_reason || r.reason, (r) => r.entry_reason || r.reason],
  at: ['Signal price', (r) => price(r.close), (r) => r.close, 1, 'Close on the signal day'], entry: ['Bought', (r) => price(r.entry), (r) => r.entry, 1], price: ['Now', (r) => price(r.price), (r) => r.price, 1, 'Newest close, or the sale price'], exit: ['Sold', (r) => price(r.exit), (r) => r.exit, 1], reason: ['Exit', (r) => r.exit_reason || NONE, (r) => r.exit_reason],
  path: ['Stop to target', (r) => ladder({ stop: r.stop, entry: r.entry ?? r.close, target: r.target, price: r.price ?? r.close }, price), (r) => (r.stop && r.price ? (r.price - r.stop) / r.price : null)], stop: ['Stop', (r) => price(r.stop), (r) => r.stop, 1], target: ['Target', (r) => price(r.target), (r) => r.target, 1],
  rr: ['Reward / risk', (r) => (r.planned_reward_risk ? price(r.planned_reward_risk) : NONE), (r) => r.planned_reward_risk, 1, 'Distance to the target divided by distance to the stop'], quantity: ['Shares', (r) => (r.quantity ? whole(r.quantity) : NONE), (r) => r.quantity, 1], capital: ['Capital', (r) => (r.quantity ? rupees(r.quantity * (r.entry ?? r.close)) : NONE), (r) => r.quantity * (r.entry ?? r.close), 1],
  risk: ['At risk', (r) => rupees(r.stop_risk), (r) => r.stop_risk, 1, 'Loss if the stop holds, before costs'], gross: ['Gross', (r) => money(sum(r, 'gross')), (r) => sum(r, 'gross'), 1, 'Before costs'], costs: ['Costs', (r) => rupees(cost(r)), cost, 1, 'Charges, taxes and slippage'], money: ['Net', (r) => money(sum(r, 'net')), (r) => sum(r, 'net'), 1, 'After every cost. Open trades include the cost of selling now.'],
  net: ['Net %', (r) => change(r.net), (r) => r.net, 1, 'After costs'], r: ['R', (r) => h('span', { class: tone(r.r) }, r.r === null ? NONE : `${r.r > 0 ? '+' : ''}${r.r.toFixed(2)}`), (r) => r.r, 1, 'Net result divided by the risk planned at the start. −1 is a full planned loss.'], sessions: ['Days', (r) => whole(r.sessions), (r) => r.sessions, 1, 'Sessions held'],
  ahead: ['Against market', (r) => change(r.ahead), (r) => r.ahead, 1, 'Net result minus the average of the studied shares over the same days'], claude: ['Claude', (r) => (r.assessment ? tag(...STANCE[r.assessment.stance]) : h('span', { class: 'faint' }, 'None')), (r) => r.assessment?.stance],
};
const money = (v) => (v === null ? NONE : h('span', { class: tone(v) }, `${v > 0 ? '+' : v < 0 ? '−' : ''}${rupees(Math.abs(v))}`));

export function signalsPage(page, arg) {
  let data = null, view = VIEWS[prefs.deskView] || prefs.deskView === 'results' ? prefs.deskView : 'all', sort = { key: null, up: false }, q = '', rule = 'all', opened = arg || null, charts = [], gone = false;
  if (arg) view = 'all';
  const strip = h('div', { class: 'deskline' }, bones(2)), body = h('div', { class: 'deskbody' }), bar = h('div', {}), head = h('div', { class: 'top' }), notices = h('div', {});
  page.replaceChildren(h('div', { class: 'desk' }, head, notices, strip, bar, body));
  const drop = () => { charts.forEach((c) => c.destroy()); charts = []; };
  const again = () => load(0);
  async function load(fresh) {
    try { data = await deskData(fresh); if (gone) return; draw(); } catch (e) { if (!gone) body.replaceChildren(empty('Signals couldn’t load', e.message, h('button', { class: 'btn', onclick: again }, 'Try again'))); }
  }
  async function scan(button) { button.disabled = true; button.lastChild.textContent = 'Scanning'; try { toast((await send('scan')).message); } catch (e) { toast(e.message); } load(0); }
  function drawHead() {
    const last = data.scans[0], run = h('button', { class: 'btn', onclick: () => scan(run), disabled: data.state.running }, icon('play'), h('span', {}, data.state.running ? 'Scanning' : 'Scan now'));
    put(head, h('h1', {}, 'Signals & Trades'), h('span', { class: 'chip warning', title: data.proven }, 'Experimental, paper only'), last ? h('span', { class: 'faint' }, `${whole(last.analysed)} shares checked after ${soon(last.day)}. Next scan ${moment(data.next_scan)}.`) : h('span', { class: 'faint' }, `Next scan ${moment(data.next_scan)}`),
      h('div', { class: 'right' }, h('button', { class: 'btn', onclick: () => askDesk('signals', again) }, icon('claude'), 'Claude’s view'), run, h('button', { class: 'btn main', onclick: () => newTrade(prefs.symbol, again) }, icon('plus'), 'Paper trade')));
    put(notices, data.integrity.state === 'problem' && note('critical', `The record was changed: ${data.integrity.text}. Don’t trust these results.`), data.state.problem && note('warning', data.state.problem), data.estimated && data.rows.some((r) => r.close_estimated && r.to_open) && note('info', `Yahoo hasn’t published the official close of ${soon(data.prices_to)} yet, so the last 5-minute price was used. It’s marked in the record.`));
  }
  function drawStrip() {
    const a = data.accounts.auto, f = data.finished, item = (name, value, sub, title) => h('div', { title }, h('span', {}, name), h('b', {}, value), h('small', {}, sub));
    strip.replaceChildren(item('Automatic account', rupees(a.value), a.line.length ? [change(a.value / a.capital - 1), ' since ', day(data.since)] : 'Starts with the first scan'), item('Open now', whole(a.open + data.accounts.manual.open), `${a.waiting + data.accounts.manual.waiting} waiting for the open`), item('At risk', rupees(a.stop_risk), `${percent(a.stop_risk / a.value, 1, false)} of the account if every stop is hit`), item('Signals recorded', whole(data.rows.length), data.since ? `since ${day(data.since)}` : 'None yet'),
      item('Won', f.count ? percent(f.rate, 0, false) : NONE, f.count ? `${f.won} of ${f.count}${f.enough ? '' : ', too few to judge'}` : 'No finished trade yet', 'All finished automatic signals, also those without paper money'), item('Average result', f.count ? change(f.average) : NONE, f.count ? [`${price(f.average_r)} R, `, change(f.ahead), ' against the market'] : 'After costs'), item('Record', data.integrity.text, data.integrity.records ? `${whole(data.integrity.records)} locked entries` : 'Nothing written yet', 'Each entry is chained to the one before, so a later change shows'));
  }
  const counts = () => Object.entries(VIEWS).map(([id, [name, test]]) => [id, `${name} ${data.rows.filter(test).length}`]);
  function drawBar() {
    const find = h('input', { type: 'search', placeholder: 'Share or reason', 'aria-label': 'Search signals', value: q }), rules = h('select', { 'aria-label': 'Strategy', onchange: (e) => { rule = e.target.value; drawTable(); } }, [['all', 'All strategies'], ...Object.entries(RULE)].map(([v, t]) => h('option', { value: v, selected: v === rule }, t)));
    find.addEventListener('input', () => { q = find.value.trim().toLowerCase(); drawTable(); });
    const pick = h('button', { class: 'btn', onclick: () => menu(pick, Object.entries(COLUMNS).map(([k, c]) => h('label', { title: c[4] }, h('input', { type: 'checkbox', checked: columns().includes(k), onchange: (e) => { save({ deskColumns: { ...prefs.deskColumns, [view]: Object.keys(COLUMNS).filter((x) => (x === k ? e.target.checked : columns().includes(x))) } }); drawTable(); } }), c[0]))) }, icon('columns'), 'Columns');
    const out = h('button', { class: 'btn', title: 'For your own use. NSE doesn’t allow passing its prices on.', onclick: saveFile }, icon('file'), 'Save CSV');
    put(bar, tabs([...counts(), ['results', 'Performance']], view, (v) => { view = v; opened = null; sort = { key: null, up: false }; save({ deskView: v }); drawBar(); drawBody(); }), view !== 'results' && h('div', { class: 'filters' }, find, rules, h('div', { class: 'right' }, pick, out)));
  }
  const columns = () => prefs.deskColumns[view] || VIEWS[view][2];
  const chosen = () => {
    const c = COLUMNS[sort.key], list = data.rows.filter((r) => VIEWS[view][1](r) && (rule === 'all' || r.strategy === rule) && (!q || `${r.symbol} ${r.name} ${RULE[r.strategy]} ${r.reason} ${r.entry_reason || ''} ${r.exit_reason || ''} ${r.note || ''}`.toLowerCase().includes(q)));
    const RANK = { accepted: 0, missed: 1, rejected: 2 }; if (!sort.key) list.sort((a, b) => b.day.localeCompare(a.day) || RANK[a.trade] - RANK[b.trade]);
    if (sort.key === 'symbol') list.sort((a, b) => (sort.up ? 1 : -1) * a.symbol.localeCompare(b.symbol)); else if (c) list.sort((a, b) => { const x = c[2](a) ?? null, y = c[2](b) ?? null; return x === null ? 1 : y === null ? -1 : (sort.up ? 1 : -1) * (typeof x === 'string' ? x.localeCompare(y) : x - y); }); return list;
  };
  function saveFile() { const keys = ['id', 'symbol', 'strategy', 'origin', 'day', 'recorded_at', 'trade', 'status', 'reason', 'close', 'limit', 'stop', 'target', 'hold', 'quantity', 'enter_on', 'entry', 'entry_reason', 'exit_day', 'exit', 'exit_reason', 'sessions', 'gross', 'costs', 'net', 'r', 'market', 'worst', 'best'], cell = (v) => { const t = String(v ?? ''); return /[",\n]/.test(t) || (/^[=+@-]/.test(t) && Number.isNaN(+t)) ? `"${/^[=+@-]/.test(t) ? "'" : ''}${t.replace(/"/g, '""')}"` : t; }; keepFile(`tradevex-signals-${data.now.slice(0, 10)}.csv`, [keys.join(','), ...chosen().map((r) => keys.map((k) => cell(r[k])).join(','))].join('\n')); }
  const NONE_YET = { active: ['No signal is waiting', 'New ones appear after the next scan. Some days have none, and that’s normal.'], auto: ['No automatic trade yet', 'The first accepted signal is bought at the next market open.'], manual: ['You have no paper trades', 'Record one to compare your own judgement with the rules.'], open: ['No open position', 'Accepted signals are bought at the next market open.'], closed: ['No closed trade yet', 'Trades close at their stop, target or time limit.'], not: ['Nothing was refused or missed', ''], all: ['No signals recorded yet', 'The first scan runs when the day’s prices are ready.'] };
  function drawTable() {
    drop(); const rows = chosen(), cols = columns(), th = (key, c) => h('th', { scope: 'col', class: c[3] && 'num', title: c[4], 'aria-sort': sort.key === key ? (sort.up ? 'ascending' : 'descending') : undefined }, h('button', { onclick: () => { sort = { key, up: sort.key === key ? !sort.up : key === 'symbol' }; drawTable(); } }, c[0], sort.key === key ? (sort.up ? ' ↑' : ' ↓') : ''));
    if (!rows.length) { const some = data.rows.some(VIEWS[view][1]); body.replaceChildren(h('section', { class: 'panel' }, some ? empty('Nothing matches', 'Loosen the search or the strategy.') : empty(...NONE_YET[view], view === 'manual' && h('button', { class: 'btn', onclick: () => newTrade(prefs.symbol, again) }, 'New paper trade')))); return; }
    const list = h('tbody', {});
    for (const r of rows) {
      const toggle = () => { opened = opened === r.id ? null : r.id; drawTable(); body.querySelector(`[data-id="${CSS.escape(r.id)}"]`)?.focus({ preventScroll: true }); }, on = opened === r.id;
      list.append(h('tr', { class: `go ${on ? 'on' : ''}`, tabIndex: 0, 'data-id': r.id, 'aria-expanded': String(on), onclick: toggle, onkeydown: (e) => { if (e.target !== e.currentTarget) return; if (e.key === 'Enter' || e.key === ' ') { toggle(); e.preventDefault(); } const to = { ArrowDown: 'nextElementSibling', ArrowUp: 'previousElementSibling' }[e.key]; if (to) { let next = e.currentTarget[to]; if (next?.classList.contains('detail')) next = next[to]; next?.focus(); e.preventDefault(); } } },
        h('td', { class: 'turn' }, icon('down')), h('td', { class: 'nowrap' }, h('span', { class: 'sym' }, r.symbol), h('div', { class: 'sub' }, RULE[r.strategy])), cols.map((k) => h('td', { class: COLUMNS[k][3] ? 'num' : 'nowrap' }, COLUMNS[k][1](r)))));
      if (on) list.append(h('tr', { class: 'detail' }, h('td', { colSpan: cols.length + 2 }, detail(r))));
    }
    body.replaceChildren(h('section', { class: 'panel' }, h('div', { class: 'flush' }, h('table', { class: 'table signals' }, h('caption', { class: 'skip' }, VIEWS[view][0]), h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, h('span', { class: 'skip' }, 'Open')), th('symbol', ['Share']), cols.map((k) => th(k, COLUMNS[k])))), list))));
  }
  function detail(r) {
    const box = h('div', { class: 'chart', style: { height: '270px' } }), chart = new PriceChart(box), facts = h('div', {}, bones(4)), steps = h('div', {}, bones(3)); charts.push(chart); chart.change({ kind: 'candles', averages: [50], marks: false, levels: chartLevels(r), name: r.symbol });
    api('candles', { symbol: r.symbol, frame: '1D' }, { fresh: 600000 }).then((d) => { chart.set({ candles: d.candles, actions: d.actions, span: 75 }); chart.trades(chartMarks([r])); }).catch((e) => chart.say(empty('No chart', e.message)));
    const show = (v, unit) => (unit === '%' ? percent(v, 1) : unit === 'x' ? `${price(v)}×` : unit === '#' ? whole(v) : price(v)), m = r.money;
    api('desk/signal', { id: r.id }, { fresh: 15000 }).then((d) => {
      put(facts, d.rule ? [h('h3', {}, 'Why it signalled'), h('ul', { class: 'ticks' }, d.rule.conditions.map((c) => h('li', {}, c))), pairs(d.evidence.map(([k, v, u]) => [k, show(v, u)])), h('p', { class: 'faint' }, d.rule.weakness)] : [h('h3', {}, 'Your reason'), h('p', { class: d.note ? '' : 'faint' }, d.note || 'You gave none.')],
        h('h3', {}, 'Claude'), r.assessment ? assessment(r.assessment) : h('p', { class: 'faint' }, r.to_open ? ['No view saved. ', h('button', { class: 'link', onclick: () => askDesk('signals', again) }, 'Ask before the open')] : 'No view was saved before the open, so none can be added.'));
      steps.replaceChildren(h('ol', { class: 'steps' }, d.steps.map((s) => h('li', {}, h('b', {}, s.text), h('span', {}, s.detail), h('small', {}, s.at.length > 10 ? moment(s.at) : day(s.at))))));
    }).catch((e) => facts.replaceChildren(empty('Details couldn’t load', e.message)));
    const limits = [['Signal price', price(r.close)], r.limit && ['Highest price paid', price(r.limit)], ['Stop', price(r.stop)], ['Target', price(r.target)], ['Time limit', r.hold ? `${r.hold} sessions` : 'None'], ['Shares', r.quantity ? whole(r.quantity) : 'None'], r.stop_risk && ['At risk', rupees(r.stop_risk)]];
    const result = r.net === null ? null : [h('h3', {}, r.status === 'closed' ? 'Result' : 'If sold now'), pairs([['Before costs', m ? [money(m.gross), ' ', change(r.gross)] : change(r.gross)], ['Charges and taxes', m ? rupees(m.charges, 2) : percent(-r.costs)], m && ['Slippage', rupees(m.slippage, 2)], r.dividends ? ['Dividends per share', rupees(r.dividends, 2)] : null, ['After costs', h('b', {}, m ? [money(m.net), ' ', change(r.net)] : change(r.net))], r.r !== null && ['In planned risk (R)', COLUMNS.r[1](r)], r.ahead !== null && ['Against the average share', change(r.ahead)], ['Lowest and highest while held', [change(r.worst, 1), ' / ', change(r.best, 1)]]])];
    return h('div', { class: 'opened' }, h('div', { class: 'see' }, box), h('div', {}, facts), h('div', {}, h('h3', {}, 'Plan'), pairs(limits), result), h('div', {}, h('h3', {}, 'What happened'), steps, h('p', { class: 'faint' }, r.trade === 'accepted' ? '' : r.trade === 'missed' ? 'Found after the open, so it never counts in the results.' : 'The risk engine refused paper money. The signal is still followed to its end.'),
      h('div', { class: 'buttons' }, star(r.symbol), h('button', { class: 'btn', onclick: () => openShare(r.symbol) }, 'Open chart'), r.origin === 'manual' && r.trade === 'accepted' && (r.status === 'open' || r.to_open) && !r.close_on && h('button', { class: 'btn', onclick: () => closeTrade(r, again) }, r.status === 'open' ? 'Sell at next open' : 'Cancel before the open'))));
  }

  // ---- performance ----
  function drawResults() {
    drop(); let who = 'auto'; const curve = h('div', {}), f = data.finished, done = data.rows.filter((r) => r.status === 'closed' && r.trade !== 'missed' && r.origin === 'auto');
    const drawCurve = () => { const a = data.accounts[who], line = a.line.map((p) => [Date.parse(p.day) / 1000, p.value / a.capital - 1]); if (line.length < 2) { curve.replaceChildren(empty('The line starts with the second session', `The account began on ${data.since ? day(data.since) : 'the first scan'} with ${rupees(a.capital)}.`)); return; } const b = data.benchmark, base = b[0]?.[1]; curve.replaceChildren(areaChart([{ name: who === 'auto' ? 'Automatic account' : 'My paper trades', color: GOLD, points: line }, ...(base ? [{ name: 'Nifty 500', color: GREY, points: b.map(([d, v]) => [Date.parse(d) / 1000, v / base - 1]) }] : [])], { format: (v) => percent(v, 1), height: 270, line: 0, label: 'Account against the Nifty 500 since the start' })); };
    const cell = (s, k, make, few) => (s && s.count ? (few && !s.enough ? h('span', { class: 'faint' }, 'Too few') : make(s[k])) : NONE), row = (name, k, make, few, hint) => h('tr', { title: hint }, h('td', {}, name), Object.keys(data.strategies).flatMap((id) => [h('td', { class: 'num' }, cell(data.strategies[id].forward, k, make, few)), h('td', { class: 'num old' }, cell(data.replay?.strategies[id]?.all, k, make))]));
    const ids = Object.keys(data.strategies);
    const compare = h('table', { class: 'table compare' }, h('thead', {}, h('tr', {}, h('th', {}, ''), ids.map((id) => h('th', { colSpan: 2, class: 'num' }, RULE[id]))), h('tr', {}, h('th', {}, 'Each signal, after costs'), ids.flatMap(() => [h('th', { class: 'num' }, 'New'), h('th', { class: 'num old', title: 'Old prices, already used in earlier tests' }, '2013–26')]))), h('tbody', {}, row('Finished signals', 'count', whole), row('Won', 'rate', (v) => percent(v, 0, false), true), row('Average result', 'average', change, true), row('Average in planned risk (R)', 'average_r', price, true), row('Against the average share', 'ahead', change, true, 'The fair test: what the same days gave a typical share'), row('Strength of evidence (t)', 't', price, true, 'Above 3 is needed'), row('Sessions held', 'sessions', (v) => whole(v)), row('Worst', 'worst', change)));
    const gates = h('div', { class: 'gates' }, ids.map((id) => h('div', {}, h('h3', {}, RULE[id]), data.strategies[id].gate.map((g) => h('div', { class: 'gate' }, tag(g.passed ? 'done' : 'todo', g.name), h('span', { class: 'num' }, g.now === null ? NONE : g.name.startsWith('Ahead') ? percent(g.now) : `${g.need > 3 ? whole(g.now) : price(g.now)} of ${g.need}`))))));
    const score = data.claude.score.filter((s) => s.count);
    body.replaceChildren(h('div', { class: 'grid c21 flat' }, panel('Account against the market', { right: segments([['auto', 'Automatic'], ['manual', 'Mine']], who, (v) => { who = v; drawCurve(); }, 'Account') }, curve),
      panel('How finished signals ended', {}, done.length ? [h('div', { class: 'faint' }, 'In planned risk (R), after costs'), spread(done.map((r) => r.r).filter((v) => v !== null), 0.5, (v) => v.toFixed(1), 'Results in units of planned risk'), pairs(Object.entries(f.reasons).map(([k, n]) => [k, whole(n)])), pairs([['Typical lowest point while held', change(f.typical_low, 1)], ['Typical highest point', change(f.typical_high, 1)]])] : empty('No finished signal yet', 'Pullbacks last up to 10 sessions, so the first results come within two weeks.'))),
    panel('Rules: new results beside the old replay', { flush: true, right: 'Old results can reject a rule but never prove it' }, compare, h('p', { class: 'faint pad' }, `No rule passed on old prices: none beat the average share with enough certainty. New results are shown from 30 finished signals on. Every signal counts here, also those without paper money.`)),
    h('div', { class: 'grid c21 flat' }, panel('What a rule must reach before you may consider trusting it', { right: 'Fixed on 2 Jan 2027' }, gates), panel('Claude’s views, scored', { right: h('button', { class: 'btn', onclick: () => askDesk('signals', again) }, 'Add a view') }, score.length ? pairs(score.map((s) => [STANCE[s.stance][1], s.enough ? [change(s.ahead), ` against the market, ${s.count} signals`] : `${s.count} finished, 30 needed`])) : empty('No scored view yet', 'Views are saved before the open and compared with the result later. That shows whether Claude adds anything.')))); drawCurve();
  }
  function drawBody() { if (view === 'results') drawResults(); else drawTable(); }
  function draw() { drawHead(); drawStrip(); drawBar(); drawBody(); if (arg) { body.querySelector('tr.on')?.scrollIntoView({ block: 'start' }); arg = null; } }
  body.append(bones(8)); load(30000);
  const timer = setInterval(async () => { if (document.hidden || !data || opened || document.activeElement?.matches('input, textarea, select') || document.querySelector('#layer')?.childElementCount) return; const d = await deskData(60000).catch(() => null); if (d && !gone && d !== data && JSON.stringify([d.rows, d.state]) !== JSON.stringify([data.rows, data.state])) { data = d; draw(); } }, 60000);
  return () => { gone = true; clearInterval(timer); drop(); };
}
