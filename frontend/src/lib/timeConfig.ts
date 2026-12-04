// System › Konfiguration › Tid (TID-3): typer og rene hjælpere (formatering, lister, tekster). Ingen DOM, ingen netværk.

export interface TimeSource { mode: string; state: string; address: string; stratum: number | null; reach: number | null; last_rx_s: number | null; offset_s: number | null }
export interface TimeTracking { ref: string; ref_id: string; stratum: number | null; offset_s: number | null; last_offset_s: number | null;
  leap: string; synced: boolean; local: boolean; update_interval_s: number | null }
export interface TimeServer {
  ts: number; age_s: number | null; fresh: boolean; chrony_installed: boolean; chrony_active: boolean; tracking: TimeTracking | null;
  sources: TimeSource[]; clients: number | null; ntp_packets: number | null; serving: boolean; firewall: 'none' | 'ufw' | 'nftables';
  ntp_synchronized: boolean | null; timezone: string | null; timesyncd_active: boolean;
  dropin: { allow: number; servers: number; local: boolean } | null;
  conf_disabled?: number; effective_sources?: string[];
}
export interface TimeConfigValues { servers: string[]; only_servers: boolean; serve: boolean; allow: string[]; emergency: boolean; timezone: string }
export interface TimeApply { state: 'idle' | 'queued' | 'running' | 'applied' | 'failed' | 'stalled'; message: string; busy: boolean;
  chrony: string; timezone: string; by: string; ts: number | null }
export interface TimeClockInfo { state: string; synced_once: boolean; tz_scada: string; tz_os: string | null; tz_saved: string | null; tz_env: string | null;
  tz_wanted: string; has_rtc: boolean; rtc_ack_needed: boolean; restart_needed: boolean; tz_mismatch: boolean; now: number }
export interface PlcNtp { enabled: boolean; server: string; timezone: string; sync_interval_min: number | null }
export interface PlcClock {
  state: 'ok' | 'unsupported'; message: string; ntp?: PlcNtp; synced?: boolean; sync_count?: number | null; error_count?: number | null;
  offset_s?: number | null; offset_discarded?: boolean; last_sync_age_s?: number | null; rtt_s?: number; local_time?: string; checked_at: number; stale: boolean;
}
export interface TimePlcRow {
  key: string; name: string; enabled: boolean; running: boolean; base_url: string; subnet_hint: string; clock: PlcClock | null;
  scada_address: string; address_source: 'given' | 'derived' | ''; can_use_scada: boolean; why_not: string;
}
export interface TimeStatus {
  enabled: boolean; config: TimeConfigValues & { request_id: string; requested_at: number }; scada_address: string; apply: TimeApply; server: TimeServer | null;
  clock: TimeClockInfo; alarm: { enabled: boolean; drift_s: number }; public_nets: string[]; only_lost: boolean; plcs: TimePlcRow[]; plc_poll_s: number;
}
export interface PlcNtpChange { old: PlcNtp; new: PlcNtp; persisted: boolean; verified: boolean; unchanged?: boolean; warning: string }
export interface PlcBulkResult extends Partial<PlcNtpChange> { key: string; ok: boolean; skipped: boolean; message: string }

/** Liste fra et tekstfelt: adskilt af komma, semikolon, mellemrum eller linjeskift; tomme poster udelades, dubletter fjernes (rækkefølgen bevares). */
export function parseList(text: string): string[] {
  const out: string[] = [];
  for (const item of text.split(/[\s,;]+/)) if (item && !out.includes(item)) out.push(item);
  return out;
}

const SIGN_MINUS = '−';

/** Afvigelse i sekunder med fortegn og dansk decimalkomma: "+0,4 s", "−29,6 s". null → "—". */
export function fmtOffsetS(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s)) return '—';
  const abs = Math.abs(s);
  const text = abs >= 100 ? abs.toFixed(0) : abs.toFixed(1);
  return `${s < 0 ? SIGN_MINUS : '+'}${text.replace('.', ',')} s`;
}

/** Maskinens afvigelse fra tidskilden i millisekunder (chrony måler i µs): "+0,3 ms", "−12 ms", over 1 s i sekunder. */
export function fmtOffsetMs(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s)) return '—';
  const abs = Math.abs(s);
  if (abs >= 1) return fmtOffsetS(s);
  const ms = abs * 1000;
  const text = ms >= 100 ? ms.toFixed(0) : ms.toFixed(1);
  return `${s < 0 ? SIGN_MINUS : '+'}${text.replace('.', ',')} ms`;
}

/** "12 s", "5 min", "3,2 t", "2,0 døgn". null → "—". */
export function fmtAge(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s) || s < 0) return '—';
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 172800) return `${(s / 3600).toFixed(1).replace('.', ',')} t`;
  return `${(s / 86400).toFixed(1).replace('.', ',')} døgn`;
}

/** Hvordan en PLC's ur ser ud i tabellen: 'ok' (synkroniseret og inden for grænsen), 'warn', 'off' (NTP slået fra) eller 'unknown' (ikke målt). */
export function plcClockLevel(clock: PlcClock | null, driftS: number): 'ok' | 'warn' | 'off' | 'unknown' {
  if (!clock || clock.state !== 'ok' || !clock.ntp) return 'unknown';
  if (!clock.ntp.enabled) return 'off';
  if (!clock.synced) return 'warn';
  if (clock.offset_s !== null && clock.offset_s !== undefined && Math.abs(clock.offset_s) > driftS) return 'warn';
  return 'ok';
}

export function plcClockText(clock: PlcClock | null): string {
  if (!clock) return 'ikke målt';
  if (clock.state === 'unsupported') return 'firmwaren har ikke /api/ntp';
  if (!clock.ntp?.enabled) return 'NTP slået fra';
  return clock.synced ? 'synkroniseret' : 'ikke synkroniseret';
}

export const APPLY_TEXT: Record<string, string> = {
  idle: '', queued: 'Bestilt — venter på hjælperen …', running: 'Anvender …', applied: 'Anvendt', failed: 'Mislykkedes', stalled: 'Hjælperen svarer ikke',
};

/** Er formularen ændret i forhold til den gemte opsætning? (rækkefølgen af servere og net tæller ikke) */
export function configDirty(a: TimeConfigValues, b: TimeConfigValues): boolean {
  const same = (x: string[], y: string[]): boolean => x.length === y.length && [...x].sort().join('\n') === [...y].sort().join('\n');
  return !same(a.servers, b.servers) || a.only_servers !== b.only_servers || a.serve !== b.serve || !same(a.allow, b.allow) || a.emergency !== b.emergency || a.timezone !== b.timezone;
}

/** Kan 'Sæt tilbage' bruges? PLC'ens gamle opsætning skal have en server og en tidszone (en tom kan PLC'en ikke få skrevet tilbage). */
export function canRestore(old: PlcNtp | undefined): boolean {
  return !!old && old.server.trim() !== '' && old.timezone.trim() !== '' && old.sync_interval_min !== null && old.sync_interval_min >= 1;
}

/** Net at foreslå til "tilbyd tid": PLC'ernes /24-net, som ikke allerede er med, uden dubletter. */
export function suggestNets(plcs: Pick<TimePlcRow, 'subnet_hint'>[], current: string[]): string[] {
  const out: string[] = [];
  for (const p of plcs) if (p.subnet_hint && !current.includes(p.subnet_hint) && !out.includes(p.subnet_hint)) out.push(p.subnet_hint);
  return out;
}

/** Hvilken adresse PLC'erne får som NTP-server, og hvorfra: den angivne (ét fælles svar) eller den udledte pr. PLC. Tom liste, hvis ingen PLC kan bruges endnu. */
export function addressUsage(given: string, plcs: Pick<TimePlcRow, 'name' | 'scada_address'>[]): string {
  if (given) return `Bruges til alle PLC'er: ${given} (angivet)`;
  const derived = plcs.filter((p) => p.scada_address).map((p) => `${p.name}: ${p.scada_address}`);
  return derived.length ? `Udledt af SCADA (ruten til hver PLC): ${derived.join(', ')}` : 'Udledes af SCADA, når en PLC kan nås (ruten til PLC\'en)';
}

/** Er adressefeltet ændret i forhold til den gemte? (blanktegn og store/små bogstaver tæller ikke) */
export function addressDirty(field: string, saved: string): boolean {
  return field.trim().toLowerCase() !== saved;
}

/** Teksten i bekræftelsesdialogen før en PLC's NTP-opsætning skrives: hvad der er nu → hvad der skrives. */
export function confirmUseScada(name: string, old: PlcNtp | undefined, next: { server: string; timezone: string; interval: number; source?: string }, persist: boolean): string {
  const now = old ? `${old.enabled ? 'NTP til' : 'NTP fra'}, server ${old.server || '—'}, tidszone ${old.timezone || '—'}, hver ${old.sync_interval_min ?? '—'}. min` : 'ukendt (ikke målt)';
  return `Lad ${name} hente tid fra SCADA?\n\nNu: ${now}\nBliver: NTP til, server ${next.server}${next.source === 'given' ? ' (angivet adresse)' : ''}, tidszone ${next.timezone}, hver ${next.interval}. min\n\n`
    + 'Ændringen anvendes straks på PLC\'en. Den nuværende opsætning vises bagefter, så den kan sættes tilbage.'
    + (persist ? '\n\nOpsætningen gemmes også varigt på PLC\'en (PLC\'ens "save" gemmer hele dens konfiguration, også andre ændringer, der endnu kun ligger i dens hukommelse).' : '\n\nOpsætningen gemmes IKKE varigt: den går tabt ved en genstart af PLC\'en.');
}

/** Resumé af en samlet kørsel: "2 ændret, 1 uændret, 1 sprunget over". */
export function bulkSummary(results: PlcBulkResult[]): string {
  const changed = results.filter((r) => r.ok && !r.unchanged).length;
  const same = results.filter((r) => r.ok && r.unchanged).length;
  const skipped = results.filter((r) => !r.ok && r.skipped).length;
  const failed = results.filter((r) => !r.ok && !r.skipped).length;
  return [changed && `${changed} ændret`, same && `${same} uændret`, skipped && `${skipped} sprunget over`, failed && `${failed} fejlede`].filter(Boolean).join(', ') || 'ingen PLC\'er';
}
