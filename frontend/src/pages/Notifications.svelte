<script lang="ts">
  import { onMount } from 'svelte';
  import { get, post, put } from '../lib/api';
  import {
    CHANNEL_TEXT, ESC_MAX_STEPS, PRIORITY_TEXT, addStep, clearedMessage, describeDelay, describeTargets, PROVIDER_TEXT, SECURITY_TEXT, buildBody,
    formFrom, removeStep, validateForm,
    type Form, type NotifyState, type Priority, type Security, type TestResults,
  } from '../lib/notifications';

  let info = $state<NotifyState | null>(null);
  let form = $state<Form | null>(null);
  let busy = $state(false);
  let error = $state('');
  let saved = $state('');
  let testResult = $state<TestResults['results'] | null>(null);

  function apply(s: NotifyState): void {
    info = s;
    form = formFrom(s.config);
  }

  async function load(): Promise<void> {
    try {
      apply(await get<NotifyState>('/api/system/notifications'));
      error = '';
    } catch (e) {
      error = (e as Error).message;
    }
  }
  onMount(load);

  async function save(): Promise<void> {
    if (!form) return;
    const invalid = validateForm(form);
    if (invalid) { error = invalid; saved = ''; return; }      // (før noget sendes: en tom/ugyldig værdi må ikke blive NaN eller 0)
    busy = true; error = ''; saved = ''; testResult = null;
    try {
      const r = await put<NotifyState>('/api/system/notifications', buildBody(form));
      apply(r);
      saved = clearedMessage(r.secrets_cleared) || 'Gemt';
    } catch (e) {
      error = (e as Error).message;    // backendens præcise fejl (fx "Webhook kan ikke slås til uden en adresse")
    } finally {
      busy = false;
    }
  }

  async function test(): Promise<void> {
    busy = true; error = ''; saved = ''; testResult = null;
    try {
      const r = await post<NotifyState & TestResults>('/api/system/notifications/test', {});
      testResult = r.results;
      info = r;      // kun status og afsendelser — det, der er tastet i formularen uden at være gemt, bevares
    } catch (e) {
      error = (e as Error).message;
    } finally {
      busy = false;
    }
  }

  const when = (ts: number) => new Date(ts * 1000).toLocaleString('da-DK');
  const failing = $derived(info ? Object.entries(info.failing) : []);
  // formularen er ændret siden den gemte opsætning (eller en hemmelighed er tastet) — en prøvebesked bruger den GEMTE opsætning
  const dirty = $derived(!!form && !!info && JSON.stringify(buildBody(form)) !== JSON.stringify(buildBody(formFrom(info.config))));
</script>

<section class="panel">
  <h2>Notifikationer</h2>
  <p class="muted small">
    Få besked, når en alarm rejses eller ophører — som webhook (til Node-RED, Home Assistant, ntfy, Slack/Teams …) og/eller e-mail.
    Adresser, token og adgangskode er skriv-kun: de gemmes kun på serveren og vises aldrig igen. Flere alarmer inden for samletiden sendes som <em>én</em> besked.
  </p>
  {#if error}<div class="error" role="alert">{error}</div>{/if}
  {#each failing as [channel, message]}
    <div class="error" role="alert">{CHANNEL_TEXT[channel] ?? channel} kan ikke sendes: {message}</div>
  {/each}

  {#if form && info}
    <form class="grid" onsubmit={(e) => { e.preventDefault(); save(); }}>
      <label class="check"><input type="checkbox" bind:checked={form.enabled} disabled={busy} /> <strong>Send notifikationer</strong></label>
      <label>Hvilke alarmer
        <select bind:value={form.min_priority} disabled={busy}>
          {#each Object.entries(PRIORITY_TEXT) as [value, text]}<option {value}>{text}</option>{/each}
        </select>
      </label>
      <label class="check"><input type="checkbox" bind:checked={form.on_clear} disabled={busy} /> Send også når alarmen ophører</label>
      <label>Samletid (sekunder, 5–300)
        <input type="number" min="5" max="300" bind:value={form.batch_s} disabled={busy} />
      </label>

      <h3>Webhook</h3>
      <label class="check"><input type="checkbox" bind:checked={form.wh_enabled} disabled={busy} /> Slå webhook til</label>
      <label>Adresse {#if info.config.webhook.has_url}<span class="badge ok">sat · {info.config.webhook.host}</span>{:else}<span class="badge off">ikke sat</span>{/if}
        <input type="url" placeholder={info.config.webhook.has_url ? 'Skriv en ny adresse for at ændre den' : 'https://…'} bind:value={form.wh_url} disabled={busy} autocomplete="off" />
      </label>
      {#if info.config.webhook.has_url}<label class="check"><input type="checkbox" bind:checked={form.clear_url} disabled={busy} /> Fjern adressen</label>{/if}
      <label>Bearer-token (valgfrit) {#if info.config.webhook.has_token}<span class="badge ok">sat</span>{/if}
        <input type="password" placeholder={info.config.webhook.has_token ? 'Skriv et nyt token for at ændre det' : ''} bind:value={form.wh_token} disabled={busy} autocomplete="off" />
      </label>
      {#if info.config.webhook.has_token}<label class="check"><input type="checkbox" bind:checked={form.clear_token} disabled={busy} /> Fjern tokenet</label>{/if}

      <h3>E-mail</h3>
      <label class="check"><input type="checkbox" bind:checked={form.em_enabled} disabled={busy} /> Slå e-mail til</label>
      <label>Udbyder
        <select bind:value={form.em_provider} disabled={busy}>
          {#each Object.entries(PROVIDER_TEXT) as [value, text]}<option {value}>{text}</option>{/each}
        </select>
      </label>
      {#if form.em_provider === 'resend'}
        <label>Resend API-nøgle {#if info.config.email.has_resend_key}<span class="badge ok">sat</span>{:else}<span class="badge off">ikke sat</span>{/if}
          <input type="password" placeholder={info.config.email.has_resend_key ? 'Skriv en ny nøgle for at ændre den' : 're_…'} bind:value={form.em_resend_key} disabled={busy} autocomplete="off" />
        </label>
        {#if info.config.email.has_resend_key}<label class="check"><input type="checkbox" bind:checked={form.clear_resend_key} disabled={busy} /> Fjern nøglen</label>{/if}
        <p class="muted small">Resend sender via deres HTTPS-API (<span class="mono">api.resend.com</span>). Afsenderen skal være en adresse på et domæne, du har verificeret hos Resend.</p>
      {:else}
        <label>SMTP-server <input bind:value={form.em_host} placeholder="smtp.laces.dk" disabled={busy} /></label>
        <label>Port <input type="number" min="1" max="65535" bind:value={form.em_port} disabled={busy} /></label>
        <label>Sikkerhed
          <select bind:value={form.em_security} disabled={busy}>
            {#each Object.entries(SECURITY_TEXT) as [value, text]}<option {value}>{text}</option>{/each}
          </select>
        </label>
        <label>Brugernavn (valgfrit) <input bind:value={form.em_username} disabled={busy} autocomplete="off" /></label>
        <label>Adgangskode {#if info.config.email.has_password}<span class="badge ok">sat</span>{/if}
          <input type="password" placeholder={info.config.email.has_password ? 'Skriv en ny adgangskode for at ændre den' : ''} bind:value={form.em_password} disabled={busy} autocomplete="new-password" />
        </label>
        {#if info.config.email.has_password}<label class="check"><input type="checkbox" bind:checked={form.clear_password} disabled={busy} /> Fjern adgangskoden</label>{/if}
      {/if}
      <label>Afsender <input type="email" bind:value={form.em_sender} placeholder="scada@laces.dk" disabled={busy} /></label>
      <label>Modtagere (én pr. linje eller adskilt af komma)
        <textarea rows="3" bind:value={form.em_recipients} placeholder="jan@laces.dk" disabled={busy}></textarea>
      </label>

      <h3>Eskalering af ukvitterede alarmer</h3>
      <p class="muted small">
        Er en alarm stadig <strong>ikke kvitteret</strong> efter en tid, sendes der besked til næste modtager. Eskaleringen stopper straks ved kvittering,
        når alarmen går væk og når den udsættes. Den bruger de samme alarmer og kanaler som ovenfor (kræver <em>Send notifikationer</em>).
      </p>
      <label class="check"><input type="checkbox" bind:checked={form.esc_enabled} disabled={busy} /> <strong>Slå eskalering til</strong></label>
      <label>Standardventetid (minutter, hvis tagget ikke har en svartid)
        <input type="number" min="1" max="1440" bind:value={form.esc_default_delay} disabled={busy} />
      </label>
      {#each form.esc_steps as st, i (i)}
        <div class="step" data-testid="esc-step">
          <div class="step-head">
            <strong>Trin {i + 1}</strong>
            <button type="button" class="small" onclick={() => (form!.esc_steps = removeStep(form!.esc_steps, i))} disabled={busy}>Fjern</button>
          </div>
          <label>Ventetid (minutter; tom = tagets svartid)
            <input type="text" inputmode="numeric" pattern="[0-9]*" placeholder="svartid" bind:value={st.delay} disabled={busy} />
          </label>
          <label class="check"><input type="checkbox" bind:checked={st.webhook} disabled={busy} /> Send til webhook</label>
          <label>E-mail kun for dette trin (én pr. linje eller adskilt af komma)
            <textarea rows="2" bind:value={st.recipients} placeholder="vagt@laces.dk" disabled={busy}></textarea>
          </label>
          <p class="muted small">Sendes {describeDelay(st, i, form.esc_default_delay)} → {describeTargets(st)}.</p>
        </div>
      {/each}
      <div class="row">
        <button type="button" onclick={() => (form!.esc_steps = addStep(form!.esc_steps))} disabled={busy || form.esc_steps.length >= ESC_MAX_STEPS}>Tilføj trin</button>
        <span class="muted small">{form.esc_steps.length} af {ESC_MAX_STEPS} trin</span>
      </div>
      <label class="check"><input type="checkbox" bind:checked={form.esc_on_clear} disabled={busy} /> Send også en besked, når en eskaleret alarm er væk</label>
      <label>Gentag sidste trin hver (minutter, 0 = aldrig)
        <input type="number" min="0" max="1440" bind:value={form.esc_repeat_min} disabled={busy} />
      </label>
      <label>Højst antal gentagelser
        <input type="number" min="1" max="10" bind:value={form.esc_repeat_max} disabled={busy} />
      </label>
      <label>Loft: højst så mange eskaleringsbeskeder pr. time
        <input type="number" min="1" max="200" bind:value={form.esc_max_per_hour} disabled={busy} />
      </label>
      <p class="muted small">Alarmer, der forfalder samtidig, sendes som <em>én</em> besked pr. trin. Når loftet er nået, venter resten, til der igen er plads.</p>

      <div class="row">
        <button class="primary" type="submit" disabled={busy}>Gem</button>
        <button type="button" onclick={test} disabled={busy || dirty} title={dirty ? 'Gem først — prøvebeskeden bruger den gemte opsætning' : ''}>Send prøvebesked</button>
        {#if dirty}<span class="muted small">Ændringer er ikke gemt</span>{/if}
        {#if saved}<span class="muted small">{saved}</span>{/if}
      </div>
      <p class="muted small">Prøvebeskeden sendes med den <strong>gemte</strong> opsætning til de kanaler, der er slået til — tryk Gem først, hvis du har ændret noget.</p>
    </form>

    {#if testResult}
      <div class="notice">
        {#each Object.entries(testResult) as [channel, r]}
          <div><strong>{CHANNEL_TEXT[channel] ?? channel}:</strong> {r.ok ? 'sendt' : `fejlede — ${r.error}`}</div>
        {/each}
      </div>
    {/if}

    <h3>Status</h3>
    <p class="small muted">
      Sendt siden start: {Object.entries(info.sent).map(([c, n]) => `${CHANNEL_TEXT[c] ?? c} ${n}`).join(' · ')} ·
      mislykkede: {Object.entries(info.failed).map(([c, n]) => `${CHANNEL_TEXT[c] ?? c} ${n}`).join(' · ')} · venter: {info.queued}
      {#if info.dropped}· kasseret (kø fuld): {info.dropped}{/if}
    </p>
    {#if info.escalation_status}
      {@const es = info.escalation_status}
      <h3>Eskalering</h3>
      {#if es.problem}<div class="error" role="alert">{es.problem}</div>{/if}
      <p class="small muted" data-testid="esc-status">
        Venter på et trin: {es.waiting} · eskalerede alarmer siden start: {es.alarms} · beskeder: {es.messages} · mislykkede: {es.failed} ·
        ophørt-beskeder: {es.clears} · holdt tilbage af loftet: {es.deferred}{#if es.cancelled} · afbrudt: {es.cancelled}{/if}
      </p>
      {#if es.recent.length}
        <div class="table-wrap">
          <table class="esc-table">
            <thead><tr><th>Tid</th><th>Trin</th><th>Alarmer</th><th>Kanal</th><th>Resultat</th></tr></thead>
            <tbody>
              {#each es.recent as r}
                <tr>
                  <td class="small">{when(r.ts)}</td><td>{r.kind === 'clear' ? 'ophørt' : r.step}</td><td>{r.alarms}</td>
                  <td>{r.channels.map((c) => CHANNEL_TEXT[c] ?? c).join(' + ')}</td>
                  <td>{#if r.ok}<span class="badge ok">sendt</span>{:else}<span class="badge error">fejlede</span> <span class="small">{r.error}</span>{/if}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      {/if}
    {/if}
    <h3>Afsendelser</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Tid</th><th>Kanal</th><th>Resultat</th><th>Alarmer</th><th>Forsøg</th></tr></thead>
        <tbody>
          {#each info.deliveries as d}
            <tr>
              <td class="small">{when(d.ts)}{#if d.test} <span class="badge off">prøve</span>{/if}{#if d.escalation} <span class="badge off">eskalering</span>{/if}</td>
              <td>{CHANNEL_TEXT[d.channel] ?? d.channel}</td>
              <td>{#if d.ok}<span class="badge ok">sendt</span>{:else}<span class="badge error">fejlede</span> <span class="small">{d.error}</span>{/if}</td>
              <td>{d.alarms}</td><td>{d.attempts}</td>
            </tr>
          {:else}
            <tr><td colspan="5" class="muted">Intet er sendt endnu.</td></tr>
          {/each}
        </tbody>
      </table>
    </div>
  {:else if !error}
    <p class="muted">Henter …</p>
  {/if}
</section>

<style>
  .grid { display: grid; gap: 0.5rem; max-width: 36rem; }
  .grid label { display: grid; gap: 0.2rem; }
  .grid label.check { display: flex; gap: 0.4rem; align-items: center; }
  h3 { margin: 1rem 0 0.2rem; font-size: 1rem; }
  textarea { font: inherit; }
  /* et trin: fast ramme, så intet flytter sig, når tekster skifter */
  .step { display: grid; gap: 0.4rem; padding: 0.6rem 0.75rem; border: 1px solid var(--border, #c8ccd0); border-radius: 6px; }
  .step-head { display: flex; justify-content: space-between; align-items: center; min-height: 2rem; }
  .step input[type='text'] { width: 8rem; }
  .step p { margin: 0; min-height: 2.6em; }
  .esc-table th:nth-child(2), .esc-table td:nth-child(2), .esc-table th:nth-child(3), .esc-table td:nth-child(3) { width: 4.5rem; }
</style>
