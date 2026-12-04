<script lang="ts">
  // Trin 4: graf over tagenes historik (v0.91.0).
  import { num, yLimit } from './guideLogic';
  import type { GuideSession } from './guideSession.svelte';
  import TagSelect from '../TagSelect.svelte';
  import { CHART_RANGES, FONT_SCALES, LEGEND_PLACES, MAX_CHART_TAGS, defaultChart, legendOf } from '../chartGraphic';
  import type { SymbolInfo } from '../symbolConfig';
  import { AVERAGE_CHOICES } from '../trendData';

  let { g }: { g: GuideSession } = $props();
  const symbol = $derived(g.symbol as SymbolInfo);   // trinene vises først, når symbolet er hentet
</script>

{#if g.cfg.chart}
  {@const ch = g.cfg.chart}
  <h4>Graf</h4>
  <p class="small muted">Historikken for 1–{MAX_CHART_TAGS} tags vises i symbolets ramme på Overview — som kurve eller søjler — og opdateres løbende. Tagsene skal gemme historik (slå det til i trin 6).</p>
  <div class="row wrap">
    {#each Array.from({ length: Math.min(MAX_CHART_TAGS, ch.tags.length + 1) }, (_, k) => k) as i (i)}
      <span class="opt small"><label class="opt small">Tag {i + 1} <TagSelect value={ch.tags[i] ?? ''} tags={g.p.tags} placeholder={i === 0 ? '— vælg tag —' : '— ingen —'} onchange={(v) => g.e.setChartTag(i, v)} /></label>
        {#if ch.tags[i]}<button class="small" onclick={() => g.e.setChartTag(i, '')} aria-label="Fjern {ch.tags[i]} fra grafen" title="Fjern tagget fra grafen">✕</button>{/if}</span>
    {/each}
  </div>
  <div class="row wrap">
    <label class="opt small">Periode <select bind:value={ch.range_s}>{#each CHART_RANGES as r (r.s)}<option value={r.s}>{r.label}</option>{/each}</select></label>
    <label class="opt small"><input type="radio" bind:group={ch.style} value="line" /> Kurve</label>
    <label class="opt small"><input type="radio" bind:group={ch.style} value="bar" /> Søjler</label>
    {#if ch.style === 'bar'}{@render numInput(ch, 'bars', 'Antal søjler (4–60)')}{/if}
    <label class="opt small">Y-akse fra <input class="n" value={ch.y_min ?? ''} placeholder="auto" onchange={(e) => (ch.y_min = yLimit(e.currentTarget.value))} /></label>
    <label class="opt small">til <input class="n" value={ch.y_max ?? ''} placeholder="auto" onchange={(e) => (ch.y_max = yLimit(e.currentTarget.value))} /></label>
    <label class="opt small">Titel <input class="lbl" bind:value={ch.title} maxlength="60" placeholder="tagenes navne" /></label>
  </div>
  {#if ch.style === 'line'}
    <div class="row wrap">
      <label class="opt small" title="Glidende middelværdi over de seneste timer — en rolig kurve for langsomme forløb. Kun visning; gemte data er uændrede">Middelkurve
        <select value={String(ch.avg_h ?? 0)} onchange={(e) => (ch.avg_h = Number(e.currentTarget.value))}>
          {#each AVERAGE_CHOICES as c (c.hours)}<option value={String(c.hours)}>{c.hours ? `over ${c.label}` : 'ingen'}</option>{/each}
          {#if (ch.avg_h ?? 0) > 0 && !AVERAGE_CHOICES.some((c) => c.hours === ch.avg_h)}<option value={String(ch.avg_h)}>over {ch.avg_h} timer</option>{/if}
        </select></label>
      {#if (ch.avg_h ?? 0) > 0}
        <label class="opt small"><input type="radio" value="both" checked={(ch.avg_mode ?? 'both') === 'both'} onchange={() => (ch.avg_mode = 'both')} /> Begge (middel stiplet)</label>
        <label class="opt small"><input type="radio" value="avg" checked={ch.avg_mode === 'avg'} onchange={() => (ch.avg_mode = 'avg')} /> Kun middel</label>
      {/if}
    </div>
  {/if}
  {@const lg = legendOf(ch)}
  <div class="row wrap">
    <span class="small muted">Tekst med tagene:</span>
    <label class="opt small">Placering <select value={lg.place} onchange={(e) => (ch.legend = e.currentTarget.value as 'top' | 'bottom' | 'none')}>{#each LEGEND_PLACES as pl (pl.id)}<option value={pl.id}>{pl.label}</option>{/each}</select></label>
    {#if lg.place !== 'none'}
      <label class="opt small">Størrelse <select value={String(lg.scale)} onchange={(e) => (ch.font_scale = Number(e.currentTarget.value))}>{#each FONT_SCALES as f (f.v)}<option value={String(f.v)}>{f.label}</option>{/each}</select></label>
      <label class="opt small"><input type="checkbox" checked={lg.bold} onchange={(e) => (ch.bold = e.currentTarget.checked)} /> Fed</label>
      <label class="opt small"><input type="checkbox" checked={lg.values} onchange={(e) => (ch.values = e.currentTarget.checked)} /> Vis seneste værdi</label>
    {/if}
  </div>
{:else if symbol?.type === 'trendgraf'}
  <p class="small"><button class="small" onclick={() => (g.cfg.chart = defaultChart())}>+ Graf</button> <span class="muted">Symbolet kan vise en graf over tagenes historik.</span></p>
{/if}

{#snippet numInput(obj: Record<string, any>, key: string | number, label: string)}
  <label class="opt small">{label} <input class="n" value={obj[key] ?? ''} onchange={(e) => (obj[key] = num(e.currentTarget.value, obj[key] ?? 0))} /></label>
{/snippet}

<style>
  :global(.body.body) h4 { margin: .8rem 0 .3rem; }
  .opt { display: inline-flex; align-items: center; gap: .3rem; }
  .wrap { flex-wrap: wrap; gap: .35rem .6rem; align-items: center; }
  .n { width: 5.5em; }
  .lbl { width: 7em; }
</style>
