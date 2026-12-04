import { describe, expect, it } from 'vitest';
import type { Alarm, Binding, LiveValue, PlcSummary, TagMeta } from './api';
import { ageText, boundElements, buildHoverInfo, MAX_ALARMS, MAX_TAGS, pickHoverElement, type HoverInput } from './hoverInfo';
import type { SymbolView } from './symbolUi';

const NOW = 1_000_000_000_000;   // ms
const live = (value: unknown, quality: LiveValue['quality'] = 'good', ageS = 3): LiveValue => ({ value, quality, ts: NOW / 1000 - ageS, error: null });
const meta = (o: Partial<TagMeta> = {}): TagMeta => ({ unit: '', decimals: null, description: '', plc: 'plc1', writable: true, ...o });
const bind = (element: string, tag: string, anim: Binding['anim'] = 'text', extra: Partial<Binding> = {}): Binding => ({ element, tag, anim, params: {}, ...extra });
const plcs = (state = 'ok'): Record<string, PlcSummary> => ({ plc1: { name: 'Varme', state, message: '', sse: null } });
const alarm = (tag: string, o: Partial<Alarm> = {}): Alarm => ({
  key: `${tag}:H`, tag, plc: 'plc1', kind: 'high', level: 'H', priority: 'medium', state: 'active_unack', raised_at: 1, value: 1,
  message: `${tag} høj`, acked_by: null, acked_at: null, ...o,
});
const sym = (o: Partial<SymbolView> = {}): SymbolView => ({
  op: 'positions', labels: ['Fra', 'Auto'], display: 'remote', confirm: false, lock_positions: [false, false], lock_leave: false, has_pin: false, fault: '', ...o,
});

function input(o: Partial<HoverInput> = {}): HoverInput {
  return {
    element: 'pumpe', name: 'Pumpe 1', description: '', members: ['pumpe'], bindings: [], tags: {}, values: {}, alarms: [], plcs: plcs(),
    canOperate: true, connected: true, drawingDisabled: false, now: NOW, ...o,
  };
}

describe('buildHoverInfo — indhold', () => {
  it('ubundet symbol: kun navn og forklaring, ingen tags, og siger at det ikke kan betjenes', () => {
    const c = buildHoverInfo(input({ description: ' Cirkulationspumpe ', bindings: [bind('andet', 'x')] }));
    expect(c.title).toBe('Pumpe 1');
    expect(c.description).toBe('Cirkulationspumpe');
    expect(c.tags).toEqual([]);
    expect(c.plcs).toEqual([]);
    expect(c.alarms).toEqual([]);
    expect(c.operation).toMatchObject({ can: false, reason: 'no-operation' });
  });

  it('uden navn vises elementets id', () => {
    expect(buildHoverInfo(input({ name: '  ' })).title).toBe('pumpe');
  });

  it('bundet symbol: tag, beskrivelse, værdi med enhed og decimaler, kvalitet og alder samt PLC', () => {
    const c = buildHoverInfo(input({
      bindings: [bind('pumpe', 'temp')], tags: { temp: meta({ unit: '°C', decimals: 1, description: 'Fremløb' }) }, values: { temp: live(21.456, 'good', 3) },
    }));
    expect(c.tags).toEqual([{ name: 'temp', description: 'Fremløb', value: '21.5 °C', quality: 'good', qualityText: 'frisk', age: 'for 3 s siden', label: 'PLC tag', group: '' }]);
    expect(c.plcs).toEqual([{ key: 'plc1', name: 'Varme', stateText: 'ok', ok: true }]);
  });

  it('værdi 0 og false vises (ikke som manglende værdi)', () => {
    const c = buildHoverInfo(input({
      bindings: [bind('pumpe', 'n'), bind('pumpe', 'k', 'fill')], tags: { n: meta({ unit: 'bar' }), k: meta() }, values: { n: live(0), k: live(false) },
    }));
    expect(c.tags.map((t) => t.value)).toEqual(['0 bar', 'Fra']);
  });

  it('ingen live-værdi endnu: tankestreg, ukendt kvalitet, ingen alder', () => {
    const c = buildHoverInfo(input({ bindings: [bind('pumpe', 'temp')], tags: { temp: meta() } }));
    expect(c.tags[0]).toMatchObject({ value: '—', quality: 'unknown', qualityText: 'ukendt', age: null });
  });

  it('dårlig kvalitet vises som tekst og med den sidst kendte værdi', () => {
    const c = buildHoverInfo(input({ bindings: [bind('pumpe', 'temp')], tags: { temp: meta() }, values: { temp: live(5, 'comm_error', 120) } }));
    expect(c.tags[0]).toMatchObject({ value: '5', qualityText: 'kommunikationsfejl', age: 'for 2 min siden' });
  });

  it('flere tags: hver kun én gang, i rækkefølge, med positionsnavn for en vælger; flere end MAX_TAGS tælles', () => {
    const many = Array.from({ length: MAX_TAGS + 3 }, (_, i) => `t${i}`);
    const c = buildHoverInfo(input({
      bindings: [...many.map((t) => bind('pumpe', t)), bind('pumpe', 't0', 'fill')], tags: {}, values: {},
    }));
    expect(c.tags.map((t) => t.name)).toEqual(many.slice(0, MAX_TAGS));
    expect(c.moreTags).toBe(3);
    const sel = buildHoverInfo(input({
      bindings: [{ ...bind('pumpe', 'mode', 'click:select'), params: { positions: [{ value: 0, label: 'Hånd' }, { value: 1, label: 'Auto' }] } }],
      tags: { mode: meta() }, values: { mode: live(1) },
    }));
    expect(sel.tags[0].value).toBe('Auto');
  });

  it('bindinger på symbolets dele og symbol-konfigurationens bindinger hører til symbolet; andre symbolers gør ikke', () => {
    const c = buildHoverInfo(input({
      members: ['pumpe', 'tekst'], tags: { a: meta(), b: meta(), c: meta() },
      bindings: [bind('tekst', 'a'), bind('del', 'b', 'fill', { symbol: 'pumpe' }), bind('nabo', 'c')],
    }));
    expect(c.tags.map((t) => t.name)).toEqual(['a', 'b']);
  });

  it('PLC: tag fra to PLC\'er giver to linjer; en PLC uden status er "ukendt" og navnet falder tilbage til nøglen', () => {
    const c = buildHoverInfo(input({
      bindings: [bind('pumpe', 'a'), bind('pumpe', 'b')], tags: { a: meta({ plc: 'plc1' }), b: meta({ plc: 'plc2' }) }, plcs: plcs('error'),
    }));
    expect(c.plcs).toEqual([{ key: 'plc1', name: 'Varme', stateText: 'fejl', ok: false }, { key: 'plc2', name: 'plc2', stateText: 'ukendt', ok: false }]);
  });

  it('alarme: kun på symbolets tags (og symbolets egne pseudo-tags), ukvitterede og høj prioritet først, begrænset', () => {
    const s = sym({ fault: 'pumpe.fejl', pseudo: { pos: 'p.pos', remote: 'p.rem', state: 'p.state', locked: 'p.lock' } });
    const c = buildHoverInfo(input({
      symbol: s, bindings: [bind('pumpe', 'temp')], tags: { temp: meta() },
      alarms: [
        alarm('temp', { state: 'active_ack', priority: 'high', level: 'HH' }),
        alarm('anden', { priority: 'high' }),
        alarm('temp', { key: 'temp:H2', state: 'active_unack', priority: 'low', level: 'H' }),
        alarm('p.state', { key: 'sym', kind: 'symbol', level: 'AFV', message: 'Afvigelse' }),
        ...Array.from({ length: MAX_ALARMS }, (_, i) => alarm('temp', { key: `x${i}`, priority: 'low' })),
      ],
    }));
    expect(c.alarms.length).toBe(MAX_ALARMS);
    expect(c.alarms.every((a) => a.tag !== 'anden')).toBe(true);
    expect(c.alarms[0].unacked).toBe(true);
    expect(c.moreAlarms).toBeGreaterThan(0);
    const one = buildHoverInfo(input({ bindings: [bind('pumpe', 'temp')], tags: { temp: meta() }, alarms: [alarm('temp', { state: 'active_ack', priority: 'high', level: 'HH' })] }));
    expect(one.alarms).toEqual([{ key: 'temp:H', tag: 'temp', level: 'HH', type: 'HH', priority: 'Høj', stateText: 'aktiv, kvitteret', unacked: false, message: 'temp høj' }]);
  });

  it('positionssymbol: viser position og tilstand', () => {
    const s = sym({ pseudo: { pos: 'p.pos', remote: 'p.rem', state: 'p.state', locked: 'p.lock' } });
    const c = buildHoverInfo(input({ symbol: s, values: { 'p.pos': live(1), 'p.state': live('mismatch') } }));
    expect(c.symbolStatus).toBe('Auto · Afvigelse');
    expect(buildHoverInfo(input({ symbol: s })).symbolStatus).toBe('ingen position · Ukendt');
    expect(buildHoverInfo(input()).symbolStatus).toBeNull();
  });
});

describe('buildHoverInfo — symboler med symbolbetjening (NY-14 rettelse)', () => {
  const PSEUDO = 'sym:tegn:vippe:pos';
  const vippe = sym({ labels: ['Fra', 'Til'], pseudo: { pos: PSEUDO, remote: 'sym:tegn:vippe:remote', state: 'sym:tegn:vippe:state', locked: 'sym:tegn:vippe:locked' } });
  const vippeInput = (o: Partial<HoverInput> = {}) => input({
    element: 'vippe', name: 'Auto / manuel', members: ['vippe', 'vippe_spor'], symbol: vippe,
    bindings: [bind('vippe_spor', PSEUDO, 'fill', { symbol: 'vippe' })], tags: {}, values: { [PSEUDO]: live(1) }, ...o,
  });

  it('et symbol med symbolbetjening er betjenbart, også uden klik-bindinger', () => {
    expect(buildHoverInfo(vippeInput()).operation).toMatchObject({ can: true, reason: null });
  });
  it('symbolets navn står som titel (ikke en dels id)', () => {
    expect(buildHoverInfo(vippeInput()).title).toBe('Auto / manuel');
  });
  it('det interne sym:-tag vises ikke som PLC-tag; positionen vises som tekst', () => {
    const c = buildHoverInfo(vippeInput({ values: { [PSEUDO]: live(1), 'sym:tegn:vippe:state': live('confirmed') } }));
    expect(c.tags).toEqual([]);
    expect(c.moreTags).toBe(0);
    expect(c.symbolStatus).toBe('Til · Bekræftet');
  });
  it('flere PLC-tags: de rigtige vises, de interne gør ikke; alarmer på det interne tag tæller stadig', () => {
    const c = buildHoverInfo(vippeInput({
      bindings: [
        bind('vippe_spor', PSEUDO, 'fill', { symbol: 'vippe' }), bind('vippe', 'flow:t1:x', 'flow', { symbol: 'vippe' }),
        bind('vippe_spor', 'temp', 'text', { symbol: 'vippe' }), bind('vippe', 'tryk', 'text', { symbol: 'vippe' }),
      ],
      tags: { temp: meta({ unit: '°C' }), tryk: meta({ unit: 'bar', plc: 'plc2' }) }, values: { temp: live(20), tryk: live(2) },
      alarms: [alarm('sym:tegn:vippe:state', { key: 'sym', kind: 'symbol', level: 'AFV', message: 'Afvigelse' })],
    }));
    expect(c.tags.map((t) => t.name)).toEqual(['temp', 'tryk']);
    expect(c.plcs.map((p) => p.key)).toEqual(['plc1', 'plc2']);
    expect(c.alarms.length).toBe(1);
  });
  const st = (signal: string, role: 'cmd' | 'fb' | 'fault', tag: string) => ({ signal, label: signal || 'Fejl', role, tag });

  it('ét signal: kommando og tilbagemelding med rollen som etiket, værdi/enhed/kvalitet, ingen gruppeoverskrift', () => {
    const s = sym({ ...vippe, signal_tags: [st('S1', 'cmd', 'kontakt'), st('S1', 'fb', 'kontakt_fb')] });
    const c = buildHoverInfo(vippeInput({
      symbol: s, tags: { kontakt: meta({ description: 'Auto/manuel' }), kontakt_fb: meta({ unit: 'bar' }) },
      values: { kontakt: live(1), kontakt_fb: live(2, 'comm_error', 40) },
    }));
    expect(c.tags.map((t) => [t.label, t.name, t.group])).toEqual([
      ['PLC tag kommando', 'kontakt', ''], ['PLC tag kommando tilbagemelding', 'kontakt_fb', ''],
    ]);
    expect(c.tags[0]).toMatchObject({ description: 'Auto/manuel', value: '1', qualityText: 'frisk' });
    expect(c.tags[1]).toMatchObject({ value: '2 bar', qualityText: 'kommunikationsfejl', age: 'for 40 s siden' });
    expect(c.plcs.map((p) => p.key)).toEqual(['plc1']);
  });
  it('flere signaler grupperes pr. signal; fejltilbagemeldingen har sin egen etiket og gruppe', () => {
    const s = sym({ ...vippe, signal_tags: [st('S1', 'cmd', 'a'), st('S1', 'fb', 'a_fb'), st('S2', 'cmd', 'b'), st('', 'fault', 'fejl')] });
    const c = buildHoverInfo(vippeInput({ symbol: s }));
    expect(c.tags.map((t) => [t.group, t.label, t.name])).toEqual([
      ['S1', 'PLC tag kommando', 'a'], ['S1', 'PLC tag kommando tilbagemelding', 'a_fb'], ['S2', 'PLC tag kommando', 'b'],
      ['Fejl', 'PLC tag fejl tilbagemelding', 'fejl'],
    ]);
  });
  it('tags uden for opsætningen står sidst under "Øvrige tags", uden dubletter af signalerne; interne og tomme tags udelades', () => {
    const s = sym({ ...vippe, signal_tags: [st('S1', 'cmd', 'a'), st('S1', 'fb', 'a'), st('S1', 'cmd', ''), st('S1', 'fb', 'sym:tegn:vippe:state')] });
    const c = buildHoverInfo(vippeInput({
      symbol: s, bindings: [bind('vippe_spor', 'a', 'fill', { symbol: 'vippe' }), bind('vippe_spor', 'temp', 'text', { symbol: 'vippe' }), bind('vippe_spor', PSEUDO, 'fill', { symbol: 'vippe' })],
    }));
    expect(c.tags.map((t) => [t.group, t.name])).toEqual([['', 'a'], ['Øvrige tags', 'temp']]);
    expect(c.moreTags).toBe(0);
  });
  it('uden signal-opsætning: alle tags er bare "PLC tag" uden gruppe', () => {
    const c = buildHoverInfo(input({ bindings: [bind('pumpe', 'temp')], tags: { temp: meta() } }));
    expect(c.tags.map((t) => [t.label, t.group])).toEqual([['PLC tag', '']]);
  });
  it('del af symbolet løses op til symbolet', () => {
    const chain = [{ id: 'vippe_spor', name: '' }, { id: 'vippe', name: 'Auto / manuel' }];
    expect(pickHoverElement(chain, boundElements(vippeInput().bindings), { vippe }, {})).toBe('vippe');
  });
});

describe('buildHoverInfo — kan det betjenes?', () => {
  const toggle = [bind('pumpe', 'run', 'click:toggle')];
  const base = (o: Partial<HoverInput> = {}) => input({ bindings: toggle, tags: { run: meta() }, values: { run: live(true) }, ...o });

  it('kan betjenes: operatør, forbindelse oppe, frisk værdi', () => {
    expect(buildHoverInfo(base()).operation).toMatchObject({ can: true, reason: null });
  });
  it('en symbol-konfiguration der kan betjenes, kan betjenes', () => {
    expect(buildHoverInfo(input({ symbol: sym() })).operation).toMatchObject({ can: true });
  });
  it('passivt symbol: kun visning', () => {
    expect(buildHoverInfo(input({ symbol: sym({ passive: true }) })).operation).toMatchObject({ can: false, reason: 'passive' });
    expect(buildHoverInfo(input({ symbol: sym({ op: 'view' }) })).operation.reason).toBe('no-operation');
  });
  it('manglende rettighed (viewer)', () => {
    expect(buildHoverInfo(base({ canOperate: false })).operation).toMatchObject({ can: false, reason: 'no-right' });
  });
  it('deaktiveret tegning går forud for alt andet', () => {
    expect(buildHoverInfo(base({ drawingDisabled: true, canOperate: false })).operation.reason).toBe('drawing-disabled');
  });
  it('forbindelsen til SCADA-serveren er væk', () => {
    expect(buildHoverInfo(base({ connected: false })).operation).toMatchObject({ can: false, reason: 'server-offline' });
  });
  it('PLC offline: navngiver PLC og tilstand', () => {
    const o = buildHoverInfo(base({ plcs: plcs('error') })).operation;
    expect(o).toMatchObject({ can: false, reason: 'plc-offline' });
    expect(o.text).toContain('Varme');
    expect(o.text).toContain('fejl');
  });
  it('NY-12: fjernbetjening spærret på tagets PLC — forklaringen står i teksten og går forud for PLC-tilstanden', () => {
    const locked: Record<string, PlcSummary> = { plc1: { name: 'Varme', state: 'ok', message: '', sse: null,
      remote: { locked: true, sources: ['local'], text: "PLC'en er i lokal betjening — fjernbetjening er spærret (signal: Lokal)" } } };
    const o = buildHoverInfo(base({ plcs: locked })).operation;
    expect(o).toMatchObject({ can: false, reason: 'remote-locked' });
    expect(o.text).toContain('lokal betjening');
    const free: Record<string, PlcSummary> = { plc1: { name: 'Varme', state: 'ok', message: '', sse: null, remote: { locked: false, sources: [], text: '' } } };
    expect(buildHoverInfo(base({ plcs: free })).operation).toMatchObject({ can: true });
  });
  it('tagget kan ikke skrives', () => {
    expect(buildHoverInfo(base({ tags: { run: meta({ writable: false }) } })).operation).toMatchObject({ can: false, reason: 'tag-readonly' });
  });
  it('værdi uden frisk kvalitet spærrer; en puls kræver kun forbindelsen', () => {
    expect(buildHoverInfo(base({ values: { run: live(true, 'bad') } })).operation).toMatchObject({ can: false, reason: 'bad-quality' });
    expect(buildHoverInfo(base({ values: {} })).operation.reason).toBe('bad-quality');
    const pulse = input({ bindings: [bind('pumpe', 'reset', 'click:pulse')], tags: { reset: meta() }, values: { reset: live(false, 'bad') } });
    expect(buildHoverInfo(pulse).operation).toMatchObject({ can: true });
  });
  it('navigation og trendgraf er ikke betjening, men må åbnes af en viewer', () => {
    const goto = input({ bindings: [bind('pumpe', '', 'click:goto')], canOperate: false });
    expect(buildHoverInfo(goto).operation).toMatchObject({ can: true });
    const chart = input({ symbol: sym({ op: 'view', chart: { tags: ['a'] } as SymbolView['chart'] }), canOperate: false });
    expect(buildHoverInfo(chart).operation).toMatchObject({ can: true });
  });
});

describe('pickHoverElement og ageText', () => {
  const symbols = { grp: sym() };
  const bound = boundElements([bind('del', 't'), bind('x', 't', 'fill', { symbol: 'sym2' })]);
  it('vælger det nærmeste led med symbol, binding, navn eller forklaring — ellers intet', () => {
    expect(pickHoverElement([{ id: 'ren', name: '' }, { id: 'grp', name: '' }], bound, symbols, {})).toBe('grp');
    expect(pickHoverElement([{ id: 'del', name: '' }, { id: 'grp', name: '' }], bound, symbols, {})).toBe('grp');   // en del af et symbol giver hele symbolet
    expect(pickHoverElement([{ id: 'del', name: '' }, { id: 'andet', name: '' }], bound, symbols, {})).toBe('del');
    expect(pickHoverElement([{ id: 'a', name: 'Navn' }], bound, {}, {})).toBe('a');
    expect(pickHoverElement([{ id: 'a', name: '' }], bound, {}, { a: 'Forklaring' })).toBe('a');
    expect(pickHoverElement([{ id: 'sym2', name: '' }], bound, {}, {})).toBe('sym2');
    expect(pickHoverElement([{ id: 'a', name: ' ' }, { id: '', name: 'x' }], bound, {}, {})).toBeNull();
  });
  it('alder', () => {
    expect(ageText(undefined, NOW)).toBeNull();
    expect(ageText(0, NOW)).toBeNull();
    expect(ageText(NOW / 1000 - 1, NOW)).toBe('lige nu');
    expect(ageText(NOW / 1000 - 30, NOW)).toBe('for 30 s siden');
    expect(ageText(NOW / 1000 - 7200, NOW)).toBe('for 2 t siden');
    expect(ageText(NOW / 1000 + 50, NOW)).toBe('lige nu');   // serverens ur lidt forud
  });
});
