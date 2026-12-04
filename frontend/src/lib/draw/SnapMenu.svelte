<script lang="ts">
  // Menuen Fang i Tegn: fang til gitter, objekter, rør og hjælpelinjer (uddraget af DrawEditor, QA-6).
  import type { GuideOpts } from './editorPrefs';

  let { guides = $bindable() }: { guides: GuideOpts } = $props();
</script>

<label class="opt"><input type="checkbox" bind:checked={guides.snapGrid} /> Fang til gitter</label>
<label class="opt" title="Når du slipper et objekt, lægges det kant mod kant eller midte mod midte med nærmeste objekt, hvis det er tæt på"><input type="checkbox" bind:checked={guides.snapObjects} /> Fang til objekter</label>
<label class="opt" title="Når du flytter et symbol med rør, fanges det, så røret står snorlige ud af det (blå stiplet linje under trækket)"><input type="checkbox" bind:checked={guides.snapPipes} /> Fang rør lige</label>
<label class="opt" title="Symboler, rør og rør-stykker fanges til hjælpelinjerne"><input type="checkbox" bind:checked={guides.snapGuides} /> Fang til hjælpelinjer</label>
<hr class="mrule" />
<label class="opt" title="Træk i et hjørne: bredde og højde ændres i samme forhold. Hold Shift nede for at skalere frit"><input type="checkbox" bind:checked={guides.keepRatio} /> Skalér symmetrisk</label>
