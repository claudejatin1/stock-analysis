import { get, update, type Json } from './api';
import { loadCatalog } from './conditions';
import { app } from './app';

/** The strategy being worked on, shared by the builder and the backtester and kept on the server. */
let draft: Json | null = null;
let timer = 0;
export async function getDraft(): Promise<Json> {
    if (!draft) draft = (await get('/store/draft')).value;
    if (!draft) {
        draft = structuredClone((await loadCatalog()).templates[0]);
        if (app.symbol && !/NIFTY$|SENSEX$/.test(app.symbol)) draft!.symbol = app.symbol;
    }
    return draft!;
}
export function setDraft(s: Json): void {
    draft = s;
    clearTimeout(timer);
    timer = window.setTimeout(() => void update('/store/draft', { value: s }).catch(() => {}), 600);
}
