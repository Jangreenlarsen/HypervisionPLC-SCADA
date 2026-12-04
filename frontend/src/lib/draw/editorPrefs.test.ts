import { afterEach, describe, expect, it, vi } from 'vitest';
import { GUIDE_STEPS, loadGuides, loadNames, saveGuides, saveNames } from './editorPrefs';

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('loadGuides', () => {
  it('giver standardværdierne uden gemte valg', () => {
    expect(loadGuides()).toEqual({ grid: false, snapGrid: false, snapObjects: false, keepRatio: false, step: 10, showGuides: true, snapGuides: true, snapPipes: true });
  });

  it('husker det gemte og falder tilbage ved ukendt gitterafstand', () => {
    saveGuides({ grid: true, snapGrid: true, snapObjects: false, keepRatio: true, step: 25, showGuides: false, snapGuides: false, snapPipes: false });
    expect(loadGuides()).toMatchObject({ grid: true, snapGrid: true, keepRatio: true, step: 25, showGuides: false, snapGuides: false, snapPipes: false });
    localStorage.setItem('draw.guides', JSON.stringify({ step: 7 }));
    expect(GUIDE_STEPS.includes(7)).toBe(false);
    expect(loadGuides().step).toBe(10);
  });

  it('ødelagt JSON giver standardværdierne', () => {
    localStorage.setItem('draw.guides', '{ikke json');
    expect(loadGuides().step).toBe(10);
    expect(loadGuides().showGuides).toBe(true);
  });

  it('en blokeret localStorage vælter ikke gem', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blokeret'); });
    expect(() => saveGuides(loadGuides())).not.toThrow();
    expect(() => saveNames(loadNames())).not.toThrow();
  });
});

describe('loadNames', () => {
  it('standard er alt slået fra, og valget huskes', () => {
    expect(loadNames()).toEqual({ symbols: false, pipes: false, tags: false });
    saveNames({ symbols: true, pipes: false, tags: true });
    expect(loadNames()).toEqual({ symbols: true, pipes: false, tags: true });
  });

  it('ødelagt JSON giver standardværdierne', () => {
    localStorage.setItem('draw.names', 'x');
    expect(loadNames()).toEqual({ symbols: false, pipes: false, tags: false });
  });
});
