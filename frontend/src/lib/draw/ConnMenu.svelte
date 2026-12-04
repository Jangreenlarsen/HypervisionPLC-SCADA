<script lang="ts">
  // Menuen Forbindelser i Tegn: tjek åbne ender, ret og bind (v4.18.0; uddraget af DrawEditor, QA-6).
  import { FIX_GAP } from './connCheck';
  import type { DrawSession } from './session.svelte';

  let { s, menuDo }: { s: DrawSession; menuDo: (f: () => unknown) => () => void } = $props();
  const c = $derived(s.conn);
  const checkConn = $derived(c.checkConn);
  const connSummary = $derived(c.connSummary);
  const connMoves = $derived(c.connMoves);
  const flowNotes = $derived(c.flowNotes);
  const selAllExempt = $derived(c.selAllExempt);
  const animOpen = $derived(s.animOpen);
</script>

<label class="opt" title="Markerer, hvad der hænger fast i resten af tegningen: grønt = forbundet, rødt = åbne ender (røde prikker). Kun visning i Tegn">
  <input type="checkbox" bind:checked={c.checkConn} /> Tjek forbindelser</label>
{#if !checkConn}
  <span class="small muted">Slå tjekket til for at se åbne ender, rette dem og binde forbindelserne (det kræver flowberegningen).</span>
{:else if connSummary}
  <span class="mhead">Resultat</span>
  <div class="mrow">
    {#if connSummary.open || connSummary.isolated}
      <span class="small" style="color:var(--warn)" title={connSummary.names.join(', ')}>{connSummary.open} åbne, {connSummary.isolated} uden forbindelse</span>
    {:else if flowNotes.length}<span class="small" style="color:var(--warn)">Hænger sammen, men flowet kan ikke beregnes</span>
    {:else}<span class="small" style="color:#2e7d32">✓ alt hænger sammen</span>{/if}
    {#if connSummary.drift}<span class="small" style="color:#ef6c00" title="Gemte forbindelser, hvor punkterne er gledet fra hinanden (orange). Ret flytter rør-enden tilbage; klik på den orange prik fjerner forbindelsen">{connSummary.drift} gledet</span>{/if}
    <span class="small muted">{connSummary.bound ? (connSummary.unbound ? `${connSummary.unbound} ikke bundet` : 'alle bundet') : 'ikke bundet endnu'}</span>
  </div>
  {#if connSummary.names.length}<div class="small muted mnames">{connSummary.names.join(', ')}</div>{/if}
  {#each connSummary.stacked as s (s)}<div class="small mnames" style="color:var(--warn)">{s} ligger præcis oven på hinanden, og rørene er delt
    mellem dem. Slet det ene (Alt+klik vælger det, der ligger bagved).</div>{/each}
  {#each flowNotes as n (n)}<div class="small" style="color:var(--warn)">Flow: {n}</div>{/each}
  <div class="mrow">
    {#if connMoves.length}
      <button class="small" onclick={c.fixConnectionsNow} title="Flytter rør-ender, der ligger tæt på (højst {FIX_GAP} enheder) en anden ende eller et tilslutningspunkt, så de sidder sammen. Symboler flyttes aldrig. Kan fortrydes med Ctrl+Z">Ret {connMoves.length}</button>
    {/if}
    {#if connSummary.unbound > 0 || !connSummary.bound}
      <button class="small primary" onclick={c.bindNow} title="Gem det, der hænger sammen nu, som tegningens forbindelser — så gælder de for tjekket og flowberegningen, også hvis noget senere glider lidt">Bind forbindelser{connSummary.unbound > 0 ? ` (${connSummary.unbound})` : ''}</button>
    {/if}
    <button class="small" onclick={c.exemptSelected} disabled={!s.selIds.length} title="Udelad de valgte symboler fra tjekket, så de ikke giver fejl (fx et symbol, der bevidst ikke er tilsluttet). Gemmes med tegningen. Peg på en rød prik: klik = kun det punkt, Skift+klik = hele symbolet">{selAllExempt ? 'Tag valgte med i tjekket' : 'Udelad valgte fra tjekket'}</button>
  </div>
{/if}
<!-- v6.12.0 (Jan): forbindelsernes animationer for hele tegningen — Til (der er flow) og Fra (intet flow) -->
<span class="mhead">Animationer</span>
<div class="mrow">
  <button class="small" class:on={animOpen} onclick={menuDo(() => (s.animOpen = !s.animOpen))} disabled={!s.current}
    title="Hvordan rør og rørstykker viser flowet på Overview: Til (der er flow) og Fra (intet flow) for hele tegningen, og undtagelser">Til/Fra for hele tegningen …</button>
</div>

<style>
  .mnames { max-height: 5rem; overflow: auto; overflow-wrap: anywhere; }
</style>
