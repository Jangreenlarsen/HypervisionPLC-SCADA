// Login-overlay ved udløbet session (UI-2, F-04): siden bag overlayet afmonteres ikke, så ugemt arbejde overlever. Her ligger
// den rene beslutningslogik (testet i sessionGuard.test.ts); App.svelte bruger den.

export type ReloginOutcome = 'same' | 'other';

/** Hvem loggede ind i overlayet? Samme bruger: luk overlayet og fortsæt. En anden: rettigheder og tegninger kan være anderledes,
 *  så siden skal genindlæses (efter at brugeren er advaret om ugemte ændringer). Navne sammenlignes uden hensyn til store/små bogstaver
 *  (som loginet selv). */
export function reloginOutcome(expectedUser: string | null | undefined, gotUser: string): ReloginOutcome {
  return expectedUser && expectedUser.trim().toLowerCase() === gotUser.trim().toLowerCase() ? 'same' : 'other';
}

/** Hændelsen App sender på `window`, når en bruger er logget ind igen i overlayet — editorerne rydder så en gammel
 *  "sessionen er udløbet"-fejl og beder brugeren trykke Gem igen. */
export const RELOGIN_EVENT = 'scada:relogin';

/** Lyt på RELOGIN_EVENT. → funktion der afmelder igen (brug i `$effect(() => onRelogin(...))`). */
export function onRelogin(handler: () => void): () => void {
  window.addEventListener(RELOGIN_EVENT, handler);
  return () => window.removeEventListener(RELOGIN_EVENT, handler);
}

/** Rydder en gammel "sessionen er udløbet"-fejl efter et nyt login og peger på Gem. → true, hvis fejlen blev ryddet. */
export function clearSessionError(error: string): boolean {
  return error !== '' && isSessionError(error);
}

/** Teksten editorerne viser efter et nyt login (et fejlet gem genforsøges ikke automatisk: brugeren afgør det). */
export const RELOGIN_INFO = 'Du er logget ind igen — dine ændringer er bevaret. Tryk Gem for at gemme dem.';

/** Er fejlteksten en udløbet/manglende session (401)? Så rydder editorerne den efter et nyt login. */
export function isSessionError(message: string): boolean {
  return /sessionen er udløbet|ikke logget ind/i.test(message);
}
