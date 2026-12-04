// Meddelelser i Tegn (v4.20.1, v6.8.1): systemets beskeder samles i en boks i stedet for en gul bjælke over tegningen.
// Ren logik (formatering og filtrering) uddraget af DrawEditor (QA-6).
import type { Report } from './editorTypes';

export interface Msg { id: number; at: number; text: string; extra: string[]; warn: boolean; drawing: string | null }

/** Opgraderingen v5.1.0 (den gamle symbolmodel fjernet): symboler, der skal sættes op i guiden, står øverst i Meddelelser. */
export interface MigrationReport {
  at: number;
  converted: { drawing: string; element: string; name: string | null }[];
  manual: { drawing: string; element: string; name: string | null; reasons: string[] }[];
  removed_bindings: number;
}

/** Højst så mange meddelelser gemmes. */
export const MAX_MESSAGES = 60;

/** En lang liste af elementer: de første 8 og "+n flere". */
export const shortList = (xs: string[]): string => (xs.length > 8 ? `${xs.slice(0, 8).join(', ')} +${xs.length - 8} flere` : xs.join(', '));

export const clock = (t: number): string => new Date(t).toLocaleTimeString('da-DK', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

export const entries = (o: Record<string, number>): string => Object.entries(o).map(([k, v]) => `${k} ×${v}`).join(', ');

/** De ekstra linjer under en meddelelse om et gem: det der blev renset, og bindinger uden element. */
export function reportExtras(r: Report | null): string[] {
  const extra: string[] = [];
  if (r && (Object.keys(r.removed_elements).length || Object.keys(r.removed_attributes).length)) {
    extra.push(`Renset ved gem: ${entries(r.removed_elements)} ${entries(r.removed_attributes)}`);
  }
  if (r?.orphaned_bindings?.length) extra.push(`Bindinger uden element nu: ${shortList(r.orphaned_bindings)}`);
  return extra;
}

/** Nyeste først; de ældste droppes ved MAX_MESSAGES. */
export function addMessage(messages: Msg[], m: Msg): Msg[] {
  return [m, ...messages].slice(0, MAX_MESSAGES);
}

/** Kun den åbne tegnings meddelelser (og dem uden tegning) — eller alle, hvis `all`. */
export function visibleMessages(messages: Msg[], all: boolean, drawingId: string | null): Msg[] {
  return all ? messages : messages.filter((m) => m.drawing === null || m.drawing === drawingId);
}
