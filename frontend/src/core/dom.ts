/** Small DOM builder. Text always goes in as text nodes, so nothing from the server can become markup. */
type Child = Node | string | number | null | undefined | false | Child[];
type Props = Record<string, unknown>;

export function h<K extends keyof HTMLElementTagNameMap>(tag: K, props?: Props | null, ...children: Child[]): HTMLElementTagNameMap[K] {
    const el = document.createElement(tag);
    setProps(el, props);
    append(el, children);
    return el;
}

export function s(tag: string, props?: Props | null, ...children: Child[]): SVGElement {
    const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    setProps(el, props);
    append(el, children);
    return el;
}

function setProps(el: Element, props?: Props | null): void {
    for (const [k, v] of Object.entries(props ?? {})) {
        if (v == null || v === false) continue;
        if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v as EventListener);
        else if (k === 'class') el.setAttribute('class', String(v));
        else if (k === 'value' || k === 'checked' || k === 'selected') (el as unknown as Props)[k] = v;
        else el.setAttribute(k, v === true ? '' : String(v));
    }
}

function append(el: Element, children: Child[]): void {
    for (const c of children) {
        if (c == null || c === false) continue;
        if (Array.isArray(c)) append(el, c);
        else el.append(typeof c === 'number' ? String(c) : c);
    }
}

export function put(el: Element, ...children: Child[]): void {
    el.replaceChildren();
    append(el, children);
}

const PATHS: Record<string, string> = {
    dashboard: 'M3 3h7v9H3zM14 3h7v5h-7zM14 12h7v9h-7zM3 16h7v5H3z',
    markets: 'M3 17l6-6 4 4 8-9M15 6h6v6',
    watchlists: 'M12 3l2.7 5.8 6.3.8-4.6 4.4 1.2 6.2L12 17.1 6.4 20.2l1.2-6.2L3 9.6l6.3-.8z',
    charting: 'M7 4v4M7 16v4M5 8h4v8H5zM17 3v5M17 14v5M15 8h4v6h-4z',
    scanner: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l5 5M8 11h6',
    options: 'M4 5h16M4 12h16M4 19h16M12 3v18',
    strategy: 'M6 3v6M6 15v6M18 3v3M18 12v9M6 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM18 6a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
    backtest: 'M4 12a8 8 0 1 0 2.6-5.9M4 4v4h4M12 8v4l3 2',
    research: 'M4 20V10M10 20V4M16 20v-7M21 20H3',
    portfolio: 'M3 8h18v12H3zM8 8V5h8v3M3 13h18',
    data: 'M12 3c5 0 8 1.3 8 3s-3 3-8 3-8-1.3-8-3 3-3 8-3zM4 6v6c0 1.700 3 3 8 3s8-1.300 8-3V6M4 12v6c0 1.700 3 3 8 3s8-1.300 8-3v-6',
    settings: 'M4 6h10M18 6h2M4 12h2M10 12h10M4 18h10M18 18h2M16 4v4M8 10v4M16 16v4',
    alerts: 'M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 21h4',
    search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l5 5',
    menu: 'M4 6h16M4 12h16M4 18h16',
    close: 'M5 5l14 14M19 5L5 19',
    plus: 'M12 5v14M5 12h14',
    up: 'M12 19V5M6 11l6-6 6 6',
    down: 'M12 5v14M6 13l6 6 6-6',
    trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13',
    edit: 'M4 20h4L20 8l-4-4L4 16z',
    expand: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5',
    panel: 'M3 4h18v16H3zM15 4v16',
    download: 'M12 3v12M7 10l5 5 5-5M4 20h16',
};

export function icon(name: string, size = 16): SVGElement {
    return s('svg', { viewBox: '0 0 24 24', width: size, height: size, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.7, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' }, s('path', { d: PATHS[name] ?? '' }));
}
