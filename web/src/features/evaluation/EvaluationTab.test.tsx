// @vitest-environment jsdom
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type { EvalExpiryReport, EvalKind, EvalKindModel, EvalPrice, EvalSettings } from '../../api/evaluation';
import { I18nProvider } from '../../i18n/I18nProvider';
import { EvaluationTab } from './EvaluationTab';
import type { ViewFlags } from './model';

const mocks = vi.hoisted(() => ({
  getEvalSettings: vi.fn(), putEvalSettings: vi.fn(), getEvalKinds: vi.fn(), putEvalKindModels: vi.fn(), getEvalPrices: vi.fn(),
  putEvalPrice: vi.fn(), getEvalQueue: vi.fn(), getEvalJobs: vi.fn(), cancelEvalJob: vi.fn(), getEvalExpiry: vi.fn(), putEvalExpiry: vi.fn(),
}));
vi.mock('../../api/evaluation', async (original) => ({ ...(await original<typeof import('../../api/evaluation')>()), ...mocks }));
// The routing view has its own tests (features/routing/ListsView.test.tsx); here it only has to mount.
vi.mock('../routing/ListsView', () => ({ ListsView: () => <p>lists-and-order-view</p> }));
vi.mock('../routing/TakeoversView', () => ({ TakeoversView: () => <p>takeovers-view</p> }));
// The Proposals view has its own tests (features/routing/ProposalsView.test.tsx); here it shows the flags it was given.
vi.mock('../routing/ProposalsView', () => ({
  ProposalsView: ({ flags }: { flags: ViewFlags }) => <p>proposals-view evaluation={String(flags.evaluation)}</p>,
}));
// The Reviewers view has its own tests (ReviewersView.test.tsx); here it only has to mount.
vi.mock('./ReviewersView', () => ({ ReviewersView: () => <p>reviewers-view</p> }));

const NOTICE = 'Requests of this kind (text, context, private context and drawings) are sent to every model on this list for redo and review. Putting a model on the list is the permission to send it this content.';
const CONFLICT = 'Changed by someone else; reload to see the current values.';

const settings = (over: Partial<EvalSettings> = {}): EvalSettings => ({
  version: 3, mode: 'primary_and_fallback', parallel_limit: 2, reviewers_per_result: 2, max_wait_redo_s: 21600, max_wait_review_s: 86400,
  detail_days: 14, expiry_dry_run: true, author: { kind: 'human', user_id: 'u1', agent_id: null, name: 'Ada Admin' },
  created_at: '2026-11-20T08:00:00+00:00', inactive: [],
  worker: { threads: 2, cad_slots: 1, seen_s: 12.3 }, ...over,
});
/** Nothing due, nothing expired, no orphan sweep yet. */
const quietReport = (over: Partial<EvalExpiryReport> = {}): EvalExpiryReport => ({
  as_of: '2026-11-24T10:00:00+00:00', version: 3, dry_run: true, detail_days: 14,
  due: { subjects: 0, lifetime: 0, project_removed: 0, requester_removed: 0, oldest_expire_at: null },
  would_remove: { details: { inputs: 0, check_report: 0, review_text: 0, mark_comment: 0, packet: 0 }, call_bodies: 0, open_jobs: 0 },
  expired: { subjects: 0, last_at: null }, orphans: null, ...over,
});
/** Requests due by two reasons, details of every kind, expired ones and a dry orphan sweep its budget cut short. */
const busyReport = (over: Partial<EvalExpiryReport> = {}): EvalExpiryReport => quietReport({
  due: { subjects: 3, lifetime: 2, project_removed: 1, requester_removed: 0, oldest_expire_at: '2026-11-20T08:00:00+00:00' },
  would_remove: { details: { inputs: 4, check_report: 3, review_text: 2, mark_comment: 1, packet: 0 }, call_bodies: 5, open_jobs: 1 },
  expired: { subjects: 7, last_at: '2026-11-23T09:00:00+00:00' },
  orphans: { at: '2026-11-24T03:00:00+00:00', dry_run: true, folders: 2, keys: 9, young: 1, unexpired: 3, not_subject: 0, cut: true },
  ...over,
});
const OFF_WORDS = 'Once this is saved, the next expiry pass deletes for good the evaluation details of every request that is due (past its date, or its project or requester removed): inputs, check reports, review texts, mark comments, their stored files and the text of their evaluation and review model calls; the daily orphan sweep also deletes the stored files of requests that no longer exist once untouched for 31 days. Scores and results stay. Deleted details cannot be restored.';
const model = (over: Partial<EvalKindModel>): EvalKindModel => ({
  config_id: 'a', label: 'Alpha', provider: 'openai', model_id: 'gpt-a', takes_part: true, priority_position: null, enabled: true,
  simulated: false, ready: { modeling: true }, ...over,
});
const kinds = (partVersion = 4): EvalKind[] => [
  { kind: 'part_model', roles: ['part_modeling', 'race_decision'], slots: ['modeling'], window_s: 2592000, min_results: 20, version: partVersion,
    models: [model({}), model({ config_id: 'b', label: 'Beta', provider: 'gemini', model_id: 'gem-b', takes_part: false, enabled: false, simulated: true, ready: { modeling: false } })] },
  { kind: 'collab_review', roles: ['collab_reviewer'], slots: [], window_s: 2592000, min_results: 20, version: 1,
    models: [model({ takes_part: false, ready: {} }), model({ config_id: 'b', label: 'Beta', provider: 'gemini', model_id: 'gem-b', takes_part: false, ready: {} })] },
];
const prices = (): EvalPrice[] => [
  { config_id: 'a', label: 'Alpha', model_id: 'gpt-a', price_id: null, in_fen_per_mtok: null, out_fen_per_mtok: null, created_at: null },
  { config_id: 'b', label: 'Beta', model_id: 'gem-b', price_id: 'p1', in_fen_per_mtok: 0, out_fen_per_mtok: 1250, created_at: '2026-11-21T09:30:00+00:00' },
];

const EVALUATION_ONLY: ViewFlags = { evaluation: true, routing: false };
const renderTab = (search = '?section=evaluation', lang = 'en', flags: ViewFlags = EVALUATION_ONLY) => {
  localStorage.setItem('partroute.lang', lang);
  return render(<MemoryRouter initialEntries={[`/settings${search}`]}><I18nProvider><EvaluationTab flags={flags} /></I18nProvider></MemoryRouter>);
};
const viewLinks = () => within(screen.getByRole('navigation', { name: 'Evaluation views' })).getAllByRole('link');
const conflict = () => new ApiError(409, 'version_conflict', 'changed', { current_version: 4 });
const element = async (container: HTMLElement, selector: string) => {
  await waitFor(() => expect(container.querySelector(selector)).toBeTruthy());
  return container.querySelector(selector) as HTMLElement;
};
const originalMatchMedia = window.matchMedia;

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getEvalSettings.mockResolvedValue(settings());
  mocks.getEvalExpiry.mockResolvedValue(quietReport());
  mocks.getEvalKinds.mockResolvedValue(kinds());
  mocks.getEvalPrices.mockResolvedValue(prices());
});

describe('evaluation tab navigation', () => {
  it('lists the views in order, marks the current one and shows the settings for an unknown view', async () => {
    renderTab('?section=evaluation&view=leaderboard');
    const nav = screen.getByRole('navigation', { name: 'Evaluation views' });
    const links = within(nav).getAllByRole('link');
    expect(links.map((l) => l.textContent)).toEqual(['Settings', 'Models per kind', 'Prices', 'Queue', 'Scoreboard', 'Benchmark runs', 'Reviewers']);
    expect(links[0].getAttribute('aria-current')).toBe('page');
    expect(links[3].getAttribute('href')).toBe('/settings?section=evaluation&view=queue');
    expect(await screen.findByText('Version 3')).toBeTruthy();
  });

  it('opens the reviewers view from its link, behind the evaluation flag, with the evaluation intro', () => {
    renderTab('?section=evaluation&view=reviewers');
    const links = viewLinks();
    expect(links[6].getAttribute('aria-current')).toBe('page');
    expect(links[6].getAttribute('href')).toBe('/settings?section=evaluation&view=reviewers');
    expect(screen.getByText('reviewers-view')).toBeTruthy();
    expect(screen.getByText(/Deployment-wide settings of model evaluation/)).toBeTruthy();
  });

  it('with the routing flag on as well, lists the routing view last and opens it from its link', async () => {
    renderTab('?section=evaluation&view=lists-order', 'en', { evaluation: true, routing: true });
    const links = viewLinks();
    expect(links.map((l) => l.textContent)).toEqual(['Settings', 'Models per kind', 'Prices', 'Queue', 'Scoreboard', 'Benchmark runs', 'Reviewers', 'Lists and order', 'Takeovers', 'Proposals']);
    expect(links[7].getAttribute('aria-current')).toBe('page');
    expect(links[7].getAttribute('href')).toBe('/settings?section=evaluation&view=lists-order');
    expect(screen.getByText('lists-and-order-view')).toBeTruthy();
    // the evaluation intro belongs to the evaluation views only
    expect(screen.queryByText(/Deployment-wide settings of model evaluation/)).toBeNull();
    expect(mocks.getEvalSettings).not.toHaveBeenCalled();
  });

  it('with only the routing flag on, shows the routing view alone, also for a link to an evaluation view', async () => {
    renderTab('?section=evaluation&view=queue', 'en', { evaluation: false, routing: true });
    // the view bar is named after what it holds, as the tab is (Settings.tsx)
    expect(screen.queryByRole('navigation', { name: 'Evaluation views' })).toBeNull();
    const links = within(screen.getByRole('navigation', { name: 'Routing views' })).getAllByRole('link');
    expect(links.map((l) => l.textContent)).toEqual(['Lists and order', 'Takeovers', 'Proposals']);
    expect(links[0].getAttribute('aria-current')).toBe('page');
    expect(links[0].getAttribute('href')).toBe('/settings?section=evaluation&view=lists-order');
    expect(screen.getByText('lists-and-order-view')).toBeTruthy();
    expect(mocks.getEvalQueue).not.toHaveBeenCalled();
    expect(mocks.getEvalSettings).not.toHaveBeenCalled();
  });

  it('opens the takeovers view from its link (routing flag)', () => {
    renderTab('?section=evaluation&view=takeovers', 'en', { evaluation: false, routing: true });
    const links = within(screen.getByRole('navigation', { name: 'Routing views' })).getAllByRole('link');
    expect(links[1].getAttribute('aria-current')).toBe('page');
    expect(links[1].getAttribute('href')).toBe('/settings?section=evaluation&view=takeovers');
    expect(screen.getByText('takeovers-view')).toBeTruthy();
  });

  it('opens the proposals view from its link or a to-do link (routing flag), passing the flags, and drops ?proposal= for the other views', () => {
    renderTab('?section=evaluation&view=proposals&proposal=p1', 'en', { evaluation: false, routing: true });
    const links = within(screen.getByRole('navigation', { name: 'Routing views' })).getAllByRole('link');
    expect(links[2].getAttribute('aria-current')).toBe('page');
    expect(links[2].getAttribute('href')).toBe('/settings?section=evaluation&view=proposals&proposal=p1');
    expect(links[0].getAttribute('href')).toBe('/settings?section=evaluation&view=lists-order');
    expect(screen.getByText('proposals-view evaluation=false')).toBeTruthy();
    expect(screen.queryByText(/Deployment-wide settings of model evaluation/)).toBeNull();
  });

  it('names the routing-only view bar in Chinese too', () => {
    renderTab('?section=evaluation', 'zh', { evaluation: false, routing: true });
    expect(screen.getByRole('navigation', { name: '路由视图' })).toBeTruthy();
  });

  it('with only the evaluation flag on, a link to the routing view shows the settings view', async () => {
    renderTab('?section=evaluation&view=lists-order');
    expect(viewLinks().map((l) => l.textContent)).toEqual(['Settings', 'Models per kind', 'Prices', 'Queue', 'Scoreboard', 'Benchmark runs', 'Reviewers']);
    expect(await screen.findByText('Version 3')).toBeTruthy();
    expect(screen.queryByText('lists-and-order-view')).toBeNull();
    expect(screen.getByText(/Deployment-wide settings of model evaluation/)).toBeTruthy();
  });

  it('renders nothing when neither flag is on', () => {
    const { container } = renderTab('?section=evaluation', 'en', { evaluation: false, routing: false });
    expect(container.textContent).toBe('');
  });
});

describe('settings view', () => {
  it('shows the version, its author and time, the ceiling note, no "not used yet" mark and the dry run as a ticked checkbox', async () => {
    const { container } = renderTab();
    expect(await screen.findByText('Version 3')).toBeTruthy();
    expect(screen.getByText('by Ada Admin')).toBeTruthy();
    expect(container.querySelector('time')?.getAttribute('dateTime')).toBe('2026-11-20T08:00:00+00:00');
    const note = container.querySelector('[data-eval-ceiling]') as HTMLElement;
    expect(note.textContent).toContain('At most this many evaluation jobs run at once across the deployment. One worker runs at most 2 jobs and one CAD build at a time; a higher limit has an effect only with more workers.');
    expect(note.textContent).toContain('Dedicated worker seen 12 s ago (threads: 2, CAD slots: 1).');
    // every field is used since scoring E6 (`inactive` is empty): no mark
    expect(screen.queryByText('Stored, not used yet')).toBeNull();
    expect(screen.getByText('Reviewers per result').closest('label')!.textContent).toBe('Reviewers per result');
    expect(screen.getByText('Days evaluation details are kept').closest('label')!.textContent).toBe('Days evaluation details are kept');
    expect(screen.getByText('A whole number from 7 to 30. A change applies to requests captured after it; earlier ones keep their date.')).toBeTruthy();
    expect((screen.getByLabelText(/Parallel limit/) as HTMLInputElement).value).toBe('2');
    expect(screen.getByText('6 h. A job that waits longer ends as not run, never as a model failure.')).toBeTruthy();
    expect(screen.getByText('1 d. A job that waits longer ends as not run, never as a model failure.')).toBeTruthy();
    // expiry_dry_run is a checkbox of the form, ticked as saved, its hint naming what the ticked state does
    const dry = screen.getByRole('checkbox', { name: 'Expiry dry run' }) as HTMLInputElement;
    expect(dry.checked).toBe(true);
    expect(dry.dataset.evalField).toBe('expiry_dry_run');
    expect(document.getElementById(dry.getAttribute('aria-describedby')!)!.textContent).toBe('On: each hourly expiry pass reports what is due and deletes nothing.');
    expect(screen.getByRole('button', { name: /Save settings/ })).toHaveProperty('disabled', true);
  });

  it('keeps the ceiling note when no worker was seen, names the CAD slots a worker reports, and reads the seed as initial values', async () => {
    mocks.getEvalSettings.mockResolvedValue(settings({ version: 1, author: null, created_at: null, worker: null }));
    const { container, unmount } = renderTab();
    expect(await screen.findByText('initial values; no administrator has saved yet')).toBeTruthy();
    const note = container.querySelector('[data-eval-ceiling]') as HTMLElement;
    expect(note.textContent).toContain('At most this many evaluation jobs run at once across the deployment.');
    expect(note.textContent).toContain('No dedicated worker was seen in the last minute.');
    unmount();
    mocks.getEvalSettings.mockResolvedValue(settings({ worker: { threads: 4, cad_slots: 2, seen_s: 3 } }));
    const second = renderTab();
    await screen.findByText('Version 3');
    expect(second.container.querySelector('[data-eval-ceiling]')?.textContent).toContain('One worker runs at most 4 jobs and 2 CAD builds at a time');
    second.unmount();
    mocks.getEvalSettings.mockResolvedValue(settings({ worker: { threads: 1, cad_slots: 1, seen_s: 3 } }));
    const third = renderTab();
    await screen.findByText('Version 3');
    expect(third.container.querySelector('[data-eval-ceiling]')?.textContent).toContain('One worker runs at most 1 job and one CAD build at a time');
  });

  it('saves with the version the draft was made from and shows the new version', async () => {
    mocks.putEvalSettings.mockResolvedValue(settings({ version: 4, mode: 'with_evaluations', parallel_limit: 4 }));
    const user = userEvent.setup();
    renderTab();
    const limit = await screen.findByLabelText(/Parallel limit/);
    await user.selectOptions(screen.getByLabelText('Mode'), 'with_evaluations');
    await user.clear(limit);
    await user.type(limit, '4');
    await user.click(screen.getByRole('button', { name: /Save settings/ }));
    expect(mocks.putEvalSettings).toHaveBeenCalledWith({
      expected_version: 3, mode: 'with_evaluations', parallel_limit: 4, reviewers_per_result: 2, max_wait_redo_s: 21600,
      max_wait_review_s: 86400, detail_days: 14,
    });
    expect(await screen.findByText('Saved as version 4.')).toBeTruthy();
    expect(screen.getByText('Version 4')).toBeTruthy();
  });

  it('on a version conflict shows the reload message and keeps the draft; reload replaces it with the current values', async () => {
    mocks.getEvalSettings.mockResolvedValueOnce(settings()).mockResolvedValueOnce(settings({ version: 4, parallel_limit: 5 }));
    mocks.putEvalSettings.mockRejectedValue(conflict());
    const user = userEvent.setup();
    renderTab();
    const limit = await screen.findByLabelText(/Parallel limit/) as HTMLInputElement;
    await user.clear(limit);
    await user.type(limit, '3');
    await user.click(screen.getByRole('button', { name: /Save settings/ }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(CONFLICT);
    expect(limit.value).toBe('3');
    expect(screen.getByRole('button', { name: /Save settings/ })).toHaveProperty('disabled', true);
    await user.click(within(alert).getByRole('button', { name: /Reload/ }));
    await waitFor(() => expect((screen.getByLabelText(/Parallel limit/) as HTMLInputElement).value).toBe('5'));
    expect(screen.getByText('Version 4')).toBeTruthy();
    expect(screen.queryByText(CONFLICT)).toBeNull();
    expect(mocks.getEvalSettings).toHaveBeenCalledTimes(2);
  });

  it('refuses a number outside its bounds before anything is sent', async () => {
    const user = userEvent.setup();
    renderTab();
    const limit = await screen.findByLabelText(/Parallel limit/);
    await user.clear(limit);
    await user.type(limit, '17');
    expect(screen.getByText('A whole number from 0 to 16.')).toBeTruthy();
    expect(limit.getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByRole('button', { name: /Save settings/ })).toHaveProperty('disabled', true);
    expect(mocks.putEvalSettings).not.toHaveBeenCalled();
  });

  it('has its strings in Chinese', async () => {
    const { container } = renderTab('?section=evaluation', 'zh');
    expect(await screen.findByText('版本 3')).toBeTruthy();
    expect(container.querySelector('[data-eval-ceiling]')?.textContent).toContain('整个部署同时运行的评测任务最多为此数');
    expect(screen.queryByText('已保存，暂未使用')).toBeNull();
    expect(screen.getByRole('checkbox', { name: '过期清理试运行' })).toBeTruthy();
    expect((await element(container, '[data-eval-expiry-due]')).textContent).toBe('当前没有到期的请求。');
  });
});

describe('expiry dry run and report (scoring E6)', () => {
  it('asks before turning the dry run off, in words that deleted details are gone for good; a dismiss sends nothing and keeps the draft', async () => {
    const user = userEvent.setup();
    renderTab();
    const dry = await screen.findByRole('checkbox', { name: 'Expiry dry run' }) as HTMLInputElement;
    await user.click(dry);
    expect(dry.checked).toBe(false);
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    expect(document.getElementById(dry.getAttribute('aria-describedby')!)!.textContent).toBe('Off: each hourly expiry pass deletes, for good, the evaluation details of requests past their date.');
    const save = screen.getByRole('button', { name: /Save settings/ });
    await user.click(save);
    const dialog = await screen.findByRole('alertdialog', { name: 'Turn the expiry dry run off?' });
    expect(dialog.textContent).toContain(OFF_WORDS);
    expect(mocks.putEvalSettings).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(save));
    expect(mocks.putEvalSettings).not.toHaveBeenCalled();
    expect(mocks.putEvalExpiry).not.toHaveBeenCalled();
    expect(dry.checked).toBe(false);
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
  });

  it('after the confirm sends expiry_dry_run false with the version, focuses the result line and reads the report again', async () => {
    mocks.putEvalSettings.mockResolvedValue(settings({ version: 4, expiry_dry_run: false }));
    const focus = vi.spyOn(HTMLElement.prototype, 'focus');
    try {
      const user = userEvent.setup();
      const { container } = renderTab();
      await user.click(await screen.findByRole('checkbox', { name: 'Expiry dry run' }));
      await user.click(screen.getByRole('button', { name: /Save settings/ }));
      mocks.getEvalExpiry.mockResolvedValue(quietReport({ version: 4, dry_run: false }));
      await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Turn off and save' }));
      expect(mocks.putEvalSettings).toHaveBeenCalledWith({
        expected_version: 3, mode: 'primary_and_fallback', parallel_limit: 2, reviewers_per_result: 2, max_wait_redo_s: 21600,
        max_wait_review_s: 86400, detail_days: 14, expiry_dry_run: false,
      });
      const outcome = await element(container, '[data-eval-settings-outcome]');
      expect(outcome.textContent).toContain('Saved as version 4.');
      await waitFor(() => expect(document.activeElement).toBe(outcome));
      expect(outcome.getAttribute('tabindex')).toBe('-1');
      expect(outcome.classList.contains('ev-outcome')).toBe(true);
      expect(focus.mock.calls.filter((_, i) => focus.mock.contexts[i] === outcome)).toEqual([[{ focusVisible: true }]]);
      await waitFor(() => expect(mocks.getEvalExpiry).toHaveBeenCalledTimes(2));
      await waitFor(() => expect(container.querySelector('[data-eval-expiry-mode]')!.textContent).toBe('Dry run off: due details are deleted for good.'));
      expect((screen.getByRole('checkbox', { name: 'Expiry dry run' }) as HTMLInputElement).checked).toBe(false);
      expect(screen.queryByText('Unsaved changes')).toBeNull();
      expect(mocks.putEvalExpiry).not.toHaveBeenCalled();
    } finally {
      focus.mockRestore();
    }
  });

  it('turns the dry run back on without asking', async () => {
    mocks.getEvalSettings.mockResolvedValue(settings({ expiry_dry_run: false }));
    mocks.putEvalSettings.mockResolvedValue(settings({ version: 4 }));
    const user = userEvent.setup();
    renderTab();
    const dry = await screen.findByRole('checkbox', { name: 'Expiry dry run' }) as HTMLInputElement;
    expect(dry.checked).toBe(false);
    await user.click(dry);
    await user.click(screen.getByRole('button', { name: /Save settings/ }));
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(mocks.putEvalSettings).toHaveBeenCalledWith(expect.objectContaining({ expected_version: 3, expiry_dry_run: true }));
    expect(await screen.findByText('Saved as version 4.')).toBeTruthy();
  });

  it('on a version conflict after the confirm keeps the unticked draft until the reload replaces it', async () => {
    mocks.getEvalSettings.mockResolvedValueOnce(settings()).mockResolvedValueOnce(settings({ version: 4, parallel_limit: 5 }));
    mocks.putEvalSettings.mockRejectedValue(conflict());
    const user = userEvent.setup();
    renderTab();
    const dry = await screen.findByRole('checkbox', { name: 'Expiry dry run' }) as HTMLInputElement;
    await user.click(dry);
    await user.click(screen.getByRole('button', { name: /Save settings/ }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Turn off and save' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(CONFLICT);
    await waitFor(() => expect(document.activeElement).toBe(alert.closest('[data-eval-settings-outcome]')));
    expect(dry.checked).toBe(false);
    expect(screen.getByRole('button', { name: /Save settings/ })).toHaveProperty('disabled', true);
    await user.click(within(alert).getByRole('button', { name: /Reload/ }));
    await waitFor(() => expect(screen.getByText('Version 4')).toBeTruthy());
    expect((screen.getByRole('checkbox', { name: 'Expiry dry run' }) as HTMLInputElement).checked).toBe(true);
    expect(mocks.putEvalSettings).toHaveBeenCalledTimes(1);
  });

  it('reports counts by reason and detail kind and the orphan sweep, never a key, a text or a person', async () => {
    mocks.getEvalExpiry.mockResolvedValue(busyReport());
    const { container } = renderTab();
    const report = await element(container, '[data-eval-expiry]');
    await within(report).findByText('Dry run on: nothing is deleted.');
    const line = (name: string) => (report.querySelector(`[data-eval-expiry-${name}]`) as HTMLElement).textContent;
    expect(line('due')).toMatch(/^Requests due now: 3 \(past their date 2, project removed 1, requester removed 0\); the earliest stored expiry date among them: .+\.$/);
    expect(line('remove')).toBe('A deleting pass removes: details 10 (inputs 4, check reports 3, review texts 2, mark comments 1, review packets 0); model call texts 5; open jobs ended first 1.');
    expect(line('expired')).toMatch(/^Requests expired so far: 7; the last .+\.$/);
    expect(line('orphans')).toMatch(/^Last orphan sweep .+ \(dry run\): would remove folders 2, files 9; kept: recent 1, not expired 3, not a request 0\. Its time budget cut it short; the rest waits for the next sweep\.$/);
    expect(report.querySelector('time')!.getAttribute('dateTime')).toBe('2026-11-24T10:00:00+00:00');
    // only the documented counts render: no storage key, no id or name of a person (the settings author stays in the meta line)
    expect(report.textContent).not.toMatch(/eval\/live|Ada|u1/);
  });

  it('shows a kind a newer server sends raw, the quiet report, and a failed report beside a working form', async () => {
    mocks.getEvalExpiry.mockResolvedValueOnce(busyReport({
      would_remove: { details: { inputs: 1, future_kind: 2 } as unknown as EvalExpiryReport['would_remove']['details'], call_bodies: 0, open_jobs: 0 },
      orphans: { at: '2026-11-24T03:00:00+00:00', dry_run: false, folders: 1, keys: 4, young: 0, unexpired: 0, not_subject: 2, cut: false },
    }));
    const first = renderTab();
    expect((await element(first.container, '[data-eval-expiry-remove]')).textContent).toContain('details 3 (inputs 1, future_kind 2)');
    expect(first.container.querySelector('[data-eval-expiry-orphans]')!.textContent).toMatch(/^Last orphan sweep .+: removed folders 1, files 4; kept: recent 0, not expired 0, not a request 2\.$/);
    first.unmount();

    const second = renderTab();
    expect((await element(second.container, '[data-eval-expiry-due]')).textContent).toBe('No request is due now.');
    expect(second.container.querySelector('[data-eval-expiry-remove]')).toBeNull();
    expect(second.container.querySelector('[data-eval-expiry-expired]')!.textContent).toBe('No request has expired yet.');
    expect(second.container.querySelector('[data-eval-expiry-orphans]')!.textContent).toBe('No orphan sweep has run yet.');
    second.unmount();

    mocks.getEvalExpiry.mockRejectedValue(new ApiError(500, 'internal', 'boom'));
    const third = renderTab();
    const report = await element(third.container, '[data-eval-expiry]');
    expect(await within(report).findByRole('alert')).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Expiry dry run' })).toBeTruthy();
    expect(screen.getByLabelText(/Parallel limit/)).toBeTruthy();
  });

  it('keeps focus on the report Refresh while it reloads, and the typed draft through it', async () => {
    const user = userEvent.setup();
    renderTab();
    const limit = await screen.findByLabelText(/Parallel limit/) as HTMLInputElement;
    await user.clear(limit);
    await user.type(limit, '6');
    const refresh = screen.getByRole('button', { name: 'Refresh' });
    let answer: (r: EvalExpiryReport) => void = () => {};
    mocks.getEvalExpiry.mockImplementation(() => new Promise<EvalExpiryReport>((resolve) => { answer = resolve; }));
    refresh.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(refresh.getAttribute('aria-busy')).toBe('true'));
    expect(document.activeElement).toBe(refresh);
    expect((refresh as HTMLButtonElement).disabled, 'never natively disabled').toBe(false);
    expect(mocks.getEvalExpiry).toHaveBeenCalledTimes(2);
    await act(async () => { answer(busyReport()); });
    await waitFor(() => expect(refresh.getAttribute('aria-busy')).toBeNull());
    expect(document.activeElement).toBe(refresh);
    expect(limit.value).toBe('6');
    expect(mocks.getEvalSettings).toHaveBeenCalledTimes(1);
  });

  it('at 375 px the checkbox label and the report wrap inside the one-column form, and the confirm opens as a dialog', async () => {
    window.matchMedia = vi.fn((query: string) => ({
      matches: false, media: query, onchange: null, addEventListener: vi.fn(), removeEventListener: vi.fn(),
      addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
    })) as unknown as typeof window.matchMedia;
    try {
      mocks.getEvalExpiry.mockResolvedValue(busyReport());
      const user = userEvent.setup();
      const { container } = renderTab();
      const dry = await screen.findByRole('checkbox', { name: 'Expiry dry run' });
      // the label may wrap (`.ev-check`, evaluationLayout.test.ts); the field and the report span the grid
      expect(dry.closest('label')!.classList.contains('ev-check')).toBe(true);
      expect(dry.closest('.field')!.classList.contains('span-2')).toBe(true);
      const report = await element(container, '[data-eval-expiry]');
      expect(report.classList.contains('span-2')).toBe(true);
      await within(report).findByText('Dry run on: nothing is deleted.');
      expect(report.querySelector('.ev-note.ev-wrap [data-eval-expiry-remove]')).toBeTruthy();
      expect(report.querySelector('.ev-toolbar')).toBeTruthy();
      await user.click(dry);
      await user.click(screen.getByRole('button', { name: /Save settings/ }));
      expect((await screen.findByRole('alertdialog')).textContent).toContain('Deleted details cannot be restored.');
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });
});

describe('models per kind', () => {
  it('puts the privacy notice above every kind list and marks enabled, ready and simulated', async () => {
    const { container } = renderTab('?section=evaluation&view=models');
    await screen.findByRole('heading', { name: 'Part model' });
    const panels = [...container.querySelectorAll<HTMLElement>('[data-eval-kind]')];
    expect(panels.map((p) => p.dataset.evalKind)).toEqual(['part_model', 'collab_review']);
    for (const panel of panels) {
      const notice = panel.querySelector('[data-eval-notice]') as HTMLElement;
      const list = panel.querySelector('[data-eval-list]') as HTMLElement;
      expect(notice.textContent).toBe(NOTICE);
      expect(notice.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    const part = within(panels[0]);
    expect(part.getByText('Not ready: Modeling')).toBeTruthy();
    expect(part.getByText('Ready: Modeling')).toBeTruthy();
    expect(part.getByText('Simulated')).toBeTruthy();
    expect(part.getByText('Disabled')).toBeTruthy();
    expect(within(panels[1]).getByText('Runs on each agent profile’s own model')).toBeTruthy();
  });

  it('saves one kind as its whole list with the kind version, and keeps the ticks on a conflict', async () => {
    mocks.putEvalKindModels.mockResolvedValueOnce({ ...kinds(5)[0], models: kinds()[0].models.map((m) => ({ ...m, takes_part: true })) });
    const user = userEvent.setup();
    const { container } = renderTab('?section=evaluation&view=models');
    const beta = await screen.findByRole('checkbox', { name: 'Beta takes part in Part model' }) as HTMLInputElement;
    await user.click(beta);
    const part = within(container.querySelector('[data-eval-kind="part_model"]') as HTMLElement);
    await user.click(part.getByRole('button', { name: /Save list/ }));
    expect(mocks.putEvalKindModels).toHaveBeenCalledWith('part_model', { expected_version: 4, models: [{ config_id: 'a', takes_part: true }, { config_id: 'b', takes_part: true }] });
    expect(await part.findByText('Saved as list version 5.')).toBeTruthy();

    mocks.putEvalKindModels.mockRejectedValueOnce(conflict());
    const alpha = part.getByRole('checkbox', { name: 'Alpha takes part in Part model' }) as HTMLInputElement;
    await user.click(alpha);
    await user.click(part.getByRole('button', { name: /Save list/ }));
    expect((await part.findByRole('alert')).textContent).toContain(CONFLICT);
    expect(alpha.checked).toBe(false);
    // the other kind is untouched
    expect(within(container.querySelector('[data-eval-kind="collab_review"]') as HTMLElement).queryByRole('alert')).toBeNull();
  });
});

describe('prices', () => {
  it('shows an unknown price as unknown, never as 0, and 0 as a real price', async () => {
    const { container } = renderTab('?section=evaluation&view=prices');
    await screen.findByText('Alpha');
    const alpha = container.querySelector('[data-eval-price="a"]') as HTMLElement;
    const beta = container.querySelector('[data-eval-price="b"]') as HTMLElement;
    expect(alpha.querySelector('[data-eval-price-in]')?.textContent).toBe('unknown');
    expect(alpha.querySelector('[data-eval-price-out]')?.textContent).toBe('unknown');
    expect(alpha.textContent).not.toMatch(/\b0\b/);
    expect(beta.querySelector('[data-eval-price-in]')?.textContent).toBe('0 fen / M tokens');
    expect(beta.querySelector('[data-eval-price-out]')?.textContent).toBe('1,250 fen / M tokens');
  });

  it('writes an empty field as unknown with the newest price row it saw, and keeps the draft on a conflict', async () => {
    mocks.putEvalPrice.mockResolvedValueOnce({ ...prices()[0], price_id: 'p2', out_fen_per_mtok: 30, created_at: '2026-11-22T10:00:00+00:00' });
    const user = userEvent.setup();
    const { container } = renderTab('?section=evaluation&view=prices');
    await user.click(await screen.findByRole('button', { name: 'Edit the price of Alpha' }));
    const input = screen.getByLabelText('Input (fen per million tokens)') as HTMLInputElement;
    expect(input.value).toBe('');
    await user.type(screen.getByLabelText('Output (fen per million tokens)'), '30');
    await user.click(screen.getByRole('button', { name: /Save price/ }));
    expect(mocks.putEvalPrice).toHaveBeenCalledWith('a', { expected_price_id: null, in_fen_per_mtok: null, out_fen_per_mtok: 30 });
    expect(await screen.findByText('Price of Alpha saved.')).toBeTruthy();
    expect(container.querySelector('[data-eval-price="a"] [data-eval-price-out]')?.textContent).toBe('30 fen / M tokens');
    expect(container.querySelector('[data-eval-price="a"] [data-eval-price-in]')?.textContent).toBe('unknown');

    mocks.putEvalPrice.mockRejectedValueOnce(new ApiError(409, 'version_conflict', 'changed', { current_price_id: 'p9' }));
    await user.click(screen.getByRole('button', { name: 'Edit the price of Beta' }));
    const betaIn = screen.getByLabelText('Input (fen per million tokens)') as HTMLInputElement;
    expect(betaIn.value).toBe('0');
    await user.clear(betaIn);
    await user.type(betaIn, '5');
    await user.click(screen.getByRole('button', { name: /Save price/ }));
    expect(mocks.putEvalPrice).toHaveBeenLastCalledWith('b', { expected_price_id: 'p1', in_fen_per_mtok: 5, out_fen_per_mtok: 1250 });
    expect((await screen.findByRole('alert')).textContent).toContain(CONFLICT);
    expect(betaIn.value).toBe('5');
  });

  it('refuses a decimal or negative price', async () => {
    const user = userEvent.setup();
    renderTab('?section=evaluation&view=prices');
    await user.click(await screen.findByRole('button', { name: 'Edit the price of Alpha' }));
    await user.type(screen.getByLabelText('Input (fen per million tokens)'), '1.5');
    expect(screen.getByText('A whole number of fen from 0 to 2,000,000,000, or empty for unknown.')).toBeTruthy();
    expect(screen.getByRole('button', { name: /Save price/ })).toHaveProperty('disabled', true);
  });
});
