// System › Notifikationer (v3.19.0): typer og hjælpefunktioner til formularen. Adresse, token og adgangskode er skriv-kun: serveren
// siger kun *om* de er sat, så felterne står tomme, og kun udfyldte felter sendes ved Gem.
export type Priority = 'high' | 'medium' | 'low';
export type Security = 'starttls' | 'ssl' | 'none';
export type Provider = 'smtp' | 'resend';

/** Eskalering (NY-4): et trin sendes, når alarmen stadig er ukvitteret `delay_min` minutter efter forrige trin (null = tagets svartid, ellers standard). */
export interface EscStep { delay_min: number | null; webhook: boolean; recipients: string[] }
export interface EscConfig {
  enabled: boolean; default_delay_min: number; on_clear: boolean; repeat_min: number; repeat_max: number; max_per_hour: number; steps: EscStep[];
}
export interface EscRecent { ts: number; step: number; kind: 'escalation' | 'clear'; alarms: number; channels: string[]; ok: boolean; error: string }
export interface EscStatus { alarms: number; messages: number; failed: number; deferred: number; clears: number; cancelled: number; waiting: number; problem: string; recent: EscRecent[] }
export const ESC_MAX_STEPS = 3;

export interface NotifyConfig {
  enabled: boolean; min_priority: Priority; on_clear: boolean; batch_s: number; escalation: EscConfig;
  webhook: { enabled: boolean; has_url: boolean; host: string; has_token: boolean };
  email: { enabled: boolean; provider: Provider; has_resend_key: boolean; host: string; port: number; security: Security; username: string; sender: string; recipients: string[]; has_password: boolean };
}
export interface Delivery { ts: number; channel: 'webhook' | 'email'; ok: boolean; attempts: number; alarms: number; error: string; test: boolean; escalation?: boolean }
export interface NotifyState {
  config: NotifyConfig; deliveries: Delivery[]; queued: number; sent: Record<string, number>; failed: Record<string, number>;
  dropped: number; failing: Record<string, string>; escalation_status: EscStatus | null;
  /** Hemmeligheder serveren har slettet, fordi adressen/serveren er ændret uden ny værdi (SIK-5): webhook_token, smtp_password. */
  secrets_cleared?: string[];
}

const CLEARED_TEXT: Record<string, string> = { webhook_token: 'webhook-token', smtp_password: 'SMTP-adgangskoden' };

/** Besked til brugeren om slettede hemmeligheder, eller '' hvis ingen. */
export function clearedMessage(cleared: string[] | undefined): string {
  if (!cleared?.length) return '';
  const names = cleared.map((c) => CLEARED_TEXT[c] ?? c).join(' og ');
  return `Gemt — men ${names} er slettet, fordi adressen/serveren er ændret. Indtast ${cleared.length > 1 ? 'dem' : 'den'} igen.`;
}
export interface TestResults { results: Record<string, { ok: boolean; attempts: number; error: string }> }

/** Et trin i formularen: ventetiden som tekst ('' = tagets svartid/standard) og modtagerne som tekst (en pr. linje eller adskilt af komma). */
export interface EscStepForm { delay: string; webhook: boolean; recipients: string }

export interface Form {
  enabled: boolean; min_priority: Priority; on_clear: boolean; batch_s: number;
  esc_enabled: boolean; esc_default_delay: number; esc_on_clear: boolean; esc_repeat_min: number; esc_repeat_max: number; esc_max_per_hour: number;
  esc_steps: EscStepForm[];
  wh_enabled: boolean; wh_url: string; wh_token: string; clear_url: boolean; clear_token: boolean;
  em_enabled: boolean; em_provider: Provider; em_resend_key: string; clear_resend_key: boolean; em_host: string; em_port: number; em_security: Security; em_username: string; em_sender: string;
  em_recipients: string; em_password: string; clear_password: boolean;
}

export const PRIORITY_TEXT: Record<Priority, string> = { high: 'Kun høj prioritet', medium: 'Medium og højere', low: 'Alle alarmer' };
export const SECURITY_TEXT: Record<Security, string> = { starttls: 'STARTTLS (port 587)', ssl: 'SSL/TLS (port 465)', none: 'Ingen (kun lokalt netværk)' };

/** "a@b.dk, c@d.dk; e@f.dk" eller én pr. linje → liste (tomme udelades). */
export function parseRecipients(text: string): string[] {
  return text.split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
}

export function formFrom(c: NotifyConfig): Form {
  const e = c.escalation;
  return {
    enabled: c.enabled, min_priority: c.min_priority, on_clear: c.on_clear, batch_s: c.batch_s,
    esc_enabled: e.enabled, esc_default_delay: e.default_delay_min, esc_on_clear: e.on_clear, esc_repeat_min: e.repeat_min,
    esc_repeat_max: e.repeat_max, esc_max_per_hour: e.max_per_hour,
    esc_steps: e.steps.map((st) => ({ delay: st.delay_min === null ? '' : String(st.delay_min), webhook: st.webhook, recipients: st.recipients.join('\n') })),
    wh_enabled: c.webhook.enabled, wh_url: '', wh_token: '', clear_url: false, clear_token: false,
    em_enabled: c.email.enabled, em_provider: c.email.provider, em_resend_key: '', clear_resend_key: false, em_host: c.email.host, em_port: c.email.port, em_security: c.email.security,
    em_username: c.email.username, em_sender: c.email.sender, em_recipients: c.email.recipients.join('\n'),
    em_password: '', clear_password: false,
  };
}

/** PUT-kroppen: alle almindelige felter; hemmeligheder kun når de er udfyldt (eller eksplicit fjernes). */
export function buildBody(f: Form): Record<string, unknown> {
  const webhook: Record<string, unknown> = { enabled: f.wh_enabled };
  if (f.wh_url.trim()) webhook.url = f.wh_url.trim();
  if (f.wh_token.trim()) webhook.token = f.wh_token.trim();
  if (f.clear_url) webhook.clear_url = true;
  if (f.clear_token) webhook.clear_token = true;
  const email: Record<string, unknown> = {
    enabled: f.em_enabled, provider: f.em_provider, host: f.em_host.trim(), port: Number(f.em_port), security: f.em_security,
    username: f.em_username.trim(), sender: f.em_sender.trim(), recipients: parseRecipients(f.em_recipients),
  };
  if (f.em_password) email.password = f.em_password;
  if (f.clear_password) email.clear_password = true;
  if (f.em_resend_key.trim()) email.resend_key = f.em_resend_key.trim();
  if (f.clear_resend_key) email.clear_resend_key = true;
  const escalation = {
    enabled: f.esc_enabled, default_delay_min: Number(f.esc_default_delay), on_clear: f.esc_on_clear, repeat_min: Number(f.esc_repeat_min),
    repeat_max: Number(f.esc_repeat_max), max_per_hour: Number(f.esc_max_per_hour),
    steps: f.esc_steps.map((st) => ({ delay_min: st.delay.trim() === '' ? null : Number(st.delay), webhook: st.webhook, recipients: parseRecipients(st.recipients) })),
  };
  return { enabled: f.enabled, min_priority: f.min_priority, on_clear: f.on_clear, batch_s: Number(f.batch_s), webhook, email, escalation };
}

/** Et nyt, tomt trin (tagets svartid, webhook) — højst ESC_MAX_STEPS. */
export function addStep(steps: EscStepForm[]): EscStepForm[] {
  return steps.length >= ESC_MAX_STEPS ? steps : [...steps, { delay: '', webhook: true, recipients: '' }];
}

export function removeStep(steps: EscStepForm[], index: number): EscStepForm[] {
  return steps.filter((_, i) => i !== index);
}

/** Når trin `index` sendes, i ord: "5 min efter at alarmen er rejst" / "tagets svartid (ellers 15 min) efter trin 1". */
export function describeDelay(step: EscStepForm, index: number, defaultMin: number): string {
  const d = step.delay.trim();
  const base = d === '' ? `tagets svartid (ellers ${defaultMin} min)` : `${d} min`;
  return `${base} ${index === 0 ? 'efter at alarmen er rejst' : `efter trin ${index}`}`;
}

/** Hvem et trin sender til, i ord ("webhook · 2 e-mailadresser"), eller "ingen modtager". */
export function describeTargets(step: EscStepForm): string {
  const n = parseRecipients(step.recipients).length;
  const parts = [step.webhook ? 'webhook' : '', n ? `${n} e-mailadresse${n === 1 ? '' : 'r'}` : ''].filter(Boolean);
  return parts.length ? parts.join(' · ') : 'ingen modtager';
}

export const PROVIDER_TEXT: Record<Provider, string> = { smtp: 'SMTP-server', resend: 'Resend (API)' };
export const CHANNEL_TEXT: Record<string, string> = { webhook: 'Webhook', email: 'E-mail' };

/** Et helt tal i [lo, hi]? Tomt, NaN, brøker og tekst afvises (Number('') er 0 og Number('abc') er NaN — begge må aldrig nå serveren som tal). */
function wholeIn(v: unknown, lo: number, hi: number): boolean {
  if (typeof v === 'string' && v.trim() === '') return false;
  const n = Number(v);
  return Number.isInteger(n) && n >= lo && n <= hi;
}

/** Første fejl i formularens tal (på dansk, med feltets navn), ellers null — kontrolleres før Gem, så en tom/ugyldig værdi ikke bliver NaN/0. */
export function validateForm(f: Form): string | null {
  const bs = Number(f.batch_s);
  if (typeof f.batch_s === 'string' && String(f.batch_s).trim() === '' || !Number.isFinite(bs) || bs < 5 || bs > 300) return 'Samletid skal være et tal mellem 5 og 300 sekunder';
  if (!wholeIn(f.em_port, 1, 65535)) return 'SMTP-port skal være et helt tal mellem 1 og 65535';
  if (!wholeIn(f.esc_default_delay, 1, 1440)) return 'Standardventetiden skal være et helt antal minutter mellem 1 og 1440';
  if (!wholeIn(f.esc_repeat_min, 0, 1440)) return 'Gentagelsen skal være et helt antal minutter mellem 0 og 1440';
  if (!wholeIn(f.esc_repeat_max, 1, 10)) return 'Antal gentagelser skal være et helt tal mellem 1 og 10';
  if (!wholeIn(f.esc_max_per_hour, 1, 200)) return 'Loftet pr. time skal være et helt tal mellem 1 og 200';
  for (const [i, st] of f.esc_steps.entries()) {
    if (st.delay.trim() !== '' && !wholeIn(st.delay, 1, 1440)) return `Ventetiden i trin ${i + 1} skal være tom (tagets svartid) eller et helt antal minutter mellem 1 og 1440`;
  }
  return null;
}
