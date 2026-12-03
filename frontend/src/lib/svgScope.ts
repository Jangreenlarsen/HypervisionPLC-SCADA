// SIK-10: en <style> i en uploadet tegning gælder ellers HELE siden (`body { display: none }`, `.topbar { visibility: hidden }`,
// `button { … }`) — en tegning kunne skjule eller forfalske UI-elementer for operatørerne. Alle selektorer i tegningens stylesheet
// får derfor ALTID præfikset `:where(<scope>) ` (nul specificitet, så tegningens egne regler vejer som før), og kun et lille
// udvalg af @-regler overlever. `<scope>` er en selektor for tegningens container: en klasse, der er UNIK pr. container
// (`newScopeClass()`), så en tegnings stylesheet aldrig rammer en anden tegning, og i Tegn `#svgcontent` (så SVG-Edits egne greb,
// der ligger ved siden af tegningen, ikke rammes). Stylesheetet tolkes af BROWSEREN (CSSOM) og bygges op igen fra regel-objekterne — ikke af en hjemmelavet tokenizer, som kan læse anderledes.

/** Delt scope til symbolbibliotekets forhåndsvisninger (symboler, ikke tegninger). */
export const SCOPE_CLASS = 'hv-scope';

let scopeCounter = 0;
/** Et nyt, unikt klassenavn til en container, der viser en tegning. */
export function newScopeClass(): string {
  return `hv-scope-${++scopeCounter}`;
}

/** Browserens egen tolkning af et stylesheet: reglerne som objekter. null = ingen CSSOM-understøttelse eller ugyldigt input (→ fail closed). */
export interface CssRuleLike {
  constructor: { name: string };
  selectorText?: string;
  style?: { cssText: string };
  cssRules?: ArrayLike<CssRuleLike>;
  conditionText?: string;
  media?: { mediaText: string };
  name?: string;
  cssText?: string;
}
export type CssParser = (css: string) => ArrayLike<CssRuleLike> | null;

/** `new CSSStyleSheet()` + `replaceSync`: parser uden at sætte stylesheetet på siden og uden netværk (`@import` ignoreres af replaceSync). */
const browserParser: CssParser = (css) => {
  if (typeof CSSStyleSheet === 'undefined') return null;
  try {
    const sheet = new CSSStyleSheet();
    if (typeof sheet.replaceSync !== 'function') return null;
    sheet.replaceSync(css);
    return sheet.cssRules as unknown as ArrayLike<CssRuleLike>;
  } catch {
    return null;
  }
};
let parser: CssParser = browserParser;
/** Kun til test: skift parser (fx en lille fake af regel-objekterne, hvor jsdom ikke har CSSOM). Uden argument: browserens. */
export function setCssParserForTest(p?: CssParser): void { parser = p ?? browserParser; }

/** Del en (browser-serialiseret) selektorliste ved kommaer på øverste niveau (ikke i `:is(a, b)`, `[x="a,b"]` eller strenge). */
function splitSelectors(list: string): string[] {
  const out: string[] = [];
  let depth = 0, from = 0;
  for (let i = 0; i < list.length; i++) {
    const c = list[i];
    if (c === '\\') { i++; continue; }
    if (c === '"' || c === "'") { for (i++; i < list.length && list[i] !== c; i++) if (list[i] === '\\') i++; continue; }
    if (c === '(' || c === '[') depth++;
    else if (c === ')' || c === ']') depth = Math.max(0, depth - 1);
    else if (c === ',' && depth === 0) { out.push(list.slice(from, i)); from = i + 1; }
  }
  out.push(list.slice(from));
  return out.map((x) => x.trim()).filter(Boolean);
}

const kindOf = (rule: CssRuleLike): string => rule.constructor?.name ?? '';
/** Et keyframes-navn der må beholdes: almindeligt identifikator-navn, ikke `hv-…` (UI'ets egne animationer) og ikke citeret/escapet. */
const safeKeyframes = (rule: CssRuleLike): boolean =>
  typeof rule.name === 'string' && /^[A-Za-z_][\w-]*$/.test(rule.name) && !/^(hv|svelte)-/i.test(rule.name)   // UI'ets egne (app.css hv-*, Sveltes svelte-<hash>-*)
  && typeof rule.cssText === 'string' && rule.cssText.startsWith(`@keyframes ${rule.name} {`);

/**
 * Byg et NYT stylesheet ud fra browserens regel-objekter (ikke ud fra teksten, som en hjemmelavet tokenizer kan læse anderledes end
 * browseren): `onSelector` omskriver/kasserer hver selektor i en almindelig regel. Beholdes: almindelige regler uden indlejrede
 * regler, @media/@supports/@layer/@container (rekursivt) og @keyframes med sikkert navn. ALT ANDET kasseres (@font-face, @import,
 * @scope, @page, indlejrede regler, ukendte regler).
 */
function rebuild(rules: ArrayLike<CssRuleLike>, onSelector: (selector: string) => string): string {
  let out = '';
  for (let i = 0; i < rules.length; i++) {
    const rule = rules[i];
    switch (kindOf(rule)) {
      case 'CSSStyleRule': {
        if (rule.cssRules && rule.cssRules.length > 0) break;                 // CSS-nesting (`a { :not(&) { … } }`): kasseres helt
        const decl = rule.style?.cssText ?? '';
        if (/url\(\s*(?!["']?\s*#)/i.test(decl)) break;                        // forsvar i dybden: kun url(#…) — eksterne ressourcer kasseres (serveren fjerner dem også)
        const selectors = splitSelectors(rule.selectorText ?? '').filter((s) => !s.includes('&')).map(onSelector).filter(Boolean);
        if (selectors.length && decl) out += `${selectors.join(', ')} { ${decl} }
`;
        break;
      }
      case 'CSSMediaRule': case 'CSSSupportsRule': case 'CSSContainerRule': case 'CSSLayerBlockRule': {
        const at = { CSSMediaRule: 'media', CSSSupportsRule: 'supports', CSSContainerRule: 'container', CSSLayerBlockRule: 'layer' }[kindOf(rule)];
        const cond = (at === 'media' ? rule.media?.mediaText ?? rule.conditionText : at === 'layer' ? rule.name : rule.conditionText) ?? '';
        const inner = rebuild(rule.cssRules ?? [], onSelector);
        if (inner) out += `@${at}${cond ? ` ${cond}` : ''} {
${inner}}
`;
        break;
      }
      case 'CSSKeyframesRule':
        if (safeKeyframes(rule)) out += `${rule.cssText}
`;
        break;
      default:
        break;
    }
  }
  return out;
}

const prefixOf = (scope: string): string => `:where(${scope}) `;

/** Giv hver selektor præfikset `:where(<scope>) ` og byg stylesheetet op igen fra browserens parsing (se `rebuild`). Kasserer selektorer, der
 *  begynder med en kombinator (`>`, `+`, `~`) eller nævner `hv-scope`. Kan browseren ikke parse stylesheetet, kasseres det HELE (fail closed). */
export function scopeCss(css: string, scope: string = `.${SCOPE_CLASS}`): string {
  const rules = parser(css);
  if (!rules) return '';
  const prefix = prefixOf(scope);
  return rebuild(rules, (s) => (/^[>+~]/.test(s) || /hv-scope/i.test(s) ? '' : prefix + s));
}

/** Modsat `scopeCss`: fjern KUN eget præfiks igen (Tegn viser tegningen med præfiks, men gemmer den uden). Kan stylesheetet ikke parses, returneres
 *  det uændret. NB: det, der gemmes, er browserens ombyggede stylesheet — regler uden for positivlisten (@font-face, nesting, eksterne url(),
 *  egenskaber browseren ikke kender) er allerede kasseret ved indlæsning og kommer ikke med ved første gem i Tegn. */
export function unscopeCss(css: string, scope: string = `.${SCOPE_CLASS}`): string {
  const rules = parser(css);
  if (!rules) return css;
  const prefix = prefixOf(scope);
  return rebuild(rules, (s) => (s.startsWith(prefix) ? s.slice(prefix.length).trim() : s));
}

const ENTITY: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decodeXml = (t: string): string => t.replace(/&(?:#(\d+)|#x([0-9a-f]+)|(amp|lt|gt|quot|apos));/gi, (_m, d, h, n) =>
  n ? ENTITY[n.toLowerCase()] : String.fromCodePoint(Number.parseInt(d ?? h, d ? 10 : 16)));
const encodeXml = (t: string): string => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

/** Anvend `fn` på indholdet af hvert `<style>…</style>` i en SVG-tekst (XML: tekst med entiteter eller CDATA). Et selvlukkende `<style/>`
 *  har intet indhold og røres ikke — det må aldrig æde det, der kommer bagefter. */
function mapStyleElements(svg: string, fn: (css: string) => string): string {
  return svg.replace(/(<style(?:\s[^>]*)?(?<!\/)>)([\s\S]*?)(<\/style\s*>)/gi, (_m, open: string, body: string, close: string) => {
    const cdata = /^\s*<!\[CDATA\[([\s\S]*?)\]\]>\s*$/.exec(body);
    // `]]>` i en streng i CSS'en må ikke lukke CDATA-blokken: den deles op
    if (cdata) return `${open}<![CDATA[${fn(cdata[1]).replace(/\]\]>/g, ']]]]><![CDATA[>')}]]>${close}`;
    return `${open}${encodeXml(fn(decodeXml(body)))}${close}`;
  });
}

/** SVG-tekst (fx fra serveren eller SVG-Edit): scope alle `<style>`-elementer. */
export const scopeSvgStyles = (svg: string, scope: string = `.${SCOPE_CLASS}`): string =>
  (/<style\b/i.test(svg) ? mapStyleElements(svg, (css) => scopeCss(css, scope)) : svg);
/** Modsat `scopeSvgStyles` — bruges, før Tegn gemmer tegningen. */
export const unscopeSvgStyles = (svg: string, scope: string = `.${SCOPE_CLASS}`): string =>
  (/<style\b/i.test(svg) ? mapStyleElements(svg, (css) => unscopeCss(css, scope)) : svg);
