// Symbol-guidens tilstand og kerne (QA-6: uddraget af SymbolGuide.svelte): indlæsning, løbende kontrol hos serveren, live-værdier,
// gem/fjern/kopiér og træk i dialogen. Selve redigeringen af opsætningen ligger i guideEdit.svelte.ts; trinene er egne komponenter,
// som alle læser tilstanden herfra. Valideringen er serverens (POST …/preview, kaldt løbende).
// Reference for opførsel: docs/prototyper/symbolguide.html · teknik: docs/SYMBOLSTANDARD_IMPLEMENTERING.md afsnit 8.
import { onDestroy, onMount } from 'svelte';
import { ask as askUser } from '../ask';
import { api, get, post, put, type LiveValue, type TagMeta } from '../api';
import { pasteReport, type CopyResponse } from '../symbolCopy';
import { LiveHandle } from '../liveHub';
import { FLOW_DEFAULTS, describeState, mergeDefs, type FlowDefs, type LookItem } from '../symbolFlow';
import { mergePalette, paramColors, svgColors } from '../usedColors';
import { groupAnimsOn, groupColor, groupsOf, listGroups, type OwnerBlock, type SymbolGroup } from '../symbolGroups';
import { SELECTOR_TYPES, drawnSelectorAngles, drawnSelectorLabels } from '../selectorRedraw';
import type { TagAlarm as TagAlarmRow } from '../tagAlarm';
import {
  ON, POS, BY_VALUE_TYPES, parseAlarmRef, isLogicRef, emptyConfig, evalLogic, feedbackMismatch, foundPosition, libraryDefault, partLabel, tagKind,
  type Anim, type PoolBlock, type SrcKind, type SymbolConfig, type SymbolInfo,
} from '../symbolConfig';
import { GuideEdit } from './guideEdit.svelte';
import { clampDrag, flowElementsOf, normalize, pseudoOf as pseudoRef, type Preview, type TagRow } from './guideLogic';

/** Det, SymbolGuide.svelte får udefra (som getters, så ændringer følges). */
export interface GuideProps {
  drawingId: string; element: string; name: string; tags: TagRow[];
  /** Er symbolet bundet til tegningens forbindelser (v6.3.0, til påmindelsen under Flow)? null = ukendt */
  linked: boolean | null;
  /** "Opsæt de valgte samlet": de ANDRE valgte symboler — de får opsætningen, når der gemmes. */
  group: { id: string; name: string }[];
  /** Omskifter, hvor tegningen viser andre positioner end opsætningen: 'auto' = siden tegner den om ved Gem (Tegn);
   *  'tegn' = siden åbner Tegn og tegner den om dér (Bindinger). Uden værdi: kun en henvisning til Tegn. */
  selectorRedraw: 'auto' | 'tegn' | undefined;
  onclose: () => void;
  /** `redraw`: brugeren trykkede "Gem og tegn omskifteren om" */
  onsaved: (opts?: { redraw?: boolean }) => void;
  /** Opsætningen er fjernet fra alle de valgte ("Opsæt de valgte samlet"); antal fjernede */
  onremoved: ((removed: number, skipped: number) => void) | undefined;
}

export type AlarmRow = TagAlarmRow & { unit?: string; source?: string; description?: string; trend?: boolean; trend_interval_s?: number };

export class GuideSession {
  readonly p: GuideProps;
  constructor(p: GuideProps) { this.p = p; }

  readonly e = new GuideEdit(this);

  enc = encodeURIComponent;
  base = $derived.by(() => `/api/drawings/${this.enc(this.p.drawingId)}/symbols/${this.enc(this.p.element)}`);
  pseudoOf = (ref: string): string => pseudoRef(this.p.drawingId, ref);
  cfg = $state<SymbolConfig>(emptyConfig());
  symbol = $state<SymbolInfo | null>(null);
  exists = $state(false);
  hasPin = $state(false);
  pin = $state('');
  notes = $state<string[]>([]);
  pool = $state<PoolBlock[]>([]);   // logikblokke i andre symboler på tegningen
  step = $state(0);
  loading = $state(true);
  error = $state('');       // fejl fra gem/fjern — vises, men stopper ikke guiden
  loadError = $state('');   // symbolet kunne ikke hentes — guiden kan ikke bruges
  saving = $state(false);
  preview = $state<Preview | null>(null);
  previewError = $state('');
  checking = $state(false);   // en ændring venter på serverens kontrol
  liveVals = $state<Record<string, LiveValue>>({});
  copyOpen = $state(false);   // "Anvend på flere …"
  savedHere = false;          // gemt undervejs (før kopiering) — luk guiden som efter et gem
  groupProblems = $state<string[]>([]);   // det der ikke kunne overføres til de andre valgte
  groupInfo = $state('');
  tagByName = $derived.by(() => new Map(this.p.tags.map((t) => [t.name, t])));
  sigKind = (id: string): 'bool' | 'num' | 'unknown' => {
    const s = this.cfg.signals.find((x) => x.id === id);
    return s ? this.tagKindOf(s.tag || s.fb) : 'unknown';
  };
  tagKindOf = (tag: string): 'bool' | 'num' | 'unknown' => {
    const k = tagKind(this.tagByName.get(tag)?.source);
    if (k !== 'unknown') return k;
    const v = this.liveVals[tag]?.value;   // ST-variabel: typen kendes fra live-værdien
    return typeof v === 'boolean' ? 'bool' : typeof v === 'number' ? 'num' : 'unknown';
  };
  // Omskifter fra biblioteket: grebets vinkler i tegningen, så Drej pr. position ikke skal gættes (v1.14.0)
  isSelector = $derived(!!this.symbol && SELECTOR_TYPES.has(this.symbol.type));
  drawnLabels = $derived(this.isSelector && this.symbol ? drawnSelectorLabels(this.symbol.parts) : []);
  selectorAnglesNow = $derived(this.isSelector ? drawnSelectorAngles(this.drawnLabels.length, this.cfg.positions.length) : null);
  byValue = (a: Anim): boolean => !!a.by_value && this.isPos && !!a.src && !a.src.startsWith('@') && BY_VALUE_TYPES.includes(a.type);
  srcKind = (a: Anim): SrcKind => (a.src === POS || this.byValue(a) ? 'pos' : a.src === ON || parseAlarmRef(a.src) || isLogicRef(a.src) || this.tagKindOf(a.src) === 'bool' ? 'bool' : 'num');
  n = $derived(this.cfg.positions.length);
  isPos = $derived(this.cfg.op === 'positions');
  partIds = $derived(['all', ...Object.keys(this.symbol?.parts ?? {})]);
  partInfo = (id: string) => (id === 'all' ? this.symbol ?? undefined : this.symbol?.parts[id]);
  locks = $derived(this.isPos && this.cfg.lock.positions.some(Boolean));
  pinOk = $derived(this.pin === '' || /^\d{4}$/.test(this.pin));
  needPin = $derived(this.locks && !this.hasPin && !this.pin);
  pinMissing = $derived(this.exists ? 'Symbolet har ingen kode (fx efter gendannelse af en backup) — sæt en ny kode.' : 'Låste positioner kræver en kode.');
  // Animationer som grupper har lagt på symbolet (v0.131.0): vises skrivebeskyttet under symbolets egne
  groupOwners = $state<OwnerBlock[]>([]);
  // Hurtigvalg af brugte farver ved farvefelterne: animationernes egne, så symbolets tegnede, så tegningens øvrige
  drawnOwn = $state<string[]>([]);
  drawnAll = $state<string[]>([]);
  drawingSvg = $state('');
  /** v6.12.6: elementer på tegningen, der kan have et flow (symboler og rør) — til kilden "flow i et andet element" */
  flowElements = $derived.by(() => flowElementsOf(this.drawingSvg, this.p.element));   // tegningens SVG — preview'et ved animationerne tegner symbolet ud fra den (v2.10.0)
  palette = $derived(mergePalette([paramColors(this.cfg.anims), this.drawnOwn, this.drawnAll]));
  memberOf = $state<SymbolGroup[] | null>(null);   // grupperne symbolet er medlem af (null = ikke hentet endnu)
  timer: ReturnType<typeof setTimeout> | null = null;
  seq = 0;
  recheck = $state(0);   // tæller op, når noget UDEN for opsætningen ændres (fx en tag-alarm rettet i trin 6)
  // ---------------------------------------------------------------- live-værdier (trin 6)
  live = new LiveHandle((changes) => { this.liveVals = { ...this.liveVals, ...changes }; });
  usedTags = $derived([...new Set([
    ...this.cfg.signals.flatMap((s) => [s.tag, s.fb]), this.cfg.fault, ...this.cfg.anims.map((a) => a.src), ...this.cfg.anims.map((a) => a.params.dir_tag ?? ''),
    ...this.cfg.logic.flatMap((b) => b.inputs.map((i) => i.src)), ...(this.cfg.chart?.tags ?? []),
  ].filter((t) => t && t !== POS && !isLogicRef(t) && this.tagByName.has(t)))].sort());
  /** Pseudo-tags for blokke i andre symboler som denne konfiguration bruger (til live-værdierne i trin 6). */
  foreignTags = $derived([...new Set([
    ...this.cfg.logic.flatMap((b) => b.inputs.map((i) => i.src)), ...this.cfg.anims.map((a) => a.src), ...this.cfg.anims.map((a) => a.params.dir_tag ?? ''),
  ].filter((s) => isLogicRef(s) && s.includes(':')).map(this.pseudoOf))]);
  /** Symbolets this.p.tags (også dem bag en alarmkilde) — til alarmafsnittet i trin 6 (v0.74.0). */
  symbolTags = $derived([...new Set([...this.usedTags, ...this.cfg.anims.map((a) => parseAlarmRef(a.src)?.tag ?? '')].filter((t) => t && this.tagByName.has(t)))].sort());
  alarmNames = $derived(this.symbolTags.flatMap((t) => [`alarm:${t}:active`, `alarm:${t}:unack`]));
  // Tagenes alarmopsætning hentes, når trin 6 åbnes (og opdateres, når en alarm rettes her)
  alarmRows = $state<Record<string, TagAlarmRow & { unit?: string; source?: string; description?: string; trend?: boolean; trend_interval_s?: number }>>({});
  alarmLoadError = $state('');
  // Historik (Trends) for symbolets this.p.tags (v0.80.0) — tagets "trend" (gælder tagget overalt, som under Tags)
  trendBusy = $state('');
  trendError = $state('');
  noTrend = $derived(this.symbolTags.filter((t) => this.alarmRows[t] && !this.alarmRows[t].trend));
  setTrend = async (names: string[], on: boolean): Promise<void> => {
    this.trendError = '';
    for (const t of names) {
      this.trendBusy = t;
      try {
        const row = await api<typeof this.alarmRows[string]>('PATCH', `/api/tags/${encodeURIComponent(t)}`, { trend: on });
        this.alarmRows = { ...this.alarmRows, [t]: { ...this.alarmRows[t], ...row } };
      } catch (e) {
        this.trendError = `${t}: ${(e as Error).message}`;
        break;   // samme fejl rammer typisk de næste — stop
      }
    }
    this.trendBusy = '';
  };
  valueOf = (t: string) => this.liveVals[t]?.value;
  /** Tagets egne min/max (sat under Tags), til skyderen i preview'et — kun hvis begge er sat */
  rangeOf = (t: string): { min: number; max: number } | null => {
    const row = this.tagByName.get(t) as (TagRow & { min?: number | null; max?: number | null }) | undefined;
    return row && typeof row.min === 'number' && typeof row.max === 'number' && row.max > row.min ? { min: row.min, max: row.max } : null;
  };
  /** Tagets enhed til forhåndsvisningen af en Værdi-animation. */
  metaOf = (t: string): TagMeta | undefined => { const row = this.tagByName.get(t); return row ? ({ unit: row.unit } as TagMeta) : undefined; };
  found = $derived(this.isPos ? foundPosition(this.cfg, this.valueOf) : null);
  fbMismatch = $derived(this.isPos ? feedbackMismatch(this.cfg, this.valueOf, this.tagKindOf) : []);
  logicNow = $derived(evalLogic(this.cfg.logic, this.valueOf, (ref) => { const v = this.valueOf(this.pseudoOf(ref)); return typeof v === 'boolean' ? v : null; }));
  passive = $derived(!!this.cfg.passive);
  viewLike = $derived(this.cfg.op === 'view' || this.passive);
  // ---- tilstande fra symboltypen (v6.7.0, design B): trin 3 kobler positionerne til typens tilstande
  typeDefs = $state<FlowDefs>(mergeDefs(null));
  typeDefsNote = $state('');
  typeDef = $derived(this.typeDefs[this.symbol?.type ?? this.cfg.type]);
  typeStates = $derived(this.typeDef?.states ?? []);
  // v6.13.1 (Jan): har symboltypen tilstande, skal hver position være en af dem — "egen position" er væk
  stateMissing = $derived(this.isPos && this.typeStates.length ? this.cfg.positions.flatMap((p, j) => (p.state ? [] : [j + 1])) : []);
  stateMissingMsg = $derived(this.stateMissing.length
    ? `Vælg en tilstand for position ${this.stateMissing.join(', ')} — eller tryk "Brug typens tilstande".` : '');
  stepErrors = (k: number): string[] => [...(this.preview?.steps[String(k + 1)] ?? []), ...(k === 4 && this.needPin ? [this.pinMissing] : []),
    ...(k === 2 && this.stateMissingMsg ? [this.stateMissingMsg] : [])];
  canSave = $derived(!!this.preview && !this.checking && this.preview.errors === 0 && !this.needPin && this.pinOk && !this.saving && !this.previewError && !this.stateMissing.length);
  stateMeaning = (name: string | null | undefined): string => {
    const st = this.typeStates.find((s) => s.name === this.p.name);
    if (!st) return '';
    return this.typeDef?.ports.length ? describeState(this.typeDef, st.open) : (st.look ?? []).map(this.lookText).join(', ');
  };
  lookText = (it: LookItem): string =>
    `${partLabel(it.part, this.symbol) || it.part}: ${it.anim === 'rotate' ? `${it.value}°` : typeof it.value === 'boolean' ? (it.value ? 'til' : 'fra') : it.value}`;
  // ---- tilstandenes udseende (trin 4): typens, med afvigelser for dette this.symbol
  usedStates = $derived([...new Set(this.cfg.positions.map((p) => p.state).filter((s): s is string => !!s))]);
  // ---------------------------------------------------------------- gem / fjern
  /** Gem opsætningen. → true hvis det lykkedes (fejlen vises i guiden). */
  persist = async (): Promise<boolean> => {
    this.saving = true;
    this.error = '';
    try {
      const body: Record<string, unknown> = { config: $state.snapshot(this.cfg) };
      if (this.pin) body.pin = this.pin;   // skriv-kun: koden sendes kun når den sættes, og vises aldrig igen
      const r = await put<{ has_pin: boolean }>(`${this.base}/config`, body);
      this.hasPin = r.has_pin;
      this.pin = '';
      this.exists = true;
      return true;
    } catch (e) {
      this.error = (e as Error).message;
      return false;
    } finally {
      this.saving = false;
    }
  };
  save = async (redraw = false): Promise<void> => {
    if (!(await this.persist())) return;
    if (this.p.group.length && !(await this.applyGroup())) return;
    this.p.onsaved(redraw ? { redraw: true } : undefined);
  };
  /** Gruppetilstand: kopiér den netop gemte opsætning til de andre valgte (overskriver — det er hele formålet). → alt gik glat? */
  applyGroup = async (): Promise<boolean> => {
    this.saving = true;
    this.groupProblems = [];
    this.groupInfo = '';
    this.savedHere = true;
    try {
      const res = await post<CopyResponse>(`${this.base}/copy`, { targets: this.p.group.map((g) => g.id), overwrite: true });
      const names = new Map(this.p.group.map((g) => [g.id, g.name]));
      const rep = pasteReport(res, this.p.name, (id) => names.get(id) ?? id);
      this.groupInfo = `Gemt i ${this.p.name}${res.ok ? ` og ${res.ok} ${res.ok === 1 ? 'andet symbol' : 'andre symboler'}` : ''}.`;
      this.groupProblems = rep.problems;
      return rep.problems.length === 0;
    } catch (e) {
      this.error = `Gemt i ${this.p.name}, men kunne ikke overføres til de andre: ${(e as Error).message}`;
      return false;
    } finally {
      this.saving = false;
    }
  };
  /** "Anvend på flere …": serveren kopierer den GEMTE opsætning, så gem først (samme kontrol som Gem). */
  openCopy = async (): Promise<void> => {
    if (!(await this.persist())) return;
    this.savedHere = true;
    this.copyOpen = true;
  };
  close = () => (this.savedHere ? this.p.onsaved() : this.p.onclose());
  remove = async (): Promise<void> => {
    if (!await askUser(`Fjern symbol-konfigurationen for ${this.p.name}? Symbolets gamle bindinger gælder så igen.`)) return;
    this.saving = true;
    this.error = '';
    try {
      await api('DELETE', `${this.base}/config`);
      this.p.onsaved();
    } catch (e) {
      this.error = (e as Error).message;
    } finally {
      this.saving = false;
    }
  };
  /** "Opsæt de valgte samlet": fjern opsætningen på ALLE de valgte på én gang (alt eller intet). */
  removeAll = async (): Promise<void> => {
    const ids = [this.p.element, ...this.p.group.map((g) => g.id)];
    if (!await askUser(`Fjern symbol-konfigurationen for alle ${ids.length} valgte symboler (${this.p.name} m.fl.)? Symbolernes gamle bindinger gælder så igen. Symboler uden opsætning røres ikke.`,
      { ok: 'Fjern fra alle', danger: true })) return;
    this.saving = true;
    this.error = '';
    try {
      const r = await post<{ removed: string[]; skipped: string[] }>(`/api/drawings/${encodeURIComponent(this.p.drawingId)}/symbols/delete-configs`, { elements: ids });
      if (this.p.onremoved) this.p.onremoved(r.removed.length, r.skipped.length);
      else this.p.onsaved();
    } catch (e) {
      this.error = (e as Error).message;
    } finally {
      this.saving = false;
    }
  };
  /** Fjern koden straks (skriv-kun; serveren svarer kun has_pin). */
  clearPin = async (): Promise<void> => {
    const msg = this.locks ? 'Fjern koden? De låste positioner kan så ikke vælges, før en ny kode er sat.' : 'Fjern koden?';
    if (!await askUser(msg)) return;
    this.error = '';
    try {
      const r = await api<{ has_pin: boolean }>('DELETE', `${this.base}/pin`);
      this.hasPin = r.has_pin;
      this.pin = '';
    } catch (e) {
      this.error = (e as Error).message;
    }
  };

  // Dialogen kan flyttes rundt ved at trække i overskriften (fx for at se tegningen bagved)
  dx = $state(0);
  dy = $state(0);
  drag: { x: number; y: number; dx: number; dy: number } | null = null;
  dragStart = (e: PointerEvent): void => {
    if ((e.target as HTMLElement).closest('button')) return;
    this.drag = { x: e.clientX, y: e.clientY, dx: this.dx, dy: this.dy };
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  };
  dragMove = (e: PointerEvent): void => {
    if (!this.drag) return;
    // Overskriften holdes inden for skærmen, så dialogen aldrig kan tabes helt
    ({ dx: this.dx, dy: this.dy } = clampDrag(this.drag.dx + e.clientX - this.drag.x, this.drag.dy + e.clientY - this.drag.y, innerWidth, innerHeight));
  };
  dragEnd = () => { this.drag = null; };

  /** Hentning ved åbning, løbende kontrol hos serveren og live-værdier. Kaldes ved oprettelsen af komponenten. */
  install(): void {
    this.e.install();
    onMount(() => {
      get<string>(`/api/drawings/${encodeURIComponent(this.p.drawingId)}/svg`)   // api(): fælles fejl- og 401-håndtering (UI-3)
        .then((text) => { const svg = typeof text === 'string' ? text : ''; this.drawingSvg = svg; this.drawnOwn = svgColors(svg, this.p.element); this.drawnAll = svgColors(svg); })
        .catch((e) => console.error('Tegningens farver kunne ikke hentes:', e));
      listGroups(this.p.drawingId)
        .then((all) => (this.memberOf = groupsOf(all, this.p.element)))
        .catch((e) => { this.memberOf = []; console.error('Grupperne kunne ikke hentes:', e); });
      groupAnimsOn(this.p.drawingId, this.p.element)
        .then((o) => (this.groupOwners = o.map((x) => ({ key: `g${x.group_id}`, label: `Gruppen ${x.group_name}`, color: groupColor(x.group_id), anims: x.anims }))))
        .catch((e) => console.error('Gruppernes animationer kunne ikke hentes:', e));
    });
    onMount(async () => {
      try {
        const r = await get<{ config: SymbolConfig | null; has_pin: boolean; symbol: SymbolInfo | null; orphaned: boolean; warnings: string[]; logic_pool?: PoolBlock[] }>(`${this.base}/config`);
        if (r.orphaned || !r.symbol) throw new Error(`Elementet '${this.p.element}' findes ikke i den aktive version af tegningen`);
        this.symbol = r.symbol;
        this.pool = r.logic_pool ?? [];
        this.hasPin = r.has_pin;
        if (r.config) {
          this.cfg = normalize(r.config);
          this.exists = true;
        } else {
          this.cfg = emptyConfig(this.symbol.type ?? 'custom');
          const proposal = libraryDefault(this.symbol);
          if (proposal && !this.cfg.anims.length && !this.cfg.signals.length) {
            this.cfg = proposal.config;
            this.notes = [...this.notes, proposal.note];
          }
        }
      } catch (e) {
        this.loadError = (e as Error).message;
      } finally {
        this.loading = false;
      }
    });
    // ---- serverens validering (løbende)
    $effect(() => {
      const body = JSON.stringify(this.cfg);
      void this.recheck;
      if (this.loading || this.loadError) return;
      if (this.timer) clearTimeout(this.timer);
      const mine = ++this.seq;   // hver ændring gør ældre svar forældede — også dem der allerede er undervejs
      this.checking = true;
      this.timer = setTimeout(async () => {
        try {
          const r = await post<Preview>(`${this.base}/preview`, { config: JSON.parse(body) });
          if (mine !== this.seq) return;
          this.preview = r;
          this.previewError = '';
          this.checking = false;
        } catch (e) {
          if (mine !== this.seq) return;
          this.previewError = (e as Error).message;
          this.checking = false;
        }
      }, 300);
    });
    // ---- live-værdier (trin 6)
    $effect(() => { this.live.subscribe([...this.usedTags, ...this.foreignTags, ...this.alarmNames]); });
    // Tagenes alarmopsætning hentes, når trin 6 åbnes (og opdateres, når en alarm rettes her)
    $effect(() => {
      if (this.step !== 5) return;
      get<(AlarmRow & { name: string })[]>('/api/tags')
        .then((list) => { this.alarmRows = Object.fromEntries(list.map((t) => [t.name, t])); this.alarmLoadError = ''; })
        .catch((e) => { this.alarmLoadError = (e as Error).message; });
    });
    onDestroy(() => {
      this.live.close();
      if (this.timer) clearTimeout(this.timer);
    });
    // ---- tilstande fra symboltypen (v6.7.0, design B): trin 3 kobler positionerne til typens tilstande
    onMount(async () => {
      try {
        this.typeDefs = mergeDefs(await get<FlowDefs>('/api/symbol-flow'));
      } catch (e) {
        console.error('Symboltypernes tilstande kunne ikke hentes — bruger standarderne', e);
        this.typeDefs = { ...FLOW_DEFAULTS };
        this.typeDefsNote = `Egne tilstande kunne ikke hentes (${(e as Error).message}) — standarderne vises.`;
      }
    });
  }
}
