// NY-14: valget "hover-info på symbolerne" — gemt pr. bruger i browseren (localStorage, nøglen indeholder brugernavnet), på samme måde som
// alarmlyden (lib/alarmSound.ts). Standard efter rolle: til for tekniker og admin, fra for operatør og viewer, altid fra på driftpanelet.
import type { Role } from './api';

export const HOVER_KEY = 'scada.hoverInfo.';

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

function browserStore(): Store | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;   // localStorage er slået fra: valget følger standarden
  }
}

const keyFor = (username: string): string => `${HOVER_KEY}${username}`;

/** Standarden for en rolle (uden et gemt valg). */
export function hoverDefault(role: Role | string | undefined): boolean {
  return role === 'engineer' || role === 'admin';
}

/** Er hover-info slået til for brugeren? Et gemt valg vinder over rollens standard; driftpanelet har den aldrig. */
export function hoverEnabled(username: string, role: Role | string | undefined, store: Store | null = browserStore()): boolean {
  if (role === 'panel') return false;
  try {
    const v = username ? store?.getItem(keyFor(username)) : null;
    if (v === '1') return true;
    if (v === '0') return false;
  } catch {
    // ulæselig lagring: standarden gælder
  }
  return hoverDefault(role);
}

/** Gem valget. Returnerer false, hvis det ikke kunne gemmes (så brugeren ikke tror, det er husket). */
export function setHoverEnabled(username: string, on: boolean, store: Store | null = browserStore()): boolean {
  try {
    if (store === null || !username) return false;
    store.setItem(keyFor(username), on ? '1' : '0');
    return true;
  } catch {
    return false;
  }
}

/** Touch viser aldrig boksen (der er ingen "hover"); mus og pen gør. */
export const hoverPointerAllowed = (pointerType: string): boolean => pointerType !== 'touch';
