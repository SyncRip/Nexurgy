import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, buildUrl, onUnauthorized, openStream, request, setTokenProvider } from './client';

function mockFetch(impl: () => Promise<Response>) {
  const fn = vi.fn(impl);
  vi.stubGlobal('fetch', fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
  setTokenProvider(() => null);
});

describe('api client error parsing', () => {
  it('turns the server error body into a typed ApiError', async () => {
    mockFetch(async () => new Response(JSON.stringify({ error: { code: 'project_code_taken', message: 'project code X is already used', details: { code: 'X' } } }), { status: 409 }));
    const err = await request('/projects', { method: 'POST', body: { code: 'X' } }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 409, code: 'project_code_taken', message: 'project code X is already used', details: { code: 'X' } });
  });

  it('maps a failed fetch to code "network" and a 401 to the global sign-out event', async () => {
    mockFetch(async () => {
      throw new TypeError('Failed to fetch');
    });
    await expect(request('/auth/me')).rejects.toMatchObject({ status: 0, code: 'network' });

    setTokenProvider(() => 'tok');
    const seen: string[] = [];
    const off = onUnauthorized((e) => seen.push(e.code));
    const fetchFn = mockFetch(async () => new Response('', { status: 401 }));
    await expect(request('/auth/me')).rejects.toMatchObject({ status: 401, code: 'unauthorized' });
    off();
    expect(seen).toEqual(['unauthorized']);
    expect((fetchFn.mock.calls[0] as unknown as [string, RequestInit])[1].headers).toMatchObject({ Authorization: 'Bearer tok' });
  });
});

describe('Retry-After (AC06)', () => {
  const busy = () => new Response(JSON.stringify({ error: { code: 'database_busy', message: 'busy', details: { phase: 'connect' } } }),
    { status: 503, headers: { 'Retry-After': '5' } });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('sends a read again only after the time the server named, at most three times, and holds every read until then', async () => {
    vi.useFakeTimers({ now: 1_000_000 });
    const answers = [busy(), busy(), new Response('{"ok": true}', { status: 200 })];
    const fetchFn = mockFetch(async () => answers.shift() ?? busy());
    const recovered = request('/runs/r/progress');
    await vi.advanceTimersByTimeAsync(4_999);
    expect(fetchFn).toHaveBeenCalledTimes(1); // never earlier than the header
    await vi.advanceTimersByTimeAsync(1);
    expect(fetchFn).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(5_000);
    await expect(recovered).resolves.toEqual({ ok: true });

    const bounded = request('/runs/r/progress').catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await bounded).toMatchObject({ status: 503, code: 'database_busy' });
    expect(fetchFn).toHaveBeenCalledTimes(6); // three attempts for this read, then its caller decides

    const next = request('/runs/r').catch((e: unknown) => e); // another read (a poll) waits for the last Retry-After too
    await vi.advanceTimersByTimeAsync(4_999);
    expect(fetchFn).toHaveBeenCalledTimes(6);
    const aborted = new AbortController();
    const stream = openStream(buildUrl('/runs/r/events'), aborted.signal); // the live stream waits at the gate too
    aborted.abort(); // the caller's own end stops its wait: nothing is sent
    expect(await stream).toBeNull();
    await vi.advanceTimersByTimeAsync(1);
    expect(fetchFn).toHaveBeenCalledTimes(7);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await next).toMatchObject({ status: 503 });
    expect(fetchFn).toHaveBeenCalledTimes(9);
  });

  it('AC39: a caller\'s combined deadline ends a Retry-After wait or a hung read with its own reason, never "network"', async () => {
    vi.useFakeTimers({ now: 9_000_000 });
    const fetchFn = mockFetch(async () => busy());
    const deadline = new AbortController();
    const waiting = request('/assemblies/revisions/a2/scene', { signal: AbortSignal.any([new AbortController().signal, deadline.signal]) })
      .catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(2_000); // inside the 5 s Retry-After
    deadline.abort(new DOMException('preview timed out', 'TimeoutError'));
    expect(await waiting).toMatchObject({ name: 'TimeoutError' });
    expect(fetchFn).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_000);
    vi.stubGlobal('fetch', vi.fn((_url: string, init: RequestInit) =>
      new Promise((_, reject) => init.signal!.addEventListener('abort', () => reject(init.signal!.reason)))));
    const late = new AbortController();
    const hung = request('/blobs/mesh-b', { signal: late.signal }).catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(1); // the read is in flight
    late.abort(new DOMException('preview timed out', 'TimeoutError'));
    expect(await hung, 'AC39-P2: the timeout is reported as the timeout').toMatchObject({ name: 'TimeoutError' });
  });

  it('never sends a write again on its own', async () => {
    vi.useFakeTimers({ now: 2_000_000 });
    const fetchFn = mockFetch(async () => busy());
    const sent = request('/ai/operations/o/continue', { method: 'POST', body: {} }).catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(await sent).toMatchObject({ status: 503, code: 'database_busy', details: { phase: 'connect' } });
    expect(fetchFn).toHaveBeenCalledTimes(1);
  });
});
