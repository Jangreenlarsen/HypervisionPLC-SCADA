import { describe, expect, it } from 'vitest';
import { DRAFT_EVICT_MAX, DRAFT_EVICT_MIN_AGE_MS, DRAFT_MAX_AGE_MS, DRAFT_MAX_CHARS, draftKey, isQuotaError, newerVersionSince, pruneDrafts, readDraft, removeDraft, writeDraft, type DraftStore } from './draft';

function quota(): Error {
  const e = new Error('The quota has been exceeded.');
  e.name = 'QuotaExceededError';
  return e;
}

/** `failSet`: setItem kaster altid quota; `failWith`: kaster en anden fejl; `stuck`: nøgler, removeItem ikke kan fjerne. */
function memStore(opts: { failSet?: boolean; capacity?: number; failWith?: string; stuck?: Set<string> } = {}): DraftStore & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return {
    data,
    get length() { return data.size; },
    key: (i: number) => [...data.keys()][i] ?? null,
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => {
      const used = [...data.entries()].filter(([kk]) => kk !== k).reduce((n, [, vv]) => n + vv.length, 0);
      if (opts.failWith) { const e = new Error('adgang nægtet'); e.name = opts.failWith; throw e; }
      if (opts.failSet || (opts.capacity !== undefined && used + v.length > opts.capacity)) throw quota();
      data.set(k, v);
    },
    removeItem: (k: string) => { if (!opts.stuck?.has(k)) data.delete(k); },
  };
}

describe('draft', () => {
  it('nøglen er pr. bruger og tegning, og den nye tegning har sin egen', () => {
    expect(draftKey('jan', 'kedel')).not.toBe(draftKey('lise', 'kedel'));
    expect(draftKey('jan', 'kedel')).not.toBe(draftKey('jan', 'pumpe'));
    expect(draftKey('jan', null)).toContain('__new__');
    expect(draftKey('a.b', 'c')).not.toBe(draftKey('a', 'b.c'));   // punktum i navnene blandes ikke sammen
  });

  it('gem og læs en kladde', () => {
    const s = memStore();
    const k = draftKey('jan', 'kedel');
    expect(writeDraft(s, k, { svg: '<svg/>', savedAt: 1000, base: 3, from: 2 })).toEqual({ error: null, evicted: 0 });
    expect(readDraft(s, k)).toEqual({ svg: '<svg/>', savedAt: 1000, base: 3, from: 2 });
    removeDraft(s, k);
    expect(readDraft(s, k)).toBeNull();
  });

  it('en for stor tegning gemmes ikke, og en fuld lagerplads giver en forklaring i stedet for en undtagelse', () => {
    const s = memStore();
    expect(writeDraft(s, 'k', { svg: 'x'.repeat(DRAFT_MAX_CHARS + 1), savedAt: 1, base: null }).error).toMatch(/for stor/);
    expect(s.data.size).toBe(0);
    const full = memStore({ failSet: true });
    expect(writeDraft(full, 'k', { svg: '<svg/>', savedAt: 1, base: null }).error).toMatch(/quota/);
  });

  it('en ødelagt eller ukendt post er ingen kladde og ryddes', () => {
    const s = memStore();
    s.data.set('a', '{ikke json');
    s.data.set('b', JSON.stringify({ svg: '', savedAt: 1, base: null }));
    s.data.set('c', JSON.stringify({ svg: '<svg/>', savedAt: 'i går', base: null }));
    for (const k of ['a', 'b', 'c']) expect(readDraft(s, k)).toBeNull();
    expect(s.data.size).toBe(0);
  });

  it('lager der kaster ved læsning er ingen kladde (lukket localStorage)', () => {
    const broken = { ...memStore(), getItem: () => { throw new Error('SecurityError'); } } as DraftStore;
    expect(readDraft(broken, 'k')).toBeNull();
  });

  it('en nyere version end kladdens basis opdages med versionsnumre (aldrig ure) — kladden kasseres ikke af den grund', () => {
    const rec = { svg: '<svg/>', savedAt: 5_000_000, base: 3 };
    expect(newerVersionSince(rec, 3)).toBe(false);   // intet nyt siden kladden
    expect(newerVersionSince(rec, 4)).toBe(true);    // nogen har gemt v4 efter kladden
    expect(newerVersionSince(rec, 2)).toBe(false);
    expect(newerVersionSince({ ...rec, base: null }, 4)).toBe(false);   // ny tegning: ingen basis
    expect(newerVersionSince(rec, null)).toBe(false);
    expect(newerVersionSince(rec, undefined)).toBe(false);
  });

  it('fuldt lager: de ældste andre kladder slettes først, til der er plads, og antallet meldes', () => {
    const s = memStore({ capacity: 1000 });
    const rec = (at: number) => ({ svg: 'x'.repeat(300), savedAt: at, base: 1 });
    expect(writeDraft(s, draftKey('jan', 'a'), rec(100)).error).toBeNull();
    expect(writeDraft(s, draftKey('jan', 'b'), rec(300)).error).toBeNull();
    expect(writeDraft(s, draftKey('jan', 'c'), rec(200)).error).toBeNull();
    const r = writeDraft(s, draftKey('jan', 'd'), rec(400));        // fylder 3×~340 + ny: der skal ryddes
    expect(r.error).toBeNull();
    expect(r.evicted).toBeGreaterThan(0);
    expect(readDraft(s, draftKey('jan', 'a'))).toBeNull();           // den ældste (100) røg først
    expect(readDraft(s, draftKey('jan', 'd'))).not.toBeNull();
    if (r.evicted === 1) expect(readDraft(s, draftKey('jan', 'c'))).not.toBeNull();
  });

  it('fuldt lager og intet andet at rydde: forklaring, og kladden røres ikke', () => {
    const s = memStore({ capacity: 100 });
    const r = writeDraft(s, draftKey('jan', 'a'), { svg: 'x'.repeat(300), savedAt: 1, base: 1 });
    expect(r.error).toMatch(/quota/);
    expect(r.evicted).toBe(0);
  });

  it('kun QuotaExceededError giver oprydning — andre fejl (adgang nægtet) rører ingen andre kladder', () => {
    expect(isQuotaError(quota())).toBe(true);
    expect(isQuotaError({ name: 'NS_ERROR_DOM_QUOTA_REACHED' })).toBe(true);
    expect(isQuotaError({ code: 22 })).toBe(true);
    expect(isQuotaError({ code: 1014 })).toBe(true);
    expect(isQuotaError(new Error('QuotaExceededError'))).toBe(false);   // kun navn/kode tæller, ikke en tekst
    expect(isQuotaError(null)).toBe(false);
    const s = memStore({ failWith: 'SecurityError' });
    s.data.set(draftKey('jan', 'gammel'), JSON.stringify({ svg: '<svg/>', savedAt: 1, base: 1 }));
    const r = writeDraft(s, draftKey('jan', 'ny'), { svg: '<svg/>', savedAt: 5, base: 1 });
    expect(r.error).toMatch(/adgang nægtet/);
    expect(r.evicted).toBe(0);
    expect(s.data.size).toBe(1);                                          // den gamle kladde er urørt
  });

  it('kladder yngre end 10 minutter og den beholdte kladde ryddes aldrig for at gøre plads', () => {
    const now = 100 * DRAFT_EVICT_MIN_AGE_MS;
    const s = memStore({ capacity: 700 });
    const rec = (at: number) => ({ svg: 'x'.repeat(250), savedAt: at, base: 1 });
    expect(writeDraft(s, draftKey('jan', 'ung'), rec(now - 60_000), { now }).error).toBeNull();                         // 1 min gammel
    expect(writeDraft(s, draftKey('jan', 'beholdt'), rec(now - 5 * DRAFT_EVICT_MIN_AGE_MS), { now }).error).toBeNull();   // gammel, men beholdt
    const r = writeDraft(s, draftKey('jan', 'ny'), rec(now), { now, keep: [draftKey('jan', 'beholdt')] });
    expect(r.error).toMatch(/quota/);                                     // intet må ryddes → kan ikke gemme
    expect(r.evicted).toBe(0);
    expect(readDraft(s, draftKey('jan', 'ung'))).not.toBeNull();
    expect(readDraft(s, draftKey('jan', 'beholdt'))).not.toBeNull();
    // uden beskyttelse af den gamle kan den ryddes
    const r2 = writeDraft(s, draftKey('jan', 'ny'), rec(now), { now });
    expect(r2.error).toBeNull();
    expect(r2.evicted).toBe(1);
    expect(readDraft(s, draftKey('jan', 'ung'))).not.toBeNull();
    expect(readDraft(s, draftKey('jan', 'beholdt'))).toBeNull();
  });

  it('et offer, der ikke forsvinder efter removeItem, giver en fejl i stedet for en løkke', () => {
    const old = draftKey('jan', 'haengt');
    const s = memStore({ capacity: 400, stuck: new Set([old]) });
    s.data.set(old, JSON.stringify({ svg: 'x'.repeat(300), savedAt: 1, base: 1 }));
    const r = writeDraft(s, draftKey('jan', 'ny'), { svg: 'y'.repeat(300), savedAt: 2, base: 1 }, { now: 1e12 });
    expect(r.error).toMatch(/kunne ikke slettes/);
    expect(r.evicted).toBe(0);
  });

  it('højst DRAFT_EVICT_MAX kladder ryddes ved ét gem', () => {
    const s = memStore({ failSet: true });                                 // der er aldrig plads, uanset hvor meget der ryddes
    for (let i = 0; i < DRAFT_EVICT_MAX + 10; i++) s.data.set(draftKey('jan', `t${i}`), JSON.stringify({ svg: '<svg/>', savedAt: 1 + i, base: 1 }));
    const r = writeDraft(s, draftKey('jan', 'ny'), { svg: '<svg/>', savedAt: 9, base: 1 }, { now: 1e12 });
    expect(r.evicted).toBe(DRAFT_EVICT_MAX);
    expect(r.error).toMatch(/så meget, som tilladt/);
    expect(s.data.size).toBe(10);
  });

  it('en kladde slettes aldrig for at gøre plads til sig selv', () => {
    const s = memStore({ capacity: 500 });
    const k = draftKey('jan', 'a');
    expect(writeDraft(s, k, { svg: 'x'.repeat(200), savedAt: 1, base: 1 }).error).toBeNull();
    expect(writeDraft(s, k, { svg: 'y'.repeat(200), savedAt: 2, base: 1 }).error).toBeNull();   // overskrivning: samme nøgle tæller ikke dobbelt
    expect(readDraft(s, k)?.svg[0]).toBe('y');
  });

  it('gamle kladder ryddes, nye og fremmede nøgler røres ikke', () => {
    const s = memStore();
    const now = 10 * DRAFT_MAX_AGE_MS;
    writeDraft(s, draftKey('jan', 'gammel'), { svg: '<svg/>', savedAt: now - DRAFT_MAX_AGE_MS - 1, base: 1 });
    writeDraft(s, draftKey('jan', 'ny'), { svg: '<svg/>', savedAt: now - 1000, base: 1 });
    s.data.set('draw.guides', '{}');
    expect(pruneDrafts(s, now)).toBe(1);
    expect(readDraft(s, draftKey('jan', 'gammel'))).toBeNull();
    expect(readDraft(s, draftKey('jan', 'ny'))).not.toBeNull();
    expect(s.data.has('draw.guides')).toBe(true);
  });
});
