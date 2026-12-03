<script lang="ts">
  import { scopeFragment } from './svg';
  import { trapFocus } from './focusTrap';
  // "Erstat med symbol": vælg hvilket bibliotekssymbol den markerede tegnede del skal erstattes af. Forslag ud fra delens
  // form (symbolSuggest.ts), eller søg i hele biblioteket. Selve erstatningen sker i Tegn (host-API'et), i ét fortryd-trin.
  import { previewViewBox, PIPE_IDS, type SymbolDef } from './symbols';
  import { sectionOf, sections } from './library';
  import { defs, library } from './libraryStore.svelte';
  import { hasTextSlot, nameHint, NATIVE_AXIS, NATIVE_DIRECTION, stretchesByDefault, suggestSymbols, type SelectionInfo } from './symbolSuggest';

  export type SimilarMode = false | 'same' | 'any';
  export interface ReplaceOptions { symbol: SymbolDef; name: string; keepId: boolean; stretch: boolean; useText: boolean; similar: SimilarMode; apexNative: number | undefined; axisNative: number | undefined; mirror: boolean }

  let { info, lostBindings, onreplace, onclose, currentType = '' }: {
    info: SelectionInfo;
    /** Bibliotekstypen på det valgte symbol — er det et eget symbol, foreslås dets nyeste version først (v3.28.0) */
    currentType?: string;
    lostBindings: { own: number; similarBound: number; similarBoundParts: number };   // bindinger på delens underelementer/tekster, som ikke følger med · lignende dele med bindinger (springes over)
    onreplace: (opts: ReplaceOptions) => void;
    onclose: () => void;
  } = $props();

  let query = $state('');
  let chosen = $state<SymbolDef | null>(null);
  let name = $state('');
  let keepId = $state(true);
  let stretch = $state(false);
  let useText = $state(true);
  let similar = $state<'none' | 'same' | 'any'>('same');
  let followDirection = $state(true);
  let mirror = $state(false);
  let followAxis = $state(true);

  const all = $derived(defs());
  const byId = $derived(new Map(all.map((s) => [s.id, s])));
  const suggestions = $derived.by(() => {
    const own = currentType.startsWith('u_') ? byId.get(currentType) : undefined;
    const list = suggestSymbols(info).flatMap((x) => (byId.has(x.id) && x.id !== own?.id ? [{ ...x, symbol: byId.get(x.id)! }] : []));
    return own ? [{ id: own.id, why: `Nyeste version (v${own.version}) af dette symbol`, symbol: own }, ...list] : list;
  });
  const sectionLabel = (s: SymbolDef): string => sections(library.layout).find((x) => x.id === sectionOf(s, library.layout))?.label ?? '';
  const found = $derived.by(() => {
    const q = query.trim().toLowerCase();
    if (q.length < 2) return [];
    return all.filter((s) => s.label.toLowerCase().includes(q) || s.hint.toLowerCase().includes(q) || s.id.includes(q));
  });
  const lost = $derived(lostBindings.own);
  const skipped = $derived(similar === 'none' ? 0 : keepId ? lostBindings.similarBoundParts : lostBindings.similarBound);
  const axial = $derived(!!chosen && chosen.id in NATIVE_AXIS && info.axisAngle !== null);
  const directional = $derived(!!chosen && chosen.id in NATIVE_DIRECTION && info.apexAngle !== null);
  const slot = $derived(!!chosen && hasTextSlot(chosen.svg) && info.texts.length > 0);

  function choose(s: SymbolDef): void {
    chosen = s;
    name = nameHint(info, s.label);
    stretch = stretchesByDefault(s.id);
    useText = true;
  }

  /** Forhåndsvisning: viewBox efter symbolets egen størrelse (som i paletten). */
  const fit = (id: string) => (svg: SVGSVGElement): void => {
    try {
      svg.setAttribute('viewBox', previewViewBox((svg.firstElementChild as SVGGraphicsElement).getBBox(), PIPE_IDS.has(id)));
    } catch {
      // getBBox kan fejle hvis knappen er skjult — standard-viewBox bruges så
    }
  };

  const describe = $derived(
    `${info.tag === 'g' ? 'gruppe' : info.tag === 'markering' ? `${info.children} dele valgt` : info.tag} · ${Math.round(info.w)} × ${Math.round(info.h)}${info.angle ? ` · drejet ${Math.round(info.angle)}°` : ''}` +
    `${info.texts.length ? ` · tekst: ${info.texts.slice(0, 3).join(', ')}` : ''}`,
  );

  function go(): void {
    if (chosen) onreplace({ symbol: chosen, name: name.trim(), keepId, stretch, useText: slot && useText, similar: similar === 'none' ? false : similar, apexNative: directional && followDirection ? NATIVE_DIRECTION[chosen.id] : undefined,
      axisNative: axial && followAxis ? NATIVE_AXIS[chosen.id] : undefined, mirror });
  }
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="backdrop" onclick={onclose}>
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="panel dlg" role="dialog" aria-modal="true" use:trapFocus aria-label="Erstat med symbol" tabindex="-1" onclick={(e) => e.stopPropagation()}>
    <header class="row head">
      <h2>Erstat med symbol</h2>
      <span class="muted small">{describe}</span>
      <button class="close" onclick={onclose} aria-label="Luk">✕</button>
    </header>

    <div class="body">
      {#if suggestions.length}
        <h4>Forslag ud fra delens form</h4>
        <div class="grid">
          {#each suggestions.slice(0, 6) as g (g.id)}
            <button class="sym" class:sel={chosen?.id === g.id} onclick={() => choose(g.symbol)} title={g.why}>
              <svg class="hv-scope" viewBox="-4 -4 168 152" aria-hidden="true" {@attach fit(g.id)}>{@html scopeFragment(g.symbol.svg)}</svg>
              <span>{g.symbol.label}</span>
              <span class="why muted">{g.why}</span>
            </button>
          {/each}
        </div>
      {:else}
        <p class="muted small">Ingen forslag til denne del — søg i biblioteket nedenfor.</p>
      {/if}

      <h4>Eller søg i hele biblioteket</h4>
      <input bind:value={query} placeholder="Søg symbol (fx pumpe, bøjning, kontaktor)" style="width:100%" />
      {#if query.trim().length >= 2}
        {#if found.length}
          <div class="grid">
            {#each found.slice(0, 12) as s (s.id)}
              <button class="sym" class:sel={chosen?.id === s.id} onclick={() => choose(s)} title={s.hint}>
                <svg class="hv-scope" viewBox="-4 -4 168 152" aria-hidden="true" {@attach fit(s.id)}>{@html scopeFragment(s.svg)}</svg>
                <span>{s.label}</span>
                <span class="why muted">{sectionLabel(s)}</span>
              </button>
            {/each}
          </div>
        {:else}<p class="muted small">Ingen symboler matcher "{query}".</p>{/if}
      {/if}

      {#if chosen}
        <h4>Indstillinger for «{chosen.label}»</h4>
        <label class="field">Navn
          <input bind:value={name} maxlength="60" />
        </label>
        <label class="opt"><input type="checkbox" bind:checked={keepId} /> Behold delens id{info.id ? ` (${info.id})` : ''} — så bindinger på selve delen følger med</label>
        {#if slot}<label class="opt"><input type="checkbox" bind:checked={useText} /> Overtag den tegnede tekst ({info.texts[0]}) og fjern den gamle</label>{/if}
        {#if axial}<label class="opt"><input type="checkbox" bind:checked={followAxis} /> Drej symbolet efter den tegnede ventils akse ({Math.round(info.axisAngle ?? 0) % 180 === 0 ? 'vandret' : Math.round(info.axisAngle ?? 0) === 90 ? 'lodret' : `${Math.round(info.axisAngle ?? 0)}°`})</label>{/if}
        {#if directional}<label class="opt"><input type="checkbox" bind:checked={followDirection} /> Drej symbolet, så trekanten peger samme vej som den tegnede ({Math.round(info.apexAngle ?? 0)}°)</label>{/if}
        <label class="opt"><input type="checkbox" bind:checked={mirror} /> Spejlvend vandret (symbolets bogstaver spejles ikke) — fx når A og AB sidder omvendt i den tegnede ventil</label>
        <label class="opt"><input type="checkbox" bind:checked={stretch} /> Stræk symbolet til at fylde delens boks (ellers beholdes proportionerne)</label>
        {#if info.similarAny > 0}
          <fieldset class="similar">
            <legend class="small">Andre dele af samme slags</legend>
            <label class="opt"><input type="radio" name="similar" value="none" bind:group={similar} /> Kun denne del</label>
            {#if info.similar > 0}
              <label class="opt"><input type="radio" name="similar" value="same" bind:group={similar} /> <span>Også de <strong>{info.similar}</strong> lignende (samme opbygning og størrelse)</span></label>
            {/if}
            {#if info.similarAny > info.similar}
              <label class="opt"><input type="radio" name="similar" value="any" bind:group={similar} /> <span>Alle <strong>{info.similarAny}</strong> af samme slags, uanset størrelse (fx etiketter med forskellig tekstlængde)</span></label>
            {/if}
          </fieldset>
        {/if}
        {#if skipped > 0}
          <p class="small warn">ℹ {skipped} af de lignende dele har bindinger og <strong>springes over</strong> (så ingen binding går tabt) — erstat dem enkeltvis, hvis de også skal erstattes.</p>
        {/if}
        {#if lost > 0}
          <p class="small warn">⚠ {lost} binding{lost === 1 ? '' : 'er'} sidder på underelementer eller tekster i de dele der erstattes og følger <strong>ikke</strong> med — sæt dem op igen i guiden bagefter.</p>
        {/if}
        <p class="small muted">Symbolet får samme midte, størrelse og drejning som delen. Det er ét fortryd-trin (Ctrl+Z), og tegningen gemmes først, når du trykker <em>Gem kladde</em>.</p>
      {/if}
    </div>

    <footer class="row">
      <span class="spacer"></span>
      <button onclick={onclose}>Annullér</button>
      <button class="primary" onclick={go} disabled={!chosen}>Erstat</button>
    </footer>
  </div>
</div>

<style>
  .backdrop { position: fixed; inset: 0; background: rgba(0, 0, 0, .35); display: flex; align-items: flex-start; justify-content: center; padding: 4vh 16px 0; z-index: 38; }
  .dlg { width: 100%; max-width: 820px; max-height: 92vh; display: flex; flex-direction: column; box-shadow: 0 8px 30px rgba(0, 0, 0, .25); }
  .head { align-items: baseline; gap: .8rem; }
  .head h2 { margin: 0; }
  .close { margin-left: auto; }
  .body { overflow-y: auto; padding: .2rem 0 .4rem; }
  h4 { margin: .8rem 0 .3rem; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: .45rem; }
  .sym { display: flex; flex-direction: column; align-items: center; gap: .2rem; padding: .4rem; text-align: center; font-size: .8rem; line-height: 1.15; }
  .sym svg { width: 64px; height: 56px; }
  .sym.sel { outline: 2px solid var(--accent); background: var(--panel-2); }
  .why { font-size: .7rem; }
  .similar { border: 1px solid var(--line); border-radius: var(--radius); margin: .5rem 0; padding: .2rem .6rem .4rem; }
  .opt { display: flex; gap: .4rem; align-items: baseline; margin: .25rem 0; }
  .warn { color: #8a4b00; background: #fff4e0; border: 1px solid #f0c27a; border-radius: var(--radius); padding: .35rem .6rem; }
  footer { margin-top: .6rem; padding-top: .6rem; border-top: 1px solid var(--line); }
  .spacer { flex: 1; }
</style>
