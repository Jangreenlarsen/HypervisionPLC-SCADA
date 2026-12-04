import { describe, expect, it } from 'vitest';
import type { PlcSummary } from './api';
import { lockChip, lockedPlcs, plcLockText, remoteBlock } from './remoteLock';

const plc = (name: string, remote?: PlcSummary['remote']): PlcSummary => ({ name, state: 'ok', message: '', sse: null, remote });
const free = { locked: false, sources: [], text: '' };
const manual = { locked: true, sources: ['manual'], text: "Fjernbetjening af PLC'en er spærret af tek: vedligehold" };
const local = { locked: true, sources: ['local'], text: "PLC'en er i lokal betjening — fjernbetjening er spærret (signal: Lokal)" };

describe('lockChip', () => {
  it('viser intet, når intet er spærret — eller serveren ikke kender spærringen', () => {
    expect(lockChip({ a: plc('A', free), b: plc('B', free) })).toBeNull();
    expect(lockChip({ a: plc('A') })).toBeNull();
    expect(lockChip(null)).toBeNull();
    expect(lockChip({})).toBeNull();
  });
  it('har tekst (ikke kun farve) og forklaringen pr. PLC i title', () => {
    const c = lockChip({ a: plc('Vandværk', manual) })!;
    expect(c.label).toBe('Fjern spærret');
    expect(c.title).toContain("Vandværk: Fjernbetjening af PLC'en er spærret af tek: vedligehold");
  });
  it('en enkelt PLC i lokal betjening hedder det, ellers antallet', () => {
    expect(lockChip({ a: plc('A', local) })!.label).toBe('Lokal betjening');
    expect(lockChip({ a: plc('A', local), b: plc('B', free), c: plc('C', free) })!.label).toBe('Fjern spærret · 1/3');
    expect(lockChip({ a: plc('A', manual), b: plc('B', local) })!.label).toBe('Fjern spærret · lokal');
  });
});

describe('remoteBlock', () => {
  const tags = { Pumpe: { plc: 'a' }, Ventil: { plc: 'b' }, Ukendt: { plc: '' } };
  const plcs = { a: plc('A', manual), b: plc('B', free) };
  it('spærrer betjening af tags på en spærret PLC med forklaringen', () => {
    expect(remoteBlock(plcs, tags, ['Pumpe'])).toBe(`Betjening er spærret: ${manual.text}`);
  });
  it('ikke spærret: tom — også for en anden PLC, ukendt tag og manglende liste', () => {
    expect(remoteBlock(plcs, tags, ['Ventil'])).toBe('');
    expect(remoteBlock(plcs, tags, ['Ukendt', 'Findes_ikke', undefined, null])).toBe('');
    expect(remoteBlock(plcs, tags, [])).toBe('');
    expect(remoteBlock(null, tags, ['Pumpe'])).toBe('');
  });
  it('et symbol, der skriver til flere PLC\'er, spærres, hvis blot én er spærret', () => {
    expect(remoteBlock(plcs, tags, ['Ventil', 'Pumpe'])).not.toBe('');
  });
});

describe('plcLockText og lockedPlcs', () => {
  it('giver teksten kun for en spærret PLC', () => {
    expect(plcLockText({ a: plc('A', manual) }, 'a')).toBe(manual.text);
    expect(plcLockText({ a: plc('A', free) }, 'a')).toBe('');
    expect(plcLockText({ a: plc('A', { locked: true, sources: ['all'], text: '' }) }, 'a')).toBe('Fjernbetjening er spærret');
    expect(plcLockText({}, 'a')).toBe('');
    expect(lockedPlcs({ a: plc('A', manual), b: plc('B', free) })).toEqual(['a']);
  });
});
