// @vitest-environment jsdom
// The administrator's Benchmark runs view (scoring E4 step 17, Part C): the loaded runs with their mapping, setup, figures
// (unknown never 0), whether each ranks or why it stays apart, filters, and remove with confirmation.
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type { EvalRun } from '../../api/evaluation';
import { I18nProvider } from '../../i18n/I18nProvider';
import { RunsView } from './RunsView';

const mocks = vi.hoisted(() => ({ getEvalRuns: vi.fn(), removeEvalRun: vi.fn() }));
vi.mock('../../api/evaluation', async (original) => ({ ...(await original<typeof import('../../api/evaluation')>()), ...mocks }));

const run = (over: Partial<EvalRun> = {}): EvalRun => ({
  id: '11111111-aaaa-4000-8000-000000000001', batch_id: null, kind: 'part_model', policy: 'turbo', arm: 'A', purpose: 'baseline', variant: {},
  simulated: false, status: 'completed', k: 3,
  model: { identity: 'cfg-a', config_id: 'cfg-a', recorded_config_id: 'cfg-a', config_version: 2, label: 'Alpha', provider: 'openai', model_id: 'gpt-a', mapped: true, earlier_version: false },
  code_version: 'abc', code_tree_sha256: 'f'.repeat(64), case_sets: [{ family: 'ie', version: '1', manifest_sha256: 'e'.repeat(64), cases: 12 }], cases: 12,
  figures: { results: 36, expected: 36, passed: 30, judged: 34, rate: 30 / 34, wilson: [0.73, 0.95], asked: 2, availability: { provider_failure: 1 }, calls: 80,
    tokens: { in: 1_000_000, out: 50_000, status: 'known' }, cost: { fen: 900, status: 'known' }, median_wall_ms: 42000 },
  eligible: true, apart_reason: null, started_at: '2026-11-20T08:00:00+00:00', finished_at: '2026-11-20T09:00:00+00:00', loaded_at: '2026-11-21T08:00:00+00:00',
  loader: { kind: 'human', user_id: 'u1', agent_id: null, name: 'Ada Admin' }, removed_at: null, ...over,
});
const apart = run({
  id: '22222222-bbbb-4000-8000-000000000002', arm: 'B', eligible: false, apart_reason: 'arm', simulated: false, status: 'stopped_cap', variant: { base_facts: true },
  model: { identity: 'openai/gpt-x', config_id: null, recorded_config_id: null, config_version: null, label: 'X run', provider: 'openai', model_id: 'gpt-x', mapped: false, earlier_version: null },
  figures: { ...run().figures, tokens: { in: null, out: null, status: 'unknown' }, cost: { fen: null, status: 'unknown' }, median_wall_ms: null },
});

const mount = (lang = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<MemoryRouter><I18nProvider><RunsView /></I18nProvider></MemoryRouter>);
};
const row = (id: string) => document.querySelector<HTMLElement>(`[data-eval-run="${id}"]`)!;

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getEvalRuns.mockResolvedValue({ items: [run(), apart], total: 2 });
});

describe('benchmark runs', () => {
  it('lists each run with its model, setup, figures and whether it ranks', async () => {
    mount();
    await screen.findByText('Benchmark runs');
    expect(mocks.getEvalRuns).toHaveBeenCalledWith({ kind: null, policy: null, removed: false, offset: 0, limit: 50 }, expect.anything());
    const ranked = row(run().id);
    expect(ranked.textContent).toContain('11111111');
    expect(ranked.textContent).toContain('Alpha');
    expect(ranked.textContent).toContain('openai / gpt-a');
    expect(ranked.textContent).toContain('arm A · baseline · k 3');
    expect(ranked.textContent).toContain('ie 1: 12 cases');
    expect(ranked.textContent).toContain('30 of 34 · 88%');
    expect(ranked.textContent).toContain('36 of 36');
    expect(ranked.querySelector('[data-eval-figure="tokens"]')!.textContent).toBe('in 1,000,000 · out 50,000');
    expect(ranked.querySelector('[data-eval-figure="cost"]')!.textContent).toBe('900 fen');
    expect(ranked.querySelector('[data-eval-ranks]')!.textContent).toBe('Ranks');
    expect(ranked.textContent).toContain('by Ada Admin');

    const other = row(apart.id);
    expect(other.querySelector('[data-eval-ranks="arm"]')!.textContent).toBe('Apart: another arm');
    expect(other.textContent).toContain('Not mapped');
    expect(other.textContent).toContain('Stopped at the call cap');
    expect(other.textContent).toContain('variant base_facts: true');
    expect(other.querySelector('[data-eval-figure="tokens"]')!.textContent).toBe('unknown');
    expect(other.querySelector('[data-eval-figure="cost"]')!.textContent).toBe('unknown');
    expect(other.querySelector('[data-eval-figure="time"]')!.textContent).toBe('unknown');
    expect(other.textContent).not.toMatch(/\b0 fen\b/);
  });

  it('writes a variant as name: value entries that wrap between words, and none for an empty variant', async () => {
    mocks.getEvalRuns.mockResolvedValue({ items: [run(), run({ id: '33333333-cccc-4000-8000-000000000003', eligible: false, apart_reason: 'variant', variant: { prompt_cache: true, repair_feedback: false, note: 'a b' } })], total: 2 });
    mount();
    await screen.findByText('Benchmark runs');
    expect(row(run().id).querySelector('[data-eval-variant]')).toBeNull();
    const cell = row('33333333-cccc-4000-8000-000000000003').querySelector<HTMLElement>('[data-eval-variant]')!;
    expect(cell.textContent).toBe('variant prompt_cache: true, repair_feedback: false, note: "a b"');
    // `ev-variant` wraps between words; `ev-wrap` (overflow-wrap: anywhere) broke the JSON one character per line
    expect(cell.classList.contains('ev-variant')).toBe(true);
    expect(cell.classList.contains('ev-wrap')).toBe(false);
  });

  it('filters by kind, policy and removed runs from the first page', async () => {
    mount();
    await screen.findByText('Benchmark runs');
    await userEvent.selectOptions(screen.getByLabelText('Kind'), 'part_model');
    await userEvent.selectOptions(screen.getByLabelText('Policy'), 'standard');
    await userEvent.click(screen.getByLabelText('Show removed runs'));
    await waitFor(() => expect(mocks.getEvalRuns).toHaveBeenLastCalledWith({ kind: 'part_model', policy: 'standard', removed: true, offset: 0, limit: 50 }, expect.anything()));
  });

  it('removes a run after confirmation and focuses the result line', async () => {
    mocks.removeEvalRun.mockResolvedValue({ run: { ...run(), removed_at: '2026-11-23T08:00:00+00:00' } });
    mount();
    await screen.findByText('Benchmark runs');
    const remove = within(row(run().id)).getByRole('button', { name: 'Remove run 11111111' });
    await userEvent.click(remove);
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('Run 11111111 (Alpha · gpt-a) leaves the Fixed ranking and this list.');
    expect(mocks.removeEvalRun).not.toHaveBeenCalled();
    mocks.getEvalRuns.mockResolvedValue({ items: [apart], total: 1 });
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remove run' }));
    expect(mocks.removeEvalRun).toHaveBeenCalledWith(run().id);
    const line = await screen.findByText('Run 11111111 removed.');
    await waitFor(() => expect(document.activeElement).toBe(line.closest('[data-eval-remove-outcome]')));
    await waitFor(() => expect(document.querySelector(`[data-eval-run="${run().id}"]`)).toBeNull());
  });

  it('a dismissed confirmation removes nothing; an already removed run says so', async () => {
    mocks.removeEvalRun.mockRejectedValue(new ApiError(409, 'run_removed', 'removed', { removed_at: '2026-11-22T08:00:00+00:00' }));
    mount();
    await screen.findByText('Benchmark runs');
    await userEvent.click(within(row(run().id)).getByRole('button', { name: 'Remove run 11111111' }));
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    expect(mocks.removeEvalRun).not.toHaveBeenCalled();
    await userEvent.click(within(row(run().id)).getByRole('button', { name: 'Remove run 11111111' }));
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove run' }));
    expect(await screen.findByText('Run 11111111 was already removed.')).toBeTruthy();
  });

  it('shows a removed run without its remove button', async () => {
    mocks.getEvalRuns.mockResolvedValue({ items: [run({ removed_at: '2026-11-22T08:00:00+00:00', eligible: false })], total: 1 });
    mount();
    await screen.findByText('Benchmark runs');
    expect(row(run().id).querySelector('[data-eval-ranks]')!.textContent).toMatch(/^Removed /);
    expect(within(row(run().id)).queryByRole('button', { name: /Remove/ })).toBeNull();
  });

  it('says when no run is loaded, and reads in Chinese', async () => {
    mocks.getEvalRuns.mockResolvedValue({ items: [], total: 0 });
    mount('zh');
    expect(await screen.findByText('尚未载入运行。')).toBeTruthy();
    expect(screen.getByLabelText('显示已移除的运行')).toBeTruthy();
  });
});
