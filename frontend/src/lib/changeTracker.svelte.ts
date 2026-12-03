// Ændringstæller til editorernes "ikke gemt"-markering (UI-2, F-05). Et simpelt `dirty = false` efter et gem rydder også
// ændringer, der blev lavet MENS gemmet var undervejs (await). Her tælles hver ændring (`mark`); et gem husker tælleren, da det
// tog sit øjebliksbillede (`snapshot`), og kvitterer kun for den (`markSaved`). Er der ændret siden, forbliver siden "ikke gemt".

export class ChangeTracker {
  /** Antal ændringer siden start (nulstilles aldrig). */
  rev = $state(0);
  /** Den ændring, der senest er gemt (eller indlæst). */
  savedRev = $state(0);

  /** Er der ændringer, der ikke er gemt? */
  get dirty(): boolean {
    return this.rev !== this.savedRev;
  }

  /** En ændring er lavet. */
  mark(): void {
    this.rev++;
  }

  /** Tilstanden lige nu — tages FØR indholdet læses/sendes, og gives til `markSaved`. */
  snapshot(): number {
    return this.rev;
  }

  /** Et gem af tilstanden ved `rev` lykkedes. Er der ændret siden, er siden stadig "ikke gemt". */
  markSaved(rev: number): void {
    this.savedRev = Math.max(this.savedRev, Math.min(rev, this.rev));
  }

  /** Indholdet er netop indlæst/kasseret: intet er "ikke gemt". */
  reset(): void {
    this.savedRev = this.rev;
  }
}
