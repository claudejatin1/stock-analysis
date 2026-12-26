import { ApiError, follow, get, type Job, type Json } from './api';
import { app, type Instrument } from './app';
import { h, icon, put } from './dom';
import { NONE, short } from './format';
import { socket, type Quote } from './socket';
import * as f from './format';

export type Cleanup = () => void;
type Node_ = Node | string | number | null | undefined | false;

// ── messages ──
export function toast(message: string, kind: 'info' | 'good' | 'bad' = 'info', ms = 4500): void {
    const host = document.querySelector('#toasts')!;
    const el = h('div', { class: `toast ${kind}`, role: kind === 'bad' ? 'alert' : 'status' }, message);
    host.append(el);
    while (host.childElementCount > 4) host.firstElementChild!.remove();
    setTimeout(() => el.remove(), kind === 'bad' ? ms * 1.6 : ms);
}
export const message = (e: unknown): string => (e instanceof Error ? e.message : String(e));
export const fail = (e: unknown): void => {
    if (e instanceof ApiError && e.code === 'cancelled') toast('Cancelled.');
    else toast(message(e), 'bad');
};
/** Run an action from a button: it is disabled meanwhile, and any problem is shown. */
export async function act(button: HTMLButtonElement | null, fn: () => Promise<unknown>): Promise<void> {
    if (button) button.disabled = true;
    try {
        await fn();
    } catch (e) {
        fail(e);
    } finally {
        if (button) button.disabled = false;
    }
}
export function button(label: Node_ | Node_[], fn: (b: HTMLButtonElement) => unknown, cls = '', title?: string): HTMLButtonElement {
    const b = h('button', { type: 'button', class: `btn ${cls}`, title, 'aria-label': title }, ...(Array.isArray(label) ? label : [label]));
    b.addEventListener('click', () => {
        const r = fn(b);
        if (r instanceof Promise) void act(b, () => r);
    });
    return b;
}
export const iconButton = (name: string, title: string, fn: (b: HTMLButtonElement) => unknown): HTMLButtonElement => button(icon(name, 15), fn, 'icon', title);

// ── states ──
export const empty = (text: string, ...more: Node_[]): HTMLElement => h('div', { class: 'empty' }, h('p', null, text), ...more);
export const loading = (text = 'Loading'): HTMLElement => h('div', { class: 'empty loading' }, text);
export const problem = (e: unknown, retry?: () => void): HTMLElement => h('div', { class: 'empty bad' }, h('p', null, message(e)), retry && button('Try again', retry));
export const note = (text: Node_, kind = ''): HTMLElement => h('p', { class: `note ${kind}` }, text);

/** Load into an element: a loading line, then the result, or the problem with a retry. */
export async function into(el: Element, fn: () => Promise<Node_ | Node_[]>): Promise<void> {
    put(el, loading());
    try {
        const r = await fn();
        put(el, ...(Array.isArray(r) ? r : [r]));
    } catch (e) {
        put(el, problem(e, () => void into(el, fn)));
    }
}

// ── labels ──
const STATUS_HELP: Record<string, string> = {
    LIVE: 'A fresh price from the exchange feed.',
    DELAYED: 'The last known price; no fresh tick has arrived recently.',
    DISCONNECTED: 'The live feed is not connected.',
    HISTORICAL: 'The market is closed. This is the last stored price.',
    SIMULATED: 'Demo mode. This is not a real price.',
};
export const status = (x: string | undefined): HTMLElement => h('span', { class: `tag ${(x ?? '').toLowerCase()}`, title: STATUS_HELP[x ?? ''] ?? '' }, x ?? NONE);
export const sourceTag = (source: string): HTMLElement => (source === 'simulated' ? status('SIMULATED') : source === 'csv' ? h('span', { class: 'tag' }, 'IMPORTED') : status('HISTORICAL'));

export const panel = (title: Node_, body: Node_ | Node_[], tools: Node_[] = [], cls = ''): HTMLElement =>
    h('section', { class: `panel ${cls}` }, h('header', null, h('h2', null, title), h('div', { class: 'tools' }, ...tools)), h('div', { class: 'body' }, ...(Array.isArray(body) ? body : [body])));
export const stat = (label: string, value: Node_, cls = '', hint?: string): HTMLElement => h('div', { class: 'stat', title: hint }, h('dt', null, label), h('dd', { class: cls }, value));
export const stats = (...items: HTMLElement[]): HTMLElement => h('dl', { class: 'stats' }, ...items);

// ── form fields ──
export function field(label: string, input: Node_, hint?: string): HTMLElement {
    return h('label', { class: 'field', title: hint }, h('span', null, label), input);
}
export function select(options: (string | [string, string])[], value: string, onChange?: (v: string) => void, label?: string): HTMLSelectElement {
    const el = h('select', { 'aria-label': label }, options.map((o) => h('option', { value: Array.isArray(o) ? o[0] : o }, Array.isArray(o) ? o[1] : o)));
    el.value = value;
    if (onChange) el.addEventListener('change', () => onChange(el.value));
    return el;
}
export function numberInput(value: number | '' | null, onChange?: (v: number) => void, attrs: Record<string, unknown> = {}): HTMLInputElement {
    const el = h('input', { type: 'number', step: 'any', inputmode: 'decimal', ...attrs, value: value ?? '' });
    if (onChange) el.addEventListener('change', () => onChange(el.valueAsNumber));
    return el;
}
export function textInput(value: string, onChange?: (v: string) => void, attrs: Record<string, unknown> = {}): HTMLInputElement {
    const el = h('input', { type: 'text', ...attrs, value });
    if (onChange) el.addEventListener('change', () => onChange(el.value));
    return el;
}
export const dateInput = (value: string, onChange?: (v: string) => void): HTMLInputElement => textInput(value, onChange, { type: 'date' });
export function check(label: string, value: boolean, onChange?: (v: boolean) => void): HTMLElement {
    const el = h('input', { type: 'checkbox', checked: value });
    if (onChange) el.addEventListener('change', () => onChange(el.checked));
    return h('label', { class: 'check' }, el, label);
}
export const intervalSelect = (value: string, onChange?: (v: string) => void, only?: (minutes: number) => boolean): HTMLSelectElement =>
    select(app.intervals.filter((i) => !only || only(i.minutes)).map((i) => i.code), value, onChange, 'Timeframe');

export function tabs(items: [string, string][], active: string, onChange: (id: string) => void): HTMLElement {
    const el = h('div', { class: 'tabs', role: 'tablist' });
    for (const [id, label] of items) {
        const b = h('button', { type: 'button', role: 'tab', 'aria-selected': String(id === active) }, label);
        b.addEventListener('click', () => {
            el.querySelectorAll('button').forEach((x) => x.setAttribute('aria-selected', String(x === b)));
            onChange(id);
        });
        el.append(b);
    }
    return el;
}

// ── dialogs ──
export function dialog(title: string, body: Node_ | Node_[], buttons: HTMLElement[] = [], cls = ''): HTMLDialogElement {
    const d = h('dialog', { class: `dialog ${cls}`, 'aria-label': title });
    d.append(h('header', null, h('h2', null, title), iconButton('close', 'Close', () => d.close())), h('div', { class: 'body' }, ...(Array.isArray(body) ? body : [body])));
    if (buttons.length) d.append(h('footer', null, ...buttons));
    d.addEventListener('close', () => d.remove());
    d.addEventListener('pointerdown', (e) => e.target === d && d.close());
    // Letters typed in a dialog must not reach the chart's keyboard shortcuts.
    d.addEventListener('keydown', (e) => e.stopPropagation());
    document.body.append(d);
    d.showModal();
    return d;
}
export function confirm(title: string, text: string, yes: string, danger = true): Promise<boolean> {
    return new Promise((done) => {
        let answer = false;
        const d = dialog(title, h('p', null, text), [
            button('Cancel', () => d.close()),
            button(yes, () => {
                answer = true;
                d.close();
            }, danger ? 'danger' : 'primary'),
        ]);
        d.addEventListener('close', () => done(answer));
    });
}
export function ask(title: string, label: string, value = '', yes = 'Save'): Promise<string | null> {
    return new Promise((done) => {
        let answer: string | null = null;
        const input = textInput(value, undefined, { maxlength: 80 });
        const ok = () => {
            if (!input.value.trim()) return;
            answer = input.value.trim();
            d.close();
        };
        input.addEventListener('keydown', (e) => e.key === 'Enter' && ok());
        const d = dialog(title, field(label, input), [button('Cancel', () => d.close()), button(yes, ok, 'primary')]);
        d.addEventListener('close', () => done(answer));
        input.select();
    });
}

// ── instrument search ──
interface PickOptions {
    segment?: string;
    kinds?: string[];
    placeholder?: string;
}
function resultRow(i: Instrument): HTMLElement {
    return h('span', { class: 'result' }, h('b', null, i.trading_symbol), h('small', null, i.name ?? ''), h('em', null, `${i.exchange} ${i.instrument_type}`));
}
/** A text box that suggests instruments. The choice is always a listed instrument, never free text. */
export function instrumentInput(value: string, onPick: (i: Instrument) => void, options: PickOptions = {}): HTMLElement {
    const input = h('input', { type: 'text', autocomplete: 'off', spellcheck: 'false', role: 'combobox', 'aria-expanded': 'false', placeholder: options.placeholder ?? 'Search symbol or name', 'aria-label': 'Instrument', value: short(value) });
    const list = h('div', { class: 'suggest', role: 'listbox', hidden: true });
    const el = h('div', { class: 'instrument-input' }, input, list);
    let chosen = value;
    let items: Instrument[] = [];
    let at = 0;
    let timer = 0;
    let turn = 0;
    const close = () => {
        list.hidden = true;
        input.setAttribute('aria-expanded', 'false');
        input.value = short(chosen);
    };
    const pick = (i: Instrument) => {
        // An empty box is for adding to a list, so it empties again.
        chosen = value ? i.groww_symbol : '';
        close();
        onPick(i);
    };
    const draw = () => {
        put(list, items.length ? items.map((i, n) => {
            const b = h('button', { type: 'button', role: 'option', tabindex: '-1', 'aria-selected': String(n === at) }, resultRow(i));
            b.addEventListener('pointerdown', (e) => {
                e.preventDefault();
                pick(i);
            });
            return b;
        }) : h('div', { class: 'none' }, 'Nothing matches.'));
        list.children[at]?.scrollIntoView({ block: 'nearest' });
    };
    const search = async () => {
        const mine = ++turn;
        try {
            const r: Instrument[] = await get('/instruments/search', { q: input.value, segment: options.segment, limit: 40 });
            if (mine !== turn) return;
            items = options.kinds ? r.filter((i) => options.kinds!.includes(i.instrument_type)) : r;
            at = 0;
            list.hidden = false;
            input.setAttribute('aria-expanded', 'true');
            draw();
        } catch (e) {
            fail(e);
        }
    };
    input.addEventListener('focus', () => {
        input.select();
        void search();
    });
    input.addEventListener('input', () => {
        clearTimeout(timer);
        // What is listed no longer matches what is typed.
        items = [];
        list.hidden = true;
        timer = window.setTimeout(search, 120);
    });
    input.addEventListener('blur', close);
    input.addEventListener('keydown', async (e) => {
        if (e.key === 'Enter' && !items.length && input.value) {
            e.preventDefault();
            clearTimeout(timer);
            await search();
            if (items[0]) {
                pick(items[0]);
                input.blur();
            }
        } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            at = Math.max(0, Math.min(items.length - 1, at + (e.key === 'ArrowDown' ? 1 : -1)));
            draw();
        } else if (e.key === 'Enter' && items[at] && !list.hidden) {
            e.preventDefault();
            pick(items[at]!);
            input.blur();
        } else if (e.key === 'Escape') input.blur();
    });
    return el;
}

// ── tables ──
export interface Column<T> {
    key: string;
    label: string;
    value?: (r: T) => unknown; // for sorting; defaults to r[key]
    cell?: (r: T) => Node_;
    align?: 'left' | 'right';
    cls?: (r: T) => string;
    sort?: boolean;
    title?: string;
}
interface TableOptions<T> {
    key?: (r: T) => string;
    onRow?: (r: T) => void;
    empty?: string;
    sort?: [string, 1 | -1];
    height?: number; // virtualised above 200 rows
    rowClass?: (r: T) => string;
}
const ROW = 28;
/** Sortable table. Long lists draw only the rows in view. */
export class Table<T> {
    readonly el: HTMLElement;
    private body = h('tbody');
    private head = h('tr');
    private rows: T[] = [];
    private view: T[] = [];
    private sort: [string, 1 | -1] | null;
    private trs = new Map<string, HTMLTableRowElement>();
    private first = -1;

    constructor(private cols: Column<T>[], private o: TableOptions<T> = {}) {
        this.sort = o.sort ?? null;
        this.el = h('div', { class: 'table-wrap', tabindex: '0', style: o.height ? `max-height:${o.height}px` : '' }, h('table', null, h('thead', null, this.head), this.body));
        this.el.addEventListener('scroll', () => this.view.length > 200 && this.draw());
        this.drawHead();
    }
    private drawHead(): void {
        put(this.head, this.cols.map((c) => {
            const on = this.sort?.[0] === c.key;
            const th = h('th', { class: c.align === 'left' ? 'l' : '', title: c.title, 'aria-sort': on ? (this.sort![1] > 0 ? 'ascending' : 'descending') : undefined });
            if (c.sort === false || !c.label) th.append(c.label);
            else {
                const b = h('button', { type: 'button' }, c.label, on ? (this.sort![1] > 0 ? ' ▲' : ' ▼') : '');
                b.addEventListener('click', () => {
                    this.sort = [c.key, on ? (-this.sort![1] as 1 | -1) : c.align === 'left' ? 1 : -1];
                    this.drawHead();
                    this.set(this.rows);
                });
                th.append(b);
            }
            return th;
        }));
    }
    private val(c: Column<T>, r: T): unknown {
        return c.value ? c.value(r) : (r as Record<string, unknown>)[c.key];
    }
    set(rows: T[]): this {
        this.rows = rows;
        this.view = [...rows];
        const c = this.sort && this.cols.find((x) => x.key === this.sort![0]);
        if (c) {
            const dir = this.sort![1];
            this.view.sort((a, b) => {
                const [x, y] = [this.val(c, a), this.val(c, b)] as [any, any]; // eslint-disable-line @typescript-eslint/no-explicit-any
                if (x == null || y == null) return x == null ? (y == null ? 0 : 1) : -1; // missing values stay last
                return (x < y ? -1 : x > y ? 1 : 0) * dir;
            });
        }
        this.first = -1;
        this.trs.clear();
        this.draw();
        return this;
    }
    private row(r: T): HTMLTableRowElement {
        const tr = h('tr', { class: `${this.o.onRow ? 'click ' : ''}${this.o.rowClass?.(r) ?? ''}` });
        this.fill(tr, r);
        if (this.o.onRow) {
            tr.tabIndex = 0;
            tr.addEventListener('click', (e) => !(e.target as Element).closest('button,a,input,select') && this.o.onRow!(r));
            tr.addEventListener('keydown', (e) => e.key === 'Enter' && e.target === tr && this.o.onRow!(r));
        }
        if (this.o.key) this.trs.set(this.o.key(r), tr);
        return tr;
    }
    private fill(tr: HTMLTableRowElement, r: T): void {
        put(tr, this.cols.map((c) => {
            const v = c.cell ? c.cell(r) : this.val(c, r);
            return h('td', { class: `${c.align === 'left' ? 'l ' : ''}${c.cls?.(r) ?? ''}` }, v == null ? NONE : (v as Node_));
        }));
    }
    /** Redraw one row in place (live prices). */
    refresh(r: T): void {
        const tr = this.o.key && this.trs.get(this.o.key(r));
        if (tr) this.fill(tr, r);
    }
    private draw(): void {
        const n = this.view.length;
        if (!n) return put(this.body, h('tr', null, h('td', { colspan: this.cols.length, class: 'l none' }, this.o.empty ?? 'Nothing here yet.')));
        if (n <= 200) return put(this.body, this.view.map((r) => this.row(r)));
        const size = Math.ceil((this.el.clientHeight || 600) / ROW) + 20;
        const first = Math.max(0, Math.min(n - size, Math.floor(this.el.scrollTop / ROW) - 10));
        if (first === this.first) return;
        this.first = first;
        this.trs.clear();
        const pad = (rows: number) => h('tr', { class: 'pad', 'aria-hidden': 'true' }, h('td', { colspan: this.cols.length, style: `height:${rows * ROW}px;padding:0;border:0` }));
        const shown = this.view.slice(first, first + size);
        put(this.body, pad(first), shown.map((r) => this.row(r)), pad(Math.max(0, n - first - shown.length)));
    }
}

export const quoteCells = {
    ltp: (s: string) => f.num(socket.quotes.get(s)?.ltp),
    change: (s: string) => f.signed(socket.quotes.get(s)?.change),
    pct: (s: string) => f.signedPct(socket.quotes.get(s)?.change_pct),
};
/** Live price text for one instrument. */
export function livePrice(symbol: string, off: Cleanup[]): HTMLElement {
    const el = h('span', { class: 'live-price' });
    off.push(socket.subscribe('ltp', symbol, (q: Quote) => put(el, h('b', null, f.num(q.ltp)), h('span', { class: f.tone(q.change) }, `${f.signed(q.change)} (${f.signedPct(q.change_pct)})`), status(q.status))));
    return el;
}

// ── background work ──
export class Runner {
    readonly el = h('div', { class: 'runner', hidden: true });
    private abort: AbortController | null = null;
    get busy(): boolean {
        return this.abort != null;
    }
    async run(start: () => Promise<Job>, onProgress?: (j: Job) => void): Promise<Json> {
        this.cancel();
        const mine = (this.abort = new AbortController());
        const bar = h('progress', { max: 1, value: 0 });
        const text = h('span', null, 'Starting');
        put(this.el, bar, text, button('Cancel', () => mine.abort()));
        this.el.hidden = false;
        try {
            return await follow(await start(), (j) => {
                bar.value = j.progress;
                text.textContent = j.message || j.state;
                onProgress?.(j);
            }, mine.signal);
        } finally {
            if (this.abort === mine) {
                this.abort = null;
                this.el.hidden = true;
            }
        }
    }
    cancel(): void {
        this.abort?.abort();
        this.abort = null;
    }
}

export function download(name: string, text: string, type = 'text/csv'): void {
    const a = h('a', { href: URL.createObjectURL(new Blob([text], { type })), download: name });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
/** Cells that a spreadsheet would run as a formula are written as text. */
export const csv = (rows: unknown[][]): string =>
    rows.map((r) => r.map((v) => {
        let t = v == null ? '' : String(v);
        if (/^[=+@\t]/.test(t) || (t.startsWith('-') && Number.isNaN(Number(t)))) t = `'${t}`;
        return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
    }).join(',')).join('\n');
