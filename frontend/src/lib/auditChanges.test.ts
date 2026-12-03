import { describe, expect, it } from 'vitest';
import { formatChanges } from './auditChanges';

describe('formatChanges', () => {
  it('viser gammel og ny værdi, og tom/null som tankestreg', () => {
    expect(formatChanges({ alarm_h: { old: 80, new: 75 }, alarm_priority: { old: null, new: 'high' } }))
      .toBe('alarm_h: 80 → 75; alarm_priority: – → high');
  });
  it('0 er en værdi, ikke tom', () => {
    expect(formatChanges({ alarm_delay_s: { old: 0, new: 5 } })).toBe('alarm_delay_s: 0 → 5');
  });
  it('ingen ændringer eller ukendt form giver tom tekst', () => {
    expect(formatChanges({})).toBe('');
    expect(formatChanges(undefined)).toBe('');
  });
});
