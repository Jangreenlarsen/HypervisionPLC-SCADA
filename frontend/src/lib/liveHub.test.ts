// UI-7: topbaren og siden deler ÉN live-forbindelse; hvert håndtag får kun sine egne tags.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LiveHandle, liveHubState } from './liveHub';

class FakeWs {
  static OPEN = 1;
  static all: FakeWs[] = [];
  readyState = 0;
  closed = false;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  constructor(public url: string) { FakeWs.all.push(this); }
  send(s: string) { this.sent.push(s); }
  open() { this.readyState = 1; this.onopen?.(); }
  close() { this.closed = true; }
  msg(m: unknown) { this.onmessage?.({ data: JSON.stringify(m) }); }
}
const last = (ws: FakeWs): string[] => (JSON.parse(ws.sent.at(-1) ?? '{"tags":[]}') as { tags: string[] }).tags;

beforeEach(() => {
  vi.useFakeTimers();
  FakeWs.all = [];
  vi.stubGlobal('WebSocket', FakeWs);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('LiveHandle (delt forbindelse)', () => {
  it('to håndtag giver én WebSocket med foreningsmængden af tags, og hver får kun sine egne værdier', () => {
    const top: unknown[] = [], page: unknown[] = [];
    const a = new LiveHandle((v) => top.push(v));
    const b = new LiveHandle((v) => page.push(v));
    expect(FakeWs.all.length).toBe(1);
    const ws = FakeWs.all[0];
    ws.open();
    a.subscribe(['A']);
    b.subscribe(['B', 'C']);
    vi.advanceTimersByTime(300);
    expect(last(ws)).toEqual(['A', 'B', 'C']);
    ws.msg({ type: 'snapshot', values: { A: { value: 1 }, B: { value: 2 }, C: { value: 3 } } });
    expect(top).toEqual([{ A: { value: 1 } }]);
    expect(page).toEqual([{ B: { value: 2 }, C: { value: 3 } }]);
    ws.msg({ type: 'delta', values: { C: { value: 4 } } });
    expect(top.length).toBe(1);                              // C hører ikke til det første håndtag
    expect(page.at(-1)).toEqual({ C: { value: 4 } });
    a.close();
    b.close();
  });

  it('forbindelsen lukkes først, når det sidste håndtag lukkes; et lukket håndtag får ikke mere', () => {
    const got: unknown[] = [];
    const a = new LiveHandle(() => {});
    const b = new LiveHandle((v) => got.push(v));
    b.subscribe(['B']);
    const ws = FakeWs.all[0];
    ws.open();
    b.close();
    expect(ws.closed).toBe(false);                           // topbaren er der stadig
    ws.msg({ type: 'snapshot', values: { B: { value: 1 } } });
    expect(got).toEqual([]);
    vi.advanceTimersByTime(300);
    expect(last(ws)).toEqual([]);                            // B's tags er ikke længere i abonnementet
    a.close();
    expect(ws.closed).toBe(true);
    expect(liveHubState()).toEqual({ handles: 0, open: false });
    const c = new LiveHandle(() => {});                      // en ny side åbner en ny forbindelse
    expect(FakeWs.all.length).toBe(2);
    c.close();
  });

  it('et håndtag der kommer til senere får de kendte værdier, status og alarmer med det samme (ikke først ved næste ændring)', async () => {
    const top = new LiveHandle(() => {}, () => {});
    top.onAlarms = () => {};
    top.subscribe(['A']);
    const ws = FakeWs.all[0];
    ws.open();
    ws.msg({ type: 'plcs', plcs: { p1: { name: 'PLC 1', state: 'ok', message: '', sse: null } } });
    ws.msg({ type: 'snapshot', values: { A: { value: 7 } } });
    ws.msg({ type: 'alarms', summary: { active: 1, unacked: 1, high: 0 }, active: [] });
    const values: unknown[] = [], status: unknown[][] = [], alarms: unknown[][] = [];
    const page = new LiveHandle((v) => values.push(v), (...a) => status.push(a));
    page.onAlarms = (...a) => alarms.push(a);
    page.subscribe(['A']);                                   // samme tag som topbaren: serveren sender intet nyt snapshot
    expect(values).toEqual([]);                              // afleveres bagefter (kalderen kan stadig være i sin konstruktør)
    await Promise.resolve();
    expect(values).toEqual([{ A: { value: 7 } }]);
    expect(status.at(-1)?.[1]).toBe(true);                   // forbundet
    expect(alarms.at(-1)).toEqual([{ active: 1, unacked: 1, high: 0 }, [], true]);   // resend: nyt udgangspunkt, ingen lyd
    expect(page.connected).toBe(true);
    top.close();
    page.close();
  });

  it('serverens fejltekst (fx for mange tags) når statuslytteren, og forsvinder ved næste gyldige snapshot', () => {
    const errors: Array<string | null | undefined> = [];
    const h = new LiveHandle(() => {}, (_p, _c, err) => errors.push(err));
    const ws = FakeWs.all[0];
    ws.open();
    ws.msg({ type: 'snapshot', values: {} });
    ws.msg({ type: 'error', error: "Forventet {'type':'subscribe','tags':[...]} med max 2000 navne" });
    expect(errors.at(-1)).toContain('max 2000');
    expect(h.lastError).toContain('max 2000');
    ws.msg({ type: 'snapshot', values: {} });
    expect(errors.at(-1)).toBeNull();
    expect(h.lastError).toBeNull();
    h.close();
  });

  it('en værdi for et tag, der er faldet ud af abonnementet, afleveres ikke igen som kendt, når det kommer tilbage (UI-4: scrollet ud af listen)', async () => {
    const got: unknown[] = [];
    const h = new LiveHandle((v) => got.push(v));
    const ws = FakeWs.all[0];
    ws.open();
    h.subscribe(['A']);
    vi.advanceTimersByTime(300);
    ws.msg({ type: 'snapshot', values: { A: { value: 1 } } });
    expect(got.length).toBe(1);
    h.subscribe(['B']);                                      // A er scrollet ud: hubben dropper A's værdi med det samme
    h.subscribe(['A']);                                      // … og A kommer tilbage
    await Promise.resolve();
    expect(got.length).toBe(1);                              // den gamle værdi afleveres ikke igen; først serverens friske snapshot
    vi.advanceTimersByTime(300);
    ws.msg({ type: 'snapshot', values: { A: { value: 2 } } });
    expect(got.at(-1)).toEqual({ A: { value: 2 } });
    h.close();
  });
});

