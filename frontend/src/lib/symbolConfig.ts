// Symbol-guiden (symbolstandarden): datamodel og ren logik — testet i symbolConfig.test.ts.
// Reference: prototypens `template`, `preset`, `structural`, `activeAt`, `typesFor`, `animDefaults`, `remotePos`.
// Valideringen er serverens (POST …/preview) — her er kun struktur og forslag.

export type Op = 'positions' | 'pulse' | 'entry' | 'view';
export type AnimType = 'fill' | 'stroke' | 'blink' | 'visible' | 'spin' | 'level' | 'opacity' | 'text' | 'rotate' | 'move' | 'flow' | 'flicker' | 'scale' | 'segments';
export type SrcKind = 'pos' | 'bool' | 'num';

export interface Signal { id: string; tag: string; fb: string; write: 'set' | 'pulse'; ms: number; rest: number | null }
export interface Plane { signal: string; values: (number | null)[] }
export interface Anim { part: string; type: AnimType; src: string; params: Record<string, any>; only: boolean[] | null; when?: boolean;
  /** v1.12.0: tagets værdi ER positionsnummeret (0, 1, 2 …) — én værdi pr. position, som med kilden "symbolets position" */
  by_value?: boolean;
  /** v1.13.0: tag-værdien der hører til hver position ("fra-værdi", stigende); tom = værdien er positionsnummeret */
  pos_values?: number[] | null }
/** Animationer der kan have én værdi pr. position (og dermed "pr. værdi" fra et tag) */
export const BY_VALUE_TYPES: AnimType[] = ['fill', 'stroke', 'blink', 'visible', 'spin', 'flicker', 'rotate', 'move', 'flow'];
export type Cmp = '' | 'ge' | 'le' | 'eq';
/** Én indgang til en logikblok: et tag (til/fra, eller et tal sammenlignet med en grænse) eller en tidligere blok (`@L1`). */
export interface LogicInput { src: string; neg: boolean; cmp: Cmp; value: number | null }
/** En logikblok i et ANDET symbol på tegningen, som kan bruges som kilde: `@<symbol>:<blok>`. */
export interface PoolBlock { element: string; symbol: string; id: string; name: string }
export interface LogicBlock { id: string; name: string; op: 'and' | 'or'; inputs: LogicInput[]; invert: boolean }
import { defaultChart, type ChartCfg } from './chartGraphic';
import { KNIV_LUKKET } from './symbols';
import { presetFor } from './library';
import { defaultDirs, leverAnims } from './toggleSwitch';
import { guessState, PUMP_TYPES, type FlowState } from './symbolFlow';

export interface SymbolConfig {
  type: string; op: Op;
  /** Kun passiv visning med positioner (v2.8.0): PLC'ens trin vises ud fra tilbagemeldingerne; symbolet kan ikke betjenes (kun med op = positions) */
  passive?: boolean;
  /** Tilstandsmærket (✓ … ! ?) på Overview (v2.12.0); false = vises ikke */
  badge?: boolean;
  /** NY-7: id på det signal (uden for kontaktplanerne) hvis værdi er driftsarten; tom/udeladt = ingen driftsart. Kun for positioner. */
  mode_signal?: string;
  /** NY-7: 1 betyder auto (standard); false = 1 betyder manuel */
  mode_auto_high?: boolean;
  /** v6.7.0 (design B): `state` = typens tilstand, positionen er; `label` = navnet på tegningen. Har typen tilstande, skal hver position have en (v6.13.1); typer uden tilstande har kun et navn. */
  positions: { label: string; state?: string | null }[]; signals: Signal[]; planes: Plane[]; fault: string;
  display: 'remote' | 'local'; validate_s: number; alarm: '' | 'low' | 'medium' | 'high'; confirm: boolean; pulse_ms: number;
  /** Betjening på tegningen: dialog med valg af position (standard) eller tryk venstre/højre side for at skifte position (v1.11.0) */
  click: 'dialog' | 'step';
  lock: { positions: boolean[]; leave: boolean }; anims: Anim[]; logic: LogicBlock[];
  /** Trendgraf (v0.91.0) — kun for symboler, der viser en graf. */
  chart?: ChartCfg | null;
  /** Flowberegningen (v6.1.0): pumpe, kapacitet, rate/restriktion og åbne veje pr. position. null = standard. */
  flow?: FlowCfg | null;
  /** v6.7.0 (design B): afvigelser fra typens udseende pr. tilstand — resten følger typen */
  state_look?: Record<string, import('./symbolFlow').LookItem[]>;
}
/** Flow-rate eller restriktion (v6.1.0): et tag eller en fast værdi (`@val:0.5`), divideret med `max`; tom = 1. */
export interface FlowSource { src: string; max: number }
/** Portfarver ud fra de åbne veje (v6.3.0): i hver position farves punkterne på en åben vej `open`, de andre `closed`. */
export interface PortColors { open: string; closed: string; anim: 'stroke' | 'fill' }
export interface FlowCfg {
  pump: boolean; capacity: number; rate: FlowSource; restrict: FlowSource; open: string[][] | null;
  /** v6.3.0: flowmåler — et tag med det målte flow; pumperne gennem symbolet skaleres efter målingen. v6.4.0: baseline (lavt og
   *  højt flow) → symbolets flow-niveau 0,00–1,00 (kilden LEVEL) */
  measured?: MeasuredFlow;
  port_colors?: PortColors | null;
}
export const DEFAULT_PORT_COLORS: PortColors = { open: '#2e7d32', closed: '#000000', anim: 'stroke' };
export interface MeasuredFlow { src: string; max?: number; low: number; high: number }
/** Kilden "symbolets flow-niveau" (v6.4.0): det målte flow mellem lavt (0,00) og højt (1,00) flow. */
export const LEVEL = '@flowlevel';
/** Flow-niveauet for en måling (samme regel som backend flow_calc.flow_levels): 0,00 ved lavt flow … 1,00 ved højt. */
export function flowLevel(value: number, low: number, high: number): number | null {
  if (!Number.isFinite(value) || !(high > low)) return null;
  return Math.round(Math.min(1, Math.max(0, (value - low) / (high - low))) * 1000) / 1000;
}
/** Kilden "symbolets flow" (v6.1.0): den beregnede mængde gennem symbolet, l/min. */
export const FLOW = '@flow';
/** v6.12.6 (Jan: et statusfelt med "symbolets flow" viste altid 0 — det ligger ikke i rørnettet): flowet i et ANDET element på
 *  tegningen (en tank, et rør, en pumpe) — "@flow:<element>". Backend: symbols.FLOW_OF. */
export const FLOW_OF = '@flow:';
export const flowOfRef = (element: string): string => `${FLOW_OF}${element}`;
export const parseFlowOf = (src: string): string | null =>
  (typeof src === 'string' && src.startsWith(FLOW_OF) ? src.slice(FLOW_OF.length) : null);
/** v6.9.4: '@pos' = pumpens flow-rate følger dens position (Fra = stop, Til = kører) — kun for pumper med positioner. */
export const RATE_POS = '@pos';
export const flowSourceMode = (s: FlowSource): 'none' | 'tag' | 'val' | 'pos' =>
  (!s.src ? 'none' : s.src === RATE_POS ? 'pos' : s.src.startsWith('@val:') ? 'val' : 'tag');
/**
 * Ny flow-opsætning: en pumpe-type pumper. En ventil med positioner får i hver position de veje, positionens navn nævner
 * ("AB → A", "AB>A" eller blot porten "A"); ellers alle veje.
 */
export function defaultFlow(type: string, positions: string[], ways: string[],
  profile?: { kind?: string; capacity?: number; restrict?: number; ports?: { part?: string }[]; states?: FlowState[] }): FlowCfg {
  const norm = (s: string) => s.replace(/\s+/g, '').replace(/→|->/g, '>').toUpperCase();
  const guess = (label: string): string[] => {
    const l = norm(label);
    const hit = ways.filter((w) => l === norm(w) || l.includes(norm(w)) || l === w.split('>')[1]?.toUpperCase());
    return hit.length ? hit : [...ways];
  };
  // v6.6.0: typens tilstande — positionen får tilstanden med samme navn, ellers samme nummer (position 1 = tilstand 1)
  const byState = (label: string, j: number): string[] => {
    const i = guessState(profile as Parameters<typeof guessState>[0], label, j);
    return i !== null && profile?.states ? [...profile.states[i].open] : guess(label);
  };
  const open = positions.length && ways.length ? positions.map(byState) : null;
  // typens flow-profil (v6.3.0): pumpe/kilde, standard-kapacitet og -restriktion; portfarver, når punkterne har dele
  return { pump: profile?.kind ? profile.kind === 'pump' : PUMP_TYPES.has(type), capacity: profile?.capacity ?? 100,
    // rate og restriktion er faste værdier for symbolet (Jan: givet af dets fysik) — et tag er et tilvalg
    // v6.9.4 (Jan): en pumpe med positioner starter/stopper efter positionen; uden positioner en fast værdi som før
    rate: { src: (profile?.kind ? profile.kind === 'pump' : PUMP_TYPES.has(type)) && positions.length ? RATE_POS : '@val:1', max: 1 }, restrict: { src: `@val:${profile?.restrict ?? 1}`, max: 1 },
    open, measured: { src: '', max: 1, low: 0, high: 100 },
    // portfarverne (v6.3.0) kun, når typens tilstande ikke selv farver portene (v6.7.0)
    port_colors: open && (profile?.ports ?? []).some((p) => p.part) && !(profile?.states ?? []).some((s) => s.look?.length)
      ? { ...DEFAULT_PORT_COLORS } : null };
}
export interface PartInfo { tag: string; line: boolean; pid?: string | null; text?: string }
export interface SymbolInfo extends PartInfo { type: string; name: string | null; parts: Record<string, PartInfo> }

export const POS = '@pos';
/** Animationer der kan være "aktiv/passiv" (v0.72.0) — de til/fra-agtige; de andre følger et tal hele tiden. */
export const WHEN_TYPES: AnimType[] = ['fill', 'stroke', 'blink', 'visible', 'spin', 'flicker', 'flow'];
/** Kilden "Altid til" (v0.71.0): animationen er altid aktiv, uden et tag. */
export const ON = '@on';
/** Kilden "en fast værdi" (v1.4.0): `@val:75` — et tal i stedet for et tag. Kun for tal-animationerne (som serverens VAL_TYPES). */
export const VAL_REF = '@val:';
export const VAL_TYPES: AnimType[] = ['level', 'opacity', 'scale', 'rotate', 'move'];
export const valRef = (n: number): string => `${VAL_REF}${n}`;
export function parseValRef(src: string | undefined | null): number | null {
  if (typeof src !== 'string' || !src.startsWith(VAL_REF)) return null;
  const raw = src.slice(VAL_REF.length);
  const n = Number(raw);
  return raw.trim() !== '' && Number.isFinite(n) ? n : null;
}
/** Kilden "alarm på et tag" (v0.74.0): @alarm:active:<tag> (en alarm er aktiv) eller @alarm:unack:<tag> (ukvitteret). */
export const ALARM_REF = '@alarm:';
export type AlarmKind = 'active' | 'unack';
export const alarmRef = (kind: AlarmKind, tag: string): string => `${ALARM_REF}${kind}:${tag}`;
export function parseAlarmRef(src: string | undefined | null): { kind: AlarmKind; tag: string } | null {
  if (typeof src !== 'string' || !src.startsWith(ALARM_REF)) return null;
  const rest = src.slice(ALARM_REF.length);
  const i = rest.indexOf(':');
  const kind = (i < 0 ? rest : rest.slice(0, i)) as AlarmKind;
  if (kind !== 'active' && kind !== 'unack') return null;
  return { kind, tag: i < 0 ? '' : rest.slice(i + 1) };
}
/** Blafrer: standardfarverne (rød, orange, gul), som flammen skifter tilfældigt imellem (v0.70.0). */
export const FLICKER_PALETTE = ['#ff3b00', '#ff8c1a', '#ffd21a'];
/** Paletten for en Blafrer-animation: altid tre farver — fra `palette`, ellers fra v0.69.0's ene `color`, ellers standard. */
export function flickerPalette(p: Record<string, any>): string[] {
  const given: string[] = Array.isArray(p.palette) ? p.palette.filter((c: unknown) => typeof c === 'string' && c) : [];
  const first = given.length ? given : typeof p.color === 'string' && p.color ? [p.color] : [];
  return [0, 1, 2].map((i) => first[i] ?? (first.length && i > 0 ? FLICKER_PALETTE[i] : FLICKER_PALETTE[i]));
}
export const MAX_POSITIONS = 8, MAX_PLANES = 8, MAX_ANIMS = 12, MAX_LOGIC = 8, MAX_LOGIC_INPUTS = 4;

export const STEPS = ['Symbol', 'Signaler', 'Kontakter', 'Visning', 'Betjening', 'Test og gem'];
export const OP_TXT: Record<Op, string> = { view: 'Kun passiv visning', positions: 'Interaktiv betjening', pulse: 'Trykknap (puls)', entry: 'Setpunkt (indtastning)' };
export const ALARM_TXT: Record<string, string> = { '': 'Nej', low: 'Ja — lav', medium: 'Ja — medium', high: 'Ja — høj' };
export const ANIM_TXT: Record<AnimType, string> = {
  fill: 'Farve', stroke: 'Stregfarve', blink: 'Blink', visible: 'Synlig', spin: 'Roterer', flicker: 'Blafrer', level: 'Niveau',
  opacity: 'Gennemsigtighed', text: 'Værdi', rotate: 'Drej', move: 'Flyt', flow: 'Løbelys', scale: 'Størrelse', segments: 'Segmenter',
};
export const BLINK_TXT: Record<string, string> = { slow: 'Langsom (0,5 Hz)', normal: 'Normal (1 Hz)', fast: 'Hurtig (2 Hz)' };

/** Danske navne på bibliotekets dele (data-hv-pid). Ukendte vises med deres eget navn. */
export const PART_LABEL: Record<string, string> = {
  greb: 'Greb', vippe: 'Vippe', spor: 'Spor', flade: 'Knap', tekst: 'Tekst', vaerdi: 'Værdi', status: 'Status',
  felt: 'Felt', port_a: 'Port A', port_b: 'Port B', port_ab: 'Port AB', motor: 'Motor',
  lampe: 'Lampe', fyld: 'Fyld', soejle: 'Søjle', rotor: 'Rotor', flamme: 'Flamme', viser: 'Viser', skive: 'Skive', pil: 'Pil', loebehjul: 'Løbehjul', hus: 'Hus', spindel: 'Spindel', haandhjul: 'Håndhjul', haandtag: 'Håndtag', kugle: 'Kugle', kegle: 'Kegle', spole: 'Spole', membran: 'Membran', fjeder: 'Fjeder', glas: 'Glas', veksler: 'Veksler', si: 'Si', finner: 'Finner', kniv1: 'Kniv 1', kniv2: 'Kniv 2', kniv3: 'Kniv 3', knop: 'Knop (midterstilling)',
  tilloeb1: 'Tilløbsrør 1', tilloeb2: 'Tilløbsrør 2', midte: 'Midterrør', roer1: 'Rør 1', roer2: 'Rør 2', roer3: 'Rør 3', roer4: 'Rør 4',
};

/** Danske navne på SVG-figurer — til dele uden biblioteksnavn. */
const SHAPE_LABEL: Record<string, string> = {
  rect: 'Rektangel', circle: 'Cirkel', ellipse: 'Ellipse', path: 'Figur', polygon: 'Figur', line: 'Streg', polyline: 'Streg',
  text: 'Tekst', g: 'Gruppe', image: 'Billede', use: 'Kopi',
};

/**
 * Delens navn i guiden. Bibliotekets dele har et navn (data-hv-pid → "Flamme"); andre navngives efter figuren
 * (v0.81.0): "Rektangel", "Cirkel 2", Tekst "STF" — et biblioteksymbols første rektangel er dets "Ramme".
 * Id'et (fx svg_2) står i parentes, så delen kan findes igen (fx under Avanceret i Tegn).
 */
export function partLabel(id: string, info: SymbolInfo | null): string {
  if (id === 'all') return 'Hele symbolet';
  const part = info?.parts[id];
  if (!part) return id;
  if (part.pid) return PART_LABEL[part.pid] ?? part.pid;
  const unnamed = Object.entries(info!.parts).filter(([, p]) => !p.pid);
  let same = unnamed.filter(([, p]) => p.tag === part.tag).map(([k]) => k);
  // et biblioteksymbols første rektangel er dets ramme — de øvrige rektangler nummereres uden den
  const frame = part.tag === 'rect' && info!.type !== 'custom' ? same[0] : undefined;
  if (frame) same = same.slice(1);
  let name: string;
  if (part.tag === 'text' && part.text) name = `Tekst "${part.text}"`;
  else if (id === frame) name = 'Ramme';
  else {
    const base = SHAPE_LABEL[part.tag] ?? 'Del';
    const n = same.indexOf(id) + 1;
    name = same.length > 1 ? `${base} ${n}` : base;
  }
  return `${name} (${id})`;
}

/**
 * Forslag til et nyt symbol ud fra biblioteket (kun når symbolet ikke er konfigureret og ikke kan konverteres).
 * 3-vejs motorventil: to positioner, AB → A og AB → B; AB er altid åben, og A eller B er åben efter positionen.
 * Statusfelt: farven følger et register (vælg tagget i trin 4).
 */
/** Egne symbolers standardopsætning (v3.28.0) — sat af libraryStore, når biblioteket er hentet. */
let ownPresets: Record<string, SymbolConfig | null> = {};
export function setOwnPresets(map: Record<string, SymbolConfig | null>): void {
  ownPresets = map;
}

export function libraryDefault(symbol: SymbolInfo | null): { config: SymbolConfig; note: string } | null {
  if (!symbol) return null;
  const partOf = (pid: string) => Object.entries(symbol.parts).find(([, p]) => p.pid === pid)?.[0];
  if (symbol.type.startsWith('u_')) {
    const cfg = presetFor(ownPresets[symbol.type] ?? null, partOf);
    if (!cfg) return null;
    cfg.type = symbol.type;
    return { config: cfg, note: 'Standardopsætningen fra dit eget symbol i biblioteket. Vælg tags under trin 2 og 4.' };
  }
  const cfg = emptyConfig(symbol.type);
  if (symbol.type === 'trevejs_motorventil' || symbol.type === 'trevejs_motorventil_ab') {
    cfg.positions = [{ label: 'AB → A' }, { label: 'AB → B' }];
    setOp(cfg, 'positions');
    cfg.display = 'local';   // PLC'ens position kræver en tilbagemelding (v2.5.0)
    const OPEN = '#7cc47f', CLOSED = '#ffffff';
    const colors: [string, string[]][] = [['port_a', [OPEN, CLOSED]], ['port_b', [CLOSED, OPEN]], ['port_ab', [OPEN, OPEN]]];
    for (const [pid, cols] of colors) {
      const part = partOf(pid);
      if (part) cfg.anims.push({ part, type: 'fill', src: POS, params: { colors: cols }, only: null });
    }
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: to positioner (AB → A og AB → B) med farver pr. port. Vælg tag under trin 2.' };
  }
  if (symbol.type === 'vippe_onoff' || symbol.type === 'vippe_onoffon') {
    // Klassisk vippekontakt (v0.96.1): grebet vipper op/ned; med midterstilling ses kun knoppen i OFF
    const mid = symbol.type === 'vippe_onoffon';
    cfg.positions = (mid ? ['ON 1', 'OFF', 'ON 2'] : ['OFF', 'ON']).map((label) => ({ label }));
    setOp(cfg, 'positions');
    cfg.planes = [{ signal: cfg.signals[0].id, values: mid ? [1, 0, 2] : [0, 1] }];
    cfg.display = 'local';   // PLC'ens position kræver en tilbagemelding (v2.5.0)
    const greb = partOf('greb'), knop = partOf('knop') ?? null;
    // Grebets stilling pr. position (v0.98.0) — samme opbygning for begge: ON/OFF = Ned, Op; ON/OFF/ON = Op, Midt, Ned
    if (greb) cfg.anims.push(...leverAnims(greb, knop, defaultDirs(cfg.positions.length, knop !== null && mid)));
    return { config: cfg, note: `Forslag fra symbolbiblioteket: ${mid ? 'ON 1 (op), OFF (midt) og ON 2 (ned) — skriver 1, 0 og 2' : 'OFF (ned) og ON (op) — skriver 0 og 1'}. Vælg tagget under trin 2.` };
  }
  if (symbol.type === 'kedel') {
    // Brænderdrift: flammen farves og blafrer (tagget vælges i trin 4)
    const flamme = partOf('flamme');
    if (!flamme) return null;
    cfg.anims.push({ part: flamme, type: 'flicker', src: '', params: animDefaults('flicker', 'bool', 0), only: null });
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: flammen bliver orange og blafrer, når brænderen kører. Vælg drifts-tagget under trin 4.' };
  }
  if (symbol.type === 'kontakt2' || symbol.type === 'kontakt3') {
    // Lukket ved Til (v0.94.0): hver kniv drejer KNIV_LUKKET° om sit hængsel — vælg samme tag for alle knive i trin 4
    for (const pid of ['kniv1', 'kniv2', 'kniv3']) {
      const part = partOf(pid);
      if (part) cfg.anims.push({ part, type: 'rotate', src: '', params: { min: 0, max: 1, angle_min: 0, angle_max: KNIV_LUKKET }, only: null });
    }
    if (!cfg.anims.length) return null;
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: knivene lukker, når tagget er Til. Vælg samme tag (fx kontaktens tilbagemelding) for alle knive under trin 4.' };
  }
  if (symbol.type === 'trendgraf') {
    cfg.chart = defaultChart();
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: en graf over den seneste time. Vælg 1–4 tags under trin 4 (Graf), og slå historik til for dem i trin 6.' };
  }
  if (symbol.type === 'pumpe' || symbol.type === 'doseringspumpe' || symbol.type === 'broend') {
    // Drift (v0.86.0): løbehjulet drejer — pilen står stille og viser retningen
    const hjul = partOf('loebehjul');
    if (!hjul) return null;   // en gammel pumpe uden løbehjul (opdatér med "Erstat med symbol")
    cfg.anims.push({ part: hjul, type: 'spin', src: '', params: animDefaults('spin', 'bool', 0), only: null });
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: løbehjulet drejer, når pumpen kører. Vælg drifts-tagget under trin 4.' };
  }
  if (symbol.type === 'varmepumpe') {
    // Drift: rotoren drejer og lampen bliver grøn — begge fra samme drifts-tag (vælges i trin 4)
    const rotor = partOf('rotor'), lampe = partOf('lampe');
    if (rotor) cfg.anims.push({ part: rotor, type: 'spin', src: '', params: animDefaults('spin', 'bool', 0), only: null });
    if (lampe) cfg.anims.push({ part: lampe, type: 'fill', src: '', params: animDefaults('fill', 'bool', 0), only: null });
    if (!cfg.anims.length) return null;
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: rotoren drejer og lampen bliver grøn, når varmepumpen kører. Vælg drifts-tagget for begge under trin 4.' };
  }
  if (symbol.type === 'segdisplay7' || symbol.type === 'segdisplay11') {
    cfg.anims.push({ part: 'all', type: 'segments', src: '', params: animDefaults('segments', 'num', 0), only: null });
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: displayet viser et tal-tag. Vælg tagget under trin 4 (og evt. decimaler eller en beregning).' };
  }
  if (['tt', 'pt', 'ft', 'lt', 'at'].includes(symbol.type)) {
    // Instrumentboble (v6.16.0): værdien vises i boblen
    const part = partOf('vaerdi');
    if (!part) return null;   // en ældre boble uden værdi-tekst (indsæt den igen fra biblioteket)
    cfg.anims.push({ part, type: 'text', src: '', params: animDefaults('text', 'num', 0), only: null });
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: værdien vises i boblen. Vælg tagget under trin 4 (enhed og decimaler følger tagget).' };
  }
  if (symbol.type === 'statusfelt') {
    const part = partOf('felt');
    if (!part) return null;
    cfg.anims.push({ part, type: 'fill', src: '', params: { ...animDefaults('fill', 'num', 0), off: '#e4e4e4' }, only: null });
    return { config: cfg, note: 'Forslag fra symbolbiblioteket: feltets farve følger et register. Vælg registeret og grænserne under trin 4.' };
  }
  return null;
}

export const isValveType = (type: string): boolean => type === 'trevejs_motorventil' || type === 'trevejs_motorventil_ab';

/**
 * 3-vejs ventil styret af ÉT til/fra-tag: Til = AB → A, Fra = AB → B. Opretter tre farve-animationer (A, B og AB)
 * og erstatter eksisterende animationer på de tre porte. AB er altid åben. Returnerer antal oprettede animationer, eller
 * 0 hvis symbolet ikke har portene, eller -1 hvis der ikke er plads (højst 12 animationer).
 */
export function valveFromTag(cfg: SymbolConfig, symbol: SymbolInfo, tag: string): number {
  const OPEN = '#7cc47f', CLOSED = '#ffffff';
  const wanted: [string, string, string][] = [['port_a', OPEN, CLOSED], ['port_b', CLOSED, OPEN], ['port_ab', OPEN, OPEN]];
  const made: Anim[] = [];
  for (const [pid, on, off] of wanted) {
    const part = Object.entries(symbol.parts).find(([, p]) => p.pid === pid)?.[0];
    if (part) made.push({ part, type: 'fill', src: tag, params: { on, off }, only: null });
  }
  if (!made.length) return 0;
  const kept = cfg.anims.filter((a) => !made.some((m) => m.part === a.part));
  if (kept.length + made.length > MAX_ANIMS) return -1;
  cfg.anims = [...kept, ...made];
  return made.length;
}

/**
 * Hvilke betjeningsformer der giver mening for et bibliotekssymbol (guidens trin 1). Kun en bekvemmelighed i
 * guiden — serveren afviser dem ikke. Symboler der ikke er nævnt (egne tegninger, ukendte typer) får alle fire.
 */
const VIEW: Op[] = ['view'];
const SWITCH: Op[] = ['view', 'positions', 'pulse'];       // tænd/sluk, åbn/luk, start/stop (kommando: Til/Fra eller puls)
const OPS_BY_TYPE: Record<string, Op[]> = {
  // betjeningssymboler: har deres egen form
  trykknap_puls: ['pulse', 'positions'], startstop: ['positions', 'pulse'], vippekontakt: ['positions', 'pulse'],
  omskifter3: ['positions'], omskifter: ['positions'], drejeomskifter: ['positions'], vippe_onoff: ['positions'], vippe_onoffon: ['positions'], automanuel: ['positions'], setpunkt: ['entry'],
  // ventiler: den manuelle betjenes ikke; reguleringsventilen sættes til en åbning; 3-vejs har kun to positioner (AB → A / AB → B)
  ventil: VIEW, trevejsventil: VIEW, kontraventil: VIEW, sikkerhedsventil: VIEW,
  kugleventil: SWITCH, motorventil: SWITCH, magnetventil: SWITCH, regventil: ['view', 'entry'],
  trevejs_motorventil: ['view', 'positions'], trevejs_motorventil_ab: ['view', 'positions'],
  // maskiner og kontakter: start/stop (frekvensomformer også en hastighed)
  trendgraf: VIEW, segdisplay7: VIEW, segdisplay11: VIEW, kontakt2: SWITCH, kontakt3: SWITCH,
  pumpe: SWITCH, motor: SWITCH, ventilator: SWITCH, kontaktor: SWITCH, hovedafbryder: SWITCH, dc_afbryder: SWITCH, ac_afbryder: SWITCH,
  elbillader: SWITCH, frekvensomformer: [...SWITCH, 'entry'],
  // kun visning: rør, fittings, beholdere, målere, lamper og statusfelter, passive el- og solcelledele
  statusfelt: VIEW, lampe: VIEW, signallampe: VIEW, vaerdi: VIEW, tank: VIEW, manometer: VIEW, termometer: VIEW,
  roer_v: VIEW, roer_l: VIEW, boejning90: VIEW, boejning45: VIEW, t_stykke: VIEW, kryds: VIEW, reduktion: VIEW, prop: VIEW,
  flange: VIEW, flowpil: VIEW, filter: VIEW, ekspansion: VIEW, radiator: VIEW, varmeveksler: VIEW, kedel: VIEW,
  varmepumpe: SWITCH,
  genvej_alarmer: VIEW, genvej_trends: VIEW, genvej_energi: VIEW,
  ledning_v: VIEW, ledning_l: VIEW, forbindelse: VIEW, klemme: VIEW, sikring: VIEW, automatsikring: VIEW, jord: VIEW,
  modstand: VIEW, transformer: VIEW, stroemforsyning: VIEW, foeler: VIEW, plc: VIEW, motor3: VIEW, motorvaern: VIEW,
  solpanel: VIEW, solstreng: VIEW, sol: VIEW, inverter: VIEW, hybridinverter: VIEW, mppt: VIEW, batteri: VIEW, batteribank: VIEW,
  spd: VIEW, elmaaler: VIEW, elnet: VIEW, forbrug: VIEW, energipil: VIEW,
};
export const ALL_OPS: Op[] = ['view', 'positions', 'pulse', 'entry'];

/** Betjeningsformer der giver mening for symbolet; `current` (den nuværende) er altid med, så en gemt opsætning aldrig skjules. */
export function allowedOps(type: string, current?: Op): Op[] {
  const list = OPS_BY_TYPE[type] ?? ALL_OPS;
  const out = ALL_OPS.filter((op) => list.includes(op) || op === current);
  return out.length ? out : ALL_OPS;
}

/**
 * Betjeningsformerne i trin 1 (v1.11.1): de der giver mening for symboltypen, plus ALLE former symbolet har haft, mens guiden har været
 * åben (`visited`). Ellers forsvandt fx *Kun visning*, så snart man havde valgt *Positioner* på en omskifter — og man kunne ikke vælge tilbage.
 */
export function opChoices(type: string, current: Op, visited: readonly Op[]): Op[] {
  const allowed = allowedOps(type, current);
  return ALL_OPS.filter((op) => allowed.includes(op) || visited.includes(op));
}

/** Eksemplet "7-trins vælger" giver kun mening for vælgere og egne tegninger — ikke for fx en ventil eller en pumpe. */
export const offersSelectorExample = (type: string): boolean => type === 'custom' || type.startsWith('omskifter') || type === 'drejeomskifter' || type.startsWith('vippe_');

/**
 * Til/fra, tal eller ukendt (ST-variabler kendes først fra live-værdien) ud fra tagets kilde (som backendens tagsource.py):
 * `plc:type:adr[:datatype]`, `plc:rtu:slave:type:adr[:datatype]` og `plc:mbx:board:kanal:slave:type:adr[:datatype]` — typen
 * står længere henne for eksterne kilder (v2.10.2; før blev en ekstern coil/DI regnet som et tal).
 */
export function tagKind(source: string | undefined): 'bool' | 'num' | 'unknown' {
  if (!source) return 'unknown';
  const parts = source.split(':');
  const bus = parts[1];
  const kind = bus === 'rtu' ? parts[3] : bus === 'mbx' ? parts[5] : bus;
  if (kind === 'coil' || kind === 'coils' || kind === 'di') return 'bool';
  if (kind === 'logic' || kind === 'global') return 'unknown';
  return parts[parts.length - 1] === 'bool' ? 'bool' : 'num';
}

export function emptyConfig(type = 'custom'): SymbolConfig {
  return {
    type, op: 'view', passive: false, badge: true, positions: [], signals: [], planes: [], fault: '', display: 'local', validate_s: 5, alarm: 'medium',
    confirm: true, click: 'dialog', pulse_ms: 500, lock: { positions: [], leave: false }, anims: [], logic: [],
  };
}

export function newSignal(cfg: SymbolConfig, tag = '', fb = ''): Signal {
  let i = 1;
  while (cfg.signals.some((s) => s.id === `S${i}`)) i++;
  return { id: `S${i}`, tag, fb, write: 'set', ms: 500, rest: null };
}

/** NY-7: signaler der kan være driftsart — dem uden for kontaktplanerne (driftsarten skiftes for sig, ikke som en position). */
export const modeChoices = (cfg: Pick<SymbolConfig, 'signals' | 'planes'>): Signal[] =>
  cfg.signals.filter((s) => !cfg.planes.some((p) => p.signal === s.id));

export const CMP_TXT: Record<string, string> = { ge: '≥', le: '≤', eq: '=' };

/** `@L1` — animationens kilde er en logikblok (`@pos` er positionen). */
export const isLogicRef = (src: string): boolean => src.startsWith('@') && src !== POS && src !== ON && src !== FLOW && src !== LEVEL && !src.startsWith(ALARM_REF) && !src.startsWith(VAL_REF) && !src.startsWith(FLOW_OF);

export function newBlock(cfg: SymbolConfig): LogicBlock {
  let i = 1;
  while (cfg.logic.some((b) => b.id === `L${i}`)) i++;
  return { id: `L${i}`, name: '', op: 'and', inputs: [{ src: '', neg: false, cmp: '', value: null }, { src: '', neg: false, cmp: '', value: null }], invert: false };
}

/** Fjern en blok; indgange og animationer der brugte den bliver tomme (serveren melder dem som manglende valg). */
export function removeBlock(cfg: SymbolConfig, id: string): void {
  cfg.logic = cfg.logic.filter((b) => b.id !== id);
  for (const b of cfg.logic) for (const i of b.inputs) if (i.src === `@${id}`) i.src = '';
  for (const a of cfg.anims) if (a.src === `@${id}`) a.src = '';
}

/** Blokkens formel som tekst, fx `Pumpe AND NOT Alarm` — til oversigt og test. */
export function describeBlock(b: LogicBlock): string {
  const parts = b.inputs.map((i) => {
    const what = !i.src ? '?' : isLogicRef(i.src) ? i.src.slice(1) : i.cmp ? `${i.src} ${CMP_TXT[i.cmp]} ${i.value ?? '?'}` : i.src;
    return i.neg ? `NOT ${what}` : what;
  });
  const body = parts.join(b.op === 'or' ? ' OR ' : ' AND ');
  return b.invert ? `NOT (${body})` : body;
}

/**
 * Logikblokkene ud fra live-værdier (som serverens `evaluate_logic`): tre-værdi-logik — en afgørende indgang vinder
 * (AND med en Fra = Fra, OR med en Til = Til), ellers er resultatet ukendt (null). `valueOf` giver undefined/null for ukendt.
 */
export function evalLogic(
  blocks: LogicBlock[], valueOf: (tag: string) => unknown, foreign: (ref: string) => boolean | null = () => null,
): Record<string, boolean | null> {
  const out: Record<string, boolean | null> = {};
  for (const b of blocks) {
    const vals = b.inputs.map((i): boolean | null => {
      let v: boolean | null;
      if (isLogicRef(i.src)) v = i.src.includes(':') ? foreign(i.src) : out[i.src.slice(1)] ?? null;   // @symbol:L1 = blok i et andet symbol
      else {
        const raw = valueOf(i.src);
        if (typeof raw === 'boolean') v = raw;
        else if (typeof raw !== 'number' || !Number.isFinite(raw)) v = null;
        else if (!i.cmp || i.value === null) v = raw !== 0;
        else v = i.cmp === 'ge' ? raw >= i.value : i.cmp === 'le' ? raw <= i.value : Math.abs(raw - i.value) <= 1e-9 * Math.max(1, Math.abs(i.value));
      }
      return v === null ? null : i.neg ? !v : v;
    });
    let r: boolean | null;
    if (!vals.length) r = null;
    else if (b.op === 'or') r = vals.some((v) => v === true) ? true : vals.every((v) => v === false) ? false : null;
    else r = vals.some((v) => v === false) ? false : vals.every((v) => v === true) ? true : null;
    out[b.id] = r !== null && b.invert ? !r : r;
  }
  return out;
}

/** Hvilke animationer en del kan have — efter delens geometri (samme regel som serveren). */
export function typesFor(part: PartInfo | undefined): AnimType[] {
  // Segment-display (v2.9.0): hele displayet får én animation, der viser tallet på cifrene
  if ((part as SymbolInfo | undefined)?.type?.startsWith('segdisplay')) return ['segments'];
  const t: AnimType[] = ['fill', 'stroke', 'blink', 'visible', 'spin', 'flicker', 'rotate', 'move', 'opacity', 'scale'];
  if (part?.tag === 'rect') t.push('level');
  if (part?.tag === 'text' || part?.tag === 'tspan') t.push('text');
  if (part?.line) t.push('flow');
  return t;
}

/**
 * Behold et biblioteksforslags indstillinger, når det FØRSTE tag vælges (kilden var tom), og indstillingerne har samme
 * felter som standarden for den nye kilde (v0.94.0). Ellers ville valget af tag nulstille forslaget (fx 32° → 90°).
 * `before`: standarden for den forrige (tomme) kilde — er indstillingerne præcis den, er de ikke et forslag.
 */
export function keepSuggestion(wasSrc: string | undefined, params: Record<string, any>, fresh: Record<string, any>,
  before?: Record<string, any>): boolean {
  if (wasSrc !== '') return false;
  const a = Object.keys(params ?? {}).sort(), b = Object.keys(fresh).sort();
  if (!(a.length > 0 && a.length === b.length && a.every((k, i) => k === b[i]))) return false;
  // Kun et RIGTIGT forslag (eller noget man selv har skrevet): er indstillingerne blot standarden for den forrige kilde
  // (fx Drej valgt før tagget → tal-standard), skal de skifte til den nye kildes standard (v0.97.1)
  return before === undefined || JSON.stringify(params) !== JSON.stringify(before);
}

/** Hastighed på Drej (v0.97.0): sekunder om drejet. `null` = standard (glidende pr. position, ellers med det samme). */
export const GLIDE_SPEEDS: { s: number; label: string }[] = [
  { s: 0, label: 'Med det samme' }, { s: 0.2, label: 'Hurtig (0,2 s)' }, { s: 0.4, label: 'Normal (0,4 s)' },
  { s: 1, label: 'Langsom (1 s)' }, { s: 2, label: 'Meget langsom (2 s)' }, { s: 5, label: 'Ekstra langsom (5 s)' },
];
/** Den hastighed, der gælder nu (også for animationer gemt før v0.97.0). */
export const glideSeconds = (glide: number | null | undefined, byPosition: boolean): number =>
  typeof glide === 'number' ? glide : byPosition ? 0.4 : 0;

/** Standardparametre for en animation ud fra kilden (prototypens animDefaults). */
export function animDefaults(type: AnimType, kind: SrcKind, n: number): Record<string, any> {
  const spread = (lo: number, hi: number) => Array.from({ length: n }, (_, j) => (n > 1 ? Math.round(lo + ((hi - lo) * j) / (n - 1)) : 0));
  switch (type) {
    case 'fill':
    case 'stroke':
      if (kind === 'pos') return { colors: n === 2 ? ['#d6d6d6', '#7cc47f'] : Array.from({ length: n }, () => '#e4e4e4') };
      if (kind === 'bool') return { on: '#2e7d32', off: '#9e9e9e' };
      return { off: '#9e9e9e', thresholds: [{ value: 50, color: '#b26a00' }, { value: 80, color: '#c62828' }] };
    case 'blink':
    case 'visible':
    case 'spin':
    case 'flicker': {
      const base = kind === 'pos' ? { set: Array.from({ length: n }, (_, j) => j > 0) } : kind === 'num' ? { at_least: 50 } : { invert: false };
      if (type === 'flicker') return { ...base, palette: [...FLICKER_PALETTE] };
      return type === 'blink' ? { ...base, speed: 'normal' } : base;
    }
    // Et til/fra-tag (coil) står som 0 og 100, så standardområdet 0–100 passer til både coil og tal
    case 'level':
      return { min: 0, max: 100, direction: 'up' };
    case 'opacity':
      return { min: 0, max: 100 };
    case 'scale':
      return { min: 0, max: 100, size_min: 50, size_max: 150 };
    case 'text':
      return {};
    case 'segments':
      return { zeros: false, align: 'right', on: '#7cc47f', off: '#3d3d3d' };
    case 'rotate':
      if (kind === 'pos') return { angles: spread(-45, 45) };
      return kind === 'bool' ? { min: 0, max: 1, angle_min: 0, angle_max: 90 } : { min: 0, max: 100, angle_min: -120, angle_max: 120 };
    case 'move':
      if (kind === 'pos') return { dxs: Array.from({ length: n }, (_, j) => j * 20), dys: Array.from({ length: n }, () => 0) };
      return kind === 'bool' ? { min: 0, max: 1, dx: 20, dy: 0 } : { min: 0, max: 100, dx: 40, dy: 0 };
    case 'flow': {
      const base = { mode: kind === 'num' ? 'code' : 'onoff', reverse: false, base: '#555555', light: '#8fc8ea', speed: 40, dash: 12,
        arm: '', arm_flow: 'in', dir_tag: '' };
      return kind === 'pos' ? { ...base, dirs: Array.from({ length: n }, (_, j) => (j === 0 ? 0 : 1)) } : base;
    }
  }
}

/**
 * Positionerne er ændret (antal): alle arrays følger med (prototypens `structural`) — planernes celler (nye: Fra for
 * til/fra-signaler, "røres ikke" for registre), låste positioner, "gælder i positionerne" og værdier pr. position.
 */
export function resize(cfg: SymbolConfig, kindOf: (signalId: string) => 'bool' | 'num' | 'unknown'): void {
  const n = cfg.positions.length;
  const fit = <T>(list: T[], fill: (j: number) => T): T[] => Array.from({ length: n }, (_, j) => (j < list.length ? list[j] : fill(j)));
  for (const p of cfg.planes) p.values = fit(p.values, () => (kindOf(p.signal) === 'bool' ? 0 : null));
  cfg.lock.positions = fit(cfg.lock.positions, () => false);
  for (const a of cfg.anims) {
    if (a.only) a.only = fit(a.only, () => true);
    if (Array.isArray(a.pos_values)) {   // nye positioner får fra-værdien én over den forrige
      const pv = a.pos_values;
      a.pos_values = fit(pv, (j) => (pv.length ? pv[pv.length - 1] + (j - pv.length + 1) : j));
    }
    const p = a.params;
    if (Array.isArray(p.colors)) p.colors = fit(p.colors, () => '#e4e4e4');
    if (Array.isArray(p.set)) p.set = fit(p.set, () => false);
    for (const k of ['angles', 'dxs', 'dys', 'dirs']) if (Array.isArray(p[k])) p[k] = fit(p[k], () => 0);
  }
}

/** Skabeloner for kontaktplanerne (prototypens `template`). Signalerne beholdes hvor de passer; tags vælges bagefter. */
export function template(cfg: SymbolConfig, t: 'A' | 'B' | 'C' | 'D'): void {
  const n = cfg.positions.length;
  const ensure = (count: number): Signal[] => {
    while (cfg.signals.length < count) cfg.signals.push(newSignal(cfg));
    return cfg.signals.slice(0, count);
  };
  if (t === 'A') cfg.planes = [{ signal: ensure(1)[0].id, values: cfg.positions.map((_, j) => j) }];
  if (t === 'C') cfg.planes = [{ signal: ensure(1)[0].id, values: cfg.positions.map((_, j) => 1 << j) }];
  if (t === 'B') {
    const sigs = ensure(n);
    cfg.planes = sigs.map((s, i) => ({ signal: s.id, values: cfg.positions.map((_, j) => (i === j ? 1 : 0)) }));
  }
  if (t === 'D') {
    const off = cfg.positions[0]?.label.trim() === '0' ? 0 : 1;   // står første position for 0, tælles fra 0
    const bits = Math.max(1, Math.ceil(Math.log2(n - 1 + off + 1)));
    const sigs = ensure(bits);
    cfg.planes = sigs.map((s, b) => ({ signal: s.id, values: cfg.positions.map((_, j) => ((j + off) >> b) & 1) }));
  }
  for (const s of cfg.signals) if (s.write === 'pulse' && t !== 'A') s.write = 'set';
}

/** Eksemplet "7-trins vælger, dec → bin": 7 positioner, 3 signaler, 3 kontaktplaner (prototypens `preset`). */
export function preset(cfg: SymbolConfig): void {
  cfg.op = 'positions';
  cfg.positions = Array.from({ length: 7 }, (_, j) => ({ label: String(j + 1) }));
  cfg.signals = [];
  template(cfg, 'D');
  cfg.lock = { positions: Array(7).fill(false), leave: false };
  cfg.anims = cfg.anims.filter((a) => a.src !== POS);
}

/** Det position j sætter (prototypens `activeAt`): til/fra-signaler der er Til, og registre med deres værdi. */
/** Tilbagemelding på kontaktplanernes signaler: alle, ingen eller blandet (som serverens `feedback_coverage`, v2.5.1). */
export function feedbackCoverage(cfg: SymbolConfig): 'all' | 'none' | 'mixed' {
  const used = new Set(cfg.planes.map((p) => p.signal));
  const fbs = cfg.signals.filter((s) => used.has(s.id)).map((s) => !!s.fb);
  return fbs.length && fbs.every(Boolean) ? 'all' : fbs.some(Boolean) ? 'mixed' : 'none';
}

/** Har alle signaler i kontaktplanerne en tilbagemelding? Kræves for Vis = PLC'ens position. */
export const hasFeedback = (cfg: SymbolConfig): boolean => feedbackCoverage(cfg) === 'all';

export function activeAt(cfg: SymbolConfig, j: number, kindOf: (signalId: string) => 'bool' | 'num' | 'unknown'): string[] {
  const out: string[] = [];
  for (const p of cfg.planes) {
    const v = p.values[j];
    if (v === null || v === undefined || !cfg.signals.some((s) => s.id === p.signal)) continue;
    if (kindOf(p.signal) === 'bool') {
      if (Number(v) === 1) out.push(p.signal);
    } else out.push(`${p.signal}=${v}`);
  }
  return out;
}

/** Kontaktdiagrammets celle for et til/fra-signal: Til → Fra → røres ikke → Til. */
export const cycleCell = (v: number | null): number | null => (v === 1 ? 0 : v === 0 ? null : 1);

/** Fundet position ud fra live-værdier (som serverens `remote_position`) — til guidens trin 6. */
export function foundPosition(cfg: SymbolConfig, valueOf: (tag: string) => unknown): number | null {
  const sigs = new Map(cfg.signals.map((s) => [s.id, s]));
  const hits: number[] = [];
  for (let j = 0; j < cfg.positions.length; j++) {
    let ok = true, used = 0;
    for (const p of cfg.planes) {
      const s = sigs.get(p.signal);
      const cell = p.values[j];
      if (!s || !(s.tag || s.fb) || (s.write === 'pulse' && !s.fb) || cell === null || cell === undefined) continue;
      used++;
      const v = valueOf(s.fb || s.tag);
      const n = typeof v === 'boolean' ? (v ? 1 : 0) : typeof v === 'number' ? v : NaN;
      if (Math.abs(n - Number(cell)) > 1e-6) ok = false;
    }
    if (ok && used) hits.push(j);
  }
  return hits.length === 1 ? hits[0] : null;
}

/**
 * Tilbagemeldinger hvis live-værdi ikke passer til kontaktplanen (guidens trin 6): til/fra-kommando men tilbagemelding
 * med et andet tal end 0/1, eller tal-kommando men tilbagemelding der er til/fra. Fanger bl.a. ST-variabler, hvis type
 * først kendes live, og statusord. Signaler uden værdi endnu springes over.
 */
export function feedbackMismatch(cfg: SymbolConfig, valueOf: (tag: string) => unknown,
                                 kindOf: (tag: string) => 'bool' | 'num' | 'unknown'): string[] {
  const out: string[] = [];
  for (const s of cfg.signals) {
    if (!s.tag || !s.fb || s.write === 'pulse' || !cfg.planes.some((p) => p.signal === s.id)) continue;
    const v = valueOf(s.fb);
    if (v === undefined || v === null) continue;
    const cmd = kindOf(s.tag);
    if (cmd === 'bool' && typeof v === 'number' && v !== 0 && v !== 1)
      out.push(`${s.id}: kommandoen ${s.tag} er til/fra, men tilbagemeldingen ${s.fb} er ${v} — den skal være 0 eller 1, ellers findes positionen ikke.`);
    else if (cmd === 'num' && typeof v === 'boolean')
      out.push(`${s.id}: kommandoen ${s.tag} er et tal, men tilbagemeldingen ${s.fb} er til/fra — den kan kun matche værdierne 0 og 1.`);
  }
  return out;
}

/** Skift betjeningsform (prototypens `setOp`): nulstil det der ikke giver mening for den nye form. */
export function setOp(cfg: SymbolConfig, op: Op): void {
  const wasPassive = !!cfg.passive;
  cfg.op = op;
  cfg.passive = false;
  if (wasPassive) { cfg.confirm = true; cfg.alarm = 'medium'; cfg.display = 'local'; }   // passiv visning har ryddet dem — et symbol der skriver skal have standardsikringen
  if (op === 'positions') {
    if (cfg.positions.length < 2) cfg.positions = [{ label: 'Fra' }, { label: 'Til' }];
    if (!cfg.signals.length) cfg.signals = [newSignal(cfg)];
    if (!cfg.planes.length) cfg.planes = [{ signal: cfg.signals[0].id, values: cfg.positions.map((_, j) => (j === 0 ? 0 : 1)) }];
    cfg.lock.positions = cfg.positions.map((_, j) => cfg.lock.positions[j] ?? false);
  } else {
    cfg.mode_signal = '';   // driftsart (NY-7) hører kun til positioner
    cfg.positions = [];
    cfg.planes = [];
    cfg.lock = { positions: [], leave: false };
    cfg.signals = op === 'view' ? [] : [cfg.signals[0] ?? newSignal(cfg)].map((s) => ({ ...s, fb: '', write: 'set', rest: null }));
    cfg.anims = cfg.anims.filter((a) => a.src !== POS).map((a) => ({ ...a, only: null }));
  }
}

/**
 * Kun passiv visning med positioner (v2.8.0): slå til/fra. Til: symbolet får positioner, kommando-tags rykker over som
 * tilbagemelding (de læses stadig), og alt der hører til betjening ryddes. Serveren tømmer selv kommando-tags og kræver en tilbagemelding. Fra: tilbage til almindelig visning.
 */
export function setPassive(cfg: SymbolConfig, on: boolean): void {
  if (!on) { setOp(cfg, 'view'); return; }
  setOp(cfg, 'positions');
  cfg.passive = true;
  cfg.mode_signal = '';   // passiv visning kan ikke betjenes — ingen driftsart
  for (const s of cfg.signals) { s.fb = s.fb || s.tag; s.tag = ''; s.write = 'set'; s.rest = null; }
  cfg.display = 'remote';
  cfg.click = 'dialog';
  cfg.confirm = false;
  cfg.fault = '';
  cfg.alarm = '';
  cfg.lock = { positions: cfg.positions.map(() => false), leave: false };
}

/**
 * Bevares "Gælder i" (`only`) efter et skift af kilde? Den læser symbolets egen position, så den giver kun mening for en
 * anden kilde end positionen (og ikke "pr. værdi") på et symbol med positioner (v2.11.1; før blev den stående og gjaldt skjult).
 */
export const keepsOnly = (src: string, byValue: boolean, isPos: boolean): boolean => isPos && src !== POS && !byValue;
