import { get, type Json } from '../core/api';
import { app, go, openChart, type Instrument } from '../core/app';
import { h, put } from '../core/dom';
import { compact, int, num, rupees, short, signed, signedPct, signedRupees, stamp, tone } from '../core/format';
import { socket } from '../core/socket';
import { button, empty, fail, loading, note, panel, problem, select, stat, stats, status, Table, type Cleanup } from '../core/ui';

export default {
    title: 'Dashboard',
    async mount(el: HTMLElement): Promise<Cleanup> {
        const off: Cleanup[] = [];
        const indices: Instrument[] = await get('/instruments/indices');
        const universes: Json[] = await get('/universes');
        const top = indices.slice(0, 8);
        const tiles = new Map(top.map((i) => [i.groww_symbol, h('button', { type: 'button', class: 'tile', onclick: () => openChart(i.groww_symbol) })]));
        const tile = (i: Instrument) => {
            const q = socket.quotes.get(i.groww_symbol);
            put(tiles.get(i.groww_symbol)!, h('span', { class: 'tile-name' }, i.name && i.name.length < 22 ? i.name : i.trading_symbol), h('b', null, num(q?.ltp)), h('span', { class: tone(q?.change) }, `${signed(q?.change)}  ${signedPct(q?.change_pct)}`), status(q?.status ?? 'DELAYED'));
        };
        top.forEach(tile);
        off.push(socket.prices(top.map((i) => i.groww_symbol), (q) => tile(top.find((i) => i.groww_symbol === q.symbol)!)));

        let universe = 'nifty50';
        const breadthEl = h('div');
        const lists = h('div', { class: 'cols3' });
        let offUniverse: Cleanup = () => {};
        off.push(() => offUniverse());
        const cols = (extra: 'pct' | 'value') => [
            { key: 'name', label: 'Symbol', align: 'left' as const, cell: (r: Json) => h('b', null, r.name) },
            { key: 'ltp', label: 'LTP', cell: (r: Json) => num(r.ltp) },
            extra === 'pct' ? { key: 'change_pct', label: 'Change', cell: (r: Json) => signedPct(r.change_pct), cls: (r: Json) => tone(r.change_pct) } : { key: 'value', label: 'Traded value', cell: (r: Json) => `₹${compact(r.value)}`, title: 'Last price times the day’s volume' },
        ];
        const o = { onRow: (r: Json) => openChart(r.symbol), empty: 'No data yet.' };
        const [gain, lose, active] = [new Table(cols('pct'), o), new Table(cols('pct'), o), new Table(cols('value'), { ...o, empty: 'Volume is not available yet.' })];
        put(lists, panel('Top gainers', gain.el), panel('Top losers', lose.el), panel('Most active by value', active.el));
        const drawBreadth = async () => {
            const b = await get('/breadth', { universe });
            const total = b.advancers + b.decliners + b.unchanged || 1;
            put(breadthEl, b.with_data
                ? [h('div', { class: 'breadth', role: 'img', 'aria-label': `${b.advancers} up, ${b.decliners} down, ${b.unchanged} unchanged` }, h('i', { class: 'a', style: `flex:${b.advancers / total}` }), h('i', { class: 'u', style: `flex:${b.unchanged / total}` }), h('i', { class: 'd', style: `flex:${b.decliners / total}` })),
                   stats(stat('Advancers', int(b.advancers), 'up'), stat('Decliners', int(b.decliners), 'down'), stat('Unchanged', int(b.unchanged)), stat('Average change', signedPct(b.average_change), tone(b.average_change)), stat('With data', `${b.with_data} of ${b.total}`))]
                : empty('Waiting for prices.'));
            gain.set(b.gainers);
            lose.set(b.losers);
            active.set(b.active);
        };
        const follow = async () => {
            offUniverse();
            const members: Instrument[] = await get(`/universes/${encodeURIComponent(universe)}`);
            offUniverse = socket.prices(members.map((m) => m.groww_symbol), () => {});
            await drawBreadth();
            // The first prices arrive a moment after the list is followed.
            setTimeout(() => el.isConnected && void drawBreadth().catch(() => {}), 1200);
        };
        const timer = setInterval(() => document.visibilityState === 'visible' && void drawBreadth().catch(() => {}), 4000);
        off.push(() => clearInterval(timer));

        const paperEl = h('div');
        const alertsEl = h('div');
        const mine = async () => {
            const [p, a] = await Promise.all([get('/paper'), get('/alerts')]);
            put(paperEl, stats(stat('Equity', rupees(p.equity)), stat('Unrealised', signedRupees(p.unrealized), tone(p.unrealized)), stat('Realised', signedRupees(p.realized), tone(p.realized)), stat('Charges', rupees(p.charges)), stat('Positions', int(p.positions.length)), stat('Return', signedPct((p.equity / p.capital - 1) * 100), tone(p.equity - p.capital))));
            const last = a.history.slice(0, 5);
            put(alertsEl, last.length ? h('ul', { class: 'feed' }, last.map((x: Json) => h('li', null, h('time', null, stamp(x.time)), x.message, x.simulated && status('SIMULATED')))) : empty('No alert has fired yet.', button('Set an alert', () => go('alerts'))));
        };
        off.push(socket.on('paper', () => void mine().catch(() => {})), socket.on('alert', () => void mine().catch(() => {})));

        const m = app.state.market;
        put(el,
            h('div', { class: 'tiles' }, [...tiles.values()]),
            h('div', { class: 'cols2' },
                panel('Market breadth', breadthEl, [select(universes.filter((u) => u.id !== 'indices').map((u): [string, string] => [u.id, u.name]), universe, (v) => ((universe = v), void follow().catch(fail)), 'List')]),
                panel('Session', [stats(stat('Market', m.state, m.state === 'OPEN' ? 'up' : ''), stat('Reason', m.reason), stat('Market time', stamp(m.time)), stat('Next open', stamp(m.next_open))), !m.calendar_known && note('The holiday calendar does not cover this year, so a holiday may be shown as a trading day.', 'warn')])),
            lists,
            h('div', { class: 'cols2' }, panel('Paper account', paperEl, [button('Open', () => go('portfolio'), 'small')]), panel('Recent alerts', alertsEl, [button('Manage', () => go('alerts'), 'small')])),
            note(universes.find((u) => u.id === 'nifty50')?.as_of ? `NIFTY 50 membership as of ${universes.find((u) => u.id === 'nifty50')!.as_of}. Percent change is measured from the previous close.` : ''),
        );
        put(breadthEl, loading('Loading prices'));
        void follow().catch((e) => put(breadthEl, problem(e, () => void follow().catch(fail))));
        void mine().catch(fail);
        return () => off.forEach((f) => f());
    },
};
