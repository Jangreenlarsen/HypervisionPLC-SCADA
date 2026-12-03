// NY-2: valgfri lyd og skærmlæser-besked ved en NY ukvitteret alarm. Slået fra som standard og gemt pr. browser (localStorage).
// Lyden laves med Web Audio API (ingen lydfiler). Browserens autoplay-regel respekteres: lyd kræver, at brugeren har rørt
// siden mindst én gang; indtil da afspilles intet (og det er ikke en fejl).
import type { Alarm } from './api';

export const SOUND_KEY = 'scada.alarmSound';

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

function browserStore(): Store | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;   // localStorage er slået fra: lyden er så bare slået fra
  }
}

export function soundEnabled(store: Store | null = browserStore()): boolean {
  try {
    return store?.getItem(SOUND_KEY) === '1';
  } catch {
    return false;
  }
}

/** Slå lyden til/fra. Returnerer false, hvis valget ikke kunne gemmes (så brugeren ikke tror, den er slået til). */
export function setSoundEnabled(on: boolean, store: Store | null = browserStore()): boolean {
  try {
    if (store === null) return false;
    if (on) store.setItem(SOUND_KEY, '1'); else store.removeItem(SOUND_KEY);
    return true;
  } catch {
    return false;
  }
}

/**
 * Finder de alarmer, der er NYE og ukvitterede, siden sidste kald. Det første kald (siden åbnede, eller serveren sendte listen
 * ved forbindelsen) giver ingenting, men husker listen — så en genindlæsning af siden med ukvitterede alarmer larmer ikke.
 * En alarm, der allerede var ukvitteret, melder sig ikke igen ved en genforbindelse; først når den er væk (kvitteret/ophørt)
 * og kommer igen.
 */
export class AlarmWatcher {
  private seen: Set<string> | null = null;

  update(active: Alarm[]): Alarm[] {
    const unacked = active.filter((a) => a.state === 'active_unack');
    const now = new Set(unacked.map((a) => a.key));
    const fresh = this.seen === null ? [] : unacked.filter((a) => !this.seen!.has(a.key));
    this.seen = now;
    return fresh;
  }

  reset(): void {
    this.seen = null;
  }
}

const PRIO_WORD: Record<string, string> = { high: 'høj prioritet', medium: 'medium prioritet', low: 'lav prioritet' };
const PRIO_ORDER: Record<string, number> = { high: 0, medium: 1, low: 2 };
/** En prioritet serveren ikke kender (fremtidig værdi, manglende felt) behandles som den laveste og får en neutral tekst. */
const prioWord = (p: string): string => PRIO_WORD[p] ?? 'ukendt prioritet';
const prioOrder = (p: string): number => PRIO_ORDER[p] ?? 3;

/** Teksten til skærmlæseren (aria-live): højeste prioritet først, og antallet hvis der er flere. */
export function announcement(fresh: Alarm[]): { text: string; urgent: boolean } | null {
  if (!fresh.length) return null;
  const sorted = [...fresh].sort((a, b) => prioOrder(a.priority) - prioOrder(b.priority));
  const first = sorted[0];
  const more = sorted.length > 1 ? ` og ${sorted.length - 1} andre nye alarmer` : '';
  return { text: `Ny alarm, ${prioWord(first.priority)}: ${first.message}${more}`, urgent: first.priority === 'high' };
}

/** Tonehøjde og antal bip efter højeste prioritet: høj = tre hurtige høje, medium = to, lav = ét dybt. */
export function beepPattern(fresh: Alarm[]): { freq: number; count: number } {
  if (fresh.some((a) => a.priority === 'high')) return { freq: 988, count: 3 };
  if (fresh.some((a) => a.priority === 'medium')) return { freq: 784, count: 2 };
  return { freq: 587, count: 1 };
}

let ctx: AudioContext | null = null;

function audioContext(): AudioContext | null {
  if (ctx) return ctx;
  try {
    const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return null;
    ctx = new Ctor();
  } catch {
    ctx = null;   // ingen lyd i denne browser
  }
  return ctx;
}

/** Kaldes ved en brugerhandling (klik/tastetryk): låser lyden op, så en senere alarm kan høres. */
export function unlockAudio(): void {
  const c = audioContext();
  if (c && c.state === 'suspended') void c.resume().catch(() => {});
}

/** Afspil bip for de nye alarmer. Returnerer false, hvis intet kunne afspilles (browseren blokerer eller mangler lyd). */
export function playAlarm(fresh: Alarm[]): boolean {
  const c = audioContext();
  if (!c || c.state !== 'running') {
    if (c) void c.resume().catch(() => {});   // hjælper kun, hvis brugeren har rørt siden
    return false;
  }
  const { freq, count } = beepPattern(fresh);
  const t0 = c.currentTime;
  for (let i = 0; i < count; i++) {
    const osc = c.createOscillator();
    const gain = c.createGain();
    osc.type = 'sine';
    osc.frequency.value = freq;
    const start = t0 + i * 0.28;
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(0.25, start + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.2);
    osc.connect(gain).connect(c.destination);
    osc.start(start);
    osc.stop(start + 0.22);
  }
  return true;
}
