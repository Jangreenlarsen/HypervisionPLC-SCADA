// SIK-10: <style> i en tegning må kun ramme tegningen selv — aldrig body, topbaren, containeren, søskende eller andre tegninger.
// Stylesheetet tolkes af browserens CSSOM (replaceSync) og bygges op igen fra regel-objekterne. jsdom har ingen replaceSync, så her
// bruges en lille fake af regel-objekterne (som browseren ville levere dem); selve browserens tolkning af fjendtlig CSS (bad-string,
// bad-url, CSS-nesting, escapede @-navne) afprøves i en rigtig Chromium — se CHANGELOG 6.38.0 / frontend/tools/_tmp_svgscope_probe.mjs.
import { afterEach, describe, expect, it } from 'vitest';
import { sanitizeSvg } from './svg';
import { mountSvg } from './canvas';
import { newScopeClass, scopeCss, scopeSvgStyles, setCssParserForTest, unscopeCss, unscopeSvgStyles, type CssRuleLike } from './svgScope';

const P = ':where(.s) ';

// --- fake CSSOM: regel-objekter med samme form som browserens -------------------------------------------------------------------
const named = (name: string, props: Omit<CssRuleLike, 'constructor'>): CssRuleLike => ({ constructor: { name }, ...props }) as CssRuleLike;
const style = (selectorText: string, cssText: string, nested: CssRuleLike[] = []): CssRuleLike =>
  named('CSSStyleRule', { selectorText, style: { cssText }, cssRules: nested });
const media = (mediaText: string, rules: CssRuleLike[]): CssRuleLike => named('CSSMediaRule', { media: { mediaText }, cssRules: rules });
const supports = (conditionText: string, rules: CssRuleLike[]): CssRuleLike => named('CSSSupportsRule', { conditionText, cssRules: rules });
const layer = (name: string, rules: CssRuleLike[]): CssRuleLike => named('CSSLayerBlockRule', { name, cssRules: rules });
const container = (conditionText: string, rules: CssRuleLike[]): CssRuleLike => named('CSSContainerRule', { conditionText, cssRules: rules });
const keyframes = (name: string, cssText: string): CssRuleLike => named('CSSKeyframesRule', { name, cssText });
const other = (kind: string): CssRuleLike => named(kind, { cssText: `@${kind}` });

/** Parseren returnerer de givne regler, uanset tekst (testene beskriver hvad browseren ville have tolket). */
const useRules = (...rules: CssRuleLike[]) => setCssParserForTest(() => rules);
afterEach(() => setCssParserForTest());

describe('scopeCss — almindelige regler', () => {
  it('giver ALLE selektorer præfikset — også body, html, :root og .topbar', () => {
    useRules(style('body', 'display: none;'), style('html, :root', 'x: 1;'), style('.topbar, header > a', 'visibility: hidden;'), style('*', 'fill: red;'));
    expect(scopeCss('…', '.s')).toBe(
      `${P}body { display: none; }\n${P}html, ${P}:root { x: 1; }\n${P}.topbar, ${P}header > a { visibility: hidden; }\n${P}* { fill: red; }\n`);
  });

  it('kasserer selektorer der begynder med en kombinator og dem der nævner hv-scope (uanset store/små bogstaver)', () => {
    useRules(style('> a', 'x: 1;'), style('+ b', 'x: 2;'), style('~ c', 'x: 3;'), style('.hv-scope-9 d', 'x: 4;'),
      style('.ok, + e', 'fill: red;'), style('[class*="HV-SCOPE"]', 'x: 5;'));
    expect(scopeCss('…', '.s')).toBe(`${P}.ok { fill: red; }\n`);
  });

  it('komma i :is() og i attributværdier deler ikke selektoren', () => {
    useRules(style(':is(.a, .b) rect, [data-x="1,2"]', 'fill: red;'));
    expect(scopeCss('…', '.s')).toBe(`${P}:is(.a, .b) rect, ${P}[data-x="1,2"] { fill: red; }\n`);
  });

  it('CSS-nesting kasseres helt (a { :not(&) { … } } ville ellers ramme alt uden for tegningen)', () => {
    useRules(style('a', 'color: red;', [style(':not(&)', 'outline-style: dotted;')]), style(':has(&)', 'x: 1;'), style('.ok', 'fill: red;'));
    expect(scopeCss('…', '.s')).toBe(`${P}.ok { fill: red; }\n`);
  });

  it('en regel uden deklarationer udelades', () => {
    useRules(style('rect', ''));
    expect(scopeCss('…', '.s')).toBe('');
  });

  it('præfikset er :where(...) — nul specificitet', () => {
    useRules(style('rect', 'fill: red;'));
    expect(scopeCss('…', '.hv-scope-3')).toBe(':where(.hv-scope-3) rect { fill: red; }\n');
  });
});

describe('scopeCss — @-regler (positivliste)', () => {
  it('@media/@supports/@layer/@container scopes indeni, også indlejret', () => {
    useRules(
      media('(max-width: 600px)', [style('.a', 'fill: red;'), supports('(display: grid)', [style('.b', 'x: 1;')])]),
      layer('base', [style('.c', 'x: 2;')]),
      container('(min-width: 1px)', [style('.d', 'x: 3;')]),
    );
    const out = scopeCss('…', '.s');
    expect(out).toContain(`@media (max-width: 600px) {\n${P}.a { fill: red; }\n@supports (display: grid) {\n${P}.b { x: 1; }\n}\n}\n`);
    expect(out).toContain(`@layer base {\n${P}.c { x: 2; }\n}\n`);
    expect(out).toContain(`@container (min-width: 1px) {\n${P}.d { x: 3; }\n}\n`);
  });

  it('en @media hvis indhold kasseres helt (fx kun @scope indeni), udelades', () => {
    useRules(media('all', [other('CSSScopeRule')]), style('.ok', 'fill: red;'));
    expect(scopeCss('…', '.s')).toBe(`${P}.ok { fill: red; }\n`);
  });

  it('@keyframes med almindeligt navn beholdes; hv-*, citerede og escapede navne kasseres (UI\'ets egne animationer)', () => {
    useRules(keyframes('k', '@keyframes k { from { opacity: 0; } }'), keyframes('hv-alarm', '@keyframes hv-alarm { from { opacity: 1; } }'),
      keyframes('HV-blink', '@keyframes HV-blink { }'), keyframes('a b', '@keyframes "a b" { }'), keyframes('k2', '@keyframes k\\32 { }'));
    expect(scopeCss('…', '.s')).toBe('@keyframes k { from { opacity: 0; } }\n');
  });

  it.each(['CSSFontFaceRule', 'CSSImportRule', 'CSSNamespaceRule', 'CSSPageRule', 'CSSPropertyRule', 'CSSScopeRule', 'CSSStartingStyleRule',
    'CSSLayerStatementRule', 'CSSFontFeatureValuesRule', 'CSSCounterStyleRule', 'CSSUnknownRule'])('kasseres: %s', (kind) => {
    useRules(other(kind), style('.ok', 'fill: red;'));
    expect(scopeCss('…', '.s')).toBe(`${P}.ok { fill: red; }\n`);
  });
});

describe('fail closed', () => {
  it('uden CSSOM, eller hvis browseren ikke kan parse, kasseres HELE stylesheetet ved visning', () => {
    setCssParserForTest(() => null);
    expect(scopeCss('body { display: none } .ok { fill: red }', '.s')).toBe('');
  });

  it('med miljøets egen CSSOM (jsdom) scopes en simpel regel', () => {
    setCssParserForTest();
    expect(scopeCss('body { display: none }', '.s')).toBe(`${P}body { display: none; }\n`);
  });

  it('unscope uden parser returnerer teksten uændret (intet må slettes fra en tegning ved gem)', () => {
    setCssParserForTest(() => null);
    expect(unscopeCss(':where(.s) rect { fill: red }', '.s')).toBe(':where(.s) rect { fill: red }');
  });
});

describe('unscopeCss', () => {
  it('fjerner kun eget præfiks — en andens scope og almindelige selektorer røres ikke', () => {
    useRules(style(':where(.s) g > rect', 'fill: red;'), media('print', [style(':where(.s) .a, :where(.s) .b', 'fill: blue;')]), style(':where(.andet) x', 'a: b;'));
    expect(unscopeCss('…', '.s')).toBe('g > rect { fill: red; }\n@media print {\n.a, .b { fill: blue; }\n}\n:where(.andet) x { a: b; }\n');
  });

  it('scope → unscope → scope er stabilt (ingen ophobning af præfikser ved gentagen gem/indlæs)', () => {
    useRules(style('rect', 'fill: red;'));
    const once = scopeCss('…', '#svgcontent');
    useRules(style(':where(#svgcontent) rect', 'fill: red;'));
    expect(unscopeCss(once, '#svgcontent')).toBe('rect { fill: red; }\n');
  });
});

describe('scopeSvgStyles (tekst-niveau)', () => {
  const svg = (css: string) => `<svg xmlns="http://www.w3.org/2000/svg"><style>${css}</style><g/></svg>`;

  it('afkoder XML-entiteter før parsing og koder igen bagefter', () => {
    let seen = '';
    setCssParserForTest((css) => { seen = css; return [style('g > rect', 'fill: red;')]; });
    expect(scopeSvgStyles(svg('g &gt; rect { fill: red }'), '.s')).toContain(`${P}g &gt; rect { fill: red; }`);
    expect(seen).toBe('g > rect { fill: red }');
  });

  it('virker i CDATA, og et "]]>" i resultatet lukker ikke CDATA-blokken', () => {
    useRules(style('body', 'content: "]]>";'));
    const out = scopeSvgStyles(svg('<![CDATA[body { content: "]]]]><![CDATA[>" }]]>'), '.s');
    expect(out).toContain('<![CDATA[');
    expect(out).not.toMatch(/\]\]>(?!<!\[CDATA\[|<\/style>)/);
  });

  it('en SVG uden <style> returneres uændret', () => {
    const plain = '<svg xmlns="http://www.w3.org/2000/svg"><g id="a"/></svg>';
    expect(scopeSvgStyles(plain, '.s')).toBe(plain);
    expect(unscopeSvgStyles(plain, '.s')).toBe(plain);
  });

  it('et selvlukkende <style/> ødelægger ikke tegningen: resten af dokumentet og et senere <style> er intakte', () => {
    useRules(style('rect', 'fill: red;'));
    const doc = '<svg xmlns="http://www.w3.org/2000/svg"><style/><g id="a"><rect id="b"/></g><style>rect { fill: red }</style><circle id="c"/></svg>';
    expect(scopeSvgStyles(doc, '.s')).toBe(
      `<svg xmlns="http://www.w3.org/2000/svg"><style/><g id="a"><rect id="b"/></g><style>${P}rect { fill: red; }\n</style><circle id="c"/></svg>`);
    expect(scopeSvgStyles('<svg><style type="text/css" /><g id="x"/></svg>', '.s')).toBe('<svg><style type="text/css" /><g id="x"/></svg>');
  });
});

describe('sanitizeSvg + mountSvg', () => {
  const hostile = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><style>body { display: none } rect { fill: red }</style><rect id="a" width="1" height="1"/></svg>';
  const cssOf = (html: string): string => new DOMParser().parseFromString(html, 'text/html').querySelector('style')!.textContent!;

  it('sanering scoper tegningens <style> (body får præfikset, så den ikke rammer UI uden for tegningen)', () => {
    useRules(style('body', 'display: none;'), style('rect', 'fill: red;'));
    const css = cssOf(sanitizeSvg(hostile, '.s'));
    expect(css).toContain(`${P}body`);
    expect(css).not.toMatch(/(^|\})\s*body/);
  });

  it('uden CSSOM bliver en fjendtlig <style> tom ved visning — aldrig gennemsluppet', () => {
    setCssParserForTest(() => null);
    expect(cssOf(sanitizeSvg(hostile, '.s'))).toBe('');
  });

  it('mountSvg giver hver container sit eget scope (unikt), og samme container beholder sit', () => {
    useRules(style('rect', 'fill: red;'));
    const a = document.createElement('div'), b = document.createElement('div');
    mountSvg(a, hostile);
    mountSvg(b, hostile);
    const scopeOf = (el: HTMLElement) => [...el.classList].find((c) => /^hv-scope-\d+$/.test(c))!;
    expect(scopeOf(a)).toBeTruthy();
    expect(scopeOf(a)).not.toBe(scopeOf(b));
    expect(a.classList.contains('hv-drawing')).toBe(true);
    expect(a.querySelector('style')!.textContent).toContain(`:where(.${scopeOf(a)}) rect`);
    expect(a.querySelector('style')!.textContent).not.toContain(scopeOf(b));
    const before = scopeOf(a);
    mountSvg(a, hostile);
    expect(scopeOf(a)).toBe(before);
    expect(a.classList.length).toBe(2);   // hv-drawing + ét scope — intet hobes op
  });

  it('nye scopes er unikke', () => {
    expect(newScopeClass()).not.toBe(newScopeClass());
  });

  it('hooket fjernes igen: en senere sanering af HTML får ingen scoping', async () => {
    sanitizeSvg(hostile, '.s');
    const { default: DOMPurify } = await import('dompurify');
    expect(DOMPurify.sanitize('<style>body{color:red}</style>', { ADD_TAGS: ['style'], FORCE_BODY: true })).toContain('<style>body{color:red}</style>');
  });
});

describe('runde 3', () => {
  it('Sveltes keyframes (svelte-<hash>-*) kasseres — en tegning må ikke stoppe klokkens blink', () => {
    useRules(keyframes('svelte-abc123-bell', '@keyframes svelte-abc123-bell { to { opacity: 1; } }'), keyframes('pulse', '@keyframes pulse { to { opacity: 1; } }'));
    expect(scopeCss('…', '.s')).toBe('@keyframes pulse { to { opacity: 1; } }\n');
  });

  it('regler med eksterne url() kasseres; url(#…) beholdes', () => {
    useRules(style('a', 'background: url("https://x/y.png");'), style('b', 'background: url(//x/y);'), style('c', 'fill: url("#grad");'), style('d', 'fill: url(#g2);'));
    expect(scopeCss('…', '.s')).toBe(`${P}c { fill: url("#grad"); }\n${P}d { fill: url(#g2); }\n`);
  });
});
