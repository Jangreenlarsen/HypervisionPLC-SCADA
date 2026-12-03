import { describe, expect, it } from 'vitest';
import { focusables, trapFocus, wrapTarget } from './focusTrap';

describe('wrapTarget', () => {
  it('Tab på det sidste og Shift+Tab på det første går rundt; ellers lader vi browseren om det', () => {
    expect(wrapTarget(3, 2, false)).toBe(0);
    expect(wrapTarget(3, 0, true)).toBe(2);
    expect(wrapTarget(3, 1, false)).toBeNull();
    expect(wrapTarget(3, 1, true)).toBeNull();
  });
  it('fokus uden for vinduet hentes ind; et tomt vindue har intet at gå rundt i', () => {
    expect(wrapTarget(3, -1, false)).toBe(0);
    expect(wrapTarget(3, -1, true)).toBe(2);
    expect(wrapTarget(0, -1, false)).toBeNull();
  });
});

describe('trapFocus', () => {
  const setup = () => {
    document.body.innerHTML = '<button id="opener">Åbn</button><div id="dlg" tabindex="-1"><button id="a">A</button><button id="b" disabled>B</button><button id="c">C</button></div>';
    (document.getElementById('opener') as HTMLElement).focus();
    return document.getElementById('dlg') as HTMLElement;
  };
  const tab = (el: Element, shiftKey = false) => { const e = new KeyboardEvent('keydown', { key: 'Tab', shiftKey, bubbles: true, cancelable: true }); el.dispatchEvent(e); return e; };

  it('springer deaktiverede knapper over, og Tab fra den sidste går til den første (og tilbage med Shift)', () => {
    const dlg = setup();
    expect(focusables(dlg).map((e) => e.id)).toEqual(['a', 'c']);
    const t = trapFocus(dlg);
    document.getElementById('c')!.focus();
    expect(tab(dlg).defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe('a');
    expect(tab(dlg, true).defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe('c');
    t.destroy();
  });

  it('startfokus på data-autofocus (fx Annullér), og fokus tilbage til det der havde det ved lukning', async () => {
    const dlg = setup();
    document.getElementById('c')!.setAttribute('data-autofocus', '');
    const t = trapFocus(dlg);
    await Promise.resolve();
    expect(document.activeElement?.id).toBe('c');
    t.destroy();
    expect(document.activeElement?.id).toBe('opener');
  });
});
