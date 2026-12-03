// Den gemte hjælper-samtale (sessionStorage). Egen lille modul, så App kan rydde den ved logout uden at hente hjælperens
// markdown-bibliotek i den første indlæsning (UI-5).
export const STORE = 'hv-assist-turns';

/** Ryd den gemte samtale (SIK-11): kaldes ved logout og brugerskift, så næste bruger af samme browserfane ikke ser den. */
export function clearTurns(): void {
  try {
    sessionStorage.removeItem(STORE);
  } catch {
    // sessionStorage utilgængelig: der er heller intet gemt at rydde
  }
}
