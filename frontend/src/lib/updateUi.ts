// OTA-opdatering (System › Opdatering): ren logik til siden — testet i updateUi.test.ts.

export interface Version { version: string; build: string }
export type Relation = 'newer' | 'same' | 'older' | 'unknown';
export type UpdateState = 'idle' | 'queued' | 'applying' | 'done' | 'failed' | 'rolled_back' | 'stalled';

export interface Staged extends Version {
  sha256: string; size: number; files: number; relation: Relation; uploaded_by: string; uploaded_at: number;
  /** SIK-4: true = signeret af udgiveren; false = usigneret (kun tilladt, fordi root har sat allow-unsigned); mangler = ældre version */
  signed?: boolean | null; signature_key?: string | null; signature_fingerprint?: string | null;
}
export interface PublisherKey { name: string; fingerprint: string }
export interface LastRun { state: string; message: string; from: string; to: string; by: string; ts: number; backup?: string }
export interface UpdateStatus {
  enabled: boolean; current: Version; staged: Staged | null; state: UpdateState; last: LastRun | null; busy: boolean; log: string[];
  /** Udgiverens offentlige nøgler på serveren og en evt. tilladelse til én usigneret opdatering (udløb, Unix-tid) */
  keys?: PublisherKey[]; unsigned_allowed_until?: number | null; unsigned_allowed_sha256?: string | null;
}

export const RELATION_TEXT: Record<Relation, string> = {
  newer: 'Nyere end den installerede', same: 'Samme version som den installerede', older: 'Ældre end den installerede', unknown: 'Kan ikke sammenlignes',
};

/** Kan pakken installeres? Ældre versioner afvises (databasen kan være opgraderet); samme version kræver en ekstra bekræftelse. */
export function canInstall(s: UpdateStatus | null, reinstallConfirmed: boolean): boolean {
  if (!s || !s.enabled || s.busy || !s.staged) return false;
  if (s.staged.relation === 'older') return false;
  if (s.staged.relation === 'same') return reinstallConfirmed;
  return true;
}

/** Teksten under overskriften for den seneste kørsel — og om den er en succes, en tilbagerulning eller en fejl. */
export function resultOf(last: LastRun | null): { kind: 'ok' | 'warn' | 'error'; text: string } | null {
  if (!last) return null;
  const route = `${last.from} → ${last.to}`;
  switch (last.state) {
    case 'done': return { kind: 'ok', text: `Opdateret ${route}. ${last.message}` };
    case 'rolled_back': return { kind: 'warn', text: `Opdateringen ${route} blev rullet tilbage: ${last.message}` };
    case 'failed': return { kind: 'error', text: `Opdateringen ${route} mislykkedes: ${last.message}` };
    default: return null;
  }
}

/** Fremdrift mens en opdatering kører: serveren genstarter undervejs, så fejlede kald er en del af forløbet. */
export function progressText(s: UpdateStatus | null, unreachable: boolean): string {
  if (unreachable) return 'Serveren genstarter … (siden prøver igen automatisk)';
  if (!s) return 'Henter status …';
  if (s.state === 'stalled') return 'Opdateringen ser ud til at være gået i stå — se loggen nedenfor';
  if (s.busy) return s.last?.message || 'Opdateringen er sat i gang …';
  return '';
}

/** Er forløbet slut? Slut = en endelig tilstand fra hjælperen, efter at vi selv har startet den. */
export function isFinished(s: UpdateStatus | null, startedAt: number): boolean {
  if (!s || s.busy) return false;
  const last = s.last;
  return !!last && ['done', 'failed', 'rolled_back'].includes(last.state) && last.ts >= startedAt - 5;
}

export const fmtSize = (bytes: number): string => (bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} kB`);

/** Nyeste udgivelse på GitHub (GET /api/system/update/github). `signed`: udgivelsen har udgiverens signatur (.sig). */
export interface GitHubRelease extends Version {
  tag: string; name: string; size: number; published_at: string | null; url: string | null; notes: string; relation: Relation;
  signed?: boolean;
}

/** Hvad siden tilbyder for GitHub-udgivelsen: hent den (nyere), hent igen (samme) eller intet (ældre/ukendt). */
export function githubOffer(r: GitHubRelease | null): { canDownload: boolean; label: string; text: string } | null {
  if (!r) return null;
  if (r.signed === false && (r.relation === 'newer' || r.relation === 'same')) {
    return { canDownload: false, label: '', text: `Udgivelsen ${r.version} build ${r.build} er ikke signeret af udgiveren og kan ikke installeres` };
  }
  switch (r.relation) {
    case 'newer': return { canDownload: true, label: 'Hent og klargør', text: `Ny version ${r.version} build ${r.build} er klar` };
    case 'same': return { canDownload: true, label: 'Hent igen', text: `Du har den nyeste version (${r.version} build ${r.build})` };
    case 'older': return { canDownload: false, label: '', text: `Den installerede version er nyere end GitHubs nyeste (${r.version} build ${r.build})` };
    default: return { canDownload: false, label: '', text: `Versionen på GitHub (${r.version} build ${r.build}) kan ikke sammenlignes med den installerede` };
  }
}

/** Filerne valgt under "Upload en pakke" (SIK-4): præcis én pakke (.tar/.tar.gz/.tgz) og højst én signatur (.sig).
 *  En manglende signatur afvises af serveren med en klar besked (medmindre root har tilladt én usigneret opdatering). */
export function pickUpload<T extends { name: string; size: number }>(files: ArrayLike<T> | null | undefined): { pkg: T | null; sig: T | null; error: string } {
  const all = Array.from(files ?? []);
  const sigs = all.filter((f) => f.name.toLowerCase().endsWith('.sig'));
  const pkgs = all.filter((f) => !f.name.toLowerCase().endsWith('.sig'));
  if (!all.length) return { pkg: null, sig: null, error: '' };
  if (pkgs.length !== 1) {
    return { pkg: null, sig: null, error: pkgs.length ? 'Vælg kun én pakke ad gangen (og dens .sig-fil)' : 'Vælg også selve pakken (.tar) — ikke kun signaturfilen' };
  }
  if (sigs.length > 1) return { pkg: null, sig: null, error: 'Vælg kun én signaturfil (.sig) — den, der hører til pakken' };
  const sig = sigs[0] ?? null;
  if (sig && sig.size > 2048) return { pkg: null, sig: null, error: `${sig.name} er for stor til at være en signaturfil` };
  return { pkg: pkgs[0], sig, error: '' };
}

/** Upload-adressen med signaturen som parameter (base64 indeholder + og /, som skal kodes). */
export function uploadUrl(base: string, signature: string | null): string {
  const s = (signature ?? '').trim();
  return s ? `${base}?signature=${encodeURIComponent(s)}` : base;
}

/** Linjen om signaturen på en klargjort pakke. */
export function signatureText(s: Staged): { ok: boolean; text: string } | null {
  if (s.signed === true) return { ok: true, text: `Signeret af udgiveren (nøgle ${s.signature_key ?? '?'}${s.signature_fingerprint ? ` · ${s.signature_fingerprint}` : ''})` };
  if (s.signed === false) return { ok: false, text: 'IKKE signeret af udgiveren — kan kun installeres, fordi root har tilladt netop denne pakke (scada-tool update allow-unsigned)' };
  return null;
}
