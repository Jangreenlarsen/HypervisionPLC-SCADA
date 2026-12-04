<script lang="ts">
  // Menuen Vis i Tegn: gitter, hjælpelinjer og navne oven på tegningen (v6.2.0; uddraget af DrawEditor, QA-6).
  import { GUIDE_STEPS, type GuideOpts, type NameOpts } from './editorPrefs';
  import type { DrawSession } from './session.svelte';

  let { s, guides = $bindable(), showNames = $bindable(), guideEvery = $bindable(), tagMapError }: {
    s: DrawSession; guides: GuideOpts; showNames: NameOpts; guideEvery: number; tagMapError: string;
  } = $props();
</script>

<span class="mhead">Gitter</span>
<div class="mrow">
  <label class="opt"><input type="checkbox" bind:checked={guides.grid} /> Vis gitter</label>
  <label class="opt">afstand
    <select bind:value={guides.step} aria-label="Gitterafstand">{#each GUIDE_STEPS as s}<option value={s}>{s}</option>{/each}</select>
  </label>
</div>
<span class="mhead">Hjælpelinjer</span>
<div class="mrow">
  <label class="opt" title="Hjælpelinjerne gemmes i tegningen, men vises kun her i Tegn — aldrig i Overview"><input type="checkbox" bind:checked={guides.showGuides} /> Vis hjælpelinjer</label>
</div>
{#if guides.showGuides}
  <div class="mrow">
    <label class="opt" title="Faste hjælpelinjer med denne afstand over hele tegningen (gemmes i tegningen)">Inddeling
      <select value={guideEvery} onchange={(e) => { s.ed?.setGuideEvery(Number(e.currentTarget.value)); guideEvery = s.ed?.getGuides().every ?? 0; }} disabled={!s.ready} aria-label="Fast inddeling">
        {#each [0, 50, 100, 200, 250] as n}<option value={n}>{n ? n : 'Fra'}</option>{/each}
      </select>
    </label>
    <button class="small" onclick={() => s.ed?.addGuide('v')} disabled={!s.ready} title="Ny lodret hjælpelinje midt i det, du ser — træk den på plads">+ Lodret</button>
    <button class="small" onclick={() => s.ed?.addGuide('h')} disabled={!s.ready} title="Ny vandret hjælpelinje midt i det, du ser — træk den på plads">+ Vandret</button>
  </div>
{/if}
<span class="mhead">Navne i tegningen</span>
<div class="mrow" title="Viser navnene oven på tegningen (kun her i Tegn — aldrig i Overview, og de gemmes ikke i tegningen)">
  <label class="opt"><input type="checkbox" bind:checked={showNames.symbols} /> symboler</label>
  <label class="opt"><input type="checkbox" bind:checked={showNames.pipes} /> forbindelser</label>
  <label class="opt" title="Viser de PLC-tags, hvert symbol bruger (symbolets opsætning og elementets bindinger), under symbolet"><input type="checkbox" bind:checked={showNames.tags} /> tags</label>
</div>
{#if showNames.tags && tagMapError}<div class="small error">{tagMapError}</div>{/if}
