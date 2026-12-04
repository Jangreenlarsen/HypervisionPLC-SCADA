import { describe, expect, it } from 'vitest';
import type { LiveValue } from './api';
import { AUTO_BLOCK, MODE_UNKNOWN_BLOCK, modeBlock, modeOf, otherMode, sparkPath, sparkTags, switchLabel } from './faceplate';
import { modeChoices } from './symbolConfig';
import { needsPinMode, type SymbolView } from './symbolUi';

const live = (value: unknown, quality: LiveValue['quality'] = 'good'): LiveValue => ({ value, quality, ts: 1, error: null });
const sym = (o: Partial<SymbolView> = {}): SymbolView => ({
  op: 'positions', labels: ['Fra', 'Til'], display: 'remote', confirm: true, lock_positions: [false, false], lock_leave: false, has_pin: false, fault: '',
  mode: { signal: 'AUTO', tag: 'Auto_fb', auto_high: true }, ...o,
});

describe('modeOf — driftsart ud fra den aflæste værdi', () => {
  it('1 er auto, 0 er manuel (standard); true/false som tal', () => {
    expect(modeOf(sym(), live(true))).toBe('auto');
    expect(modeOf(sym(), live(1))).toBe('auto');
    expect(modeOf(sym(), live(false))).toBe('manual');
    expect(modeOf(sym(), live(0))).toBe('manual');          // 0 er en gyldig værdi, ikke "mangler"
  });
  it('auto_high = false vender betydningen', () => {
    const s = sym({ mode: { signal: 'AUTO', tag: 'M', auto_high: false } });
    expect(modeOf(s, live(1))).toBe('manual');
    expect(modeOf(s, live(0))).toBe('auto');
  });
  it('ingen frisk værdi (mangler, dårlig kvalitet, null) er ukendt — aldrig manuel', () => {
    expect(modeOf(sym(), undefined)).toBe('unknown');
    expect(modeOf(sym(), live(true, 'comm_error'))).toBe('unknown');
    expect(modeOf(sym(), live(null))).toBe('unknown');
  });
  it('symbol uden driftsart: null', () => {
    expect(modeOf(sym({ mode: undefined }), live(true))).toBeNull();
  });
});

describe('modeBlock — positioner er manuel betjening', () => {
  it('auto spærrer positioner med forklaringen; manuel gør ikke', () => {
    expect(modeBlock(sym(), 'auto')).toBe(AUTO_BLOCK);
    expect(AUTO_BLOCK).toBe('Udstyret kører i auto — skift til manuel først');
    expect(modeBlock(sym(), 'manual')).toBe('');
  });
  it('ukendt driftsart spærrer også (kan ikke kontrolleres)', () => {
    expect(modeBlock(sym(), 'unknown')).toBe(MODE_UNKNOWN_BLOCK);
  });
  it('symboler uden driftsart, og setpunkt/trykknap, påvirkes ikke', () => {
    expect(modeBlock(sym({ mode: undefined }), 'auto')).toBe('');
    expect(modeBlock(sym({ op: 'entry' }), 'auto')).toBe('');
    expect(modeBlock(sym({ op: 'pulse' }), 'auto')).toBe('');
    expect(modeBlock(sym(), null)).toBe('');
  });
  it('skift af driftsart har sin egen tekst og modsatte mål', () => {
    expect(otherMode('auto')).toBe('manual');
    expect(otherMode('manual')).toBe('auto');
    expect(switchLabel('manual')).toBe('Skift til manuel');
  });
});

describe('sparkTags', () => {
  it('tilbagemeldinger først, så kommandoer; ingen interne værdier eller dubletter; højst 3', () => {
    const s = sym({ signal_tags: [
      { signal: 'S1', label: 'S1', role: 'cmd', tag: 'Kmd' }, { signal: 'S1', label: 'S1', role: 'fb', tag: 'Fb' },
      { signal: '', label: '', role: 'fault', tag: 'Fejl' }, { signal: 'S2', label: 'S2', role: 'cmd', tag: 'sym:d:e:pos' },
      { signal: 'S3', label: 'S3', role: 'fb', tag: 'Fb' }, { signal: 'S4', label: 'S4', role: 'cmd', tag: 'Kmd2' },
    ] });
    expect(sparkTags(s)).toEqual(['Fb', 'Kmd', 'Kmd2']);
    expect(sparkTags(s, 5)).toEqual(['Fb', 'Kmd', 'Kmd2', 'Fejl']);
    expect(sparkTags(sym({ signal_tags: undefined }))).toEqual([]);
  });
});

describe('sparkPath', () => {
  it('skalerer til boksen: første punkt til venstre, højeste værdi øverst', () => {
    const d = sparkPath([[0, 0], [50, 10], [100, 5]], 0, 100, 100, 20)!;
    expect(d.startsWith('M0.0 18.0')).toBe(true);
    expect(d).toContain('L50.0 2.0');
  });
  it('huller (null) afbryder linjen; for få punkter giver null', () => {
    expect(sparkPath([[0, 1], [10, null], [20, 3], [30, 4]], 0, 30, 30, 10)).toMatch(/^M.*M/);
    expect(sparkPath([[0, 1]], 0, 30, 30, 10)).toBeNull();
    expect(sparkPath([[0, null], [10, null]], 0, 30, 30, 10)).toBeNull();
  });
  it('en konstant værdi (også 0) tegnes midt i boksen', () => {
    expect(sparkPath([[0, 0], [10, 0]], 0, 10, 10, 20)).toBe('M0.0 10.0L10.0 10.0');
  });
});

describe('modeChoices (guiden)', () => {
  it('kun signaler uden for kontaktplanerne kan være driftsart', () => {
    const cfg = { signals: [{ id: 'S1' }, { id: 'AUTO' }] as never, planes: [{ signal: 'S1', values: [0, 1] }] };
    expect(modeChoices(cfg).map((s) => s.id)).toEqual(['AUTO']);
  });
});

describe('needsPinMode — samme regel som serveren', () => {
  it('kun med "kode for at forlade" og en låst VIST position', () => {
    expect(needsPinMode(sym({ lock_leave: true, lock_positions: [true, false] }), 0)).toBe(true);
    expect(needsPinMode(sym({ lock_leave: true, lock_positions: [true, false] }), 1)).toBe(false);
    expect(needsPinMode(sym({ lock_leave: true, lock_positions: [true, false] }), null)).toBe(true);    // ukendt position: fail-closed
    expect(needsPinMode(sym({ lock_leave: true, lock_positions: [false, false] }), null)).toBe(false);   // intet er låst
    expect(needsPinMode(sym({ lock_leave: false, lock_positions: [true, false] }), 0)).toBe(false);
  });
});
