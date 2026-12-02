// Læs en backupfil (.json eller .json.gz) i browseren. gzip kendes på de to første bytes og pakkes ud med browserens egen
// DecompressionStream (ingen afhængighed); udpakning stopper ved loftet (værn mod komprimeringsbomber).
import { ApiError } from './api';

export const MAX_UNPACKED_BYTES = 256 * 1024 * 1024;

export async function readBackupText(file: Blob, maxUnpacked: number = MAX_UNPACKED_BYTES): Promise<string> {
  const head = new Uint8Array(await file.slice(0, 2).arrayBuffer());
  if (head.length < 2 || head[0] !== 0x1f || head[1] !== 0x8b) return await file.text();
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('Browseren kan ikke pakke .gz ud — pak filen ud først, eller brug en nyere browser');
  }
  const bytes = new Uint8Array(await file.arrayBuffer());
  const source = new ReadableStream<Uint8Array>({ start(c) { c.enqueue(bytes); c.close(); } });
  const reader = source.pipeThrough(new DecompressionStream('gzip') as unknown as ReadableWritablePair<Uint8Array, Uint8Array>).getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.length;
      if (total > maxUnpacked) {
        await reader.cancel();
        throw new Error(`Filen er for stor udpakket (over ${Math.round(maxUnpacked / 1024 / 1024)} MB) — afvist`);
      }
      chunks.push(value);
    }
  } catch (e) {
    if (e instanceof Error && e.message.startsWith('Filen er for stor')) throw e;
    throw new Error('Filen er ikke en gyldig .gz-fil (beskadiget eller afkortet)');
  }
  const all = new Uint8Array(total);
  let at = 0;
  for (const c of chunks) { all.set(c, at); at += c.length; }
  return new TextDecoder('utf-8').decode(all);
}

/** Fejltekst ved gendannelse: nginx' 413 er en HTML-side (ikke JSON) og får en dansk tekst; ellers serverens egen tekst. */
export function restoreErrorText(e: unknown): string {
  if (e instanceof ApiError && e.status === 413 && typeof e.body === 'string') return 'Filen er for stor til at sende (over 64 MB)';
  return (e as Error).message;
}
