<script lang="ts">
  // Trin 4: vippekontaktens greb pr. position (v0.98.0).
  import type { GuideSession } from './guideSession.svelte';
  import { DIR_TXT, type LeverDir } from '../toggleSwitch';

  let { g }: { g: GuideSession } = $props();
</script>

{#if g.e.greb && g.isPos}
  <h4>Grebets stilling pr. position</h4>
  <p class="small muted">Hvordan står vippekontaktens greb i hver position? <em>Midt</em> = grebet peger lige ud mod dig, så kun knoppen ses. Guiden laver selv animationerne på grebet og knoppen.</p>
  <table class="lever">
    <tbody>
      {#each g.cfg.positions as pos, i (i)}
        <tr><td>{pos.label || `Position ${i + 1}`}</td>
          <td><select aria-label="Grebet i {pos.label || `position ${i + 1}`}" value={g.e.dirs[i]} onchange={(e) => g.e.setDir(i, e.currentTarget.value as LeverDir)}>
            {#each Object.entries(DIR_TXT) as [d, t] (d)}{#if d !== 'mid' || g.e.knop}<option value={d}>{t}</option>{/if}{/each}
          </select></td></tr>
      {/each}
    </tbody>
  </table>
  {#if !g.e.leverSync}<p class="small notice">Grebets animationer nedenfor er sat op på en anden måde. Vælg en stilling ovenfor for at erstatte dem med Op / Midt / Ned.</p>{/if}
{/if}

<style>
  :global(.body.body) h4 { margin: .8rem 0 .3rem; }
  table.lever { width: auto; margin-bottom: 6px; }
  table.lever td { padding: 3px 14px 3px 0; }
  .notice { background: #fff8e1; border: 1px solid #ffe082; padding: .4rem .6rem; border-radius: var(--radius); }
</style>
