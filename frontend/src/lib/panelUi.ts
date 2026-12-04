// Driftpanelet (rollen "panel": en skærm i produktionen, ofte med touch og handsker) — BET-7 / F-17.
// 1) Alle betjeningsflader har mindst 44 x 44 px klikflade (WCAG 2.5.5). Klassen sættes på <body>, så også dialoger uden for
//    panelets hovedområde (spørgsmål, session udløbet) rammes — og INGEN anden rolle ændrer udseende (reglerne står i app.css).
// 2) "Log ud" kræver en bekræftelse: en tilfældig berøring af en skærm uden tastatur må ikke smide operatøren ud og efterlade en
//    skærm, som skal logges ind igen med adgangskode.
import { ask } from './ask';

/** Klassen på <body>, som app.css knytter de store klikflader til. */
export const PANEL_BODY_CLASS = 'panel-ui';

/** Minimum for klikfladen i panelvisningen, i CSS-pixels (stå i takt med app.css). */
export const PANEL_MIN_TARGET_PX = 44;

/** Slår panelvisningens store klikflader til/fra. Idempotent. */
export function setPanelUi(on: boolean, body: HTMLElement = document.body): void {
  body.classList.toggle(PANEL_BODY_CLASS, on);
}

/** Skal "Log ud" bekræftes for denne rolle? Kun driftpanelet (menuen "Log ud" for de andre roller er uændret). */
export function logoutNeedsConfirm(role: string | undefined): boolean {
  return role === 'panel';
}

/**
 * Bekræft "Log ud", hvis rollen kræver det. → true hvis brugeren skal logges ud.
 * Dialogen fokuserer Annullér (danger), og Escape/klik udenfor annullerer (AskDialog).
 */
export async function confirmLogout(role: string | undefined, askFn: typeof ask = ask): Promise<boolean> {
  if (!logoutNeedsConfirm(role)) return true;
  return askFn('Vil du logge ud af driftpanelet? Skærmen skal så logges ind igen med adgangskode.', { ok: 'Log ud', cancel: 'Annullér', danger: true });
}
