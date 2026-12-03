// Kontrollen før bekræftelse af en netværksændring (DRI-10): root-hjælperen tjekker det NYE netværk, før brugeren skal bekræfte
// (gateway i subnettet, ARP-svar fra gatewayen, PLC'ernes nåbarhed). Rene funktioner: tekster og reglen om det aktive valg.

export interface NetChecks {
  ok: boolean;
  problems: string[];
  gateway: string;
  gateway_source: string;
  in_subnet: string;
  arp: string;
  plcs: { endpoint: string; ok: boolean; names: string[] }[];
  unchecked?: string[];   // PLC'er, hvis adresse ikke kunne kontrolleres (IPv6, ugyldig adresse, over loftet)
}

export interface CheckLine { ok: boolean | null; text: string }

/** Én linje pr. kontrol: ok=true/false, eller null hvis den ikke kunne udføres (fx ingen gateway). */
export function checkLines(c: NetChecks): CheckLine[] {
  const lines: CheckLine[] = [];
  const src = c.gateway_source === 'dhcp' ? ' (fra DHCP)' : '';
  if (!c.gateway) lines.push({ ok: null, text: 'Ingen gateway — kun det lokale subnet kan nås' });
  else {
    if (c.in_subnet === 'ok') lines.push({ ok: true, text: `Gatewayen ${c.gateway} ligger i subnettet` });
    else if (c.in_subnet === 'fail') lines.push({ ok: false, text: `Gatewayen ${c.gateway} ligger IKKE i subnettet` });
    if (c.arp === 'ok') lines.push({ ok: true, text: `Gatewayen ${c.gateway}${src} svarer på ARP` });
    else if (c.arp === 'fail') lines.push({ ok: false, text: `Gatewayen ${c.gateway}${src} svarer IKKE på ARP` });
  }
  for (const p of c.plcs) {
    const who = p.names.length ? `${p.names.join(', ')} (${p.endpoint})` : p.endpoint;
    lines.push({ ok: p.ok, text: p.ok ? `${who} kan nås` : `${who} kan IKKE nås` });
  }
  const un = c.unchecked ?? [];
  if (un.length) lines.push({ ok: null, text: `${un.length} ${un.length === 1 ? 'PLC' : "PLC'er"} kunne ikke kontrolleres (${un.join(', ')}) — tjek forbindelsen selv` });
  else if (!c.plcs.length) lines.push({ ok: null, text: 'Ingen aktiverede PLC\'er at tjekke' });
  return lines;
}

/** Kræver bekræftelsen et aktivt valg ("bekræft alligevel")? Kun når kontrollen fandt et problem. Mangler kontrollen, kræves intet. */
export function needsAck(c: NetChecks | null | undefined): boolean {
  return !!c && !c.ok;
}

/** Kroppen til POST …/network/confirm: kun et udtrykkeligt valg sender `override`. */
export function confirmBody(c: NetChecks | null | undefined, ack: boolean): { override: true } | undefined {
  return needsAck(c) && ack ? { override: true } : undefined;
}
