<script lang="ts">
  import { trapFocus } from './lib/focusTrap';
  import { onMount } from 'svelte';
  import { BUNDLE, isStale } from './lib/staleCheck';
  import { ApiError, get, onUnauthorized, post, roleAtLeast, type Alarm, type AlarmSummary, type Me, type PlcSummary } from './lib/api';
  import { AlarmWatcher, announcement, playAlarm, soundEnabled, unlockAudio } from './lib/alarmSound';
  import { clockTitle, formatClock, plcChip, shortName } from './lib/topbar';
  import { lockChip } from './lib/remoteLock';
  import { NAV_ICON, groupOf, navFor, navHref, pageFor } from './lib/nav';
  import { mayLeave } from './lib/leaveGuard';
  import { RELOGIN_EVENT, reloginOutcome } from './lib/sessionGuard';
  import Overview from './pages/Overview.svelte';
  import { LiveHandle } from './lib/liveHub';
  import Login from './pages/Login.svelte';
  import ChangePassword from './pages/ChangePassword.svelte';
  import AskDialog from './lib/AskDialog.svelte';
  import Lazy from './lib/Lazy.svelte';
  import { assist, refreshAssist, resetAssist } from './lib/assistStore.svelte';
  import { clearTurns } from './lib/assistTurns';
  import { confirmLogout, setPanelUi } from './lib/panelUi';
  import { initTheme } from './lib/theme.svelte';
  import ThemeChoice from './lib/ThemeChoice.svelte';
  import { enableKiosk, keepAwake, kioskActive, kioskRequested } from './lib/kiosk';


  let route = $state(location.hash.slice(1) || 'overview');
  let info = $state<{ version: string; build: string; source_url: string } | null>(null);
  const stale = $derived(isStale(BUNDLE, info));   // serveren er opdateret, men fanen kører den gamle side
  let me = $state<Me | null>(null);
  let checked = $state(false);
  let changingPassword = $state(false);
  // Udløbet session (401, UI-2): login vises som overlay OVEN PÅ siden, som ikke afmonteres — ugemt arbejde i editorerne overlever.
  // Første indlæsning uden session viser fortsat den almindelige login-side (`!me`).
  let sessionExpired = $state(false);
  let reloginNote = $state('');       // forklaring i overlayet (fx at en anden bruger loggede ind, men ugemte ændringer blev beholdt)
  let reloginKey = $state(0);         // ny nøgle = tomt login-felt (efter at en andens login er afvist)
  let reloginBusy = false;            // et login i overlayet behandles (spærrer for dobbelt behandling fra tjekket nedenfor)
  let pollStopped = $state(false);    // tjekket for login i en anden fane er stoppet (fx fordi en andens session ikke kunne lukkes igen)
  $effect(() => { if (!me) { sessionExpired = false; reloginNote = ''; } });
  $effect(() => { if (!sessionExpired) pollStopped = false; });
  let alarmSummary = $state<AlarmSummary>({ active: 0, unacked: 0, high: 0 });
  let alarmLive: LiveHandle | null = null;
  // NY-2: lyd (valgfri, pr. browser) og skærmlæser-besked ved en NY ukvitteret alarm; første liste efter sidens åbning er tavs
  const alarmWatcher = new AlarmWatcher();
  let liveNote = $state('');          // aria-live (polite)
  let liveAlert = $state('');         // aria-live (assertive): høj prioritet
  let announceTimer: ReturnType<typeof setTimeout> | undefined;
  // En aria-live-region oplæses kun, når teksten ÆNDRES: ryd først, og sæt teksten lidt efter, så to ens beskeder i træk begge læses
  function say(text: string, urgent: boolean): void {
    liveNote = '';
    liveAlert = '';
    clearTimeout(announceTimer);
    announceTimer = setTimeout(() => { if (urgent) liveAlert = text; else liveNote = text; }, 100);
  }
  function onNewAlarms(active: Alarm[], resend: boolean): void {
    if (resend) alarmWatcher.reset();   // listen er sendt igen pga. ændret synlighed: nyt udgangspunkt, ingen lyd for gamle alarmer
    const fresh = alarmWatcher.update(active);
    const note = announcement(fresh);
    if (!note) return;
    say(note.text, note.urgent);
    if (soundEnabled()) playAlarm(fresh);
  }
  $effect(() => {
    const unlock = (): void => { if (soundEnabled()) unlockAudio(); };   // autoplay-reglen: lyd kræver en brugerhandling først
    window.addEventListener('pointerdown', unlock);
    window.addEventListener('keydown', unlock);
    return () => { window.removeEventListener('pointerdown', unlock); window.removeEventListener('keydown', unlock); };
  });

  // Én let WebSocket til alarmklokken i toppen (abonnerer ikke på tags).
  $effect(() => {
    if (me && !me.must_change_password && !alarmLive) {
      alarmLive = new LiveHandle(() => {}, (p, c, err, known) => { livePlcs = p; liveUp = c; liveError = err ?? null; plcsKnown = !!known; });
      alarmLive.onAlarms = (s, active, resend) => { alarmSummary = s; onNewAlarms(active, resend === true); };
      alarmLive.subscribe([]);
    } else if (!me && alarmLive) {
      alarmLive.close();
      alarmLive = null;
      alarmSummary = { active: 0, unacked: 0, high: 0 };
      alarmWatcher.reset();
      livePlcs = {};
      plcsKnown = false;
      liveUp = true;
    }
  });
  // PLC-/forbindelsesstatus til topbaren (samme strøm som alarmklokken; 'liveUp' er sand indtil første forbindelsesforsøg er slået fejl)
  let livePlcs = $state<Record<string, PlcSummary>>({});
  let liveUp = $state(true);
  let plcsKnown = $state(false);                    // serveren har sendt PLC-status mindst én gang
  let liveError = $state<string | null>(null);     // serverens begrundelse, når live-forbindelsen afvises (fx for mange faner)
  const chip = $derived(plcChip(livePlcs, liveUp, liveError, plcsKnown));
  // NY-12: fjernbetjening spærret (manuelt eller lokal betjening) — neutral indikator med tekst, vises kun når noget er spærret
  const lock = $derived(lockChip(livePlcs));
  let now = $state(new Date());
  $effect(() => {
    if (!me || me.must_change_password) return;
    now = new Date();
    const t = setInterval(() => (now = new Date()), 1000);
    return () => clearInterval(t);
  });
  let error = $state('');

  // Hjælperen (LLM): knappen vises kun, når den er slået til og brugeren må spørge (operatør og op)
  $effect(() => {
    if (me && !me.must_change_password) {
      refreshAssist();
      const t = setInterval(refreshAssist, 60_000);
      return () => clearInterval(t);
    }
    resetAssist();
  });

  async function loadMe(): Promise<void> {
    try {
      me = await get<Me>('/api/auth/me');
      error = '';
    } catch (e) {
      me = null;
      if (!(e instanceof ApiError && e.status === 401)) error = (e as Error).message;
    } finally {
      checked = true;
    }
  }

  async function logout(): Promise<void> {
    try {
      await post('/api/auth/logout', {});
    } catch (e) {
      console.error('Logout fejlede:', e); // sessionen ryddes alligevel lokalt nedenfor
    }
    clearTurns();                       // hjælperens samtale må ikke følge med til næste bruger af fanen (SIK-11)
    me = null;
  }

  /** Nogen er logget ind igen i overlayet (`auto` = opdaget af tjekket nedenfor, dvs. et login i en ANDEN fane). */
  async function onRelogin(m: Me, auto = false): Promise<void> {
    if (!me || !sessionExpired || reloginBusy) return;
    reloginBusy = true;
    try {
      if (auto && reloginOutcome(me.username, m.username) === 'other') {
        // En anden fane har en anden bruger: bag ryggen på denne fane skiftes der hverken bruger eller spørges om noget
        reloginNote = `I en anden fane er der logget ind som ${m.username}. Log ind som ${me.username} her for at gemme dine ændringer — eller genindlæs siden for at skifte bruger (ugemte ændringer går tabt).`;
        return;
      }
      if (reloginOutcome(me.username, m.username) === 'same') {
        me = m;
        sessionExpired = false;
        reloginNote = '';
        window.dispatchEvent(new Event(RELOGIN_EVENT));     // editorerne rydder "sessionen er udløbet" og beder om at trykke Gem igen
        return;
      }
      // En anden bruger: rettigheder og tegninger kan være anderledes → genindlæs, men først efter en advarsel om ugemte ændringer
      const was = me.username;
      if (await mayLeave()) { clearTurns(); location.reload(); return; }
      // Brugeren vil beholde de ugemte ændringer: den nye session lukkes igen, og overlayet står, så den oprindelige bruger kan logge ind
      try {
        await post('/api/auth/logout', {});
      } catch (e) {
        console.error('Kunne ikke lukke den andens session igen:', e);
        pollStopped = true;               // ingen automatisk gentagelse mod en server, der ikke svarer
        reloginKey++;
        reloginNote = `${m.username} er logget ind, og sessionen kunne ikke lukkes igen (${(e as Error).message}). Siden har ugemte ændringer fra ${was}: log ind som ${was} for at gemme dem, eller genindlæs siden for at skifte bruger (ugemte ændringer går tabt).`;
        return;
      }
      reloginKey++;
      reloginNote = `Du loggede ind som ${m.username}, men siden har ugemte ændringer fra ${was}. Log ind som ${was} for at gemme dem — eller genindlæs siden for at skifte bruger (ugemte ændringer går tabt).`;
    } finally {
      reloginBusy = false;
    }
  }

  // Er sessionen i mellemtiden fornyet (login i en anden fane deler cookien)? Tjek hver 5. s, som standard med tiltagende pause (op til 60 s)
  // ved fejl; ingen tjek i en skjult fane, men straks når fanen vises eller får fokus igen. Kun samme bruger lukker overlayet af sig selv.
  $effect(() => {
    if (!sessionExpired || pollStopped) return;
    let delay = 5000;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;
    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = null;
      if (!stopped && !document.hidden) timer = setTimeout(check, delay);
    };
    const check = async () => {
      timer = null;
      try {
        await onRelogin(await get<Me>('/api/auth/me'), true);
        delay = 5000;
      } catch (e) {
        delay = Math.min(delay * 2, 60_000);   // stadig udløbet (401) eller serveren er væk: overlayet bliver stående
        if (!(e instanceof ApiError && e.status === 401)) console.warn('Tjek af session fejlede:', (e as Error).message);
      }
      schedule();
    };
    const wake = () => {
      if (document.hidden) return;
      delay = 5000;
      if (timer) clearTimeout(timer);
      void check();
    };
    document.addEventListener('visibilitychange', wake);
    window.addEventListener('focus', wake);
    schedule();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
      document.removeEventListener('visibilitychange', wake);
      window.removeEventListener('focus', wake);
    };
  });

  onMount(() => {
    const onHash = async () => {
      const next = location.hash.slice(1) || 'overview';
      // Skifter man side (ikke blot tegning inden for samme side), får en side med ugemte ændringer lov at spørge først
      if (pageFor(next, me?.role).id !== pageFor(route, me?.role).id && !(await mayLeave())) {
        history.replaceState(null, '', '#' + route);   // bliv: sæt adressen tilbage (udløser ikke hashchange)
        return;
      }
      route = next;
    };
    window.addEventListener('hashchange', onHash);
    onUnauthorized(() => { if (me) sessionExpired = true; });   // siden bliver stående; login vises som overlay
    loadMe();
    const checkVersion = () => get<{ version: string; build: string; source_url: string }>('/api/health')
      .then((h) => (info = h))
      // fx under genstart efter en opdatering: næste tjek prøver igen, og banneret afhænger kun af et gyldigt svar
      .catch((e) => console.error('Kunne ikke hente version:', e));
    checkVersion();
    // En fane kan stå åben over en opdatering: tjek serverens version jævnligt og når fanen får fokus igen
    const timer = setInterval(checkVersion, 60_000);
    const onVisible = () => { if (document.visibilityState === 'visible') checkVersion(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener('hashchange', onHash);
      document.removeEventListener('visibilitychange', onVisible);
      clearInterval(timer);
    };
  });

  const groups = $derived(navFor(me?.role));
  const current = $derived(pageFor(route, me?.role));
  const page = $derived(current.id);
  // Fire menupunkter i topbjælken (Drift, Opsætning, System, Bruger). En rullemenu åbner af sig selv når musen
  // føres hen over punktet og lukker lidt efter at den forlader det; klik/tryk og tastatur virker også (touch har ingen hover).
  // Menuen foldes ud OVER indholdet (skubber ikke tegningen ned). Den åbner KUN ved klik (ikke når musen føres hen over
  // den — Jan, v3.12.1) og lukkes ved nyt klik, valg, Escape eller klik udenfor.
  let openMenu = $state<string | null>(null);
  $effect(() => { void route; openMenu = null; });
  function showMenu(id: string): void {
    openMenu = id;
  }
  function onKey(e: KeyboardEvent): void {
    if (e.key === 'Escape' && openMenu) openMenu = null;
  }
  function onWindowClick(e: MouseEvent): void {
    if (openMenu && !(e.target as Element | null)?.closest?.('.menubar')) openMenu = null;
  }
  const ROLE_TXT: Record<string, string> = { viewer: 'viewer', operator: 'operatør', panel: 'driftpanel', engineer: 'tekniker', admin: 'admin' };
  const canEdit = $derived(roleAtLeast(me?.role, 'engineer'));
  // Driftpanel (fx en skærm i produktionen): kun drifttegningen. Først når adgangskoden er skiftet — før det vises
  // det almindelige skift-adgangskode-billede.
  const isPanel = $derived(me?.role === 'panel' && !me.must_change_password && !changingPassword);
  // Driftpanelet henter kun Overview ved start (UI-5). Alarmer og Trends hentes lidt efter, mens forbindelsen er der — en skærm på et ustabilt
  // net skal kunne åbne dem senere uden at hente dem dér. Mislykkes det, forsøger siden igen, når den åbnes (Lazy prøver flere gange).
  $effect(() => {
    if (!isPanel) return;
    const t = setTimeout(() => {
      for (const load of [() => import('./pages/Alarms.svelte'), () => import('./pages/Trends.svelte')]) {
        load().catch((e) => console.warn('Forhåndshentning af en side fejlede (hentes igen ved brug):', e));
      }
    }, 3000);
    return () => clearTimeout(t);
  });
  // Driftpanelet må åbne Alarmer (kvittering) og Trends fra genvejene i tegningen; rettighederne håndhæves i backend
  // BET-7: store klikflader (44 px) i hele panelvisningen — også i dialoger uden for <main> (klassen sidder på <body>)
  $effect(() => {
    setPanelUi(isPanel);
    return () => setPanelUi(false);
  });
  // BET-7: på driftpanelet kræver "Log ud" en bekræftelse (Annullér har fokus, Esc annullerer); andre roller logger ud som før
  async function logoutPanel(): Promise<void> {
    if (await confirmLogout(me?.role)) await logout();
  }
  // NY-10: natvisning pr. bruger (login-siden følger browserens seneste valg) og kiosk-tilstand for driftpanelet
  $effect(() => { initTheme(me?.username ?? ''); });
  const kiosk = $derived(kioskActive(me?.role, isPanel && kioskRequested(location.search)));
  $effect(() => {
    if (!kiosk) return;
    const off = enableKiosk();
    const awake = keepAwake();   // fail-soft: findes Wake Lock ikke, sker der intet
    return () => { off(); awake.stop(); };
  });
  const panelPage = $derived(isPanel && (page === 'alarms' || page === 'trends') ? page : null);
</script>

<svelte:window onkeydown={onKey} onclick={onWindowClick} />
{#snippet staleBanner()}
  <div class="stale" role="alert">
    <span><strong>SCADA er opdateret</strong> til v{info?.version} build {info?.build}, men denne side kører stadig v{BUNDLE.version} build {BUNDLE.build}. Genindlæs for at få de nye funktioner — gem dit arbejde først (fx i Tegn).</span>
    <button class="primary" onclick={() => location.reload()}>Genindlæs</button>
  </div>
{/snippet}
<!-- Installeret version yderst til højre i topmenuen og i driftpanelets hjørne (serverens; indtil den er hentet: sidens egen) -->
{#snippet version()}
  {@const v = info ?? BUNDLE}
  <span class="ver" title="HypervisionPLC SCADA v{v.version} build {v.build}">v{v.version}<span class="verbuild">{' · b'}{v.build}</span></span>
{/snippet}
{#snippet icon(name: string)}<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">{@html NAV_ICON[name]}</svg>{/snippet}

{#if isPanel && me}
  <!-- Driftpanel: kun drifttegningen — ingen topmenu, alarmklokke eller sidefod (kildekode-linket står i kolonnen) -->
  <main class="panel-mode" class:kiosk inert={sessionExpired}>
    <!-- Øverst til højre: alarmklokke og installeret version (også i kiosk); skifteknap til Dag/Nat kun uden kiosk -->
    <div class="corner">
      {#if !kiosk}<ThemeChoice variant="button" />{/if}
      <a href="#alarms" class="bell {alarmSummary.unacked ? 'unacked' : ''} {alarmSummary.high ? 'high' : alarmSummary.active ? 'medium' : ''}"
         title="{alarmSummary.active} aktive alarmer, {alarmSummary.unacked} ukvitterede, {alarmSummary.high} med høj prioritet"
         aria-label="Alarmer: {alarmSummary.active} aktive, {alarmSummary.unacked} ukvitterede, {alarmSummary.high} med høj prioritet">
        {@render icon('alarms')}<span class="count">{alarmSummary.active}</span><span class="unack" class:off={!alarmSummary.unacked}>· {alarmSummary.unacked} ny</span>
      </a>
      <span class="sr" role="status" aria-live="polite" aria-atomic="true">{liveNote}</span>
      <span class="sr" role="alert" aria-live="assertive" aria-atomic="true">{liveAlert}</span>
      {@render version()}
    </div>
    {#if stale}{@render staleBanner()}{/if}
    {#if error}<div class="error" role="alert">{error}</div>{/if}
    {#if panelPage === 'alarms'}
      <Lazy load={() => import('./pages/Alarms.svelte')} canAck={true} />
    {:else if panelPage === 'trends'}
      <Lazy load={() => import('./pages/Trends.svelte')} canEdit={false} {route} />
    {:else}
      <Overview {route} canOperate={true} panel {kiosk} role="panel" username={me?.username ?? ''} sourceUrl={info?.source_url ?? ''} onlogout={logoutPanel} />
    {/if}
  </main>
{:else}
<header inert={sessionExpired}>
  {#if me && !me.must_change_password}
    <nav class="menubar" aria-label="Hovedmenu">
      {#each groups as g}
        <div class="menu" class:open={openMenu === g.id} role="presentation">
          <button class="top" class:here={groupOf(page)?.id === g.id} aria-haspopup="true" aria-expanded={openMenu === g.id}
                  onclick={() => (openMenu === g.id ? (openMenu = null) : showMenu(g.id))}>{g.label}<span class="caret" aria-hidden="true"></span></button>
          {#if openMenu === g.id}
            <div class="drop" role="menu">
              {#each g.pages as p}
                <a href={navHref(p.id, location.hash.slice(1))} role="menuitem" class:active={page === p.id} aria-current={page === p.id ? 'page' : undefined}
                   onclick={() => (openMenu = null)}>{@render icon(p.icon)}<span>{p.label}</span></a>
              {/each}
            </div>
          {/if}
        </div>
      {/each}
    </nav>
    <span class="crumb"><span class="grp">{groupOf(page)?.label}</span> <span class="sep">›</span> <strong>{current.label}</strong></span>
    {#if lock}
      <span class="lockchip" role="status" aria-label="{lock.label}. {lock.title}" title={lock.title}>
        <svg class="ico sm" viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="1.5" /><path d="M8 11V8a4 4 0 0 1 8 0v3" /></svg><span class="ltext">{lock.label}</span>
      </span>
    {/if}
    <span class="spacer"></span>
    {#if assist.available && assist.canAsk}
      <button class="helper" class:on={assist.open} onclick={() => (assist.open = !assist.open)} aria-pressed={assist.open}
              title="Hjælper: spørg om anlægget eller SCADA'en (lokal LLM)">{@render icon('assist')}<span class="hname">Hjælper</span></button>
    {/if}
    <span class="plcchip {chip.level}" role="status" aria-label="PLC-status: {chip.label}" title={chip.title}>
      <span class="dot" aria-hidden="true"></span><span class="ctext">{chip.label}</span>
    </span>
    <span class="clock" role="timer" title={clockTitle(now)}>{formatClock(now)}</span>
    <a href="#alarms" class="bell {alarmSummary.unacked ? 'unacked' : ''} {alarmSummary.high ? 'high' : alarmSummary.active ? 'medium' : ''}"
       title="{alarmSummary.active} aktive alarmer, {alarmSummary.unacked} ukvitterede, {alarmSummary.high} med høj prioritet"
       aria-label="Alarmer: {alarmSummary.active} aktive, {alarmSummary.unacked} ukvitterede, {alarmSummary.high} med høj prioritet">
      {@render icon('alarms')}<span class="count">{alarmSummary.active}</span><span class="prio" class:off={!alarmSummary.high}>▲ {alarmSummary.high} høj</span><span class="unack" class:off={!alarmSummary.unacked}>· {alarmSummary.unacked} ny</span>
    </a>
    <!-- NY-2: nye alarmer læses op af skærmlæsere (ikke kun farve og blink) -->
    <div class="sr" role="status" aria-live="polite" aria-atomic="true">{liveNote}</div>
    <div class="sr" role="alert" aria-live="assertive" aria-atomic="true">{liveAlert}</div>
    <!-- AGPL-3.0 §13: link til kildekoden altid synligt -->
    <a class="src" href={info?.source_url ?? 'https://github.com/Jangreenlarsen/HypervisionPLC-SCADA'} target="_blank" rel="noopener"
       title="Fri software under AGPL-3.0{info ? ` · v${info.version} build ${info.build}` : ''}">AGPL<span class="srcfull"> · kildekode</span></a>
    <nav class="menubar" aria-label="Brugermenu">
      <div class="menu user" class:open={openMenu === 'user'} role="presentation">
        <button class="top" aria-haspopup="true" aria-expanded={openMenu === 'user'} title="{me.username} · rolle: {ROLE_TXT[me.role] ?? me.role}"
                onclick={() => (openMenu === 'user' ? (openMenu = null) : showMenu('user'))}>
          {@render icon('user')}<span class="name">{shortName(me.username) || 'Bruger'}</span><span class="caret" aria-hidden="true"></span>
        </button>
        {#if openMenu === 'user'}
          <div class="drop right" role="menu">
            <p class="who-line"><strong>{me.username}</strong> <span class="role">· {ROLE_TXT[me.role] ?? me.role}</span></p>
            <ThemeChoice />
            <a href="#manual" role="menuitem" class:active={page === 'manual'} onclick={() => (openMenu = null)}>{@render icon('manual')}<span>Manual</span></a>
            <button role="menuitem" onclick={() => { openMenu = null; changingPassword = true; }}>{@render icon('key')}<span>Skift adgangskode</span></button>
            <button role="menuitem" onclick={() => { openMenu = null; logout(); }}>{@render icon('logout')}<span>Log ud</span></button>
            <p class="about">HypervisionPLC SCADA{#if info}<br />v{info.version} build {info.build}{/if}</p>
          </div>
        {/if}
      </div>
    </nav>
    {@render version()}
  {:else}
    <span class="brand">HypervisionPLC SCADA</span>
    <span class="spacer"></span>
    <a class="src" href={info?.source_url ?? 'https://github.com/Jangreenlarsen/HypervisionPLC-SCADA'} target="_blank" rel="noopener">AGPL · kildekode</a>
    {@render version()}
  {/if}
</header>


{#if me && !me.must_change_password && !isPanel && assist.available}<Lazy load={() => import('./lib/AssistPanel.svelte')} {route} {page} />{/if}

<!-- Åbent hjælper-panel: på brede skærme rykker indholdet til side (panelet må ikke dække fx Kvittér/Forklar) -->
<main class:with-assist={assist.open && assist.available} inert={sessionExpired}>
  {#if stale}{@render staleBanner()}{/if}
  {#if error}<div class="error" role="alert">{error}</div>{/if}
  {#if !checked}
    <p class="muted">Indlæser …</p>
  {:else if !me}
    <Login onlogin={(m) => (me = m)} />
  {:else if me.must_change_password || changingPassword}
    <ChangePassword
      forced={me.must_change_password}
      ondone={() => { changingPassword = false; loadMe(); }}
      oncancel={() => (changingPassword = false)}
    />
  {:else if page === 'schedules'}
    <Lazy load={() => import('./pages/Schedules.svelte')} />
  {:else if page === 'energy'}
    <Lazy load={() => import('./pages/Energy.svelte')} {canEdit} />
  {:else if page === 'reports'}
    <Lazy load={() => import('./pages/Reports.svelte')} />
  {:else if page === 'trends'}
    <Lazy load={() => import('./pages/Trends.svelte')} {canEdit} {route} />
  {:else if page === 'alarms'}
    <Lazy load={() => import('./pages/Alarms.svelte')} canAck={roleAtLeast(me.role, 'operator')} role={me.role} username={me.username} />
  {:else if page === 'draw'}
    <Lazy load={() => import('./pages/DrawEditor.svelte')} {route} />
  {:else if page === 'editor'}
    <Lazy load={() => import('./pages/Editor.svelte')} {route} />
  {:else if page === 'drawings'}
    <Lazy load={() => import('./pages/Drawings.svelte')} {canEdit} />
  {:else if page === 'tags'}
    <Lazy load={() => import('./pages/Tags.svelte')} {canEdit} />
  {:else if page === 'symboltest'}
    <Lazy load={() => import('./pages/SymbolTest.svelte')} />
  {:else if page === 'simulator'}
    <Lazy load={() => import('./pages/Simulator.svelte')} {route} />
  {:else if page === 'symbols'}
    <Lazy load={() => import('./pages/SymbolEditor.svelte')} {route} />
  {:else if page === 'plcs'}
    <Lazy load={() => import('./pages/Plcs.svelte')} isAdmin={me.role === 'admin'} />
  {:else if page === 'status'}
    <Lazy load={() => import('./pages/Status.svelte')} />
  {:else if page === 'notifications'}
    <Lazy load={() => import('./pages/Notifications.svelte')} />
  {:else if page === 'integration'}
    <Lazy load={() => import('./pages/Integrations.svelte')} />
  {:else if page === 'certificates'}
    <Lazy load={() => import('./pages/Certificates.svelte')} />
  {:else if page === 'audit'}
    <Lazy load={() => import('./pages/Audit.svelte')} />
  {:else if page === 'backup'}
    <Lazy load={() => import('./pages/Backup.svelte')} />
  {:else if page === 'assist'}
    <Lazy load={() => import('./pages/SystemAssist.svelte')} />
  {:else if page === 'update'}
    <Lazy load={() => import('./pages/Update.svelte')} />
  {:else if page === 'config'}
    <Lazy load={() => import('./pages/SystemConfig.svelte')} />
  {:else if page === 'manual'}
    <Lazy load={() => import('./pages/Manual.svelte')} {route} />
  {:else if page === 'users'}
    <Lazy load={() => import('./pages/Users.svelte')} {me} />
  {:else}
    <Overview {route} {canEdit} canOperate={roleAtLeast(me.role, 'operator')} role={me.role} username={me.username} />
  {/if}
</main>

{/if}

<!-- spørgsmål til brugeren (i stedet for browserens confirm/prompt, som Firefox kan blokere) -->
<AskDialog />

<!-- Sessionen er udløbet: login oven på siden (ikke i stedet for den), så ugemt arbejde ikke afmonteres. z-index under AskDialog (60) -->
{#if me && sessionExpired}
  <div class="relogin-backdrop">
    <div class="panel relogin" role="dialog" aria-modal="true" use:trapFocus tabindex="-1" aria-labelledby="relogin-title">
      <h2 id="relogin-title">Sessionen er udløbet</h2>
      <p class="muted">Log ind igen for at fortsætte. Siden bag dette vindue er uændret — ugemte ændringer er bevaret, og du kan trykke Gem, når du er logget ind.</p>
      {#if reloginNote}<div class="notice" role="alert">{reloginNote}</div>{/if}
      {#key reloginKey}<Login embedded username={me.username} onlogin={onRelogin} />{/key}
    </div>
  </div>
{/if}

<style>
  .stale { display: flex; align-items: center; gap: .8rem; flex-wrap: wrap; margin-bottom: .6rem; padding: .5rem .8rem; color: var(--note-text); background: var(--note-bg); border: 1px solid var(--note-line); border-radius: var(--radius); }
  .stale span { flex: 1; min-width: 14rem; }
  .relogin-backdrop { position: fixed; inset: 0; z-index: 50; background: rgba(24, 24, 24, .86); backdrop-filter: blur(8px); display: flex; align-items: flex-start; justify-content: center; padding: 14vh 16px 0; }
  .relogin { width: 100%; max-width: 400px; box-shadow: 0 8px 30px rgba(0, 0, 0, .35); }
  .relogin h2 { margin: 0 0 .4rem; }
  .relogin p { margin: 0 0 .75rem; }
  .relogin .notice { margin-bottom: .75rem; }
  /* Smal topbjælke (40 px) med fire menupunkter; rullemenuerne foldes ud over indholdet, så tegningen beholder pladsen */
  header {
    position: sticky; top: 0; z-index: 40;
    display: flex; align-items: center; gap: .6rem;
    height: 2.5rem; padding: 0 .6rem;
    background: var(--header-bg); color: #fff;
  }
  .brand { font-weight: 600; padding-left: .4rem; }
  .spacer { flex: 1; }
  .ico { width: 18px; height: 18px; flex: none; stroke: currentColor; fill: none; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  .menubar { display: flex; align-items: center; gap: .15rem; height: 100%; }
  .menu { position: relative; height: 100%; display: flex; align-items: center; }
  .menu.user { margin-left: .2rem; padding-left: .45rem; border-left: 1px solid #555; }
  .top {
    display: inline-flex; align-items: center; gap: .35rem; height: 2rem; padding: 0 .75rem;
    background: transparent; color: #eee; border: 1px solid transparent; border-radius: 4px; font: inherit; font-size: .95rem; cursor: pointer;
  }
  .top:hover, .menu.open .top { background: #575757; border-color: #777; color: #fff; }
  .top.here { box-shadow: inset 0 -2px 0 var(--accent); }
  .caret { width: 0; height: 0; border-left: 4px solid transparent; border-right: 4px solid transparent; border-top: 5px solid currentColor; opacity: .7; }
  .drop {
    position: absolute; top: 100%; left: 0; min-width: 13rem; padding: .35rem;
    background: var(--panel); color: var(--text); border: 1px solid var(--line); border-top: 0;
    border-radius: 0 0 var(--radius) var(--radius); box-shadow: 0 10px 28px rgba(0, 0, 0, .28);
    display: flex; flex-direction: column; gap: 1px;
  }
  .drop.right { left: auto; right: 0; min-width: 15rem; }
  .drop a, .drop button {
    display: flex; align-items: center; gap: .6rem; width: 100%; text-align: left;
    padding: .45rem .5rem; border-radius: var(--radius); color: var(--text); text-decoration: none;
    background: none; border: 0; font: inherit; cursor: pointer;
  }
  .drop a:hover, .drop button:hover { background: var(--panel-2); }
  .drop a.active { background: var(--accent-bg); color: #fff; }
  .drop .who-line { margin: .25rem .5rem .3rem; }
  .drop .role { color: var(--muted); }
  .drop .about { font-size: .75rem; color: var(--muted); margin: .4rem .5rem .2rem; border-top: 1px solid var(--line); padding-top: .4rem; }
  .crumb { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; font-size: .95rem; }
  .crumb .grp, .crumb .sep { color: #bbb; }
  .bell {
    display: inline-flex; align-items: center; gap: .35rem; white-space: nowrap;
    color: #ddd; text-decoration: none; padding: .15rem .55rem; border-radius: 4px; border: 1px solid #666; font-size: .9rem;
  }
  .helper {
    display: inline-flex; align-items: center; gap: .3rem; white-space: nowrap; background: transparent;
    color: #ddd; padding: .15rem .55rem; border-radius: 4px; border: 1px solid #666; font-size: .9rem; cursor: pointer;
  }
  .helper:hover { color: #fff; border-color: #999; }
  .helper.on { background: var(--accent-bg); color: #fff; border-color: var(--accent); }
  /* Faste pladser (tæller, høj, ny) med tabulartal: klokken har samme bredde med og uden ukvitterede/høje alarme, så topmenuen ikke flytter sig.
     De tomme pladser er usynlige (visibility), ikke fjernet — og læses ikke op (aria-label på klokken har tallene). */
  .bell .count { font-weight: 700; font-variant-numeric: tabular-nums; min-width: 2ch; text-align: right; }
  .bell .prio { font-weight: 700; font-size: .8rem; font-variant-numeric: tabular-nums; min-width: 5.4em; white-space: nowrap; }
  .bell .unack { font-variant-numeric: tabular-nums; min-width: 4.8em; white-space: nowrap; }
  .bell .off { visibility: hidden; }
  .sr { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
  .bell.medium { background: var(--warn-bg); color: #fff; border-color: var(--warn); }
  .bell.high { background: #c62828; color: #fff; border-color: #c62828; }
  .bell.unacked { animation: bell 1s steps(2, start) infinite; }
  @keyframes bell { to { opacity: .55; } }
  /* NY-12: neutral indikator (ISA-101: tekst + ikon, ikke alarmfarve). Står FØR afstandsstykket, så resten af topbjælken (og versionen yderst
     til højre) ikke flytter sig, når den kommer og går; ved smal skærm er det kun ikonet (teksten står i title/aria-label). */
  .lockchip { display: inline-flex; align-items: center; gap: .3rem; flex: none; white-space: nowrap; padding: .15rem .5rem; border-radius: 4px;
    border: 1px solid #aaa; color: #eee; font-size: .85rem; background: #4a4a4a; }
  .ico.sm { width: 14px; height: 14px; }
  @media (max-width: 940px) { .lockchip .ltext { display: none; } .lockchip { padding: .2rem .3rem; } }
  .plcchip {
    display: inline-flex; align-items: center; gap: .35rem; box-sizing: border-box; flex: none; width: 10rem; white-space: nowrap; overflow: hidden;
    padding: .15rem .5rem; border-radius: 4px; border: 1px solid #666; color: #ddd; font-size: .85rem;
  }
  .plcchip .dot { width: .6rem; height: .6rem; border-radius: 50%; flex: none; background: #9a9a9a; }
  .plcchip .ctext { overflow: hidden; text-overflow: ellipsis; }
  .plcchip.ok .dot { background: #4caf50; }
  .plcchip.warn { background: var(--warn-bg); border-color: var(--warn); color: #fff; }
  .plcchip.warn .dot { background: #fff; }
  .plcchip.error { background: #c62828; border-color: #c62828; color: #fff; font-weight: 600; }
  .plcchip.error .dot { background: #fff; }
  .clock { flex: none; width: 4.4rem; text-align: center; white-space: nowrap; color: #ddd; font-size: .9rem; font-variant-numeric: tabular-nums; }
  /* Topbaren skal være på én linje med versionen yderst til højre, og brødkrummen (op til 'Opsætning › Ugeprogrammer', ca. 195 px)
     må ikke afkortes (målt 981-1600 px): jo smallere skærm, jo mere krymper — PLC-chippen bliver en prik (titlen og aria-label bærer
     teksten) og ' · kildekode' skjules under 1240 px; uret under 1060 px; brødkrummen under 980 px; brugernavnet under 800 px;
     Hjælper-teksten under 700 px */
  @media (max-width: 1240px) {
    .plcchip { width: auto; padding: .3rem; border-color: transparent; }
    .plcchip .ctext { display: none; }
    .plcchip.warn, .plcchip.error { border-color: transparent; background: transparent; }
    .plcchip.warn .dot { background: #f5a623; }
    .plcchip.error .dot { background: #ff4d4d; }
    .srcfull { display: none; }
  }
  @media (max-width: 1060px) { .clock { display: none; } }
  @media (max-width: 980px) { .crumb { display: none; } }
  @media (max-width: 800px) { .menu.user .name { display: none; } }
  @media (max-width: 700px) { .hname { display: none; } }
  .src { color: #bbb; font-size: .75rem; white-space: nowrap; }
  .menu.user .name { white-space: nowrap; }
  .ver { color: #bbb; font-size: .75rem; white-space: nowrap; font-variant-numeric: tabular-nums; }

  /* Ingen breddegrænse: SCADA bruges også på store kontrolrumsskærme */
  main { padding: .75rem 1rem 1rem; }
  main.panel-mode { padding: .5rem; position: relative; }
  /* Driftpanelet (og kiosk): alarmklokke og version fast øverst til højre over tegningen — flytter intet, når alarmer kommer og går */
  .corner { position: absolute; top: .75rem; right: .75rem; z-index: 7; display: flex; align-items: center; gap: .4rem; background: var(--header-bg); color: #fff; padding: .2rem .4rem; border-radius: var(--radius); box-shadow: 0 2px 8px rgba(0, 0, 0, .25); }
  .corner :global(.tbtn) { background: transparent; color: #eee; border-color: #666; padding: .15rem .5rem; font-size: .85rem; }
  .corner .bell { min-height: 44px; }
  main.panel-mode.kiosk { cursor: default; }
  @media (min-width: 1000px) { main.with-assist { margin-right: min(26rem, 100vw); } }
  @media (max-width: 640px) {
    main { padding: .75rem 16px; }
    header { padding: 0 .5rem; gap: .35rem; }
    .crumb, .menu.user .name, .srcfull, .caret, .hname { display: none; }   /* alle fire menupunkter, klokken og AGPL-linket skal være på én linje */
    .top { padding: 0 .4rem; font-size: .88rem; }
    .helper, .bell { padding: .15rem .35rem; }   /* plads til Hjælper-knappen: versionen skal stadig stå yderst til højre */
    .bell .prio { display: none; }   /* smal visning: prioriteten står i title/aria-label (plads til versionen yderst til højre) */
    .menubar { gap: 0; }
    .menu.user { margin-left: 0; padding-left: .25rem; }
    .plcchip { width: auto; padding: .3rem; border-color: transparent; }
    .plcchip .ctext { display: none; }
    .plcchip.warn, .plcchip.error { border-color: transparent; background: transparent; }
    .plcchip.warn .dot { background: #f5a623; }
    .plcchip.error .dot { background: #ff4d4d; }
    .src, .ver { font-size: .7rem; }
    .verbuild { display: none; }
  }
</style>
