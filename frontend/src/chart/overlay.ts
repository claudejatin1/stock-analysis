import type { Vela } from '@luxalgo/vela';
import { registerRendererLayer, type RendererLayerArgs } from '@luxalgo/vela/plugin';

const ID = 'marketlab-overlay';

export interface PriceMark {
    price: number;
    label: string;
    color: string;
    dashed?: boolean;
}
export interface TradeMark {
    entry: number; // epoch seconds
    entryPrice: number;
    exit: number;
    exitPrice: number;
    long: boolean;
    net: number;
}
export interface Overlay {
    prices?: PriceMark[];
    trades?: TradeMark[];
}

/** Alert and position lines, and backtest trades, drawn at their real price and time over the candles. */
registerRendererLayer({
    id: ID,
    placement: 'top',
    create: () => {
        let canvas: HTMLCanvasElement | null = null;
        return {
            mount(c) {
                canvas = c;
            },
            render(args) {
                const ctx = canvas?.getContext('2d');
                if (canvas && ctx) paint(ctx, canvas, args);
            },
        };
    },
});

export const setOverlay = (chart: Vela, data: Overlay): void => void chart.renderer.setLayerData(ID, data);

function paint(ctx: CanvasRenderingContext2D, canvas: HTMLCanvasElement, a: RendererLayerArgs): void {
    const dpr = a.coords.dpr || 1;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const data = a.data as Overlay | undefined;
    if (!data) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, a.bounds.top, a.coords.width, a.bounds.height);
    ctx.clip();
    ctx.font = '600 11px "Inter Variable", sans-serif';
    ctx.textBaseline = 'middle';
    const y = (p: number) => a.coords.priceToY(p, a.scale, a.bounds);

    const range = a.coords.visibleTimeRange();
    for (const t of data.trades ?? []) {
        const [t0, t1] = [t.entry * 1000, t.exit * 1000];
        if (t1 < range.from || t0 > range.to) continue;
        const [x0, y0, x1, y1] = [a.coords.timeToX(t0), y(t.entryPrice), a.coords.timeToX(t1), y(t.exitPrice)];
        ctx.strokeStyle = t.net > 0 ? a.theme.upColor : a.theme.downColor;
        ctx.lineWidth = 1.5;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.moveTo(x0, y0);
        ctx.lineTo(x1, y1);
        ctx.stroke();
        ctx.setLineDash([]);
        // Entry: a triangle in the trade's direction. Exit: a square in the colour of the result.
        const d = t.long ? 1 : -1;
        ctx.fillStyle = t.long ? '#338ced' : '#d28e05';
        ctx.beginPath();
        ctx.moveTo(x0, y0 + d * 2);
        ctx.lineTo(x0 - 5, y0 + d * 11);
        ctx.lineTo(x0 + 5, y0 + d * 11);
        ctx.fill();
        ctx.fillStyle = t.net > 0 ? a.theme.upColor : a.theme.downColor;
        ctx.fillRect(x1 - 3.5, y1 - 3.5, 7, 7);
    }
    for (const p of data.prices ?? []) {
        const at = Math.round(y(p.price)) + 0.5;
        if (at < a.bounds.top || at > a.bounds.top + a.bounds.height) continue;
        ctx.strokeStyle = p.color;
        ctx.lineWidth = 1;
        ctx.setLineDash(p.dashed ? [6, 4] : []);
        ctx.beginPath();
        ctx.moveTo(0, at);
        ctx.lineTo(a.coords.width, at);
        ctx.stroke();
        ctx.setLineDash([]);
        const w = ctx.measureText(p.label).width + 12;
        const x = Math.max(4, a.coords.width - w - 60);
        ctx.fillStyle = p.color;
        ctx.fillRect(x, at - 9, w, 18);
        ctx.fillStyle = '#fff';
        ctx.fillText(p.label, x + 6, at + 0.5);
    }
    ctx.restore();
}
