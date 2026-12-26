import { call, del, get, post, query, type Json } from '../core/api';
import { app, openChart } from '../core/app';
import { h, put } from '../core/dom';
import { bytes, day, int, isoDay, num, short, stamp } from '../core/format';
import { button, check, confirm, dateInput, dialog, fail, field, iconButton, instrumentInput, into, note, panel, Runner, select, sourceTag, stat, stats, Table, tabs, textInput, toast, type Cleanup } from '../core/ui';

const id = (x: Json) => ({ source: x.source, symbol: x.symbol, interval: x.interval });
const save = (path: string) => void h('a', { href: `/api${path}`, download: '' }).click();

export default {
    title: 'Data Manager',
    mount(el: HTMLElement): Cleanup {
        const body = h('div');
        const runner = new Runner();
        const now = app.now();
        const q: Json = { symbols: [app.symbol], intervals: ['5m'], start: isoDay(now, 365), end: isoDay(now), force: false };

        const downloads = () => {
            const out = h('div');
            const chips = h('div', { class: 'row chips' });
            const draw = () => put(chips, q.symbols.map((s: string) => h('span', { class: 'chip' }, short(s), iconButton('close', `Remove ${short(s)}`, () => ((q.symbols = q.symbols.filter((x: string) => x !== s)), draw())))));
            draw();
            put(body, panel('Download history', [
                h('div', { class: 'row filters' }, field('Add instrument', instrumentInput('', (i) => {
                    if (!q.symbols.includes(i.groww_symbol)) q.symbols.push(i.groww_symbol);
                    draw();
                })), field('From', dateInput(q.start, (v) => (q.start = v))), field('To', dateInput(q.end, (v) => (q.end = v)))),
                chips,
                h('div', { class: 'row' }, app.intervals.map((i) => check(i.code, q.intervals.includes(i.code), (on) => (q.intervals = on ? [...q.intervals, i.code] : q.intervals.filter((x: string) => x !== i.code)))), h('span', { class: 'spacer' }), check('Download again even if stored', q.force, (v) => (q.force = v))),
                h('div', { class: 'row' }, button('Download', async () => {
                    if (!q.symbols.length || !q.intervals.length) return toast('Choose an instrument and a timeframe.', 'bad');
                    put(out);
                    const r = await runner.run(() => post('/data/download', q));
                    put(out, panel('Finished', r.reports.map(report)));
                }, 'primary')), runner.el,
                note('Long periods are split into the pieces Groww allows (30 days for 1 to 5 minutes, 90 days for 10 to 30 minutes, 180 days above) and joined again. What is already stored is not asked for twice. Groww’s history starts in 2020.'),
            ]), out);
        };
        const report = (r: Json) => h('div', { class: 'report' }, h('h3', null, `${short(r.symbol)} ${r.interval}`), stats(
            stat('Asked for', `${day(r.requested.start)} to ${day(r.requested.end)}`), stat('Available', r.available ? `${day(r.available.start)} to ${day(r.available.end)}` : 'Nothing'), stat('Candles in range', int(r.candles)), stat('Downloaded now', r.from_cache ? 'None, already stored' : int(r.downloaded)), stat('Pieces', `${r.done} of ${r.chunks}`), stat('Failed', int(r.failed.length), r.failed.length ? 'down' : ''), stat('Duplicates removed', int(r.duplicates)), stat('Rejected rows', int(r.rejected_count))),
        [...r.notes, ...r.failed.map((x: Json) => `Failed: ${day(x.start)} to ${day(x.end)}. ${x.error}`), ...r.empty.map((x: Json) => `No candles: ${day(x.start)} to ${day(x.end)}`), ...r.rejected.map((x: Json) => `Rejected ${x.time}: ${x.problem}`)].slice(0, 30).map((x) => note(x, x.startsWith('Failed') ? 'warn' : '')));

        const datasets = () => into(body, async () => {
            const rows: Json[] = await get('/data/datasets');
            return panel(`Stored datasets (${rows.length})`, new Table<Json>([
                { key: 'symbol', label: 'Instrument', align: 'left', cell: (x) => h('b', null, short(x.symbol)) }, { key: 'exchange', label: 'Exchange', align: 'left' }, { key: 'segment', label: 'Segment', align: 'left' }, { key: 'interval', label: 'Timeframe' }, { key: 'first', label: 'First', cell: (x) => stamp(x.first) }, { key: 'last', label: 'Last', cell: (x) => stamp(x.last) }, { key: 'candles', label: 'Candles', cell: (x) => int(x.candles) }, { key: 'source', label: 'Source', cell: (x) => sourceTag(x.source) }, { key: 'downloaded_at', label: 'Downloaded', cell: (x) => stamp(x.downloaded_at) },
                { key: 'x', label: '', sort: false, cell: (x) => h('span', { class: 'row-tools' }, button('Check', () => integrity(x), 'small'), iconButton('download', 'Export CSV', () => save(`/data/export${query(id(x))}`)), iconButton('trash', 'Delete', async () => {
                    if (!(await confirm('Delete dataset', `Delete ${int(x.candles)} stored ${x.interval} candles of ${short(x.symbol)}? ${x.source === 'csv' ? 'You would have to import the file again.' : 'They can be downloaded again.'}`, 'Delete'))) return;
                    await del('/data/datasets', id(x));
                    await datasets();
                })) },
            ], { height: 560, onRow: (x) => browse(x), empty: 'Nothing stored yet. Charts and backtests store what they load.' }).set(rows).el);
        });
        const browse = (x: Json) => {
            let offset = 0;
            const box = h('div');
            const load = (): Promise<void> => into(box, async () => {
                const r = await get('/data/rows', { ...id(x), offset, limit: 100 });
                return [new Table<Json>([{ key: 'time', label: 'Time (IST)', align: 'left', sort: false, cell: (c) => stamp(c.ts) }, ...['open', 'high', 'low', 'close'].map((k) => ({ key: k, label: k, sort: false, cell: (c: Json) => num(c[k]) })), { key: 'volume', label: 'Volume', sort: false, cell: (c) => int(c.volume) }, { key: 'oi', label: 'OI', sort: false, cell: (c) => int(c.oi) }], { height: 420 }).set(r.rows).el, h('div', { class: 'row pager' }, offset > 0 && button('Newer', () => ((offset -= 100), load()), 'small'), h('span', null, `${int(offset + 1)} to ${int(offset + r.rows.length)} of ${int(r.total)}`), offset + 100 < r.total && button('Older', () => ((offset += 100), load()), 'small'))];
            });
            const d = dialog(`${short(x.symbol)} ${x.interval}`, box, [button('Open chart', () => (d.close(), openChart(x.symbol, x.interval)))], 'wide');
            void load();
        };
        const integrity = async (x: Json) => {
            const r = await get('/data/integrity', id(x));
            const list = (rows: Json[], text: (y: Json) => string) => h('ul', { class: 'notes scroll' }, rows.map((y) => h('li', null, text(y))));
            dialog(`Integrity · ${short(x.symbol)} ${x.interval}`, [
                stats(stat('Candles', int(r.candles)), stat('Duplicates', int(r.duplicates), r.duplicates ? 'down' : ''), stat('Impossible prices', int(r.invalid), r.invalid ? 'down' : ''), stat('Days missing', int(r.missing_total), r.missing_total ? 'down' : ''), stat('Short days', int(r.short_total)), stat('Zero volume', int(r.zero_volume)), stat('No volume given', int(r.no_volume)), stat('No OI given', int(r.no_oi))),
                r.calendar_note && note(r.calendar_note),
                r.missing_days?.length > 0 && [h('h3', null, 'Missing days'), list(r.missing_days, (y) => `${y.date}${y.certain ? '' : ' (may be a holiday)'}`)].reduce((a, b) => (a.append(b), a), h('div')),
                r.short_days?.length > 0 && [h('h3', null, 'Days with fewer candles than a full session'), list(r.short_days, (y) => `${y.date}: ${y.candles} of ${y.expected}`)].reduce((a, b) => (a.append(b), a), h('div')),
                note('MarketLab never fills a gap with made-up candles.'),
            ], [], 'wide');
        };

        const importer = () => {
            const file = h('input', { type: 'file', accept: '.csv,text/csv' });
            const name = textInput('', undefined, { placeholder: 'e.g. MY NIFTY DATA', maxlength: 40 });
            const interval = select(app.intervals.map((i) => i.code), '1d');
            const out = h('div');
            put(body, panel('Import candles from CSV', [
                note('The file needs columns for time (or date), open, high, low and close; volume and oi are optional. Times without a zone are read as Indian time. Imported data gets its own CSV symbol and never mixes with Groww data.'),
                h('div', { class: 'row filters' }, field('File', file), field('Name', name), field('Timeframe of the candles', interval)),
                button('Import', async () => {
                    const f = file.files?.[0];
                    if (!f || !name.value.trim()) return toast('Choose a file and a name.', 'bad');
                    const form = new FormData();
                    form.append('file', f);
                    const r = await call('POST', `/data/import${query({ name: name.value, interval: interval.value })}`, form);
                    put(out, stats(stat('Imported', int(r.candles)), stat('From', stamp(r.first)), stat('To', stamp(r.last)), stat('Duplicates removed', int(r.duplicates)), stat('Rejected rows', int(r.rejected), r.rejected ? 'down' : '')), ...r.examples.map((x: Json) => note(`${x.time}: ${x.problem}`)), button('Open chart', () => openChart(r.symbol, r.interval)));
                    toast('Imported.', 'good');
                }, 'primary'), out,
            ]));
        };
        const storage = (): Promise<void> => into(body, async () => {
            const r = await get('/data/storage');
            const names: Record<string, string> = { candles: 'Candles', instruments: 'Instruments', coverage: 'Download records', oi_snapshots: 'OI snapshots', docs: 'Watchlists, strategies and settings' };
            return [panel('Storage', [stats(stat('Database', r.database), stat('Size', bytes(r.bytes)), ...Object.entries(r.rows).map(([k, v]) => stat(names[k] ?? k, int(v)))), h('div', { class: 'row' },
                button('Download a backup', () => save('/data/backup')), button('Compact database', async () => (await post('/data/compact'), toast('Database compacted.', 'good'), storage()))),
                note('The backup holds your candles, watchlists, strategies, paper account and settings. It holds no Groww credentials. To restore, stop MarketLab and put the file at data/marketlab.db.')]),
            panel('Instrument list', [stats(stat('Instruments', int(app.state.instruments.count)), stat('Updated', stamp(app.state.instruments.refreshed_at))), button('Refresh from Groww', async () => {
                const x = await post('/instruments/refresh');
                await app.load();
                toast(`${int(x.count)} instruments loaded.`, 'good');
                await storage();
            })])];
        });
        const show = (x: string) => {
            if (x === 'download') downloads();
            else if (x === 'import') importer();
            else void (x === 'datasets' ? datasets() : storage()).catch(fail);
        };
        put(el, tabs([['download', 'Download'], ['datasets', 'Datasets'], ['import', 'Import'], ['storage', 'Storage and backup']], 'download', show), body);
        downloads();
        return () => runner.cancel();
    },
};
