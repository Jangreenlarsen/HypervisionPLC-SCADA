// Tastaturgenveje i editorerne (Delete, piletaster, Ctrl+Z …) må ikke virke, mens et modalt vindue står oven på siden — login-overlayet
// ved udløbet session eller en spørgsmålsdialog (UI-2). Begge har `aria-modal="true"`, og siden bagved er `inert`.

/** Skal en tastetryk ignoreres, fordi et modalt vindue er åbent, eller fordi målet ligger i en inert del af siden? */
export function shortcutsBlocked(target?: EventTarget | null, doc: Document = document): boolean {
  if (doc.querySelector('[aria-modal="true"]')) return true;
  return target instanceof Element && target.closest('[inert]') !== null;
}
