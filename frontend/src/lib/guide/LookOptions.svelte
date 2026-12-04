<script lang="ts">
  // Trin 4: visning (PLC'ens eller valgt position), tilstandsmærke, alarm og hurtig opsætning af 3-vejs ventil.
  import type { GuideSession } from './guideSession.svelte';
  import TagSelect from '../TagSelect.svelte';
  import { ALARM_TXT, type SymbolInfo, hasFeedback, isValveType } from '../symbolConfig';

  let { g }: { g: GuideSession } = $props();
  const symbol = $derived(g.symbol as SymbolInfo);   // trinene vises først, når symbolet er hentet
</script>

{#snippet badgeToggle()}
  <label class="opt" title="Mærket ✓ / … / ! / ? ved symbolet på Overview viser, om positionen er bekræftet, venter, afviger eller er ukendt. Valget gælder kun dette symbol">
    <input type="checkbox" checked={g.cfg.badge !== false} onchange={(e) => (g.cfg.badge = e.currentTarget.checked)} /> Vis tilstandsmærke</label>
{/snippet}
<div class="row wrap">
  {#if g.passive}
    <span class="small muted">Viser PLC'ens position ud fra tilbagemeldingerne — kun visning, symbolet kan ikke betjenes.</span>
    {@render badgeToggle()}
  {:else if g.isPos}
    <label class="field-row">Vis
      <select bind:value={g.cfg.display}><option value="remote" disabled={!hasFeedback(g.cfg) && g.cfg.display !== 'remote'}>PLC'ens position{hasFeedback(g.cfg) ? '' : ' (kræver tilbagemelding på alle signaler i trin 2)'}</option><option value="local">Valgt position</option></select>
    </label>
    {@render badgeToggle()}
    <label class="field-row">Tid til at bekræfte (s)
      <input class="n" type="number" min="1" max="120" step="0.5" bind:value={g.cfg.validate_s} />
    </label>
  {/if}
  {#if g.cfg.op !== 'view' && !g.passive}
    <label class="field-row">Alarm ved afvigelse/fejl
      <select bind:value={g.cfg.alarm}>{#each Object.entries(ALARM_TXT) as [v, t]}<option value={v}>{t}</option>{/each}</select>
    </label>
  {/if}
</div>
{#if isValveType(symbol.type)}
  <div class="notice small">
    <strong>Hurtig opsætning:</strong> styres ventilen af ét til/fra-tag? Til = AB → A, Fra = AB → B (AB er altid åben).
    <div class="row wrap"><TagSelect bind:value={g.e.valveTag} tags={g.p.tags} placeholder="— vælg til/fra-tag —" />
      <button class="small" onclick={g.e.applyValve} disabled={!g.e.valveTag}>Opret animationer</button></div>
    {#if g.e.valveMsg}<span class="small">{g.e.valveMsg}</span>{/if}
  </div>
{/if}

<style>
  .opt { display: inline-flex; align-items: center; gap: .3rem; }
  .wrap { flex-wrap: wrap; gap: .35rem .6rem; align-items: center; }
  .n { width: 5.5em; }
  .notice { background: #fff8e1; border: 1px solid #ffe082; padding: .4rem .6rem; border-radius: var(--radius); }
  .field-row { display: flex; flex-direction: column; gap: .2rem; margin: .3rem 0; }
</style>
