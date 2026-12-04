// Tegn-sidens fælles tilstand (QA-6: uddraget af DrawEditor.svelte). Én DrawSession pr. åbnet side; handlingerne ligger i
// controllerne (drawingIO, drafts, connState, messageCenter, symbolActions), som alle læser og skriver tilstanden her.
// Svelte 5: klassefelter med $state er reaktive, også når de læses fra underkomponenter.
import { ChangeTracker } from '../changeTracker.svelte';
import type { ConfigClip, ConfigGroup, Member } from '../symbolCopy';
import type { SymbolGroup } from '../symbolGroups';
import type { SelectionInfo } from '../symbolSuggest';
import { ConnCheck } from './connState.svelte';
import { DraftSession } from './drafts.svelte';
import { DrawingIO } from './drawingIO.svelte';
import type { Detail, Report, ScadaApi, Sel } from './editorTypes';
import { MessageCenter } from './messageCenter.svelte';
import { SymbolActions } from './symbolActions.svelte';

export interface TagRow { name: string; source: string; unit: string; writable: boolean; plc: string }
export interface ExportTarget { id: string; name: string; box: { x: number; y: number; w: number; h: number }; markup: string }

export class DrawSession {
  // ---- tegneeditoren og den åbne tegning
  ed = $state.raw<ScadaApi | null>(null);   // rå: editor-API'et må ikke gøres til en dyb proxy
  ready = $state(false);
  drawings = $state<{ id: string; name: string }[]>([]);
  current = $state<Detail | null>(null);   // null = ny, ikke gemt tegning
  loadedVersion = $state<number | null>(null);
  newName = $state('');
  comment = $state('');
  baseLatest = $state<number | null>(null);   // nyeste version, da tegningen blev åbnet/senest gemt — sendes som base_version (409 ved konflikt)
  baseActive = $state<number | null>(null);   // udgivet version, da tegningen blev åbnet/senest udgivet af os — sendes som base_active ved udgivelse
  // Ændringstæller i stedet for et flag (UI-2): et gem kvitterer kun for de ændringer, det selv har sendt (F-05)
  readonly track = new ChangeTracker();
  busy = $state(false);
  error = $state('');
  info = $state('');
  report = $state<Report | null>(null);

  // ---- markeringen
  selection = $state<Sel[]>([]);
  colors = $state<{ color: string; uses: number }[]>([]);   // farverne i markeringen (panelet Farver)
  idInput = $state('');
  nameInput = $state('');
  inspectRev = $state(0);   // tæller op ved enhver ændring i tegningen eller markeringen (panelerne læser forfra)
  treeRev = $state(0);      // symbol-oversigten henter forfra (v5.5.0)
  dupNames = $state<{ name: string; count: number }[]>([]);
  tags = $state<TagRow[]>([]);

  // ---- værktøjslinje og vinduer
  mode = $state('select');
  size = $state({ w: 1200, h: 700 });
  zoomLevel = $state(1);
  canvasRef = $state<{ perform(name: string): void } | null>(null);
  flowOpen = $state(false);   // Flow-vinduet over tegningen (v6.1.0): flowet vist i Tegn
  animOpen = $state(false);   // forbindelsernes animationer, Til/Fra (v6.12.0, før i Flow-vinduet)
  guideFor = $state<{ id: string; name: string } | null>(null);   // symbol-guiden (6 trin) er åben
  treeGroup = $state<SymbolGroup | null>(null);                    // gruppens animationer åbnet fra oversigten
  groupFor = $state<{ basis: { id: string; name: string }; others: { id: string; name: string }[] } | null>(null);   // "Opsæt de valgte samlet"
  basisChoice = $state<{ groups: ConfigGroup[]; members: Member[]; unnamed: string[] } | null>(null);
  replaceInfo = $state<SelectionInfo | null>(null);
  replaceLost = $state({ own: 0, similarBound: 0, similarBoundParts: 0 });
  importOpen = $state(false);   // Importér SVG-symboler (v3.31.0)
  exportFor = $state<ExportTarget | null>(null);   // Gem som symbol (v3.28.0)
  symbolEdit = $state<{ type: string; label: string; own: boolean } | null>(null);   // redigér et biblioteks-symbols grafik (v4.7.1)
  clip = $state<ConfigClip | null>(null);   // kopieret symbolopsætning: kun kilden huskes
  selectorFix = $state<{ id: string; drawn: string[]; labels: string[] } | null>(null);

  // ---- controllere
  readonly io = new DrawingIO(this);
  readonly drafts = new DraftSession(this);
  readonly conn = new ConnCheck(this);
  readonly msgs = new MessageCenter(this);
  readonly sym = new SymbolActions(this);

  get dirty(): boolean {
    return this.track.dirty;
  }
  get single(): Sel | null {
    return this.selection.length === 1 ? this.selection[0] : null;
  }
  get isActive(): boolean {
    return this.current !== null && this.loadedVersion === this.current.active_version;
  }
  get selIds(): string[] {
    return this.selection.map((x) => x.id).filter(Boolean);
  }

  /** Kør en handling fra panelet, så en uventet fejl altid vises (ellers sker der bare ingenting — BUGS.md v0.63.1). */
  guarded = async (what: string, fn: () => Promise<void>): Promise<void> => {
    try {
      await fn();
    } catch (e) {
      this.busy = false;
      // "x is not a function": tegneeditoren mangler en funktion — typisk en gammel kopi i browseren
      const old = e instanceof TypeError && /is not a function/.test(e.message) ? ' — tegneeditoren er sandsynligvis en ældre version; genindlæs siden med Ctrl+F5' : '';
      this.error = `${what} fejlede: ${(e as Error).message}${old}`;
      console.error(what, e);
    }
  };

  readSize = (): void => {
    if (this.ed) this.size = this.ed.getSize();
  };
}
