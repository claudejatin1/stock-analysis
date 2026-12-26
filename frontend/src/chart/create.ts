import { VelaWorkspace } from '@luxalgo/vela/workspace';
import { PineEngine } from '@luxalgo/vela-pinets';
import { get, update, type Json } from '../core/api';
import { app } from '../core/app';
import { installPineEditor } from '../pineEditor';
import { MarketLabProvider, toVela } from './provider';
import './overlay';
import './volumeSma';

let ready = false;
export const velaTimeframe = (interval: string): string => app.intervals.find((i) => i.code === interval)?.vela ?? '15';
/** The chart writes a day as D or 1D; 15 must not be read as 1 and 5. */
const bare = (tf: string): string => tf.toUpperCase().replace(/^1(?=[DWM]$)/, '');
export const intervalOf = (timeframe: string): string | undefined => app.intervals.find((i) => bare(i.vela) === bare(timeframe))?.code;

interface ChartOptions {
    symbol: string;
    interval: string;
    /** Server key under which layouts, drawings and indicators are kept. Without it the chart is a throwaway. */
    store?: string;
}

/** The Vela chart from the trading portal, wired to MarketLab's data. */
export async function createChart(el: HTMLElement, o: ChartOptions): Promise<{ ws: VelaWorkspace; destroy: () => void }> {
    if (!ready) installPineEditor();
    ready = true;
    let saved: string | null = null;
    let timer = 0;
    let latest: string | null = null;
    if (o.store) saved = ((await get(`/store/${o.store}`)).value as string | null) ?? null;
    const flush = () => {
        clearTimeout(timer);
        if (latest == null) return;
        void update(`/store/${o.store}`, { value: latest }).catch(() => {});
        latest = null;
    };
    const provider = new MarketLabProvider();
    const ws = new VelaWorkspace(el, {
        layout: o.store ? '1' : false,
        fullscreenKeepsChrome: true,
        symbol: toVela(o.symbol),
        timeframe: velaTimeframe(o.interval),
        timeframes: app.intervals.map((i) => i.vela),
        timezone: 'Asia/Kolkata',
        theme: app.settings.theme,
        priceStyle: app.settings.default_chart_type,
        live: true,
        bars: 200_000,
        history: { mode: 'paged', pageBars: 500, edgeBars: 50 },
        providers: { marketlab: () => provider },
        engines: { pine: () => new PineEngine() },
        sync: { crosshair: true },
        ...(o.store
            ? {
                  persist: o.store,
                  storage: {
                      get: () => saved,
                      set: (_: string, value: string) => {
                          latest = value;
                          clearTimeout(timer);
                          timer = window.setTimeout(flush, 1500);
                      },
                      remove: () => void update(`/store/${o.store}`, { value: null }),
                  },
              }
            : {}),
    } as Json);
    return {
        ws,
        destroy: () => {
            ws.destroy();
            flush();
        },
    };
}

/** Backend indicator and its parameters, as the chart's own study. */
const INPUTS: Record<string, Record<string, string>> = {
    supertrend: { length: 'atrLength', multiplier: 'mult' },
    'ichimoku-cloud': { conversion: 'conversionLength', base: 'baseLength', span: 'spanBLength', displacement: 'displacement' },
    'parabolic-sar': { start: 'start', step: 'increment', maximum: 'maximum' },
    'average-directional-index': { length: 'diLength', smoothing: 'adxLength' },
    macd: { fast: 'fastLength', slow: 'slowLength', signal: 'signalLength' },
    stochastic: { k: 'kLength', smooth: 'kSmoothing', d: 'dLength' },
    'stochastic-rsi': { rsi_length: 'rsiLength', length: 'stochLength', k: 'kSmoothing', d: 'dLength' },
    'bollinger-bands': { length: 'length', deviations: 'mult' },
    'keltner-channels': { length: 'length', multiplier: 'mult', atr_length: 'atrLength' },
};
export function chartInputs(type: string, params: Json): Json {
    const map = INPUTS[type] ?? { length: 'length' };
    const out: Json = {};
    for (const [k, v] of Object.entries(params)) if (map[k]) out[map[k]!] = v;
    if (type === 'moving-average') out.maType = 'WMA';
    if (['sma', 'ema', 'moving-average', 'rsi'].includes(type) && params.source) out.source = { hl2: 'HL2', hlc3: 'HLC3', ohlc4: 'OHLC4' }[params.source as string] ?? params.source[0].toUpperCase() + params.source.slice(1);
    return out;
}
