<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import BackToDrawing from '../lib/BackToDrawing.svelte';
  import { get } from '../lib/api';
  import { createLatestOnly } from '../lib/latestOnly';
  import {
    accuracyText, APPROX_MARK, bucketCoverage, csvFilename, fmtCount, fmtCoverage, fmtDuration, fmtHours, fmtValue, keepValid, KINDS, PERIODS,
    printTitle, rangeError, reportQuery, tagsFor, toggleTag, type ReportKind, type ReportPeriod, type ReportTag,
  } from '../lib/reportData';

  interface RunBucket { on_s: number | null; starts: number | null; longest_s: number | null; shortest_s: number | null; known_s: number; approx: boolean }
  interface OpBucket { min: number; max: number; avg: number; known_s: number; approx: boolean }
  interface TagReport {
    description: string; unit: string; decimals: number | null; source: string[]; precision_s: number;
    buckets: (RunBucket | OpBucket | null)[];
    totals: { on_s?: number | null; starts?: number | null; longest_s?: number | null; shortest_s?: number | null; coverage?: number | null;
      min?: number | null; max?: number | null; avg?: number | null };
    alarms?: number[]; alarm_total?: number;
  }
  interface Report {
    kind: ReportKind; period: ReportPeriod; start: number; end: number; now: number;
    buckets: { start: number; end: number; label: string; current: boolean }[];
    tags: Record<string, TagReport>; skipped: { name: string; reason: string }[]; alarm_truncated: boolean;
  }

  let tags = $state<ReportTag[]>([]);
  let maxTags = $state(20);
  let kind = $state<ReportKind>('runtime');
  let period = $state<ReportPeriod>('day');
  let from = $state('');
  let to = $state('');
  let filter = $state('');
  let selected = $state<string[]>([]);
  let rep = $state<Report | null>(null);
  let shownQuery = $state('');       // forespørgslen, tabellerne viser (CSV bruger den samme)
  let error = $state('');
  let loading = $state(false);
  let printedAt = $state(new Date());
  const latest = createLatestOnly();

  const SEL_KEY = 'reports.selection';
  const list = $derived(tagsFor(kind, tags, filter));
  const inputError = $derived(rangeError(from, to));
  const stale = $derived(!!rep && shownQuery !== `${kind}?${reportQuery(selected, period, from, to)}`);
  const label = (n: string) => tags.find((t) => t.name === n)?.description || n;

  function saveSelection(): void {
    try { localStorage.setItem(SEL_KEY, JSON.stringify({ kind, selected })); } catch { /* huskes bare ikke */ }
  }

  function setKind(k: ReportKind): void {
    if (k === kind) return;
    kind = k;
    selected = keepValid(selected, kind, tags);
    rep = null;
    error = '';
    saveSelection();
  }

  function toggle(name: string): void {
    selected = toggleTag(selected, name, maxTags);
    saveSelection();
  }

  async function run(): Promise<void> {
    if (!selected.length || inputError) return;
    const token = latest.next();
    const q = reportQuery(selected, period, from, to);
    const k = kind;
    error = '';
    loading = true;
    try {
      const r = await get<Report>(`/api/reports/${k}?${q}`);
      if (!latest.isLatest(token)) return;
      rep = r;
      shownQuery = `${k}?${q}`;
      printedAt = new Date();
    } catch (e) {
      if (!latest.isLatest(token)) return;
      error = (e as Error).message;
    } finally {
      if (latest.isLatest(token)) loading = false;
    }
  }

  /** CSV hentes med fetch, så en fejl (fx loft eller 429) vises med serverens tekst i stedet for at blive gemt som en fil. */
  async function downloadCsv(): Promise<void> {
    if (!shownQuery) return;
    error = '';
    try {
      const text = await get<string>(`/api/reports/${shownQuery.replace('?', '/export?')}`);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob(['\uFEFF', text], { type: 'text/csv;charset=utf-8' }));   // BOM, så dansk Excel læser æøå
      a.download = csvFilename(kind, period, new Date());
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) {
      error = (e as Error).message;
    }
  }

  function print(): void {
    printedAt = new Date();
    window.print();
  }

  onMount(async () => {
    document.body.classList.add('reports-page');
    try {
      const r = await get<{ tags: ReportTag[]; limits: { max_tags: number } }>('/api/reports/tags');
      tags = r.tags;
      maxTags = r.limits.max_tags;
      try {
        const saved = JSON.parse(localStorage.getItem(SEL_KEY) ?? 'null');
        if (saved && (saved.kind === 'runtime' || saved.kind === 'operation') && Array.isArray(saved.selected)) {
          kind = saved.kind;
          selected = keepValid(saved.selected.filter((n: unknown) => typeof n === 'string').slice(0, maxTags), kind, tags);
        }
      } catch { /* ingen gemt valg */ }
    } catch (e) {
      error = (e as Error).message;
    }
  });
  onDestroy(() => document.body.classList.remove('reports-page'));

  const run_ = (b: RunBucket | OpBucket | null) => b as RunBucket | null;
  const op_ = (b: RunBucket | OpBucket | null) => b as OpBucket | null;
  const names = $derived(rep ? Object.keys(rep.tags) : []);
</script>

<div class="row toolbar no-print">
  <BackToDrawing />
  {#each KINDS as k}
    <button class:primary={kind === k.id} title={k.hint} onclick={() => setKind(k.id)}>{k.label}</button>
  {/each}
  <span class="sep"></span>
  {#each PERIODS as p}
    <button class:primary={period === p.id} title={p.hint} onclick={() => (period = p.id)}>{p.label}</button>
  {/each}
  <label class="date">Fra <input type="date" bind:value={from} aria-label="Fra-dato" /></label>
  <label class="date">Til <input type="date" bind:value={to} aria-label="Til-dato" /></label>
  <button class="primary" onclick={run} disabled={!selected.length || !!inputError || loading}>Beregn</button>
  {#if rep && !stale}
    <button onclick={downloadCsv}>CSV</button>
    <button onclick={print}>Udskriv</button>
  {/if}
  {#if loading}<span class="muted small">Beregner …</span>{/if}
</div>

{#if error}<div class="error" role="alert">{error}</div>{/if}
{#if inputError}<div class="error" role="alert">{inputError}</div>{/if}

{#if !tags.length && !error}
  <div class="panel notice no-print">
    <strong>Ingen tags med historik endnu.</strong>
    Rapporterne beregnes ud fra trendhistorikken: slå <em>historik</em> til på tagget (under <a href="#tags">Tags</a>), og kom tilbage, når der er
    gemt målinger. Du ser kun de tags, du også kan se i Trends.
  </div>
{:else if tags.length}
  <div class="layout">
    <aside class="panel no-print">
      <h3>{kind === 'runtime' ? 'Til/fra-tags' : 'Analoge tags'}</h3>
      <input type="search" placeholder="Søg tag …" bind:value={filter} aria-label="Søg tag" />
      <ul>
        {#each list as t (t.name)}
          <li>
            <label title={t.name}>
              <input type="checkbox" checked={selected.includes(t.name)} onchange={() => toggle(t.name)}
                     disabled={!selected.includes(t.name) && selected.length >= maxTags} />
              <span class="name">{t.description || t.name}</span>
              {#if t.unit}<span class="muted small">{t.unit}</span>{/if}
            </label>
          </li>
        {:else}
          <li class="muted small">{filter ? 'Ingen tags passer til søgningen.' : kind === 'runtime' ? 'Ingen til/fra-tags med historik.' : 'Ingen analoge tags med historik.'}</li>
        {/each}
      </ul>
      <p class="muted small">Valgt {selected.length} af højst {maxTags}. Uden datoer vises de seneste perioder; datoerne er i dansk tid.</p>
    </aside>

    <section class="results">
      {#if rep}
        <h2 class="print-only">{printTitle(rep.kind, rep.period, from, to, printedAt)}</h2>
        {#if stale}<div class="panel notice small no-print">Valget er ændret efter beregningen — tryk <em>Beregn</em> for at opdatere.</div>{/if}
        {#each rep.skipped as s (s.name)}
          <div class="panel warn small"><strong>{label(s.name)}</strong>: {s.reason}</div>
        {/each}
        {#if rep.alarm_truncated}<div class="panel warn small">Alarmtallene er afkortet (for mange alarmer i perioden) — vælg en kortere periode.</div>{/if}
        {#each names as name (name)}
          {@const t = rep.tags[name]}
          <div class="panel tagrep">
            <h3>{t.description || name}{#if t.description}<span class="muted small tagname">· {name}</span>{/if}</h3>
            <div class="table-wrap">
              {#if rep.kind === 'runtime'}
                <table class="rt">
                  <thead>
                    <tr><th class="per">Periode</th><th class="num">Driftstimer</th><th class="num">Starter</th><th class="num">Længste kørsel</th>
                      <th class="num">Korteste kørsel</th><th class="num">Data</th></tr>
                  </thead>
                  <tbody>
                    {#each rep.buckets as b, i}
                      {@const v = run_(t.buckets[i])}
                      <tr class:current={b.current}>
                        <td class="per">{b.label}{b.current ? ' (igang)' : ''}</td>
                        <td class="num">{fmtHours(v?.on_s)}</td>
                        <td class="num">{fmtCount(v?.starts)}{v?.approx && v.starts ? ` ${APPROX_MARK}` : ''}</td>
                        <td class="num">{fmtDuration(v?.longest_s)}{v?.approx && v.longest_s !== null ? ` ${APPROX_MARK}` : ''}</td>
                        <td class="num">{fmtDuration(v?.shortest_s)}{v?.approx && v.shortest_s !== null ? ` ${APPROX_MARK}` : ''}</td>
                        <td class="num">{v && v.known_s > 0 ? fmtCoverage(bucketCoverage(v.known_s, b.start, b.end, rep.now)) : '—'}</td>
                      </tr>
                    {/each}
                  </tbody>
                  <tfoot>
                    <tr><th class="per">I alt</th><th class="num">{fmtHours(t.totals.on_s)}</th><th class="num">{fmtCount(t.totals.starts)}</th>
                      <th class="num">{fmtDuration(t.totals.longest_s)}</th><th class="num">{fmtDuration(t.totals.shortest_s)}</th>
                      <th class="num">{fmtCoverage(t.totals.coverage)}</th></tr>
                  </tfoot>
                </table>
                <p class="muted small acc">Nøjagtighed: {accuracyText(t.precision_s)}.
                  {#if t.precision_s}{APPROX_MARK} = fra nedsamplet historik.{/if}
                  Hul i målingerne tæller hverken som kørende eller stoppet (se <em>Data</em>).</p>
              {:else}
                <table class="op">
                  <thead>
                    <tr><th class="per">Periode</th><th class="num">Min{t.unit ? ` (${t.unit})` : ''}</th><th class="num">Gns.{t.unit ? ` (${t.unit})` : ''}</th>
                      <th class="num">Maks{t.unit ? ` (${t.unit})` : ''}</th><th class="num">Alarmer</th></tr>
                  </thead>
                  <tbody>
                    {#each rep.buckets as b, i}
                      {@const v = op_(t.buckets[i])}
                      <tr class:current={b.current}>
                        <td class="per">{b.label}{b.current ? ' (igang)' : ''}</td>
                        <td class="num">{fmtValue(v?.min, t.decimals)}</td>
                        <td class="num">{fmtValue(v?.avg, t.decimals)}</td>
                        <td class="num">{fmtValue(v?.max, t.decimals)}</td>
                        <td class="num">{t.alarms ? fmtCount(t.alarms[i]) : '—'}</td>
                      </tr>
                    {/each}
                  </tbody>
                  <tfoot>
                    <tr><th class="per">I alt</th><th class="num">{fmtValue(t.totals.min, t.decimals)}</th><th class="num">{fmtValue(t.totals.avg, t.decimals)}</th>
                      <th class="num">{fmtValue(t.totals.max, t.decimals)}</th><th class="num">{fmtCount(t.alarm_total)}</th></tr>
                  </tfoot>
                </table>
                <p class="muted small acc">Gennemsnittet er tidsvægtet. Min og maks er uændrede, også for nedsamplet historik.
                  Alarmer = nye alarmer (raise) på tagget i perioden, fra alarmhistorikken.</p>
              {/if}
            </div>
          </div>
        {/each}
      {:else if !selected.length}
        <div class="panel muted">Vælg et eller flere tags til venstre, og tryk <em>Beregn</em>.</div>
      {:else}
        <div class="panel muted">Tryk <em>Beregn</em> for at se rapporten.</div>
      {/if}
    </section>
  </div>
{/if}

<style>
  .toolbar { margin-bottom: .75rem; }
  .sep { width: 1px; align-self: stretch; background: var(--line); margin: 0 .25rem; }
  .date { display: inline-flex; align-items: center; gap: .3rem; }
  .date input { width: 9.5rem; }
  .layout { display: grid; grid-template-columns: 260px minmax(0, 1fr); gap: 1rem; align-items: start; }
  @media (max-width: 800px) { .layout { grid-template-columns: minmax(0, 1fr); } }
  ul { list-style: none; padding: 0; margin: .5rem 0; max-height: 55vh; overflow-y: auto; }
  li label { display: flex; align-items: center; gap: .4rem; padding: .2rem 0; cursor: pointer; }
  .name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  aside input[type='search'] { width: 100%; box-sizing: border-box; }
  .results { min-width: 0; }
  .tagrep h3 { margin: 0 0 .5rem; }
  .tagname { margin-left: .4rem; font-weight: normal; }
  /* Kolonnerne følger indholdet (tallene ændres kun ved ny beregning); smalle skærme ruller i siden i stedet for at presse kolonnerne */
  table { min-width: 100%; width: max-content; }
  th, td { white-space: nowrap; padding-right: 1rem; }
  th:last-child, td:last-child { padding-right: .5rem; }
  th.per, td.per { text-align: left; min-width: 9rem; }
  .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  tr.current td { background: color-mix(in srgb, var(--accent) 14%, var(--panel)); }
  tfoot th { border-top: 2px solid var(--line); }
  .acc { margin: .5rem 0 0; }
  .notice { border-left: 4px solid #2a78d6; }
  .warn { border-left: 4px solid #eda100; margin-bottom: .5rem; }
  .print-only { display: none; }

  /* Udskrift: kun rapporten (menu, sidefod, værktøjslinje og tagvalg skjules), én tabel ad gangen uden sideskift midt i */
  @media print {
    :global(body.reports-page header), :global(body.reports-page footer), .no-print { display: none !important; }
    .print-only { display: block; font-size: 1.1rem; margin: 0 0 .75rem; }
    .layout { display: block; }
    .panel { border: none; box-shadow: none; padding: 0; margin: 0 0 1rem; background: none; }
    .tagrep { break-inside: avoid; }
    .table-wrap { overflow: visible; }
    tr.current td { background: none; }
    table { font-size: .85rem; }
  }
</style>
