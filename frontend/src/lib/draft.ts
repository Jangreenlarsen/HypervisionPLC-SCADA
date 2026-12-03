// Autosave-kladde i browseren (UI-2, F-04): ugemt tegning gemmes i localStorage, så en udløbet session, en lukket fane eller
// et nedbrud ikke koster arbejdet. Nøglen er pr. bruger og tegning. Alt er try/catch: localStorage kan være fuld, slået fra
// eller ødelagt — så mister man kladden, men editoren virker som før.

export const DRAFT_PREFIX = 'scada.draft.v1.';
/** Højeste kladdestørrelse i tegn (localStorage rummer typisk 5 MB i alt). */
export const DRAFT_MAX_CHARS = 2_000_000;
/** Kladder ældre end dette ryddes af sig selv. */
export const DRAFT_MAX_AGE_MS = 30 * 24 * 3600 * 1000;

export interface DraftRecord {
  svg: string;
  /** Hvornår kladden blev gemt (ms, browserens ur). */
  savedAt: number;
  /** Den nyeste version af tegningen, da kladden blev lavet (null = ny tegning). Sammenlignes med serverens nyeste version —
   *  versionsnumre, ikke ure (browserens og serverens ur er ikke ens). Bliver også `base_version` ved gem efter en gendannelse. */
  base: number | null;
  /** Versionen tegningen var åbnet fra (kun til visning; kan være en ældre version end `base`). */
  from?: number | null;
}

export type DraftStore = Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'key' | 'length'>;

/** Browserens localStorage — eller null, hvis den er slået fra eller nægter adgang (så virker editoren uden kladder). */
export function browserStore(): DraftStore | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

/** Nøgle pr. bruger og tegning; `null` = den nye tegning, der endnu ikke er gemt. */
export function draftKey(user: string, drawingId: string | null): string {
  return `${DRAFT_PREFIX}${encodeURIComponent(user)}|${drawingId === null ? '__new__' : encodeURIComponent(drawingId)}`;
}

export interface WriteResult {
  /** null ved succes, ellers en dansk forklaring på, hvorfor kladden ikke kunne gemmes. */
  error: string | null;
  /** Antal ældre kladder (andre nøgler), der blev slettet for at gøre plads, fordi lageret var fuldt. */
  evicted: number;
}

/** Kladder yngre end dette ryddes aldrig for at gøre plads (de hører til noget, der lige er arbejdet på, fx i en anden fane). */
export const DRAFT_EVICT_MIN_AGE_MS = 10 * 60 * 1000;
/** Højst så mange kladder ryddes ved ét gem (loft mod en løkke, hvis lageret ikke bliver ved med at have plads). */
export const DRAFT_EVICT_MAX = 20;

/** Er undtagelsen "lageret er fuldt" (QuotaExceededError; Firefox: NS_ERROR_DOM_QUOTA_REACHED, kode 22/1014)? Kun da ryddes der. */
export function isQuotaError(e: unknown): boolean {
  if (!e || typeof e !== 'object') return false;
  const x = e as { name?: unknown; code?: unknown };
  return x.name === 'QuotaExceededError' || x.name === 'NS_ERROR_DOM_QUOTA_REACHED' || x.code === 22 || x.code === 1014;
}

export interface WriteOptions {
  /** Kladder, der aldrig må ryddes (fx den, brugeren har valgt at beholde). */
  keep?: (string | null)[];
  /** Nu (ms) — til at afgøre, hvad der er "nyere end 10 minutter". */
  now?: number;
}

/** Den ældste kladde, der må ryddes: ikke `except`, ikke `keep`, ikke yngre end 10 minutter (ødelagte poster er ældst). */
function oldestEvictable(store: DraftStore, except: string, keep: (string | null)[], now: number): string | null {
  let best: { key: string; at: number } | null = null;
  for (let i = 0; i < store.length; i++) {
    const k = store.key(i);
    if (k === null || k === except || keep.includes(k) || !k.startsWith(DRAFT_PREFIX)) continue;
    let at = 0;
    try {
      const rec = JSON.parse(store.getItem(k) ?? 'null') as Partial<DraftRecord> | null;
      at = rec && typeof rec.savedAt === 'number' ? rec.savedAt : 0;
    } catch {
      at = 0;
    }
    if (now - at < DRAFT_EVICT_MIN_AGE_MS) continue;
    if (best === null || at < best.at) best = { key: k, at };
  }
  return best?.key ?? null;
}

/** Gem kladden. Er lageret fuldt (QuotaExceededError og intet andet), slettes de ÆLDSTE andre kladder én ad gangen — dog aldrig nogen
 *  yngre end 10 minutter eller en, der skal beholdes — til der er plads (`evicted` fortæller hvor mange; højst `DRAFT_EVICT_MAX`). */
export function writeDraft(store: DraftStore, key: string, rec: DraftRecord, opts: WriteOptions = {}): WriteResult {
  if (rec.svg.length > DRAFT_MAX_CHARS) {
    return { evicted: 0, error: `Tegningen er for stor til en kladde i browseren (over ${Math.round(DRAFT_MAX_CHARS / 1_000_000)} MB) — gem den på serveren i stedet.` };
  }
  const json = JSON.stringify(rec);
  const keep = opts.keep ?? [];
  const now = opts.now ?? Date.now();
  let evicted = 0;
  for (let round = 0; ; round++) {
    try {
      store.setItem(key, json);
      return { error: null, evicted };
    } catch (e) {
      const why = (e as Error).message || 'lageret er fuldt eller slået fra';
      const fail = (extra = ''): WriteResult => ({ evicted, error: `Kladden kunne ikke gemmes i browseren (${why})${extra}.` });
      if (!isQuotaError(e)) return fail();                                   // andre fejl (SecurityError …) giver aldrig oprydning
      if (round >= DRAFT_EVICT_MAX) return fail(' — og der er ryddet så meget, som tilladt');
      let victim: string | null = null;
      try {
        victim = oldestEvictable(store, key, keep, now);
      } catch {
        victim = null;   // lageret kan ikke engang læses
      }
      if (victim === null) return fail();
      removeDraft(store, victim);
      let still = true;
      try {
        still = store.getItem(victim) !== null;
      } catch {
        still = true;
      }
      if (still) return fail(' — en gammel kladde kunne ikke slettes');      // ingen uendelig løkke mod et offer, der ikke forsvinder
      evicted++;
    }
  }
}

/** Læs kladden. Ødelagt eller ukendt format → null (og rydes). */
export function readDraft(store: DraftStore, key: string): DraftRecord | null {
  try {
    const raw = store.getItem(key);
    if (raw === null) return null;
    const rec = JSON.parse(raw) as Partial<DraftRecord>;
    if (typeof rec.svg === 'string' && rec.svg && typeof rec.savedAt === 'number' && (rec.base === null || typeof rec.base === 'number')) {
      return { svg: rec.svg, savedAt: rec.savedAt, base: rec.base, ...(typeof rec.from === 'number' || rec.from === null ? { from: rec.from } : {}) };
    }
    removeDraft(store, key);
    return null;
  } catch {
    removeDraft(store, key);   // ødelagt JSON eller lageret nægter adgang: ingen kladde
    return null;
  }
}

export function removeDraft(store: DraftStore, key: string): void {
  try {
    store.removeItem(key);
  } catch {
    // localStorage utilgængelig: der er ingen kladde at rydde
  }
}

/** Er der gemt en nyere version af tegningen, siden kladden blev lavet? Sammenligner versionsnumre (ikke ure). Kladden kasseres
 *  aldrig automatisk af den grund — brugeren får den tilbudt med en advarsel. */
export function newerVersionSince(rec: DraftRecord, latestVersion: number | null | undefined): boolean {
  return rec.base !== null && latestVersion !== null && latestVersion !== undefined && latestVersion > rec.base;
}

/** Ryd kladder ældre end `DRAFT_MAX_AGE_MS` (alle brugere). → antal fjernet. */
export function pruneDrafts(store: DraftStore, now: number = Date.now()): number {
  let removed = 0;
  try {
    const keys: string[] = [];
    for (let i = 0; i < store.length; i++) {
      const k = store.key(i);
      if (k !== null && k.startsWith(DRAFT_PREFIX)) keys.push(k);
    }
    for (const k of keys) {
      let old = false;
      try {
        const rec = JSON.parse(store.getItem(k) ?? 'null') as Partial<DraftRecord> | null;
        old = !rec || typeof rec.savedAt !== 'number' || now - rec.savedAt > DRAFT_MAX_AGE_MS;
      } catch {
        old = true;   // ødelagt post
      }
      if (old) { removeDraft(store, k); removed++; }
    }
  } catch {
    // localStorage utilgængelig
  }
  return removed;
}
