// Tjek forbindelser i Tegn (v4.18.0): markér, hvad der hænger fast i resten af tegningen (grønt) og hvad der har åbne ender (rødt).
// Kun visning. Uddraget af DrawEditor (QA-6); beregningerne er rene funktioner i connCheck.ts.
import { onDestroy } from 'svelte';
import { post } from '../api';
import { pairsToBind, type FixMove } from '../signalPath';
import { FIX_GAP, bindReminderCount, fullCheck, stackedOnlyMarks, type ConnSummary } from './connCheck';
import type { DrawSession } from './session.svelte';

export class ConnCheck {
  constructor(private readonly s: DrawSession) {}

  checkConn = $state(false);
  connSummary = $state<ConnSummary | null>(null);
  connMoves = $state<FixMove[]>([]);                      // rettelserne, det seneste tjek foreslår (til *Ret forbindelser*)
  connExempt = $state<Set<string>>(new Set());            // symboler, der er udeladt fra tjekket (data-hv-unused="*")
  // Flowberegningens beskeder i tjekket (v6.9.2): "✓ alt hænger sammen" skal også betyde, at flowet kan beregnes
  flowNotes = $state<string[]>([]);
  // Påmindelse ved Gem (v6.3.0): ubundne forbindelser på en tegning med en pumpe eller gemte forbindelser
  bindReminder = $state(0);
  private connTimer: ReturnType<typeof setTimeout> | undefined;
  private flowTimer: ReturnType<typeof setTimeout> | undefined;
  private flowGen = 0;

  get selAllExempt(): boolean {
    return this.s.selIds.length > 0 && this.s.selIds.every((id) => this.connExempt.has(id));
  }
  get connErrors(): number {
    return this.checkConn && this.connSummary ? this.connSummary.open + this.connSummary.isolated + this.connSummary.drift + this.connSummary.stacked.length + this.flowNotes.length : 0;
  }
  get connBadge(): string | number {
    return !this.checkConn || !this.connSummary ? '' : this.connErrors ? this.connErrors : '✓';
  }

  exemptSelected = (): void => {
    if (!this.s.ed || !this.s.selIds.length) return;
    const n = this.s.ed.exemptSymbols(this.s.selIds, !this.selAllExempt);
    this.s.info = n ? `${n} symbol${n === 1 ? '' : 'er'} ${this.selAllExempt ? 'tages med i' : 'udeladt fra'} tjekket af forbindelser. Det gemmes med tegningen (Gem kladde / Gem og udgiv).` : '';
  };

  fixConnectionsNow = (): void => {
    if (!this.s.ed) return;
    const r = this.s.ed.fixConnections(this.connMoves);
    this.s.info = r.fixed
      ? `${r.fixed} forbindelse${r.fixed === 1 ? '' : 'r'} rettet (fortryd med Ctrl+Z).${r.skipped ? ` ${r.skipped} åbne ender er for langt fra noget til at blive rettet automatisk.` : ''}`
      : `Ingen forbindelser at rette automatisk — de åbne ender ligger mere end ${FIX_GAP} enheder fra noget, de kan sættes fast i.`;
    // en bundet tegning holdes bundet: de ender, der nu sidder sammen, gemmes også (eget fortryd-trin)
    const g = r.fixed ? this.s.ed.connectionGraph() : null;
    if (g?.nodes.some((n) => n.links?.length)) this.s.ed.bindLinks(pairsToBind(g));
    this.s.inspectRev++;
  };

  /** Bind forbindelser (v5.3.0): gem det, der hænger sammen nu, som tegningens forbindelser. */
  bindNow = (): void => {
    const g = this.s.ed?.connectionGraph();
    if (!this.s.ed || !g) return;
    const r = this.s.ed.bindLinks(pairsToBind(g));
    this.s.info = r.links
      ? `${r.links} forbindelse${r.links === 1 ? '' : 'r'} er gemt i tegningen (${r.elements} elementer). De gælder for tjekket; gem tegningen for at beholde dem. Ctrl+Z fortryder.`
      : (r.elements ? 'Forbindelser til slettede elementer er ryddet op.' : 'Alle forbindelser er allerede gemt.');
    this.s.inspectRev++;
  };
  /** Er elementet bundet til tegningens forbindelser (v6.3.0, påmindelsen i guiden)? null = kan ikke ses. */
  isLinked = (id: string): boolean | null => {
    const g = this.s.ed?.connectionGraph();
    return g ? !!g.nodes.find((n) => n.id === id)?.links?.length : null;
  };

  checkBindReminder = (): void => {
    const g = this.s.ed?.connectionGraph();
    if (!g) return;
    this.bindReminder = bindReminderCount(g);
    if (this.bindReminder) this.s.msgs.msgOpen = true;
  };

  /** Tegningen er ændret (flyt, forbind, slet …): tjekket køres forfra efter et kort øjeblik. Kaldes ved oprettelsen af siden. */
  install(): void {
    $effect(() => {
      const on = this.checkConn;
      void this.s.inspectRev;
      clearTimeout(this.connTimer);
      if (!this.s.ready || !this.s.ed) return;
      if (!on) {
        this.connSummary = null;
        // v6.12.2 (Jan): symboler oven på hinanden vises også uden tjekket — det er netop dér, man ikke opdager det
        this.connTimer = setTimeout(() => {
          const g = this.s.ed?.connectionGraph();
          if (!g || this.checkConn) return;
          this.s.ed?.markConnections(stackedOnlyMarks(g));
        }, 300);
        return;
      }
      this.connTimer = setTimeout(() => {
        const g = this.s.ed?.connectionGraph();
        if (!g || !this.checkConn) return;
        const r = fullCheck(g);
        this.s.ed?.markConnections(r.marks);
        this.connMoves = r.moves;
        this.connExempt = r.exempt;
        this.connSummary = r.summary;
      }, 300);
    });
    onDestroy(() => clearTimeout(this.connTimer));
    // Samme beregning som Flow-vinduet og simulatoren (tegningen, som den ser ud nu), højst hvert 1,5 sekund efter en ændring.
    $effect(() => {
      const on = this.checkConn;
      const id = this.s.current?.id;
      void this.s.inspectRev;
      clearTimeout(this.flowTimer);
      if (!on || !this.s.ready || !this.s.ed || !id) { this.flowNotes = []; return; }
      this.flowTimer = setTimeout(async () => {
        const svg = this.s.ed?.previewSvg();     // v6.11.1: ikke getSvg() — den fravælger alt og afbrød et igangværende træk/drejning
        if (!svg || !this.checkConn) return;
        const gen = ++this.flowGen;
        try {
          const res = await post<{ notes: string[] }>(`/api/drawings/${encodeURIComponent(id)}/flow/preview`, { svg });
          if (gen === this.flowGen) this.flowNotes = res.notes ?? [];
        } catch (e) {
          if (!/optaget/i.test((e as Error).message)) console.error('Flowberegningen i tjekket fejlede', e);   // optaget (429): næste ændring
        }
      }, 1500);
    });
    onDestroy(() => clearTimeout(this.flowTimer));
  }
}
