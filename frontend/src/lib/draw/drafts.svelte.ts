// Autosave-kladde (UI-2, F-04): ugemt arbejde ligger i browserens localStorage (pr. bruger og tegning), til det er gemt.
// Uddraget af DrawEditor (QA-6) — tilstanden ligger her, resten af siden i DrawSession.
import { onDestroy, onMount } from 'svelte';
import { ask as askUser } from '../ask';
import { get, type Me } from '../api';
import { browserStore, draftKey, newerVersionSince, pruneDrafts, readDraft, removeDraft, writeDraft } from '../draft';
import { RELOGIN_EVENT, RELOGIN_INFO, isSessionError } from '../sessionGuard';
import type { Version } from './editorTypes';
import type { DrawSession } from './session.svelte';

export class DraftSession {
  constructor(private readonly s: DrawSession) {}

  draftUser = $state<string | null>(null);   // uden brugernavn ingen kladder (de skal ikke deles mellem brugere)
  draftNote = $state('');                    // hvorfor kladden ikke kunne gemmes (fuldt lager, for stor tegning)
  // En kladde, brugeren har valgt at BEHOLDE ved åbning: autosave må ikke overskrive den uden at spørge (ved første ændring)
  private keptKey: string | null = null;
  private keptWhen = 0;
  private keptPaused = false;          // brugeren valgte "behold": ingen autosave for denne tegning, til kladden er væk eller siden skiftet
  private askingKept = false;

  /** Ved åbning af siden: ryd gamle kladder (> 30 dage) og find brugeren, kladderne hører til. */
  init = async (): Promise<void> => {
    const store = browserStore();
    if (store) pruneDrafts(store);            // kladder ældre end 30 dage ryddes
    try {
      this.draftUser = (await get<Me>('/api/auth/me')).username;
    } catch (e) {
      console.error('Kladder slået fra (brugeren kunne ikke hentes):', e);   // uden bruger ingen kladder; editoren virker som før
    }
  };

  onBeforeUnload = (e: BeforeUnloadEvent) => {
    if (this.s.dirty) { this.writeDraftNow(); e.preventDefault(); }   // sidste chance: kladden skrives med det samme
  };
  onHidden = () => { if (document.visibilityState === 'hidden') this.writeDraftNow(); };   // fanen skjules (kan blive lukket af browseren)
  // Efter et nyt login i overlayet (App.svelte): ryd en gammel "sessionen er udløbet"-fejl — gemmet genforsøges ikke automatisk
  onRelogin = () => { if (this.s.error && isSessionError(this.s.error)) { this.s.error = ''; this.s.info = RELOGIN_INFO; } };

  draftKeyNow = (): string | null => (this.draftUser === null ? null : draftKey(this.draftUser, this.s.current?.id ?? null));
  clearDraftKey = (key: string): void => {
    const store = browserStore();
    if (store) removeDraft(store, key);
  };

  clearDraftNow = (): void => {
    const key = this.draftKeyNow();
    if (key !== null) {
      if (key === this.keptKey) { this.keptKey = null; this.keptPaused = false; }   // den beholdte kladde slettes ALDRIG automatisk (heller ikke efter gem/kassér)
      else this.clearDraftKey(key);
    }
    this.draftNote = '';
  };

  /** Debounce-tikket: spørg først, hvis en beholdt kladde ville blive overskrevet. */
  autosaveTick = async (): Promise<void> => {
    const key = this.draftKeyNow();
    if (key !== null && key === this.keptKey) {
      if (this.keptPaused || this.askingKept) return;
      this.askingKept = true;
      try {
        const when = new Date(this.keptWhen).toLocaleString('da-DK', { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' });
        if (await askUser(`Der ligger stadig en kladde fra ${when}, som du valgte at beholde. Autosave vil overskrive den med dine nuværende ændringer. Overskriv den?`,
            { ok: 'Overskriv kladden', cancel: 'Behold kladden (ingen autosave)', danger: true })) {
          this.keptKey = null;
        } else {
          this.keptPaused = true;
          this.draftNote = 'Autosave er sat på pause, fordi du beholdt en tidligere kladde — gem på serveren, så dine ændringer ikke går tabt.';
          return;
        }
      } finally {
        this.askingKept = false;
      }
    }
    this.writeDraftNow();
  };

  writeDraftNow = (): void => {
    const key = this.draftKeyNow();
    const store = browserStore();
    if (!this.s.ed || !this.s.ready || key === null || !this.s.track.dirty) return;
    if (key === this.keptKey) return;     // den beholdte kladde overskrives aldrig bag brugerens ryg (heller ikke ved skjult fane/luk)
    if (!store) { this.draftNote = 'Browseren tillader ikke at gemme en kladde (localStorage er slået fra).'; return; }
    try {
      const svg = this.s.ed.previewSvg();   // rører hverken valget eller et igangværende træk (modsat getSvg)
      if (svg) {
        const r = writeDraft(store, key, { svg, savedAt: Date.now(), base: this.s.baseLatest, from: this.s.loadedVersion }, { keep: [this.keptKey] });
        this.draftNote = r.error ?? '';
        if (r.evicted > 0) {
          this.s.info = `Browserens lager var fuldt: ${r.evicted} ældre kladde${r.evicted === 1 ? '' : 'r'} fra andre tegninger er slettet for at gøre plads til denne.`;
        }
      }
    } catch (e) {
      this.draftNote = `Kladden kunne ikke læses fra tegneeditoren (${(e as Error).message}).`;
      console.error('Autosave af kladde fejlede:', e);
    }
  };

  /** Hvem gemte version `version` af tegningen (audit-loggen; kun til beskeden — tom ved fejl)? */
  versionAuthor = async (drawingId: string, version: number): Promise<string> => {
    try {
      const rows = await get<{ username: string; target: string; detail: { version?: number } }[]>('/api/audit?limit=200&action=drawing.version');
      return rows.find((r) => r.target === drawingId && r.detail?.version === version)?.username ?? '';
    } catch (e) {
      console.error('Kunne ikke finde, hvem der gemte version', version, e);   // navnet er kun pynt på beskeden
      return '';
    }
  };

  /** Efter indlæsning: findes en ugemt kladde? Tilbyd at gendanne den eller kassere den — også når en nyere version er gemt siden
   *  (versionsnumre sammenlignes, aldrig ure): kladden kasseres aldrig automatisk. */
  offerDraft = async (drawingId: string | null, latest: Version | null): Promise<void> => {
    const store = browserStore();
    if (!this.s.ed || this.draftUser === null || !store) return;
    const key = draftKey(this.draftUser, drawingId);
    const rec = readDraft(store, key);
    if (!rec) return;
    const newer = drawingId !== null && latest !== null && newerVersionSince(rec, latest.version);
    const when = new Date(rec.savedAt).toLocaleString('da-DK', { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' });
    const from = rec.from !== undefined && rec.from !== null ? ` (åbnet fra version ${rec.from})` : '';
    const what = drawingId === null ? 'en ny tegning' : 'denne tegning';
    let warn = '';
    if (newer && drawingId !== null && latest !== null) {
      const by = await this.versionAuthor(drawingId, latest.version);
      const at = new Date(latest.created_at * 1000).toLocaleTimeString('da-DK', { hour: '2-digit', minute: '2-digit' });
      warn = `\n\nBemærk: Version ${latest.version} er gemt${by ? ` af ${by}` : ''} kl. ${at}, efter at kladden blev lavet (den bygger på version ${rec.base}). `
        + 'Gendanner du kladden, får du en konflikt-advarsel, når du gemmer.';
    }
    if (await askUser(`Der ligger en ugemt kladde af ${what} fra ${when}${from} — fx fra en lukket fane eller en udløbet session. Vil du gendanne den?${warn}`,
        { ok: 'Gendan kladde', cancel: 'Kassér' })) {
      if (this.s.ed.load(rec.svg)) {
        this.s.track.mark();
        if (drawingId !== null && rec.base !== null) this.s.baseLatest = rec.base;   // gem sender kladdens basis → 409, hvis en nyere version findes
        this.s.dupNames = this.s.ed.duplicateNames();
        this.s.readSize();
        this.s.info = newer && latest !== null
          ? `Kladden er gendannet, men den bygger på version ${rec.base}, og version ${latest.version} er gemt siden — du får en konflikt-advarsel, når du gemmer.`
          : 'Kladden er gendannet — tryk Gem kladde eller Gem og udgiv for at gemme den på serveren.';
      } else {
        this.s.error = 'Kladden kunne ikke indlæses i tegneeditoren — den ligger stadig i browseren.';
      }
    } else if (await askUser('Kassér kladden for godt?', { ok: 'Kassér kladden', cancel: 'Behold kladden', danger: true })) {
      removeDraft(store, key);
    } else {
      this.keptKey = key;                  // beholdt: autosave overskriver den ikke uden at spørge
      this.keptWhen = rec.savedAt;
      this.keptPaused = false;
    }
  };

  /** Lyttere (luk/skjul fane, nyt login) og debounce-tikket ~2 s efter sidste ændring. Kaldes ved oprettelsen af siden. */
  install(): void {
    onMount(() => {
      window.addEventListener('beforeunload', this.onBeforeUnload);
      document.addEventListener('visibilitychange', this.onHidden);
      window.addEventListener(RELOGIN_EVENT, this.onRelogin);
    });
    onDestroy(() => {
      window.removeEventListener('beforeunload', this.onBeforeUnload);
      document.removeEventListener('visibilitychange', this.onHidden);
      window.removeEventListener(RELOGIN_EVENT, this.onRelogin);
    });
    // Debounce ~2 s efter sidste ændring
    $effect(() => {
      void this.s.track.rev;
      if (!this.s.track.dirty || !this.s.ready || this.draftUser === null) return;
      const t = setTimeout(() => void this.autosaveTick(), 2000);
      return () => clearTimeout(t);
    });
  }
}
