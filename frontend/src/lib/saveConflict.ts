// Konflikt ved gem af en tegning (UI-2, F-12): serveren svarer 409 med `conflict: true`, når en anden har gemt en nyere version,
// siden editoren åbnede tegningen (eller har skiftet den udgivne version). Brugeren vælger "Gem alligevel som kladde" eller
// "Annullér" (ændringerne beholdes).

export interface ConflictBody {
  conflict: true;
  /** "version": en nyere version findes; "active": den udgivne version er skiftet (fx en tilbagerulning). Mangler = "version". */
  kind?: 'version' | 'active';
  active_version?: number | null;
  latest_version?: number;
  latest_by?: string | null;
  /** Serverens ur, sekunder. */
  latest_at?: number | null;
}

/** Er svaret en versionskonflikt (og ikke en anden 409)? */
export function conflictBody(status: number, body: unknown): ConflictBody | null {
  if (status !== 409 || !body || typeof body !== 'object') return null;
  return (body as { conflict?: unknown }).conflict === true ? (body as ConflictBody) : null;
}

/** Dialogteksten — med browserens tidsangivelse (HH:MM), hvem der gemte og hvilken version; ellers serverens tekst.
 *  Anbefalingen er altid at gemme som KLADDE (aldrig udgive over en andens arbejde) og sammenligne bagefter. */
export function conflictText(body: ConflictBody, serverText: string): string {
  const by = typeof body.latest_by === 'string' && body.latest_by.trim() ? ` af ${body.latest_by.trim()}` : '';
  const at = typeof body.latest_at === 'number' && Number.isFinite(body.latest_at)
    ? ` kl. ${new Date(body.latest_at * 1000).toLocaleTimeString('da-DK', { hour: '2-digit', minute: '2-digit' })}` : '';
  if (body.kind === 'active') {
    if (!by && !at && !body.active_version) return serverText;
    const ver = body.active_version ? ` (version ${body.active_version} er nu udgivet)` : '';
    return `Den udgivne version af tegningen er ændret${by}${at} siden du åbnede den${ver} — fx en tilbagerulning.\n\n`
      + 'Anbefalet: Gem som kladde (den udgives ikke), så den udgivne version er urørt, og udgiv bagefter fra versionsmenuen, hvis din version stadig er den rigtige. '
      + 'Eller annullér og behold dine ændringer.';
  }
  if (!by && !at && body.latest_version === undefined) return serverText;
  const ver = body.latest_version !== undefined ? ` (version ${body.latest_version} findes nu)` : '';
  return `Tegningen er ændret${by}${at} siden du åbnede den${ver}.\n\n`
    + 'Anbefalet: Gem alligevel som kladde — din version bliver en ny kladde (ikke udgivet), og den andens version ligger stadig under versionerne, så du kan sammenligne bagefter. '
    + 'Eller annullér (dine ændringer her er urørte) og åbn den nyeste version i en anden fane for at se, hvad den anden ændrede.';
}
