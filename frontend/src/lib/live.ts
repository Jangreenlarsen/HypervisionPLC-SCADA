// WebSocket-klient til /ws/live med automatisk genforbindelse.
import { notifyUnauthorized, type Alarm, type AlarmSummary, type LiveValue, type PlcSummary } from './api';
import { RELOGIN_EVENT } from './sessionGuard';

type Listener = (values: Record<string, LiveValue>) => void;
type StatusListener = (plcs: Record<string, PlcSummary>, connected: boolean, error?: string | null, plcsKnown?: boolean) => void;

/** Ingen besked fra serveren i så lang tid (den sender et livstegn hvert 5. s) → forbindelsen regnes som tabt (UI-1). */
export const WATCHDOG_MS = 15000;
/** Serveren har afvist forbindelsen med vilje (4403 fremmed origin, 4429 for mange forbindelser, 1008 for mange beskeder): prøv
 *  først igen efter så længe — en hurtig løkke ville blot fylde serverens logs og tælle afvisninger (SIK-7). */
export const REJECTED_RETRY_MS = 60000;
/** Ændringer i tag-sættet samles så længe (en editor kalder subscribe ved hvert klik/tastetryk); serveren behandler højst 10 pr. 10 s. */
export const SUBSCRIBE_DEBOUNCE_MS = 250;
const REJECTED_CODES = new Set([4403, 4429, 1008]);

export class LiveClient {
  private ws: WebSocket | null = null;
  private tags: string[] = [];
  private closed = false;                      // ejeren har lukket klienten (close()) — aldrig genforbind
  /** Serveren lukkede med 4401 (sessionen er udløbet): ingen genforbindelse, før brugeren er logget ind igen (RELOGIN_EVENT). */
  sessionLost = false;
  private retry = 1000;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private watchdog: ReturnType<typeof setInterval> | null = null;
  private lastMsg = 0;
  connected = false;
  /** Tidspunkt (ms) for de sidste data, før forbindelsen blev tabt — null mens der er forbindelse, og før første data. */
  staleSince: number | null = null;
  plcs: Record<string, PlcSummary> = {};
  /** Seneste fejl fra serveren (fx "For mange åbne live-forbindelser …") — null når alt er i orden. Nulstilles ved første snapshot. */
  lastError: string | null = null;
  private rejected = false;
  /** Sat når serveren har sendt PLC-status mindst én gang — en begrænset bruger uden synlige PLC'er får ellers en tom liste for evigt. */
  plcsKnown = false;
  private wantedKey: string | null = null;     // det tag-sæt, der senest er bedt om (sorteret) — uændret sæt sendes ikke igen
  private subTimer: ReturnType<typeof setTimeout> | null = null;
  /** Kaldes når serveren sender en ny alarmliste (ved forbindelse og ved hver ændring). `resend`: listen sendes igen, fordi brugerens synlighed er ændret (ikke fordi alarmerne er nye). */
  onAlarms: ((summary: AlarmSummary, active: Alarm[], resend?: boolean) => void) | null = null;

  constructor(private onValues: Listener, private onStatus: StatusListener = () => {}) {
    window.addEventListener(RELOGIN_EVENT, this.onRelogin);
    this.connect();
  }

  /** Brugeren er logget ind igen i login-overlayet (App.svelte): ALLE åbne klienter forbinder på ny — også en, der endnu ikke har set
   *  sin 4401 (serveren lukker den gamle session senere, og den må ikke vise overlayet igen). */
  private onRelogin = (): void => {
    if (this.closed) return;
    this.sessionLost = false;
    this.retry = 1000;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    // En stadig åben socket (serveren har endnu ikke lukket den gamle session) lukkes først og får ingen handlere mere: en senere 4401
    // fra den gamle session må ikke vise overlayet igen, nu hvor der er logget ind
    const old = this.ws;
    if (old) {
      old.onopen = old.onmessage = old.onclose = null;
      try { old.close(); } catch { /* allerede lukket */ }
      this.ws = null;
      if (this.connected) {           // værdierne på skærmen er fra den gamle session, til første snapshot er kommet
        this.staleSince = this.lastMsg || Date.now();
        this.connected = false;
        this.onStatus(this.plcs, false, this.lastError, this.plcsKnown);
      }
    }
    this.connect();
  };

  /** Abonnér på tags. Et uændret sæt sendes ikke igen, og hurtige ændringer samles til én besked. */
  subscribe(tags: string[]): void {
    const next = [...new Set(tags)].sort();
    const key = next.join('\n');
    if (key === this.wantedKey) return;
    this.wantedKey = key;
    this.tags = next;
    if (this.subTimer) clearTimeout(this.subTimer);
    this.subTimer = setTimeout(() => { this.subTimer = null; this.send(); }, SUBSCRIBE_DEBOUNCE_MS);
  }

  close(): void {
    this.closed = true;
    window.removeEventListener(RELOGIN_EVENT, this.onRelogin);
    if (this.timer) clearTimeout(this.timer);
    if (this.subTimer) clearTimeout(this.subTimer);
    if (this.watchdog) clearInterval(this.watchdog);
    const ws = this.ws;
    if (ws) { ws.onopen = ws.onmessage = ws.onclose = null; }   // den lukkede forbindelse må ikke melde noget senere
    ws?.close();
  }

  /** Forbindelsen er tabt: marker data som forældede og forbind igen (fra onclose og fra vagten). */
  private lost(): void {
    // En lukket klient melder intet mere (F-24): ellers kom en sen onclose fra close() og satte "Ingen forbindelse" i topbaren efter nyt login
    if (this.closed) return;
    if (this.connected) this.staleSince = this.lastMsg || Date.now();
    this.connected = false;
    this.onStatus(this.plcs, false, this.lastError, this.plcsKnown);
    if (this.closed) return;
    if (this.timer) clearTimeout(this.timer);
    if (this.rejected) {
      this.timer = setTimeout(() => this.connect(), REJECTED_RETRY_MS);   // afvist med vilje: lang ventetid, ingen hurtig løkke
    } else {
      this.timer = setTimeout(() => this.connect(), this.retry);
      this.retry = Math.min(this.retry * 2, 15000);
    }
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
      this.lastError = null;
      this.lastMsg = Date.now();
      if (this.subTimer) { clearTimeout(this.subTimer); this.subTimer = null; }   // sendes straks her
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
          this.rejected = false;
          this.lastError = null;
          this.onStatus(this.plcs, true, null, this.plcsKnown);
        } else if (msg.type === 'snapshot' && this.lastError) {
          // et gyldigt abonnement efter en afvist (fx for mange tags): fejlen er ikke længere aktuel
          this.lastError = null;
          this.onStatus(this.plcs, this.connected, null, this.plcsKnown);
        }
      } else if (msg.type === 'plcs') {
        this.plcs = msg.plcs;
        this.plcsKnown = true;
        this.onStatus(this.plcs, this.connected, this.lastError, true);
      } else if (msg.type === 'alarms') this.onAlarms?.(msg.summary, msg.active, msg.resend === true);
      else if (msg.type === 'error') {
        console.error('Live-fejl fra server:', msg.error);
        this.lastError = typeof msg.error === 'string' ? msg.error : null;
        // vis serverens egen tekst (UI-4: fx over 2000 tags i abonnementet) — ikke kun i konsollen
        this.onStatus(this.plcs, this.connected, this.lastError, this.plcsKnown);
      }
      // 'ping' (livstegn): kun tidspunktet ovenfor
    };
    ws.onclose = (ev) => {
      if (ev.code === 4401) {
        // Sessionen er udløbet — app'en viser login-overlayet (siden bliver stående); forbindelsen genoprettes af RELOGIN_EVENT
        if (this.connected) this.staleSince = this.lastMsg || Date.now();   // værdierne på skærmen er nu forældede
        this.connected = false;
        this.sessionLost = true;
        if (this.timer) clearTimeout(this.timer);
        this.timer = null;
        if (this.watchdog) { clearInterval(this.watchdog); this.watchdog = null; }
        this.onStatus(this.plcs, false, null, this.plcsKnown);
        notifyUnauthorized();
        return;
      }
      if (REJECTED_CODES.has(ev.code)) {
        // Afvist med vilje af serveren: vis årsagen (serverens besked kom lige før lukningen) og vent længe før næste forsøg
        this.rejected = true;
        this.lastError ??= ev.code === 4403 ? 'Live-forbindelsen blev afvist: siden hører ikke til denne server (origin)'
          : ev.code === 4429 ? 'For mange åbne live-forbindelser for din bruger — luk nogle faner'
          : 'Live-forbindelsen blev lukket: for mange beskeder';
        console.error('Live: forbindelsen afvist af serveren (kode', ev.code + '):', this.lastError);
      }
      this.lost();
    };
  }
}
