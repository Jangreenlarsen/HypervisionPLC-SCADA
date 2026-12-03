// Kapløb mellem svar (UI-3): et svar fra et ældre kald (fx et langsomt poll) må ikke overskrive et nyere. Hvert kald tager et løbenummer
// før `await`; efter svaret tjekkes det, og er der startet et nyere kald i mellemtiden, kasseres svaret. Ren logik uden DOM/netværk.

export interface LatestOnly {
  /** Start et nyt kald; alle tidligere kald er hermed forældede. → kaldets løbenummer */
  next(): number;
  /** Er dette stadig det nyeste kald? */
  isLatest(token: number): boolean;
}

export function createLatestOnly(): LatestOnly {
  let seq = 0;
  return { next: () => ++seq, isLatest: (token) => token === seq };
}
