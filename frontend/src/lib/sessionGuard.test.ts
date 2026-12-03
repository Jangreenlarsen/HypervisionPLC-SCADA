import { describe, expect, it } from 'vitest';
import { reloginOutcome } from './sessionGuard';

describe('reloginOutcome', () => {
  it('samme bruger fortsætter uden genindlæsning (også med andre store/små bogstaver og mellemrum)', () => {
    expect(reloginOutcome('jan', 'jan')).toBe('same');
    expect(reloginOutcome('Jan', ' jan ')).toBe('same');
  });
  it('en anden bruger giver genindlæsning', () => {
    expect(reloginOutcome('jan', 'lise')).toBe('other');
  });
  it('ukendt forventet bruger giver genindlæsning (aldrig stiltiende samme)', () => {
    expect(reloginOutcome(null, 'jan')).toBe('other');
    expect(reloginOutcome(undefined, 'jan')).toBe('other');
    expect(reloginOutcome('', 'jan')).toBe('other');
  });
});

import { isSessionError } from './sessionGuard';

describe('isSessionError', () => {
  it('genkender serverens 401-tekster', () => {
    expect(isSessionError('Sessionen er udløbet — log ind igen')).toBe(true);
    expect(isSessionError('Du er ikke logget ind')).toBe(true);
    expect(isSessionError('Giv tegningen et navn')).toBe(false);
  });
});

import { clearSessionError, onRelogin, RELOGIN_EVENT } from './sessionGuard';

describe('clearSessionError / onRelogin', () => {
  it('kun en session-fejl ryddes (ikke en tom eller en anden fejl)', () => {
    expect(clearSessionError('Du er ikke logget ind')).toBe(true);
    expect(clearSessionError('')).toBe(false);
    expect(clearSessionError('Giv tegningen et navn')).toBe(false);
  });
  it('onRelogin lytter på hændelsen og kan afmelde', () => {
    let n = 0;
    const off = onRelogin(() => { n++; });
    window.dispatchEvent(new Event(RELOGIN_EVENT));
    off();
    window.dispatchEvent(new Event(RELOGIN_EVENT));
    expect(n).toBe(1);
  });
});
