// The Overview answers four questions at a glance: how is the market, what is new, how is the paper account, what is at risk.
import { h, api, fill, put, prefs, save, icon, tag, panel, empty, bones, segments, tabs, table, change, percent, price, whole, rupees, crore, times, day, moment, toast, tone, fresh, NONE } from './core.js';
import { spark } from './chart.js';
import { areaChart, heatmap, dial, ladder } from './visuals.js';
import { deskData, RULE, stateOf, live, soon, askDesk, briefing, STANCE } from './desk.js';
import { go, openShare } from './pages-market.js';

const GOLD = '#e3bd72', GREY = '#8d94a1', SPANS = { '1M': 22, '3M': 64, '6M': 127, '1Y': 252, '3Y': 9999 };
const at = (d) => Date.parse(d) / 1000, link = (path, text) => h('a', { href: `#/${path}` }, text);

/** Plain words for the day, from fixed thresholds, so the same figures always give the same words. */
function mood(b, vix) {
  const up = b.up / (b.up + b.down || 1), day_ = up >= 0.65 ? 'Broad rise' : up >= 0.55 ? 'More rises than falls' : up > 0.45 ? 'Mixed day' : up > 0.35 ? 'More falls than rises' : 'Broad fall';
  const trend = b.above_200 >= 0.6 ? 'most shares are in an uptrend' : b.above_200 > 0.4 ? 'about half are in an uptrend' : 'most are below their long-term average';
  return { title: day_, text: `${b.up} of ${b.companies} rose, and ${trend}.${vix ? ` Expected swings are ${vix.value < 14 ? 'low' : vix.value < 20 ? 'normal' : 'high'}.` : ''}`, tone: up >= 0.55 ? 'up' : up <= 0.45 ? 'down' : '' };
}

export function overviewPage(page, _, tries = 0) {
  const age = tries ? 0 : 60000; let gone = false; const tape = h('div', { class: 'ticker' }, bones(2)), lead = h('div', { class: 'lead' }), hero = h('section', { class: 'panel hero' }), pulse = h('section', { class: 'panel pulse' }), ideas = h('div', {}), account = h('div', {}), risk = h('div', {}), map = h('section', { class: 'panel mapped' }), moves = h('section', { class: 'panel' }), plan = h('div', {}), brief = h('div', {});
  const indices = api('indices', {}, { fresh: 60000 }), market = api('overview', {}, { fresh: age }), desk = tries ? deskData(0) : deskData(), status = api('status', {}, { fresh: age / 2 }), bench = api('benchmark', {}, { fresh: 3600000 });
  page.replaceChildren(h('div', { class: 'flag-page' }, lead, tape, h('div', { class: 'f-main' }, hero, pulse),
    h('div', { class: 'f-three' }, panel('Opportunities', { right: link('signals', 'All signals') }, ideas), panel('Paper account', { right: link('portfolio', 'Open') }, account), panel('Risk and alerts', { right: link('risk', 'Limits') }, risk)),
    map, h('div', { class: 'f-three' }, moves, panel('Coming up', {}, plan), h('section', { class: 'panel' }, h('header', {}, h('h2', {}, 'Claude’s briefing'), h('div', { class: 'right' }, h('button', { class: 'btn plain', onclick: () => askDesk('brief', () => overviewPage(page)) }, icon('claude'), 'New briefing'))), h('div', { class: 'body' }, brief)))));

  // just after a start the newest prices are still being read, so look again
  desk.then((d) => { if ((d.state.running || (!d.prices_to && d.rows.length)) && tries < 15) setTimeout(() => lead.isConnected && overviewPage(page, _, tries + 1), 6000); }).catch(() => {});
  // the day in one line
  lead.replaceChildren(h('h1', {}, 'Overview'), h('span', { class: 'faint' }, 'Reading the market'));
  Promise.all([market, indices.catch(() => null), desk.catch(() => null), status.catch(() => null)]).then(([m, i, d, s]) => {
    if (gone) return; const word = mood(m.breadth, i?.indices.find((x) => x.name === 'India VIX')), waiting = d?.rows.filter((r) => r.to_open && r.trade === 'accepted').length, open = d?.rows.filter((r) => r.status === 'open' && r.trade === 'accepted').length, bad = s?.alerts.filter((a) => a.level === 'critical') || [];
    put(lead, h('div', {}, h('h1', { class: word.tone }, word.title), h('p', {}, word.text, d && [' ', waiting ? h('a', { href: '#/signals' }, `${waiting} paper trade${waiting > 1 ? 's' : ''} wait${waiting > 1 ? '' : 's'} for the next open.`) : open ? h('a', { href: '#/signals' }, `${open} paper trade${open > 1 ? 's are' : ' is'} open.`) : 'No paper trade is waiting.'])), h('div', { class: 'right' }, fresh(m.fresh, m.date)), bad.length ? h('div', { class: 'critical-line' }, bad.map((a) => h('button', { onclick: () => go(a.page) }, icon('warning'), h('b', {}, a.text), ' ', a.detail))) : null);
  }).catch((e) => lead.replaceChildren(h('h1', {}, 'Overview'), h('span', { class: 'down' }, e.message)));

  // indices
  indices.then((d) => { if (d.error) throw new Error(d.error); tape.replaceChildren(...d.indices.map((q) => h('div', { title: `${q.source}, ${day(q.date)}. Line: one month.` }, h('div', {}, h('span', {}, q.name), h('b', {}, price(q.value))), spark(q.recent), h('div', { class: 'ends' }, change(q.change), q.fresh.state === 'stale' ? h('small', { class: 'warn' }, q.fresh.label) : h('small', {}, `${percent(q.month, 1)} month`))))); }).catch((e) => tape.replaceChildren(empty('Index prices aren’t available', e.message, h('button', { class: 'btn', onclick: () => overviewPage(page) }, 'Try again'))));

  // account against the market
  fill(hero, async () => { const [b, d, i] = await Promise.all([bench, desk, indices.catch(() => null)]); return { b, d, newest: i?.indices?.find((x) => x.name === 'Nifty 500') }; }, ({ b, d, newest }) => {
    const a = d.accounts.auto, own = a.line, ready = own.length >= 5, chart = h('div', { class: 'plot' }), line = [...(b.line || [])]; if (newest && line.length && at(newest.date) > line.at(-1)[0]) line.push([at(newest.date), newest.value]); let span = prefs.hero in SPANS ? prefs.hero : '1Y', what = ready ? 'account' : 'market';
    const draw = () => {
      if (what === 'account') {
        if (own.length < 2) { chart.replaceChildren(empty('Your account’s line starts with its second session', 'Until then there is no performance to show.')); return; }
        const since = line.filter(([t]) => t >= at(own[0].day)), base = since[0]?.[1];
        chart.replaceChildren(areaChart([{ name: 'Automatic account', color: GOLD, points: own.map((p) => [at(p.day), p.value / a.capital - 1]) }, ...(base ? [{ name: 'Nifty 500 without dividends', color: GREY, points: since.map(([t, v]) => [t, v / base - 1]) }] : [])], { format: (v) => percent(v, 1), line: 0, height: 300, label: 'Paper account against the Nifty 500 since the start' })); return;
      }
      if (!line.length) { chart.replaceChildren(empty('Nifty 500 prices aren’t available', b.error?.message || b.error)); return; }
      const part = line.slice(-SPANS[span]); chart.replaceChildren(areaChart([{ name: 'Nifty 500', color: GOLD, points: part }], { format: (v) => whole(v), height: 300, label: `Nifty 500 over ${span}`, read: (i, first, now) => [h('b', {}, price(now[1])), h('span', {}, change(now[1] / first[1] - 1), ` since ${day(new Date(first[0] * 1000).toISOString().slice(0, 10))}`)] }));
    };
    const spans = segments(Object.keys(SPANS).map((s) => [s, s]), span, (v) => { span = v; save({ hero: v }); draw(); }, 'Period'); spans.hidden = what === 'account';
    const pick = (v) => { what = v; spans.hidden = v === 'account'; draw(); }, gain = a.value / a.capital - 1, last = line.at(-1), before = line.at(-2);
    draw();
    return [h('div', { class: 'hero-top' }, h('div', {}, h('span', {}, 'Paper account'), h('b', {}, rupees(a.value)), h('small', {}, own.length > 1 ? [change(gain), ` since ${day(d.since)}`] : a.waiting ? 'First purchases at the next open' : 'No trade yet')), last && h('div', {}, h('span', {}, 'Nifty 500'), h('b', {}, price(last[1])), h('small', {}, before && change(last[1] / before[1] - 1), ` ${day(new Date(last[0] * 1000).toISOString().slice(0, 10))}`)), h('div', { class: 'right' }, spans, segments([['account', 'Account against market'], ['market', 'Market']], what, pick, 'Chart'))), chart];
  }, 7);

  // pulse
  fill(pulse, async () => { const [m, i] = await Promise.all([market, indices.catch(() => null)]); return { m, i }; }, ({ m, i }) => {
    const b = m.breadth, all = b.up + b.down + b.flat, vix = i?.indices.find((x) => x.name === 'India VIX'), share = b.up / (b.up + b.down || 1), place = vix && (vix.value - vix.low) / (vix.high - vix.low || 1);
    return [h('header', {}, h('h2', {}, 'Market pulse'), h('div', { class: 'right' }, `${whole(b.companies)} most traded shares`)), h('div', { class: 'body' },
      h('div', { class: 'dials' }, dial(share, percent(share, 0, false), 'rose', share >= 0.5 ? '#17b98b' : '#ee5261'), dial(b.above_200, percent(b.above_200, 0, false), 'in an uptrend', GOLD)),
      h('div', { class: 'split', role: 'img', 'aria-label': `${b.up} rose, ${b.flat} unchanged, ${b.down} fell` }, h('i', { style: { flex: b.up, background: 'var(--up-mark)' } }), h('i', { style: { flex: b.flat || 0.01, background: 'var(--line-strong)' } }), h('i', { style: { flex: b.down, background: 'var(--down-mark)' } })), h('div', { class: 'ends' }, h('span', { class: 'up' }, `${b.up} rose`), h('span', { class: 'faint' }, `${b.flat} of ${all} unchanged`), h('span', { class: 'down' }, `${b.down} fell`)),
      h('div', { class: 'days', role: 'img', 'aria-label': 'Share of companies rising on each of the last 40 sessions' }, b.history.slice(-40).map(([t, v]) => h('i', { title: `${day(new Date(t * 1000).toISOString().slice(0, 10))}: ${percent(v, 0, false)} rose`, class: v >= 0.5 ? 'pos' : 'neg', style: { height: `${Math.max(4, Math.abs(v - 0.5) * 100)}%` } }))), h('div', { class: 'ends faint' }, h('span', {}, '40 sessions'), h('span', {}, 'above the line: more rose than fell')),
      vix && h('div', { class: 'vix' }, h('div', { class: 'line' }, h('span', {}, 'India VIX, expected swings'), h('span', {}, h('b', {}, price(vix.value)), ' ', h('span', { class: 'faint' }, percent(vix.change)))), h('div', { class: 'scale', title: `Three-month range ${price(vix.low)} to ${price(vix.high)}` }, h('i', { style: { left: `${place * 100}%` } })), h('div', { class: 'ends faint' }, h('span', {}, `${price(vix.low)} calm`), h('span', {}, 'last three months'), h('span', {}, `nervous ${price(vix.high)}`))),
      h('div', { class: 'duo' }, h('div', {}, h('b', { class: 'up' }, whole(b.new_highs)), h('span', {}, 'one-year highs')), h('div', {}, h('b', { class: 'down' }, whole(b.new_lows)), h('span', {}, 'one-year lows'))))];
  }, 9);

  // signals
  fill(ideas, () => desk, (d) => {
    const rows = d.rows.filter((r) => live(r) && r.trade !== 'missed').sort((a, b) => (a.trade !== 'accepted') - (b.trade !== 'accepted') || (a.status === 'open') - (b.status === 'open')).slice(0, 5);
    return [rows.length ? h('div', { class: 'ideas' }, rows.map((r) => h('button', { onclick: () => go(`signals/${encodeURIComponent(r.id)}`) }, h('div', {}, h('span', { class: 'sym' }, r.symbol), h('small', {}, RULE[r.strategy])), ladder({ stop: r.stop, entry: r.entry ?? r.close, target: r.target, price: r.price ?? r.close }, price), h('div', { class: 'num' }, r.status === 'open' ? change(r.net) : price(r.close), h('small', {}, r.trade === 'rejected' ? 'Refused by risk' : r.assessment ? STANCE[r.assessment.stance][1] : stateOf(r)[1]))))) : empty('No signal now', `${d.scans[0] ? `${whole(d.scans[0].analysed)} shares were checked after ${soon(d.scans[0].day)}. ` : ''}Some days have none.`), h('p', { class: 'faint small' }, `${d.proven}. These are paper experiments, not recommendations.`)];
  }, 5);

  // account and exposure
  fill(account, () => desk, (d) => {
    const a = d.accounts.auto, rows = d.rows.filter((r) => r.trade === 'accepted' && r.origin === 'auto' && live(r)), worth = (r) => r.quantity * (r.status === 'open' ? r.price : r.close), planned = rows.reduce((x, r) => x + worth(r), 0), limit = d.limits.max_indian_exposure_pct / 100, most = d.limits.max_open_positions, mine = d.accounts.manual;
    return [h('div', { class: 'figures' }, h('div', {}, h('span', {}, 'Open'), h('b', {}, `${a.open}`), h('small', {}, `of ${most} places`)), h('div', {}, h('span', {}, 'Invested'), h('b', {}, percent(a.held / a.value, 1, false)), h('small', {}, rupees(a.held))), h('div', {}, h('span', {}, 'Realised'), h('b', { class: tone(a.realised) }, a.closed ? rupees(a.realised) : NONE), h('small', {}, `${a.closed} closed`))),
      h('div', { class: 'expose', role: 'img', 'aria-label': `${percent(planned / a.value, 1, false)} of the account in or ordered, limit ${percent(limit, 0, false)}` }, rows.map((r) => h('i', { class: r.status, title: `${r.symbol}: ${rupees(worth(r))}${r.status === 'open' ? '' : ', ordered'}`, style: { width: `${(worth(r) / a.value / limit) * 100}%` } }))), h('div', { class: 'ends faint' }, h('span', {}, `${percent(planned / a.value, 1, false)} invested or ordered`), h('span', {}, `limit ${percent(limit, 0, false)}`)),
      h('ul', { class: 'mini' }, rows.slice(0, 4).map((r) => h('li', {}, h('span', { class: 'sym' }, r.symbol), h('span', { class: 'faint' }, r.status === 'open' ? `${r.sessions} session${r.sessions === 1 ? '' : 's'}` : `${r.quantity} shares ordered`), h('span', { class: 'num' }, r.status === 'open' ? [rupees(r.money.net), ' ', change(r.net)] : rupees(worth(r)))))), mine.open + mine.waiting + mine.closed ? h('p', { class: 'faint small' }, `Your own paper trades: ${rupees(mine.value)}, ${mine.open} open.`) : null];
  }, 5);

  // risk
  fill(risk, async () => { const [r, s] = await Promise.all([api('risk', {}, { fresh: age / 4 }), status]); return { r, s }; }, ({ r, s }) => [r.loading ? h('p', { class: 'soft' }, 'Reading the prices of your holdings') : h('div', { class: 'limits' }, r.limits.filter((l) => l.current !== null && l.name !== 'Average of those bad days').map((l) => h('div', { title: l.meaning }, h('span', {}, l.name), h('div', { class: `meter ${l.state}` }, h('i', { style: { width: `${Math.min(100, (l.used || 0) * 100)}%` } })), h('span', { class: 'num' }, `${l.unit ? percent(l.current / 100, 1, false) : whole(l.current)} of ${l.limit}${l.unit}`)))),
    s.alerts.length ? h('ul', { class: 'alerts' }, s.alerts.slice(0, 4).map((a) => h('li', {}, h('button', { onclick: () => go(a.page) }, tag(a.level, a.text), h('small', {}, a.detail))))) : h('p', { class: 'calm' }, tag('done', 'No alerts')), h('p', { class: 'faint small' }, r.stop.text)], 5);

  // heatmap
  fill(map, async () => { const [m, i] = await Promise.all([market, indices.catch(() => ({ sectors: [] }))]); return { m, i }; }, ({ m, i }) => {
    const box = h('div', {}), key = h('span', { class: 'faint' }), draw = (v) => { key.textContent = v === 'sectors' ? 'Equal tiles. Colour: the day’s change.' : 'Size: value traded on a normal day. Colour: the day’s change.'; box.replaceChildren(v === 'sectors' ? (i.sectors.length ? heatmap(i.sectors.map((s) => ({ id: s.name, name: s.name, change: s.change, size: 1, hint: `${percent(s.month, 1)} in a month` })), (x) => toast(`${x.name}: ${x.hint}. Its shares can’t be listed without a licensed sector list.`), 'Sector indices') : empty('Sector prices aren’t available')) : heatmap(m.map.map(([id, name, c, size]) => ({ id, name: name || id, change: c, size, hint: `${crore(size)} traded on a normal day` })), (x) => openShare(x.id), 'Shares by traded value')); };
    draw(prefs.heat); return [h('header', {}, h('h2', {}, 'Market map'), key, h('div', { class: 'right' }, h('div', { class: 'heatkey', 'aria-hidden': 'true' }, '−3%', h('i', {}), '+3%'), segments([['shares', '90 largest'], ['sectors', 'Sectors']], prefs.heat, (v) => { save({ heat: v }); draw(v); }, 'Map'))), box];
  }, 8);

  // movers
  fill(moves, () => market, (d) => {
    const box = h('div', { class: 'flush' }), lists = { gainers: d.gainers, losers: d.losers, active: d.active };
    const draw = (v) => box.replaceChildren(lists[v].length ? table([{ label: 'Share', cell: (r) => [h('span', { class: 'sym', title: r.flags.join(', ') }, r.symbol), ' ', r.flags.length ? h('small', { class: 'warn' }, 'Check') : null], class: 'cut' }, { label: 'Close', num: true, cell: (r) => price(r.close) }, { label: 'Volume', num: true, cell: (r) => times(r.relative_volume) }, { label: 'Change', num: true, cell: (r) => change(r.change) }], lists[v], { open: (r) => openShare(r.symbol) }) : empty('No prices')); draw('gainers');
    return [h('header', {}, tabs([['gainers', 'Rises'], ['losers', 'Falls'], ['active', 'Unusual volume']], 'gainers', draw)), box];
  }, 7);

  // timeline
  fill(plan, async () => { const [m, d, s] = await Promise.all([market, desk, status]); return { m, d, s }; }, ({ m, d, s }) => {
    const buys = d.rows.filter((r) => r.to_open && r.trade === 'accepted'), next = s.next_action, items = [buys.length && { at: `${buys[0].enter_on}T09:15`, text: `${buys.length} paper purchase${buys.length > 1 ? 's' : ''} at the open`, sub: buys.map((r) => r.symbol).join(', '), page: 'signals' }, { at: d.next_scan.slice(0, 16), text: 'Next signal scan', sub: 'If TradeVex is open', page: 'signals' }, next.when && { at: next.when.slice(0, 16), text: next.text, sub: 'Results experiment', page: next.page }, ...m.coming.slice(0, 6).map((a) => ({ at: a.ex_date, text: `${a.symbol}: ${{ dividend: 'dividend', split: 'split or bonus', scheme: 'restructuring' }[a.kind] || 'event'}`, sub: a.text, page: `company/${encodeURIComponent(a.symbol)}` }))].filter(Boolean).sort((a, b) => a.at.localeCompare(b.at)).slice(0, 7);
    return [h('ol', { class: 'timeline' }, items.map((i) => h('li', {}, h('time', {}, soon(i.at.slice(0, 10)), i.at.length > 10 && h('small', {}, i.at.slice(11))), h('a', { href: `#/${i.page}` }, i.text, h('small', {}, i.sub))))), h('p', { class: 'faint small' }, m.coming.length || !s.sources.find((x) => x.id === 'nse').date ? 'Results dates need an allowed source, so they’re missing.' : `The NSE files end on ${soon(s.sources.find((x) => x.id === 'nse').date)}, so later ex-dates are missing. Results dates need an allowed source.`)];
  }, 6);

  // Claude
  fill(brief, () => desk, (d) => (d.brief ? briefing(d.brief) : empty('No briefing saved', 'Claude hasn’t written one. Copy the question into Claude and paste its answer, and it appears here with its sources.', h('button', { class: 'btn', onclick: () => askDesk('brief', () => overviewPage(page)) }, 'Get today’s briefing'))), 4);
  return () => { gone = true; };
}
