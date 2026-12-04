<script lang="ts">
  // Trin 1: hvordan symbolet betjenes (alt andet i guiden følger af dette valg).
  import type { GuideSession } from './guideSession.svelte';
  import { OP_TXT, type SymbolInfo, offersSelectorExample } from '../symbolConfig';

  let { g }: { g: GuideSession } = $props();
  const symbol = $derived(g.symbol as SymbolInfo);   // trinene vises først, når symbolet er hentet
</script>

<p class="muted small">Vælg hvordan symbolet betjenes. Alt andet i guiden følger af dette valg.</p>
<div class="ops">
  {#each g.e.opList as op}
    <label class="opt"><input type="radio" name="op" checked={op === 'view' ? g.viewLike : op === 'positions' ? g.cfg.op === 'positions' && !g.passive : g.cfg.op === op}
      onchange={() => g.e.changeOp(op)} /> {OP_TXT[op]}</label>
    {#if op === 'positions' && g.cfg.op === 'positions' && !g.passive}
      <span class="sub small"><button class="small" onclick={() => g.e.changePassive(true)}
        title="Kommando-tagsene bliver til tilbagemeldinger; positioner og kontaktplaner beholdes">Gør til kun passiv visning (behold trin og kontaktplaner)</button></span>
    {/if}
    {#if op === 'view' && g.viewLike && g.e.offersPassive}
      <label class="opt sub small"><input type="checkbox" checked={g.passive} onchange={(e) => g.e.changePassive(e.currentTarget.checked)} />
        Symbolet har trin (positioner) — vis PLC'ens trin ud fra tilbagemeldinger. Symbolet kan ikke betjenes, og der skal ikke vælges en kommando.</label>
    {/if}
  {/each}
</div>
{#if g.e.opsRestricted || g.e.showAllOps}
  <label class="opt small muted"><input type="checkbox" bind:checked={g.e.showAllOps} /> Vis alle betjeningsformer (kun de der giver mening for dette symbol vises som standard)</label>
{/if}
{#if offersSelectorExample(symbol.type)}<div class="row"><button onclick={g.e.applyPreset}>Eksempel: 7-trins vælger</button></div>{/if}
{#if g.notes.length}
  <div class="notice small"><strong>Forslag:</strong><ul>{#each g.notes as m}<li>{m}</li>{/each}</ul></div>
{/if}

<style>
  .opt.sub { margin-left: 1.6rem; }
  .ops { display: flex; flex-wrap: wrap; gap: .4rem 1.2rem; margin: .4rem 0 .8rem; }
  .opt { display: inline-flex; align-items: center; gap: .3rem; }
  .notice { background: #fff8e1; border: 1px solid #ffe082; padding: .4rem .6rem; border-radius: var(--radius); }
  .notice ul { margin: .2rem 0 0 1rem; padding: 0; }
</style>
