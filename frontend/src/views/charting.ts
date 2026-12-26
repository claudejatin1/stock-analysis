import { get, type Json } from '../core/api';
import { app, go, instrument } from '../core/app';
import { h, icon, put } from '../core/dom';
import { day, num, short } from '../core/format';
import { socket } from '../core/socket';
import { fail, iconButton, button, instrumentInput, livePrice, note, tabs, toast, type Cleanup } from '../core/ui';
import { createChart, intervalOf, velaTimeframe } from '../chart/create';
import { setOverlay, type PriceMark } from '../chart/overlay';
import { fromVela, toVela } from '../chart/provider';
import { alertDialog, depthPanel, details, orderTicket, quoteStats } from './ticket';

const WIDTH = 'marketlab.side-width';

export default {
    title: 'Charting',
    async mount(el: HTMLElement, params: URLSearchParams): Promise<Cleanup> {
        const asked = params.get('symbol');
        if (asked) app.select(asked, params.get('interval') ?? undefined);
        const cleanup: Cleanup[] = [];
        const chartEl = h('div', { id: 'chart' });
        const head = h('div', { class: 'chart-head' });
        const side = h('aside', { class: 'chart-side', 'aria-label': 'Instrument panel' });
        const split = h('div', { class: 'splitter', role: 'separator', 'aria-orientation': 'vertical', 'aria-label': 'Resize panel', tabindex: '0' });
        const wrap = h('div', { class: 'chart-wrap' }, chartEl);
        el.classList.add('charting');
        put(el, head, h('div', { class: 'chart-main' }, wrap, split, side));
        const width = (w: number) => side.style.setProperty('--side', `${Math.max(220, Math.min(560, w))}px`);
        width(Number(localStorage.getItem(WIDTH)) || 290);
        // On a small screen the panel is a sheet that starts closed.
        if (window.innerWidth < 1000) el.classList.add('side-closed');

        const { ws, destroy } = await createChart(chartEl, { symbol: app.symbol, interval: app.interval, store: `chart-${app.state.mode}` });
        cleanup.push(destroy);
        const current = () => fromVela(ws.active.symbol);
        if (current() !== app.symbol) ws.active.setSymbol(toVela(app.symbol));
        if (asked && params.get('interval') && intervalOf(ws.active.timeframe) !== app.interval) ws.active.setTimeframe(velaTimeframe(app.interval));

        // ── the panel beside the chart ──
        let shown = '';
        let panel = 'quote';
        let offSide: Cleanup[] = [];
        const clearSide = () => {
            offSide.forEach((f) => f());
            offSide = [];
        };
        const body = h('div', { class: 'side-body' });
        const drawSide = async () => {
            clearSide();
            const [symbol, mine] = [shown, offSide];
            put(body);
            const inst = await instrument(symbol).catch(() => null);
            if (mine !== offSide) return;
            if (panel !== 'lists' && inst?.expired) put(body, note(`This contract expired on ${day(inst.expiry_date)}. It has no live price and cannot be traded. The chart shows its history.`), ...(panel === 'quote' ? [h('h3', null, 'Details'), await details(symbol)] : []));
            else if (panel === 'quote') put(body, livePrice(symbol, mine), quoteStats(symbol, mine), h('h3', null, 'Market depth'), depthPanel(symbol, mine), h('h3', null, 'Details'), await details(symbol));
            else if (panel === 'trade') put(body, await orderTicket(symbol, mine, () => void marks()));
            else {
                const lists: Json[] = await get('/watchlists');
                const symbols = [...new Set([...app.favourites, ...lists.flatMap((w) => w.symbols as string[])])];
                const rows = new Map(symbols.map((s) => [s, h('button', { type: 'button', class: 'mini-row', onclick: () => ws.active.setSymbol(toVela(s)) })]));
                put(body, symbols.length ? [...rows.values()] : h('p', { class: 'note' }, 'Favourites and watchlist instruments appear here.'));
                const row = (s: string) => {
                    const q = socket.quotes.get(s);
                    put(rows.get(s)!, h('b', null, short(s)), h('span', null, num(q?.ltp)), h('span', { class: (q?.change ?? 0) >= 0 ? 'up' : 'down' }, q?.change_pct == null ? '–' : `${num(q.change_pct)}%`));
                };
                symbols.forEach(row);
                if (mine === offSide) mine.push(socket.prices(symbols, (q) => row(q.symbol)));
            }
            if (mine !== offSide) mine.forEach((f) => f());
        };
        put(side, tabs([['quote', 'Quote'], ['trade', 'Trade'], ['lists', 'Lists']], panel, (id) => ((panel = id), void drawSide().catch(fail))), body);
        cleanup.push(clearSide);

        // ── lines for alerts and paper positions ──
        const marks = async () => {
            const [a, p] = await Promise.all([get('/alerts'), get('/paper')]);
            const lines = (symbol: string): PriceMark[] => [
                ...a.alerts.filter((x: Json) => x.enabled && x.kind === 'price' && x.symbol === symbol).map((x: Json) => ({ price: x.value, label: `Alert ${num(x.value)}`, color: '#9a6b00', dashed: true })),
                ...p.positions.filter((x: Json) => x.symbol === symbol).map((x: Json) => ({ price: x.average, label: `Paper ${x.quantity > 0 ? '+' : ''}${x.quantity} @ ${num(x.average)}`, color: x.quantity > 0 ? '#1f6fc0' : '#b4520f' })),
                ...p.orders.filter((x: Json) => x.symbol === symbol && x.status === 'OPEN').map((x: Json) => ({ price: x.price ?? x.trigger_price, label: `Paper ${x.side} ${x.quantity}`, color: '#5b5f6b', dashed: true })).filter((x: PriceMark) => x.price),
            ];
            setOverlay(ws.chart, { prices: lines(current()) });
        };
        cleanup.push(socket.on('paper', () => void marks().catch(() => {})), socket.on('alert', () => void marks().catch(() => {})));

        // ── header above the chart ──
        const countdown = h('span', { class: 'countdown', title: 'Time left in this candle' });
        let offHead: Cleanup[] = [];
        cleanup.push(() => offHead.forEach((f) => f()));
        const star = (symbol: string) => {
            const b = button(icon('watchlists', 15), async () => {
                const on = await app.favourite(symbol);
                b.classList.toggle('on', on);
                toast(on ? `${short(symbol)} added to favourites.` : `${short(symbol)} removed from favourites.`);
            }, `icon star ${app.favourites.includes(symbol) ? 'on' : ''}`, 'Favourite');
            return b;
        };
        const drawHead = async (symbol: string) => {
            offHead.forEach((f) => f());
            offHead = [];
            const i = await instrument(symbol).catch(() => null);
            put(head,
                instrumentInput(symbol, (x) => ws.active.setSymbol(toVela(x.groww_symbol))),
                star(symbol),
                h('span', { class: 'chart-name' }, i ? `${i.name ?? i.trading_symbol} · ${i.exchange}` : symbol),
                ...(i?.expired ? [h('span', { class: 'note' }, 'Expired')] : [livePrice(symbol, offHead), countdown]),
                h('span', { class: 'spacer' }),
                button([icon('alerts', 14), h('span', null, 'Alert')], () => alertDialog(symbol, null, () => void marks()), 'small', 'New alert'),
                button([icon('backtest', 14), h('span', null, 'Backtest')], () => go('backtesting', { symbol, interval: app.interval }), 'small', 'Backtest this instrument'),
                iconButton('expand', 'Full screen', () => full(!document.body.classList.contains('chart-full'))),
                iconButton('panel', 'Show or hide the panel', () => {
                    el.classList.toggle('side-closed');
                    requestAnimationFrame(() => ws.resize());
                }),
            );
        };
        const follow = () => {
            const symbol = current();
            const interval = intervalOf(ws.active.timeframe) ?? app.interval;
            app.select(symbol, interval);
            if (symbol === shown) return;
            shown = symbol;
            history.replaceState(null, '', `#/charting?symbol=${encodeURIComponent(symbol)}`);
            void drawHead(symbol).catch(fail);
            void drawSide().catch(fail);
            void marks().catch(fail);
        };
        ws.on('state:changed', follow);
        ws.on('cell:active', follow);
        follow();
        const tick = setInterval(() => {
            const i = app.intervals.find((x) => x.code === app.interval);
            const m = app.state.market;
            if (!i || i.minutes > 1440 || !['OPEN', 'SPECIAL'].includes(m.state)) return void (countdown.textContent = '');
            // Candles start at 09:15 and the last one ends with the session.
            const now = app.now() + 19800;
            const sec = now % 86400;
            const [open, close] = [555 * 60, 930 * 60];
            if (sec < open || sec >= close) return void (countdown.textContent = '');
            const end = i.minutes >= 1440 ? close : Math.min(close, open + (Math.floor((sec - open) / (i.minutes * 60)) + 1) * i.minutes * 60);
            const left = Math.max(0, Math.floor(end - sec));
            const p = (x: number) => String(x).padStart(2, '0');
            countdown.textContent = left >= 3600 ? `${Math.floor(left / 3600)}:${p(Math.floor(left / 60) % 60)}:${p(left % 60)}` : `${p(Math.floor(left / 60))}:${p(left % 60)}`;
        }, 1000);
        cleanup.push(() => clearInterval(tick));

        // ── full screen ──
        const full = (on: boolean) => {
            if (document.body.classList.contains('chart-full') === on) return;
            document.body.classList.toggle('chart-full', on);
            if (on && !document.fullscreenElement) void document.documentElement.requestFullscreen?.().catch(() => {});
            if (!on && document.fullscreenElement) void document.exitFullscreen().catch(() => {});
            if (ws.fullscreen !== on) ws.setFullscreen(on);
            requestAnimationFrame(() => ws.resize());
        };
        ws.on('fullscreen:changed', ({ on }) => full(on));
        const exit = button('Exit full screen', () => full(false), 'small exit-full');
        wrap.append(exit);
        const onFs = () => !document.fullscreenElement && full(false);
        document.addEventListener('fullscreenchange', onFs);
        cleanup.push(() => {
            document.removeEventListener('fullscreenchange', onFs);
            document.body.classList.remove('chart-full');
        });

        // ── resizing ──
        split.addEventListener('pointerdown', (e) => {
            split.setPointerCapture(e.pointerId);
            const [x, w] = [e.clientX, side.offsetWidth];
            const move = (m: PointerEvent) => width(w + x - m.clientX);
            split.addEventListener('pointermove', move);
            split.addEventListener('lostpointercapture', () => {
                split.removeEventListener('pointermove', move);
                localStorage.setItem(WIDTH, String(side.offsetWidth));
                ws.resize();
            }, { once: true });
        });
        split.addEventListener('keydown', (e) => {
            if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
            width(side.offsetWidth + (e.key === 'ArrowLeft' ? 20 : -20));
            localStorage.setItem(WIDTH, String(side.offsetWidth));
        });
        Object.assign(window, { marketlabChart: ws });
        return () => {
            [...cleanup].reverse().forEach((f) => f());
            el.classList.remove('charting', 'side-closed');
        };
    },
};
