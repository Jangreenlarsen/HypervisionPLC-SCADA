// Tastaturet i modale vinduer (UI-6): Tab/Shift+Tab cirkulerer inden for vinduet, startfokus lander i vinduet (på et element med
// `data-autofocus`, ellers det første), og fokus gives tilbage, hvor det var, når vinduet lukkes. Brug: `<div role="dialog" use:trapFocus>`.

const FOCUSABLE = 'a[href], button, input:not([type="hidden"]), select, textarea, [tabindex]:not([tabindex="-1"])';

/** Elementer i `root` der kan få fokus (ikke deaktiverede, ikke skjulte eller inerte). */
export function focusables(root: ParentNode): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) =>
    !(el as HTMLButtonElement).disabled && el.getAttribute('tabindex') !== '-1' && !el.closest('[inert],[hidden]'));
}

/** Hvor skal fokus hen ved Tab? → indeks der tvinges (omvikling), eller null: lad browseren flytte fokus som sædvanligt. */
export function wrapTarget(count: number, index: number, shift: boolean): number | null {
  if (count <= 0) return null;
  if (index < 0) return shift ? count - 1 : 0;          // fokus er uden for vinduet: hent det ind
  if (shift && index === 0) return count - 1;
  if (!shift && index === count - 1) return 0;
  return null;
}

export function trapFocus(node: HTMLElement): { destroy(): void } {
  const doc = node.ownerDocument;
  const previous = doc.activeElement as (HTMLElement | SVGElement) | null;   // også et SVG-element i en tegning kan have fokus
  queueMicrotask(() => {
    if (node.contains(doc.activeElement)) return;      // et felt i vinduet har selv taget fokus (autofocus)
    const first = node.querySelector<HTMLElement>('[data-autofocus]') ?? focusables(node)[0] ?? node;
    first.focus();
  });
  const onKey = (e: KeyboardEvent): void => {
    if (e.key !== 'Tab') return;
    const list = focusables(node);
    if (!list.length) { e.preventDefault(); node.focus(); return; }
    const to = wrapTarget(list.length, list.indexOf(doc.activeElement as HTMLElement), e.shiftKey);
    if (to !== null) { e.preventDefault(); list[to].focus(); }
  };
  node.addEventListener('keydown', onKey);
  return {
    destroy() {
      node.removeEventListener('keydown', onKey);
      // fokus tilbage, hvor brugeren var — men kun hvis det ikke allerede er flyttet til noget andet
      const a = doc.activeElement;
      if (previous && previous !== doc.body && previous.isConnected && (!a || a === doc.body || node.contains(a))) previous.focus();
    },
  };
}
