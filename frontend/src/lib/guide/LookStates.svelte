<script lang="ts">
  // Trin 4: tilstandenes udseende — typens, og hvad der afviger for dette symbol (v6.7.0, design B).
  import type { GuideSession } from './guideSession.svelte';
  import { type SymbolInfo, partLabel } from '../symbolConfig';
  import { LOOK_TXT, effectiveLook } from '../symbolFlow';

  let { g }: { g: GuideSession } = $props();
  const symbol = $derived(g.symbol as SymbolInfo);   // trinene vises først, når symbolet er hentet
</script>

{#if g.usedStates.length}
  <!-- v6.7.0 (design B): tilstandenes udseende — typens, og hvad der afviger for dette symbol -->
  <section class="statelook">
    <h4>Tilstandenes udseende</h4>
    <p class="small muted">Kommer fra symboltypen. Ret en værdi for kun dette symbol — den markeres <em>afviger</em>; resten følger typen,
      også når typen ændres. Egne animationer nedenfor går forud.</p>
    {#each g.usedStates as st (st)}
      {@const items = effectiveLook(g.typeStates, {}, st)}
      <div class="sl">
        <strong>{g.cfg.positions.find((p) => p.state === st)?.label ?? st}</strong> <span class="small muted">({st})</span>
        {#if g.cfg.state_look?.[st]?.length}<button class="small" onclick={() => g.e.resetOverride(st)}>Brug typens udseende</button>{/if}
        {#each items as it (it.part + it.anim)}
          {@const ov = g.e.overrideOf(st, it)}
          {@const v = ov ? ov.value : it.value}
          <div class="row small sl-row" class:diff={!!ov}>
            <span class="sl-part">{partLabel(it.part, symbol) || it.part} · {LOOK_TXT[it.anim]}</span>
            {#if it.anim === 'fill' || it.anim === 'stroke'}
              <input type="color" value={String(v)} oninput={(e) => g.e.setOverride(st, it, e.currentTarget.value)} aria-label="{st}: {it.part} farve" />
            {:else if it.anim === 'rotate'}
              <input class="n" type="number" min="-360" max="360" value={Number(v)} onchange={(e) => g.e.setOverride(st, it, Number(e.currentTarget.value))} aria-label="{st}: {it.part} vinkel" /> °
            {:else}
              <label class="opt"><input type="checkbox" checked={v === true} onchange={(e) => g.e.setOverride(st, it, e.currentTarget.checked)} /> til</label>
            {/if}
            {#if ov}<span class="diff-tag">afviger</span><button class="small" onclick={() => g.e.resetOverride(st, it)}>Typens</button>{/if}
          </div>
        {:else}<div class="small muted">Typen har intet udseende for tilstanden.</div>{/each}
      </div>
    {/each}
  </section>
{/if}

<style>
  :global(.body.body) h4 { margin: .8rem 0 .3rem; }
  .opt { display: inline-flex; align-items: center; gap: .3rem; }
  .n { width: 5.5em; }
  .statelook { border: 1px solid var(--line); border-radius: 6px; padding: .4rem .6rem; margin-bottom: .6rem; display: flex; flex-direction: column; gap: .3rem; }
  .statelook h4 { margin: 0; }
  .sl { padding: .2rem 0; border-top: 1px dashed var(--line); }
  .sl-row { gap: .4rem; align-items: center; padding: .1rem .3rem; border-radius: 4px; }
  .sl-row.diff { background: #fff3e0; }
  .sl-part { min-width: 12rem; }
  .diff-tag { font-size: .72rem; color: #e65100; border: 1px solid #ffb74d; border-radius: 8px; padding: 0 .35rem; }
</style>
