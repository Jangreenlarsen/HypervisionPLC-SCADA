// Tegn-sidens valg, der huskes pr. browser (ikke pr. tegning): tegnehjælp (gitter, fang) og "Vis navne".
// Uden DOM-logik ud over localStorage; en blokeret eller ødelagt localStorage giver standardværdierne (QA-6, uddraget af DrawEditor).

export const GUIDE_STEPS = [5, 10, 20, 25, 50];

export interface GuideOpts {
  grid: boolean; snapGrid: boolean; snapObjects: boolean; keepRatio: boolean; step: number;
  showGuides: boolean; snapGuides: boolean; snapPipes: boolean;
}
export interface NameOpts { symbols: boolean; pipes: boolean; tags: boolean }

const GUIDES_KEY = 'draw.guides';
const NAMES_KEY = 'draw.names';

function readJson(key: string): Record<string, unknown> {
  return JSON.parse(localStorage.getItem(key) ?? '{}') as Record<string, unknown>;
}

function writeJson(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // localStorage kan være blokeret (privat vindue): valget virker stadig, det huskes bare ikke
  }
}

export function loadGuides(): GuideOpts {
  const fallback: GuideOpts = { grid: false, snapGrid: false, snapObjects: false, keepRatio: false, step: 10, showGuides: true, snapGuides: true, snapPipes: true };
  try {
    const raw = readJson(GUIDES_KEY);
    return { grid: !!raw.grid, snapGrid: !!raw.snapGrid, snapObjects: !!raw.snapObjects, keepRatio: !!raw.keepRatio, step: GUIDE_STEPS.includes(Number(raw.step)) ? Number(raw.step) : 10,
             showGuides: raw.showGuides !== false, snapGuides: raw.snapGuides !== false, snapPipes: raw.snapPipes !== false };
  } catch {
    return fallback; // ingen eller ødelagt localStorage: standardværdier
  }
}

export function saveGuides(g: GuideOpts): void {
  writeJson(GUIDES_KEY, g);
}

export function loadNames(): NameOpts {
  try {
    const raw = readJson(NAMES_KEY);
    return { symbols: !!raw.symbols, pipes: !!raw.pipes, tags: !!raw.tags };
  } catch {
    return { symbols: false, pipes: false, tags: false };
  }
}

export function saveNames(n: NameOpts): void {
  writeJson(NAMES_KEY, n);
}
