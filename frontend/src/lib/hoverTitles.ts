// NY-14: mens hover-boksen er slået til, må browserens egen tooltip (SVG <title>, sat af addTooltips/markPassive) ikke vises oveni.
// Titlerne på det udpegede element og dets forfædre flyttes midlertidigt ud af DOM'en og sættes tilbage, når boksen skjules.
export class TitleHider {
  private held: { parent: Element; node: Element }[] = [];

  /** Fjern <title>-børnene på `el` og dets forfædre op til (men ikke med) `root`. */
  hide(el: Element, root: Element): void {
    this.restore();
    for (let e: Element | null = el; e && e !== root; e = e.parentElement) {
      for (const c of Array.from(e.children)) {
        if (c.tagName.toLowerCase() === 'title') {
          this.held.push({ parent: e, node: c });
          e.removeChild(c);
        }
      }
    }
  }

  restore(): void {
    for (const { parent, node } of this.held) parent.insertBefore(node, parent.firstChild);
    this.held = [];
  }
}
