// Tastaturgenveje i editorerne (Delete, piletaster, Ctrl+Z …) må ikke virke, mens et modalt vindue står oven på siden — login-overlayet
// ved udløbet session eller en spørgsmålsdialog (UI-2). Begge har `aria-modal="true"`, og siden bagved er `inert`.

/** Ligger et ANDET modalt vindue (spørgsmål, login-overlay) oven på `el`? Så er det ikke `el`s tur til at reagere på Escape/Enter (UI-6).
 *  Senere i dokumentet = ovenpå (spørgsmål og login-overlay monteres efter siden). */
export function modalAbove(el: Element | null, doc: Document = document): boolean {
  if (!el) return false;
  return [...doc.querySelectorAll('[aria-modal="true"]')].some((m) => m !== el && !!(el.compareDocumentPosition(m) & Node.DOCUMENT_POSITION_FOLLOWING));
}

/** Skal en tastetryk ignoreres, fordi et modalt vindue er åbent, eller fordi målet ligger i en inert del af siden? */
export function shortcutsBlocked(target?: EventTarget | null, doc: Document = document): boolean {
  if (doc.querySelector('[aria-modal="true"]')) return true;
  return target instanceof Element && target.closest('[inert]') !== null;
}
