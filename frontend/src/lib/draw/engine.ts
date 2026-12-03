// Den nye tegne-editors motor: SVG-Edits lærred (`@svgedit/svgcanvas`) direkte i siden — uden SVG-Edits brugerflade og
// uden iframe. Al vores egen logik (gitter, fang, id'er, symboler, API'et Tegn bruger) er den samme som i den gamle
// editor: svgedit-host/scada-core.js. Her ligger kun det, SVG-Edit-appen ellers gjorde: rulleflade, zoom og tastatur.
import SvgCanvas from '@svgedit/svgcanvas';
import { shortcutsBlocked } from '../modalGuard';
import { scopeSvgStyles, unscopeSvgStyles } from '../svgScope';
// @ts-expect-error — ren JS-modul uden typer (deles med den gamle værtsside)
import { createScada } from '../../../svgedit-host/scada-core.js';

/* eslint-disable @typescript-eslint/no-explicit-any */
export type Canvas = any;

/** Lærredets grundopsætning (som SVG-Edits standard, men med SCADA-venlige startfarver). */
export const CANVAS_CONFIG = {
  canvas_expansion: 3,
  initFill: { color: 'FFFFFF', opacity: 1 },
  initStroke: { color: '000000', opacity: 1, width: 2 },
  text: { stroke_width: 0, font_size: 16, font_family: 'sans-serif' },
  initOpacity: 1,
  imgPath: '/draw',   // drejegrebets musemarkør (rotate.svg fra SVG-Edit, MIT)
  dimensions: [1200, 700] as [number, number],
  baseUnit: 'px',
  gridSnapping: false,
  snappingStep: 10,
  showRulers: false,
  dynamicOutput: false,
  show_outside_canvas: true,
};

/** SIK-10: tegningens egen rod i lærredet — dens <style> scopes hertil, så den ikke rammer SVG-Edits greb og markeringer. */
const DRAWING_SCOPE = '#svgcontent';

/** Formværktøjerne (scada-core setShapeTool, v3.33.0). */
export const SHAPE_TOOLS = ['polygon', 'star', 'regpoly', 'arc'];

export const ZOOM_MIN = 0.05;
export const ZOOM_MAX = 20;
export const clampZoom = (z: number): number => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));

/** Næste zoomtrin op/ned (1, 1.25, 1.5, 2 … og tilsvarende ned) — rundt tal at læse i statuslinjen. */
export function zoomStep(z: number, dir: 1 | -1): number {
  const steps = [0.05, 0.1, 0.25, 0.33, 0.5, 0.67, 0.75, 1, 1.25, 1.5, 2, 3, 4, 6, 8, 12, 16, 20];
  if (dir > 0) return steps.find((s) => s > z + 1e-6) ?? ZOOM_MAX;
  return [...steps].reverse().find((s) => s < z - 1e-6) ?? ZOOM_MIN;
}

export interface Engine {
  canvas: Canvas;
  /** Det samme API som den gamle værtsside lagde på `window.scada` (se ScadaApi i DrawEditor.svelte). */
  api: any;
  setMode(mode: string): void;
  /** Handling fra knap/menu/tast: undo, redo, copy, cut, paste, duplicate, group, ungroup, delete, … */
  perform(act: string): boolean;
  selectionCount(): number;
  zoomTo(z: number, center?: { x: number; y: number }): void;
  zoomFit(): void;
  undo(): void;
  redo(): void;
  canUndo(): boolean;
  canRedo(): boolean;
  destroy(): void;
}

/** Drejevinkel fra musen: 15°-trin, fri med Shift; altid i -180..180 (som lærredet forventer). */
export function rotationAngle(free: number, shift: boolean): number {
  let a = ((free % 360) + 540) % 360 - 180;
  if (!shift) a = Math.round(a / 15) * 15;
  return a === 180 ? -180 : a;
}

/** Shift-tilstanden lærredet skal se ved træk i et hjørne: med "Skalér symmetrisk" er betydningen vendt. */
export const shouldKeepShift = (shift: boolean, keepRatio: boolean): boolean => (keepRatio ? !shift : shift);

/**
 * Alt+klik: det element, der skal vælges, blandt dem der ligger under musen (forrest først). Er det forreste allerede
 * valgt, tages det næste bagved — og efter det bagerste starter den forfra.
 */
export function cycleNext<T>(stack: T[], current: T | null | undefined): T | null {
  if (!stack.length) return null;
  const i = current ? stack.indexOf(current) : -1;
  return stack[(i + 1) % stack.length];
}

/**
 * Et almindeligt klik på et valgt element, der ligger BAG andre (valgt med Alt+klik): elementerne foran skal "klikkes
 * igennem", ellers vælger lærredet det forreste, så snart man tager fat (v4.6.1). `stack`: elementerne under musen,
 * forrest først. → elementerne foran det valgte, eller null (det valgte er forrest, eller ikke under musen).
 */
export function blockersAbove<T>(stack: T[], selected: T | null | undefined): T[] | null {
  if (!selected) return null;
  const i = stack.indexOf(selected);
  return i > 0 ? stack.slice(0, i) : null;
}

/** Tastaturgenvej → handling. Ren funktion (testet), så tasterne er de samme overalt. */
export function shortcutFor(e: { key: string; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean }): string | null {
  const mod = e.ctrlKey || e.metaKey;
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (mod && !e.altKey) {
    if (k === 'z') return e.shiftKey ? 'redo' : 'undo';
    if (k === 'y') return 'redo';
    if (k === 'c') return 'copy';
    if (k === 'x') return 'cut';
    if (k === 'v') return 'paste';
    if (k === 'd') return 'duplicate';
    if (k === 'a') return 'selectAll';
    if (k === 'g') return e.shiftKey ? 'ungroup' : 'group';
    if (k === '0') return 'zoomFit';
    if (k === '+' || k === '=') return 'zoomIn';
    if (k === '-') return 'zoomOut';
    if (k === ']') return 'raise';   // ét trin frem (v3.33.0)
    if (k === '[') return 'lower';
    return null;
  }
  if (e.altKey) return null;
  if (k === 'Delete' || k === 'Backspace') return 'delete';
  if (k === 'Escape') return 'escape';
  if (k.startsWith('Arrow')) return `nudge${k.slice(5)}${e.shiftKey ? '10' : '1'}`;
  const tools: Record<string, string> = { v: 'select', o: 'pipe', l: 'line', r: 'rect', e: 'ellipse', p: 'path', t: 'text', f: 'fhpath',
    y: 'polygon', s: 'star', n: 'regpoly', b: 'arc' };
  return !e.shiftKey && tools[k] ? `tool:${tools[k]}` : null;
}

/**
 * Start motoren i `workarea` (rullefladen). `textInput` er et skjult felt, som lærredet skriver tekst gennem.
 * `onMode` får det aktive værktøj, `onZoom` den aktuelle zoom, `onHistory` når fortryd/gentag kan have skiftet.
 */
export function createEngine(workarea: HTMLElement, textInput: HTMLInputElement, hooks: {
  onMode?: (mode: string) => void; onZoom?: (zoom: number) => void; onHistory?: () => void; onMessage?: (text: string) => void;
} = {}): Engine {
  const host = document.createElement('div');
  host.className = 'svgcanvas';
  workarea.appendChild(host);
  const canvas: Canvas = new SvgCanvas(host, structuredClone(CANVAS_CONFIG) as any);
  canvas.textActions.setInputElem(textInput);
  // Lærredet kopierer det valgte elements stil (fill, stroke, stroke-dasharray …) over i stilen for nye figurer, når
  // musen slippes — også attributter elementet ikke har (null). Så tegnede nye figurer med stroke="null" (usynlig
  // streg) efter et klik på fx baggrunden (BUGS.md v3.33.0). Manglende værdier ændrer derfor ikke den aktuelle stil.
  const setCurProperties = canvas.setCurProperties.bind(canvas);
  canvas.setCurProperties = (key: string, value: unknown) => {
    if (value === null || value === undefined || value === 'null') return;
    setCurProperties(key, value);
  };
  textInput.addEventListener('input', () => canvas.setTextContent(textInput.value));

  /** Rullefladens indhold er lærredet × 3 (som SVG-Edit), tegningen i midten; rulningen bevarer midtpunktet. */
  function updateCanvas(center = false, newCtr?: { x: number; y: number }): void {
    const zoom = canvas.getZoom();
    const wOrig = workarea.clientWidth;
    const hOrig = workarea.clientHeight;
    const oldCtr = { x: workarea.scrollLeft + wOrig / 2, y: workarea.scrollTop + hOrig / 2 };
    const w = Math.max(wOrig, canvas.contentW * zoom * CANVAS_CONFIG.canvas_expansion);
    const h = Math.max(hOrig, canvas.contentH * zoom * CANVAS_CONFIG.canvas_expansion);
    const oldW = host.offsetWidth || w;
    const oldH = host.offsetHeight || h;
    host.style.width = `${w}px`;
    host.style.height = `${h}px`;
    const offset = canvas.updateCanvas(w, h);
    if (center) {
      workarea.scrollLeft = (w - wOrig) / 2;
      workarea.scrollTop = (h - hOrig) / 2;
      if (canvas.contentW * zoom > wOrig) { workarea.scrollLeft = offset.x - 10; workarea.scrollTop = offset.y - 10; }
      return;
    }
    const target = newCtr
      ? { x: newCtr.x + offset.x, y: newCtr.y + offset.y }
      : { x: w / 2 + (oldCtr.x - oldW / 2) * (w / oldW), y: h / 2 + (oldCtr.y - oldH / 2) * (h / oldH) };
    workarea.scrollLeft = target.x - wOrig / 2;
    workarea.scrollTop = target.y - hOrig / 2;
  }

  let api: any = null;   // vores API (scada-core) — sættes nedenfor, når lærredet er klar

  function zoomTo(z: number, center?: { x: number; y: number }): void {
    const zoom = clampZoom(z);
    // punktet under musen (i tegningens koordinater) bliver under musen
    const ctr = center ?? null;
    canvas.setZoom(zoom);
    updateCanvas(false, ctr ? { x: ctr.x * zoom, y: ctr.y * zoom } : undefined);
    // markeringsrammerne og gitteret følger zoomen (det gjorde SVG-Edit-appen i zoomDone)
    for (const el of canvas.getSelectedElements() || []) if (el) canvas.selectorManager.requestSelector(el).resize();
    api?.redrawGrid?.();
    api?.redrawPipes?.();
    hooks.onZoom?.(zoom);
  }

  function zoomFit(): void {
    const scrbar = 15;
    const info = canvas.setBBoxZoom('canvas', workarea.clientWidth - scrbar, workarea.clientHeight - scrbar);
    if (!info) return;
    zoomTo(info.zoom * 0.95);
    updateCanvas(true);
  }

  // Lærredets egne hændelser: zoom-værktøjets rubberbånd, og tilbage til Vælg efter en figur
  canvas.bind('zoomed', (_win: unknown, bbox: { x: number; y: number; width: number; height: number; factor?: number }) => {
    const info = canvas.setBBoxZoom(bbox, workarea.clientWidth - 15, workarea.clientHeight - 15);
    if (info) zoomTo(info.zoom, { x: info.bbox.x + info.bbox.width / 2, y: info.bbox.y + info.bbox.height / 2 });
  });
  canvas.bind('changed', (_win: unknown, elems: Element[]) => {
    if (elems.some((el) => el?.tagName === 'svg')) updateCanvas();   // tegningens størrelse ændret
    hooks.onHistory?.();
  });
  canvas.bind('selected', () => hooks.onHistory?.());

  // 'pipe' og formerne (polygon, stjerne, regulær polygon) er vores egne værktøjer (scada-core): lærredet står i Vælg,
  // og værktøjet tager musen
  const OWN_TOOLS = new Set(['pipe', ...SHAPE_TOOLS]);
  const setMode = (mode: string): void => {
    canvas.setMode(OWN_TOOLS.has(mode) ? 'select' : mode);
    api?.setPipeTool?.(mode === 'pipe');
    api?.setShapeTool?.(SHAPE_TOOLS.includes(mode) ? mode : null);
    hooks.onMode?.(mode);
  };

  // Drejning med musen: 15°-trin, og Shift giver fri drejning (lærredet selv: fri, Shift = 45°). Lærredet kalder
  // setRotationAngle(vinkel, true) for hver musebevægelse — vinklen regnes her igen ud fra musen og elementets midte.
  const pointer = { x: 0, y: 0, shift: false };
  const setRotation = canvas.setRotationAngle.bind(canvas);
  canvas.setRotationAngle = (angle: number, preventUndo?: boolean) => {
    const el = (canvas.getSelectedElements() || [])[0];
    if (preventUndo && canvas.getMode() === 'rotate' && el) {
      const free = freeAngle(el);
      if (free !== null) angle = rotationAngle(free, pointer.shift);
    }
    return setRotation(angle, preventUndo);
  };
  function freeAngle(el: SVGGraphicsElement): number | null {
    try {
      const bb = el.getBBox();
      // transformen læses UDEN consolidate(): den skriver listen om til én matrix og ødelægger lærredets rotate(…)
      const tl = el.transform?.baseVal;
      let own = new DOMMatrix();
      for (let i = 0; i < (tl?.numberOfItems ?? 0); i++) own = own.multiply(DOMMatrix.fromMatrix(tl!.getItem(i).matrix));
      const c = new DOMPoint(bb.x + bb.width / 2, bb.y + bb.height / 2).matrixTransform(own);
      // samme regning som lærredet: skærm → tegning med rootSctm (allerede den omvendte matrix)
      const p = new DOMPoint(pointer.x, pointer.y).matrixTransform(canvas.getrootSctm());
      return Math.atan2(c.y - p.y, c.x - p.x) * (180 / Math.PI) - 90;
    } catch {
      return null;
    }
  }

  api = createScada({
    canvas: () => canvas,
    loadFromString: (svg: string) => {
      // SIK-10: en <style> i tegningen gælder ellers hele siden. Den scopes til selve tegningen (`#svgcontent`, ikke lærredets greb ved siden af) og gemmes uden præfikset igen
      const ok = canvas.setSvgString(scopeSvgStyles(svg, DRAWING_SCOPE)) !== false;
      if (ok) { updateCanvas(true); zoomFit(); }
      return ok;
    },
    updateCanvas: () => updateCanvas(),
    gridHost: () => workarea,
    curConfig: () => canvas.getCurConfig?.(),
  });
  // …og tegningen, der gemmes eller beregnes på, har sine <style>-regler uden præfiks (som de blev uploadet)
  const rawGetSvg = api.getSvg.bind(api);
  const rawPreviewSvg = api.previewSvg.bind(api);
  const rawInsertSymbol = api.insertSymbol.bind(api);
  const rawElementMarkup = api.elementMarkup.bind(api);
  const rawReplaceSelected = api.replaceSelected.bind(api);
  const rawInsertGraphic = api.insertGraphic.bind(api);
  const rawSetTeeSymbol = api.setTeeSymbol.bind(api);
  // ALLE veje, et fragment med <style> kommer ind i lærredet ad (Indsæt symbol, Erstat symbol, Indsæt SVG-fil, T-stykke), scopes til
  // tegningen — ellers gælder et eget symbols stylesheet hele siden, mens Tegn er åben. Markup der tages ud (Gem som symbol) får det fjernet igen.
  const scoped = (fragment: string): string => scopeSvgStyles(fragment, DRAWING_SCOPE);
  api.insertSymbol = (fragment: string, baseId: string, at?: unknown) => rawInsertSymbol(scoped(fragment), baseId, at);
  api.replaceSelected = (fragment: string, ...rest: unknown[]) => (rawReplaceSelected as (f: string, ...r: unknown[]) => unknown)(scoped(fragment), ...rest);
  api.insertGraphic = (fragment: string, ...rest: unknown[]) => (rawInsertGraphic as (f: string, ...r: unknown[]) => unknown)(scoped(fragment), ...rest);
  api.setTeeSymbol = (def: { fragment: string; label: string } | null) => rawSetTeeSymbol(def ? { ...def, fragment: scoped(def.fragment) } : null);
  api.elementMarkup = (id: string) => unscopeSvgStyles(rawElementMarkup(id), DRAWING_SCOPE);
  api.getSvg = () => unscopeSvgStyles(rawGetSvg(), DRAWING_SCOPE);
  api.previewSvg = () => { const text = rawPreviewSvg(); return typeof text === 'string' ? unscopeSvgStyles(text, DRAWING_SCOPE) : text; };
  // window.scada: samme indgang som den gamle editor havde i sin iframe — bruges af manualens skærmbillede-script
  (window as unknown as { scada?: unknown }).scada = api;
  // API'ets onMode følger værktøjsskift fra både os og lærredet (fx tilbage til Vælg efter tekst)
  api.ready.then(() => api.onMode?.((m: string) => hooks.onMode?.(m)));

  // ---- tastatur (det gjorde SVG-Edit-appen før)
  const editingText = (): boolean => canvas.getMode() === 'textedit' || document.activeElement === textInput;
  // kun felter man skriver i, blokerer genvejstasterne (ikke afkrydsninger og knapper, fx tegnehjælpen i statuslinjen)
  const typingInForm = (t: EventTarget | null): boolean =>
    t instanceof HTMLElement && t !== textInput && (t.isContentEditable || /^(TEXTAREA|SELECT)$/.test(t.tagName) ||
      (t instanceof HTMLInputElement && !/^(checkbox|radio|button|submit|reset|range|color)$/.test(t.type)));
  function onKey(e: KeyboardEvent): void {
    if (shortcutsBlocked(e.target)) return;   // login-overlay (udløbet session) eller spørgsmål åbent: ingen genveje bagved (UI-2)
    if (typingInForm(e.target) || editingText()) {
      if (e.key === 'Escape' && editingText()) { canvas.textActions.toSelectMode(true); e.preventDefault(); }
      return;
    }
    const act = shortcutFor(e);
    if (act && perform(act)) e.preventDefault();
  }

  /** Udfør en handling (tast, knap eller højreklikmenu). Giver false, hvis der ikke var noget at gøre. */
  function perform(act: string): boolean {
    const sel = (canvas.getSelectedElements() || []).filter(Boolean);
    const nudge = /^nudge(Up|Down|Left|Right)(\d+)$/.exec(act);
    if (nudge) {
      if (!sel.length) return false;
      // flytningen er i tegningens enheder; lærredet regner i skærmpunkter (deler med zoom)
      const d = Number(nudge[2]) * canvas.getZoom();
      const [dx, dy] = ({ Up: [0, -d], Down: [0, d], Left: [-d, 0], Right: [d, 0] } as Record<string, number[]>)[nudge[1]];
      canvas.moveSelectedElements(dx, dy);
    } else if (act.startsWith('tool:')) {
      setMode(act.slice(5));
    } else {
      const needs = (n: number): boolean => sel.length >= n;
      switch (act) {
        case 'undo': canvas.undoMgr.undo(); break;
        case 'redo': canvas.undoMgr.redo(); break;
        case 'copy': if (!needs(1)) return false; canvas.copySelectedElements(); break;
        case 'cut': if (!needs(1)) return false; canvas.cutSelectedElements(); break;
        case 'paste': canvas.pasteElements('in_place'); break;
        case 'duplicate': if (!needs(1)) return false; canvas.cloneSelectedElements(20, 20); break;
        case 'selectAll': canvas.selectAllInCurrentLayer(); break;
        case 'group': if (!needs(2)) return false; canvas.groupSelectedElements(); break;
        case 'ungroup': { if (!needs(1)) return false; const msg = api.ungroupSelected(); if (msg) hooks.onMessage?.(msg); break; }
        case 'delete': if (!needs(1)) return false; canvas.deleteSelectedElements(); break;
        case 'escape': canvas.clearSelection(); setMode('select'); break;
        case 'zoomFit': zoomFit(); break;
        case 'zoomIn': zoomTo(zoomStep(canvas.getZoom(), 1)); break;
        case 'zoomOut': zoomTo(zoomStep(canvas.getZoom(), -1)); break;
        case 'raise': if (!needs(1)) return false; api.order('up'); break;
        case 'lower': if (!needs(1)) return false; api.order('down'); break;
        default: return false;
      }
    }
    hooks.onHistory?.();
    return true;
  }
  // Ctrl + musehjul zoomer om musen; uden Ctrl ruller fladen som normalt
  function onWheel(e: WheelEvent): void {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    const content = canvas.getSvgContent() as SVGSVGElement;
    const r = content.getBoundingClientRect();
    const z = canvas.getZoom();
    const pt = { x: (e.clientX - r.left) / z, y: (e.clientY - r.top) / z };
    const before = { x: e.clientX, y: e.clientY };
    zoomTo(zoomStep(z, e.deltaY < 0 ? 1 : -1), pt);
    // hold punktet under musen
    const r2 = content.getBoundingClientRect();
    const nz = canvas.getZoom();
    workarea.scrollLeft += r2.left + pt.x * nz - before.x;
    workarea.scrollTop += r2.top + pt.y * nz - before.y;
  }
  // Midterknap eller mellemrum + træk: panorér
  let space = false;
  let pan: { x: number; y: number } | null = null;
  const onSpace = (e: KeyboardEvent): void => {
    if (e.code !== 'Space') return;
    if (shortcutsBlocked(e.target)) {
      // modalt vindue åbent (login-overlay, spørgsmål): ingen panorering og ingen preventDefault (mellemrum bruges af vinduets egne knapper);
      // slippes mellemrum, mens vinduet er åbent, nulstilles panorerings-tilstanden alligevel
      if (e.type === 'keyup' && space) { space = false; workarea.style.cursor = ''; }
      return;
    }
    if (typingInForm(e.target) || editingText()) return;
    space = e.type === 'keydown';
    workarea.style.cursor = space ? 'grab' : '';
    e.preventDefault();
  };
  const onDown = (e: MouseEvent): void => {
    if (e.button !== 1 && !(space && e.button === 0)) return;
    pan = { x: e.clientX, y: e.clientY };
    e.preventDefault();
    e.stopPropagation();
  };
  const onMove = (e: MouseEvent): void => {
    if (!pan) return;
    workarea.scrollLeft -= e.clientX - pan.x;
    workarea.scrollTop -= e.clientY - pan.y;
    pan = { x: e.clientX, y: e.clientY };
  };
  const onUp = (): void => { pan = null; setTimeout(() => hooks.onHistory?.(), 0); };
  const life = new AbortController();
  const o = { signal: life.signal };
  // Alt+klik: vælg elementet BAGVED det valgte på samme sted (symboler, der ligger oven i hinanden — v3.9.0)
  workarea.addEventListener('mousedown', (e) => {
    if (!e.altKey || e.button !== 0 || canvas.getMode() !== 'select') return;
    const content = canvas.getSvgContent() as SVGSVGElement;
    const stack: Element[] = [];
    for (const hit of document.elementsFromPoint(e.clientX, e.clientY)) {
      if (!content.contains(hit)) continue;
      const top = hit.closest('g.layer > *');
      if (top && !stack.includes(top) && top.id !== 'baggrund') stack.push(top);
    }
    const sel = (canvas.getSelectedElements() || []).filter(Boolean);
    const next = cycleNext(stack, sel.length === 1 ? sel[0] : null);
    if (!next) return;
    e.preventDefault();
    e.stopPropagation();
    canvas.clearSelection();
    canvas.addToSelection([next], true);
    hooks.onHistory?.();
  }, { signal: life.signal, capture: true });

  // Tag fat i det valgte, selv om det ligger bag andre (v4.6.1): elementerne foran gøres midlertidigt "klik-igennem",
  // og klikket sendes igen, så lærredet trækker det valgte. Alt slås tilbage, når musen slippes.
  workarea.addEventListener('mousedown', (e) => {
    if (e.altKey || e.shiftKey || e.ctrlKey || e.metaKey || e.button !== 0 || canvas.getMode() !== 'select' || !e.isTrusted) return;
    const content = canvas.getSvgContent() as SVGSVGElement;
    const hits = document.elementsFromPoint(e.clientX, e.clientY);
    if (!hits.length || !content.contains(hits[0])) return;   // et håndtag eller noget uden for tegningen: som før
    const stack: Element[] = [];
    for (const hit of hits) {
      if (!content.contains(hit)) continue;
      const top = hit.closest('g.layer > *');
      if (top && !stack.includes(top) && top.id !== 'baggrund') stack.push(top);
    }
    const sel = (canvas.getSelectedElements() || []).filter(Boolean);
    const blockers = blockersAbove(stack, sel.length === 1 ? sel[0] : null);
    if (!blockers) return;
    e.preventDefault();
    e.stopPropagation();
    const saved = blockers.map((el) => [el, (el as SVGElement).style.pointerEvents] as const);
    blockers.forEach((el) => { (el as SVGElement).style.pointerEvents = 'none'; });
    const restore = () => {
      for (const [el, v] of saved) {
        const st = (el as SVGElement).style;
        st.pointerEvents = v;
        if (!el.getAttribute('style')) el.removeAttribute('style');
      }
    };
    // Et træk flytter det valgte; et klik UDEN bevægelse vælger det forreste som før (så man kan komme tilbage til det)
    const x0 = e.clientX, y0 = e.clientY;
    document.addEventListener('mouseup', (up) => setTimeout(() => {
      restore();
      if (Math.hypot(up.clientX - x0, up.clientY - y0) < 3) {
        canvas.clearSelection();
        canvas.addToSelection([blockers[0]], true);
        hooks.onHistory?.();
      }
    }, 0), { once: true, capture: true });
    const target = document.elementFromPoint(e.clientX, e.clientY) ?? sel[0];
    target.dispatchEvent(new MouseEvent('mousedown', {
      bubbles: true, cancelable: true, view: window, clientX: e.clientX, clientY: e.clientY, screenX: e.screenX, screenY: e.screenY,
      button: 0, buttons: 1,
    }));
  }, { signal: life.signal, capture: true });

  document.addEventListener('keydown', onKey, o);
  document.addEventListener('keydown', onSpace, o);
  document.addEventListener('keyup', onSpace, o);
  workarea.addEventListener('wheel', onWheel, { signal: life.signal, passive: false });
  workarea.addEventListener('mousedown', onDown, { signal: life.signal, capture: true });
  // Et klik i tegnefladen tager fokus fra felterne i panelerne (søgefelt, Egenskaber …) — ellers går Esc og de andre
  // genvejstaster til feltet, fordi fx rør-værktøjet stopper klikkets standardhandling (BUGS.md v3.1.1)
  workarea.addEventListener('mousedown', () => {
    const a = document.activeElement;
    if (a instanceof HTMLElement && a !== textInput && a !== document.body && !workarea.contains(a)) a.blur();
  }, { signal: life.signal, capture: true });
  document.addEventListener('mousemove', onMove, o);
  // "Skalér symmetrisk": lærredet holder forholdet, når Shift er nede, mens der trækkes i et hjørne. Med indstillingen slået
  // til vendes det: symmetrisk uden Shift, frit med Shift (BUGS.md v3.0.0 — indstillingen fra v2.6.0 var aldrig koblet på).
  for (const t of ['mousemove', 'mouseup'] as const) {
    workarea.addEventListener(t, (e) => {
      if (canvas.getMode() === 'resize' && api?.keepsRatio?.()) Object.defineProperty(e, 'shiftKey', { value: shouldKeepShift(e.shiftKey, true) });
    }, { signal: life.signal, capture: true });
  }
  // musens sidste placering og Shift til drejningen (før lærredet får bevægelsen)
  document.addEventListener('mousemove', (e) => { pointer.x = e.clientX; pointer.y = e.clientY; pointer.shift = e.shiftKey; }, { signal: life.signal, capture: true });
  document.addEventListener('mouseup', onUp, o);
  const ro = new ResizeObserver(() => updateCanvas());
  ro.observe(workarea);

  updateCanvas(true);
  return {
    canvas,
    api,
    setMode,
    perform,
    selectionCount: () => (canvas.getSelectedElements() || []).filter(Boolean).length,
    zoomTo,
    zoomFit,
    undo: () => { canvas.undoMgr.undo(); hooks.onHistory?.(); },
    redo: () => { canvas.undoMgr.redo(); hooks.onHistory?.(); },
    canUndo: () => canvas.undoMgr.getUndoStackSize() > 0,
    canRedo: () => canvas.undoMgr.getRedoStackSize() > 0,
    destroy: () => {
      life.abort(); ro.disconnect(); api.dispose?.(); host.remove();
      const w = window as unknown as { scada?: unknown };
      if (w.scada === api) delete w.scada;
    },
  };
}
