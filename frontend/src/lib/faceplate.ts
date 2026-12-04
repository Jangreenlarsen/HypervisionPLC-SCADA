// NY-7: faceplate-dialogen pr. udstyr og den fælles driftsart (manuel/auto). Rene funktioner — ingen DOM, intet netværk (testet i
// faceplate.test.ts). Serveren håndhæver det samme (symbol_operate: 409 for positionsskift i auto); her er kun visningen.
import type { LiveValue } from './api';
import { isInternalTag } from './hoverInfo';
import type { SymbolView } from './symbolUi';

export type Mode = 'auto' | 'manual' | 'unknown';

export const MODE_TXT: Record<Mode, string> = { auto: 'Auto', manual: 'Manuel', unknown: 'Ukendt' };
/** Samme tekst som serverens 409 — så forklaringen er den samme, uanset om den kommer før eller efter et forsøg. */
export const AUTO_BLOCK = 'Udstyret kører i auto — skift til manuel først';
export const MODE_UNKNOWN_BLOCK = 'Driftsarten kan ikke aflæses — positioner er spærret, til den kendes igen';

/** Er værdien "til"? (til/fra-tag: true eller et tal ≠ 0) */
const truthy = (v: unknown): boolean => v === true || (typeof v === 'number' && v !== 0);

/** Symbolets driftsart ud fra den aflæste værdi. null = symbolet har ingen driftsart. Ingen frisk værdi → 'unknown'. */
export function modeOf(sym: Pick<SymbolView, 'mode'>, live: LiveValue | undefined): Mode | null {
  const m = sym.mode;
  if (!m) return null;
  if (!live || live.quality !== 'good' || live.value === null || live.value === undefined) return 'unknown';
  return truthy(live.value) === (m.auto_high !== false) ? 'auto' : 'manual';
}

/** Hvorfor positionsknapperne er spærret af driftsarten (tom = ikke spærret). Kun positioner er manuel betjening; setpunkt og trykknap
 *  (fx "nulstil fejl") påvirkes ikke. Skift af driftsart selv er aldrig spærret af driftsarten. */
export function modeBlock(sym: Pick<SymbolView, 'mode' | 'op'>, mode: Mode | null): string {
  if (!sym.mode || sym.op !== 'positions' || mode === null) return '';
  return mode === 'auto' ? AUTO_BLOCK : mode === 'unknown' ? MODE_UNKNOWN_BLOCK : '';
}

export const otherMode = (mode: Mode): 'auto' | 'manual' => (mode === 'auto' ? 'manual' : 'auto');
export const switchLabel = (to: 'auto' | 'manual'): string => `Skift til ${MODE_TXT[to].toLowerCase()}`;

/** De tags faceplaten viser en lille trend for (højst `max`): først tilbagemeldingerne, så kommandoerne — uden interne værdier og dubletter. */
export function sparkTags(sym: Pick<SymbolView, 'signal_tags' | 'tag'>, max = 3): string[] {
  const order: Record<string, number> = { fb: 0, cmd: 1, fault: 2 };
  const roles = [...(sym.signal_tags ?? [])].sort((a, b) => (order[a.role] ?? 3) - (order[b.role] ?? 3));
  const names = [...(sym.tag ? [sym.tag] : []), ...roles.map((t) => t.tag)].filter((n) => n && !isInternalTag(n));
  return [...new Set(names)].slice(0, max);
}

/** Et punkt fra /api/trends/data: [tid, gennemsnit, min, max] — gennemsnittet er null i et hul. */
export type SparkPoint = [number, number | null, ...unknown[]];

/**
 * SVG-sti for en sparkline i en `w` × `h` boks over tidsrummet [start, end]. Huller (null) giver afbrudte linjestykker; et tag der
 * ikke skifter værdi tegnes midt i boksen. null = under to punkter at tegne.
 */
export function sparkPath(points: SparkPoint[], start: number, end: number, w: number, h: number): string | null {
  const ok = points.filter((p) => typeof p[1] === 'number' && Number.isFinite(p[1]) && p[0] >= start && p[0] <= end);
  if (ok.length < 2 || !(end > start)) return null;
  const ys = ok.map((p) => p[1] as number);
  const lo = Math.min(...ys), hi = Math.max(...ys);
  const pad = 2;
  const y = (v: number): number => (hi > lo ? pad + (h - 2 * pad) * (1 - (v - lo) / (hi - lo)) : h / 2);
  let out = '';
  let open = false;
  for (const p of points) {
    const v = p[1];
    if (typeof v !== 'number' || !Number.isFinite(v) || p[0] < start || p[0] > end) { open = false; continue; }
    out += `${open ? 'L' : 'M'}${(((p[0] - start) / (end - start)) * w).toFixed(1)} ${y(v).toFixed(1)}`;
    open = true;
  }
  return out;
}
