// Symbolpaletten i Tegn: søgefilter, "Mine symboler" (gemt pr. bruger på serveren) og de to symboler med egne indstillinger
// (display med egne cifre, omskifter med egne positioner). Tilstanden ligger her, så den overlever, at sektionen foldes sammen
// (uddraget af DrawEditor, QA-6).
import { get, put } from '../api';
import { defs, library } from '../libraryStore.svelte';
import { symbolsIn as libSymbolsIn } from '../library';
import { knownFavorites } from '../palette';
import { MAX_DIGITS, MIN_DIGITS, segDisplaySvg } from '../segDisplay';
import { selectorSymbol, withName, type SymbolDef } from '../symbols';
import type { DrawSession } from './session.svelte';

export class PaletteState {
  constructor(private readonly s: DrawSession) {}

  symbolFilter = $state('');
  favorites = $state<string[]>([]);
  favError = $state('');
  // Display med egne cifre (v2.9.0): 7- eller 11-segment, 1–16 cifre
  displayKind = $state<'7' | '11'>('7');
  displayDigits = $state(4);
  selectorLabels = $state('Hånd, 0, Auto');
  selectorError = $state('');

  private known = (): Set<string> => new Set(defs().map((x) => x.id));

  loadFavorites = async (): Promise<void> => {
    try {
      this.favorites = knownFavorites((await get<{ symbols: string[] }>('/api/auth/me/palette')).symbols, this.known());
    } catch (e) {
      this.favError = `Mine symboler kunne ikke hentes: ${(e as Error).message}`;
    }
  };

  saveFavorites = async (next: string[]): Promise<void> => {
    const before = this.favorites;
    this.favorites = next;   // vis ændringen med det samme; rul tilbage, hvis serveren afviser
    this.favError = '';
    try {
      this.favorites = knownFavorites((await put<{ symbols: string[] }>('/api/auth/me/palette', { symbols: next })).symbols, this.known());
    } catch (e) {
      this.favorites = before;
      this.favError = `Mine symboler kunne ikke gemmes: ${(e as Error).message}`;
    }
  };

  /** "Mine symboler" (v0.78.0): brugerens egen sektion øverst, filtreret med søgefeltet. */
  mine = (): SymbolDef[] => {
    const q = this.symbolFilter.trim().toLowerCase();
    const all = defs();
    return this.favorites.map((id) => all.find((x) => x.id === id)).filter((x): x is SymbolDef => !!x && (!q || x.label.toLowerCase().includes(q) || x.hint.toLowerCase().includes(q)));
  };

  // Sektionerne og rækkefølgen kommer fra bibliotekets opdeling (Opsætning › Symboler); egne symboler er med (v3.28.0)
  symbolsIn = (cat: string): SymbolDef[] => libSymbolsIn(defs(), library.layout, cat, this.symbolFilter);

  insertDisplay = (): void => {
    const ed = this.s.ed;
    if (!ed) return;
    const kind = this.displayKind === '11' ? 11 : 7;
    const n = Math.min(MAX_DIGITS, Math.max(MIN_DIGITS, Math.round(Number(this.displayDigits)) || MIN_DIGITS));
    this.displayDigits = n;
    ed.insertSymbol(withName(segDisplaySvg(kind, n), ed.uniqueName(`${kind}-segment display`)), `segdisplay${kind}`);
    this.s.track.mark();
    this.s.info = `Displayet med ${n} ${n === 1 ? 'ciffer' : 'cifre'} er indsat — tryk "Opsæt symbol (6 trin)" i panelet til højre og vælg det tal-tag, det skal vise.`;
  };

  /** Omskifter med de positioner brugeren har skrevet (2-8, adskilt med komma). */
  insertSelector = (): void => {
    this.selectorError = '';
    try {
      const svg = selectorSymbol(this.selectorLabels.split(','));
      const ed = this.s.ed;
      if (!ed) return;
      ed.insertSymbol(withName(svg, ed.uniqueName('Omskifter')), 'omskifter');
      this.s.track.mark();
      this.s.info = 'Omskifteren er indsat — tryk "Opsæt symbol (6 trin)" i panelet til højre for at koble den til PLC\'en.';
    } catch (e) {
      this.selectorError = (e as Error).message;
    }
  };
}
