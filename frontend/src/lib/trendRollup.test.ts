import { describe, expect, it } from 'vitest';
import { rollupDeleteText, rollupLowered } from './trendRollup';

describe('nedsamplet historik: bekræftelse ved kortere opbevaring', () => {
  const cur = { rollup_10m_days: 365, rollup_hour_days: 1825 };
  it('kun en sænkning kræver tjek', () => {
    expect(rollupLowered(cur, { min: 365, hour: 1825 })).toBe(false);
    expect(rollupLowered(cur, { min: 400, hour: 2000 })).toBe(false);
    expect(rollupLowered(cur, { min: 90, hour: 1825 })).toBe(true);
    expect(rollupLowered(cur, { min: 365, hour: 730 })).toBe(true);
  });
  it('dialogteksten nævner rækker og størrelse; intet at slette = intet spørgsmål', () => {
    expect(rollupDeleteText({ rows_10m: 0, rows_1h: 0, bytes: 0 })).toBeNull();
    const t = rollupDeleteText({ rows_10m: 2_000_000, rows_1h: 50_000, bytes: 121_000_000 })!;
    expect(t).toContain('2.000.000');
    expect(t).toContain('50.000');
    expect(t).toContain('121 MB');
    expect(t).toContain('Fortsæt?');
  });
});
