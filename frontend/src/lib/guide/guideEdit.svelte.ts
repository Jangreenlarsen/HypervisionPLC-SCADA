// Redigeringen af en symbolopsætning i guiden (QA-6: uddraget af SymbolGuide.svelte): betjeningsform, signaler, positioner,
// kontaktplaner, tilstandenes udseende, logikblokke, animationer, vippekontakt og 3-vejs ventil. Rører kun opsætningen (`cfg`)
// og de få hjælpetilstande, der hører til redigeringen; alt andet ligger i GuideSession.
import { ask as askUser } from '../ask';
import { postStream } from '../assist';
import {
  FLOW, LEVEL, ON, POS, VAL_TYPES, WHEN_TYPES, parseFlowOf, parseValRef, valRef, alarmRef, parseAlarmRef, flowOfRef, isLogicRef, MAX_ANIMS, MAX_LOGIC, MAX_LOGIC_INPUTS,
  MAX_PLANES, MAX_POSITIONS, animDefaults, keepSuggestion, keepsOnly, newBlock, newSignal, preset, resize, setOp, setPassive, template, typesFor, valveFromTag,
  ALL_OPS, BY_VALUE_TYPES, opChoices, type Anim, type AnimType, type LogicBlock, type Op,
} from '../symbolConfig';
import { MAX_CHART_TAGS } from '../chartGraphic';
import { applyLever, leverDirs, leverInSync, type LeverDir } from '../toggleSwitch';
import type { LookItem } from '../symbolFlow';
import { poolRef, num } from './guideLogic';
import type { GuideSession } from './guideSession.svelte';

type SigEvent = { type: 'queued'; waiting: number; warming?: boolean } | { type: 'error'; message: string }
  | { type: 'done'; suggestions: { id: string; tag: string; fb: string }[]; asked: number; ms: number };

export class GuideEdit {
  constructor(private readonly g: GuideSession) {}

  showAllOps = $state(false);
  // Former symbolet har haft, mens guiden er åben — de bliver stående i listen, så man altid kan vælge tilbage
  visitedOps = $state<Op[]>([]);
  opList = $derived.by(() => this.showAllOps ? ALL_OPS : opChoices(this.g.symbol?.type ?? 'custom', this.g.cfg.op, this.visitedOps));
  opsRestricted = $derived(this.opList.length < ALL_OPS.length);
  changeOp = (op: Op): void => {
    setOp(this.g.cfg, op);
  };
  offersPassive = $derived.by(() => this.g.passive || this.opList.includes('positions'));
  // evt. en kort beskrivelse. Intet gemmes, før der trykkes Gem.
  sigText = $state('');
  sigBusy = $state(false);
  sigNote = $state('');
  sigAi = $state<Set<string>>(new Set());
  sigCtl: AbortController | null = null;
  suggestSignals = async (): Promise<void> => {
    if (!this.g.cfg.signals.length) return;
    this.sigBusy = true;
    this.sigNote = 'Hjælperen læser symbolet og tags — det kan tage et par minutter …';
    this.sigCtl = new AbortController();
    try {
      await postStream<SigEvent>('/api/assist/symbol-signals', {
        drawing: this.g.p.drawingId, element: this.g.p.element, text: this.sigText.trim(), signals: this.g.cfg.signals.map((s) => s.id),
        op: this.g.passive ? 'view' : this.g.cfg.op, positions: this.g.cfg.positions.map((p) => p.label),
      }, (ev) => {
        if (ev.type === 'queued') this.sigNote = ev.warming ? 'Hjælperen starter op — venter …' : `I kø — ${ev.waiting} foran …`;
        else if (ev.type === 'error') this.sigNote = ev.message;
        else if (ev.type === 'done') {
          const got = new Map(ev.suggestions.map((x) => [x.id, x]));
          for (const s of this.g.cfg.signals) {
            const g = got.get(s.id);
            if (!g) continue;
            if (g.tag && !this.g.passive) s.tag = g.tag;
            if (g.fb) s.fb = g.fb;
          }
          this.sigAi = new Set(got.keys());
          this.sigNote = got.size
            ? `${got.size} af ${ev.asked} signaler udfyldt på ${Math.round(ev.ms / 1000)} s — tjek forslagene (✦), før du gemmer.`
            : 'Hjælperen fandt ingen tags, der passer — vælg dem selv, eller beskriv symbolet nærmere.';
        }
      }, this.sigCtl.signal);
    } catch (e) {
      this.sigNote = (e as Error).name === 'AbortError' ? 'Stoppet.' : (e as Error).message;
    } finally {
      this.sigBusy = false;
      this.sigCtl = null;
    }
  };
  changePassive = (on: boolean): void => {
    setPassive(this.g.cfg, on);
    if (on) this.g.step = 1;   // kommandoerne er ryddet — vælg tilbagemeldingerne
  };
  setPosState = (j: number, name: string): void => {
    const p = this.g.cfg.positions[j];
    const old = p.state ?? null;
    p.state = this.g.p.name || null;
    // navnet på tegningen følger tilstanden, til det er rettet (et tal eller den gamle tilstands navn)
    if (this.g.p.name && (!p.label || /^\d+$/.test(p.label) || p.label === old)) p.label = this.g.p.name.slice(0, 20);
    // er de åbne veje sat selv (Avanceret eller fra før v6.7.0), følger positionen med — de andre positioner røres ikke
    const st = this.g.typeStates.find((s) => s.name === this.g.p.name);
    if (this.g.cfg.flow?.open && st && j < this.g.cfg.flow.open.length) this.g.cfg.flow.open[j] = [...st.open];
  };
  unknownState = (s: string | null | undefined): boolean => !!s && !this.g.typeStates.some((t) => t.name === s);
  useTypeStates = (): void => {
    this.g.typeStates.forEach((st, j) => {
      if (j >= this.g.cfg.positions.length) this.addPosition();
      if (j < this.g.cfg.positions.length) this.setPosState(j, st.name);
    });
  };
  overrideOf = (state: string, it: LookItem): LookItem | undefined =>
    this.g.cfg.state_look?.[state]?.find((o) => o.part === it.part && o.anim === it.anim);
  setOverride = (state: string, it: LookItem, value: LookItem['value']): void => {
    const all = { ...(this.g.cfg.state_look ?? {}) };
    const list = (all[state] ?? []).filter((o) => !(o.part === it.part && o.anim === it.anim));
    all[state] = [...list, { part: it.part, anim: it.anim, value }];
    this.g.cfg.state_look = all;
  };
  resetOverride = (state: string, it?: LookItem): void => {
    const all = { ...(this.g.cfg.state_look ?? {}) };
    all[state] = it ? (all[state] ?? []).filter((o) => !(o.part === it.part && o.anim === it.anim)) : [];
    if (!all[state].length) delete all[state];
    this.g.cfg.state_look = all;
  };
  addPosition = (): void => {
    if (this.g.n >= MAX_POSITIONS) return;
    this.g.cfg.positions.push({ label: String(this.g.n + 1) });
    resize(this.g.cfg, this.g.sigKind);
    // typen har tilstande: den nye position får den første tilstand, der ikke bruges endnu (ellers den første)
    if (this.g.typeStates.length) {
      const used = new Set(this.g.cfg.positions.map((q) => q.state));
      this.setPosState(this.g.cfg.positions.length - 1, (this.g.typeStates.find((t) => !used.has(t.name)) ?? this.g.typeStates[0]).name);
    }
  };
  removePosition = (j: number): void => {
    if (this.g.n <= 2) return;
    this.g.cfg.positions.splice(j, 1);
    for (const p of this.g.cfg.planes) p.values.splice(j, 1);
    this.g.cfg.lock.positions.splice(j, 1);
    for (const a of this.g.cfg.anims) {
      a.only?.splice(j, 1);
      a.pos_values?.splice(j, 1);   // "Pr. værdi": ellers én fra-værdi for meget
      for (const k of ['colors', 'set', 'angles', 'dxs', 'dys', 'dirs']) if (Array.isArray(a.params[k])) a.params[k].splice(j, 1);
    }
  };
  addSignal = (): void => {
    if (this.g.cfg.signals.length >= 8) return;
    this.g.cfg.signals.push(newSignal(this.g.cfg));
  };
  removeSignal = async (i: number): Promise<void> => {
    const id = this.g.cfg.signals[i].id;
    const plane = this.g.cfg.planes.find((p) => p.signal === id);
    // Signalets kontaktplan (trin 3) fjernes med — spørg, hvis den allerede har indhold
    if (plane?.values.some((v) => v !== null && v !== undefined) &&
        !(await askUser(`${id} bruges af en kontaktplan (trin 3). Fjern signalet og dets plan?`, { ok: 'Fjern', danger: true }))) return;
    this.g.cfg.signals.splice(i, 1);
    this.g.cfg.planes = this.g.cfg.planes.filter((p) => p.signal !== id);
    if (this.g.cfg.mode_signal === id) this.g.cfg.mode_signal = '';
  };
  addPlane = (): void => {
    if (this.g.cfg.planes.length >= MAX_PLANES) return;
    const free = this.g.cfg.signals.find((s) => s.id !== this.g.cfg.mode_signal && !this.g.cfg.planes.some((p) => p.signal === s.id)) ?? newSignal(this.g.cfg);
    if (!this.g.cfg.signals.includes(free)) this.g.cfg.signals.push(free);
    this.g.cfg.planes.push({ signal: free.id, values: this.g.cfg.positions.map(() => (this.g.sigKind(free.id) === 'num' ? null : 0)) });
  };
  setCell = (p: { values: (number | null)[] }, j: number, raw: string): void => {
    const t = raw.trim().replace(',', '.');
    p.values[j] = t === '' ? null : Number.isFinite(Number(t)) ? Number(t) : p.values[j];
  };
  applyTemplate = async (t: 'A' | 'B' | 'C' | 'D'): Promise<void> => {
    if (this.g.cfg.planes.length && !await askUser('Erstat kontaktplanerne med skabelonen?')) return;
    template(this.g.cfg, t);
  };
  applyPreset = async (): Promise<void> => {
    if (!await askUser('Indsæt eksemplet "7-trins vælger" (erstatter positioner, signaler og kontaktplaner)?')) return;
    preset(this.g.cfg);
    this.g.step = 1;
  };
  /** Graf (v0.91.0): sæt tag nr. i; tomt fjerner det (de øvrige rykker op). */
  setChartTag = (i: number, v: string): void => {
    if (!this.g.cfg.chart) return;
    const list = [...this.g.cfg.chart.tags];
    if (v) list[i] = v; else list.splice(i, 1);
    this.g.cfg.chart.tags = [...new Set(list.filter(Boolean))].slice(0, MAX_CHART_TAGS);
  };
  firstBlockRef = (local: LogicBlock[]) => (local[0] ? `@${local[0].id}` : this.g.pool[0] ? poolRef(this.g.pool[0]) : '');
  srcMode = (a: Anim): string => (a.src === POS ? POS : a.src === ON ? ON : a.src === FLOW ? FLOW : a.src === LEVEL ? LEVEL : parseFlowOf(a.src) !== null ? 'flowof' : parseValRef(a.src) !== null ? 'val' : parseAlarmRef(a.src) ? 'alarm' : isLogicRef(a.src) ? 'logic' : 'tag');
  setSrcMode = (a: Anim, mode: string): void => {
    const was = a.src;
    a.src = mode === POS ? POS : mode === ON ? ON : mode === FLOW ? FLOW : mode === LEVEL ? LEVEL : mode === 'val' ? valRef(50) : mode === 'alarm' ? alarmRef('active', '') : mode === 'logic' ? this.firstBlockRef(this.g.cfg.logic) : mode === 'flowof' ? flowOfRef(this.g.flowElements[0]?.id ?? '') : '';
    this.resetParams(a, was);
  };
  leverPart = (pid: string) => (this.g.symbol ? Object.entries(this.g.symbol.parts).find(([, p]) => p.pid === pid)?.[0] ?? null : null);
  greb = $derived.by(() => this.g.symbol?.type?.startsWith('vippe_') ? this.leverPart('greb') : null);
  knop = $derived(this.greb ? this.leverPart('knop') : null);
  dirs = $derived.by(() => this.greb ? leverDirs(this.g.cfg.anims, this.greb, this.knop, this.g.cfg.positions.length) : []);
  leverSync = $derived.by(() => this.greb ? leverInSync(this.g.cfg.anims, this.greb, this.knop, this.g.cfg.positions.length) : true);
  setDir = (i: number, d: LeverDir): void => {
    if (!this.greb) return;
    const next = [...this.dirs]; next[i] = d;
    this.g.cfg.anims = applyLever(this.g.cfg.anims, this.greb, this.knop, next);
  };
  valveTag = $state('');
  valveMsg = $state('');
  applyValve = async (): Promise<void> => {
    this.valveMsg = '';
    if (!this.g.symbol || !this.valveTag) return;
    if (this.g.tagKindOf(this.valveTag) === 'num') {
      this.valveMsg = `${this.valveTag} er et tal-tag — vælg et til/fra-tag.`;
      return;
    }
    // Intet at skrive til endnu (forslaget "Interaktiv betjening" uden tag): hurtig opsætning er til visning, så skift til "Kun passiv visning"
    const toView = this.g.cfg.op === 'positions' && !this.g.passive && !this.g.cfg.signals.some((s) => s.tag);   // passiv visning har aldrig kommando-tags — den må ikke ryddes her
    const used = this.g.cfg.anims.filter((a) => ['port_a', 'port_b', 'port_ab'].includes(this.g.symbol!.parts[a.part]?.pid ?? '')).length;
    if (used && !toView && !await askUser(`Erstat de ${used} eksisterende animationer på portene A, B og AB?`)) return;
    if (toView) setOp(this.g.cfg, 'view');   // fjerner også forslagets positions-animationer
    const k = valveFromTag(this.g.cfg, this.g.symbol, this.valveTag);
    this.valveMsg = k > 0 ? `${k} animationer oprettet: Til = AB → A, Fra = AB → B.${toView ? ' Symbolet er sat til "Kun passiv visning".' : ''}`
      : k === 0 ? 'Symbolet har ikke portene A, B og AB.' : 'Der er ikke plads til tre flere animationer (højst 12).';
  };
  addBlock = (): void => {
    if (this.g.cfg.logic.length >= MAX_LOGIC) return;
    this.g.cfg.logic.push(newBlock(this.g.cfg));
  };
  addInput = (b: LogicBlock): void => {
    if (b.inputs.length >= MAX_LOGIC_INPUTS) return;
    b.inputs.push({ src: '', neg: false, cmp: '', value: null });
  };
  /** Tagget er valgt: et tal-tag får en sammenligning (≥), et til/fra-tag ingen. */
  inputTagChanged = (i: LogicBlock['inputs'][number]): void => {
    const k = this.g.tagKindOf(i.src);
    if (k === 'num') {
      if (!i.cmp) i.cmp = 'ge';
    } else if (k === 'bool') {
      i.cmp = '';
      i.value = null;
    }
  };
  /** Blokke en indgang må bruge: kun dem over blokken (serveren afviser løkker). */
  earlier = (b: LogicBlock) => this.g.cfg.logic.slice(0, this.g.cfg.logic.indexOf(b));
  setInputMode = (b: LogicBlock, i: LogicBlock['inputs'][number], mode: string): void => {
    i.src = mode === 'block' ? this.firstBlockRef(this.earlier(b)) : '';
    i.cmp = '';
    i.value = null;
  };
  addAnim = (): void => {
    if (this.g.cfg.anims.length >= MAX_ANIMS) return;
    const part = this.g.partIds.find((p) => p !== 'all') ?? 'all';
    const src = this.g.isPos ? POS : this.g.cfg.signals[0]?.tag ?? '';
    const a: Anim = { part, type: 'fill', src, params: {}, only: null };
    a.params = animDefaults('fill', this.g.srcKind(a), this.g.n);
    this.g.cfg.anims.push(a);
  };
  /** "+ Standard" (v0.72.0): en animation med "altid til" nederst — gælder, når ingen af de aktiv/passive over den er aktive. */
  addDefault = (): void => {
    if (this.g.cfg.anims.length >= MAX_ANIMS) return;
    const last = this.g.cfg.anims[this.g.cfg.anims.length - 1];
    const type: AnimType = last && WHEN_TYPES.includes(last.type) ? last.type : 'fill';
    const a: Anim = { part: last?.part ?? 'all', type, src: ON, params: {}, only: null, when: false };
    a.params = animDefaults(type, 'bool', this.g.n);
    this.g.cfg.anims.push(a);
  };
  /** Nye standardindstillinger efter skift af del/type/kilde. `wasSrc`: kilden før skiftet — vælges det første tag til et
   *  forslag fra biblioteket (fx kontaktens knive: 32°), beholdes forslagets indstillinger, når de passer (v0.94.0). */
  resetParams = (a: Anim, wasSrc?: string): void => {
    if (!typesFor(this.g.partInfo(a.part)).includes(a.type)) a.type = 'fill';
    if (a.by_value && (!this.g.isPos || a.src.startsWith('@') || !BY_VALUE_TYPES.includes(a.type))) a.by_value = false;
    if (parseValRef(a.src) !== null && !VAL_TYPES.includes(a.type)) a.src = '';   // en fast værdi passer kun til tal-animationer
    const fresh = animDefaults(a.type, this.g.srcKind(a), this.g.n);
    const before = wasSrc === undefined ? undefined : animDefaults(a.type, this.g.srcKind({ ...a, src: wasSrc }), this.g.n);
    // Drej pr. position på en omskifter: start med tegningens vinkler i stedet for et gæt
    if (a.type === 'rotate' && this.g.srcKind(a) === 'pos' && this.g.selectorAnglesNow) fresh.angles = [...this.g.selectorAnglesNow];
    // v6.12.6 (Jan: "Efter" forsvandt ved skift til en anden flow-kilde): samme slags kilde (tal → tal) og samme animation →
    // behold det, man har skrevet (før/efter, decimaler, beregning, grænser)
    const sameKind = wasSrc !== undefined && wasSrc !== '' && this.g.srcKind({ ...a, src: wasSrc }) === this.g.srcKind(a);
    if (sameKind) {
      a.params = { ...fresh, ...(a.params ?? {}) };      // egne værdier vinder; standarden udfylder kun det, der mangler
    } else if (!keepSuggestion(wasSrc, a.params, fresh, before)) a.params = fresh;
    // "Gælder i" læser symbolets egen position — den giver ingen mening, når kilden SELV er positionen (eller "pr. værdi"): ryd den (v2.11.1)
    if (!keepsOnly(a.src, this.g.byValue(a), this.g.isPos)) a.only = null;
  };
  moveAnim = (i: number, d: -1 | 1): void => {
    const j = i + d;
    if (j < 0 || j >= this.g.cfg.anims.length) return;
    [this.g.cfg.anims[i], this.g.cfg.anims[j]] = [this.g.cfg.anims[j], this.g.cfg.anims[i]];
  };
  toggleOnly = (a: Anim, j: number): void => {
    const only = a.only ?? this.g.cfg.positions.map(() => true);
    only[j] = !only[j];
    a.only = only.every(Boolean) ? null : only;
  };

  /** Former symbolet har haft, mens guiden er åben, bliver stående i listen. Kaldes ved oprettelsen af komponenten. */
  install(): void {
    $effect(() => { const op = this.g.cfg.op; if (!this.visitedOps.includes(op)) this.visitedOps = [...this.visitedOps, op]; });
  }
}
