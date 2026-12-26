import { del, get, post, type Json } from '../core/api';
import { app, go } from '../core/app';
import { heat, lineChart, type Series } from '../core/charts';
import { h, put } from '../core/dom';
import { getDraft, setDraft } from '../core/draft';
import { compact, day, int, isoDay, num, pct, rupees, short, signedPct, signedRupees, stamp, tone } from '../core/format';
import { ask, button, check, confirm, dateInput, fail, field, iconButton, instrumentInput, intervalSelect, note, numberInput, panel, Runner, select, sourceTag, stat, stats, Table, tabs, textInput, toast, type Cleanup } from '../core/ui';
import { metricsBlock, resultView } from './results';

type Search = { ranges: Json[]; objective: string; min_trades: number };

export default {
    title: 'Backtesting',
    async mount(el: HTMLElement, params: URLSearchParams): Promise<Cleanup> {
        const s = await getDraft();
        if (params.get('symbol')) {
            const i = await get('/instruments/detail', { symbol: params.get('symbol')! });
            Object.assign(s, { symbol: i.groww_symbol, segment: i.segment, interval: params.get('interval') ?? s.interval });
            setDraft(s);
        }
        const now = app.now();
        const t: Json = { symbols: [] as string[], start: isoDay(now, 365), end: isoDay(now), execution: { ...app.settings.execution } };
        const runner = new Runner();
        const out = h('div');
        const body = h('div');
        let last: { job: string; kind: string } | null = null;
        let offResult: Cleanup = () => {};
        const showResult = (r: Json, kind: 'strategy' | 'options', job?: string) => {
            offResult();
            last = job ? { job, kind } : null;
            const v = resultView(r, kind, [
                r.trades.length >= 10 && button('Monte Carlo', () => monteCarlo(r, kind), 'small'),
                last && button('Save result', async () => {
                    const name = await ask('Save backtest', 'Name', (kind === 'options' ? r.request.test : r.request.strategy).name);
                    if (!name) return;
                    await post('/backtest/saved', { name, kind, job: last!.job });
                    toast('Backtest saved.', 'good');
                }, 'small'),
            ].filter(Boolean) as HTMLElement[]);
            offResult = v.destroy;
            put(out, v.el);
        };
        const request = () => ({ strategy: strip(s), symbols: t.symbols.length ? [...new Set([s.symbol, ...t.symbols])] : [], start: t.start, end: t.end, execution: t.execution });

        // ── shared inputs ──
        const execution = (e: Json, options = false) => h('details', { class: 'fold' }, h('summary', null, 'Costs and execution'), h('div', { class: 'grid4' },
            field('Slippage % per fill', numberInput(e.slippage_percent, (v) => (e.slippage_percent = v || 0), { min: 0 })), field('Slippage points', numberInput(e.slippage_points, (v) => (e.slippage_points = v || 0), { min: 0 })),
            field('Stop and target in one candle', select([['stop_first', 'Assume the stop came first'], ['target_first', 'Assume the target came first'], ['nearest_open', 'The one nearer the open']], e.same_bar, (v) => (e.same_bar = v)), 'The order inside a candle is unknown. Stop first is the cautious choice.'),
            field('Risk-free rate %', numberInput(e.risk_free_percent, (v) => (e.risk_free_percent = v || 0))),
            !options && field('Intraday margin %', numberInput(e.intraday_margin_percent, (v) => (e.intraday_margin_percent = v)), '100 means no leverage'),
            field('Futures margin %', numberInput(e.futures_margin_percent, (v) => (e.futures_margin_percent = v))), field('Sold option margin %', numberInput(e.short_option_margin_percent, (v) => (e.short_option_margin_percent = v))),
            !options && field('Most positions at once', numberInput(e.max_positions, (v) => (e.max_positions = Math.round(v))))),
        h('div', { class: 'row' }, check('Apply brokerage, STT and other charges', e.charges, (v) => (e.charges = v)), button('Edit the charge rates', () => go('settings'), 'small')),
        note('A signal is confirmed at a candle’s close and filled at the next candle’s open, never inside the same candle.'));
        const dates = (x: Json) => [field('From', dateInput(x.start, (v) => (x.start = v))), field('To', dateInput(x.end, (v) => (x.end = v)))];
        const strategyBar = (redraw: () => void) => {
            const chips = h('div', { class: 'row chips' }, t.symbols.map((x: string) => h('span', { class: 'chip' }, short(x), iconButton('close', `Remove ${short(x)}`, () => ((t.symbols = t.symbols.filter((y: string) => y !== x)), redraw())))));
            return [
                h('div', { class: 'row filters' },
                    field('Strategy', h('span', { class: 'pair' }, h('b', null, s.name), button('Edit', () => go('strategy'), 'small'))),
                    field('Instrument', instrumentInput(s.symbol, (i) => ((s.symbol = i.groww_symbol), (s.segment = i.segment), setDraft(s)))),
                    field('Timeframe', intervalSelect(s.interval, (v) => ((s.interval = v), setDraft(s)), (m) => m <= 1440 * 7)), ...dates(t),
                    field('Starting capital ₹', numberInput(t.execution.capital, (v) => (t.execution.capital = v), { min: 1 })),
                    field('Also test on (portfolio)', instrumentInput('', (i) => {
                        if (!t.symbols.includes(i.groww_symbol)) t.symbols.push(i.groww_symbol);
                        redraw();
                    }, { placeholder: 'Add an instrument' }), 'All instruments share one account')),
                t.symbols.length > 0 && chips,
            ];
        };

        // ── one run ──
        const single = () => put(body, panel('Strategy backtest', [...strategyBar(single), execution(t.execution), h('div', { class: 'row' }, button('Run backtest', async () => {
            let id = '';
            const r = await runner.run(async () => {
                const j = await post('/backtest/run', request());
                id = j.id;
                return j;
            });
            showResult(r, 'strategy', id);
        }, 'primary')), runner.el]));

        // ── parameter tests ──
        const advanced = async (kind: string) => {
            const d = await post('/strategies/describe', strip(s));
            // The same setting used in entry and exit moves together: a 9 EMA stays one EMA.
            const groups = new Map<string, Json>();
            for (const x of d.tunables as Json[]) {
                const name = x.label.replace(/^(Entry|Exit) (long|short): /, '');
                const key = `${name}|${x.value}`;
                const g = groups.get(key);
                if (g) g.path += `|${x.path}`;
                else groups.set(key, { ...x, label: name });
            }
            const items = [...groups.values()];
            const tie = new Set<string>();
            for (const g of items) if (items.filter((x) => x.label === g.label).length > 1) tie.add(g.label);
            for (const g of items) {
                if (tie.has(g.label)) g.label = `${g.label} (${g.value})`;
                const step = g.integer ? Math.max(1, Math.round(g.value * 0.25)) : g.value ? Number((Math.abs(g.value) * 0.25).toPrecision(2)) : 1;
                Object.assign(g, { on: false, step, start: g.integer ? Math.max(1, g.value - 2 * step) : g.value - 2 * step, stop: g.value + 2 * step });
                if (g.label.startsWith('Stop') || g.label.startsWith('Target') || g.label.startsWith('Trailing')) g.start = Math.max(step, g.start);
            }
            items.slice(0, kind === 'sensitivity' ? 3 : 2).forEach((g) => (g.on = true));
            const search: Search = { ranges: [], objective: 'sharpe', min_trades: 10 };
            const x: Json = { percent: 70, train_days: 120, test_days: 30 };
            const text: Record<string, string> = {
                optimize: 'Tries every combination on the whole period. The best one is chosen with hindsight, so check it with the next two tests.',
                out_of_sample: 'Chooses settings on the first part of the period, then tests them once on the part they never saw.',
                walk_forward: 'Chooses settings on one window, trades the next, and rolls forward. Only the unseen windows count, which is the closest a backtest comes to real use.',
                sensitivity: 'Varies one setting at a time around the current values. A sound strategy changes gradually; a sharp peak at one value is a warning.',
            };
            const count = h('span', { class: 'muted' });
            const values = (g: Json) => Math.max(1, Math.floor((g.stop - g.start) / g.step + 1e-9) + 1);
            const recount = () => {
                const on = items.filter((g) => g.on);
                count.textContent = `${kind === 'sensitivity' ? on.reduce((a, g) => a + values(g), 0) : on.reduce((a, g) => a * values(g), 1)} combinations`;
            };
            const table = h('div', { class: 'table-wrap' }, h('table', { class: 'edit' }, h('thead', null, h('tr', null, ['Vary', 'Setting', 'Now', 'From', 'To', 'Step'].map((c) => h('th', { class: 'l' }, c)))), h('tbody', null, items.map((g) => h('tr', null, [
                check('', g.on, (v) => ((g.on = v), recount())), g.label, num(g.value, g.integer ? 0 : 2), ...['start', 'stop', 'step'].map((k) => numberInput(g[k], (v) => ((g[k] = v), recount()))),
            ].map((c) => h('td', { class: 'l' }, c)))))));
            recount();
            put(body, panel({ optimize: 'Optimise', out_of_sample: 'In-sample and out-of-sample', walk_forward: 'Walk-forward', sensitivity: 'Sensitivity' }[kind]!, [
                note(text[kind]), ...strategyBar(() => void advanced(kind).catch(fail)), items.length ? table : note('This strategy has no numbers to vary.'),
                h('div', { class: 'row filters' },
                    kind !== 'sensitivity' && field('Choose the best by', select([['sharpe', 'Sharpe'], ['sortino', 'Sortino'], ['net_pnl', 'Net P&L'], ['profit_factor', 'Profit factor'], ['recovery_factor', 'Recovery factor'], ['expectancy', 'Expectancy']], search.objective, (v) => (search.objective = v))),
                    kind !== 'sensitivity' && field('Ignore fewer trades than', numberInput(search.min_trades, (v) => (search.min_trades = Math.max(1, Math.round(v) || 1)))),
                    kind === 'out_of_sample' && field('First part %', numberInput(x.percent, (v) => (x.percent = v), { min: 20, max: 90 })),
                    kind === 'walk_forward' && field('Learn on (days)', numberInput(x.train_days, (v) => (x.train_days = Math.round(v)))), kind === 'walk_forward' && field('Then trade (days)', numberInput(x.test_days, (v) => (x.test_days = Math.round(v))))),
                execution(t.execution),
                h('div', { class: 'row' }, button('Run', async () => {
                    const ranges = items.filter((g) => g.on).map((g) => ({ path: g.path, label: g.label, start: g.start, stop: g.stop, step: g.step }));
                    offResult();
                    const r = await runner.run(() => post('/backtest/advanced', { ...request(), kind, ranges: kind === 'sensitivity' ? ranges : [], search: kind !== 'sensitivity' && ranges.length ? { ...search, ranges } : null, ...x }));
                    put(out, ...advancedResult(r, ranges, async (v) => {
                        for (const [paths, value] of Object.entries(v)) for (const p of paths.split('|')) setPath(s, p, value);
                        setDraft(s);
                        toast('Values copied into the strategy.', 'good');
                        void advanced(kind).catch(fail);
                    }));
                }, 'primary'), count), runner.el,
            ]));
        };

        // ── options ──
        const o: Json = { start: isoDay(now, 90), end: isoDay(now), execution: { ...app.settings.execution, capital: 500_000 }, test: { name: 'Short straddle', exchange: 'NSE', underlying: 'NIFTY', expiry: 'nearest', expiry_date: null, legs: [{ side: 'SELL', type: 'CE', strike: 'atm', offset: 0, lots: 1 }, { side: 'SELL', type: 'PE', strike: 'atm', offset: 0, lots: 1 }], entry_time: '09:30', exit_time: '15:15', hold: 'intraday', weekdays: [0, 1, 2, 3, 4], interval: '5m', stop_percent: 30, target_percent: 0, days_before_expiry: null } };
        const L = (side: string, type: string, offset = 0) => ({ side, type, strike: 'atm', offset, lots: 1 });
        const ready: Record<string, Json[]> = { 'Short straddle': [L('SELL', 'CE'), L('SELL', 'PE')], 'Long straddle': [L('BUY', 'CE'), L('BUY', 'PE')], 'Short strangle': [L('SELL', 'CE', 4), L('SELL', 'PE', 4)], 'Iron condor': [L('SELL', 'CE', 3), L('BUY', 'CE', 7), L('SELL', 'PE', 3), L('BUY', 'PE', 7)], 'Bull call spread': [L('BUY', 'CE'), L('SELL', 'CE', 4)], 'Bear put spread': [L('BUY', 'PE'), L('SELL', 'PE', 4)], 'Long call': [L('BUY', 'CE')], 'Long put': [L('BUY', 'PE')] };
        const options = async () => {
            const unds: Json[] = await get('/instruments/underlyings');
            const q = o.test;
            const legs = h('div', { class: 'table-wrap' }, h('table', { class: 'edit' }, h('thead', null, h('tr', null, ['Side', 'Type', 'Choose strike by', 'Value', 'Lots', ''].map((c) => h('th', { class: 'l' }, c)))), h('tbody', null, q.legs.map((l: Json, n: number) => h('tr', null, [
                select([['BUY', 'Buy'], ['SELL', 'Sell']], l.side, (v) => (l.side = v)), select([['CE', 'Call'], ['PE', 'Put'], ['FUT', 'Future']], l.type, (v) => ((l.type = v), void options().catch(fail))),
                l.type === 'FUT' ? '–' : select([['atm', 'Strikes from the money'], ['premium', 'Nearest premium ₹']], l.strike, (v) => ((l.strike = v), void options().catch(fail))),
                l.type === 'FUT' ? '–' : l.strike === 'atm' ? numberInput(l.offset, (v) => (l.offset = Math.round(v) || 0), { step: 1, title: 'Positive is out of the money' }) : numberInput(l.premium ?? 100, (v) => (l.premium = v)),
                numberInput(l.lots, (v) => (l.lots = Math.max(1, Math.round(v) || 1)), { min: 1 }), iconButton('trash', 'Remove leg', () => (q.legs.splice(n, 1), void options().catch(fail))),
            ].map((c) => h('td', { class: 'l' }, c)))))));
            put(body, panel('Options backtest', [
                note('Uses the real candles of each option contract, found through Groww’s expiry and contract lists. A day is skipped, with the reason shown, when a contract has no candles. Index prices only pick the strike; they never stand in for option prices.'),
                h('div', { class: 'row filters' },
                    field('Ready-made', select([['', 'Choose'], ...Object.keys(ready)], '', (v) => ready[v] && (Object.assign(q, { name: v, legs: structuredClone(ready[v]) }), void options().catch(fail)))),
                    field('Name', textInput(q.name, (v) => (q.name = v))),
                    field('Underlying', select(unds.map((u): [string, string] => [`${u.exchange}:${u.underlying_symbol}`, `${u.underlying_symbol} (${u.exchange})`]), `${q.exchange}:${q.underlying}`, (v) => ([q.exchange, q.underlying] = v.split(':')))),
                    field('Expiry', select([['nearest', 'Nearest'], ['next', 'Next after nearest'], ['monthly', 'Monthly'], ['date', 'A chosen date']], q.expiry, (v) => ((q.expiry = v), void options().catch(fail)))),
                    q.expiry === 'date' && field('Expiry date', dateInput(q.expiry_date ?? '', (v) => (q.expiry_date = v || null))), ...dates(o),
                    field('Starting capital ₹', numberInput(o.execution.capital, (v) => (o.execution.capital = v)))),
                legs, h('div', { class: 'row' }, button('Add leg', () => (q.legs.push(L('BUY', 'CE')), void options().catch(fail)), 'small')),
                h('div', { class: 'grid4' },
                    field('Enter at', textInput(q.entry_time, (v) => (q.entry_time = v), { type: 'time' })), field('Hold', select([['intraday', 'Until the exit time'], ['expiry', 'Until expiry']], q.hold, (v) => ((q.hold = v), void options().catch(fail)))), q.hold === 'intraday' && field('Exit at', textInput(q.exit_time, (v) => (q.exit_time = v), { type: 'time' })),
                    field('Candles', select(['1m', '3m', '5m', '15m'], q.interval, (v) => (q.interval = v))), field('Stop, % of premium', numberInput(q.stop_percent, (v) => (q.stop_percent = v || 0)), '0 is off'), field('Target, % of premium', numberInput(q.target_percent, (v) => (q.target_percent = v || 0)), '0 is off'),
                    field('Only this many days before expiry', numberInput(q.days_before_expiry, (v) => (q.days_before_expiry = Number.isFinite(v) ? Math.round(v) : null), { placeholder: 'Any' }))),
                h('div', { class: 'row' }, ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'].map((d, i) => check(d, q.weekdays.includes(i), (on) => (q.weekdays = on ? [...q.weekdays, i] : q.weekdays.filter((x: number) => x !== i))))),
                execution(o.execution, true),
                h('div', { class: 'row' }, button('Run options backtest', async () => {
                    let id = '';
                    const r = await runner.run(async () => {
                        const j = await post('/backtest/options', o);
                        id = j.id;
                        return j;
                    });
                    showResult(r, 'options', id);
                }, 'primary')), runner.el,
            ]));
        };

        // ── saved ──
        const savedList = async () => {
            const rows: Json[] = await get('/backtest/saved');
            put(body, panel('Saved backtests', new Table<Json>([
                { key: 'name', label: 'Name', align: 'left', cell: (x) => h('b', null, x.name) }, { key: 'kind', label: 'Kind', align: 'left' }, { key: 'created_at', label: 'Saved', cell: (x) => stamp(x.created_at) }, { key: 'source', label: 'Data', sort: false, cell: (x) => sourceTag(x.source) },
                { key: 'net', label: 'Net P&L', value: (x) => x.summary.net_pnl, cell: (x) => signedRupees(x.summary.net_pnl), cls: (x) => tone(x.summary.net_pnl) }, { key: 'ret', label: 'Return', value: (x) => x.summary.return_percent, cell: (x) => signedPct(x.summary.return_percent) }, { key: 'dd', label: 'Max drawdown', value: (x) => x.summary.max_drawdown_percent, cell: (x) => pct(x.summary.max_drawdown_percent) }, { key: 'sh', label: 'Sharpe', value: (x) => x.summary.sharpe, cell: (x) => num(x.summary.sharpe) }, { key: 'tr', label: 'Trades', value: (x) => x.summary.trades, cell: (x) => int(x.summary.trades) },
                { key: 'x', label: '', sort: false, cell: (x) => iconButton('trash', 'Delete', async () => {
                    if (!(await confirm('Delete backtest', `Delete “${x.name}”?`, 'Delete'))) return;
                    await del(`/backtest/saved/${x.id}`);
                    await savedList();
                }) },
            ], { onRow: (x) => void get(`/backtest/saved/${x.id}`).then((d) => showResult(d.result, d.kind)).catch(fail), empty: 'Run a backtest and save it to compare it later.' }).set(rows).el));
        };

        const monteCarlo = async (r: Json, kind: string) => {
            const nets = (kind === 'options' ? r.groups : r.trades).map((x: Json) => x.net);
            const box = h('div');
            const run = async (method: string) => {
                const mc = await post('/backtest/monte-carlo', { nets, capital: r.metrics.final_equity - r.metrics.net_pnl, method, runs: Math.min(2000, Math.floor(20_000_000 / nets.length)) });
                const line = (i: number): [number, number][] => mc.bands.map((b: number[]) => [b[0]!, b[i]!]);
                put(box,
                    stats(stat('Chance of a loss', pct(mc.loss_probability, 1)), stat('Chance of losing half', pct(mc.ruin_probability, 1)), stat('Median result', rupees(mc.final['50'])), stat('Worst 5% end below', rupees(mc.final['5'])), stat('Median max drawdown', pct(mc.drawdown['50'])), stat('Worst 5% drawdown', pct(mc.drawdown['5']))),
                    lineChart([{ name: 'This backtest', points: line(6) }, { name: 'Median of runs', points: line(3), dash: true }], { x: (v) => `Trade ${int(v)}`, y: compact, bands: [{ name: '5% to 95%', lo: line(1), hi: line(5) }], label: 'Range of account values over the trades', height: 260 }),
                    note(`${int(mc.runs)} runs. The shaded area holds 90% of them. Assumes each trade is independent, which real trades are not entirely.`));
            };
            const { dialog } = await import('../core/ui');
            dialog('Monte Carlo', [select([['bootstrap', 'Redraw trades (some repeat, some drop out)'], ['shuffle', 'Same trades in another order']], 'bootstrap', (v) => void run(v).catch(fail), 'Method'), box], [], 'wide');
            await run('bootstrap');
        };

        const show = (id: string) => {
            runner.cancel();
            offResult();
            offResult = () => {};
            put(out);
            if (id === 'single') single();
            else void (id === 'options' ? options() : id === 'saved' ? savedList() : advanced(id)).catch(fail);
        };
        put(el, tabs([['single', 'Backtest'], ['options', 'Options'], ['optimize', 'Optimise'], ['out_of_sample', 'Out of sample'], ['walk_forward', 'Walk-forward'], ['sensitivity', 'Sensitivity'], ['saved', 'Saved']], 'single', show), body, out);
        single();
        return () => {
            runner.cancel();
            offResult();
        };
    },
};

const strip = (s: Json): Json => {
    const { id: _i, created_at: _c, updated_at: _u, ...rest } = s;
    return rest;
};
function setPath(o: Json, path: string, v: number): void {
    const keys = path.split('.');
    const end = keys.pop()!;
    const at = keys.reduce((x, k) => x[k], o);
    at[end] = Number.isInteger(at[end]) && Number.isInteger(v) ? Math.round(v) : v;
}

function advancedResult(r: Json, ranges: Json[], apply: (v: Record<string, number>) => Promise<void>): HTMLElement[] {
    const label = (p: string) => ranges.find((x) => x.path === p)?.label ?? p;
    const values = (v: Json) => Object.entries(v ?? {}).map(([k, x]) => `${label(k)} ${num(x as number, Number.isInteger(x) ? 0 : 2)}`).join(', ') || 'Unchanged';
    const notes = r.notes.length ? [note(r.notes.join(' '))] : [];
    const tag = sourceTag(r.source);
    if (r.kind === 'sensitivity')
        return [...notes, ...r.parameters.map((p: Json) => panel(p.label || p.path, [
            lineChart([{ name: 'Net P&L', points: p.points.filter((x: Json) => x.net_pnl != null).map((x: Json) => [x.value, x.net_pnl]) }], { x: (v) => num(v, 1), y: compact, baseline: 0, label: `Net profit for each value of ${p.label}`, height: 180 }),
            note(p.profitable_share == null ? 'No value gave a result.' : `${pct(p.profitable_share * 100, 0)} of the values tried were profitable.`),
            new Table<Json>([{ key: 'value', label: 'Value' }, { key: 'net_pnl', label: 'Net P&L', cell: (x) => (x.error ? x.error : signedRupees(x.net_pnl)), cls: (x) => tone(x.net_pnl) }, { key: 'sharpe', label: 'Sharpe', cell: (x) => num(x.sharpe) }, { key: 'trades', label: 'Trades' }, { key: 'max_drawdown_percent', label: 'Max drawdown', cell: (x) => pct(x.max_drawdown_percent) }]).set(p.points).el,
        ], [tag.cloneNode(true)]))];
    if (r.kind === 'optimize') {
        const [a, b] = r.ranges as Json[];
        const max = Math.max(1, ...r.rows.map((x: Json) => Math.abs(x.net_pnl ?? 0)));
        const cell = (x: number, y: number) => r.rows.find((q: Json) => q.values[a!.path] === x && q.values[b!.path] === y);
        return [panel(`${r.tested} combinations`, [
            note(r.warning, 'warn'), ...notes,
            r.ranges.length === 2 && h('div', { class: 'table-wrap' }, h('table', { class: 'heat' }, h('caption', null, `Net P&L (₹). Down: ${label(a!.path)}. Across: ${label(b!.path)}.`), h('thead', null, h('tr', null, h('th', null, ''), b!.values.map((v: number) => h('th', null, num(v, v % 1 ? 2 : 0))))), h('tbody', null, a!.values.map((x: number) => h('tr', null, h('th', null, num(x, x % 1 ? 2 : 0)), b!.values.map((y: number) => {
                const q = cell(x, y);
                return h('td', { style: heat(q?.net_pnl ?? null, max), title: q?.trades != null ? `${q.trades} trades` : (q?.error ?? '') }, compact(q?.net_pnl));
            })))))),
            new Table<Json>([
                { key: 'values', label: 'Settings', align: 'left', sort: false, cell: (x) => values(x.values) }, { key: 'score', label: 'Score', cell: (x) => (x.error ? 'Not valid' : x.score == null ? 'Too few trades' : num(x.score)) }, { key: 'net_pnl', label: 'Net P&L', cell: (x) => signedRupees(x.net_pnl), cls: (x) => tone(x.net_pnl) }, { key: 'trades', label: 'Trades' }, { key: 'win_rate', label: 'Win rate', cell: (x) => pct(x.win_rate, 1) }, { key: 'sharpe', label: 'Sharpe', cell: (x) => num(x.sharpe) }, { key: 'profit_factor', label: 'Profit factor', cell: (x) => num(x.profit_factor) }, { key: 'max_drawdown_percent', label: 'Max drawdown', cell: (x) => pct(x.max_drawdown_percent) },
                { key: 'use', label: '', sort: false, cell: (x) => button('Use', () => apply(x.values), 'small') },
            ], { height: 420 }).set(r.rows).el,
        ], [tag])];
    }
    if (r.kind === 'out_of_sample') {
        const row = (name: string, k: string, f: (v: unknown) => string) => h('tr', null, h('td', { class: 'l' }, name), h('td', null, f(r.in_sample[k])), h('td', null, f(r.out_of_sample[k])));
        return [panel('First part against the unseen part', [
            ...notes, stats(stat('Split on', day(r.split)), stat('Chosen settings', values(r.values))),
            h('div', { class: 'table-wrap' }, h('table', null, h('thead', null, h('tr', null, h('th', { class: 'l' }, ''), h('th', null, 'In sample'), h('th', null, 'Out of sample'))), h('tbody', null, row('Return', 'return_percent', signedPct), row('CAGR', 'cagr_percent', signedPct), row('Net P&L', 'net_pnl', signedRupees), row('Sharpe', 'sharpe', num), row('Max drawdown', 'max_drawdown_percent', pct), row('Win rate', 'win_rate', pct), row('Profit factor', 'profit_factor', num), row('Trades', 'trades', int)))),
            r.equity.length > 1 && lineChart([{ name: 'Equity, unseen part', points: r.equity }], { x: day, y: compact, label: 'Account value in the unseen part', height: 220 }),
        ], [tag, button('Use settings', () => apply(r.values), 'small')])];
    }
    const eq: Series[] = [{ name: 'Equity, unseen windows joined', points: r.equity }];
    return [panel('Walk-forward result', [
        ...notes, stats(stat('Profitable windows', r.profitable_windows), stat('Efficiency', r.efficiency == null ? '–' : pct(r.efficiency * 100, 0), '', 'Return per day in the unseen windows, as a share of the learning windows')),
        lineChart(eq, { x: day, y: compact, label: 'Account value over the unseen windows', height: 240 }), metricsBlock(r.metrics),
        new Table<Json>([{ key: 'test_start', label: 'Traded', align: 'left', cell: (x) => `${day(x.test_start)} to ${day(x.test_end)}` }, { key: 'values', label: 'Settings', align: 'left', sort: false, cell: (x) => (x.values ? values(x.values) : x.note) }, { key: 'train_return', label: 'Learning return', cell: (x) => signedPct(x.train_return) }, { key: 'test_return', label: 'Unseen return', cell: (x) => signedPct(x.test_return), cls: (x) => tone(x.test_return) }, { key: 'test_trades', label: 'Trades' }, { key: 'test_drawdown', label: 'Drawdown', cell: (x) => pct(x.test_drawdown) }]).set(r.windows).el,
    ], [tag])];
}
