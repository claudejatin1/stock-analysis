import { del, get, post, type Json } from '../core/api';
import { openChart } from '../core/app';
import { conditionEditor, loadCatalog } from '../core/conditions';
import { h, put } from '../core/dom';
import { day, int, num, signedPct, stamp, tone } from '../core/format';
import { ask, button, csv, download, fail, field, intervalSelect, note, panel, Runner, select, sourceTag, Table, toast, type Cleanup } from '../core/ui';

/** A daily candle is stamped midnight; only its date means anything. */
const when = (interval: string, ts: number) => (/[dwM]$/.test(interval) ? day(ts) : stamp(ts));

export default {
    title: 'Scanner',
    async mount(el: HTMLElement): Promise<Cleanup> {
        const [cat, presets, universes] = await Promise.all([loadCatalog(), get('/scanner/presets'), get('/universes')]);
        let saved: Json[] = await get('/scanner/saved');
        const req: Json = { universe: 'nifty50', interval: '1d', conditions: structuredClone(presets[0].conditions) };
        const runner = new Runner();
        const out = h('div');
        const form = h('div');
        const result = (r: Json) => {
            const t = new Table<Json>([
                { key: 'trading_symbol', label: 'Symbol', align: 'left', cell: (x) => h('b', null, x.trading_symbol) },
                { key: 'close', label: 'Close', cell: (x) => num(x.close) },
                { key: 'change_pct', label: 'Change', cell: (x) => signedPct(x.change_pct), cls: (x) => tone(x.change_pct), title: 'Against the previous candle of this timeframe' },
                { key: 'volume', label: 'Volume', cell: (x) => int(x.volume) },
                { key: 'relative_volume', label: 'Rel. volume', cell: (x) => num(x.relative_volume), title: 'Volume over its 20-candle average' },
                { key: 'rsi', label: 'RSI 14', cell: (x) => num(x.rsi, 1) },
                { key: 'supertrend', label: 'Supertrend', cell: (x) => (x.supertrend == null ? '–' : x.supertrend > 0 ? 'Up' : 'Down'), cls: (x) => tone(x.supertrend) },
                { key: 'candle', label: 'Candle', cell: (x) => when(r.interval, x.candle) },
            ], { onRow: (x) => openChart(x.groww_symbol, r.interval), empty: 'No instrument meets these conditions now.' }).set(r.matches);
            put(out, panel(`${r.matches.length} of ${r.scanned} match`, [
                h('div', { class: 'row' }, sourceTag(r.basis === 'SIMULATED' ? 'simulated' : 'groww'), note(`${r.conditions}. Checked on closed ${r.interval} candles; the newest is ${when(r.interval, r.candle)}. The candle still forming is not used.`)),
                r.errors.length > 0 && h('details', { class: 'note warn' }, h('summary', null, `${r.errors.length} could not be checked`), r.errors.map((e: Json) => h('div', null, `${e.symbol}: ${e.error}`))),
                t.el,
            ], [button('Export CSV', () => download('scan.csv', csv([['symbol', 'close', 'change_pct', 'volume', 'relative_volume', 'rsi', 'supertrend', 'candle', 'basis'], ...r.matches.map((x: Json) => [x.groww_symbol, x.close, x.change_pct, x.volume, x.relative_volume, x.rsi, x.supertrend, x.candle, r.basis])])), 'small')]));
        };
        const draw = () => {
            const options: [string, string][] = [['', 'Choose'], ...presets.map((p: Json, i: number): [string, string] => [`p${i}`, p.name]), ...saved.map((x, i): [string, string] => [`s${i}`, `Saved: ${x.name}`])];
            put(form, panel('Conditions', [
                h('div', { class: 'row filters' },
                    field('Look in', select(universes.map((u: Json): [string, string] => [u.id, u.count ? `${u.name} (${u.count})` : u.name]), req.universe, (v) => (req.universe = v))),
                    field('Timeframe', intervalSelect(req.interval, (v) => (req.interval = v))),
                    field('Start from', select(options, '', (v) => {
                        const src = v[0] === 'p' ? presets[Number(v.slice(1))] : saved[Number(v.slice(1))]?.scan;
                        if (!src) return;
                        Object.assign(req, structuredClone(v[0] === 'p' ? { conditions: src.conditions } : src));
                        draw();
                    }))),
                conditionEditor(req.conditions, cat.indicators, () => {}),
                h('div', { class: 'row' }, button('Run scan', async () => result(await runner.run(() => post('/scanner/run', req))), 'primary'),
                    button('Save scan', async () => {
                        const name = await ask('Save scan', 'Name');
                        if (!name) return;
                        await post('/scanner/saved', { name, scan: req });
                        saved = await get('/scanner/saved');
                        draw();
                        toast('Scan saved.', 'good');
                    }),
                    saved.length > 0 && select([['', 'Delete a saved scan'], ...saved.map((x): [string, string] => [x.id, x.name])], '', (id) => void del(`/scanner/saved/${id}`).then(async () => ((saved = await get('/scanner/saved')), draw())).catch(fail), 'Delete a saved scan')),
                runner.el,
            ]));
        };
        draw();
        put(el, form, out);
        return () => runner.cancel();
    },
};
