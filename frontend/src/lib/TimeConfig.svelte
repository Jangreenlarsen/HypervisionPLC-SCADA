<script lang="ts">
  // System › Konfiguration › Tid (TID-3): tidsserver (chrony), tidszone og PLC'ernes ur. Kun admin (siden er admin-only).
  import { onDestroy, onMount } from 'svelte';
  import { ask } from './ask';
  import { api, get } from './api';
  import {
    APPLY_TEXT, addressDirty, addressUsage, bulkSummary, canRestore, configDirty, confirmUseScada, fmtAge, fmtOffsetMs, fmtOffsetS, parseList, plcClockLevel, plcClockText, suggestNets,
    type PlcBulkResult, type PlcNtp, type PlcNtpChange, type TimeConfigValues, type TimePlcRow, type TimeStatus,
  } from './timeConfig';

  let st = $state<TimeStatus | null>(null);
  let zones = $state<string[]>([]);
  let error = $state('');
  let busy = $state(false);
  let filled = false;

  // formular (opstrøms servere og net som tekst, så de kan skrives frit)
  let fServers = $state('');
  let fOnly = $state(false);
  let fAck = $state(false);
  let fServe = $state(false);
  let fAllow = $state('');
  let fEmergency = $state(false);
  let fZone = $state('');
  let saving = $state(false);
  let saveError = $state('');

  // alarmindstillinger
  let aEnabled = $state(true);
  let aDrift = $state(5);
  let aSaving = $state(false);
  let aError = $state('');
  let aSaved = $state('');
  let aFilled = false;

  // SCADA's adresse set fra PLC'erne (bag NAT)
  let adrField = $state('');
  let adrSaving = $state(false);
  let adrError = $state('');
  let adrSaved = $state('');
  let adrFilled = false;

  // PLC'er
  let persist = $state(true);
  let plcBusy = $state<Record<string, boolean>>({});
  let plcError = $state('');
  let results = $state<Record<string, PlcNtpChange>>({});
  let bulk = $state<PlcBulkResult[] | null>(null);
  let bulkBusy = $state(false);
  let measuring = $state(false);

  let timer: ReturnType<typeof setInterval> | undefined;
  let fast: ReturnType<typeof setInterval> | undefined;

  const form = $derived<TimeConfigValues>({ servers: parseList(fServers), only_servers: fOnly && parseList(fServers).length > 0, serve: fServe, allow: parseList(fAllow), emergency: fEmergency && fServe, timezone: fZone });
  const needsAck = $derived(form.emergency && !!st && st.clock.rtc_ack_needed);
  const dirty = $derived(!!st && configDirty(form, st.config));
  const zoneList = $derived(fZone && !zones.includes(fZone) ? [fZone, ...zones] : zones);
  const suggested = $derived(st ? suggestNets(st.plcs, parseList(fAllow)) : []);
  const srv = $derived(st?.server ?? null);
  const apply = $derived(st?.apply ?? null);

  function fill(cfg: TimeConfigValues): void {
    fServers = cfg.servers.join(', ');
    fOnly = cfg.only_servers;
    fAck = false;
    fServe = cfg.serve;
    fAllow = cfg.allow.join(', ');
    fEmergency = cfg.emergency;
    fZone = cfg.timezone;
  }

  async function load(refresh = false): Promise<void> {
    try {
      st = await get<TimeStatus>(`/api/system/time${refresh ? '?refresh=1' : ''}`);
      error = '';
      if (!filled) { fill(st.config); filled = true; }
      if (!adrFilled) { adrField = st.scada_address; adrFilled = true; }
      if (!aFilled) { aEnabled = st.alarm.enabled; aDrift = st.alarm.drift_s; aFilled = true; }
      setFast(st.apply.busy);
    } catch (e) {
      error = (e as Error).message;
    }
  }
  // mens en anmodning venter på hjælperen, spørges oftere (som netværket)
  function setFast(on: boolean): void {
    if (on && !fast) fast = setInterval(() => { void load(); }, 2000);
    if (!on && fast) { clearInterval(fast); fast = undefined; }
  }

  async function measure(): Promise<void> {
    measuring = true;
    try { await load(true); } finally { measuring = false; }
  }

  async function save(): Promise<void> {
    saveError = '';
    const parts: string[] = [];
    if (form.only_servers) parts.push('Debians pool-servere og DHCP-leverede kilder slås fra i chrony.conf — kun de angivne servere bruges. Kan ingen af dem nås, står maskinen uden tidskilde.');
    if (form.serve) parts.push(`SCADA tilbyder tid til ${form.allow.join(', ')} (UDP 123 — en eventuel firewall skal åbnes)`);
    if (form.emergency) parts.push('SCADA\'s eget ur bruges som nødkilde, når der ikke er nogen tidsserver. Et forkert ur spredes så til PLC\'erne.');
    if (st && form.timezone !== st.config.timezone) parts.push(`Tidszonen sættes til ${form.timezone} på maskinen (SCADA\'en bruger den efter en genstart af tjenesten).`);
    if (!await ask(`Gem og anvend tidsopsætningen?\n\nchrony genstartes (et øjeblik uden tidstjeneste).${parts.length ? '\n\n' + parts.join('\n') : ''}`)) return;
    saving = true;
    try {
      st = await api<TimeStatus>('PUT', '/api/system/time', { ...form, emergency_ack: fAck });
      fill(st.config);
      setFast(st.apply.busy);
    } catch (e) {
      saveError = (e as Error).message;
    } finally {
      saving = false;
    }
  }

  async function saveAlarm(): Promise<void> {
    aSaving = true; aError = ''; aSaved = '';
    try {
      st = await api<TimeStatus>('PUT', '/api/system/time/alarm', { enabled: aEnabled, drift_s: Number(aDrift) });
      aSaved = 'Gemt — gælder straks.';
    } catch (e) {
      aError = (e as Error).message;
    } finally {
      aSaving = false;
    }
  }

  async function saveAddress(): Promise<void> {
    adrSaving = true; adrError = ''; adrSaved = '';
    try {
      st = await api<TimeStatus>('PUT', '/api/system/time/scada-address', { address: adrField });
      adrField = st.scada_address;
      adrSaved = st.scada_address ? 'Gemt — bruges næste gang en PLC sættes til SCADA som tidsserver.' : 'Gemt — adressen udledes igen.';
    } catch (e) {
      adrError = (e as Error).message;
    } finally {
      adrSaving = false;
    }
  }

  function planned(row: TimePlcRow): { server: string; timezone: string; interval: number; source: string } {
    return { server: row.scada_address, timezone: 'SCADA\'s tidszone (' + (st?.clock.tz_scada ?? '') + ')', interval: 60, source: row.address_source };
  }

  async function useScada(row: TimePlcRow): Promise<void> {
    plcError = '';
    if (!await ask(confirmUseScada(row.name, row.clock?.ntp, planned(row), persist), { ok: 'Brug SCADA som tidsserver' })) return;
    plcBusy[row.key] = true;
    try {
      const res = await api<PlcNtpChange>('POST', `/api/system/time/plc/${encodeURIComponent(row.key)}/use-scada`, { persist });
      results[row.key] = res;
      await load(true);
    } catch (e) {
      plcError = `${row.name}: ${(e as Error).message}`;
    } finally {
      plcBusy[row.key] = false;
    }
  }

  async function restore(row: TimePlcRow, old: PlcNtp): Promise<void> {
    plcError = '';
    const text = `Sæt ${row.name} tilbage til den gamle tidsopsætning?\n\n${old.enabled ? 'NTP til' : 'NTP fra'}, server ${old.server}, tidszone ${old.timezone}, hver ${old.sync_interval_min} min.`;
    if (!await ask(text, { ok: 'Sæt tilbage' })) return;
    plcBusy[row.key] = true;
    try {
      await api('PUT', `/api/system/time/plc/${encodeURIComponent(row.key)}`, { ...old, persist });
      delete results[row.key];
      await load(true);
    } catch (e) {
      plcError = `${row.name}: ${(e as Error).message}`;
    } finally {
      plcBusy[row.key] = false;
    }
  }

  const eligible = $derived(st ? st.plcs.filter((p) => p.can_use_scada) : []);

  async function useScadaAll(): Promise<void> {
    plcError = '';
    bulk = null;
    const names = eligible.map((p) => p.name).join(', ');
    if (!await ask(`Lad alle PLC'er hente tid fra SCADA?\n\nBerørt: ${names}.\nHver PLC sættes til NTP med SCADA's adresse på dens net som server og SCADA's tidszone, hver 60. minut. PLC'er, der ikke kan (se årsagen i tabellen), springes over.`
      + (persist ? '\n\nOpsætningen gemmes også varigt på hver PLC.' : '\n\nOpsætningen gemmes IKKE varigt på PLC\'erne.'), { ok: 'Brug SCADA på alle' })) return;
    bulkBusy = true;
    try {
      const res = await api<{ results: PlcBulkResult[] }>('POST', '/api/system/time/plcs/use-scada', { persist });
      bulk = res.results;
      for (const r of res.results) if (r.ok && r.old && r.new) results[r.key] = r as PlcNtpChange;
      await load(true);
    } catch (e) {
      plcError = (e as Error).message;
    } finally {
      bulkBusy = false;
    }
  }

  async function restartService(): Promise<void> {
    if (!await ask('Genstart SCADA-tjenesten, så den nye tidszone gælder?\n\nSiden er utilgængelig i et øjeblik. Maskinen og PLC\'erne røres ikke.', { ok: 'Genstart', danger: true })) return;
    try {
      await api('POST', '/api/system/power', { action: 'restart' });
      error = 'SCADA-tjenesten genstarter … genindlæs siden om lidt.';
    } catch (e) {
      error = (e as Error).message;
    }
  }

  onMount(async () => {
    try { zones = (await get<{ timezones: string[] }>('/api/system/time/timezones')).timezones; } catch { /* listen er kun til valgfeltet; tidszonen kan stadig vises */ }
    await load(true);      // ved visning måles PLC'erne straks (serveren begrænser det til højst hvert 10. sekund)
    timer = setInterval(() => { if (document.visibilityState === 'visible') void load(); }, 30_000);
  });
  onDestroy(() => { clearInterval(timer); clearInterval(fast); });

  const levelText: Record<string, string> = { ok: 'i orden', warn: 'opmærksomhed', off: 'NTP fra', unknown: 'ukendt' };
  const trk = $derived(srv?.tracking ?? null);
  const pollText = (s: number): string => (s <= 0 ? 'ikke (slået fra)' : s < 45 ? `hvert ${Math.round(s)}. sekund` : Math.round(s / 60) === 1 ? 'hvert minut' : `hvert ${Math.round(s / 60)}. minut`);
</script>

<section class="panel" id="tid">
  <div class="row" style="justify-content: space-between">
    <h3>Tid</h3>
    <button onclick={measure} disabled={measuring}>{measuring ? 'Måler …' : 'Opdatér og mål PLC\'erne'}</button>
  </div>
  <p class="muted small">Alarmer, trends og ugeprogrammer bygger på maskinens ur, og PLC'erne skal have samme tid som SCADA. Maskinens tidstjeneste er <strong>chrony</strong>; den kan også
    tilbyde tid til anlægsnettet, så PLC'erne kan hente tid fra SCADA (UDP 123) — nyttigt på et anlæg uden internet.</p>
  {#if error}<div class="error">{error}</div>{/if}

  {#if st}
    {#if !st.enabled}
      <div class="notice warn"><strong>Tidshjælperen er ikke installeret.</strong> Installér en opdatering via <em>System › Opdatering</em>, eller kør <code>install.sh</code> som root. Så kan
        tidsserver og tidszone sættes herfra; PLC'ernes ur kan allerede ses og rettes nedenfor.</div>
    {/if}

    <h4>Maskinens ur</h4>
    <div class="facts" aria-label="Maskinens ur">
      <div class="fact"><span class="muted small">Synkroniseret</span>
        <strong class:bad={trk ? !trk.synced : srv?.ntp_synchronized === false}>{trk ? (trk.synced ? 'ja' : 'nej') : srv?.ntp_synchronized === true ? 'ja' : srv?.ntp_synchronized === false ? 'nej' : '—'}</strong>
        <span class="muted small">har været det siden start: {st.clock.synced_once ? 'ja' : 'nej'}</span></div>
      <div class="fact"><span class="muted small">Kilde</span>
        <strong>{trk ? (trk.local ? 'eget ur (nødkilde)' : trk.ref || '—') : '—'}</strong>
        <span class="muted small">stratum {trk?.stratum ?? '—'}</span></div>
      <div class="fact"><span class="muted small">Afvigelse fra kilden</span>
        <strong>{fmtOffsetMs(trk?.offset_s)}</strong>
        <span class="muted small">måling for {fmtAge(srv?.age_s)} siden</span></div>
      <div class="fact"><span class="muted small">Tilbyder tid</span>
        <strong>{srv ? (srv.serving ? 'ja' : 'nej') : '—'}</strong>
        <span class="muted small">{srv?.serving ? `${srv.clients ?? '—'} klient${srv.clients === 1 ? '' : 'er'} · ${srv.ntp_packets ?? '—'} forespørgsler` : 'ingen allow-regel'}</span></div>
    </div>
    {#if st.only_lost}
      <div class="notice warn"><strong>"Brug kun disse servere" er ikke længere aktiv i chrony.conf</strong> — pool-linjerne er sat tilbage (fx af en pakkeopgradering af chrony). Tryk <em>Gem og anvend</em> igen.</div>
    {/if}
    {#if !srv}
      <p class="muted small">Tidsserverens status mangler (hjælperen skriver den hvert 30. sekund; mangler den hele tiden, er opdateringen ikke installeret).</p>
    {:else}
      {#if !srv.chrony_installed}
        <div class="notice warn"><strong>chrony er ikke installeret.</strong> SCADA kan ikke tilbyde tid, og uret holdes kun korrekt, hvis maskinen har en anden tidstjeneste. Kør på maskinen
          <code>sudo apt install chrony</code> (kræver internet; et anlæg uden internet skal have pakken lagt ind på anden vis).{#if srv.timesyncd_active} Maskinen bruger i dag systemd-timesyncd — chrony erstatter den.{/if}</div>
      {:else if !srv.chrony_active}
        <div class="notice warn"><strong>chrony kører ikke.</strong> Se <code>systemctl status chrony</code> på maskinen.</div>
      {/if}
      {#if !srv.fresh}<div class="notice warn">Tidsserverens status er {fmtAge(srv.age_s)} gammel — hjælperen kører ikke, eller maskinen har været slukket.</div>{/if}
      {#if trk?.local}<div class="notice warn"><strong>SCADA bruger sit eget ur som tidskilde (nødkilde).</strong> Uret kan drive, og PLC'erne følger det. Find en rigtig tidskilde, så snart det er muligt.</div>{/if}
      {#if srv.serving && srv.firewall !== 'none'}
        <div class="notice warn">En aktiv firewall er set på maskinen ({srv.firewall}). Åbn UDP 123 fra PLC'ernes net, ellers når PLC'erne ikke tidsserveren — SCADA ændrer ikke firewallen selv.</div>
      {/if}
      {#if srv.effective_sources?.length}
        <p class="small">Kilder chrony bruger (efter <em>Brug kun disse servere</em>): {#each srv.effective_sources as e, i (e)}{i ? '; ' : ''}<code>{e}</code>{/each}</p>
      {/if}
      {#if srv.sources.length}
        <table class="grid" aria-label="Opstrøms tidskilder">
          <thead><tr><th class="st"></th><th>Kilde</th><th class="num">Stratum</th><th class="num">Svar (8 seneste)</th><th class="num">Afvigelse</th></tr></thead>
          <tbody>{#each srv.sources as s (s.address)}
            <tr><td class="st" title={s.state === '*' ? 'valgt kilde' : s.state === '+' ? 'bruges' : 'bruges ikke'}>{s.state === '*' ? '★' : s.state === '+' ? '+' : '·'}</td>
              <td><code>{s.address}</code></td><td class="num">{s.stratum ?? '—'}</td>
              <td class="num">{s.reach === null ? '—' : s.reach.toString(2).split('').filter((c) => c === '1').length}</td><td class="num">{fmtOffsetMs(s.offset_s)}</td></tr>
          {/each}</tbody>
        </table>
      {/if}
    {/if}

    <h4>Tidszone</h4>
    <p class="small">SCADA bruger <strong>{st.clock.tz_scada}</strong>
      · maskinen: <strong>{st.clock.tz_os ?? srv?.timezone ?? '—'}</strong>
      {#if st.clock.tz_saved && st.clock.tz_saved !== st.clock.tz_scada} · anvendt (gælder efter genstart): <strong>{st.clock.tz_saved}</strong>{/if}
      {#if st.clock.tz_wanted !== (st.clock.tz_saved ?? st.clock.tz_scada)} · ønsket, endnu ikke anvendt: <strong>{st.clock.tz_wanted}</strong>{/if}</p>
    {#if st.clock.tz_env}<div class="notice warn">Miljøvariablen <code>SCADA_TZ={st.clock.tz_env}</code> (i <code>/etc/hypervisionplc-scada.env</code>) overstyrer den anvendte tidszone for SCADA'en. Fjern den, hvis tidszonen skal styres herfra.</div>{/if}
    {#if st.clock.restart_needed}
      <div class="notice warn">Den anvendte tidszone ({st.clock.tz_saved}) gælder først for SCADA'en efter en genstart af tjenesten (ugeprogrammer, rapporter og eksport bruger {st.clock.tz_scada}, til den er genstartet).
        <div class="row"><button onclick={restartService}>Genstart SCADA-tjenesten</button></div></div>
    {:else if st.clock.tz_mismatch}
      <div class="notice warn">Maskinens tidszone ({st.clock.tz_os}) er en anden end SCADA'ens ({st.clock.tz_scada}). Vælg tidszonen nedenfor og gem — så sættes maskinen til den samme (og PLC'erne får den, når de sættes til at bruge SCADA).</div>
    {/if}

    <h4>Opsætning</h4>
    <form class="settings" onsubmit={(e) => { e.preventDefault(); void save(); }}>
      <label>Opstrøms tidsservere (værtsnavne eller IPv4, adskilt med komma; højst 8)
        <input bind:value={fServers} placeholder="tom = distributionens standard (Debians pool)" disabled={!st.enabled || saving} />
      </label>
      <p class="muted small hint">Angivne servere <em>foretrækkes</em> (<code>prefer</code>); Debians pool er reserve. Et anlæg uden internet: skriv den interne tidsserver her.</p>
      <label class="check"><input type="checkbox" bind:checked={fOnly} disabled={!st.enabled || saving || parseList(fServers).length === 0} /> Brug kun disse servere (Debians pool, DHCP-leverede kilder og servere overført fra systemd-timesyncd slås fra)</label>
      {#if fOnly && parseList(fServers).length > 0}
        <div class="notice warn small">Pool-, server- og sourcedir-linjerne i <code>/etc/chrony/chrony.conf</code> kommenteres ud (<code>#hv-disabled#</code>) og gendannes, når fluebenet fjernes — det slår også servere fra, der er overført fra systemd-timesyncd, og DHCP-leverede tidsservere. Efter genstarten ventes op til 25 s på en kilde; nås ingen, sættes den forrige opsætning tilbage. Kan ingen af de angivne servere nås, står maskinen uden tidskilde.</div>
      {/if}
      <label class="check"><input type="checkbox" bind:checked={fServe} disabled={!st.enabled || saving} /> Tilbyd tid til anlægsnettet (PLC'erne kan hente tid fra SCADA)</label>
      {#if fServe}
        <label>Net, der må hente tid (CIDR, adskilt med komma; højst 8)
          <input bind:value={fAllow} placeholder="192.168.1.0/24" disabled={!st.enabled || saving} />
        </label>
        {#if st.public_nets.length}
          <div class="notice warn small">{st.public_nets.join(', ')} er ikke private net. Åbner du UDP 123 mod offentlige adresser, kan SCADA misbruges til forstærkede angreb — tilbyd kun tid til anlægsnettet.</div>
        {/if}
        {#if suggested.length}
          <div class="row"><span class="muted small">PLC'ernes net:</span>
            {#each suggested as n (n)}<button type="button" class="small" onclick={() => { fAllow = [...parseList(fAllow), n].join(', '); }}>+ {n}</button>{/each}</div>
        {/if}
        <label class="check"><input type="checkbox" bind:checked={fEmergency} disabled={!st.enabled || saving} /> Brug SCADA's eget ur som nødkilde, når ingen tidsserver kan nås</label>
        {#if fEmergency}
          <div class="notice warn small">Kun for isolerede anlæg. Uden en rigtig tidskilde kan uret drive, og alle PLC'er følger så SCADA's ur — er SCADA's ur forkert fra start (fx en maskine uden batteri-ur), spredes den forkerte tid.
            Uden nødkilde tilbyder SCADA kun tid, når den selv er synkroniseret.</div>
          {#if needsAck}
            <div class="notice warn small"><strong>{st.clock.has_rtc ? 'En Raspberry Pi har kun batteri-ur med ekstra batteri — SCADA kan ikke se, om der sidder et.' : 'Maskinen har intet hardware-ur (RTC).'}</strong> Efter en strømafbrydelse kan den starte med et forkert ur (sidste nedlukning eller 1970) — og så følger alle PLC'er det, til en rigtig tidskilde er fundet.
              <label class="check"><input type="checkbox" bind:checked={fAck} /> Jeg har forstået det og vil bruge nødkilden alligevel</label></div>
          {/if}
        {/if}
      {/if}
      <label>Tidszone
        <select bind:value={fZone} disabled={!st.enabled || saving}>{#each zoneList as z (z)}<option value={z}>{z}</option>{/each}</select>
      </label>
      <div class="row">
        <button class="primary" type="submit" disabled={!st.enabled || saving || !dirty || apply?.busy || (needsAck && !fAck)}>{saving ? 'Gemmer …' : 'Gem og anvend'}</button>
        {#if dirty}<button type="button" onclick={() => st && fill(st.config)}>Fortryd</button>{/if}
      </div>
      {#if saveError}<div class="error">{saveError}</div>{/if}
    </form>
    {#if apply && apply.state !== 'idle'}
      <div class="notice" class:warn={apply.state === 'failed' || apply.state === 'stalled'} role="status">
        <strong>{APPLY_TEXT[apply.state] ?? apply.state}</strong>{apply.message ? ` — ${apply.message}` : ''}
        {#if apply.state === 'applied' && apply.chrony}<span class="muted small"> (chrony: {apply.chrony === 'ok' ? 'genstartet' : apply.chrony === 'unchanged' ? 'uændret' : apply.chrony}; tidszone: {apply.timezone === 'changed' ? 'ændret' : 'uændret'})</span>{/if}
      </div>
    {/if}

    <h4>PLC'ernes ur</h4>
    <p class="muted small">Måles {pollText(st.plc_poll_s)} via PLC'ens <code>/api/ntp</code>. Afvigelsen er PLC'ens ur minus SCADA's (svartiden er trukket fra); PLC'ens ur har kun sekund-opløsning, så tallet er ca. ±1 s.</p>
    <form class="settings" onsubmit={(e) => { e.preventDefault(); void saveAddress(); }}>
      <label>Adresse til PLC'erne (valgfri: SCADA's adresse set fra PLC'erne)
        <input bind:value={adrField} placeholder="tom = udled den fra ruten til PLC'en, fx 192.168.140.50" maxlength="47" disabled={adrSaving} />
      </label>
      <p class="muted small hint">Den adresse, PLC'erne skal bruge som NTP-server. Kun nødvendig, når SCADA står bag NAT eller en proxy, så PLC'erne ser en anden adresse end SCADA selv. IPv4-adresse eller værtsnavn.</p>
      <p class="small usage" role="status">{addressUsage(st.scada_address, st.plcs)}</p>
      <div class="row"><button class="primary" type="submit" disabled={adrSaving || !addressDirty(adrField, st.scada_address)}>{adrSaving ? 'Gemmer …' : 'Gem'}</button>
        {#if addressDirty(adrField, st.scada_address)}<button type="button" onclick={() => { adrField = st?.scada_address ?? ''; adrError = ''; }}>Fortryd</button>{/if}
        {#if adrSaved}<span class="muted small">{adrSaved}</span>{/if}</div>
      {#if adrError}<div class="error">{adrError}</div>{/if}
    </form>
    <div class="scroll">
      <table class="grid plc" aria-label="PLC'ernes ur">
        <thead><tr><th>PLC</th><th>Status</th><th>Server</th><th class="num">Afvigelse</th><th class="num">Sidst synk.</th><th>Handling</th></tr></thead>
        <tbody>
          {#each st.plcs as p (p.key)}
            {@const lvl = plcClockLevel(p.clock, st.alarm.drift_s)}
            <tr>
              <td data-label="PLC"><strong>{p.name}</strong><div class="muted small"><code>{p.key}</code></div></td>
              <td data-label="Status"><span class="lvl {lvl}">{levelText[lvl]}</span><div class="muted small">{plcClockText(p.clock)}{p.clock?.stale ? ' (gammel måling)' : ''}</div></td>
              <td data-label="Server og tidszone">{#if p.clock?.ntp}<code>{p.clock.ntp.server || '—'}</code><div class="muted small tz">{p.clock.ntp.timezone}</div>{:else}—{/if}</td>
              <td class="num" data-label="Afvigelse (PLC minus SCADA)" class:bad={lvl === 'warn' && p.clock?.synced}>{fmtOffsetS(p.clock?.offset_s)}{#if p.clock?.offset_discarded}<div class="muted small" title="Svartiden fra PLC'en var over 1 s: afvigelsen kan ikke måles pålideligt og tæller ikke i alarmer">kasseret (langsomt svar)</div>{/if}</td>
              <td class="num" data-label="Sidst synkroniseret">{p.clock?.synced ? fmtAge(p.clock.last_sync_age_s) : '—'}</td>
              <td class="act" data-label="Handling">
                <button onclick={() => useScada(p)} disabled={!p.can_use_scada || plcBusy[p.key] || bulkBusy} title={p.can_use_scada ? '' : p.why_not}>Brug SCADA som tidsserver</button>
                {#if !p.can_use_scada && p.why_not}<div class="muted small why">{p.why_not}</div>{/if}
                {#if results[p.key]}
                  {@const r = results[p.key]}
                  <div class="small res">{r.unchanged ? 'Allerede sat til SCADA.' : `Var: ${r.old.enabled ? 'NTP til' : 'NTP fra'}, ${r.old.server}, ${r.old.timezone}.`}
                    {#if !r.unchanged && canRestore(r.old)}<button class="small" onclick={() => restore(p, r.old)} disabled={plcBusy[p.key]}>Sæt tilbage</button>
                    {:else if !r.unchanged}<span class="muted">Den gamle opsætning var tom og kan ikke skrives tilbage.</span>{/if}
                    {#if r.warning}<div class="error">{r.warning}</div>{/if}
                    {#if !r.unchanged && r.persisted}<span class="muted">Gemt varigt på PLC'en.</span>{/if}</div>
                {/if}
              </td>
            </tr>
          {:else}
            <tr><td colspan="6" class="muted">Ingen PLC'er.</td></tr>
          {/each}
        </tbody>
      </table>
    </div>
    <div class="row">
      <button onclick={useScadaAll} disabled={bulkBusy || eligible.length === 0}>{bulkBusy ? 'Skriver …' : `Brug SCADA som tidsserver på alle (${eligible.length})`}</button>
      <label class="check inline"><input type="checkbox" bind:checked={persist} /> Gem også varigt på PLC'en</label>
    </div>
    {#if bulk}
      <div class="notice" role="status"><strong>Resultat: {bulkSummary(bulk)}.</strong>
        <ul class="bulk">{#each bulk.filter((r) => !r.ok) as r (r.key)}<li class="small"><code>{r.key}</code>: {r.message}</li>{/each}</ul></div>
    {/if}
    {#if plcError}<div class="error">{plcError}</div>{/if}
    <p class="muted small">Knappen kræver, at SCADA tilbyder tid til PLC'ens net, og at SCADA's ur er til at stole på. PLC'ens "save" gemmer hele dens konfiguration — fjern fluebenet, hvis der er andre ændringer på PLC'en, der ikke skal gemmes endnu.</p>

    <h4>Alarmer om PLC'ernes ur</h4>
    <form class="settings" onsubmit={(e) => { e.preventDefault(); void saveAlarm(); }}>
      <label class="check"><input type="checkbox" bind:checked={aEnabled} /> Alarmér, når en PLC's ur ikke er synkroniseret, eller afviger for meget</label>
      <label>Grænse for afvigelse (sekunder, 2–3600)
        <input type="number" min="2" max="3600" step="1" bind:value={aDrift} disabled={!aEnabled} />
      </label>
      <div class="row"><button class="primary" type="submit" disabled={aSaving || (aEnabled === st.alarm.enabled && Number(aDrift) === st.alarm.drift_s)}>{aSaving ? 'Gemmer …' : 'Gem'}</button>
        {#if aSaved}<span class="muted small">{aSaved}</span>{/if}</div>
      {#if aError}<div class="error">{aError}</div>{/if}
      <p class="muted small">Kun PLC'er med NTP slået til vurderes. Afvigelsen skal ses i to målinger i træk, og "ikke synkroniseret" i mindst 10 minutter — en PLC, der lige er genstartet, giver ingen alarm.</p>
    </form>
  {:else if !error}
    <p class="muted">Henter …</p>
  {/if}
</section>

<style>
  h4 { margin: 1rem 0 .3rem; font-size: .95rem; }
  .notice.warn { border-left-color: #d9822b; }
  .settings { display: grid; gap: .5rem; max-width: 26rem; margin: .5rem 0; }
  .settings label { display: grid; gap: .15rem; font-size: .9rem; }
  .settings label.check, label.check { display: flex; gap: .5rem; align-items: center; }
  label.check.inline { display: inline-flex; font-size: .9rem; margin-left: .5rem; }
  .hint { margin: -.25rem 0 0; }
  .usage { margin: 0; }
  .facts { display: grid; grid-template-columns: repeat(auto-fill, minmax(12.5rem, 1fr)); gap: .5rem; margin: .4rem 0; }
  .fact { border: 1px solid var(--line); background: var(--panel-2); border-radius: var(--radius); padding: .45rem .65rem; display: grid; gap: .1rem; }
  .fact strong { font-size: 1.05rem; overflow-wrap: anywhere; }
  .bad { color: var(--alarm); }
  .scroll { overflow-x: auto; max-width: 100%; }
  table.grid { border-collapse: collapse; width: 100%; max-width: 64rem; }
  table.grid th, table.grid td { padding: .3rem .5rem; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; }
  table.grid th.num, table.grid td.num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
  table.grid th.st, table.grid td.st { width: 1.5rem; text-align: center; padding-left: 0; padding-right: 0; }
  table.plc { table-layout: fixed; }
  table.plc th:nth-child(1) { width: 9rem; } table.plc th:nth-child(2) { width: 9rem; } table.plc th:nth-child(3) { width: 11rem; }
  table.plc th:nth-child(4) { width: 6rem; } table.plc th:nth-child(5) { width: 6rem; }
  table.plc td { overflow-wrap: anywhere; }
  .tz { font-size: .75rem; }
  .lvl { font-weight: 600; }
  .lvl.ok { color: var(--ok, #2e8b57); }
  .lvl.warn { color: var(--alarm); }
  .lvl.off, .lvl.unknown { color: var(--muted, #888); }
  .act button { max-width: 100%; }
  .why { margin-top: .2rem; }
  .res { margin-top: .3rem; }
  .bulk { margin: .3rem 0 0; padding-left: 1.2rem; }
  code { word-break: break-all; }
  /* smal skærm: hver PLC som et kort (ingen skjulte kolonner og ingen sidelæns rulning) */
  @media (max-width: 760px) {
    table.plc, table.plc tbody, table.plc tr, table.plc td { display: block; width: auto; }
    table.plc thead { display: none; }
    table.plc tr { border: 1px solid var(--line); border-radius: var(--radius); margin: .5rem 0; padding: .3rem .6rem; }
    table.plc td { border: 0; padding: .15rem 0; text-align: left; white-space: normal; }
    table.plc td::before { content: attr(data-label); display: block; font-size: .72rem; color: var(--muted, #888); }
    table.grid.plc td.num { text-align: left; }
  }
</style>
