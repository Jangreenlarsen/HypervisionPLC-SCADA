<script lang="ts">
  import { onDestroy, onMount, untrack } from 'svelte';
  import { ask as askUser } from '../lib/ask';
  import { get, patch, post, type LiveValue } from '../lib/api';
  import { formatValue } from '../lib/animate';
  import { SOURCE_LABEL, sourceKind } from '../lib/tagSource';
  import { usageText, type TagUsage } from '../lib/tagUsage';
  import { pickInList } from '../lib/multiPick';
  import { LiveHandle } from '../lib/liveHub';
  import { VIRTUAL_MIN, virtualWindow } from '../lib/virtualList';
  import { charCount, rationale, RATIONALE_MAX } from '../lib/tagAlarm';
  import { postStream } from '../lib/assist';
  import { assist } from '../lib/assistStore.svelte';

  let { canEdit = false }: { canEdit?: boolean } = $props();

  interface Tag {
    name: string; source: string; plc: string; description: string; unit: string;
    scale: number; offset: number; decimals: number | null; writable: boolean;
    min: number | null; max: number | null; confirm_write: boolean;
    alarm_hh: number | null; alarm_h: number | null; alarm_l: number | null; alarm_ll: number | null;
    alarm_deadband: number; alarm_delay_s: number; alarm_on: 'true' | 'false' | null;
    alarm_priority?: 'high' | 'medium' | 'low' | null;
    alarm_consequence?: string | null; alarm_action?: string | null; alarm_response_min?: number | null;
    trend: boolean; trend_interval_s: number; energy: 'counter' | 'power' | null; energy_factor: number;
    priority?: 'normal' | 'high';
  }
  interface EditForm {
    name: string; source: string; description: string; unit: string; scale: string; offset: string;
    decimals: string; writable: boolean; min: string; max: string; confirm_write: boolean;
    alarm_hh: string; alarm_h: string; alarm_l: string; alarm_ll: string; alarm_deadband: string;
    alarm_delay_s: string; alarm_on: '' | 'true' | 'false'; alarm_priority: '' | 'high' | 'medium' | 'low'; consequence: string; action: string; responseMin: string; trend: boolean; trend_interval_s: string;
    energy: '' | 'counter' | 'power'; energy_factor: string; priority: 'normal' | 'high';
  }
  interface Suggestion { name: string; source: string; datatype: string; description: string; exists: boolean; pick?: boolean;
    unit?: string; ai?: boolean }

  let tags = $state<Tag[]>([]);
  let plcKeys = $state<string[]>([]);
  let values = $state<Record<string, LiveValue>>({});
  let error = $state('');
  let form = $state({ name: '', source: '', unit: '', scale: '1', offset: '0', decimals: '', description: '' });
  let discoverPlc = $state('');
  let suggestions = $state<Suggestion[]>([]);
  let importResult = $state('');
  let edit = $state<EditForm | null>(null);
  let editError = $state('');

  const s = (v: number | null) => (v === null || v === undefined ? '' : String(v));

  function startEdit(t: Tag): void {
    editError = '';
    edit = {
      name: t.name, source: t.source, description: t.description, unit: t.unit, scale: String(t.scale),
      offset: String(t.offset), decimals: s(t.decimals), writable: t.writable, min: s(t.min), max: s(t.max),
      confirm_write: t.confirm_write,
      alarm_hh: s(t.alarm_hh), alarm_h: s(t.alarm_h), alarm_l: s(t.alarm_l), alarm_ll: s(t.alarm_ll),
      alarm_deadband: String(t.alarm_deadband ?? 0), alarm_delay_s: String(t.alarm_delay_s ?? 0), alarm_on: t.alarm_on ?? '', alarm_priority: t.alarm_priority ?? '',
      consequence: t.alarm_consequence ?? '', action: t.alarm_action ?? '', responseMin: s(t.alarm_response_min ?? null),
      trend: t.trend, trend_interval_s: String(t.trend_interval_s ?? 10),
      energy: t.energy ?? '', energy_factor: String(t.energy_factor ?? 1), priority: t.priority ?? 'normal',
    };
  }

  async function saveEdit(): Promise<void> {
    if (!edit) return;
    editError = '';
    try {
      // Tomme felter for min/max/decimaler betyder "ingen" — 0 er en gyldig værdi.
      const opt = (text: string, field: string) => (text.trim() === '' ? null : num(text, field));
      await patch(`/api/tags/${encodeURIComponent(edit.name)}`, {
        source: edit.source.trim(), description: edit.description.trim(), unit: edit.unit.trim(),
        scale: num(edit.scale, 'Skala'), offset: num(edit.offset, 'Offset'),
        ...(edit.decimals.trim() === '' ? {} : { decimals: num(edit.decimals, 'Decimaler') }),
        writable: edit.writable, min: opt(edit.min, 'Min'), max: opt(edit.max, 'Max'), confirm_write: edit.confirm_write,
        alarm_hh: opt(edit.alarm_hh, 'HH'), alarm_h: opt(edit.alarm_h, 'H'), alarm_l: opt(edit.alarm_l, 'L'),
        alarm_ll: opt(edit.alarm_ll, 'LL'), alarm_deadband: num(edit.alarm_deadband || '0', 'Dødbånd'),
        alarm_delay_s: num(edit.alarm_delay_s || '0', 'Forsinkelse'), alarm_on: edit.alarm_on || null,
        alarm_priority: edit.alarm_priority || null,
        ...rationale(edit),   // konsekvens/handling/svartid: tomt = null, fejl med feltets navn
        trend: edit.trend, trend_interval_s: num(edit.trend_interval_s || '10', 'Interval'),
        energy: edit.energy || null, energy_factor: num(edit.energy_factor || '1', 'Omregning til kWh'),
        // Prioritet gælder kun eksterne Modbus-tags; for interne sendes altid normal (serveren afviser høj)
        priority: sourceKind(edit.source) === 'intern' ? 'normal' : edit.priority,
      });
      edit = null;
      await refresh();
    } catch (e) {
      editError = (e as Error).message;
    }
  }

  // UI-4: serverens egen fejltekst vises (fx at abonnementet afvises ved over 2000 tags) i stedet for at værdierne bare forbliver 'unknown'
  let liveError = $state<string | null>(null);
  const live = new LiveHandle((changes) => (values = { ...values, ...changes }), (_p, _c, err) => { liveError = err ?? null; });

  // UI-4: lange lister tegnes som et vindue (kun rækkerne omkring det synlige), og kun disse tags abonneres på live — så et anlæg med
  // tusindvis af tags hverken fylder siden eller rammer serverens loft på 2000 tags pr. abonnement. Rækkerne har fast højde (se CSS).
  const ROW_H = 44;
  const virtual = $derived(tags.length > VIRTUAL_MIN);
  let tbodyEl = $state<HTMLElement | null>(null);
  let win = $state({ start: 0, end: 0, padTop: 0, padBottom: 0 });
  function measure(): void {
    if (!virtual) return;
    const offset = tbodyEl ? -tbodyEl.getBoundingClientRect().top : 0;
    const w = virtualWindow(tags.length, offset, window.innerHeight, ROW_H);
    if (w.start !== win.start || w.end !== win.end) win = w;
  }
  let frame = 0;
  const onScroll = (): void => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; measure(); }); };
  // mål igen, når listen eller dens tilstand ændres (nye tags, oprettelse, redigeringspanelet skubber listen ned)
  $effect(() => { void tags.length; void virtual; void tbodyEl; void edit; void error; untrack(measure); });
  const shown = $derived(virtual ? tags.slice(win.start, win.end) : tags);
  const firstIndex = $derived(virtual ? win.start : 0);
  // abonnér kun på de tegnede rækker (og på det tag, der redigeres)
  $effect(() => {
    const names = shown.map((t) => t.name);
    if (edit && !names.includes(edit.name)) names.push(edit.name);
    live.subscribe(names);
    // værdier for tags, der er scrollet ud, droppes (ellers vokser kortet med hver række, man har set — og en gammel værdi kunne vises igen)
    untrack(() => {
      const keep = new Set(names);
      if (Object.keys(values).some((k) => !keep.has(k))) values = Object.fromEntries(Object.entries(values).filter(([k]) => keep.has(k)));
    });
  });

  async function refresh(): Promise<void> {
    try {
      tags = await get<Tag[]>('/api/tags');
      if (canEdit) {
        plcKeys = (await get<{ key: string }[]>('/api/plcs')).map((p) => p.key);
        discoverPlc ||= plcKeys[0] ?? '';
      }
    } catch (e) {
      error = (e as Error).message;
    }
  }

  function num(text: string, field: string): number | undefined {
    if (text.trim() === '') return undefined;
    const n = Number(text.replace(',', '.'));
    if (!Number.isFinite(n)) throw new Error(`${field} skal være et tal`);
    return n;
  }

  async function create(): Promise<void> {
    error = '';
    try {
      const body: Record<string, unknown> = { name: form.name.trim(), source: form.source.trim() };
      if (form.unit.trim()) body.unit = form.unit.trim();
      if (form.description.trim()) body.description = form.description.trim();
      body.scale = num(form.scale, 'Skala');
      body.offset = num(form.offset, 'Offset');
      const dec = num(form.decimals, 'Decimaler');
      if (dec !== undefined) body.decimals = dec;
      await post('/api/tags', body);
      form = { name: '', source: '', unit: '', scale: '1', offset: '0', decimals: '', description: '' };
      await refresh();
    } catch (e) {
      error = (e as Error).message;
    }
  }

  // Fejl ved sletning vises lige under tagget (listen er lang — en fejl øverst på siden overses nemt, og tagget bare bliver stående)
  let deleteErrors = $state<Record<string, string>>({});
  // v3.35.0: et tag i brug kan slettes direkte — dialogen viser hvad der rammes, og serveren fjerner tagget og alle
  // henvisninger (bindinger, symbolopsætninger, ugeprogrammer, trendvisninger, API-nøgler) i én transaktion, med backup.
  async function remove(t: Tag): Promise<void> {
    const { [t.name]: _gone, ...rest } = deleteErrors;
    deleteErrors = rest;
    try {
      const u = await post<TagUsage>('/api/tags/usage', { names: [t.name] });
      const lines = usageText(u);
      const text = lines.length
        ? `Tagget ${t.name} bruges her:\n${lines.join('\n')}\n\nSlettes tagget, fjernes det også alle disse steder${u.symbols ? ' (symbolerne skal sættes op igen)' : ''}. `
          + `Der tages backup først (System › Backup).${u.history ? ' Historikken slettes.' : ''}`
        : `Slet tagget ${t.name}?${u.history ? ' Historikken slettes (der tages backup først).' : ''}`;
      if (!await askUser(text, { ok: lines.length ? 'Slet tag og henvisninger' : 'Slet', danger: true })) return;
      const r = await post<{ backup: string | null; history_failed: number }>('/api/tags/remove', { names: [t.name] });
      if (r.history_failed) deleteErrors = { ...deleteErrors, [t.name]: 'Tagget er slettet, men historikken kunne ikke slettes (se loggen)' };
      await refresh();
    } catch (e) {
      deleteErrors = { ...deleteErrors, [t.name]: (e as Error).message };
    }
  }

  // Flervalg (v4.7.0): afkryds tags, Shift+klik for et interval, og slet dem samlet (samme endpoint og transaktion)
  let selected = $state<string[]>([]);
  let lastPick = -1;
  let bulkError = $state('');
  let bulkBusy = $state(false);
  const names = $derived(tags.map((t) => t.name));
  const sel = $derived(selected.filter((n) => names.includes(n)));
  const allOn = $derived(names.length > 0 && sel.length === names.length);
  function pick(name: string, i: number, e: MouseEvent): void {
    selected = pickInList(names, sel, name, i, lastPick, e.shiftKey);
    lastPick = i;
  }

  async function removeSelected(): Promise<void> {
    const list = [...sel];
    if (!list.length) return;
    bulkError = '';
    try {
      const u = await post<TagUsage>('/api/tags/usage', { names: list });
      const lines = usageText(u);
      const what = list.length === 1 ? `tagget ${list[0]}` : `${list.length} tags`;
      const text = (lines.length
        ? `De valgte tags bruges her:\n${lines.join('\n')}\n\nSlettes ${what}, fjernes de også alle disse steder${u.symbols ? ' (symbolerne skal sættes op igen)' : ''}. `
          + `Der tages backup først (System › Backup).${u.history ? ' Historikken slettes.' : ''}`
        : `Slet ${what}?${u.history ? ' Historikken slettes (der tages backup først).' : ''}`)
        + (list.length > 1 ? `\n\n${list.slice(0, 12).join(', ')}${list.length > 12 ? ` … (+${list.length - 12})` : ''}` : '');
      if (!await askUser(text, { ok: lines.length ? `Slet ${list.length} tags og henvisninger` : `Slet ${list.length} tags`, danger: true })) return;
      bulkBusy = true;
      const r = await post<{ backup: string | null; history_failed: number }>('/api/tags/remove', { names: list });
      if (r.history_failed) bulkError = `Tagsene er slettet, men historikken for ${r.history_failed} kunne ikke slettes (se loggen)`;
      selected = [];
      lastPick = -1;
      await refresh();
    } catch (e) {
      bulkError = (e as Error).message;   // alt eller intet: intet er slettet
    } finally {
      bulkBusy = false;
    }
  }

  async function discover(): Promise<void> {
    error = importResult = '';
    try {
      const res = await get<{ suggestions: Suggestion[] }>(`/api/plcs/${encodeURIComponent(discoverPlc)}/discover`);
      suggestions = res.suggestions.map((s) => ({ ...s, pick: false }));
      if (!suggestions.length) importResult = 'PLC\'en har ingen kompilerede ST-variabler at foreslå.';
    } catch (e) {
      error = (e as Error).message;
    }
  }

  // Hjælperen (fase 3, v4.10.0): dansk beskrivelse og enhed som forslag ud fra variablernes navne — rettes og importeres som
  // normalt. Gælder de valgte (eller, hvis ingen er valgt, de første 30 nye).
  let describing = $state(false);
  let describeNote = $state('');
  let describeCtl: AbortController | null = null;
  type DescribeEvent = { type: 'queued'; waiting: number; warming?: boolean } | { type: 'error'; message: string }
    | { type: 'done'; suggestions: { name: string; description: string; unit: string }[]; asked: number; ms: number };
  async function describeWithAssist(): Promise<void> {
    const fresh = suggestions.filter((s) => !s.exists);
    const chosen = (fresh.some((s) => s.pick) ? fresh.filter((s) => s.pick) : fresh).slice(0, 30);
    if (!chosen.length) return;
    describing = true;
    describeNote = `Hjælperen beskriver ${chosen.length} variabler — det kan tage et par minutter …`;
    describeCtl = new AbortController();
    try {
      await postStream<DescribeEvent>('/api/assist/describe-tags', {
        items: chosen.map((s) => ({ name: s.name, datatype: s.datatype, origin: s.description })),
      }, (ev) => {
        if (ev.type === 'queued') describeNote = ev.warming ? 'Hjælperen starter op — venter …' : `I kø — ${ev.waiting} foran …`;
        else if (ev.type === 'error') error = ev.message;
        else if (ev.type === 'done') {
          const got = new Map(ev.suggestions.map((x) => [x.name, x]));
          for (const s of suggestions) {
            const g = got.get(s.name);
            if (g) { s.description = g.description; s.unit = g.unit; s.ai = true; }
          }
          describeNote = `${got.size} af ${ev.asked} beskrevet på ${Math.round(ev.ms / 1000)} s — tjek og ret forslagene (mærket ✦), før du importerer.`;
        }
      }, describeCtl.signal);
    } catch (e) {
      if ((e as Error).name !== 'AbortError') error = (e as Error).message;
      else describeNote = 'Stoppet.';
    } finally {
      describing = false;
      describeCtl = null;
    }
  }

  async function importPicked(): Promise<void> {
    const picked = suggestions.filter((s) => s.pick && !s.exists);
    try {
      const res = await post<{ created: string[]; skipped: { name: string; reason: string }[] }>('/api/tags/import', {
        tags: picked.map((s) => ({ name: s.name, source: s.source, description: s.description, ...(s.unit ? { unit: s.unit } : {}) })),
      });
      importResult = `Oprettet: ${res.created.length}` +
        (res.skipped.length ? ` · Sprunget over: ${res.skipped.map((s) => `${s.name} (${s.reason})`).join(', ')}` : '');
      suggestions = [];
      await refresh();
    } catch (e) {
      error = (e as Error).message;
    }
  }

  onMount(() => {
    void refresh();
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
  });
  onDestroy(() => {
    window.removeEventListener('scroll', onScroll);
    window.removeEventListener('resize', onScroll);
    if (frame) cancelAnimationFrame(frame);
    live.close();
  });
</script>

{#if error}<div class="error" role="alert">{error}</div>{/if}
{#if liveError}<div class="error" role="alert"><strong>Live-værdier:</strong> {liveError}</div>{/if}

{#if canEdit}
<section class="panel">
  <h2>Nyt tag</h2>
  <p class="muted small">
    <strong>Intern</strong> (PLC'ens egne registre): <code>plc1:hr:100</code>, <code>plc1:hr:20:real</code> (uint/int/dint/dword/real),
    <code>plc1:ir:7</code>, <code>plc1:coil:5</code>, <code>plc1:di:3</code>, <code>plc1:logic:1:Variabel</code>, <code>plc1:global:Variabel</code>.<br />
    <strong>Extern</strong> (slave på PLC'ens RS485-bus): <code>plc1:rtu:&lt;slave&gt;:&lt;hr|ir|coil|di&gt;:&lt;adresse&gt;[:datatype]</code>, fx <code>plc1:rtu:90:hr:0</code>.<br />
    <strong>Expansion board</strong>: <code>plc1:mbx:&lt;board&gt;:&lt;kanal A-H&gt;:&lt;slave&gt;:&lt;type&gt;:&lt;adresse&gt;</code>, fx <code>plc1:mbx:1:D:1:coil:0</code>.
    Eksterne værdier hentes hvert 2. sekund (kræver PLC-firmware 7.9.68.123+); hold antallet nede, PLC'ens cache er lille.<br />
    Teknisk værdi = rå × skala + offset.
  </p>
  <div class="grid-form">
    <label>Navn<input bind:value={form.name} placeholder="Pumpe1_Drift" /></label>
    <label>Kilde<input bind:value={form.source} placeholder="plc1:coil:0" /></label>
    <label>Enhed<input bind:value={form.unit} maxlength="16" /></label>
    <label>Skala<input bind:value={form.scale} inputmode="decimal" /></label>
    <label>Offset<input bind:value={form.offset} inputmode="decimal" /></label>
    <label>Decimaler<input bind:value={form.decimals} inputmode="numeric" placeholder="auto" /></label>
    <label>Beskrivelse<input bind:value={form.description} maxlength="200" /></label>
    <div><button class="primary" onclick={create} disabled={!form.name || !form.source}>Opret</button></div>
  </div>
</section>

<section class="panel">
  <h2>Foreslå tags fra PLC</h2>
  <div class="row">
    <select bind:value={discoverPlc}>{#each plcKeys as k}<option value={k}>{k}</option>{/each}</select>
    <button onclick={discover} disabled={!discoverPlc}>Hent ST-variabler</button>
    {#if suggestions.length}<button class="primary" onclick={importPicked}>Importér valgte</button>{/if}
    {#if suggestions.some((s) => !s.exists) && assist.available}
      {#if describing}<button onclick={() => describeCtl?.abort()}>Stop</button>
      {:else}<button onclick={describeWithAssist} title="Hjælperen foreslår en dansk beskrivelse og enhed ud fra navnene (de valgte, ellers de første 30 nye). Intet gemmes, før du importerer.">✦ Beskriv med hjælperen</button>{/if}
    {/if}
  </div>
  {#if describeNote}<p class="small muted">{describeNote}</p>{/if}
  {#if importResult}<div class="notice">{importResult}</div>{/if}
  {#if suggestions.length}
    <div class="table-wrap">
      <table>
        <thead><tr><th></th><th>Tag-navn</th><th>Kilde</th><th>Type</th><th>Beskrivelse</th><th>Enhed</th></tr></thead>
        <tbody>
          {#each suggestions as s}
            <tr>
              <td><input type="checkbox" bind:checked={s.pick} disabled={s.exists} /></td>
              <td class="mono">{s.name}{s.exists ? ' (findes)' : ''}</td>
              <td class="mono">{s.source}</td>
              <td>{s.datatype}</td>
              <td>{#if s.exists}{s.description}{:else}<input class="desc" bind:value={s.description} aria-label="Beskrivelse af {s.name}" />{#if s.ai}<span class="ai" title="Forslag fra hjælperen">✦</span>{/if}{/if}</td>
              <td>{#if s.exists}—{:else}<input class="unit" bind:value={s.unit} placeholder="—" aria-label="Enhed for {s.name}" />{/if}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
</section>
{/if}

{#if edit}
  <!-- Står fast øverst mens man scroller i listen; egen scroll så listen stadig kan ses nedenunder -->
  <section class="panel edit-panel" aria-label="Redigér tag">
    <h2>Redigér {edit.name}</h2>
    <div class="grid-form">
      <label>Kilde<input bind:value={edit.source} /></label>
      <label>Beskrivelse<input bind:value={edit.description} maxlength="200" /></label>
      <label>Enhed<input bind:value={edit.unit} maxlength="16" /></label>
      <label>Skala<input bind:value={edit.scale} inputmode="decimal" /></label>
      <label>Offset<input bind:value={edit.offset} inputmode="decimal" /></label>
      <label>Decimaler<input bind:value={edit.decimals} inputmode="numeric" placeholder="auto" /></label>
    </div>
    <h3 style="margin-top: .8rem">Betjening</h3>
    <div class="grid-form">
      <label class="row" style="flex-direction: row"><input type="checkbox" bind:checked={edit.writable} /> Skrivbar fra Overview (hr, coil og ST-variabler)</label>
      <label>Min (teknisk enhed)<input bind:value={edit.min} inputmode="decimal" placeholder="ingen" /></label>
      <label>Max (teknisk enhed)<input bind:value={edit.max} inputmode="decimal" placeholder="ingen" /></label>
      <label class="row" style="flex-direction: row"><input type="checkbox" bind:checked={edit.confirm_write} /> Kræv bekræftelse ved skrivning</label>
    </div>
    <h3 style="margin-top: .8rem">Prioritet i PLC'ens Modbus-kø</h3>
    <div class="grid-form">
      <label title={sourceKind(edit.source) !== 'intern' ? '' : 'Kun for eksterne Modbus-tags'}>Prioritet
        <select bind:value={edit.priority} disabled={sourceKind(edit.source) === 'intern'}>
          <option value="normal">Normal</option>
          <option value="high">Høj</option>
        </select>
      </label>
    </div>
    <p class="muted small">
      {#if sourceKind(edit.source) !== 'intern'}
        SCADA's læsninger står bag PLC'ens egne programmer i køen til Modbus-slaverne. <strong>Høj</strong> læses som PLC'ens egne.
        Høj prioritet bruges kun til få, vigtige tags (fx nødstop-tilbagemelding). Står mange tags på høj, forsvinder effekten,
        og PLC'ens egne programmer kan blive forsinket. Kræver PLC-firmware med understøttelse (ældre firmware ignorerer valget).
      {:else}
        Kun for eksterne Modbus-tags (kilde Extern eller Expansion board) — interne registre og ST-variabler læses direkte fra PLC'ens hukommelse.
      {/if}
    </p>
    <h3 style="margin-top: .8rem">Historik (trends)</h3>
    <div class="grid-form">
      <label class="row" style="flex-direction: row"><input type="checkbox" bind:checked={edit.trend} /> Gem historik</label>
      <label>Højst én værdi pr. (s)<input bind:value={edit.trend_interval_s} inputmode="decimal" /></label>
    </div>
    <p class="muted small">Værdien gemmes når den ændrer sig (til/fra-skift altid med det samme), plus hvert 5. minut. Kortere interval = mere præcis graf, men mere data.</p>
    <div class="grid-form">
      <label>Energi (til energirapporten)
        <select bind:value={edit.energy}>
          <option value="">Nej</option>
          <option value="counter">Tæller (fx kWh-måler)</option>
          <option value="power">Effekt (fx W eller kW)</option>
        </select>
      </label>
      {#if edit.energy}
        <label>Omregning til kWh
          <input bind:value={edit.energy_factor} inputmode="decimal" title="Gang tagets værdi med dette for at få kWh (tæller) eller kW (effekt)" />
        </label>
      {/if}
    </div>
    {#if edit.energy}
      <p class="muted small">
        {edit.energy === 'counter' ? 'Tæller i kWh → 1; i Wh → 0,001. Falder tælleren (nulstilling), regnes den nye værdi som stigning fra 0.'
          : 'Effekt i kW → 1; i W → 0,001. Effekten integreres over tiden; huller (ingen forbindelse) tæller som 0.'}
        Kræver at historik er slået til. Energi-tags gemmes længere end anden historik.
      </p>
    {/if}
    <h3 style="margin-top: .8rem">Alarmer</h3>
    <p class="muted small">
      Et tag har enten <b>grænsealarmer</b> (tal-tags) eller en <b>til/fra-alarm</b> (til/fra-tags) — ikke begge.
      <b>Tal-tag</b> (fx temperatur, tryk): udfyld de grænser du vil bruge i tagets tekniske enhed; tomt felt = ingen alarm på det niveau.
      Grænserne skal stige: LL &lt; L &lt; H &lt; HH.
      <b>Til/fra-tag</b> (coil, DI, BOOL): lad grænserne stå tomme og vælg om alarmen skal komme, når værdien er sand eller falsk.
      <b>Dødbånd</b>: hvor langt værdien skal bevæge sig tilbage forbi en grænse, før alarmen nulstilles (undgår flimren).
      <b>Forsinkelse</b>: hvor mange sekunder tilstanden skal vare, før alarmen udløses.
    </p>
    {#if [edit.alarm_hh, edit.alarm_h, edit.alarm_l, edit.alarm_ll].some((v) => v.trim() !== '') && edit.alarm_on}
      <p class="error small" role="alert">Både grænser og til/fra-alarm er udfyldt. Vælg én type: ryd grænserne (til/fra-tag) eller sæt "Til/fra-alarm" til "Ingen" (tal-tag).</p>
    {/if}
    <div class="grid-form" oninput={() => (editError = '')} onchange={() => (editError = '')}>
      <label>HH (høj-høj)<input bind:value={edit.alarm_hh} inputmode="decimal" placeholder="ingen" /></label>
      <label>H (høj)<input bind:value={edit.alarm_h} inputmode="decimal" placeholder="ingen" /></label>
      <label>L (lav)<input bind:value={edit.alarm_l} inputmode="decimal" placeholder="ingen" /></label>
      <label>LL (lav-lav)<input bind:value={edit.alarm_ll} inputmode="decimal" placeholder="ingen" /></label>
      <label>Dødbånd<input bind:value={edit.alarm_deadband} inputmode="decimal" /></label>
      <label>Forsinkelse (s)<input bind:value={edit.alarm_delay_s} inputmode="decimal" /></label>
      <label>Til/fra-alarm
        <select bind:value={edit.alarm_on}>
          <option value="">Ingen</option><option value="true">Når sand</option><option value="false">Når falsk</option>
        </select>
      </label>
      <label>Prioritet
        <select bind:value={edit.alarm_priority}>
          <option value="">Som niveau (standard)</option><option value="high">Høj</option><option value="medium">Medium</option><option value="low">Lav</option>
        </select>
      </label>
      <label class="wide">Konsekvens <span class="muted">({charCount(edit.consequence)}/{RATIONALE_MAX})</span>
        <input bind:value={edit.consequence} placeholder="Hvad sker der, hvis alarmen ignoreres" />
      </label>
      <label class="wide">Handling <span class="muted">({charCount(edit.action)}/{RATIONALE_MAX})</span>
        <input bind:value={edit.action} placeholder="Hvad skal operatøren gøre" />
      </label>
      <label>Svartid (min)<input bind:value={edit.responseMin} inputmode="numeric" placeholder="ingen" /></label>
    </div>
    <p class="muted small"><b>Prioritet</b>: som standard er HH/LL/til-fra høj og H/L medium. Vælg en fast prioritet for tagets alarmer (fx Lav for ren information).</p>
    <div class="row edit-actions">
      <button class="primary" onclick={saveEdit}>Gem</button>
      <button onclick={() => (edit = null)}>Annullér</button>
      {#if editError}<span class="error edit-error" role="alert">{editError}</span>{/if}
    </div>
  </section>
{/if}

<section class="panel">
  <h2>Tags ({tags.length})</h2>
  {#if canEdit && tags.length}
    <div class="row bulk">
      <label class="small"><input type="checkbox" checked={allOn} indeterminate={sel.length > 0 && !allOn}
        onchange={() => { selected = allOn ? [] : [...names]; lastPick = -1; }} /> Vælg alle</label>
      {#if sel.length}
        <span class="small muted">{sel.length} valgt</span>
        <button class="danger" onclick={removeSelected} disabled={bulkBusy}>Slet valgte ({sel.length})</button>
        <button class="small" onclick={() => { selected = []; lastPick = -1; }}>Fravælg</button>
      {:else}
        <span class="small muted">Afkryds tags for at slette flere på én gang (Shift+klik vælger et interval).</span>
      {/if}
    </div>
    {#if bulkError}<p class="error" role="alert">{bulkError}</p>{/if}
  {/if}
  {#if virtual}
    <!-- fast plads (én linje, tabulartal): teksten skifter ved scroll, men intet flytter sig -->
    <p class="small muted vcount" title="Listen er lang og vises i udsnit: kun de tegnede rækker får live-værdier">Udsnit: række {win.start + 1}–{win.end} af {tags.length} (kun disse får live-værdier)</p>
    <!-- fejl ved sletning vises her i den lange liste (en ekstra række ville ændre rækkehøjden, som udsnittet regner med) -->
    {#each Object.entries(deleteErrors) as [name, msg] (name)}
      <div class="error row" style="justify-content: space-between" role="alert"><span><strong>{name} kan ikke slettes:</strong> {msg}</span>
        <button class="small" onclick={() => { const { [name]: _g, ...r } = deleteErrors; deleteErrors = r; }}>OK</button></div>
    {/each}
  {/if}
  <div class="table-wrap">
    <table class:virt={virtual}>
      <thead><tr>{#if canEdit}<th class="pickcol"></th>{/if}<th class="c-name">Navn</th><th class="c-src">Kilde</th><th class="c-val">Værdi</th><th class="c-q">Kvalitet</th><th>Beskrivelse</th><th class="c-act"></th></tr></thead>
      <tbody bind:this={tbodyEl}>
        {#if virtual && win.padTop > 0}<tr class="spacer" aria-hidden="true"><td colspan={canEdit ? 7 : 6} style="height: {win.padTop}px"></td></tr>{/if}
        {#each shown as t, k (t.name)}
          {@const i = firstIndex + k}
          {@const v = values[t.name]}
          <tr class:editing={edit?.name === t.name} class:picked={sel.includes(t.name)}>
            {#if canEdit}<td class="pickcol"><input type="checkbox" checked={sel.includes(t.name)} aria-label="Vælg {t.name}"
              onclick={(e) => pick(t.name, i, e)} /></td>{/if}
            <td class="mono"><span class:tag-writable={t.writable}>{t.name}</span>{#if t.writable} <span class="badge writable" title="Kan skrives fra Overview">skrivbar</span>{/if}</td>
            <td class="mono">{t.source}{#if sourceKind(t.source) !== 'intern'} <span class="badge" title="Hentes via PLC'ens /api/ext">{SOURCE_LABEL[sourceKind(t.source)]}</span>{/if}{#if t.priority === 'high'} <span class="badge" title="Læses med høj prioritet i PLC'ens Modbus-kø">høj prioritet</span>{/if}</td>
            <td>{formatValue(v?.value, { unit: t.unit, decimals: t.decimals, description: '', plc: t.plc })}</td>
            <td><span class="badge {v?.quality ?? 'unknown'}" title={v?.error ?? ''}>{v?.quality ?? 'unknown'}</span></td>
            <td class="small" title={virtual ? `${t.description}${v?.error ? ` — ${v.error}` : ''}` : undefined}>{t.description}{v?.error ? ` — ${v.error}` : ''}</td>
            <td>{#if canEdit}<div class="row"><button onclick={() => startEdit(t)}>Redigér</button><button class="danger" onclick={() => remove(t)}>Slet</button></div>{/if}</td>
          </tr>
          {#if !virtual && deleteErrors[t.name]}
            <tr class="del-error"><td colspan={canEdit ? 7 : 6}>
              <div class="error row" style="justify-content: space-between" role="alert"><span><strong>{t.name} kan ikke slettes:</strong> {deleteErrors[t.name]}</span>
                <button class="small" onclick={() => { const { [t.name]: _g, ...r } = deleteErrors; deleteErrors = r; }}>OK</button></div>
            </td></tr>
          {/if}
        {/each}
        {#if virtual && win.padBottom > 0}<tr class="spacer" aria-hidden="true"><td colspan={canEdit ? 7 : 6} style="height: {win.padBottom}px"></td></tr>{/if}
      </tbody>
    </table>
  </div>
</section>

<style>
  /* Lange lister (vindues-rendering): fast rækkehøjde (ROW_H = 44 px), så afstandsrækkerne passer — lange tekster afkortes med … (titel viser alt) */
  /* fast kolonnelayout: bredden afhænger ikke af, hvilke rækker der er tegnet (ellers hopper kolonnerne ved scroll); smalle skærme ruller sidelæns */
  table.virt { table-layout: fixed; width: 100%; min-width: 50rem; }
  table.virt .pickcol { width: 2.2rem; }
  table.virt .c-name { width: 13rem; } table.virt .c-src { width: 12rem; } table.virt .c-val { width: 6.5rem; }
  table.virt .c-q { width: 6rem; } table.virt .c-act { width: 11rem; }
  .vcount { margin: .2rem 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-variant-numeric: tabular-nums; min-height: 1.3rem; }
  table.virt tr:not(.spacer) { height: 44px; }
  table.virt tr:not(.spacer) td { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; padding-top: 0; padding-bottom: 0; }
  table.virt tr.spacer td { padding: 0; border: 0; }
  table.virt tr:not(.spacer) td .row { flex-wrap: nowrap; }
  input.desc { width: 100%; min-width: 14rem; }
  input.unit { width: 5rem; }
  .ai { color: var(--accent); margin-left: .25rem; }
  .bulk { gap: .6rem; align-items: center; margin-bottom: .4rem; }
  .pickcol { width: 1.6rem; }
  tr.picked td { background: #e8f1fb; }
  .edit-panel {
    position: sticky;
    top: .5rem;
    z-index: 5;
    max-height: 60vh;
    overflow-y: auto;
    box-shadow: 0 6px 18px rgba(0, 0, 0, .18);
    padding-bottom: 0;
  }
  /* Gem/Annullér altid synlige i bunden af panelet, også når formularen scrolles */
  .grid-form label.wide { grid-column: 1 / -1; }
  .edit-actions {
    position: sticky;
    bottom: 0;
    background-color: var(--panel, #eee);
    padding: .6rem 0;
    margin-top: .6rem;
    border-top: 1px solid var(--line);
    align-items: center;
  }
  .edit-error { margin: 0; flex: 1; min-width: 12rem; }
  tr.editing td { background: #e3edf8; }
</style>
