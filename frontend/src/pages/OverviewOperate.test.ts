// Overview: sikker betjening (F-01, F-02, F-03) som operatøren oplever den — dialog med levende værdi, Enter på knapper,
// spærring ved tabt forbindelse/dårlig kvalitet og spærre mod dobbeltklik (jsdom; serveren og WebSocket er afløst af stubs).
import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect id="Knap" width="10" height="10"/>'
  + '<rect id="Direkte" x="20" width="10" height="10"/></svg>';
const META = { unit: '', decimals: null, description: 'Motor', plc: 'plc1', writable: true, is_bool: true };
const VIEW = {
  id: 'd1', name: 'Anlæg', version: 1, svg: SVG, orphaned_bindings: [], symbols: {},
  tags: { Motor: META, Pumpe: { ...META, description: 'Pumpe' } },
  bindings: [
    { element: 'Knap', tag: 'Motor', anim: 'click:toggle', params: { confirm: true } },
    { element: 'Direkte', tag: 'Pumpe', anim: 'click:toggle', params: { confirm: false } },
  ],
};

const posts: { path: string; body: any }[] = [];
let pending: ((v: unknown) => void)[] = [];
let live: { values: (v: Record<string, unknown>) => void; status: (connected: boolean) => void };

vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api');
  return {
    ...actual,
    get: vi.fn(async (path: string) => {
      if (path === '/api/drawings') return [{ id: 'd1', name: 'Anlæg' }];
      if (path.endsWith('/view')) return VIEW;
      return {};
    }),
    post: vi.fn((path: string, body: any) => {
      posts.push({ path, body });
      return new Promise((resolve) => { pending.push(() => resolve({ written: true, matches: true, warning: '' })); });
    }),
  };
});

vi.mock('../lib/live', () => ({
  LiveClient: class {
    onAlarms: unknown = null;
    constructor(onValues: (v: Record<string, unknown>) => void, onStatus: (p: Record<string, unknown>, c: boolean) => void) {
      live = { values: onValues, status: (c) => onStatus({}, c) };
    }
    subscribe() {}
    close() {}
  },
}));

import Overview from './Overview.svelte';

const good = (value: unknown, quality = 'good') => ({ value, quality, ts: 1, error: null });
let target: HTMLElement;
let app: Record<string, any>;
const settle = async () => { for (let i = 0; i < 6; i++) { flushSync(); await tick(); await new Promise((r) => setTimeout(r, 5)); } flushSync(); };
const click = (el: Element | null) => el!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
const button = (text: string) => [...target.ownerDocument.querySelectorAll<HTMLButtonElement>('.dialog button')].find((b) => b.textContent?.trim() === text)!;
const dialogText = () => document.querySelector('.dialog')?.textContent ?? '';

beforeEach(async () => {
  posts.length = 0;
  pending = [];
  (globalThis as any).ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} };
  location.hash = '#overview/d1';
  target = document.createElement('div');
  document.body.appendChild(target);
  app = mount(Overview, { target, props: { canOperate: true, route: 'overview/d1' } });
  await settle();
  live.status(true);
  live.values({ Motor: good(false), Pumpe: good(false) });
  await settle();
});
afterEach(() => {
  unmount(app);
  target.remove();
  document.body.innerHTML = '';
});

async function openToggleDialog() {
  click(target.querySelector('#Knap'));
  await settle();
  expect(document.querySelector('.dialog')).not.toBeNull();
}

describe('betjeningsdialogen viser den levende værdi (F-01)', () => {
  it('spørgsmålet følger værdien, mens dialogen er åben, og Bekræft sender det operatøren ser som expected', async () => {
    await openToggleDialog();
    const before = dialogText();
    live.values({ Motor: good(true) });
    await settle();
    expect(dialogText()).not.toBe(before);                         // teksten er opdateret (før: frossen)
    click(button('Bekræft'));
    await settle();
    expect(posts).toEqual([{ path: '/api/tags/Motor/toggle', body: { expected: true } }]);
  });

  it('knappen er deaktiveret med forklaring ved tabt forbindelse, og intet sendes', async () => {
    await openToggleDialog();
    live.status(false);
    await settle();
    expect(button('Bekræft').disabled).toBe(true);
    expect(dialogText()).toContain('Forbindelsen til SCADA-serveren er afbrudt');
    click(button('Bekræft'));
    await settle();
    expect(posts).toEqual([]);
    live.status(true);
    await settle();
    expect(button('Bekræft').disabled).toBe(false);                // genoprettet: spærringen er væk igen
  });

  it('knappen er deaktiveret ved dårlig eller ukendt kvalitet', async () => {
    await openToggleDialog();
    live.values({ Motor: good(false, 'comm_error') });
    await settle();
    expect(button('Bekræft').disabled).toBe(true);
    expect(dialogText()).toContain('ikke frisk');
    live.values({ Motor: good(null, 'unknown') });
    await settle();
    expect(button('Bekræft').disabled).toBe(true);
    expect(posts).toEqual([]);
  });
});

describe('Enter i dialogen (F-02)', () => {
  const enter = (el: Element) => el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));

  it('Enter på Annullér eller Bekræft sender ikke fra vinduets håndtering (knappen gør selv sit)', async () => {
    await openToggleDialog();
    enter(button('Annullér'));
    enter(button('Bekræft'));
    enter(document.body);
    await settle();
    expect(posts).toEqual([]);
    expect(document.querySelector('.dialog')).not.toBeNull();
  });

  it('Annullér annullerer, og Escape annullerer', async () => {
    await openToggleDialog();
    click(button('Annullér'));
    await settle();
    expect(document.querySelector('.dialog')).toBeNull();
    await openToggleDialog();
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    await settle();
    expect(document.querySelector('.dialog')).toBeNull();
    expect(posts).toEqual([]);
  });
});

describe('spærre mod dobbeltklik (F-03)', () => {
  it('et andet klik, mens kommandoen afventer svar, ignoreres; symbolet viser "sender"; derefter kan der trykkes igen', async () => {
    const el = target.querySelector('#Direkte')!;
    click(el);
    click(el);                                                      // dobbeltklik
    await settle();
    expect(posts).toEqual([{ path: '/api/tags/Pumpe/toggle', body: { expected: false } }]);
    expect(el.classList.contains('hv-sending')).toBe(true);
    expect(target.textContent).toContain('sender');
    pending.shift()!(null);                                         // svaret kommer
    await settle();
    expect(el.classList.contains('hv-sending')).toBe(false);
    click(el);
    await settle();
    expect(posts.length).toBe(2);                                   // nu er der plads til næste kommando
  });

  it('direkte klik uden forbindelse eller uden frisk værdi sendes ikke', async () => {
    live.status(false);
    await settle();
    click(target.querySelector('#Direkte'));
    await settle();
    live.status(true);
    live.values({ Pumpe: good(false, 'bad') });
    await settle();
    click(target.querySelector('#Direkte'));
    await settle();
    expect(posts).toEqual([]);
  });
});

describe('betjening med tastaturet (UI-6)', () => {
  const key = (el: Element, type: 'keydown' | 'keyup', repeat = false) =>
    el.dispatchEvent(new KeyboardEvent(type, { key: 'Enter', repeat, bubbles: true, cancelable: true }));

  it('klikbare elementer kan nås med Tab (tabindex, rolle, navn)', () => {
    const el = target.querySelector('#Knap')!;
    expect(el.getAttribute('tabindex')).toBe('0');
    expect(el.getAttribute('role')).toBe('button');
    expect(el.getAttribute('aria-label')).toBeTruthy();
  });

  it('Enter betjener først, når tasten slippes — auto-repeat (tasten holdes nede) åbner eller sender intet', async () => {
    const el = target.querySelector('#Knap')!;
    key(el, 'keydown');
    key(el, 'keydown', true);
    key(el, 'keydown', true);
    await settle();
    expect(document.querySelector('.dialog')).toBeNull();
    key(el, 'keyup');
    await settle();
    expect(document.querySelector('.dialog')).not.toBeNull();
    expect(document.activeElement?.textContent?.trim()).toBe('Annullér');   // bekræftelsen starter på Annullér: et Enter mere sender ikke
    expect(posts).toEqual([]);
  });

  it('et keyup uden et keydown på elementet (fx efter en dialog, der netop lukkede) betjener ikke', async () => {
    key(target.querySelector('#Knap')!, 'keyup');
    await settle();
    expect(document.querySelector('.dialog')).toBeNull();
  });
});
