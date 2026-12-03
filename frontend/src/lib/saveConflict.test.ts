import { describe, expect, it } from 'vitest';
import { conflictBody, conflictText } from './saveConflict';

describe('saveConflict', () => {
  it('kun 409 med conflict:true er en versionskonflikt', () => {
    expect(conflictBody(409, { error: 'x', conflict: true, latest_version: 4 })).not.toBeNull();
    expect(conflictBody(409, { error: 'x' })).toBeNull();
    expect(conflictBody(500, { conflict: true })).toBeNull();
    expect(conflictBody(409, null)).toBeNull();
    expect(conflictBody(409, 'tekst')).toBeNull();
  });

  it('teksten nævner hvem, hvornår og hvilken version, og anbefaler en kladde og en anden fane', () => {
    const t = conflictText({ conflict: true, latest_version: 4, latest_by: 'lise', latest_at: 1_700_000_000 }, 'serverens tekst');
    expect(t).toContain('ændret af lise kl. ');
    expect(t).toMatch(/kl\. \d\d[:.]\d\d/);
    expect(t).toContain('version 4');
    expect(t).toContain('Gem alligevel som kladde');
    expect(t).toContain('anden fane');
    expect(t).not.toContain('versionsmenuen i samme');
  });

  it('en ændret udgivet version (tilbagerulning) har sin egen tekst og anbefaler kladde', () => {
    const t = conflictText({ conflict: true, kind: 'active', active_version: 2, latest_by: 'lise', latest_at: 1_700_000_000 }, 'serverens tekst');
    expect(t).toContain('udgivne version af tegningen er ændret af lise');
    expect(t).toContain('version 2 er nu udgivet');
    expect(t).toContain('Gem som kladde');
    expect(conflictText({ conflict: true, kind: 'active' }, 'serverens tekst')).toBe('serverens tekst');
  });

  it('uden navn og tidspunkt (fx audit-loggen er ryddet) er teksten stadig brugbar', () => {
    const t = conflictText({ conflict: true, latest_version: 4, latest_by: null, latest_at: null }, 'serverens tekst');
    expect(t).toContain('Tegningen er ændret siden du åbnede den (version 4 findes nu)');
  });

  it('uden nogen detaljer bruges serverens tekst', () => {
    expect(conflictText({ conflict: true }, 'serverens tekst')).toBe('serverens tekst');
  });
});
