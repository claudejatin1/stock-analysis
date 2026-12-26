/* Opens every screen of a running demo server at desktop, phone and landscape-phone size. Fails on a script error, a
   failed request, a page wider than the screen, or controls too small to touch.
     ./start.sh --demo            (in another terminal)
     npm i --no-save playwright && npx playwright install chromium && npm run test:ui                                */
import { chromium } from 'playwright';

const base = process.argv[2] ?? 'http://127.0.0.1:8000';
const views = ['dashboard', 'markets', 'watchlists', 'charting', 'scanner', 'options', 'strategy', 'backtesting', 'research', 'portfolio', 'alerts', 'data', 'settings'];
const sizes = { desktop: { width: 1440, height: 860 }, phone: { width: 390, height: 844 }, landscape: { width: 844, height: 390 } };
const browser = await chromium.launch();
const problems = [];

await Promise.all(Object.entries(sizes).map(async ([name, viewport]) => {
    const touch = name !== 'desktop';
    const page = await (await browser.newContext({ viewport, hasTouch: touch, isMobile: touch })).newPage();
    let at = '';
    const bad = (text) => problems.push(`${name} ${at}: ${text}`);
    page.on('pageerror', (e) => bad(e.message));
    page.on('console', (m) => m.type() === 'error' && bad(m.text()));
    page.on('response', (r) => r.status() >= 400 && bad(`${r.status()} ${r.url()}`));
    for (at of views) {
        await page.goto(`${base}/#/${at}`);
        await page.locator(`#view .screen.${at} > *`).first().waitFor();
        await page.waitForTimeout(at === 'charting' ? 2500 : 900);
        const r = await page.evaluate(() => {
            const v = document.querySelector('#view');
            const small = [...document.querySelectorAll('#view .btn, .bottomnav a')].filter((b) => b.offsetParent && b.getBoundingClientRect().height < 32).length;
            return { wide: Math.max(v.scrollWidth - v.clientWidth, document.documentElement.scrollWidth - innerWidth), small, broken: !!document.querySelector('.empty.bad') };
        });
        if (r.wide > 1) bad(`the page is ${r.wide}px wider than the screen`);
        if (touch && r.small) bad(`${r.small} buttons are too small to touch`);
        if (r.broken) bad('the screen shows an error');
        if (at === 'charting') {
            const box = await page.locator('#chart canvas').first().boundingBox();
            if (!box || box.height < viewport.height * 0.3) bad(`the chart is only ${box?.height ?? 0}px high`);
        }
    }
    if (name === 'desktop') {
        // Option contracts are not in the chart's own symbol list. Current and expired ones must still load.
        const api = async (path) => (await page.request.get(`${base}/api/instruments/${path}`)).json();
        const nifty = 'exchange=NSE&underlying=NIFTY';
        const today = new Date().toISOString().slice(0, 10);
        const past = (await api(`expiries?${nifty}&year=${new Date().getFullYear() - 1}`)).filter((e) => e < today);
        for (const expiry of [(await api(`expiries?${nifty}`)).find((e) => e > today), past.at(-1), past[0]]) {
            const list = (await api(`contracts?${nifty}&expiry=${expiry}`)).filter((c) => c.instrument_type === 'PE');
            at = list[list.length >> 1].groww_symbol;
            await page.goto(`${base}/#/dashboard`);
            const loaded = page.waitForResponse((r) => r.url().includes('/api/candles') && r.url().includes(at), { timeout: 8000 }).then((r) => r.json(), () => null);
            await page.goto(`${base}/#/charting?symbol=${at}&interval=15m`);
            if (!(await loaded)?.rows?.length) bad('the chart got no candles');
            await page.waitForTimeout(1200);
            if (await page.getByText('No registered provider').count()) bad('the chart does not know this contract');
        }
    }
    if (name === 'phone') {
        at = 'menu';
        await page.locator('.bottomnav button').click();
        await page.locator('.sidebar a[data-view=research]').click();
        await page.locator('.screen.research').waitFor();
    }
}));
await browser.close();
console.log(problems.length ? problems.join('\n') : `${views.length} screens at ${Object.keys(sizes).length} sizes: no problems`);
process.exit(problems.length ? 1 : 0);
