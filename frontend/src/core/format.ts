/** Indian number formatting (lakh and crore grouping) and market time. A missing value is always shown as a dash. */
export const NONE = '–';
const IN = 'en-IN';
const ok = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

export const num = (v: unknown, digits = 2): string => (ok(v) ? v.toLocaleString(IN, { minimumFractionDigits: digits, maximumFractionDigits: digits }) : NONE);
export const int = (v: unknown): string => num(v, 0);
export const signed = (v: unknown, digits = 2): string => (ok(v) ? (v > 0 ? '+' : '') + num(v, digits) : NONE);
export const pct = (v: unknown, digits = 2): string => (ok(v) ? `${num(v, digits)}%` : NONE);
export const signedPct = (v: unknown, digits = 2): string => (ok(v) ? `${signed(v, digits)}%` : NONE);
export const rupees = (v: unknown, digits = 0): string => (ok(v) ? (v < 0 ? '-' : '') + '₹' + num(Math.abs(v), digits) : NONE);
export const signedRupees = (v: unknown, digits = 0): string => (ok(v) ? (v > 0 ? '+' : '') + rupees(v, digits) : NONE);

/** 1.25 L, 3.40 Cr */
export function compact(v: unknown): string {
    if (!ok(v)) return NONE;
    const a = Math.abs(v);
    if (a >= 1e7) return `${num(v / 1e7)} Cr`;
    if (a >= 1e5) return `${num(v / 1e5)} L`;
    if (a >= 1e4) return `${num(v / 1e3, 1)} K`;
    return num(v, a % 1 ? 2 : 0);
}

export const tone = (v: unknown): string => (!ok(v) || v === 0 ? '' : v > 0 ? 'up' : 'down');

const zone = { timeZone: 'Asia/Kolkata' } as const;
const TIME = new Intl.DateTimeFormat('en-GB', { ...zone, hour: '2-digit', minute: '2-digit', second: '2-digit' });
const DATE = new Intl.DateTimeFormat('en-GB', { ...zone, day: '2-digit', month: 'short', year: 'numeric' });
const STAMP = new Intl.DateTimeFormat('en-GB', { ...zone, day: '2-digit', month: 'short', year: '2-digit', hour: '2-digit', minute: '2-digit' });
const toDate = (v: unknown): Date | null => {
    if (v == null || v === '') return null;
    const d = typeof v === 'number' ? new Date(v * 1000) : new Date(String(v));
    return Number.isNaN(d.getTime()) ? null : d;
};
export const clock = (v: unknown): string => (toDate(v) ? TIME.format(toDate(v)!) : NONE);
export const day = (v: unknown): string => (toDate(v) ? DATE.format(toDate(v)!) : NONE);
export const stamp = (v: unknown): string => (toDate(v) ? STAMP.format(toDate(v)!).replace(',', '') : NONE);
/** YYYY-MM-DD in India, `back` days before now. */
export const isoDay = (now: number, back = 0): string => new Date((now - back * 86400 + 19800) * 1000).toISOString().slice(0, 10);

export function duration(minutes: unknown): string {
    if (!ok(minutes)) return NONE;
    if (minutes < 60) return `${Math.round(minutes)} min`;
    if (minutes < 1440) return `${num(minutes / 60, 1)} h`;
    return `${num(minutes / 1440, 1)} days`;
}
export function bytes(v: unknown): string {
    if (!ok(v)) return NONE;
    return v > 1e9 ? `${num(v / 1e9)} GB` : v > 1e6 ? `${num(v / 1e6, 1)} MB` : `${num(v / 1e3, 0)} KB`;
}
/** Drop the exchange for display; the exchange has its own column or label. */
export const short = (symbol: string): string => symbol.replace(/^(NSE|BSE|CSV)-/, '');
