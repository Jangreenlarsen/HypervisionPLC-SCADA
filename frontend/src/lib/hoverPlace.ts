// NY-14: placering af hover-boksen ved siden af et symbol. Ren geometri (viewport-pixels).
// Reglen: boksen ligger ved siden af symbolets kasse (højre, ellers venstre, under, over) og dækker aldrig symbolet; den holdes inden for vinduet.
export interface Rect { left: number; top: number; width: number; height: number }
export interface Placement { left: number; top: number; side: 'right' | 'left' | 'below' | 'above'; maxWidth: number; maxHeight: number }

const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(v, Math.max(lo, hi)));

/**
 * `anchor` = symbolets kasse, `box` = boksens mål, `view` = vinduets mål. `gap` = afstand til symbolet, `margin` = afstand til vinduets kant.
 * En side "passer", når boksen kan ligge helt uden for symbolet på den side; kun den anden akse flyttes (klemmes) for at holde den i vinduet,
 * så den aldrig kan ende oven på symbolet. Passer ingen side (symbolet fylder næsten hele vinduet), vælges den side med mest plads, og
 * boksen får en mindre maksimumbredde/-højde i stedet for at dække symbolet.
 */
export function placeBox(anchor: Rect, box: { width: number; height: number }, view: { width: number; height: number }, gap = 12, margin = 8): Placement {
  const free = {
    right: view.width - margin - (anchor.left + anchor.width + gap),
    left: anchor.left - gap - margin,
    below: view.height - margin - (anchor.top + anchor.height + gap),
    above: anchor.top - gap - margin,
  };
  const maxH = Math.max(0, view.height - 2 * margin);
  const maxW = Math.max(0, view.width - 2 * margin);
  const order = ['right', 'left', 'below', 'above'] as const;
  const fits = (s: (typeof order)[number]): boolean =>
    (s === 'right' || s === 'left') ? free[s] >= box.width && box.height <= maxH : free[s] >= box.height && box.width <= maxW;
  const side = order.find(fits) ?? order.reduce((best, s) => (free[s] > free[best] ? s : best), order[0]);
  const w = side === 'right' || side === 'left' ? Math.min(box.width, Math.max(0, free[side])) : Math.min(box.width, maxW);
  const h = side === 'below' || side === 'above' ? Math.min(box.height, Math.max(0, free[side])) : Math.min(box.height, maxH);
  let left: number;
  let top: number;
  if (side === 'right' || side === 'left') {
    left = side === 'right' ? anchor.left + anchor.width + gap : anchor.left - gap - w;
    top = clamp(anchor.top + anchor.height / 2 - h / 2, margin, view.height - margin - h);
  } else {
    top = side === 'below' ? anchor.top + anchor.height + gap : anchor.top - gap - h;
    left = clamp(anchor.left + anchor.width / 2 - w / 2, margin, view.width - margin - w);
  }
  return { left, top, side, maxWidth: w, maxHeight: h };
}
