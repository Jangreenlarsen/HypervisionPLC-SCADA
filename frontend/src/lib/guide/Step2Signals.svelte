<script lang="ts">
  // Trin 2: signaler (kommando og tilbagemelding), hjælperen, fejlsignal og driftsart.
  import { num } from './guideLogic';
  import type { GuideSession } from './guideSession.svelte';
  import TagSelect from '../TagSelect.svelte';
  import { assist } from '../assistStore.svelte';
  import { modeChoices } from '../symbolConfig';

  let { g }: { g: GuideSession } = $props();
</script>

{#if g.cfg.op === 'view'}
  <p class="muted small">Kun passiv visning: symbolet skriver intet. Animationerne vælger deres tags under trin 4.</p>
{:else if g.cfg.op === 'pulse' || g.cfg.op === 'entry'}
  <label class="field-row">{g.cfg.op === 'pulse' ? 'Signal der pulses' : 'Register der skrives'}
    <TagSelect bind:value={g.cfg.signals[0].tag} tags={g.p.tags} writableOnly />
  </label>
{:else}
  {#if g.passive}
    <p class="muted small">Kun passiv visning: symbolet viser PLC'ens trin ud fra tilbagemeldingerne og skriver aldrig. <strong>Kommando</strong> bruges ikke (grå) — vælg en <strong>tilbagemelding</strong> til hvert signal.</p>
  {:else}
    <p class="muted small">Signalerne symbolet skriver. Tilbagemelding bruges til at finde PLC'ens position. Giv enten alle signaler i kontaktplanerne en tilbagemelding (kræves for at vise PLC'ens position i trin 4) eller ingen.</p>
  {/if}
  <table class="grid sig">
    <colgroup><col style="width: 3.2em" /><col style="width: 30%" /><col style="width: 30%" /><col /><col style="width: 2.6em" /></colgroup>
    <thead><tr><th>Id</th><th class:greyed={g.passive}>Kommando</th><th>Tilbagemelding{g.passive ? ' (kræves)' : ''}</th><th class:greyed={g.passive}>Skrives som</th><th></th></tr></thead>
    <tbody>
      {#each g.cfg.signals as s, i (s.id)}
        <tr>
          <td><strong>{s.id}</strong>{#if g.e.sigAi.has(s.id)}<span class="ai" title="Forslag fra hjælperen">✦</span>{/if}</td>
          <td>{#if g.passive}<select disabled class="greyed" aria-label="Kommando bruges ikke"><option>— bruges ikke —</option></select>{:else}<TagSelect bind:value={s.tag} tags={g.p.tags} writableOnly />{/if}</td>
          <td><TagSelect bind:value={s.fb} tags={g.p.tags} placeholder={g.passive ? '— vælg tilbagemelding —' : '— ingen —'} /></td>
          <td class="skriv" class:greyed={g.passive}>
            {#if g.passive}<span class="small muted">—</span>{:else}
            <select bind:value={s.write}><option value="set">Sæt</option><option value="pulse">Puls</option></select>
            {#if s.write === 'pulse'}
              <input class="n" type="number" min="100" max="10000" step="100" bind:value={s.ms} title="Pulslængde (ms)" /> ms
              hvile <input class="n" value={s.rest ?? ''} placeholder="0" title="Værdi efter pulsen (tom = 0/Fra)"
                onchange={(e) => { const t = e.currentTarget.value.trim(); s.rest = t === '' ? null : num(t, 0); }} />
            {/if}
            {/if}
          </td>
          <td><button class="small" onclick={() => g.e.removeSignal(i)} aria-label="Fjern {s.id}" title="Fjern signalet {s.id} (og dets kontaktplan)">✕</button></td>
        </tr>
      {/each}
    </tbody>
  </table>
  {#if !g.cfg.signals.length}
    <p class="small notice">Ingen signaler. Et symbol med positioner skal have mindst ét — tilføj et med <strong>+ Signal</strong>, eller vælg <em>Kun passiv visning</em> i trin 1, hvis symbolet ikke skal betjenes.</p>
  {/if}
  <button class="small" onclick={g.e.addSignal} disabled={g.cfg.signals.length >= 8}>+ Signal</button>
{/if}
{#if assist.available && g.cfg.op !== 'view' && g.cfg.signals.length}
  <div class="assist-box">
    <label class="field-row small">✦ Foreslå tags med hjælperen — beskriv evt. symbolet (valgfrit)
      <input bind:value={g.e.sigText} maxlength="400" placeholder="fx Pumpe P1: start/stop og driftmelding fra motorværnet" />
    </label>
    <div class="row">
      {#if g.e.sigBusy}<button onclick={() => g.e.sigCtl?.abort()}>Stop</button>
      {:else}<button onclick={g.e.suggestSignals}>Foreslå tags</button>{/if}
      {#if g.e.sigNote}<span class="small muted">{g.e.sigNote}</span>{/if}
    </div>
  </div>
{/if}
{#if g.cfg.op !== 'view' && !g.passive}
  <label class="field-row">Fejlsignal (valgfrit — betjening spærres når det er sat)
    <TagSelect bind:value={g.cfg.fault} tags={g.p.tags} placeholder="— intet —" />
  </label>
{/if}
{#if g.cfg.op === 'positions' && !g.passive}
  <!-- NY-7: fælles driftsart (manuel/auto) — vises øverst i faceplate; positionsskift spærres i auto -->
  <div class="field-row mode-cfg">
    <label>Driftsart (valgfrit — positioner kan kun skiftes i manuel)
      <select value={g.cfg.mode_signal ?? ''} aria-label="Signal der er driftsart"
        onchange={(e) => (g.cfg.mode_signal = e.currentTarget.value)}>
        <option value="">— ingen driftsart —</option>
        {#each modeChoices(g.cfg) as s (s.id)}<option value={s.id}>{s.id}{s.tag ? ` (${s.tag})` : ''}</option>{/each}
      </select>
    </label>
    {#if g.cfg.mode_signal}
      <label class="small">Værdien 1 betyder
        <select value={g.cfg.mode_auto_high === false ? 'manual' : 'auto'} aria-label="Hvad værdien 1 betyder"
          onchange={(e) => (g.cfg.mode_auto_high = e.currentTarget.value !== 'manual')}>
          <option value="auto">Auto</option><option value="manual">Manuel</option>
        </select>
      </label>
      <p class="small muted">Signalet skal være et til/fra-tag og må ikke indgå i en kontaktplan. Tilbagemeldingen (ellers kommandoen) viser driftsarten; kommandoen skiftes fra faceplaten, og i auto afviser serveren positionsskift.</p>
    {/if}
  </div>
{/if}

<style>
  .assist-box { margin: .6rem 0; padding: .5rem .6rem; border: 1px dashed var(--line); border-radius: var(--radius); }
  .assist-box input { width: 100%; }
  .ai { color: var(--accent); margin-left: .25rem; }
  .greyed { color: var(--muted); opacity: .55; }
  .grid { border-collapse: collapse; margin: .3rem 0; }
  .grid th, .grid td { border: 1px solid var(--line); padding: .2rem .35rem; text-align: left; }
  .grid :global(select) { width: auto; max-width: 24em; } /* :global — TagSelect er en underkomponent */
  .grid td.skriv { min-width: 13em; }
  .grid.sig { width: 100%; table-layout: fixed; }
  .grid.sig td { overflow-wrap: anywhere; }
  .grid.sig td :global(select) { width: 100%; max-width: 100%; min-width: 0; }
  .grid.sig td.skriv { min-width: 0; }
  .grid.sig td.skriv :global(select) { width: auto; }
  .n { width: 5.5em; }
  .notice { background: #fff8e1; border: 1px solid #ffe082; padding: .4rem .6rem; border-radius: var(--radius); }
  .field-row { display: flex; flex-direction: column; gap: .2rem; margin: .3rem 0; }
</style>
