<script lang="ts">
  // Trin 4: visning — tilstandenes udseende, betjeningens visning, vippekontakt, graf, flow, logik og animationer.
  import FlowSection from '../FlowSection.svelte';
  import LookAnims from './LookAnims.svelte';
  import LookChart from './LookChart.svelte';
  import LookLever from './LookLever.svelte';
  import LookLogic from './LookLogic.svelte';
  import LookOptions from './LookOptions.svelte';
  import LookStates from './LookStates.svelte';
  import type { SymbolInfo } from '../symbolConfig';
  import type { GuideSession } from './guideSession.svelte';

  let { g }: { g: GuideSession } = $props();
  const symbol = $derived(g.symbol as SymbolInfo);   // trinene vises først, når symbolet er hentet
</script>

<LookStates {g} />
<LookOptions {g} />
<LookLever {g} />
<LookChart {g} />
<FlowSection bind:flow={g.cfg.flow} type={symbol?.type ?? g.cfg.type} positions={g.isPos ? g.cfg.positions.map((p) => p.label) : []} tags={g.p.tags} linked={g.p.linked}
  posStates={g.isPos ? g.cfg.positions.map((p) => p.state) : []} />
<LookLogic {g} />
<LookAnims {g} />
