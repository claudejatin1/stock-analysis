import { get, post, type Json } from '../core/api';
import { app, openChart } from '../core/app';
import { barChart, lineChart, SERIES } from '../core/charts';
import { h, put } from '../core/dom';
import { compact, int, num, pct, rupees, signedRupees, stamp, tone } from '../core/format';
import { button, dateInput, dialog, fail, field, iconButton, into, loading, note, numberInput, panel, problem, select, sourceTag, stat, stats, tabs, toast, type Cleanup } from '../core/ui';
import { alertDialog, orderTicket } from './ticket';

type Side = 'CE' | 'PE';
/** [side, type, strikes from ATM, lots]; the first strike distance is one step up for calls, one down for puts. */
const PRESETS: Record<string, [string, [string, Side, number, number][]]> = {
    long_call: ['Long call', [['BUY', 'CE', 0, 1]]],
    short_call: ['Short call', [['SELL', 'CE', 0, 1]]],
    long_put: ['Long put', [['BUY', 'PE', 0, 1]]],
    short_put: ['Short put', [['SELL', 'PE', 0, 1]]],
    bull_call: ['Bull call spread', [['BUY', 'CE', 0, 1], ['SELL', 'CE', 2, 1]]],
    bear_put: ['Bear put spread', [['BUY', 'PE', 0, 1], ['SELL', 'PE', -2, 1]]],
    condor: ['Iron condor', [['SELL', 'CE', 2, 1], ['BUY', 'CE', 4, 1], ['SELL', 'PE', -2, 1], ['BUY', 'PE', -4, 1]]],
    straddle: ['Long straddle', [['BUY', 'CE', 0, 1], ['BUY', 'PE', 0, 1]]],
    short_straddle: ['Short straddle', [['SELL', 'CE', 0, 1], ['SELL', 'PE', 0, 1]]],
    strangle: ['Long strangle', [['BUY', 'CE', 2, 1], ['BUY', 'PE', -2, 1]]],
    butterfly: ['Call butterfly', [['BUY', 'CE', -2, 1], ['SELL', 'CE', 0, 2], ['BUY', 'CE', 2, 1]]],
};

export default {
    title: 'Options',
    async mount(el: HTMLElement): Promise<Cleanup | void> {
        const unds: Json[] = await get('/instruments/underlyings');
        if (!unds.length) return put(el, note('No options are listed. Connect to Groww or refresh the instrument list in Settings.', 'warn'));
        let und = unds[0]!;
        let expiries: string[] = [];
        let expiry = '';
        let chain: Json | null = null;
        let tab = 'chain';
        let all = false;
        const greeks = { on: false };
        const legs: Json[] = [];
        const bar = h('div', { class: 'row filters' });
        const summary = h('div');
        const body = h('div');
        let turn = 0;

        const load = async (quiet = false) => {
            const mine = ++turn;
            if (!quiet) put(body, loading('Loading the option chain'));
            try {
                const c = await get('/options/chain', { exchange: und.exchange, underlying: und.underlying_symbol, expiry });
                if (mine !== turn) return;
                chain = c;
                drawSummary();
                if (!quiet || tab === 'chain') draw();
            } catch (e) {
                if (mine === turn && !quiet) put(body, problem(e, () => void load()));
            }
        };
        const loadExpiries = async () => {
            expiries = await get('/instruments/expiries', { exchange: und.exchange, underlying: und.underlying_symbol });
            expiry = expiries[0] ?? '';
            legs.length = 0;
            drawBar();
            await load();
        };
        // The last expiry of a month is its monthly contract.
        const monthly = (e: string) => !expiries.some((x) => x.slice(0, 7) === e.slice(0, 7) && x > e);
        const drawBar = () => put(bar,
            field('Underlying', select(unds.map((u, i): [string, string] => [String(i), `${u.underlying_symbol} (${u.exchange})`]), String(unds.indexOf(und)), (v) => ((und = unds[Number(v)]!), void loadExpiries().catch(fail)))),
            field('Expiry', select(expiries.map((e): [string, string] => [e, `${e} · ${monthly(e) ? 'monthly' : 'weekly'}`]), expiry, (v) => ((expiry = v), (legs.length = 0), void load()))),
            button('Refresh', () => load()),
            button('Expired contracts', () => expired(und), '', 'Browse contracts that have already expired'),
        );
        const drawSummary = () => {
            const a = chain!.analytics;
            put(summary, h('div', { class: 'row' }, stats(
                stat(chain!.underlying, num(chain!.spot)), stat('ATM strike', num(a.atm_strike, 0)), stat('PCR (OI)', num(a.pcr_oi), '', 'Put open interest divided by call open interest'), stat('PCR (volume)', num(a.pcr_volume)),
                stat('Call OI', compact(a.total_ce_oi)), stat('Put OI', compact(a.total_pe_oi)), stat('Max pain', num(a.max_pain, 0), '', 'The strike where option buyers together would receive the least at expiry'),
                stat('ATM IV (model)', pct(a.atm_iv, 1), '', 'Black-Scholes estimate from the last traded premiums'), stat('ATM straddle', num(a.atm_straddle)), stat('Implied move', pct(a.implied_move_percent, 1)), stat('Days left', int(chain!.days_to_expiry))), sourceTag(chain!.source), h('small', { class: 'muted' }, stamp(chain!.time))));
        };
        const draw = () => {
            if (!chain) return;
            const keep = body.querySelector('.chain')?.scrollTop;
            if (tab === 'chain') put(body, table());
            else if (tab === 'oi') void into(body, oi);
            else if (tab === 'payoff') payoffView(body);
            else calculator(body);
            const box = body.querySelector<HTMLElement>('.chain');
            if (box) {
                const atm = box.querySelector<HTMLElement>('tr.atm');
                box.scrollTop = keep ?? (atm ? atm.offsetTop - box.clientHeight / 2 : 0);
            }
        };

        const table = () => {
            const c = chain!;
            const at = c.rows.findIndex((r: Json) => r.strike === c.analytics.atm_strike);
            const rows: Json[] = all ? c.rows : c.rows.slice(Math.max(0, at - 14), at + 15);
            const max = Math.max(1, ...rows.flatMap((r) => [r.CE?.oi ?? 0, r.PE?.oi ?? 0]));
            const g = greeks.on;
            const heads = g ? ['Theta', 'Gamma', 'Vega', 'Delta', 'IV %'] : ['OI change', 'OI', 'Volume'];
            const cells = (r: Json, side: Side) => {
                const x = r[side];
                const itm = x?.itm ? 'itm' : '';
                const m = x?.greeks?.delta != null ? { ...x.greeks } : x?.model;
                const left = g
                    ? [num(m?.theta), num(m?.gamma, 4), num(m?.vega), num(m?.delta), num(m?.iv, 1)].map((v) => h('td', { class: itm }, v))
                    : [h('td', { class: `${itm} ${tone(x?.oi_change)}` }, compact(x?.oi_change)), h('td', { class: `bar ${itm}`, style: `--w:${((x?.oi ?? 0) / max) * 100}%`, 'data-side': side === 'CE' ? 'ce' : 'pe' }, compact(x?.oi)), h('td', { class: itm }, compact(x?.volume))];
                const price = h('td', { class: itm }, x?.symbol ? h('button', { type: 'button', class: 'link', title: x.trading_symbol, onclick: () => contract(x, r.strike, side) }, num(x.ltp)) : num(x?.ltp));
                return side === 'CE' ? [...left, price] : [price, ...left.reverse()];
            };
            return panel(`Option chain · ${c.underlying} ${c.expiry}`, [
                h('div', { class: 'table-wrap chain', tabindex: '0' }, h('table', null,
                    h('thead', null, h('tr', null, h('th', { colspan: heads.length + 1, class: 'c' }, 'Calls (CE)'), h('th', null, ''), h('th', { colspan: heads.length + 1, class: 'c' }, 'Puts (PE)')), h('tr', null, [...heads, 'LTP', 'Strike', 'LTP', ...[...heads].reverse()].map((x) => h('th', { class: x === 'Strike' ? 'c' : '' }, x)))),
                    h('tbody', null, rows.map((r) => h('tr', { class: r.strike === c.analytics.atm_strike ? 'atm' : '' }, cells(r, 'CE'), h('td', { class: 'strike c' }, num(r.strike, r.strike % 1 ? 2 : 0)), cells(r, 'PE')))))),
                note(g ? 'Greeks as Groww sends them with the chain; where it sends none, a Black-Scholes estimate. Shaded cells are in the money.' : `Shaded cells are in the money. OI change is measured against ${c.oi_baseline ? `MarketLab's snapshot of ${stamp(c.oi_baseline)}` : 'an earlier snapshot, and there is none yet: it appears once this chain has been opened before'}. Tap a price to chart, trade or add it to a strategy.`),
            ], [button(g ? 'Show OI and volume' : 'Show Greeks', () => ((greeks.on = !g), draw()), 'small'), button(all ? 'Near the money' : `All ${c.rows.length} strikes`, () => ((all = !all), draw()), 'small')]);
        };
        const contract = (x: Json, strike: number, side: Side) => {
            const off: Cleanup[] = [];
            const trade = h('div');
            void orderTicket(x.symbol, off, () => {}).then((t) => put(trade, t)).catch(fail);
            const m = x.model;
            const d = dialog(x.trading_symbol, h('div', { class: 'cols2' }, h('div', null,
                stats(stat('LTP', num(x.ltp)), stat('OI', int(x.oi)), stat('Volume', int(x.volume)), stat('Lot', int(x.lot_size))),
                h('h3', null, 'Greeks'),
                h('div', { class: 'table-wrap' }, h('table', null, h('thead', null, h('tr', null, ['', 'Delta', 'Gamma', 'Theta', 'Vega', 'Rho', 'IV %'].map((t) => h('th', null, t)))), h('tbody', null, [['Groww', x.greeks], ['Our estimate', m]].map(([n, v]: Json) => h('tr', null, h('td', { class: 'l' }, n), ['delta', 'gamma', 'theta', 'vega', 'rho', 'iv'].map((k) => h('td', null, num(v?.[k], k === 'gamma' ? 4 : 2)))))))),
                note('The estimate is Black-Scholes at the last traded premium. Theta is per day, vega and rho per percentage point.'),
                h('div', { class: 'row' }, button('Chart', () => (d.close(), openChart(x.symbol))), button('Alert', () => (d.close(), alertDialog(x.symbol, null, () => {}))), button('Buy leg', () => addLeg('BUY', side, strike, x)), button('Sell leg', () => addLeg('SELL', side, strike, x)))), trade), [], 'wide');
            d.addEventListener('close', () => off.forEach((f) => f()));
        };
        const addLeg = (side: string, type: Side, strike: number, x: Json, lots = 1) => {
            legs.push({ side, type, strike, premium: x.ltp ?? 0, lots, lot_size: x.lot_size ?? 1, expiry });
            toast(`${side === 'BUY' ? 'Bought' : 'Sold'} leg added to the payoff.`, 'good');
        };

        // ── open interest and volume by strike ──
        const oi = async () => {
            const c = chain!;
            const at = c.rows.findIndex((r: Json) => r.strike === c.analytics.atm_strike);
            const rows: Json[] = c.rows.slice(Math.max(0, at - 15), at + 16);
            const bars = (k: string) => barChart(rows.map((r) => ({ label: num(r.strike, 0), values: [r.CE?.[k] ?? null, r.PE?.[k] ?? null] })), { names: ['Calls', 'Puts'], colors: [SERIES[0]!, SERIES[1]!], y: compact, label: `${k} by strike`, mark: num(c.analytics.atm_strike, 0), markText: 'ATM', height: 240 });
            const hist: Json[] = await get('/options/oi-history', { exchange: und.exchange, underlying: und.underlying_symbol, expiry });
            const ts = (r: Json) => Date.parse(r.time) / 1000;
            const a = c.analytics;
            const top = (rows_: Json[]) => rows_.map((r) => `${num(r.strike, 0)} (${pct(r.share, 1)})`).join(', ') || '–';
            return [
                panel('Open interest by strike', bars('oi')),
                panel('Volume by strike', bars('volume')),
                panel('Concentration', stats(stat('Most call OI at', top(a.top_ce)), stat('Most put OI at', top(a.top_pe)), stat('Call OI change', compact(a.ce_oi_change), tone(a.ce_oi_change)), stat('Put OI change', compact(a.pe_oi_change), tone(a.pe_oi_change)))),
                panel('Put-call ratio over time', hist.length > 1 ? lineChart([{ name: 'PCR (OI)', points: hist.map((r) => [ts(r), r.pcr]) }], { x: stamp, y: (v) => num(v), label: 'Put-call ratio over time', height: 180 }) : note('MarketLab stores a snapshot each minute while a chain is open. The line appears after the second one; it cannot be filled in for the past.')),
            ];
        };

        // ── payoff ──
        const payoffView = (box: HTMLElement) => {
            const c = chain!;
            const row = (offset: number) => {
                const at = c.rows.findIndex((r: Json) => r.strike === c.analytics.atm_strike);
                return c.rows[Math.max(0, Math.min(c.rows.length - 1, at + offset))];
            };
            const out = h('div');
            const table_ = h('div');
            const compute = async () => {
                if (!legs.length) return put(out, note('Choose a ready-made strategy or add legs.'));
                try {
                    const p = await post('/options/payoff', { exchange: und.exchange, spot: c.spot, legs, rate_percent: app.settings.rate_percent });
                    const g = p.greeks;
                    put(out,
                        stats(stat('Max profit', p.max_profit == null ? 'Unlimited' : rupees(p.max_profit), 'up'), stat('Max loss', p.max_loss == null ? 'Unlimited' : rupees(p.max_loss), 'down'), stat('Breakeven', p.breakevens.map((b: number) => num(b)).join(', ') || 'None'), stat(p.net_premium >= 0 ? 'Premium received' : 'Premium paid', rupees(Math.abs(p.net_premium))), stat('Charges, in and out', rupees(p.charges.total), '', 'Estimate for opening and closing at the same prices')),
                        lineChart([{ name: 'At expiry', points: p.points.map((x: number[]) => [x[0], x[1]]), fill: true }, ...(g ? [{ name: 'Today (estimate)', points: p.points.map((x: number[]) => [x[0], x[2]]) as [number, number][] }] : [])], { x: (v) => num(v, 0), y: (v) => compact(v), baseline: 0, markers: [{ x: c.spot, label: `Now ${num(c.spot)}` }], label: 'Profit and loss by price at expiry', height: 300 }),
                        g && stats(stat('Net delta', num(g.delta, 1)), stat('Gamma', num(g.gamma, 3)), stat('Theta per day', signedRupees(g.theta), tone(g.theta)), stat('Vega per 1%', signedRupees(g.vega)), stat('Rho per 1%', signedRupees(g.rho))),
                        note(`${p.estimate_note} Profit and loss are before charges. Margin for sold options is not included.`),
                    );
                } catch (e) {
                    put(out, problem(e));
                }
            };
            const drawLegs = () => {
                put(table_, legs.length > 0 && h('div', { class: 'table-wrap' }, h('table', { class: 'edit' }, h('thead', null, h('tr', null, ['Side', 'Type', 'Strike', 'Premium', 'Lots', 'Lot size', 'Expiry', ''].map((t) => h('th', { class: 'l' }, t)))), h('tbody', null, legs.map((l, n) => {
                    const set = (k: string) => (v: unknown) => ((l[k] = v), void compute());
                    const reprice = () => {
                        const r = c.rows.find((x: Json) => x.strike === l.strike)?.[l.type];
                        if (r?.ltp != null) l.premium = r.ltp;
                        delete l.iv;
                        drawLegs();
                    };
                    return h('tr', null, [
                        select([['BUY', 'Buy'], ['SELL', 'Sell']], l.side, set('side')),
                        select([['CE', 'Call'], ['PE', 'Put'], ['FUT', 'Future']], l.type, (v) => {
                            l.type = v;
                            if (v === 'FUT') l.premium = c.spot;
                            reprice();
                        }),
                        l.type === 'FUT' ? '–' : select(c.rows.map((r: Json) => String(r.strike)), String(l.strike), (v) => ((l.strike = Number(v)), reprice())),
                        numberInput(l.premium, (v) => set('premium')(Math.max(0, v || 0)), { min: 0 }), numberInput(l.lots, (v) => set('lots')(Math.max(1, Math.round(v) || 1)), { min: 1, step: 1 }), int(l.lot_size), l.expiry,
                        iconButton('trash', 'Remove leg', () => (legs.splice(n, 1), drawLegs())),
                    ].map((x) => h('td', { class: 'l' }, x as Node)));
                })))));
                void compute();
            };
            put(box, panel('Payoff', [h('div', { class: 'row filters' },
                field('Strategy', select([['', 'Choose'], ...Object.entries(PRESETS).map(([k, v]): [string, string] => [k, v[0]])], '', (k) => {
                    if (!PRESETS[k]) return;
                    legs.length = 0;
                    for (const [side, type, offset, lots] of PRESETS[k][1]) {
                        const r = row(offset);
                        if (r[type]) legs.push({ side, type, strike: r.strike, premium: r[type].ltp ?? 0, lots, lot_size: r[type].lot_size ?? 1, expiry });
                    }
                    drawLegs();
                })),
                button('Add leg', () => {
                    const r = row(0);
                    legs.push({ side: 'BUY', type: 'CE', strike: r.strike, premium: r.CE?.ltp ?? 0, lots: 1, lot_size: r.CE?.lot_size ?? r.PE?.lot_size ?? 1, expiry });
                    drawLegs();
                }), legs.length > 0 && button('Clear', () => ((legs.length = 0), drawLegs()))), table_, out]));
            drawLegs();
        };

        const calculator = (box: HTMLElement) => {
            const c = chain!;
            const q: Json = { type: 'CE', spot: c.spot, strike: c.analytics.atm_strike, expiry, premium: null, iv_percent: Math.round((c.analytics.atm_iv ?? 15) * 100) / 100, rate_percent: app.settings.rate_percent };
            const out = h('div');
            const run = async () => {
                const body_ = { ...q, iv_percent: q.premium ? null : q.iv_percent };
                try {
                    const r = await post('/options/greeks', body_);
                    put(out, stats(stat('Model price', num(r.price)), stat('IV', pct(r.iv_percent)), stat('Delta', num(r.delta, 3)), stat('Gamma', num(r.gamma, 5)), stat('Theta per day', num(r.theta)), stat('Vega per 1%', num(r.vega)), stat('Rho per 1%', num(r.rho)), stat('Days left', num(r.days, 2))), note(`${r.note} Expires ${stamp(r.expires)}.`));
                } catch (e) {
                    put(out, problem(e));
                }
            };
            const set = (k: string) => (v: unknown) => ((q[k] = typeof v === 'number' && !Number.isFinite(v) ? null : v), void run());
            put(box, panel('Greeks calculator', [h('div', { class: 'grid4' }, field('Type', select([['CE', 'Call'], ['PE', 'Put']], q.type, set('type'))), field('Underlying price', numberInput(q.spot, set('spot'))), field('Strike', numberInput(q.strike, set('strike'))), field('Expiry', dateInput(q.expiry, set('expiry'))), field('Premium (solves the IV)', numberInput(q.premium, set('premium'), { placeholder: 'Leave empty to use the IV' })), field('IV %', numberInput(q.iv_percent, set('iv_percent'))), field('Interest rate %', numberInput(q.rate_percent, set('rate_percent')))), out]));
            void run();
        };

        put(el, bar, summary, tabs([['chain', 'Option chain'], ['oi', 'OI and volume'], ['payoff', 'Payoff'], ['calc', 'Greeks calculator']], tab, (id) => ((tab = id), draw())), body);
        await loadExpiries().catch((e) => put(body, problem(e, () => void loadExpiries().catch(fail))));
        const timer = setInterval(() => document.visibilityState === 'visible' && app.state.market.state !== 'CLOSED' && tab === 'chain' && chain && !document.querySelector('dialog') && void load(true), 15_000);
        return () => {
            turn++;
            clearInterval(timer);
        };
    },
};

/** Expired contracts, found through Groww's expiry and contract lists. */
function expired(und: Json): void {
    const year = Number(new Date((app.now() + 19800) * 1000).toISOString().slice(0, 4));
    const q = { year, month: 0 };
    const list = h('div');
    const load = () => into(list, async () => {
        const ex: string[] = await get('/instruments/expiries', { exchange: und.exchange, underlying: und.underlying_symbol, year: q.year, month: q.month || undefined });
        const today = new Date((app.now() + 19800) * 1000).toISOString().slice(0, 10);
        const past = ex.filter((e) => e < today).reverse();
        if (!past.length) return note('Groww lists no expired contracts for this period.');
        const rows = h('div');
        const show = (e: string) => into(rows, async () => {
            const cs: Json[] = await get('/instruments/contracts', { exchange: und.exchange, underlying: und.underlying_symbol, expiry: e });
            const strikes = [...new Set(cs.filter((x) => x.strike_price).map((x) => x.strike_price as number))].sort((a, b) => a - b);
            const link = (x?: Json) => x ? h('button', { type: 'button', class: 'link', onclick: () => (d.close(), openChart(x.groww_symbol, '15m')) }, 'Chart') : '–';
            return h('div', { class: 'table-wrap', style: 'max-height:320px' }, h('table', null, h('thead', null, h('tr', null, h('th', null, 'Call'), h('th', { class: 'c' }, 'Strike'), h('th', null, 'Put'))), h('tbody', null, strikes.map((k) => h('tr', null, h('td', null, link(cs.find((x) => x.strike_price === k && x.instrument_type === 'CE'))), h('td', { class: 'c' }, num(k, 0)), h('td', null, link(cs.find((x) => x.strike_price === k && x.instrument_type === 'PE'))))))));
        });
        void show(past[0]!);
        return [field('Expired on', select(past, past[0]!, (v) => void show(v))), rows];
    });
    const d = dialog(`Expired ${und.underlying_symbol} contracts`, [h('div', { class: 'row filters' }, field('Year', select(Array.from({ length: year - 2019 }, (_, i) => String(year - i)), String(year), (v) => ((q.year = Number(v)), void load()))), field('Month', select([['0', 'All'], ...Array.from({ length: 12 }, (_, i): [string, string] => [String(i + 1), String(i + 1)])], '0', (v) => ((q.month = Number(v)), void load())))), list]);
    void load();
}
