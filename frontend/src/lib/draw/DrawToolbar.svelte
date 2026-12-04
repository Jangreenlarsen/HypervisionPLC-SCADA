<script lang="ts">
  // Topmenuen i Tegn (v6.2.0, PLAN.md): én linje i tre zoner — tegningen | værktøjer | zoom, meddelelser og gem.
  // Uddraget af DrawEditor (QA-6); al tilstand ligger i DrawSession, menuerne i egne komponenter.
  import { sizeText } from '../drawingSize';
  import type { GuideOpts, NameOpts } from './editorPrefs';
  import ConnMenu from './ConnMenu.svelte';
  import Menu from './Menu.svelte';
  import MessagesMenu from './MessagesMenu.svelte';
  import SnapMenu from './SnapMenu.svelte';
  import ViewMenu from './ViewMenu.svelte';
  import type { DrawSession } from './session.svelte';

  let { s, guides = $bindable(), showNames = $bindable(), guideEvery = $bindable(), tagMapError, onsize }: {
    s: DrawSession; guides: GuideOpts; showNames: NameOpts; guideEvery: number; tagMapError: string; onsize: () => void;
  } = $props();

  // Menuerne Tegning, version, Forbindelser og kommentaren under Gem og udgiv ▾
  let drawMenu = $state(false), verMenu = $state(false), connMenu = $state(false), saveMenu = $state(false);
  const menuDo = (f: () => unknown) => () => { drawMenu = verMenu = connMenu = false; f(); };
</script>

<div class="toolbar" role="toolbar" aria-label="Tegn">
  <div class="zone">
    <Menu label={s.current ? s.current.name : 'Ny tegning'} title="Skift tegning, ny tegning, størrelse, bindinger, slet" cls="dname" disabled={!s.ready} bind:open={drawMenu}>
      <span class="mhead">Tegninger</span>
      <div class="mlist">
        {#each s.drawings as d (d.id)}
          <button class="mitem" class:cur={d.id === s.current?.id} onclick={menuDo(() => d.id !== s.current?.id && s.io.open(d.id))}>{d.name}</button>
        {:else}<span class="small muted">Ingen tegninger endnu.</span>{/each}
      </div>
      <hr class="mrule" />
      <button class="mitem" onclick={menuDo(() => s.io.startNew())}>+ Ny tegning …</button>
      <button class="mitem" onclick={menuDo(onsize)} title="Tegningens bredde og højde">⤢ Størrelse … <span class="muted">({sizeText(s.size.w, s.size.h)})</span></button>
      {#if s.current}
        <a class="mitem" href={'#editor/' + s.current.id} onclick={() => (drawMenu = false)}>Bindinger →</a>
        <a class="mitem" href={'#simulator/' + s.current.id} onclick={() => (drawMenu = false)} title="Prøv den udgivne tegnings tilstande med indskudte værdier">Simulér →</a>
        <hr class="mrule" />
        <button class="mitem danger" onclick={menuDo(s.io.removeCurrent)} disabled={s.busy} title="Slet tegningen med alle versioner og bindinger">Slet tegning …</button>
      {/if}
    </Menu>
    {#if s.current}
      <Menu label={`v${s.loadedVersion ?? '?'} ${s.isActive ? 'udgivet' : 'kladde'}`} title="Tegningens versioner — åbn en anden, eller udgiv den åbne" cls={s.isActive ? 'ver' : 'ver draft'} bind:open={verMenu}>
        <span class="mhead">Versioner</span>
        <div class="mlist">
          {#each [...s.current.versions].reverse() as v (v.version)}
            <button class="mitem" class:cur={v.version === s.loadedVersion} onclick={menuDo(() => s.current && v.version !== s.loadedVersion && s.io.open(s.current.id, v.version))}>
              v{v.version} <span class="muted">{v.version === s.current.active_version ? '(udgivet)' : '(kladde)'}</span>{v.comment ? ` — ${v.comment}` : ''}</button>
          {/each}
        </div>
        <span class="muted small">Ældre end de 50 nyeste versioner slettes automatisk (den aktive bevares).</span>
        {#if !s.isActive}<hr class="mrule" /><button class="primary" onclick={menuDo(s.io.publishLoaded)}>Udgiv v{s.loadedVersion}</button>{/if}
      </Menu>
    {:else}
      <input bind:value={s.newName} placeholder="Navn på ny tegning" maxlength="80" class="newname" aria-label="Navn på ny tegning" />
    {/if}
    <!-- fast plads (regel 9): intet flytter sig, når mærket kommer og går -->
    <span class="dirtyslot">{#if s.dirty}<span class="dirty" title={s.drafts.draftNote ? `Der er ændringer, der ikke er gemt. ${s.drafts.draftNote}` : 'Der er ændringer, der ikke er gemt — en kladde gemmes løbende i denne browser'}>● <span class="long">ikke gemt</span>{#if s.drafts.draftNote} ⚠{/if}</span>{/if}</span>
  </div>

  <div class="zone tools">
    <Menu label="Vis" title="Gitter, hjælpelinjer og navne"><ViewMenu {s} bind:guides bind:showNames bind:guideEvery {tagMapError} /></Menu>
    <Menu label="Fang" title="Fang til gitter, objekter, rør og hjælpelinjer"><SnapMenu bind:guides /></Menu>
    <Menu label="Forbindelser" short="Forb." title="Tjek forbindelser: åbne ender, ret, bind" badge={s.conn.connBadge} good={s.conn.connErrors === 0}
      hot={s.conn.connErrors > 0} wide bind:open={connMenu}><ConnMenu {s} {menuDo} /></Menu>
    <button class:on={s.flowOpen} onclick={() => (s.flowOpen = !s.flowOpen)} disabled={!s.current}
      title="Flow: hvordan rør og rørstykker viser det beregnede flow på Overview (forbindelsesgrupper)">Flow</button>
    <button onclick={s.io.goSimulate} disabled={!s.current || s.busy} title="Åbn tegningen i simulatoren (den udgivne version) — knappen Tegn derovre fører tilbage hertil">Simulér</button>
  </div>

  <div class="zone right">
    <span class="zoombar" role="group" aria-label="Zoom">
      <button onclick={() => s.canvasRef?.perform('zoomOut')} disabled={!s.ready} title="Zoom ud (Ctrl+−)" aria-label="Zoom ud">−</button>
      <span class="zoom">{Math.round(s.zoomLevel * 100)} %</span>
      <button onclick={() => s.canvasRef?.perform('zoomIn')} disabled={!s.ready} title="Zoom ind (Ctrl++)" aria-label="Zoom ind">+</button>
      <button onclick={() => s.canvasRef?.perform('zoomFit')} disabled={!s.ready} title="Tilpas til vinduet (Ctrl+0)" aria-label="Tilpas til vinduet">⤢</button>
    </span>
    <Menu label="Meddelelser" short="🔔" title="Systemets beskeder om tegningen (gem, rettelser, advarsler)" badge={s.msgs.badge} hot={s.msgs.hot}
          wide align="right" bind:open={s.msgs.msgOpen} onopen={() => (s.msgs.unread = 0)}><MessagesMenu {s} /></Menu>
    {#if s.current}
      <button onclick={() => s.io.save(false)} disabled={s.busy || !s.ready} title="Gem som en ny kladde-version — Overview viser stadig den udgivne"><span class="long">Gem kladde</span><span class="short">Kladde</span></button>
    {/if}
    <span class="split">
      <button class="primary" onclick={() => s.io.save(true)} disabled={s.busy || !s.ready}>{#if s.current}<span class="long">Gem og udgiv</span><span class="short">Udgiv</span>{:else}Opret tegning{/if}</button>
      <Menu label="Kommentar til versionen" bare cls="primary caret" align="right" badge={s.comment.trim() ? '●' : ''} good
        title="Kommentar til versionen, der gemmes" bind:open={saveMenu}>
        <label class="field">Kommentar til versionen
          <input bind:value={s.comment} placeholder="fx Ny pumpe i kælderen" maxlength="200" onkeydown={(e) => { if (e.key === 'Enter') saveMenu = false; }} />
        </label>
        <span class="small muted">Gemmes med næste <em>Gem kladde</em> eller <em>Gem og udgiv</em>.</span>
      </Menu>
    </span>
  </div>
</div>

<style>
  /* Topmenuen (v6.2.0): én linje i tre zoner, der ikke ombrydes; værktøjszonen fylder midten */
  .toolbar { margin-bottom: .35rem; display: flex; align-items: center; gap: .35rem .75rem; flex-wrap: wrap; min-width: 0; }   /* én linje ned til ~1000 px; derunder hele zoner på næste linje */
  .zone { display: flex; align-items: center; gap: .35rem; flex-wrap: nowrap; flex: none; }
  .zone.tools { flex: 1 1 auto; padding-left: .75rem; border-left: 1px solid var(--line); }
  .zone.right { flex: none; padding-left: .75rem; border-left: 1px solid var(--line); }
  .toolbar :global(button.dname) { font-weight: 600; max-width: 16rem; overflow: hidden; text-overflow: ellipsis; }
  .toolbar :global(button.ver) { font-size: .8rem; padding: .2rem .45rem; }
  .toolbar :global(button.ver.draft) { background: #fff8e1; border-color: #e0b062; }
  .newname { width: 12rem; }
  .dirty { color: #ef6c00; font-size: .8rem; white-space: nowrap; }
  .dirtyslot { display: inline-block; flex: none; width: 6.4rem; }
  @media (max-width: 1250px) { .dirtyslot { width: 2.2rem; } }
  .split { display: inline-flex; flex: none; }
  .split > button { border-top-right-radius: 0; border-bottom-right-radius: 0; white-space: nowrap; }
  .split :global(button.caret) { border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: 1px solid rgba(255, 255, 255, .5); padding-left: .35rem; padding-right: .35rem; }
  .short { display: none; }
  @media (max-width: 1250px) { .long { display: none; } .short { display: inline; } .zoombar .zoom { display: none; } }
  .toolbar :global(.mlist) { display: flex; flex-direction: column; max-height: 45vh; overflow: auto; }
  .toolbar :global(.mitem) { text-align: left; border: 0; background: none; padding: .3rem .4rem; border-radius: 4px; color: inherit; text-decoration: none; white-space: nowrap; }
  .toolbar :global(.mitem:hover:not(:disabled)) { background: var(--hover, #eef3f8); }
  .toolbar :global(.mitem.cur) { font-weight: 600; background: var(--hover, #eef3f8); }
  .toolbar :global(.mitem.danger) { color: var(--danger, #c62828); }
  .zoombar { display: inline-flex; align-items: center; gap: 4px; }
  .zoombar .zoom { min-width: 3.6em; text-align: center; font-variant-numeric: tabular-nums; }
  /* Værktøjslinjens menuer (Vis, Fang, Meddelelser) skal ligge over tegnefladens lag, men UNDER topmenuen (App.svelte: 40):
     tegnefladen får sin egen stablingskontekst (.layout z-index 0), så dens lag (53–56) ikke konkurrerer med menuerne. */
  .toolbar { position: relative; z-index: 30; }
  .field { display: flex; flex-direction: column; gap: .25rem; font-size: .85rem; color: var(--muted); margin-bottom: .5rem; }
  .field :global(select), .field input { width: 100%; }
</style>
