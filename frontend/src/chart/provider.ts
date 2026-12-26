import { DataUnavailableError, type BarRange, type DataProvider, type ProviderInfo, type SymbolDescriptor, type SymbolInfo } from '@luxalgo/vela';
import { get, type Json } from '../core/api';
import { app, instrument } from '../core/app';
import { socket } from '../core/socket';
import { toast } from '../core/ui';

interface Bar {
    time: number;
    open: number;
    high: number;
    low: number;
    close: number;
    volume?: number;
}
type Row = [number, number, number, number, number, number | null, number | null];
const bar = (r: Row): Bar => ({ time: r[0] * 1000, open: r[1], high: r[2], low: r[3], close: r[4], ...(r[5] == null ? {} : { volume: r[5] }) });

/** Vela may upper-case what is typed into it; contract symbols such as NSE-NIFTY-29Dec26-24100-CE keep their case here. */
const canonical = new Map<string, string>();
export const toVela = (symbol: string): string => {
    canonical.set(symbol.toUpperCase(), symbol);
    return symbol;
};
export const fromVela = (ticker: string): string => {
    const bare = ticker.replace(/^marketlab:/i, '');
    return canonical.get(bare.toUpperCase()) ?? bare;
};
const code = (tf: string): string | undefined => {
    const t = tf.toUpperCase().replace(/^1([DWM])$/, '$1');
    return app.intervals.find((i) => i.vela.toUpperCase().replace(/^1([DWM])$/, '$1') === t)?.code;
};

/** The chart's only data source: MarketLab's own candle API and live feed. */
export class MarketLabProvider implements DataProvider {
    private list: Promise<SymbolDescriptor[]> | null = null;
    private told = new Set<string>();

    info(): ProviderInfo {
        return {
            name: 'marketlab',
            displayName: app.simulated ? 'Simulated data' : 'Groww',
            requiresApiKey: false,
            supportedTimeframes: app.intervals.map((i) => i.vela),
            capabilities: { enumerate: true, partialList: true, stream: true, symbolInfo: true },
        } as ProviderInfo;
    }

    listSymbols(): Promise<SymbolDescriptor[]> {
        this.list ??= get('/instruments/all').then((rows: [string, string, string][]) => rows.map(([ticker, description, type]) => ({ ticker: toVela(ticker), description, type: type === 'IDX' ? 'index' : type === 'FUT' ? 'futures' : 'stock' })));
        this.list.catch(() => (this.list = null));
        return this.list;
    }

    async getSymbolInfo(ticker: string): Promise<SymbolInfo | undefined> {
        const i = await instrument(fromVela(ticker)).catch(() => null);
        if (!i) return undefined;
        toVela(i.groww_symbol);
        return {
            ticker: i.groww_symbol,
            description: `${i.name ?? i.trading_symbol}${app.simulated ? ' · SIMULATED' : ''}`,
            type: i.instrument_type === 'IDX' ? 'index' : i.segment === 'FNO' ? 'futures' : 'stock',
            timezone: 'Asia/Kolkata',
            session: '0915-1530',
            currency: 'INR',
            mintick: i.tick_size ?? 0.05,
            volume: i.instrument_type !== 'IDX',
        } as SymbolInfo;
    }

    async getBars(ticker: string, timeframe: string, range: BarRange): Promise<Bar[]> {
        const interval = code(timeframe);
        const symbol = fromVela(ticker);
        if (!interval) throw new DataUnavailableError({ reason: 'timeframe', symbol, timeframe }, `Groww has no ${timeframe} candles.`);
        // `end` is exclusive for the server and inclusive for the chart.
        const end = range.to != null ? Math.floor(range.to / 1000) + 1 : undefined;
        const params: Json = { symbol, interval, end };
        if (range.limit != null) params.limit = Math.min(20_000, range.limit);
        else if (range.from != null) Object.assign(params, { start: Math.floor(range.from / 1000), limit: 20_000 });
        try {
            const r = await get('/candles', params);
            toVela(r.symbol);
            if (r.report.failed.length) this.tell(`${symbol}: part of the history could not be downloaded. ${r.report.failed[0].error}`);
            const rows = (r.rows as Row[]).map(bar);
            return range.from != null ? rows.filter((b) => b.time >= range.from!) : rows;
        } catch (e) {
            this.tell(`${symbol}: ${(e as Error).message}`);
            void app.load().catch(() => {}); // the bar at the top then says what to do
            throw e;
        }
    }

    private tell(text: string): void {
        if (this.told.has(text)) return;
        this.told.add(text);
        setTimeout(() => this.told.delete(text), 15_000);
        toast(text, 'bad');
    }

    subscribe(ticker: string, timeframe: string, onBar: (b: Bar) => void): () => void {
        const interval = code(timeframe);
        if (!interval) return () => {};
        const symbol = fromVela(ticker);
        let last = 0;
        let stopped = false;
        const push = (b: Bar) => {
            if (stopped || b.time < last) return;
            last = b.time;
            onBar(b);
        };
        const off = socket.subscribe(`candle:${interval}`, symbol, (r: Row) => push(bar(r)));
        // Candles missed while the connection was down come from history.
        const offSocket = socket.on('socket', (up: boolean) => {
            if (up && last) void this.getBars(symbol, timeframe, { from: last }).then((rows) => rows.forEach(push)).catch(() => {});
        });
        return () => {
            stopped = true;
            off();
            offSocket();
        };
    }
}
