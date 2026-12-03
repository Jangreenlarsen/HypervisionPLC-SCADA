// UI-7: ÉN delt live-forbindelse pr. fane. Topbaren (alarmklokke, PLC-chip) og siden (Overview, Tags, Alarmer, Bindinger, guiden) åbnede
// hver sin WebSocket — to pr. fane, og serveren tæller dem alle mod loftet på 10 pr. session (SIK-7). `LiveHandle` har samme grænseflade
// som `LiveClient` (lib/live.ts), men alle håndtag i fanen deler én `LiveClient`: forbindelsen åbnes af det første håndtag og lukkes, når
// det sidste lukkes. Tag-sættet er foreningsmængden af håndtagenes abonnementer; hvert håndtag får kun værdier for sine egne tags.
// Forbindelsestab, 4401 og genforbindelse ved nyt login (RELOGIN_EVENT) håndteres af den delte klient, som før.
import type { Alarm, AlarmSummary, LiveValue, PlcSummary } from './api';
import { LiveClient } from './live';

type Values = Record<string, LiveValue>;
type ValuesFn = (values: Values) => void;
type StatusFn = (plcs: Record<string, PlcSummary>, connected: boolean, error?: string | null, plcsKnown?: boolean) => void;
type AlarmsFn = (summary: AlarmSummary, active: Alarm[], resend?: boolean) => void;
interface StatusArgs { plcs: Record<string, PlcSummary>; connected: boolean; error: string | null | undefined; known: boolean | undefined }

class Hub {
  private handles = new Set<LiveHandle>();
  private client: LiveClient | null = null;
  private cache: Values = {};                              // seneste værdi pr. tag i det samlede abonnement (til et håndtag, der kommer til senere)
  private union = new Set<string>();                      // det samlede abonnement: kun dets tags kommer i cachen (et sent delta for et frafaldent tag må ikke ligge der)
  private status: StatusArgs | null = null;                // seneste forbindelses-/PLC-status
  private alarms: { summary: AlarmSummary; active: Alarm[] } | null = null;

  /** Antal åbne håndtag (til test). */
  get size(): number { return this.handles.size; }
  get shared(): LiveClient | null { return this.client; }

  attach(h: LiveHandle): void {
    if (!this.client) this.open();
    this.handles.add(h);
    const st = this.status;
    // Status og alarmer afleveres bagefter (ikke inde i konstruktøren): kaldere læser ofte egne variable i deres callback
    if (st) queueMicrotask(() => { if (this.handles.has(h)) h.status(st.plcs, st.connected, st.error, st.known); });
    this.sync();
  }

  detach(h: LiveHandle): void {
    this.handles.delete(h);
    if (!this.handles.size) this.shut();
    else this.sync();
  }

  /** Det samlede abonnement er ændret: send foreningsmængden, og drop værdier for tags ingen længere vil have. */
  sync(): void {
    if (!this.client) return;
    const union = new Set<string>();
    for (const h of this.handles) for (const t of h.tags) union.add(t);
    this.union = union;
    for (const k of Object.keys(this.cache)) if (!union.has(k)) delete this.cache[k];
    this.client.subscribe([...union]);
  }

  /** Aflevér de kendte værdier for `h`s tags til `h` (et tag, som andre allerede abonnerer på, udløser ikke et nyt snapshot). */
  replayValues(h: LiveHandle): void {
    const picked: Values = {};
    for (const t of h.tags) if (t in this.cache) picked[t] = this.cache[t];
    if (Object.keys(picked).length) queueMicrotask(() => { if (this.handles.has(h)) h.values(picked); });
  }

  replayAlarms(h: LiveHandle): void {
    const a = this.alarms;
    if (a) queueMicrotask(() => { if (this.handles.has(h)) h.alarm(a.summary, a.active, true); });   // `resend`: nyt udgangspunkt, ingen lyd for gamle alarmer
  }

  private open(): void {
    const client = new LiveClient(
      (changes) => {
        for (const k of Object.keys(changes)) if (this.union.has(k)) this.cache[k] = changes[k];
        for (const h of [...this.handles]) h.values(changes);
      },
      (plcs, connected, error, known) => {
        this.status = { plcs, connected, error, known };
        for (const h of [...this.handles]) h.status(plcs, connected, error, known);
      },
    );
    client.onAlarms = (summary, active, resend) => {
      this.alarms = { summary, active };
      for (const h of [...this.handles]) h.alarm(summary, active, resend);
    };
    this.client = client;
  }

  private shut(): void {
    this.client?.close();
    this.client = null;
    this.cache = {};
    this.union = new Set();
    this.status = null;
    this.alarms = null;
  }
}

const hub = new Hub();

/** Antal åbne håndtag og om forbindelsen er åben (til test). */
export const liveHubState = (): { handles: number; open: boolean } => ({ handles: hub.size, open: hub.shared !== null });

/** Et abonnement på den delte live-forbindelse. Samme brug som `LiveClient`: `subscribe(tags)`, `onAlarms`, `close()`. */
export class LiveHandle {
  /** @internal */ tags = new Set<string>();
  private closed = false;
  private alarmsFn: AlarmsFn | null = null;

  constructor(private onValues: ValuesFn, private onStatus: StatusFn = () => {}) {
    hub.attach(this);
  }

  /** Kaldes når serveren sender en ny alarmliste. En ny lytter får den seneste liste med det samme (`resend`: nyt udgangspunkt). */
  get onAlarms(): AlarmsFn | null { return this.alarmsFn; }
  set onAlarms(fn: AlarmsFn | null) {
    this.alarmsFn = fn;
    if (fn && !this.closed) hub.replayAlarms(this);
  }

  /** Abonnér på tags (kun disse afleveres hertil). Et uændret samlet sæt sendes ikke igen; hurtige ændringer samles. */
  subscribe(tags: string[]): void {
    if (this.closed) return;
    this.tags = new Set(tags);
    hub.sync();
    hub.replayValues(this);
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.tags = new Set();
    hub.detach(this);
  }

  /** @internal */ values(changes: Values): void {
    if (this.closed) return;
    const picked: Values = {};
    let any = false;
    for (const t of this.tags) if (t in changes) { picked[t] = changes[t]; any = true; }
    if (any) this.onValues(picked);
  }
  /** @internal */ status(plcs: Record<string, PlcSummary>, connected: boolean, error?: string | null, known?: boolean): void {
    if (!this.closed) this.onStatus(plcs, connected, error, known);
  }
  /** @internal */ alarm(summary: AlarmSummary, active: Alarm[], resend?: boolean): void {
    if (!this.closed) this.alarmsFn?.(summary, active, resend);
  }

  get connected(): boolean { return hub.shared?.connected ?? false; }
  /** Tidspunkt (ms) for de sidste data, før forbindelsen blev tabt — null mens der er forbindelse, og før første data. */
  get staleSince(): number | null { return hub.shared?.staleSince ?? null; }
  get plcs(): Record<string, PlcSummary> { return hub.shared?.plcs ?? {}; }
  get lastError(): string | null { return hub.shared?.lastError ?? null; }
  get plcsKnown(): boolean { return hub.shared?.plcsKnown ?? false; }
  get sessionLost(): boolean { return hub.shared?.sessionLost ?? false; }
}
