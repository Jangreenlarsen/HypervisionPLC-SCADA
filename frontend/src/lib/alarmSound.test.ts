import { describe, expect, it } from 'vitest';
import type { Alarm } from './api';
import { AlarmWatcher, SOUND_KEY, announcement, beepPattern, setSoundEnabled, soundEnabled } from './alarmSound';

const alarm = (key: string, state: Alarm['state'] = 'active_unack', priority: Alarm['priority'] = 'medium', message = `Alarm ${key}`): Alarm => ({
  key, tag: key, plc: 'plc1', kind: 'high', level: 'H', priority, state, raised_at: 1, value: 1, message, acked_by: null, acked_at: null,
});

function memStore(): Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> & { data: Record<string, string> } {
  const data: Record<string, string> = {};
  return { data, getItem: (k) => data[k] ?? null, setItem: (k, v) => { data[k] = v; }, removeItem: (k) => { delete data[k]; } };
}

describe('AlarmWatcher', () => {
  it('det første kald (sidens åbning) giver ingen nye — en genindlæsning larmer ikke', () => {
    const w = new AlarmWatcher();
    expect(w.update([alarm('a'), alarm('b')])).toEqual([]);
  });
  it('en ny ukvitteret alarm melder sig én gang', () => {
    const w = new AlarmWatcher();
    w.update([alarm('a')]);
    expect(w.update([alarm('a'), alarm('b')]).map((a) => a.key)).toEqual(['b']);
    expect(w.update([alarm('a'), alarm('b')])).toEqual([]);
  });
  it('kvitterede og ophørte alarmer er ikke nye, og en genforbindelse med samme liste er tavs', () => {
    const w = new AlarmWatcher();
    w.update([alarm('a')]);
    expect(w.update([alarm('a', 'active_ack'), alarm('c', 'active_ack'), alarm('d', 'rtn_unack')])).toEqual([]);
  });
  it('en alarm, der er væk og kommer igen, melder sig igen', () => {
    const w = new AlarmWatcher();
    w.update([]);
    expect(w.update([alarm('a')]).length).toBe(1);
    w.update([]);
    expect(w.update([alarm('a')]).length).toBe(1);
  });
  it('reset behandler næste liste som den første', () => {
    const w = new AlarmWatcher();
    w.update([]);
    w.reset();
    expect(w.update([alarm('a')])).toEqual([]);
  });
});

describe('announcement og bip', () => {
  it('tom liste giver intet; højeste prioritet nævnes først og er hastende', () => {
    expect(announcement([])).toBeNull();
    const a = announcement([alarm('a', 'active_unack', 'low', 'Lav'), alarm('b', 'active_unack', 'high', 'Kedel for varm')])!;
    expect(a.text).toBe('Ny alarm, høj prioritet: Kedel for varm og 1 andre nye alarmer');
    expect(a.urgent).toBe(true);
    expect(announcement([alarm('a', 'active_unack', 'medium', 'x')])!.urgent).toBe(false);
  });
  it('bipmønstret følger højeste prioritet', () => {
    expect(beepPattern([alarm('a', 'active_unack', 'high')]).count).toBe(3);
    expect(beepPattern([alarm('a', 'active_unack', 'medium'), alarm('b', 'active_unack', 'low')]).count).toBe(2);
    expect(beepPattern([alarm('a', 'active_unack', 'low')]).count).toBe(1);
  });
});

describe('ukendt prioritet', () => {
  it('får en neutral tekst, sorteres sidst og giver det laveste bip', () => {
    const odd = alarm('x', 'active_unack', 'urgent' as unknown as Alarm['priority'], 'Mærkelig');
    expect(announcement([odd])!.text).toBe('Ny alarm, ukendt prioritet: Mærkelig');
    expect(announcement([odd])!.urgent).toBe(false);
    expect(announcement([odd, alarm('l', 'active_unack', 'low', 'Lav')])!.text).toContain('lav prioritet: Lav');
    expect(beepPattern([odd]).count).toBe(1);
  });
});

describe('indstillingen', () => {
  it('er slået fra som standard og gemmes pr. browser', () => {
    const s = memStore();
    expect(soundEnabled(s)).toBe(false);
    expect(setSoundEnabled(true, s)).toBe(true);
    expect(s.data[SOUND_KEY]).toBe('1');
    expect(soundEnabled(s)).toBe(true);
    setSoundEnabled(false, s);
    expect(soundEnabled(s)).toBe(false);
  });
  it('uden localStorage eller ved fejl er lyden fra og valget meldes ikke gemt', () => {
    expect(soundEnabled(null)).toBe(false);
    expect(setSoundEnabled(true, null)).toBe(false);
    const broken = { getItem: () => { throw new Error('nej'); }, setItem: () => { throw new Error('fuld'); }, removeItem: () => {} };
    expect(soundEnabled(broken)).toBe(false);
    expect(setSoundEnabled(true, broken)).toBe(false);
  });
});
