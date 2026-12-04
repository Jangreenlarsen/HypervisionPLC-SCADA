import { describe, expect, it } from 'vitest';
import { FIX_GAP, bindReminderCount, fullCheck, stackedOnlyMarks } from './connCheck';
import type { GNode, Graph, Pt } from '../signalPath';

const pipe = (id: string, a: Pt, b: Pt): GNode => ({ id, name: '', type: '', pipe: true, terminals: [a, b], lines: [{ part: 'all', a, b }], refs: [null, null] });
const sym = (id: string, type: string, terminals: Pt[], name = id): GNode => ({ id, name, type, pipe: false, terminals, lines: [], refs: [] });

describe('fullCheck', () => {
  const g: Graph = { nodes: [
    sym('kedel', 'kedel', [[0, 0]]), pipe('r1', [0, 0], [50, 0]), sym('rad', 'radiator', [[50, 0]]),   // forbundet
    pipe('fri', [300, 300], [350, 300]),                                                               // isoleret
    pipe('halv', [50, 0], [90, 40]),                                                                  // åben ende
  ] };

  it('tæller åbne og isolerede og navngiver de røde', () => {
    const r = fullCheck(g);
    expect(r.summary).toMatchObject({ open: 1, isolated: 1, drift: 0, bound: false, stacked: [] });
    expect(r.summary.names).toEqual(expect.arrayContaining(['fri', 'halv']));
    expect(r.marks.find((m) => m.id === 'halv')).toMatchObject({ status: 'open', stacked: '' });
    expect(r.exempt.size).toBe(0);
  });

  it('en fri ende tæt på en anden foreslås rettet, en fjern ikke', () => {
    const near: Graph = { nodes: [pipe('a', [0, 0], [100, 0]), pipe('b', [110, 0], [200, 0])] };
    expect(fullCheck(near).moves.length).toBeGreaterThan(0);
    const far: Graph = { nodes: [pipe('a', [0, 0], [100, 0]), pipe('b', [100 + FIX_GAP + 40, 0], [400, 0])] };
    expect(fullCheck(far).moves).toHaveLength(0);
  });

  it('symboler præcis oven på hinanden forklares både i markeringen og i resultatet', () => {
    const stacked: Graph = { nodes: [sym('p1', 'pumpe', [[0, 0], [20, 0]], 'P1'), sym('p2', 'pumpe', [[0, 0], [20, 0]], 'P2')] };
    const r = fullCheck(stacked);
    expect(r.summary.stacked).toEqual(['"P1" og "P2"']);
    expect(r.marks.find((m) => m.id === 'p1')?.stacked).toContain('"P1" og "P2" ligger præcis oven på hinanden, og rørene er delt');
    const only = stackedOnlyMarks(stacked);
    expect(only).toHaveLength(2);
    expect(only[0]).toMatchObject({ status: 'ok', stackedOnly: true });
    expect(only[0].stacked).not.toContain('rørene er delt');
    expect(stackedOnlyMarks({ nodes: [] })).toEqual([]);
  });
});

describe('bindReminderCount', () => {
  it('0 uden pumpe eller gemte forbindelser, ellers antallet af ubundne', () => {
    const plain: Graph = { nodes: [pipe('a', [0, 0], [50, 0]), pipe('b', [50, 0], [100, 0])] };
    expect(bindReminderCount(plain)).toBe(0);
    const withPump: Graph = { nodes: [{ ...sym('pu', 'pumpe', [[0, 0], [20, 0]]), keys: ['s', 'e'] }, { ...pipe('a', [20, 0], [70, 0]), keys: ['s', 'e'] }] };
    expect(bindReminderCount(withPump)).toBeGreaterThan(0);
  });
});
