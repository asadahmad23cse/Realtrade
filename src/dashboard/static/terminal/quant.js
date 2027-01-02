// The quant terminal's signal panel and analysis tabs. Every number comes from the server's calculations on real prices.
import { h, price, rupees, percent, whole, lakh, change, tag, fresh, day, pairs, facts, table, segments, note, icon, empty, NONE } from './core.js';
import { lineChart, svg } from './chart.js';
import { askClaude } from './claude.js';

export const QUANT_TABS = [['indicators', 'Indicators'], ['levels', 'Volume and levels'], ['statistics', 'Statistics'], ['backtest', 'Backtest']];
const SIDE = { BUY: 'good', SELL: 'critical', HOLD: 'off' }, fixed = (v, n = 2) => (v === null || v === undefined ? NONE : `${v < 0 ? '−' : ''}${Math.abs(v).toFixed(n)}`);
const box = (title, ...body) => h('div', { class: 'sidebox' }, h('h2', {}, title), body);
const why = (text) => h('p', { class: 'faint why' }, text);

export const levelLines = (d) => { const l = d.console.levels; return [{ name: 'Target', price: l.target, kind: 'target' }, { name: 'Close', price: l.entry, kind: 'entry' }, { name: 'Stop', price: l.stop, kind: 'stop' }].filter((x) => x.price > 0); };

/** A bar to the right for plus and to the left for minus. */
const push = (value, most) => h('div', { class: 'track' }, value ? h('i', { class: value > 0 ? 'pos' : 'neg', style: { width: `${Math.min(50, (Math.abs(value) / most) * 50)}%` } }) : null);

// ---- signal ----
function record(title, r, buy) {
  if (!r.count) return h('div', { class: 'record' }, h('b', {}, title), h('p', { class: 'soft' }, 'This signal has no finished case in the last three years. A new one needs five sessions before it counts.'));
  return h('div', { class: 'record' }, h('div', { class: 'line' }, h('b', {}, title), h('span', { class: 'faint' }, `${r.count} times`)),
    h('div', { class: 'range', role: 'img', 'aria-label': `Right ${whole(r.rate * 100)}%. True rate likely ${whole(r.low * 100)} to ${whole(r.high * 100)}%.` }, h('i', { class: 'span', style: { left: `${r.low * 100}%`, width: `${(r.high - r.low) * 100}%` } }), h('i', { class: 'mid' }), h('i', { class: 'dot', style: { left: `${r.rate * 100}%` } })),
    pairs([[buy ? 'Price rose after' : 'Price fell after', `${r.right} of ${r.count} (${whole(r.rate * 100)}%)`], ['Likely true rate', `${whole(r.low * 100)}–${whole(r.high * 100)}%`], ['Average next week', change(r.average)], ['Any week in this share', change(r.usual)], ['Edge after costs', change(r.edge_after_costs)]]));
}
function marketTest(t) {
  if (!t) return note('warning', 'This signal hasn’t been tested across the market, so treat it as a description only.');
  const gap = `Across ${whole(t.companies)} traded shares, BUY signals ${t.BUY.ahead >= 0 ? 'beat' : 'trailed'} the group by ${percent(Math.abs(t.BUY.ahead), 2, false)} in the next week. Costs are ${percent(t.round_trip_cost, 2, false)}.`;
  return note(t.passed ? 'info' : 'warning', [h('b', {}, t.passed ? 'Passed its first market test. ' : 'Failed its market test. '), gap, t.passed ? ' It still needs a forward test.' : ' Don’t trade on it.']);
}
/** A half-circle of ticks: red for SELL, grey for HOLD, green for BUY, with a needle at the score. */
function dial(c) {
  const most = 1.5, half = 88, at = (v) => Math.PI * (1 - (Math.max(-most, Math.min(most, v)) + most) / (2 * most)), spot = (a, r) => [120 + r * Math.cos(a), 112 - r * Math.sin(a)], ticks = 61, score = c.score ?? 0;
  const line = (a, from, to, color, width, opacity = 1) => { const [x1, y1] = spot(a, from), [x2, y2] = spot(a, to); return svg('line', { x1, y1, x2, y2, stroke: color, 'stroke-width': width, 'stroke-linecap': 'round', opacity }); };
  const marks = Array.from({ length: ticks }, (_, i) => { const v = -most + (2 * most * i) / (ticks - 1), zone = v < -c.threshold ? 'SELL' : v > c.threshold ? 'BUY' : 'HOLD'; return line(at(v), half, half + (i % 10 ? 11 : 16), { SELL: '#ee5261', HOLD: '#8b919c', BUY: '#17b98b' }[zone], 2.2, zone === c.side ? 1 : 0.38); });
  return svg('svg', { viewBox: '0 0 240 128', class: 'meter-dial', role: 'img', 'aria-label': `${c.score === null ? 'No signal' : c.side}. Score ${fixed(c.score)}. Below −${c.threshold} is SELL and above ${c.threshold} is BUY.` }, ...marks, ...(c.score === null ? [] : [line(at(score), half - 15, half + 19, '#050608', 7), line(at(score), half - 14, half + 18, '#f7dfab', 3)]),
    svg('text', { x: 120, y: 92, class: `call ${c.side}` }, c.score === null ? 'None' : c.side), svg('text', { x: 120, y: 112 }, 'model signal'), svg('text', { x: 20, y: 127 }, 'SELL'), svg('text', { x: 220, y: 127 }, 'BUY'));
}
export function signalConsole(d) {
  const c = d.console, most = Math.max(1, ...c.factors.map((f) => Math.abs(f.value ?? 0))), r = d.statistics.regime, l = c.levels, quiet = c.factors.every((f) => !f.weight), state = r && r.states.reduce((a, b) => (b.chance > a.chance ? b : a));
  return [h('div', { class: 'sidebox' }, h('div', { class: 'line' }, h('h2', {}, 'Signal'), fresh(d.fresh, d.date)),
    dial(c),
    h('div', { class: 'tiles' }, [['Score', fixed(c.score)], ['Lasted', `${c.days_in_state} ${c.days_in_state === 1 ? 'day' : 'days'}`], ['Factors used', `${c.factors.filter((f) => f.weight).length} of ${c.factors.length}`]].map(([k, v]) => h('div', {}, h('span', {}, k), h('b', {}, v)))),
    quiet && why('No factor has recently moved with the next day’s price, so the model has no view.'), marketTest(d.market_test), d.flags.map((f) => h('div', { class: 'flag' }, tag('stale', f)))),
  box('Factors', h('div', { class: 'bars' }, c.factors.flatMap((f) => [h('span', { title: f.meaning }, f.name), push(f.value, most), h('span', { class: 'num' }, fixed(f.value), h('small', { class: 'weight' }, f.weight ? `weight ${fixed(f.weight)}` : 'not used'))])), why('Each is measured against this share’s own last 60 days. A factor counts only while it has recently matched the next day’s move.')),
  box('What followed this signal before', record('After BUY', c.record.BUY, true), record('After SELL', c.record.SELL, false), why('Next five sessions, in this share, since the last three years of files. The pale band is the likely range of the true rate; the line is 50%.')),
  box('If you bought at the close', h('div', { class: 'ladder', 'aria-hidden': 'true' }, h('i', { class: 'risk' }), h('i', { class: 'gain' })), h('div', { class: 'ladder-text' }, [['Stop', l.stop > 0 ? price(l.stop) : NONE], ['Entry', price(l.entry)], ['Target', price(l.target)]].map(([k, v]) => h('span', {}, k, h('b', {}, v)))), pairs([['Reward for each ₹1 at risk', rupees(l.reward_risk, 2)], ['Average daily range', `${rupees(l.atr, 2)} (${percent(l.atr_pct, 1, false)})`]]), why('Stop is 2 average daily ranges below, target 3 above. Distances from volatility, not a forecast. A gap can skip the stop.')),
  box('Market state of this share', state ? pairs([['Now', `${state.name} (${whole(state.chance * 100)}%)`], ['Average pace in this state', `${percent(state.yearly_return, 0)} a year`], ['Volatility in this state', percent(state.volatility, 0, false)], ['Usual stay', `${whole(1 / Math.max(1 - state.stay, 0.002))} days`]]) : h('p', { class: 'soft' }, 'Not enough history to separate states.')),
  h('div', { class: 'sidebox buttons' }, h('a', { class: 'btn main', href: `#/risk/${encodeURIComponent(d.symbol)}` }, 'Plan size'), h('a', { class: 'btn', href: `#/company/${encodeURIComponent(d.symbol)}` }, 'Company page'), h('button', { class: 'btn', onclick: () => askClaude(d.symbol) }, icon('claude'), 'Ask Claude'))];
}

// ---- indicators ----
const READ = { 1: ['good', 'Bullish'], 0: ['off', 'Neutral'], '-1': ['critical', 'Bearish'] };
const reading = (r) => tag(...READ[r.reading]);
function gauge(r) {
  if (!r.range || r.value === null) return h('span', { class: 'faint' }, r.extra || '');
  const [a, b] = r.range, at = (v) => `${Math.max(0, Math.min(100, ((v - a) / (b - a)) * 100))}%`;
  return h('div', { class: 'gauge' }, h('i', { class: 'zone', style: { left: at(r.low), right: `calc(100% - ${at(r.high)})` } }), h('i', { class: 'dot', style: { left: at(r.value) } }));
}
export function indicatorsTab(d) {
  const all = d.bullish + d.bearish + d.neutral, group = (title, rows, columns) => h('section', {}, h('h3', {}, title), table(columns, rows)), name = { label: 'Indicator', cell: (r) => r.name }, value = { label: 'Value', num: true, cell: (r) => fixed(r.value) };
  return h('div', { class: 'quantfoot' }, h('div', { class: 'tally' }, h('b', {}, `${d.bullish} bullish, ${d.neutral} neutral, ${d.bearish} bearish`), h('div', { class: 'split' }, [[d.bullish, '--up-mark'], [d.neutral, '--line-strong'], [d.bearish, '--down-mark']].filter(([n]) => n).map(([n, c]) => h('i', { style: { width: `${(n / all) * 100}%`, background: `var(${c})` } }))), h('span', { class: 'faint' }, `${{ '1D': 'Daily', '1W': 'Weekly' }[d.frame] || d.frame} bars. These are textbook readings of one price, so they repeat each other. The count isn’t a probability.`)),
    h('div', { class: 'columns indic' }, group('Averages and trend', d.averages, [name, { ...value, cell: (r) => price(r.value) }, { label: 'Price is', cell: reading }]), group('Momentum', d.momentum, [name, value, { label: 'Low to high', cell: gauge }, { label: 'Reading', cell: reading }]),
      h('section', {}, h('h3', {}, 'Volume'), table([name, value, { label: 'Reading', cell: (r) => tag(READ[r.reading][0], r.text) }], d.volume), h('h3', {}, 'Volatility'), table([name, value, { label: '', cell: (r) => h('span', { class: 'faint' }, r.text) }], d.volatility))));
}

// ---- other tabs ----
/** Columns over a range. Each can be read by pointing at it; the current price or zero is marked. */
function columns(rows, { size, label, title, mark, left, right }) {
  const most = Math.max(...rows.map(size), 1e-9), from = rows[0].from, to = rows.at(-1).to, read = h('div', { class: 'faint', role: 'status' }, title);
  return h('div', { class: 'histo', role: 'img', 'aria-label': title }, read, h('div', { class: 'plot', onpointerleave: () => { read.textContent = title; } }, rows.map((r) => h('span', { onpointerenter: () => { read.textContent = label(r); } }, h('i', { class: mark > r.from && mark <= r.to ? 'now' : '', style: { height: `${(size(r) / most) * 100}%` } }))), h('b', { style: { left: `${((mark - from) / (to - from)) * 100}%` } })), h('div', { class: 'line faint' }, h('span', {}, left), h('span', {}, right)));
}
function levelsTab(d) {
  const v = d.levels, turn = { label: 'Price', num: true, cell: (r) => price(r.price) }, far = { label: 'Away', num: true, cell: (r) => percent(r.distance, 1) };
  return h('div', { class: 'columns pad' }, h('section', {}, h('h3', {}, 'Where shares changed hands'), columns(v.profile, { size: (r) => r.share, mark: v.close, title: `Busiest: ₹${price(v.busiest[0])} to ₹${price(v.busiest[1])}`, label: (r) => `₹${price(r.from)} to ₹${price(r.to)}: ${percent(r.share, 1, false)} of volume`, left: price(v.profile[0].from), right: price(v.profile.at(-1).to) }), why(`Volume by typical daily price, last ${v.sessions} sessions. The line is the latest close. Daily files don’t show who bought, so “smart money” can’t be measured.`)),
    h('section', {}, h('h3', {}, 'Earlier turning points'), v.above.length + v.below.length ? table([{ label: 'Level', class: 'nowrap', cell: (r) => `${r.distance > 0 ? 'Above' : 'Below'}, ${r.kind === 'top' ? 'high' : 'low'}` }, turn, far, { label: 'Day', cell: (r) => day(r.date), class: 'nowrap' }], [...v.above].reverse().concat(v.below)) : empty('No clear turning points')),
    h('section', {}, h('h3', {}, 'Pivot points for the next session'), table([{ label: 'Level', cell: (r) => r.name }, turn, far], v.pivots), why('Arithmetic on the last day’s high, low and close.')));
}
function statisticsTab(d) {
  const s = d.statistics, f = s.figures, sure = (v, noise) => (v === null ? NONE : Math.abs(v) > noise ? 'Clear' : 'Within noise');
  return h('div', { class: 'columns pad' }, h('section', {}, h('h3', {}, 'Return and risk, one year'), pairs([['Return, yearly', change(f.yearly_return, 1)], ['Volatility', percent(f.volatility, 1, false)], ['Volatility now (recent days count more)', percent(f.volatility_now, 1, false)], ['Sharpe ratio', f.sharpe === null ? NONE : `${fixed(f.sharpe)} ± ${fixed(1.96 * f.sharpe_error, 1)}`], ['Sortino ratio', fixed(f.sortino)], ['Beta to Nifty 500', f.beta === null ? 'Index not available' : fixed(f.beta)], ['Alpha, yearly', f.alpha === null ? NONE : change(f.alpha, 1)], ['Correlation with Nifty 500', fixed(f.correlation)]])),
    h('section', {}, h('h3', {}, 'Losses'), pairs([['Bad day, 1 in 20 (VaR 95%)', percent(-f.var95, 1)], ['Average of those days', percent(-f.shortfall95, 1)], ['Very bad day, 1 in 100', percent(-f.var99, 1)], ['Worst day', percent(f.worst_day, 1)], ['Fall from peak now', percent(f.drawdown, 1)], ['Deepest fall, three years', percent(f.max_drawdown, 1)], ['Skew', fixed(f.skew)], ['Fat tails (0 is normal)', fixed(f.tails, 1)]])),
    h('section', {}, h('h3', {}, 'Does it trend or reverse?'), pairs([['Variance ratio, 5 days', `${fixed(f.variance_ratio)} (${sure(f.variance_ratio_z, 1.96).toLowerCase()})`], ['One day to the next', `${fixed(f.link)} (${sure(f.link, f.link_noise).toLowerCase()})`], ['Hurst exponent', `${fixed(f.hurst)}, ${f.hurst_label.replace('-', ' ')}`], ['Half-life of a gap from average', f.half_life === null ? 'Doesn’t return' : `${whole(f.half_life)} days`], ['Distance from 20-day average', `${fixed(f.gap_from_average, 1)} deviations`]]), why('Above 1, or Hurst above 0.5, leans to trends. Hurst reads a little high on short histories, so the variance ratio is the firmer test.')),
    h('section', {}, h('h3', {}, 'Daily moves, one year'), columns(s.histogram, { size: (r) => r.count, mark: 0, title: 'Point at a column to read it', label: (r) => `${percent(r.from, 1)} to ${percent(r.to, 1)}: ${r.count} days`, left: '−6% or worse', right: '+6% or better' })),
    h('section', {}, h('h3', {}, 'Range of prices ahead'), table([{ label: 'Sessions', cell: (r) => r.sessions }, { label: '1 in 20 below', num: true, cell: (r) => price(r.p5) }, { label: 'Middle half', num: true, cell: (r) => `${price(r.p25)} – ${price(r.p75)}` }, { label: '1 in 20 above', num: true, cell: (r) => price(r.p95) }], s.outlook), why('4,000 random mixes of this year’s weeks with the trend removed. It shows width, not direction.')),
    h('section', {}, h('h3', {}, 'Market states (hidden Markov model)'), s.regime ? table([{ label: 'State', cell: (r) => r.name }, { label: 'Chance now', num: true, cell: (r) => `${whole(r.chance * 100)}%` }, { label: 'Yearly pace', num: true, cell: (r) => percent(r.yearly_return, 0) }, { label: 'Volatility', num: true, cell: (r) => percent(r.volatility, 0, false) }, { label: 'Of the time', num: true, cell: (r) => `${whole(r.share_of_time * 100)}%` }], s.regime.states) : h('p', { class: 'soft' }, 'Not enough history.'), why('Fitted to all the days it describes, so it explains the past better than it would have foreseen it.')));
}
let chosen = 'quant';
function backtestTab(d) {
  const b = d.backtest, body = h('div', { class: 'columns two' });
  const draw = (id) => {
    chosen = id; const r = b.rules.find((x) => x.id === id);
    body.replaceChildren(h('section', {}, lineChart(b.times.map((t, i) => [t, r.line[i]]), { against: b.holding.line, names: [r.name, 'Holding'], format: (v) => `${v.toFixed(2)}×`, label: `${r.name} against holding`, height: 190 }), why(`₹1 from ${day(b.from)} to ${day(b.to)}. Trades at the next open, with ${percent(b.cost_each_side, 2, false)} for charges and slippage when buying and again when selling, at today’s rates.`), r.unrealised === null ? null : why(`Still held: ${percent(r.unrealised, 1)} so far, not yet sold. “If sold” takes off the cost of selling at the last open.`)),
      h('section', {}, r.log.length ? table([{ label: 'Bought', cell: (t) => day(t.from), class: 'nowrap' }, { label: 'Sold', cell: (t) => (t.open ? 'Still held' : day(t.to)), class: 'nowrap' }, { label: 'In', num: true, cell: (t) => price(t.entry) }, { label: 'Out', num: true, cell: (t) => price(t.exit) }, { label: 'After costs', num: true, cell: (t) => change(t.result, 1) }, { label: 'If sold', num: true, cell: (t) => (t.open ? change(t.if_sold, 1) : NONE) }], r.log) : empty('This rule never bought')));
  };
  const rows = [...b.rules, { name: 'Just holding', ...b.holding, time_held: 1 }];
  const out = h('div', { class: 'quantfoot' }, table([{ label: 'Rule', class: 'nowrap', cell: (r) => h('b', {}, r.name) }, { label: 'Return', num: true, cell: (r) => change(r.total, 1) }, { label: 'If sold', num: true, cell: (r) => change(r.if_sold, 1) }, { label: 'Sharpe', num: true, cell: (r) => fixed(r.sharpe) }, { label: 'Deepest fall', num: true, cell: (r) => percent(r.max_drawdown, 1) }, { label: 'Trades won', num: true, cell: (r) => (r.id && r.closed ? `${r.won} of ${r.closed}` : NONE) }, { label: 'Time held', num: true, cell: (r) => `${whole(r.time_held * 100)}%` }, { label: 'Vs holding', cell: (r) => (!r.id ? NONE : r.t_against_holding > 3.5 ? tag('good', 'Better') : r.t_against_holding < -2 ? tag('critical', 'Worse') : tag('off', 'Unclear')) }], rows),
    h('div', { class: 'pick-rule' }, segments(b.rules.map((r) => [r.id, r.name]), chosen, draw, 'Rule to draw'), h('span', { class: 'faint' }, 'One share over a short time proves nothing. “Better” needs t above 3.5, because many rules have been tried here.')), body);
  draw(chosen); return out;
}
export const quantTab = (id, d) => ({ levels: levelsTab, statistics: statisticsTab, backtest: backtestTab })[id](d);
