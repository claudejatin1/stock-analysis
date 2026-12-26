export type Json = any; // eslint-disable-line @typescript-eslint/no-explicit-any -- server documents, shaped by the API

export class ApiError extends Error {
    constructor(message: string, readonly status: number, readonly code: string) {
        super(message);
    }
}

let onSignIn: () => void = () => {};
export const whenSignInNeeded = (fn: () => void): void => void (onSignIn = fn);

export async function call(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<Json> {
    let r: Response;
    try {
        const form = body instanceof FormData;
        r = await fetch(`/api${path}`, {
            method,
            signal,
            headers: body !== undefined && !form ? { 'Content-Type': 'application/json' } : undefined,
            body: body === undefined ? undefined : form ? body : JSON.stringify(body),
        });
    } catch (e) {
        if ((e as Error).name === 'AbortError') throw e;
        throw new ApiError('The MarketLab server is not answering. Is it still running?', 0, 'offline');
    }
    const data: Json = await r.json().catch(() => null);
    if (r.ok) return data;
    if (r.status === 401 && data?.error?.code === 'sign_in' && path !== '/login') onSignIn();
    throw new ApiError(data?.error?.message ?? `The server answered ${r.status}.`, r.status, data?.error?.code ?? 'http');
}

export const query = (params: Record<string, unknown>): string => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
    return q.size ? `?${q}` : '';
};
export const get = (path: string, params: Record<string, unknown> = {}, signal?: AbortSignal): Promise<Json> => call('GET', path + query(params), undefined, signal);
export const post = (path: string, body: unknown = {}): Promise<Json> => call('POST', path, body);
export const update = (path: string, body: unknown): Promise<Json> => call('PUT', path, body);
export const del = (path: string, params: Record<string, unknown> = {}): Promise<Json> => call('DELETE', path + query(params));

export interface Job {
    id: string;
    title: string;
    kind: string;
    state: 'queued' | 'running' | 'done' | 'failed' | 'cancelled';
    progress: number;
    message: string;
    detail: Json;
    error: string | null;
    result?: Json;
}

/** Follow a background job to its result. Aborting stops following and cancels the job. */
export async function follow(job: Job, onProgress: (j: Job) => void, signal?: AbortSignal): Promise<Json> {
    let wait = 120;
    for (;;) {
        if (signal?.aborted) {
            await del(`/jobs/${job.id}`).catch(() => {});
            throw new ApiError('Cancelled.', 409, 'cancelled');
        }
        const j: Job = await get(`/jobs/${job.id}`);
        onProgress(j);
        if (j.state === 'done') return j.result;
        if (j.state === 'failed' || j.state === 'cancelled') throw new ApiError(j.error ?? 'Cancelled.', 409, j.state);
        await new Promise((r) => setTimeout(r, wait));
        wait = Math.min(1000, wait * 1.4);
    }
}
