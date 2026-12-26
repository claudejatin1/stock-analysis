import { get, type Json } from '../core/api';
import { app, openChart, type Instrument } from '../core/app';
import { h, put } from '../core/dom';
import { num, short, tone } from '../core/format';
import { socket } from '../core/socket';
import { button, dialog, fail, field, into, livePrice, note, panel, quoteCells, select, status, Table, tabs, textInput, type Cleanup } from '../core/ui';
import { depthPanel, details, orderTicket, quoteStats } from './ticket';

const PAGE = 100;

export default {
    title: 'Markets',
    mount(el: HTMLElement): Cleanup {
        let off: Cleanup[] = [];
        const clear = () => {
            off.forEach((f) => f());
            off = [];
        };
        const body = h('div');
        const priced = (rows: Instrument[], extra: Json[] = []) => {
            const t = new Table<Instrument>([
                { key: 'trading_symbol', label: 'Symbol', align: 'left', cell: (r) => h('b', null, r.trading_symbol) },
                { key: 'name', label: 'Name', align: 'left', cell: (r) => r.name ?? '' },
                { key: 'exchange', label: 'Exchange', align: 'left' },
                { key: 'ltp', label: 'LTP', value: (r) => socket.quotes.get(r.groww_symbol)?.ltp, cell: (r) => quoteCells.ltp(r.groww_symbol) },
                { key: 'pct', label: 'Change', value: (r) => socket.quotes.get(r.groww_symbol)?.change_pct, cell: (r) => quoteCells.pct(r.groww_symbol), cls: (r) => tone(socket.quotes.get(r.groww_symbol)?.change) },
                ...(extra as []),
                { key: 'status', label: 'Data', sort: false, cell: (r) => status(socket.quotes.get(r.groww_symbol)?.status) },
                { key: 'go', label: '', sort: false, cell: (r) => button('Chart', () => openChart(r.groww_symbol), 'small') },
            ], { key: (r) => r.groww_symbol, onRow: (r) => openInstrument(r) }).set(rows);
            off.push(socket.prices(rows.map((r) => r.groww_symbol), (q) => {
                const r = rows.find((x) => x.groww_symbol === q.symbol);
                if (r) t.refresh(r);
            }));
            return t.el;
        };
        const show = (id: string) => {
            clear();
            if (id === 'indices') void into(body, async () => panel('Indices', priced(await get('/instruments/indices'))));
            else if (id === 'browse') browse();
            else if (id === 'derivatives') void into(body, derivatives);
            else
                void into(body, async () => {
                    const list = id === 'recent' ? app.recents : app.favourites;
                    const rows = (await Promise.all(list.map((s) => get('/instruments/detail', { symbol: s }).catch(() => null)))).filter(Boolean);
                    return panel(id === 'recent' ? 'Recently viewed' : 'Favourites', rows.length ? priced(rows) : note(id === 'recent' ? 'Instruments you open on the chart appear here.' : 'Use the star beside the chart to add favourites.'));
                });
        };

        const browse = () => {
            const q: Json = { q: '', exchange: '', segment: '', kind: '', offset: 0 };
            const list = h('div');
            const load = (): Promise<void> => {
                clear();
                return into(list, async () => {
                    const rows: Instrument[] = await get('/instruments/search', { ...q, limit: PAGE });
                    return [
                        rows.length ? priced(rows, [{ key: 'instrument_type', label: 'Type' }, { key: 'expiry_date', label: 'Expiry' }, { key: 'strike_price', label: 'Strike', cell: (r: Instrument) => num(r.strike_price) }, { key: 'lot_size', label: 'Lot' }]) : note('Nothing matches.'),
                        h('div', { class: 'row pager' }, q.offset > 0 && button('Previous', () => ((q.offset -= PAGE), load()), 'small'), h('span', null, `${q.offset + 1} to ${q.offset + rows.length}`), rows.length === PAGE && button('Next', () => ((q.offset += PAGE), load()), 'small')),
                    ];
                });
            };
            const set = (k: string) => (v: string) => ((q[k] = v), (q.offset = 0), void load());
            put(body, panel('Instrument browser', [h('div', { class: 'row filters' },
                field('Search', textInput('', set('q'), { placeholder: 'Symbol or name, then Enter' })),
                field('Exchange', select([['', 'All'], 'NSE', 'BSE'], '', set('exchange'))),
                field('Segment', select([['', 'All'], 'CASH', 'FNO'], '', set('segment'))),
                field('Type', select([['', 'All'], ['EQ', 'Stock'], ['IDX', 'Index'], ['FUT', 'Future'], ['CE', 'Call'], ['PE', 'Put']], '', set('kind')))), list]));
            void load();
        };

        /** Contracts come from Groww's own expiry and contract lists; none is ever put together by hand. */
        const derivatives = async () => {
            const unds: Json[] = await get('/instruments/underlyings');
            if (!unds.length) return note('No derivatives are listed. Connect to Groww or refresh the instrument list in Settings.');
            let [und, expiry, type] = [unds[0]!, '', 'FUT'];
            const list = h('div');
            const bar = h('div', { class: 'row filters' });
            const loadContracts = () => {
                clear();
                return into(list, async () => {
                    const all: Instrument[] = await get('/instruments/contracts', { exchange: und.exchange, underlying: und.underlying_symbol, expiry });
                    const rows = all.filter((c) => c.instrument_type === type);
                    return rows.length ? priced(rows, [{ key: 'strike_price', label: 'Strike', cell: (r: Instrument) => num(r.strike_price) }, { key: 'lot_size', label: 'Lot' }]) : note(`No ${type} contract for this expiry.`);
                });
            };
            const loadExpiries = async () => {
                const ex: string[] = await get('/instruments/expiries', { exchange: und.exchange, underlying: und.underlying_symbol });
                expiry = ex[0] ?? '';
                put(bar,
                    field('Underlying', select(unds.map((u, i): [string, string] => [String(i), `${u.underlying_symbol} (${u.exchange})`]), String(unds.indexOf(und)), (v) => ((und = unds[Number(v)]!), void loadExpiries().catch(fail)))),
                    field('Expiry', select(ex, expiry, (v) => ((expiry = v), void loadContracts()))),
                    field('Contract', select([['FUT', 'Futures'], ['CE', 'Calls'], ['PE', 'Puts']], type, (v) => ((type = v), void loadContracts()))));
                await loadContracts();
            };
            await loadExpiries();
            return panel('Futures and options', [bar, list]);
        };

        put(el, tabs([['indices', 'Indices'], ['browse', 'All instruments'], ['derivatives', 'Futures and options'], ['favourites', 'Favourites'], ['recent', 'Recent']], 'indices', show), body);
        show('indices');
        return clear;
    },
};

function openInstrument(i: Instrument): void {
    const off: Cleanup[] = [];
    const trade = h('div');
    void orderTicket(i.groww_symbol, off).then((t) => put(trade, t)).catch(fail);
    const info = h('div');
    void details(i.groww_symbol).then((d) => put(info, d)).catch(fail);
    const d = dialog(`${short(i.groww_symbol)} · ${i.exchange}`, h('div', { class: 'cols2' }, h('div', null, livePrice(i.groww_symbol, off), quoteStats(i.groww_symbol, off), depthPanel(i.groww_symbol, off), info), trade), [button('Open chart', () => (d.close(), openChart(i.groww_symbol)), 'primary')], 'wide');
    d.addEventListener('close', () => off.forEach((f) => f()));
}
