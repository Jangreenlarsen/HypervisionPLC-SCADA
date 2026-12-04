// Symbol-guidens rene hjælpefunktioner (uden DOM-tilstand): normalisering af en hentet opsætning, tal og tekster til visning,
// reference-navne til logikblokke og det, der kan læses ud af tegningens SVG. Uddraget af SymbolGuide.svelte (QA-6).
import { flickerPalette, emptyConfig, type LogicBlock, type PoolBlock, type Signal, type SymbolConfig } from '../symbolConfig';

export interface TagRow { name: string; source: string; unit: string; writable: boolean; plc: string }
export interface Write { tag: string; value: unknown; kind?: string; [k: string]: unknown }
export interface Preview {
  steps: Record<string, string[]>; warnings: string[]; errors: number;
  plans: { position: number; label: string; writes: Write[] }[];
}

/** Udfyld felter serveren kan have udeladt, så formularen altid har dem. */
export function normalize(c: SymbolConfig): SymbolConfig {
  const d = emptyConfig(c.type);
  return {
    ...d, ...c, click: c.click === 'step' ? 'step' as const : 'dialog' as const, fault: c.fault ?? '', lock: { ...d.lock, ...(c.lock ?? {}) },
    signals: (c.signals ?? []).map((s: Partial<Signal> & { id: string }) => ({ ...{ tag: '', fb: '', write: 'set' as const, ms: 500, rest: null }, ...s })),
    anims: (c.anims ?? []).map((a) => {
      const params = a.params ?? {};
      // Blafrer gemt med v0.69.0 (én farve) eller uden palette: altid tre farver at vælge (v0.70.0)
      return { ...a, src: a.src ?? '', only: a.only ?? null, when: Boolean(a.when), by_value: Boolean(a.by_value), pos_values: a.pos_values ?? null, params: a.type === 'flicker' ? { ...params, palette: flickerPalette(params) } : params };
    }),
    logic: (c.logic ?? []).map((b) => ({
      id: b.id, name: b.name ?? '', op: b.op ?? 'and', invert: Boolean(b.invert),
      inputs: (b.inputs ?? []).map((i) => ({ src: i.src ?? '', neg: Boolean(i.neg), cmp: i.cmp ?? '', value: i.value ?? null })),
    })),
  };
}

/** Y-aksens grænse: tomt = automatisk (null); komma eller punktum. */
export const yLimit = (v: string): number | null => { const n = Number(v.trim().replace(',', '.')); return v.trim() && Number.isFinite(n) ? n : null; };

/** Tal fra en tekstboks (komma eller punktum); `fallback` ved tom eller ugyldig tekst. */
export const num = (v: string, fallback: number): number => (Number.isFinite(Number(v.replace(',', '.'))) && v.trim() !== '' ? Number(v.replace(',', '.')) : fallback);

/** Som `num`, men null ved tom eller ugyldig tekst (en valgfri grænseværdi). */
export const num2 = (v: string): number | null => (v.trim() !== '' && Number.isFinite(Number(v.replace(',', '.'))) ? Number(v.replace(',', '.')) : null);

export const triText = (v: boolean | null | undefined): string => (v === true ? 'Til' : v === false ? 'Fra' : 'ukendt');
export const fmt = (v: unknown): string => (v === undefined || v === null ? '—' : typeof v === 'boolean' ? (v ? 'Til' : 'Fra') : String(v));
export const writeText = (w: Write): string => `${w.tag} := ${fmt(w.value)}${w.kind === 'pulse' ? ' (puls)' : ''}`;

export const blockLabel = (b: LogicBlock): string => `${b.id}${b.name ? ` – ${b.name}` : ''}`;
export const poolLabel = (p: PoolBlock): string => `${p.symbol} · ${p.id}${p.name ? ` – ${p.name}` : ''}`;
export const poolRef = (p: PoolBlock): string => `@${p.element}:${p.id}`;

/** Pseudo-tag for en blok i et andet symbol (til live-værdierne i trin 6): `@element:blok` → `sym:tegning:element:logic:blok`. */
export function pseudoOf(drawingId: string, ref: string): string {
  const k = ref.lastIndexOf(':');
  return `sym:${drawingId}:${ref.slice(1, k)}:logic:${ref.slice(k + 1)}`;
}

/** v6.12.6: elementer på tegningen, der kan have et flow (symboler og rør) — til kilden "flow i et andet element". */
export function flowElementsOf(svg: string, element: string): { id: string; label: string }[] {
  if (!svg) return [];
  try {
    const doc = new DOMParser().parseFromString(svg, 'image/svg+xml');
    return [...doc.querySelectorAll('[data-hv-pipe][id], g[data-hv-type][id]')]
      .filter((e) => e.id !== element)
      .map((e) => ({ id: e.id, label: `${e.getAttribute('data-hv-name') || e.id}${e.hasAttribute('data-hv-pipe') ? ' (rør)' : ''}` }))
      .sort((x, y) => x.label.localeCompare(y.label, 'da'));
  } catch {
    return [];
  }
}

/** Dialogens forskydning ved træk i overskriften: holdt inden for skærmen, så dialogen aldrig kan tabes helt. */
export function clampDrag(dx: number, dy: number, innerW: number, innerH: number): { dx: number; dy: number } {
  return {
    dx: Math.max(-innerW + 80, Math.min(innerW - 80, dx)),
    dy: Math.max(-40, Math.min(innerH - 60, dy)),
  };
}
