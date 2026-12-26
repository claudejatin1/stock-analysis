import { del, get, post, update, type Json } from '../core/api';
import { go } from '../core/app';
import { conditionEditor, loadCatalog } from '../core/conditions';
import { h, put } from '../core/dom';
import { getDraft, setDraft } from '../core/draft';
import { button, check, confirm, download, fail, field, instrumentInput, intervalSelect, message, note, numberInput, panel, select, textInput, toast, type Cleanup } from '../core/ui';

const GROUPS: [string, string, string][] = [['entry_long', 'Buy to open (long entry)', 'long'], ['exit_long', 'Sell to close (long exit)', 'long'], ['entry_short', 'Sell to open (short entry)', 'short'], ['exit_short', 'Buy to close (short exit)', 'short']];
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'];

export default {
    title: 'Strategy Builder',
    async mount(el: HTMLElement): Promise<Cleanup> {
        const cat = await loadCatalog();
        let s = await getDraft();
        let saved: Json[] = await get('/strategies');
        const words = h('div', { class: 'words', 'aria-live': 'polite' });
        let timer = 0;
        const clean = (x: Json): Json => {
            const { id: _i, created_at: _c, updated_at: _u, ...rest } = x;
            return rest;
        };
        const changed = () => {
            setDraft(s);
            clearTimeout(timer);
            timer = window.setTimeout(describe, 250);
        };
        const describe = async () => {
            try {
                const d = await post('/strategies/describe', clean(s));
                put(words, GROUPS.filter(([k]) => d.text[k]).map(([k, label]) => h('p', null, h('b', null, `${label.split(' (')[0]} when `), d.text[k], '.')), note(risk()));
            } catch (e) {
                put(words, note(message(e), 'warn'));
            }
        };
        const risk = () => {
            const level = (l: Json) => (l.type === 'percent' ? `${l.value}%` : l.type === 'atr' ? `${l.value} × ATR` : `${l.value} points`);
            const parts = [['Stop loss', s.risk.stop_loss], ['target', s.risk.target], ['trailing stop', s.risk.trailing]].filter(([, l]: Json) => l.type !== 'none').map(([n, l]: Json) => `${n} ${level(l)}`);
            return `${parts.length ? parts.join(', ') : 'No stop or target'}. ${s.intraday ? `Closes every position at ${s.session.square_off}.` : 'Holds overnight.'} A signal is confirmed at the candle's close and filled at the next candle's open.`;
        };
        const open = (x: Json) => {
            s = structuredClone(x);
            setDraft(s);
            draw();
        };
        const refresh = async () => {
            saved = await get('/strategies');
            draw();
        };
        const draw = () => {
            const level = (key: string, label: string) => field(label, h('span', { class: 'pair' }, select([['none', 'Off'], ['percent', '%'], ['points', 'Points'], ['atr', '× ATR']], s.risk[key].type, (v) => {
                s.risk[key] = { type: v, value: v === 'none' ? 0 : s.risk[key].value || 1 };
                changed();
                draw();
            }), s.risk[key].type !== 'none' && numberInput(s.risk[key].value, (v) => ((s.risk[key].value = v), changed()), { min: 0 })));
            const time = (key: string, label: string) => field(label, textInput(s.session[key], (v) => ((s.session[key] = v), changed()), { type: 'time' }));
            const custom = saved.find((x) => x.id === s.id);
            put(el,
                panel('Strategy', [
                    h('div', { class: 'row filters' },
                        field('Start from', select([['', 'Choose'], ...cat.templates.map((t: Json, i: number): [string, string] => [`t${i}`, t.name]), ...saved.map((x, i): [string, string] => [`s${i}`, `Saved: ${x.name}`])], '', (v) => {
                            const x = v[0] === 't' ? cat.templates[Number(v.slice(1))] : saved[Number(v.slice(1))];
                            if (!x) return;
                            open(v[0] === 't' ? { ...x, symbol: s.symbol, segment: s.segment } : x);
                        })),
                        field('Name', textInput(s.name, (v) => ((s.name = v || 'My strategy'), changed()), { maxlength: 100 })),
                        field('Instrument', instrumentInput(s.symbol, (i) => ((s.symbol = i.groww_symbol), (s.segment = i.segment), changed()))),
                        field('Timeframe', intervalSelect(s.interval, (v) => ((s.interval = v), changed()), (m) => m <= 1440 * 7)),
                        field('Direction', select([['long', 'Long only'], ['short', 'Short only'], ['both', 'Long and short']], s.side, (v) => ((s.side = v), changed(), draw())))),
                    s.description && note(s.description),
                ], [
                    button(custom ? 'Save' : 'Save strategy', async () => {
                        const r = custom ? await update(`/strategies/${s.id}`, clean(s)) : await post('/strategies', clean(s));
                        s = r;
                        setDraft(s);
                        toast(`“${r.name}” saved.`, 'good');
                        await refresh();
                    }, 'small primary'),
                    custom && button('Save as new', async () => {
                        s = await post('/strategies', { ...clean(s), name: `${s.name} copy` });
                        setDraft(s);
                        await refresh();
                    }, 'small'),
                    custom && button('Delete', async () => {
                        if (!(await confirm('Delete strategy', `Delete “${custom.name}”?`, 'Delete'))) return;
                        await del(`/strategies/${s.id}`);
                        s = clean(s);
                        setDraft(s);
                        await refresh();
                    }, 'small'),
                    button('Export', () => download(`${s.name}.json`, JSON.stringify(clean(s), null, 2), 'application/json'), 'small'),
                    button('Import', () => file.click(), 'small'),
                    button('Backtest', () => go('backtesting'), 'small primary'),
                ]),
                ...GROUPS.filter(([, , side]) => s.side === 'both' || s.side === side).map(([k, label]) => panel(label, [conditionEditor(s[k], cat.indicators, changed), k.startsWith('exit') && !s[k].items?.length && note('Without exit conditions, only the stop, target or closing time ends a trade.')])),
                panel('Risk, size and hours', [
                    h('div', { class: 'grid4' },
                        level('stop_loss', 'Stop loss'), level('target', 'Target'), level('trailing', 'Trailing stop'), field('ATR length', numberInput(s.risk.atr_length, (v) => ((s.risk.atr_length = Math.round(v)), changed()), { min: 1, max: 200 })),
                        field('Position size', h('span', { class: 'pair' }, select([['percent_equity', '% of equity'], ['value', '₹ per trade'], ['quantity', 'Shares or units'], ['risk_percent', '% of equity at risk']], s.sizing.type, (v) => ((s.sizing = { type: v, value: { percent_equity: 100, value: 50000, quantity: 1, risk_percent: 1 }[v] }), changed(), draw())), numberInput(s.sizing.value, (v) => ((s.sizing.value = v), changed()), { min: 0 })), '“At risk” divides the amount by the stop distance, so it needs a stop loss'),
                        field('Max trades per day', numberInput(s.max_trades_per_day, (v) => ((s.max_trades_per_day = Math.max(0, Math.round(v) || 0)), changed()), { min: 0 }), '0 means no limit'),
                        time('start', 'First entry'), time('end', 'Last entry'), s.intraday && time('square_off', 'Close all at')),
                    h('div', { class: 'row' }, check('Intraday (never hold overnight)', s.intraday, (v) => ((s.intraday = v), changed(), draw())), DAYS.map((d, i) => check(d, s.session.weekdays.includes(i), (on) => {
                        s.session.weekdays = on ? [...s.session.weekdays, i].sort() : s.session.weekdays.filter((x: number) => x !== i);
                        changed();
                    }))),
                ]),
                panel('In words', words), file,
            );
            void describe();
        };
        const file = h('input', { type: 'file', accept: '.json', hidden: true });
        file.addEventListener('change', async () => {
            const f = file.files?.[0];
            file.value = '';
            if (!f) return;
            try {
                const x = clean(JSON.parse(await f.text()));
                await post('/strategies/describe', x);
                open(x);
                toast('Strategy imported. Save it to keep it.', 'good');
            } catch (e) {
                fail(e instanceof SyntaxError ? new Error('That file is not a strategy export.') : e);
            }
        });
        draw();
        return () => clearTimeout(timer);
    },
};
