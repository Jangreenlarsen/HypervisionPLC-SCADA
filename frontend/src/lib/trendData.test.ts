import { describe, expect, it } from 'vitest';
import { align, assignColors, groupByUnit, dividerTimes, groupTags, isolatedPoints, MAX_SERIES, movingAverage, contrastColor, AVERAGE_FALLBACK, SERIES_COLORS, colorOf, stepDecimals, usesRollup, bandColumns, bandRuns, bandFill, bandExtent, type Point } from './trendData';

describe('stepDecimals', () => {
  it('giver nok decimaler til at skelne aksestregerne', () => {
    expect(stepDecimals(0.0005)).toBe(4);
    expect(stepDecimals(0.001)).toBe(3);
    expect(stepDecimals(0.25)).toBe(2);
    expect(stepDecimals(0.1 + 0.2)).toBe(1);   // flydende-komma-støj
    expect(stepDecimals(5)).toBe(0);
    expect(stepDecimals(2000)).toBe(0);
  });
  it('tåler ugyldig afstand', () => {
    expect(stepDecimals(0)).toBe(0);
    expect(stepDecimals(NaN)).toBe(0);
    expect(stepDecimals(Infinity)).toBe(0);
  });
});

describe('align', () => {
  it('fletter tidspunkter, og skelner hul (null) fra manglende punkt (undefined)', () => {
    const a: Point[] = [[1, 10, 10, 10], [3, null, null, null]];
    const b: Point[] = [[2, 5, 4, 6]];
    const [xs, ya, yb] = align([a, b]);
    expect(xs).toEqual([1, 2, 3]);
    expect(ya).toEqual([10, undefined, null]);
    expect(yb).toEqual([undefined, 5, undefined]);
  });
  it('tom input', () => expect(align([])).toEqual([[]]));
  it('til/fra bruger max pr. spand', () => {
    const [, y] = align([[[1, 0.2, 0, 1]]], [true]);
    expect(y).toEqual([1]);
  });
});

describe('isolatedPoints', () => {
  it('ét enkelt punkt (nyligt slået til) vises som prik', () => expect(isolatedPoints([undefined, 5, undefined])).toEqual([1]));
  it('måling mellem to huller', () => expect(isolatedPoints([1, 2, null, 7, null, 3, 4])).toEqual([3]));
  it('sammenhængende linje og huller giver ingen prikker', () => {
    expect(isolatedPoints([1, undefined, 2, 3])).toEqual([]);
    expect(isolatedPoints([null, null])).toEqual([]);
    expect(isolatedPoints([])).toEqual([]);
  });
});

describe('assignColors', () => {
  it('et tag beholder sin farve når andre fjernes', () => {
    const first = assignColors(['A', 'B', 'C'], {});
    expect(first).toEqual({ A: 0, B: 1, C: 2 });
    const second = assignColors(['A', 'C'], first);
    expect(second).toEqual({ A: 0, C: 2 });       // C får ikke B's farve
    expect(assignColors(['A', 'C', 'D'], second)).toEqual({ A: 0, C: 2, D: 1 }); // første ledige
  });
  it('højst MAX_SERIES farver', () => {
    const names = Array.from({ length: MAX_SERIES + 2 }, (_, i) => `T${i}`);
    expect(Object.keys(assignColors(names, {}))).toHaveLength(MAX_SERIES);
  });
});

describe('groupByUnit', () => {
  it('én gruppe pr. enhed, til/fra for sig', () => {
    const groups = groupByUnit([
      { name: 'A', unit: '°C' }, { name: 'B', unit: '%' }, { name: 'C', unit: '°C' },
      { name: 'D', unit: '', isBool: true }, { name: 'E', unit: '' },
    ]);
    expect(groups.map(([k, v]) => [k, v.map((t) => t.name)])).toEqual([
      ['°C', ['A', 'C']], ['%', ['B']], ['Til/fra', ['D']], ['Uden enhed', ['E']],
    ]);
  });
});

describe('groupTags', () => {
  const tags = [
    { name: 'a', unit: '°C' }, { name: 'b', unit: 'bar' }, { name: 'c', unit: '°C' }, { name: 'd', unit: '', isBool: true },
  ];
  it('uden valg er det som pr. enhed', () => {
    expect(groupTags(tags, {})).toEqual(groupByUnit(tags));
  });
  it('valgte tags samles i "Graf N" uanset enhed, de øvrige forbliver pr. enhed', () => {
    const g = groupTags(tags, { a: 2, b: 2, d: 1 });
    expect(g.map(([k, ts]) => [k, ts.map((t) => t.name)])).toEqual([['°C', ['c']], ['Graf 1', ['d']], ['Graf 2', ['a', 'b']]]);
  });
  it('0 eller ukendt nummer betyder Auto', () => {
    expect(groupTags(tags, { a: 0 })).toEqual(groupByUnit(tags));
  });
});

describe('dividerTimes', () => {
  const base = new Date(2026, 9, 20, 10, 30).getTime() / 1000;   // 20.10.2026 10:30 lokal
  it('hele timer i perioden', () => {
    const h = dividerTimes(base, base + 3 * 3600, 'hour');
    expect(h.map((t) => new Date(t * 1000).getHours())).toEqual([11, 12, 13]);
    expect(h.every((t) => new Date(t * 1000).getMinutes() === 0)).toBe(true);
  });
  it('hele dage (midnat) i perioden', () => {
    const d = dividerTimes(base, base + 3 * 86400, 'day');
    expect(d).toHaveLength(3);
    expect(d.every((t) => new Date(t * 1000).getHours() === 0)).toBe(true);
  });
  it('ingen linjer når fra, ugyldig periode eller for mange', () => {
    expect(dividerTimes(base, base + 3600, 'none')).toEqual([]);
    expect(dividerTimes(base + 10, base, 'hour')).toEqual([]);
    expect(dividerTimes(base, base + 30 * 86400, 'hour')).toEqual([]);
  });
});

describe('movingAverage', () => {
  const p = (t: number, v: number | null): Point => [t, v, v, v];
  it('er gennemsnittet af de seneste N sekunder (bagudrettet)', () => {
    const out = movingAverage([p(0, 10), p(10, 20), p(20, 30), p(30, 40)], 20);
    expect(out.map((x) => x[1])).toEqual([10, 15, 25, 35]);   // vinduet (t-20, t]: 10 falder ud når t=20
  });
  it('springer huller over og lader et vindue uden værdier være et hul; 0 giver uændret kurve', () => {
    const pts = [p(0, null), p(10, 4), p(20, null), p(30, null), p(40, 8)];
    expect(movingAverage(pts, 20).map((x) => x[1])).toEqual([null, 4, 4, null, 8]);
    expect(movingAverage(pts, 0)).toBe(pts);
  });
  it('tåler en tom serie', () => {
    expect(movingAverage([], 60)).toEqual([]);
  });
});

describe('contrastColor', () => {
  it('giver en anden farve end råkurvens og ikke en der allerede er i brug', () => {
    const used = new Set([colorOf(0), colorOf(1)]);
    const c = contrastColor(0, used);
    expect(c).not.toBe(colorOf(0));
    expect(used.has(c)).toBe(false);
    expect(SERIES_COLORS).toContain(c);
  });
  it('bruger næsten sort, når alle farver er i brug', () => {
    expect(contrastColor(2, new Set(SERIES_COLORS))).toBe(AVERAGE_FALLBACK);
  });
});

describe('nedsamplet historik: min/max-bånd (NY-5)', () => {
  it('usesRollup: kun rå = intet bånd; en rollup-kilde = bånd', () => {
    expect(usesRollup(undefined)).toBe(false);
    expect(usesRollup([])).toBe(false);
    expect(usesRollup(['raw'])).toBe(false);
    expect(usesRollup(['1h', 'raw'])).toBe(true);
    expect(usesRollup(['10m'])).toBe(true);
  });

  it('bandColumns lægger min/max på den fælles tidsakse og skelner hul fra manglende punkt', () => {
    const a: Point[] = [[1, 10, 8, 95], [3, null, null, null]];
    const b: Point[] = [[2, 5, 4, 6]];
    const [xs] = align([a, b]);
    const { lo, hi } = bandColumns(a, xs);
    expect(lo).toEqual([8, undefined, null]);
    expect(hi).toEqual([95, undefined, null]);
  });

  it('bandRuns: toppen (max 95) er med i båndet, huller bryder, ét punkt tegnes ikke', () => {
    const xs = [1, 2, 3, 4, 5, 6];
    const lo = [10, 10, null, 10, undefined, 10];
    const hi = [12, 95, null, 11, undefined, 12];
    const runs = bandRuns(xs, lo, hi);
    expect(runs).toEqual([[[1, 10, 12], [2, 10, 95]], [[4, 10, 11], [6, 10, 12]]]);   // (undefined springes over: 4 og 6 hænger sammen)
    expect(Math.max(...runs.flat().map((p) => p[2]))).toBe(95);
    expect(bandRuns([1, 2, 3], [1, null, 1], [2, null, 2])).toEqual([]);
    expect(bandRuns([], [], [])).toEqual([]);
  });

  it('bandExtent: y-aksen rummer toppen i det viste udsnit', () => {
    const xs = [1, 2, 3, 4];
    const lo = [10, 10, null, 9];
    const hi = [12, 95, null, 11];
    expect(bandExtent(xs, lo, hi)).toEqual([9, 95]);
    expect(bandExtent(xs, lo, hi, 3, 4)).toEqual([9, 11]);        // zoomet forbi toppen
    expect(bandExtent(xs, lo, hi, 10, 20)).toBeNull();
    expect(bandExtent([], [], [])).toBeNull();
  });

  it('bandFill gør en palet-farve gennemsigtig', () => {
    expect(bandFill('#2a78d6', 0.2)).toBe('rgba(42, 120, 214, 0.2)');
  });

  it('rå data (ingen rollup) giver uændret align-resultat — korte perioder påvirkes ikke', () => {
    const raw: Point[] = [[1, 5, 4, 6], [2, 6, 5, 7]];
    expect(align([raw])).toEqual([[1, 2], [5, 6]]);
  });
});
