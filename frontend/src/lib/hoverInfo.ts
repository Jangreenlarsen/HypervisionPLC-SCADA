// NY-14: indholdet i hover-boksen over et symbol på Overview. Ren funktion — ingen DOM, intet netværk. Den bruger kun de data, Overview
// allerede har fået fra serveren (tegningens bindinger, tag-metadata, live-cachen, alarmer og PLC-status), så brugerens scope
// (tegninger, PLC'er) respekteres uden ekstra kald. Kun læsning.
import { positionLabel } from './actions';
import { formatValue } from './animate';
import { alarmPriorityText, alarmTypeText } from './alarmType';
import { bindingTags } from './canvas';
import type { Alarm, Binding, LiveValue, PlcSummary, TagMeta } from './api';
import { remoteReason } from './remoteLock';
import { bindingBlock, connectionBlock, operateBlock } from './safeOperate';
import { isOperable, STATE_TXT, type SignalTag, type SymbolState, type SymbolView } from './symbolUi';

export const MAX_TAGS = 12;
export const MAX_ALARMS = 4;

export interface HoverTag {
  name: string;
  description: string;
  value: string;
  quality: LiveValue['quality'];
  qualityText: string;
  /** "for 3 s siden" — null når tidspunktet ikke kendes */
  age: string | null;
  /** Tagget rolle i symbolets opsætning: "PLC tag kommando", "PLC tag kommando tilbagemelding", "PLC tag fejl tilbagemelding" — ellers "PLC tag" */
  label: string;
  /** Lille overskrift over gruppen (signalets navn, "Fejl" eller "Øvrige tags"); tom = ingen */
  group: string;
}

const ROLE_LABEL: Record<SignalTag['role'], string> = {
  cmd: 'PLC tag kommando', fb: 'PLC tag kommando tilbagemelding', fault: 'PLC tag fejl tilbagemelding',
};
export interface HoverAlarm { key: string; tag: string; level: string; type: string; priority: string; stateText: string; unacked: boolean; message: string }
export interface HoverPlc { key: string; name: string; stateText: string; ok: boolean }

/** Hvorfor symbolet ikke kan betjenes (null = kan betjenes eller åbner noget). */
export type NoOperateReason =
  | 'drawing-disabled' | 'passive' | 'no-operation' | 'no-right' | 'server-offline' | 'remote-locked' | 'plc-offline' | 'tag-readonly' | 'bad-quality';
export interface HoverOperation { can: boolean; reason: NoOperateReason | null; text: string }

export interface HoverContent {
  element: string;
  title: string;
  description: string;
  /** Symbolets position og tilstand ("Auto · Bekræftet"); null for andet end positionssymboler */
  symbolStatus: string | null;
  tags: HoverTag[];
  moreTags: number;
  plcs: HoverPlc[];
  alarms: HoverAlarm[];
  moreAlarms: number;
  operation: HoverOperation;
}

export interface HoverInput {
  element: string;
  /** Symbolets navn (data-hv-name); tomt = elementets id vises */
  name: string;
  description: string;
  /** Elementets eget id og alle ids under det: bindinger på delene hører til symbolet */
  members: string[];
  bindings: Binding[];
  tags: Record<string, TagMeta>;
  values: Record<string, LiveValue>;
  alarms: Alarm[];
  plcs: Record<string, PlcSummary>;
  symbol?: SymbolView;
  canOperate: boolean;
  connected: boolean;
  drawingDisabled: boolean;
  /** Nu i millisekunder (til alder på værdien) */
  now: number;
}

const QUALITY_TEXT: Record<string, string> = { good: 'frisk', comm_error: 'kommunikationsfejl', bad: 'dårlig', unknown: 'ukendt' };
const PLC_STATE_TEXT: Record<string, string> = { ok: 'ok', connected: 'ok', connecting: 'henter', stopped: 'stoppet', error: 'fejl' };
const ALARM_STATE_TEXT: Record<string, string> = {
  active_unack: 'aktiv, ikke kvitteret', active_ack: 'aktiv, kvitteret', rtn_unack: 'ophørt, ikke kvitteret',
};
const PRIO_RANK: Record<string, number> = { high: 0, medium: 1, low: 2 };

/** "3 s", "5 min", "2 t" — null for et ukendt tidspunkt (ts 0 = intet modtaget). `ts` er serverens tid i sekunder. */
export function ageText(ts: number | undefined, nowMs: number): string | null {
  if (typeof ts !== 'number' || !Number.isFinite(ts) || ts <= 0) return null;
  const s = Math.max(0, Math.round(nowMs / 1000 - ts));
  if (s < 2) return 'lige nu';
  if (s < 60) return `for ${s} s siden`;
  if (s < 3600) return `for ${Math.floor(s / 60)} min siden`;
  if (s < 86400) return `for ${Math.floor(s / 3600)} t siden`;
  return `for ${Math.floor(s / 86400)} d siden`;
}

const uniq = <T,>(xs: T[]): T[] => [...new Set(xs)];
const uniqBy = <T,>(xs: T[], key: (x: T) => string): T[] => {
  const seen = new Set<string>();
  return xs.filter((x) => { const k = key(x); if (seen.has(k)) return false; seen.add(k); return true; });
};

/** Bindinger der hører til symbolet: på selve elementet, på dets dele, eller dannet af en symbol-konfiguration for det. */
export function bindingsOf(bindings: Binding[], element: string, members: string[]): Binding[] {
  const own = new Set([element, ...members]);
  return bindings.filter((b) => own.has(b.element) || b.symbol === element);
}

/** Alle element-ids der har en binding (eller er et symbol dannet af en konfiguration) — bygges én gang pr. tegning. */
export function boundElements(bindings: Binding[]): Set<string> {
  const bound = new Set<string>();
  for (const b of bindings) { bound.add(b.element); if (b.symbol) bound.add(b.symbol); }
  return bound;
}

/** Interne værdier der ikke er PLC-tags: symbolets tilstand (`sym:`), flowberegning (`flow:`, `flowp:`, `flowlvl:`), `path:` og `@`-kilder. */
export const isInternalTag = (name: string): boolean => /^(sym|flow|flowp|flowlvl|path):/.test(name) || name.startsWith('@');

/**
 * Hvilket element boksen gælder for. Et konfigureret symbol vinder over dets dele (samme opslag som et klik: den første forfader der er
 * et symbol), så hover på en del af symbolet giver hele symbolet. Ellers den første forfader der har bindinger eller et navn.
 */
export function pickHoverElement(
  chain: { id: string; name: string }[], bound: Set<string>, symbols: Record<string, SymbolView>, descriptions: Record<string, string>,
): string | null {
  for (const c of chain) if (c.id && symbols[c.id]) return c.id;
  for (const c of chain) {
    if (!c.id) continue;
    if (symbols[c.id] || bound.has(c.id) || c.name.trim() || (descriptions[c.id] ?? '').trim()) return c.id;
  }
  return null;
}

function tagOf(name: string, input: HoverInput, binds: Binding[], label: string, group: string): HoverTag {
  const meta = input.tags[name];
  const live = input.values[name];
  const click = binds.find((b) => b.tag === name && b.anim === 'click:select');
  const any = binds.find((b) => b.tag === name && (b.params?.true_text || b.params?.false_text));
  const params = any ? { true_text: any.params.true_text, false_text: any.params.false_text } : {};
  let value = '—';
  if (live && live.value !== null && live.value !== undefined) {
    value = (click ? positionLabel(click.params, live.value) : null) ?? formatValue(live.value, meta, params);
  }
  const quality = live?.quality ?? 'unknown';
  return {
    name, description: (meta?.description ?? '').trim(), value, quality,
    qualityText: QUALITY_TEXT[quality] ?? quality, age: live ? ageText(live.ts, input.now) : null, label, group,
  };
}

function plcName(key: string, plcs: Record<string, PlcSummary>): string {
  return (plcs[key]?.name || '').trim() || key;
}
const plcOk = (key: string, plcs: Record<string, PlcSummary>): boolean => {
  const s = plcs[key]?.state;
  return s === 'ok' || s === 'connected';
};

/** Kan symbolet betjenes — og ellers hvorfor ikke. Samme regler som Overview bruger ved et klik (rolle, forbindelse, kvalitet). */
export function operationOf(input: HoverInput, binds: Binding[]): HoverOperation {
  const no = (reason: NoOperateReason, text: string): HoverOperation => ({ can: false, reason, text });
  const sym = input.symbol;
  const clicks = binds.filter((b) => b.anim.startsWith('click:') && b.anim !== 'click:goto');
  const goto = binds.some((b) => b.anim === 'click:goto');
  const symOp = !!sym && isOperable(sym);
  if (input.drawingDisabled) return no('drawing-disabled', 'Kan ikke betjenes: tegningen er deaktiveret (offline)');
  if (!clicks.length && !symOp) {
    if (sym?.passive) return no('passive', 'Kan ikke betjenes: kun visning (passivt symbol)');
    if (goto) return { can: true, reason: null, text: 'Klik for at gå til en anden tegning' };
    if (sym?.chart?.tags?.length) return { can: true, reason: null, text: 'Klik for at se trendgrafen' };
    return no('no-operation', 'Kan ikke betjenes: kun visning, ingen betjening sat op');
  }
  if (!input.canOperate) return no('no-right', 'Kan ikke betjenes: kræver rollen operatør');
  if (!input.connected) return no('server-offline', 'Kan ikke betjenes: forbindelsen til SCADA-serveren er afbrudt');
  // Tags der skrives til: klik-bindingernes, og et setpunkt-symbols eget tag
  const opTags = uniq([...clicks.map((b) => b.tag), ...(symOp && sym?.op === 'entry' && sym.tag ? [sym.tag] : [])].filter(Boolean));
  // NY-12: lokal/fjern-spærring — hele symbolets skrivetags (signaler og driftsart med), ikke kun de viste
  const locked = remoteReason(input.plcs, input.tags,
    [...opTags, ...(symOp ? [sym?.tag, sym?.mode?.tag, ...(sym?.signal_tags ?? []).map((t) => t.tag)] : [])]);
  if (locked) return no('remote-locked', `Kan ikke betjenes: ${locked}`);
  for (const t of opTags) {
    const plc = input.tags[t]?.plc;
    if (plc && input.plcs[plc] && !plcOk(plc, input.plcs)) {
      return no('plc-offline', `Kan ikke betjenes: PLC ${plcName(plc, input.plcs)} er ikke i drift (${PLC_STATE_TEXT[input.plcs[plc].state] ?? input.plcs[plc].state})`);
    }
  }
  const ro = opTags.filter((t) => input.tags[t]?.writable === false);
  if (opTags.length && ro.length === opTags.length) return no('tag-readonly', `Kan ikke betjenes: tagget ${ro[0]} kan ikke skrives`);
  // Mindst én handling skal kunne udføres. Symboler: forbindelsen (setpunkt også en frisk værdi); klik-bindinger: som ved klik
  const blocks: string[] = [];
  if (symOp) blocks.push(sym?.op === 'entry' && sym.tag ? operateBlock(input.connected, input.values[sym.tag]) : connectionBlock(input.connected));
  for (const b of clicks) blocks.push(bindingBlock(b.anim, input.connected, input.values[b.tag]));
  if (blocks.every((x) => x)) {
    const why = blocks[0].replace(/^Betjening er spærret: /, '').replace(/\.$/, '');
    return no('bad-quality', `Kan ikke betjenes: ${why.charAt(0).toLowerCase()}${why.slice(1)}`);
  }
  return { can: true, reason: null, text: 'Kan betjenes (klik)' };
}

/** Alt boksen viser for ét symbol. */
export function buildHoverInfo(input: HoverInput): HoverContent {
  const binds = bindingsOf(input.bindings, input.element, input.members);
  const sym = input.symbol;
  const allNames = uniq([
    ...binds.flatMap((b) => bindingTags(b)),
    ...(sym?.tag ? [sym.tag] : []),
    ...(sym?.signal_tags ?? []).map((t) => t.tag),
  ].filter(Boolean));
  // Symbolets opsætning først, pr. signal (kommando, tilbagemelding) og fejl — med rollen som etiket; derefter øvrige tags uden dubletter
  const roleTags = uniqBy((sym?.signal_tags ?? []).filter((t) => t.tag && !isInternalTag(t.tag)), (t) => t.tag);
  const many = new Set(roleTags.filter((t) => t.role !== 'fault').map((t) => t.signal)).size > 1;
  const groupOf = (t: SignalTag): string => (!many ? '' : t.role === 'fault' ? 'Fejl' : t.label);
  const inRoles = new Set(roleTags.map((t) => t.tag));
  const others = allNames.filter((n) => !isInternalTag(n) && !inRoles.has(n));   // symbolets interne tilstands-tag er ikke et PLC-tag
  const names = [...roleTags.map((t) => t.tag), ...others];
  const all = [
    ...roleTags.map((t) => ({ name: t.tag, label: ROLE_LABEL[t.role] ?? 'PLC tag', group: groupOf(t) })),
    ...others.map((n) => ({ name: n, label: 'PLC tag', group: roleTags.length ? 'Øvrige tags' : '' })),
  ];
  const tags = all.slice(0, MAX_TAGS).map((t) => tagOf(t.name, input, binds, t.label, t.group));

  // PLC'er: dem symbolets tags kommer fra (alle tags, ikke kun de viste)
  const plcKeys = uniq(names.map((n) => input.tags[n]?.plc ?? '').filter(Boolean));
  const plcs = plcKeys.map((key): HoverPlc => {
    const state = input.plcs[key]?.state;
    return { key, name: plcName(key, input.plcs), stateText: state ? PLC_STATE_TEXT[state] ?? state : 'ukendt', ok: plcOk(key, input.plcs) };
  });

  // Alarmer på symbolets tags — og på dets pseudo-tags (symbolalarmer: afvigelse, fejl)
  const alarmTags = new Set([...allNames, ...(sym?.pseudo ? Object.values(sym.pseudo) : []), ...(sym?.fault ? [sym.fault] : [])]);
  const hits = input.alarms
    .filter((a) => a.tag && alarmTags.has(a.tag))
    .sort((a, b) => Number(b.state === 'active_unack') - Number(a.state === 'active_unack') || (PRIO_RANK[a.priority] ?? 3) - (PRIO_RANK[b.priority] ?? 3));
  const alarms = hits.slice(0, MAX_ALARMS).map((a): HoverAlarm => ({
    key: a.key, tag: a.tag, level: a.level, type: alarmTypeText(a.level), priority: alarmPriorityText(a.priority),
    stateText: ALARM_STATE_TEXT[a.state] ?? a.state, unacked: a.state === 'active_unack' || a.state === 'rtn_unack', message: a.message,
  }));

  let symbolStatus: string | null = null;
  if (sym?.op === 'positions' && sym.pseudo) {
    const pos = input.values[sym.pseudo.pos]?.value;
    const label = typeof pos === 'number' ? sym.labels[pos] : undefined;
    const state = input.values[sym.pseudo.state]?.value as SymbolState | undefined;
    const st = state && state in STATE_TXT ? STATE_TXT[state] : STATE_TXT.unknown;
    symbolStatus = `${label ?? 'ingen position'} · ${st}`;
  }

  return {
    element: input.element,
    title: input.name.trim() || input.element,
    description: input.description.trim(),
    symbolStatus,
    tags, moreTags: Math.max(0, names.length - tags.length),
    plcs,
    alarms, moreAlarms: Math.max(0, hits.length - alarms.length),
    operation: operationOf(input, binds),
  };
}
