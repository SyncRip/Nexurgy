// @vitest-environment jsdom
// A of task 11-27-ux-first-minutes (AC3): on a mounted request clock, the estimate line turns into "taking longer than
// estimated" with what the request does now within 5 s of the elapsed time passing the upper bound shown (the
// clock's 1 s tick on the server's time), in both languages; the clock itself never changes for it.
import { act, cleanup, render } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiRequestTiming } from '../../api/assistant';
import { resetServerClock } from '../../api/serverClock';
import { I18nProvider } from '../../i18n/I18nProvider';
import { RequestClock } from './RequestClock';

const T0 = Date.parse('2026-11-28T10:00:00Z');
const iso = (ms: number) => new Date(ms).toISOString();
/** A request accepted 117 s ago whose estimate's upper bound is 120 s. */
const timing = (over: Partial<AiRequestTiming> = {}): AiRequestTiming => ({
  accepted_at: iso(T0 - 117_000),
  terminal_at: null,
  chain: { attempt: 1, first_operation_id: 'root', accepted_at: iso(T0 - 117_000) },
  activity: { kind: 'model_call', detail: 'orchestrator', since: iso(T0 - 30_000), source: 'turn' },
  estimate: { low_s: 60, high_s: 120, n: 9, basis: { policy: 'turbo', input: 'text' } },
  ...over,
});
const text = (selector: string) => document.querySelector(selector)?.textContent ?? null;
const tick = () => act(() => { vi.advanceTimersByTime(1_000); });

function show(t: AiRequestTiming, lang: 'en' | 'zh') {
  localStorage.setItem('partroute.lang', lang);
  return render(h(I18nProvider, null, h(RequestClock, { timing: t })));
}

describe('RequestClock estimate line (AC3)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(T0);
    resetServerClock();
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    localStorage.clear();
  });

  const cases = [
    ['en', 'Estimated 1–2 min · based on 9 similar requests', 'Taking longer than estimated · now: Model request · Project manager'],
    ['zh', '预计 1–2 分钟 · 依据 9 个同类请求', '比预估久 · 正在：模型调用中 · 项目经理'],
  ] as const;
  for (const [lang, range, over] of cases) {
    // 149 s shows "1–2 min" as well: the bound the person reads is 2 min, so the line turns at 2 min, not at 149 s
    for (const high_s of [120, 149]) {
      it(`says it takes longer within 5 s of passing the upper bound shown, on the clock's tick (${lang}, high_s ${high_s})`, () => {
        show(timing({ estimate: { low_s: 60, high_s, n: 9, basis: { policy: 'turbo', input: 'text' } } }), lang);
        expect(text('.req-estimate')).toBe(range);
        const clock = () => text('.req-clock');
        let seconds = 117;
        while (text('.req-estimate') === range && seconds < 160) {
          tick();
          seconds += 1;
        }
        expect(text('.req-estimate')).toBe(over);
        expect(seconds).toBeGreaterThan(120); // passed, not reached
        expect(seconds - 120).toBeLessThanOrEqual(5);
        expect(clock()).toContain(lang === 'en' ? 'request time 2 min 1 s' : '请求已用 2 min 1 s'); // the clock goes on as before
      });
    }
  }

  it('drops the line at the terminal and shows none while the request waits for the person', () => {
    const view = show(timing(), 'en');
    view.rerender(h(I18nProvider, null, h(RequestClock, { timing: timing({ terminal_at: iso(T0), activity: null, estimate: undefined }) })));
    expect(document.querySelector('.req-estimate')).toBeNull();
    view.rerender(h(I18nProvider, null, h(RequestClock, { timing: timing({ activity: null, estimate: undefined }) })));
    tick();
    expect(document.querySelector('.req-estimate')).toBeNull();
  });
});
