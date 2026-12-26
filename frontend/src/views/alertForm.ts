import { post, update, type Json } from '../core/api';
import { conditionEditor, loadCatalog, price, value } from '../core/conditions';
import { h, put } from '../core/dom';
import { num } from '../core/format';
import { socket } from '../core/socket';
import { button, check, dialog, field, instrumentInput, intervalSelect, note, numberInput, select, textInput, toast } from '../core/ui';

const ind = (id: string, output: string, params: Json): Json => ({ kind: 'indicator', id, output, params });
const PRESETS: Record<string, [string, () => Json]> = {
    rsi: ['RSI threshold', () => ({ left: ind('rsi', 'value', { length: 14 }), op: 'crosses_above', right: value(70) })],
    macd: ['MACD crossover', () => ({ left: ind('macd', 'macd', { fast: 12, slow: 26, signal: 9 }), op: 'crosses_above', right: ind('macd', 'signal', { fast: 12, slow: 26, signal: 9 }) })],
    ema: ['EMA crossover', () => ({ left: ind('ema', 'value', { length: 9 }), op: 'crosses_above', right: ind('ema', 'value', { length: 21 }) })],
    volume: ['Volume spike', () => ({ left: ind('relative_volume', 'value', { length: 20 }), op: '>', right: value(2) })],
    custom: ['Custom condition', () => ({ left: price(), op: 'crosses_above', right: ind('ema', 'value', { length: 20 }) })],
};

export async function openAlert(symbol: string, existing: Json | null, saved: () => void): Promise<void> {
    const cat = await loadCatalog();
    const a: Json = existing
        ? structuredClone(existing)
        : { symbol, kind: 'price', op: 'crosses', value: socket.quotes.get(symbol)?.ltp ?? null, interval: '15m', minutes: 15, conditions: { op: 'AND', items: [] }, repeat: false, enabled: true, note: '' };
    let preset = a.kind === 'condition' ? 'custom' : a.kind;
    const body = h('div', { class: 'stack' });
    const draw = () => {
        const kinds: [string, string][] = [['price', 'Price level'], ...Object.entries(PRESETS).map(([k, v]): [string, string] => [k, v[0]]), ['oi_change', 'Open interest change']];
        put(body,
            field('Instrument', instrumentInput(a.symbol, (i) => {
                a.symbol = i.groww_symbol;
                if (a.kind === 'price') a.value = null;
                draw();
            })),
            field('Alert on', select(kinds, preset, (v) => {
                preset = v;
                a.kind = v === 'price' || v === 'oi_change' ? v : 'condition';
                if (PRESETS[v]) a.conditions = { op: 'AND', items: [PRESETS[v][1]()] };
                if (v === 'oi_change') a.value = 10;
                draw();
            })),
            a.kind === 'price' && h('div', { class: 'grid2' }, field('When price', select([['crosses', 'crosses'], ['above', 'goes above'], ['below', 'goes below']], a.op, (v) => (a.op = v))), field(`Level (last ${num(socket.quotes.get(a.symbol)?.ltp)})`, numberInput(a.value, (v) => (a.value = Number.isFinite(v) ? v : null)))),
            a.kind === 'oi_change' && h('div', { class: 'grid2' }, field('Change in % (negative for a fall)', numberInput(a.value, (v) => (a.value = Number.isFinite(v) ? v : null))), field('Within minutes', numberInput(a.minutes, (v) => (a.minutes = Math.round(v)), { min: 1, max: 1440 }))),
            a.kind === 'oi_change' && note('Needs an option contract. MarketLab compares its own snapshots of the option chain, so it can only fire after it has collected them for that long.'),
            a.kind === 'condition' && field('Timeframe', intervalSelect(a.interval, (v) => (a.interval = v))),
            a.kind === 'condition' && conditionEditor(a.conditions, cat.indicators, () => {}),
            a.kind === 'condition' && note('Checked once at each candle close, so it does not flicker while a candle forms.'),
            field('Note', textInput(a.note, (v) => (a.note = v), { maxlength: 300, placeholder: 'Optional' })),
            check('Repeat (otherwise it switches off after firing once)', a.repeat, (v) => (a.repeat = v)),
        );
    };
    draw();
    const d = dialog(existing ? 'Edit alert' : 'New alert', body, [
        button('Cancel', () => d.close()),
        button('Save alert', async () => {
            const doc = { ...a, enabled: true };
            const r = existing ? await update(`/alerts/${existing.id}`, doc) : await post('/alerts', doc);
            d.close();
            toast(`Alert set: ${r.text}`, 'good');
            saved();
        }, 'primary'),
    ], 'wide');
}
