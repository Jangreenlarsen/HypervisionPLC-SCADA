import { describe, expect, it } from 'vitest';
import { canInstall, fmtSize, githubOffer, isFinished, pickUpload, progressText, resultOf, signatureText, uploadUrl, type LastRun, type Relation, type Staged, type UpdateStatus } from './updateUi';

const staged = (relation: Staged['relation']): Staged => ({
  version: '0.50.0', build: '0071', sha256: 'a'.repeat(64), size: 1000, files: 10, relation, uploaded_by: 'jan', uploaded_at: 1,
});
const status = (over: Partial<UpdateStatus> = {}): UpdateStatus => ({
  enabled: true, current: { version: '0.49.0', build: '0070' }, staged: staged('newer'), state: 'idle', last: null, busy: false, log: [], ...over,
});
const last = (state: string, ts = 100): LastRun => ({ state, message: 'besked', from: '0.49.0', to: '0.50.0', by: 'jan', ts });

describe('canInstall', () => {
  it('nyere pakke kan installeres', () => expect(canInstall(status(), false)).toBe(true));
  it('ældre pakke kan aldrig installeres', () => {
    expect(canInstall(status({ staged: staged('older') }), true)).toBe(false);
  });
  it('samme version kræver den ekstra bekræftelse', () => {
    expect(canInstall(status({ staged: staged('same') }), false)).toBe(false);
    expect(canInstall(status({ staged: staged('same') }), true)).toBe(true);
  });
  it('ikke aktiveret, optaget, ingen pakke eller ingen status giver nej', () => {
    expect(canInstall(status({ enabled: false }), false)).toBe(false);
    expect(canInstall(status({ busy: true, state: 'applying' }), false)).toBe(false);
    expect(canInstall(status({ staged: null }), false)).toBe(false);
    expect(canInstall(null, false)).toBe(false);
  });
});

describe('resultOf', () => {
  it('succes, tilbagerulning og fejl får hver sin slags besked', () => {
    expect(resultOf(last('done'))).toMatchObject({ kind: 'ok' });
    expect(resultOf(last('rolled_back'))).toMatchObject({ kind: 'warn' });
    expect(resultOf(last('failed'))).toMatchObject({ kind: 'error' });
    expect(resultOf(last('done'))!.text).toContain('0.49.0 → 0.50.0');
  });
  it('en igangværende eller ingen kørsel giver intet resultat', () => {
    expect(resultOf(last('applying'))).toBeNull();
    expect(resultOf(null)).toBeNull();
  });
});

describe('forløbet', () => {
  it('progressText: genstart, optaget, gået i stå og ingenting', () => {
    expect(progressText(null, true)).toContain('genstarter');
    expect(progressText(status({ busy: true, state: 'applying', last: last('applying') }), false)).toBe('besked');
    expect(progressText(status({ state: 'stalled' }), false)).toContain('gået i stå');
    expect(progressText(status(), false)).toBe('');
  });

  it('isFinished kun for en endelig tilstand fra efter vi startede', () => {
    expect(isFinished(status({ last: last('done', 200) }), 100)).toBe(true);
    expect(isFinished(status({ last: last('done', 50) }), 100)).toBe(false);        // en gammel kørsel
    expect(isFinished(status({ last: last('applying', 200), busy: true }), 100)).toBe(false);
    expect(isFinished(status({ last: last('rolled_back', 200) }), 100)).toBe(true);
    expect(isFinished(null, 0)).toBe(false);
  });
});

describe('fmtSize', () => {
  it('kB og MB', () => {
    expect(fmtSize(500)).toBe('1 kB');
    expect(fmtSize(2048)).toBe('2 kB');
    expect(fmtSize(6.5 * 1024 * 1024)).toBe('6.5 MB');
  });
});

describe('githubOffer', () => {
  const rel = (relation: Relation) => ({ tag: 'v9.0.0', name: 'scada-9.0.0-b0009.tar', size: 1, published_at: null, url: null,
    notes: '', version: '9.0.0', build: '0009', relation });
  it('tilbyder hentning af en nyere version og genhentning af samme, men aldrig en ældre', () => {
    expect(githubOffer(null)).toBeNull();
    expect(githubOffer(rel('newer'))).toMatchObject({ canDownload: true, label: 'Hent og klargør' });
    expect(githubOffer(rel('same'))).toMatchObject({ canDownload: true, label: 'Hent igen' });
    expect(githubOffer(rel('older'))?.canDownload).toBe(false);
    expect(githubOffer(rel('unknown'))?.canDownload).toBe(false);
  });
});

describe('signerede pakker (SIK-4)', () => {
  const f = (name: string, size = 100) => ({ name, size });
  it('vælger én pakke og dens .sig — rækkefølgen er ligegyldig', () => {
    const r = pickUpload([f('scada-6.34.0-b0482.tar.sig', 89), f('scada-6.34.0-b0482.tar', 5e7)]);
    expect(r.error).toBe('');
    expect(r.pkg?.name).toBe('scada-6.34.0-b0482.tar');
    expect(r.sig?.name).toBe('scada-6.34.0-b0482.tar.sig');
  });
  it('uden .sig sendes pakken alene (serveren afviser den med en klar besked)', () => {
    const r = pickUpload([f('scada-6.34.0-b0482.tar')]);
    expect(r.error).toBe('');
    expect(r.sig).toBeNull();
  });
  it('afviser kun .sig, to pakker, to signaturer og en for stor .sig', () => {
    expect(pickUpload([f('a.tar.sig')]).error).toMatch(/selve pakken/);
    expect(pickUpload([f('a.tar'), f('b.tar')]).error).toMatch(/kun én pakke/);
    expect(pickUpload([f('a.tar'), f('a.tar.sig'), f('b.tar.sig')]).error).toMatch(/kun én signaturfil/);
    expect(pickUpload([f('a.tar'), f('A.TAR.SIG', 5000)]).error).toMatch(/for stor/);
    expect(pickUpload([])).toEqual({ pkg: null, sig: null, error: '' });
    expect(pickUpload(null).pkg).toBeNull();
  });
  it('koder signaturen i adressen (+ og / i base64)', () => {
    expect(uploadUrl('/api/x', null)).toBe('/api/x');
    expect(uploadUrl('/api/x', '  ')).toBe('/api/x');
    expect(uploadUrl('/api/x', 'ab+c/d==\n')).toBe('/api/x?signature=ab%2Bc%2Fd%3D%3D');
  });
  it('viser om den klargjorte pakke er signeret', () => {
    expect(signatureText({ ...staged('newer'), signed: true, signature_key: 'udgiver-1.pem', signature_fingerprint: 'abcd' })).toEqual({ ok: true, text: 'Signeret af udgiveren (nøgle udgiver-1.pem · abcd)' });
    expect(signatureText({ ...staged('newer'), signed: false })?.ok).toBe(false);
    expect(signatureText(staged('newer'))).toBeNull();
  });
  it('en usigneret GitHub-udgivelse tilbydes ikke', () => {
    const r = { tag: 'v9.0.0', name: 'scada-9.0.0-b0009.tar', size: 1, published_at: null, url: null, notes: '', version: '9.0.0', build: '0009', relation: 'newer' as Relation };
    expect(githubOffer({ ...r, signed: false })).toMatchObject({ canDownload: false });
    expect(githubOffer({ ...r, signed: true })?.canDownload).toBe(true);
    expect(githubOffer({ ...r, relation: 'older', signed: false })?.text).toMatch(/nyere/);
  });
});
