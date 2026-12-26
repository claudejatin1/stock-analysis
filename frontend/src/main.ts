import '@fontsource-variable/inter';
import './styles.css';
import { get, post, whenSignInNeeded, type Json } from './core/api';
import { app, go, openChart } from './core/app';
import { h, icon, put } from './core/dom';
import { clock, short, stamp } from './core/format';
import { announce } from './core/notify';
import { socket } from './core/socket';
import { act, button, fail, field, iconButton, instrumentInput, loading, message, problem, status, toast, type Cleanup } from './core/ui';

interface View {
    title: string;
    mount(el: HTMLElement, params: URLSearchParams): void | Cleanup | Promise<void | Cleanup>;
}
/** Each screen is its own chunk, loaded when first opened. */
const VIEWS: Record<string, [string, string, () => Promise<{ default: View }>]> = {
    dashboard: ['Dashboard', 'dashboard', () => import('./views/dashboard')],
    markets: ['Markets', 'markets', () => import('./views/markets')],
    watchlists: ['Watchlists', 'watchlists', () => import('./views/watchlists')],
    charting: ['Charting', 'charting', () => import('./views/charting')],
    scanner: ['Scanner', 'scanner', () => import('./views/scanner')],
    options: ['Options', 'options', () => import('./views/options')],
    strategy: ['Strategy Builder', 'strategy', () => import('./views/strategy')],
    backtesting: ['Backtesting', 'backtest', () => import('./views/backtesting')],
    research: ['Research', 'research', () => import('./views/research')],
    portfolio: ['Portfolio', 'portfolio', () => import('./views/portfolio')],
    alerts: ['Alerts', 'alerts', () => import('./views/alerts')],
    data: ['Data Manager', 'data', () => import('./views/data')],
    settings: ['Settings', 'settings', () => import('./views/settings')],
};
const BOTTOM = ['dashboard', 'charting', 'options', 'backtesting'];
const root = document.querySelector('#app')!;
const view = h('main', { id: 'view', tabindex: '-1' });

let current = '';
let leave: Cleanup | null = null;
let turn = 0;
async function route(): Promise<void> {
    const [path, qs] = location.hash.replace(/^#\/?/, '').split('?');
    const id = path && VIEWS[path] ? path : 'dashboard';
    const params = new URLSearchParams(qs);
    const mine = ++turn;
    leave?.();
    leave = null;
    current = id;
    document.body.classList.remove('menu-open');
    document.querySelectorAll<HTMLElement>('[data-view]').forEach((a) => a.toggleAttribute('aria-current', a.dataset.view === id));
    document.title = `${VIEWS[id]![0]} · MarketLab`;
    const el = h('div', { class: `screen ${id}` }, loading());
    put(view, el);
    view.scrollTop = 0;
    try {
        const mod = (await VIEWS[id]![2]()).default;
        if (mine !== turn) return;
        const page = h('div', { class: `screen ${id}` });
        put(view, page);
        const off = await mod.mount(page, params);
        if (mine !== turn) off?.();
        else leave = off ?? null;
    } catch (e) {
        // One broken screen must not take the rest of the app with it.
        console.error(e);
        if (mine === turn) put(view, h('div', { class: 'screen' }, problem(e, () => void route())));
    }
}

function shell(): void {
    const link = (id: string) => h('a', { href: `#/${id}`, 'data-view': id, title: VIEWS[id]![0] }, icon(VIEWS[id]![1], 18), h('span', null, VIEWS[id]![0]));
    const nav = h('nav', { class: 'sidebar', 'aria-label': 'Main' }, h('a', { class: 'brand', href: '#/dashboard' }, h('i', null, 'M'), h('span', null, 'MarketLab')), h('div', { class: 'links' }, Object.keys(VIEWS).map(link)), h('button', { type: 'button', class: 'collapse', onclick: () => {
        const on = document.body.classList.toggle('nav-small');
        localStorage.setItem('marketlab.nav-small', on ? '1' : '');
        window.dispatchEvent(new Event('resize'));
    } }, icon('panel', 16), h('span', null, 'Collapse')));
    const market = h('span', { class: 'market', role: 'status' });
    const conn = h('button', { type: 'button', class: 'conn', onclick: () => go('settings') });
    const banner = h('div', { class: 'banner', hidden: true });
    const bell = h('b', { class: 'count', hidden: true });
    let unread = 0;
    const search = instrumentInput('', (i) => openChart(i.groww_symbol), { placeholder: 'Search instruments  /' });
    const kill = button('Stop real orders', async () => {
        await post('/account/trading/disable');
        await app.load();
        toast('Real orders are off.', 'good');
    }, 'danger small');
    const top = h('header', { class: 'topbar' },
        iconButton('menu', 'Menu', () => document.body.classList.toggle('menu-open')), h('span', { class: 'top-search' }, search), market, h('span', { class: 'exchange', title: 'Exchange of the selected instrument' }), kill, h('span', { class: 'spacer' }), conn,
        h('span', { class: 'bell' }, iconButton('alerts', 'Alerts', () => {
            unread = 0;
            bell.hidden = true;
            go('alerts');
        }), bell), iconButton('settings', 'Settings', () => go('settings')));
    const foot = h('footer', { class: 'statusbar', 'aria-label': 'Status' });
    const bottom = h('nav', { class: 'bottomnav', 'aria-label': 'Main' }, BOTTOM.map(link), h('button', { type: 'button', onclick: () => document.body.classList.toggle('menu-open') }, icon('menu', 18), h('span', null, 'More')));
    put(root, nav, h('div', { class: 'scrim', onclick: () => document.body.classList.remove('menu-open') }), h('div', { class: 'frame' }, top, banner, view, foot), bottom);
    if (localStorage.getItem('marketlab.nav-small')) document.body.classList.add('nav-small');

    const label = () => (app.simulated ? 'SIMULATED' : !socket.connected || app.state.feed.state !== 'connected' ? 'DISCONNECTED' : app.state.market.state === 'CLOSED' ? 'HISTORICAL' : app.state.feed.last_tick && Date.now() / 1000 - app.state.feed.last_tick < 20 ? 'LIVE' : 'DELAYED');
    const paint = () => {
        const s = app.state;
        put(market, h('i', { class: s.market.state === 'OPEN' ? 'on' : '' }), `Market ${s.market.state.toLowerCase().replace('_', ' ')}`);
        market.title = `${s.market.reason}. Market time ${stamp(app.now())}`;
        put(conn, status(label()));
        conn.title = s.feed.message;
        top.querySelector('.exchange')!.textContent = app.symbol.split('-')[0]!;
        kill.hidden = !s.trading.active;
        const need = !app.simulated && s.auth.needs_user;
        banner.hidden = !(app.simulated || need || !socket.connected);
        banner.className = `banner ${app.simulated ? 'sim' : 'warn'}`;
        put(banner, !socket.connected ? 'The connection to the MarketLab server dropped. Reconnecting.' : app.simulated ? h('span', null, h('b', null, 'Demo mode. '), h('span', { class: 'long' }, 'Every price, chart and result here is '), h('span', { class: 'short' }, 'Everything is '), 'simulated', h('span', { class: 'long' }, ' sample data, not the real market'), '.') : s.auth.message,
            socket.connected && app.simulated && button('Use live data', () => app.setMode('live'), 'small'),
            socket.connected && need && button('Connect', async () => {
                await post('/connect').finally(() => app.load());
                toast('Signed in to Groww.', 'good');
                void route();
            }, 'small'), socket.connected && need && button('Explore in demo mode', () => app.setMode('demo'), 'small'));
        put(foot, h('span', null, `Feed: ${socket.connected ? s.feed.state : 'no server'}`), h('span', null, `Last update: ${clock(s.feed.last_tick)}`), h('span', null, `${short(app.symbol)} · ${app.interval}`), h('span', null, `Server: ${socket.connected ? 'online' : 'offline'}`), h('span', { class: 'spacer' }), h('span', null, `${clock(app.now())} IST`), h('span', { class: 'tagline' }, 'Your Market. Your Data. Your Strategy.'));
    };
    app.onChange(paint);
    socket.on('feed', (f) => {
        app.state.feed = f;
        paint();
    });
    socket.on('quotes', (qs: Json[]) => {
        for (const q of qs) app.state.feed.last_tick = Math.max(app.state.feed.last_tick ?? 0, q.received_time ?? 0) || null;
    });
    socket.on('socket', (up) => {
        paint();
        if (up) void app.load().catch(() => {});
    });
    socket.on('mode', () => location.reload());
    socket.on('error', (e) => toast(e.message, 'bad'));
    socket.on('alert', (e) => {
        announce(e);
        if (current !== 'alerts') {
            bell.textContent = String(++unread);
            bell.hidden = false;
        }
    });
    setInterval(paint, 1000);
    setInterval(() => socket.connected && void app.load().catch(() => {}), 30_000);
    document.addEventListener('keydown', (e) => {
        if (e.key === '/' && !(e.target as Element).closest('input,textarea,select,dialog,[contenteditable]')) {
            e.preventDefault();
            search.querySelector('input')!.focus();
        }
    });
    paint();
}

function signIn(): void {
    if (document.querySelector('.login')) return;
    socket.stop();
    leave?.();
    leave = null;
    const input = h('input', { type: 'password', autocomplete: 'current-password', autofocus: true });
    const ok = button('Sign in', () => {}, 'primary wide');
    ok.type = 'submit';
    const form = h('form', { class: 'login' }, h('h1', null, 'MarketLab'), h('p', { class: 'muted' }, 'Your Market. Your Data. Your Strategy.'), field('App password', input), ok);
    form.addEventListener('submit', (e) => {
        e.preventDefault();
        void act(ok, async () => {
            await post('/login', { password: input.value });
            location.reload();
        });
    });
    put(root, form);
    input.focus();
}

async function boot(): Promise<void> {
    whenSignInNeeded(signIn);
    try {
        const s = await get('/session');
        if (s.password_required && !s.signed_in) return signIn();
        await app.start();
    } catch (e) {
        return put(root, h('div', { class: 'fatal' }, h('h1', null, 'MarketLab'), h('p', null, message(e)), button('Try again', () => location.reload())));
    }
    document.documentElement.dataset.theme = app.settings.theme;
    shell();
    socket.connect();
    window.addEventListener('hashchange', () => void route());
    await route();
}
window.addEventListener('unhandledrejection', (e) => {
    console.error(e.reason);
    if ((e.reason as Error)?.name !== 'AbortError') fail(e.reason);
});
void boot();
