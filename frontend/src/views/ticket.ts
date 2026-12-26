import { post, type Json } from '../core/api';
import { app, instrument } from '../core/app';
import { h, put } from '../core/dom';
import { int, num, rupees } from '../core/format';
import { socket } from '../core/socket';
import { button, dialog, fail, field, livePrice, note, numberInput, select, stat, stats, toast, type Cleanup } from '../core/ui';

const PAPER_NOTE = 'Paper order. Nothing is sent to Groww.';

/** Order form. Paper by default; the real account appears only while real orders are switched on for this run. */
export async function orderTicket(symbol: string, off: Cleanup[], done: () => void = () => {}): Promise<HTMLElement> {
    const inst = await instrument(symbol);
    if (inst.instrument_type === 'IDX') return note('An index cannot be bought or sold. Pick a stock, or a future or option from the Options screen.');
    if (symbol.startsWith('CSV-')) return note('Imported data cannot be traded.');
    const lot = inst.lot_size ?? 1;
    const real = app.state.trading.active as boolean;
    const o: Json = { symbol, side: 'BUY', quantity: lot, type: 'MARKET', product: inst.segment === 'FNO' ? 'NRML' : 'CNC', price: null, trigger_price: null };
    let account = 'paper';
    const el = h('form', { class: 'ticket' });
    el.addEventListener('submit', (e) => e.preventDefault());
    const est = h('p', { class: 'note' });
    const estimate = () => {
        const p = o.price ?? socket.quotes.get(symbol)?.ltp;
        est.textContent = p ? `Value about ${rupees(p * o.quantity)}${lot > 1 ? ` · ${num(o.quantity / lot, 0)} lot${o.quantity === lot ? '' : 's'} of ${lot}` : ''}` : '';
    };
    off.push(socket.subscribe('ltp', symbol, estimate));
    const draw = () => {
        const buy = o.side === 'BUY';
        const side = (x: string, label: string) => {
            const b = button(label, () => ((o.side = x), draw()), `${x === 'BUY' ? 'buy' : 'sell'} ${o.side === x ? 'on' : ''}`);
            b.setAttribute('aria-pressed', String(o.side === x));
            return b;
        };
        put(el,
            real && field('Account', select([['paper', 'Paper account'], ['real', 'REAL Groww account']], account, (v) => ((account = v), draw()))),
            h('div', { class: 'row sides' }, side('BUY', 'Buy'), side('SELL', 'Sell')),
            h('div', { class: 'grid2' },
                field(lot > 1 ? `Quantity (lot ${lot})` : 'Quantity', numberInput(o.quantity, (v) => ((o.quantity = Math.round(v) || 0), estimate()), { min: lot, step: lot })),
                field('Product', select(inst.segment === 'FNO' ? [['NRML', 'NRML (carry)'], ['MIS', 'MIS (intraday)']] : [['CNC', 'CNC (delivery)'], ['MIS', 'MIS (intraday)']], o.product, (v) => (o.product = v))),
                field('Order type', select([['MARKET', 'Market'], ['LIMIT', 'Limit'], ['SL', 'Stop limit'], ['SL_M', 'Stop market']], o.type, (v) => {
                    o.type = v;
                    const p = socket.quotes.get(symbol)?.ltp ?? null;
                    o.price = v === 'LIMIT' || v === 'SL' ? (o.price ?? p) : null;
                    o.trigger_price = v === 'SL' || v === 'SL_M' ? (o.trigger_price ?? p) : null;
                    draw();
                })),
                (o.type === 'LIMIT' || o.type === 'SL') && field('Price', numberInput(o.price, (v) => ((o.price = v || null), estimate()), { step: inst.tick_size ?? 0.05 })),
                o.type.startsWith('SL') && field('Trigger price', numberInput(o.trigger_price, (v) => (o.trigger_price = v || null), { step: inst.tick_size ?? 0.05 })),
            ),
            est,
            account === 'paper'
                ? button(`${buy ? 'Buy' : 'Sell'} on paper`, async () => {
                      const r = await post('/paper/orders', o);
                      toast(r.status === 'FILLED' ? `Paper ${o.side.toLowerCase()} filled at ${num(r.fill_price)}.` : `Paper order ${r.status.toLowerCase()}: ${r.message}`, r.status === 'REJECTED' ? 'bad' : 'good');
                      done();
                  }, `wide ${buy ? 'buy on' : 'sell on'}`)
                : button('Review real order', () => review(o, done), 'wide danger'),
            note(account === 'paper' ? PAPER_NOTE : 'This is your real money. You will see the order again before it is sent.', account === 'paper' ? '' : 'warn'),
        );
        estimate();
    };
    draw();
    return h('div', null, livePrice(symbol, off), el);
}

async function review(o: Json, done: () => void): Promise<void> {
    const p = await post('/account/orders/preview', o);
    const x = p.order;
    const send = button('Send real order to Groww', async () => {
        const r = await post('/account/orders/submit', { token: p.token });
        d.close();
        toast(`Groww answered: ${r.status}. Order ${r.groww_order_id ?? r.reference}.`, 'info', 9000);
        done();
    }, 'danger');
    const d = dialog('Confirm real order', [
        note('This order goes to your Groww account and uses real money.', 'warn'),
        stats(stat('Side', x.transaction_type), stat('Instrument', `${x.exchange} ${x.trading_symbol}`), stat('Quantity', int(x.quantity)), stat('Type', x.order_type), stat('Product', x.product), stat('Validity', x.validity), stat('Price', x.price ? num(x.price) : `Market (last ${num(p.ltp)})`), stat('Trigger', num(x.trigger_price)), stat('Value', rupees(p.value)), stat('Margin needed', rupees(p.margin_required)), stat('Available', rupees(p.available))),
        note(`The confirmation is valid for ${p.expires_in} seconds.`),
    ], [button('Cancel', () => d.close()), send]);
}

export function depthPanel(symbol: string, off: Cleanup[]): HTMLElement {
    const el = h('div', { class: 'depth' }, note('Waiting for market depth.'));
    off.push(socket.subscribe('depth', symbol, (d: Json) => {
        const [buy, sell] = [d.buy ?? [], d.sell ?? []];
        if (!buy.length && !sell.length) return put(el, note('No market depth for this instrument. An index has none.'));
        const max = Math.max(1, ...[...buy, ...sell].map((x: Json) => x.qty));
        const [tb, ts] = [buy, sell].map((x) => x.reduce((a: number, r: Json) => a + r.qty, 0));
        const best = buy[0] && sell[0];
        const cell = (r: Json, side: string) => [h('td', { class: 'bar', style: `--w:${r ? (r.qty / max) * 100 : 0}%`, 'data-side': side }, int(r?.qty)), h('td', { class: side === 'buy' ? 'up' : 'down' }, num(r?.price))];
        put(el,
            h('table', null, h('thead', null, h('tr', null, ['Bid qty', 'Bid', 'Ask', 'Ask qty'].map((t) => h('th', null, t)))), h('tbody', null, [0, 1, 2, 3, 4].map((i) => h('tr', null, cell(buy[i], 'buy'), cell(sell[i], 'sell').reverse())))),
            stats(stat('Visible bids', int(tb)), stat('Visible asks', int(ts)), stat('Spread', best ? num(sell[0].price - buy[0].price) : '–'), stat('Imbalance', tb + ts ? `${num(((tb - ts) / (tb + ts)) * 100, 1)}%` : '–', '', 'Visible bids minus asks, over their sum. Positive means more buyers in the five levels shown.')),
        );
    }));
    return el;
}

export async function details(symbol: string): Promise<HTMLElement> {
    const i = await instrument(symbol);
    const rows: [string, unknown][] = [['Name', i.name], ['Exchange', i.exchange], ['Segment', i.segment], ['Type', i.instrument_type], ['Trading symbol', i.trading_symbol], ['Groww symbol', i.groww_symbol], ['Exchange token', i.exchange_token], ['ISIN', i.isin], ['Underlying', i.underlying_symbol], ['Expiry', i.expiry_date], ['Strike', i.strike_price], ['Lot size', i.lot_size], ['Tick size', i.tick_size], ['Freeze quantity', i.freeze_quantity]];
    return h('dl', { class: 'details' }, rows.filter(([, v]) => v != null && v !== '').map(([k, v]) => h('div', null, h('dt', null, k), h('dd', null, String(v)))));
}

/** Day statistics that get_quote gives beyond the live price. */
export function quoteStats(symbol: string, off: Cleanup[]): HTMLElement {
    const el = h('div');
    off.push(socket.subscribe('ltp', symbol, (q) => put(el, stats(stat('Open', num(q.open)), stat('High', num(q.high)), stat('Low', num(q.low)), stat('Prev close', num(q.prev_close)), stat('Volume', int(q.volume)), stat('Open interest', int(q.oi))))));
    return el;
}

export function alertDialog(symbol: string, existing: Json | null, saved: () => void): void {
    void import('./alertForm').then((m) => m.openAlert(symbol, existing, saved)).catch(fail);
}
