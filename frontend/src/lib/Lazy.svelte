<script lang="ts">
  // Henter en side først, når den vises (UI-5): `import()` giver Vite en egen fil pr. side, så fx driftpanelet (Overview, Alarmer, Trends)
  // ikke henter tegneeditoren. Øvrige props sendes videre til siden.
  import { onMount, type Component } from 'svelte';

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let { load, ...rest }: { load: () => Promise<{ default: Component<any> }>; [key: string]: unknown } = $props();
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let C = $state.raw<Component<any> | null>(null);
  let failed = $state('');

  /** Pause før hvert nyt forsøg (ms): et kortvarigt netværkstab eller en genstart af serveren må ikke give en fejlside. */
  const BACKOFF_MS = [400, 1500, 4000];

  onMount(() => {
    let gone = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = (n: number): void => {
      load().then((m) => { if (!gone) C = m.default; })
        .catch((e: unknown) => {
          if (gone) return;
          if (n < BACKOFF_MS.length) {
            console.warn(`Siden kunne ikke hentes (forsøg ${n + 1}) — prøver igen:`, e);
            timer = setTimeout(() => attempt(n + 1), BACKOFF_MS[n]);
            return;
          }
          console.error('Siden kunne ikke hentes:', e);
          failed = (e as Error).message || String(e);
        });
    };
    attempt(0);
    return () => { gone = true; clearTimeout(timer); };
  });
</script>

{#if C}
  <C {...rest} />
{:else if failed}
  <div class="error" role="alert">
    Siden kunne ikke indlæses ({failed}). Er SCADA opdateret, mens siden stod åben, skal siden genindlæses.
    <button onclick={() => location.reload()}>Genindlæs</button>
  </div>
{:else}
  <p class="muted" role="status">Indlæser …</p>
{/if}
