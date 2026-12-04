<script lang="ts">
  // Trin 6: live-værdier, logik, alarmer, historik og skriveplan.
  import { fmt, triText, writeText } from './guideLogic';
  import type { GuideSession } from './guideSession.svelte';
  import TagAlarm from '../TagAlarm.svelte';
  import { describeBlock } from '../symbolConfig';

  let { g }: { g: GuideSession } = $props();
</script>

{#if g.cfg.signals.some((s) => s.tag || s.fb)}
  <h4>Live</h4>
  <table class="grid">
    <thead><tr><th>Signal</th><th>Kommando</th><th>Tilbagemelding</th></tr></thead>
    <tbody>
      {#each g.cfg.signals.filter((s) => s.tag || s.fb) as s}
        <tr><td>{s.id}</td><td>{#if s.tag}{s.tag}: <strong>{fmt(g.valueOf(s.tag))}</strong>{:else}<span class="muted">—</span>{/if}</td><td>{s.fb ? `${s.fb}: ` : '—'}{#if s.fb}<strong>{fmt(g.valueOf(s.fb))}</strong>{/if}</td></tr>
      {/each}
    </tbody>
  </table>
  {#if g.isPos}<p class="small">PLC'ens position lige nu: <strong>{g.found !== null ? g.cfg.positions[g.found].label : 'ingen entydig position'}</strong></p>{/if}
  {#if g.fbMismatch.length}<ul class="warnings small">{#each g.fbMismatch as w}<li>{w}</li>{/each}</ul>{/if}
{/if}
{#if g.cfg.logic.length}
  <h4>Logik (live)</h4>
  <table class="grid">
    <tbody>
      {#each g.cfg.logic as b}<tr><td><strong>{b.id}</strong> {b.name}</td><td class="small">{describeBlock(b)}</td><td><strong>{triText(g.logicNow[b.id])}</strong></td></tr>{/each}
    </tbody>
  </table>
{/if}
{#if g.symbolTags.length}
  <h4>Alarmer på symbolets tags</h4>
  {#if g.alarmLoadError}<p class="small error">Kunne ikke hente tagenes alarmer: {g.alarmLoadError}</p>{/if}
  <table class="grid">
    <thead><tr><th>Tag</th><th>Alarm</th><th>Lige nu</th><th></th></tr></thead>
    <tbody>
      {#each g.symbolTags.filter((t) => g.alarmRows[t]) as t (t)}
        <TagAlarm name={t} row={g.alarmRows[t]} kind={g.tagKindOf(t) === 'bool' ? 'bool' : 'num'}
          active={g.liveVals[`alarm:${t}:active`]?.value} unack={g.liveVals[`alarm:${t}:unack`]?.value}
          onsaved={(r) => { g.alarmRows = { ...g.alarmRows, [t]: r }; g.recheck++; }} />
      {/each}
    </tbody>
  </table>
{/if}
{#if g.symbolTags.length}
  <h4>Historik (Trends)</h4>
  <table class="grid">
    <thead><tr><th>Tag</th><th>Gem historik</th></tr></thead>
    <tbody>
      {#each g.symbolTags.filter((t) => g.alarmRows[t]) as t (t)}
        <tr>
          <td><strong>{t}</strong>{#if g.alarmRows[t].description}<span class="small muted desc">{g.alarmRows[t].description}</span>{/if}</td>
          <td><label class="small"><input type="checkbox" checked={!!g.alarmRows[t].trend} disabled={!!g.trendBusy}
            onchange={(e) => g.setTrend([t], e.currentTarget.checked)} />
            {g.alarmRows[t].trend ? `ja — højst hvert ${g.alarmRows[t].trend_interval_s ?? 10}. sekund` : 'nej'}</label></td>
        </tr>
      {/each}
    </tbody>
  </table>
  <div class="row">
    {#if g.noTrend.length}<button class="small" onclick={() => g.setTrend(g.noTrend, true)} disabled={!!g.trendBusy}>{g.trendBusy ? 'Slår til …' : 'Gem historik for alle'}</button>{/if}
    <a class="small" href={`#trends/${g.p.drawingId}/${g.p.element}`} target="_blank" rel="noopener">Vis symbolet i Trends ↗</a>
  </div>
  {#if g.trendError}<p class="small error">{g.trendError}</p>{/if}
  <p class="small muted">Gælder tagget overalt (samme som under <strong>Tags</strong>). Kurverne fyldes op fra nu af; i <strong>Trends</strong> vælger du symbolet, så vises alle dets kurver. Intervallet ændres under Tags.</p>
{/if}
{#if g.preview?.plans.length}
  <h4>Skriveplan pr. position (fra den aktuelle tilstand)</h4>
  <table class="grid">
    <tbody>
      {#each g.preview.plans as pl}<tr><td><strong>{pl.label}</strong></td><td class="small">{pl.writes.map(writeText).join(' → ') || 'intet at skrive'}</td></tr>{/each}
    </tbody>
  </table>
{/if}

<style>
  :global(.body.body) h4 { margin: .8rem 0 .3rem; }
  .grid { border-collapse: collapse; margin: .3rem 0; }
  .grid th, .grid td { border: 1px solid var(--line); padding: .2rem .35rem; text-align: left; }
  .grid :global(select) { width: auto; max-width: 24em; } /* :global — TagSelect er en underkomponent */
  .desc { margin-left: .4rem; }
  .warnings { color: var(--warn); }
  .error { color: var(--alarm); }
</style>
