import { afterEach, describe, expect, it } from 'vitest';
import { shortcutsBlocked } from './modalGuard';

afterEach(() => { document.body.innerHTML = ''; });

describe('shortcutsBlocked', () => {
  it('frit uden modale vinduer', () => {
    document.body.innerHTML = '<main><input id="a"></main>';
    expect(shortcutsBlocked(document.getElementById('a'))).toBe(false);
    expect(shortcutsBlocked(null)).toBe(false);
  });
  it('blokeret, mens et aria-modal-vindue er åbent (login-overlay, spørgsmål)', () => {
    document.body.innerHTML = '<main></main><div role="dialog" aria-modal="true"></div>';
    expect(shortcutsBlocked(document.querySelector('main'))).toBe(true);
    expect(shortcutsBlocked(null)).toBe(true);
  });
  it('blokeret når målet ligger i en inert del', () => {
    document.body.innerHTML = '<main inert><button id="b"></button></main>';
    expect(shortcutsBlocked(document.getElementById('b'))).toBe(true);
  });
  it('en lukket dialog blokerer ikke', () => {
    document.body.innerHTML = '<div role="dialog" aria-modal="false"></div><input id="c">';
    expect(shortcutsBlocked(document.getElementById('c'))).toBe(false);
  });
});
