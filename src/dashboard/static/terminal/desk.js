// What several pages need from the signals desk: its data, and how a signal's state is worded and drawn on a chart.
import { put, h, api, send, drawer, copy, toast, icon, tag, day, moment, price, percent, rupees, pairs, note, empty, bones, prefs, closeLayer } from './core.js';

export const deskData = (fresh = 30000) => api('desk', {}, { fresh });
export const RULE = { breakout: '52-week breakout', pullback: 'Uptrend pullback', momentum: 'Momentum leaders', manual: 'My own trade' };
const short = new Intl.DateTimeFormat('en-IN', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' });
export const soon = (d) => short.format(new Date(`${d}T12:00:00+05:30`));

/** A signal's state in a few words, with a tone. */
export function stateOf(r) {
  if (r.status === 'closed') return r.net > 0 ? ['good', 'Won'] : ['critical', 'Lost'];
  if (r.status === 'expired') return ['off', 'Not bought'];
  if (r.status === 'open') return ['info', r.close_on ? `Sells ${soon(r.close_on)}` : 'Open'];
  return r.to_open ? ['info', `Buys ${soon(r.enter_on)}`] : ['off', 'Waiting for prices'];
}
/** Whether paper money follows the signal. */
export const TRADE = { accepted: ['info', 'Paper trade'], rejected: ['warning', 'Refused by risk'], missed: ['off', 'Found too late'] };
export const live = (r) => r.status === 'open' || r.status === 'waiting';
/** The newest live signal of each share, for lists of shares. */
export const bySymbol = (d) => { const out = new Map(); for (const r of d.rows) if (live(r) && r.trade !== 'missed' && !out.has(r.symbol)) out.set(r.symbol, r); return out; };
export const signalChip = (r) => h('small', { class: 'signal', title: `${RULE[r.strategy]}. ${stateOf(r)[1]}. ${r.trade === 'rejected' ? 'Followed without paper money. ' : ''}An unproven paper signal.` }, r.trade === 'rejected' ? 'Tracked' : r.status === 'open' ? 'Open' : 'Signal');

const at = (d) => Date.parse(d) / 1000;
/** Letters for the chart: S signal, B bought, X sold. */
export const chartMarks = (rows) => rows.flatMap((r) => [{ time: at(r.day), letter: 'S', text: `Signal: ${RULE[r.strategy]}` }, r.entry !== null && { time: at(r.enter_on), letter: 'B', text: `Bought at ${price(r.entry)}` }, r.exit !== null && { time: at(r.exit_day), letter: 'X', text: `Sold at ${price(r.exit)}: ${r.exit_reason.toLowerCase()}` }].filter(Boolean));
export const chartLevels = (r) => [r.stop && { name: 'Stop', price: r.stop, kind: 'stop' }, { name: r.entry ? 'Bought' : 'Signal', price: r.entry ?? r.close, kind: 'entry' }, r.target && { name: 'Target', price: r.target, kind: 'target' }].filter(Boolean);

// How far a signal counts as evidence for its rule
export const STANDING = { provisional: ['todo', 'Provisional', 'Prices of the day, not checked against NSE’s files yet. It counts for nothing until then.'], confirmed: ['done', 'Confirmed', 'NSE’s files give the same signal. Its result at NSE’s prices counts for the rule.'],
  exploratory: ['off', 'Exploratory', 'NSE’s files didn’t confirm it. It stays in the record but never counts.'], 'not bought': ['off', 'Not bought', 'At NSE’s prices it couldn’t have been bought.'], missed: ['off', 'Too late', 'Found after the open, so it never counts.'] };
export const STANCE = { supports: ['good', 'Supports'], neutral: ['off', 'Neutral'], concerns: ['warning', 'Concerns'] };
const points = (list) => h('ul', { class: 'points' }, list.map((p) => h('li', {}, p.text, ' ', h('a', { href: p.source, target: '_blank', rel: 'noopener noreferrer' }, p.site), h('span', { class: 'faint' }, `, ${day(p.published)}`))));
export const assessment = (a) => h('div', { class: 'view' }, h('div', {}, tag(...STANCE[a.stance]), h('span', { class: 'faint' }, `  Written ${moment(a.at)}, before the market opened${a.model ? ` by ${a.model}` : '. Pasted in, so the model isn’t known'}`)), h('p', {}, a.summary), a.points.length ? points(a.points) : null, a.unknown && h('p', { class: 'faint' }, `Not found: ${a.unknown}`), a.dropped ? h('p', { class: 'faint' }, `${a.dropped} point${a.dropped > 1 ? 's' : ''} without a usable source or date left out.`) : null);
export const briefing = (b) => h('div', { class: 'view' }, h('p', { class: 'strong' }, b.headline), points(b.points), b.watch && h('p', { class: 'soft' }, `Watch: ${b.watch}`), h('p', { class: 'faint' }, `Claude, for ${soon(b.for)}. Saved ${moment(b.at)}. Check the sources yourself.`));

/** Ask Claude: copy the question and paste the answer, or a direct call when a person turned that on. */
export async function askDesk(kind, done) {
  const signals = kind === 'signals', box = h('div', {}, bones(5)), name = signals ? 'Claude’s view of the waiting signals' : 'Claude’s market briefing'; drawer(h('h2', {}, name), box);
  try {
    const [q, d] = await Promise.all([api('desk/question', { kind }, { fresh: 0 }), deskData()]);
    const answer = h('textarea', { rows: 9, placeholder: 'Paste Claude’s whole answer here', 'aria-label': 'Claude’s answer' }), problem = h('div', { role: 'alert' });
    const keep = async (button, work) => { button.disabled = true; problem.replaceChildren(); try { const r = await work(); closeLayer(); toast(signals ? `${r.saved} assessment${r.saved === 1 ? '' : 's'} saved` : 'Briefing saved'); done?.(); } catch (e) { problem.replaceChildren(note('warning', e.message)); button.disabled = false; } };
    const save = h('button', { class: 'btn main', onclick: () => keep(save, () => send('answer', { kind, text: answer.value })) }, 'Check and save'), direct = h('button', { class: 'btn main', onclick: () => keep(direct, () => send('ask', { kind })) }, 'Ask Claude now');
    put(box, h('section', {}, h('p', { class: 'soft' }, signals ? 'Claude checks public news and filings, which the rules can’t see. Its view is locked before the market opens and scored later. It never changes a trade.' : 'Claude reads public news and gives sources. Nothing is shown unless each point has one.'), h('p', { class: 'faint' }, 'Only share names, rules and dates are shared. No prices and nothing about your account.')),
      d.claude.ready ? h('section', {}, direct, h('p', { class: 'faint' }, 'This costs money and can take a few minutes.')) : null,
      h('section', {}, h('h2', {}, '1. Ask'), h('pre', { class: 'question' }, q.text), h('button', { class: 'btn', onclick: () => copy(q.text, 'Question copied. Paste it into Claude.') }, icon('copy'), 'Copy question')), h('section', {}, h('h2', {}, '2. Save the answer'), answer, h('div', { class: 'buttons', style: { 'margin-top': '8px' } }, save), problem));
  } catch (e) { box.replaceChildren(empty('Nothing to ask now', e.message)); }
}

/** A person's own paper trade. The server sizes it and its risk engine decides. */
export function newTrade(symbol = prefs.symbol, done) {
  const field = (label, el, hint) => h('label', { class: 'field' }, label, el, hint && h('small', { class: 'faint' }, hint)), num = (v) => h('input', { type: 'number', min: 0, step: 'any', value: v ?? '', inputmode: 'decimal' });
  const share = h('input', { value: symbol, autocapitalize: 'characters', spellcheck: 'false' }), stop = num(), target = num(), hold = num(), risk = num(0.5), why = h('textarea', { rows: 2, maxLength: 500, placeholder: 'Why this trade? You can judge your reasons later.' }), out = h('div', { class: 'plan', role: 'status' });
  const button = h('button', { class: 'btn main', disabled: true }, 'Record paper trade'); let turn = 0, timer;
  const values = () => { const v = { symbol: share.value.trim().toUpperCase(), risk: +risk.value || 0.5 }; for (const [k, el] of Object.entries({ stop, target, hold })) if (el.value !== '') v[k] = +el.value; return v; };
  const check = async () => {
    const mine = ++turn; button.disabled = true; if (!share.value.trim()) return;
    try { const p = await api('desk/preview', values(), { fresh: 0 }); if (mine !== turn) return; button.disabled = !p.allowed;
      out.replaceChildren(h('div', { class: `verdict ${p.allowed ? 'yes' : 'no'}` }, h('b', {}, p.allowed ? `${p.quantity} shares, about ${rupees(p.value)}` : 'Refused'), h('span', {}, p.reason)), pairs([['Last close', `${price(p.close)}, ${day(p.day)}${p.close_estimated ? ' (estimate)' : ''}`], ['Loss if the stop holds, with costs', rupees(p.loss)], ['Costs there and back', rupees(p.costs, 2)], p.reward_risk && ['Reward for each ₹1 at risk', `₹${price(p.reward_risk)}`], ['Bought at the open on', soon(p.enter_on)]]));
    } catch (e) { if (mine === turn) out.replaceChildren(note('warning', e.message)); }
  };
  const later = () => { clearTimeout(timer); timer = setTimeout(check, 350); }; for (const el of [share, stop, target, hold, risk]) el.addEventListener('input', later);
  button.addEventListener('click', async () => { button.disabled = true; try { const r = await send('trade', { ...values(), note: why.value }); closeLayer(); toast(r.accepted ? 'Paper trade recorded' : `Refused: ${r.reason}`); done?.(); } catch (e) { out.replaceChildren(note('warning', e.message)); } });
  drawer(h('h2', {}, 'New paper trade'), [h('section', {}, h('div', { class: 'form' }, field('Share (NSE symbol)', share), field('Stop price', stop, 'Sold below this'), field('Target price', target, 'Optional'), field('Time limit', hold, 'Sessions, optional'), field('Accepted loss, %', risk, 'Of the account')), h('div', { style: { 'margin-top': '10px' } }, why)), h('section', {}, out), h('section', {}, button, h('p', { class: 'faint', style: { 'margin-top': '8px' } }, 'Simulated money only. It’s bought at the next market open, never at a past price, and can’t be edited afterwards.'))]); check();
}
export async function closeTrade(r, done) { try { toast((await send('close', { id: r.id })).message); done?.(); } catch (e) { toast(e.message); } }
export const gainText = (r) => (r.net === null ? '–' : percent(r.net));
