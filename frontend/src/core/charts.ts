import { h, put, s } from './dom';
import { NONE } from './format';

/** Colours of the validated data palette, assigned in this order and never cycled. */
export const SERIES = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'];

export interface Series {
    name: string;
    points: [number, number | null][];
    color?: string;
    fill?: boolean; // area to the baseline
    dash?: boolean;
}
interface Options {
    height?: number;
    x: (v: number) => string;
    y: (v: number) => string;
    baseline?: number;
    markers?: { x: number; label: string }[];
    label: string; // what the chart shows, for screen readers
    bands?: { name: string; lo: [number, number][]; hi: [number, number][] }[];
}
const M = { l: 8, r: 64, t: 10, b: 22 };

function ticks(lo: number, hi: number, n: number): number[] {
    const raw = (hi - lo) / Math.max(1, n);
    const mag = 10 ** Math.floor(Math.log10(raw || 1));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((x) => x >= raw) ?? raw;
    const out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-6; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
    return out;
}

/** Redraws when its width changes. */
function responsive(draw: (w: number) => void): HTMLElement {
    const el = h('div', { class: 'chart' });
    let last = 0;
    new ResizeObserver(() => {
        const w = Math.round(el.clientWidth);
        if (w > 40 && w !== last) {
            last = w;
            draw(w);
        }
    }).observe(el);
    return el;
}

export function lineChart(series: Series[], o: Options): HTMLElement {
    const H = o.height ?? 220;
    const all = series.flatMap((x) => x.points).filter((p) => p[1] != null) as [number, number][];
    if (all.length < 2) return h('div', { class: 'empty' }, 'Not enough data to draw.');
    const bandPts = (o.bands ?? []).flatMap((b) => [...b.lo, ...b.hi]);
    let [x0, x1, y0, y1] = [Infinity, -Infinity, o.baseline ?? Infinity, o.baseline ?? -Infinity];
    for (const [x, y] of [...all, ...bandPts]) {
        x0 = Math.min(x0, x);
        x1 = Math.max(x1, x);
        y0 = Math.min(y0, y);
        y1 = Math.max(y1, y);
    }
    if (y0 === y1) [y0, y1] = [y0 - 1, y1 + 1];
    const pad = (y1 - y0) * 0.06;
    if (y0 !== o.baseline) y0 -= pad;
    if (y1 !== o.baseline) y1 += pad;
    const color = (i: number) => series[i]!.color ?? SERIES[i]!;
    const tip = h('div', { class: 'chart-tip', hidden: true });

    const el = responsive((W) => {
        const px = (x: number) => M.l + ((x - x0) / (x1 - x0 || 1)) * (W - M.l - M.r);
        const py = (y: number) => M.t + (1 - (y - y0) / (y1 - y0)) * (H - M.t - M.b);
        const path = (pts: [number, number | null][]) => {
            let d = '';
            let pen = false;
            for (const [x, y] of pts) {
                if (y == null) pen = false;
                else {
                    d += `${pen ? 'L' : 'M'}${px(x).toFixed(1)} ${py(y).toFixed(1)}`;
                    pen = true;
                }
            }
            return d;
        };
        const svg = s('svg', { width: W, height: H, role: 'img', 'aria-label': o.label });
        for (const v of ticks(y0, y1, H / 45)) {
            svg.append(s('line', { x1: M.l, x2: W - M.r, y1: py(v), y2: py(v), class: v === o.baseline ? 'axis' : 'grid' }), s('text', { x: W - M.r + 6, y: py(v) + 4 }, o.y(v)));
        }
        const n = Math.max(2, Math.floor(W / 130));
        for (let i = 0; i < n; i++) {
            const x = x0 + ((x1 - x0) * i) / (n - 1);
            svg.append(s('text', { x: px(x), y: H - 6, 'text-anchor': i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle' }, o.x(x)));
        }
        for (const b of o.bands ?? []) svg.append(s('path', { d: `${path(b.hi)}${path([...b.lo].reverse()).replace('M', 'L')}Z`, class: 'band' }));
        for (const m of o.markers ?? []) if (m.x >= x0 && m.x <= x1) svg.append(s('line', { x1: px(m.x), x2: px(m.x), y1: M.t, y2: H - M.b, class: 'marker' }), s('text', { x: px(m.x) + 4, y: M.t + 9 }, m.label));
        series.forEach((x, i) => {
            if (x.fill) {
                const pts = x.points.filter((p) => p[1] != null);
                const base = py(Math.max(y0, Math.min(y1, o.baseline ?? y0)));
                if (pts.length) svg.append(s('path', { d: `${path(pts)}L${px(pts[pts.length - 1]![0])} ${base}L${px(pts[0]![0])} ${base}Z`, fill: color(i), opacity: 0.16 }));
            }
            svg.append(s('path', { d: path(x.points), fill: 'none', stroke: color(i), 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-dasharray': x.dash ? '5 4' : undefined }));
        });
        const cross = s('line', { y1: M.t, y2: H - M.b, class: 'cross', visibility: 'hidden' });
        const dots = series.map((_, i) => s('circle', { r: 4, fill: color(i), class: 'dot', visibility: 'hidden' }));
        svg.append(cross, ...dots);
        const sorted = series.map((x) => x.points);
        const nearest = (pts: [number, number | null][], x: number) => {
            let [a, b] = [0, pts.length - 1];
            while (b - a > 1) {
                const mid = (a + b) >> 1;
                if (pts[mid]![0] < x) a = mid;
                else b = mid;
            }
            return Math.abs(pts[a]![0] - x) <= Math.abs(pts[b]![0] - x) ? pts[a]! : pts[b]!;
        };
        const move = (e: PointerEvent) => {
            const r = svg.getBoundingClientRect();
            const x = x0 + (Math.max(0, Math.min(1, (e.clientX - r.left - M.l) / (W - M.l - M.r))) * (x1 - x0));
            const longest = sorted.reduce((a, b) => (b.length > a.length ? b : a));
            const at = nearest(longest, x)[0];
            cross.setAttribute('x1', String(px(at)));
            cross.setAttribute('x2', String(px(at)));
            cross.setAttribute('visibility', 'visible');
            const rows = series.map((q, i) => {
                const p = nearest(q.points, at);
                const show = p[1] != null;
                dots[i]!.setAttribute('visibility', show ? 'visible' : 'hidden');
                if (show) {
                    dots[i]!.setAttribute('cx', String(px(p[0])));
                    dots[i]!.setAttribute('cy', String(py(p[1]!)));
                }
                return h('div', null, h('i', { style: `background:${color(i)}` }), h('span', null, q.name), h('b', null, show ? o.y(p[1]!) : NONE));
            });
            put(tip, h('strong', null, o.x(at)), ...rows);
            tip.hidden = false;
            const left = px(at) + 14;
            tip.style.left = `${left + tip.offsetWidth > W ? Math.max(0, px(at) - tip.offsetWidth - 14) : left}px`;
        };
        const leave = () => {
            tip.hidden = true;
            [cross, ...dots].forEach((x) => x.setAttribute('visibility', 'hidden'));
        };
        svg.addEventListener('pointermove', move as EventListener);
        svg.addEventListener('pointerdown', move as EventListener);
        svg.addEventListener('pointerleave', leave);
        put(el, legend(series.map((x, i) => [x.name, color(i)])), h('div', { class: 'plot' }, svg, tip));
    });
    return el;
}

function legend(items: [string, string][]): HTMLElement | null {
    return items.length < 2 ? null : h('div', { class: 'legend' }, items.map(([n, c]) => h('span', null, h('i', { style: `background:${c}` }), n)));
}

export interface Bar {
    label: string;
    values: (number | null)[];
    title?: string;
}
interface BarOptions {
    height?: number;
    names: string[];
    colors?: string[];
    /** Colour by sign: gains green, losses red. */
    signed?: boolean;
    y: (v: number) => string;
    label: string;
    mark?: string; // label of the bar to point out
    markText?: string;
}
export function barChart(bars: Bar[], o: BarOptions): HTMLElement {
    const H = o.height ?? 200;
    const vals = bars.flatMap((b) => b.values).filter((v): v is number => v != null);
    if (!vals.length) return h('div', { class: 'empty' }, 'Not enough data to draw.');
    const [y0, y1] = [Math.min(0, ...vals), Math.max(0, ...vals)].map((v) => v * 1.06) as [number, number];
    const colors = o.colors ?? SERIES;
    const tip = h('div', { class: 'chart-tip', hidden: true });
    const el = responsive((W) => {
        const py = (y: number) => M.t + (1 - (y - y0) / (y1 - y0 || 1)) * (H - M.t - M.b);
        const slot = (W - M.l - M.r) / bars.length;
        const k = o.names.length;
        const gap = slot > 6 ? 2 : slot > 3 ? 1 : 0;
        const bw = Math.max(0.6, Math.min(28, (slot - gap * 2) / k - (k > 1 ? gap / 2 : 0)));
        const svg = s('svg', { width: W, height: H, role: 'img', 'aria-label': o.label });
        for (const v of ticks(y0, y1, H / 45)) svg.append(s('line', { x1: M.l, x2: W - M.r, y1: py(v), y2: py(v), class: v === 0 ? 'axis' : 'grid' }), s('text', { x: W - M.r + 6, y: py(v) + 4 }, o.y(v)));
        const every = Math.ceil(bars.length / Math.max(1, Math.floor(W / 74)));
        bars.forEach((b, i) => {
            const cx = M.l + slot * (i + 0.5);
            if (o.mark === b.label) svg.append(s('line', { x1: cx, x2: cx, y1: M.t, y2: H - M.b, class: 'marker' }), s('text', { x: cx + 4, y: M.t + 9 }, o.markText ?? ''));
            b.values.forEach((v, j) => {
                if (v == null || v === 0) return;
                const x = cx - (k * bw + (k - 1) * gap) / 2 + j * (bw + gap);
                const [top, bottom] = v > 0 ? [py(v), py(0)] : [py(0), py(v)];
                const r = Math.min(3, bw / 2, bottom - top);
                const d = v > 0 ? `M${x} ${bottom}V${top + r}q0 ${-r} ${r} ${-r}h${bw - 2 * r}q${r} 0 ${r} ${r}V${bottom}Z` : `M${x} ${top}V${bottom - r}q0 ${r} ${r} ${r}h${bw - 2 * r}q${r} 0 ${r} ${-r}V${top}Z`;
                svg.append(s('path', { d, fill: o.signed ? (v > 0 ? 'var(--up)' : 'var(--down)') : colors[j] }));
            });
            if (i % every === 0) svg.append(s('text', { x: cx, y: H - 6, 'text-anchor': 'middle' }, b.label));
        });
        const hover = s('rect', { y: M.t, width: slot, height: H - M.t - M.b, class: 'hover', visibility: 'hidden' });
        svg.append(hover);
        const move = (e: PointerEvent) => {
            const i = Math.floor((e.clientX - svg.getBoundingClientRect().left - M.l) / slot);
            const b = bars[i];
            if (!b) return leave();
            hover.setAttribute('x', String(M.l + slot * i));
            hover.setAttribute('visibility', 'visible');
            put(tip, h('strong', null, b.title ?? b.label), ...b.values.map((v, j) => h('div', null, k > 1 && h('i', { style: `background:${colors[j]}` }), h('span', null, o.names[j]!), h('b', null, v == null ? NONE : o.y(v)))));
            tip.hidden = false;
            const left = M.l + slot * (i + 1) + 8;
            tip.style.left = `${left + tip.offsetWidth > W ? Math.max(0, M.l + slot * i - tip.offsetWidth - 8) : left}px`;
        };
        const leave = () => {
            tip.hidden = true;
            hover.setAttribute('visibility', 'hidden');
        };
        svg.addEventListener('pointermove', move as EventListener);
        svg.addEventListener('pointerdown', move as EventListener);
        svg.addEventListener('pointerleave', leave);
        put(el, legend(o.signed ? [] : o.names.map((n, i) => [n, colors[i]!])), h('div', { class: 'plot' }, svg, tip));
    });
    return el;
}

/** Blue for positive, red for negative, grey at zero; strength by size. The number is always printed. */
export function heat(v: number | null, max: number): string {
    if (v == null) return '';
    const a = Math.min(1, Math.abs(v) / (max || 1));
    return `background:color-mix(in oklab, ${v >= 0 ? '#1c65b8' : '#b23b3c'} ${Math.round(a * 100)}%, var(--neutral))`;
}
