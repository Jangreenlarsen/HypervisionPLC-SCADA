import { gzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { ApiError } from './api';
import { readBackupText, restoreErrorText } from './backupFile';

async function gz(text: string): Promise<Blob> {
  return new Blob([new Uint8Array(gzipSync(Buffer.from(text, 'utf-8')))]);
}

describe('readBackupText', () => {
  it('læser almindelig JSON uændret', async () => {
    expect(await readBackupText(new Blob(['{"a":1}']))).toBe('{"a":1}');
  });
  it('pakker gzip ud (også æøå)', async () => {
    expect(await readBackupText(await gz('{"navn":"Vandværk æøå"}'))).toBe('{"navn":"Vandværk æøå"}');
  });
  it('afviser en komprimeringsbombe ved loftet', async () => {
    const big = await gz('0'.repeat(3 * 1024 * 1024));
    await expect(readBackupText(big, 1024 * 1024)).rejects.toThrow(/for stor udpakket/);
  });
  it('afviser beskadiget gzip med dansk tekst', async () => {
    const bad = new Blob([new Uint8Array([0x1f, 0x8b, 1, 2, 3, 4])]);
    await expect(readBackupText(bad)).rejects.toThrow(/gyldig \.gz/);
  });
});

describe('restoreErrorText', () => {
  it('413 fra nginx (HTML) får dansk tekst', () => {
    expect(restoreErrorText(new ApiError(413, '<html>413 Request Entity Too Large</html>', '<html>...</html>'))).toBe('Filen er for stor til at sende (over 64 MB)');
  });
  it('serverens egen 413 (JSON) vises som den er', () => {
    expect(restoreErrorText(new ApiError(413, 'Backup-filen er for stor udpakket', { error: 'x' }))).toBe('Backup-filen er for stor udpakket');
  });
});
