import { del, get, post, update, type Json } from '../core/api';
import { app, instrument, openChart } from '../core/app';
import { h, put } from '../core/dom';
import { clock, int, short, tone } from '../core/format';
import { socket } from '../core/socket';
import { ask, button, confirm, csv, download, empty, fail, iconButton, instrumentInput, panel, quoteCells, status, Table, tabs, toast, type Cleanup } from '../core/ui';
import { alertDialog } from './ticket';

export default {
    title: 'Watchlists',
    async mount(el: HTMLElement): Promise<Cleanup> {
        let lists: Json[] = await get('/watchlists');
        let active: string = lists.find((w) => w.id === app.settings.default_watchlist)?.id ?? lists[0]?.id ?? '';
        let off: Cleanup = () => {};
        const reload = async () => {
            lists = await get('/watchlists');
            draw();
        };
        const save = async (w: Json) => {
            const r = await update(`/watchlists/${w.id}`, { name: w.name, symbols: w.symbols });
            if (r.unknown.length) toast(`Not found: ${r.unknown.join(', ')}`, 'bad');
            await reload();
        };
        const create = async (name: string, symbols: string[] = []) => {
            const w = await post('/watchlists', { name, symbols });
            active = w.id;
            if (w.unknown.length) toast(`Not found and left out: ${w.unknown.slice(0, 8).join(', ')}`, 'bad');
            await reload();
        };
        const add = button('New watchlist', async () => {
            const name = await ask('New watchlist', 'Name');
            if (name) await create(name);
        }, 'small');
        const file = h('input', { type: 'file', accept: '.csv,.txt,.json', hidden: true });
        file.addEventListener('change', async () => {
            const f = file.files?.[0];
            file.value = '';
            if (!f) return;
            try {
                const text = await f.text();
                // One symbol per line, a CSV whose first column is the symbol, or this app's own JSON export.
                const doc = f.name.endsWith('.json') ? (JSON.parse(text) as Json) : null;
                const symbols: string[] = doc ? doc.symbols : text.split(/\r?\n/).map((l) => l.split(',')[0]!.replace(/"/g, '').trim()).filter((s) => s && !/^symbol$/i.test(s));
                await create(doc?.name ?? f.name.replace(/\.\w+$/, ''), symbols.slice(0, 300));
                toast('Watchlist imported.', 'good');
            } catch (e) {
                fail(e instanceof SyntaxError ? new Error('That JSON file cannot be read.') : e);
            }
        });
        const imp = button('Import', () => file.click(), 'small', 'Import a list of symbols (CSV, text or JSON)');

        const draw = () => {
            off();
            off = () => {};
            const w = lists.find((x) => x.id === active) ?? lists[0];
            if (!w) return put(el, file, empty('A watchlist keeps the instruments you follow in one table with live prices.', add, imp));
            active = w.id;
            const syms: string[] = w.symbols;
            const move = (s: string, by: number) => {
                const i = syms.indexOf(s);
                const j = i + by;
                if (j < 0 || j >= syms.length) return;
                [syms[i], syms[j]] = [syms[j]!, syms[i]!];
                return save(w);
            };
            const q = (s: string) => socket.quotes.get(s);
            const t = new Table<string>([
                { key: 's', label: 'Symbol', align: 'left', value: (s) => s, cell: (s) => h('b', null, short(s)) },
                { key: 'x', label: 'Exchange', align: 'left', value: (s) => s.split('-')[0], cell: (s) => s.split('-')[0]! },
                { key: 'ltp', label: 'LTP', value: (s) => q(s)?.ltp, cell: quoteCells.ltp },
                { key: 'ch', label: 'Change', value: (s) => q(s)?.change, cell: quoteCells.change, cls: (s) => tone(q(s)?.change) },
                { key: 'pct', label: 'Change %', value: (s) => q(s)?.change_pct, cell: quoteCells.pct, cls: (s) => tone(q(s)?.change) },
                { key: 'v', label: 'Volume', value: (s) => q(s)?.volume, cell: (s) => int(q(s)?.volume) },
                { key: 'u', label: 'Updated', value: (s) => q(s)?.received_time, cell: (s) => clock(q(s)?.received_time), title: 'When this app received the price' },
                { key: 'd', label: 'Data', sort: false, cell: (s) => status(q(s)?.status) },
                { key: 'a', label: '', sort: false, cell: (s) => h('span', { class: 'row-tools' }, iconButton('up', 'Move up', () => move(s, -1)), iconButton('down', 'Move down', () => move(s, 1)), iconButton('alerts', 'New alert', () => alertDialog(s, null, () => {})), iconButton('trash', 'Remove', () => ((w.symbols = syms.filter((x) => x !== s)), save(w)))) },
            ], { key: (s) => s, onRow: (s) => openChart(s), empty: 'Add an instrument above.' }).set(syms);
            off = socket.prices(syms, (x) => t.refresh(x.symbol));
            put(el, file,
                h('div', { class: 'row' }, tabs(lists.map((x): [string, string] => [x.id, x.name]), active, (id) => ((active = id), draw())), h('span', { class: 'spacer' }), add, imp),
                panel(w.name, [h('div', { class: 'row' }, instrumentInput('', (i) => {
                    if (syms.includes(i.groww_symbol)) return toast('Already in this list.');
                    w.symbols = [...syms, i.groww_symbol];
                    void save(w).catch(fail);
                }, { placeholder: 'Add an instrument' })), t.el], [
                    button('Rename', async () => {
                        const name = await ask('Rename watchlist', 'Name', w.name);
                        if (name) await save({ ...w, name });
                    }, 'small'),
                    button('Make default', async () => (await app.save({ default_watchlist: w.id }), toast('This list opens first from now on.', 'good')), 'small'),
                    button('Export', async () => download(`${w.name}.csv`, csv([['symbol', 'name', 'exchange'], ...(await Promise.all(syms.map((s) => instrument(s)))).map((i) => [i.groww_symbol, i.name, i.exchange])])), 'small'),
                    button('Delete', async () => {
                        if (!(await confirm('Delete watchlist', `Delete “${w.name}” and its ${syms.length} instruments from this app?`, 'Delete'))) return;
                        await del(`/watchlists/${w.id}`);
                        active = '';
                        await reload();
                    }, 'small'),
                ]));
        };
        draw();
        return () => off();
    },
};
