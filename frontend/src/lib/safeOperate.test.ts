import { describe, expect, it } from 'vitest';
import type { LiveValue } from './api';
import { SEND_TIMEOUT_MS, bindingBlock, createSendGuard, enterSubmits, expectedOf, operateBlock, recentStep } from './safeOperate';

const live = (value: unknown, quality: LiveValue['quality'] = 'good'): LiveValue => ({ value, quality, ts: 1, error: null });

/** Et rigtigt DOM-træ: dialogen med et inputfelt og knapper, som i Overview. */
function dialog() {
  document.body.innerHTML = `<div role="dialog"><input id="i"/><button id="ok" class="primary">Bekræft</button>
    <button id="cancel">Annullér</button><input id="cb" type="checkbox"/></div><input id="udenfor"/>`;
  const q = (id: string) => document.getElementById(id)!;
  return { input: q('i'), ok: q('ok'), cancel: q('cancel'), cb: q('cb'), outside: q('udenfor') };
}

describe('Enter i betjeningsdialogen (BET-1)', () => {
  it('sender fra inputfeltet i dialogen', () => {
    expect(enterSubmits({ key: 'Enter', target: dialog().input })).toBe(true);
  });

  it('sender ikke fra Annullér eller Bekræft (knappen gør selv sit — ellers dobbelt)', () => {
    const d = dialog();
    expect(enterSubmits({ key: 'Enter', target: d.cancel })).toBe(false);
    expect(enterSubmits({ key: 'Enter', target: d.ok })).toBe(false);
  });

  it('sender ikke fra siden uden for dialogen, fra body eller uden mål', () => {
    const d = dialog();
    expect(enterSubmits({ key: 'Enter', target: d.outside })).toBe(false);
    expect(enterSubmits({ key: 'Enter', target: document.body })).toBe(false);
    expect(enterSubmits({ key: 'Enter', target: null })).toBe(false);
    expect(enterSubmits({ key: 'Enter', target: d.cb })).toBe(false);
  });

  it('ignorerer andre taster, nedholdt Enter og IME', () => {
    const d = dialog();
    expect(enterSubmits({ key: 'Escape', target: d.input })).toBe(false);
    expect(enterSubmits({ key: ' ', target: d.input })).toBe(false);
    expect(enterSubmits({ key: 'Enter', repeat: true, target: d.input })).toBe(false);
    expect(enterSubmits({ key: 'Enter', isComposing: true, target: d.input })).toBe(false);
  });
});

describe('spærring af betjening (BET-2)', () => {
  it('åben når forbindelsen er oppe og værdien er frisk', () => {
    expect(operateBlock(true, live(false))).toBe('');
    expect(operateBlock(true, live(0))).toBe('');          // 0 er en gyldig værdi
  });

  it('spærret ved tabt WebSocket-forbindelse, uanset værdiens kvalitet', () => {
    expect(operateBlock(false, live(true))).toMatch(/Forbindelsen til SCADA-serveren er afbrudt/);
  });

  it('spærret ved dårlig, ukendt eller forældet kvalitet og ved manglende værdi', () => {
    expect(operateBlock(true, live(true, 'comm_error'))).toMatch(/ikke frisk/);
    expect(operateBlock(true, live(null, 'bad'))).toMatch(/kan ikke læses/);
    expect(operateBlock(true, live(null, 'unknown'))).toMatch(/ingen værdi/);
    expect(operateBlock(true, undefined)).toMatch(/ingen værdi/);
    expect(operateBlock(true, live(null))).toMatch(/ingen værdi/);
  });

  it('en puls kræver kun forbindelsen, ikke god kvalitet; øvrige handlinger kræver begge dele', () => {
    expect(bindingBlock('click:pulse', true, live(null, 'bad'))).toBe('');
    expect(bindingBlock('click:pulse', true, undefined)).toBe('');
    expect(bindingBlock('click:pulse', false, live(true))).toMatch(/afbrudt/);
    for (const anim of ['click:toggle', 'click:write', 'click:select']) {
      expect(bindingBlock(anim, true, live(null, 'bad'))).toMatch(/kan ikke læses/);
      expect(bindingBlock(anim, true, live(true))).toBe('');
    }
  });

  it('expected er det operatøren så — også 0 og false — og null når det er ukendt', () => {
    expect(expectedOf(live(false))).toBe(false);
    expect(expectedOf(live(0))).toBe(0);
    expect(expectedOf(live(12.5))).toBe(12.5);
    expect(expectedOf(live(null))).toBeNull();
    expect(expectedOf(live('tekst'))).toBeNull();
    expect(expectedOf(live(NaN))).toBeNull();
    expect(expectedOf(undefined)).toBeNull();
  });
});

describe('spærre mens kommandoen afventer (BET-3)', () => {
  it('afviser et nyt klik på samme symbol, til svaret er kommet', () => {
    const g = createSendGuard();
    const t = g.begin('pumpe');
    expect(t).not.toBeNull();
    expect(g.begin('pumpe')).toBeNull();           // dobbeltklik
    expect(g.busy('pumpe')).toBe(true);
    expect(g.begin('ventil')).not.toBeNull();      // andre symboler er upåvirkede
    g.end('pumpe', t!);
    expect(g.busy('pumpe')).toBe(false);
    expect(g.begin('pumpe')).not.toBeNull();       // nu må der trykkes igen (hurtigtryk tæller videre fra lastStep)
  });

  it('frigiver efter timeout, og en udløbet spærre kan ikke frigive en nyere', () => {
    let t = 0;
    const g = createSendGuard(() => t, 1000);
    const first = g.begin('x')!;
    t = 999;
    expect(g.begin('x')).toBeNull();
    t = 1000;                                       // timeout: svaret udeblev
    const second = g.begin('x');
    expect(second).not.toBeNull();
    g.end('x', first);                              // det gamle svar kommer sent
    expect(g.busy('x')).toBe(true);                 // den nye kommando er stadig afventende
    g.end('x', second!);
    expect(g.busy('x')).toBe(false);
  });

  it('har en fornuftig standard-timeout', () => {
    expect(SEND_TIMEOUT_MS).toBeGreaterThanOrEqual(20_000);
  });
});

describe('hurtigtryk på trinvise positioner (BET-2/3)', () => {
  const last = { element: 'V1', from: 1, to: 2, ts: 1000 };

  it('tæller videre fra den bestilte position, mens visningen stadig står på udgangspositionen', () => {
    expect(recentStep(last, 'V1', 1, 2000)).toBe(2);
  });

  it("regner fra det viste, når PLC'en har svaret, er flyttet til en tredje position, eller tiden er gået", () => {
    expect(recentStep(last, 'V1', 2, 2000)).toBeNull();      // visningen står på den bestilte position
    expect(recentStep(last, 'V1', 5, 2000)).toBeNull();      // PLC'en har selv flyttet sig til en tredje position
    expect(recentStep(last, 'V1', null, 2000)).toBeNull();
    expect(recentStep(last, 'V1', 1, 5000)).toBeNull();      // for gammelt
    expect(recentStep(last, 'V2', 1, 2000)).toBeNull();      // et andet symbol
    expect(recentStep(null, 'V1', 1, 2000)).toBeNull();
  });
});
