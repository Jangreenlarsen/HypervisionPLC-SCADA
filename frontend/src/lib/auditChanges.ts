/** NY-3: en tag-ændring i auditloggen som læsbar tekst: `alarm_h: 80 → 75; alarm_priority: – → high`. */
export function formatChanges(changes: unknown): string {
  if (!changes || typeof changes !== 'object') return '';
  const show = (v: unknown): string => (v === null || v === undefined || v === '' ? '–' : typeof v === 'object' ? JSON.stringify(v) : String(v));
  const parts: string[] = [];
  for (const [field, change] of Object.entries(changes as Record<string, unknown>)) {
    const c = (change ?? {}) as { old?: unknown; new?: unknown };
    parts.push(`${field}: ${show(c.old)} → ${show(c.new)}`);
  }
  return parts.join('; ');
}
