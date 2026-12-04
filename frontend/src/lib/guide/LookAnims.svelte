<script lang="ts">
  // Trin 4: animationer pr. del med forhåndsvisning og gruppernes animationer.
  import { blockLabel, num, poolLabel, poolRef } from './guideLogic';
  import type { GuideSession } from './guideSession.svelte';
  import AnimParams from '../AnimParams.svelte';
  import AnimPreview from '../AnimPreview.svelte';
  import OwnerAnims from '../OwnerAnims.svelte';
  import TagSelect from '../TagSelect.svelte';
  import { ANIM_TXT, BY_VALUE_TYPES, FLOW, LEVEL, MAX_ANIMS, ON, POS, type SymbolInfo, VAL_TYPES, WHEN_TYPES, alarmRef, flowOfRef, parseAlarmRef, parseFlowOf, parseValRef, partLabel, typesFor, valRef } from '../symbolConfig';

  let { g }: { g: GuideSession } = $props();
  const symbol = $derived(g.symbol as SymbolInfo);   // trinene vises først, når symbolet er hentet
  const selectorAnglesNow = $derived(g.selectorAnglesNow);
</script>

<h4>Animationer ({g.cfg.anims.length}/{MAX_ANIMS})</h4>
<div class="anim-layout">
<div class="anim-list">
{#each g.cfg.anims as a, i}
  {@const kind = g.srcKind(a)}
  <div class="anim">
    <div class="animbar"><strong class="small">{partLabel(a.part, symbol)} · {ANIM_TXT[a.type]}</strong><span class="spacer"></span>
      <button class="small" onclick={() => g.e.moveAnim(i, -1)} disabled={i === 0} aria-label="Op">▲</button>
      <button class="small" onclick={() => g.e.moveAnim(i, 1)} disabled={i === g.cfg.anims.length - 1} aria-label="Ned">▼</button>
      <button class="small" onclick={() => g.cfg.anims.splice(i, 1)} aria-label="Fjern animation">✕</button>
    </div>
    <div class="frows">
      <span class="fl">Del</span>
      <span class="fc"><select bind:value={a.part} onchange={() => g.e.resetParams(a)} aria-label="Del">
        {#each g.partIds as p}<option value={p}>{partLabel(p, symbol)}</option>{/each}
      </select></span>
      <span class="fl">Animation</span>
      <span class="fc"><select bind:value={a.type} onchange={() => g.e.resetParams(a)} aria-label="Animation">
        {#each typesFor(g.partInfo(a.part)) as t}<option value={t}>{ANIM_TXT[t]}</option>{/each}
      </select></span>
      <span class="fl">Styres af</span>
      <span class="fc"><select value={g.e.srcMode(a)} onchange={(e) => g.e.setSrcMode(a, e.currentTarget.value)} aria-label="Kilde">
        {#if g.isPos}<option value={POS}>symbolets position</option>{/if}<option value="tag">et tag</option>
        {#if VAL_TYPES.includes(a.type)}<option value="val">en fast værdi</option>{/if}
        {#if g.cfg.logic.length || g.pool.length}<option value="logic">en logikblok</option>{/if}
        {#if !['level', 'opacity', 'scale', 'text', 'segments'].includes(a.type)}<option value="alarm">en alarm</option><option value={ON}>altid til</option>{/if}
        {#if a.type !== 'segments'}<option value={FLOW} title="Den beregnede mængde gennem symbolet (l/min), se Flow nedenfor">symbolets flow</option>{/if}
        {#if a.type !== 'segments' && g.flowElements.length}<option value="flowof" title="Den beregnede mængde gennem et andet element på tegningen (l/min) — fx en tank eller et rør, vist i et statusfelt">flow i et andet element</option>{/if}
        {#if a.type !== 'segments' && (g.cfg.flow?.measured?.src || a.src === LEVEL)}<option value={LEVEL} title="Det målte flow mellem lavt (0,00) og højt (1,00) flow — se Flow › Målt flow nedenfor">symbolets flow-niveau (0,00–1,00)</option>{/if}
      </select>
      {#if g.e.srcMode(a) === 'flowof'}
        <select value={parseFlowOf(a.src) ?? ''} onchange={(e) => { const was = a.src; a.src = flowOfRef(e.currentTarget.value); g.e.resetParams(a, was); }} aria-label="Element">
          {#if !g.flowElements.some((x) => x.id === parseFlowOf(a.src))}<option value={parseFlowOf(a.src) ?? ''}>{parseFlowOf(a.src) || 'Vælg element …'}</option>{/if}
          {#each g.flowElements as x (x.id)}<option value={x.id}>{x.label}</option>{/each}
        </select>
      {/if}
      {#if g.e.srcMode(a) === 'tag'}<TagSelect value={a.src} tags={g.p.tags} onchange={(v) => { const was = a.src; a.src = v; g.e.resetParams(a, was); }} />{/if}
      {#if g.e.srcMode(a) === 'tag' && g.isPos && BY_VALUE_TYPES.includes(a.type)}
        <label class="opt small" title={`Tagets værdi er positionens nummer: ${g.cfg.positions.map((p, j) => `${j} = ${p.label}`).join(', ')}`}>
          <input type="checkbox" checked={!!a.by_value} onchange={(e) => { a.by_value = e.currentTarget.checked; a.pos_values = a.by_value ? g.cfg.positions.map((_, j) => j) : null; if (a.by_value) a.only = null; g.e.resetParams(a); }} />
          Pr. værdi (0 = {g.cfg.positions[0]?.label ?? '1. position'}, 1 = {g.cfg.positions[1]?.label ?? '2. position'} …)</label>
      {/if}
      {#if g.e.srcMode(a) === 'val'}
        <input class="n" value={parseValRef(a.src) ?? ''} aria-label="Fast værdi" title="Værdien bruges som om et tag havde den (område: Min–Max nedenfor)"
          onchange={(e) => (a.src = valRef(num(e.currentTarget.value, parseValRef(a.src) ?? 0)))} />
      {/if}
      {#if g.e.srcMode(a) === 'alarm'}
        {@const al = parseAlarmRef(a.src)!}
        <select value={al.kind} onchange={(e) => (a.src = alarmRef(e.currentTarget.value as 'active' | 'unack', al.tag))} aria-label="Alarmtilstand">
          <option value="active">er aktiv</option><option value="unack">er ukvitteret</option>
        </select>
        <span class="small muted">på</span>
        <TagSelect value={al.tag} tags={g.p.tags} onchange={(v) => { a.src = alarmRef(al.kind, v); g.e.resetParams(a); }} />
      {/if}
      {#if g.e.srcMode(a) === 'logic'}
        <select bind:value={a.src} onchange={() => g.e.resetParams(a)} aria-label="Logikblok">
          {#if g.cfg.logic.length}<optgroup label="Dette symbol">{#each g.cfg.logic as b}<option value={'@' + b.id}>{blockLabel(b)}</option>{/each}</optgroup>{/if}
          {#if g.pool.length}<optgroup label="Andre symboler">{#each g.pool as p}<option value={poolRef(p)}>{poolLabel(p)}</option>{/each}</optgroup>{/if}
        </select>
      {/if}
      </span>
    </div>
    {#if g.byValue(a)}
      <div class="frows posvals small">
        <span class="fl" title="Positionen er den sidste, hvis fra-værdi tagget har nået. Under den første fra-værdi: ingen position (delen vises som tegnet). Knappen står derfor aldrig midt imellem to positioner.">Værdi → position</span>
        <span class="fc">
        {#each g.cfg.positions as pos, j}
          <label class="opt">{pos.label} ≥ <input class="n" value={a.pos_values?.[j] ?? j}
            onchange={(e) => { const pv = g.cfg.positions.map((_, i) => a.pos_values?.[i] ?? i); pv[j] = num(e.currentTarget.value, pv[j]); a.pos_values = pv; }} /></label>
        {/each}
        </span>
      </div>
    {/if}
    <AnimParams {a} {kind} positions={g.cfg.positions} logic={g.cfg.logic} pool={g.pool} tags={g.p.tags} valueOf={g.valueOf} metaOf={g.metaOf} palette={g.palette} />
    {#if g.isSelector && a.type === 'rotate' && kind === 'pos'}
      <div class="row wrap small selector-angles">
        {#if selectorAnglesNow}
          <span class="muted">Tegningens vinkler:</span>
          {#each g.cfg.positions as pos, j}<span><strong>{pos.label}</strong> {selectorAnglesNow[j]}°</span>{/each}
          {#if (a.params.angles ?? []).some((v: number, j: number) => Number(v) !== selectorAnglesNow[j])}
            <button class="small" onclick={() => (a.params.angles = [...selectorAnglesNow!])}>Brug tegningens vinkler</button>
          {:else}<span class="muted">✓ passer med tegningen</span>{/if}
        {:else}
          <span class="muted">Tegningen viser {g.drawnLabels.length} positioner og opsætningen {g.cfg.positions.length} — tegn omskifteren igen i Tegn, så vinklerne passer (se trin 3).</span>
        {/if}
      </div>
    {/if}
    {#if WHEN_TYPES.includes(a.type) || (g.isPos && a.src !== POS && !g.byValue(a))}
      <div class="frows extra">
        {#if WHEN_TYPES.includes(a.type)}
          <span class="fl">Ellers</span>
          <span class="fc"><select value={a.when ? 'when' : 'toggle'} onchange={(e) => (a.when = e.currentTarget.value === 'when')} aria-label="Når den ikke er aktiv">
            <option value="toggle">vis fra-tilstand</option>
            <option value="when">gør ingenting (passiv)</option>
          </select></span>
        {/if}
        {#if g.isPos && a.src !== POS && !g.byValue(a)}   <!-- "Gælder i" læser symbolets EGEN position — giver ikke mening ved "pr. værdi" (v1.13.1) -->
          <span class="fl">Gælder i</span>
          <span class="fc">{#each g.cfg.positions as p, j}<label class="opt small"><input type="checkbox" checked={a.only?.[j] ?? true} onchange={() => g.e.toggleOnly(a, j)} /> {p.label}</label>{/each}</span>
        {/if}
      </div>
    {/if}
  </div>
{/each}
<div class="row wrap">
  <button class="small" onclick={g.e.addAnim} disabled={g.cfg.anims.length >= MAX_ANIMS}>+ Animation</button>
  <button class="small" onclick={g.e.addDefault} disabled={g.cfg.anims.length >= MAX_ANIMS}
    title="Tilføj en animation med 'altid til' nederst — den gælder, når ingen af de aktiv/passive over den er aktive">+ Standard</button>
</div>
</div>
{#if g.drawingSvg}<AnimPreview cfg={g.cfg} element={g.p.element} svg={g.drawingSvg} kindOf={g.tagKindOf} metaOf={(t) => g.metaOf(t)} rangeOf={g.rangeOf} />{/if}
</div>
<OwnerAnims owners={g.groupOwners} {symbol} title="Animationer fra grupper (ændres under Grupper — gælder ud over symbolets egne)" />
{#if g.cfg.anims.some((x) => x.when)}
  <p class="small muted">Flere animationer af samme slags på samme del: den <strong>øverste aktive</strong> vinder (en med "vis fra-tilstand" tæller altid som aktiv). Er ingen aktive, vises delen som tegnet. Brug ▲▼ til at ordne dem.</p>
{/if}

<style>
  :global(.body.body) h4 { margin: .8rem 0 .3rem; }
  .anim-layout { display: grid; grid-template-columns: minmax(0, 1fr); gap: .6rem; }
  .anim-layout .anim-list { min-width: 0; }
  @media (min-width: 720px) { .anim-layout { grid-template-columns: minmax(0, 1fr) 210px; } }
  .spacer { flex: 1; }
  .opt { display: inline-flex; align-items: center; gap: .3rem; }
  .wrap { flex-wrap: wrap; gap: .35rem .6rem; align-items: center; }
  .anim :global(select) { width: auto; max-width: 24em; } /* :global — TagSelect er en underkomponent */
  .n { width: 5.5em; }
  .selector-angles { gap: .3rem .8rem; margin: .2rem 0 .1rem; }
  .anim { border: 1px solid var(--line); border-radius: var(--radius); padding: .45rem .55rem; margin: .35rem 0; background: var(--panel-2); }
  .animbar { display: flex; align-items: center; gap: .3rem; margin-bottom: .35rem; }
  .anim > .frows + .frows, .anim > :global(.frows) + :global(.frows) { margin-top: .4rem; }
  .anim .posvals, .anim .extra { margin-top: .4rem; }
</style>
