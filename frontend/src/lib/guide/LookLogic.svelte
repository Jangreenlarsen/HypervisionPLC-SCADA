<script lang="ts">
  // Trin 4: logikblokke — flere tags samlet i én betingelse.
  import { blockLabel, num2, poolLabel, poolRef } from './guideLogic';
  import type { GuideSession } from './guideSession.svelte';
  import TagSelect from '../TagSelect.svelte';
  import { CMP_TXT, MAX_LOGIC, MAX_LOGIC_INPUTS, describeBlock, isLogicRef, removeBlock } from '../symbolConfig';

  let { g }: { g: GuideSession } = $props();
</script>

<h4>Logik ({g.cfg.logic.length}/{MAX_LOGIC})</h4>
<p class="small muted">Saml flere tags i én betingelse (fx pumpe kører OG ventil åben), og brug den som kilde til en animation. En blok kan også bruge blokkene over sig og blokke i andre symboler på tegningen (og omvendt — dine blokke kan bruges dér).</p>
{#each g.cfg.logic as b (b.id)}
  <div class="anim logic">
    <div class="row wrap">
      <strong>{b.id}</strong>
      <input class="name" bind:value={b.name} maxlength="40" placeholder="Navn (fx Pumpe kører og ventil åben)" aria-label="Blokkens navn" />
      <select bind:value={b.op} aria-label="Regel"><option value="and">AND — alle skal være Til</option><option value="or">OR — mindst én Til</option></select>
      <label class="opt small"><input type="checkbox" bind:checked={b.invert} /> NOT på resultatet</label>
      <span class="spacer"></span>
      <button class="small" onclick={() => removeBlock(g.cfg, b.id)} aria-label="Fjern blok">✕</button>
    </div>
    {#each b.inputs as inp, k}
      {@const refs = g.e.earlier(b)}
      {@const isBlock = isLogicRef(inp.src)}
      <div class="row wrap small input">
        <label class="opt"><input type="checkbox" bind:checked={inp.neg} /> NOT</label>
        {#if refs.length || g.pool.length}
          <select value={isBlock ? 'block' : 'tag'} onchange={(e) => g.e.setInputMode(b, inp, e.currentTarget.value)} aria-label="Indgangstype">
            <option value="tag">tag</option><option value="block">blok</option>
          </select>
        {/if}
        {#if isBlock}
          <select bind:value={inp.src} aria-label="Blok">
            {#if refs.length}<optgroup label="Dette symbol">{#each refs as r}<option value={'@' + r.id}>{blockLabel(r)}</option>{/each}</optgroup>{/if}
            {#if g.pool.length}<optgroup label="Andre symboler">{#each g.pool as p}<option value={poolRef(p)}>{poolLabel(p)}</option>{/each}</optgroup>{/if}
          </select>
        {:else}
          <TagSelect bind:value={inp.src} tags={g.p.tags} onchange={() => g.e.inputTagChanged(inp)} />
          {#if inp.src && g.tagKindOf(inp.src) !== 'bool'}
            <select bind:value={inp.cmp} aria-label="Sammenligning">
              {#if g.tagKindOf(inp.src) === 'unknown'}<option value="">er Til</option>{/if}
              {#each Object.entries(CMP_TXT) as [v, t]}<option value={v}>{t}</option>{/each}
            </select>
            {#if inp.cmp}<input class="n" value={inp.value ?? ''} onchange={(e) => (inp.value = num2(e.currentTarget.value))} aria-label="Grænseværdi" />{/if}
          {/if}
        {/if}
        <button class="small" onclick={() => b.inputs.splice(k, 1)} disabled={b.inputs.length <= 1} aria-label="Fjern indgang">✕</button>
      </div>
    {/each}
    <div class="row small"><button class="small" onclick={() => g.e.addInput(b)} disabled={b.inputs.length >= MAX_LOGIC_INPUTS}>+ Indgang ({b.inputs.length}/{MAX_LOGIC_INPUTS})</button>
      <span class="muted">{describeBlock(b)}</span></div>
  </div>
{/each}
<button class="small" onclick={g.e.addBlock} disabled={g.cfg.logic.length >= MAX_LOGIC}>+ Logikblok</button>

<style>
  :global(.body.body) h4 { margin: .8rem 0 .3rem; }
  .spacer { flex: 1; }
  .opt { display: inline-flex; align-items: center; gap: .3rem; }
  .wrap { flex-wrap: wrap; gap: .35rem .6rem; align-items: center; }
  .anim :global(select) { width: auto; max-width: 24em; } /* :global — TagSelect er en underkomponent */
  .n { width: 5.5em; }
  .name { min-width: 14em; }
  .logic .input { margin: .15rem 0 .15rem 1rem; }
  .anim { border: 1px solid var(--line); border-radius: var(--radius); padding: .45rem .55rem; margin: .35rem 0; background: var(--panel-2); }
  .anim > :global(.frows) + :global(.frows) { margin-top: .4rem; }
</style>
