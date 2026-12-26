import type { Json } from './api';
import { app } from './app';
import { toast } from './ui';

export async function askPermission(): Promise<boolean> {
    if (!('Notification' in window)) {
        toast('This browser has no notifications.', 'bad');
        return false;
    }
    if (Notification.permission === 'default') await Notification.requestPermission();
    if (Notification.permission === 'granted') return true;
    toast('Notifications are blocked for this page. Allow them in the browser’s site settings.', 'bad');
    return false;
}

let audio: AudioContext | null = null;
export function beep(): void {
    try {
        audio ??= new AudioContext();
        for (const [at, f] of [[0, 880], [0.16, 1175]] as const) {
            const o = audio.createOscillator();
            const g = audio.createGain();
            o.frequency.value = f;
            const t = audio.currentTime + at;
            g.gain.setValueAtTime(0.12, t);
            g.gain.exponentialRampToValueAtTime(0.001, t + 0.15);
            o.connect(g).connect(audio.destination);
            o.start(t);
            o.stop(t + 0.16);
        }
    } catch {
        /* no audio device */
    }
}

export function announce(e: Json): void {
    const n = app.settings.notifications;
    const text = `${e.simulated ? 'SIMULATED · ' : ''}${e.message}`;
    if (n.in_app) toast(text, 'good', 12_000);
    if (n.sound) beep();
    if (n.browser && 'Notification' in window && Notification.permission === 'granted') {
        // Android's Chrome only allows notifications from a service worker and throws here.
        try {
            new Notification('MarketLab alert', { body: text, tag: e.id });
        } catch {
            /* the in-app message is still shown */
        }
    }
}
