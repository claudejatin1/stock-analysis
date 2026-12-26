import type { Json } from './api';

export interface Quote {
    symbol: string;
    ltp: number | null;
    prev_close: number | null;
    change: number | null;
    change_pct: number | null;
    volume: number | null;
    oi: number | null;
    open: number | null;
    high: number | null;
    low: number | null;
    exchange_time: number | null;
    received_time: number | null;
    status: 'LIVE' | 'DELAYED' | 'DISCONNECTED' | 'HISTORICAL' | 'SIMULATED';
}
type Handler = (data: Json) => void;

/** One WebSocket for the page. Subscriptions are counted, survive reconnects and are shared between panels. */
class Socket {
    readonly quotes = new Map<string, Quote>();
    connected = false;
    private ws: WebSocket | null = null;
    private subs = new Map<string, Set<Handler>>(); // "kind|symbol"
    private types = new Map<string, Set<Handler>>();
    private delay = 500;
    private pending = new Map<string, Set<string>>(); // "op|kind" to symbols
    private stopped = false;

    connect(): void {
        this.stopped = false;
        const ws = (this.ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/ws`));
        ws.onopen = () => {
            this.connected = true;
            this.delay = 500;
            for (const key of this.subs.keys()) this.queue('subscribe', key);
            this.emit('socket', true);
        };
        ws.onmessage = (e) => {
            const m = JSON.parse(e.data as string) as { type: string; data: Json };
            if (m.type === 'quotes') for (const q of m.data as Quote[]) this.setQuote(q);
            else if (m.type === 'depth') this.fire(`depth|${m.data.symbol}`, m.data);
            else if (m.type === 'candle') this.fire(`candle:${m.data.interval}|${m.data.symbol}`, m.data.bar);
            this.emit(m.type, m.data);
        };
        ws.onclose = () => {
            if (this.ws !== ws) return;
            this.connected = false;
            this.emit('socket', false);
            if (this.stopped) return;
            setTimeout(() => !this.stopped && this.ws === ws && this.connect(), this.delay);
            this.delay = Math.min(this.delay * 2, 10_000);
        };
    }

    stop(): void {
        this.stopped = true;
        this.ws?.close();
    }

    on(type: string, fn: Handler): () => void {
        const set = this.types.get(type) ?? new Set();
        this.types.set(type, set.add(fn));
        return () => set.delete(fn);
    }

    subscribe(kind: string, symbol: string, fn: Handler): () => void {
        const key = `${kind}|${symbol}`;
        let set = this.subs.get(key);
        if (!set) {
            this.subs.set(key, (set = new Set()));
            this.queue('subscribe', key);
        }
        set.add(fn);
        const known = kind === 'ltp' && this.quotes.get(symbol);
        if (known) fn(known);
        return () => {
            if (!set.delete(fn) || set.size || this.subs.get(key) !== set) return;
            this.subs.delete(key);
            this.queue('unsubscribe', key);
        };
    }

    /** Follow prices of many instruments with one handler. */
    prices(symbols: string[], fn: (q: Quote) => void): () => void {
        const offs = symbols.map((x) => this.subscribe('ltp', x, fn));
        return () => offs.forEach((off) => off());
    }

    private setQuote(q: Quote): void {
        this.quotes.set(q.symbol, q);
        this.fire(`ltp|${q.symbol}`, q);
    }
    private fire(key: string, data: Json): void {
        for (const fn of [...(this.subs.get(key) ?? [])]) fn(data);
    }
    private emit(type: string, data: Json): void {
        for (const fn of [...(this.types.get(type) ?? [])]) fn(data);
    }

    /** Batch changes made in the same tick into one message per kind. */
    private queue(op: string, key: string): void {
        if (!this.connected) return;
        const [kind, symbol] = [key.slice(0, key.indexOf('|')), key.slice(key.indexOf('|') + 1)];
        if (!this.pending.size) queueMicrotask(() => this.flush());
        const id = `${op}|${kind}`;
        const other = this.pending.get(`${op === 'subscribe' ? 'unsubscribe' : 'subscribe'}|${kind}`);
        if (other?.delete(symbol)) return;
        this.pending.set(id, (this.pending.get(id) ?? new Set()).add(symbol));
    }
    private flush(): void {
        const all = [...this.pending];
        this.pending.clear();
        for (const [id, set] of all) {
            const [op, kind] = [id.slice(0, id.indexOf('|')), id.slice(id.indexOf('|') + 1)];
            const symbols = [...set];
            for (let i = 0; i < symbols.length; i += 500) this.ws?.send(JSON.stringify({ op, kind, symbols: symbols.slice(i, i + 500) }));
        }
    }
}
export const socket = new Socket();
