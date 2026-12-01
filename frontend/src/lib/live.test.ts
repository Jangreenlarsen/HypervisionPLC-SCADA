// LiveClient: forbindelsen gælder først som oppe, når det første snapshot efter (gen)forbindelsen er kommet (BET-2).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LiveClient } from './live';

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

  it('forældet-tidspunktet sættes kun, når der har været data', () => {
    const c = new LiveClient(() => {});
    FakeWs.last.onclose!({ code: 1006 });                  // aldrig forbundet
    expect(c.staleSince).toBeNull();
    c.close();
  });
});
