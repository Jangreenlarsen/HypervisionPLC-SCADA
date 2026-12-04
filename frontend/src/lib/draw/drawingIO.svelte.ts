// Tegn: at åbne, oprette, gemme, udgive og slette tegninger (uddraget af DrawEditor, QA-6). Al tilstand ligger i DrawSession;
// her er handlingerne. Autosave-kladder: drafts.svelte.ts.
import { rememberDrawing } from '../nav';
import { ask as askUser } from '../ask';
import { ApiError, get, patch, post } from '../api';
import { SYMBOLS } from '../symbols';
import { setLeaveGuard } from '../leaveGuard';
import { onDestroy, onMount } from 'svelte';
import { conflictBody, conflictText } from '../saveConflict';
import { deleteDrawingFlow } from '../drawingDelete';
import { symbolsHref } from '../symbolRoute';
import { latestOf, type Detail, type Report, type ScadaApi } from './editorTypes';
import type { DrawSession } from './session.svelte';

export class DrawingIO {
  constructor(private readonly s: DrawSession) {}

  // Listen over tegninger skal være hentet, før #draw/<tegning> kan åbnes (den nye editor er klar før listen)
  private drawingsLoaded: () => void = () => {};
  private readonly drawingsReady = new Promise<void>((r) => (this.drawingsLoaded = r));

  /** Henter listen over tegninger (ved åbning af siden) og melder, at #draw/<tegning> nu kan åbnes. */
  loadDrawings = async (): Promise<void> => {
    try {
      this.s.drawings = await get<{ id: string; name: string }[]>('/api/drawings');
    } catch (e) {
      this.s.error = (e as Error).message;
    }
    this.drawingsLoaded();
  };

  attach = async (api: ScadaApi, route: string): Promise<void> => {
    this.s.ed = api;
    await api.ready;
    api.onSelection((sel) => {
      this.s.selection = sel;
      this.s.colors = sel.length && this.s.ed ? api.selectionColors() : [];
      this.s.idInput = sel.length === 1 ? sel[0].id : '';
      this.s.nameInput = sel.length === 1 ? sel[0].name ?? '' : '';
      void this.s.sym.checkSelector();
      this.s.inspectRev++;
    });
    api.onMode((m) => (this.s.mode = m));   // hjælpelinjen under tegneområdet (v0.92.0)
    // dublet-navne følges løbende (fx tilbage efter Ctrl+Z på "Giv dem unikke navne")
    api.onChange(() => { this.s.track.mark(); this.s.dupNames = this.s.ed!.duplicateNames(); this.s.readSize(); this.s.inspectRev++; });
    this.s.ready = true;
    // Rør koblet på et rør får bibliotekets T-stykke (tre ben, hvert med eget løbelys i guiden)
    const tee = SYMBOLS.find((x) => x.id === 't_stykke');
    api.setTeeSymbol(tee ? { fragment: tee.svg, label: tee.label } : null);
    // Symbol-editorens rettede tilslutningspunkter bygges ind i symboler, der indsættes herfra
    try {
      api.setLibraryPorts(await get<Record<string, number[][]>>('/api/symbol-ports'));
    } catch (e) {
      this.s.info = `Symbolernes rettede tilslutningspunkter kunne ikke hentes (${(e as Error).message}) — nye symboler får de automatiske.`;
    }
    await this.drawingsReady;
    const [, fromRoute, wantSelector] = route.split('/');
    if (fromRoute && this.s.drawings.some((d) => d.id === fromRoute)) {
      await this.open(fromRoute);
      if (wantSelector?.startsWith('sym:')) this.s.sym.startSymbolEdit(decodeURIComponent(wantSelector.slice(4)));   // fra Symboler › Bibliotek
      else if (wantSelector) await this.s.guarded('Tegn omskifteren', () => this.s.sym.redrawFromRoute(wantSelector));   // fra Bindinger: #draw/<tegning>/<omskifter>
    } else {
      await this.startNew(true);
      await this.s.drafts.offerDraft(null, null);          // en ugemt ny tegning fra en lukket fane eller udløbet session
    }
  };

  /** Til symbol-editoren (med "Tilbage til tegningen"); ugemte ændringer går tabt — spørg først. */
  gotoSymbols = async (type: string | null): Promise<void> => {
    if (this.s.dirty && !(await askUser('Tegningen har ændringer, der ikke er gemt — de går tabt, hvis du skifter til Symboler. Gem først med "Gem kladde", eller fortsæt og kassér dem.', { ok: 'Kassér og fortsæt', danger: true }))) return;
    if (this.s.dirty) this.s.drafts.clearDraftNow();
    this.s.track.reset();
    location.hash = symbolsHref(this.s.current?.id ?? null, type);
  };

  confirmDiscard = async (): Promise<boolean> => {
    if (!this.s.dirty) return true;
    if (!(await askUser('Der er ændringer der ikke er gemt. Kassér dem?'))) return false;
    this.s.drafts.clearDraftNow();          // bevidst kasseret: kladden skal ikke tilbydes igen
    return true;
  };

  startNew = async (force = false): Promise<void> => {
    if (!this.s.ed || (!force && !(await this.confirmDiscard()))) return;
    this.s.ed.newDrawing(1200, 700);
    this.s.ed.setReservedIds([]);
    this.s.dupNames = [];
    this.s.size = { w: 1200, h: 700 };
    this.s.current = null;
    this.s.loadedVersion = null;
    this.s.newName = '';
    this.s.baseLatest = null;
    this.s.baseActive = null;
    this.s.track.reset();
    this.s.report = null;
    this.s.info = '';
    history.replaceState(null, '', '#draw');
  };

  open = async (id: string, version?: number): Promise<void> => {
    if (!this.s.ed || !(await this.confirmDiscard())) return;
    this.s.error = this.s.info = '';
    this.s.report = null;
    try {
      const detail = await get<Detail>(`/api/drawings/${encodeURIComponent(id)}`);
      rememberDrawing(id);
      const v = version ?? detail.active_version;
      // api(): fælles fejl- og 401-håndtering (UI-3) — serverens egen fejltekst vises; SVG-teksten er ikke JSON og returneres som tekst
      const text = await get<string>(`/api/drawings/${encodeURIComponent(id)}/svg?version=${v}`);
      if (typeof text !== 'string' || !text.trim()) throw new Error('Kunne ikke hente SVG: serveren svarede med en tom tegning');
      // De reserverede id'er skal kendes FØR indlæsningen: SVG-Edit giver elementer uden id (fx dele af 3-vejs ventilen)
      // et svg_N-id, når tegningen indlæses — ellers kan de få et id med en gammel opsætning (BUGS.md v0.83.1)
      await this.refreshReservedIds(id);
      if (!this.s.ed.load(text)) throw new Error('SVG-Edit kunne ikke læse tegningen');
      this.s.current = detail;
      this.s.loadedVersion = v;
      this.s.baseLatest = latestOf(detail)?.version ?? null;
      this.s.baseActive = detail.active_version;
      this.s.track.reset();
      this.s.dupNames = this.s.ed.duplicateNames();
      this.s.readSize();
      history.replaceState(null, '', `#draw/${id}`);
      await this.s.drafts.offerDraft(id, latestOf(detail));
    } catch (e) {
      this.s.error = (e as Error).message;
    }
  };

  refreshReservedIds = async (drawingId = this.s.current?.id): Promise<void> => {
    if (!this.s.ed || !drawingId) return;
    try {
      this.s.ed.setReservedIds(await get<string[]>(`/api/drawings/${encodeURIComponent(drawingId)}/used-ids`));
    } catch (e) {
      // uden listen kan et id blive genbrugt — sig det, men lad tegningen kunne bruges
      this.s.ed.setReservedIds([]);   // ikke den forrige tegnings liste
      this.s.error = `Kunne ikke hente tegningens brugte id'er (nye elementer kan arve en gammel opsætning): ${(e as Error).message}`;
    }
  };

  /** Symbolopsætninger hører til tegningens AKTIVE version: gem og udgiv først, hvis tegningen er ny, ændret eller en kladde. → klar? */
  ensurePublished = async (why: string, asked = false): Promise<boolean> => {
    if (this.s.current !== null && !this.s.dirty && this.s.loadedVersion === this.s.current.active_version) return true;
    if (!this.s.current && !this.s.newName.trim()) {
      this.s.error = `Giv tegningen et navn (øverst) — den skal gemmes, før ${why}`;
      return false;
    }
    if (!asked && !await askUser(`Tegningen gemmes og udgives først, så ${why}. Fortsæt?`)) return false;
    if (!(await this.save(true))) return false;   // this.save() har vist en evt. fejl/konflikt; true = gemt OG udgivet som bedt om
    return !this.s.error && !this.s.dirty && this.s.current !== null;
  };

  /** Slet den åbne tegning (alle versioner og bindinger) — efter en bekræftelse der viser hvad det rammer. */
  removeCurrent = async (): Promise<void> => {
    if (!this.s.current) return;
    this.s.error = this.s.info = '';
    const { id, name } = this.s.current;
    try {
      if (!(await deleteDrawingFlow(id))) return;
      this.s.drawings = await get<{ id: string; name: string }[]>('/api/drawings');
      this.s.drafts.clearDraftNow();
      this.startNew(true); // tegningen findes ikke mere — tilbage til en tom, ny tegning
      this.s.info = `Tegningen "${name}" er slettet.`;
    } catch (e) {
      this.s.error = (e as Error).message;
    }
  };

  /** `force`: gem uden base_version/base_active (efter en konflikt, hvor brugeren valgte "Gem alligevel som kladde").
   *  → true, når tegningen er gemt og (hvis `publish`) udgivet som bedt om; false ved fejl, annullering eller når en konflikt kun blev gemt som kladde. */
  save = async (publish: boolean, force = false): Promise<boolean> => {
    if (!this.s.ed) return false;
    this.s.error = this.s.info = '';
    this.s.report = null;
    this.s.busy = true;
    try {
      // Tælleren tages FØR indholdet læses: ændres tegningen, mens gemmet er undervejs, forbliver den "ikke gemt" (F-05)
      const rev = this.s.track.snapshot();
      const svg = this.s.ed.getSvg();
      const keyBefore = this.s.drafts.draftKeyNow();
      if (!this.s.current) {
        if (!this.s.newName.trim()) throw new Error('Giv tegningen et navn');
        const res = await post<{ drawing: Detail; report: Report }>('/api/drawings', { name: this.s.newName.trim(), svg, comment: this.s.comment });
        this.s.current = res.drawing;
        this.s.loadedVersion = res.drawing.active_version;
        this.s.baseLatest = latestOf(res.drawing)?.version ?? null;
        this.s.baseActive = res.drawing.active_version;
        this.s.report = res.report;
        this.s.info = `Tegningen "${res.drawing.name}" er oprettet og udgivet som version 1.`;
        history.replaceState(null, '', `#draw/${res.drawing.id}`);
      } else {
        const res = await post<{ drawing: Detail; version: number; report: Report }>(
          `/api/drawings/${encodeURIComponent(this.s.current.id)}/versions`,
          { svg, comment: this.s.comment, activate: publish, ...(!force && this.s.baseLatest !== null ? { base_version: this.s.baseLatest } : {}),
            ...(!force && publish && this.s.baseActive !== null ? { base_active: this.s.baseActive } : {}) });
        this.s.current = res.drawing;
        this.s.loadedVersion = res.version;
        this.s.baseLatest = res.version;
        if (publish) this.s.baseActive = res.drawing.active_version;   // kun en udgivelse fra os flytter den udgivne version, vi kender
        this.s.report = res.report;
        this.s.info = publish ? `Version ${res.version} er gemt og udgivet — Overview viser den nu.`
          : `Version ${res.version} er gemt som kladde. Overview viser stadig version ${res.drawing.active_version}.`;
      }
      this.s.comment = '';
      this.s.track.markSaved(rev);
      // kladden er overflødig, når alt er gemt; blev der tegnet videre under gemmet, overskriver næste autosave den
      const keyNow = this.s.drafts.draftKeyNow();
      if (keyBefore !== null && keyBefore !== keyNow) this.s.drafts.clearDraftKey(keyBefore);   // den nye tegning har fået et id
      if (!this.s.track.dirty) this.s.drafts.clearDraftNow();
      this.s.drafts.draftNote = '';
      this.s.conn.checkBindReminder();
      try {
        this.s.drawings = await get<{ id: string; name: string }[]>('/api/drawings');
      } catch (e) {
        // tegningen ER gemt — en fejl i genhentningen af listen må ikke se ud som et fejlet gem
        console.error('Tegningslisten kunne ikke genindlæses efter gem:', e);
        this.s.info = `${this.s.info} (Tegningslisten kunne ikke genindlæses: ${(e as Error).message})`;
      }
      return true;
    } catch (e) {
      const conflict = e instanceof ApiError ? conflictBody(e.status, e.body) : null;
      if (conflict) {
        // En anden har gemt en nyere version (eller skiftet den udgivne version) siden du åbnede tegningen: intet er gemt og dine
        // ændringer er urørte. Anbefalingen er en KLADDE (aldrig udgivet over en andens arbejde), som kan sammenlignes bagefter.
        this.s.busy = false;
        if (await askUser(conflictText(conflict, (e as Error).message), { ok: 'Gem alligevel som kladde', cancel: 'Annullér (behold mine ændringer)' })) {
          const saved = await this.save(false, true);
          // kladden er gemt: den udgivne version, vi nu kender, er den, serveren meldte — ellers giver næste udgivelse straks 409 igen
          if (saved && conflict.kind === 'active' && typeof conflict.active_version === 'number') this.s.baseActive = conflict.active_version;
          if (saved && publish) this.s.info = `${this.s.info} Den er IKKE udgivet — sammenlign med den nyeste version, og udgiv den fra versionsmenuen, hvis den er den rigtige.`.trim();
          return saved && !publish;
        }
        this.s.info = 'Gem annulleret — dine ændringer er bevaret. Åbn den nyeste version i en anden fane for at se, hvad den anden ændrede.';
        return false;
      }
      this.s.error = (e as Error).message;
      return false;
    } finally {
      this.s.busy = false;
    }
  };

  /** Simulér-knappen (v6.9.4, Jan: "skifte frem og tilbage hurtigt når man designer"): simulatoren viser den UDGIVNE tegning —
   *  er der ændringer, der ikke er gemt, tilbydes Gem og udgiv først (ellers ville sideskiftet kassere dem). */
  goSimulate = async (): Promise<void> => {
    if (!this.s.current) return;
    const id = this.s.current.id;
    if (this.s.dirty) {
      if (!(await askUser('Simulatoren viser den udgivne tegning. Tegningen har ændringer, der ikke er gemt — gem og udgiv dem først?', { ok: 'Gem og udgiv og simulér' }))) return;
      if (!(await this.save(true)) || this.s.dirty || this.s.error) return;   // gemningen fejlede eller blev kun en kladde (konflikt): bliv i Tegn
    } else if (this.s.loadedVersion !== null && this.s.loadedVersion !== this.s.current.active_version
      && !(await askUser(`Du står på version ${this.s.loadedVersion} (kladde). Simulatoren viser den udgivne version ${this.s.current.active_version}. Fortsæt?`, { ok: 'Simulér den udgivne' }))) {
      return;
    }
    location.hash = `#simulator/${id}`;
  };

  publishLoaded = async (): Promise<void> => {
    if (!this.s.current || this.s.loadedVersion === null) return;
    try {
      this.s.current = await patch<Detail>(`/api/drawings/${encodeURIComponent(this.s.current.id)}`, { active_version: this.s.loadedVersion });
      this.s.baseActive = this.s.current.active_version;
      this.s.info = `Version ${this.s.loadedVersion} er nu udgivet.`;
    } catch (e) {
      this.s.error = (e as Error).message;
    }
  };

  /** Beskytter mod at forlade siden med ugemte ændringer (kaldes ved oprettelsen af siden). */
  install(): void {
    let removeLeaveGuard: (() => void) | null = null;
    onMount(() => {
      removeLeaveGuard = setLeaveGuard(async () => {
        if (!this.s.dirty) return true;
        const leave = await askUser('Tegningen har ændringer, der ikke er gemt — de går tabt, hvis du forlader siden. Gem først med "Gem kladde", eller fortsæt og kassér dem.', { ok: 'Kassér og forlad', danger: true });
        if (leave) { this.s.drafts.clearDraftNow(); this.s.track.reset(); }   // bevidst kasseret: ingen ny kladde og ingen ekstra beforeunload-spørgsmål
        return leave;
      });
    });
    onDestroy(() => removeLeaveGuard?.());
  }
}
