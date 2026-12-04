<script lang="ts">
  // Tegningens størrelse (v0.92.0): fast valg, bredde/højde eller tilpas til indholdet. Åbnes fra menuen Tegning (uddraget af DrawEditor, QA-6).
  import { parseSize, presetFor, SIZE_PRESETS, sizeText } from '../drawingSize';
  import type { DrawSession } from './session.svelte';

  let { s }: { s: DrawSession } = $props();
  let sizeOpen = $state(false);
  let sizeForm = $state({ w: '', h: '', margin: '20' });
  let sizeError = $state('');

  /** Åbn (eller luk) panelet med tegningens nuværende størrelse. */
  export function toggle(): void {
    s.readSize();
    sizeForm = { w: String(s.size.w), h: String(s.size.h), margin: sizeForm.margin };
    sizeError = '';
    sizeOpen = !sizeOpen;
  }

  function applySize(fit: boolean): void {
    if (!s.ed) return;
    sizeError = '';
    let w = 0, h = 0;
    if (!fit) {
      const r = parseSize(sizeForm.w, sizeForm.h);
      if ('error' in r) { sizeError = r.error; return; }
      ({ w, h } = r);
    }
    const margin = Math.max(0, Math.min(500, Math.round(Number(sizeForm.margin.replace(',', '.')) || 0)));
    const res = s.ed.setSize(w, h, fit, margin);
    if (res.error) { sizeError = res.error; return; }
    s.readSize();
    sizeForm = { ...sizeForm, w: String(s.size.w), h: String(s.size.h) };
    s.track.mark();
    s.info = `Tegningen er nu ${sizeText(s.size.w, s.size.h)}${fit ? ` (tilpasset indholdet med ${margin} i margen)` : ''}. Ctrl+Z fortryder; tryk Gem kladde eller Gem og udgiv for at gemme.`;
  }
</script>

{#if sizeOpen}
  <div class="panel size-panel" role="group" aria-label="Tegningens størrelse">
    <div class="row"><strong>Tegningens størrelse</strong><button class="small close" onclick={() => (sizeOpen = false)} aria-label="Luk">✕</button></div>
    <div class="row wrap">
      <label class="opt">Fast valg
        <select value={presetFor(Number(sizeForm.w), Number(sizeForm.h))?.label ?? ''} onchange={(e) => { const p = SIZE_PRESETS.find((x) => x.label === e.currentTarget.value); if (p) sizeForm = { ...sizeForm, w: String(p.w), h: String(p.h) }; }}>
          <option value="">— egen størrelse —</option>
          {#each SIZE_PRESETS as p (p.label)}<option value={p.label}>{p.label}</option>{/each}
        </select>
      </label>
      <label class="opt">Bredde <input class="num" bind:value={sizeForm.w} inputmode="numeric" /></label>
      <label class="opt">Højde <input class="num" bind:value={sizeForm.h} inputmode="numeric" /></label>
      <button class="primary" onclick={() => applySize(false)}>Brug størrelsen</button>
    </div>
    <div class="row wrap">
      <button onclick={() => applySize(true)}>Tilpas til indholdet</button>
      <label class="opt small">med margen <input class="num" bind:value={sizeForm.margin} inputmode="numeric" /></label>
      <span class="small muted">Flytter tegningen op i hjørnet og gør den præcis stor nok. Overview skalerer altid tegningen til skærmen.</span>
    </div>
    {#if sizeError}<p class="small error">{sizeError}</p>{/if}
  </div>
{/if}

<style>
  .size-panel .close { margin-left: auto; }
  .size-panel { margin: .25rem 0 .5rem; display: grid; gap: .4rem; }
  .size-panel .num { width: 5.5rem; }
</style>
