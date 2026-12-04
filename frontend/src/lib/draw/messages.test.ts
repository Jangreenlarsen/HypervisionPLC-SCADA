import { describe, expect, it } from 'vitest';
import { MAX_MESSAGES, addMessage, entries, reportExtras, shortList, visibleMessages, type Msg } from './messages';
import type { Report } from './editorTypes';

const msg = (id: number, drawing: string | null): Msg => ({ id, at: id, text: `m${id}`, extra: [], warn: false, drawing });

describe('shortList', () => {
  it('viser højst 8 og tæller resten', () => {
    expect(shortList(['a', 'b'])).toBe('a, b');
    expect(shortList(Array.from({ length: 10 }, (_, i) => `x${i}`))).toBe('x0, x1, x2, x3, x4, x5, x6, x7 +2 flere');
  });
});

describe('reportExtras', () => {
  const rep = (over: Partial<Report>): Report => ({ removed_elements: {}, removed_attributes: {}, element_count: 3, ...over });

  it('intet at sige uden rapport eller uden renset indhold', () => {
    expect(reportExtras(null)).toEqual([]);
    expect(reportExtras(rep({}))).toEqual([]);
  });

  it('nævner renset indhold og bindinger uden element', () => {
    const extra = reportExtras(rep({ removed_elements: { script: 2 }, removed_attributes: { onclick: 1 }, orphaned_bindings: ['a', 'b'] }));
    expect(extra).toEqual(['Renset ved gem: script ×2 onclick ×1', 'Bindinger uden element nu: a, b']);
    expect(entries({ x: 1, y: 3 })).toBe('x ×1, y ×3');
  });
});

describe('meddelelseslisten', () => {
  it('nyeste først, og højst MAX_MESSAGES beholdes', () => {
    let list: Msg[] = [];
    for (let i = 0; i < MAX_MESSAGES + 5; i++) list = addMessage(list, msg(i, null));
    expect(list).toHaveLength(MAX_MESSAGES);
    expect(list[0].id).toBe(MAX_MESSAGES + 4);
  });

  it('filtrerer på den åbne tegning, medmindre alle ønskes', () => {
    const list = [msg(1, 'a'), msg(2, 'b'), msg(3, null)];
    expect(visibleMessages(list, false, 'a').map((m) => m.id)).toEqual([1, 3]);
    expect(visibleMessages(list, false, null).map((m) => m.id)).toEqual([3]);
    expect(visibleMessages(list, true, 'a')).toHaveLength(3);
  });
});
