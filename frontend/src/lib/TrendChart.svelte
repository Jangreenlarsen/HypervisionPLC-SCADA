<script lang="ts">
  // Én graf pr. enhed (én y-akse). uPlot: hurtig og let — vigtigt på en Raspberry Pi.
  import { onDestroy, onMount } from 'svelte';
  import uPlot from 'uplot';
  import 'uplot/dist/uPlot.min.css';
  import { bandExtent, bandFill, bandRuns, colorOf, dashOf, dividerTimes, isolatedPoints, stepDecimals, type Divider } from './trendData';
  import type { Issue } from './trendAnalysis';
  import { lastVisible, needsArrow, spreadLabels } from './lineLabels';
  import { nightColor } from './theme';
  import { theme } from './theme.svelte';

  // NY-10: grafen tegnes på canvas, så farverne kan ikke komme fra CSS — natvisning har sin egen palet, og kurvefarverne løftes
  // (de er valideret mod lys flade). Skift af tema bygger grafen om (signaturen nedenfor).
  const DAY = { axis: '#52514e', grid: '#e5e4e0', tick: '#d6d5d0', divDay: '#6b6a66', divHour: '#9a9993', dayLabel: '#3b3a37', cover: '#fcfcfb', ring: '#1f1f1d', label: '#1f1f1d' };
  const NIGHT = { axis: '#b4b4b0', grid: '#2e2e2c', tick: '#44443f', divDay: '#9a9993', divHour: '#6b6a66', dayLabel: '#d0cfca', cover: '#1a1a1a', ring: '#f2f1ec', label: '#d6d6d2' };
  const pal = () => (theme.night ? NIGHT : DAY);
  const sCol = (s: ChartSeries): string => { const c = s.color ?? colorOf(s.colorIndex); return theme.night ? nightColor(c) : c; };

  export interface ChartSeries { name: string; label: string; colorIndex: number; isBool: boolean; decimals: number | null;
    /** Middelværdi-kurven: tegnes stiplet, uden prikker, i en kontrastfarve (`color`). */ dashed?: boolean; color?: string;
    /** Kunstige (interpolerede) tidspunkter — tegnes blinkende, så de ikke forveksles med målte data. */ synthetic?: Set<number>;
    /** Fundne uregelmæssigheder (tilvalg) — tegnes som ring om punktet. */ issues?: Issue[];
    /** Min/max-bånd (nedsamplet gammel historik), på samme tidsakse som `data` — tegnes som svagt udfyldt bånd bag kurven. */
    band?: { lo: (number | null | undefined)[]; hi: (number | null | undefined)[] } }

  let { title, unit, series, data, xRange, height = 260, expanded = false, ondblclick, onclose, divider = 'none', linked = false, view = null, onview, resetTick = 0 }: {
    title: string;
    unit: string;
    series: ChartSeries[];
    data: [number[], ...(number | null | undefined)[][]];
    /** Den valgte periode [start, slut] — x-aksen viser altid hele perioden, også hvor der ingen data er. */
    xRange: [number, number];
    /** Plot-højde i px for tal-grafer (til/fra-grafer er altid lave) — sættes af siden ud fra skærmen. */
    height?: number;
    /** Fuld størrelse: også til/fra-grafer bruger `height`. */
    expanded?: boolean;
    /** Dobbeltklik på grafen (i stedet for at zoome ud — det gør *Nulstil visning*). */
    ondblclick?: () => void;
    /** Kryds i hjørnet: fjern grafen fra visningen. */
    onclose?: () => void;
    /** Stiplede skillelinjer ved hele timer eller dage. */
    divider?: Divider;
    /** Låst sammen: zoom/scroll i én graf flytter alle grafer til samme tidsudsnit. */
    linked?: boolean;
    /** Det fælles udsnit (når linked) — sættes af siden ud fra den graf brugeren sidst flyttede. */
    view?: [number, number] | null;
    onview?: (range: [number, number]) => void;
    /** Tælles op af siden for at nulstille visningen til hele perioden. */
    resetTick?: number;
  } = $props();

  let el: HTMLDivElement;
  let chart: uPlot | null = null;
  let observer: ResizeObserver | null = null;
  // Zoom aflæses af selve x-skalaen: afviger den fra den periode vi sidst viste, har brugeren zoomet.
  // (Et flag omkring vores egne kald virker ikke — uPlot kører sine hooks forsinket.)
  let full: [number, number] = [0, 0];
  let zoomed = false;

  const DA = {
    MMMM: ['januar', 'februar', 'marts', 'april', 'maj', 'juni', 'juli', 'august', 'september', 'oktober', 'november', 'december'],
    MMM: ['jan', 'feb', 'mar', 'apr', 'maj', 'jun', 'jul', 'aug', 'sep', 'okt', 'nov', 'dec'],
    WWWW: ['søndag', 'mandag', 'tirsdag', 'onsdag', 'torsdag', 'fredag', 'lørdag'],
    WWW: ['søn', 'man', 'tir', 'ons', 'tor', 'fre', 'lør'],
  };
  const fmtTooltip = uPlot.fmtDate('{DD}.{MM}.{YYYY} {HH}:{mm}:{ss}', DA);
  const fmtDay = uPlot.fmtDate('{DD}.{MM}', DA);
  const fmtDayYear = uPlot.fmtDate('{DD}.{MM}.{YYYY}', DA);
  const fmtMin = uPlot.fmtDate('{HH}:{mm}', DA);
  const fmtSec = uPlot.fmtDate('{HH}:{mm}:{ss}', DA);

  /** Dansk 24-timers tidsakse: dato vises ved første streg og når døgnet skifter. */
  function timeTicks(_u: uPlot, splits: number[], _ax: number, _space: number, incr: number): string[] {
    let lastDay = '';
    return splits.map((ts) => {
      const d = new Date(ts * 1000);
      const day = fmtDay(d);
      const time = incr >= 86400 ? '' : incr < 60 ? fmtSec(d) : fmtMin(d);
      const label = day !== lastDay ? (time ? `${day} ${time}` : day) : time;
      lastDay = day;
      return label;
    });
  }

  // Decimaler på y-aksen lige nu (sættes når aksen tegnes). Kurven er gennemsnit pr. tidsspand og kan være finere end
  // tagets decimaler: zoomes ind på 1,275–1,277, skal aflæsningen ikke stå fast på "1.28".
  let yDecimals = 0;

  function format(v: number | null | undefined, s: ChartSeries): string {
    if (v === null || v === undefined) return '—';
    if (s.isBool) return v >= 0.5 ? 'Til' : 'Fra';
    const text = s.decimals !== null ? v.toFixed(Math.max(s.decimals, yDecimals))
      : String(Math.round(v * 10 ** Math.max(3, yDecimals)) / 10 ** Math.max(3, yDecimals));
    return text + (unit ? ` ${unit}` : '');
  }

  /** Stiplede lodrette linjer ved hele timer/dage — tegnes bag kurverne. */
  function drawDividers(u: uPlot): void {
    if (divider === 'none') return;
    const min = u.scales.x.min, max = u.scales.x.max;
    if (min == null || max == null) return;
    const { top, height: h } = u.bbox;
    const ctx = u.ctx, dpr = devicePixelRatio;
    ctx.save();
    ctx.strokeStyle = divider === 'day' ? pal().divDay : pal().divHour;
    ctx.lineWidth = (divider === 'day' ? 1.5 : 1) * dpr;
    ctx.setLineDash([5 * dpr, 4 * dpr]);
    ctx.beginPath();
    for (const t of dividerTimes(min, max, divider)) {
      const x = Math.round(u.valToPos(t, 'x', true)) + 0.5;
      ctx.moveTo(x, top); ctx.lineTo(x, top + h);
    }
    ctx.stroke();
    ctx.restore();
  }

  /** Dato ved hvert døgnskift (midnat) i det viste udsnit — altid, også uden skillelinjer. */
  function drawDayLabels(u: uPlot): void {
    const min = u.scales.x.min, max = u.scales.x.max;
    if (min == null || max == null) return;
    const days = dividerTimes(min, max, 'day');
    if (!days.length) return;
    const { left, top, width } = u.bbox;
    const ctx = u.ctx, dpr = devicePixelRatio;
    ctx.save();
    ctx.font = `600 ${11 * dpr}px system-ui, sans-serif`;
    ctx.textBaseline = 'top';
    ctx.textAlign = 'left';
    ctx.fillStyle = pal().dayLabel;
    ctx.strokeStyle = pal().dayLabel;
    ctx.lineWidth = 1.5 * dpr;
    let lastRight = -Infinity;
    for (const t of days) {
      const x = Math.round(u.valToPos(t, 'x', true));
      if (x < left || x > left + width) continue;
      const text = fmtDayYear(new Date(t * 1000));
      const w = ctx.measureText(text).width;
      if (x + 4 * dpr < lastRight) continue;   // ikke oven i forrige dato
      ctx.beginPath(); ctx.moveTo(x + 0.5, top); ctx.lineTo(x + 0.5, top + 14 * dpr); ctx.stroke();
      ctx.fillText(text, Math.min(x + 4 * dpr, left + width - w - 2 * dpr), top + 2 * dpr);
      lastRight = x + 4 * dpr + w + 6 * dpr;
    }
    ctx.restore();
  }

  /** Min/max-bånd bag kurverne (kun serier med rollup-data): udfyldt område mellem min og max pr. tidsspand, så toppe ses i lange perioder. */
  function drawBands(u: uPlot): void {
    if (!series.some((s) => s.band)) return;
    const xs = u.data[0] as number[];
    const ctx = u.ctx;
    const { left, top, width, height: h } = u.bbox;
    ctx.save();
    ctx.beginPath(); ctx.rect(left, top, width, h); ctx.clip();
    series.forEach((s, k) => {
      if (!s.band || s.isBool) return;
      const scale = u.series[k + 1].scale ?? 'y';
      ctx.fillStyle = bandFill(sCol(s));
      for (const run of bandRuns(xs, s.band.lo, s.band.hi)) {
        ctx.beginPath();
        run.forEach(([x, , mx], i) => { const px = u.valToPos(x, 'x', true), py = u.valToPos(mx, scale, true); if (i) ctx.lineTo(px, py); else ctx.moveTo(px, py); });
        for (let i = run.length - 1; i >= 0; i--) ctx.lineTo(u.valToPos(run[i][0], 'x', true), u.valToPos(run[i][1], scale, true));
        ctx.closePath();
        ctx.fill();
      }
    });
    ctx.restore();
  }

  // Blink: kunstige punkter skifter mellem synlige og skjulte
  let blinkOn = true;
  let blinkTimer: ReturnType<typeof setInterval> | null = null;
  const hasSynthetic = () => series.some((s) => s.synthetic && s.synthetic.size > 0);

  /** De interpolerede strækninger tegnes tykke og stiplede og blinker — det ses tydeligt, at de ikke er målt. */
  function drawFilled(u: uPlot): void {
    if (!hasSynthetic()) return;
    const xs = u.data[0] as number[];
    const ctx = u.ctx, dpr = devicePixelRatio;
    const { left, top, width, height: h } = u.bbox;
    ctx.save();
    ctx.beginPath(); ctx.rect(left, top, width, h); ctx.clip();
    ctx.lineCap = 'round';
    series.forEach((s, k) => {
      const syn = s.synthetic;
      if (!syn || !syn.size || s.isBool) return;
      const ys = u.data[k + 1] as (number | null | undefined)[];
      const scale = u.series[k + 1].scale ?? 'y';
      ctx.beginPath();
      let prev = -1;
      for (let i = 0; i < xs.length; i++) {
        const v = ys[i];
        if (v === undefined) continue;
        if (v !== null && prev >= 0 && ys[prev] !== null && (syn.has(xs[prev]) || syn.has(xs[i]))) {
          ctx.moveTo(u.valToPos(xs[prev], 'x', true), u.valToPos(ys[prev] as number, scale, true));
          ctx.lineTo(u.valToPos(xs[i], 'x', true), u.valToPos(v, scale, true));
        }
        prev = i;
      }
      if (blinkOn) {
        ctx.strokeStyle = sCol(s); ctx.lineWidth = 3.5 * dpr; ctx.setLineDash([6 * dpr, 5 * dpr]);
      } else {
        ctx.strokeStyle = pal().cover; ctx.lineWidth = 5 * dpr; ctx.setLineDash([]);   // dækker linjen: strækningen forsvinder
      }
      ctx.stroke();
    });
    ctx.restore();
  }

  function syncBlink(): void {
    if (hasSynthetic() && !blinkTimer) {
      blinkTimer = setInterval(() => { blinkOn = !blinkOn; chart?.redraw(false); }, 700);
    } else if (!hasSynthetic() && blinkTimer) {
      clearInterval(blinkTimer); blinkTimer = null; blinkOn = true;
    }
  }

  /** Ring om punkter med uregelmæssigheder (spike, spring, fastfrosset, hul) — mørk ring, så den ses på alle farver. */
  function drawIssues(u: uPlot): void {
    const xs = u.data[0] as number[];
    const ctx = u.ctx;
    ctx.save();
    ctx.strokeStyle = pal().ring;
    ctx.lineWidth = 2 * devicePixelRatio;
    series.forEach((s, k) => {
      const ys = u.data[k + 1] as (number | null | undefined)[];
      for (const issue of s.issues ?? []) {
        const i = xs.indexOf(issue.t);
        if (i < 0) continue;
        const x = Math.round(u.valToPos(issue.t, 'x', true));
        const v = ys[i];
        // Skjulte spikes har ingen værdi (hul) og tegnes ikke
        if (v === null || v === undefined) continue;
        const y = Math.round(u.valToPos(v, u.series[k + 1].scale ?? 'y', true));
        ctx.beginPath();
        if (issue.kind === 'gap') { ctx.moveTo(x, y - 9 * devicePixelRatio); ctx.lineTo(x, y + 9 * devicePixelRatio); }
        else ctx.arc(x, y, 7 * devicePixelRatio, 0, 2 * Math.PI);
        ctx.stroke();
      }
    });
    ctx.restore();
  }

  const LABEL_MAX = 150;   // px (CSS)
  let column = 0;          // bredden af navnekolonnen, sat når grafen bygges

  /** Pladsen til kurvenavnene ved højre kant: det længste navn, højst LABEL_MAX og en tredjedel af grafens bredde. */
  function labelColumn(width: number): number {
    const ctx = document.createElement('canvas').getContext('2d');
    if (!ctx) return 0;
    ctx.font = '12px system-ui, sans-serif';
    const longest = Math.max(0, ...series.map((s) => ctx.measureText(s.label).width));
    return Math.ceil(Math.min(LABEL_MAX, width / 3, longest + 22));
  }

  /** Kort tekst med "…" hvis den er for lang til kolonnen. */
  function fit(ctx: CanvasRenderingContext2D, text: string, maxW: number): string {
    if (ctx.measureText(text).width <= maxW) return text;
    let t = text;
    while (t.length > 1 && ctx.measureText(t + '…').width > maxW) t = t.slice(0, -1);
    return t + '…';
  }

  /**
   * Kurvenes navne ved højre kant, ud for kurvens sidste synlige punkt. Ligger kurverne så tæt, at navnene ville
   * overlappe, spredes de, og et navn der er flyttet væk fra sin kurve får en pil til kurvens punkt.
   */
  function drawLabels(u: uPlot): void {
    const xs = u.data[0] as number[];
    const dpr = devicePixelRatio;
    const { left, top, width, height: h } = u.bbox;
    const min = u.scales.x.min ?? -Infinity, max = u.scales.x.max ?? Infinity;
    const items: { s: ChartSeries; x: number; y: number }[] = [];
    series.forEach((s, k) => {
      const ys = u.data[k + 1] as (number | null | undefined)[];
      const i = lastVisible(xs, ys, min, max);
      if (i < 0) return;
      const y = u.valToPos(ys[i] as number, u.series[k + 1].scale ?? 'y', true);
      items.push({ s, x: u.valToPos(xs[i], 'x', true), y: Math.min(top + h, Math.max(top, y)) });
    });
    if (!items.length) return;
    const labelX = left + width + 10 * dpr;
    const textW = Math.max(20, column - 22) * dpr;
    const ly = spreadLabels(items.map((it) => it.y), top + 6 * dpr, top + h - 6 * dpr, 14 * dpr);
    const ctx = u.ctx;
    ctx.save();
    ctx.font = `${12 * dpr}px system-ui, sans-serif`;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';   // uPlot lader aksernes højrejustering stå
    items.forEach((it, n) => {
      const color = sCol(it.s), y = ly[n];
      if (needsArrow(it.y / dpr, y / dpr)) {
        // pil fra navnet til kurvens punkt (pilespidsen ved kurven)
        const fromX = labelX - 3 * dpr;
        ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 1.25 * dpr;
        ctx.beginPath(); ctx.moveTo(fromX, y); ctx.lineTo(it.x, it.y); ctx.stroke();
        const a = Math.atan2(it.y - y, it.x - fromX), sz = 6 * dpr;
        ctx.beginPath();
        ctx.moveTo(it.x, it.y);
        ctx.lineTo(it.x - sz * Math.cos(a - 0.45), it.y - sz * Math.sin(a - 0.45));
        ctx.lineTo(it.x - sz * Math.cos(a + 0.45), it.y - sz * Math.sin(a + 0.45));
        ctx.closePath();
        ctx.fill();
      }
      ctx.fillStyle = color;
      ctx.fillRect(labelX, y - 1.5 * dpr, 8 * dpr, 3 * dpr);   // farveprik, så navnet hører til kurven
      ctx.fillStyle = pal().label;
      ctx.fillText(fit(ctx, it.s.label, textW), labelX + 12 * dpr, y);
    });
    ctx.restore();
  }

  /** y-aksen: uPlots standard — men med min/max-bånd (nedsamplet historik) rummer den også båndets top og bund, så en kort top ses. */
  function yRange(u: uPlot, dmin: number, dmax: number): uPlot.Range.MinMax {
    let lo = dmin, hi = dmax;
    const xs = u.data[0] as number[];
    const xmin = u.scales.x.min ?? -Infinity, xmax = u.scales.x.max ?? Infinity;
    for (const s of series) {
      const ext = s.band ? bandExtent(xs, s.band.lo, s.band.hi, xmin, xmax) : null;
      if (ext) { lo = Math.min(lo, ext[0]); hi = Math.max(hi, ext[1]); }
    }
    return uPlot.rangeNum(lo, hi, 0.1, true);
  }

  function options(width: number): uPlot.Options {
    const isBool = series.every((s) => s.isBool);
    return {
      width,
      height: isBool && !expanded ? 160 : height,
      padding: [null, (column = labelColumn(width)), null, null],   // plads til kurvenavnene ved højre kant
      cursor: {
        sync: { key: 'trend' },
        drag: { x: true, y: false },
        // Dobbeltklik: åbn/luk fuld størrelse (siden afgør det); udzoom til hele perioden sker med *Nulstil visning*
        bind: { dblclick: () => () => { if (ondblclick) ondblclick(); else showFull(); return null; } },
      },
      hooks: {
        drawAxes: [drawDividers, drawBands],
        draw: [drawFilled, drawDayLabels, drawIssues, drawLabels],
        setCursor: [showTip],
        setScale: [(u: uPlot, key: string) => {
          if (key !== 'x') return;
          const lo = u.scales.x.min ?? 0, hi = u.scales.x.max ?? 0;
          zoomed = Math.abs(lo - full[0]) > 0.5 || Math.abs(hi - full[1]) > 0.5;
          if (linked) onview?.([lo, hi]);
        }],
      },
      legend: { live: true },
      scales: { x: { time: true }, y: isBool ? { range: [-0.1, 1.1] } : { range: yRange } },
      axes: [
        { stroke: pal().axis, grid: { stroke: pal().grid, width: 1 }, ticks: { stroke: pal().tick }, space: 80, values: timeTicks },
        {
          stroke: pal().axis,
          grid: { stroke: pal().grid, width: 1 },
          ticks: { stroke: pal().tick },
          size: 56,
          // uPlots standard viser højst 3 decimaler → ens tekster (1.276, 1.276) ved lille spænd
          values: (_: uPlot, v: number[], _ax: number, _space: number, incr: number) => {
            yDecimals = stepDecimals(incr);
            return v.map((x) => x.toFixed(yDecimals));
          },
          ...(isBool ? { splits: () => [0, 1], values: (_: uPlot, v: number[]) => v.map((x) => (x >= 0.5 ? 'Til' : 'Fra')) } : {}),
        },
      ],
      series: [
        { label: 'Tid', value: (_u, v) => (v === null ? '—' : fmtTooltip(new Date(v * 1000))) },
        ...series.map((s, k) => ({
          label: s.label,
          stroke: sCol(s),
          width: 2,
          dash: s.dashed ? [9, 6] : dashOf(s.colorIndex),
          spanGaps: false, // null = rigtigt hul → brud i linjen
          // Kun prikker hvor en linje ikke kan tegnes (enkeltstående værdier)
          points: { show: !s.dashed, size: 8, fill: sCol(s),
            filter: (u: uPlot, si: number) => isolatedPoints(u.data[si] as (number | null | undefined)[]) },
          paths: s.isBool ? uPlot.paths.stepped!({ align: 1 }) : undefined,
          value: (u: uPlot, v: number | null, _si: number, idx: number | null) => format(idx == null ? v : valueAt(u, k, idx) ?? v, s),
        })),
      ],
    };
  }

  /**
   * Kurvens værdi ved markøren. Serierne har hver deres tidspunkter, så den samlede tidsakse har huller i en kurve
   * (`undefined` = ingen måling netop dér): tag da den nærmeste måling i tid. `null` er et rigtigt hul og forbliver et hul.
   */
  function valueAt(u: uPlot, k: number, idx: number): number | null | undefined {
    const ys = u.data[k + 1] as (number | null | undefined)[];
    if (ys[idx] !== undefined) return ys[idx];
    for (let d = 1; d < ys.length; d++) {
      const a = ys[idx - d], b = ys[idx + d];
      if (a !== undefined && idx - d >= 0) return a;
      if (b !== undefined && idx + d < ys.length) return b;
    }
    return undefined;
  }

  /** Besked-boks ved markøren: tidspunkt og alle kurvers værdi lige dér (uPlot giver nærmeste punkt i tid). */
  function showTip(u: uPlot): void {
    const tip = u.over.querySelector<HTMLDivElement>('.hv-tt');
    if (!tip) return;
    const idx = u.cursor.idx, left = u.cursor.left ?? -1, top = u.cursor.top ?? -1;
    if (idx == null || left < 0 || top < 0) { tip.style.display = 'none'; return; }
    const t = (u.data[0] as number[])[idx];
    tip.replaceChildren();
    const head = document.createElement('div');
    head.className = 'hv-tt-t';
    head.textContent = fmtTooltip(new Date(t * 1000));
    tip.appendChild(head);
    series.forEach((s, k) => {
      const v = valueAt(u, k, idx);
      const row = document.createElement('div');
      const sw = document.createElement('i');
      sw.style.background = sCol(s);
      if (s.dashed) sw.style.background = `repeating-linear-gradient(90deg, ${sCol(s)} 0 4px, transparent 4px 7px)`;
      row.append(sw, `${s.label}: `);
      const b = document.createElement('b');
      b.textContent = format(v, s);
      row.appendChild(b);
      tip.appendChild(row);
    });
    tip.style.display = 'block';
    // ved siden af markøren; vend til den anden side/op, hvis der ikke er plads
    const w = tip.offsetWidth, h = tip.offsetHeight, ow = u.over.clientWidth, oh = u.over.clientHeight;
    tip.style.left = `${left + 14 + w > ow ? Math.max(0, left - 14 - w) : left + 14}px`;
    tip.style.top = `${top + 14 + h > oh ? Math.max(0, top - 14 - h) : top + 14}px`;
  }

  function showFull(): void {
    if (!chart) return;
    full = [xRange[0], xRange[1]];
    zoomed = false;
    chart.setScale('x', { min: full[0], max: full[1] });
  }

  /** Flyt det zoomede udsnit (sekunder) uden at forlade den valgte periode. */
  function panBy(dt: number): void {
    if (!chart) return;
    const min = chart.scales.x.min ?? full[0], max = chart.scales.x.max ?? full[1];
    const span = max - min;
    const lo = Math.min(Math.max(min + dt, xRange[0]), Math.max(xRange[0], xRange[1] - span));
    chart.setScale('x', { min: lo, max: lo + span });
  }

  /** Scroll (hjul, eller træk med Shift nede) når der er zoomet ind. */
  function bindPan(over: HTMLElement): void {
    const secPerPx = () => {
      const u = chart!;
      return ((u.scales.x.max ?? 0) - (u.scales.x.min ?? 0)) / Math.max(1, over.clientWidth);
    };
    over.addEventListener('wheel', (e) => {
      if (!zoomed || !chart) return;
      e.preventDefault();
      const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
      panBy(Math.sign(d) * Math.min(Math.abs(d), 200) * secPerPx());
    }, { passive: false });
    over.addEventListener('mousedown', (e) => {
      if (!e.shiftKey || !zoomed || !chart) return;
      e.preventDefault();
      e.stopImmediatePropagation();   // ingen zoom-markering
      let lastX = e.clientX;
      const move = (m: MouseEvent) => { panBy(-(m.clientX - lastX) * secPerPx()); lastX = m.clientX; };
      const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); };
      window.addEventListener('mousemove', move);
      window.addEventListener('mouseup', up);
    }, true);
  }

  /** Bredden grafen skal have; 0 (beholderen er endnu ikke målt/vist) giver en usynlig graf, som først rettes ved næste ændring. */
  const widthNow = (): number => el.clientWidth || chart?.width || 600;

  /** Tilpas til beholderens faktiske størrelse, når layoutet er faldet på plads (grafer, der oprettes sammen med en ny visning, måles før de er lagt ud). */
  function settle(): void {
    requestAnimationFrame(() => {
      if (!chart) return;
      if (el.clientWidth && Math.abs(chart.width - el.clientWidth) > 1) chart.setSize({ width: el.clientWidth, height: chart.height });
      // x-aksen kan være gået tabt, når grafen blev bygget midt i en omtegning: sæt den igen, efter alt andet
      if (chart.scales.x.min == null || chart.scales.x.max == null) showFull();
      else chart.redraw();
    });
  }

  function build(): void {
    chart?.destroy();
    chart = new uPlot(options(widthNow()), data as uPlot.AlignedData, el);
    bindPan(chart.over);
    const tip = document.createElement('div');
    tip.className = 'hv-tt';
    tip.style.display = 'none';
    chart.over.appendChild(tip);
    showFull();
    settle();
  }

  onMount(() => {
    build();
    observer = new ResizeObserver(() => {
      if (el.clientWidth) chart?.setSize({ width: el.clientWidth, height: chart.height });
    });
    observer.observe(el);
  });

  // Ny data med samme serier → kun data opdateres (ingen genopbygning — hurtigt ved live-opdatering)
  let signature = '';
  let span = 0;
  $effect(() => {
    const sig = series.map((s) => `${s.name}:${s.colorIndex}${s.dashed ? 'd' + s.color : ''}`).join('|') + unit + (theme.night ? ':n' : '');
    void series.map((s) => s.band);   // båndet kom/forsvandt (kilden skiftede) → tegn om
    void series.map((s) => s.synthetic?.size);   // udfyldning slået til/fra → tegn om og start/stop blink
    syncBlink();
    void xRange; // ny periode → effekten skal også køre
    if (!chart) return;
    const wanted = series.every((s) => s.isBool) && !expanded ? 160 : height;
    if (chart.height !== wanted) chart.setSize({ width: widthNow(), height: wanted });
    if (sig !== signature) {
      signature = sig;
      build();
    } else {
      chart.setData(data as uPlot.AlignedData, false);
      // Anden periodelængde valgt → zoom ud; samme periode (live-opdatering) → behold evt. zoom
      if (!zoomed || Math.abs(xRange[1] - xRange[0] - span) > 1) showFull();
      settle();
    }
    span = xRange[1] - xRange[0];
  });

  // Låst sammen: følg det fælles udsnit fra den graf brugeren flyttede
  $effect(() => {
    const v = view;
    if (!chart || !linked || !v) return;
    const cur = chart.scales.x;
    if (Math.abs((cur.min ?? 0) - v[0]) > 0.5 || Math.abs((cur.max ?? 0) - v[1]) > 0.5) chart.setScale('x', { min: v[0], max: v[1] });
  });

  // Skift af skillelinjer: tegn om
  $effect(() => {
    void divider;
    chart?.redraw();
  });

  // Nulstil visning: hele den valgte periode
  let seenReset = 0;
  $effect(() => {
    const n = resetTick;
    if (!chart || n === seenReset) return;
    seenReset = n;
    showFull();
  });

  onDestroy(() => {
    if (blinkTimer) clearInterval(blinkTimer);
    observer?.disconnect();
    chart?.destroy();
  });
</script>

<figure class="chart">
  <figcaption {title}>{title}</figcaption>
  {#if onclose}<button class="x" onclick={onclose} title="Fjern grafen fra visningen" aria-label="Fjern grafen: {title}">×</button>{/if}
  <div bind:this={el}></div>
</figure>

<style>
  .chart {
    margin: 0 0 1rem;
    background: var(--chart-bg);
    border: 1px solid var(--line);
    border-radius: var(--radius);
    padding: .5rem .5rem .25rem;
  }
  .chart { position: relative; }
  .x { position: absolute; top: .2rem; right: .35rem; z-index: 5; width: 1.6rem; height: 1.6rem; padding: 0; border: 0; background: transparent; font-size: 1.3rem; line-height: 1; color: var(--muted); cursor: pointer; border-radius: 4px; }
  .x:hover { background: var(--line); color: var(--text); }
  figcaption { padding-right: 2rem; font-weight: 600; font-size: .9rem; margin: 0 0 .25rem .25rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  :global(.u-over .hv-tt) { position: absolute; z-index: 10; pointer-events: none; background: rgba(31, 31, 29, .92); color: #fff; font-size: .8rem; line-height: 1.35;
    padding: .35rem .55rem; border-radius: 6px; white-space: nowrap; box-shadow: 0 2px 8px rgba(0, 0, 0, .25); }
  :global(.u-over .hv-tt-t) { font-weight: 600; margin-bottom: .15rem; color: #d6d5d0; }
  :global(.u-over .hv-tt i) { display: inline-block; width: 1.1em; height: 3px; margin-right: .4em; vertical-align: middle; border-radius: 1px; }
  :global(.u-legend) { font-size: .85rem; }
  /* Fast udtryk: aflæsningerne må ikke skifte bredde/højde, når markøren flyttes (ellers hopper legend og graf) */
  :global(.u-legend .u-series) { white-space: nowrap; }
  :global(.u-legend .u-series > th) { white-space: nowrap; }
  :global(.u-legend .u-value) {
    display: inline-block;
    min-width: 11ch;
    text-align: right;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  :global(.u-legend .u-series:first-child .u-value) { min-width: 19ch; }   /* tidsstempel: DD.MM.ÅÅÅÅ TT:mm:ss */
</style>
