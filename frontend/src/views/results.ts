import type { Json } from '../core/api';
import { barChart, heat, lineChart, SERIES } from '../core/charts';
import { h, put } from '../core/dom';
import { compact, day, duration, int, num, pct, rupees, short, signedPct, signedRupees, stamp, tone } from '../core/format';
import { button, csv, dialog, download, fail, note, panel, sourceTag, stat, stats, Table, tabs, type Cleanup } from '../core/ui';
import { chartInputs, createChart, intervalOf, velaTimeframe } from '../chart/create';
import { setOverlay } from '../chart/overlay';
import { fromVela, toVela } from '../chart/provider';
import { loadCatalog } from '../core/conditions';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const sec = (d: string) => Date.parse(`${d}T00:00:00+05:30`) / 1000;

export function metricsBlock(m: Json): HTMLElement {
    return h('div', { class: 'metric-groups' },
        group('Result', stat('Net P&L', signedRupees(m.net_pnl), tone(m.net_pnl)), stat('Gross P&L', signedRupees(m.gross_pnl), tone(m.gross_pnl)), stat('Charges', rupees(m.charges)), stat('Slippage (in gross)', rupees(m.slippage)), stat('Total return', signedPct(m.return_percent), tone(m.return_percent)), stat('CAGR', signedPct(m.cagr_percent), tone(m.cagr_percent), 'Shown for tests of at least 90 days')),
        group('Risk', stat('Max drawdown', pct(m.max_drawdown_percent), 'down'), stat('Average drawdown', pct(m.average_drawdown_percent)), stat('Sharpe', num(m.sharpe), '', 'From daily returns above the risk-free rate, per year'), stat('Sortino', num(m.sortino)), stat('Recovery factor', num(m.recovery_factor)), stat('Time in market', pct(m.exposure_percent, 1))),
        group('Trades', stat('Trades', int(m.trades)), stat('Won / lost', `${m.wins} / ${m.losses}`), stat('Win rate', pct(m.win_rate, 1)), stat('Profit factor', num(m.profit_factor)), stat('Expectancy per trade', signedRupees(m.expectancy), tone(m.expectancy)), stat('Average holding', duration(m.average_holding_minutes))),
        group('Wins and losses', stat('Average profit', rupees(m.average_profit), 'up'), stat('Average loss', rupees(m.average_loss), 'down'), stat('Reward to risk', num(m.risk_reward)), stat('Most wins in a row', int(m.max_consecutive_wins)), stat('Most losses in a row', int(m.max_consecutive_losses)), stat('Final equity', rupees(m.final_equity))));
}
const group = (title: string, ...items: HTMLElement[]) => h('div', null, h('h3', null, title), stats(...items));

/** Everything about one finished backtest. */
export function resultView(r: Json, kind: 'strategy' | 'options', extra: HTMLElement[] = []): { el: HTMLElement; destroy: Cleanup } {
    const m = r.metrics;
    const body = h('div');
    let destroy: Cleanup = () => {};
    const eq: number[][] = r.equity;
    const show = (id: string) => {
        destroy();
        destroy = () => {};
        if (id === 'summary') put(body, summary());
        else if (id === 'trades') put(body, trades());
        else if (id === 'chart') chart();
        else if (id === 'data') put(body, dataTab());
    };
    const summary = () => {
        const months: Json[] = r.monthly;
        const years = [...new Set(months.map((x) => x.year as number))];
        const max = Math.max(1, ...months.map((x) => Math.abs(x.return)));
        const daily: [string, number][] = r.daily;
        // Many days share a pixel, so long tests show weeks.
        const weekly = daily.length > 260;
        const buckets = new Map<string, number>();
        for (const [d, v] of daily) {
            const t = new Date(`${d}T00:00:00Z`);
            if (weekly) t.setUTCDate(t.getUTCDate() - ((t.getUTCDay() + 6) % 7));
            const k = t.toISOString().slice(0, 10);
            buckets.set(k, (buckets.get(k) ?? 0) + v);
        }
        return [
            metricsBlock(m),
            m.trades > 0 && m.trades < 30 && note(`Only ${m.trades} trades. That is too few to tell skill from luck.`, 'warn'),
            panel('Equity', lineChart([{ name: 'Equity', points: eq.map((x) => [x[0]!, x[1]!]) }], { x: day, y: compact, label: 'Account value over time', height: 260 })),
            panel('Drawdown', lineChart([{ name: 'Drawdown', points: eq.map((x) => [x[0]!, x[2] ?? 0]), fill: true, color: '#eb6263' }], { x: day, y: (v) => pct(v, 1), baseline: 0, label: 'Fall from the highest account value', height: 150 })),
            panel('Monthly returns', h('div', { class: 'table-wrap' }, h('table', { class: 'heat' }, h('thead', null, h('tr', null, h('th', { class: 'l' }, 'Year'), MONTHS.map((x) => h('th', null, x)), h('th', null, 'Year'))), h('tbody', null, years.map((y) => {
                const row = MONTHS.map((_, i) => months.find((x) => x.year === y && x.month === i + 1)?.return ?? null);
                const total = (row.reduce((a: number, v) => a * (1 + (v ?? 0) / 100), 1) - 1) * 100;
                return h('tr', null, h('td', { class: 'l' }, y), row.map((v) => h('td', { style: heat(v, max) }, v == null ? '' : num(v, 1))), h('td', { class: tone(total) }, num(total, 1)));
            }))))),
            h('div', { class: 'cols2' },
                panel(weekly ? 'P&L by week' : 'P&L by day', barChart([...buckets].map(([d, v]) => ({ label: day(sec(d)).slice(0, 6), title: weekly ? `Week of ${day(sec(d))}` : day(sec(d)), values: [v] })), { names: ['P&L'], signed: true, y: compact, label: 'Profit and loss over time' })),
                panel('Trades by result', barChart(r.distribution.map((b: Json) => ({ label: compact(b.from), title: `${rupees(b.from)} to ${rupees(b.to)}`, values: [b.from >= 0 ? b.count : -b.count] })), { names: ['Trades'], signed: true, y: (v) => int(Math.abs(v)), label: 'How many trades ended in each profit or loss range; losses point down' }))),
            h('div', { class: 'cols2' },
                panel('Wins and losses', winLoss(m)),
                kind === 'strategy' ? panel('Long against short', new Table<Json>([
                    { key: 'side', label: 'Side', align: 'left' }, { key: 'trades', label: 'Trades', cell: (x) => int(x.trades) }, { key: 'win_rate', label: 'Win rate', cell: (x) => pct(x.win_rate, 1) }, { key: 'net', label: 'Net P&L', cell: (x) => signedRupees(x.net), cls: (x) => tone(x.net) },
                ]).set([{ side: 'Long', ...m.long }, { side: 'Short', ...m.short }]).el) : panel('Charges', charges())),
            kind === 'strategy' && panel('Charges', charges()),
        ];
    };
    const charges = () => stats(...Object.entries(m.charge_parts as Record<string, number>).filter(([k, v]) => k !== 'total' && v).map(([k, v]) => stat(({ stt: 'STT', gst: 'GST', sebi: 'SEBI fee', ipft: 'IPFT', dp: 'DP charge', exchange: 'Exchange', stamp_duty: 'Stamp duty', brokerage: 'Brokerage' } as Record<string, string>)[k] ?? k, rupees(v))));
    const trades = () => {
        const rows: Json[] = r.trades;
        const t = new Table<Json>([
            { key: 'n', label: '#' }, { key: 'symbol', label: 'Instrument', align: 'left', cell: (x) => short(x.symbol) }, { key: 'side', label: 'Side', align: 'left' },
            { key: 'entry_ts', label: 'Entry', cell: (x) => stamp(x.entry_ts) }, { key: 'entry_price', label: 'Price', cell: (x) => num(x.entry_price) }, { key: 'exit_ts', label: 'Exit', cell: (x) => stamp(x.exit_ts) }, { key: 'exit_price', label: 'Price', cell: (x) => num(x.exit_price) },
            { key: 'quantity', label: 'Qty', cell: (x) => int(x.quantity) }, { key: 'gross', label: 'Gross', cell: (x) => num(x.gross), cls: (x) => tone(x.gross) }, { key: 'charges', label: 'Charges', cell: (x) => num(x.charges) }, { key: 'net', label: 'Net', cell: (x) => num(x.net), cls: (x) => tone(x.net) },
            { key: 'return_percent', label: 'Return', cell: (x) => signedPct(x.return_percent), cls: (x) => tone(x.return_percent) }, { key: 'holding_minutes', label: 'Held', cell: (x) => duration(x.holding_minutes) }, { key: 'exit_reason', label: 'Exit reason', align: 'left' },
        ], { height: 560, onRow: one, empty: 'No trades. The entry conditions were never met, or no position fitted the account.' }).set(rows);
        const keys = ['n', 'strategy', 'symbol', 'side', 'entry_time', 'entry_price', 'exit_time', 'exit_price', 'quantity', 'gross', 'charges', 'net', 'return_percent', 'holding_minutes', 'exit_reason', 'mae', 'mfe'];
        return panel(kind === 'options' ? `Trade journal · ${rows.length} legs in ${r.groups.length} positions` : `Trade journal · ${rows.length} trades`, t.el, [button('Export CSV', () => download(`${r.source === 'simulated' ? 'SIMULATED_' : ''}trades.csv`, csv([keys, ...rows.map((x) => keys.map((k) => x[k]))])), 'small')]);
    };
    const one = (x: Json) => void dialog(`Trade ${x.n} · ${short(x.symbol)}`, [
        stats(stat('Strategy', x.strategy), stat('Side', x.side), stat('Quantity', int(x.quantity)), stat('Entry', `${num(x.entry_price)} · ${stamp(x.entry_ts)}`), stat('Exit', `${num(x.exit_price)} · ${stamp(x.exit_ts)}`), stat('Exit reason', x.exit_reason), stat('Held', duration(x.holding_minutes)), stat('Gross', signedRupees(x.gross, 2), tone(x.gross)), stat('Net', signedRupees(x.net, 2), tone(x.net)), kind === 'strategy' && x.mfe != null ? stat('Best point', signedRupees(x.mfe)) : stat('Charges', rupees(x.charges, 2)), stat('Worst point', kind === 'strategy' ? signedRupees(x.mae) : '–')),
        h('h3', null, 'Charges'), stats(...Object.entries(x.charge_parts as Record<string, number>).filter(([, v]) => v).map(([k, v]) => stat(k.replace('_', ' '), rupees(v, 2)))),
    ]);
    const chart = () => {
        const symbols = [...new Set((r.trades as Json[]).map((x) => x.symbol as string))];
        const symbol = symbols[0] ?? r.request.strategy?.symbol;
        const interval = r.request.strategy?.interval ?? r.request.test?.interval ?? '5m';
        const box = h('div', { class: 'result-chart' });
        const pick = h('select', { 'aria-label': 'Instrument' }, symbols.map((x) => h('option', { value: x }, short(x))));
        put(body, panel('Trades on the chart', [box, note('Triangle: entry in the trade’s direction. Square: exit, green for a gain and red for a loss. Scroll back to see earlier trades.')], symbols.length > 1 ? [pick] : []));
        let gone = false;
        destroy = () => (gone = true);
        void createChart(box, { symbol, interval }).then(async ({ ws, destroy: kill }) => {
            if (gone) return kill();
            destroy = kill;
            const mark = () => {
                const now = fromVela(ws.active.symbol);
                const mine = intervalOf(ws.active.timeframe) === interval;
                setOverlay(ws.chart, { trades: (r.trades as Json[]).filter((x) => x.symbol === now).map((x) => ({ entry: x.entry_ts, entryPrice: x.entry_price, exit: x.exit_ts, exitPrice: x.exit_price, long: x.side === 'LONG', net: x.net })) });
                return mine;
            };
            mark();
            ws.on('state:changed', mark);
            pick.addEventListener('change', () => ws.active.setSymbol(toVela(pick.value)));
            ws.active.setTimeframe(velaTimeframe(interval));
            const cat = await loadCatalog();
            for (const [n, i] of ((r.indicators ?? []) as Json[]).slice(0, 6).entries()) {
                const type = cat.indicators.find((x: Json) => x.id === i.id)?.chart;
                if (type) ws.active.addNative(type, { inputs: { ...chartInputs(type, i.params), color: SERIES[n % SERIES.length] } });
            }
        }).catch(fail);
    };
    const dataTab = () => [
        panel('What was tested', [
            h('div', { class: 'row' }, sourceTag(r.source), note(r.source === 'simulated' ? 'Simulated sample data. These numbers say nothing about a real market.' : 'Historical candles. Past results do not predict future ones.', r.source === 'simulated' ? 'warn' : '')),
            r.data && new Table<Json>([{ key: 'symbol', label: 'Instrument', align: 'left' }, { key: 'interval', label: 'Timeframe' }, { key: 'candles', label: 'Candles', cell: (x) => int(x.candles) }, { key: 'first', label: 'From', cell: (x) => stamp(x.first) }, { key: 'last', label: 'To', cell: (x) => stamp(x.last) }, { key: 'failed', label: 'Failed pieces', cell: (x) => int(x.failed.length) }, { key: 'rejected_count', label: 'Rejected rows' }]).set(r.data).el,
        ]),
        panel('Notes and assumptions', h('ul', { class: 'notes' }, [...r.notes, ...Object.entries(r.skipped ?? {}).map(([k, v]) => `${v} × skipped: ${k}`)].map((x) => h('li', null, String(x))))),
        r.skipped_days?.length > 0 && panel(`Days without a trade (${r.skipped_days.length})`, new Table<Json>([{ key: 'date', label: 'Date', align: 'left' }, { key: 'reason', label: 'Reason', align: 'left' }], { height: 300 }).set(r.skipped_days).el),
    ];
    show('summary');
    const items: [string, string][] = [['summary', 'Summary'], ['trades', 'Trades'], ['chart', 'On the chart'], ['data', 'Data and assumptions']];
    const el = h('div', { class: 'result' }, h('div', { class: 'row' }, tabs(items, 'summary', show), h('span', { class: 'spacer' }), sourceTag(r.source), ...extra), body);
    return { el, destroy: () => destroy() };
}

function winLoss(m: Json): HTMLElement {
    const total = m.wins + m.losses;
    if (!total) return note('No trades.');
    return h('div', null, h('div', { class: 'breadth', role: 'img', 'aria-label': `${m.wins} won, ${m.losses} lost` }, h('i', { class: 'a', style: `flex:${m.wins}` }), h('i', { class: 'd', style: `flex:${m.losses}` })),
        stats(stat('Won', `${m.wins} (${pct((m.wins / total) * 100, 0)})`, 'up'), stat('Lost', `${m.losses} (${pct((m.losses / total) * 100, 0)})`, 'down'), stat('Average win', rupees(m.average_profit)), stat('Average loss', rupees(m.average_loss))));
}
