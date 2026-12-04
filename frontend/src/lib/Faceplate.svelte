<script lang="ts">
  // NY-7: faceplatens informationsdel — driftsart øverst, signaler (værdi/kvalitet/alder), aktive alarmer med kvittering og en lille trend for
  // den seneste time. Betjeningsknapperne (positioner, setpunkt, puls) ligger i Overview's dialog under denne del, så al eksisterende
  // sikkerhed (bekræftelse, expected, kode, rettigheder, audit) er uændret. Fast layout: sektionerne har faste pladser og højder, så intet
  // flytter sig, når værdier, alarmer eller trend skifter. ISA-101: neutral, intet farvestærkt undtagen alarmer.
  import { get, post, type TagMeta } from './api';
  import { formatValue } from './animate';
  import { MODE_TXT, sparkPath, type Mode, type SparkPoint } from './faceplate';
  import type { HoverContent } from './hoverInfo';
  import type { SymbolView } from './symbolUi';

  let { content, sym, mode, canOperate, connected, modePick = null, busy = false, trendTags = [], meta = {}, onpickmode }: {
    content: HoverContent; sym: SymbolView; mode: Mode | null; canOperate: boolean; connected: boolean;
    /** Den driftsart operatøren har valgt at skifte til (venter på bekræftelse nederst i dialogen) */
    modePick?: 'auto' | 'manual' | null; busy?: boolean;
    /** Tags der får en lille trend (højst 3) */
    trendTags?: string[]; meta?: Record<string, TagMeta>;
    onpickmode?: (to: 'auto' | 'manual') => void;
  } = $props();

  const W = 150, H = 26;
  let series = $state<Record<string, SparkPoint[]>>({});
  let range = $state<{ start: number; end: number }>({ start: 0, end: 1 });
  let loaded = $state(false);
  let trendError = $state('');
  const trendKey = $derived(trendTags.join(','));

  // Trenden hentes ved åbning og derefter hvert 30. sekund, så længe faceplaten er åben. Serveren sender kun de tags, brugeren må trende.
  $effect(() => {
    const key = trendKey;
    if (!key) return;
    let stopped = false;
    const load = async (): Promise<void> => {
      const end = Date.now() / 1000, start = end - 3600;
      try {
        const r = await get<{ series?: Record<string, SparkPoint[]> }>(
          `/api/trends/data?tags=${key.split(',').map(encodeURIComponent).join(',')}&start=${start}&end=${end}&points=60`);
        if (stopped) return;
        series = r.series ?? {};
        range = { start, end };
        trendError = '';
        loaded = true;
      } catch (e) {
        if (!stopped) { trendError = (e as Error).message; loaded = true; }
      }
    };
    void load();
    const timer = setInterval(load, 30_000);
    return () => { stopped = true; clearInterval(timer); };
  });

  const latest = (pts: SparkPoint[] | undefined): number | null => {
    for (let i = (pts?.length ?? 0) - 1; i >= 0; i--) { const v = pts![i][1]; if (typeof v === 'number' && Number.isFinite(v)) return v; }
    return null;
  };
  const label = (t: string): string => meta[t]?.description || t;
  /** Seneste værdi som tekst: til/fra-tag som Til/Fra, ellers med enhed og decimaler */
  const lastText = (t: string, pts: SparkPoint[] | undefined): string => {
    const v = latest(pts);
    return v === null ? '' : formatValue(meta[t]?.is_bool ? v !== 0 : v, meta[t]);
  };
  const trendText = (t: string): string => {
    if (!loaded) return 'henter …';
    if (trendError) return 'ingen trend';
    if (!(t in series)) return 'ingen adgang til trend';
    return series[t].length ? '' : 'ingen historik';
  };

  let ackError = $state('');
  let ackNote = $state('');
  let acking = $state<string | null>(null);
  async function ack(key: string): Promise<void> {
    ackError = '';
    ackNote = '';
    acking = key;
    try {
      const r = await post<{ acked?: number }>('/api/alarms/ack', { keys: [key] });   // kun den viste alarm — aldrig "alle" (BET-4)
      if (!r?.acked) ackNote = 'Alarmen var allerede kvitteret eller er ophørt — intet ændret.';
    } catch (e) {
      ackError = (e as Error).message;
    } finally {
      acking = null;
    }
  }
</script>

<div class="fp" data-faceplate>
  {#if mode !== null && sym.mode}
    <div class="fp-mode" role="group" aria-label="Driftsart" data-mode={mode}>
      <span class="fp-mode-label">Driftsart</span>
      <strong class="fp-mode-now">{MODE_TXT[mode]}</strong>
      {#if canOperate}
        <span class="fp-mode-btns">
          {#each ['auto', 'manual'] as const as m}
            <button class="small" class:now={mode === m} class:picked={modePick === m} aria-pressed={mode === m}
              title={mode === m ? `Står i ${MODE_TXT[m].toLowerCase()}` : `Skift driftsart til ${MODE_TXT[m].toLowerCase()}`}
              disabled={busy || !connected} onclick={() => mode !== m && onpickmode?.(m)}>{MODE_TXT[m]}</button>
          {/each}
        </span>
      {:else}
        <span class="small muted">Skift kræver rollen operatør</span>
      {/if}
    </div>
  {/if}

  <section class="fp-sec" aria-label="Signaler">
    <h3>Signaler</h3>
    {#if content.tags.length}
      <table class="fp-tags">
        <colgroup><col /><col style="width: 7.5rem" /><col style="width: 8.5rem" /></colgroup>
        <tbody>
          {#each content.tags as t, i (t.name)}
            {#if t.group && t.group !== content.tags[i - 1]?.group}<tr class="grp"><th colspan="3">{t.group}</th></tr>{/if}
            <tr>
              <td><span class="nm">{t.name}</span><span class="sub">{t.description ? `${t.description} · ` : ''}{t.label}</span></td>
              <td class="val">{t.value}</td>
              <td class="q" class:bad={t.quality !== 'good'}>{t.qualityText}{t.age ? ` · ${t.age}` : ''}</td>
            </tr>
          {/each}
        </tbody>
      </table>
      {#if content.moreTags}<p class="small muted">+ {content.moreTags} flere PLC-tags</p>{/if}
    {:else}
      <p class="small muted">Ingen PLC-tags at vise</p>
    {/if}
    {#each content.plcs as p (p.key)}
      {#if !p.ok}<p class="small plc-bad">PLC {p.name}: {p.stateText}</p>{/if}
    {/each}
  </section>

  <section class="fp-sec" aria-label="Alarmer">
    <h3>Alarmer</h3>
    {#if content.alarms.length}
      <ul class="fp-alarms">
        {#each content.alarms as a (a.key)}
          <li class:unack={a.unacked}>
            <span class="al-txt"><strong>{a.type}</strong> · {a.priority} · {a.stateText}<span class="sub">{a.tag}: {a.message}</span></span>
            {#if a.unacked && canOperate}
              <button class="small" onclick={() => ack(a.key)} disabled={acking !== null} aria-label="Kvittér alarm {a.tag}">Kvittér</button>
            {/if}
          </li>
        {/each}
      </ul>
      {#if content.moreAlarms}<p class="small muted">+ {content.moreAlarms} flere alarmer — se Alarmer</p>{/if}
      {#if ackError}<p class="small error" role="alert">{ackError}</p>{/if}
      {#if ackNote}<p class="small muted" role="status">{ackNote}</p>{/if}
    {:else}
      <p class="small muted">Ingen aktive alarmer på udstyrets tags</p>
    {/if}
  </section>

  {#if trendTags.length}
    <section class="fp-sec" aria-label="Trend, seneste time">
      <h3>Trend · seneste time</h3>
      {#each trendTags as t (t)}
        {@const pts = series[t]}
        {@const d = pts ? sparkPath(pts, range.start, range.end, W, H) : null}
        <div class="spark">
          <span class="nm" title={t}>{label(t)}</span>
          <svg width={W} height={H} viewBox="0 0 {W} {H}" role="img" aria-label="Trend for {label(t)}">
            <rect x="0.5" y="0.5" width={W - 1} height={H - 1} class="frame" />
            {#if d}<path {d} class="line" />{/if}
          </svg>
          <span class="val">{lastText(t, pts) || trendText(t) || '—'}</span>
        </div>
      {/each}
      {#if trendError}<p class="small error" role="alert">Trend: {trendError}</p>{/if}
    </section>
  {/if}
</div>

<style>
  .fp { display: flex; flex-direction: column; gap: .5rem; margin: .4rem 0 .6rem; }
  .fp-mode { display: flex; align-items: center; gap: .6rem; min-height: 2.6rem; padding: .35rem .6rem; border: 1px solid var(--line); border-radius: var(--radius); background: var(--panel-2); }
  .fp-mode-label { color: var(--muted); font-size: .8rem; }
  .fp-mode-now { display: inline-block; min-width: 4.6rem; font-size: 1.05rem; }
  .fp-mode-btns { display: inline-flex; gap: .3rem; margin-left: auto; }
  .fp-mode-btns button { min-width: 4.6rem; }
  .fp-mode-btns button.now { font-weight: 700; outline: 2px solid var(--text); outline-offset: -2px; }
  .fp-mode-btns button.picked { outline: 2px dashed var(--accent); outline-offset: 1px; }
  .fp-sec h3 { margin: 0 0 .2rem; font-size: .8rem; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .03em; }
  .fp-tags { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: .85rem; }
  .fp-tags td, .fp-tags th { padding: .15rem .3rem; vertical-align: top; border-bottom: 1px solid var(--line); text-align: left; }
  .fp-tags th { font-size: .75rem; color: var(--muted); }
  .nm { display: block; font-weight: 600; overflow-wrap: anywhere; }
  .sub { display: block; font-size: .72rem; color: var(--muted); font-weight: 400; overflow-wrap: anywhere; }
  .val { font-variant-numeric: tabular-nums; font-weight: 600; text-align: right; white-space: nowrap; }
  .q { font-size: .72rem; color: var(--muted); }
  .q.bad { color: var(--warn); }
  .plc-bad { color: var(--alarm); margin: .2rem 0 0; }
  .fp-alarms { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: .2rem; }
  .fp-alarms li { display: flex; align-items: center; gap: .5rem; justify-content: space-between; padding: .2rem .3rem; border-bottom: 1px solid var(--line); font-size: .85rem; }
  .fp-alarms li.unack { color: var(--alarm); }
  .al-txt { min-width: 0; overflow-wrap: anywhere; }
  .spark { display: grid; grid-template-columns: minmax(0, 1fr) 150px 6.5rem; align-items: center; gap: .5rem; min-height: 1.9rem; font-size: .85rem; }
  .spark svg { display: block; }
  .spark .frame { fill: none; stroke: var(--line); }
  .spark .line { fill: none; stroke: var(--text); stroke-width: 1.4; stroke-linejoin: round; }
  .spark .val { font-size: .8rem; }
  p { margin: .15rem 0; }
  @media (max-width: 560px) {
    .spark { grid-template-columns: minmax(0, 1fr) 110px 5.5rem; }
    .spark svg { width: 110px; }
    .fp-tags col:nth-child(2) { width: 5.5rem; }
    .fp-tags col:nth-child(3) { width: 6rem; }
  }
</style>
