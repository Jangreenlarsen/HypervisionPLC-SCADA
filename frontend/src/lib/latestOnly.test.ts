import { describe, expect, it } from 'vitest';
import { createLatestOnly } from './latestOnly';

describe('createLatestOnly', () => {
  it('kun det nyeste kald er aktuelt; et ældre svar kan kendes', () => {
    const g = createLatestOnly();
    const a = g.next();
    expect(g.isLatest(a)).toBe(true);
    const b = g.next();
    expect(g.isLatest(a)).toBe(false);
    expect(g.isLatest(b)).toBe(true);
  });

  it('et langsomt ældre svar overskriver ikke et nyere (poll-kapløb)', async () => {
    const g = createLatestOnly();
    let shown = '';
    const poll = async (name: string, ms: number): Promise<void> => {
      const t = g.next();
      await new Promise((r) => setTimeout(r, ms));
      if (g.isLatest(t)) shown = name;
    };
    await Promise.all([poll('gammel', 30), poll('ny', 5)]);
    expect(shown).toBe('ny');
  });
});
