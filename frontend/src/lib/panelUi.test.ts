import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';
import { askQueue } from './ask';
import { PANEL_BODY_CLASS, confirmLogout, logoutNeedsConfirm, setPanelUi } from './panelUi';

describe('driftpanelets log ud (BET-7)', () => {
  it('kun rollen panel skal bekræfte', () => {
    expect(logoutNeedsConfirm('panel')).toBe(true);
    for (const r of ['viewer', 'operator', 'engineer', 'admin', undefined]) expect(logoutNeedsConfirm(r)).toBe(false);
  });

  it('andre roller: ingen dialog, logger ud straks', async () => {
    const askFn = vi.fn();
    expect(await confirmLogout('operator', askFn)).toBe(true);
    expect(await confirmLogout('admin', askFn)).toBe(true);
    expect(askFn).not.toHaveBeenCalled();
  });

  it('panel: spørger som farlig handling (fokus på Annullér), Annullér/Esc → ingen log ud', async () => {
    const askFn = vi.fn().mockResolvedValue(false);
    expect(await confirmLogout('panel', askFn)).toBe(false);
    expect(askFn).toHaveBeenCalledOnce();
    expect(askFn.mock.calls[0][1]).toMatchObject({ ok: 'Log ud', cancel: 'Annullér', danger: true });
    askFn.mockResolvedValue(true);
    expect(await confirmLogout('panel', askFn)).toBe(true);
  });

  it('panel med den rigtige dialogkø: venter på svar, Annullér (null) logger ikke ud, OK gør', async () => {
    const p = confirmLogout('panel');
    const req = get(askQueue)[0];
    expect(req.danger).toBe(true);
    expect(req.input).toBeNull();
    req.resolve(null);                      // Annullér / Escape / klik udenfor
    expect(await p).toBe(false);
    const q = confirmLogout('panel');
    get(askQueue)[0].resolve('');           // OK
    expect(await q).toBe(true);
    expect(get(askQueue)).toEqual([]);
  });

  it('klassen for store klikflader sættes og fjernes på body', () => {
    setPanelUi(true);
    expect(document.body.classList.contains(PANEL_BODY_CLASS)).toBe(true);
    setPanelUi(true);
    setPanelUi(false);
    expect(document.body.classList.contains(PANEL_BODY_CLASS)).toBe(false);
  });
});
