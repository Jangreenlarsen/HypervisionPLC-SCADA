// Meddelelser i Tegn (v4.20.1, v6.8.1): systemets beskeder samles i en boks, som man åbner fra topmenuen — som alarmklokken.
// Hver meddelelse hører til en tegning, og kun den åbne tegnings vises (resten kan slås til). Uddraget af DrawEditor (QA-6).
import { onMount, untrack } from 'svelte';
import { ask as askUser } from '../ask';
import { del, get } from '../api';
import { addMessage, reportExtras, shortList, visibleMessages, type Msg, type MigrationReport } from './messages';
import type { DrawSession } from './session.svelte';

export class MessageCenter {
  constructor(private readonly s: DrawSession) {}

  messages = $state<Msg[]>([]);
  msgAll = $state(false);
  unread = $state(0);
  msgOpen = $state(false);
  private msgSeq = 0;
  get shownMessages(): Msg[] {
    return visibleMessages(this.messages, this.msgAll, this.s.current?.id ?? null);
  }
  get hiddenMessages(): number {
    return this.messages.length - this.shownMessages.length;
  }
  /** Antal på klokken: nye meddelelser plus de faste (dublet-navne, opgraderingsrapport, påmindelse om binding). */
  get badge(): number {
    return this.unread + (this.s.dupNames.length ? 1 : 0) + (this.migration?.manual.length ? 1 : 0) + (this.s.conn.bindReminder ? 1 : 0);
  }
  get hot(): boolean {
    return this.unread > 0 || this.s.dupNames.length > 0 || !!this.migration?.manual.length || this.s.conn.bindReminder > 0;
  }
  clearShown = (): void => {
    const gone = new Set(this.shownMessages.map((m) => m.id));
    this.messages = this.messages.filter((m) => !gone.has(m.id));
  };

  // Gamle symbolopsætninger (v6.8.6, Jan: "der er stadig noget som ikke stemmer med meddelelse blok her"): opsætninger fra guiden
  // på elementer, der ikke længere er i den udgivne tegning (rester fra tidligere versioner). Én fast besked pr. tegning med
  // "Fjern dem …" (bekræftes) og et link til Bindinger. Hentes ved skift af tegning, efter gem og når guiden lukkes.
  orphans = $state<string[]>([]);
  orphanRev = $state(0);
  orphanOpen = $state(false);
  orphanBusy = $state(false);
  private orphanGen = 0;
  removeOrphanCfgs = async (): Promise<void> => {
    const id = this.s.current?.id;
    if (!id || !this.orphans.length) return;
    const list = [...this.orphans];
    if (!(await askUser(`Fjern de ${list.length} gamle symbolopsætninger (${shortList(list)})? De hører til elementer, der ikke længere er i tegningen. Det kan ikke fortrydes.`, { ok: 'Fjern dem', danger: true }))) return;
    this.orphanBusy = true;
    let done = 0;
    try {
      for (const el of list) {
        await del(`/api/drawings/${encodeURIComponent(id)}/symbols/${encodeURIComponent(el)}/config`);
        done++;
      }
      this.s.info = `${done} gamle symbolopsætning${done === 1 ? '' : 'er'} er fjernet.`;
    } catch (e) {
      this.s.error = `${done} af ${list.length} er fjernet — resten kunne ikke fjernes: ${(e as Error).message}`;
    } finally {
      this.orphanBusy = false;
      this.orphanRev++;
    }
  };

  // Opgraderingen v5.1.0 (den gamle symbolmodel fjernet): symboler, der skal sættes op i guiden, står øverst i Meddelelser
  migration = $state<MigrationReport | null>(null);
  clearMigration = async (): Promise<void> => {
    try {
      await del('/api/symbol-migration');
      this.migration = null;
    } catch (e) {
      this.s.error = (e as Error).message;
    }
  };

  /** Hentning af gamle opsætninger, omdannelse af `info` til meddelelser og opgraderingsrapporten. Kaldes ved oprettelsen af siden. */
  install(): void {
    $effect(() => {
      const id = this.s.current?.id;
      void this.s.treeRev; void this.orphanRev;
      if (!id) { this.orphans = []; return; }
      const gen = ++this.orphanGen;
      get<{ element: string }[]>(`/api/drawings/${encodeURIComponent(id)}/symbols-orphaned`)
        .then((rows) => { if (gen === this.orphanGen) this.orphans = rows.map((o) => o.element); })
        .catch((e) => { if (gen === this.orphanGen) { this.orphans = []; console.error('Gamle symbolopsætninger kunne ikke hentes', e); } });
    });
    $effect(() => {
      const text = this.s.info;
      if (!text) return;
      untrack(() => {
        const r = this.s.report;
        // v6.8.6: gamle symbolopsætninger står som én fast besked pr. tegning (orphans) — ikke under hvert gem
        const warn = false;
        if (r) this.orphanRev++;
        // rapporten hører kun til det gem, der lavede den — ikke til de næste meddelelser (før blev den gentaget under hver)
        this.s.report = null;
        this.messages = addMessage(this.messages, { id: ++this.msgSeq, at: Date.now(), text, extra: reportExtras(r), warn, drawing: this.s.current?.id ?? null });
        this.unread++;
        if (warn) this.msgOpen = true;
        this.s.info = '';
      });
    });
    onMount(async () => {
      try {
        this.migration = await get<MigrationReport | null>('/api/symbol-migration');
      } catch {
        this.migration = null;     // (kun teknikere; uden rapport vises intet)
      }
    });
  }
}
