<script lang="ts">
  // Dialogerne og de flydende vinduer over Tegn: erstat/gem som symbol/importér, opsæt flere samlet, symbol-guiden, Flow og
  // forbindelsernes animationer (uddraget af DrawEditor, QA-6). Al tilstand ligger i DrawSession.
  import SymbolGuide from '../SymbolGuide.svelte';
  import FloatWin from '../FloatWin.svelte';
  import ConnGroups from '../ConnGroups.svelte';
  import FlowLive from '../FlowLive.svelte';
  import GroupAnims from '../GroupAnims.svelte';
  import GroupBasis from '../GroupBasis.svelte';
  import SymbolReplace from '../SymbolReplace.svelte';
  import SymbolExport from '../SymbolExport.svelte';
  import LibraryImport from '../LibraryImport.svelte';
  import type { DrawSession } from './session.svelte';

  let { s }: { s: DrawSession } = $props();
</script>

{#if s.replaceInfo}
  <SymbolReplace info={s.replaceInfo} lostBindings={s.replaceLost} onreplace={s.sym.doReplace} onclose={() => (s.replaceInfo = null)} currentType={s.single?.type ?? ''} />
{/if}

{#if s.importOpen}<LibraryImport onclose={() => (s.importOpen = false)} />{/if}
{#if s.exportFor && s.current}
  <SymbolExport drawingId={s.current.id} version={s.loadedVersion} element={s.exportFor.id} box={s.exportFor.box} markup={s.exportFor.markup}
    suggested={s.symbolEdit ? (s.symbolEdit.own ? s.symbolEdit.label : `${s.symbolEdit.label} (egen)`) : s.exportFor.name}
    onclose={() => (s.exportFor = null)} ondone={(msg) => (s.symbolEdit ? s.sym.afterSymbolSaved(msg) : (() => { s.exportFor = null; s.info = msg; })())} />
{/if}

{#if s.basisChoice}
  {@const bc = s.basisChoice}
  <GroupBasis groups={bc.groups} unconfigured={bc.members.filter((m) => !m.config)} unnamed={bc.unnamed.length}
    onpick={(m) => s.guarded('Opsæt de valgte samlet', () => s.sym.startGroup(m, bc.members, bc.unnamed))} onclose={() => (s.basisChoice = null)} />
{/if}

{#if s.groupFor && s.current}
  {@const gf = s.groupFor}
  <SymbolGuide drawingId={s.current.id} element={gf.basis.id} name={gf.basis.name} tags={s.tags} group={gf.others}
    onclose={() => (s.groupFor = null)}
    onremoved={(n, skipped) => { s.info = `Opsætningen er fjernet fra ${n} symboler${skipped ? ` (${skipped} havde ingen)` : ''}.`; s.groupFor = null; s.io.refreshReservedIds(); }}
    onsaved={() => { s.info = `${gf.others.length + 1} symboler er opsat ud fra "${gf.basis.name}".`; s.groupFor = null; s.io.refreshReservedIds(); }} />
{/if}

{#if s.flowOpen && s.current}
  <FloatWin key="draw.flowwin" title="Flow" onclose={() => (s.flowOpen = false)}>
    <FlowLive drawingId={s.current.id} ready={s.ready} getSvg={() => (s.ed ? s.ed.previewSvg() : null)} setOverlay={(d) => s.ed?.setFlowOverlay(d)} />
    <p class="small muted">Hvordan forbindelserne viser flowet på Overview (Til og Fra): menuen <strong>Forbindelser</strong> ›
      <button class="linkbtn" onclick={() => (s.animOpen = true)}>Til/Fra for hele tegningen …</button></p>
  </FloatWin>
{/if}
{#if s.animOpen && s.current}
  <FloatWin key="draw.connanim" title="Forbindelsernes animationer" width={600} height={640} onclose={() => (s.animOpen = false)}>
    <ConnGroups drawingId={s.current.id} ready={s.ready} selected={s.selection.map((x) => x.id)} select={(ids) => s.ed?.selectByIds(ids)}
      ensureSaved={() => s.io.ensurePublished('animationerne gælder den udgivne tegning')} />
  </FloatWin>
{/if}
{#if s.treeGroup && s.current}
  <GroupAnims drawingId={s.current.id} group={s.treeGroup} tags={s.tags} onclose={() => { s.treeGroup = null; s.treeRev++; }} />
{/if}
{#if s.guideFor && s.current}
  <SymbolGuide drawingId={s.current.id} element={s.guideFor.id} name={s.guideFor.name} tags={s.tags} selectorRedraw="auto" linked={s.conn.isLinked(s.guideFor.id)}
    onclose={() => { s.guideFor = null; s.treeRev++; }}
    onsaved={() => s.guarded('Opdatér symbolet', async () => {
      s.info = `Symbolet "${s.guideFor?.name ?? ''}" er opsat.`;
      s.guideFor = null;
      s.treeRev++;
      await s.io.refreshReservedIds();
      // omskifter: tegningen følger de nye positioner med det samme (ellers først ved et tryk på knappen)
      await s.sym.checkSelector();
      if (s.selectorFix) await s.sym.redrawSelector(true);
    })} />
{/if}

<style>
  button.linkbtn { background: none; border: none; padding: 0; text-decoration: underline; cursor: pointer; color: var(--accent, #1565c0); font: inherit; }
</style>
