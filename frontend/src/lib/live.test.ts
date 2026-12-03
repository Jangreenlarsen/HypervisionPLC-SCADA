// LiveClient: forbindelsen gælder først som oppe, når det første snapshot efter (gen)forbindelsen er kommet (BET-2).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LiveClient } from './live';
import { onUnauthorized } from './api';
import { RELOGIN_EVENT } from './sessionGuard';

class FakeWs {
  static OPEN = 1;
  static last: FakeWs;
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  constructor(public url: string) { FakeWs.last = this; }
  send(s: string) { this.sent.push(s); }
  open() { this.readyState = 1; this.onopen?.(); }
  close() {}
  msg(m: unknown) { this.onmessage?.({ data: JSON.stringify(m) }); }
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('WebSocket', FakeWs);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('LiveClient', () => {
  it('meldes først som forbundet, når første snapshot er kommet — også efter en genforbindelse', () => {
    const status: boolean[] = [];
    const values: unknown[] = [];
    const c = new LiveClient((v) => values.push(v), (_p, ok) => status.push(ok));
    c.subscribe(['A']);
    const first = FakeWs.last;
    first.open();
    expect(c.connected).toBe(false);                       // åben, men værdierne er ikke hentet endnu
    expect(first.sent).toEqual([JSON.stringify({ type: 'subscribe', tags: ['A'] })]);
    first.msg({ type: 'plcs', plcs: {} });
    expect(c.connected).toBe(false);                       // en plcs-besked er ikke et snapshot
    expect(status.at(-1)).toBe(false);
    first.msg({ type: 'snapshot', values: { A: { value: 1 } } });
    expect(c.connected).toBe(true);
    expect(status.at(-1)).toBe(true);

    first.onclose!({ code: 1006 });                        // forbindelsen tabes
    expect(c.connected).toBe(false);
    expect(status.at(-1)).toBe(false);
    vi.advanceTimersByTime(1100);                          // genforbindelse
    const second = FakeWs.last;
    expect(second).not.toBe(first);
    second.open();
    expect(c.connected).toBe(false);                       // endnu ikke: de gamle værdier står stadig på skærmen
    second.msg({ type: 'delta', values: { A: { value: 2 } } });
    expect(c.connected).toBe(false);                       // en delta er ikke et friskt snapshot
    second.msg({ type: 'snapshot', values: { A: { value: 3 } } });
    expect(c.connected).toBe(true);
    expect(values.length).toBe(3);
    c.close();
  });

  it('vagten: intet fra serveren i 15 s (halvåben forbindelse) → tabt, forældet siden sidste data, og ny forbindelse (UI-1)', () => {
    const status: boolean[] = [];
    const c = new LiveClient(() => {}, (_p, ok) => status.push(ok));
    c.subscribe(['A']);
    const first = FakeWs.last;
    first.open();
    first.msg({ type: 'snapshot', values: { A: { value: 1 } } });
    const dataAt = Date.now();
    expect(c.staleSince).toBeNull();
    vi.advanceTimersByTime(10000);
    first.msg({ type: 'ping', ts: 0 });                    // livstegn holder forbindelsen i live
    vi.advanceTimersByTime(10000);
    expect(c.connected).toBe(true);
    vi.advanceTimersByTime(6000);                          // 16 s uden noget: vagten slår til
    expect(c.connected).toBe(false);
    expect(status.at(-1)).toBe(false);
    expect(c.staleSince).toBe(dataAt + 10000);             // tidspunktet for den sidste besked fra serveren
    expect(first.onmessage).toBeNull();                    // den gamle forbindelse kan ikke melde noget senere
    vi.advanceTimersByTime(1100);
    const second = FakeWs.last;
    expect(second).not.toBe(first);
    second.open();
    second.msg({ type: 'snapshot', values: { A: { value: 2 } } });
    expect(c.connected).toBe(true);
    expect(c.staleSince).toBeNull();
    c.close();
  });

  it.each([4403, 4429, 1008])('afvist med vilje (kode %i): ingen hurtig genforbindelse, men lang ventetid og en synlig årsag (SIK-7)', (code) => {
    const calls: Array<string | null | undefined> = [];
    const c = new LiveClient(() => {}, (_p, _ok, err) => calls.push(err));
    const first = FakeWs.last;
    first.open();
    first.msg({ type: 'error', error: 'For mange åbne live-forbindelser for din bruger (højst 10) — luk nogle faner' });
    first.readyState = 3;                                  // lukket (vagten rører kun åbne forbindelser)
    first.onclose!({ code });
    expect(c.lastError).toBeTruthy();
    expect(calls.at(-1)).toBe(c.lastError);                // årsagen sendes med til statuslytteren
    vi.advanceTimersByTime(30000);                         // hurtig backoff (1-15 s) ville allerede have forbundet igen
    expect(FakeWs.last).toBe(first);
    vi.advanceTimersByTime(31000);                         // først efter ca. et minut
    const second = FakeWs.last;
    expect(second).not.toBe(first);
    second.open();
    second.msg({ type: 'snapshot', values: {} });          // et vellykket forsøg nulstiller afvisningen og fejlen
    expect(c.connected).toBe(true);
    expect(c.lastError).toBeNull();
    second.onclose!({ code: 1006 });
    vi.advanceTimersByTime(1100);                          // almindeligt tab: hurtig genforbindelse igen
    expect(FakeWs.last).not.toBe(second);
    c.close();
  });

  it('subscribe: uændret tag-sæt (også i anden rækkefølge) sendes ikke igen, og hurtige ændringer samles til én besked', () => {
    const c = new LiveClient(() => {});
    const ws = FakeWs.last;
    ws.open();
    c.subscribe(['A', 'B']);
    vi.advanceTimersByTime(300);
    expect(ws.sent.length).toBe(2);                        // åbning (tom) + A,B
    c.subscribe(['B', 'A', 'A']);                          // samme sæt
    vi.advanceTimersByTime(1000);
    expect(ws.sent.length).toBe(2);
    for (const tag of ['C', 'D', 'E', 'F']) {              // en byge (fx tastetryk i editoren)
      c.subscribe(['A', 'B', tag]);
      vi.advanceTimersByTime(50);
    }
    expect(ws.sent.length).toBe(2);                        // intet sendt midt i byge
    vi.advanceTimersByTime(300);
    expect(ws.sent.length).toBe(3);
    expect(JSON.parse(ws.sent[2])).toEqual({ type: 'subscribe', tags: ['A', 'B', 'F'] });   // kun den seneste
    c.close();
  });

  it('subscribe før forbindelsen er åben sendes straks ved åbning, og kun én gang', () => {
    const c = new LiveClient(() => {});
    const ws = FakeWs.last;
    c.subscribe(['X']);
    ws.open();
    vi.advanceTimersByTime(1000);
    expect(ws.sent).toEqual([JSON.stringify({ type: 'subscribe', tags: ['X'] })]);
    c.close();
  });

  it('plcsKnown sættes først, når serveren har sendt PLC-status (også en tom)', () => {
    const calls: Array<boolean | undefined> = [];
    const c = new LiveClient(() => {}, (_p, _ok, _e, known) => calls.push(known));
    FakeWs.last.open();
    expect(c.plcsKnown).toBe(false);
    FakeWs.last.msg({ type: 'plcs', plcs: {} });
    expect(c.plcsKnown).toBe(true);
    expect(calls.at(-1)).toBe(true);
    c.close();
  });

  it('4403 uden forudgående besked giver en standardtekst', () => {
    const c = new LiveClient(() => {});
    FakeWs.last.onclose!({ code: 4403 });
    expect(c.lastError).toContain('afvist');
    c.close();
  });

  it('4401 (session udløbet): ingen genforbindelse før nyt login, derefter forbinder klienten igen med samme abonnement (UI-2)', () => {
    let unauthorized = 0;
    onUnauthorized(() => { unauthorized++; });
    const status: boolean[] = [];
    const c = new LiveClient(() => {}, (_p, ok) => status.push(ok));
    c.subscribe(['A']);
    const first = FakeWs.last;
    first.open();
    first.msg({ type: 'snapshot', values: { A: { value: 1 } } });
    expect(c.connected).toBe(true);
    first.onclose!({ code: 4401 });
    expect(unauthorized).toBe(1);                          // app'en viser login-overlayet
    expect(c.sessionLost).toBe(true);
    expect(c.connected).toBe(false);
    expect(c.staleSince).not.toBeNull();                   // værdierne på skærmen markeres forældede
    expect(status.at(-1)).toBe(false);
    vi.advanceTimersByTime(120000);
    expect(FakeWs.last).toBe(first);                       // ingen genforbindelsesløkke mod en session, der ikke findes
    window.dispatchEvent(new Event(RELOGIN_EVENT));        // brugeren er logget ind igen
    const second = FakeWs.last;
    expect(second).not.toBe(first);
    expect(c.sessionLost).toBe(false);
    second.open();
    expect(second.sent).toEqual([JSON.stringify({ type: 'subscribe', tags: ['A'] })]);
    second.msg({ type: 'snapshot', values: { A: { value: 2 } } });
    expect(c.connected).toBe(true);
    expect(c.staleSince).toBeNull();
    c.close();
  });

  it('nyt login lukker en stadig åben gammel socket (uden handlere) og forbinder igen, så dens senere 4401 ikke viser overlayet igen', () => {
    let unauthorized = 0;
    onUnauthorized(() => { unauthorized++; });
    const status: boolean[] = [];
    const c = new LiveClient(() => {}, (_p, ok) => status.push(ok));
    c.subscribe(['A']);
    const first = FakeWs.last;
    first.open();
    first.msg({ type: 'snapshot', values: { A: { value: 1 } } });
    expect(c.connected).toBe(true);                        // endnu ingen 4401: sessionen er udløbet, men serveren har ikke lukket socketten
    let closed = 0;
    first.close = () => { closed++; };
    window.dispatchEvent(new Event(RELOGIN_EVENT));        // brugeren logger ind igen i overlayet
    expect(closed).toBe(1);                                // den gamle socket er lukket …
    expect(first.onclose).toBeNull();                      // … og har ingen handlere: en senere 4401 når aldrig App
    expect(first.onmessage).toBeNull();
    expect(first.onopen).toBeNull();
    expect(FakeWs.last).not.toBe(first);                   // ny forbindelse
    expect(c.connected).toBe(false);                       // værdierne er forældede, til første snapshot er kommet
    expect(c.staleSince).not.toBeNull();
    expect(status.at(-1)).toBe(false);
    expect(unauthorized).toBe(0);
    const second = FakeWs.last;
    second.open();
    expect(second.sent).toEqual([JSON.stringify({ type: 'subscribe', tags: ['A'] })]);
    second.msg({ type: 'snapshot', values: { A: { value: 2 } } });
    expect(c.connected).toBe(true);
    c.close();
  });

  it('en klient, ejeren har lukket, forbinder ikke igen efter nyt login', () => {
    const c = new LiveClient(() => {});
    const first = FakeWs.last;
    first.open();
    first.onclose!({ code: 4401 });
    c.close();
    window.dispatchEvent(new Event(RELOGIN_EVENT));
    expect(FakeWs.last).toBe(first);
  });

  it('nyt login forbinder også en klient, der ikke har set 4401, og afløser en ventende genforbindelse', () => {
    const c = new LiveClient(() => {});
    const first = FakeWs.last;
    first.open();
    first.onclose!({ code: 1006 });                        // tabt af anden årsag; genforbindelse venter
    window.dispatchEvent(new Event(RELOGIN_EVENT));
    const second = FakeWs.last;
    expect(second).not.toBe(first);                        // straks, uden at vente på tidtageren
    vi.advanceTimersByTime(20000);
    expect(FakeWs.last).toBe(second);                      // og den ventende tidtager skabte ikke endnu en forbindelse
    c.close();
  });

  it('forældet-tidspunktet sættes kun, når der har været data', () => {
    const c = new LiveClient(() => {});
    FakeWs.last.onclose!({ code: 1006 });                  // aldrig forbundet
    expect(c.staleSince).toBeNull();
    c.close();
  });

  it('en lukket klient melder intet mere — en sen onclose giver ikke "Ingen forbindelse" i topbaren efter nyt login (F-24)', () => {
    const status: boolean[] = [];
    const c = new LiveClient(() => {}, (_p, ok) => status.push(ok));
    const ws = FakeWs.last;
    ws.open();
    ws.msg({ type: 'snapshot', values: {} });
    expect(status).toEqual([true]);
    c.close();
    expect(ws.onclose).toBeNull();                         // den lukkede forbindelse har ingen handlere …
    ws.onclose?.({ code: 1006 });                          // … og selv en alligevel udløst lukning melder intet
    vi.advanceTimersByTime(60000);
    expect(status).toEqual([true]);
    expect(FakeWs.last).toBe(ws);                          // og forbinder ikke igen
  });

  it('serverens fejltekst sendes til statuslytteren med det samme og fjernes ved næste gyldige snapshot (UI-4)', () => {
    const calls: Array<string | null | undefined> = [];
    const c = new LiveClient(() => {}, (_p, _ok, err) => calls.push(err));
    const ws = FakeWs.last;
    ws.open();
    ws.msg({ type: 'snapshot', values: {} });
    ws.msg({ type: 'error', error: "Forventet {'type':'subscribe','tags':[...]} med max 2000 navne" });
    expect(calls.at(-1)).toContain('max 2000');
    ws.msg({ type: 'snapshot', values: {} });
    expect(calls.at(-1)).toBeNull();
    expect(c.lastError).toBeNull();
    c.close();
  });
});
