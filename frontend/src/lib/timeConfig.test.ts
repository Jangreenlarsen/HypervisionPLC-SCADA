import { describe, expect, it } from 'vitest';
import {
  addressDirty, addressUsage, bulkSummary, canRestore, configDirty, confirmUseScada, fmtAge, fmtOffsetMs, fmtOffsetS, parseList, plcClockLevel, plcClockText, suggestNets,
  type PlcClock, type TimeConfigValues,
} from './timeConfig';

const clock = (over: Partial<PlcClock> = {}): PlcClock => ({
  state: 'ok', message: '', ntp: { enabled: true, server: 's', timezone: 'UTC0', sync_interval_min: 60 }, synced: true, offset_s: 0.4,
  last_sync_age_s: 12, checked_at: 0, stale: false, ...over,
});

describe('parseList', () => {
  it('deler på komma, semikolon, mellemrum og linjeskift og fjerner tomme og dubletter', () => {
    expect(parseList('a.dk, b.dk;c.dk\n  d.dk  ,, a.dk')).toEqual(['a.dk', 'b.dk', 'c.dk', 'd.dk']);
    expect(parseList('')).toEqual([]);
    expect(parseList('  ,; ')).toEqual([]);
  });
});

describe('formatering', () => {
  it('afvigelse i sekunder med fortegn og decimalkomma', () => {
    expect(fmtOffsetS(0.4)).toBe('+0,4 s');
    expect(fmtOffsetS(-29.6)).toBe('−29,6 s');
    expect(fmtOffsetS(0)).toBe('+0,0 s');          // 0 er en gyldig værdi, ikke "mangler"
    expect(fmtOffsetS(123.4)).toBe('+123 s');
    expect(fmtOffsetS(null)).toBe('—');
    expect(fmtOffsetS(undefined)).toBe('—');
    expect(fmtOffsetS(Number.NaN)).toBe('—');
  });
  it('maskinens afvigelse i millisekunder, og i sekunder når den er stor', () => {
    expect(fmtOffsetMs(0.0003)).toBe('+0,3 ms');
    expect(fmtOffsetMs(-0.012)).toBe('−12,0 ms');
    expect(fmtOffsetMs(-0.25)).toBe('−250 ms');
    expect(fmtOffsetMs(0)).toBe('+0,0 ms');
    expect(fmtOffsetMs(2.5)).toBe('+2,5 s');
    expect(fmtOffsetMs(null)).toBe('—');
  });
  it('alder', () => {
    expect(fmtAge(0)).toBe('0 s');
    expect(fmtAge(45)).toBe('45 s');
    expect(fmtAge(300)).toBe('5 min');
    expect(fmtAge(7200)).toBe('2,0 t');
    expect(fmtAge(3 * 86400)).toBe('3,0 døgn');
    expect(fmtAge(null)).toBe('—');
    expect(fmtAge(-1)).toBe('—');
  });
});

describe('PLC-urets niveau og tekst', () => {
  it('i orden, advarsel, NTP fra og ukendt', () => {
    expect(plcClockLevel(clock(), 5)).toBe('ok');
    expect(plcClockLevel(clock({ offset_s: -8 }), 5)).toBe('warn');
    expect(plcClockLevel(clock({ offset_s: 5 }), 5)).toBe('ok');                 // grænsen selv er ikke en afvigelse
    expect(plcClockLevel(clock({ synced: false, offset_s: null }), 5)).toBe('warn');
    expect(plcClockLevel(clock({ ntp: { enabled: false, server: '', timezone: '', sync_interval_min: 60 }, synced: false }), 5)).toBe('off');
    expect(plcClockLevel(null, 5)).toBe('unknown');
    expect(plcClockLevel({ state: 'unsupported', message: 'x', checked_at: 0, stale: false }, 5)).toBe('unknown');
  });
  it('tekster', () => {
    expect(plcClockText(null)).toBe('ikke målt');
    expect(plcClockText(clock())).toBe('synkroniseret');
    expect(plcClockText(clock({ synced: false }))).toBe('ikke synkroniseret');
    expect(plcClockText(clock({ ntp: { enabled: false, server: '', timezone: '', sync_interval_min: 60 } }))).toBe('NTP slået fra');
    expect(plcClockText({ state: 'unsupported', message: '', checked_at: 0, stale: false })).toContain('firmwaren');
  });
});

describe('formularen', () => {
  const base: TimeConfigValues = { servers: ['a.dk', 'b.dk'], only_servers: false, serve: true, allow: ['10.1.1.0/24'], emergency: false, timezone: 'Europe/Copenhagen' };
  it('ændret eller ej (rækkefølgen tæller ikke)', () => {
    expect(configDirty(base, { ...base, servers: ['b.dk', 'a.dk'] })).toBe(false);
    expect(configDirty(base, { ...base, servers: ['a.dk'] })).toBe(true);
    expect(configDirty(base, { ...base, serve: false })).toBe(true);
    expect(configDirty(base, { ...base, only_servers: true })).toBe(true);
    expect(configDirty(base, { ...base, allow: [] })).toBe(true);
    expect(configDirty(base, { ...base, emergency: true })).toBe(true);
    expect(configDirty(base, { ...base, timezone: 'UTC' })).toBe(true);
  });
  it('foreslår PLC-net, der ikke allerede er med, uden dubletter', () => {
    const plcs = [{ subnet_hint: '10.1.1.0/24' }, { subnet_hint: '10.1.2.0/24' }, { subnet_hint: '10.1.2.0/24' }, { subnet_hint: '' }];
    expect(suggestNets(plcs, ['10.1.1.0/24'])).toEqual(['10.1.2.0/24']);
    expect(suggestNets(plcs, [])).toEqual(['10.1.1.0/24', '10.1.2.0/24']);
    expect(suggestNets([], [])).toEqual([]);
  });
});

describe('bekræftelse og resumé', () => {
  it('viser gammel og ny opsætning og om den gemmes varigt', () => {
    const t = confirmUseScada('Anlæg 1', { enabled: false, server: 'pool.ntp.org', timezone: 'UTC0', sync_interval_min: 1440 },
      { server: '10.1.1.2', timezone: 'Europe/Copenhagen', interval: 60 }, true);
    expect(t).toContain('Anlæg 1');
    expect(t).toContain('NTP fra, server pool.ntp.org, tidszone UTC0, hver 1440. min');
    expect(t).toContain('server 10.1.1.2');
    expect(t).toContain('gemmes også varigt');
    expect(confirmUseScada('X', undefined, { server: 's', timezone: 'z', interval: 60 }, false)).toContain('ukendt (ikke målt)');
    expect(confirmUseScada('X', undefined, { server: 's', timezone: 'z', interval: 60 }, false)).toContain('IKKE varigt');
  });
  it('resumé af en samlet kørsel', () => {
    expect(bulkSummary([
      { key: 'a', ok: true, skipped: false, message: '' }, { key: 'b', ok: true, skipped: false, message: '', unchanged: true },
      { key: 'c', ok: false, skipped: true, message: 'x' }, { key: 'd', ok: false, skipped: false, message: 'y' },
    ])).toBe('1 ændret, 1 uændret, 1 sprunget over, 1 fejlede');
    expect(bulkSummary([])).toBe('ingen PLC\'er');
  });
});

describe('sæt tilbage', () => {
  it('kun når den gamle opsætning har server, tidszone og interval', () => {
    expect(canRestore({ enabled: true, server: 'pool.ntp.org', timezone: 'UTC0', sync_interval_min: 60 })).toBe(true);
    expect(canRestore({ enabled: false, server: '', timezone: 'UTC0', sync_interval_min: 60 })).toBe(false);
    expect(canRestore({ enabled: false, server: 's', timezone: ' ', sync_interval_min: 60 })).toBe(false);
    expect(canRestore({ enabled: true, server: 's', timezone: 'UTC0', sync_interval_min: null })).toBe(false);
    expect(canRestore(undefined)).toBe(false);
  });
});

describe("adresse til PLC'erne", () => {
  it('viser den angivne adresse som fælles, ellers den udledte pr. PLC', () => {
    const plcs = [{ name: 'A', scada_address: '10.1.1.2' }, { name: 'B', scada_address: '' }];
    expect(addressUsage('192.168.140.50', plcs)).toBe("Bruges til alle PLC'er: 192.168.140.50 (angivet)");
    expect(addressUsage('', plcs)).toContain('A: 10.1.1.2');
    expect(addressUsage('', plcs)).not.toContain('B:');
    expect(addressUsage('', [])).toContain('Udledes');
  });
  it('ændring ignorerer blanktegn og store bogstaver', () => {
    expect(addressDirty(' 192.168.140.50 ', '192.168.140.50')).toBe(false);
    expect(addressDirty('SCADA.dk', 'scada.dk')).toBe(false);
    expect(addressDirty('', '192.168.140.50')).toBe(true);
  });
  it('dialogen nævner en angivet adresse', () => {
    expect(confirmUseScada('P', undefined, { server: '1.2.3.4', timezone: 'UTC', interval: 60, source: 'given' }, true)).toContain('(angivet adresse)');
    expect(confirmUseScada('P', undefined, { server: '1.2.3.4', timezone: 'UTC', interval: 60, source: 'derived' }, true)).not.toContain('(angivet adresse)');
  });
});
