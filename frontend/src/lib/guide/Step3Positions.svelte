<script lang="ts">
  // Trin 3: positioner/tilstande og kontaktplaner (kun symboler med positioner).
  import type { GuideSession } from './guideSession.svelte';
  import { SELECTOR_TYPES, selectorMismatch } from '../selectorRedraw';
  import { MAX_PLANES, MAX_POSITIONS, type SymbolInfo, activeAt, cycleCell } from '../symbolConfig';

  let { g }: { g: GuideSession } = $props();
  const symbol = $derived(g.symbol as SymbolInfo);   // trinene vises først, når symbolet er hentet
</script>

<div class="row wrap">
  {#if g.typeStates.length}
    <!-- v6.7.0 (design B): hver position er en af typens tilstande, med sit navn på tegningen -->
    {#if g.typeDefsNote}<p class="small error">{g.typeDefsNote}</p>{/if}
    <p class="small muted">Symboltypen har tilstande (Opsætning › Symboler › Ind/ud og veje › Tilstande). Vælg for hver position,
      hvilken tilstand den er, og hvad den hedder på denne tegning. PLC-værdierne skrives i kontaktplanerne nedenfor.</p>
    <table class="grid statepos">
      <thead><tr><th>#</th><th>Tilstand</th><th>Navn på tegningen</th><th>Betyder</th><th></th></tr></thead>
      <tbody>
        {#each g.cfg.positions as p, j}
          <tr><td>{j + 1}</td>
            <td><select value={p.state ?? ''} onchange={(e) => g.e.setPosState(j, e.currentTarget.value)} aria-label="Position {j + 1}: tilstand">
              {#if !p.state}<option value="" disabled>— vælg tilstand —</option>{/if}
              {#if g.e.unknownState(p.state)}<option value={p.state}>ukendt: {p.state}</option>{/if}
              {#each g.typeStates as st (st.name)}<option value={st.name}>{st.name}</option>{/each}
            </select></td>
            <td><input class="lbl" maxlength="20" bind:value={p.label} aria-label="Position {j + 1}: navn på tegningen" /></td>
            <td class="small muted">{#if g.e.unknownState(p.state)}<span class="error" role="alert">Typen har ikke længere tilstanden "{p.state}" — vælg en anden.</span>{:else}{g.stateMeaning(p.state)}{/if}</td>
            <td><button class="small" onclick={() => g.e.removePosition(j)} disabled={g.n <= 2} aria-label="Fjern position {j + 1}">✕</button></td></tr>
        {/each}
      </tbody>
    </table>
    <button class="small" onclick={g.e.addPosition} disabled={g.n >= MAX_POSITIONS}>+ Position</button>
    <button class="small" onclick={g.e.useTypeStates} title="Én position pr. tilstand i typens rækkefølge">Brug typens tilstande ({g.typeStates.length})</button>
  {:else}
    <span class="small muted">Positioner:</span>
    {#each g.cfg.positions as p, j}
      <span class="pos"><input class="lbl" maxlength="20" bind:value={p.label} aria-label="Position {j + 1}" />
        <button class="small" onclick={() => g.e.removePosition(j)} disabled={g.n <= 2} aria-label="Fjern position {j + 1}">✕</button></span>
    {/each}
    <button class="small" onclick={g.e.addPosition} disabled={g.n >= MAX_POSITIONS}>+ Position</button>
  {/if}
</div>
{#if symbol && SELECTOR_TYPES.has(symbol.type)}
  {@const drawn = Object.values(symbol.parts).filter((p) => p.tag === 'text' && !p.pid).map((p) => p.text ?? '')}
  {#if selectorMismatch(drawn, g.cfg.positions.map((p) => p.label))}
    <p class="small notice">Omskifterens tegning viser {drawn.length} positioner ({drawn.join(', ')}), men opsætningen har {g.n}.
      {#if g.p.selectorRedraw === 'auto'}Når du trykker <strong>Gem</strong>, tegnes omskifteren om med de {g.n} positioner, og grebets vinkler følger med.
      {:else if g.p.selectorRedraw === 'tegn'}Tegningen skal tegnes om med de {g.n} positioner, så navne og grebets vinkler følger med — det sker i <strong>Tegn</strong>.
      {:else}Efter Gem: vælg omskifteren i <strong>Tegn</strong> og tryk <strong>Tegn omskifteren med {g.n} positioner</strong>, så tegningen og grebets vinkler følger med.{/if}
      {#if g.p.selectorRedraw}<button class="small primary" onclick={() => g.save(true)} disabled={!g.canSave}
        title={g.canSave ? '' : 'Ret fejlene først (se trinene markeret med rødt)'}>{g.p.selectorRedraw === 'auto' ? 'Gem og tegn omskifteren om' : 'Gem og tegn omskifteren om i Tegn'}</button>{/if}</p>
  {/if}
{/if}
<div class="row wrap">
  <span class="small muted">Skabelon:</span>
  <button class="small" onclick={() => g.e.applyTemplate('A')} title="Ét register med positionens nummer">A · ét register</button>
  <button class="small" onclick={() => g.e.applyTemplate('B')} title="Ét til/fra-signal pr. position">B · ét signal pr. position</button>
  <button class="small" onclick={() => g.e.applyTemplate('C')} title="Ét register med en bit pr. position">C · bitmaske</button>
  <button class="small" onclick={() => g.e.applyTemplate('D')} title="Positionens nummer binært på flere signaler">D · dec → bin</button>
</div>
<table class="grid planes">
  <thead><tr><th>Signal</th>{#each g.cfg.positions as p}<th>{p.label}</th>{/each}<th></th></tr></thead>
  <tbody>
    {#each g.cfg.planes as p, i}
      {@const k = g.sigKind(p.signal)}
      <tr>
        <td><select bind:value={p.signal}>{#each g.cfg.signals as s}<option value={s.id}>{s.id}{s.tag || s.fb ? ` · ${s.tag || s.fb}` : ''}</option>{/each}</select></td>
        {#each p.values as v, j}
          <td>
            {#if k === 'bool'}
              <button class="cell" class:on={v === 1} class:off={v === 0} onclick={() => (p.values[j] = cycleCell(v))}>{v === 1 ? 'Til' : v === 0 ? 'Fra' : '–'}</button>
            {:else}
              <input class="n" value={v ?? ''} placeholder="–" onchange={(e) => g.e.setCell(p, j, e.currentTarget.value)} aria-label="{p.signal} i {g.cfg.positions[j].label}" />
            {/if}
          </td>
        {/each}
        <td><button class="small" onclick={() => g.cfg.planes.splice(i, 1)} aria-label="Fjern plan">✕</button></td>
      </tr>
    {/each}
    <tr class="active-row">
      <td class="small muted">Aktive signaler</td>
      {#each g.cfg.positions as _, j}<td class="small">{activeAt(g.cfg, j, g.sigKind).join(' ') || '—'}</td>{/each}<td></td>
    </tr>
  </tbody>
</table>
<button class="small" onclick={g.e.addPlane} disabled={g.cfg.planes.length >= MAX_PLANES}>+ Kontaktplan</button>
<p class="small muted">Til/fra-signaler: klik i cellen (Til → Fra → røres ikke). Registre: skriv værdien, tom = røres ikke.</p>

<style>
  .wrap { flex-wrap: wrap; gap: .35rem .6rem; align-items: center; }
  .grid { border-collapse: collapse; margin: .3rem 0; }
  .grid th, .grid td { border: 1px solid var(--line); padding: .2rem .35rem; text-align: left; }
  .grid :global(select) { width: auto; max-width: 24em; } /* :global — TagSelect er en underkomponent */
  .planes td, .planes th { text-align: center; }
  .n { width: 5.5em; }
  .lbl { width: 7em; }
  .pos { display: inline-flex; gap: .15rem; }
  .cell { min-width: 3.2em; }
  .cell.on { background: #c8e6c9; border-color: var(--ok); }
  .cell.off { background: #eeeeee; }
  .active-row td { background: var(--panel-2); }
  .notice { background: #fff8e1; border: 1px solid #ffe082; padding: .4rem .6rem; border-radius: var(--radius); }
  .error { color: var(--alarm); }
</style>
