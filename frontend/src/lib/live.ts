// WebSocket-klient til /ws/live med automatisk genforbindelse.
import { notifyUnauthorized, type Alarm, type AlarmSummary, type LiveValue, type PlcSummary } from './api';

type Listener = (values: Record<string, LiveValue>) => void;
type StatusListener = (plcs: Record<string, PlcSummary>, connected: boolean) => void;

/** Ingen besked fra serveren i så lang tid (den sender et livstegn hvert 5. s) → forbindelsen regnes som tabt (UI-1). */
export const WATCHDOG_MS = 15000;

export class LiveClient {
  private ws: WebSocket | null = null;
  private tags: string[] = [];
  private closed = false;
  private retry = 1000;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private watchdog: ReturnType<typeof setInterval> | null = null;
  private lastMsg = 0;
  connected = false;
  /** Tidspunkt (ms) for de sidste data, før forbindelsen blev tabt — null mens der er forbindelse, og før første data. */
  staleSince: number | null = null;
  plcs: Record<string, PlcSummary> = {};
  /** Kaldes når serveren sender en ny alarmliste (ved forbindelse og ved hver ændring). */
  onAlarms: ((summary: AlarmSummary, active: Alarm[]) => void) | null = null;

  constructor(private onValues: Listener, private onStatus: StatusListener = () => {}) {
    this.connect();
  }

  subscribe(tags: string[]): void {
    this.tags = [...new Set(tags)];
    this.send();
  }

  close(): void {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    if (this.watchdog) clearInterval(this.watchdog);
    this.ws?.close();
  }

  /** Forbindelsen er tabt: marker data som forældede og forbind igen (fra onclose og fra vagten). */
  private lost(): void {
    if (this.connected) this.staleSince = this.lastMsg || Date.now();
    this.connected = false;
    this.onStatus(this.plcs, false);
    if (this.closed) return;
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => this.connect(), this.retry);
    this.retry = Math.min(this.retry * 2, 15000);
  }

  /** Vagt: en halvåben forbindelse (netværk tabt bag en proxy) lukkes aldrig af browseren — intet livstegn = tabt. */
  private watch(): void {
    if (this.watchdog) return;
    this.watchdog = setInterval(() => {
      const ws = this.ws;
      if (!ws || ws.readyState !== WebSocket.OPEN || Date.now() - this.lastMsg < WATCHDOG_MS) return;
      console.warn('Live: intet fra serveren i', Math.round((Date.now() - this.lastMsg) / 1000), 's — forbinder igen');
      ws.onopen = ws.onmessage = ws.onclose = null;   // den gamle forbindelse må ikke melde noget senere
      try { ws.close(); } catch { /* allerede lukket */ }
      this.ws = null;
      this.lost();
    }, 2000);
  }

  private send(): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: 'subscribe', tags: this.tags }));
    }
  }

  private connect(): void {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws/live`);
    this.ws = ws;
    this.watch();
    ws.onopen = () => {
      // Forbindelsen gælder først som oppe, når det første snapshot efter (gen)forbindelsen er kommet (BET-2): lige efter en
      // genforbindelse er værdierne på skærmen stadig de gamle, og betjening må ikke frigives mod dem.
      this.retry = 1000;
      this.lastMsg = Date.now();
      this.send();
    };
    ws.onmessage = (ev) => {
      this.lastMsg = Date.now();
      let msg: any;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        console.warn('Ugyldig besked fra /ws/live', ev.data);
        return;
      }
      if (msg.type === 'snapshot' || msg.type === 'delta') {
        this.onValues(msg.values);
        if (!this.connected && msg.type === 'snapshot') {
          this.connected = true;
          this.staleSince = null;
          this.onStatus(this.plcs, true);
        }
      } else if (msg.type === 'plcs') {
        this.plcs = msg.plcs;
        this.onStatus(this.plcs, this.connected);
      } else if (msg.type === 'alarms') this.onAlarms?.(msg.summary, msg.active);
      else if (msg.type === 'error') console.error('Live-fejl fra server:', msg.error);
      // 'ping' (livstegn): kun tidspunktet ovenfor
    };
    ws.onclose = (ev) => {
      if (ev.code === 4401) {
        // Sessionen er udløbet — app'en viser login; genforbind først når siden genindlæses.
        this.connected = false;
        this.closed = true;
        if (this.watchdog) clearInterval(this.watchdog);
        this.onStatus(this.plcs, false);
        notifyUnauthorized();
        return;
      }
      this.lost();
    };
  }
}
