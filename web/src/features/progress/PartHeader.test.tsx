// @vitest-environment jsdom
// B1 of task 11-27-ux-first-minutes (AC7 chat half, AC9): the assembly card's part header — "Parts n/N  ·  phase  ·  updated
// s ago" refreshed on the server clock while the request runs, "still <phase>" after 60 s without a server event, the
// list collapsible under it — in both languages and never with a percentage.
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProgressUnit, RunProgress } from '../../api/progress';
import { resetServerClock } from '../../api/serverClock';
import { I18nProvider } from '../../i18n/I18nProvider';
import { PartHeader } from './PartHeader';
import { run, stage, unit } from './test-fixtures';

const T0 = Date.parse('2026-11-28T10:00:00Z');
const iso = (ms: number) => new Date(ms).toISOString();
const revision = { id: 'r1', part_id: 'p1', label: 'R1', status: 'ready', size: null, operations: [] };
const def = (key: string, status: string, extra: Partial<ProgressUnit> = {}) => unit(`definition:${key}`, status, { title: key, quantity: 1, ...extra });
/** A running assembly run whose latest server event is a part's modelling start at `last`. */
const progress = (last: number): RunProgress => ({
  ...run('running', [stage('assembly', 'running', [
    def('Base plate', 'built', { revision }),
    def('Column', 'pending', { quantity: 2, budget: { cap_s: 600, extended_s: 0, used_s: 0, remaining_s: 600, window_s: null, bound: null,
      running_since: iso(last), extensions: [] } }),
    def('Cap', 'needs_clarification'),
  ], { node_type: 'assembly_from_spec', started_at: iso(T0 - 120_000), finished_at: null })]),
  started_at: iso(T0 - 180_000), finished_at: null,
});
const line = () => document.querySelector('.part-head-line')!.textContent;
function show(p: RunProgress, running = true, lang = 'en') {
  localStorage.setItem('partroute.lang', lang);
  return render(h(I18nProvider, null, h(PartHeader, { planned: null, progress: p, running })));
}

describe('PartHeader', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(T0);
    resetServerClock();
  });
  afterEach(() => {
    vi.useRealTimers();
    localStorage.clear();
  });

  it('says parts n/N, the phase and when the request last changed, refreshed at least every 15 s (AC9)', () => {
    show(progress(T0 - 10_000));
    expect(line()).toBe('Parts 1/3 · building parts · updated 10 s ago');
    for (const s of [25, 40, 55]) {
      act(() => { vi.advanceTimersByTime(15_000); });
      expect(line()).toBe(`Parts 1/3 · building parts · updated ${s} s ago`);
    }
  });

  it('says the request is still in its phase once no server event changed it for 60 s, until one does (AC9)', () => {
    const view = show(progress(T0 - 59_000));
    expect(line()).toContain('updated 59 s ago');
    act(() => { vi.advanceTimersByTime(1_000); });
    expect(line()).toBe('Parts 1/3 · still building parts, no new event for 1 min');
    act(() => { vi.advanceTimersByTime(65_000); });
    expect(line()).toBe('Parts 1/3 · still building parts, no new event for 2 min');
    view.rerender(h(I18nProvider, null, h(PartHeader, { planned: null, progress: progress(T0 + 60_000), running: true })));
    expect(line()).toBe('Parts 1/3 · building parts · updated 6 s ago');
  });

  it('keeps the list collapsible under the line, every row with its state in words', () => {
    show(progress(T0 - 10_000));
    const list = document.querySelector<HTMLDetailsElement>('details.part-head-list')!;
    expect(list.open).toBe(false);
    fireEvent.click(screen.getByText('Part list (3)'));
    expect(list.open).toBe(true);
    const rows = [...list.querySelectorAll('.pl-row')].map((r) => r.textContent!.replace(/\s+/g, ' ').trim());
    expect(rows).toEqual(['Base plate ×1Built', 'Column ×2Modelling10 s so far', 'Cap ×1FailedNeeds answers']);
  });

  it('stops ticking when the request no longer runs, and reads the same in Chinese without a percentage', () => {
    show(progress(T0 - 10_000), false);
    expect(line()).toBe('Parts 1/3 · building parts');
    act(() => { vi.advanceTimersByTime(120_000); });
    expect(line()).toBe('Parts 1/3 · building parts');
    cleanup();
    show(progress(T0 + 50_000), true, 'zh'); // 120 s later: quiet for 70 s
    expect(line()).toBe('零件 1/3 · 仍在建零件，已 1 分钟无新进展');
    fireEvent.click(screen.getByText('零件清单（3）'));
    expect(document.querySelector('.part-head')!.textContent).toContain('待补充信息');
    for (const lang of ['zh', 'en']) {
      cleanup();
      show(progress(T0 - 10_000), true, lang);
      expect(document.body.textContent).not.toContain('%');
      expect(document.querySelector('[role="progressbar"], progress')).toBeNull();
    }
  });

  it('shows nothing before a run and no rows; a finished run reads finished', () => {
    localStorage.setItem('partroute.lang', 'en');
    const empty = render(h(I18nProvider, null, h(PartHeader, { planned: null, progress: null, running: true })));
    expect(empty.container.innerHTML).toBe('');
    cleanup();
    show({ ...progress(T0 - 10_000), status: 'succeeded', finished_at: iso(T0 - 5_000) }, false);
    expect(line()).toBe('Parts 1/3 · finished');
  });
});
