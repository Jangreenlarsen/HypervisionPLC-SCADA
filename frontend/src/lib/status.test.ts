import { describe, expect, it } from 'vitest';
import { alarmLoadClass, certSummary, fmtBytes, fmtDuration, fmtMs, fmtPercent, fmtRate, issuerName, levelClass } from './status';

describe('status-formatering', () => {
  it('bytes', () => {
    expect(fmtBytes(null)).toBe('—');
    expect(fmtBytes(0)).toBe('0 kB');
    expect(fmtBytes(1_500_000)).toBe('1.5 MB');
    expect(fmtBytes(32_000_000_000)).toBe('32.0 GB');
  });
  it('varighed', () => {
    expect(fmtDuration(null)).toBe('—');
    expect(fmtDuration(0)).toBe('0 s');
    expect(fmtDuration(59)).toBe('59 s');
    expect(fmtDuration(3 * 60)).toBe('3 min');
    expect(fmtDuration(3600 + 120)).toBe('1 t 2 min');
    expect(fmtDuration(93784)).toBe('1 d 2 t 3 min');
    expect(fmtDuration(86400)).toBe('1 d 0 t 0 min');
  });
  it('ms og procent (0 er en gyldig værdi)', () => {
    expect(fmtMs(0)).toBe('0.0 ms');
    expect(fmtMs(0.0042)).toBe('4.2 ms');
    expect(fmtMs(0.25)).toBe('250 ms');
    expect(fmtMs(null)).toBe('—');
    expect(fmtPercent(0, 100)).toBe('0 %');
    expect(fmtPercent(1, 4)).toBe('25 %');
    expect(fmtPercent(1, 0)).toBe('—');
  });
  it('niveau → badge', () => {
    expect([levelClass('ok'), levelClass('warn'), levelClass('error')]).toEqual(['ok', 'warn', 'error']);
  });
});

describe('certifikatkortet', () => {
  const tls = { issuer: "C=US, O=Let's Encrypt, CN=R11", subject: 'CN=scada.laces.dk', self_signed: false, fingerprint: '', not_after_ts: 0, days_left: 42 };
  it('udsteder', () => {
    expect(issuerName(tls.issuer)).toBe("Let's Encrypt");
    expect(issuerName('CN=Hypervision-SCADA')).toBe('Hypervision-SCADA');
    expect(issuerName('uden felter')).toBe('uden felter');
  });
  it('overskrift og note', () => {
    expect(certSummary(tls)).toEqual({ big: '42 dage', note: "Let's Encrypt · scada.laces.dk" });
    expect(certSummary({ ...tls, days_left: 1 }).big).toBe('1 dag');
    expect(certSummary({ ...tls, days_left: 0 }).big).toBe('0 dage');            // 0 er en gyldig værdi
    expect(certSummary({ ...tls, days_left: -2 }).big).toBe('udløbet');
    expect(certSummary({ ...tls, self_signed: true }).note).toContain('Selvsigneret');
  });
});

describe('alarm-KPI (NY-1)', () => {
  const kpi = { raises_1h: 3, raises_24h: 30, rate_1h: 0.5, rate_24h: 0.2, peak_10min_24h: 4, standing: 0, standing_h: 24,
                overload_per_10min: 10, top_days: 7, top: [] };
  it('fmtRate: ét ciffer med komma, 0 er en værdi og manglende er tankestreg', () => {
    expect(fmtRate(0.5)).toBe('0,5');
    expect(fmtRate(0)).toBe('0,0');
    expect(fmtRate(12)).toBe('12,0');
    expect(fmtRate(null)).toBe('—');
    expect(fmtRate(undefined)).toBe('—');
  });
  it('alarmLoadClass: rød over EEMUA-grænsen, gul ved stående eller høj rate, ellers ingen', () => {
    expect(alarmLoadClass(kpi)).toBe('');
    expect(alarmLoadClass({ ...kpi, peak_10min_24h: 10 })).toBe('');          // præcis grænsen er ikke over
    expect(alarmLoadClass({ ...kpi, peak_10min_24h: 11 })).toBe('bad');
    expect(alarmLoadClass({ ...kpi, standing: 1 })).toBe('warnText');
    expect(alarmLoadClass({ ...kpi, standing: null, rate_1h: 3 })).toBe('warnText');
  });
});
