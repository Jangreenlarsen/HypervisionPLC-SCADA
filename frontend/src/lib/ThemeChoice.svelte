<script lang="ts">
  // NY-10: valg af Dag/Nat/Automatisk. `menu` = rullelisten og afkrydsningen i brugermenuen; `button` = én skifteknap (driftpanelet).
  // Valget gælder kun denne bruger i denne browser. Fast bredde på knappen, så intet flytter sig ved skift.
  import { MODE_SHORT, THEME_MODES, isThemeMode, nextMode } from './theme';
  import { setDark, setMode, theme } from './theme.svelte';

  let { variant = 'menu' }: { variant?: 'menu' | 'button' } = $props();
</script>

{#if variant === 'button'}
  <button class="tbtn" onclick={() => setMode(nextMode(theme.mode))} aria-label="Visning: {MODE_SHORT[theme.mode]}. Tryk for at skifte"
          title="Visning: Dag, Nat eller automatisk. Gælder kun dig i denne browser.">{MODE_SHORT[theme.mode]}</button>
{:else}
  <div class="theme-row">
    <label class="lbl">Visning
      <select value={theme.mode} onchange={(e) => { const v = e.currentTarget.value; if (isThemeMode(v)) setMode(v); }} aria-label="Visning (dag, nat eller automatisk)">
        {#each THEME_MODES as m}<option value={m.id}>{m.label}</option>{/each}
      </select>
    </label>
    <label class="check" title="I natvisning har tegningen som standard en dæmpet lys flade, så dens egne farver og tekster kan læses. Slå til, hvis tegningen er lavet til mørk baggrund.">
      <input type="checkbox" checked={theme.dark} onchange={(e) => setDark(e.currentTarget.checked)} /> Mørk tegningsflade i natvisning
    </label>
    {#if !theme.saved}<p class="warnline">Valget kunne ikke gemmes i browseren — det gælder kun, til siden genindlæses.</p>{/if}
  </div>
{/if}

<style>
  .tbtn { min-width: 6.4rem; text-align: center; white-space: nowrap; }
  .theme-row { display: flex; flex-direction: column; gap: .35rem; padding: .35rem .5rem; border-top: 1px solid var(--line); margin-top: .2rem; font-size: .9rem; }
  .lbl { display: flex; flex-direction: column; gap: .15rem; color: var(--muted); font-size: .8rem; }
  .lbl select { font-size: .9rem; color: var(--text); width: 100%; }
  .check { display: flex; align-items: center; gap: .4rem; color: var(--text); }
  .check input { flex: none; }
  .warnline { margin: 0; color: var(--warn); font-size: .8rem; }
</style>
