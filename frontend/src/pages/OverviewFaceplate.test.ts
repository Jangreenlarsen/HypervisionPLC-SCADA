// NY-7: faceplate-dialogen på Overview — indhold, driftsart (auto/manuel), grå knapper med forklaring og skift af driftsart (jsdom;
// serveren og WebSocket er afløst af stubs). Serveren håndhæver det samme (backend/tests/test_symbol_mode.py).
import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
  + '<g id="P1" data-hv-name="Pumpe P1"><rect id="P1_a" width="10" height="10"/></g>'
  + '<g id="P2" data-hv-name="Pumpe P2"><rect id="P2_a" x="20" width="10" height="10"/></g>'
  + '<g id="P3" data-hv-name="Pumpe P3"><rect id="P3_a" x="40" width="10" height="10"/></g>'
  + '<g id="P4" data-hv-name="Pumpe P4"><rect id="P4_a" x="60" width="10" height="10"/></g></svg>';
const meta = (description: string, o: Record<string, unknown> = {}) => ({ unit: '', decimals: null, description, plc: 'plc1', writable: true, is_bool: true, ...o });
const cfg = (el: string, mode: boolean) => ({
  op: 'positions', labels: ['Fra', 'Til'], display: 'remote', confirm: true, lock_positions: [false, false], lock_leave: false, has_pin: false,
  fault: '', click: 'dialog', passive: false,
  pseudo: { pos: `sym:d1:${el}:pos`, remote: `sym:d1:${el}:remote`, state: `sym:d1:${el}:state`, locked: `sym:d1:${el}:locked` },
  signal_tags: [
    { signal: 'S1', label: 'S1', role: 'cmd', tag: `${el}_kmd` }, { signal: 'S1', label: 'S1', role: 'fb', tag: `${el}_fb` },
    ...(mode ? [{ signal: 'AUTO', label: 'AUTO', role: 'cmd', tag: `${el}_auto` }, { signal: 'AUTO', label: 'AUTO', role: 'fb', tag: `${el}_auto_fb` }] : []),
  ],
  ...(mode ? { mode: { signal: 'AUTO', tag: `${el}_auto_fb`, auto_high: true } } : {}),
});
const tagsOf = (el: string) => ({
  [`${el}_kmd`]: meta('Start/stop'), [`${el}_fb`]: meta('Driftmelding', { writable: false }),
  [`${el}_auto`]: meta('Auto/manuel'), [`${el}_auto_fb`]: meta('Auto-melding', { writable: false }),
});
const VIEW = {
  id: 'd1', name: 'Anlæg', version: 1, svg: SVG, orphaned_bindings: [], symbols: {}, bindings: [],
  tags: { ...tagsOf('P1'), ...tagsOf('P2'), ...tagsOf('P3'), ...tagsOf('P4') },
  symbol_config: { P1: cfg('P1', true), P2: cfg('P2', false), P3: { ...cfg('P3', false), confirm: false },
    // P4: position Fra er låst med "kode for at forlade" — også driftsskift kræver koden, mens den står der
    P4: { ...cfg('P4', true), lock_positions: [true, false], lock_leave: true, has_pin: true } },
};

const posts: { path: string; body: any }[] = [];
let failNext: Error | null = null;
const gets: string[] = [];
let live: { values: (v: Record<string, unknown>) => void; status: (connected: boolean) => void; alarms: (a: unknown[]) => void };

vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api');
  return {
    ...actual,
    get: vi.fn(async (path: string) => {
      gets.push(path);
      if (path === '/api/drawings') return [{ id: 'd1', name: 'Anlæg' }];
      if (path.endsWith('/view')) return VIEW;
      if (path.startsWith('/api/trends/data')) {
        const t = Date.now() / 1000;
        return { start: t - 3600, end: t, series: { P1_fb: [[t - 3000, 0], [t - 1500, 1], [t - 10, 1]], P1_kmd: [] } };
      }
      return {};
    }),
    post: vi.fn(async (path: string, body: any) => {
      posts.push({ path, body });
      if (failNext) { const e = failNext; failNext = null; throw e; }
      return { written: true, matches: true, warning: '', label: 'Til', writes: [] };
    }),
  };
});

vi.mock('../lib/live', () => ({
  LiveClient: class {
    onAlarms: ((s: unknown, a: unknown[], r?: boolean) => void) | null = null;
    constructor(onValues: (v: Record<string, unknown>) => void, onStatus: (p: Record<string, unknown>, c: boolean) => void) {
      live = { values: onValues, status: (c) => onStatus({}, c), alarms: (a) => this.onAlarms?.({ active: a.length, unacked: a.length }, a, false) };
    }
    subscribe() {}
    close() {}
  },
}));

import Overview from './Overview.svelte';
import { ApiError } from '../lib/api';

const good = (value: unknown, quality = 'good') => ({ value, quality, ts: Date.now() / 1000, error: null });
let target: HTMLElement;
let app: Record<string, any>;
const settle = async () => { for (let i = 0; i < 6; i++) { flushSync(); await tick(); await new Promise((r) => setTimeout(r, 5)); } flushSync(); };
const click = (el: Element | null, init: MouseEventInit = {}) => el!.dispatchEvent(new MouseEvent('click', { bubbles: true, ...init }));
const dlg = () => document.querySelector('.dialog')!;
const dialogText = () => dlg().textContent ?? '';
const button = (text: string) => [...dlg().querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === text)!;
const posBtn = (label: string) => [...dlg().querySelectorAll<HTMLButtonElement>('.positions button')].find((b) => b.textContent?.trim() === label)!;
const AUTO_TEXT = 'Udstyret kører i auto — skift til manuel først';

function setMode(el: string, auto: boolean): void {
  live.values({ [`${el}_auto_fb`]: good(auto) });
}

beforeEach(async () => {
  posts.length = 0;
  gets.length = 0;
  failNext = null;
  (globalThis as any).ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} };
  location.hash = '#overview/d1';
  target = document.createElement('div');
  document.body.appendChild(target);
  app = mount(Overview, { target, props: { canOperate: true, route: 'overview/d1' } });
  await settle();
  live.status(true);
  const pseudo = (el: string) => ({
    [`sym:d1:${el}:pos`]: good(0), [`sym:d1:${el}:remote`]: good(0), [`sym:d1:${el}:state`]: good('confirmed'), [`sym:d1:${el}:locked`]: good(false),
    [`${el}_kmd`]: good(false), [`${el}_fb`]: good(false), [`${el}_auto`]: good(false), [`${el}_auto_fb`]: good(false),
  });
  live.values({ ...pseudo('P1'), ...pseudo('P2'), ...pseudo('P3'), ...pseudo('P4') });
  await settle();
});
afterEach(() => {
  unmount(app);
  target.remove();
  document.body.innerHTML = '';
});

describe('faceplate — indhold', () => {
  it('et klik på et symbol med driftsart åbner faceplaten: navn, driftsart, signaler med værdi og kvalitet, og betjeningsknapper', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    expect(dlg().classList.contains('faceplate')).toBe(true);
    const t = dialogText();
    expect(t).toContain('Pumpe P1');
    expect(t).toContain('Driftsart');
    expect(dlg().querySelector('.fp-mode-now')!.textContent).toBe('Manuel');
    for (const tag of ['P1_kmd', 'P1_fb', 'P1_auto', 'P1_auto_fb']) expect(t).toContain(tag);
    expect(t).toContain('frisk');                                             // kvalitet
    expect(t).toContain('PLC tag kommando tilbagemelding');                   // signalets rolle
    expect(posBtn('Fra')).toBeTruthy();
    expect(posBtn('Til')).toBeTruthy();
  });

  it('aktive alarmer på udstyrets tags vises, og en ukvitteret kan kvitteres (kun den viste)', async () => {
    live.alarms([
      { key: 'P1_fb:ON', tag: 'P1_fb', plc: 'plc1', kind: 'state', level: 'ON', priority: 'high', state: 'active_unack', raised_at: 1, value: true, message: 'Driftsfejl P1', acked_by: null, acked_at: null },
      { key: 'andet:H', tag: 'andet', plc: 'plc1', kind: 'high', level: 'H', priority: 'medium', state: 'active_unack', raised_at: 1, value: 1, message: 'Andet udstyr', acked_by: null, acked_at: null },
    ]);
    await settle();
    click(target.querySelector('#P1_a'));
    await settle();
    expect(dialogText()).toContain('Driftsfejl P1');
    expect(dialogText()).not.toContain('Andet udstyr');
    click(button('Kvittér'));
    await settle();
    expect(posts).toEqual([{ path: '/api/alarms/ack', body: { keys: ['P1_fb:ON'] } }]);
    expect(dialogText()).toContain('allerede kvitteret');                       // svaret {acked: 0} forklares kort
  });

  it('trenden for den seneste time hentes for symbolets tags (serveren filtrerer efter brugerens adgang) og tegnes som sparkline', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    const req = gets.find((g) => g.startsWith('/api/trends/data'))!;
    expect(req).toContain('tags=P1_fb,P1_auto_fb,P1_kmd');
    expect(req).toMatch(/start=\d+/);
    expect(dlg().querySelectorAll('.spark').length).toBe(3);
    expect(dlg().querySelectorAll('.spark path.line').length).toBe(1);      // kun tagget med historik får en kurve
    expect(dlg().querySelector('.spark')!.textContent).toContain('Til');
  });
});

describe('driftsart — grå knapper med forklaring', () => {
  it('i auto er positionsknapperne grå med forklaringen, og et klik sender intet', async () => {
    setMode('P1', true);
    await settle();
    click(target.querySelector('#P1_a'));
    await settle();
    expect(dlg().querySelector('.fp-mode-now')!.textContent).toBe('Auto');
    expect(posBtn('Fra').disabled).toBe(true);
    expect(posBtn('Til').disabled).toBe(true);
    expect(dlg().querySelector('.mode-why')!.textContent).toBe(AUTO_TEXT);
    click(posBtn('Til'));
    await settle();
    expect(posts).toEqual([]);
  });

  it('i manuel er knapperne aktive og forklaringen tom; skiftet sendes med expected som før', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    expect(posBtn('Til').disabled).toBe(false);
    expect(dlg().querySelector('.mode-why')!.textContent).toBe('');
    click(posBtn('Til'));
    await settle();
    click(button('Skift til Til'));
    await settle();
    expect(posts).toEqual([{ path: '/api/drawings/d1/symbols/P1/operate', body: { position: 1, expected: 0 } }]);
  });

  it('driftsarten kan skifte, mens dialogen er åben: knapperne følger live-værdien', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    expect(posBtn('Til').disabled).toBe(false);
    setMode('P1', true);
    await settle();
    expect(posBtn('Til').disabled).toBe(true);
    expect(dlg().querySelector('.mode-why')!.textContent).toBe(AUTO_TEXT);
    setMode('P1', false);
    await settle();
    expect(posBtn('Til').disabled).toBe(false);
  });

  it('ukendt driftsart (dårlig kvalitet) spærrer positioner', async () => {
    live.values({ P1_auto_fb: good(null, 'comm_error') });
    await settle();
    click(target.querySelector('#P1_a'));
    await settle();
    expect(dlg().querySelector('.fp-mode-now')!.textContent).toBe('Ukendt');
    expect(posBtn('Til').disabled).toBe(true);
    expect(dlg().querySelector('.mode-why')!.textContent).toContain('kan ikke aflæses');
  });

  it('skift af driftsart er aldrig spærret af auto: bekræftes nederst med fokus på Annullér, sendes, og dialogen bliver åben', async () => {
    setMode('P1', true);
    await settle();
    click(target.querySelector('#P1_a'));
    await settle();
    const manual = [...dlg().querySelectorAll<HTMLButtonElement>('.fp-mode-btns button')].find((b) => b.textContent?.trim() === 'Manuel')!;
    expect(manual.disabled).toBe(false);
    click(manual);
    await settle();
    expect(posts).toEqual([]);                                                 // først bekræftelsen
    expect(document.activeElement?.textContent?.trim()).toBe('Annullér');
    click(button('Skift til manuel'));
    await settle();
    expect(posts).toEqual([{ path: '/api/drawings/d1/symbols/P1/mode', body: { mode: 'manual', expected: 'auto' } }]);   // expected = det operatøren så
    expect(document.querySelector('.dialog')).not.toBeNull();
    expect(button('Skift til manuel')).toBeUndefined();                        // bekræftelsen er væk igen
  });

  it('driftsartsknapperne er deaktiveret ved tabt forbindelse', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    live.status(false);
    await settle();
    expect([...dlg().querySelectorAll<HTMLButtonElement>('.fp-mode-btns button')].every((b) => b.disabled)).toBe(true);
  });
});

describe('nøglelås og fast plads', () => {
  const modeBtn = (text: string) => [...dlg().querySelectorAll<HTMLButtonElement>('.fp-mode-btns button')].find((b) => b.textContent?.trim() === text)!;

  it('driftsskift kræver koden, når den viste position er låst med "kode for at forlade": feltet får fokus, og koden sendes med', async () => {
    click(target.querySelector('#P4_a'));
    await settle();
    click(modeBtn('Auto'));
    await settle();
    const pin = dlg().querySelector<HTMLInputElement>('input[data-pin]')!;
    expect(pin).not.toBeNull();
    expect(document.activeElement).toBe(pin);
    pin.value = '4711';
    pin.dispatchEvent(new Event('input', { bubbles: true }));
    await settle();
    click(button('Skift til auto'));
    await settle();
    expect(posts).toEqual([{ path: '/api/drawings/d1/symbols/P4/mode', body: { mode: 'auto', pin: '4711', expected: 'manual' } }]);
  });

  it('ukendt vist position med "kode for at forlade" kræver også koden (fail-closed)', async () => {
    live.values({ 'sym:d1:P4:pos': good(null, 'unknown') });
    await settle();
    click(target.querySelector('#P4_a'));
    await settle();
    click(modeBtn('Auto'));
    await settle();
    expect(dlg().querySelector('input[data-pin]')).not.toBeNull();
  });

  it('beder serveren om koden (403), selv om visningen ikke troede det, vises kodefeltet bagefter', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    click(modeBtn('Auto'));
    await settle();
    expect(dlg().querySelector('input[data-pin]')).toBeNull();
    failNext = new ApiError(403, 'Symbolet er låst — indtast koden');
    click(button('Skift til auto'));
    await settle();
    expect(dialogText()).toContain('indtast koden');
    expect(dlg().querySelector('input[data-pin]')).not.toBeNull();
    expect(document.querySelector('.dialog')).not.toBeNull();
  });

  it('uden lås på den viste position ingen kodefelt (P1 har ingen lås)', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    click(modeBtn('Auto'));
    await settle();
    expect(dlg().querySelector('input[data-pin]')).toBeNull();
  });

  it('bekræftelsesknappen har fast plads: altid først i rækken, grå uden valg, og Annullér står sidst', async () => {
    click(target.querySelector('#P1_a'));
    await settle();
    const row = () => [...dlg().querySelectorAll<HTMLButtonElement>('.fp-actions > button')];
    expect(row().map((b) => b.className.includes('act') || b.className.includes('cancel'))).toEqual([true, true]);
    expect(row()[0].disabled).toBe(true);
    expect(row()[0].textContent).toContain('Vælg position eller driftsart');
    click(posBtn('Til'));
    await settle();
    expect(row().length).toBe(2);
    expect(row()[0].disabled).toBe(false);
    expect(row()[0].textContent?.trim()).toBe('Skift til Til');
    expect(row()[1].textContent?.trim()).toBe('Annullér');
    click(modeBtn('Auto'));
    await settle();
    expect(row().length).toBe(2);
    expect(row()[0].textContent?.trim()).toBe('Skift til auto');
    expect(row()[1].textContent?.trim()).toBe('Annullér');
  });
});

describe('symboler uden driftsart er uændrede', () => {
  it('et almindeligt klik åbner dialogen som før (bekræftelse), uden driftsart-sektion, og positionerne er aktive', async () => {
    click(target.querySelector('#P2_a'));
    await settle();
    expect(document.querySelector('.dialog')).not.toBeNull();                  // confirm: true → dialog som før
    expect(dlg().querySelector('.fp-mode')).toBeNull();
    expect(dlg().querySelector('.mode-why')).toBeNull();
    expect(posBtn('Til').disabled).toBe(false);
    click(posBtn('Til'));
    await settle();
    click(button('Skift til Til'));
    await settle();
    expect(posts).toEqual([{ path: '/api/drawings/d1/symbols/P2/operate', body: { position: 1, expected: 0 } }]);
  });

  it('Shift+klik åbner faceplaten for et betjent symbol, hvor et almindeligt klik skifter direkte', async () => {
    click(target.querySelector('#P3_a'), { shiftKey: true });
    await settle();
    expect(dlg().classList.contains('faceplate')).toBe(true);
    expect(posts).toEqual([]);
    click(button('Annullér'));
    await settle();
    click(target.querySelector('#P3_a'));                                      // uden Shift: som før, to positioner uden bekræftelse skifter straks
    await settle();
    expect(posts).toEqual([{ path: '/api/drawings/d1/symbols/P3/operate', body: { position: 1, expected: 0 } }]);
  });
});
