// Hjælpefunktioner til siden Rapporter (NY-6) — rene funktioner, testet i reportData.test.ts.

export type ReportKind = 'runtime' | 'operation';
export type ReportPeriod = 'day' | 'week' | 'month';

export const KINDS: { id: ReportKind; label: string; hint: string }[] = [
  { id: 'runtime', label: 'Driftstid', hint: 'Til/fra-tags: driftstimer, starter og kørselslængder (fx pumpe kører)' },
  { id: 'operation', label: 'Drift', hint: 'Analoge tags: min, gennemsnit og maks, samt antal alarmer' },
];
export const PERIODS: { id: ReportPeriod; label: string; hint: string }[] = [
  { id: 'day', label: 'Dag', hint: 'Én række pr. dag (uden datoer: seneste 14 dage)' },
  { id: 'week', label: 'Uge', hint: 'Én række pr. uge, mandag til søndag (uden datoer: seneste 12 uger)' },
  { id: 'month', label: 'Måned', hint: 'Én række pr. måned (uden datoer: seneste 12 måneder)' },
];

export interface ReportTag { name: string; description: string; unit: string; plc: string; decimals: number | null; is_bool: boolean; oldest: number | null }

const NUM = (d: number) => ({ minimumFractionDigits: d, maximumFractionDigits: d });
const DASH = '—';

/** Varighed som "2 t 05 min", "35 min" eller "45 s"; null = ingen data. */
export function fmtDuration(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s)) return DASH;
  const total = Math.round(s);
  if (total < 60) return `${total} s`;
  const minutes = Math.round(s / 60);
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  return `${h} t ${String(minutes % 60).padStart(2, '0')} min`;
}

/** Driftstimer med to decimaler ("2,25"); null = ingen data. */
export function fmtHours(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s)) return DASH;
  return (s / 3600).toLocaleString('da-DK', NUM(2));
}

/** Måleværdi med tagets decimaler (mindst så mange, at en lille værdi ikke bliver 0); null = ingen data. */
export function fmtValue(v: number | null | undefined, decimals: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return DASH;
  const d = Math.max(0, Math.min(6, decimals ?? 1));
  return v.toLocaleString('da-DK', NUM(d));
}

/** Antal (starter, alarmer): heltal; null = ingen data. */
export const fmtCount = (n: number | null | undefined): string => (n === null || n === undefined ? DASH : String(n));

/** Hvor præcise starter og kørselslængder er, når kilden er nedsamplet historik (`precision_s` fra serveren). */
export function accuracyText(precisionS: number): string {
  if (!precisionS) return 'præcis (rå målinger)';
  const w = precisionS >= 3600 ? `${precisionS / 3600} time` : `${precisionS / 60} min`;
  return `driftstimer præcise; starter (mindst) og kørselslængder ± ${w} pr. start/stop (nedsamplet historik)`;
}

/** Kort markering i en tabelcelle fra nedsamplet historik. */
export const APPROX_MARK = '≈';

/** Datadækning i procent ("97 %"); null = ukendt. */
export function fmtCoverage(c: number | null | undefined): string {
  return c === null || c === undefined ? DASH : `${Math.round(c * 100)} %`;
}

/** Datadækning for én periode: kendt tid / (periodens længde til nu). Perioder helt i fremtiden → null. */
export function bucketCoverage(knownS: number, start: number, end: number, now: number): number | null {
  const span = Math.min(end, now) - start;
  return span > 0 ? Math.min(1, knownS / span) : null;
}

/** Forespørgsel til /api/reports/<kind>. Tomme datoer udelades (serveren bruger så de seneste hele perioder). */
export function reportQuery(tags: string[], period: ReportPeriod, from: string, to: string): string {
  const q = [`tags=${tags.map(encodeURIComponent).join(',')}`, `period=${period}`];
  if (from) q.push(`date_from=${encodeURIComponent(from)}`);
  if (to) q.push(`date_to=${encodeURIComponent(to)}`);
  return q.join('&');
}

/** Tags der passer til rapporten (til/fra til Driftstid, ellers analoge) og til søgefeltet (navn eller beskrivelse). */
export function tagsFor(kind: ReportKind, tags: ReportTag[], filter: string): ReportTag[] {
  const needle = filter.trim().toLowerCase();
  return tags.filter((t) => t.is_bool === (kind === 'runtime')
    && (!needle || t.name.toLowerCase().includes(needle) || (t.description ?? '').toLowerCase().includes(needle)));
}

/** Slå et tag til/fra i valget; højst `max` tags (ud over loftet ignoreres det nye). */
export function toggleTag(selected: string[], name: string, max: number): string[] {
  if (selected.includes(name)) return selected.filter((n) => n !== name);
  return selected.length >= max ? selected : [...selected, name];
}

/** Behold kun valgte tags, der stadig findes og passer til rapporten (ved skift mellem Driftstid og Drift). */
export function keepValid(selected: string[], kind: ReportKind, tags: ReportTag[]): string[] {
  const ok = new Set(tags.filter((t) => t.is_bool === (kind === 'runtime')).map((t) => t.name));
  return selected.filter((n) => ok.has(n));
}

/** Datoer: er fra-datoen senest til-datoen? (tom side = ingen begrænsning). Samme form som serveren (ÅÅÅÅ-MM-DD). */
export function rangeError(from: string, to: string): string {
  const iso = /^\d{4}-\d{2}-\d{2}$/;
  if ((from && !iso.test(from)) || (to && !iso.test(to))) return 'Datoerne skal skrives som ÅÅÅÅ-MM-DD';
  if (from && to && from > to) return 'Fra-datoen skal ligge før til-datoen';
  return '';
}

/** Filnavn til CSV-hentningen, fx rapport-driftstid-dag-20261204-0930.csv. */
export function csvFilename(kind: ReportKind, period: ReportPeriod, now: Date): string {
  const p2 = (n: number) => String(n).padStart(2, '0');
  const stamp = `${now.getFullYear()}${p2(now.getMonth() + 1)}${p2(now.getDate())}-${p2(now.getHours())}${p2(now.getMinutes())}`;
  return `rapport-${kind === 'runtime' ? 'driftstid' : 'drift'}-${period}-${stamp}.csv`;
}

/** Overskrift til udskriften. */
export function printTitle(kind: ReportKind, period: ReportPeriod, from: string, to: string, now: Date): string {
  const name = kind === 'runtime' ? 'Driftstidsrapport' : 'Driftsrapport';
  const per = PERIODS.find((p) => p.id === period)?.label.toLowerCase() ?? period;
  const range = from || to ? `${from || '…'} til ${to || 'nu'}` : 'seneste perioder';
  return `${name} pr. ${per}, ${range} (udskrevet ${now.toLocaleString('da-DK')})`;
}
