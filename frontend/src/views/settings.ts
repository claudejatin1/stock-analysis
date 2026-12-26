import { del, get, post, type Json } from '../core/api';
import { app } from '../core/app';
import { h, put } from '../core/dom';
import { clock, int, num, stamp } from '../core/format';
import { ask, button, confirm, fail, field, instrumentInput, intervalSelect, into, note, numberInput, panel, select, stat, stats, Table, tabs, toast, type Cleanup } from '../core/ui';

export default {
    title: 'Settings',
    mount(el: HTMLElement): Cleanup {
        const body = h('div');
        let timer = 0;
        const save = (patch: Json) => app.save(patch).then(() => toast('Saved.', 'good', 1500)).catch(fail);

        const connection = (): Promise<void> => into(body, async () => {
            const d = await get('/diagnostics');
            const c = d.credentials;
            const demo = app.simulated;
            const b = d.broker;
            const trading = d.trading;
            return [
                panel('Data source', [
                    stats(stat('Mode', demo ? 'Demo (simulated)' : 'Live (Groww)'), stat('Sign-in', b.state.replace(/_/g, ' '), b.state === 'connected' ? 'up' : demo ? '' : 'down'), stat('Method', b.method ?? '–'), stat('Session ends', stamp(b.expires_at))),
                    note(b.message, b.needs_user ? 'warn' : ''),
                    h('div', { class: 'row' }, !demo && button('Connect to Groww', async () => {
                        await post('/connect').finally(() => app.load());
                        toast('Signed in to Groww.', 'good');
                        await connection();
                    }, 'primary'), button(demo ? 'Switch to live data' : 'Switch to demo mode', () => app.setMode(demo ? 'live' : 'demo'))),
                ]),
                panel('Groww credentials', [
                    note('Keys stay on the server. This page can only see whether each one is set.'),
                    stats(stat('API key', c.groww_api_key ? 'Set' : 'Missing'), stat('API secret', c.groww_api_secret ? 'Set' : 'Missing'), stat('TOTP token', c.groww_totp_token ? 'Set' : 'Missing'), stat('TOTP secret', c.groww_totp_secret ? 'Set' : 'Missing')),
                    h('ol', { class: 'notes' }, h('li', null, 'Create a key on Groww’s Trading API page. A key with a secret must be approved there each day; a TOTP token does not.'), h('li', null, 'Copy .env.example to .env and fill in either GROWW_API_KEY and GROWW_API_SECRET, or GROWW_TOTP_TOKEN and GROWW_TOTP_SECRET. To use the system keychain instead, run: python -m marketlab.credentials set'), h('li', null, 'Restart MarketLab, then press Connect.')),
                ]),
                panel('Real orders', [
                    note(trading.message, trading.active ? 'warn' : ''),
                    trading.allowed && !trading.active && button('Turn on real orders', async () => {
                        const phrase = await ask('Turn on real orders', `Orders will go to your Groww account. Type ${trading.phrase}`, '', 'Turn on');
                        if (!phrase) return;
                        await post('/account/trading/activate', { phrase });
                        await app.load();
                        await connection();
                    }, 'danger'),
                    trading.active && button('Turn off now', async () => (await post('/account/trading/disable'), await app.load(), connection()), 'danger'),
                    note('Even when on, each order is shown for confirmation first. Strategies, alerts and backtests can never send one.'),
                ]),
                panel('About', [h('p', { class: 'note' }, `MarketLab ${d.server.version}. The chart is Vela by LuxAlgo with the PineTS engine. MarketLab is free software under the AGPL-3.0 licence. `, h('a', { class: 'link', href: 'https://github.com/claudejatin1/stock-analysis', target: '_blank', rel: 'noopener' }, 'Source code')), note('For research and education. Past and simulated results do not predict future ones.')]),
            ];
        });

        const preferences = async () => {
            const s = app.settings;
            const lists: Json[] = await get('/watchlists');
            put(body, panel('Charts and defaults', h('div', { class: 'grid4' },
                field('First instrument', instrumentInput(s.default_symbol, (i) => void save({ default_symbol: i.groww_symbol }))), field('Timeframe', intervalSelect(s.default_interval, (v) => void save({ default_interval: v }))), field('Exchange', select(['NSE', 'BSE'], s.default_exchange, (v) => void save({ default_exchange: v }))),
                field('Chart type', select([['candles', 'Candles'], ['bars', 'OHLC bars'], ['line', 'Line'], ['area', 'Area'], ['baseline', 'Baseline'], ['heikinashi', 'Heikin Ashi']], s.default_chart_type, (v) => void save({ default_chart_type: v })), 'For charts without saved settings'),
                field('Watchlist', select([['', 'First one'], ...lists.map((w): [string, string] => [w.id, w.name])], s.default_watchlist ?? '', (v) => void save({ default_watchlist: v || null }))),
                field('Theme', select([['dark', 'Dark'], ['light', 'Light']], s.theme, (v) => void save({ theme: v }).then(() => (document.documentElement.dataset.theme = v)))),
                field('Time zone', select(['Asia/Kolkata'], 'Asia/Kolkata'), 'Indian markets are always shown in Indian time'))),
            panel('Reset', [note('Clears the saved chart layout, indicators and drawings for this mode.'), button('Reset chart', async () => {
                if (await confirm('Reset chart', 'Remove the saved layout, indicators and drawings?', 'Reset')) {
                    await del(`/store/chart-${app.state.mode}`);
                    toast('Chart reset.', 'good');
                }
            })]));
        };

        const costs = (): Promise<void> => into(body, async () => {
            const { settings: s, charges } = await get('/settings');
            const e = s.execution;
            const over: Json = structuredClone(s.charges_override);
            const ex = (k: string) => (v: number) => void save({ execution: { ...app.settings.execution, [k]: v } });
            const rate = (path: string[], label: string) => {
                const now = path.reduce((x: Json, k) => x?.[k], charges);
                return field(label, numberInput(now, (v) => {
                    if (!Number.isFinite(v)) return;
                    let at = over;
                    for (const k of path.slice(0, -1)) at = at[k] ??= {};
                    at[path[path.length - 1]!] = v;
                    void save({ charges_override: over });
                }, { min: 0 }));
            };
            const kinds = ['delivery', 'intraday', 'futures', 'options'];
            const stt: Json = charges.schedules[charges.schedules.length - 1];
            const box = h('textarea', { rows: 12, spellcheck: 'false', 'aria-label': 'Changed rates' });
            box.value = JSON.stringify(over, null, 2);
            return [
                panel('Backtest and paper assumptions', h('div', { class: 'grid4' }, field('Starting capital ₹', numberInput(e.capital, ex('capital'))), field('Slippage %', numberInput(e.slippage_percent, ex('slippage_percent'))), field('Slippage points', numberInput(e.slippage_points, ex('slippage_points'))), field('Risk-free rate %', numberInput(e.risk_free_percent, ex('risk_free_percent'))), field('Intraday margin %', numberInput(e.intraday_margin_percent, ex('intraday_margin_percent'))), field('Futures margin %', numberInput(e.futures_margin_percent, ex('futures_margin_percent'))), field('Sold option margin %', numberInput(e.short_option_margin_percent, ex('short_option_margin_percent'))), field('Paper account ₹ (after a reset)', numberInput(s.paper_capital, (v) => void save({ paper_capital: v }))), field('Rate for option pricing %', numberInput(s.rate_percent, (v) => void save({ rate_percent: v }))))),
                panel('Charges', [
                    note(`Source: ${charges.source}. ${charges.note} Check them against your own contract note.`),
                    h('h3', null, 'Brokerage'), h('div', { class: 'grid4' }, rate(['brokerage', 'delivery', 'percent'], 'Delivery %'), rate(['brokerage', 'delivery', 'max'], 'Delivery, at most ₹'), rate(['brokerage', 'intraday', 'percent'], 'Intraday %'), rate(['brokerage', 'intraday', 'max'], 'Intraday, at most ₹'), rate(['brokerage', 'futures', 'flat'], 'Futures ₹ per order'), rate(['brokerage', 'options', 'flat'], 'Options ₹ per order')),
                    ...['NSE', 'BSE'].flatMap((x) => [h('h3', null, `${x} transaction charge, % of turnover`), h('div', { class: 'grid4' }, kinds.map((k) => rate(['exchange_txn', x, k], k[0]!.toUpperCase() + k.slice(1))))]),
                    h('h3', null, 'Taxes and fees'), h('div', { class: 'grid4' }, rate(['gst'], 'GST %'), rate(['sebi'], 'SEBI fee %'), rate(['dp_per_sell'], 'DP charge ₹ per delivery sale'), kinds.map((k) => rate(['stamp_duty_buy', k], `Stamp duty, ${k} %`))),
                    new Table<string>([{ key: 'k', label: `STT % now (${stt.label})`, align: 'left', value: (k) => k }, { key: 'b', label: 'Buy', value: (k) => stt.stt[k][0], cell: (k) => num(stt.stt[k][0], 4) }, { key: 's', label: 'Sell', value: (k) => stt.stt[k][1], cell: (k) => num(stt.stt[k][1], 4) }]).set(kinds).el,
                    h('details', { class: 'fold' }, h('summary', null, 'Edit as JSON, including STT periods'), note('Only what you changed from the built-in schedule. An empty object {} restores it.'), box, button('Save rates', async () => {
                        let v: Json;
                        try {
                            v = JSON.parse(box.value);
                        } catch {
                            throw new Error('That is not valid JSON.');
                        }
                        await app.save({ charges_override: v });
                        toast('Rates saved.', 'good');
                        await costs();
                    })),
                ], [button('Restore built-in rates', async () => (await app.save({ charges_override: {} }), costs()), 'small')]),
            ];
        });

        const diagnostics = () => {
            const box = h('div');
            const load = async () => {
                const d = await get('/diagnostics');
                const [b, f] = [d.broker, d.feed];
                const row = (k: string, v: string) => stat(k, v);
                put(box,
                    panel('Groww API', stats(row('Sign-in', b.state.replace(/_/g, ' ')), row('SDK version', b.sdk_version ?? 'Not used in demo mode'), row('Last successful request', stamp(b.last_success)), row('Session ends', stamp(b.expires_at)), row('Waited for rate limits', `${int(b.rate_limit_waits)} times`), row('Instruments', int(d.instruments.count)), row('List updated', stamp(d.instruments.refreshed_at)))),
                    panel('Live feed', [stats(row('State', f.state), row('Subscriptions', `${f.subscriptions} of ${f.limit}`), row('Browsers connected', int(f.clients)), row('Ticks received', int(f.ticks)), row('Last tick', clock(f.last_tick)), row('Reconnects', int(f.reconnects))), note(f.message), button('Reconnect feed', async () => (await post('/feed/reconnect'), toast('Reconnecting the feed.'), load()), 'small')]),
                    h('div', { class: 'cols2' },
                        panel('Recent API errors', new Table<Json>([{ key: 'time', label: 'Time', align: 'left', cell: (x) => stamp(x.time) }, { key: 'call', label: 'Call', align: 'left' }, { key: 'code', label: 'Code' }, { key: 'message', label: 'Message', align: 'left' }], { height: 260, empty: 'None.' }).set(b.errors).el),
                        panel('Rate-limit and feed events', new Table<Json>([{ key: 'time', label: 'Time', align: 'left', cell: (x) => stamp(x.time) }, { key: 'm', label: 'Event', align: 'left', sort: false, cell: (x) => x.message ?? `${x.kind ?? ''} ${x.waited != null ? `waited ${num(x.waited)} s` : (x.event ?? '')}` }], { height: 260, empty: 'None.' }).set([...b.rate_limit_events, ...f.events]).el)),
                    panel('Rate limits in use', Object.keys(b.rate_usage).length ? h('pre', null, JSON.stringify(b.rate_usage, null, 2)) : note('No calls made.')),
                    panel('Server', stats(row('MarketLab', d.server.version), row('Database', d.server.database), row('App password', d.server.password_set ? 'Set' : 'Not set (this machine only)'))));
            };
            put(body, box);
            void load().catch(fail);
            timer = window.setInterval(() => void load().catch(() => {}), 5000);
        };
        const show = (id: string) => {
            clearInterval(timer);
            if (id === 'connection') void connection();
            else if (id === 'preferences') void preferences().catch(fail);
            else if (id === 'costs') void costs();
            else diagnostics();
        };
        put(el, tabs([['connection', 'Connection'], ['preferences', 'Preferences'], ['costs', 'Costs and charges'], ['diagnostics', 'API diagnostics']], 'connection', show), body);
        show('connection');
        return () => clearInterval(timer);
    },
};
