import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, errorText, roleAtLeast } from './api';

describe('errorText', () => {
  it('bruger serverens error-felt', () =>
    expect(errorText(400, { error: 'Adgangskoden må ikke være tom' }, 'Bad')).toBe('Adgangskoden må ikke være tom'));
  it('flader FastAPI-liste ud', () => expect(errorText(422, { detail: [{ msg: 'a' }, { msg: 'b' }] }, '')).toBe('a; b'));
  it('blank error falder igennem til fallback', () => expect(errorText(500, { error: '  ' }, 'Server Error')).toBe('Server Error'));
  it('ikke-JSON tekst', () => expect(errorText(502, '<h1>Bad gateway</h1>', '')).toBe('<h1>Bad gateway</h1>'));
  it('intet giver HTTP-status', () => expect(errorText(503, null, '')).toBe('HTTP 503'));
});

describe('api()', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('kaster ApiError med serverens tekst', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: 'Tag findes allerede' }), { status: 409 })));
    await expect(api('POST', '/api/tags', {})).rejects.toMatchObject({ status: 409, message: 'Tag findes allerede' });
  });

  it('et kald med tidsgrænse afbrydes (AbortController) og giver en specifik besked', async () => {
    vi.useFakeTimers();
    try {
      let signal: AbortSignal | undefined;
      vi.stubGlobal('fetch', vi.fn((_p: string, init: RequestInit) => new Promise((_res, rej) => {
        signal = init.signal as AbortSignal;
        signal.addEventListener('abort', () => rej(new DOMException('Aborted', 'AbortError')));
      })));
      const pending = api('POST', '/api/tags/X/pulse', {}, 30_000);
      const assertion = expect(pending).rejects.toMatchObject({ status: 0, message: expect.stringContaining('Intet svar fra SCADA-serveren inden for 30 s') });
      await vi.advanceTimersByTimeAsync(29_999);
      expect(signal!.aborted).toBe(false);
      await vi.advanceTimersByTimeAsync(2);
      expect(signal!.aborted).toBe(true);
      await assertion;
    } finally {
      vi.useRealTimers();
    }
  });

  it('uden tidsgrænse sendes intet signal', async () => {
    const fetchMock = vi.fn(async () => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    await api('GET', '/api/x');
    expect((fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1].signal).toBeUndefined();
  });

  it('netværksfejl giver forståelig besked', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => {
      throw new TypeError('Failed to fetch');
    }));
    await expect(api('GET', '/api/tags')).rejects.toThrow('Ingen forbindelse til SCADA-serveren');
  });

  it('en fil (Blob) sendes uændret som octet-stream, objekter som JSON', async () => {
    const fetchMock = vi.fn(async () => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    const file = new Blob([new Uint8Array([0x1f, 0x8b, 1])]);
    await api('POST', '/api/backup/trends/merge', file);
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.body).toBe(file);
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/octet-stream');
    await api('POST', '/api/tags', { a: 1 });
    const [, init2] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(init2.body).toBe('{"a":1}');
  });

  it('204 giver undefined', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 204 })));
    await expect(api('DELETE', '/api/tags/x')).resolves.toBeUndefined();
  });
});

describe('roller', () => {
  it('driftpanel har operatørens rettigheder — ikke teknikerens', () => {
    expect(roleAtLeast('panel', 'operator')).toBe(true);
    expect(roleAtLeast('panel', 'viewer')).toBe(true);
    expect(roleAtLeast('panel', 'engineer')).toBe(false);
    expect(roleAtLeast('operator', 'panel')).toBe(true);
    expect(roleAtLeast('viewer', 'operator')).toBe(false);
    expect(roleAtLeast('admin', 'engineer')).toBe(true);
    expect(roleAtLeast(undefined, 'viewer')).toBe(false);
  });
});
