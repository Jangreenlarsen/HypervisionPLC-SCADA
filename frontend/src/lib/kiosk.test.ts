// @vitest-environment jsdom
// NY-10: kiosk-tilstand for driftpanelet — adresse/lagring, kun rollen "panel", ingen markering/kontekstmenu, Wake Lock (fail-soft).
import { afterEach, describe, expect, it, vi } from 'vitest';
import { KIOSK_BODY_CLASS, KIOSK_KEY, enableKiosk, keepAwake, kioskActive, kioskFromSearch, kioskRequested } from './kiosk';

function memStore(initial: Record<string, string> = {}) {
  const m = new Map(Object.entries(initial));
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k), m };
}
const throwing = { getItem: () => { throw new Error('x'); }, setItem: () => { throw new Error('x'); }, removeItem: () => { throw new Error('x'); } };

describe('kiosk: adresse og lagring', () => {
  it('?kiosk= tolkes; ukendt eller fraværende er null', () => {
    expect(kioskFromSearch('?kiosk=1')).toBe(true);
    expect(kioskFromSearch('?kiosk')).toBe(true);
    expect(kioskFromSearch('?theme=night&kiosk=true')).toBe(true);
    expect(kioskFromSearch('?kiosk=0')).toBe(false);
    expect(kioskFromSearch('?kiosk=off')).toBe(false);
    expect(kioskFromSearch('?kiosk=maaske')).toBeNull();
    expect(kioskFromSearch('')).toBeNull();
  });

  it('adressen vinder og huskes; en bar adresse bruger det huskede; ?kiosk=0 glemmer det', () => {
    const s = memStore();
    expect(kioskRequested('', s)).toBe(false);
    expect(kioskRequested('?kiosk=1', s)).toBe(true);
    expect(s.m.get(KIOSK_KEY)).toBe('1');
    expect(kioskRequested('', s)).toBe(true);
    expect(kioskRequested('?kiosk=0', s)).toBe(false);
    expect(s.m.has(KIOSK_KEY)).toBe(false);
    expect(kioskRequested('', s)).toBe(false);
  });

  it('lagring der kaster: adressen gælder, intet crasher', () => {
    expect(kioskRequested('?kiosk=1', throwing)).toBe(true);
    expect(kioskRequested('', throwing)).toBe(false);
    expect(kioskRequested('?kiosk=0', throwing)).toBe(false);
    expect(kioskRequested('', null)).toBe(false);
  });

  it('kiosk gælder kun for rollen panel', () => {
    expect(kioskActive('panel', true)).toBe(true);
    expect(kioskActive('panel', false)).toBe(false);
    for (const r of ['viewer', 'operator', 'engineer', 'admin', undefined]) expect(kioskActive(r, true)).toBe(false);
  });
});

describe('kiosk: ingen kontekstmenu og ingen markering', () => {
  it('blokerer kontekstmenu og markering uden for felter, men ikke i indtastningsfelter (setpunkter)', () => {
    document.body.innerHTML = '<div id="d">tekst</div><input id="i" /><textarea id="t"></textarea>';
    const off = enableKiosk(document);
    expect(document.body.classList.contains(KIOSK_BODY_CLASS)).toBe(true);
    const fire = (el: Element, type: string): boolean => !el.dispatchEvent(new Event(type, { bubbles: true, cancelable: true }));   // true = forhindret
    expect(fire(document.getElementById('d')!, 'contextmenu')).toBe(true);
    expect(fire(document.getElementById('d')!, 'selectstart')).toBe(true);
    expect(fire(document.getElementById('i')!, 'contextmenu')).toBe(false);
    expect(fire(document.getElementById('i')!, 'selectstart')).toBe(false);
    expect(fire(document.getElementById('t')!, 'selectstart')).toBe(false);
    off();
    expect(document.body.classList.contains(KIOSK_BODY_CLASS)).toBe(false);
    expect(fire(document.getElementById('d')!, 'contextmenu')).toBe(false);   // ryddet op
  });
});

describe('kiosk: hold skærmen vågen (Wake Lock, fail-soft)', () => {
  afterEach(() => vi.restoreAllMocks());
  const flush = () => new Promise((r) => setTimeout(r, 0));

  it('uden Wake Lock API sker der intet', () => {
    const k = keepAwake({}, document);
    expect(k.supported).toBe(false);
    expect(() => k.stop()).not.toThrow();
  });

  it('tager låsen og frigiver den ved stop', async () => {
    const release = vi.fn(async () => {});
    const request = vi.fn(async () => ({ release }));
    const k = keepAwake({ wakeLock: { request } }, document);
    await flush();
    expect(request).toHaveBeenCalledWith('screen');
    k.stop();
    await flush();
    expect(release).toHaveBeenCalledTimes(1);
  });

  it('afvist (batterisparer): ingen undtagelse, kun en advarsel — og et nyt forsøg, når fanen vises igen', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const request = vi.fn().mockRejectedValueOnce(new Error('NotAllowedError')).mockResolvedValue({ release: async () => {} });
    const k = keepAwake({ wakeLock: { request } }, document);
    await flush();
    expect(warn).toHaveBeenCalledTimes(1);
    document.dispatchEvent(new Event('visibilitychange'));
    await flush();
    expect(request).toHaveBeenCalledTimes(2);
    k.stop();
  });

  it('stop før låsen er givet: den frigives med det samme', async () => {
    const release = vi.fn(async () => {});
    let resolve!: (v: { release: typeof release }) => void;
    const request = vi.fn(() => new Promise<{ release: typeof release }>((r) => { resolve = r; }));
    const k = keepAwake({ wakeLock: { request } }, document);
    k.stop();
    resolve({ release });
    await flush();
    expect(release).toHaveBeenCalledTimes(1);
  });
});
