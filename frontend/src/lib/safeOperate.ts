// Sikker betjening på Overview (BET-1..3, analysen 2026-11-29): rene hjælpefunktioner, så reglerne kan testes uden komponenten.
import type { LiveValue } from './api';

/** Enter sender kun fra dialogens inputfelt. På en knap (Annullér, Tilbage, Bekræft …) gør browseren selv, hvad knappen siger
 *  (klik) — vinduets Enter-håndtering må ikke også sende, ellers sender Enter på *Annullér* kommandoen (F-02). Holdes Enter nede
 *  (`repeat`) eller bruges et IME (`isComposing`), sendes der ikke. */
export function enterSubmits(e: { key: string; repeat?: boolean; isComposing?: boolean; target: EventTarget | null }): boolean {
  if (e.key !== 'Enter' || e.repeat || e.isComposing) return false;
  const t = e.target as { tagName?: string; type?: string; closest?: (sel: string) => unknown } | null;
  if (!t || typeof t.tagName !== 'string' || t.tagName.toUpperCase() !== 'INPUT') return false;
  if (t.type === 'checkbox' || t.type === 'radio' || t.type === 'button' || t.type === 'submit') return false;
  return !!t.closest?.('[role="dialog"]');
}

const QUALITY_TXT: Record<string, string> = {
  comm_error: 'kommunikationen med PLC\'en er fejlet — værdien er ikke frisk',
  bad: 'værdien kan ikke læses fra PLC\'en',
  unknown: 'der er endnu ingen værdi',
};

/** Tabt forbindelse til SCADA-serveren (WebSocket): værdierne på skærmen er ikke længere opdaterede. '' = forbindelsen er oppe. */
export function connectionBlock(connected: boolean): string {
  return connected ? '' : 'Forbindelsen til SCADA-serveren er afbrudt — betjening er spærret, til den er genoprettet.';
}

/** Hvorfor betjening er spærret lige nu ('' = ikke spærret): tabt forbindelse til SCADA-serveren, eller værdien er ikke frisk
 *  (dårlig/ukendt kvalitet eller mangler). Serveren afviser det samme (toggle med `expected`, symboler), men her ser operatøren
 *  hvorfor, før der trykkes. */
export function operateBlock(connected: boolean, live: LiveValue | undefined): string {
  if (!connected) return connectionBlock(connected);
  if (!live || live.quality === undefined) return 'Betjening er spærret: der er endnu ingen værdi.';
  if (live.quality !== 'good') return `Betjening er spærret: ${QUALITY_TXT[live.quality] ?? `kvaliteten er ${live.quality}`}.`;
  if (live.value === null || live.value === undefined) return 'Betjening er spærret: der er endnu ingen værdi.';
  return '';
}

/** Spærringen for en klik-handling på et tag. En puls (fx "nulstil fejl") kræver kun forbindelsen — den skal kunne gives, også når
 *  læsningen af tagget er dårlig; toggle, skriv, vælg position og setpunkt kræver også en frisk værdi (de bygger på det viste). */
export function bindingBlock(anim: string, connected: boolean, live: LiveValue | undefined): string {
  return anim === 'click:pulse' ? connectionBlock(connected) : operateBlock(connected, live);
}

/** Den værdi klienten sender som `expected` ved toggle: det operatøren så (til/fra eller tal). null = ukendt → må ikke sendes. */
export function expectedOf(live: LiveValue | undefined): boolean | number | null {
  const v = live?.value;
  return typeof v === 'boolean' || (typeof v === 'number' && Number.isFinite(v)) ? v : null;
}

/** Hvor længe en afventende kommando spærrer yderligere klik, hvis svaret udebliver (så en hængende forbindelse ikke låser symbolet). */
export const SEND_TIMEOUT_MS = 30_000;

/** Spærre pr. symbol/handling, mens en kommando afventer svar (F-03): dobbeltklik giver ikke dobbelt toggle/puls. */
export interface SendGuard {
  /** → token, eller null hvis en kommando for nøglen stadig afventer. */
  begin(key: string): number | null;
  /** Frigiv — kun hvis `token` stadig er den aktuelle (en udløbet spærre må ikke frigive en nyere). */
  end(key: string, token: number): void;
  busy(key: string): boolean;
}

export function createSendGuard(now: () => number = Date.now, timeoutMs: number = SEND_TIMEOUT_MS): SendGuard {
  const active = new Map<string, { token: number; at: number }>();
  let next = 1;
  const busy = (key: string): boolean => {
    const a = active.get(key);
    if (!a) return false;
    if (now() - a.at >= timeoutMs) {
      active.delete(key);
      return false;
    }
    return true;
  };
  return {
    busy,
    begin(key) {
      if (busy(key)) return null;
      const token = next++;
      active.set(key, { token, at: now() });
      return token;
    },
    end(key, token) {
      if (active.get(key)?.token === token) active.delete(key);
    },
  };
}

/** Den sidst bestilte position ved trinvis betjening (venstre/højre-tryk). */
export interface LastStep { element: string; from: number | null; to: number; ts: number }

/** Hurtige tryk, før PLC'en har meldt tilbage, tæller videre fra den sidst bestilte position — men kun så længe visningen stadig står
 *  på udgangspositionen (`from`). Står den på den bestilte (`to`) er der intet at tælle videre fra, og står den på en TREDJE position,
 *  har PLC'en selv flyttet sig: så regnes der fra det viste. → positionen at regne fra, eller null (brug den viste). */
export function recentStep(last: LastStep | null, element: string, shown: number | null, now: number, windowMs = 4000): number | null {
  if (!last || last.element !== element || now - last.ts >= windowMs) return null;
  if (shown === last.to || shown !== last.from) return null;
  return last.to;
}
