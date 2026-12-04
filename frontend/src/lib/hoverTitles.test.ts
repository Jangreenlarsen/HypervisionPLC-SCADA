import { describe, expect, it } from 'vitest';
import { TitleHider } from './hoverTitles';

describe('TitleHider', () => {
  const NS = 'http://www.w3.org/2000/svg';
  it('flytter <title> på elementet og dets forfædre ud og sætter dem tilbage som første barn', () => {
    const root = document.createElementNS(NS, 'svg');
    const g = document.createElementNS(NS, 'g');
    const r = document.createElementNS(NS, 'rect');
    const t1 = document.createElementNS(NS, 'title');
    const t2 = document.createElementNS(NS, 'title');
    const rootTitle = document.createElementNS(NS, 'title');
    g.append(t1, r);
    r.append(t2);
    root.append(rootTitle, g);
    const h = new TitleHider();
    h.hide(r, root);
    expect(g.querySelector('title')).toBeNull();
    expect(r.querySelector('title')).toBeNull();
    expect(root.contains(rootTitle)).toBe(true);   // roden røres ikke
    h.restore();
    expect(g.firstChild).toBe(t1);
    expect(r.firstChild).toBe(t2);
    h.restore();   // gentaget restore er uskadeligt
    expect(g.querySelectorAll('title').length).toBe(2);   // t1 og t2, ikke en kopi
  });
});
