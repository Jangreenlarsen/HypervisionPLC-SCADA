import { describe, expect, it } from 'vitest';
import { checkLines, confirmBody, needsAck, type NetChecks } from './netChecks';

const good: NetChecks = { ok: true, problems: [], gateway: '10.1.1.1', gateway_source: 'request', in_subnet: 'ok', arp: 'ok',
  plcs: [{ endpoint: '10.1.1.34:80', ok: true, names: ['Varme'] }] };
const bad: NetChecks = { ...good, ok: false, arp: 'fail', problems: ['x'], plcs: [{ endpoint: '10.2.2.2:80', ok: false, names: [] }] };

describe('netChecks', () => {
  it('en grøn kontrol kræver intet aktivt valg og sender ingen krop', () => {
    expect(needsAck(good)).toBe(false);
    expect(confirmBody(good, false)).toBeUndefined();
    expect(confirmBody(good, true)).toBeUndefined();
  });
  it('en rød kontrol kræver et aktivt valg før override sendes', () => {
    expect(needsAck(bad)).toBe(true);
    expect(confirmBody(bad, false)).toBeUndefined();
    expect(confirmBody(bad, true)).toEqual({ override: true });
  });
  it('uden kontrol (ældre hjælper) kræves intet', () => {
    expect(needsAck(null)).toBe(false);
    expect(needsAck(undefined)).toBe(false);
  });
  it('linjerne viser både det, der er i orden, og det, der fejlede', () => {
    expect(checkLines(good).map((l) => l.ok)).toEqual([true, true, true]);
    const lines = checkLines(bad);
    expect(lines.find((l) => l.text.includes('ARP'))?.ok).toBe(false);
    expect(lines.find((l) => l.text.includes('10.2.2.2:80'))?.text).toBe('10.2.2.2:80 kan IKKE nås');
    expect(checkLines(good)[2].text).toBe('Varme (10.1.1.34:80) kan nås');
  });
  it("PLC'er, der ikke kunne kontrolleres, meldes med antal og navn", () => {
    const l = checkLines({ ...good, unchecked: ['Varme', 'Vand'] });
    expect(l[l.length - 1]).toEqual({ ok: null, text: "2 PLC'er kunne ikke kontrolleres (Varme, Vand) — tjek forbindelsen selv" });
    expect(checkLines({ ...good, unchecked: ['Varme'] }).pop()?.text).toContain('1 PLC kunne ikke');
    expect(needsAck({ ...good, unchecked: ['Varme'] })).toBe(false);      // en manglende kontrol er ikke en fejl
  });
  it('uden gateway og uden PLC\'er er linjerne neutrale (ok=null)', () => {
    const l = checkLines({ ...good, gateway: '', gateway_source: 'none', in_subnet: 'skipped', arp: 'skipped', plcs: [] });
    expect(l.map((x) => x.ok)).toEqual([null, null]);
  });
});
