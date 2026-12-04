<script lang="ts">
  // Trin 5: betjening — bekræftelse, klikmåde, puls og nøglelås.
  import type { GuideSession } from './guideSession.svelte';

  let { g }: { g: GuideSession } = $props();
</script>

{#if g.viewLike}
  <p class="muted small">{g.passive ? 'Kun passiv visning — symbolet kan ikke betjenes, så her er intet at vælge. På Overview står der "Kun visning — kan ikke betjenes" som tooltip.' : 'Kun passiv visning — intet at betjene.'}</p>
{:else}
  <fieldset class="box">
    <legend>Bekræftelse</legend>
    <label class="opt"><input type="checkbox" bind:checked={g.cfg.confirm} /> <span>Operatøren skal bekræfte, før der skrives</span></label>
  </fieldset>
  {#if g.isPos}
    <fieldset class="box">
      <legend>Betjening på tegningen</legend>
      <label class="choice"><input type="radio" name="clickmode" value="dialog" bind:group={g.cfg.click} />
        <strong>Dialog</strong><span>Et tryk åbner en boks, hvor operatøren vælger position.</span></label>
      <label class="choice"><input type="radio" name="clickmode" value="step" bind:group={g.cfg.click} />
        <strong>Interaktiv</strong><span>Tryk på venstre side for forrige og højre side for næste position (fx en omskifter med flere positioner).</span></label>
      {#if g.cfg.click === 'step'}
        <p class="small muted note">Kræver positionen bekræftelse eller kode, åbnes boksen med den valgte position. Kendes den viste position ikke endnu, åbnes dialogen.</p>
      {/if}
    </fieldset>
  {/if}
  {#if g.cfg.op === 'pulse'}
    <fieldset class="box">
      <legend>Puls</legend>
      <label class="field-row">Pulslængde (ms) <input class="n" type="number" min="100" max="10000" step="100" bind:value={g.cfg.pulse_ms} /></label>
    </fieldset>
  {/if}
  {#if g.isPos}
    <fieldset class="box">
    <legend>Nøglelås</legend>
    <div class="row wrap small"><span class="muted">Låste positioner:</span>
      {#each g.cfg.positions as p, j}<label class="opt"><input type="checkbox" bind:checked={g.cfg.lock.positions[j]} /> {p.label}</label>{/each}
    </div>
    <label class="opt small"><input type="checkbox" bind:checked={g.cfg.lock.leave} disabled={!g.locks} /> Koden kræves også for at forlade en låst position</label>
    {#if g.locks}
      <label class="field-row">Kode (4 cifre){g.hasPin ? ' — en kode er sat; udfyld kun for at skifte den' : ''}
        <input class="n pin" type="password" inputmode="numeric" autocomplete="new-password" maxlength="4" bind:value={g.pin} placeholder={g.hasPin ? '••••' : ''} />
      </label>
      {#if !g.pinOk}<p class="small error">Koden skal være præcis 4 cifre.</p>{/if}
      {#if g.exists && g.hasPin}<div class="row"><button class="small danger" onclick={g.clearPin}>Fjern kode</button></div>{/if}
      <p class="small muted">Koden gemmes kun som hash og kommer ikke med i backup — efter en gendannelse skal den sættes igen.</p>
    {:else if g.exists && g.hasPin}
      <p class="small muted">Der er en kode, men ingen låste positioner. <button class="small danger" onclick={g.clearPin}>Fjern kode</button></p>
    {/if}
    </fieldset>
  {/if}
{/if}

<style>
  .opt { display: inline-flex; align-items: center; gap: .3rem; }
  .box { border: 1px solid var(--line); border-radius: var(--radius); padding: .35rem .7rem .55rem; margin: 0 0 .6rem; min-width: 0; }
  .box legend { font-weight: 600; padding: 0 .3rem; }
  .choice { display: grid; grid-template-columns: auto 6.5rem minmax(0, 1fr); gap: .15rem .5rem; align-items: baseline; padding: .2rem 0; cursor: pointer; }
  .choice > span { color: var(--muted); }
  .note { margin: .3rem 0 0 1.6rem; }
  .wrap { flex-wrap: wrap; gap: .35rem .6rem; align-items: center; }
  .n { width: 5.5em; }
  .pin { letter-spacing: .3em; }
  .danger { color: var(--alarm); }
  .error { color: var(--alarm); }
  .field-row { display: flex; flex-direction: column; gap: .2rem; margin: .3rem 0; }
</style>
