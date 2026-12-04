// Typer for Tegn-siden (DrawEditor): API-svar fra serveren og tegnemotorens grænseflade (svgedit-host/scada-core.js).
import type { Graph } from '../signalPath';
import type { SelectionInfo } from '../symbolSuggest';

/** Træk-og-slip-typen fra symbolpaletten til tegnefladen. */
export const SYMBOL_DRAG = 'application/x-hv-symbol';

export interface Version { version: number; comment: string; created_at: number }
export interface Detail { id: string; name: string; active_version: number; versions: Version[] }
export interface Report { removed_elements: Record<string, number>; removed_attributes: Record<string, number>; element_count: number; orphaned_bindings?: string[]; orphaned_symbols?: string[] }
export interface Sel { id: string; tag: string; name?: string; desc?: string; children?: number; type?: string; onePath?: boolean }
export interface ScadaApi {
  ready: Promise<void>;
  load(svg: string): boolean;
  newDrawing(w: number, h: number): void;
  getSvg(): string;
  /** Til løbende beregninger: rører hverken valget eller et igangværende træk (v6.11.1) */
  previewSvg(): string | null;
  onSelection(fn: (sel: Sel[]) => void): void;
  onChange(fn: () => void): void;
  setSelectedId(id: string): string;
  selectByIds(ids: string[]): number;
  connectionGraph(): Graph;
  setSelectedText(attr: 'data-hv-name' | 'data-hv-desc', value: string): string;
  uniqueName(base: string): string;
  insertSymbol(fragment: string, baseId: string, at?: { x: number; y: number } | null): string;
  insertGraphic(fragment: string, name?: string, at?: { x: number; y: number } | null, maxFrac?: number, nth?: number): string;
  docPointAt(clientX: number, clientY: number): { x: number; y: number };
  fixConnections(moves: { id: string; from: [number, number]; to: [number, number]; toId: string }[]): { fixed: number; details: { id: string; to: string; gap: number }[]; skipped: number };
  exemptSymbols(ids: string[], on: boolean): number;
  unnamedSymbolCount(): number;
  nameUnnamedSymbols(labels: Record<string, string>): number;
  bindLinks(pairs: { id: string; key: string; to: string; toKey: string }[]): { links: number; elements: number };
  unlink(id: string, key: string): number;
  markConnections(items: { id: string; exempt?: boolean; status: string; drift?: [number, number][]; driftKeys?: string[]; open: [number, number][]; openKeys?: string[]; ignored?: [number, number][]; ignoredKeys?: string[]; stacked?: string; stackedOnly?: boolean }[]): void;
  toggleUnused(id: string, key: string): boolean;
  setNameLabels(opts: { symbols: boolean; pipes: boolean; tags?: Record<string, string[]> | null }): void;
  setFlowOverlay(data: Record<string, unknown> | null): void;
  setTypePorts(map: Record<string, [number, number][]>): void;
  setGuides(opts: { grid: boolean; snapGrid: boolean; snapObjects: boolean; keepRatio: boolean; step: number; showGuides: boolean; snapGuides: boolean; snapPipes: boolean }): void;
  getGuides(): { every: number; v: number[]; h: number[]; active: { axis: 'v' | 'h'; at: number } | null };
  setGuideEvery(n: number): void;
  addGuide(axis: 'v' | 'h'): void;
  describeSelection(): SelectionInfo | null;
  replaceSelected(fragment: string, baseId: string, opts: { name?: string; namePrefix?: string; keepId?: boolean; stretch?: boolean; useText?: boolean; similar?: false | 'same' | 'any'; protectIds?: string[]; apexNative?: number; axisNative?: number; mirror?: boolean }):
    { ok?: boolean; replaced?: number; skipped?: number; ids?: string[]; error?: string };
  ungroupSelected(): string;
  selectionColors(): { color: string; uses: number }[];
  recolorSelection(from: string, to: string): number;
  nameElements(ids: string[], base: string): Record<string, string>;
  setReservedIds(ids: string[]): void;
  duplicateNames(): { name: string; count: number }[];
  onMode(fn: (mode: string) => void): void;
  getSize(): { w: number; h: number };
  setSize(w: number, h: number, fit?: boolean, margin?: number): { w?: number; h?: number; error?: string };
  selectorLabels(id: string): string[];
  partIdByPid(id: string, pid: string): string | null;
  fixDuplicateNames(): { id: string; from: string; to: string }[];
  setLibraryPorts(map: Record<string, number[][]>): void;
  setTeeSymbol(def: { fragment: string; label: string } | null): void;
  splitFitting(id: string, legs: string): { ok?: boolean; removed?: string[]; parts?: string[]; error?: string };
  elementBox(id: string): { x: number; y: number; w: number; h: number } | null;
  elementMarkup(id: string): string;
}

/** Den nyeste version af en tegning (højeste nummer). */
export function latestOf(d: Detail): Version | null {
  return d.versions.reduce<Version | null>((a, v) => (a === null || v.version > a.version ? v : a), null);
}
