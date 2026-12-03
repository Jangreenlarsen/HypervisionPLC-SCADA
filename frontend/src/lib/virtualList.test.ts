import { describe, expect, it } from 'vitest';
import { virtualWindow } from './virtualList';

describe('virtualWindow', () => {
  it('øverst: de første synlige rækker plus overscan, resten som afstand i bunden', () => {
    const w = virtualWindow(3000, 0, 800, 40, 5);
    expect(w).toEqual({ start: 0, end: 25, padTop: 0, padBottom: (3000 - 25) * 40 });
  });

  it('midt i listen: vinduet følger scroll, og afstandene sammen med rækkerne giver hele listens højde', () => {
    const w = virtualWindow(3000, 40_000, 800, 40, 5);
    expect(w.start).toBe(995);
    expect(w.end).toBe(1025);
    expect(w.padTop + (w.end - w.start) * 40 + w.padBottom).toBe(3000 * 40);
  });

  it('listen starter nede på siden (formularer over den): negativ offset giver kun få rækker, ikke et tomt vindue', () => {
    const w = virtualWindow(3000, -500, 800, 40, 5);
    expect(w.start).toBe(0);
    expect(w.end).toBeGreaterThan(0);
    expect(w.end).toBeLessThan(40);
  });

  it('forbi enden og tomme lister går ikke ud over grænserne', () => {
    expect(virtualWindow(100, 1_000_000, 800, 40, 5)).toEqual({ start: 100, end: 100, padTop: 4000, padBottom: 0 });
    expect(virtualWindow(0, 0, 800, 40)).toEqual({ start: 0, end: 0, padTop: 0, padBottom: 0 });
    expect(virtualWindow(10, 0, 800, 0)).toEqual({ start: 0, end: 0, padTop: 0, padBottom: 0 });
  });
});
