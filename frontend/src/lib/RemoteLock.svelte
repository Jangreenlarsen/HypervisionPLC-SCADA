<script lang="ts">
  // NY-12: lokal/fjern-spærring — manuel spærring pr. PLC og for alle, og valg af lokal-signal (til/fra-tag på PLC'en, høj = lokal).
  // Serveren håndhæver det hele (423 på alle skrivestier); her sættes og hæves spærringen. Tekniker og admin. ISA-101: neutral visning.
  import { onDestroy, onMount } from 'svelte';
  import { get, put } from './api';
  import { ask } from './ask';
  import { SOURCE_TEXT } from './remoteLock';

  interface Manual { locked: boolean; reason: string; by: string; at: number | null }
  interface Local { tag: string; locked: boolean; text: string; quality: string; by: string; at: number }
  interface Cfg {
    all: Manual;
    plcs: Record<string, { name: string; manual: Manual; local: Local | null; state: { locked: boolean; sources: string[]; text: string } }>;
  }
  interface TagRow { name: string; plc: string; description: string }

  let cfg = $state<Cfg | null>(null);
  let tags = $state<TagRow[]>([]);
  let error = $state('');
  let busy = $state('');
  let reasons = $state<Record<string, string>>({});
  let timer: ReturnType<typeof setInterval> | undefined;

  async function refresh(): Promise<void> {
    try {
      cfg = await get<Cfg>('/api/remote-lock');
      error = '';   // en tidligere fejl (fx et afvist forsøg) forsvinder, når siden igen kan hentes
    } catch (e) {
      error = (e as Error).message;
    }
  }

  async function call<T>(key: string, fn: () => Promise<T>): Promise<void> {
    error = '';
    busy = key;
    try {
      await fn();
      await refresh();
    } catch (e) {
      error = (e as Error).message;   // serverens specifikke fejl (fx manglende begrundelse)
    } finally {
      busy = '';
    }
  }

  const path = (scope: string): string => (scope === 'all' ? '/api/remote-lock/all' : `/api/remote-lock/plc/${encodeURIComponent(scope)}`);

  async function lock(scope: string): Promise<void> {
    await call(scope, async () => {
      await put(path(scope), { locked: true, reason: (reasons[scope] ?? '').trim() });
      reasons[scope] = '';
    });
  }

  async function unlock(scope: string, name: string): Promise<void> {
    const text = scope === 'all' ? 'Ophæv spærringen for hele anlægget?' : `Ophæv den manuelle spærring af ${name}?`;
    if (!(await ask(`${text}\n\nFjernbetjening fra SCADA er derefter tilladt igen (en lokal-signal fra PLC'en kan stadig spærre).`, { ok: 'Ophæv spærring' }))) return;
    await call(scope, () => put(path(scope), { locked: false, reason: '' }));
  }

  async function setSignal(key: string, tag: string): Promise<void> {
    await call(`sig:${key}`, () => put(`/api/remote-lock/plc/${encodeURIComponent(key)}/signal`, { tag: tag || null }));
  }

  const tagsOf = (plc: string): TagRow[] => tags.filter((t) => t.plc === plc);
  const when = (ts: number | null): string => (ts ? new Date(ts * 1000).toLocaleString('da-DK') : '');
  const stateText = (s: { locked: boolean; sources: string[] }): string =>
    s.locked ? `Kilde: ${s.sources.map((x) => SOURCE_TEXT[x] ?? x).join(' + ')}` : 'Fjernbetjening tilladt';

  onMount(() => {
    refresh();
    get<TagRow[]>('/api/tags').then((t) => (tags = t)).catch((e) => (error = `Tags kunne ikke hentes: ${(e as Error).message}`));
    timer = setInterval(refresh, 3000);
  });
  onDestroy(() => clearInterval(timer));
</script>

<section class="panel remote-lock">
  <h2>Fjernbetjening (lokal/fjern)</h2>
  <p class="muted small">Når anlægget betjenes lokalt (fx en tekniker ved tavlen), skal SCADA ikke kunne skrive til PLC'en udefra. Spærret fjernbetjening afviser <strong>alle</strong> skrivninger
    til PLC'en: betjening, symboler, ugeprogrammer og PLC'ens tidsopsætning (NTP). Enhver af to kilder spærrer: en <strong>manuel spærring</strong> her, og et valgfrit
    <strong>lokal-signal</strong> fra PLC'en (høj = lokal betjening) — det styres af PLC'en og kan ikke hæves herfra. Kan lokal-signalet ikke aflæses, regnes PLC'en for lokal.</p>
  {#if error}<div class="error" role="alert">{error}</div>{/if}
  {#if cfg}
    <div class="table-wrap">
      <table class="lock-table">
        <thead><tr><th class="c-name">PLC</th><th class="c-state">Tilstand</th><th class="c-manual">Manuel spærring</th><th class="c-signal">Lokal-signal</th></tr></thead>
        <tbody>
          <tr>
            <td class="c-name"><strong>Alle PLC'er</strong></td>
            <td class="c-state" data-label="Tilstand"><span class="badge {cfg.all.locked ? 'off' : 'ok'}">{cfg.all.locked ? 'Spærret' : 'Tilladt'}</span>
              {#if cfg.all.locked}<div class="small">{cfg.all.by} · {when(cfg.all.at)}<br />{cfg.all.reason}</div>{/if}</td>
            <td class="c-manual" data-label="Manuel spærring">
              {#if cfg.all.locked}
                <button disabled={busy === 'all'} onclick={() => unlock('all', 'alle PLC\'er')}>Ophæv spærring</button>
              {:else}
                <div class="row nowrap">
                  <input bind:value={reasons['all']} maxlength="200" placeholder="Begrundelse (påkrævet)" aria-label="Begrundelse for spærring af alle PLC'er" />
                  <button disabled={busy === 'all' || !(reasons['all'] ?? '').trim()} onclick={() => lock('all')}>Spær</button>
                </div>
              {/if}
            </td>
            <td class="c-signal muted small" data-label="Lokal-signal">—</td>
          </tr>
          {#each Object.entries(cfg.plcs) as [key, p] (key)}
            <tr>
              <td class="c-name"><strong>{p.name}</strong><div class="muted small mono">{key}</div></td>
              <td class="c-state" data-label="Tilstand">
                <span class="badge {p.state.locked ? 'off' : 'ok'}">{p.state.locked ? 'Spærret' : 'Tilladt'}</span>
                <div class="small">{stateText(p.state)}</div>
                {#if p.manual.locked}<div class="small">{p.manual.by} · {when(p.manual.at)}<br />{p.manual.reason}</div>{/if}
                {#if p.local?.locked}<div class="small">{p.local.text}</div>{/if}
              </td>
              <td class="c-manual" data-label="Manuel spærring">
                {#if p.manual.locked}
                  <button disabled={busy === key} onclick={() => unlock(key, p.name)}>Ophæv spærring</button>
                {:else}
                  <div class="row nowrap">
                    <input bind:value={reasons[key]} maxlength="200" placeholder="Begrundelse (påkrævet)" aria-label="Begrundelse for spærring af {p.name}" />
                    <button disabled={busy === key || !(reasons[key] ?? '').trim()} onclick={() => lock(key)}>Spær</button>
                  </div>
                {/if}
              </td>
              <td class="c-signal" data-label="Lokal-signal">
                <select value={p.local?.tag ?? ''} disabled={busy === `sig:${key}`} aria-label="Lokal-signal for {p.name}"
                        onchange={(e) => setSignal(key, (e.currentTarget as HTMLSelectElement).value)}>
                  <option value="">Intet (kun manuel spærring)</option>
                  {#each tagsOf(key) as t (t.name)}<option value={t.name}>{t.name}{t.description ? ` — ${t.description}` : ''}</option>{/each}
                </select>
                {#if p.local}<div class="small muted">Signal: {p.local.locked ? 'lokal betjening / ukendt' : 'fjern'} (kvalitet: {p.local.quality})</div>{/if}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {:else if !error}
    <p class="muted">Indlæser …</p>
  {/if}
</section>

<style>
  .lock-table { table-layout: fixed; width: 100%; }
  .c-name { width: 12rem; }
  .c-state { width: 16rem; }
  .c-signal { width: 18rem; }
  .row.nowrap { flex-wrap: nowrap; }
  .row.nowrap input { flex: 1 1 8rem; min-width: 0; }
  .c-signal select { width: 100%; }
  td { vertical-align: top; }
  /* Smal skærm: hver PLC bliver en blok med mærkede felter i stedet for en tabel, der skal rulles sidelæns */
  @media (max-width: 760px) {
    .lock-table, .lock-table tbody, .lock-table tr, .lock-table td { display: block; width: auto; }
    .lock-table thead { display: none; }
    .lock-table tr { padding: .4rem 0; border-bottom: 1px solid var(--line); }
    .lock-table td { border: 0; padding: .2rem 0; }
    .lock-table td[data-label]::before { content: attr(data-label); display: block; font-size: .75rem; color: var(--muted); }
  }
</style>
