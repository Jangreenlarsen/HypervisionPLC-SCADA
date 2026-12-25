<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { ask } from '../lib/ask';
  import { api, get } from '../lib/api';
  import { checkLines, confirmBody, needsAck, type NetChecks } from '../lib/netChecks';
  import { dnsEditable, onlyDns, startSetup, type NicAddr } from '../lib/netForm';
  import TimeConfig from '../lib/TimeConfig.svelte';
  import { rollupDeleteText, rollupLowered, type RollupImpact } from '../lib/trendRollup';

  interface Nic { name: string; mac: string; state: string; addresses: NicAddr[] }
  interface Config {
    storage: { path: string; files: { name: string; size: number }[]; folders: { name: string; size: number }[];
      disk: { total: number; used: number; free: number } | null };
    trends: { retention_days: number; flush_s: number; energy_days: number; rollup_10m_days: number; rollup_hour_days: number;
      rollup: { lag_s: number | null; complete: boolean | null; runs: number; errors: number; last_error: string; last_ok: number | null;
        max_tx_s: number; rows_10m: number | null; rows_1h: number | null; bytes_10m: number | null; bytes_1h: number | null };
      overridden: boolean;
      limits: Record<string, { min: number; max: number }>;
      storage: { path: string; configured: string; warning: string; roots: string[] }; tags: number; samples: number;
      write: { since: number; uptime_s: number; rows: number; flushes: number; rows_per_day: number | null; flushes_per_day: number | null } };
    network_config: NetState;
    network: { available: boolean; hostname: string; interfaces: Nic[]; gateway: string; dns: string[]; error: string };
  }

  interface NetTarget { interface: string; mode: string; ip: string; prefix: number; gateway: string; dns: string[]; hostname: string; fallback_after?: number }
  interface Watchdog { state: string; message: string; mode: string; fails: number; threshold: number; fallback_active: boolean; ts: number; stale?: boolean }
  interface NetState { enabled: boolean; disabled_reason?: string; backend?: string; dhcp_available?: boolean; watchdog?: Watchdog | null; state: string; message: string; deadline: number | null; confirm_s: number; busy: boolean;
    target: NetTarget | null; saved: NetTarget | null; checks?: NetChecks | null }

  let cfg = $state<Config | null>(null);
  let error = $state('');
  let busy = $state(false);
  // Trend-indstillinger (redigeres her, gemmes med knappen)
  let retention = $state(30);
  let flush = $state(5);
  let energy = $state(400);
  let rollupMin = $state(365);
  let rollupHour = $state(1825);
  let saving = $state(false);
  let saved = $state('');
  let saveError = $state('');

  const fmtBytes = (b: number): string =>
    b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(1)} GB` : b >= 1024 ** 2 ? `${(b / 1024 ** 2).toFixed(1)} MB` : `${Math.round(b / 1024)} kB`;
  const fmtUp = (s: number): string => (s >= 86400 ? `${(s / 86400).toFixed(1)} døgn` : s >= 3600 ? `${(s / 3600).toFixed(1)} t` : `${Math.round(s / 60)} min`);
  const fmtNum = (n: number): string => n.toLocaleString('da-DK');

  async function refresh(): Promise<void> {
    busy = true;
    error = '';
    try {
      cfg = await get<Config>('/api/system/config');
      fillForm(cfg.trends);
      net = cfg.network_config;
      if (!netFilled) { fillNet(net.saved); netFilled = true; }
      if (net.busy) startPolling();
    } catch (e) {
      error = (e as Error).message;
    } finally {
      busy = false;
    }
  }
  function fillForm(t: Config['trends']): void {
    retention = t.retention_days;
    flush = t.flush_s;
    energy = t.energy_days;
    rollupMin = t.rollup_10m_days;
    rollupHour = t.rollup_hour_days;
  }

  const dirty = $derived(!!cfg && (retention !== cfg.trends.retention_days || flush !== cfg.trends.flush_s || energy !== cfg.trends.energy_days
    || rollupMin !== cfg.trends.rollup_10m_days || rollupHour !== cfg.trends.rollup_hour_days));

  // ---- Placering af trend-databasen
  let moveDir = $state('');
  let moving = $state(false);
  let moveError = $state('');
  let moveDone = $state('');

  async function moveDb(dir: string): Promise<void> {
    moveError = moveDone = '';
    const text = dir === ''
      ? 'Flyt trend-databasen tilbage til datamappen?\n\nHistorikken kopieres, kontrolleres og tages i brug. Den gamle fil gemmes som trends.db.moved.'
      : `Flyt trend-databasen til ${dir}?\n\nHistorikken kopieres, kontrolleres og tages i brug mens SCADA'en kører (trends står stille et øjeblik). Den gamle fil gemmes som trends.db.moved, til du selv sletter den.`;
    if (!await ask(text)) return;
    moving = true;
    try {
      const t = await api<Config['trends']>('PUT', '/api/system/config/storage', { trend_dir: dir });
      if (cfg) cfg.trends = t;
      moveDone = `Databasen ligger nu i ${t.storage.path}`;
      moveDir = '';
      await refresh();
    } catch (e) {
      moveError = (e as Error).message;
    } finally {
      moving = false;
    }
  }

  // ---- Netværk: formular, anvend, bekræft
  let nIface = $state('');
  let nMode = $state('dhcp');
  let nIp = $state('');
  let nPrefix = $state(24);
  let nGateway = $state('');
  let nDns = $state('');
  let nHost = $state('');
  let nFallback = $state(5);
  let net = $state<NetState | null>(null);
  let netBusy = $state(false);
  let netError = $state('');
  let now = $state(Date.now() / 1000);
  let poll: ReturnType<typeof setInterval> | null = null;
  let netFilled = false;

  const MODE_TEXT: Record<string, string> = { dhcp: 'DHCP', static: 'Fast IP', dhcp_static: 'DHCP + fast IP som sekundær', dhcp_fallback: 'DHCP, fast IP efter N fejl' };
  const STATE_TEXT: Record<string, string> = {
    idle: '', queued: 'Anmodning sendt …', applying: 'Anvender …', waiting_confirm: 'Venter på din bekræftelse',
    confirmed: 'Bekræftet', reverted: 'Gendannet', failed: 'Mislykkedes', stalled: 'Hjælperen svarer ikke',
  };
  const nicAddrs = (): NicAddr[] => cfg?.network.interfaces.find((n) => n.name === nIface)?.addresses ?? [];
  const dnsList = (): string[] => nDns.split(/[\s,;]+/).filter(Boolean);
  const dnsOnly = $derived(onlyDns(net?.backend, nMode, nIp, nPrefix ?? 0, nGateway, nicAddrs(), cfg?.network.gateway ?? '', dnsList()));
  const left = $derived(net?.deadline ? Math.max(0, Math.ceil(net.deadline - now)) : 0);

  function fillNet(t: NetTarget | null): void {
    const nic = cfg?.network.interfaces ?? [];
    nIface = t?.interface && nic.some((n) => n.name === t.interface) ? t.interface : (nic[0]?.name ?? '');
    const live = { gateway: cfg?.network.gateway ?? '', dns: cfg?.network.dns ?? [], hostname: cfg?.network.hostname ?? '' };
    const s = startSetup(t, nic.find((n) => n.name === nIface)?.addresses ?? [], live);
    nMode = s.mode; nIp = s.ip; nPrefix = s.prefix ?? 24; nGateway = s.gateway; nDns = s.dns.join(', '); nHost = s.hostname;
    nFallback = t?.fallback_after || 5;
  }

  async function refreshNet(): Promise<void> {
    try {
      net = await get<NetState>('/api/system/config/network');
      netError = '';
    } catch (e) {
      // Under en ændring kan forbindelsen forsvinde et øjeblik (ny adresse) — det er en del af forløbet
      if (net?.busy) netError = 'Forbindelsen til serveren er afbrudt — hvis adressen er ændret, så åbn siden på den nye adresse og tryk Bekræft.';
      else netError = (e as Error).message;
    }
    now = Date.now() / 1000;
    if (net && !net.busy && poll) {
      clearInterval(poll); poll = null;
      if (net.state === 'confirmed') await refresh();      // vis de nye værdier (også uden bekræftelse: ren DNS-ændring)
    }
  }
  function startPolling(): void {
    if (!poll) poll = setInterval(refreshNet, 2000);
  }

  async function applyNet(): Promise<void> {
    netError = '';
    const fixed = nicAddrs().find((a) => a.dynamic === false);
    const warn = nMode !== 'static' && fixed
      ? `Maskinen har i dag fast IP ${fixed.ip}. Findes der ingen DHCP-server på nettet, mister den forbindelsen, til den gamle opsætning er gendannet.\n\n` : '';
    const msg = dnsOnly
      ? 'Gem DNS og værtsnavn?\n\nAdressen er uændret, så netkortet afbrydes normalt ikke. Beder siden alligevel om en bekræftelse, så tryk Bekræft.'
      : warn + (nMode === 'dhcp'
      ? 'Skift til DHCP?\n\nAdressen bestemmes af routeren og kan ændre sig. Du får 90 sekunder til at åbne siden på den nye adresse og trykke Bekræft — ellers gendannes den gamle opsætning.'
      : `Skift til ${MODE_TEXT[nMode]} med ${nIp}/${nPrefix}?\n\nDu får 90 sekunder til at åbne siden på ${nIp} og trykke Bekræft — ellers gendannes den gamle opsætning automatisk.`);
    if (!await ask(msg, { danger: true })) return;
    netBusy = true;
    try {
      net = await api<NetState>('PUT', '/api/system/config/network', {
        interface: nIface, mode: nMode, ip: nMode === 'dhcp' ? '' : nIp, prefix: nMode === 'dhcp' ? 0 : Number(nPrefix),
        gateway: nMode === 'static' || nMode === 'dhcp_fallback' ? nGateway : '', dns: dnsEditable(net?.backend, nMode) ? dnsList() : [], hostname: nHost,
        fallback_after: Number(nFallback),
      });
      startPolling();
    } catch (e) {
      netError = (e as Error).message;
    } finally {
      netBusy = false;
    }
  }
  // Kontrollen før bekræftelse (DRI-10): ved et problem kræves et aktivt valg ("bekræft alligevel")
  let netAck = $state(false);
  const netNeedsAck = $derived(needsAck(net?.checks));
  $effect(() => { if (net?.state !== 'waiting_confirm') netAck = false; });
  async function confirmNet(): Promise<void> {
    netBusy = true;
    try {
      net = await api<NetState>('POST', '/api/system/config/network/confirm', confirmBody(net?.checks, netAck));
      netError = '';
      await refresh();
    } catch (e) {
      netError = (e as Error).message;
    } finally {
      netBusy = false;
    }
  }
  async function revertNet(): Promise<void> {
    netBusy = true;
    try {
      net = await api<NetState>('POST', '/api/system/config/network/revert');
      startPolling();
    } catch (e) {
      netError = (e as Error).message;
    } finally {
      netBusy = false;
    }
  }
  onDestroy(() => { if (poll) clearInterval(poll); });

  async function saveTrends(): Promise<void> {
    saving = true;
    saveError = '';
    saved = '';
    try {
      // Kortere opbevaring af nedsamplet historik sletter data: vis serverens skøn og bed om bekræftelse
      let confirmed = false;
      if (cfg && rollupLowered(cfg.trends, { min: Number(rollupMin), hour: Number(rollupHour) })) {
        const impact = await get<RollupImpact>(`/api/system/config/trends/impact?rollup_10m_days=${Number(rollupMin)}&rollup_hour_days=${Number(rollupHour)}`);
        const text = rollupDeleteText(impact);
        if (text) {
          if (!await ask(text)) return;
          confirmed = true;
        }
      }
      const t = await api<Config['trends']>('PUT', '/api/system/config/trends',
        { retention_days: Number(retention), flush_s: Number(flush), energy_days: Number(energy),
          rollup_10m_days: Number(rollupMin), rollup_hour_days: Number(rollupHour), confirm_rollup_delete: confirmed });
      if (cfg) cfg.trends = t;
      fillForm(t);
      saved = 'Gemt — gælder straks.';
    } catch (e) {
      saveError = (e as Error).message;
    } finally {
      saving = false;
    }
  }
  // ---- Betroede proxyer (klientens IP): kun fra dem læses X-Real-IP/X-Forwarded-For
  interface ProxySeen { peer: string; x_real_ip: string; x_forwarded_for: string; peer_trusted: boolean; peer_is_loopback: boolean; real_ip_trusted: boolean | null;
    real_ip_private: boolean; forwarded_hops: number; last_hop_trusted: boolean | null; client_ip: string }
  interface ProxyState { trusted: string; effective: string[]; default: string; overridden: boolean; seen: ProxySeen }
  let proxy = $state<ProxyState | null>(null);
  let proxyText = $state('');
  let proxyError = $state('');
  let proxySaved = $state('');
  let proxyBusy = $state(false);

  async function loadProxy(): Promise<void> {
    try {
      proxy = await get<ProxyState>('/api/system/config/proxy');
      proxyText = proxy.overridden ? proxy.trusted : '';
    } catch (e) { proxyError = (e as Error).message; }
  }
  async function saveProxy(): Promise<void> {
    proxyBusy = true; proxyError = ''; proxySaved = '';
    try {
      proxy = await api<ProxyState>('PUT', '/api/system/config/proxy', { trusted: proxyText });
      proxyText = proxy.overridden ? proxy.trusted : '';
      proxySaved = 'Gemt — gælder straks.';
    } catch (e) { proxyError = (e as Error).message; } finally { proxyBusy = false; }
  }
  // Der ser ud til at ligge en ekstra proxy foran: X-Forwarded-For har mindst to led, og adressen nginx så (X-Real-IP = sidste led) er
  // en privat adresse, der ikke er betroet. En direkte klient har kun ét led (nginx tilføjer sin egen adresse).
  const frontProxyHint = $derived(!!proxy && proxy.seen.peer_is_loopback && proxy.seen.forwarded_hops >= 2
    && proxy.seen.real_ip_trusted === false && proxy.seen.last_hop_trusted === false && proxy.seen.real_ip_private);

  // ---- Genstart (v1.8.0): SCADA-tjenesten eller hele maskinen. Serveren udfører den via en root-hjælper.
  interface PowerState { enabled: boolean; pending: boolean; last: { action: string; by: string; ts: number } | null }
  let power = $state<PowerState | null>(null);
  let powerError = $state('');
  let restarting = $state<'' | 'restart' | 'reboot'>('');
  let restartNote = $state('');

  async function loadPower(): Promise<void> {
    try { power = await get<PowerState>('/api/system/power'); } catch (e) { powerError = (e as Error).message; }
  }
  async function doPower(action: 'restart' | 'reboot'): Promise<void> {
    powerError = '';
    const what = action === 'reboot' ? 'hele maskinen' : 'SCADA-tjenesten';
    const text = action === 'reboot'
      ? 'Genstart hele maskinen?\n\nSiden er utilgængelig i ca. 1–2 minutter, mens maskinen starter. Har du lige ændret IP-adressen, så åbn den nye adresse bagefter.'
      : 'Genstart SCADA-tjenesten?\n\nSiden er utilgængelig i et øjeblik. Maskinen og PLC\'erne røres ikke.';
    if (!(await ask(text, { ok: 'Genstart', danger: true }))) return;
    try {
      await api('POST', '/api/system/power', { action });
    } catch (e) {
      powerError = (e as Error).message;
      return;
    }
    restarting = action;
    restartNote = `Genstarter ${what} …`;
    void waitForServer(action === 'reboot');
  }
  /** Vent til serveren er væk og kommet tilbage (eller er uændret efter et stykke tid), og genindlæs så siden. */
  async function waitForServer(isReboot: boolean): Promise<void> {
    const started = Date.now();
    let wentDown = false;
    await new Promise((r) => setTimeout(r, 4000));
    while (Date.now() - started < 6 * 60_000) {
      let up = false;
      try { up = (await fetch('/api/health', { cache: 'no-store' })).ok; } catch { up = false; }
      if (!up) { wentDown = true; restartNote = isReboot ? 'Maskinen starter … (kan tage et par minutter)' : 'SCADA-tjenesten starter …'; }
      else if (wentDown || Date.now() - started > (isReboot ? 45_000 : 20_000)) { location.reload(); return; }
      await new Promise((r) => setTimeout(r, 2000));
    }
    restarting = '';
    powerError = 'Serveren svarede ikke inden for 6 minutter — tjek maskinen, eller åbn den nye IP-adresse, hvis du har ændret den.';
  }
  onMount(() => { void refresh(); void loadPower(); void loadProxy(); });
</script>

<section class="panel">
  <div class="row" style="justify-content: space-between">
    <h2>Konfiguration</h2>
    <button onclick={refresh} disabled={busy}>{busy ? 'Henter …' : 'Opdatér'}</button>
  </div>
  <p class="muted small">Visning af hvor data ligger, hvor meget der skrives, og hvilket netværk maskinen kører på. Netværk (IP, subnet, gateway, DNS) og placering af data kan sættes herfra i et senere trin — alle indstillinger samles på denne side, så de kan indtastes færdige og anvendes samlet.</p>
  {#if error}<div class="error">{error}</div>{/if}
</section>

{#if cfg}
  <section class="panel">
    <h3>Lagring</h3>
    <p>Datamappe: <code>{cfg.storage.path}</code></p>
    {#if cfg.storage.disk}
      {@const d = cfg.storage.disk}
      <p>Disk: <strong>{fmtBytes(d.free)}</strong> ledig af {fmtBytes(d.total)} ({Math.round((d.used / d.total) * 100)} % brugt)</p>
      {#if d.free < 200 * 1024 * 1024 || d.free / d.total < 0.05}
        <div class="notice warn"><strong>Lav ledig plads.</strong> Kør på maskinen som root: <code>scada-maint status</code> og derefter
          <code>scada-maint emergency</code> (tørkørsel) / <code>scada-maint emergency --yes</code>. Se Manual › System.</div>
      {/if}
    {/if}
    <table class="grid">
      <thead><tr><th>Fil / mappe</th><th class="num">Størrelse</th></tr></thead>
      <tbody>
        {#each cfg.storage.files as f (f.name)}<tr><td><code>{f.name}</code></td><td class="num">{fmtBytes(f.size)}</td></tr>{/each}
        {#each cfg.storage.folders as f (f.name)}<tr><td><code>{f.name}/</code></td><td class="num">{fmtBytes(f.size)}</td></tr>{/each}
      </tbody>
    </table>
  </section>

  <section class="panel">
    <h3>Trend-historik og skrivning til disken</h3>
    <p>{fmtNum(cfg.trends.samples)} gemte værdier for {cfg.trends.tags} tags · opbevares i {cfg.trends.retention_days} dage (energi: {cfg.trends.energy_days} dage) · skrives samlet hvert {cfg.trends.flush_s} s.</p>
    {#if cfg.trends.write}
      {@const w = cfg.trends.write}
    <p>Siden tjenesten startede ({fmtUp(w.uptime_s)} siden): <strong>{fmtNum(w.rows)}</strong> rækker i {fmtNum(w.flushes)} skrivninger.
      {#if w.rows_per_day !== null}Overslag: <strong>ca. {fmtNum(w.rows_per_day)} rækker</strong> og {fmtNum(w.flushes_per_day ?? 0)} skrivninger pr. døgn.
      {:else}<span class="muted">Overslag pr. døgn vises efter 10 minutters drift.</span>{/if}</p>
    {/if}
    <h4>Indstillinger</h4>
    <form class="settings" onsubmit={(e) => { e.preventDefault(); saveTrends(); }}>
      <label>Opbevaring af historik (dage)
        <input type="number" bind:value={retention} min={cfg.trends.limits.retention_days.min} max={cfg.trends.limits.retention_days.max} step="1" />
      </label>
      <label>Skriveinterval (sekunder)
        <input type="number" bind:value={flush} min={cfg.trends.limits.flush_s.min} max={cfg.trends.limits.flush_s.max} step="1" />
      </label>
      <label>Opbevaring af energi (dage)
        <input type="number" bind:value={energy} min={cfg.trends.limits.energy_days.min} max={cfg.trends.limits.energy_days.max} step="1" />
      </label>
      <label>Opbevaring af 10-minuts-historik (dage)
        <input type="number" bind:value={rollupMin} min={cfg.trends.limits.rollup_10m_days.min} max={cfg.trends.limits.rollup_10m_days.max} step="1" />
      </label>
      <label>Opbevaring af 1-times-historik (dage)
        <input type="number" bind:value={rollupHour} min={cfg.trends.limits.rollup_hour_days.min} max={cfg.trends.limits.rollup_hour_days.max} step="1" />
      </label>
      <div class="row">
        <button class="primary" type="submit" disabled={saving || !dirty}>{saving ? 'Gemmer …' : 'Gem'}</button>
        {#if dirty}<button type="button" onclick={() => cfg && fillForm(cfg.trends)}>Fortryd</button>{/if}
        {#if saved && !dirty}<span class="muted small">{saved}</span>{/if}
        {#if cfg.trends.overridden && !dirty && !saved}<span class="muted small">Værdierne er sat her (overstyrer standarden fra serverens opsætning).</span>{/if}
      </div>
      {#if saveError}<div class="error">{saveError}</div>{/if}
      <p class="muted small">Et længere skriveinterval giver færre skrivninger til disken, men ved strømsvigt kan op til så mange sekunder af de nyeste værdier gå tabt. Rå historik ældre end opbevaringstiden rulles op i baggrunden til 10-minuts- og 1-times-værdier (min, max, gennemsnit, antal) og slettes først bagefter, så toppe ses i lange grafer; de nedsamplede værdier opbevares så længe, som der er valgt her. Ældre historik slettes hver time.</p>
      {#if cfg.trends.rollup}
        {@const ru = cfg.trends.rollup}
        <p class="muted small">Nedsampling: {ru.complete === null ? 'ikke kørt endnu' : ru.complete ? 'à jour' : `rest ${fmtUp(ru.lag_s ?? 0)}`}
          · {fmtNum(ru.rows_10m ?? 0)} 10-minuts- og {fmtNum(ru.rows_1h ?? 0)} 1-times-rækker{#if ru.bytes_10m !== null || ru.bytes_1h !== null} (ca. {fmtBytes((ru.bytes_10m ?? 0) + (ru.bytes_1h ?? 0))}){/if}
          {#if ru.errors} · {ru.errors} fejl siden start{/if}</p>
        {#if ru.last_error}<div class="error">Nedsampling fejler: {ru.last_error}</div>{/if}
      {/if}
    </form>
    <h4>Placering af trend-databasen</h4>
    <p>Ligger i: <code>{cfg.trends.storage.path}</code></p>
    {#if cfg.trends.storage.warning}<div class="notice warn">{cfg.trends.storage.warning}</div>{/if}
    <form class="settings" onsubmit={(e) => { e.preventDefault(); moveDb(moveDir.trim()); }}>
      <label>Flyt til mappe (under {cfg.trends.storage.roots.join(' eller ')})
        <input bind:value={moveDir} placeholder="/mnt/ssd/scada" disabled={moving} />
      </label>
      <div class="row">
        <button class="primary" type="submit" disabled={moving || !moveDir.trim()}>{moving ? 'Flytter …' : 'Flyt databasen'}</button>
        {#if cfg.trends.storage.configured}<button type="button" onclick={() => moveDb('')} disabled={moving}>Tilbage til datamappen</button>{/if}
      </div>
      {#if moveDone}<span class="muted small">{moveDone}</span>{/if}
      {#if moveError}<div class="error">{moveError}</div>{/if}
      <p class="muted small">Brug en USB-SSD i stedet for SD-kortet til historikken. Monter disken først, og opret mappen én gang på maskinen med
        <code>sudo install -d -o scada -g scada -m 0750 /mnt/ssd/scada</code>. Historikken kopieres og kontrolleres, før den tages i brug;
        den gamle fil bliver liggende som <code>trends.db.moved</code>. Mangler disken ved en genstart, starter SCADA'en alligevel med en tom database i datamappen og viser en advarsel her.</p>
    </form>
    <p class="muted small">Rækkerne er ca. 20–40 byte hver; SQLite skriver desuden journal (WAL), så den faktiske skrivning til flash er et par gange større. Er datamappen på et SD-kort, så flyt den til en USB-SSD ved mange tags.</p>
  </section>

  <section class="panel">
    <h3>Netværk</h3>
    {#if !cfg.network.available}
      <div class="notice">{cfg.network.error || 'Netværksstatus er ikke tilgængelig'}</div>
    {/if}
    <p>Værtsnavn: <strong>{cfg.network.hostname}</strong>
      {#if cfg.network.gateway} · Gateway: <strong>{cfg.network.gateway}</strong>{/if}
      {#if cfg.network.dns.length} · DNS: <strong>{cfg.network.dns.join(', ')}</strong>{/if}</p>
    {#if cfg.network.interfaces.length}
      <table class="grid">
        <thead><tr><th>Netkort</th><th>Link</th><th>MAC</th><th>IPv4-adresser</th></tr></thead>
        <tbody>
          {#each cfg.network.interfaces as n (n.name)}
            <tr>
              <td><code>{n.name}</code></td><td>{n.state || '—'}</td><td><code>{n.mac || '—'}</code></td>
              <td>{#each n.addresses as a, i}{i ? ', ' : ''}<strong>{a.ip}</strong>{a.prefix !== null ? `/${a.prefix}` : ''}{:else}ingen{/each}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    {/if}
    <h4>Netværksopsætning</h4>
    {#if !net?.enabled}
      <div class="notice">
        {#if net?.disabled_reason === 'no_backend'}
          <strong>Maskinens netværkssystem understøttes ikke.</strong> Understøttet: <strong>NetworkManager</strong> (Raspberry Pi OS) og <strong>ifupdown</strong>
          (<code>/etc/network/interfaces</code>, Debian/Ubuntu-servere og VM'er). Tjek med <code>systemctl is-active NetworkManager</code> og <code>ls /etc/network/interfaces</code>;
          <code>cat /var/lib/hypervisionplc-scada-net/capabilities</code> viser, hvad installationen fandt.
        {:else}
          <strong>Netværkshjælperen er ikke installeret.</strong> Installér en opdatering via <em>System › Opdatering</em> (den kører installationen), eller kør <code>install.sh</code> fra opdateringspakken som root. Tjek derefter
          <code>ls /var/lib/hypervisionplc-scada-net</code> — filen <code>enabled</code> skal findes.
        {/if}
      </div>
    {:else}
      <p class="muted small">Netværkssystem: <strong>{net.backend === 'ifupdown' ? 'ifupdown (/etc/network/interfaces)' : 'NetworkManager'}</strong>
        {#if net.dhcp_available === false} · <strong>ingen DHCP-klient installeret</strong> — kun Fast IP kan vælges (installér <code>dhcpcd-base</code> for DHCP — siden opdateres selv inden for et halvt minut){/if}</p>
      {#if net.watchdog && !net.watchdog.stale && net.watchdog.mode !== 'static'}
        <p class="small">DHCP-vagt: <strong>{net.watchdog.message}</strong>
          {#if net.watchdog.state === 'searching'} ({net.watchdog.fails}{net.watchdog.mode === 'dhcp_fallback' ? ` af ${net.watchdog.threshold}` : ''} kontroller uden svar){/if}</p>
      {/if}
      {#if net.busy || ['confirmed', 'reverted', 'failed', 'stalled'].includes(net.state)}
        <div class="notice" class:warn={net.state === 'waiting_confirm'}>
          <strong>{STATE_TEXT[net.state] ?? net.state}</strong>{net.message ? ` — ${net.message}` : ''}
          {#if net.state === 'waiting_confirm'}
            <p>Du har <strong>{left} sekunder</strong>.
              {#if net.target && net.target.mode !== 'dhcp'}Åbn siden på <a href="http://{net.target.ip}/">http://{net.target.ip}/</a> og tryk <em>Bekræft</em>.{:else}Find maskinens nye adresse (routerens liste) og tryk <em>Bekræft</em> derfra.{/if}
              Trykker du ikke, gendannes den gamle opsætning.</p>
            {#if net.checks}
              <ul class="netchecks" aria-label="Kontrol af det nye netværk">
                {#each checkLines(net.checks) as l}
                  <li class:bad={l.ok === false} class:good={l.ok === true}><span class="mark" aria-hidden="true">{l.ok === true ? '✓' : l.ok === false ? '✗' : '–'}</span> {l.text}</li>
                {/each}
              </ul>
              {#if netNeedsAck}
                <p class="error">Kontrollen fandt problemer: {net.checks.problems.join('; ')}. Bekræfter du alligevel, kan maskinen miste forbindelsen til nettet eller til PLC'erne — tryk hellere <em>Fortryd nu</em>.</p>
                <label class="ack"><input type="checkbox" bind:checked={netAck} /> Jeg har forstået det og vil bekræfte alligevel</label>
              {/if}
            {/if}
            <div class="row">
              <button class="primary" onclick={confirmNet} disabled={netBusy || (netNeedsAck && !netAck)}>{netNeedsAck ? 'Bekræft alligevel' : 'Bekræft'}</button>
              <button onclick={revertNet} disabled={netBusy}>Fortryd nu</button>
            </div>
          {/if}
        </div>
      {/if}
      {#if netError}<div class="error">{netError}</div>{/if}
      <form class="settings" onsubmit={(e) => { e.preventDefault(); applyNet(); }}>
        <label>Netkort
          <select bind:value={nIface} disabled={net.busy}>{#each cfg.network.interfaces as n (n.name)}<option value={n.name}>{n.name}</option>{/each}</select>
        </label>
        <label>Tilstand
          <select bind:value={nMode} disabled={net.busy}>
            <option value="dhcp" disabled={net.dhcp_available === false}>DHCP (adresse fra routeren)</option>
            <option value="static">Fast IP</option>
            <option value="dhcp_static" disabled={net.dhcp_available === false}>DHCP + fast IP som sekundær adresse</option>
            <option value="dhcp_fallback" disabled={net.dhcp_available === false}>DHCP, fast IP først efter N fejl</option>
          </select>
        </label>
        {#if nMode !== 'dhcp'}
          <label>IP-adresse <input bind:value={nIp} placeholder="192.168.1.50" disabled={net.busy} /></label>
          <label>Subnet-præfiks (24 = 255.255.255.0) <input type="number" min="8" max="30" bind:value={nPrefix} disabled={net.busy} /></label>
        {/if}
        {#if nMode === 'dhcp_fallback'}
          <label>Tag reserve-IP'en efter så mange kontroller uden DHCP-svar (à 30 sekunder)
            <input type="number" min="1" max="20" bind:value={nFallback} disabled={net.busy} />
          </label>
        {/if}
        {#if nMode === 'static' || nMode === 'dhcp_fallback'}
          <label>Gateway (valgfri) <input bind:value={nGateway} placeholder="192.168.1.1" disabled={net.busy} /></label>
        {/if}
        {#if dnsEditable(net.backend, nMode)}
          <label>DNS-servere (kommasepareret, højst 3){nMode === 'static' ? '' : ' — tom = fra DHCP'}
            <input bind:value={nDns} placeholder="192.168.1.1, 8.8.8.8" disabled={net.busy} />
          </label>
        {:else}
          <p class="muted small">DNS kommer fra DHCP-serveren. Vælg Fast IP for selv at angive DNS.</p>
        {/if}
        <label>Værtsnavn <input bind:value={nHost} placeholder="scada" disabled={net.busy} /></label>
        <div class="row"><button class="primary" type="submit" disabled={netBusy || net.busy || !nIface}>Anvend netværksopsætning</button></div>
        {#if dnsOnly}
          <p class="muted small">Adresse og gateway er uændret: DNS og værtsnavn gemmes med det samme, uden at netkortet afbrydes.</p>
        {:else}
          <p class="muted small">Opsætningen anvendes med det samme. Du har derefter {net.confirm_s} sekunder til at bekræfte fra den nye adresse — ellers gendannes den gamle automatisk, så du ikke låser dig ude.</p>
        {/if}
      </form>
    {/if}
  </section>

  <TimeConfig />

  <section class="panel">
    <h3>Betroede proxyer (klientens IP-adresse)</h3>
    <p class="muted small">Login-låsning, audit-log og IP-begrænsede API-nøgler bruger klientens adresse. Serveren læser den kun fra headerne
      <code>X-Real-IP</code> / <code>X-Forwarded-For</code>, når forbindelsen kommer fra en betroet proxy. Står der en ekstra proxy foran maskinen
      (fx en reverse proxy i en DMZ), skal dens adresse tilføjes her — ellers vises proxyens adresse i stedet for klientens. Loopback (nginx på maskinen) er altid betroet.
      Den ekstra proxy skal overskrive eller tilføje til <code>X-Forwarded-For</code> (aldrig sende klientens egen header uændret videre).</p>
    {#if proxy}
      <p>Serveren ser for <strong>denne</strong> forespørgsel: forbindelse fra <code>{proxy.seen.peer || '–'}</code>{proxy.seen.peer_trusted ? ' (betroet)' : ' (ikke betroet)'},
        X-Real-IP <code>{proxy.seen.x_real_ip || '–'}</code>{proxy.seen.real_ip_trusted === null ? '' : proxy.seen.real_ip_trusted ? ' (betroet)' : ' (ikke betroet)'},
        X-Forwarded-For <code>{proxy.seen.x_forwarded_for || '–'}</code> → klientens adresse: <strong>{proxy.seen.client_ip || '–'}</strong>.</p>
      {#if frontProxyHint}
        <div class="notice warn">Der ser ud til at ligge en ekstra proxy foran (<code>{proxy.seen.x_real_ip}</code>), som ikke er betroet. Tilføj den herunder, så de rigtige klientadresser kommer med i audit-loggen og login-låsningen.
          Proxyen skal enten <strong>overskrive</strong> <code>X-Forwarded-For</code> med klientens adresse (<code>proxy_set_header X-Forwarded-For $remote_addr;</code>) eller <strong>tilføje</strong> til den
          (<code>$proxy_add_x_forwarded_for</code>) — aldrig sende klientens egen header uændret videre, ellers kan adressen forfalskes.</div>
      {/if}
      <form class="settings" onsubmit={(e) => { e.preventDefault(); void saveProxy(); }}>
        <label>Betroede proxyer (IP eller net, adskilt med komma) — tom = standard ({proxy.default})
          <input bind:value={proxyText} placeholder="10.1.130.1, 10.2.0.0/16" disabled={proxyBusy} />
        </label>
        <div class="row"><button class="primary" type="submit" disabled={proxyBusy}>{proxyBusy ? 'Gemmer …' : 'Gem'}</button></div>
        <p class="muted small">Gælder nu: {proxy.effective.join(', ')}</p>
      </form>
      {#if proxySaved}<div class="notice" role="status">{proxySaved}</div>{/if}
    {/if}
    {#if proxyError}<div class="error">{proxyError}</div>{/if}
  </section>

  <section class="panel">
    <h3>Genstart</h3>
    <p class="muted small">Genstart SCADA-tjenesten (fx efter en ændring i opsætningen) eller hele maskinen (fx efter et skift til fast IP-adresse eller et systemopdatering).
      Tags, tegninger og brugere er gemt i databasen og påvirkes ikke. Kun admin.</p>
    {#if restarting}
      <div class="notice" role="status"><strong>{restartNote}</strong> Siden genindlæses af sig selv, når serveren svarer igen.</div>
    {:else if power && !power.enabled}
      <div class="notice warn">Genstart fra web er ikke installeret på denne maskine. Opdatér SCADA'en under <a href="#update">System › Opdatering</a>, eller genstart fra kommandolinjen
        (<code>sudo systemctl restart hypervisionplc-scada</code> / <code>sudo reboot</code>).</div>
    {:else}
      <div class="row">
        <button onclick={() => doPower('restart')} disabled={!power?.enabled || power?.pending}>Genstart SCADA-tjenesten</button>
        <button class="danger" onclick={() => doPower('reboot')} disabled={!power?.enabled || power?.pending}>Genstart maskinen</button>
      </div>
      {#if power?.last}<p class="muted small">Seneste bestilling: {power.last.action === 'reboot' ? 'maskinen' : 'SCADA-tjenesten'} af {power.last.by}, {new Date(power.last.ts * 1000).toLocaleString('da-DK')}.</p>{/if}
    {/if}
    {#if powerError}<div class="error">{powerError}</div>{/if}
  </section>
{/if}

<style>
  .notice.warn { border-left-color: #d9822b; }
  .netchecks { list-style: none; margin: .4rem 0; padding: 0; }
  .netchecks li { padding: .1rem 0; }
  .netchecks .mark { display: inline-block; width: 1.2em; text-align: center; font-weight: 700; }
  .netchecks li.good .mark { color: var(--ok, #2e8b57); }
  .netchecks li.bad { color: var(--alarm); font-weight: 600; }
  .ack { display: flex; gap: .5rem; align-items: center; margin: .4rem 0; }
  .settings { display: grid; gap: .5rem; max-width: 24rem; margin: .5rem 0; }
  .settings label { display: grid; gap: .15rem; font-size: .9rem; }
  .num { text-align: right; white-space: nowrap; }
  code { word-break: break-all; }
  table.grid { border-collapse: collapse; width: 100%; max-width: 48rem; }
  table.grid th, table.grid td { padding: .25rem .5rem; border-bottom: 1px solid var(--line); text-align: left; }
  table.grid th.num, table.grid td.num { text-align: right; }
</style>
