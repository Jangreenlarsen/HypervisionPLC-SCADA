// NY-10 (A12): kiosk-tilstand i UI'et for driftpanelet (rollen "panel"). Selve Chromium-kiosken (systemd, autostart) hører til
// deploy og er udskudt; her er det, browseren selv kan: skjul alt undtagen tegning, alarmklokke, version og Log ud, forhindr
// utilsigtet tekstmarkering og kontekstmenu, og hold skærmen vågen (Wake Lock API, hvis den findes).
//
// Slås til med `?kiosk=1` i adressen (huskes i browseren; `?kiosk=0` slår fra igen). Gælder kun for rollen "panel".

export const KIOSK_KEY = 'scada.kiosk';
export const KIOSK_BODY_CLASS = 'kiosk-ui';

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

function browserStore(): Store | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

/** `?kiosk=1|true|on` → true, `?kiosk=0|false|off` → false, ellers null (ikke angivet). */
export function kioskFromSearch(search: string): boolean | null {
  const v = new URLSearchParams(search).get('kiosk')?.toLowerCase();
  if (v === undefined || v === null) return null;
  if (v === '' || v === '1' || v === 'true' || v === 'on' || v === 'yes') return true;
  if (v === '0' || v === 'false' || v === 'off' || v === 'no') return false;
  return null;
}

/** Skal kiosk-tilstanden gælde? Adressen vinder over det gemte valg; uden begge er den slået fra. Gemmer et valg fra adressen. */
export function kioskRequested(search: string, store: Store | null = browserStore()): boolean {
  const fromUrl = kioskFromSearch(search);
  try {
    if (fromUrl !== null) {
      if (fromUrl) store?.setItem(KIOSK_KEY, '1'); else store?.removeItem(KIOSK_KEY);
      return fromUrl;
    }
    return store?.getItem(KIOSK_KEY) === '1';
  } catch {
    return fromUrl === true;   // lagring slået fra: adressen gælder kun, så længe den står der
  }
}

/** Kiosk gælder kun for driftpanelet — alle andre roller har uændret layout. */
export function kioskActive(role: string | undefined, requested: boolean): boolean {
  return role === 'panel' && requested;
}

const EDITABLE = 'input, textarea, select, [contenteditable="true"]';
function isEditable(t: EventTarget | null): boolean {
  const node = t as Node | null;
  const el = (node as Element | null)?.closest ? (node as Element) : node?.parentElement;   // en tekstnode har ingen closest()
  return !!el?.closest?.(EDITABLE);
}

/**
 * Slå kiosk-adfærden til: klassen på <body> (app.css), ingen kontekstmenu og ingen tekstmarkering uden for indtastningsfelter.
 * Returnerer en funktion, der slår det fra igen. Idempotent pr. kald (kald ikke to gange uden at rydde op).
 */
export function enableKiosk(doc: Document = document): () => void {
  doc.body.classList.add(KIOSK_BODY_CLASS);
  const noMenu = (e: Event): void => { if (!isEditable(e.target)) e.preventDefault(); };
  const noSelect = (e: Event): void => { if (!isEditable(e.target)) e.preventDefault(); };
  doc.addEventListener('contextmenu', noMenu);
  doc.addEventListener('selectstart', noSelect);
  return () => {
    doc.body.classList.remove(KIOSK_BODY_CLASS);
    doc.removeEventListener('contextmenu', noMenu);
    doc.removeEventListener('selectstart', noSelect);
  };
}

interface WakeLockSentinelLike { release(): Promise<void>; addEventListener?(t: string, cb: () => void): void }
interface WakeLockNav { wakeLock?: { request(type: 'screen'): Promise<WakeLockSentinelLike> } }

export interface KeepAwake { supported: boolean; stop(): void }

/**
 * Hold skærmen vågen med Wake Lock API. Fail-soft: findes API'et ikke (ældre Chromium, usikker kontekst) eller afvises kravet
 * (batterisparer, fanen skjult), sker der intet — kun en advarsel i konsollen. Låsen frigives af browseren, når fanen skjules;
 * den tages igen, når fanen vises.
 */
export function keepAwake(nav: WakeLockNav = navigator, doc: Document = document): KeepAwake {
  const api = nav.wakeLock;
  if (!api) return { supported: false, stop: () => {} };
  let sentinel: WakeLockSentinelLike | null = null;
  let stopped = false;
  const acquire = async (): Promise<void> => {
    if (stopped || sentinel || doc.visibilityState === 'hidden') return;
    try {
      const s = await api.request('screen');
      if (stopped) { await s.release().catch(() => {}); return; }
      sentinel = s;
      s.addEventListener?.('release', () => { if (sentinel === s) sentinel = null; });
    } catch (e) {
      console.warn('Wake Lock (hold skærmen vågen) kunne ikke tages:', (e as Error).message ?? e);
    }
  };
  const onVisible = (): void => { if (doc.visibilityState === 'visible') void acquire(); };
  doc.addEventListener('visibilitychange', onVisible);
  void acquire();
  return {
    supported: true,
    stop: () => {
      stopped = true;
      doc.removeEventListener('visibilitychange', onVisible);
      const s = sentinel;
      sentinel = null;
      void s?.release().catch(() => {});
    },
  };
}
