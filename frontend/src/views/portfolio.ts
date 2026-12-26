import { del, get, post, type Json } from '../core/api';
import { app, openChart } from '../core/app';
import { barChart } from '../core/charts';
import { h, put } from '../core/dom';
import { compact, int, num, pct, rupees, short, signedPct, signedRupees, stamp, tone } from '../core/format';
import { socket } from '../core/socket';
import { button, confirm, csv, dialog, download, fail, iconButton, instrumentInput, into, note, panel, sourceTag, stat, stats, Table, tabs, toast, type Cleanup } from '../core/ui';
import { orderTicket } from './ticket';

export default {
    title: 'Portfolio',
    mount(el: HTMLElement): Cleanup {
        const body = h('div');
        let off: Cleanup[] = [];
        const clear = () => {
            off.forEach((f) => f());
            off = [];
        };
        const newOrder = () => {
            const offs: Cleanup[] = [];
            const slot = h('div', null, note('Choose an instrument.'));
            const d = dialog('New order', [instrumentInput('', (i) => void orderTicket(i.groww_symbol, offs, () => void paper().catch(fail)).then((t) => put(slot, t)).catch(fail)), slot]);
            d.addEventListener('close', () => offs.forEach((f) => f()));
        };

        // ── paper ──
        const paper = async () => {
            clear();
            const p = await get('/paper');
            const head = h('div');
            const positions: Json[] = p.positions;
            const totals = () => {
                const un = positions.reduce((a, x) => a + (x.unrealized ?? 0), 0);
                put(head, stats(stat('Equity', rupees(p.cash + un)), stat('Return', signedPct(((p.cash + un) / p.capital - 1) * 100), tone(p.cash + un - p.capital)), stat('Unrealised P&L', signedRupees(un), tone(un)), stat('Realised P&L', signedRupees(p.realized), tone(p.realized)), stat('Charges', rupees(p.charges)), stat('Blocked as margin', rupees(p.blocked)), stat('Available', rupees(p.available))));
            };
            totals();
            const t = new Table<Json>([
                { key: 'symbol', label: 'Instrument', align: 'left', cell: (x) => h('b', null, short(x.symbol)) }, { key: 'product', label: 'Product', align: 'left' }, { key: 'quantity', label: 'Qty', cell: (x) => int(x.quantity) }, { key: 'average', label: 'Average', cell: (x) => num(x.average) }, { key: 'ltp', label: 'LTP', cell: (x) => num(x.ltp) }, { key: 'unrealized', label: 'P&L', cell: (x) => signedRupees(x.unrealized, 2), cls: (x) => tone(x.unrealized) }, { key: 'value', label: 'Value', cell: (x) => compact(x.value) },
                { key: 'x', label: '', sort: false, cell: (x) => button('Close', async () => {
                    await post('/paper/orders', { symbol: x.symbol, side: x.quantity > 0 ? 'SELL' : 'BUY', quantity: Math.abs(x.quantity), type: 'MARKET', product: x.product });
                    toast('Closing order placed on paper.', 'good');
                    await paper();
                }, 'small') },
            ], { key: (x) => x.id, onRow: (x) => openChart(x.symbol), empty: 'No open positions.' }).set(positions);
            off.push(socket.prices(positions.map((x) => x.symbol), (q) => {
                for (const x of positions.filter((y) => y.symbol === q.symbol && q.ltp)) {
                    Object.assign(x, { ltp: q.ltp, unrealized: (q.ltp! - x.average) * x.quantity, value: q.ltp! * x.quantity });
                    t.refresh(x);
                }
                totals();
            }), socket.on('paper', () => void paper().catch(() => {})));
            const orders = new Table<Json>([
                { key: 'placed_at', label: 'Placed', align: 'left', cell: (x) => stamp(x.placed_at) }, { key: 'symbol', label: 'Instrument', align: 'left', cell: (x) => short(x.symbol) }, { key: 'side', label: 'Side', align: 'left', cls: (x) => (x.side === 'BUY' ? 'up' : 'down') }, { key: 'type', label: 'Type' }, { key: 'quantity', label: 'Qty', cell: (x) => int(x.quantity) }, { key: 'price', label: 'Price', cell: (x) => num(x.price ?? x.trigger_price) }, { key: 'fill_price', label: 'Filled at', cell: (x) => num(x.fill_price) }, { key: 'status', label: 'Status', align: 'left' }, { key: 'message', label: 'Note', align: 'left', cell: (x) => x.note || x.message },
                { key: 'x', label: '', sort: false, cell: (x) => (x.status === 'OPEN' ? iconButton('close', 'Cancel order', async () => (await del(`/paper/orders/${x.id}`), paper())) : '') },
            ], { height: 320, empty: 'No orders yet.' }).set(p.orders);
            put(body, panel('Paper account', [h('div', { class: 'row' }, sourceTag(p.simulated_prices ? 'simulated' : 'groww'), note(p.simulated_prices ? 'Practice money and simulated prices.' : 'Practice money, filled at the prices the app receives, with slippage and charges.')), head], [button('New paper order', newOrder, 'small primary'), button('Reset', async () => {
                if (await confirm('Reset paper account', `This removes all paper positions, orders and trades and starts again with ${rupees(app.settings.paper_capital)}.`, 'Reset')) {
                    await post('/paper/reset');
                    await paper();
                }
            }, 'small')]), panel('Positions', t.el), panel('Orders', orders.el, [button('Export trades', () => download('paper-trades.csv', csv([['time', 'symbol', 'side', 'quantity', 'price', 'product', 'charges', 'realized', 'note'], ...p.trades.map((x: Json) => [new Date(x.time * 1000).toISOString(), x.symbol, x.side, x.quantity, x.price, x.product, x.charges, x.realized, x.note])])), 'small')]));
        };

        // ── the real account ──
        const real = async () => {
            clear();
            if (app.simulated) return put(body, note('Demo mode has no Groww account. Switch to live data in Settings to see your holdings.'));
            const pf = h('div');
            const od = h('div');
            const mg = h('div');
            put(body, pf, od, mg);
            void into(pf, async () => {
                const r = await get('/account/portfolio');
                const t = r.totals;
                const big: Json[] = r.holdings.slice(0, 12);
                return [
                    panel('Holdings', [
                        stats(stat('Invested', rupees(t.invested)), stat('Value', rupees(t.value)), stat('Unrealised P&L', signedRupees(t.pnl), tone(t.pnl)), stat('Positions, unrealised', signedRupees(t.positions_unrealized), tone(t.positions_unrealized)), stat('Positions, realised', signedRupees(t.positions_realized), tone(t.positions_realized))),
                        t.unpriced > 0 && note(`${t.unpriced} holdings have no price right now and are left out of value and P&L.`, 'warn'),
                        new Table<Json>([{ key: 'trading_symbol', label: 'Symbol', align: 'left' }, { key: 'quantity', label: 'Qty', cell: (x) => int(x.quantity) }, { key: 'average', label: 'Average', cell: (x) => num(x.average) }, { key: 'ltp', label: 'LTP', cell: (x) => num(x.ltp) }, { key: 'value', label: 'Value', cell: (x) => rupees(x.value) }, { key: 'pnl', label: 'P&L', cell: (x) => signedRupees(x.pnl), cls: (x) => tone(x.pnl) }, { key: 'pnl_percent', label: 'P&L %', cell: (x) => signedPct(x.pnl_percent), cls: (x) => tone(x.pnl) }, { key: 'weight', label: 'Allocation', cell: (x) => pct(x.weight, 1) }], { empty: 'Groww reports no holdings.' }).set(r.holdings).el,
                        big.length > 1 && barChart(big.map((x) => ({ label: x.trading_symbol, values: [x.weight] })), { names: ['Share of portfolio'], y: (v) => pct(v, 0), label: 'Allocation of the largest holdings', height: 170 }),
                    ]),
                    panel('Positions and exposure', new Table<Json>([{ key: 'trading_symbol', label: 'Symbol', align: 'left' }, { key: 'segment', label: 'Segment' }, { key: 'product', label: 'Product' }, { key: 'quantity', label: 'Net qty', cell: (x) => int(x.quantity) }, { key: 'average', label: 'Net price', cell: (x) => num(x.average) }, { key: 'ltp', label: 'LTP', cell: (x) => num(x.ltp) }, { key: 'unrealized', label: 'Unrealised', cell: (x) => signedRupees(x.unrealized), cls: (x) => tone(x.unrealized) }, { key: 'realized', label: 'Realised', cell: (x) => signedRupees(x.realized), cls: (x) => tone(x.realized) }, { key: 'exposure', label: 'Exposure', cell: (x) => rupees(x.exposure) }], { empty: 'No positions today.' }).set(r.positions).el),
                ];
            });
            const orders = (): Promise<void> => into(od, async () => {
                const r = await get('/account/orders');
                const open = new Set(['NEW', 'ACKED', 'TRIGGER_PENDING', 'APPROVED', 'OPEN', 'MODIFICATION_REQUESTED']);
                return [panel('Orders in Groww today', new Table<Json>([{ key: 'created_at', label: 'Created', align: 'left', cell: (x) => stamp(x.created_at) }, { key: 'trading_symbol', label: 'Symbol', align: 'left' }, { key: 'transaction_type', label: 'Side' }, { key: 'order_type', label: 'Type' }, { key: 'quantity', label: 'Qty' }, { key: 'filled_quantity', label: 'Filled' }, { key: 'price', label: 'Price', cell: (x) => num(x.price) }, { key: 'average_fill_price', label: 'Average', cell: (x) => num(x.average_fill_price) }, { key: 'order_status', label: 'Status', align: 'left' }, { key: 'remark', label: 'Remark', align: 'left' }, { key: 'x', label: '', sort: false, cell: (x) => (app.state.trading.active && open.has(x.order_status) ? button('Cancel', async () => {
                    if (!(await confirm('Cancel real order', `Ask Groww to cancel ${x.transaction_type} ${x.quantity} ${x.trading_symbol}?`, 'Cancel order'))) return;
                    await post('/account/orders/cancel', { groww_order_id: x.groww_order_id, segment: x.segment });
                    await orders();
                }, 'small') : '') }], { empty: 'No orders today.' }).set(r.orders).el, [button('Refresh', () => orders(), 'small')]),
                    r.audit.length > 0 && panel('Sent from MarketLab', new Table<Json>([{ key: 'time', label: 'Time', align: 'left', cell: (x) => stamp(x.time) }, { key: 'event', label: 'Event', align: 'left' }, { key: 'o', label: 'Order', align: 'left', sort: false, cell: (x) => (x.order ? `${x.order.transaction_type} ${x.order.quantity} ${x.order.trading_symbol}` : '') }, { key: 'status', label: 'Status', align: 'left' }, { key: 'groww_order_id', label: 'Groww id', align: 'left' }]).set(r.audit).el)];
            });
            void orders();
            void into(mg, async () => {
                const m = await get('/account/margin');
                const flat = Object.entries(m).flatMap(([k, v]) => (v && typeof v === 'object' ? Object.entries(v).map(([a, b]): [string, unknown] => [`${k.replace('_margin_details', '')} ${a}`, b]) : [[k, v] as [string, unknown]]));
                return panel('Funds and margin', stats(...flat.filter(([, v]) => typeof v === 'number').map(([k, v]) => stat(k.replace(/_/g, ' '), rupees(v)))));
            });
            off.push(socket.on('account', () => void orders()));
        };
        const show = (id: string) => void (id === 'paper' ? paper() : real()).catch(fail);
        put(el, tabs([['paper', 'Paper trading'], ['real', 'Groww account']], 'paper', show), body);
        show('paper');
        return clear;
    },
};
