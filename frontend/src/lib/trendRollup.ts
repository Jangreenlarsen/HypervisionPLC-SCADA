// Nedsamplet trend-historik (NY-5): kortere opbevaring sletter data — brugeren skal bekræfte med et skøn over, hvad der slettes.

export interface RollupImpact { rows_10m: number; rows_1h: number; bytes: number }

/** Sænkes opbevaringen af 10-minuts- eller timerækker? (Så skal serverens skøn hentes, og en evt. sletning bekræftes.) */
export function rollupLowered(current: { rollup_10m_days: number; rollup_hour_days: number }, next: { min: number; hour: number }): boolean {
  return next.min < current.rollup_10m_days || next.hour < current.rollup_hour_days;
}

/** Tekst til bekræftelsesdialogen; null = intet slettes, så der spørges ikke. */
export function rollupDeleteText(impact: RollupImpact): string | null {
  if (!(impact.rows_10m > 0 || impact.rows_1h > 0)) return null;
  const n = (v: number): string => v.toLocaleString('da-DK');
  const mb = impact.bytes >= 1e6 ? `${Math.round(impact.bytes / 1e6)} MB` : `${Math.max(1, Math.round(impact.bytes / 1e3))} kB`;
  return `Kortere opbevaring sletter nedsamplet historik: ca. ${n(impact.rows_10m)} 10-minuts- og ${n(impact.rows_1h)} timerækker (ca. ${mb}) `
    + 'ved næste oprydning. Det kan ikke fortrydes (rå historik er allerede slettet).\n\nFortsæt?';
}
