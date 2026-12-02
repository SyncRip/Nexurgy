// @vitest-environment jsdom
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { EVAL_JOB_STATUSES, EVAL_NOT_RUN_REASONS, type EvalJob, type EvalJobsQuery, type EvalQueue } from '../../api/evaluation';
import { I18nProvider } from '../../i18n/I18nProvider';
import { QUEUE_REFRESH_MS, QueueView } from './QueueView';

const mocks = vi.hoisted(() => ({ getEvalQueue: vi.fn(), getEvalJobs: vi.fn(), cancelEvalJob: vi.fn() }));
vi.mock('../../api/evaluation', async (original) => ({ ...(await original<typeof import('../../api/evaluation')>()), ...mocks }));

const ID = '11111111-2222-4333-8444-555555555555';
const job = (over: Partial<EvalJob> = {}): EvalJob => ({
  id: ID, kind: 'redo', task_kind: 'part_model', status: 'queued', priority: 2, attempt: 0, max_attempts: 2, yields: 0, cancel_requested: false,
  enqueued_at: '2026-11-22T10:00:00+00:00', deadline_at: '2026-11-22T16:00:00+00:00', started_at: null, finished_at: null, not_run_reason: null,
  error_code: null, worker_id: null, model: { config_id: 'a', label: 'Alpha', model_id: 'gpt-a' }, test: null, subject_id: null, run_id: null, ...over,
});
const zeros = () => Object.fromEntries(EVAL_JOB_STATUSES.map((s) => [s, 0])) as EvalQueue['counts']['redo'];
const queue = (over: Partial<EvalQueue> = {}): EvalQueue => ({
  limit_now: 2,
  counts: { redo: { ...zeros(), queued: 1, running: 1, succeeded: 3, not_run: 2 }, review: zeros(), fixed_case: zeros(), reviewer_test: zeros() },
  oldest_wait_s: { redo: 90, review: null, fixed_case: null, reviewer_test: null },
  not_run: { ...(Object.fromEntries(EVAL_NOT_RUN_REASONS.map((r) => [r, 0])) as EvalQueue['not_run']), max_wait: 1, yielded: 1 },
  running: [job({ id: 'aaaaaaaa-0000-4000-8000-000000000001', status: 'running', attempt: 1, started_at: '2026-11-22T10:01:00+00:00', worker_id: 'host-1:12:dedicated' })],
  workers: [{ worker_id: 'host-1:12:dedicated', role: 'dedicated', seen_s: 12.3, code_version: 'abc123', threads: 2, cad_slots: 1 }],
  worker_fresh_s: 60,
  ...over,
});

/** Waits until the selector matches (waitFor retries only while its callback throws). */
const element = (root: ParentNode, selector: string) => waitFor(() => {
  const found = root.querySelector<HTMLElement>(selector);
  if (!found) throw new Error(`no ${selector}`);
  return found;
});

/** A job list of 120 jobs, served a page at a time; a job's id starts with its position, zero-padded. */
const page120 = (q: EvalJobsQuery) => {
  const offset = q.offset ?? 0;
  const n = Math.max(0, Math.min(50, 120 - offset));
  return Promise.resolve({ items: Array.from({ length: n }, (_, i) => job({ id: `${String(offset + i).padStart(8, '0')}-0000-4000-8000-000000000000`, status: 'succeeded' })), total: 120 });
};

const renderQueue = () => {
  localStorage.setItem('partroute.lang', 'en');
  return render(<I18nProvider><QueueView /></I18nProvider>);
};

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getEvalQueue.mockResolvedValue(queue());
  mocks.getEvalJobs.mockResolvedValue({ items: [job()], total: 1 });
});
afterEach(() => vi.useRealTimers());

describe('queue view', () => {
  it('shows the limit, counts by kind and status, the oldest wait, not-run reasons, running jobs and workers seen', async () => {
    const { container } = renderQueue();
    expect(await screen.findByText('Parallel limit now: 2')).toBeTruthy();
    const redo = container.querySelector('[data-eval-count-kind="redo"]') as HTMLElement;
    expect([...redo.querySelectorAll('td')].map((td) => td.textContent)).toEqual(['1', '1', '3', '0', '0', '2', '1 min 30 s']);
    expect((container.querySelector('[data-eval-count-kind="review"]') as HTMLElement).textContent).toContain('—');
    expect((container.querySelector('[data-eval-reason="max_wait"]') as HTMLElement).textContent).toBe('Waited too long1');
    expect(container.querySelectorAll('[data-eval-reason]')).toHaveLength(EVAL_NOT_RUN_REASONS.length);
    expect(container.querySelector('[data-eval-job="aaaaaaaa-0000-4000-8000-000000000001"]')?.textContent).toContain('Running');
    const worker = container.querySelector('[data-eval-worker="host-1:12:dedicated"]') as HTMLElement;
    expect(worker.textContent).toContain('seen 12 s ago');
    expect(worker.textContent).toContain('Dedicated worker');
    expect(worker.textContent).toContain('abc123');
  });

  it('renders the job fields only, never anything else a row might carry', async () => {
    const extra = {
      params: { prompt: 'PRIVATE PROMPT TEXT', steps: 2 }, summary: { note: 'SECRET SUMMARY' }, dedupe_key: 'redo:secret-key',
      model_snapshot: { api_key_ref: 'SECRET_REF' },
    };
    mocks.getEvalJobs.mockResolvedValue({
      items: [{
        ...job({ kind: 'fixed_case', task_kind: null, status: 'failed', deadline_at: null, error_code: 'hard_cap', test: 'sleep', subject_id: 'bbbbbbbb-0000-4000-8000-000000000002', run_id: 'cccccccc-0000-4000-8000-000000000003', model: null }),
        ...extra,
      } as EvalJob],
      total: 1,
    });
    const { container } = renderQueue();
    const row = await element(container, `[data-eval-job="${ID}"]`);
    expect(row.textContent).toContain('11111111');
    expect(row.textContent).toContain('Fixed case');
    expect(row.textContent).toContain('Failed');
    expect(row.textContent).toContain('never expires');
    expect(row.textContent).toContain('hard_cap');
    expect(row.textContent).toContain('test: sleep');
    expect(row.textContent).toContain('subject bbbbbbbb');
    expect(row.textContent).toContain('run cccccccc');
    for (const secret of ['PRIVATE PROMPT TEXT', 'SECRET SUMMARY', 'redo:secret-key', 'SECRET_REF']) expect(document.body.innerHTML).not.toContain(secret);
    // a finished job offers no cancel
    expect(within(row).queryByRole('button')).toBeNull();
  });

  it('asks for confirmation before cancelling, and cancels only after it', async () => {
    mocks.cancelEvalJob.mockResolvedValue({ job: job({ status: 'cancelled', finished_at: '2026-11-22T10:05:00+00:00' }) });
    const user = userEvent.setup();
    renderQueue();
    await user.click(await screen.findByRole('button', { name: 'Cancel job 11111111' }));
    let dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('The queued job ends as cancelled now.');
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(mocks.cancelEvalJob).not.toHaveBeenCalled();

    const loads = mocks.getEvalQueue.mock.calls.length;
    await user.click(screen.getByRole('button', { name: 'Cancel job 11111111' }));
    dialog = await screen.findByRole('alertdialog');
    await user.click(within(dialog).getByRole('button', { name: 'Cancel job' }));
    expect(mocks.cancelEvalJob).toHaveBeenCalledWith(ID);
    expect(await screen.findByText('Job cancelled.')).toBeTruthy();
    await waitFor(() => expect(mocks.getEvalQueue.mock.calls.length).toBeGreaterThan(loads));
  });

  it('asks a running job to stop and offers no second cancel once it was asked', async () => {
    const running = queue().running[0];
    mocks.cancelEvalJob.mockResolvedValue({ job: { ...running, cancel_requested: true } });
    const user = userEvent.setup();
    const { unmount } = renderQueue();
    await user.click(await screen.findByRole('button', { name: 'Cancel job aaaaaaaa' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('The running job is asked to stop');
    await user.click(within(dialog).getByRole('button', { name: 'Cancel job' }));
    expect(await screen.findByText('Stop requested; the job ends at its next check.')).toBeTruthy();
    unmount();

    mocks.getEvalQueue.mockResolvedValue(queue({ running: [{ ...running, cancel_requested: true }] }));
    const again = renderQueue();
    const row = await element(again.container, `[data-eval-job="${running.id}"]`);
    expect(row.textContent).toContain('Stop requested');
    expect(within(row).queryByRole('button')).toBeNull();
  });

  it('shows "Stop requested" only while a job runs, never on a cancelled or otherwise ended one', async () => {
    const ids = { running: 'aaaaaaaa-0000-4000-8000-00000000000a', queuedCancelled: 'bbbbbbbb-0000-4000-8000-00000000000b',
      stoppedCancelled: 'cccccccc-0000-4000-8000-00000000000c', succeeded: 'dddddddd-0000-4000-8000-00000000000d' };
    mocks.getEvalJobs.mockResolvedValue({
      items: [
        job({ id: ids.running, status: 'running', attempt: 1, cancel_requested: true }),
        job({ id: ids.queuedCancelled, status: 'cancelled', cancel_requested: true, finished_at: '2026-11-22T10:05:00+00:00' }),
        job({ id: ids.stoppedCancelled, status: 'cancelled', attempt: 1, cancel_requested: true, finished_at: '2026-11-22T10:06:00+00:00' }),
        job({ id: ids.succeeded, status: 'succeeded', attempt: 1, cancel_requested: true, finished_at: '2026-11-22T10:07:00+00:00' }),
      ],
      total: 4,
    });
    const { container } = renderQueue();
    const row = (id: string) => element(container, `.ev-jobs [data-eval-job="${id}"]`);
    expect((await row(ids.running)).textContent).toContain('Stop requested');
    for (const id of [ids.queuedCancelled, ids.stoppedCancelled, ids.succeeded]) {
      const ended = await row(id);
      expect(ended.textContent).not.toContain('Stop requested');
      expect(within(ended).queryByRole('button')).toBeNull();
    }
    expect((await row(ids.queuedCancelled)).textContent).toContain('Cancelled');
  });

  it('lists the workers seen within the freshness window as running first and folds the stopped ones away with their count', async () => {
    mocks.getEvalQueue.mockResolvedValue(queue({
      worker_fresh_s: 60,
      workers: [
        { worker_id: 'api-1:8:fallback', role: 'fallback', seen_s: 2, code_version: 'abc123', threads: 1, cad_slots: 1 },
        { worker_id: 'host-2:8:dedicated', role: 'dedicated', seen_s: 59.9, code_version: 'abc123', threads: 2, cad_slots: 1 },
        { worker_id: 'host-3:8:dedicated', role: 'dedicated', seen_s: 60, code_version: 'abc123', threads: 2, cad_slots: 1 },
        { worker_id: 'host-4:8:dedicated', role: 'dedicated', seen_s: 1560, code_version: null, threads: 2, cad_slots: 1 },
      ],
    }));
    const { container } = renderQueue();
    await screen.findByText('Parallel limit now: 2');
    expect(screen.getByText('A worker seen within the last 1 min is running; one not seen for longer has stopped (its row is removed after a day).')).toBeTruthy();
    const states = [...container.querySelectorAll<HTMLElement>('[data-eval-worker]')].map((r) => [r.dataset.evalWorker, r.dataset.evalWorkerState]);
    expect(states).toEqual([
      ['api-1:8:fallback', 'running'], ['host-2:8:dedicated', 'running'], ['host-3:8:dedicated', 'stopped'], ['host-4:8:dedicated', 'stopped'],
    ]);
    const running = container.querySelector('[data-eval-worker="host-2:8:dedicated"]') as HTMLElement;
    expect(running.closest('details')).toBeNull();
    expect(running.textContent).toContain('Running');
    expect(running.textContent).toContain('seen 1 min ago');
    const folded = container.querySelector('[data-eval-stopped-workers]') as HTMLDetailsElement;
    expect(folded.open).toBe(false);
    expect(folded.querySelector('summary')?.textContent).toBe('Stopped workers: 2');
    const stopped = folded.querySelector('[data-eval-worker="host-4:8:dedicated"]') as HTMLElement;
    expect(stopped.textContent).toContain('Stopped');
    expect(stopped.textContent).toContain('last seen 26 min ago');
    expect(stopped.textContent).not.toContain('Running');
  });

  it('says plainly that no worker runs when every row is older than the window', async () => {
    mocks.getEvalQueue.mockResolvedValue(queue({
      workers: [{ worker_id: 'host-4:8:dedicated', role: 'dedicated', seen_s: 7200, code_version: null, threads: 2, cad_slots: 1 }],
    }));
    const { container } = renderQueue();
    expect(await screen.findByText('No worker is running now: none was seen within the last 1 min.')).toBeTruthy();
    expect(container.querySelector('[data-eval-stopped-workers] summary')?.textContent).toBe('Stopped workers: 1');
  });

  it('moves focus to the result line after a cancel, never to the page start, also once the row loses its button', async () => {
    const running = queue().running[0];
    const stopping = { ...running, cancel_requested: true };
    mocks.cancelEvalJob.mockResolvedValue({ job: stopping });
    const focus = vi.spyOn(HTMLElement.prototype, 'focus');
    try {
      const user = userEvent.setup();
      const { container } = renderQueue();
      const trigger = await screen.findByRole('button', { name: 'Cancel job aaaaaaaa' });
      await user.click(trigger);
      mocks.getEvalQueue.mockResolvedValue(queue({ running: [stopping] })); // the refresh after the cancel
      await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel job' }));
      const outcome = await element(container, '[data-eval-cancel-outcome]');
      expect(outcome.getAttribute('tabindex')).toBe('-1');
      expect(outcome.textContent).toContain('Stop requested; the job ends at its next check.');
      await waitFor(() => expect(document.activeElement).toBe(outcome));
      // focused asking for the ring, so it shows after this pointer confirm too (`.ev-outcome:focus-visible`, evaluationLayout.test.ts)
      expect(outcome.classList.contains('ev-outcome')).toBe(true);
      const calls = focus.mock.calls.filter((_, i) => focus.mock.contexts[i] === outcome);
      expect(calls).toEqual([[{ focusVisible: true }]]);
      await waitFor(() => expect(within(container.querySelector(`[data-eval-job="${running.id}"]`) as HTMLElement).queryByRole('button')).toBeNull());
      expect(document.activeElement).toBe(outcome);
      expect(document.activeElement).not.toBe(document.body);
    } finally {
      focus.mockRestore();
    }
  });

  it('keeps keyboard focus on Refresh while it reloads and ignores presses until the reload ends', async () => {
    const user = userEvent.setup();
    renderQueue();
    await screen.findByText('Parallel limit now: 2');
    const refresh = screen.getByRole('button', { name: 'Refresh' });
    let answer: (q: EvalQueue) => void = () => {};
    mocks.getEvalQueue.mockImplementation(() => new Promise<EvalQueue>((resolve) => { answer = resolve; }));
    const loads = mocks.getEvalQueue.mock.calls.length;
    refresh.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(refresh.getAttribute('aria-busy')).toBe('true'));
    expect(mocks.getEvalQueue.mock.calls.length).toBe(loads + 1);
    expect(document.activeElement, 'focus stays on the button while it loads').toBe(refresh);
    expect((refresh as HTMLButtonElement).disabled, 'never natively disabled: that drops focus to the page start').toBe(false);
    expect(refresh.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByRole('button', { name: 'Refresh' }), 'the same button keeps its name').toBe(refresh);
    await user.keyboard('{Enter}');
    await user.click(refresh);
    expect(mocks.getEvalQueue.mock.calls.length, 'no second reload while one runs').toBe(loads + 1);

    await act(async () => { answer(queue({ limit_now: 3 })); });
    expect(await screen.findByText('Parallel limit now: 3')).toBeTruthy();
    await waitFor(() => expect(refresh.getAttribute('aria-busy')).toBeNull());
    expect(refresh.getAttribute('aria-disabled')).not.toBe('true');
    expect(document.activeElement).toBe(refresh);
  });

  it('returns focus to the row button when the dialog is dismissed without a cancel', async () => {
    const user = userEvent.setup();
    renderQueue();
    const trigger = await screen.findByRole('button', { name: 'Cancel job 11111111' });
    // the action cell the narrow-screen rule pins to the table's right edge (evaluationLayout.test.ts)
    expect(trigger.closest('td.act')?.closest('table.ev-jobs')).toBeTruthy();
    await user.click(trigger);
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    expect(mocks.cancelEvalJob).not.toHaveBeenCalled();
  });

  it('says the job had already ended when the server answers 409 job_finished', async () => {
    mocks.cancelEvalJob.mockRejectedValue(new ApiError(409, 'job_finished', 'the job has already ended', { status: 'succeeded' }));
    const user = userEvent.setup();
    renderQueue();
    await user.click(await screen.findByRole('button', { name: 'Cancel job 11111111' }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel job' }));
    expect(await screen.findByText('The job had already ended: Succeeded.')).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  });

  it('pages through the list by its total, and a filter starts again at the first page', async () => {
    mocks.getEvalJobs.mockImplementation(page120);
    const user = userEvent.setup();
    renderQueue();
    expect(await screen.findByText('1–50 of 120')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Previous page' }).getAttribute('aria-disabled')).toBe('true');
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    expect(await screen.findByText('51–100 of 120')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    expect(await screen.findByText('101–120 of 120')).toBeTruthy();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next page' }).getAttribute('aria-disabled')).toBe('true'));
    expect(screen.getByRole('button', { name: 'Previous page' }).getAttribute('aria-disabled')).not.toBe('true');
    expect(mocks.getEvalJobs).toHaveBeenLastCalledWith({ status: null, kind: null, offset: 100, limit: 50 }, expect.anything());

    await user.selectOptions(screen.getByLabelText('Status'), 'queued');
    await waitFor(() => expect(mocks.getEvalJobs).toHaveBeenLastCalledWith({ status: 'queued', kind: null, offset: 0, limit: 50 }, expect.anything()));
    await user.selectOptions(screen.getByLabelText('Kind'), 'review');
    await waitFor(() => expect(mocks.getEvalJobs).toHaveBeenLastCalledWith({ status: 'queued', kind: 'review', offset: 0, limit: 50 }, expect.anything()));
  });

  it('keeps keyboard focus on Next through a loading page to the last one, where it is aria-disabled and a press asks for nothing', async () => {
    // The second page is held until the test lets it answer, to see the button while a page loads.
    let answer: () => void = () => {};
    mocks.getEvalJobs.mockImplementation((q: EvalJobsQuery) => (q.offset === 50 ? new Promise((resolve) => { answer = () => resolve(page120(q)); }) : page120(q)));
    const user = userEvent.setup();
    const { container } = renderQueue();
    expect(await screen.findByText('1–50 of 120')).toBeTruthy();
    const next = screen.getByRole('button', { name: 'Next page' });
    const prev = screen.getByRole('button', { name: 'Previous page' });
    // at the first page Previous is marked, not natively disabled: it stays reachable with Tab
    expect(prev.getAttribute('aria-disabled')).toBe('true');
    expect((prev as HTMLButtonElement).disabled).toBe(false);
    next.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(mocks.getEvalJobs).toHaveBeenLastCalledWith({ status: null, kind: null, offset: 50, limit: 50 }, expect.anything()));
    // while the page loads: the same button, still focused, marked and ignoring presses
    expect(next.getAttribute('aria-disabled')).toBe('true');
    expect((next as HTMLButtonElement).disabled, 'never natively disabled: that drops focus to the page start').toBe(false);
    expect(document.activeElement).toBe(next);
    const loading = mocks.getEvalJobs.mock.calls.length;
    await user.keyboard('{Enter}');
    expect(mocks.getEvalJobs.mock.calls.length, 'no request while a page loads').toBe(loading);
    await act(async () => { answer(); });
    await waitFor(() => expect(next.getAttribute('aria-disabled')).not.toBe('true'));
    expect(document.activeElement).toBe(next);

    await user.keyboard('{Enter}');
    await element(container, '[data-eval-job="00000100-0000-4000-8000-000000000000"]'); // the last page is shown
    await waitFor(() => expect(next.getAttribute('aria-disabled')).toBe('true'));
    expect(screen.getByText('101–120 of 120')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Next page' }), 'the same button keeps its name').toBe(next);
    expect((next as HTMLButtonElement).disabled).toBe(false);
    expect(document.activeElement, 'focus stays on Next at the last page').toBe(next);
    expect(document.activeElement).not.toBe(document.body);
    const last = mocks.getEvalJobs.mock.calls.length;
    expect(mocks.getEvalJobs).toHaveBeenLastCalledWith({ status: null, kind: null, offset: 100, limit: 50 }, expect.anything());
    await user.keyboard('{Enter}');
    await user.keyboard(' ');
    await user.click(next);
    expect(mocks.getEvalJobs.mock.calls.length, 'a press at the last page makes no request').toBe(last);
    expect(screen.getByText('101–120 of 120')).toBeTruthy();
    expect(document.activeElement).toBe(next);
  });

  it('refreshes every 15 s while the page is visible and stops while it is hidden', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderQueue();
    await screen.findByText('Parallel limit now: 2');
    const queueLoads = mocks.getEvalQueue.mock.calls.length;
    const jobLoads = mocks.getEvalJobs.mock.calls.length;
    await act(async () => { vi.advanceTimersByTime(QUEUE_REFRESH_MS); });
    await waitFor(() => expect(mocks.getEvalQueue.mock.calls.length).toBe(queueLoads + 1));
    expect(mocks.getEvalJobs.mock.calls.length).toBe(jobLoads + 1);

    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    try {
      await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
      await act(async () => { vi.advanceTimersByTime(QUEUE_REFRESH_MS * 2); });
      expect(mocks.getEvalQueue.mock.calls.length).toBe(queueLoads + 1);
    } finally {
      hidden.mockRestore();
    }
  });
});
