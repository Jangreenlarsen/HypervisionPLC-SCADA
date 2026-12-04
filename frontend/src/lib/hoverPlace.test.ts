import { describe, expect, it } from 'vitest';
import { placeBox, type Rect } from './hoverPlace';

const view = { width: 1000, height: 700 };
const box = { width: 300, height: 200 };
const overlaps = (a: Rect, p: { left: number; top: number }, b: { width: number; height: number }): boolean =>
  p.left < a.left + a.width && p.left + b.width > a.left && p.top < a.top + a.height && p.top + b.height > a.top;

describe('placeBox', () => {
  it('foretrækker højre side af symbolet', () => {
    const a = { left: 100, top: 300, width: 80, height: 60 };
    const p = placeBox(a, box, view);
    expect(p.side).toBe('right');
    expect(p.left).toBe(100 + 80 + 12);
    expect(overlaps(a, p, box)).toBe(false);
  });
  it('går til venstre, når der ikke er plads til højre', () => {
    const a = { left: 800, top: 300, width: 150, height: 60 };
    const p = placeBox(a, box, view);
    expect(p.side).toBe('left');
    expect(p.left + box.width).toBeLessThanOrEqual(a.left - 12);
  });
  it('under, så over, når siderne ikke passer (bredt symbol)', () => {
    const wide = { left: 20, top: 100, width: 960, height: 80 };
    expect(placeBox(wide, box, view).side).toBe('below');
    const low = { left: 20, top: 560, width: 960, height: 80 };
    expect(placeBox(low, box, view).side).toBe('above');
  });
  it('holdes inden for vinduet (klemmes ved top og bund) uden at komme ind over symbolet', () => {
    for (const top of [0, 5, 650, 695]) {
      const a = { left: 100, top, width: 50, height: 40 };
      const p = placeBox(a, box, view);
      expect(p.top).toBeGreaterThanOrEqual(8);
      expect(p.top + box.height).toBeLessThanOrEqual(view.height - 8);
      expect(overlaps(a, p, box)).toBe(false);
    }
  });
  it('smalt vindue (500 px): boksen lægges over/under og holdes i bredden', () => {
    const narrow = { width: 500, height: 800 };
    const a = { left: 150, top: 300, width: 200, height: 100 };
    const p = placeBox(a, box, narrow);
    expect(['below', 'above']).toContain(p.side);
    expect(p.left).toBeGreaterThanOrEqual(8);
    expect(p.left + box.width).toBeLessThanOrEqual(narrow.width - 8);
    expect(overlaps(a, p, box)).toBe(false);
  });
  it('et symbol der fylder næsten hele vinduet: boksen krympes i stedet for at dække det', () => {
    const a = { left: 10, top: 10, width: 980, height: 680 };
    const p = placeBox(a, box, view);
    expect(overlaps(a, p, { width: p.maxWidth, height: p.maxHeight })).toBe(false);
  });
  it('placeres ud fra den målte højde: en høj boks (alle linjer) flyttes op, så den nederste linje er synlig, og begrænses ikke', () => {
    const tall = { width: 360, height: 380 };   // fx symbol + status + 6 tags + PLC + betjeningslinjen
    for (const top of [0, 300, 500, 690]) {
      const a = { left: 100, top, width: 60, height: 40 };
      const p = placeBox(a, tall, view);
      expect(p.top).toBeGreaterThanOrEqual(8);
      expect(p.top + tall.height).toBeLessThanOrEqual(view.height - 8);   // nederste kant inden for vinduet
      expect(p.maxHeight).toBeGreaterThanOrEqual(tall.height);            // ingen afskæring
      expect(p.maxWidth).toBeGreaterThanOrEqual(tall.width);
    }
  });
  it('er boksen højere end vinduet, begrænses højden til vinduet (aldrig større end det)', () => {
    const p = placeBox({ left: 100, top: 100, width: 60, height: 40 }, { width: 360, height: 900 }, view);
    expect(p.maxHeight).toBe(view.height - 16);
    expect(p.top).toBe(8);
  });
});
