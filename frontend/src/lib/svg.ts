// Klient-side sanering (forsvar i dybden — serveren har allerede saneret ved upload).
import DOMPurify from 'dompurify';
import { SCOPE_CLASS, scopeCss, scopeSvgStyles } from './svgScope';

/** SIK-10: en <style> i tegningen gælder kun inden for `scope` (en selektor for den container, der viser resultatet) — hver selektor får
 *  præfikset `:where(scope) ` (se svgScope.ts). `mountSvg` giver hver container sit eget, unikke scope. */
export function sanitizeSvg(svg: string, scope: string | null = `.${SCOPE_CLASS}`): string {
  const scopeStyle = (node: Node): void => {
    if (node.nodeName.toLowerCase() === 'style') node.textContent = scopeCss(node.textContent ?? '', scope ?? '');
  };
  if (scope !== null) DOMPurify.addHook('afterSanitizeElements', scopeStyle);
  try {
    return DOMPurify.sanitize(svg, {
      USE_PROFILES: { svg: true, svgFilters: true },
      FORBID_TAGS: ['foreignObject', 'script', 'animate', 'set', 'animateMotion', 'animateTransform'],
      ADD_ATTR: ['inkscape:label'],
    });
  } finally {
    if (scope !== null) DOMPurify.removeHook('afterSanitizeElements', scopeStyle);
  }
}

/** Et SVG-fragment (fx et symbols `<g>`): renses inde i et `<svg>` — løse SVG-elementer uden for et `<svg>` fjerner DOMPurify helt. */
/** Bibliotekets symbol-svg gemmes USCOPET (som den skal indsættes i en tegning og gemmes); `scopeFragment` scoper den, når den vises i en forhåndsvisning.
 *  `scope`: kun hvor resultatet vises direkte (SymbolExport har sit eget). */
export function sanitizeSvgFragment(fragment: string, scope: string | null = null): string {
  const clean = sanitizeSvg(`<svg xmlns="http://www.w3.org/2000/svg">${fragment}</svg>`, scope);
  const m = clean.match(/^<svg[^>]*>([\s\S]*)<\/svg>\s*$/);
  return m ? m[1] : '';
}

/** Vis et symbols svg i en forhåndsvisning: dets `<style>` scopes til `.hv-scope` (forhåndsvisningens <svg> har den klasse). */
export const scopeFragment = (svg: string, scope: string = `.${SCOPE_CLASS}`): string => scopeSvgStyles(svg, scope);
