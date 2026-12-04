<script lang="ts">
  // Symbol-guiden (symbolstandarden, fase 6): 6 trin til én konfiguration pr. symbol.
  // Valideringen er serverens (POST …/preview, kaldt løbende) — guiden viser fejl pr. trin og skriveplanen.
  // Reference for opførsel: docs/prototyper/symbolguide.html · teknik: docs/SYMBOLSTANDARD_IMPLEMENTERING.md afsnit 8.
  // QA-6: tilstanden ligger i guide/guideSession.svelte.ts (og guideEdit), hvert trin er en komponent i guide/.
  import { trapFocus } from './focusTrap';
  import SymbolCopy from './SymbolCopy.svelte';
  import { KIND_TXT, groupColor } from './symbolGroups';
  import { STEPS } from './symbolConfig';
  import Step1Symbol from './guide/Step1Symbol.svelte';
  import Step2Signals from './guide/Step2Signals.svelte';
  import Step3Positions from './guide/Step3Positions.svelte';
  import Step4Look from './guide/Step4Look.svelte';
  import Step5Control from './guide/Step5Control.svelte';
  import Step6Test from './guide/Step6Test.svelte';
  import { GuideSession, type GuideProps } from './guide/guideSession.svelte';

  let { drawingId, element, name, tags, group = [], selectorRedraw, linked = null, onclose, onsaved, onremoved }: {
    drawingId: string; element: string; name: string; tags: GuideProps['tags'];
    /** Er symbolet bundet til tegningens forbindelser (v6.3.0, til påmindelsen under Flow)? null = ukendt */
    linked?: boolean | null;
    /** "Opsæt de valgte samlet": de ANDRE valgte symboler — de får opsætningen, når der gemmes. */
    group?: { id: string; name: string }[];
    /** Omskifter, hvor tegningen viser andre positioner end opsætningen: 'auto' = siden tegner den om ved Gem (Tegn);
     *  'tegn' = siden åbner Tegn og tegner den om dér (Bindinger). Uden værdi: kun en henvisning til Tegn. */
    selectorRedraw?: 'auto' | 'tegn';
    onclose: () => void;
    /** `redraw`: brugeren trykkede "Gem og tegn omskifteren om" */
    onsaved: (opts?: { redraw?: boolean }) => void;
    /** Opsætningen er fjernet fra alle de valgte ("Opsæt de valgte samlet"); antal fjernede */
    onremoved?: (removed: number, skipped: number) => void;
  } = $props();

  // props gives videre som getters, så tilstanden altid ser de nyeste værdier
  const g = new GuideSession({
    get drawingId() { return drawingId; }, get element() { return element; }, get name() { return name; }, get tags() { return tags; },
    get group() { return group; }, get linked() { return linked; }, get selectorRedraw() { return selectorRedraw; },
    get onclose() { return onclose; }, get onsaved() { return onsaved; }, get onremoved() { return onremoved; },
  });
  g.install();
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="backdrop" onclick={() => !g.saving && !g.copyOpen && g.close()}>
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="panel guide" role="dialog" aria-modal="true" use:trapFocus aria-label="Opsæt symbol {g.p.name}" tabindex="-1" onclick={(e) => e.stopPropagation()}
    style="transform: translate({g.dx}px, {g.dy}px)">
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <header class="row head" title="Træk i overskriften for at flytte dialogen" onpointerdown={g.dragStart} onpointermove={g.dragMove} onpointerup={g.dragEnd} onpointercancel={g.dragEnd}>
      {#if g.p.group.length}
        <h2>Opsæt {g.p.group.length + 1} symboler samlet</h2>
        <span class="muted small">redigerer {g.p.name}{g.exists ? ' (konfigureret)' : ''}</span>
      {:else}
        <h2>Opsæt symbol: {g.p.name}</h2>
        <span class="muted small">{g.p.element}{g.symbol?.type ? ` · ${g.symbol.type}` : ''}{g.exists ? ' · konfigureret' : ''}</span>
      {/if}
      <button class="close" onclick={g.close} disabled={g.saving} aria-label="Luk">✕</button>
    </header>
    {#if g.memberOf}
      <p class="small members-note">
        {#if g.memberOf.length}
          Medlem af {g.memberOf.length === 1 ? 'gruppen' : 'grupperne'}:
          {#each g.memberOf as grp (grp.id)}<span class="gchip" style:--c={groupColor(grp.id)} title={KIND_TXT[grp.kind]}>{grp.name}</span>{/each}
          <span class="muted">— deres animationer vises under Visning (trin 4)</span>
        {:else}<span class="muted">Ikke medlem af nogen gruppe.</span>{/if}
      </p>
    {/if}

    {#if g.p.group.length}
      <p class="small group-note">Du redigerer <strong>{g.p.name}</strong>. Når du gemmer, får også {g.p.group.length <= 4 ? g.p.group.map((g) => g.name).join(', ') : `${g.p.group.slice(0, 3).map((g) => g.name).join(', ')} og ${g.p.group.length - 3} andre`} opsætningen (dele oversættes efter navn; nøglelåsen kopieres ikke).</p>
    {/if}
    {#if g.groupInfo || g.groupProblems.length}
      <div class="small group-res">
        {#if g.groupInfo}<p>{g.groupInfo}</p>{/if}
        {#if g.groupProblems.length}<div class="error" role="alert"><strong>Ikke alt kunne overføres</strong> — de øvrige har fået opsætningen:<ul>{#each g.groupProblems as m}<li>{m}</li>{/each}</ul></div>{/if}
      </div>
    {/if}
    {#if g.loading}
      <p class="muted">Henter…</p>
    {:else if !g.symbol}
      <p class="error" role="alert">{g.loadError}</p>
    {:else}
      <nav class="steps" aria-label="Trin">
        {#each STEPS as s, k}
          {@const disabled = !g.isPos && k === 2}
          <button class:active={g.step === k} {disabled} onclick={() => (g.step = k)}>
            {k + 1}. {k === 2 && g.typeStates.length ? 'Tilstande' : s}{#if g.stepErrors(k).length}<span class="dot" title="{g.stepErrors(k).length} fejl"></span>{/if}
          </button>
        {/each}
      </nav>

      <div class="body">
        {#if g.step === 0}
          <Step1Symbol {g} />
        {:else if g.step === 1}
          <Step2Signals {g} />
        {:else if g.step === 2 && g.isPos}
          <Step3Positions {g} />
        {:else if g.step === 3}
          <Step4Look {g} />
        {:else if g.step === 4}
          <Step5Control {g} />
        {:else if g.step === 5}
          <Step6Test {g} />
        {/if}

        {#if g.stepErrors(g.step).length}
          <ul class="errors small">{#each g.stepErrors(g.step) as m}<li>{m}</li>{/each}</ul>
        {/if}
        {#if g.step === 5}
          {#each [1, 2, 3, 4] as k}
            {#if g.stepErrors(k).length}<p class="small error">Trin {k + 1} ({STEPS[k]}): {g.stepErrors(k).join(' ')}</p>{/if}
          {/each}
          {#if g.preview?.warnings.length}<ul class="warnings small">{#each g.preview.warnings as w}<li>{w}</li>{/each}</ul>{/if}
        {/if}
        {#if g.previewError}<p class="small error">Kontrol fejlede: {g.previewError}</p>{/if}
        {#if g.error}<p class="error" role="alert">{g.error}</p>{/if}
      </div>

      <footer class="row">
        {#if g.p.group.length}
          <button class="danger" onclick={g.removeAll} disabled={g.saving}
            title="Fjern opsætningen fra alle de valgte symboler på én gang">Fjern konfiguration fra alle ({g.p.group.length + 1})</button>
        {/if}
        {#if !g.p.group.length}
          {#if g.exists}<button class="danger" onclick={g.remove} disabled={g.saving}>Fjern konfiguration</button>{/if}
          <button onclick={g.openCopy} disabled={!g.canSave}
            title={g.canSave ? 'Gem opsætningen og kopiér den til andre symboler på tegningen' : 'Ret fejlene først — opsætningen gemmes, før den kopieres'}>Gem og anvend på flere …</button>
        {/if}
        <span class="spacer"></span>
        <span class="small muted">{g.checking ? 'Kontrollerer…' : g.preview ? (g.preview.errors || g.needPin ? `${g.preview.errors + (g.needPin ? 1 : 0)} fejl` : 'Ingen fejl') : 'Kontrollerer…'}</span>
        <button onclick={() => (g.step = Math.max(0, g.step - 1 - (!g.isPos && g.step === 3 ? 1 : 0)))} disabled={g.step === 0}>Tilbage</button>
        {#if g.step < 5}
          <button onclick={() => (g.step = Math.min(5, g.step + 1 + (!g.isPos && g.step === 1 ? 1 : 0)))}>Næste</button>
        {/if}
        <!-- Gem på alle trin (v0.69.0): serveren kontrollerer løbende, så der kan gemmes, så snart der ikke er fejl -->
        <button class="primary" onclick={() => g.save()} disabled={!g.canSave}
          title={g.canSave ? '' : 'Ret fejlene først (se trinene markeret med rødt)'}>{g.saving ? 'Gemmer…' : g.p.group.length ? `Gem i alle ${g.p.group.length + 1}` : 'Gem'}</button>
      </footer>
    {/if}
  </div>
</div>

{#if g.copyOpen}
  <SymbolCopy drawingId={g.p.drawingId} element={g.p.element} name={g.p.name} type={g.symbol?.type ?? ''} onclose={() => (g.copyOpen = false)} />
{/if}

<style>
  .members-note { margin: .2rem 0 .4rem; }
  .gchip { display: inline-block; margin: 0 .25rem; padding: 0 .5rem; border: 1px solid var(--c); border-left-width: 5px; border-radius: var(--radius); background: color-mix(in srgb, var(--c) 10%, transparent); }
  .group-note { margin: .2rem 0 .4rem; padding: .35rem .6rem; background: var(--panel-2); border: 1px solid var(--line); border-radius: var(--radius); }
  .group-res { margin: 0 0 .4rem; }
  .group-res ul { margin: .2rem 0 0; padding-left: 1.2rem; }
  .backdrop { position: fixed; inset: 0; background: rgba(0, 0, 0, .35); display: flex; align-items: flex-start; justify-content: center; padding: 4vh 16px 0; z-index: 38; }
  .guide { width: 100%; max-width: 780px; max-height: 92vh; display: flex; flex-direction: column; box-shadow: 0 8px 30px rgba(0, 0, 0, .25); }
  .head { align-items: baseline; gap: .6rem; cursor: move; touch-action: none; user-select: none; }
  .head h2 { margin: 0; font-size: 1.15rem; }
  .close { margin-left: auto; }
  .steps { display: flex; flex-wrap: wrap; gap: .25rem; margin: .6rem 0; border-bottom: 1px solid var(--line); padding-bottom: .4rem; }
  .steps button { position: relative; }
  .steps button.active { background: var(--accent-bg); color: #fff; border-color: var(--accent); }
  .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--alarm); margin-left: .35rem; vertical-align: middle; }
  .body { overflow: auto; flex: 1; min-height: 240px; min-width: 0; padding-right: .3rem; }
  footer { gap: .5rem; align-items: center; border-top: 1px solid var(--line); padding-top: .5rem; margin-top: .5rem; }
  .spacer { flex: 1; }
  .errors { color: var(--alarm); margin: .5rem 0; }
  .warnings { color: var(--warn); }
  .danger { color: var(--alarm); }
  .error { color: var(--alarm); }
</style>
