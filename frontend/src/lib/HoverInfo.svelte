<script lang="ts">
  // NY-14: hover-boksen. Ren visning af `content` (se lib/hoverInfo.ts) — placeringen (lib/hoverPlace.ts) måles efter tegningen, så boksen
  // ligger ved siden af symbolet, aldrig oven på det, og inden for vinduet. pointer-events: none, så den aldrig fanger musen eller et klik.
  import type { HoverContent } from './hoverInfo';
  import { placeBox, type Rect } from './hoverPlace';

  let { content, anchor, id = 'hv-hover' }: { content: HoverContent; anchor: Rect; id?: string } = $props();
  let box = $state<HTMLDivElement | null>(null);

  $effect(() => {
    void content;
    const a = anchor;
    const el = box;
    if (!el) return;
    // Mål boksens naturlige størrelse (uden tidligere begrænsning), og placér den derefter
    el.style.maxWidth = '';
    el.style.maxHeight = '';
    const p = placeBox(a, { width: el.offsetWidth, height: el.offsetHeight }, { width: window.innerWidth, height: window.innerHeight });
    el.style.left = `${Math.round(p.left)}px`;
    el.style.top = `${Math.round(p.top)}px`;
    el.style.maxWidth = `${Math.floor(p.maxWidth)}px`;
    el.style.maxHeight = `${Math.floor(p.maxHeight)}px`;
    el.style.visibility = 'visible';
  });
</script>

<div class="hover-box" role="tooltip" {id} bind:this={box} data-hv-hover style="visibility: hidden; left: 0; top: 0">
  <div class="h-title"><span class="k">Symbol:</span> {content.title}</div>
  {#if content.description}<div class="h-desc">{content.description}</div>{/if}
  {#if content.symbolStatus}<div class="h-sym"><span class="k">Position:</span> {content.symbolStatus}</div>{/if}

  {#if content.tags.length}
    <div class="h-tags">
      {#each content.tags as t (t.name)}
        <div class="h-tag">
          <div class="h-line"><span class="h-name"><span class="k">PLC tag:</span> {t.name}</span><span class="h-val">{t.value}</span></div>
          {#if t.description}<div class="h-sub">{t.description}</div>{/if}
          <div class="h-sub" class:bad={t.quality !== 'good'}>{t.qualityText}{t.age ? ` · ${t.age}` : ''}</div>
        </div>
      {/each}
      {#if content.moreTags}<div class="h-sub">+ {content.moreTags} flere PLC-tags</div>{/if}
    </div>
  {:else}
    <div class="h-sub">Ingen PLC-tags at vise</div>
  {/if}

  {#each content.plcs as p (p.key)}
    <div class="h-plc" class:bad={!p.ok}><span class="k">PLC</span> {p.name}: {p.stateText}</div>
  {/each}

  {#if content.alarms.length}
    <div class="h-alarms">
      {#each content.alarms as a, i (a.tag + a.level + i)}
        <div class="h-alarm" class:unack={a.unacked}><strong>{a.type}</strong> · {a.priority} · {a.stateText}<br /><span class="h-sub">{a.message}</span></div>
      {/each}
      {#if content.moreAlarms}<div class="h-sub">+ {content.moreAlarms} flere alarmer</div>{/if}
    </div>
  {/if}

  <div class="h-op" class:no={!content.operation.can}>{content.operation.text}</div>
</div>

<style>
  .hover-box {
    position: fixed; z-index: 30; pointer-events: none; box-sizing: border-box;
    width: max-content; max-width: 320px; overflow: hidden;
    padding: .5rem .65rem; font-size: .8rem; line-height: 1.3;
    background: var(--panel); color: var(--text); border: 1px solid var(--line); border-radius: var(--radius);
    box-shadow: 0 6px 22px rgba(0, 0, 0, .28);
  }
  .h-title { font-weight: 700; font-size: .9rem; overflow-wrap: anywhere; }
  .h-desc { color: var(--muted); margin-top: .1rem; overflow-wrap: anywhere; }
  .h-sym, .h-plc { margin-top: .3rem; }
  .k { color: var(--muted); }
  .h-title .k, .h-name .k { font-weight: 400; }
  .h-tags { margin-top: .35rem; border-top: 1px solid var(--line); padding-top: .3rem; display: flex; flex-direction: column; gap: .25rem; }
  .h-line { display: flex; justify-content: space-between; gap: .75rem; }
  .h-name { font-weight: 600; overflow-wrap: anywhere; }
  .h-val { font-variant-numeric: tabular-nums; white-space: nowrap; font-weight: 600; }
  .h-sub { color: var(--muted); font-size: .74rem; overflow-wrap: anywhere; }
  .bad { color: var(--warn); }
  .h-plc.bad { color: var(--alarm); }
  .h-alarms { margin-top: .35rem; border-top: 1px solid var(--line); padding-top: .3rem; display: flex; flex-direction: column; gap: .2rem; }
  .h-alarm { color: var(--alarm); }
  .h-alarm:not(.unack) { color: var(--text); }
  .h-op { margin-top: .4rem; padding-top: .3rem; border-top: 1px solid var(--line); color: var(--ok); font-weight: 600; }
  .h-op.no { color: var(--muted); font-weight: 500; }
</style>
