import { describe, expect, it } from 'vitest';
import { ChangeTracker } from './changeTracker.svelte';

describe('ChangeTracker', () => {
  it('er ren ved start og snavset efter en ændring', () => {
    const t = new ChangeTracker();
    expect(t.dirty).toBe(false);
    t.mark();
    expect(t.dirty).toBe(true);
  });

  it('et gem kvitterer for ændringerne før øjebliksbilledet', () => {
    const t = new ChangeTracker();
    t.mark();
    const rev = t.snapshot();
    t.markSaved(rev);
    expect(t.dirty).toBe(false);
  });

  it('en ændring MENS gemmet er undervejs forbliver ugemt (F-05)', () => {
    const t = new ChangeTracker();
    t.mark();
    const rev = t.snapshot();   // gemmet læser indholdet her
    t.mark();                   // brugeren tegner videre, mens await'en kører
    t.markSaved(rev);           // gemmet lykkes
    expect(t.dirty).toBe(true);
    t.markSaved(t.snapshot());  // næste gem
    expect(t.dirty).toBe(false);
  });

  it('et sent svar fra et ældre gem ruller ikke et nyere tilbage', () => {
    const t = new ChangeTracker();
    t.mark();
    const first = t.snapshot();
    t.mark();
    const second = t.snapshot();
    t.markSaved(second);
    t.markSaved(first);
    expect(t.dirty).toBe(false);
  });

  it('reset (ny tegning indlæst eller kasseret) rydder alt', () => {
    const t = new ChangeTracker();
    t.mark();
    t.mark();
    t.reset();
    expect(t.dirty).toBe(false);
    t.mark();
    expect(t.dirty).toBe(true);
  });

  it('et gem kan aldrig kvittere for ændringer, der ikke findes', () => {
    const t = new ChangeTracker();
    t.markSaved(99);
    t.mark();
    expect(t.dirty).toBe(true);
  });
});
