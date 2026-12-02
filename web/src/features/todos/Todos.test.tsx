// @vitest-environment jsdom
// AC12 bounded /todos reads: TodosProvider never stacks /todos requests, coalesces
// and debounces its reload triggers (P3) and backs off in hidden tabs (P5).
import { act, render } from '@testing-library/react';
import { MemoryRouter, useNavigate, type NavigateFunction } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TodoItem } from '../../api/todos';
import { notifyApprovalsChanged } from '../approvals/meta';
import { notifyTodosChanged } from './events';
import { TodosProvider, useTodos } from './Todos';

// Frozen AC12 thresholds, deliberately not read from the implementation.
const EVENT_QUIET_MS = 2_000;
const BACKGROUND_POLL_MS = 60_000;
const POLL_MS = 15_000;

// A fake /todos endpoint. Like production, the server finishes every request it
// received even when the client aborts and stops waiting for it.
const server = vi.hoisted(() => {
  const SERVER_MS = 1_500;
  const page = (keys: string[], next_cursor: string | null) => ({ items: keys.map((key) => ({ key })), total: keys.length, counts: {}, next_cursor, as_of: '' });
  const s = {
    SERVER_MS, page,
    respond: (_query: { cursor?: string }): unknown => page([], null),
    starts: [] as number[], signals: [] as (AbortSignal | undefined)[], inFlight: 0, maxInFlight: 0, aborted: 0,
    listTodos(query: { cursor?: string } = {}, o: { signal?: AbortSignal } = {}) {
      s.starts.push(Date.now());
      s.signals.push(o.signal);
      s.maxInFlight = Math.max(s.maxInFlight, ++s.inFlight);
      const out = s.respond(query);
      return new Promise((resolve, reject) => {
        let answered = false;
        setTimeout(() => {
          s.inFlight -= 1;
          if (!answered) { answered = true; if (out instanceof Error) reject(out); else resolve(out); }
        }, SERVER_MS);
        o.signal?.addEventListener('abort', () => { if (answered) return; answered = true; s.aborted += 1; reject(new DOMException('aborted', 'AbortError')); });
      });
    },
  };
  return s;
});
const ops = vi.hoisted(() => {
  const listeners = new Set<(e: unknown) => void>();
  const onOperationEvent = (cb: (e: unknown) => void) => { listeners.add(cb); return () => void listeners.delete(cb); };
  return { listeners, onOperationEvent };
});
vi.mock('../../api/todos', async (actual) => ({ ...(await actual<object>()), listTodos: server.listTodos }));
vi.mock('../../auth/AuthProvider', async (actual) => ({ ...(await actual<object>()), useUser: () => ({ id: 'u1' }) }));
vi.mock('../assistant/AssistantProvider', () => ({ useAssistant: () => ({ onOperationEvent: ops.onOperationEvent }) }));

const { SERVER_MS } = server;
let hidden = false;
let navigate: NavigateFunction;
let todos: ReturnType<typeof useTodos>;
function Probe() { navigate = useNavigate(); todos = useTodos(); return null; }
const mount = () => render(<MemoryRouter initialEntries={['/home']}><TodosProvider><Probe /></TodosProvider></MemoryRouter>);
// Step in short acts: React only renders when an act() exits, and a real browser renders within milliseconds.
const advance = async (ms: number) => { for (let left = ms; left > 0; left -= 250) await act(() => vi.advanceTimersByTimeAsync(Math.min(250, left))); };
const go = (path: string) => act(() => { void navigate(path); });
const operationEvent = () => act(() => ops.listeners.forEach((cb) => cb({})));
const setHidden = (value: boolean) => act(() => { hidden = value; document.dispatchEvent(new Event('visibilitychange')); });
const keys = () => todos.items.map((i: TodoItem) => i.key);

beforeEach(() => {
  vi.useFakeTimers({ now: new Date('2026-11-12T08:00:00Z') });
  hidden = false;
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (hidden ? 'hidden' : 'visible') });
  Object.assign(server, { respond: () => server.page([], null), starts: [], signals: [], inFlight: 0, maxInFlight: 0, aborted: 0 });
});
afterEach(() => vi.useRealTimers());

describe('TodosProvider /todos reads (AC12)', () => {
  it('AC12-P3: 5 route changes + 3 operation events within 2 s keep one /todos request in flight and coalesce instead of one request per trigger', async () => {
    mount();
    for (let i = 0; i < 5; i++) {
      await advance(250);
      await go(`/projects/p${i}`);
      if (i % 2 === 0) await operationEvent();
    } // 8 triggers by t = 1.25 s, all while the first read is still running on the server
    await advance(10_000);
    const followUps = server.starts.length - 1;
    expect.soft(server.maxInFlight, 'AC12-P3 at most 1 /todos request in flight at any time').toBeLessThanOrEqual(1);
    expect.soft(server.aborted, 'AC12-P3 a reload asked for while one is in flight is coalesced, not aborted and re-sent').toBe(0);
    expect.soft(followUps, 'AC12-P3 not one /todos request per trigger (8 triggers)').toBeLessThan(8);
    expect.soft(followUps, 'AC12-P3 the coalesced reload still runs once the in-flight read settles').toBeGreaterThanOrEqual(1);
  });

  it('AC12-P3: operation, approval and todo events are debounced into one read after a >= 2 s quiet window', async () => {
    mount();
    await advance(SERVER_MS);
    const before = server.starts.length;
    await operationEvent();
    await advance(500);
    act(() => notifyApprovalsChanged());
    await advance(500);
    act(() => notifyTodosChanged());
    await advance(EVENT_QUIET_MS - 1);
    expect.soft(server.starts.length - before, 'AC12-P3 no event-triggered read inside the 2 s quiet window').toBe(0);
    await advance(SERVER_MS + 1);
    expect.soft(server.starts.length - before, 'AC12-P3 three events -> exactly one debounced read').toBe(1);
  });

  it('AC12-P5: a hidden tab keeps polling, never faster than every 60 s (events and navigation included); becoming visible reloads once and the 15 s poll resumes', async () => {
    mount();
    await advance(2_000);
    await setHidden(true);
    const hiddenAt = Date.now();
    for (let s = 0; s < 300; s += 10) { // five hidden minutes of assistant / approval activity
      await operationEvent();
      act(() => notifyApprovalsChanged());
      if (s === 30) await go('/projects/p1'); // e.g. the assistant navigates while the tab is in the background
      await advance(10_000);
    }
    const visibleAt = Date.now();
    const hiddenReads = server.starts.filter((t) => t > hiddenAt && t < visibleAt);
    const reads = [Math.max(...server.starts.filter((t) => t <= hiddenAt)), ...hiddenReads];
    const gaps = reads.slice(1).map((t, i) => t - reads[i]);
    expect.soft(Math.min(...gaps), 'AC12-P5 hidden-tab /todos reads are >= 60 s apart').toBeGreaterThanOrEqual(BACKGROUND_POLL_MS);
    expect.soft(hiddenReads.length, 'AC12-P5 a hidden tab keeps polling about every 60 s (5 hidden minutes), not never').toBeGreaterThanOrEqual(4);
    await setHidden(false);
    await advance(1_000);
    expect.soft(server.starts.filter((t) => t >= visibleAt).length, 'AC12-P5 becoming visible triggers one reload').toBe(1);
    await advance(2 * POLL_MS);
    expect.soft(server.starts.filter((t) => t >= visibleAt).length, 'AC12-P5 a visible tab keeps the 15 s poll').toBeGreaterThanOrEqual(3);
    expect.soft(server.aborted, 'AC12-P3 no aborted /todos reads').toBe(0);
  });

  it('keeps loading, error, refresh and "more" pagination; a "more" page read is the one /todos request in flight too (AC12-P3)', async () => {
    server.respond = (q) => (q.cursor ? server.page(['b'], null) : server.page(['a'], 'c1'));
    mount();
    expect(todos.loading).toBe(true);
    await advance(SERVER_MS);
    expect(todos).toMatchObject({ loading: false, error: null, data: { next_cursor: 'c1' } });
    expect(keys()).toEqual(['a']);
    act(() => todos.more());
    await advance(SERVER_MS);
    expect(keys()).toEqual(['a', 'b']);
    expect(todos.data?.next_cursor).toBeNull();

    const respond = server.respond;
    server.respond = () => new Error('boom');
    act(() => todos.reload());
    await advance(SERVER_MS);
    expect(todos).toMatchObject({ loading: false, error: new Error('boom') });
    server.respond = respond;
    act(() => todos.reload());
    await advance(SERVER_MS);
    expect(todos.error).toBeNull();
    expect(keys(), 'a fresh first page resets the "more" pages').toEqual(['a']);
    expect(todos.data?.next_cursor).toBe('c1');

    act(() => todos.more());
    await go('/projects/p1'); // a route reload while the page read is in flight
    await advance(3 * SERVER_MS);
    expect.soft(server.maxInFlight, 'AC12-P3 at most 1 /todos request in flight, "more" pages included').toBeLessThanOrEqual(1);
    expect(keys()).toEqual(['a']);
  });

  it('unmount aborts the in-flight /todos read', async () => {
    const view = mount();
    await advance(100);
    const signal = server.signals.at(-1);
    view.unmount();
    expect(signal?.aborted).toBe(true);
  });
});
