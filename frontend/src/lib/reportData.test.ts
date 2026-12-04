import { describe, expect, it } from 'vitest';
import {
  accuracyText, bucketCoverage, csvFilename, fmtCount, fmtCoverage, fmtDuration, fmtHours, fmtValue, keepValid, printTitle, rangeError, reportQuery,
  tagsFor, toggleTag, type ReportTag,
} from './reportData';

const tag = (name: string, is_bool: boolean, description = ''): ReportTag =>
  ({ name, description, unit: '', plc: 'plc1', decimals: 1, is_bool, oldest: null });
const TAGS = [tag('Pumpe1', true, 'Hovedpumpe'), tag('Pumpe2', true), tag('Niveau', false, 'Tankniveau'), tag('Temp', false)];

describe('rapporttal', () => {
  it('varighed: sekunder, minutter og timer med to-cifrede minutter; ingen data er en tankestreg', () => {
    expect(fmtDuration(0)).toBe('0 s');
    expect(fmtDuration(45)).toBe('45 s');
    expect(fmtDuration(35 * 60)).toBe('35 min');
    expect(fmtDuration(2 * 3600 + 5 * 60)).toBe('2 t 05 min');
    expect(fmtDuration(59.7 * 60)).toBe('1 t 00 min');          // afrunding til hele minutter, aldrig "60 min"
    expect(fmtDuration(null)).toBe('—');
    expect(fmtDuration(undefined)).toBe('—');
  });
  it('driftstimer med decimalkomma; 0 er et tal, ingen data er en tankestreg', () => {
    expect(fmtHours(9000)).toBe('2,50');
    expect(fmtHours(0)).toBe('0,00');
    expect(fmtHours(null)).toBe('—');
  });
  it('måleværdi: tagets decimaler, 0 vises som 0, ingen data som tankestreg', () => {
    expect(fmtValue(12.34, 1)).toBe('12,3');
    expect(fmtValue(0, 1)).toBe('0,0');
    expect(fmtValue(-3.5, 0)).toBe('-4');
    expect(fmtValue(1.2345, null)).toBe('1,2');
    expect(fmtValue(null, 1)).toBe('—');
    expect(fmtCount(0)).toBe('0');
    expect(fmtCount(null)).toBe('—');
  });
  it('nøjagtighed og datadækning', () => {
    expect(accuracyText(0)).toMatch(/præcis/);
    expect(accuracyText(600)).toMatch(/± 10 min/);
    expect(accuracyText(3600)).toMatch(/± 1 time/);
    expect(fmtCoverage(0.974)).toBe('97 %');
    expect(fmtCoverage(null)).toBe('—');
    expect(bucketCoverage(43200, 0, 86400, 1e9)).toBe(0.5);
    expect(bucketCoverage(43200, 0, 86400, 43200)).toBe(1);         // dagen er kun halvt gået: dækning regnes til nu
    expect(bucketCoverage(0, 100, 200, 50)).toBeNull();              // perioden ligger i fremtiden
  });
});

describe('valg og forespørgsel', () => {
  it('forespørgslen udelader tomme datoer og koder tagnavne', () => {
    expect(reportQuery(['A', 'B C'], 'day', '', '')).toBe('tags=A,B%20C&period=day');
    expect(reportQuery(['A'], 'week', '2026-11-01', '2026-11-30')).toBe('tags=A&period=week&date_from=2026-11-01&date_to=2026-11-30');
    expect(reportQuery(['A'], 'month', '', '2026-11-30')).toBe('tags=A&period=month&date_to=2026-11-30');
  });
  it('tag-listen følger rapporttypen og søgningen (navn eller beskrivelse, uanset store/små bogstaver)', () => {
    expect(tagsFor('runtime', TAGS, '').map((t) => t.name)).toEqual(['Pumpe1', 'Pumpe2']);
    expect(tagsFor('operation', TAGS, '').map((t) => t.name)).toEqual(['Niveau', 'Temp']);
    expect(tagsFor('runtime', TAGS, 'HOVED').map((t) => t.name)).toEqual(['Pumpe1']);
    expect(tagsFor('operation', TAGS, ' temp ').map((t) => t.name)).toEqual(['Temp']);
  });
  it('valg: til/fra, og loftet stopper nye tags uden at ændre de gamle', () => {
    expect(toggleTag([], 'A', 2)).toEqual(['A']);
    expect(toggleTag(['A'], 'A', 2)).toEqual([]);
    expect(toggleTag(['A', 'B'], 'C', 2)).toEqual(['A', 'B']);
    expect(toggleTag(['A', 'B'], 'B', 2)).toEqual(['A']);
  });
  it('skift af rapporttype beholder kun tags, der passer (og findes)', () => {
    expect(keepValid(['Pumpe1', 'Niveau', 'Væk'], 'runtime', TAGS)).toEqual(['Pumpe1']);
    expect(keepValid(['Pumpe1', 'Niveau'], 'operation', TAGS)).toEqual(['Niveau']);
  });
  it('datointerval: tomt er i orden, forkert format og omvendt rækkefølge afvises', () => {
    expect(rangeError('', '')).toBe('');
    expect(rangeError('2026-11-01', '')).toBe('');
    expect(rangeError('2026-11-01', '2026-11-01')).toBe('');
    expect(rangeError('2026-11-02', '2026-11-01')).toMatch(/før til-datoen/);
    expect(rangeError('1. nov', '')).toMatch(/ÅÅÅÅ-MM-DD/);
  });
  it('CSV-filnavnet har rapport, opløsning og tidspunkt', () => {
    expect(csvFilename('runtime', 'week', new Date(2026, 11, 4, 9, 5))).toBe('rapport-driftstid-week-20261204-0905.csv');
    expect(csvFilename('operation', 'day', new Date(2026, 0, 2, 13, 30))).toBe('rapport-drift-day-20260102-1330.csv');
  });
  it('udskriftens overskrift nævner rapport, opløsning og periode', () => {
    const t = printTitle('runtime', 'week', '2026-11-01', '', new Date(2026, 11, 4, 9, 30));
    expect(t).toMatch(/^Driftstidsrapport pr. uge, 2026-11-01 til nu \(udskrevet /);
    expect(printTitle('operation', 'day', '', '', new Date())).toMatch(/^Driftsrapport pr. dag, seneste perioder/);
  });
});
