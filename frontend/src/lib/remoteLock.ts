// NY-12: lokal/fjern-spærring — rene hjælpefunktioner (ingen DOM, intet netværk), testet i remoteLock.test.ts.
// Serveren håndhæver spærringen (423 på alle skrivestier); her er kun visningen: indikator i topbjælken, grå betjening med forklaring.
// ISA-101: neutral visning med tekst — ikke farvestærk alarm. Spærringen er en driftstilstand, ikke en fejl.
import type { PlcSummary, TagMeta } from './api';

export const SOURCE_TEXT: Record<string, string> = {
  all: 'spærret for hele anlægget',
  manual: 'spærret manuelt',
  local: 'lokal betjening (signal fra PLC\'en)',
};

export interface LockChip { label: string; title: string; count: number }

const plcName = (key: string, plcs: Record<string, PlcSummary>): string => (plcs[key]?.name || '').trim() || key;

/** De PLC'er (nøgle) hvor fjernbetjening er spærret. */
export function lockedPlcs(plcs: Record<string, PlcSummary> | null | undefined): string[] {
  return Object.entries(plcs ?? {}).filter(([, p]) => p?.remote?.locked === true).map(([k]) => k);
}

/** Indikatoren i topbjælken; null = intet er spærret (og så vises intet). Tekst, ikke kun farve. */
export function lockChip(plcs: Record<string, PlcSummary> | null | undefined): LockChip | null {
  const keys = lockedPlcs(plcs);
  if (!keys.length) return null;
  const all = plcs ?? {};
  const total = Object.keys(all).length;
  const local = keys.some((k) => all[k]?.remote?.sources.includes('local'));
  const label = keys.length === total && total > 1
    ? (local ? 'Fjern spærret · lokal' : 'Fjern spærret')
    : total === 1 ? (local ? 'Lokal betjening' : 'Fjern spærret') : `Fjern spærret · ${keys.length}/${total}`;
  const lines = keys.map((k) => `${plcName(k, all)}: ${all[k]!.remote!.text}`);
  return { label, count: keys.length, title: ['Fjernbetjening er spærret — betjening fra SCADA er ikke mulig:', ...lines].join('\n') };
}

/** Hvorfor betjening af en PLC er spærret (tom = ikke spærret). */
export function plcLockText(plcs: Record<string, PlcSummary> | null | undefined, key: string): string {
  const r = plcs?.[key]?.remote;
  return r?.locked === true ? r.text || 'Fjernbetjening er spærret' : '';
}

/** Hvorfor en betjening, der skriver til disse tags, er spærret: den første spærrede PLC giver teksten. '' = ikke spærret.
 *  Et tag uden kendt PLC (ældre server) spærres ikke her — serveren afviser alligevel (423) med den specifikke tekst. */
export function remoteReason(plcs: Record<string, PlcSummary> | null | undefined, tags: Record<string, Pick<TagMeta, 'plc'>>,
  names: Array<string | undefined | null>): string {
  for (const n of names) {
    if (!n) continue;
    const plc = tags[n]?.plc;
    const text = plc ? plcLockText(plcs, plc) : '';
    if (text) return text;
  }
  return '';
}

/** Som `remoteReason`, men som spærre-besked i dialogerne (samme form som `operateBlock`). */
export function remoteBlock(plcs: Record<string, PlcSummary> | null | undefined, tags: Record<string, Pick<TagMeta, 'plc'>>,
  names: Array<string | undefined | null>): string {
  const text = remoteReason(plcs, tags, names);
  return text ? `Betjening er spærret: ${text}` : '';
}
