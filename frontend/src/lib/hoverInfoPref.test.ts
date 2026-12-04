import { describe, expect, it } from 'vitest';
import { HOVER_KEY, hoverDefault, hoverEnabled, hoverPointerAllowed, setHoverEnabled } from './hoverInfoPref';

function memStore(): Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> & { data: Record<string, string> } {
  const data: Record<string, string> = {};
  return { data, getItem: (k) => data[k] ?? null, setItem: (k, v) => { data[k] = v; }, removeItem: (k) => { delete data[k]; } };
}
const throwing = {
  getItem: () => { throw new Error('SecurityError'); },
  setItem: () => { throw new Error('QuotaExceeded'); },
  removeItem: () => { throw new Error('SecurityError'); },
};

describe('hover-info: standard pr. rolle', () => {
  it('til for tekniker og admin, fra for operatør, viewer og ukendt', () => {
    expect(hoverDefault('engineer')).toBe(true);
    expect(hoverDefault('admin')).toBe(true);
    expect(hoverDefault('operator')).toBe(false);
    expect(hoverDefault('viewer')).toBe(false);
    expect(hoverDefault(undefined)).toBe(false);
  });
  it('uden gemt valg gælder rollens standard', () => {
    const st = memStore();
    expect(hoverEnabled('jan', 'engineer', st)).toBe(true);
    expect(hoverEnabled('jan', 'operator', st)).toBe(false);
  });
  it('driftpanelet har den aldrig — heller ikke med et gemt "til"', () => {
    const st = memStore();
    st.data[HOVER_KEY + 'panel1'] = '1';
    expect(hoverEnabled('panel1', 'panel', st)).toBe(false);
  });
});

describe('hover-info: gem og læs', () => {
  it('et gemt valg vinder over standarden, i begge retninger, og er pr. bruger', () => {
    const st = memStore();
    expect(setHoverEnabled('ole', true, st)).toBe(true);
    expect(setHoverEnabled('jan', false, st)).toBe(true);
    expect(hoverEnabled('ole', 'operator', st)).toBe(true);
    expect(hoverEnabled('jan', 'admin', st)).toBe(false);
    expect(hoverEnabled('kim', 'admin', st)).toBe(true);
    expect(Object.keys(st.data).sort()).toEqual([HOVER_KEY + 'jan', HOVER_KEY + 'ole']);
  });
  it('en ukendt gemt værdi ignoreres', () => {
    const st = memStore();
    st.data[HOVER_KEY + 'jan'] = 'måske';
    expect(hoverEnabled('jan', 'admin', st)).toBe(true);
  });
  it('localStorage der kaster: læsning giver standarden, gem melder fejl (ingen undtagelse)', () => {
    expect(hoverEnabled('jan', 'admin', throwing)).toBe(true);
    expect(hoverEnabled('jan', 'viewer', throwing)).toBe(false);
    expect(setHoverEnabled('jan', true, throwing)).toBe(false);
  });
  it('ingen lagring eller intet brugernavn: gem melder fejl, læsning giver standarden', () => {
    expect(setHoverEnabled('jan', true, null)).toBe(false);
    expect(setHoverEnabled('', true, memStore())).toBe(false);
    expect(hoverEnabled('', 'admin', memStore())).toBe(true);
    expect(hoverEnabled('jan', 'admin', null)).toBe(true);
  });
});

describe('hover-info: touch', () => {
  it('touch ignoreres; mus og pen gør ikke', () => {
    expect(hoverPointerAllowed('touch')).toBe(false);
    expect(hoverPointerAllowed('mouse')).toBe(true);
    expect(hoverPointerAllowed('pen')).toBe(true);
  });
});
