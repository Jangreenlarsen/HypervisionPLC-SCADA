<script lang="ts">
  // Menuen Meddelelser i Tegn: systemets beskeder, faste påmindelser og gamle opsætninger (v4.20.1; uddraget af DrawEditor, QA-6).
  import { clock } from './messages';
  import type { DrawSession } from './session.svelte';

  let { s }: { s: DrawSession } = $props();
  const mc = $derived(s.msgs);
  const c = $derived(s.conn);
  const orphans = $derived(mc.orphans);
  const hiddenMessages = $derived(mc.hiddenMessages);
  const shownMessages = $derived(mc.shownMessages);
  const dupNames = $derived(s.dupNames);
  const drawings = $derived(s.drawings);
  const current = $derived(s.current);
</script>

{#if c.bindReminder}
  <div class="msg warn">
    <strong>Husk at binde forbindelserne:</strong> {c.bindReminder} forbindelse{c.bindReminder === 1 ? '' : 'r'} i tegningen er ikke bundet. Flowberegningen
    (løbelys på Overview) bruger kun bundne forbindelser.
    <div class="mrow"><button class="small primary" onclick={() => { c.bindNow(); c.bindReminder = 0; }} disabled={!s.ready}>Bind nu</button>
      <button class="small" onclick={() => (c.bindReminder = 0)}>Ikke nu</button>
      <span class="small muted">Gem tegningen igen bagefter.</span></div>
  </div>
{/if}
{#if mc.migration}
  <div class="msg" class:warn={mc.migration.manual.length > 0}>
    <strong>Opgradering v5.1.0:</strong> den gamle symbolmodel er fjernet — {mc.migration.converted.length} symbol{mc.migration.converted.length === 1 ? '' : 'er'} er konverteret til guidens opsætning{mc.migration.removed_bindings ? `, ${mc.migration.removed_bindings} gamle bindinger er slettet` : ''}.
    {#if mc.migration.manual.length}
      <div class="small">Disse skal sættes op i guiden (<em>Bindinger › Opsæt symbol</em>):</div>
      <ul class="small">{#each mc.migration.manual as m (m.drawing + m.element)}<li><a href={'#editor/' + m.drawing}>{drawings.find((d) => d.id === m.drawing)?.name ?? m.drawing}</a>: {m.name || m.element}{m.reasons.length ? ` — ${m.reasons[0]}` : ''}</li>{/each}</ul>
    {/if}
    <div class="mrow"><button class="small" onclick={mc.clearMigration}>Ryd rapporten</button></div>
  </div>
{/if}
{#if orphans.length}
  <div class="msg">
    <strong>{orphans.length} gamle symbolopsætning{orphans.length === 1 ? '' : 'er'}</strong> fra guiden hører til elementer, der ikke længere er
    i tegningen (rester fra tidligere versioner, fx når et symbol er slettet eller erstattet). De gør ingen skade, men kan fjernes.
    {#if mc.orphanOpen}<div class="small muted">{orphans.join(', ')}</div>{/if}
    <div class="mrow">
      <button class="small danger" onclick={mc.removeOrphanCfgs} disabled={mc.orphanBusy}>Fjern dem …</button>
      <a class="small" href={'#editor/' + current?.id}>Vis i Bindinger</a>
      <button class="linkish small" onclick={() => (mc.orphanOpen = !mc.orphanOpen)}>{mc.orphanOpen ? 'Skjul navnene' : 'Vis navnene'}</button>
    </div>
  </div>
{/if}
{#if dupNames.length}
  <div class="msg warn">
    Flere symboler har samme navn: {dupNames.map((d) => `"${d.name}" (${d.count})`).join(', ')} — navnene skal være unikke (de bruges fx i
    Trends, ved kopiering af opsætning og i guiden). <button class="small" onclick={s.sym.fixDuplicates} disabled={!s.ready}>Giv dem unikke navne</button>
  </div>
{/if}
{#if hiddenMessages || mc.msgAll}
  <label class="opt small"><input type="checkbox" bind:checked={mc.msgAll} /> Vis også andre tegningers meddelelser{hiddenMessages ? ` (${hiddenMessages} skjult)` : ''}</label>
{/if}
{#each shownMessages as m (m.id)}
  <div class="msg" class:warn={m.warn}>
    <span class="small muted">{clock(m.at)}{mc.msgAll && m.drawing && m.drawing !== current?.id ? ` · ${drawings.find((d) => d.id === m.drawing)?.name ?? m.drawing}` : ''}</span> {m.text}
    {#each m.extra as x}<div class="small muted">{x}</div>{/each}
  </div>
{:else}
  {#if !dupNames.length && !mc.migration && !c.bindReminder && !orphans.length}<span class="small muted">Ingen meddelelser endnu. Her kommer systemets beskeder, fx når tegningen er gemt eller en rettelse er udført.</span>{/if}
{/each}
{#if shownMessages.length}<div class="mrow"><button class="small" onclick={mc.clearShown}>Ryd meddelelser</button></div>{/if}

<style>
  .msg { padding: .35rem .5rem; background: #fff8e1; border: 1px solid #e0b062; border-radius: 6px; overflow-wrap: anywhere; }
  .msg.warn { background: #fdecea; border-color: #e57373; }
  .linkish { border: 0; background: none; padding: 0 0 .3rem; color: var(--accent); text-decoration: underline; cursor: pointer; }
</style>
