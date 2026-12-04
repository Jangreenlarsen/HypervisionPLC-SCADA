<script lang="ts">
  // Panelet "Valgt element" i Tegn: navn, guide, kopiér/indsæt opsætning, erstat, gem som symbol, farver (uddraget af DrawEditor, QA-6).
  import { FITTING_LEGS, SYMBOLS } from '../symbols';
  // @ts-expect-error — ren JS uden typer
  import { symbolType } from '../../../svgedit-host/symbolPorts.js';
  import type { DrawSession } from './session.svelte';

  let { s }: { s: DrawSession } = $props();
  const selection = $derived(s.selection);
  const single = $derived(s.single);
  const ready = $derived(s.ready);
  const busy = $derived(s.busy);
  const current = $derived(s.current);
  const dirty = $derived(s.dirty);
  const selectorFix = $derived(s.selectorFix);
  const clip = $derived(s.clip);
  const clipHere = $derived(s.sym.clipHere);
  const colors = $derived(s.colors);
  const MAX_COLORS = 12;   // ---- Farver på de valgte symboler (v0.61.0): én farve skiftes i hele markeringen
</script>

  {#if !single}
    <p class="muted small">{selection.length > 1 ? `${selection.length} elementer valgt` : 'Vælg et element i tegningen.'}</p>
    {#if selection.length > 1}
      <div class="row"><button class="primary" onclick={() => s.guarded('Opsæt de valgte samlet', s.sym.openGroupGuide)} disabled={!ready || busy} title="Rediger tag og animationer for alle de valgte på én gang — guiden redigerer ét af dem, og Gem giver alle opsætningen">Opsæt de valgte samlet ({selection.length})</button></div>
      <div class="row"><button onclick={s.sym.openReplace} disabled={!ready || busy} title="Erstat de valgte dele samlet med ét symbol — fx en ventil tegnet af flere løse figurer">Erstat markeringen med symbol …</button></div>
      <p class="small muted">Skal de gemmes som ét symbol i biblioteket? Gruppér dem først (Ctrl+G), og vælg gruppen.</p>
      {@render clipRow(false)}
      {@render colorRow()}
    {/if}
  {:else}
    <p class="small muted">&lt;{single.tag}&gt;</p>
    <label class="field">Navn
      <input bind:value={s.nameInput} maxlength="60" placeholder="fx Ventilator stue"
        onchange={() => s.sym.applyText('data-hv-name', s.nameInput)} />
    </label>
    {#if single.name}
      <div class="row"><button class="primary" onclick={s.sym.openGuide} disabled={busy || !ready}>Opsæt symbol (6 trin)</button></div>
      {#if selectorFix}
        <div class="notice small">
          Tegningen viser {selectorFix.drawn.length} positioner ({selectorFix.drawn.join(', ')}), men opsætningen har {selectorFix.labels.length} ({selectorFix.labels.join(', ')}).
          <button class="small" onclick={() => s.guarded('Tegn omskifteren', () => s.sym.redrawSelector())} disabled={busy || !ready}>Tegn omskifteren med {selectorFix.labels.length} positioner</button>
        </div>
      {/if}
      {@render clipRow(true)}
      <p class="small muted">Tag, positioner, animationer og nøglelås sættes i guiden — samme guide findes under <strong>Bindinger</strong>.{!current || dirty ? ' Tegningen gemmes og udgives først.' : ''}</p>
    {:else}
      <div class="row"><button class="primary" onclick={s.sym.nameAndGuide} disabled={busy || !ready} title="Elementet får et navn, og guiden åbnes">Opsæt symbol (6 trin) …</button></div>
      <p class="small muted">Uden <strong>navn</strong> er elementet kun tegning. Knappen giver det et navn og åbner guiden — eller skriv navnet i feltet ovenfor.</p>
      {#if clip}{@render clipRow(false)}{/if}
    {/if}
    {#if single.tag === 'g' && !single.name && (single.children ?? 0) > 20}
      <p class="small notice">Denne gruppe har {single.children} dele. Opløs den for at vælge delene enkeltvis, så de kan erstattes med symboler.</p>
      <div class="row"><button onclick={s.sym.ungroup} disabled={!ready}>Opløs gruppen</button></div>
    {/if}
    {#if single.onePath && single.type && FITTING_LEGS[single.type]}
      <div class="row"><button onclick={() => s.guarded('Del i rør', s.sym.splitFitting)} disabled={!ready || busy} title="Del T-stykket/krydset i selvstændige rør, så hvert rør kan få sit eget løbelys">Del i rør</button></div>
    {/if}
    <div class="row"><button onclick={s.sym.openReplace} disabled={!ready || busy} title="Erstat den tegnede del med et symbol fra biblioteket (samme placering, størrelse og drejning)">Erstat med symbol …</button></div>
    <div class="row"><button onclick={() => s.guarded('Gem som symbol', s.sym.openExport)} disabled={!ready || busy} title="Gem objektet/gruppen som et nyt symbol i biblioteket — med dele, gradienter og opsætningen fra guiden">Gem som symbol i biblioteket …</button></div>
    {#if single.type && SYMBOLS.some((x) => symbolType(x.id) === single.type)}
      <div class="row"><button onclick={() => s.io.gotoSymbols(single?.type ?? null)} title="Åbn symbol-editoren på dette symbol — ret tilslutningspunkterne for symboler, der indsættes fremover">Ret tilslutningspunkter …</button></div>
    {/if}
    {@render colorRow()}
    <details class="adv">
      <summary class="small">Avanceret</summary>
      <label class="field">Id (teknisk)
        <span class="row"><input bind:value={s.idInput} /><button onclick={() => s.sym.applyId(s.idInput.trim())} disabled={!s.idInput.trim() || s.idInput === single.id}>Sæt</button></span>
      </label>
    </details>
  {/if}

{#snippet colorRow()}
  {#if colors.length}
    <div class="colors" role="group" aria-label="Farver i markeringen">
      <span class="small"><strong>Farver</strong> <span class="muted">— vælg en ny for at skifte den i {selection.length > 1 ? `alle ${selection.length} valgte` : 'det valgte'}</span></span>
      <div class="swatches">
        {#each colors.slice(0, MAX_COLORS) as c (c.color)}
          <label class="swatch" title="{c.color} — bruges {c.uses} gang{c.uses === 1 ? '' : 'e'}">
            <input type="color" value={c.color} aria-label="Skift farven {c.color}" onchange={(e) => s.sym.recolor(c.color, e.currentTarget.value)} />
            <span class="small muted">{c.uses}</span>
          </label>
        {/each}
      </div>
      {#if colors.length > MAX_COLORS}<p class="small muted">+ {colors.length - MAX_COLORS} farver mere — vælg færre elementer for at se dem.</p>{/if}
      <p class="small muted">Ctrl+Z fortryder. Animationer (fx farve eller løbelys) kan stadig farve symbolet på Overview.</p>
    </div>
  {/if}
{/snippet}

{#snippet clipRow(canCopy: boolean)}
  <div class="row clip">
    {#if canCopy}<button onclick={() => s.guarded('Kopiér opsætning', s.sym.copyConfig)} disabled={busy || !ready} title="Husk dette symbols opsætning (tag og animationer), så den kan indsættes i andre symboler">Kopiér opsætning</button>{/if}
    {#if clip}
      <button onclick={() => s.guarded('Indsæt opsætning', s.sym.pasteConfig)} disabled={busy || !ready || !clipHere || (single?.id === clip.element)}
        title={!clipHere ? 'Opsætningen er kopieret fra en anden tegning' : `Indsæt opsætningen fra "${clip.name}" i de valgte symboler`}>Indsæt opsætning</button>
    {/if}
  </div>
  {#if clip}<p class="small muted">Kopieret: <strong>{clip.name}</strong>{clipHere ? '' : ' (fra en anden tegning — kan ikke indsættes her)'}</p>{/if}
{/snippet}

<style>
  details { margin-top: .6rem; }
  summary { cursor: pointer; font-weight: 600; font-size: .9rem; margin-bottom: .4rem; }
  .adv { margin-top: .8rem; }
  .clip { margin-top: .4rem; gap: .4rem; }
  .colors { margin-top: .6rem; }
  .swatches { display: flex; flex-wrap: wrap; gap: .35rem; margin: .3rem 0 .2rem; }
  .swatch { display: flex; flex-direction: column; align-items: center; gap: .05rem; cursor: pointer; }
  .swatch input { width: 2.1rem; height: 1.7rem; padding: 0; border: 1px solid var(--line); border-radius: 4px; background: none; cursor: pointer; }
  .field { display: flex; flex-direction: column; gap: .25rem; font-size: .85rem; color: var(--muted); margin-bottom: .5rem; }
  .field :global(select), .field input { width: 100%; }
</style>
