import { get, post, update, type Json } from './api';
import { socket } from './socket';

export interface Instrument {
    groww_symbol: string;
    exchange: string;
    segment: string;
    trading_symbol: string;
    name: string | null;
    instrument_type: string;
    underlying_symbol: string | null;
    expiry_date: string | null;
    expired: boolean;
    strike_price: number | null;
    lot_size: number | null;
    tick_size: number | null;
    [k: string]: unknown;
}
export interface Interval {
    code: string;
    vela: string;
    minutes: number;
}

/** What every screen shares: server state, settings, the active instrument, recents and favourites. */
class App {
    state: Json = null;
    symbol = 'NSE-NIFTY';
    interval = '15m';
    recents: string[] = [];
    favourites: string[] = [];
    private listeners = new Set<() => void>();
    private skew = 0;

    get settings(): Json {
        return this.state.settings;
    }
    get simulated(): boolean {
        return this.state.simulated;
    }
    get intervals(): Interval[] {
        return this.state.intervals;
    }
    /** Market time: real, or the replayed session's in demo mode. */
    now(): number {
        return Date.now() / 1000 + this.skew;
    }
    async load(): Promise<void> {
        this.state = await get('/state');
        this.skew = this.state.time - Date.now() / 1000;
        this.changed();
    }
    async start(): Promise<void> {
        await this.load();
        const [r, f, a] = await Promise.all(['recents', 'favourites', 'active'].map((k) => get(`/store/${k}`)));
        this.recents = r.value ?? [];
        this.favourites = f.value ?? [];
        this.symbol = a.value?.symbol ?? this.settings.default_symbol;
        this.interval = a.value?.interval ?? this.settings.default_interval;
    }
    onChange(fn: () => void): () => void {
        this.listeners.add(fn);
        return () => this.listeners.delete(fn);
    }
    changed(): void {
        for (const fn of [...this.listeners]) fn();
    }
    select(symbol: string, interval = this.interval): void {
        if (symbol === this.symbol && interval === this.interval && this.recents[0] === symbol) return;
        this.symbol = symbol;
        this.interval = interval;
        this.recents = [symbol, ...this.recents.filter((x) => x !== symbol)].slice(0, 20);
        void update('/store/recents', { value: this.recents }).catch(() => {});
        void update('/store/active', { value: { symbol, interval } }).catch(() => {});
        this.changed();
    }
    async favourite(symbol: string): Promise<boolean> {
        const on = !this.favourites.includes(symbol);
        const next = on ? [...this.favourites, symbol] : this.favourites.filter((x) => x !== symbol);
        await update('/store/favourites', { value: next });
        this.favourites = next;
        this.changed();
        return on;
    }
    async setMode(mode: 'live' | 'demo'): Promise<void> {
        await post('/mode', { mode });
        socket.quotes.clear();
        location.reload();
    }
    async save(patch: Json): Promise<Json> {
        const r = await update('/settings', patch);
        this.state.settings = r.settings;
        this.changed();
        return r;
    }
}
export const app = new App();

const cache = new Map<string, Promise<Instrument>>();
export function instrument(symbol: string): Promise<Instrument> {
    let p = cache.get(symbol);
    if (!p) {
        p = get('/instruments/detail', { symbol });
        p.catch(() => cache.delete(symbol));
        cache.set(symbol, p);
    }
    return p;
}

export const go = (view: string, params: Record<string, string> = {}): void => {
    const q = new URLSearchParams(params);
    location.hash = `#/${view}${q.size ? `?${q}` : ''}`;
};
export const openChart = (symbol: string, interval?: string): void => {
    app.select(symbol, interval);
    go('charting', { symbol });
};
