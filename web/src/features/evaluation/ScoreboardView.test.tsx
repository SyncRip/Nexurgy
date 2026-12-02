// @vitest-environment jsdom
// The administrator's Scoreboard (scoring E4 step 17): the Fixed and the Live ranking apart (AC28), the period and one
// policy (AC30, AC36), unknown tokens and cost never 0 (AC37), the window edit and its conflict, reset and reassessment
// bodies, the pairs drill-down, and Chinese.
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type { EvalBoardModel, EvalLiveFigures, EvalScoreboard } from '../../api/evaluation';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ScoreboardView } from './ScoreboardView';

const mocks = vi.hoisted(() => ({
  getEvalScoreboard: vi.fn(), getEvalPairs: vi.fn(), patchEvalKind: vi.fn(), postEvalReset: vi.fn(), postEvalReassessment: vi.fn(),
  postEvalScoresReload: vi.fn(),
}));
vi.mock('../../api/evaluation', async (original) => ({ ...(await original<typeof import('../../api/evaluation')>()), ...mocks }));

const A = 'cfg-a';
const B = 'cfg-b';
const rate = (count: number, of: number, state: 'ok' | 'not_enough_results' = 'ok') =>
  ({ count, of, rate: of ? count / of : null, wilson: of ? [Math.max(0, count / of - 0.2), Math.min(1, count / of + 0.2)] as [number, number] : null, state });
const figures = (over: Partial<EvalLiveFigures> = {}): EvalLiveFigures => ({
  config_id: A, config_version: 2, providers: ['openai'], model_ids_reported: ['gpt-a'], results: 24, served: 20, extra: 4,
  availability: { classes: { provider_failure: 1 }, not_run: { max_wait: 2 }, total: 3 }, asked: 1,
  check_fail_rate: rate(2, 20), judged_pass_rate: rate(15, 20), marked_pass_rate: rate(5, 6, 'not_enough_results'), reviewed_pass_rate: rate(0, 0, 'not_enough_results'),
  coverage: { judged: 20, of: 18, share: 1 }, limited_passes: 0,
  tokens: { served: { in: 1200, out: 300, status: 'known' }, evaluation: { in: null, out: null, status: 'unknown' } },
  cost: { served: { fen: 12, status: 'known' }, evaluation: { fen: null, status: 'unknown' } },
  time: { served: { median_wall_ms: 95000, timed: 20, basis: 'operation' }, evaluation: { median_wall_ms: null, timed: 2, basis: 'redo_design' } },
  verdicts: { mark: 6, review: 0, check: 2, unjudged: 13, availability: 3, asked: 1 }, ...over,
});
const boardModel = (over: Partial<EvalBoardModel>): EvalBoardModel => ({
  config_id: A, config_version: 2, label: 'Alpha', provider: 'openai', model_id: 'gpt-a', takes_part: true, earlier_version: false, figures: figures(),
  reviews: { received: 5, counted: 3, by_verdict: { pass: 3, fail: 1, unknown: 1, invalid: 0 } },
  reviewing: { written: 0, counted: 0, tokens: { in: 0, out: 0, status: 'known' }, cost: { fen: null, status: 'unknown' } }, ...over,
});
const board = (over: Partial<EvalScoreboard> = {}): EvalScoreboard => ({
  kind: 'part_model', policy: 'turbo', window_s: 2592000, min_results: 20, version: 4,
  period: { from: '2026-10-24T08:00:00+00:00', to: '2026-11-23T08:00:00+00:00', window_s: 2592000, starts_at: 'window', results: 24 },
  reset: { id: 'r1', occurred_at: '2026-10-01T08:00:00+00:00', reason: 'prompt change', reassessment_id: null, author: { kind: 'human', user_id: 'u1', agent_id: null, name: 'Ada Admin' } },
  fixed: {
    source: true, state: 'clear', candidate: A, leader: A, single_model: false, min_cases: 10, seed: 0, resamples: 2000,
    identities: [
      { identity: A, config_id: A, recorded_config_id: A, config_version: 2, label: 'Alpha', provider: 'openai', model_id: 'gpt-a', mapped: true, earlier_version: false, runs: ['run-1'],
        figures: { results: 36, passed: 30, judged: 36, rate: 30 / 36, wilson: [0.68, 0.92], asked: 0, availability: {} } },
      { identity: 'openai/gpt-b', config_id: null, recorded_config_id: null, config_version: null, label: 'Beta run', provider: 'openai', model_id: 'gpt-b', mapped: false, earlier_version: null, runs: ['run-2'],
        figures: { results: 36, passed: 20, judged: 36, rate: 20 / 36, wilson: [0.39, 0.7], asked: 0, availability: { provider_failure: 1 } } },
    ],
    means: { [A]: 0.83, 'openai/gpt-b': 0.55 }, runs: [],
    pairs: [{ a: A, b: 'openai/gpt-b', cases: 12, mean: 0.28, interval: [0.1, 0.45], state: 'clear', leader: A, inputs_differ: 1, only_a: 0, only_b: 0 }],
    families: [], apart: [{ run_id: 'run-9abcdef0', identity: A, label: 'Alpha', arm: 'B', purpose: 'baseline', variant: {}, simulated: false, status: 'completed', finished_at: '2026-11-20T08:00:00+00:00', reason: 'arm' }],
    apart_total: 1, not_run: [],
  },
  live: {
    source: true, state: 'not_enough_results', candidate: `${B}@1`, leader: null, single_model: false, min_results: 20, seed: 0, resamples: 2000,
    identities: [
      { key: `${A}@2`, config_id: A, config_version: 2, earlier_version: false, label: 'Alpha', provider: 'openai', model_id: 'gpt-a', results: 24, with_verdict: 20, passed: 15, failed: 5, verdicts: {}, judged_pass_rate: rate(15, 20) },
      { key: `${B}@1`, config_id: B, config_version: 1, earlier_version: false, label: 'Beta', provider: 'openai', model_id: 'gpt-b', results: 22, with_verdict: 21, passed: 19, failed: 2, verdicts: {}, judged_pass_rate: rate(19, 21) },
      { key: 'cfg-c@1', config_id: 'cfg-c', config_version: 1, earlier_version: false, label: 'Gamma', provider: 'openai', model_id: 'gpt-c', results: 5, with_verdict: 5, passed: 4, failed: 1, verdicts: {}, judged_pass_rate: rate(4, 5, 'not_enough_results') },
    ],
    pairs: [
      { a: `${B}@1`, b: `${A}@2`, pairs: 20, mean: 0.3, interval: [0.1, 0.5], state: 'clear', leader: `${B}@1` },
      { a: `${B}@1`, b: 'cfg-c@1', pairs: 5, mean: 0.2, interval: null, state: 'not_enough_results', leader: null },
    ],
    basis: { judged: 26, check: 3 },
  },
  models: [
    boardModel({}),
    boardModel({ config_id: B, config_version: 1, label: 'Beta', model_id: 'gpt-b', figures: figures({ config_id: B, config_version: 1 }) }),
    boardModel({ config_id: 'cfg-d', config_version: 1, label: 'Delta', model_id: 'gpt-d', figures: null,
      reviews: { received: 0, counted: 0, by_verdict: { pass: 0, fail: 0, unknown: 0, invalid: 0 } },
      reviewing: { written: 4, counted: 3, tokens: { in: null, out: null, status: 'unknown' }, cost: { fen: null, status: 'unknown' } } }),
  ],
  epochs: [
    { epoch: 1, reset_id: 'r1', from: '2026-10-01T08:00:00+00:00', to: null, current: true, results: 24, models: [{ config_id: A, config_version: 2, results: 24, availability: 3 }] },
    { epoch: 0, reset_id: null, from: null, to: '2026-10-01T08:00:00+00:00', current: false, results: 7, models: [{ config_id: A, config_version: 1, results: 7, availability: 0 }] },
  ],
  time_basis: { served: 'operation', evaluation: 'redo_design' }, notes: ['served_and_evaluation_unequal', 'live_checks_own_requirements'],
  ...over,
});

const mount = (lang = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<MemoryRouter><I18nProvider><ScoreboardView /></I18nProvider></MemoryRouter>);
};
const ranking = (which: 'fixed' | 'live') => document.querySelector<HTMLElement>(`[data-eval-ranking="${which}"]`)!;
const conflict = () => new ApiError(409, 'version_conflict', 'changed', {});
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getEvalScoreboard.mockResolvedValue(board());
});

describe('scoreboard rankings', () => {
  it('shows the Fixed and the Live ranking as two cards with their own states, never merged', async () => {
    mount();
    await screen.findByText('Fixed cases');
    expect(mocks.getEvalScoreboard).toHaveBeenCalledWith({ kind: 'part_model', policy: 'turbo' }, expect.anything());
    const fixed = within(ranking('fixed'));
    const live = within(ranking('live'));
    expect(document.querySelectorAll('[data-eval-ranking]')).toHaveLength(2);
    expect(ranking('fixed').contains(ranking('live'))).toBe(false);
    // fixed says Alpha, live says Beta: both shown, each in its own card
    expect(fixed.getByText('Leader: Alpha · gpt-a')).toBeTruthy();
    expect(fixed.getAllByText('Clear leader').length).toBeGreaterThan(0);
    expect(fixed.queryByText(/Beta ·/)).toBeNull();
    expect(live.getByText('Highest pass rate so far: Beta · gpt-b (not a clear lead)')).toBeTruthy();
    expect(live.queryByText(/^Leader:/)).toBeNull();
    // the live ranking as a whole is short of results although one of its comparisons is clear
    expect(ranking('live').dataset.evalState).toBe('not_enough_results');
    const pairs = ranking('live').querySelectorAll<HTMLElement>('[data-eval-pair]');
    expect([...pairs].map((p) => p.dataset.evalState)).toEqual(['clear', 'not_enough_results']);
    expect(live.getByText('Beta · gpt-b vs Alpha · gpt-a')).toBeTruthy();
    expect(live.getByText(/^20 requests compared/)).toBeTruthy();
    // the fixed card carries its own figures and the run kept apart
    expect(fixed.getByText('Not mapped')).toBeTruthy();
    expect(fixed.getByText(/^12 common cases/)).toBeTruthy();
    expect(fixed.getByText('1 cases not paired (inputs differ)')).toBeTruthy();
    expect(fixed.getByText('Runs apart: 1')).toBeTruthy();
    expect(fixed.getByText(/another arm/)).toBeTruthy();
  });

  it('says not ranked for a kind with neither source, and not run yet for fixed cases without a run', async () => {
    const empty = board().fixed;
    mocks.getEvalScoreboard.mockResolvedValue(board({
      fixed: { ...empty, source: false, state: 'not_ranked', candidate: null, leader: null, identities: [], pairs: [], apart: [], apart_total: 0 },
      live: { ...board().live, source: false, state: 'not_ranked', candidate: null, identities: [], pairs: [], basis: { judged: 0, check: 0 } },
      models: [],
    }));
    mount();
    await screen.findByText('Fixed cases');
    expect(within(ranking('fixed')).getByText('Not ranked')).toBeTruthy();
    expect(within(ranking('live')).getByText('Not ranked')).toBeTruthy();
    expect(within(ranking('live')).getByText(/never ranked from live work/)).toBeTruthy();

    mocks.getEvalScoreboard.mockResolvedValue(board({ fixed: { ...empty, state: 'not_run', candidate: null, leader: null, identities: [], pairs: [], apart: [], apart_total: 0, not_run: [A] } }));
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(within(ranking('fixed')).getByText('Not run yet')).toBeTruthy());
    expect(within(ranking('fixed')).getByText('Taking part without a ranked run: Alpha · gpt-a')).toBeTruthy();
  });

  it('says a single model ranks nothing', async () => {
    mocks.getEvalScoreboard.mockResolvedValue(board({ live: { ...board().live, single_model: true, candidate: null, identities: board().live.identities.slice(0, 1), pairs: [] } }));
    mount();
    await screen.findByText('Live evidence');
    expect(within(ranking('live')).getByText('Only one model has results: nothing is ranked.')).toBeTruthy();
  });

  it('states the period, the window or the reset, the count and the one policy', async () => {
    mount();
    const period = await screen.findByText(/^Period:/);
    const box = period.closest('[data-eval-period]')!;
    expect(box.textContent).toContain('Counted over the kind’s window of 30 d.');
    expect(box.textContent).toContain('24 live results in the period.');
    expect(box.textContent).toContain('Every figure and ranking here is of Turbo work only');
    expect(box.textContent).toContain('Served and redo results are made under unequal conditions');

    mocks.getEvalScoreboard.mockResolvedValue(board({ period: { ...board().period, starts_at: 'reset', results: 1 } }));
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(document.querySelector('[data-eval-period="reset"]')?.textContent).toContain('Counted from the kind’s last reset'));
    expect(document.querySelector('[data-eval-period]')!.textContent).toContain('1 live result in the period.');
  });

  it('reads another kind and policy from the pickers', async () => {
    mount();
    await screen.findByText('Fixed cases');
    await userEvent.selectOptions(screen.getByLabelText('Kind'), 'main_agent');
    await userEvent.selectOptions(screen.getByLabelText('Policy'), 'standard');
    await waitFor(() => expect(mocks.getEvalScoreboard).toHaveBeenLastCalledWith({ kind: 'main_agent', policy: 'standard' }, expect.anything()));
  });

  it('opens the requests of a live comparison', async () => {
    mocks.getEvalPairs.mockResolvedValue({
      kind: 'part_model', policy: 'turbo', a: `${B}@1`, b: `${A}@2`, period: board().period, total: 3,
      pairs: [{ subject_id: '0f1e2d3c-0000-4000-8000-000000000001', a: { verdict: 'PASSED', basis: 'mark' }, b: { verdict: 'FAILED', basis: 'check' }, d: 1 },
        { subject_id: '9a8b7c6d-0000-4000-8000-000000000002', a: { verdict: null, basis: 'availability' }, b: { verdict: 'PASSED', basis: 'review' }, d: null }],
    });
    mount();
    await screen.findByText('Live evidence');
    const pair = ranking('live').querySelector<HTMLElement>('[data-eval-pair]')!;
    const toggle = within(pair).getByRole('button', { name: /Requests/ });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    await userEvent.click(toggle);
    expect(mocks.getEvalPairs).toHaveBeenCalledWith('part_model', { a: `${B}@1`, b: `${A}@2`, policy: 'turbo' }, expect.anything());
    expect(await within(pair).findByText('Passed (mark)')).toBeTruthy();
    expect(within(pair).getByText('Failed (check)')).toBeTruthy();
    expect(within(pair).getByText('No verdict (not available)')).toBeTruthy();
    expect(within(pair).getByText('0f1e2d3c')).toBeTruthy();
    expect(within(pair).getByText('Showing 2 of 3.')).toBeTruthy();
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
  });
});

describe('scoreboard figures', () => {
  it('shows unknown tokens and cost as unknown, never 0, and names each time basis', async () => {
    mount();
    await screen.findByText('Live figures per model');
    const row = document.querySelector<HTMLElement>(`[data-eval-model="${A}"]`)!;
    const cell = (name: string) => row.querySelector<HTMLElement>(`[data-eval-figure="${name}"]`)!.textContent;
    expect(cell('tokens-served')).toBe('in 1,200 · out 300');
    expect(cell('tokens-redo')).toBe('unknown');
    expect(cell('cost-served')).toBe('12 fen');
    expect(cell('cost-redo')).toBe('unknown');
    expect(cell('time-served')).toContain('1 min 35 s');
    expect(cell('time-redo')).toContain('unknown');
    expect(row.textContent).not.toMatch(/\b0 fen\b/);
    expect(screen.getByRole('columnheader', { name: 'Median time, served (whole operation)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'Median time, redo (design only)' })).toBeTruthy();
    // availability by class and by reason; a rate below the minimum says so
    expect(row.textContent).toContain('Provider failure 1');
    expect(row.textContent).toContain('Waited too long 2');
    expect(row.textContent).toContain('not enough results');
    // a configuration taking part without results
    expect(document.querySelector(`[data-eval-model="cfg-d"]`)!.textContent).toContain('No results in the period.');
  });

  it('shows the review figures of each model beside its live figures, unknown reviewing tokens never 0 (scoring E5)', async () => {
    mount();
    await screen.findByText('Live figures per model');
    for (const name of ['Reviews received', 'Reviews written', 'Tokens, reviewing', 'Cost, reviewing']) expect(screen.getByRole('columnheader', { name })).toBeTruthy();
    const cells = (id: string) => (name: string) => document.querySelector<HTMLElement>(`[data-eval-model="${id}"] [data-eval-figure="${name}"]`)!.textContent;
    const alpha = cells(A);
    expect(alpha('reviews-received')).toBe('5 · 3 countedpass 3 · fail 1 · unknown 1');
    expect(alpha('reviews-written')).toBe('0 · 0 counted');
    // nothing written: a dash, not a sum of nothing
    expect([alpha('review-tokens'), alpha('review-cost')]).toEqual(['—', '—']);
    // a reviewer without live results of its own still has its row, and its unknown tokens and cost read unknown
    const delta = cells('cfg-d');
    expect(delta('reviews-received')).toBe('0 · 0 counted');
    expect(delta('reviews-written')).toBe('4 · 3 counted');
    expect([delta('review-tokens'), delta('review-cost')]).toEqual(['unknown', 'unknown']);
    expect(document.querySelector(`[data-eval-model="cfg-d"]`)!.textContent).not.toMatch(/\bin 0\b|\b0 fen\b/);
  });

  it('lists the history by epoch', async () => {
    mount();
    await screen.findByText('History by reset epoch');
    const current = document.querySelector<HTMLElement>('[data-eval-epoch="1"]')!;
    expect(current.textContent).toContain('Current');
    expect(current.textContent).toContain('Alpha · gpt-a · v2: 24 (3 unavailable)');
    expect(document.querySelector('[data-eval-epoch="0"]')!.textContent).toContain('start');
  });
});

describe('scoreboard window', () => {
  it('saves the changed field with the kind version and reloads the board', async () => {
    mocks.patchEvalKind.mockResolvedValue({});
    mount();
    const field = await screen.findByLabelText('Window (seconds)');
    await userEvent.clear(field);
    await userEvent.type(field, '7200');
    expect(screen.getByText('2 h; 1 hour to 30 days.')).toBeTruthy();
    const save = screen.getByRole('button', { name: 'Save window and minimum' });
    await userEvent.click(save);
    expect(mocks.patchEvalKind).toHaveBeenCalledWith('part_model', { expected_version: 4, window_s: 7200 });
    await waitFor(() => expect(mocks.getEvalScoreboard).toHaveBeenCalledTimes(2));
    expect(document.activeElement).toBe(save);
  });

  it('refuses a window out of range before sending', async () => {
    mount();
    const field = await screen.findByLabelText('Window (seconds)');
    await userEvent.clear(field);
    await userEvent.type(field, '60');
    expect(field.getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByText('A whole number from 3,600 to 2,592,000.')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Save window and minimum' }));
    expect(mocks.patchEvalKind).not.toHaveBeenCalled();
  });

  it('on a version conflict keeps the draft until the reload replaces it', async () => {
    mocks.patchEvalKind.mockRejectedValue(conflict());
    mount();
    const min = await screen.findByLabelText('Minimum of results');
    await userEvent.clear(min);
    await userEvent.type(min, '5');
    await userEvent.click(screen.getByRole('button', { name: 'Save window and minimum' }));
    expect(mocks.patchEvalKind).toHaveBeenCalledWith('part_model', { expected_version: 4, min_results: 5 });
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Changed by someone else');
    expect((screen.getByLabelText('Minimum of results') as HTMLInputElement).value).toBe('5');
    expect(screen.getByRole('button', { name: 'Save window and minimum' }).getAttribute('aria-disabled')).toBe('true');

    mocks.getEvalScoreboard.mockResolvedValue(board({ version: 5, min_results: 30 }));
    await userEvent.click(within(alert).getByRole('button', { name: 'Reload' }));
    await waitFor(() => expect((screen.getByLabelText('Minimum of results') as HTMLInputElement).value).toBe('30'));
    expect(screen.queryByText(/Changed by someone else/)).toBeNull();
    expect(document.querySelector('[data-eval-window-version="5"]')).toBeTruthy();
  });
});

describe('scoreboard resets and reassessment', () => {
  it('shows the last reset and resets with a reason and the newest reset id', async () => {
    mocks.postEvalReset.mockResolvedValue({ kind: 'part_model', reset: { id: 'r2' } });
    mount();
    await screen.findByText(/^Last reset/);
    const last = document.querySelector('[data-eval-reset="r1"]')!.textContent;
    expect(last).toMatch(/by Ada Admin: prompt change$/);
    await userEvent.click(screen.getByRole('button', { name: 'Reset this kind…' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reset' }));
    expect(within(dialog).getByText('Write a reason of 1 to 500 characters.')).toBeTruthy();
    expect(mocks.postEvalReset).not.toHaveBeenCalled();
    await userEvent.type(within(dialog).getByLabelText('Reason'), '  new grader  ');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reset' }));
    expect(mocks.postEvalReset).toHaveBeenCalledWith('part_model', { reason: 'new grader', expected_reset_id: 'r1' });
    const outcome = await screen.findByText('Reset written: earlier results of Part model now show under the previous epoch.');
    await waitFor(() => expect(document.activeElement).toBe(outcome.closest('[data-eval-score-outcome]')));
    expect(mocks.getEvalScoreboard).toHaveBeenCalledTimes(2);
  });

  it('a reset refused as stale keeps the reason and offers a reload', async () => {
    mocks.postEvalReset.mockRejectedValueOnce(conflict()).mockResolvedValueOnce({ kind: 'part_model', reset: { id: 'r3' } });
    mocks.getEvalScoreboard.mockResolvedValueOnce(board({ reset: null })).mockResolvedValue(board());
    mount();
    await screen.findByText('No reset of this kind yet.');
    await userEvent.click(screen.getByRole('button', { name: 'Reset this kind…' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByLabelText('Reason'), 'drift');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reset' }));
    expect(mocks.postEvalReset).toHaveBeenLastCalledWith('part_model', { reason: 'drift', expected_reset_id: null });
    expect(await within(dialog).findByText(/Another reset was made since this board was loaded/)).toBeTruthy();
    expect((within(dialog).getByLabelText('Reason') as HTMLTextAreaElement).value).toBe('drift');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reload' }));
    await waitFor(() => expect(document.querySelector('[data-eval-reset="r1"]')).toBeTruthy());
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reset' }));
    expect(mocks.postEvalReset).toHaveBeenLastCalledWith('part_model', { reason: 'drift', expected_reset_id: 'r1' });
  });

  it('a reassessment sends a reason and a request id, queues nothing and shows the returned commands', async () => {
    mocks.postEvalReassessment.mockResolvedValue({
      reassessment_id: 'ra1', reason: 'quarterly', queued: 0,
      resets: [{ kind: 'part_model', id: 'x1' }, { kind: 'main_agent', id: 'x2' }],
      commands: [{ kind: 'part_model', policy: 'turbo', k: 3, families: [{ family: 'ie', version: '1' }], pack: ['python -m app.eval_cases.pack --family ie --out <bundles>'],
        runs: [{ config_id: A, label: 'Alpha', model_id: 'gpt-a', command: 'python -m app.evaluation.benchmark run --bundle <bundles>/ie-1.tar.gz --config cfg-a --k 3' }],
        load: 'python -m app.evaluation.benchmark_index load <runs>' }],
    });
    mount();
    await screen.findByText('Fixed cases');
    await userEvent.click(screen.getByRole('button', { name: 'Reassess all kinds…' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Nothing is queued/)).toBeTruthy();
    await userEvent.type(within(dialog).getByLabelText('Reason'), 'quarterly');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reassess' }));
    const body = mocks.postEvalReassessment.mock.calls[0][0];
    expect(body.reason).toBe('quarterly');
    expect(body.client_request_id).toMatch(UUID);
    expect(Object.keys(body).sort()).toEqual(['client_request_id', 'reason']);
    expect(await screen.findByText('Reassessment written: 2 kinds reset, nothing queued. Run these commands, then load the runs.')).toBeTruthy();
    const group = document.querySelector<HTMLElement>('[data-eval-commands="part_model:turbo"]')!;
    expect(group.textContent).toContain('Part model · Turbo · k = 3');
    expect(group.textContent).toContain('# Alpha (gpt-a)');
    expect(group.textContent).toContain('--config cfg-a --k 3');
    expect(group.textContent).toContain('python -m app.evaluation.benchmark_index load <runs>');
  });

  it('reloads the exported scores and names a running export in words', async () => {
    const tests = { files: 1, bad_files: 0, lines: 2, bad_lines: 0, repeats: 0, inserted: 2, present: 0, refused: 0, exports_restored: 1 };
    mocks.postEvalScoresReload.mockResolvedValueOnce({ files: 3, bad_files: 0, lines: 40, bad_lines: 0, repeats: 2, inserted: 30, present: 8, refused: 0, exports_restored: 3, reviewer_tests: tests })
      .mockRejectedValueOnce(new ApiError(409, 'export_running', 'busy', {}));
    mount();
    await screen.findByText('Fixed cases');
    await userEvent.click(screen.getByRole('button', { name: 'Reload scores from the export…' }));
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Reload scores' }));
    // the closed reviewer tests come back too (scoring E5), so reloaded reviews keep counting
    expect(await screen.findByText('Reload: 30 added, 8 already present, 0 refused, from 3 files. Reviewer tests: 2 added, 0 already present, 0 refused, from 1 files.')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Reload scores from the export…' }));
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Reload scores' }));
    expect(await screen.findByText('An export is running; try again in a minute.')).toBeTruthy();
  });
});

describe('scoreboard routing line (routing R4)', () => {
  const line = () => document.querySelector<HTMLElement>('[data-eval-routing]');
  const showBoard = async (routing: EvalScoreboard['routing']) => {
    mocks.getEvalScoreboard.mockResolvedValue(board({ routing }));
    mount();
    await screen.findByText('Fixed cases');
  };

  it('shows no line with the routing flag off (null) or from an older server (absent)', async () => {
    await showBoard(null);
    expect(line()).toBeNull();
    expect(document.body.textContent).not.toMatch(/Routing check|Open proposal/);
  });

  it('names the open proposal with a link to its page', async () => {
    await showBoard({ proposal: { id: 'p1', type: 'change', policy: 'standard', source: 'fixed', label: 'Beta' }, check: { at: '2026-11-25T09:00:00+00:00', change: 'open_exists', return: null } });
    expect(line()!.textContent).toContain('Open proposal: Beta as the first model of this kind.');
    const link = within(line()!).getByRole('link', { name: 'Show the proposal' });
    expect(link.getAttribute('href')).toBe('/?section=evaluation&view=proposals&proposal=p1');
    expect(line()!.textContent).not.toContain('Routing check');
  });

  it('words a return proposal', async () => {
    await showBoard({ proposal: { id: 'p2', type: 'return', policy: 'turbo', source: 'live', label: null }, check: null });
    expect(line()!.textContent).toContain('Open proposal: Removed configuration back as the first model of this kind.');
  });

  it('without an open proposal, says the newest check’s outcome in words', async () => {
    for (const [code, words] of [['not_listed', 'leads, not on the allowed list'], ['disagree', 'rankings disagree'],
      ['earlier_version', 'evidence is for an earlier version'], [null, 'nothing recorded for this kind']] as const) {
      cleanup();
      await showBoard({ proposal: null, check: { at: '2026-11-25T09:00:00+00:00', change: code, return: null } });
      expect(line()!.textContent).toMatch(new RegExp(`^Routing check .+: ${words}\\.$`));
    }
  });

  it('adds the return evaluation’s outcome, and says when no check has run', async () => {
    await showBoard({ proposal: null, check: { at: '2026-11-25T09:00:00+00:00', change: 'quiet', return: 'leader_is_first' } });
    expect(line()!.textContent).toMatch(/: quiet period after the last answer \(return: the leader is already first\)\.$/);
    cleanup();
    await showBoard({ proposal: null, check: null });
    expect(line()!.textContent).toBe('Routing: no check has run yet.');
  });
});

describe('scoreboard in Chinese', () => {
  it('names the two rankings and an unknown cost in Chinese', async () => {
    mount('zh');
    expect(await screen.findByText('固定用例')).toBeTruthy();
    expect(screen.getByText('实时证据')).toBeTruthy();
    const row = document.querySelector<HTMLElement>(`[data-eval-model="${A}"]`)!;
    expect(row.querySelector('[data-eval-figure="cost-redo"]')!.textContent).toBe('未知');
  });
});
