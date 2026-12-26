import { get, type Json } from './api';
import { h, put } from './dom';
import { iconButton, numberInput, select, textInput, button } from './ui';

let catalog: Promise<Json> | null = null;
export const loadCatalog = (): Promise<Json> => (catalog ??= get('/strategies/catalog').catch((e) => {
    catalog = null;
    throw e;
}));

export const value = (v: number | string): Json => ({ kind: 'value', value: v });
export const price = (field = 'close'): Json => ({ kind: 'price', field });
const PRICES = [['close', 'Close'], ['open', 'Open'], ['high', 'High'], ['low', 'Low'], ['volume', 'Volume'], ['oi', 'Open interest'], ['hl2', '(H+L)/2'], ['hlc3', '(H+L+C)/3'], ['ohlc4', '(O+H+L+C)/4']];
const OPS: [string, string][] = [['>', 'is above'], ['<', 'is below'], ['>=', 'is at or above'], ['<=', 'is at or below'], ['==', 'equals'], ['crosses_above', 'crosses above'], ['crosses_below', 'crosses below']];
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

function operand(o: Json, other: Json, inds: Json[], changed: () => void, redraw: () => void): HTMLElement {
    const key = o.kind === 'price' ? `p:${o.field}` : o.kind === 'indicator' ? `i:${o.id}` : o.kind;
    const what = h('select', { 'aria-label': 'Compare' });
    what.append(h('option', { value: 'value' }, 'Number'), h('option', { value: 'time' }, 'Time of day'), h('option', { value: 'weekday' }, 'Weekday'));
    what.append(h('optgroup', { label: 'Price and volume' }, PRICES.map(([k, l]) => h('option', { value: `p:${k}` }, l!))));
    for (const g of [...new Set(inds.map((i) => i.group as string))]) what.append(h('optgroup', { label: g }, inds.filter((i) => i.group === g).map((i) => h('option', { value: `i:${i.id}` }, i.name))));
    what.value = key;
    what.addEventListener('change', () => {
        for (const k of Object.keys(o)) delete o[k];
        const v = what.value;
        if (v.startsWith('p:')) Object.assign(o, price(v.slice(2)));
        else if (v.startsWith('i:')) {
            const i = inds.find((x) => x.id === v.slice(2))!;
            Object.assign(o, { kind: 'indicator', id: i.id, output: i.outputs[0], params: Object.fromEntries(i.params.map((p: Json) => [p.name, p.default])) });
        } else if (v === 'value') Object.assign(o, value(other.kind === 'time' ? '09:30' : 0));
        else {
            Object.assign(o, { kind: v });
            if (other.kind === 'value') other.value = v === 'time' ? '09:30' : 0;
        }
        changed();
        redraw();
    });
    const el = h('span', { class: 'operand' }, what);
    if (o.kind === 'value') {
        if (other.kind === 'time') el.append(textInput(String(o.value), (v) => ((o.value = v || '09:15'), changed()), { type: 'time', 'aria-label': 'Time' }));
        else if (other.kind === 'weekday') el.append(select(DAYS.map((d, i) => [String(i), d]), String(o.value), (v) => ((o.value = Number(v)), changed()), 'Day'));
        else el.append(numberInput(Number(o.value), (v) => ((o.value = Number.isFinite(v) ? v : 0), changed()), { class: 'w-n', 'aria-label': 'Number' }));
        return el;
    }
    if (o.kind === 'indicator') {
        const i = inds.find((x) => x.id === o.id)!;
        for (const p of i.params) {
            const set = (v: unknown) => ((o.params = { ...o.params, [p.name]: v }), changed());
            const now = o.params?.[p.name] ?? p.default;
            el.append(h('label', { class: 'mini' }, p.name.replace(/_/g, ' '), p.options.length ? select(p.options, now, set) : numberInput(now, (v) => Number.isFinite(v) && set(p.integer ? Math.round(v) : v), { min: p.min, max: p.max, step: p.integer ? 1 : 'any' })));
        }
        if (i.outputs.length > 1) el.append(select(i.outputs.map((x: string) => [x, x.replace(/_/g, ' ')]), o.output || i.outputs[0], (v) => ((o.output = v), changed()), 'Line'));
    }
    if (o.kind === 'price' || o.kind === 'indicator') {
        el.append(h('label', { class: 'mini', title: 'Use the value this many candles earlier' }, 'bars back', numberInput(o.offset ?? 0, (v) => ((o.offset = Math.max(0, Math.round(v) || 0)), changed()), { min: 0, max: 500, step: 1 })));
        if ((o.multiplier ?? 1) !== 1 || other.kind !== 'value') el.append(h('label', { class: 'mini', title: 'Multiply by this number' }, '×', numberInput(o.multiplier ?? 1, (v) => ((o.multiplier = Number.isFinite(v) ? v : 1), changed()))));
    }
    return el;
}

/** Edits a condition group in place. Groups nest, so "A and (B or C)" is possible. */
export function conditionEditor(group: Json, inds: Json[], changed: () => void, depth = 0): HTMLElement {
    const el = h('div', { class: `conditions d${depth}` });
    const draw = () => {
        group.items ??= [];
        const rows = group.items.map((item: Json, n: number) => {
            const drop = iconButton('close', 'Remove', () => {
                group.items.splice(n, 1);
                changed();
                draw();
            });
            const join = n === 0 ? h('span', { class: 'join' }, 'When') : select([['AND', 'and'], ['OR', 'or']], group.op ?? 'AND', (v) => {
                group.op = v;
                changed();
                draw();
            }, 'Join with');
            if (item.items) return h('div', { class: 'condition nested' }, join, conditionEditor(item, inds, changed, depth + 1), drop);
            return h('div', { class: 'condition' }, join, operand(item.left, item.right, inds, changed, draw), select(OPS, item.op, (v) => ((item.op = v), changed()), 'Comparison'), operand(item.right, item.left, inds, changed, draw), drop);
        });
        put(el, rows.length ? rows : h('p', { class: 'note' }, 'No conditions yet.'), h('div', { class: 'row' },
            button('Add condition', () => {
                group.items.push({ left: price(), op: '>', right: { kind: 'indicator', id: 'ema', output: 'value', params: { length: 20, source: 'close' } } });
                changed();
                draw();
            }, 'small'),
            depth < 2 && button('Add group', () => {
                group.items.push({ op: group.op === 'OR' ? 'AND' : 'OR', items: [{ left: price(), op: '>', right: value(0) }] });
                changed();
                draw();
            }, 'small'),
        ));
    };
    draw();
    return el;
}
