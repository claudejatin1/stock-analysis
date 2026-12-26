/* Writes the chart's own indicator values for the backend tests, which compare MarketLab's Python maths with
   Vela's independent implementation. Run: npm run fixture -- <bars.json> <out.json> */
import { readFileSync, writeFileSync } from 'node:fs';
import { classicSpecs } from '../vendor/vela/src/core/native-indicators/classics';

const [input, output] = process.argv.slice(2) as [string, string];
const rows = JSON.parse(readFileSync(input, 'utf8')) as [string | number, number, number, number, number, number][];
const time = (t: string | number) => (typeof t === 'number' ? t * 1000 : Date.parse(t.includes('+') ? t : `${t}+05:30`));
const bars = rows.map(([t, open, high, low, close, volume]) => ({ time: time(t), open, high, low, close, volume }));
const out: Record<string, Record<string, (number | null)[]>> = {};
for (const spec of classicSpecs) {
    const inputs = Object.fromEntries(spec.inputs.map((i) => [i.key, i.defval]));
    if (spec.type === 'moving-average') inputs.maType = 'WMA';
    try {
        const plots = spec.compute(bars as never, inputs as never, { timezone: 'Asia/Kolkata' } as never).plots ?? [];
        out[spec.type] = Object.fromEntries(plots.map((p) => [p.key, Array.from(p.values, (v) => (Number.isFinite(v) ? Number((v as number).toPrecision(12)) : null))]));
    } catch (e) {
        console.log(`${spec.type}: ${(e as Error).message}`);
    }
}
const wanted = ['sma', 'ema', 'moving-average', 'vwap', 'supertrend', 'ichimoku-cloud', 'parabolic-sar', 'average-directional-index', 'rsi', 'macd', 'stochastic', 'stochastic-rsi', 'commodity-channel-index', 'williams-percent-r', 'rate-of-change', 'bollinger-bands', 'average-true-range', 'keltner-channels', 'donchian-channels', 'on-balance-volume', 'money-flow-index'];
console.log('missing:', wanted.filter((w) => !out[w]).join(', ') || 'none');
writeFileSync(output, JSON.stringify({ bars: bars.map((b) => [b.time / 1000, b.open, b.high, b.low, b.close, b.volume]), values: Object.fromEntries(wanted.filter((w) => out[w]).map((w) => [w, out[w]])) }));
