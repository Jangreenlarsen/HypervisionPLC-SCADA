<script lang="ts">
  import { trapFocus } from '../lib/focusTrap';
  import { modalAbove } from '../lib/modalGuard';
  import { lastDrawing, rememberDrawing } from '../lib/nav';
  import { flashPressed } from '../lib/pulseFlash';
  import { onDestroy, onMount, tick } from 'svelte';
  import { alarmMarks } from '../lib/alarmMark';
  import { mountCharts } from '../lib/chartRender';
  import { applyAlarmBadges, markNavClickable, navTarget, NAV_TARGETS } from '../lib/navSymbols';
  import { loadAcked, pruneAckedWhenKnown, saveAcked, splitProblems } from '../lib/plcAck';
  import MessageSlot from '../lib/MessageSlot.svelte';
  import ChartBig from '../lib/ChartBig.svelte';
  import type { Msg } from '../lib/messages';
  import { ApiError, get, post as apiPost, type Alarm, type Binding, type DrawingView, type LiveValue, type PlcSummary } from '../lib/api';
  import HoverInfo from '../lib/HoverInfo.svelte';
  import Faceplate from '../lib/Faceplate.svelte';
  import { modeBlock, modeOf, sparkTags, switchLabel } from '../lib/faceplate';
  import { boundElements, buildHoverInfo, pickHoverElement, type HoverContent } from '../lib/hoverInfo';
  import { hoverEnabled, hoverPointerAllowed, setHoverEnabled } from '../lib/hoverInfoPref';
  import { TitleHider } from '../lib/hoverTitles';
  import { clickFor, parseSetpoint, positionLabel, positions, rangeText, toggleQuestion } from '../lib/actions';
  import { formatValue } from '../lib/animate';
  import { byTag as indexByTag, fitSvg, mountSvg, onLayoutChange, renderAll, renderBinding } from '../lib/canvas';
  import { LiveHandle } from '../lib/liveHub';
  import { clearOverlays, drawOverlay, markPassive } from '../lib/symbolOverlay';
  import { clickAction, clickSide, isOperable, showsBadge, lockedPosition, needsPin, needsPinMode, operateLabel, pickAction, STATE_TXT, stepTarget, type SymbolState, type SymbolView } from '../lib/symbolUi';
  import { panBy, pickDrawing, zoomAt, zoomLevel, type View } from '../lib/viewport';
  import { breadcrumb, childrenOf, flatOrder, indentedName } from '../lib/drawingTree';
  import { plcChip } from '../lib/topbar';
  import { createLoadGuard, drawingPrint, shouldLoadFromHash } from '../lib/loadGuard';
  import { lockedPlcs, remoteBlock } from '../lib/remoteLock';
  import { SEND_TIMEOUT_MS, bindingBlock, connectionBlock, createSendGuard, enterSubmits, expectedOf, operateBlock, recentStep, type LastStep } from '../lib/safeOperate';

  // Betjening afbrydes efter samme tid som spærren mod dobbeltklik varer. Serveren kan have udført et afbrudt kald; toggle og
  // symbolskift er dækket af `expected`/symbollåsen, og beskeden beder operatøren kontrollere værdien før et nyt forsøg
  const post = <T,>(path: string, body: unknown): Promise<T> => apiPost<T>(path, body, SEND_TIMEOUT_MS);

  let { route = 'overview', canEdit = false, canOperate = false, panel = false, kiosk = false, sourceUrl = '', onlogout, username = '', role }: {
    route?: string; canEdit?: boolean; canOperate?: boolean;
    /** Til hover-info (NY-14): valget gemmes pr. bruger, og standarden afhænger af rollen */
    username?: string; role?: string;
    /** Driftpanel: kun tegningen — ingen værktøjslinje; "Log ud" (og evt. tegningerne) i en smal kolonne til venstre. */
    panel?: boolean; sourceUrl?: string; onlogout?: () => void;
    /** Kiosk (NY-10): kun tegning, Log ud, alarmklokke og version — også tegningsknapperne skjules (undertegninger nås via tegningens egne genveje). */
    kiosk?: boolean;
  } = $props();

  interface Dialog { binding: Binding; step: 'input' | 'confirm'; input: string; value: number | null; error: string; busy: boolean }
  interface Toast { kind: 'ok' | 'warn' | 'error'; text: string }
  /** Faceplate-dialog for et symbol efter symbolstandarden (positioner, trykknap eller setpunkt) — NY-7. `modePick`: driftsarten
   *  operatøren er ved at skifte til (bekræftes nederst); den er uafhængig af `pick` (positionen). */
  interface SymDialog {
    element: string; name: string; sym: SymbolView; pick: number | null; pin: string; entry: string;
    writes: { tag: string; value: number; pulse: boolean }[] | null; error: string; busy: boolean; modePick?: 'auto' | 'manual' | null;
    /** Serveren har bedt om koden til driftsskiftet, selv om visningen ikke troede, den var nødvendig — feltet vises så alligevel */
    pinForced?: boolean;
  }

  interface DrawingRow { id: string; name: string; start?: boolean; disabled?: boolean; parent_id?: string | null; active_version?: number; updated_at?: unknown }
  let drawings = $state<DrawingRow[]>([]);
  // UI-3: aftryk af den tegning, der vises (udgivet version, ændringstidspunkt, deaktiveret) — ændres det på serveren, genindlæses tegningen
  let shownPrint = '';
  let selected = $state('');
  // Tegningshierarki (v6.22.0, ISA-101): vælgeren indrykket, brødkrumme og undertegninger. Listen er allerede filtreret efter
  // brugerens adgang (en skjult forælder kommer som parent_id = null), så en begrænset bruger kun ser sine egne led.
  const ordered = $derived(flatOrder(drawings));
  const crumbs = $derived(breadcrumb(drawings, selected));
  const kids = $derived(childrenOf(drawings, selected));
  // Rækkerne vises kun hvis NOGEN tegning er med i et hierarki — og så for ALLE tegninger med fast højde, så intet flytter sig,
  // når man skifter mellem en tegning med og en uden forælder/børn. Uden hierarki bruger siden ingen ekstra plads.
  const hasHierarchy = $derived(drawings.some((d) => d.parent_id));
  let view = $state<DrawingView | null>(null);
  let error = $state('');
  let plcs = $state<Record<string, PlcSummary>>({});
  // Kvitterede PLC-fejl (v1.9.0): skjules som banner, til PLC'en har været i orden igen
  let acked = $state<Set<string>>(loadAcked());
  function ackPlc(key: string): void { acked = new Set([...acked, key]); saveAcked(acked); }
  function unackAll(): void { acked = new Set(); saveAcked(acked); }
  let connected = $state(false);
  let liveError = $state<string | null>(null);   // serverens afvisning af live-abonnementet (fx over 2000 tags) — vises i stedet for tavse 'unknown'-værdier
  let staleSince = $state<number | null>(null);   // UI-1: tidspunkt for de sidste data, før forbindelsen blev tabt
  let dialog = $state<Dialog | null>(null);
  let symDialog = $state<SymDialog | null>(null);
  let toast = $state<Toast | null>(null);
  let container: HTMLDivElement;
  let svgRoot: SVGSVGElement | null = null;
  let stopLayout: (() => void) | null = null;

  /** Tegningen fylder den ledige plads i vinduet med sine proportioner (genberegnes ved resize/zoom). */
  const fit = () => fitSvg(svgRoot, container);

  // ---- zoom og panorering (ændrer kun viewBox — tegningen fylder stadig den samme plads)
  let full: View | null = null;
  let cur: View | null = null;
  let zoom = $state(1);
  const pointers = new Map<number, { x: number; y: number }>();
  let dragStart: { x: number; y: number } | null = null;
  let dragged = false; // et træk må ikke udløse klik-handlinger i tegningen
  let pinchDist = 0;

  function applyView(v: View): void {
    if (!svgRoot || !full) return;
    cur = v;
    svgRoot.setAttribute('viewBox', `${v.x} ${v.y} ${v.w} ${v.h}`);
    zoom = zoomLevel(v, full);
  }

  /** Skærmpunkt → tegningens koordinater i det aktuelle udsnit. */
  function toDrawing(clientX: number, clientY: number): { x: number; y: number } | null {
    if (!svgRoot || !cur) return null;
    const r = svgRoot.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    return { x: cur.x + ((clientX - r.left) / r.width) * cur.w, y: cur.y + ((clientY - r.top) / r.height) * cur.h };
  }

  function zoomBy(k: number, clientX?: number, clientY?: number): void {
    if (!full || !cur || !svgRoot) return;
    const r = svgRoot.getBoundingClientRect();
    const p = toDrawing(clientX ?? r.left + r.width / 2, clientY ?? r.top + r.height / 2);
    if (p) applyView(zoomAt(cur, full, k, p.x, p.y));
  }

  const resetView = () => full && applyView(full);

  function onWheel(e: WheelEvent): void {
    if (!full) return;
    hideHover();
    e.preventDefault(); // siden scroller ikke — hjulet zoomer i tegningen
    zoomBy(e.deltaY < 0 ? 1.25 : 1 / 1.25, e.clientX, e.clientY);
  }

  function onPointerDown(e: PointerEvent): void {
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 1) {
      dragStart = { x: e.clientX, y: e.clientY };
      dragged = false;
    } else if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinchDist = Math.hypot(a.x - b.x, a.y - b.y);
    }
  }

  function onPointerMove(e: PointerEvent): void {
    const prev = pointers.get(e.pointerId);
    if (!prev || !full || !cur || !svgRoot) return;
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.size === 2) {
      // Knib: zoom om midtpunktet mellem fingrene
      const [a, b] = [...pointers.values()];
      const dist = Math.hypot(a.x - b.x, a.y - b.y);
      if (pinchDist > 0 && dist > 0) zoomBy(dist / pinchDist, (a.x + b.x) / 2, (a.y + b.y) / 2);
      pinchDist = dist;
      dragged = true;
      return;
    }
    if (dragStart && !dragged && Math.hypot(e.clientX - dragStart.x, e.clientY - dragStart.y) < 5) return;
    if (zoom <= 1.0001) return; // hele tegningen vises — intet at panorere
    dragged = true;
    const r = svgRoot.getBoundingClientRect();
    applyView(panBy(cur, full, -((e.clientX - prev.x) / r.width) * cur.w, -((e.clientY - prev.y) / r.height) * cur.h));
  }

  function onPointerUp(e: PointerEvent): void {
    pointers.delete(e.pointerId);
    if (pointers.size < 2) pinchDist = 0;
    if (!pointers.size) dragStart = null;
  }
  let toastTimer: ReturnType<typeof setTimeout>;

  // ---- NY-14: hover-info på symboler. ÉN delegeret lytter på tegningen (ikke pr. element og ikke pr. live-opdatering); boksen tegnes først,
  // når musen har hvilet på et symbol i HOVER_DELAY_MS. Touch ignoreres. Indholdet beregnes kun, mens boksen er synlig.
  const HOVER_DELAY_MS = 400;
  let hoverChoice = $state<boolean | null>(null);   // valgt i denne visning; ellers det gemte valg / rollens standard
  const hoverOn = $derived(hoverChoice ?? hoverEnabled(username, role));
  let hover = $state<{ element: string; name: string; members: string[]; anchor: { left: number; top: number; width: number; height: number } } | null>(null);
  let hoverTimer: ReturnType<typeof setTimeout> | undefined;
  let hoverPending: string | null = null;
  let hoverDescribed: Element | null = null;
  const titles = new TitleHider();   // browserens egen tooltip (SVG <title>) må ikke vises oveni
  let activeAlarms = $state.raw<Alarm[]>([]);
  const bound = $derived(boundElements(view?.bindings ?? []));

  function hideHover(): void {
    clearTimeout(hoverTimer);
    hoverPending = null;
    hover = null;
    titles.restore();
    hoverDescribed?.removeAttribute('aria-describedby');
    hoverDescribed = null;
  }

  function hoverTarget(t: Element | null): { id: string; el: Element } | null {
    if (!svgRoot || !view) return null;
    const chain: { id: string; name: string; el: Element }[] = [];
    for (let el = t; el && el !== svgRoot && container.contains(el); el = el.parentElement) {
      if (el.id) chain.push({ id: el.id, name: el.getAttribute('data-hv-name') ?? '', el });
    }
    const id = pickHoverElement(chain, bound, symbolsOf(), view.symbols);
    const hit = id ? chain.find((c) => c.id === id) : undefined;
    return hit ? { id: hit.id, el: hit.el } : null;
  }

  function showHover(h: { id: string; el: Element }, keyboard = false): void {
    if (!hoverOn || !view) return;
    const r = h.el.getBoundingClientRect();
    hover = {
      element: h.id, name: h.el.getAttribute('data-hv-name') ?? '',
      members: Array.from(h.el.querySelectorAll('[id]'), (e) => e.id),
      anchor: { left: r.left, top: r.top, width: r.width, height: r.height },
    };
    if (keyboard) {
      h.el.setAttribute('aria-describedby', 'hv-hover');
      hoverDescribed = h.el;
    }
  }

  const hoverBlocked = (): boolean => !!(dialog || symDialog || bigChart) || pointers.size > 0;

  function onHoverOver(e: PointerEvent): void {
    if (!hoverOn || !hoverPointerAllowed(e.pointerType) || hoverBlocked()) return;
    const h = hoverTarget(e.target as Element | null);
    if (!h) { hideHover(); return; }
    if (h.id === (hover?.element ?? hoverPending)) return;   // samme symbol (musen flyttes inde i det): intet skifter
    hideHover();
    if (svgRoot) titles.hide(h.el, svgRoot);
    hoverPending = h.id;
    hoverTimer = setTimeout(() => { hoverPending = null; if (!hoverBlocked()) showHover(h); }, HOVER_DELAY_MS);
  }

  function onHoverFocus(e: FocusEvent): void {
    const t = e.target as Element | null;
    if (!hoverOn || hoverBlocked() || !t?.matches?.('[data-hv-kbd]:focus-visible')) return;   // kun tastaturfokus — et museklik giver ikke boksen
    const h = hoverTarget(t);
    if (!h) return;
    hideHover();
    if (svgRoot) titles.hide(h.el, svgRoot);
    showHover(h, true);
  }

  function toggleHover(): void {
    const on = !hoverOn;
    hoverChoice = on;
    if (!on) hideHover();
    if (!setHoverEnabled(username, on)) showToast('warn', 'Valget kunne ikke gemmes i browseren (lokal lagring er slået fra) — det gælder kun, til siden genindlæses.');
  }

  $effect(() => { if (dialog || symDialog || bigChart) hideHover(); });

  const hoverContent = $derived.by((): HoverContent | null => {
    if (!hover || !view) return null;
    void liveRev;   // værdierne i boksen følger live-opdateringerne, mens den er synlig
    return buildHoverInfo({
      element: hover.element, name: hover.name, description: view.symbols[hover.element] ?? '', members: hover.members,
      bindings: view.bindings, tags: view.tags, values, alarms: activeAlarms, plcs, symbol: symbolsOf()[hover.element],
      canOperate, connected, drawingDisabled: !!view.disabled, now: Date.now(),
    });
  });
  // UI-6: et bekræftelsestrin (skriv, skift, puls) starter med fokus på Annullér — et enkelt Enter udfører aldrig en skrivning til PLC'en
  let dlgCancel = $state<HTMLButtonElement | null>(null);
  $effect(() => { if (dialog?.step === 'confirm' && dlgCancel) queueMicrotask(() => dlgCancel?.focus()); });

  const values: Record<string, LiveValue> = {};
  // `values` er et almindeligt objekt (tegningens render-funktioner læser det direkte). Dialogerne skal alligevel vise den levende
  // værdi (F-01): hver ændring tæller `liveRev` op, og `lv()` læser den, så alt i en dialog, der går gennem `lv()`, opdateres.
  let liveRev = $state(0);
  const lv = (tag: string): LiveValue | undefined => { void liveRev; return values[tag]; };
  let byTag = new Map<string, Binding[]>();

  let alarmTags = new Map<string, 'unack' | 'ack'>();

  /** Rød alarmmarkering på de dele, der viser et tag i alarm som værdi (v0.87.0: kun Værdi/Niveau — se lib/alarmMark). */
  function markAlarms(): void {
    if (!container || !view) return;
    const marks = alarmMarks(view.bindings, alarmTags);
    for (const element of new Set(view.bindings.map((b) => b.element))) {
      const el = container.querySelector(`#${CSS.escape(element)}`);
      if (!el) continue;
      const st = marks.get(element);
      el.classList.toggle('hv-alarm-unack', st === 'unack');
      el.classList.toggle('hv-alarm-ack', st === 'ack');
    }
  }

  // ---- symbolstandarden: pseudo-tag → symbol (til tilstandsmærker)
  let pseudoOf = new Map<string, string>();

  const symbolsOf = (): Record<string, SymbolView> => view?.symbol_config ?? {};
  let stopCharts: () => void = () => {};
  const shownPos = (element: string): number | null => {
    const v = lv(symbolsOf()[element]?.pseudo?.pos ?? '')?.value;
    return typeof v === 'number' ? v : null;
  };
  const symState = (element: string): SymbolState | null => {
    const p = symbolsOf()[element]?.pseudo;
    if (!p) return null;
    return (lv(p.state)?.value as SymbolState) ?? 'unknown';
  };
  const symName = (element: string): string =>
    svgRoot?.querySelector(`#${CSS.escape(element)}`)?.getAttribute('data-hv-name') || element;

  function overlay(element: string): void {
    const s = symbolsOf()[element];
    if (!svgRoot || !s || s.op !== 'positions') return;
    const remote = values[s.pseudo?.remote ?? '']?.value;
    drawOverlay(svgRoot, element, {
      state: symState(element),
      badge: showsBadge(s),   // tilstandsmærket kan fravælges i guiden (v2.12.0)
      remoteLabel: typeof remote === 'number' ? s.labels[remote] ?? null : null,
      locked: values[s.pseudo?.locked ?? '']?.value === true,
      lockedLabels: s.labels.filter((_, j) => s.lock_positions[j]),
    });
  }

  const live = new LiveHandle(
    (changes) => {
      Object.assign(values, changes);
      liveRev++;
      for (const name of Object.keys(changes)) for (const b of byTag.get(name) ?? []) render(b);
      for (const name of Object.keys(changes)) {
        const el = pseudoOf.get(name);
        if (el) overlay(el);
      }
    },
    (p, c, err, known) => {
      plcs = p;
      connected = c;
      liveError = err ?? null;
      staleSince = live.staleSince;
      const kept = pruneAckedWhenKnown(acked, p, known);   // en PLC der er i orden igen: ny fejl vises igen (først når PLC-status er kendt: F-21)
      if (kept.size !== acked.size) { acked = new Set(kept); saveAcked(acked); }
    },
  );

  let alarmSummaryNow: { active: number; unacked: number } | null = null;   // til genvejen til Alarmer (v0.75.0)
  live.onAlarms = (summary, active) => {
    alarmSummaryNow = summary;
    activeAlarms = active;
    applyAlarmBadges(container, summary);
    const next = new Map<string, 'unack' | 'ack'>();
    for (const a of active) {
      if (!a.tag) continue; // PLC-kommunikationsalarmer vises i banneret, ikke på elementer
      const st = a.state === 'active_ack' ? 'ack' : 'unack';
      if (next.get(a.tag) !== 'unack') next.set(a.tag, st);
    }
    alarmTags = next;
    markAlarms();
  };

  function render(b: Binding): void {
    if (container && view) renderBinding(container, b, values, view.tags);
  }

  /** "Gå til tegning" (v6.22.0): adressen opdateres (ny historikpost), så tilbage-knappen og brødkrummen virker. Selve indlæsningen
   *  sker i onHash; er adressen allerede den rigtige (ingen hashchange), indlæses tegningen direkte. */
  async function gotoDrawing(id: string): Promise<void> {
    const target = `#overview/${id}`;
    if (location.hash === target) {
      if (shouldLoadFromHash(id, selected, loads.inFlight)) await load(id);
      return;
    }
    location.hash = target;
  }

  /** Adressen skifter tegning (brødkrumme, undertegning, tilbage-knap, "gå til"): indlæs den, hvis den ikke allerede vises. */
  function onHash(): void {
    const m = /^#overview\/(.+)$/.exec(location.hash);
    if (!m) return;
    let id = m[1];
    try { id = decodeURIComponent(id); } catch { /* ugyldig kodning: brug teksten som den er */ }
    if (!shouldLoadFromHash(id, selected, loads.inFlight)) return;      // vises allerede / hentes allerede
    if (drawings.some((d) => d.id === id)) void load(id);
    else showToast('error', `Tegningen "${id}" findes ikke (eller du har ikke adgang til den)`);
  }

  /** Indlæs en tegning. Hurtige skift: kun den NYESTE indlæsning må sætte visning, valg og adresse (efter hver await tjekkes det). */
  const loads = createLoadGuard();
  async function load(id: string, background = false): Promise<void> {
    if (!background) error = '';
    if (!id) return;
    const token = loads.begin(id);
    const print = drawingPrint(drawings.find((d) => d.id === id));   // aftrykket FØR hentningen: er tegningen nyere, ses det ved næste tjek
    let committed = false;                                       // den nye tegning er sat (fejl efter dette rører ikke den viste tegning)
    try {
      const fetched = await get<DrawingView>(`/api/drawings/${encodeURIComponent(id)}/view`);
      if (!loads.isLatest(token)) return;
      // Baggrundsopdatering (ny udgivet version): en dialog, en stor graf eller et træk kan være åbnet, mens svaret var undervejs — så venter vi
      // til næste tjek (aftrykket er uændret, så den hentes igen); intet må forsvinde under en betjening
      if (background && (dialog || symDialog || bigChart || pointers.size > 0)) return;
      if (background) error = '';
      hideHover();
      view = fetched;
      committed = true;
      shownPrint = print;
      selected = id;
      if (location.hash !== `#overview/${id}`) history.replaceState(null, '', `#overview/${id}`);
      await tick();
      if (!loads.isLatest(token)) return;
      svgRoot = mountSvg(container, view.svg, view.symbols);
      const vb = svgRoot?.viewBox.baseVal;
      full = vb && vb.width > 0 && vb.height > 0 ? { x: vb.x, y: vb.y, w: vb.width, h: vb.height } : null;
      cur = full;
      zoom = 1;
      fit();
      try {
        sessionStorage.setItem('overview.last', id); // husk tegningen i denne fane (fx efter et besøg på Tags)
        rememberDrawing(id);                          // v6.8.7: Tegn, Bindinger og Simulator åbner den samme
      } catch {
        // Huskes bare ikke — ingen funktion afhænger af det
      }
      if (view.disabled) {
        // Deaktiveret tegning (v1.6.0): offline — tegningen vises som tegnet, uden live-data, bindinger og betjening
        byTag = indexByTag([]);
        pseudoOf = new Map();
        live.subscribe([]);
        stopCharts();
        return;
      }
      byTag = indexByTag(view.bindings.filter((b) => b.tag));
      renderAll(container, view.bindings, values, view.tags);
      markAlarms();
      markNavClickable(svgRoot);
      applyAlarmBadges(svgRoot, alarmSummaryNow);
      clearOverlays(svgRoot);
      pseudoOf = new Map();
      for (const [element, s] of Object.entries(symbolsOf())) {
        for (const name of Object.values(s.pseudo ?? {})) pseudoOf.set(name, element);
        if (s.fault) pseudoOf.set(s.fault, element);
        if (isOperable(s)) svgRoot?.querySelector(`#${CSS.escape(element)}`)?.classList.add('hv-clickable');
        if (s.passive && svgRoot) markPassive(svgRoot, element);
        if (s.op === 'positions' && !s.passive && s.click === 'step') svgRoot?.querySelector(`#${CSS.escape(element)}`)?.classList.add('hv-step');
        if (s.chart?.tags?.length) svgRoot?.querySelector(`#${CSS.escape(element)}`)?.classList.add('hv-chart-sym');
        overlay(element);
      }
      markKeyboard();
      live.subscribe([...new Set([...byTag.keys(), ...pseudoOf.keys(), ...Object.values(symbolsOf()).flatMap((s) => [s.tag ?? '', ...(s.signal_tags ?? []).map((t) => t.tag)]).filter(Boolean)])]);
      stopCharts();
      stopCharts = mountCharts(svgRoot, symbolsOf(), view.tags);   // trendgrafer (v0.91.0)
    } catch (e) {
      if (!loads.isLatest(token)) return;       // en forældet indlæsning må hverken ændre visningen eller vise sin fejl
      // F-07: en fejl ved indlæsning efterlader den tegning, der allerede vises (med dens live-værdier), og viser fejlen; valg og adresse
      // sættes tilbage til den viste tegning, så vælgeren ikke siger noget andet end tegningen
      error = `Kunne ikke vise tegningen: ${(e as Error).message}`;
      if (!committed && view) {
        selected = view.id;
        if (/^#overview/.test(location.hash) && location.hash !== `#overview/${view.id}`) history.replaceState(null, '', `#overview/${view.id}`);
      }
    } finally {
      loads.finish(token);
    }
  }

  // UI-3 (F-06): en ny udgivet version af tegningen (eller deaktivering, omdøbning, nyt hierarki) vises uden at man genindlæser siden. Tegningslisten
  // hentes jævnligt og når fanen vises igen; ændres aftrykket for den viste tegning, hentes den igen. Live-forbindelsen røres ikke (samme klient,
  // nyt tag-sæt). Står en dialog eller en stor graf åben, venter genindlæsningen til næste tjek (intet må forsvinde under en betjening).
  const REFRESH_MS = 30_000;
  let refreshing = false;
  async function checkPublished(): Promise<void> {
    if (destroyed || refreshing || document.hidden || !view || !selected || loads.inFlight !== null) return;
    refreshing = true;
    try {
      const list = await get<DrawingRow[]>('/api/drawings');
      if (destroyed) return;
      drawings = list;
      const cur = list.find((d) => d.id === selected);
      if (cur && drawingPrint(cur) !== shownPrint && !dialog && !symDialog && !bigChart && loads.inFlight === null) await load(selected, true);
    } catch (e) {
      // Næste tjek prøver igen; mistet forbindelse vises allerede ("Ingen forbindelse") og et 401 viser login — ingen ekstra fejl her
      console.warn('Tjek af tegningslisten fejlede:', (e as Error).message);
    } finally {
      refreshing = false;
    }
  }

  /** UI-6: alt der kan betjenes eller åbner noget i tegningen (klik-bindinger, symboler, genveje, trendgrafer) kan nås med Tab og betjenes med Enter/Mellemrum. */
  function markKeyboard(): void {
    if (!svgRoot) return;
    for (const el of svgRoot.querySelectorAll('.hv-clickable, .hv-chart-sym')) {
      if (el.hasAttribute('data-hv-kbd')) continue;
      const name = symName(el.id) || el.getAttribute('data-hv-name') || el.id;
      el.setAttribute('data-hv-kbd', '');
      el.setAttribute('tabindex', '0');
      el.setAttribute('role', 'button');
      el.setAttribute('aria-label', name);
    }
  }

  function showToast(kind: Toast['kind'], text: string): void {
    toast = { kind, text };
    clearTimeout(toastTimer);
    if (kind === 'ok') toastTimer = setTimeout(() => (toast = null), 4000);
  }

  /** Første forfader med en klik-handling (klik rammer ofte et barn, fx teksten i en knap). */
  function clickTarget(target: Element | null): Binding | null {
    let el = target;
    while (el && el !== svgRoot && view) {
      if (el.id) {
        const b = clickFor(view.bindings, el.id);
        if (b) return b;
      }
      el = el.parentElement;
    }
    return null;
  }

  /** Første forfader der er et konfigureret symbol (symbolstandarden). */
  let bigChart = $state<{ cfg: NonNullable<SymbolView['chart']>; title: string } | null>(null);
  /** Første forfader der er et symbol med en trendgraf. */
  function chartTarget(target: Element | null): string | null {
    let el = target;
    const syms = symbolsOf();
    while (el && el !== svgRoot) {
      if (el.id && syms[el.id]?.chart?.tags?.length) return el.id;
      el = el.parentElement;
    }
    return null;
  }

  function symbolTarget(target: Element | null): string | null {
    let el = target;
    const syms = symbolsOf();
    while (el && el !== svgRoot) {
      if (el.id && syms[el.id] && isOperable(syms[el.id])) return el.id;
      el = el.parentElement;
    }
    return null;
  }

  function onCanvasClick(e: MouseEvent): Promise<void> | void {
    if (view?.disabled) return;   // offline: ingen betjening, ingen genveje
    if (dragged) {
      dragged = false; // afslutningen på et træk/knib er ikke et klik
      return;
    }
    return activate(e.target as Element, e);
  }

  /** Tastatur (UI-6): Enter/Mellemrum på et fokuseret tegningselement gør det samme som et klik på det — men først, når tasten SLIPPES (keyup).
   *  Auto-repeat (tasten holdes nede) sender kun keydown; ellers ville en gentaget Enter ramme knappen i den dialog, der netop er åbnet
   *  (fx *Send puls*), og sende uden at operatøren har valgt det. */
  let keyDownOn: Element | null = null;
  const kbdTarget = (e: KeyboardEvent): Element | null => {
    const el = (e.target as Element | null)?.closest?.('[data-hv-kbd]') ?? null;
    return el && container.contains(el) ? el : null;
  };
  function onCanvasKeyDown(e: KeyboardEvent): void {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const el = kbdTarget(e);
    if (!el) return;
    e.preventDefault();                    // Mellemrum må ikke scrolle siden; selve betjeningen sker ved keyup
    if (!e.repeat) keyDownOn = el;
  }
  function onCanvasKeyUp(e: KeyboardEvent): Promise<void> | void {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const el = kbdTarget(e);
    const started = keyDownOn;
    keyDownOn = null;
    if (!el || el !== started || view?.disabled) return;   // tasten blev trykket ned et andet sted (fx i en dialog, der lukkede)
    e.preventDefault();
    return activate(el);
  }

  /** Betjen et tegningselement — fra klik (`e` = musen; venstre/højre-betjening bruger musens position) eller fra tastaturet (uden `e`). */
  async function activate(target: Element, e?: MouseEvent): Promise<void> {
    if (view?.disabled) return;
    // Genvej (data-hv-nav): åbn Alarmer, Trends eller Energi
    const nav = navTarget(target);
    if (nav) {
      // Driftpanelet må åbne Alarmer og Trends (v0.105.0); Energi hører ikke til driftbilledet
      if (panel && nav === 'energy') showToast('error', `${NAV_TARGETS[nav]} kan ikke åbnes på driftpanelet`);
      else location.hash = `#${nav}`;
      return;
    }
    // Trendgraf: vis den i stor udgave (v1.15.0) — også for operatører og viewere, det er kun visning
    const chartEl = chartTarget(target);
    if (chartEl) {
      const s = symbolsOf()[chartEl];
      if (s?.chart) bigChart = { cfg: s.chart, title: s.chart.title || symName(chartEl) };
      return;
    }
    const element = symbolTarget(target);
    if (element) {
      await clickSymbol(element, e);
      return;
    }
    const b = clickTarget(target);
    if (!b || !view) return;
    if (b.anim === 'click:goto') {
      if (drawings.some((d) => d.id === b.params.drawing)) await gotoDrawing(b.params.drawing);
      else showToast('error', `Tegningen "${b.params.drawing}" findes ikke længere`);
      return;
    }
    if (!canOperate) {
      showToast('error', 'Betjening kræver rollen operatør');
      return;
    }
    if (b.anim === 'click:write') {
      const v = lv(b.tag)?.value;
      dialog = { binding: b, step: 'input', input: typeof v === 'number' ? String(v) : '', value: null, error: '', busy: false };
    } else if (b.anim === 'click:select') {
      dialog = { binding: b, step: 'input', input: '', value: null, error: '', busy: false };
    } else if (b.params.confirm) {
      dialog = { binding: b, step: 'confirm', input: '', value: null, error: '', busy: false };
    } else {
      await withSending(b.element, b.params.title || view.tags[b.tag]?.description || b.tag, () => execute(b, null));
    }
  }

  /** Omskifter: en position er valgt — bekræft eller skriv straks. */
  async function choosePosition(value: number): Promise<void> {
    if (!dialog) return;
    dialog.value = value;
    dialog.error = '';
    if (dialog.binding.params.confirm) {
      dialog.step = 'confirm';
      return;
    }
    await submitDialog();
  }

  async function submitDialog(): Promise<void> {
    if (!dialog || !view || dialog.busy) return;   // en kommando afventer allerede svar
    if (dBlock) return;                            // spærret (tabt forbindelse / værdi uden frisk kvalitet) — årsagen vises i dialogen
    const b = dialog.binding;
    if (b.anim === 'click:select' && dialog.value === null) return; // vælg en position først
    if (b.anim === 'click:write' && dialog.step === 'input') {
      try {
        dialog.value = parseSetpoint(dialog.input, view.tags[b.tag]);
      } catch (e) {
        dialog.error = (e as Error).message;
        return;
      }
      if (view.tags[b.tag]?.confirm_write) {
        dialog.step = 'confirm';
        dialog.error = '';
        return;
      }
    }
    dialog.busy = true;
    const ok = await execute(b, dialog.value);
    if (ok) dialog = null;
    else if (dialog) dialog.busy = false;
  }

  /** Udfør handlingen. Ved fejl vises serverens/PLC'ens egen fejltekst. */
  async function execute(b: Binding, value: number | null): Promise<boolean> {
    const tag = encodeURIComponent(b.tag);
    const meta = view?.tags[b.tag];
    const name = b.params.title || meta?.description || b.tag;
    try {
      const block = remoteBlock(plcs, view?.tags ?? {}, [b.tag]) || bindingBlock(b.anim, connected, lv(b.tag));   // (NY-12: lokal/fjern-spærring først) også ved direkte klik (uden dialog): intet sendes mod en forældet visning
      if (block) throw new Error(block);
      if (b.anim === 'click:write' || b.anim === 'click:select') {
        const r = await post<{ written: number; matches: boolean; warning: string }>(`/api/tags/${tag}/write`, { value });
        const shown = b.anim === 'click:select' ? `"${positionLabel(b.params, r.written) ?? formatValue(r.written, meta)}"` : formatValue(r.written, meta);
        if (r.matches) showToast('ok', `${name} sat til ${shown}`);
        else showToast('warn', r.warning);
      } else if (b.anim === 'click:toggle') {
        // `expected`: det operatøren ser nu. Afviger PLC'ens værdi, når serveren læser den, afvises skiftet (409) — det gør aldrig det modsatte af det viste
        const expected = expectedOf(lv(b.tag));
        if (expected === null) throw new Error('Betjening er spærret: den viste værdi er ukendt.');
        const r = await post<{ written: unknown; matches: boolean; warning: string }>(`/api/tags/${tag}/toggle`, { expected });
        if (r.matches) showToast('ok', `${name}: ${formatValue(r.written, meta)}`);
        else showToast('warn', r.warning);
      } else if (b.anim === 'click:pulse') {
        await post(`/api/tags/${tag}/pulse`, { ms: b.params.ms ?? 500 });
        showToast('ok', `Puls sendt til ${name}`);
      }
      return true;
    } catch (e) {
      if (dialog) dialog.error = (e as Error).message;
      else showToast('error', (e as Error).message);
      return false;
    }
  }

  // ---- spærre mod dobbeltklik (F-03): mens en kommando på et symbol/element afventer svar, ignoreres yderligere klik på det.
  // "Sender …" ses som dæmpet symbol (kun opacity — intet flytter sig) og en besked i den faste plads; frigives når svaret er kommet.
  const sendGuard = createSendGuard();
  function markSending(element: string, on: boolean): void {
    svgRoot?.querySelector(`#${CSS.escape(element)}`)?.classList.toggle('hv-sending', on);
  }
  /** Kør `run` med spærren på `element`. → undefined hvis en tidligere kommando på elementet stadig afventer (klikket ignoreres). */
  async function withSending<T>(element: string, label: string, run: () => Promise<T>): Promise<T | undefined> {
    const token = sendGuard.begin(element);
    if (token === null) return undefined;
    const sending = `${label}: sender …`;
    markSending(element, true);
    showToast('ok', sending);
    try {
      return await run();
    } finally {
      sendGuard.end(element, token);
      markSending(element, false);
      if (toast?.text === sending) toast = null;   // resultatet har erstattet beskeden; ellers fjernes "sender …"
    }
  }

  // ---- symbolstandarden: betjening (serveren afgør — fejlbeskeder vises uændret)
  const symUrl = (element: string, what: string) =>
    `/api/drawings/${encodeURIComponent(view?.id ?? '')}/symbols/${encodeURIComponent(element)}/${what}`;

  // Venstre/højre-betjening: den position der sidst blev bestilt, til PLC'en har svaret (så hurtige tryk tæller videre fra den)
  let lastStep: LastStep | null = null;

  async function stepSymbol(element: string, s: SymbolView, e: MouseEvent): Promise<void> {
    if (sendGuard.busy(element)) return;   // forrige skift afventer svar; hurtige tryk tæller videre fra lastStep, når det er kommet
    const node = svgRoot?.querySelector(`#${CSS.escape(element)}`);
    const rect = node?.getBoundingClientRect();
    const shown = shownPos(element);
    // Hurtige tryk tæller kun videre fra den bestilte position, hvis visningen stadig står på udgangspositionen (PLC'en har ikke svaret
    // endnu). Står den på en tredje position, har PLC'en selv flyttet sig — så regnes der fra det viste (BET-2).
    const recent = recentStep(lastStep, element, shown, Date.now());
    const r = rect ? stepTarget(s, recent ?? shown, clickSide(e.clientX, rect)) : ({ kind: 'dialog' } as const);
    if (r.kind === 'limit') {
      showToast('warn', `${symName(element)} står allerede i ${r.end === 'first' ? 'første' : 'sidste'} position`);
      return;
    }
    if (r.kind === 'dialog') {
      symDialog = { element, name: symName(element), sym: s, pick: null, pin: '', entry: '', writes: null, error: '', busy: false };
      return;
    }
    if (pickAction(s, shown, r.to) === 'operate') {
      const blocked = symRemoteBlock(s) || connectionBlock(connected);
      if (blocked) {
        showToast('error', blocked);
        return;
      }
      lastStep = { element, from: shown, to: r.to, ts: Date.now() };
      // expected = den position, trykket regner fra (den sidst bestilte ved hurtige tryk, ellers den viste) — serveren afviser, hvis den er ændret
      const sent = await withSending(element, symName(element), () => doOperate(element, r.to, '', recent ?? shown));
      if (sent !== true) lastStep = null;
    } else {
      lastStep = { element, from: shown, to: r.to, ts: Date.now() };
      // bekræftelse eller kode kræves: dialogen åbnes med den valgte position (som ved to positioner)
      symDialog = { element, name: symName(element), sym: s, pick: r.to, pin: '', entry: '', writes: null, error: '', busy: false };
      await loadPlan(r.to);
    }
  }

  async function clickSymbol(element: string, e?: MouseEvent): Promise<void> {
    const s = symbolsOf()[element];
    if (!s) return;
    if (!canOperate) {
      showToast('error', 'Betjening kræver rollen operatør');
      return;
    }
    if (!isOperable(s)) return;   // kun visning (passiv): intet klik betjener — også selv om en ældre opsætning mangler server-normaliseringen
    // NY-7: faceplate — altid for et symbol med driftsart (så den ses, og skiftet ikke sker blindt), og med Shift+klik for alle betjenbare symboler
    if (s.mode || e?.shiftKey) {
      const v = s.tag ? lv(s.tag)?.value : undefined;
      symDialog = { element, name: symName(element), sym: s, pick: null, pin: '', entry: typeof v === 'number' ? String(v) : '',
        writes: null, error: '', busy: false, modePick: null };
      return;
    }
    if (e && s.op === 'positions' && s.click === 'step') {
      await stepSymbol(element, s, e);
      return;
    }
    const action = clickAction(s, shownPos(element));
    if (action.kind === 'pulse' || action.kind === 'operate') {
      const blocked = symRemoteBlock(s) || connectionBlock(connected);
      if (blocked) {
        showToast('error', blocked);
        return;
      }
      if (action.kind === 'pulse') await withSending(element, symName(element), () => doPulse(element));
      else await withSending(element, symName(element), () => doOperate(element, action.to, '', shownPos(element)));
    } else if (action.kind === 'dialog') {
      const v = s.tag ? lv(s.tag)?.value : undefined;
      symDialog = { element, name: symName(element), sym: s, pick: action.pick, pin: '', entry: typeof v === 'number' ? String(v) : '',
        writes: null, error: '', busy: false };
      if (action.pick !== null) await loadPlan(action.pick);
    }
  }

  async function loadPlan(position: number): Promise<void> {
    if (!symDialog) return;
    try {
      const r = await get<{ writes: SymDialog['writes'] }>(symUrl(symDialog.element, `plan/${position}`));
      if (symDialog && symDialog.pick === position) symDialog.writes = r.writes;
    } catch (e) {
      if (symDialog) symDialog.error = (e as Error).message;
    }
  }

  async function pickPosition(j: number): Promise<void> {
    if (!symDialog) return;
    if (symModeBlock) return;          // NY-7: i auto er positionerne grå — serveren afviser alligevel (409)
    symDialog.error = '';
    symDialog.modePick = null;
    if (pickAction(symDialog.sym, shownPos(symDialog.element), j) === 'operate') {
      await submitSymbol(j);
      return;
    }
    symDialog.pick = j;
    symDialog.pin = '';
    symDialog.writes = null;
    await loadPlan(j);
  }

  /** NY-7: vælg driftsart at skifte til; selve skiftet bekræftes nederst (fokus på Annullér, som ved andre bekræftelser). */
  async function pickMode(to: 'auto' | 'manual'): Promise<void> {
    if (!symDialog || symDialog.busy) return;
    symDialog.error = '';
    symDialog.pick = null;
    symDialog.pin = '';
    symDialog.writes = null;
    symDialog.modePick = to;
    await tick();
    // Koden først, hvis skiftet kræver den (den viste position er låst); ellers Annullér — et enkelt Enter skriver aldrig til PLC'en
    (document.querySelector<HTMLElement>('.faceplate input[data-pin]') ?? document.querySelector<HTMLElement>('.faceplate [data-autofocus]'))?.focus();
  }

  /** NY-7: skift driftsart. Dialogen bliver åben, så operatøren kan fortsætte med at betjene udstyret i den nye driftsart. */
  async function submitMode(): Promise<void> {
    const d = symDialog;
    if (!d || !d.modePick || d.busy || symBlock) return;
    const to = d.modePick;
    d.busy = true;
    d.error = '';
    try {
      // `expected`: den driftsart operatøren ser — afviger den aflæste, afvises skiftet (409) uden at skrive. Ukendt: ingen kontrol
      const body: { mode: 'auto' | 'manual'; pin?: string; expected?: 'auto' | 'manual' } = { mode: to };
      if ((needsPinMode(d.sym, shownPos(d.element)) || d.pinForced) && d.pin.trim()) body.pin = d.pin.trim();
      if (symMode === 'auto' || symMode === 'manual') body.expected = symMode;
      const r = await post<{ matches: boolean; warning: string }>(symUrl(d.element, 'mode'), body);
      if (r.matches) showToast('ok', `${d.name}: driftsart ${to === 'auto' ? 'auto' : 'manuel'}`);
      else showToast('warn', r.warning);
      if (symDialog === d) { d.modePick = null; d.pin = ''; d.pinForced = false; }
    } catch (e) {
      d.error = (e as Error).message;
      // Serveren bad om koden (403) eller har spærret den (429), selv om visningen ikke troede, den skulle bruges: vis feltet, så operatøren ikke sidder fast
      if (e instanceof ApiError && (e.status === 403 || e.status === 429) && /kode/i.test(e.message)) d.pinForced = true;
    } finally {
      d.busy = false;
    }
  }

  /** `expected`: den position operatøren regner fra (null = ukendt, sendes ikke). Serveren afviser med 409, hvis den er ændret. */
  async function doOperate(element: string, position: number, pin: string, expected: number | null = null): Promise<boolean> {
    const s = symbolsOf()[element];
    try {
      const body: { position: number; pin?: string; expected?: number } = { position };
      if (pin) body.pin = pin;
      if (expected !== null) body.expected = expected;
      const r = await post<{ label: string; writes: unknown[] }>(symUrl(element, 'operate'), body);
      showToast('ok', `${symName(element)}: ${r.label} valgt${r.writes.length ? '' : ' (intet at skrive)'}`);
      return true;
    } catch (e) {
      if (symDialog) symDialog.error = (e as Error).message;
      else showToast('error', `${symName(element)} → ${s?.labels[position] ?? ''}: ${(e as Error).message}`);
      return false;
    }
  }

  async function doPulse(element: string): Promise<boolean> {
    try {
      await post(symUrl(element, 'pulse'), {});
      flashPressed(container, element);        // v6.13.3: knappen lyser 1 s, så man ser, at den blev aktiveret
      showToast('ok', `Puls sendt: ${symName(element)}`);
      return true;
    } catch (e) {
      if (symDialog) symDialog.error = (e as Error).message;
      else showToast('error', `${symName(element)}: ${(e as Error).message}`);
      return false;
    }
  }

  async function submitSymbol(position: number | null = null): Promise<void> {
    if (!symDialog || !view || symDialog.busy) return;   // en kommando afventer allerede svar (Enter to gange, dobbeltklik)
    if (symBlock) return;                                // spærret — årsagen vises i dialogen
    if (symModeBlock) return;                            // NY-7: positioner kun i manuel (kun positioner har en symModeBlock)
    const d = symDialog;
    d.busy = true;
    d.error = '';
    let ok = false;
    if (d.sym.op === 'pulse') ok = await doPulse(d.element);
    else if (d.sym.op === 'entry') {
      try {
        const value = parseSetpoint(d.entry, d.sym.tag ? view.tags[d.sym.tag] : undefined);
        const r = await post<{ written: number; matches: boolean; warning: string }>(symUrl(d.element, 'entry'), { value });
        if (r.matches) showToast('ok', `${d.name} sat til ${formatValue(r.written, d.sym.tag ? view.tags[d.sym.tag] : undefined)}`);
        else showToast('warn', r.warning);
        ok = true;
      } catch (e) {
        d.error = (e as Error).message;
      }
    } else {
      const to = position ?? d.pick;
      if (to !== null) ok = await doOperate(d.element, to, d.pin.trim(), shownPos(d.element));
    }
    if (ok) symDialog = null;
    else if (symDialog) symDialog.busy = false;
  }

  async function acceptPlc(): Promise<void> {
    if (!symDialog) return;
    try {
      const r = await post<{ label: string }>(symUrl(symDialog.element, 'accept'), {});
      showToast('ok', `${symDialog.name}: PLC'ens position "${r.label}" accepteret`);
      symDialog = null;
    } catch (e) {
      if (symDialog) symDialog.error = (e as Error).message;
    }
  }

  function onKey(e: KeyboardEvent): void {
    if (e.key === 'Escape' && hover) hideHover();
    if (modalAbove(document.querySelector('.dialog[aria-modal="true"]'))) return;   // et spørgsmål eller login-overlay ligger oven på: Escape/Enter er ikke vores
    if (symDialog && !symDialog.busy) {
      if (e.key === 'Escape') symDialog = null;
      return;
    }
    if (!dialog || dialog.busy) return;
    if (e.key === 'Escape') dialog = null;
    // Enter sender kun fra dialogens inputfelt. På en knap gør knappen selv det, den siger (Annullér annullerer) — F-02
    else if (enterSubmits(e)) void submitDialog();
  }

  let destroyed = false;
  let refreshTimer: ReturnType<typeof setInterval> | undefined;
  function noShiftSelect(e: MouseEvent): void {
    if (e.shiftKey) e.preventDefault();   // forhindrer kun browserens tekstmarkering; klikket (og dermed faceplaten) kommer stadig
  }

  onMount(async () => {
    stopLayout = onLayoutChange(fit, container);
    container.addEventListener('wheel', onWheel, { passive: false }); // passive:false — ellers kan siden ikke forhindres i at scrolle
    container.addEventListener('pointerover', onHoverOver);
    container.addEventListener('pointerleave', hideHover);
    container.addEventListener('pointerdown', hideHover);
    container.addEventListener('mousedown', noShiftSelect);   // Shift+klik åbner faceplate — må ikke markere sidens tekst
    container.addEventListener('focusin', onHoverFocus);
    container.addEventListener('focusout', hideHover);
    window.addEventListener('scroll', hideHover, true);
    window.addEventListener('resize', hideHover);
    try {
      drawings = await get<DrawingRow[]>('/api/drawings');
    } catch (e) {
      error = (e as Error).message;
      return;
    }
    if (destroyed) return;
    // Først nu (listen er hentet): ellers ville et hashchange under opstarten give en falsk "findes ikke"-besked
    window.addEventListener('hashchange', onHash);
    let last: string | null = null;
    try {
      last = lastDrawing() ?? sessionStorage.getItem('overview.last');   // v6.8.7: den sidst åbnede tegning på tværs af siderne
    } catch {
      // Ingen adgang til sessionStorage — start-tegningen bruges
    }
    selected = pickDrawing(drawings, route.split('/')[1], last);
    refreshTimer = setInterval(() => void checkPublished(), REFRESH_MS);
    document.addEventListener('visibilitychange', checkPublished);
    await load(selected);
  });

  onDestroy(() => {
    destroyed = true;
    stopCharts();
    stopLayout?.();
    container?.removeEventListener('wheel', onWheel);
    container?.removeEventListener('pointerover', onHoverOver);
    container?.removeEventListener('pointerleave', hideHover);
    container?.removeEventListener('pointerdown', hideHover);
    container?.removeEventListener('mousedown', noShiftSelect);
    container?.removeEventListener('focusin', onHoverFocus);
    container?.removeEventListener('focusout', hideHover);
    window.removeEventListener('scroll', hideHover, true);
    window.removeEventListener('resize', hideHover);
    hideHover();
    window.removeEventListener('hashchange', onHash);
    document.removeEventListener('visibilitychange', checkPublished);
    clearInterval(refreshTimer);
    live.close();
    clearTimeout(toastTimer);
  });

  const problems = $derived(splitProblems(plcs, acked));
  const plcSummary = $derived(plcChip(plcs, connected, null, true));
  // Alle beskeder samles ét sted og vises i MessageSlot (fast plads i værktøjslinjen) — aldrig som bannere, der skubber tegningen
  const messages = $derived.by((): Msg[] => {
    const out: Msg[] = [];
    if (toast) {
      out.push({ id: 'toast', kind: toast.kind === 'error' ? 'error' : toast.kind === 'warn' ? 'warn' : 'ok', text: toast.text,
        action: toast.kind !== 'ok' ? { label: 'OK', run: () => (toast = null) } : undefined });
    }
    if (error) out.push({ id: 'error', kind: 'error', text: error, action: { label: 'OK', run: () => (error = '') } });
    for (const [key, p] of problems.open) {
      out.push({ id: `plc:${key}`, kind: 'error', text: `PLC ${p.name || key}: ${p.message || 'ingen forbindelse — kontakt en tekniker'}`,   // (fejlteksten sendes kun til tekniker/admin, SIK-7)
        action: { label: 'Kvittér', run: () => ackPlc(key), title: "Skjul fejlen her, til PLC'en har været i orden igen (gælder kun denne browser)" } });
    }
    // NY-12: fjernbetjening spærret (manuelt eller lokal betjening): neutral besked — betjeningen er grå med den samme forklaring
    for (const key of lockedPlcs(plcs)) out.push({ id: `remote:${key}`, kind: 'info', text: `PLC ${plcs[key]?.name || key}: ${plcs[key]?.remote?.text ?? ''}` });
    if (liveError && connected) out.push({ id: 'live-error', kind: 'warn', text: `Live-værdier: ${liveError}` });
    if (!connected) out.push({ id: 'offline', kind: 'warn', text: `Forbindelsen til SCADA-serveren er afbrudt — værdierne er ikke opdaterede${staleSince ? ` (data fra ${staleTime(staleSince)})` : ''}. Forsøger igen …` });
    if (view?.disabled) {
      out.push({ id: 'disabled', kind: 'warn', text: 'Tegningen er deaktiveret — den er offline: ingen live-værdier og ingen betjening. En tekniker kan aktivere den igen under Tegninger.' });
    }
    if (view && view.orphaned_bindings.length) {
      const o = view.orphaned_bindings;
      const list = o.length > 4 ? `${o.slice(0, 4).join(', ')} og ${o.length - 4} flere` : o.join(', ');
      const fixable = !!(canEdit && selected);
      out.push({ id: 'orphans', kind: 'warn',
        text: `Bindinger til elementer der ikke findes i denne version: ${list} — elementerne er slettet i Tegn eller har fået et nyt id, så bindingerne virker ikke.${fixable ? '' : ' Bed en tekniker om at rette det under Bindinger.'}`,
        link: fixable ? { href: `#editor/${selected}`, label: 'Ret under Bindinger → Forsvundne elementer' } : undefined });
    }
    if (problems.acked.length) {
      out.push({ id: 'acked', kind: 'info', text: `Kvitterede PLC-fejl: ${problems.acked.map(([k, p]) => p.name || k).join(', ')}`,
        action: { label: 'Vis igen', run: unackAll } });
    }
    return out;
  });
  // Gråtonen gælder, når der HAR været data (ellers er værdierne allerede 'unknown' og gråtonede pr. element)
  const stale = $derived(!connected && staleSince !== null && !!view && !view.disabled);
  const staleTime = (ms: number | null): string => (ms ? new Date(ms).toLocaleTimeString('da-DK') : '');
  const dMeta = $derived(dialog && view ? view.tags[dialog.binding.tag] : undefined);
  const dName = $derived(dialog ? dialog.binding.params.title || dMeta?.description || dialog.binding.tag : '');
  const dLive = $derived(dialog ? lv(dialog.binding.tag) : undefined);
  // Betjening spærres i dialogen ved tabt forbindelse eller en værdi uden frisk kvalitet (F-01); knapperne deaktiveres, og årsagen vises
  const dBlock = $derived(dialog ? (remoteBlock(plcs, view?.tags ?? {}, [dialog.binding.tag]) || bindingBlock(dialog.binding.anim, connected, dLive)) : '');
  // NY-12: lokal/fjern-spærring — de tags et symbol skriver til (signaler, setpunkt, driftsart); spærret PLC → grå betjening med forklaring
  function symRemoteBlock(sym: SymbolView): string {
    return remoteBlock(plcs, view?.tags ?? {}, [sym.tag, sym.mode?.tag, ...(sym.signal_tags ?? []).map((t) => t.tag)]);
  }
  const symBlock = $derived.by(() => {
    if (!symDialog) return '';
    const locked = symRemoteBlock(symDialog.sym);
    if (locked) return locked;
    const tag = symDialog.sym.op === 'entry' ? symDialog.sym.tag : undefined;
    return tag ? operateBlock(connected, lv(tag)) : connectionBlock(connected);
  });
  // NY-7: driftsart (manuel/auto) og faceplatens indhold. I auto er positionsknapperne grå med forklaring; skift af driftsart selv er aldrig spærret af den.
  const symMode = $derived(symDialog ? modeOf(symDialog.sym, lv(symDialog.sym.mode?.tag ?? '')) : null);
  const symModeBlock = $derived(symDialog ? modeBlock(symDialog.sym, symMode) : '');
  const faceContent = $derived.by((): HoverContent | null => {
    if (!symDialog || !view) return null;
    void liveRev;   // værdier og alarmer i faceplaten følger live-opdateringerne
    const el = symDialog.element;
    return buildHoverInfo({
      element: el, name: symDialog.name, description: view.symbols[el] ?? '',
      members: Array.from(svgRoot?.querySelector(`#${CSS.escape(el)}`)?.querySelectorAll('[id]') ?? [], (e) => e.id),
      bindings: view.bindings, tags: view.tags, values, alarms: activeAlarms, plcs, symbol: symDialog.sym,
      canOperate, connected, drawingDisabled: !!view.disabled, now: Date.now(),
    });
  });
  const faceTrend = $derived(symDialog && view ? sparkTags(symDialog.sym).filter((t) => t in view!.tags) : []);
</script>

<svelte:window onkeydown={onKey} />

<div class="panel-main" class:is-panel={panel}>
{#if panel}
  <nav class="float-bar" aria-label="Driftpanel">
    <button class="logout" onclick={() => onlogout?.()}>Log ud</button>
    {#if drawings.length > 1 && !kiosk}
      {#each drawings as d}
        <button class="drawing" class:active={selected === d.id} onclick={() => load(d.id)}>{d.name}</button>
      {/each}
    {/if}
    {#if !connected}<span class="badge error" title="Forbindelsen til SCADA-serveren er afbrudt">Ingen forbindelse</span>{/if}
  </nav>
  <!-- AGPL-3.0 §13: link til kildekoden skal altid være synligt -->
  <a class="src-float" href={sourceUrl || 'https://github.com/Jangreenlarsen/HypervisionPLC-SCADA'} target="_blank" rel="noopener">AGPL · kildekode</a>
{/if}
{#if !panel}
<div class="toolbar row">
  <select bind:value={selected} onchange={() => load(selected)} aria-label="Vælg tegning">
    {#each ordered as { item: d, indent } (d.id)}<option value={d.id}>{indentedName(d.name, indent)}{d.disabled ? ' (deaktiveret)' : ''}</option>{/each}
  </select>
  {#if canEdit && selected}<a href={'#editor/' + selected}>Redigér bindinger</a>{/if}
  {#if canEdit && selected}<a href={'#simulator/' + selected} title="Prøv tegningens tilstande med indskudte værdier — intet skrives til PLC'en">Simulér</a>{/if}
  {#if view}
    <span class="zoom row" role="group" aria-label="Zoom">
      <button class="small" onclick={() => zoomBy(1 / 1.5)} disabled={zoom <= 1.0001} title="Zoom ud">−</button>
      <span class="small muted" title="Zoom: musehjul, knib eller knapperne; træk for at flytte rundt">{Math.round(zoom * 100)} %</span>
      <button class="small" onclick={() => zoomBy(1.5)} disabled={zoom >= 19.99} title="Zoom ind">+</button>
      <button class="small" onclick={resetView} disabled={zoom <= 1.0001} title="Vis hele tegningen">Tilpas</button>
    </span>
  {/if}
  <button class="small hover-toggle" aria-pressed={hoverOn} onclick={toggleHover}
    title="Hover-info: hold musen over et symbol i et øjeblik for at se tag, værdi, alarmer og om det kan betjenes. Gælder kun dig i denne browser; touch viser den ikke.">Hover-info: {hoverOn ? 'til' : 'fra'}</button>
  <span class="badge conn {connected ? 'connected' : 'error'}">{connected ? 'Live' : 'Ingen forbindelse'}</span>
  <!-- Fast plads til PLC-badges (F-22): rækken har sin højde, før PLC-status er kommet — tegningen flytter sig ikke, når badgene dukker op -->
  <!-- Smal skærm og mange PLC'er: ét samlet mærke (antal i orden af alle, værste tilstand) i stedet for badges, der skjules uden varsel -->
  <span class="plcs" class:many={Object.keys(plcs).length > 3}>
    {#each Object.entries(plcs) as [key, p]}
      <span class="badge plcs-full {p.state}" title={p.message || p.state}>{p.name || key}: {p.state}{p.sse === 'connected' ? ' · SSE' : ''}</span>
    {/each}
    {#if Object.keys(plcs).length}<span class="badge plcs-sum {plcSummary.level === 'pending' ? 'connecting' : plcSummary.level}" title={plcSummary.title}>{plcSummary.label}</span>{/if}
  </span>
  <MessageSlot {messages} />
</div>
{#if hasHierarchy}
  <!-- Hierarki (ISA-101): to rækker med fast min-height — vises for ALLE tegninger så snart et hierarki findes, så intet flytter sig ved navigation -->
  <div class="hier">
    <nav class="crumbs" aria-label="Brødkrumme">
      {#each crumbs as c, i (c.id)}
        {#if i > 0}<span class="sep" aria-hidden="true">›</span>{/if}
        {#if i === crumbs.length - 1}
          <span class="here" aria-current="page" title={c.name}>{c.name}</span>
        {:else}
          <a class="up" href={'#overview/' + c.id} title={c.name}>{c.name}</a>
        {/if}
      {/each}
    </nav>
    <div class="kids" role="group" aria-label="Undertegninger">
      {#if kids.length}
        <span class="small muted">Undertegninger:</span>
        {#each kids as k (k.id)}
          <a class="btn" class:off={k.disabled} href={'#overview/' + k.id} title={k.disabled ? 'Deaktiveret (offline)' : k.name}>{k.name}</a>
        {/each}
      {/if}
    </div>
  </div>
{/if}
{:else}
  <div class="panel-msg"><MessageSlot {messages} /></div>
{/if}

{#if !drawings.length && !error}
  <div class="panel">Ingen tegninger endnu. <a href="#drawings">Upload en SVG-tegning</a> for at komme i gang.</div>
{/if}

<div class="canvas-wrap">
<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="canvas" class:zoomed={zoom > 1.0001} class:off={view?.disabled} class:stale={stale} bind:this={container} onclick={onCanvasClick} onkeydown={onCanvasKeyDown} onkeyup={onCanvasKeyUp}
  onpointerdown={onPointerDown} onpointermove={onPointerMove} onpointerup={onPointerUp} onpointercancel={onPointerUp}
  onpointerleave={onPointerUp}></div>
{#if stale}
  <!-- UI-1 (ISA-101): forældede data må ikke ligne live-data — gråtone og tidspunkt over tegningen (flytter intet) -->
  <div class="stale-note" role="alert">Ingen forbindelse til SCADA-serveren — data forældet siden <strong>{staleTime(staleSince)}</strong>. Forsøger igen …</div>
{/if}
</div>
{#if panel && zoom > 1.0001}
  <button class="fit-btn" onclick={resetView} title="Vis hele tegningen">Tilpas</button>
{/if}
</div>

{#if hoverContent && hover}
  <HoverInfo content={hoverContent} anchor={hover.anchor} />
{/if}

{#if bigChart && view}
  <ChartBig cfg={bigChart.cfg} meta={view.tags} title={bigChart.title} onclose={() => (bigChart = null)} />
{/if}

{#if symDialog}
  {@const d = symDialog}
  {@const shown = shownPos(d.element)}
  {@const st = symState(d.element)}
  {@const remote = lv(d.sym.pseudo?.remote ?? '')?.value}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="backdrop fp-back" onclick={() => !d.busy && (symDialog = null)}>
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="panel dialog faceplate" role="dialog" aria-modal="true" use:trapFocus aria-label={d.name} tabindex="-1" onclick={(e) => e.stopPropagation()}>
      <h2>{d.name}</h2>
      {#if d.sym.op === 'positions'}
        <p class="muted small">
          Nu: <strong>{shown !== null ? d.sym.labels[shown] : 'ingen position'}</strong>
          {#if st}<span class="state-chip {st}">{STATE_TXT[st]}</span>{/if}
          {#if d.sym.display === 'local'}<span class="small muted"> · lokal visning</span>{/if}
        </p>
        {#if st === 'mismatch' && typeof remote === 'number'}
          <div class="notice">PLC'en viser <strong>{d.sym.labels[remote]}</strong>.
            <button class="small" onclick={acceptPlc} disabled={d.busy}>Acceptér {d.sym.labels[remote]}</button></div>
        {/if}
      {:else if d.sym.op === 'entry'}
        <p class="muted small">Nu: <strong>{formatValue(lv(d.sym.tag ?? '')?.value, view?.tags[d.sym.tag ?? ''])}</strong></p>
      {/if}
      {#if faceContent}
        <Faceplate content={faceContent} sym={d.sym} mode={symMode} {canOperate} {connected} modePick={d.modePick ?? null} busy={d.busy}
          trendTags={faceTrend} meta={view?.tags ?? {}} onpickmode={pickMode} />
      {/if}
      {#if d.sym.op === 'positions'}
        <div class="positions" role="group" aria-label="Vælg position">
          {#each d.sym.labels as label, j}
            <button class:primary={d.pick === j} aria-pressed={d.pick === j} class:current={shown === j}
              onclick={() => pickPosition(j)} disabled={d.busy || !!symBlock || !!symModeBlock}>
              {#if lockedPosition(d.sym, j)}<span aria-label="låst">🔒 </span>{/if}{label}
            </button>
          {/each}
        </div>
        {#if d.sym.mode}<p class="small mode-why" role="note">{symModeBlock}</p>{/if}
        {#if d.pick !== null}
          {#if needsPin(d.sym, shown, d.pick)}
            <label class="field">Kode (4 cifre)
              <!-- svelte-ignore a11y_autofocus -->
              <input bind:value={d.pin} inputmode="numeric" maxlength="4" autocomplete="off" autofocus
                onkeydown={(e) => e.key === 'Enter' && submitSymbol()} />
            </label>
          {/if}
          {#if d.writes}
            <p class="small muted">{d.writes.length ? 'Skrives:' : 'Intet at skrive — PLC\'en står allerede sådan.'}
              {d.writes.map((w) => `${w.tag} ← ${w.value}${w.pulse ? ' (puls)' : ''}`).join(' · ')}</p>
          {/if}
        {/if}
      {:else if d.sym.op === 'entry'}
        <label class="field">Ny værdi
          <!-- svelte-ignore a11y_autofocus -->
          <input bind:value={d.entry} inputmode="decimal" autofocus onkeydown={(e) => e.key === 'Enter' && submitSymbol()} />
        </label>
        <p class="muted small">Tilladt: {rangeText(view?.tags[d.sym.tag ?? ''])}</p>
      {:else}
        <p>Send en puls på {d.sym.pulse_ms ?? 500} ms?</p>
      {/if}
      {#if d.modePick && (needsPinMode(d.sym, shown) || d.pinForced)}
        <label class="field">Kode (4 cifre) — den viste position er låst, og koden kræves også for at skifte driftsart
          <input data-pin bind:value={d.pin} inputmode="numeric" maxlength="4" autocomplete="off" onkeydown={(e) => e.key === 'Enter' && submitMode()} />
        </label>
      {/if}
      {#if symBlock}<div class="error" role="alert">{symBlock}</div>{/if}
      {#if d.error}<div class="error" role="alert">{d.error}</div>{/if}
      <!-- Fast plads (regel 9): bekræftelsesknappen fylder resten af rækken og er grå uden valg; Annullér står altid på samme sted -->
      <div class="row fp-actions">
        {#if d.modePick}
          <button class="primary act" onclick={submitMode} disabled={d.busy || !!symBlock}>{switchLabel(d.modePick)}</button>
        {:else if d.sym.op === 'positions'}
          <button class="primary act" onclick={() => submitSymbol()} disabled={d.pick === null || d.busy || !!symBlock || !!symModeBlock}>{d.pick !== null ? operateLabel(d.sym, shown, d.pick) : d.sym.mode ? 'Vælg position eller driftsart' : 'Vælg position'}</button>
        {:else}
          <button class="primary act" onclick={() => submitSymbol()} disabled={d.busy || !!symBlock}>{d.sym.op === 'entry' ? 'OK' : 'Send puls'}</button>
        {/if}
        <button class="cancel" data-autofocus onclick={() => (symDialog = null)} disabled={d.busy}>Annullér</button>
      </div>
    </div>
  </div>
{/if}

{#if dialog}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="backdrop" onclick={() => !dialog?.busy && (dialog = null)}>
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="panel dialog" role="dialog" aria-modal="true" use:trapFocus aria-label={dName} tabindex="-1" onclick={(e) => e.stopPropagation()}>
      <h2>{dName}</h2>
      <p class="muted small">
        Nu: <strong>{dialog.binding.anim === 'click:select' ? (positionLabel(dialog.binding.params, dLive?.value) ?? formatValue(dLive?.value, dMeta)) : formatValue(dLive?.value, dMeta)}</strong>
        {#if dLive && dLive.quality !== 'good'}<span class="badge comm_error">{dLive.quality}</span>{/if}
      </p>
      {#if dialog.binding.anim === 'click:write' && dialog.step === 'input'}
        <label class="field">Ny værdi{dMeta?.unit ? ` (${dMeta.unit})` : ''}
          <!-- svelte-ignore a11y_autofocus -->
          <input bind:value={dialog.input} inputmode="decimal" autofocus />
        </label>
        <p class="muted small">Tilladt: {rangeText(dMeta)}</p>
      {:else if dialog.binding.anim === 'click:write'}
        <p>Sæt <strong>{dName}</strong> til <strong>{formatValue(dialog.value, dMeta)}</strong>?</p>
      {:else if dialog.binding.anim === 'click:select' && dialog.step === 'input'}
        <div class="positions" role="group" aria-label="Vælg position">
          {#each positions(dialog.binding.params) as p}
            {@const active = positionLabel(dialog.binding.params, dLive?.value) === p.label}
            <button class:primary={active} aria-pressed={active} onclick={() => choosePosition(p.value)} disabled={dialog.busy || !!dBlock}>{p.label}</button>
          {/each}
        </div>
      {:else if dialog.binding.anim === 'click:select'}
        <p>Sæt <strong>{dName}</strong> til <strong>"{positionLabel(dialog.binding.params, dialog.value)}"</strong>?</p>
      {:else if dialog.binding.anim === 'click:toggle'}
        <p>{toggleQuestion(dialog.binding.tag, dLive, dMeta)}</p>
      {:else}
        <p>Send en puls på {dialog.binding.params.ms ?? 500} ms til <strong>{dName}</strong>?</p>
      {/if}
      {#if dBlock}<div class="error" role="alert">{dBlock}</div>{/if}
      {#if dialog.error}<div class="error" role="alert">{dialog.error}</div>{/if}
      <div class="row">
        {#if !(dialog.binding.anim === 'click:select' && dialog.step === 'input')}
          <button class="primary" onclick={submitDialog} disabled={dialog.busy || !!dBlock}>
            {dialog.binding.anim === 'click:write' && dialog.step === 'input' ? 'OK' : 'Bekræft'}
          </button>
        {/if}
        {#if (dialog.binding.anim === 'click:write' || dialog.binding.anim === 'click:select') && dialog.step === 'confirm'}
          <button onclick={() => dialog && (dialog.step = 'input')} disabled={dialog.busy}>Tilbage</button>
        {/if}
        <button data-autofocus bind:this={dlgCancel} onclick={() => (dialog = null)} disabled={dialog.busy}>Annullér</button>
      </div>
    </div>
  </div>
{/if}

<style>
  .toolbar { margin-bottom: .75rem; }
  /* Hierarki-rækkerne har FAST højde (også på smal skærm), så intet flytter sig ved navigation: brødkrummen er én linje
     (ellipsis), undertegningerne ligger på én linje og kan rulles sidelæns */
  .hier { display: flex; flex-direction: column; gap: .25rem; margin: -.25rem 0 .6rem; }
  .crumbs { display: flex; flex-wrap: nowrap; align-items: center; gap: .35rem; height: 1.9rem; overflow: hidden; font-size: .95rem; }
  .crumbs .sep { flex: none; color: var(--muted); }
  .crumbs .up, .crumbs .here { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .crumbs .up { flex: 0 4 auto; }
  .crumbs .here { flex: 0 1 auto; font-weight: 600; }
  .kids { display: flex; flex-wrap: nowrap; align-items: center; gap: .4rem; height: 2.2rem; overflow-x: auto; overflow-y: hidden; scrollbar-width: thin; }
  .kids > * { flex: none; white-space: nowrap; }
  .kids .btn.off { opacity: .6; }
  /* Driftpanel (ingen værktøjslinje): beskeder øverst til højre OVER tegningen, så den ikke flytter sig */
  .panel-msg { position: absolute; top: 4.2rem; right: .75rem; z-index: 6; max-width: 60%; }
  .link-btn { background: none; border: none; padding: 0; color: var(--accent); text-decoration: underline; cursor: pointer; font: inherit; }
  /* Driftpanel: tegningen fylder hele skærmen; knapperne flyder som overlay øverst til venstre */
  .float-bar {
    position: absolute; left: .75rem; top: .75rem; z-index: 5;
    display: flex; flex-wrap: wrap; align-items: center; gap: .4rem; max-width: calc(100% - 1.5rem);
  }
  .float-bar button { padding: .35rem .6rem; font-size: .85rem; box-shadow: 0 2px 8px rgba(0, 0, 0, .25); }
  .float-bar .logout { font-weight: 600; background: var(--panel); color: var(--text); border-color: var(--line); }
  .float-bar .drawing { background: #4a4a4a; color: #eee; border-color: #5a5a5a; }
  .float-bar .drawing.active { background: var(--accent-bg); border-color: var(--accent); color: #fff; }
  .src-float { position: absolute; left: .75rem; bottom: .5rem; z-index: 5; color: var(--muted); font-size: .7rem; background: var(--panel); padding: .1rem .4rem; border-radius: var(--radius); }   /* egen flade: ligger oven på tegningen, også dæmpet i natvisning */
  /* Smal driftskærm: knapperne øverst (Log ud, alarmklokke, version) må ikke dække tegningen */
  @media (max-width: 700px) { .panel-main.is-panel .canvas { padding-top: 3.8rem; } }
  .panel-main.is-panel { position: relative; }
  .fit-btn { position: absolute; right: 1rem; bottom: 1rem; z-index: 4; box-shadow: 0 2px 8px rgba(0, 0, 0, .25); }
  .positions { display: flex; flex-wrap: wrap; gap: .4rem; margin: .4rem 0 .8rem; }
  .positions button { min-width: 4.5rem; padding: .6rem .9rem; font-size: 1rem; }
  .positions button.current { outline: 2px solid var(--ok); outline-offset: 1px; }
  .state-chip { display: inline-block; margin-left: .4rem; padding: 0 .45rem; border-radius: 999px; border: 1px solid var(--line); font-size: .8rem; }
  .state-chip.confirmed { color: var(--ok); border-color: var(--ok); }
  .state-chip.pending { color: var(--warn); border-color: var(--warn); }
  .state-chip.mismatch { color: var(--alarm); border-color: var(--alarm); }
  .canvas {
    background: var(--canvas-bg);   /* natvisning: kun flade og ramme bliver mørke, selve SVG'en røres ikke */
    border: 1px solid var(--line);
    border-radius: var(--radius);
    padding: .5rem;
    min-height: 200px;
  }
  .canvas { touch-action: none; } /* knib/træk styres af os, ikke browserens side-zoom */
  .canvas.off, .canvas.stale { filter: grayscale(1); opacity: .55; }
  .canvas-wrap { position: relative; }
  .plcs { display: flex; flex: 1 1 14rem; flex-wrap: nowrap; align-items: center; gap: .5rem; min-width: 0; min-height: 1.7rem; overflow-x: auto; scrollbar-width: none; }
  .plcs .badge { flex: none; white-space: nowrap; }
  .plcs-sum { display: none; }
  .plcs.many .plcs-full { display: none; }
  .plcs.many .plcs-sum { display: inline-block; }
  @media (max-width: 640px) { .plcs .plcs-full { display: none; } .plcs .plcs-sum { display: inline-block; } }
  .toolbar .hover-toggle { width: 8.6rem; text-align: center; padding-left: 0; padding-right: 0; }   /* til ↔ fra flytter intet */
  .toolbar .conn { display: inline-block; width: 8.5rem; text-align: center; }   /* Live ↔ Ingen forbindelse flytter intet */
  .stale-note {
    position: absolute; top: .75rem; left: 50%; transform: translateX(-50%); z-index: 5; pointer-events: none;
    max-width: calc(100% - 2rem); padding: .45rem .8rem; text-align: center;
    background: var(--note-bg); border: 2px solid var(--warn); border-radius: var(--radius); color: var(--text); font-weight: 600;
  }
  .canvas.zoomed { cursor: grab; }
  .canvas.zoomed:active { cursor: grabbing; }
  .zoom { gap: .25rem; align-items: center; }
  .zoom button { min-width: 2rem; }
  .canvas :global([data-hv-kbd]:focus-visible) { outline: 3px solid var(--accent); outline-offset: 3px; }
  .canvas :global(svg) {
    display: block;
    width: 100%; /* overskrives af fit() med tegningens præcise størrelse */
    height: auto;
    margin: 0 auto;
  }
  .ok-toast { background: var(--ok-bg); border-color: var(--ok-line); }
  .backdrop {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, .35);
    display: flex;
    align-items: flex-start;
    justify-content: center;
    padding: 12vh 16px 0;
    z-index: 10;
  }
  .dialog { width: 100%; max-width: 380px; box-shadow: 0 8px 30px rgba(0, 0, 0, .25); }
  /* Faceplate (NY-7): samme bredde i alle tilstande; indholdet ruller, betjeningsknapperne ligger fast nederst */
  .backdrop.fp-back { padding-top: 4vh; }
  .dialog.faceplate { max-width: 640px; max-height: 90vh; overflow-y: auto; }
  .faceplate h2 { margin-top: 0; }
  .fp-actions { display: flex; gap: .5rem; align-items: stretch; position: sticky; bottom: -1rem; padding: .5rem 0 .25rem; background: var(--panel); border-top: 1px solid var(--line); }
  .fp-actions .act { flex: 1 1 auto; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .fp-actions .cancel { flex: none; width: 7rem; }
  .mode-why { min-height: 1.4em; margin: 0 0 .5rem; color: var(--muted); }
  .field { display: flex; flex-direction: column; gap: .25rem; font-size: .9rem; color: var(--muted); }
  .field input { font-size: 1.3rem; }
</style>
