// Handlinger på symboler i Tegn: guiden (6 trin), opsætning af flere samlet, kopiér/indsæt opsætning, omskifter, erstat,
// gem som symbol, farver, indsæt (uddraget af DrawEditor, QA-6). Al tilstand ligger i DrawSession.
import { ask as askUser, askText } from '../ask';
import { del, get, post, put } from '../api';
import { suggestName } from './naming';
import { panelHref } from '../symbolRoute';
import { SELECTOR_TYPES, selectorMismatch, withSelectorAngles } from '../selectorRedraw';
import { configGroups, pasteReport, pasteTargets, type CopyResponse, type Member, type SymbolRow } from '../symbolCopy';
import type { SymbolConfig, SymbolInfo } from '../symbolConfig';
import { FITTING_LEGS, SYMBOLS, selectorSymbol, withName } from '../symbols';
import { defs, library } from '../libraryStore.svelte';
import type { ReplaceOptions } from '../SymbolReplace.svelte';
import type { TreeApi } from './ObjectTree.svelte';
// @ts-expect-error — ren JS uden typer
import { symbolType } from '../../../svgedit-host/symbolPorts.js';
import type { DrawSession } from './session.svelte';

export class SymbolActions {
  constructor(private readonly s: DrawSession) {}

  /** Elementer med bindinger i den gemte version — lignende dele med dem springes over ved "Erstat med symbol". */
  private boundIds: string[] = [];

  get clipHere(): boolean {
    return !!this.s.clip && !!this.s.current && this.s.clip.drawingId === this.s.current.id;
  }

  nameThem = (): void => {
    const labels: Record<string, string> = {};
    for (const s of defs()) labels[s.id] = s.label;
    const n = this.s.ed?.nameUnnamedSymbols(labels) ?? 0;
    this.s.info = n ? `${n} symbol${n === 1 ? '' : 'er'} har fået et unikt navn. Gem tegningen for at beholde navnene (Ctrl+Z fortryder).` : 'Alle symboler har et navn.';
    this.s.inspectRev++;
  };

  startSymbolEdit = (type: string): void => {
    const d = defs().find((x) => x.id === type);
    if (!this.s.ed || !d) { this.s.info = `Symbolet '${type}' findes ikke i biblioteket.`; return; }
    const own = library.own.some((s) => s.type === type);
    this.s.symbolEdit = { type, label: d.label, own };
    const items = (this.s.ed as unknown as TreeApi).objectList().flatMap((l) => l.items);
    if (!items.length) {   // en ny arbejdstegning: læg symbolet ind og vælg det
      const id = this.s.ed.insertSymbol(withName(d.svg, d.label), d.id);
      if (id) this.s.ed.selectByIds([id]);
      this.s.track.mark();
    }
  };

  saveSymbolEdit = async (): Promise<void> => {
    if (this.s.selection.length !== 1) {
      this.s.error = 'Vælg det samlede symbol (gruppér delene med Ctrl+G, hvis du har opløst det), og tryk igen.';
      return;
    }
    await this.openExport();
  };

  afterSymbolSaved = async (msg: string): Promise<void> => {
    this.s.exportFor = null;
    this.s.info = msg;
    const id = this.s.current?.id;
    if (!id) return;
    if (await askUser(`${msg}\n\nSlet arbejdstegningen "${this.s.current?.name}" og gå tilbage til biblioteket?`, { ok: 'Slet og gå tilbage' })) {
      try {
        await del(`/api/drawings/${encodeURIComponent(id)}`);
        this.s.drafts.clearDraftNow();
        this.s.track.reset();
        const back = this.s.symbolEdit ? panelHref(null, false, this.s.symbolEdit.type, 'punkter') : '#symbols';   // v6.11.0: til symbolets panel
        this.s.symbolEdit = null;
        location.hash = back;
      } catch (e) {
        this.s.error = (e as Error).message;
      }
    }
  };

  redrawFromRoute = async (id: string): Promise<void> => {
    if (!this.s.ed || !this.s.ed.selectByIds([id])) { this.s.info = `Omskifteren '${id}' findes ikke i den aktive version af tegningen.`; return; }
    for (let i = 0; i < 40 && this.s.selection[0]?.id !== id; i++) await new Promise((r) => setTimeout(r, 100));
    await this.checkSelector();
    if (this.s.selectorFix) await this.redrawSelector(true);
    else this.s.info = 'Omskifterens tegning passer allerede med opsætningens positioner.';
  };

  checkSelector = async (): Promise<void> => {
    const sel = this.s.selection.length === 1 ? this.s.selection[0] : null;
    if (!this.s.ed || !this.s.current || !sel || !SELECTOR_TYPES.has(sel.type ?? '')) { this.s.selectorFix = null; return; }
    try {
      const r = await get<{ config: SymbolConfig | null }>(`/api/drawings/${encodeURIComponent(this.s.current.id)}/symbols/${encodeURIComponent(sel.id)}/config`);
      if (this.s.selection[0]?.id !== sel.id) return;   // et andet element er valgt imens
      const labels = r.config?.op === 'positions' ? r.config.positions.map((p) => p.label) : [];
      const drawn = this.s.ed.selectorLabels(sel.id);
      this.s.selectorFix = selectorMismatch(drawn, labels) ? { id: sel.id, drawn, labels } : null;
    } catch {
      this.s.selectorFix = null;   // ingen opsætning (fx et ikke-udgivet symbol) — intet at sammenligne med
    }
  };

  redrawSelector = async (auto = false): Promise<void> => {
    const fix = this.s.selectorFix, sel = this.s.selection[0];
    if (!this.s.ed || !fix || !sel || sel.id !== fix.id || !this.s.current) return;
    this.s.error = '';
    const oldGreb = this.s.ed.partIdByPid(fix.id, 'greb');
    const res = this.s.ed.replaceSelected(withName(selectorSymbol(fix.labels), sel.name || 'Omskifter'), sel.type || 'omskifter',
      { name: sel.name || undefined, keepId: true, stretch: false, useText: false, similar: false, protectIds: [] });
    if (res.error) { this.s.error = res.error; return; }
    this.s.track.mark();
    const grebId = this.s.ed.partIdByPid(fix.id, 'greb');
    if (!(await this.s.io.ensurePublished('omskifterens nye tegning kan bruges', auto))) {
      this.s.info = 'Omskifteren er tegnet med de nye positioner. Gem og udgiv tegningen, og tryk så knappen igen for at rette grebets vinkler.';
      return;
    }
    const base = `/api/drawings/${encodeURIComponent(this.s.current.id)}/symbols/${encodeURIComponent(fix.id)}/config`;
    try {
      const r = await get<{ config: SymbolConfig }>(base);
      await put(base, { config: withSelectorAngles(r.config, grebId, oldGreb) });
      this.s.info = `Omskifteren viser nu ${fix.labels.length} positioner (${fix.labels.join(', ')}), og grebet peger på dem.`;
    } catch (e) {
      this.s.error = `Tegningen er gemt, men grebets vinkler kunne ikke rettes: ${(e as Error).message} — ret dem i guiden (trin 4, Drej).`;
    }
    this.s.selectorFix = null;
  };

  fixDuplicates = async (): Promise<void> => {
    if (!this.s.ed) return;
    await this.s.guarded('Giv unikke navne', async () => {
      const done = this.s.ed!.fixDuplicateNames();
      this.s.dupNames = this.s.ed!.duplicateNames();
      this.s.info = `${done.length} symbol${done.length === 1 ? '' : 'er'} fik nyt navn: ${done.map((d) => `"${d.from}" → "${d.to}"`).join(', ')}. ` +
        'Tryk Gem kladde eller Gem og udgiv for at gemme (Ctrl+Z fortryder).';
    });
  };

  openGuide = async (): Promise<void> => {
    const sel = this.s.selection.length === 1 ? this.s.selection[0] : null;
    if (!this.s.ed || !sel?.name) return;
    this.s.error = '';
    if (!(await this.s.io.ensurePublished('symbolet kan opsættes'))) return;
    try {
      if (!this.s.tags.length) this.s.tags = await get('/api/tags');
    } catch (e) {
      this.s.error = (e as Error).message;
      return;
    }
    this.s.guideFor = { id: sel.id, name: sel.name };
  };

  nameAndGuide = async (): Promise<void> => {
    const sel = this.s.selection.length === 1 ? this.s.selection[0] : null;
    if (!this.s.ed || !sel || sel.name) return;
    const items = (this.s.ed as unknown as TreeApi).objectList().flatMap((l) => l.items);
    const me = items.find((it) => it.id === sel.id);
    const label = sel.type ? SYMBOLS.find((x) => symbolType(x.id) === sel.type)?.label : undefined;
    const name = await askText('Elementet skal have et navn for at kunne sættes op som symbol (vises fx i alarmer og i Bindinger).', {
      value: suggestName({ tag: sel.tag, pipe: me?.pipe, label }, items.map((it) => it.name).filter(Boolean)),
      ok: 'Videre til guiden',
    });
    if (!name) return;
    const err = this.s.ed.setSelectedText('data-hv-name', name);
    if (err) {
      this.s.error = err;
      return;
    }
    this.s.nameInput = name;
    this.s.track.mark();
    this.s.selection = this.s.selection.map((x) => (x.id === sel.id ? { ...x, name } : x));
    await this.openGuide();
  };

  openGroupGuide = async (): Promise<void> => {
    if (!this.s.ed || this.s.selection.length < 2) return;
    this.s.error = this.s.info = '';
    const withId = this.s.selection.filter((s) => !!s.id);
    const named = withId.filter((s) => !!s.name?.trim());
    const unnamed = withId.filter((s) => !s.name?.trim()).map((s) => s.id);
    if (!named.length) {
      this.s.error = 'Giv mindst ét af de valgte symboler et navn — det bliver udgangspunktet, og de andre navngives efter det.';
      return;
    }
    if (!(await this.s.io.ensurePublished('de valgte kan sættes op'))) return;
    this.s.busy = true;
    let members: Member[];
    try {
      if (!this.s.tags.length) this.s.tags = await get('/api/tags');
      const did = encodeURIComponent(this.s.current!.id);
      members = await Promise.all(named.map(async (s) => {
        const r = await get<{ config: SymbolConfig | null; symbol: SymbolInfo | null }>(`/api/drawings/${did}/symbols/${encodeURIComponent(s.id)}/config`);
        return { element: s.id, name: s.name!.trim(), config: r.config, symbol: r.symbol };
      }));
    } catch (e) {
      this.s.error = (e as Error).message;
      return;
    } finally {
      this.s.busy = false;
    }
    const gone = members.filter((m) => !m.symbol);
    if (gone.length) {
      this.s.error = `${gone.map((m) => m.name).join(', ')} findes ikke i den udgivne version af tegningen.`;
      return;
    }
    const groups = configGroups(members);
    if (groups.length > 1) {
      this.s.basisChoice = { groups, members, unnamed };   // brugeren vælger udgangspunktet i dialogen
      return;
    }
    await this.startGroup(groups[0]?.members[0] ?? members[0], members, unnamed);
  };

  startGroup = async (basis: Member, members: Member[], unnamed: string[]): Promise<void> => {
    this.s.basisChoice = null;
    let extra: { id: string; name: string }[] = [];
    if (unnamed.length) {
      const who = unnamed.length === 1 ? 'Ét valgt element har' : `${unnamed.length} valgte elementer har`;
      if (!await askUser(`${who} intet navn. De får navnet "${basis.name}" med løbenummer (${basis.name}_1, ${basis.name}_2 … — numre der allerede er brugt, springes over), og tegningen gemmes og udgives med de nye navne. Fortsæt?`)) return;
      const named = this.s.ed?.nameElements(unnamed, basis.name) ?? {};
      extra = Object.entries(named).map(([id, name]) => ({ id, name }));
      if (!(await this.s.io.ensurePublished('de valgte kan sættes op', true))) return;
    }
    this.s.groupFor = {
      basis: { id: basis.element, name: basis.name },
      others: [...members.filter((m) => m.element !== basis.element).map((m) => ({ id: m.element, name: m.name })), ...extra],
    };
  };

  copyConfig = async (): Promise<void> => {
    const sel = this.s.selection.length === 1 ? this.s.selection[0] : null;
    if (!sel?.name) return;
    this.s.error = this.s.info = '';
    if (!this.s.current) {
      this.s.error = 'Tegningen er ikke gemt endnu — der er ingen opsætning at kopiere';
      return;
    }
    try {
      // opsætningen findes kun for symboler i den UDGIVNE version (et nyt, ikke-udgivet symbol har ingen)
      const r = await get<{ config: unknown | null; orphaned: boolean }>(`/api/drawings/${encodeURIComponent(this.s.current.id)}/symbols/${encodeURIComponent(sel.id)}/config`);
      if (r.orphaned) throw new Error(`"${sel.name}" findes ikke i den udgivne version af tegningen — gem og udgiv, og sæt det op først`);
      if (!r.config) throw new Error(`"${sel.name}" har ingen opsætning endnu — sæt det op med "Opsæt symbol (6 trin)" først`);
      this.s.clip = { drawingId: this.s.current.id, element: sel.id, name: sel.name };
      this.s.info = `Opsætningen fra "${sel.name}" er kopieret — vælg et eller flere andre symboler og tryk "Indsæt opsætning".`;
    } catch (e) {
      this.s.error = (e as Error).message;
    }
  };

  pasteConfig = async (): Promise<void> => {
    if (!this.s.clip || !this.clipHere) return;
    const src = this.s.clip;
    const { targets, unnamed, noId, self } = pasteTargets(this.s.selection, src);
    this.s.error = this.s.info = '';
    if (!targets.length && !unnamed.length) {
      this.s.error = self ? `Det er "${src.name}" selv — vælg et andet symbol.` : 'Vælg et eller flere elementer at indsætte opsætningen i.';
      return;
    }
    let named: Record<string, string> = {};
    if (unnamed.length) {
      // elementer uden navn bliver symboler med kildens navn + løbenummer ("<navn>_1", "_2" …); navnet er en tegningsændring
      const published = this.s.current !== null && !this.s.dirty && this.s.loadedVersion === this.s.current.active_version;
      if (!this.s.current && !this.s.newName.trim()) {
        this.s.error = 'Giv tegningen et navn (øverst) — den skal gemmes, før opsætningen kan indsættes';
        return;
      }
      const who = unnamed.length === 1 ? 'Ét valgt element har' : `${unnamed.length} valgte elementer har`;
      if (!await askUser(`${who} intet navn. De får navnet "${src.name}" med løbenummer (${src.name}_1, ${src.name}_2 … — numre der allerede er brugt, springes over) og derefter opsætningen.`
        + `${published ? ' Tegningen gemmes og udgives med de nye navne.' : ' Tegningen gemmes og udgives først (også dine andre ændringer).'} Fortsæt?`)) return;
      named = this.s.ed?.nameElements(unnamed, src.name) ?? {};
      targets.push(...Object.keys(named));
      if (!(await this.s.io.ensurePublished('opsætningen kan indsættes', true))) return;
    } else if (!(await this.s.io.ensurePublished('opsætningen kan indsættes'))) return;
    this.s.busy = true;
    try {
      const base = `/api/drawings/${encodeURIComponent(src.drawingId)}`;
      const rows = await get<SymbolRow[]>(`${base}/symbols`);
      const byId = new Map(rows.map((r) => [r.element, r]));
      const nameOf = (id: string) => byId.get(id)?.name || named[id] || this.s.selection.find((x) => x.id === id)?.name || id;
      const taken = targets.filter((t) => byId.get(t)?.configured);
      if (taken.length && !await askUser(`${taken.length === 1 ? `"${nameOf(taken[0])}" har` : `${taken.length} af de valgte har`} allerede en opsætning. Overskriv med opsætningen fra "${src.name}"?`)) return;
      const res = await post<CopyResponse>(`${base}/symbols/${encodeURIComponent(src.element)}/copy`, { targets, overwrite: taken.length > 0 });
      const rep = pasteReport(res, src.name, nameOf);
      await this.s.io.refreshReservedIds();
      const newNames = Object.values(named);
      this.s.info = rep.info
        + (newNames.length ? ` Nye navne: ${newNames.length <= 4 ? newNames.join(', ') : `${newNames[0]} … ${newNames[newNames.length - 1]}`}.` : '')
        + (noId ? ` ${noId} element${noId === 1 ? '' : 'er'} uden id er sprunget over.` : '');
      if (rep.problems.length) this.s.error = rep.problems.join(' · ');
    } catch (e) {
      this.s.error = (e as Error).message;
    } finally {
      this.s.busy = false;
    }
  };

  recolor = (from: string, to: string): void => {
    if (!this.s.ed || from === to) return;
    this.s.error = this.s.info = '';
    const n = this.s.ed.recolorSelection(from, to);
    if (!n) this.s.error = `Farven ${from} findes ikke længere i markeringen`;
  };

  splitFitting = async (): Promise<void> => {
    const sel = this.s.selection.length === 1 ? this.s.selection[0] : null;
    const legs = sel?.type ? FITTING_LEGS[sel.type] : undefined;
    if (!this.s.ed || !sel || !legs) return;
    this.s.error = this.s.info = '';
    // en opsætning med animationer på den gamle sti mister dem (stien findes ikke mere) — sig det først
    let lost = 0;
    if (this.s.current && sel.name) {
      try {
        const r = await get<{ config: { anims?: { part: string }[] } | null }>(`/api/drawings/${encodeURIComponent(this.s.current.id)}/symbols/${encodeURIComponent(sel.id)}/config`);
        lost = (r.config?.anims ?? []).filter((a) => a.part !== 'all').length;
      } catch {
        // symbolet findes ikke i den udgivne version endnu (ingen opsætning at miste)
      }
    }
    const warn = lost ? `\n\n${lost} animation${lost === 1 ? '' : 'er'} på den gamle sti skal vælges igen på et af rørene i guiden (animationer på hele symbolet virker som før).` : '';
    if (!(await askUser(`Del "${sel.name || sel.id}" i ${sel.type === 'kryds' ? 'fire' : 'tre'} rør, så hvert rør kan få sit eget løbelys?${warn}`, { ok: 'Del i rør' }))) return;
    const r = this.s.ed.splitFitting(sel.id, legs);
    if (r.error) this.s.error = r.error;
    else this.s.info = `"${sel.name || sel.id}" er delt i ${r.parts?.length} rør. Gem tegningen, og sæt løbelys på hvert rør i guiden.`;
  };

  openExport = async (): Promise<void> => {
    const sel = this.s.selection.length === 1 ? this.s.selection[0] : null;
    if (!this.s.ed || !sel) return;
    this.s.error = '';
    if (!sel.id) {
      this.s.error = 'Elementet har intet id — giv det et id under Avanceret, eller gruppér det (Ctrl+G).';
      return;
    }
    const box = this.s.ed.elementBox(sel.id);
    if (!box || box.w <= 0 || box.h <= 0) {
      this.s.error = 'Objektet har ingen størrelse og kan ikke gemmes som symbol.';
      return;
    }
    if (!(await this.s.io.ensurePublished('objektet kan gemmes i biblioteket'))) return;
    this.s.exportFor = { id: sel.id, name: sel.name ?? '', box, markup: this.s.ed.elementMarkup(sel.id) };
  };

  openReplace = async (): Promise<void> => {
    if (!this.s.ed) return;
    this.s.error = this.s.info = '';
    const d = this.s.ed.describeSelection();
    if (!d) {
      this.s.error = 'Vælg mindst ét element at erstatte';
      return;
    }
    // Bindinger på delens underelementer følger ikke med (kun på selve delen, hvis id'et beholdes)
    let lost = { own: 0, similarBound: 0, similarBoundParts: 0 };
    this.boundIds = [];
    if (this.s.current) {
      try {
        const view = await get<{ bindings: { element: string }[] }>(`/api/drawings/${encodeURIComponent(this.s.current.id)}/view`);
        const own = new Set(d.ids);
        const bound = new Set(view.bindings.map((b) => b.element));
        this.boundIds = [...bound];
        // selve delens id følger med (hvis id'et beholdes); alt andet — underelementer og tekster der fjernes — gør ikke
        lost = {
          own: view.bindings.filter((b) => own.has(b.element) && b.element !== d.id).length,
          similarBound: d.similarGroups.filter((ids) => ids.some((id) => bound.has(id))).length,
          // med "behold id" følger bindingen på selve delen med — kun dele med bundne underelementer/tekster springes over
          similarBoundParts: d.similarGroups.filter((ids) => ids.slice(1).some((id) => bound.has(id))).length,
        };
      } catch (e) {
        this.s.error = `Bindinger kunne ikke kontrolleres: ${(e as Error).message}`;
      }
    }
    this.s.replaceLost = lost;
    this.s.replaceInfo = d;
  };

  doReplace = (o: ReplaceOptions): void => {
    if (!this.s.ed) return;
    const res = this.s.ed.replaceSelected(withName(o.symbol.svg, o.name || o.symbol.label), o.symbol.id,
      { name: o.name || o.symbol.label, namePrefix: o.symbol.label, keepId: o.keepId, stretch: o.stretch, useText: o.useText, similar: o.similar, protectIds: this.boundIds, apexNative: o.apexNative, axisNative: o.axisNative, mirror: o.mirror });
    this.s.replaceInfo = null;
    if (res.error) {
      this.s.error = res.error;
      return;
    }
    this.s.track.mark();
    const skipped = res.skipped ? ` ${res.skipped} lignende del${res.skipped === 1 ? '' : 'e'} med bindinger blev sprunget over — erstat dem enkeltvis, hvis de også skal erstattes.` : '';
    this.s.info = `${res.replaced} del${res.replaced === 1 ? '' : 'e'} er erstattet med «${o.symbol.label}».${skipped} Ctrl+Z fortryder det i ét trin. Tryk Gem kladde, når du er tilfreds — Overview viser først ændringen, når du udgiver versionen.`;
  };

  ungroup = (): void => {
    if (!this.s.ed) return;
    const err = this.s.ed.ungroupSelected();
    if (err) this.s.error = err;
    else {
      this.s.error = '';
      this.s.track.mark();
      this.s.info = 'Gruppen er opløst — dens dele kan nu vælges enkeltvis.';
    }
  };

  applyId = (id: string): void => {
    if (!this.s.ed || !id) return;
    const err = this.s.ed.setSelectedId(id);
    if (err) this.s.error = err;
    else {
      this.s.error = '';
      this.s.track.mark();
    }
  };

  applyText = (attr: 'data-hv-name' | 'data-hv-desc', value: string): void => {
    if (!this.s.ed) return;
    const err = this.s.ed.setSelectedText(attr, value);
    if (err) this.s.error = err;
    else {
      this.s.error = '';
      this.s.track.mark();
    }
  };

  insertSvgFiles = async (files: File[], at: { x: number; y: number } | null = null): Promise<void> => {
    if (!this.s.ed) return;
    const svgs = files.filter((f) => /\.svg$/i.test(f.name) || f.type === 'image/svg+xml');
    if (!svgs.length) { this.s.error = 'Kun SVG-filer kan sættes ind (.svg)'; return; }
    this.s.error = this.s.info = '';
    const done: string[] = [];
    const warn: string[] = [];    // advarsler (filen er sat ind)
    const failed: string[] = [];  // filer der ikke kunne sættes ind
    for (const [i, f] of svgs.entries()) {
      if (f.size > 5 * 1024 * 1024) { failed.push(`${f.name}: filen er større end 5 MB`); continue; }
      try {
        const r = await post<{ svg: string; parts: string[]; warnings: string[] }>('/api/library/fragment', { svg: await f.text() });
        if (this.s.ed.insertGraphic(r.svg, f.name.replace(/\.svg$/i, ''), at, 0.6, i)) {
          done.push(f.name);
          this.s.track.mark();
        }
        warn.push(...r.warnings.map((w) => `${f.name}: ${w}`));
      } catch (e) {
        failed.push(`${f.name}: ${(e as Error).message}`);
      }
    }
    if (done.length) this.s.info = `${done.join(', ')} er sat ind som ${done.length === 1 ? 'en gruppe' : 'grupper'}. Fortryd med Ctrl+Z.`
      + (warn.length ? ` ⚠ ${warn.join(' · ')}` : '');
    if (failed.length) this.s.error = failed.join(' · ');
  };

  insert = (symbolId: string, at: { x: number; y: number } | null = null): void => {
    const s = defs().find((x) => x.id === symbolId);
    if (!this.s.ed || !s) return;
    this.s.ed.insertSymbol(withName(s.svg, this.s.ed.uniqueName(s.label)), s.id, at);
    this.s.track.mark();
    // ingen meddelelse: "Opsæt symbol" står allerede i panelet, og en meddelelse over tegnefladen ville skubbe den ned
  };
}
