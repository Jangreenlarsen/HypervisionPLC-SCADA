// NY-10: den reaktive tema-tilstand (Svelte 5 runes). Ét sted, som App.svelte, ThemeChoice og kurvegraferne læser.
// "Automatisk" kræver et ur (tidsrum) og en lytter (systemets farveskema); begge ryddes ikke — tilstanden lever hele sidens levetid.
import { applyTheme, darkFromSearch, isNight, loadDark, loadMode, modeFromSearch, saveDark, saveMode, type ThemeMode } from './theme';

export const theme = $state({ mode: 'day' as ThemeMode, dark: false, night: false, username: '', saved: true });

let systemDark = false;
let mq: MediaQueryList | null = null;
let timer: ReturnType<typeof setInterval> | undefined;

function readSystem(): boolean {
  try {
    systemDark = !!mq?.matches;
  } catch {
    systemDark = false;
  }
  return systemDark;
}

/** Beregn natvisning på ny og sæt attributterne på <html>. Kaldes ved valg, brugerskift, hvert minut og når systemet skifter. */
export function refreshTheme(now: Date = new Date()): void {
  theme.night = isNight(theme.mode, now, readSystem());
  applyTheme(theme.night, theme.dark);
}

function ensureWatchers(): void {
  if (!mq && typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    try {
      mq = window.matchMedia('(prefers-color-scheme: dark)');
      mq.addEventListener?.('change', () => refreshTheme());
    } catch {
      mq = null;   // fail-soft: "efter systemet" er så altid dag
    }
  }
  if (timer === undefined && typeof setInterval === 'function') timer = setInterval(() => refreshTheme(), 30_000);
}

/** Indlæs den gemte visning for brugeren ('' = ingen bruger endnu: login-siden følger browserens seneste valg). `search` = adressens ?theme=…. */
export function initTheme(username: string, search = typeof location === 'undefined' ? '' : location.search): void {
  ensureWatchers();
  theme.username = username;
  const fromUrl = modeFromSearch(search);
  theme.mode = fromUrl ?? loadMode(username);
  const darkUrl = darkFromSearch(search);
  theme.dark = darkUrl ?? loadDark(username);
  theme.saved = true;
  if (fromUrl) theme.saved = saveMode(username, fromUrl);
  if (darkUrl !== null) theme.saved = saveDark(username, darkUrl) && theme.saved;
  refreshTheme();
}

export function setMode(mode: ThemeMode): void {
  theme.mode = mode;
  theme.saved = saveMode(theme.username, mode);
  refreshTheme();
}

export function setDark(on: boolean): void {
  theme.dark = on;
  theme.saved = saveDark(theme.username, on) && theme.saved;
  refreshTheme();
}
