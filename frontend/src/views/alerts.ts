import { del, get, update, type Json } from '../core/api';
import { app, openChart } from '../core/app';
import { h, put } from '../core/dom';
import { num, short, stamp } from '../core/format';
import { socket } from '../core/socket';
import { button, check, confirm, fail, iconButton, note, panel, status, Table, type Cleanup } from '../core/ui';
import { askPermission } from '../core/notify';
import { alertDialog } from './ticket';

export default {
    title: 'Alerts',
    async mount(el: HTMLElement): Promise<Cleanup> {
        const draw = async () => {
            const r = await get('/alerts');
            const n = app.settings.notifications;
            const set = (k: string) => async (v: boolean) => {
                if (k === 'browser' && v && !(await askPermission())) return void draw().catch(fail);
                await app.save({ notifications: { ...app.settings.notifications, [k]: v } }).catch(fail);
            };
            put(el,
                panel('Alerts', new Table<Json>([
                    { key: 'text', label: 'Alert', align: 'left', cell: (x) => h('b', null, x.text) }, { key: 'note', label: 'Note', align: 'left' }, { key: 'last', label: 'Last price', sort: false, cell: (x) => num(socket.quotes.get(x.symbol)?.ltp) }, { key: 'repeat', label: 'Repeats', cell: (x) => (x.repeat ? 'Yes' : 'Once') }, { key: 'triggered_at', label: 'Last fired', cell: (x) => stamp(x.triggered_at) }, { key: 'enabled', label: 'State', align: 'left', cell: (x) => (x.enabled ? 'Watching' : 'Off') },
                    { key: 'x', label: '', sort: false, cell: (x) => h('span', { class: 'row-tools' }, button(x.enabled ? 'Pause' : 'Turn on', async () => (await update(`/alerts/${x.id}`, { ...x, enabled: !x.enabled }), draw()), 'small'), iconButton('edit', 'Edit', () => alertDialog(x.symbol, x, () => void draw().catch(fail))), iconButton('trash', 'Delete', async () => {
                        if (await confirm('Delete alert', `Delete “${x.text}”?`, 'Delete')) await del(`/alerts/${x.id}`).then(draw);
                    })) },
                ], { onRow: (x) => openChart(x.symbol), empty: 'No alerts. Add one here or from a chart.' }).set(r.alerts).el, [button('New alert', () => alertDialog(app.symbol, null, () => void draw().catch(fail)), 'small primary')]),
                panel('How to tell you', [h('div', { class: 'row' }, check('In the app', n.in_app, set('in_app')), check('Browser notification', n.browser, set('browser')), check('Sound', n.sound, set('sound'))), note('Alerts are checked by the MarketLab server, so it has to be running. Browser notifications also need this page open in a tab. Email is not available yet.')]),
                panel('History', new Table<Json>([{ key: 'time', label: 'Time', align: 'left', cell: (x) => stamp(x.time) }, { key: 'symbol', label: 'Instrument', align: 'left', cell: (x) => short(x.symbol) }, { key: 'message', label: 'What happened', align: 'left' }, { key: 'note', label: 'Note', align: 'left' }, { key: 'simulated', label: 'Data', sort: false, cell: (x) => (x.simulated ? status('SIMULATED') : '') }], { height: 420, empty: 'No alert has fired yet.' }).set(r.history).el, [r.history.length > 0 && button('Clear history', async () => {
                    if (await confirm('Clear history', 'Remove the list of fired alerts?', 'Clear')) await del('/alerts/history').then(draw);
                }, 'small')]),
            );
        };
        await draw();
        return socket.on('alert', () => void draw().catch(() => {}));
    },
};
