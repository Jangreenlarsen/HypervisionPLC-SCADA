<script lang="ts">
  // Panelet Symboler i Tegn: søgning, grupper, "Mine symboler" og bibliotekets sektioner med symboler, der trækkes eller klikkes ind
  // på tegningen (uddraget af DrawEditor, QA-6). Tilstanden (filter, favoritter, display/omskifter-valg) ligger i PaletteState.
  import { scopeFragment } from '../svg';
  import { sections as libSections } from '../library';
  import { library } from '../libraryStore.svelte';
  import { moveFavorite, toggleFavorite } from '../palette';
  import { PIPE_IDS, previewViewBox, type SymbolDef } from '../symbols';
  import SymbolGroups from '../SymbolGroups.svelte';
  import { SYMBOL_DRAG } from './editorTypes';
  import type { PaletteState } from './palette.svelte';
  import type { DrawSession } from './session.svelte';

  let { s, p }: { s: DrawSession; p: PaletteState } = $props();
  const ready = $derived(s.ready);
  let svgFileInput = $state<HTMLInputElement>();

  /** Forhåndsvisning: viewBox efter symbolets egen størrelse, så små og store symboler fylder knappen ens. */
  /** Rør og fittings vises i samme målestok, så rørtykkelsen ser ens ud på tværs af knapperne. */
  const fitPreview = (id: string) => (svg: SVGSVGElement): void => {
    try {
      const b = (svg.firstElementChild as SVGGraphicsElement).getBBox();
      svg.setAttribute('viewBox', previewViewBox(b, PIPE_IDS.has(id)));
    } catch {
      // getBBox kan fejle hvis knappen er skjult — standard-viewBox bruges så
    }
  };
</script>

  <div class="sym-head">
    <button class="linkish small" onclick={() => s.io.gotoSymbols(null)} title="Åbn symbol-editoren — ret symbolernes tilslutningspunkter">Ret tilslutningspunkter i symbol-editoren →</button>
    <input bind:value={p.symbolFilter} placeholder="Søg symbol (fx bøjning, kontaktor)" style="width:100%" />
  </div>
  {#if p.favError}<p class="small error">{p.favError}</p>{/if}
  <details open>
    <summary>Grupper</summary>
    <SymbolGroups drawingId={s.current?.id ?? null} tags={s.tags} selectedIds={s.selection.filter((x) => !!x.id).map((x) => x.id)}
      select={(ids) => s.ed?.selectByIds(ids) ?? 0} />
  </details>
  <details open>
    <summary>Mine symboler <span class="muted small">({p.favorites.length})</span></summary>
    {#if p.mine().length}
      <div class="symbols">
        {#each p.mine() as sd (sd.id)}{@render tile(sd, true)}{/each}
      </div>
    {:else}
      <p class="small muted">{p.favorites.length ? `Ingen af dine symboler matcher "${p.symbolFilter}".` : 'Tryk ☆ på et symbol for at lægge det her. Ordn dem med ◀ ▶.'}</p>
    {/if}
  </details>
  {#if library.error}<p class="small error">{library.error}</p>{/if}
  <div class="row lib-import">
    <button class="small" onclick={() => (s.importOpen = true)} title="Hver SVG-fil bliver ét symbol i biblioteket">Importér SVG-symboler …</button>
    <button class="small" onclick={() => svgFileInput?.click()} disabled={!ready} title="Sæt en SVG-fil ind i tegningen som en gruppe — eller træk filen ind på tegnefladen">Indsæt SVG-fil …</button>
    <input type="file" accept=".svg,image/svg+xml" multiple hidden bind:this={svgFileInput}
           onchange={(e) => { const el = e.currentTarget as HTMLInputElement; void s.sym.insertSvgFiles(Array.from(el.files ?? [])); el.value = ''; }} />
    <a class="small" href="#symbols/organiser">Organisér …</a>
  </div>
  {#each libSections(library.layout) as cat (cat.id)}
    {@const list = p.symbolsIn(cat.id)}
    {#if list.length}
      <details open>
        <summary>{cat.label} <span class="muted small">({list.length})</span></summary>
        <div class="symbols">
          {#each list as sd (sd.id)}{@render tile(sd, false)}{/each}
        </div>
        {#if cat.id === 'proces'}
          <div class="selector-cfg">
            <label class="small">Display med egne cifre (1–16)
              <span class="row">
                <select bind:value={p.displayKind} aria-label="Type"><option value="7">7-segment</option><option value="11">11-segment</option></select>
                <input type="number" min="1" max="16" bind:value={p.displayDigits} style="width:4.5rem" aria-label="Antal cifre" />
                <button onclick={p.insertDisplay} disabled={!ready}>Indsæt</button></span>
            </label>
            <p class="small muted">7-segment viser tal; 11-segment også de fleste store bogstaver.</p>
          </div>
        {/if}
        {#if cat.id === 'betjening'}
          <div class="selector-cfg">
            <label class="small">Omskifter med egne positioner (2-8, komma imellem)
              <span class="row"><input bind:value={p.selectorLabels} placeholder="fx 1, 2, 3, 4" />
                <button onclick={p.insertSelector} disabled={!ready}>Indsæt</button></span>
            </label>
            {#if p.selectorError}<p class="small error">{p.selectorError}</p>{/if}
            <p class="small muted">Værdierne bliver 0, 1, 2 … i rækkefølge — kan rettes under Bindinger.</p>
          </div>
        {/if}
      </details>
    {/if}
  {/each}
  {#if libSections(library.layout).every((c) => !p.symbolsIn(c.id).length)}<p class="small muted">Ingen symboler matcher "{p.symbolFilter}".</p>{/if}
  <p class="small muted">Symbolerne er grå i normaltilstand (ISA-101). Farve og animation kommer fra bindingerne.</p>

{#snippet tile(sd: SymbolDef, inMine: boolean)}
  {@const fav = p.favorites.includes(sd.id)}
  {@const pos = p.favorites.indexOf(sd.id)}
  <div class="tile">
    <button class="ins" onclick={() => s.sym.insert(sd.id)} disabled={!ready} title="{sd.hint} — klik for at indsætte, eller træk ind på tegningen"
            draggable={ready} ondragstart={(e) => { e.dataTransfer?.setData(SYMBOL_DRAG, sd.id); if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy'; }}>
      <svg class="hv-scope" viewBox="-4 -4 168 152" aria-hidden="true" {@attach fitPreview(sd.id)}>{@html scopeFragment(sd.svg)}</svg>
      <span>{sd.label}</span>
    </button>
    <button class="star" class:on={fav} onclick={() => p.saveFavorites(toggleFavorite(p.favorites, sd.id))}
      aria-label={fav ? `Fjern ${sd.label} fra Mine symboler` : `Læg ${sd.label} i Mine symboler`} title={fav ? 'Fjern fra Mine symboler' : 'Læg i Mine symboler'}>{fav ? '★' : '☆'}</button>
    {#if inMine}
      <button class="mv left" onclick={() => p.saveFavorites(moveFavorite(p.favorites, sd.id, -1))} disabled={pos <= 0} aria-label="Flyt {sd.label} frem" title="Flyt frem">◀</button>
      <button class="mv right" onclick={() => p.saveFavorites(moveFavorite(p.favorites, sd.id, 1))} disabled={pos === p.favorites.length - 1} aria-label="Flyt {sd.label} tilbage" title="Flyt tilbage">▶</button>
    {/if}
  </div>
{/snippet}

<style>
  .linkish { border: 0; background: none; padding: 0 0 .3rem; color: var(--accent); text-decoration: underline; cursor: pointer; }
  /* minmax(0, 1fr): lange navne må ikke gøre en kolonne bredere end panelet */
  .symbols { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .4rem; }
  .lib-import { gap: .4rem .6rem; align-items: center; flex-wrap: wrap; margin: .2rem 0 .4rem; }
  .symbols .tile { position: relative; min-width: 0; display: flex; }
  .symbols .ins { flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: center; gap: .2rem; padding: .3rem; font-size: .72rem; line-height: 1.15; }
  .symbols span { max-width: 100%; overflow-wrap: anywhere; hyphens: auto; text-align: center; }
  /* ☆/★ i øverste højre hjørne; ◀ ▶ i de nederste hjørner (kun i Mine symboler) */
  .symbols .star, .symbols .mv { position: absolute; padding: 0 .25rem; min-width: 0; line-height: 1.2; font-size: .8rem; background: transparent; border: 0; color: var(--muted); }
  .symbols .star { top: 1px; right: 1px; }
  .symbols .star.on { color: #c58a00; }
  .symbols .star:hover, .symbols .mv:hover:not(:disabled) { color: var(--accent); }
  .symbols .mv { bottom: 1px; font-size: .65rem; }
  .symbols .mv:disabled { opacity: .3; }
  .symbols .mv.left { left: 1px; }
  .symbols .mv.right { right: 1px; }
  details { margin-top: .6rem; }
  .selector-cfg { margin-top: .5rem; }
  .selector-cfg input { flex: 1; min-width: 0; }
  summary { cursor: pointer; font-weight: 600; font-size: .9rem; margin-bottom: .4rem; }
  .symbols svg { width: 44px; height: 40px; }
  @media (min-width: 901px) {
    .sym-head { position: sticky; top: 0; z-index: 1; background: var(--panel); padding: .2rem 0 .4rem; }
  }
</style>
