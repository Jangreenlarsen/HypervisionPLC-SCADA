import { describe, expect, it } from 'vitest';
import { blockLabel, clampDrag, flowElementsOf, fmt, normalize, num, num2, poolLabel, poolRef, pseudoOf, triText, writeText, yLimit } from './guideLogic';
import type { SymbolConfig } from '../symbolConfig';

describe('tal fra tekstbokse', () => {
  it('num: komma og punktum, ellers reserveværdien', () => {
    expect(num('3,5', 0)).toBe(3.5);
    expect(num('12', 0)).toBe(12);
    expect(num('', 7)).toBe(7);
    expect(num('abc', 7)).toBe(7);
    expect(num('0', 7)).toBe(0);          // 0 er en gyldig værdi, ikke "tom"
  });

  it('num2 og yLimit: tomt eller ugyldigt giver null, 0 bevares', () => {
    expect(num2('2,5')).toBe(2.5);
    expect(num2('  ')).toBeNull();
    expect(num2('x')).toBeNull();
    expect(num2('0')).toBe(0);
    expect(yLimit('-10,5')).toBe(-10.5);
    expect(yLimit('')).toBeNull();
    expect(yLimit('0')).toBe(0);
  });
});

describe('tekster til visning', () => {
  it('fmt og triText', () => {
    expect(fmt(undefined)).toBe('—');
    expect(fmt(null)).toBe('—');
    expect(fmt(true)).toBe('Til');
    expect(fmt(false)).toBe('Fra');
    expect(fmt(0)).toBe('0');
    expect(triText(true)).toBe('Til');
    expect(triText(false)).toBe('Fra');
    expect(triText(null)).toBe('ukendt');
  });

  it('writeText nævner pulser', () => {
    expect(writeText({ tag: 'P1', value: 1 })).toBe('P1 := 1');
    expect(writeText({ tag: 'P1', value: true, kind: 'pulse' })).toBe('P1 := Til (puls)');
  });

  it('blokkenes navne og referencer', () => {
    expect(blockLabel({ id: 'L1', name: '', op: 'and', invert: false, inputs: [] })).toBe('L1');
    expect(blockLabel({ id: 'L1', name: 'Kører', op: 'and', invert: false, inputs: [] })).toBe('L1 – Kører');
    const p = { symbol: 'Pumpe', element: 'pump1', id: 'L2', name: 'Klar' };
    expect(poolLabel(p)).toBe('Pumpe · L2 – Klar');
    expect(poolRef(p)).toBe('@pump1:L2');
    expect(pseudoOf('tegning', '@pump1:L2')).toBe('sym:tegning:pump1:logic:L2');
  });
});

describe('normalize', () => {
  it('udfylder det, serveren kan have udeladt', () => {
    const c = normalize({ type: 'pumpe', op: 'view' } as unknown as SymbolConfig);
    expect(c.signals).toEqual([]);
    expect(c.anims).toEqual([]);
    expect(c.logic).toEqual([]);
    expect(c.click).toBe('dialog');
    expect(c.fault).toBe('');
    expect(c.lock.positions).toBeDefined();
  });

  it('rydder en animation og en blok op', () => {
    const c = normalize({
      type: 'pumpe', op: 'view',
      signals: [{ id: 'S1', tag: 'a' }],
      anims: [{ part: 'all', type: 'fill', src: undefined, params: undefined }],
      logic: [{ id: 'L1', inputs: [{ src: 't' }] }],
    } as unknown as SymbolConfig);
    expect(c.signals[0]).toMatchObject({ id: 'S1', tag: 'a', fb: '', write: 'set', ms: 500, rest: null });
    expect(c.anims[0]).toMatchObject({ src: '', only: null, when: false, by_value: false, pos_values: null, params: {} });
    expect(c.logic[0]).toMatchObject({ id: 'L1', name: '', op: 'and', invert: false });
    expect(c.logic[0].inputs[0]).toEqual({ src: 't', neg: false, cmp: '', value: null });
  });

  it('en blafrer-animation får altid en palette', () => {
    const c = normalize({ type: 'x', op: 'view', anims: [{ part: 'all', type: 'flicker', src: 't', params: {} }] } as unknown as SymbolConfig);
    expect(Array.isArray(c.anims[0].params.palette)).toBe(true);
    expect(c.anims[0].params.palette.length).toBeGreaterThan(0);
  });
});

describe('flowElementsOf', () => {
  const svg = '<svg xmlns="http://www.w3.org/2000/svg">'
    + '<g id="tank1" data-hv-type="tank" data-hv-name="Tank"></g>'
    + '<path id="r1" data-hv-pipe="1" data-hv-name="Rør A"/>'
    + '<g id="mig" data-hv-type="pumpe"></g>'
    + '<rect id="r2"/></svg>';

  it('finder symboler og rør, sorteret, men ikke symbolet selv', () => {
    const r = flowElementsOf(svg, 'mig');
    expect(r.map((x) => x.id)).toEqual(['r1', 'tank1']);
    expect(r[0].label).toBe('Rør A (rør)');
  });

  it('tom eller ugyldig SVG giver en tom liste', () => {
    expect(flowElementsOf('', 'x')).toEqual([]);
    expect(flowElementsOf('<svg', 'x')).toEqual([]);
  });
});

describe('clampDrag', () => {
  it('holder overskriften på skærmen', () => {
    expect(clampDrag(10, 10, 1000, 800)).toEqual({ dx: 10, dy: 10 });
    expect(clampDrag(-5000, -5000, 1000, 800)).toEqual({ dx: -920, dy: -40 });
    expect(clampDrag(5000, 5000, 1000, 800)).toEqual({ dx: 920, dy: 740 });
  });
});
