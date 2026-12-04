// NY-10 (A12): natvisning. Et dæmpet mørkt tema efter ISA-101-principperne (lav luminans, gråtoner, farve kun til alarmer og
// afvigelser). Valget er pr. bruger og gemmes i browseren (localStorage, nøglen indeholder brugernavnet) — som alarmlyden
// (lib/alarmSound.ts) og hover-info (lib/hoverInfoPref.ts). Rene funktioner her; den reaktive tilstand står i theme.svelte.ts.
//
//   day          altid dagvisning (standard — intet ændrer sig for dem, der ikke vælger noget)
//   night        altid natvisning
//   auto-time    nat i et fast tidsrum (22-06), ellers dag
//   auto-system  følger browserens/systemets prefers-color-scheme

export type ThemeMode = 'day' | 'night' | 'auto-time' | 'auto-system';

export const THEME_MODES: { id: ThemeMode; label: string }[] = [
  { id: 'day', label: 'Dag' },
  { id: 'night', label: 'Nat' },
  { id: 'auto-time', label: 'Automatisk efter tid (22–06)' },
  { id: 'auto-system', label: 'Automatisk efter systemet' },
];

export const THEME_KEY = 'scada.theme.';          // + brugernavn
export const THEME_DARK_KEY = 'scada.themeDark.'; // + brugernavn: mørk tegningsflade i natvisning (ellers lys flade, dæmpet)
export const THEME_LAST_KEY = 'scada.theme.last'; // seneste valg i denne browser — login-siden og sider uden bruger følger det
export const NIGHT_FROM = 22;
export const NIGHT_TO = 6;
export const DEFAULT_MODE: ThemeMode = 'day';

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

function browserStore(): Store | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;   // localStorage er slået fra: standarden (dag) gælder, og valget huskes ikke
  }
}

export function isThemeMode(v: unknown): v is ThemeMode {
  return v === 'day' || v === 'night' || v === 'auto-time' || v === 'auto-system';
}

/** Er klokken inden for natperioden? Perioden må gå over midnat (22 → 6); fra = til betyder "aldrig". */
export function inNightHours(now: Date, from = NIGHT_FROM, to = NIGHT_TO): boolean {
  const h = now.getHours();
  if (from === to) return false;
  return from < to ? h >= from && h < to : h >= from || h < to;
}

/** Skal natvisning bruges nu? `systemDark` = matchMedia('(prefers-color-scheme: dark)').matches. */
export function isNight(mode: ThemeMode, now: Date, systemDark: boolean): boolean {
  switch (mode) {
    case 'night': return true;
    case 'auto-time': return inNightHours(now);
    case 'auto-system': return systemDark;
    default: return false;
  }
}

const keyFor = (username: string): string => (username ? `${THEME_KEY}${username}` : THEME_LAST_KEY);
const darkKeyFor = (username: string): string => `${THEME_DARK_KEY}${username || 'last'}`;

/** Det gemte valg for brugeren (uden bruger: det seneste valg i browseren). Ulæselig/ukendt værdi → dag. */
export function loadMode(username: string, store: Store | null = browserStore()): ThemeMode {
  try {
    const v = store?.getItem(keyFor(username));
    return isThemeMode(v) ? v : DEFAULT_MODE;
  } catch {
    return DEFAULT_MODE;
  }
}

/** Gem valget. Returnerer false, hvis det ikke kunne gemmes (så brugeren ikke tror, det er husket). */
export function saveMode(username: string, mode: ThemeMode, store: Store | null = browserStore()): boolean {
  try {
    if (store === null) return false;
    if (username) store.setItem(keyFor(username), mode);
    store.setItem(THEME_LAST_KEY, mode);
    return true;
  } catch {
    return false;
  }
}

export function loadDark(username: string, store: Store | null = browserStore()): boolean {
  try {
    return store?.getItem(darkKeyFor(username)) === '1';
  } catch {
    return false;
  }
}

export function saveDark(username: string, on: boolean, store: Store | null = browserStore()): boolean {
  try {
    if (store === null) return false;
    if (on) store.setItem(darkKeyFor(username), '1'); else store.removeItem(darkKeyFor(username));
    return true;
  } catch {
    return false;
  }
}

/** `?theme=night|day|auto|system` i adressen (fx en kiosk-adresse) — så en skærm kan opsættes uden at åbne menuen. */
export function modeFromSearch(search: string): ThemeMode | null {
  const v = new URLSearchParams(search).get('theme')?.toLowerCase();
  if (v === 'day' || v === 'night') return v;
  if (v === 'auto' || v === 'auto-time' || v === 'time') return 'auto-time';
  if (v === 'system' || v === 'auto-system') return 'auto-system';
  return null;
}

/** `?dark=1|0` i adressen: mørk tegningsflade i natvisning (fx på en kiosk-skærm). null = ikke angivet. */
export function darkFromSearch(search: string): boolean | null {
  const v = new URLSearchParams(search).get('dark')?.toLowerCase();
  if (v === '1' || v === 'true' || v === 'on') return true;
  if (v === '0' || v === 'false' || v === 'off') return false;
  return null;
}

/** Næste visning i rækken Dag → Nat → Automatisk efter tid → Automatisk efter systemet → Dag (til en enkelt skifteknap). */
export function nextMode(mode: ThemeMode): ThemeMode {
  const i = THEME_MODES.findIndex((m) => m.id === mode);
  return THEME_MODES[(i + 1) % THEME_MODES.length].id;
}

export const MODE_SHORT: Record<ThemeMode, string> = { day: 'Dag', night: 'Nat', 'auto-time': 'Auto (tid)', 'auto-system': 'Auto (system)' };

/** Sæt tema-attributterne på <html>: data-theme="night" (farvetokens i app.css) og klassen theme-dark-canvas (mørk tegningsflade). */
export function applyTheme(night: boolean, darkCanvas: boolean, root: HTMLElement = document.documentElement): void {
  if (night) root.setAttribute('data-theme', 'night'); else root.removeAttribute('data-theme');
  root.classList.toggle('theme-dark-canvas', night && darkCanvas);
  root.style.colorScheme = night ? 'dark' : 'light';
}

/** Nat-udgave af en kurvefarve (valideret mod lys flade): blandes mod hvid, så den ikke drukner på den mørke flade. Ukendt format → uændret. */
export function nightColor(hex: string): string {
  const m = /^#([0-9a-f]{6})$/i.exec(hex);
  if (!m) return hex;
  const n = parseInt(m[1], 16);
  const mix = (c: number): number => Math.round(c + (255 - c) * 0.38);
  const r = mix((n >> 16) & 255), g = mix((n >> 8) & 255), b = mix(n & 255);
  return '#' + [r, g, b].map((c) => c.toString(16).padStart(2, '0')).join('');
}
