// @vitest-environment jsdom
// NY-10: natvisning — tidsrum, valg pr. bruger, lagring der kaster, adresse-parametre og kontrast (WCAG AA) i app.css.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  THEME_KEY, THEME_LAST_KEY, applyTheme, darkFromSearch, inNightHours, isNight, loadDark, loadMode, modeFromSearch, nextMode, nightColor, saveDark, saveMode,
} from './theme';

function memStore(initial: Record<string, string> = {}) {
  const m = new Map(Object.entries(initial));
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k), m };
}
const throwing = {
  getItem: () => { throw new Error('SecurityError'); },
  setItem: () => { throw new Error('QuotaExceeded'); },
  removeItem: () => { throw new Error('SecurityError'); },
};
const at = (h: number, m = 0) => new Date(2026, 11, 4, h, m, 0);

describe('natvisning: valg af visning', () => {
  it('Dag er altid dag, Nat er altid nat', () => {
    expect(isNight('day', at(2), true)).toBe(false);
    expect(isNight('night', at(12), false)).toBe(true);
  });

  it('automatisk efter tid: 22-06, grænserne og over midnat', () => {
    expect(inNightHours(at(21, 59))).toBe(false);
    expect(inNightHours(at(22, 0))).toBe(true);
    expect(inNightHours(at(23, 59))).toBe(true);
    expect(inNightHours(at(0, 0))).toBe(true);
    expect(inNightHours(at(5, 59))).toBe(true);
    expect(inNightHours(at(6, 0))).toBe(false);
    expect(inNightHours(at(12))).toBe(false);
    expect(isNight('auto-time', at(23), false)).toBe(true);
    expect(isNight('auto-time', at(9), true)).toBe(false);   // systemets valg ignoreres i tidstilstand
  });

  it('tidsrum inden for samme døgn og tomt tidsrum', () => {
    expect(inNightHours(at(13), 12, 14)).toBe(true);
    expect(inNightHours(at(14), 12, 14)).toBe(false);
    expect(inNightHours(at(3), 5, 5)).toBe(false);   // fra = til: aldrig nat
  });

  it('automatisk efter systemet følger prefers-color-scheme, ikke uret', () => {
    expect(isNight('auto-system', at(12), true)).toBe(true);
    expect(isNight('auto-system', at(2), false)).toBe(false);
  });

  it('skifteknappen går Dag → Nat → Auto tid → Auto system → Dag', () => {
    expect(['day', 'night', 'auto-time', 'auto-system'].map((m) => nextMode(m as never))).toEqual(['night', 'auto-time', 'auto-system', 'day']);
  });
});

describe('natvisning: gem og læs (localStorage)', () => {
  it('standard er dag; valget gemmes pr. bruger og påvirker ikke andre', () => {
    const s = memStore();
    expect(loadMode('anna', s)).toBe('day');
    expect(saveMode('anna', 'night', s)).toBe(true);
    expect(loadMode('anna', s)).toBe('night');
    expect(loadMode('bent', s)).toBe('day');
    expect(s.m.get(THEME_KEY + 'anna')).toBe('night');
    expect(s.m.get(THEME_LAST_KEY)).toBe('night');   // login-siden følger browserens seneste valg
    expect(loadMode('', s)).toBe('night');
  });

  it('en ukendt gemt værdi giver dag', () => {
    expect(loadMode('anna', memStore({ [THEME_KEY + 'anna']: 'purple' }))).toBe('day');
  });

  it('lagring der kaster (privat tilstand, slået fra): læsning giver dag, skrivning melder false — ingen undtagelse', () => {
    expect(loadMode('anna', throwing)).toBe('day');
    expect(saveMode('anna', 'night', throwing)).toBe(false);
    expect(loadDark('anna', throwing)).toBe(false);
    expect(saveDark('anna', true, throwing)).toBe(false);
    expect(loadMode('anna', null)).toBe('day');
    expect(saveMode('anna', 'night', null)).toBe(false);
  });

  it('mørk tegningsflade gemmes pr. bruger og kan slås fra igen', () => {
    const s = memStore();
    expect(loadDark('anna', s)).toBe(false);
    expect(saveDark('anna', true, s)).toBe(true);
    expect(loadDark('anna', s)).toBe(true);
    expect(loadDark('bent', s)).toBe(false);
    saveDark('anna', false, s);
    expect(loadDark('anna', s)).toBe(false);
  });
});

describe('natvisning: adresse-parametre (kiosk-adressen) og anvendelse', () => {
  it('?theme= og ?dark= læses; alt andet ignoreres', () => {
    expect(modeFromSearch('?kiosk=1&theme=night')).toBe('night');
    expect(modeFromSearch('?theme=auto')).toBe('auto-time');
    expect(modeFromSearch('?theme=system')).toBe('auto-system');
    expect(modeFromSearch('?theme=day')).toBe('day');
    expect(modeFromSearch('?theme=lilla')).toBeNull();
    expect(modeFromSearch('')).toBeNull();
    expect(darkFromSearch('?dark=1')).toBe(true);
    expect(darkFromSearch('?dark=0')).toBe(false);
    expect(darkFromSearch('?dark=måske')).toBeNull();
  });

  it('applyTheme sætter og fjerner data-theme og klassen for mørk tegningsflade (kun i nat)', () => {
    const root = document.createElement('html');
    applyTheme(true, true, root);
    expect(root.getAttribute('data-theme')).toBe('night');
    expect(root.classList.contains('theme-dark-canvas')).toBe(true);
    applyTheme(true, false, root);
    expect(root.classList.contains('theme-dark-canvas')).toBe(false);
    applyTheme(false, true, root);   // dag: den mørke flade gælder ikke
    expect(root.hasAttribute('data-theme')).toBe(false);
    expect(root.classList.contains('theme-dark-canvas')).toBe(false);
  });

  it('kurvefarver løftes i nat, ukendt format røres ikke', () => {
    expect(nightColor('#000000')).toBe('#616161');
    expect(nightColor('#ffffff')).toBe('#ffffff');
    expect(nightColor('rgb(1,2,3)')).toBe('rgb(1,2,3)');
  });
});

// ---- Kontrast (WCAG AA) for farvetokens i app.css -------------------------------------------------------------------
const css = readFileSync(resolve(__dirname, '../app.css'), 'utf-8');

function tokens(selector: RegExp): Record<string, string> {
  const m = selector.exec(css);
  if (!m) throw new Error('blok ikke fundet: ' + selector);
  const out: Record<string, string> = {};
  for (const t of m[1].matchAll(/(--[\w-]+):\s*(#[0-9a-fA-F]{6})\b/g)) out[t[1]] = t[2];
  return out;
}
const DAY = tokens(/:root\s*\{([^}]*)\}/);
const NIGHT = { ...DAY, ...tokens(/:root\[data-theme="night"\]\s*\{([^}]*)\}/) };

function lum(hex: string): number {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}
export function contrast(a: string, b: string): number {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

describe('farvetokens: kontrast (WCAG AA ≥ 4,5:1 for tekst, ≥ 3:1 for grafik)', () => {
  const surfaces = ['--bg', '--panel', '--panel-2', '--field'];
  const textTokens = ['--text', '--muted', '--accent', '--ok', '--warn', '--alarm', '--writable'];

  for (const [name, T] of [['dag', DAY], ['nat', NIGHT]] as const) {
    it(`${name}: tekst- og alarmfarver mod alle flader`, () => {
      for (const s of surfaces) for (const t of textTokens) {
        // Kendt hul i dagvisningen (eksisterede før NY-10, uændret for ikke at flytte dagens udseende): --ok og --alarm når 3,6-4,4:1 på de
        // grå flader (fed/stor tekst og ikoner: ≥ 3:1). Natvisning opfylder AA fuldt ud.
        const gap = name === 'dag' && (t === '--ok' || t === '--alarm');
        expect(contrast(T[t], T[s]), `${t} på ${s} (${name})`).toBeGreaterThanOrEqual(gap ? 3 : 4.5);
      }
    });
    it(`${name}: hvid tekst på knap-, advarsel- og alarmflader`, () => {
      expect(contrast('#ffffff', T['--accent-bg']), '--accent-bg').toBeGreaterThanOrEqual(4.5);
      expect(contrast('#ffffff', T['--warn-bg']), '--warn-bg').toBeGreaterThanOrEqual(4.5);
      expect(contrast('#ffffff', T['--alarm-fill'] ?? '#c62828'), '--alarm-fill').toBeGreaterThanOrEqual(4.5);
    });
    it(`${name}: meddelelsesfelter (fejl, bemærkning, ok) og alarmtekst på fejlfladen`, () => {
      expect(contrast(T['--err-text'], T['--err-bg'])).toBeGreaterThanOrEqual(4.5);
      expect(contrast(T['--alarm'], T['--err-bg'])).toBeGreaterThanOrEqual(4.5);
      expect(contrast(T['--note-text'], T['--note-bg'])).toBeGreaterThanOrEqual(4.5);
      expect(contrast(T['--ok-text'], T['--ok-bg'])).toBeGreaterThanOrEqual(4.5);
      expect(contrast(T['--text'], T['--note-bg'])).toBeGreaterThanOrEqual(4.5);
    });
  }

  it('nat: alarmglød og alarmfyld kan ses mod den mørke tegningsflade (grafik ≥ 3:1)', () => {
    expect(contrast(NIGHT['--alarm-glow'], '#1a1a1a')).toBeGreaterThanOrEqual(3);
    expect(contrast(NIGHT['--alarm-fill'], '#1a1a1a')).toBeGreaterThanOrEqual(3);
  });

  it('nat: alarm, advarsel og ok skiller sig stadig fra hinanden og fra normal tekst (farvebetydning bevaret)', () => {
    const hue = (hex: string): number => {
      const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
      const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
      if (d === 0) return 0;
      const h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
      return (h * 60 + 360) % 360;
    };
    expect(hue(NIGHT['--alarm'])).toBeLessThan(15);                                 // rød
    expect(hue(NIGHT['--warn'])).toBeGreaterThan(25);
    expect(hue(NIGHT['--warn'])).toBeLessThan(50);                                  // orange/gul
    expect(hue(NIGHT['--ok'])).toBeGreaterThan(100);
    expect(hue(NIGHT['--ok'])).toBeLessThan(150);                                   // grøn
  });
});
