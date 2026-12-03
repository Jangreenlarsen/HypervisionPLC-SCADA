// Vindues-rendering af lange lister (UI-4): kun rækkerne omkring det synlige udsnit tegnes, resten er to afstandsrækker (padTop/padBottom).
// Rækkerne har fast højde. Ren regning uden DOM, så den kan testes; ingen ekstern afhængighed.

export interface VirtualWindow { start: number; end: number; padTop: number; padBottom: number }

/** Lister op til så mange rækker tegnes helt — vindues-rendering lønner sig først ved lange lister. */
export const VIRTUAL_MIN = 150;
/** Ekstra rækker over og under det synlige, så en hurtig scroll ikke viser tomt. */
export const VIRTUAL_OVERSCAN = 12;

/**
 * Hvilke rækker skal tegnes?
 * @param total antal rækker i alt
 * @param offset hvor mange px listens top ligger OVER skærmens top (negativt: listen starter nede på skærmen)
 * @param viewH skærmens (det synlige udsnits) højde i px
 * @param rowH rækkehøjde i px
 */
export function virtualWindow(total: number, offset: number, viewH: number, rowH: number, overscan = VIRTUAL_OVERSCAN): VirtualWindow {
  if (!(total > 0) || !(rowH > 0)) return { start: 0, end: 0, padTop: 0, padBottom: 0 };
  const first = Math.floor(offset / rowH) - overscan;
  const last = Math.ceil((offset + Math.max(0, viewH)) / rowH) + overscan;
  const start = Math.min(total, Math.max(0, first));
  const end = Math.min(total, Math.max(start, last));
  return { start, end, padTop: start * rowH, padBottom: (total - end) * rowH };
}
