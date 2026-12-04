// Tjek forbindelser i Tegn (v4.18.0, v6.12.2): beregningerne bag markeringerne og resultatet i menuen — uden DOM og uden tilstand.
// Uddraget af DrawEditor (QA-6); selve tidsstyringen (debounce) og kaldene til tegnemotoren ligger i connCheck.svelte.ts.
import { connectionCheck, planFixes, stackedPairs, unboundPairs, type FixMove, type Graph } from '../signalPath';
import type { ScadaApi } from './editorTypes';

/** En fri rør-ende højst så langt fra et punkt/en anden ende regnes for "tydeligvis skal sidde sammen". */
export const FIX_GAP = 25;

export type ConnMarks = Parameters<ScadaApi['markConnections']>[0];

export interface ConnSummary {
  open: number; isolated: number; drift: number; unbound: number; bound: boolean; names: string[]; stacked: string[];
}

export interface ConnResult {
  marks: ConnMarks;
  moves: FixMove[];
  exempt: Set<string>;
  summary: ConnSummary;
}

const labelOf = (g: Graph, id: string): string => `"${g.nodes.find((x) => x.id === id)?.name || id}"`;

/** Tjekket er slået fra: symboler oven på hinanden vises alligevel (v6.12.2) — det er netop dér, man ikke opdager det. */
export function stackedOnlyMarks(g: Graph): ConnMarks {
  return stackedPairs(g).flatMap(([a, b]) => {
    const msg = `${labelOf(g, a)} og ${labelOf(g, b)} ligger præcis oven på hinanden. Slet det ene (Alt+klik vælger det, der ligger bagved).`;
    return [a, b].map((id) => ({ id, status: 'ok', open: [], stacked: msg, stackedOnly: true }));
  });
}

/** Det fulde tjek: markeringer til tegningen, foreslåede rettelser, udeladte symboler og resultatet til menuen. */
export function fullCheck(g: Graph): ConnResult {
  const items = connectionCheck(g);
  // v6.12.2: symboler oven på hinanden markeres i tegningen (lilla dobbeltramme og "2×") med en forklaring
  const stackedMsg = new Map<string, string>();
  for (const [a, b] of stackedPairs(g)) {
    const msg = `${labelOf(g, a)} og ${labelOf(g, b)} ligger præcis oven på hinanden, og rørene er delt mellem dem. Slet det ene (Alt+klik vælger det, der ligger bagved).`;
    stackedMsg.set(a, msg);
    stackedMsg.set(b, msg);
  }
  const marks = items.map((i) => ({ id: i.id, exempt: i.exempt, status: i.status, open: i.open, openKeys: i.openKeys, ignored: i.ignored,
    ignoredKeys: i.ignoredKeys, drift: i.drift, driftKeys: i.driftKeys, stacked: stackedMsg.get(i.id) ?? '' }));
  const bad = items.filter((i) => i.status !== 'ok');
  return {
    marks,
    moves: planFixes(g, items, FIX_GAP),
    exempt: new Set(items.filter((i) => i.exempt).map((i) => i.id)),
    summary: {
      open: bad.filter((i) => i.status === 'open').length, isolated: bad.filter((i) => i.status === 'isolated').length,
      drift: items.filter((i) => i.drift.length).length, unbound: unboundPairs(g).length,
      bound: g.nodes.some((n) => (n.links ?? []).length > 0), names: bad.slice(0, 30).map((i) => i.name || i.id),
      // v6.12.1: to ens symboler præcis oven på hinanden — forklaringen på "åbne" ender, man ellers ikke kan se
      stacked: stackedPairs(g).map(([a, b]) => [a, b].map((id) => labelOf(g, id)).join(' og ')),
    },
  };
}

/** Påmindelse ved Gem (v6.3.0): antal ubundne forbindelser på en tegning med en pumpe eller gemte forbindelser; ellers 0. */
export function bindReminderCount(g: Graph): number {
  const n = unboundPairs(g).length;
  const relevant = g.nodes.some((x) => x.type === 'pumpe' || (x.links ?? []).length > 0);
  return n && relevant ? n : 0;
}
