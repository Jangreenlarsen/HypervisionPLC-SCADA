<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { get } from '../lib/api';
  import MetricsToken from '../lib/MetricsToken.svelte';
  import { AREA_TEXT, LEVEL_TEXT, alarmLoadClass, certSummary, fmtBytes, fmtDuration, fmtMs, fmtPercent, fmtRate, levelClass, type Health } from '../lib/status';

  const REFRESH_MS = 5000;
  let health = $state<Health | null>(null);
  let error = $state('');
  let updated = $state<Date | null>(null);
  let timer: ReturnType<typeof setInterval> | undefined;

  async function refresh(): Promise<void> {
    try {
      health = await get<Health>('/api/health/details');
      updated = new Date();
      error = '';
    } catch (e) {
      error = (e as Error).message;   // fx serveren genstarter: vis fejlen, og prøv igen ved næste tik
    }
  }

  onMount(() => {
    refresh();
    timer = setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, REFRESH_MS);
  });
  onDestroy(() => clearInterval(timer));

  const wsRejected = $derived(Object.values(health?.ws_rejected ?? {}).reduce((a, b) => a + b, 0));
  const rate = (r: number | null) => (r === null ? '—' : `${r.toFixed(1)} kald/s`);
  const plcBadge = (p: Health['plcs'][number]): string =>
    p.state === 'ok' ? (p.partial.length ? 'warn' : 'ok') : p.state === 'error' ? 'error' : 'unknown';
</script>

<section class="panel">
  <div class="row" style="justify-content: space-between">
    <h2>Status</h2>
    <div class="row">
      {#if updated}<span class="muted small">Opdateret {updated.toLocaleTimeString('da-DK')}</span>{/if}
      <button onclick={refresh}>Opdatér</button>
    </div>
  </div>
  <p class="muted small">Hvordan SCADA-serveren og PLC'erne har det lige nu. Siden opdaterer sig selv hvert {REFRESH_MS / 1000}. sekund.</p>
  {#if error}<div class="error" role="alert">{error}</div>{/if}

  {#if health}
    <div class="summary {levelClass(health.level)}" role="status">
      <strong>{LEVEL_TEXT[health.level]}</strong>
      <span class="muted small">v{health.version.version} · b{health.version.build} · kørt i {fmtDuration(health.uptime_s)}</span>
    </div>
    {#if health.problems.length}
      <ul class="problems">
        {#each health.problems as p}
          <li><span class="badge {levelClass(p.level)}">{AREA_TEXT[p.area] ?? p.area}</span> {p.message}</li>
        {/each}
      </ul>
    {/if}

    <h3>PLC'er</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>PLC</th><th>Forbindelse</th><th>Seneste svar</th><th>Kald</th><th>Afvist (429)</th><th>SSE</th></tr></thead>
        <tbody>
          {#each health.plcs as p (p.key)}
            <tr>
              <td>{p.name}<div class="muted small mono">{p.key}</div></td>
              <td>
                {#if !p.enabled}<span class="badge off">deaktiveret</span>
                {:else}<span class="badge {plcBadge(p)}">{p.state === 'ok' && p.partial.length ? 'delvis fejl' : p.state}</span>{/if}
                {#if p.message}<div class="small">{p.message}</div>{/if}
                {#each p.partial as f}<div class="small">{f.what}: {f.message} ({f.tags} tag)</div>{/each}
              </td>
              <td>{p.last_ok_age_s === null ? '—' : `${fmtDuration(p.last_ok_age_s)} siden`}</td>
              <td>{rate(p.request_rate)}<div class="muted small">{p.requests_per_cycle ?? '—'} pr. runde · loft 5/s</div></td>
              <td>{p.throttled}{#if p.last_throttled}<div class="muted small">senest {new Date(p.last_throttled * 1000).toLocaleTimeString('da-DK')}</div>{/if}</td>
              <td>{p.sse ?? '—'}</td>
            </tr>
          {:else}
            <tr><td colspan="6" class="muted">Ingen PLC'er er sat op.</td></tr>
          {/each}
        </tbody>
      </table>
    </div>

    <h3>Server</h3>
    <div class="cards">
      <div class="card"><div class="muted small">Event-loop-lag (seneste minut)</div>
        <strong>{fmtMs(health.loop.lag_max_s)}</strong><div class="muted small">nu {fmtMs(health.loop.lag_last_s)} · højt = serveren var optaget</div></div>
      <div class="card"><div class="muted small">Database</div>
        <strong>{health.db.ok ? fmtMs(health.db.latency_s) : 'svarer ikke'}</strong>{#if health.db.error}<div class="small">{health.db.error}</div>{/if}</div>
      <div class="card"><div class="muted small">Live-forbindelser</div><strong>{health.ws_clients}</strong><div class="muted small">åbne sider (WebSocket){#if wsRejected > 0} · {wsRejected} afvist siden start (origin {health.ws_rejected?.origin ?? 0}, loft {health.ws_rejected?.limit ?? 0}, for hurtigt {health.ws_rejected?.rate ?? 0}){/if}</div></div>
      <div class="card"><div class="muted small">Alarmer</div>
        <strong>{health.alarms.active} aktive</strong><div class="muted small">{health.alarms.unacked} ukvitterede · {health.alarms.high} høj prioritet</div></div>
      <div class="card"><div class="muted small">Trend-historik</div>
        <strong>{fmtBytes(health.trends.db_bytes)}</strong><div class="muted small">{health.trends.rows} rækker skrevet siden start{health.trends.rows_per_day !== null ? ` · ca. ${health.trends.rows_per_day}/døgn` : ''}
          {#if health.trends.rollup && health.trends.rollup.complete !== null} · nedsampling {health.trends.rollup.complete ? 'à jour' : `rest ${Math.round((health.trends.rollup.lag_s ?? 0) / 3600)} t`}{/if}</div></div>
      {#if health.assist && (health.assist.requests || health.assist.busy)}
        <div class="card"><div class="muted small">Hjælper (LLM)</div>
          <strong>{health.assist.busy ? 'arbejder' : 'klar'}{health.assist.waiting ? ` · ${health.assist.waiting} venter` : ''}</strong>
          <div class="muted small">{health.assist.asks ?? 0} spørgsmål, {health.assist.requests} kald, {health.assist.errors} fejl siden start · seneste {(health.assist.last_ms / 1000).toFixed(1)} s</div></div>
      {/if}
      {#if health.simulator && (health.simulator.simulations || health.simulator.errors)}
        <div class="card"><div class="muted small">Simulator</div>
          <strong>{health.simulator.simulations} simuleringer</strong>
          <div class="muted small">seneste {health.simulator.last_ms} ms{health.simulator.errors ? ` · ${health.simulator.errors} fejl (se loggen)` : ''}</div></div>
      {/if}
      {#if health.flow && (health.flow.runs || health.flow.errors)}
        <div class="card"><div class="muted small">Flowberegning</div>
          <strong>{health.flow.flowing} elementer med flow</strong>
          <div class="muted small">{health.flow.runs} beregninger · seneste {health.flow.last_ms} ms{health.flow.errors ? ` · ${health.flow.errors} fejl (se loggen)` : ''}{Object.keys(health.flow.notes).length ? ` · beskeder på ${Object.keys(health.flow.notes).join(', ')}` : ''}</div></div>
      {/if}
      {#if health.remote_lock && (health.remote_lock.locked_plcs.length || health.remote_lock.rejected)}
        <div class="card"><div class="muted small">Fjernbetjening (lokal/fjern)</div>
          <strong>{health.remote_lock.locked_plcs.length ? `${health.remote_lock.locked_plcs.length} PLC${health.remote_lock.locked_plcs.length === 1 ? '' : "'er"} spærret` : 'ingen spærret'}</strong>
          <div class="muted small">{health.remote_lock.rejected} skrivninger afvist og {health.remote_lock.schedule_skipped} ugeprogram-mål sprunget over siden start{health.remote_lock.locked_plcs.length ? ` · ${health.remote_lock.locked_plcs.map((p) => p.plc).join(', ')}` : ''}</div></div>
      {/if}
      <div class="card"><div class="muted small">Seneste backup</div>
        <strong>{health.backup.last_age_s === null ? 'ingen' : `${fmtDuration(health.backup.last_age_s)} siden`}</strong>
        <div class="muted small">{health.backup.interval_h > 0 ? `automatisk hver ${health.backup.interval_h}. time · ${health.backup.count} gemt` : 'automatisk backup er slået fra'}</div>
        {#if health.cleanup}<div class="muted small">Seneste oprydning: {fmtBytes(health.cleanup.freed_bytes)} frigjort ({health.cleanup.files} filer, {health.cleanup.versions} tegningsversioner) · {new Date(health.cleanup.at * 1000).toLocaleString('da-DK')}</div>{/if}</div>
      {#if health.tls}
        {@const cert = certSummary(health.tls)}
        <div class="card"><div class="muted small">HTTPS-certifikat udløber om</div>
          <strong class:bad={health.tls.days_left < 7} class:warnText={health.tls.days_left >= 7 && health.tls.days_left < 21}>{cert.big}</strong>
          <div class="muted small">{cert.note}</div></div>
      {/if}
    </div>

    {#if health.alarm_kpi}
      {@const k = health.alarm_kpi}
      <h3>Alarmbelastning</h3>
      <div class="cards">
        <div class="card"><div class="muted small">Nye alarmer pr. 10 min (seneste time)</div>
          <strong class="{alarmLoadClass(k)}">{fmtRate(k.rate_1h)}</strong>
          <div class="muted small">{k.raises_1h} den seneste time · {fmtRate(k.rate_24h)} pr. 10 min over døgnet ({k.raises_24h})</div></div>
        <div class="card"><div class="muted small">Travleste 10 minutter (seneste døgn)</div>
          <strong class:bad={k.peak_10min_24h > k.overload_per_10min}>{k.peak_10min_24h} alarmer</strong>
          <div class="muted small">mere end {k.overload_per_10min} på 10 minutter er for meget for en operatør</div></div>
        <div class="card"><div class="muted small">Stående alarmer</div>
          <strong class:warnText={(k.standing ?? 0) > 0}>{k.standing ?? '—'}</strong>
          <div class="muted small">aktive i mere end {k.standing_h} timer</div></div>
      </div>
      <div class="table-wrap">
        <table class="topalarms">
          <caption class="muted small">Hyppigste alarmer de seneste {k.top_days} døgn</caption>
          <thead><tr><th>Alarm</th><th class="num">Antal</th><th>Senest</th></tr></thead>
          <tbody>
            {#each k.top as t (t.key)}
              <tr><td>{t.message}<div class="muted small mono">{t.tag || t.plc || t.key}</div></td><td class="num">{t.count}</td>
                <td class="small nowrap">{new Date(t.last_ts * 1000).toLocaleString('da-DK')}</td></tr>
            {:else}
              <tr><td colspan="3" class="muted">Ingen alarmer de seneste {k.top_days} døgn.</td></tr>
            {/each}
          </tbody>
        </table>
      </div>
    {/if}

    <h3>Maskine</h3>
    <div class="cards">
      <div class="card"><div class="muted small">Ledig disk</div>
        <strong>{health.disk ? fmtBytes(health.disk.free) : '—'}</strong>
        <div class="muted small">{health.disk ? `${fmtPercent(health.disk.used, health.disk.total)} brugt af ${fmtBytes(health.disk.total)}` : 'kan ikke aflæses'}</div></div>
      <div class="card"><div class="muted small">Hukommelse</div>
        <strong>{fmtBytes(health.host.mem_available)} ledig</strong><div class="muted small">af {fmtBytes(health.host.mem_total)}</div></div>
      {#if health.process}
        <div class="card"><div class="muted small">SCADA-tjenesten</div>
          <strong>{fmtBytes(health.process.cgroup_current ?? health.process.rss)}</strong>
          <div class="muted small">højst {fmtBytes(health.process.rss_peak)} (proces){health.process.cgroup_max != null ? `, loft ${fmtBytes(health.process.cgroup_max)}` : ''}</div></div>
      {/if}
      <div class="card"><div class="muted small">CPU-temperatur</div>
        <strong>{health.host.cpu_temp_c === null ? '—' : `${health.host.cpu_temp_c.toFixed(0)} °C`}</strong>
        {#if health.host.load}<div class="muted small">belastning {health.host.load.map((x) => x.toFixed(2)).join(' / ')}</div>{/if}</div>
      <div class="card"><div class="muted small">Ur (NTP)</div>
        {#if health.host.time_sync === true}<strong>synkroniseret</strong>
        {:else if health.host.time_sync === false}<strong class="bad">ikke synkroniseret</strong><div class="muted small">tider i alarmer og trends kan være forkerte</div>
        {:else}<strong>—</strong><div class="muted small">kan ikke aflæses</div>{/if}
        {#if health.time_server?.fresh && health.time_server.tracking}
          <div class="muted small">{health.time_server.tracking.local ? 'eget ur (nødkilde)' : `kilde ${health.time_server.tracking.ref || '—'}`}, stratum {health.time_server.tracking.stratum ?? '—'}</div>
        {/if}
        {#if health.time}<div class="muted small">{health.time.clock.synced_once ? 'har været synkroniseret siden start' : 'endnu ikke synkroniseret siden start'}</div>{/if}</div>
      {#if health.time_server?.fresh && health.time_server.chrony_installed}
        <div class="card"><div class="muted small">Tidsserver (chrony)</div>
          <strong class:bad={!health.time_server.chrony_active}>{health.time_server.chrony_active ? (health.time_server.serving ? 'tilbyder tid' : 'kører') : 'kører ikke'}</strong>
          {#if health.time_server.serving}<div class="muted small">{health.time_server.clients ?? '—'} klient{health.time_server.clients === 1 ? '' : 'er'}</div>{/if}</div>
      {/if}
      {#if health.time && health.time.plcs.some((p) => p.ntp_enabled)}
        {@const tp = health.time.plcs.filter((p) => p.ntp_enabled)}
        {@const off = tp.filter((p) => p.synced === false).length}
        {@const worst = Math.max(0, ...tp.map((p) => Math.abs(p.offset_s ?? 0)))}
        <div class="card"><div class="muted small">PLC'ernes ur</div>
          <strong class:bad={off > 0}>{tp.length - off} af {tp.length} synkroniseret</strong>
          <div class="muted small">største afvigelse {worst.toFixed(0)} s — se System › Konfiguration › Tid</div></div>
      {/if}
      <div class="card"><div class="muted small">Strøm og varme (Pi)</div>
        {#if health.host.throttled === null}<strong>—</strong><div class="muted small">kun på en Raspberry Pi</div>
        {:else if health.host.throttled.now.length}<strong class="bad">{health.host.throttled.now.join(', ')}</strong>
        {:else if health.host.throttled.past.length}<strong class="warnText">ok nu</strong><div class="muted small">siden opstart: {health.host.throttled.past.join(', ')}</div>
        {:else}<strong>ok</strong>{/if}</div>
    </div>
  {:else if !error}
    <p class="muted">Henter …</p>
  {/if}
  <MetricsToken />
</section>

<style>
  .summary { display: flex; gap: 1rem; align-items: baseline; padding: 0.6rem 0.8rem; border-radius: var(--radius); border: 1px solid var(--line); margin: 0.6rem 0; }
  .summary.ok { border-color: var(--ok); color: var(--ok); }
  .summary.warn { border-color: var(--warn); color: var(--warn); }
  .summary.error { border-color: var(--alarm); color: var(--alarm); }
  .summary strong { font-size: 1.1rem; }
  .problems { list-style: none; padding: 0; margin: 0.4rem 0 0.8rem; display: grid; gap: 0.3rem; }
  .badge.warn { border-color: var(--warn); color: var(--warn); }
  h3 { margin: 1.1rem 0 0.4rem; font-size: 1rem; }
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(14rem, 1fr)); gap: 0.6rem; }
  .card { border: 1px solid var(--line); background: var(--panel-2); border-radius: var(--radius); padding: 0.55rem 0.7rem; }
  .card strong { display: block; font-size: 1.15rem; margin: 0.1rem 0; }
  .bad { color: var(--alarm); }
  .topalarms { table-layout: fixed; width: 100%; }
  .topalarms th.num, .topalarms td.num { width: 5rem; text-align: right; font-variant-numeric: tabular-nums; }
  .topalarms th:last-child, .topalarms td:last-child { width: 11rem; }
  .topalarms caption { text-align: left; padding: .2rem 0; }
  .nowrap { white-space: nowrap; }
  .warnText { color: var(--warn); }
</style>
