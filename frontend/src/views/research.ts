import { get, post, type Json } from '../core/api';
import { app, openChart, type Instrument } from '../core/app';
import { barChart, heat, lineChart, SERIES } from '../core/charts';
import { h, put } from '../core/dom';
import { day, int, num, pct, short, signedPct, tone } from '../core/format';
import { button, field, iconButton, instrumentInput, into, note, panel, select, sourceTag, stat, stats, Table, tabs, toast } from '../core/ui';

const PERIODS: [string, string][] = [['90', '3 months'], ['180', '6 months'], ['365', '1 year'], ['730', '2 years'], ['1825', '5 years']];

export default {
    title: 'Research',
    async mount(el: HTMLElement): Promise<void> {
        const indices: Instrument[] = await get('/instruments/indices');
        const bench = indices[0]?.groww_symbol ?? '';
        let symbol = app.symbol.startsWith('CSV-') || app.symbol.split('-').length > 3 ? app.settings.default_symbol : app.symbol;
        let days = '365';
        let benchmark = bench;
        const chosen = [...new Set([symbol, bench])].filter(Boolean);
        const body = h('div');

        const overview = () => {
            const out = h('div');
            const load = () => into(out, async () => {
                const r = await get('/research/overview', { symbol, days, benchmark: benchmark || undefined });
                const v = r.volatility;
                const t = r.trend;
                const strength = t.adx == null ? '–' : t.adx >= 40 ? 'Very strong' : t.adx >= 25 ? 'Strong' : t.adx >= 20 ? 'Weak' : 'No clear trend';
                return [
                    panel(`${r.instrument.name ?? r.instrument.trading_symbol} · ${r.instrument.exchange}`, [
                        stats(stat('Last close', num(r.last)), ...Object.entries(r.returns as Record<string, number>).map(([k, x]) => stat(k, signedPct(x), tone(x))), stat('52-week high', num(r.high_52w)), stat('52-week low', num(r.low_52w)), stat('Below the high', pct((r.last / r.high_52w - 1) * 100))),
                        lineChart([{ name: 'Close', points: r.series.close }, { name: 'SMA 50', points: r.series.sma50 }, { name: 'SMA 200', points: r.series.sma200 }], { x: day, y: (x) => num(x, 0), label: 'Closing price with 50 and 200 day averages', height: 280 }),
                    ], [sourceTag(r.source), button('Open chart', () => openChart(r.instrument.groww_symbol, '1d'), 'small')]),
                    h('div', { class: 'cols2' },
                        panel('Trend', [stats(stat('Strength (ADX)', `${num(t.adx, 1)} · ${strength}`), stat('+DI / −DI', `${num(t.plus_di, 1)} / ${num(t.minus_di, 1)}`), stat('Supertrend', t.supertrend, t.supertrend === 'up' ? 'up' : 'down'), stat('RSI 14', num(t.rsi, 1))), new Table<[string, Json]>([{ key: 'n', label: 'Average', align: 'left', value: (x) => x[0] }, { key: 'v', label: 'Value', value: (x) => x[1].value, cell: (x) => num(x[1].value) }, { key: 'd', label: 'Price is', value: (x) => x[1].distance, cell: (x) => (x[1].distance == null ? 'Not enough history' : `${pct(Math.abs(x[1].distance))} ${x[1].distance >= 0 ? 'above' : 'below'}`), cls: (x) => tone(x[1].distance) }]).set(Object.entries(r.averages)).el]),
                        panel('Support and resistance', [new Table<Json>([{ key: 'kind', label: '', align: 'left' }, { key: 'price', label: 'Price', cell: (x) => num(x.price) }, { key: 'away', label: 'Away', cell: (x) => signedPct(x.away) }, { key: 'touches', label: 'Touches' }, { key: 'last', label: 'Last touched', cell: (x) => day(x.last) }], { sort: ['price', -1], empty: 'No level was touched twice.' }).set([...(r.levels.resistance as Json[]).map((x) => ({ ...x, kind: 'Resistance' })), ...(r.levels.support as Json[]).map((x) => ({ ...x, kind: 'Support' }))].map((x) => ({ ...x, away: (x.price / r.last - 1) * 100 }))).el, note(r.levels.method ?? '')])),
                    h('div', { class: 'cols2' },
                        panel('Rolling volatility, per year', [stats(stat('This period', pct(v.annual)), stat('Last 20 days', pct(v.now_20d)), stat('Last 60 days', pct(v.now_60d)), stat('ATR 14', `${num(v.atr)} (${pct(v.atr_percent)})`)), lineChart([{ name: '20 days', points: r.series.vol20 }, { name: '60 days', points: r.series.vol60 }], { x: day, y: (x) => pct(x, 0), label: 'Rolling volatility', height: 180 })]),
                        panel('Drawdown', [stats(stat('Deepest fall', pct(r.max_drawdown), 'down'), stat('Period return', signedPct(r.period_return), tone(r.period_return))), lineChart([{ name: 'Below the peak', points: r.series.drawdown, fill: true, color: SERIES[7] }], { x: day, y: (x) => pct(x, 0), baseline: 0, label: 'Fall from the highest close', height: 180 })])),
                    h('div', { class: 'cols2' },
                        panel('Daily returns', [stats(stat('Days up', pct(r.positive_days, 1)), stat('Best day', signedPct(r.best_day), 'up'), stat('Worst day', signedPct(r.worst_day), 'down'), stat('Candles', int(r.candles))), barChart(r.distribution.map((b: Json) => ({ label: num(b.from, 1), title: `${num(b.from)}% to ${num(b.to)}%`, values: [b.count] })), { names: ['Days'], y: int, label: 'How often each daily return happened' })]),
                        r.benchmark ? panel(`Against ${short(r.benchmark.symbol)}`, stats(stat('Beta', num(r.benchmark.beta)), stat('Correlation', num(r.benchmark.correlation)), stat('Its return', signedPct(r.benchmark.return), tone(r.benchmark.return)), stat('Difference', signedPct(r.benchmark.excess_return), tone(r.benchmark.excess_return)), stat('Tracking error', pct(r.benchmark.tracking_error)))) : panel('Benchmark', note('Choose a different index to compare against.'))),
                    note('Everything here comes from daily candles. Groww’s API has no financial statements, company announcements or analyst estimates, so MarketLab shows none.'),
                ];
            });
            put(body, h('div', { class: 'row filters' }, field('Instrument', instrumentInput(symbol, (i) => ((symbol = i.groww_symbol), void load()), { segment: 'CASH' })), field('Period', select(PERIODS, days, (v) => ((days = v), void load()))), field('Compare with', select([['', 'Nothing'], ...indices.map((i): [string, string] => [i.groww_symbol, i.trading_symbol])], benchmark, (v) => ((benchmark = v), void load())))), out);
            void load();
        };

        const compare = () => {
            const out = h('div');
            const chips = h('div', { class: 'row chips' });
            const load = () => {
                put(chips, chosen.map((s) => h('span', { class: 'chip' }, short(s), iconButton('close', `Remove ${short(s)}`, () => (chosen.splice(chosen.indexOf(s), 1), void load())))));
                if (chosen.length < 2) return void put(out, note('Add at least two instruments.'));
                return into(out, async () => {
                    const r = await post('/research/compare', { symbols: chosen, days: Number(days) });
                    const names: string[] = r.symbols;
                    return [
                        panel(`Performance from ${day(r.start)}`, lineChart(names.map((s) => ({ name: short(s), points: r.performance[s] })), { x: day, y: (x) => pct(x, 0), baseline: 0, label: 'Percent change since the first shared day', height: 300 })),
                        h('div', { class: 'cols2' },
                            panel('Statistics', new Table<Json>([{ key: 'symbol', label: 'Instrument', align: 'left', cell: (x) => short(x.symbol) }, { key: 'return', label: 'Return', cell: (x) => signedPct(x.return), cls: (x) => tone(x.return) }, { key: 'volatility', label: 'Volatility', cell: (x) => pct(x.volatility) }, { key: 'max_drawdown', label: 'Max drawdown', cell: (x) => pct(x.max_drawdown) }, { key: 'return_over_volatility', label: 'Return / risk', cell: (x) => num(x.return_over_volatility), title: 'Average return over volatility, per year, without a risk-free rate' }]).set(r.stats).el),
                            panel('Correlation of daily returns', h('div', { class: 'table-wrap' }, h('table', { class: 'heat' }, h('thead', null, h('tr', null, h('th', null, ''), names.map((s) => h('th', null, short(s))))), h('tbody', null, names.map((s, i) => h('tr', null, h('th', { class: 'l' }, short(s)), r.correlation[i].map((v: number) => h('td', { style: heat(v, 1) }, num(v)))))))))),
                        note(`${int(r.days)} trading days that all of them share.`),
                    ];
                });
            };
            put(body, h('div', { class: 'row filters' }, field('Add', instrumentInput('', (i) => {
                if (chosen.includes(i.groww_symbol)) return;
                if (chosen.length >= 8) return toast('At most 8 at a time.', 'bad');
                chosen.push(i.groww_symbol);
                void load();
            }, { placeholder: 'Add an instrument' })), field('Period', select(PERIODS, days, (v) => ((days = v), void load())))), chips, out);
            void load();
        };
        put(el, tabs([['overview', 'Overview'], ['compare', 'Compare']], 'overview', (id) => (id === 'overview' ? overview() : compare())), body);
        overview();
    },
};
