<script lang="ts">
  // Tegn-siden: SVG-Edits tegnemotor (@svgedit/svgcanvas) direkte i siden med vores egen brugerflade (lib/draw/*). Al Tegn-logik
  // ligger i svgedit-host/scada-core.js. QA-6: siden er delt i en fælles tilstand (DrawSession) med controllere til tegninger, kladder,
  // forbindelsestjek, meddelelser og symbolhandlinger, og i underkomponenter til topmenu, paneler og dialoger.
  import { onDestroy, onMount } from 'svelte';
  import { get, type Binding } from '../lib/api';
  import { tagLines, tagsByElement } from '../lib/tagLabels';
  import { mergeDefs, typePortMap, type FlowDefs } from '../lib/symbolFlow';
  import { toolHint } from '../lib/toolHints';
  import { availableHeight, onLayoutChange } from '../lib/canvas';
  import DrawCanvas from '../lib/draw/DrawCanvas.svelte';
  import Inspector, { type InspectApi } from '../lib/draw/Inspector.svelte';
  import ObjectTree, { type TreeApi } from '../lib/draw/ObjectTree.svelte';
  import PanelSection from '../lib/draw/PanelSection.svelte';
  import { loadPanels, savePanels, togglePanel, togglePin } from '../lib/draw/panels';
  import { panelHref } from '../lib/symbolRoute';
  import SymbolTree from '../lib/SymbolTree.svelte';
  import { loadLibrary } from '../lib/libraryStore.svelte';
  import DrawDialogs from '../lib/draw/DrawDialogs.svelte';
  import DrawToolbar from '../lib/draw/DrawToolbar.svelte';
  import { SYMBOL_DRAG, type ScadaApi } from '../lib/draw/editorTypes';
  import { loadGuides, loadNames, saveGuides, saveNames } from '../lib/draw/editorPrefs';
  import { PaletteState } from '../lib/draw/palette.svelte';
  import SelectionPanel from '../lib/draw/SelectionPanel.svelte';
  import { DrawSession } from '../lib/draw/session.svelte';
  import SizePanel from '../lib/draw/SizePanel.svelte';
  import SymbolPalette from '../lib/draw/SymbolPalette.svelte';

  let { route = 'draw' }: { route?: string } = $props();

  const s = new DrawSession();
  s.io.install();
  s.drafts.install();
  s.conn.install();
  s.msgs.install();
  const palette = new PaletteState(s);

  // Tegnehjælp: gitter, fang til gitter/objekter. Huskes pr. browser (ikke pr. tegning).
  let guides = $state(loadGuides());
  let guideEvery = $state(0);   // tegningens faste inddeling (læses fra tegningen)
  // Typernes punkter fra "Ind/ud og veje" (v6.8.5): Tegn bruger de samme punkter som flowberegningen. Uden svar: standarderne.
  let typePorts = $state<Record<string, [number, number][]>>(typePortMap(mergeDefs(null)));
  onMount(async () => {
    try {
      typePorts = typePortMap(mergeDefs(await get<FlowDefs>('/api/symbol-flow')));
    } catch (e) {
      console.error('Symboltypernes punkter kunne ikke hentes — bruger standarderne', e);
    }
  });
  $effect(() => {
    const tp = $state.snapshot(typePorts);
    if (s.ready && s.ed) s.ed.setTypePorts(tp);
  });
  $effect(() => {
    const g = $state.snapshot(guides);
    if (s.ready && s.ed) s.ed.setGuides(g);
    saveGuides(g);
  });

  // Vis navne (v4.17.0): symboler og forbindelser som mærkater oven på tegningen. Kun visning i Tegn; huskes pr. browser.
  let showNames = $state(loadNames());
  // Tags i tegningen (v6.8.0): de tags, symbolernes opsætning og elementernes bindinger bruger (den gemte opsætning).
  // Hentes, når de slås til, ved skift af tegning og når guiden lukkes/gemmer (treeRev).
  let tagMap = $state<Record<string, string[]> | null>(null);
  let tagMapError = $state('');
  let tagMapGen = 0;
  $effect(() => {
    const on = showNames.tags;
    const id = s.current?.id;
    void s.treeRev;
    if (!on || !id) { tagMap = null; tagMapError = ''; return; }
    const gen = ++tagMapGen;
    const enc = encodeURIComponent(id);
    Promise.all([get<{ element: string; tags?: string[] }[]>(`/api/drawings/${enc}/symbols`), get<Binding[]>(`/api/drawings/${enc}/bindings`)])
      .then(([syms, binds]) => {
        if (gen !== tagMapGen) return;     // en nyere hentning er i gang
        const m = tagsByElement(syms, binds);
        tagMap = Object.fromEntries(Object.entries(m).map(([k, v]) => [k, tagLines(v)]));
        tagMapError = '';
      })
      .catch((e) => {
        if (gen !== tagMapGen) return;
        console.error('Tags i tegningen kunne ikke hentes', e);
        tagMap = null;
        tagMapError = `Tags kunne ikke hentes: ${(e as Error).message}`;
      });
  });
  $effect(() => {
    const n = $state.snapshot(showNames);
    const tm = n.tags ? $state.snapshot(tagMap) : null;
    void s.inspectRev;       // tegningen er ændret (flyt, omdøb …): mærkaterne tegnes forfra
    if (s.ready && s.ed) s.ed.setNameLabels({ symbols: n.symbols, pipes: n.pipes, tags: tm });
    saveNames(n);
  });

  let unnamed = $state(0);   // symboler uden navn i tegningen (v5.9.0)
  $effect(() => { void s.inspectRev; unnamed = s.ready && s.ed ? s.ed.unnamedSymbolCount() : 0; });

  // Højre panel: foldbare sektioner — åbnes én, foldes de ikke-fastgjorte sammen (v3.5.0)
  let panels = $state(loadPanels());
  let objCount = $state(0);
  $effect(() => savePanels($state.snapshot(panels)));
  // antal elementer i tegningen (tallet ved Objekter — også når sektionen er foldet sammen)
  $effect(() => {
    void s.inspectRev;
    const list = s.ready && s.ed ? (s.ed as unknown as TreeApi).objectList() : [];
    objCount = list.reduce((n, l) => n + l.items.length, 0);
    guideEvery = s.ready && s.ed ? s.ed.getGuides().every : 0;
  });
  const sec = (id: string) => ({
    open: panels.open.includes(id),
    pinned: panels.pinned.includes(id),
    ontoggle: (x: string) => (panels = togglePanel(panels, x)),
    onpin: (x: string) => (panels = togglePin(panels, x)),
  });

  // Det valgte værktøj → hjælpelinjen (v0.92.0)
  const hint = $derived(toolHint(s.mode));

  let sizePanel: SizePanel | undefined;

  // Tegne-editoren fylder højden ned til sidefoden (mindst 600 px — ellers scrolles siden)
  // Sidepanelet får samme højde som editoren, så symbolbiblioteket ruller for sig selv (v0.75.1); på smalle skærme
  // ligger panelet under tegningen og har sin naturlige højde.
  let editorHeight = $state(600);
  let aside: HTMLElement;
  let frameBox: HTMLElement;
  const fitFrame = () => {
    if (!frameBox) return;
    const h = Math.max(600, availableHeight(frameBox) - 2);
    editorHeight = h;
    if (aside) aside.style.height = window.matchMedia('(max-width: 900px)').matches ? '' : `${h}px`;
  };
  let stopLayout: (() => void) | null = null;

  onMount(async () => {
    void loadLibrary().then(palette.loadFavorites);   // egne symboler skal kendes, før favoritterne filtreres
    fitFrame();
    stopLayout = onLayoutChange(fitFrame);
    await s.drafts.init();
    await s.io.loadDrawings();
  });
  onDestroy(() => stopLayout?.());
</script>

<DrawToolbar {s} bind:guides bind:showNames bind:guideEvery {tagMapError} onsize={() => sizePanel?.toggle()} />
{#if s.symbolEdit}
  <div class="notice row sym-edit" role="status">
    <span>Du retter grafikken for <strong>{s.symbolEdit.label}</strong>{s.symbolEdit.own ? '' : ' (indbygget — gemmes som en kopi)'}.
      Ret stregerne og farverne (<em>Opløs</em> gruppen for at rette enkelte dele, <em>Gruppér</em> igen med Ctrl+G), vælg det samlede symbol, og gem.</span>
    <button class="primary" onclick={s.sym.saveSymbolEdit} disabled={s.busy || !s.ready}>Gem i biblioteket{s.symbolEdit.own ? ' (ny version)' : ' som kopi'}</button>
    <a class="btn" href={panelHref(null, false, s.symbolEdit.type, 'punkter')}>← Tilbage til symbolet</a>
  </div>
{/if}
<SizePanel {s} bind:this={sizePanel} />

{#if s.error}<div class="error" role="alert">{s.error}</div>{/if}
<div class="layout">
  <div class="frame" bind:this={frameBox}>
    <DrawCanvas height={editorHeight} dropType={SYMBOL_DRAG} ondropsymbol={(id, x, y) => s.ed && s.sym.insert(id, s.ed.docPointAt(x, y))} ondropfiles={(files, x, y) => s.ed && s.sym.insertSvgFiles(files, s.ed.docPointAt(x, y))} onready={(api) => s.io.attach(api as ScadaApi, route)} onupdate={() => s.inspectRev++} onzoom={(z) => (s.zoomLevel = z)} bind:this={s.canvasRef} bar={false}
                hint="{hint.name}: {hint.how} · Drejning i 15°-trin, Shift = fri" />
  </div>

  <aside bind:this={aside}>
    {#snippet selBadge()}{s.selection.length > 1 ? `${s.selection.length} valgt` : s.single ? (s.single.name || `<${s.single.tag}>`) : ''}{/snippet}
    {#snippet objBadge()}{objCount}{/snippet}
    <PanelSection id="valgt" title="Valgt element" badge={s.selection.length ? selBadge : undefined} {...sec('valgt')}>
      <SelectionPanel {s} />
    </PanelSection>
    <PanelSection id="egenskaber" title="Egenskaber" {...sec('egenskaber')}>
      <Inspector api={s.ready ? (s.ed as unknown as InspectApi) : null} rev={s.inspectRev} keepRatio={guides.keepRatio} />
    </PanelSection>
    <PanelSection id="objekter" title="Objekter" badge={objBadge} {...sec('objekter')}>
      <ObjectTree api={s.ready ? (s.ed as unknown as TreeApi) : null} rev={s.inspectRev} onchange={() => s.inspectRev++} />
    </PanelSection>
    <PanelSection id="oversigt" title="Symbol-oversigt" {...sec('oversigt')}>
      <SymbolTree drawingId={s.current?.id ?? null} rev={s.inspectRev + s.treeRev} ready={s.ready} select={(ids) => s.ed?.selectByIds(ids) ?? 0}
        onguide={(id, name) => (s.guideFor = { id, name })} ongroup={(g) => (s.treeGroup = g)} {unnamed} onname={s.sym.nameThem} />
    </PanelSection>
    <PanelSection id="symboler" title="Symboler" grow {...sec('symboler')}>
      <SymbolPalette {s} p={palette} />
    </PanelSection>
  </aside>
</div>

<DrawDialogs {s} />

<style>
  /* Værktøjslinjens menuer (Vis, Fang, Meddelelser) skal ligge over tegnefladens lag, men UNDER topmenuen (App.svelte: 40):
     tegnefladen får sin egen stablingskontekst (.layout z-index 0), så dens lag (53–56) ikke konkurrerer med menuerne. */
  .layout {
    position: relative;
    z-index: 0;
    display: grid;
    grid-template-columns: minmax(0, 1fr) 280px;
    gap: 1rem;
    align-items: start;
  }
  @media (max-width: 900px) { .layout { grid-template-columns: minmax(0, 1fr); } }
  .frame { min-width: 0; }
  aside { min-width: 0; }
  /* Sidepanelet har editorens højde (fitFrame): foldbare sektioner; åbne sektioner deler højden og ruller hver for sig,
     symbolbiblioteket får resten (v3.5.0) */
  @media (min-width: 901px) {
    aside { display: flex; flex-direction: column; gap: .5rem; overflow: hidden; }
    aside > :global(.psec) { margin: 0; flex: 0 1 auto; }
    aside > :global(.psec.open) { max-height: 60%; }
    aside > :global(.psec.open.grow) { flex: 1 1 0; max-height: none; min-height: 8rem; }
  }
</style>
