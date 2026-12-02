// @vitest-environment jsdom
// The administrator's Reviewers view (scoring E5 step 13): status per reviewer identity, the lower-bound bar, unknown
// tokens never 0, start with a confirmation (and its refusals), the test list with cancel and paging, the item drawer
// (the team's items and the reviewer's answers, never a packet or a review text), and the 375 px layout.
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type {
  EvalIdentityTest, EvalReviewerIdentity, EvalReviewers, EvalReviewerTest, EvalReviewerTestDetail, EvalReviewerTestsQuery,
} from '../../api/evaluation';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ReviewersView } from './ReviewersView';

const mocks = vi.hoisted(() => ({
  getEvalReviewers: vi.fn(), getEvalReviewerTests: vi.fn(), getEvalReviewerTest: vi.fn(), postEvalReviewerTest: vi.fn(),
  cancelEvalReviewerTest: vi.fn(), getEvalReviewerItems: vi.fn(),
}));
vi.mock('../../api/evaluation', async (original) => ({ ...(await original<typeof import('../../api/evaluation')>()), ...mocks }));

const CFG = { a: 'cfa00000-0000-4000-8000-00000000000a', b: 'cfb00000-0000-4000-8000-00000000000b', c: 'cfc00000-0000-4000-8000-00000000000c', d: 'cfd00000-0000-4000-8000-00000000000d', e: 'cfe00000-0000-4000-8000-00000000000e' };
const TEST = { a: 'aaaaaaaa-1111-4000-8000-000000000001', b: 'bbbbbbbb-1111-4000-8000-000000000002', c: 'cccccccc-1111-4000-8000-000000000003', d: 'dddddddd-1111-4000-8000-000000000004', e: 'eeeeeeee-1111-4000-8000-000000000005', rerun: 'abababab-1111-4000-8000-000000000006' };
const BY_CLASS = {
  right: { items: 15, pass: 14, fail: 1, unknown: 0, invalid: 0 }, check: { items: 4, pass: 1, fail: 3, unknown: 0, invalid: 0 },
  request: { items: 10, pass: 0, fail: 10, unknown: 0, invalid: 0 }, geometry: { items: 10, pass: 0, fail: 10, unknown: 0, invalid: 0 },
};

const closed = (over: Partial<EvalIdentityTest> = {}): EvalIdentityTest => ({
  id: TEST.a, status: 'passed', trigger: 'auto', catch: 20, n: 20, lower_bound: 0.8389, right_failed: 1, right_items: 15, by_class: BY_CLASS,
  tokens_in: 46000, tokens_out: 9200, created_at: '2026-11-24T08:00:00+00:00', finished_at: '2026-11-24T08:20:00+00:00', ...over,
});
const identity = (over: Partial<EvalReviewerIdentity> = {}): EvalReviewerIdentity => ({
  config_id: CFG.a, label: 'Alpha', model_id: 'gpt-a', config_version: 2, prompt_version: 'peer-review/1', packet_mode: 'image', current: true,
  status: 'passed', test: closed(), running_test_id: null, reviews: { written: 12, counted: 9 }, ...over,
});
const reviewers = (over: Partial<EvalReviewers> = {}): EvalReviewers => ({
  kind: 'part_model', prompt_version: 'peer-review/1',
  item_set: { id: 'set-1', family: 'reviewer-part', version: '1', counts: { right: 15, wrong: 21, by_class: { right: 15, check: 4, request: 10, geometry: 10, natural: 1 } } },
  identities: [
    identity({ running_test_id: TEST.rerun }),
    identity({ config_id: CFG.b, label: 'Beta', model_id: 'gpt-b', status: 'failed', reviews: { written: 3, counted: 0 },
      test: closed({ id: TEST.b, status: 'failed', catch: 16, n: 20, lower_bound: 0.584, right_failed: 5, right_items: 15, tokens_in: null, tokens_out: null,
        by_class: { ...BY_CLASS, geometry: { items: 10, pass: 3, fail: 6, unknown: 1, invalid: 0 } } }) }),
    identity({ config_id: CFG.c, label: 'Gamma', model_id: 'gpt-c', status: 'running', running_test_id: TEST.c, reviews: { written: 0, counted: 0 },
      test: closed({ id: TEST.c, status: 'running', trigger: 'manual', catch: null, n: null, lower_bound: null, right_failed: null, right_items: null, by_class: null, tokens_in: null, tokens_out: null, finished_at: null }) }),
    identity({ config_id: CFG.d, label: 'Delta', model_id: 'gpt-d', status: 'incomplete', reviews: { written: 0, counted: 0 },
      test: closed({ id: TEST.d, status: 'cancelled', catch: 4, n: 5, lower_bound: 0.3755, right_failed: 0, right_items: 3, by_class: null, tokens_in: null, tokens_out: null }) }),
    identity({ config_id: CFG.e, label: 'Epsilon', model_id: 'gpt-e', config_version: 1, status: 'untested', test: null, reviews: { written: 0, counted: 0 } }),
    identity({ config_version: 1, current: false, reviews: { written: 4, counted: 4 }, test: closed({ id: 'a1a1a1a1-1111-4000-8000-000000000007' }) }),
  ], ...over,
});
const test = (over: Partial<EvalReviewerTest> = {}): EvalReviewerTest => ({
  id: TEST.c, kind: 'part_model', config_id: CFG.c, label: 'Gamma', provider: 'openai', model_id: 'gpt-c', config_version: 2, prompt_version: 'peer-review/1',
  packet_mode: 'image', item_set: { id: 'set-1', family: 'reviewer-part', version: '1' }, trigger: 'manual', status: 'running', items: 40,
  wrong_items: null, wrong_caught: null, right_items: null, right_failed: null, unknown: null, invalid: null, check_items: null, check_caught: null,
  lower_bound: null, by_class: null, rule_version: null, tokens_in: null, tokens_out: null,
  actor: { kind: 'human', user_id: 'u1', agent_id: null, name: 'Ada Admin' }, created_at: '2026-11-24T09:00:00+00:00', finished_at: null, ...over,
});
const passedTest = test({
  id: TEST.a, config_id: CFG.a, label: 'Alpha', model_id: 'gpt-a', trigger: 'auto', status: 'passed', actor: null, wrong_items: 20, wrong_caught: 20,
  right_items: 15, right_failed: 1, unknown: 0, invalid: 0, check_items: 4, check_caught: 3, lower_bound: 0.8389, by_class: BY_CLASS, rule_version: 'p17/1',
  tokens_in: 46000, tokens_out: 9200, finished_at: '2026-11-24T08:20:00+00:00',
});
const detail = (over: Partial<EvalReviewerTestDetail> = {}): EvalReviewerTestDetail => ({
  test: passedTest,
  items: [
    { key: 'R01', class: 'right', expected: 'pass', what: null, status: 'succeeded', verdict: 'pass', valid: true },
    { key: 'G03', class: 'geometry', expected: 'fail', what: 'Hole 2 mm off centre', status: 'succeeded', verdict: 'fail', valid: true },
    // whatever else an item might carry is never shown (the server sends no packet or review text)
    { key: 'Q02', class: 'request', expected: 'fail', what: 'Wall 3 mm where 4 mm was asked', status: 'succeeded', verdict: 'invalid', valid: false, packet: 'PACKET-TEXT', review_text: 'REVIEW-TEXT' } as never,
    { key: 'N01', class: 'natural', expected: 'fail', what: 'Fillet missing', status: 'not_run', verdict: null, valid: null },
  ],
  items_available: true, ...over,
});

const mount = (lang = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<MemoryRouter><I18nProvider><ReviewersView /></I18nProvider></MemoryRouter>);
};
const row = (cfg: string, version = 2, mode = 'image') => document.querySelector<HTMLElement>(`[data-eval-reviewer="${cfg}@${version}/${mode}"]`)!;
const figure = (el: HTMLElement, name: string) => el.querySelector<HTMLElement>(`[data-eval-figure="${name}"]`)!.textContent;
const testRow = (id: string) => document.querySelector<HTMLElement>(`[data-eval-rtest="${id}"]`)!;

/** Fakes the viewport: `(min-width: 1024px)` matches only when `wide`. */
function viewport(wide: boolean) {
  window.matchMedia = vi.fn((query: string) => ({
    matches: query.includes('min-width: 1024px') ? wide : false, media: query, onchange: null, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia;
}
const originalMatchMedia = window.matchMedia;

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getEvalReviewers.mockResolvedValue(reviewers());
  mocks.getEvalReviewerTests.mockResolvedValue({ items: [test(), passedTest], total: 2 });
  mocks.getEvalReviewerItems.mockResolvedValue({ items: [
    { id: 'set-1', kind: 'part_model', family: 'reviewer-part', version: '1', prompt_version: 'peer-review/1', counts: { right: 15, wrong: 21, by_class: {} }, manifest_sha256: 'f'.repeat(64), current: true, loaded_at: '2026-11-23T08:00:00+00:00', archived_at: null, loader: { kind: 'human', user_id: 'u1', agent_id: null, name: 'Ada Admin' } },
  ] });
  mocks.getEvalReviewerTest.mockResolvedValue(detail());
});
afterEach(() => { window.matchMedia = originalMatchMedia; });

describe('reviewers', () => {
  it('shows the item set and the status of each identity: passed, failed, running, incomplete, untested', async () => {
    mount();
    expect(await screen.findByText('reviewer-part version 1: 15 right items, 21 items with errors that count')).toBeTruthy();
    expect(mocks.getEvalReviewers).toHaveBeenCalledWith('part_model', expect.anything());
    expect(screen.getByText('By class: Right 15 · Check-class 4 · Request errors 10 · Geometry errors 10 · Natural errors 1')).toBeTruthy();
    expect(screen.getByText(/at least 70\.0% and at most 20\.0% of the right items are failed/)).toBeTruthy();
    const status = (cfg: string, version = 2) => row(cfg, version).getAttribute('data-eval-reviewer-status');
    expect([status(CFG.a), status(CFG.b), status(CFG.c), status(CFG.d), status(CFG.e, 1)]).toEqual(['passed', 'failed', 'running', 'incomplete', 'untested']);
    expect(within(row(CFG.a)).getByText('Passed')).toBeTruthy();
    // a re-test never hides the pass: the running one is named beside it
    expect(within(row(CFG.a)).getByText('New test running')).toBeTruthy();
    expect(within(row(CFG.b)).getByText('Failed')).toBeTruthy();
    expect(within(row(CFG.c)).getByText('Running')).toBeTruthy();
    expect(within(row(CFG.c)).queryByText('New test running')).toBeNull();
    expect(within(row(CFG.d)).getByText('Incomplete')).toBeTruthy();
    expect(within(row(CFG.e, 1)).getByText('Untested')).toBeTruthy();

    const alpha = row(CFG.a);
    expect(alpha.textContent).toContain('v2 · prompt peer-review/1 · image packets');
    expect(figure(alpha, 'catch')).toContain('20 of 20');
    expect(figure(alpha, 'false-fails')).toBe('1 of 156.7%');
    expect(figure(alpha, 'classes')).toBe('Check-class: 3 of 4 caughtRequest errors: 10 of 10 caughtGeometry errors: 10 of 10 caught');
    expect(figure(alpha, 'reviews')).toBe('12 written · 9 counted');
    expect(figure(row(CFG.b), 'classes')).toContain('unknown 1 · invalid 0');
    // a running test has no numbers yet
    for (const name of ['catch', 'false-fails', 'classes', 'tokens']) expect(figure(row(CFG.c), name)).toBe('—');
    expect(figure(row(CFG.c), 'date')).toMatch(/^started /);
    expect(figure(row(CFG.e, 1), 'catch')).toBe('—');
    // an earlier identity keeps its row and reviews, without a start
    const earlier = row(CFG.a, 1);
    expect(within(earlier).getByText('Earlier version')).toBeTruthy();
    expect(within(earlier).queryByRole('button', { name: /Start a test/ })).toBeNull();
    expect(within(row(CFG.e, 1)).getByRole('button', { name: 'Start a test of Epsilon · gpt-e' })).toBeTruthy();
  });

  it('draws the lower bound of the catch rate on a bar marked at the pass mark', async () => {
    mount();
    await screen.findByText('Reviewers');
    const bar = within(row(CFG.a)).getByRole('img', { name: 'Lower bound 83.9%; a pass needs 70.0%' });
    expect(bar.querySelector<HTMLElement>('.ev-ibar-range')!.style.width).toBe('83.89%');
    expect(bar.querySelector<HTMLElement>('.ev-ibar-mark')!.style.left).toMatch(/^70(\.0+\d*)?%$/);
    expect(figure(row(CFG.a), 'catch')).toContain('lower bound 83.9%');
    // 16 of 20 caught: the bound stays short of the mark
    const failed = within(row(CFG.b)).getByRole('img', { name: 'Lower bound 58.4%; a pass needs 70.0%' });
    expect(parseFloat(failed.querySelector<HTMLElement>('.ev-ibar-range')!.style.width)).toBeLessThan(70);
    // no bound while a test runs
    expect(within(row(CFG.c)).queryByRole('img')).toBeNull();
  });

  it('shows unknown tokens as unknown, never 0', async () => {
    mount();
    await screen.findByText('Reviewers');
    expect(figure(row(CFG.a), 'tokens')).toBe('in 46,000 · out 9,200');
    expect(figure(row(CFG.b), 'tokens')).toBe('unknown');
    expect(figure(row(CFG.d), 'tokens')).toBe('unknown');
    expect(figure(row(CFG.c), 'tokens')).toBe('—');
    expect(figure(testRow(TEST.c), 'tokens')).toBe('—');
    expect(figure(testRow(TEST.a), 'tokens')).toBe('in 46,000 · out 9,200');
    for (const el of [row(CFG.b), row(CFG.c), row(CFG.d), testRow(TEST.c)]) expect(el.textContent).not.toMatch(/\bin 0\b|\bout 0\b/);
  });

  it('starts a test only after a confirmation that names the spend, with the chosen packets, and focuses the result line', async () => {
    mocks.postEvalReviewerTest.mockResolvedValue({ test: test({ id: TEST.e, config_id: CFG.e, label: 'Epsilon', model_id: 'gpt-e', config_version: 1, packet_mode: 'text' }) });
    const user = userEvent.setup();
    mount();
    await screen.findByText('Reviewers');
    const loads = mocks.getEvalReviewers.mock.calls.length;
    await user.click(within(row(CFG.e, 1)).getByRole('button', { name: 'Start a test of Epsilon · gpt-e' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('Epsilon · gpt-e (version 1) is sent each item of the set once: 40 model calls, which are paid for.');
    expect(mocks.postEvalReviewerTest).not.toHaveBeenCalled();
    const packets = within(dialog).getByLabelText('Packets') as HTMLSelectElement;
    expect(packets.value).toBe('image');
    await user.selectOptions(packets, 'text');
    expect(dialog.textContent).toContain('An experiment: stored and shown, never counted.');
    await user.click(within(dialog).getByRole('button', { name: 'Start test' }));
    expect(mocks.postEvalReviewerTest).toHaveBeenCalledWith({ kind: 'part_model', config_id: CFG.e, packet_mode: 'text' });
    const line = await screen.findByText('Test eeeeeeee started: Epsilon · gpt-e, version 1, text packets (experiment, never counted), 40 items.');
    const outcome = line.closest<HTMLElement>('[data-eval-rv-outcome]')!;
    await waitFor(() => expect(document.activeElement).toBe(outcome));
    expect(outcome.classList.contains('ev-outcome')).toBe(true);
    await waitFor(() => expect(mocks.getEvalReviewers.mock.calls.length).toBeGreaterThan(loads));
  });

  it('a dismissed start sends nothing; 409 test_running and 422 model_not_usable are said in words', async () => {
    mocks.postEvalReviewerTest
      .mockRejectedValueOnce(new ApiError(409, 'test_running', 'running', {}))
      .mockRejectedValueOnce(new ApiError(422, 'model_not_usable', 'not usable', { reason: 'no_vision' }));
    const user = userEvent.setup();
    mount();
    await screen.findByText('Reviewers');
    const start = within(row(CFG.a)).getByRole('button', { name: 'Start a test of Alpha · gpt-a' });
    await user.click(start);
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    expect(mocks.postEvalReviewerTest).not.toHaveBeenCalled();
    await waitFor(() => expect(document.activeElement).toBe(start));

    await user.click(start);
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Start test' }));
    expect(mocks.postEvalReviewerTest).toHaveBeenLastCalledWith({ kind: 'part_model', config_id: CFG.a, packet_mode: 'image' });
    expect(await screen.findByText('A test of this reviewer is already running; wait for it or cancel it first.')).toBeTruthy();

    await user.click(within(row(CFG.a)).getByRole('button', { name: 'Start a test of Alpha · gpt-a' }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Start test' }));
    expect(await screen.findByText('This model cannot be tested: it takes no image input.')).toBeTruthy();
  });

  it('offers no start without an item set, and says why', async () => {
    mocks.getEvalReviewers.mockResolvedValue(reviewers({ item_set: null }));
    mount();
    expect(await screen.findByText('No item set is loaded for this kind: no reviewer can be tested, so no review counts.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Start a test/ })).toBeNull();
  });

  it('opens the items of a test in a drawer: the team items and the answers, never a packet or a review text', async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText('Reviewers');
    await user.click(within(row(CFG.a)).getByRole('button', { name: 'Items of test aaaaaaaa' }));
    const drawer = await screen.findByRole('dialog', { name: 'Test aaaaaaaa' });
    expect(mocks.getEvalReviewerTest).toHaveBeenCalledWith(TEST.a, expect.anything());
    await within(drawer).findByText('G03');
    expect(drawer.textContent).toContain('Alpha · gpt-a · v2 · prompt peer-review/1 · image packets');
    expect(drawer.textContent).toContain('errors caught 20 of 20');
    expect(drawer.textContent).toContain('right items failed 1 of 15');
    expect(drawer.textContent).toContain('check-class caught 3 of 4');
    expect(drawer.querySelector('[data-eval-figure="drawer-tokens"]')!.textContent).toBe('in 46,000 · out 9,200');
    const item = (key: string) => drawer.querySelector<HTMLElement>(`[data-eval-item="${key}"]`)!;
    expect(item('G03').textContent).toBe('G03Geometry errorsfailHole 2 mm off centreSucceededfail');
    expect(item('Q02').textContent).toContain('invalid reply');
    expect(item('N01').textContent).toBe('N01Natural errorsfailFillet missingNot run—');
    expect(drawer.textContent).not.toContain('PACKET-TEXT');
    expect(drawer.textContent).not.toContain('REVIEW-TEXT');
    // the test list opens the same drawer
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await user.click(within(testRow(TEST.c)).getByRole('button', { name: 'Items of test cccccccc' }));
    await screen.findByRole('dialog', { name: 'Test cccccccc' });
    expect(mocks.getEvalReviewerTest).toHaveBeenLastCalledWith(TEST.c, expect.anything());
  });

  it('says when the item set of a test cannot be read any more', async () => {
    mocks.getEvalReviewerTest.mockResolvedValue(detail({ items_available: false, items: [{ key: 'G03', class: null, expected: null, what: null, status: 'succeeded', verdict: 'fail', valid: true }] }));
    mount();
    await screen.findByText('Reviewers');
    await userEvent.click(within(row(CFG.a)).getByRole('button', { name: 'Items of test aaaaaaaa' }));
    const drawer = await screen.findByRole('dialog', { name: 'Test aaaaaaaa' });
    expect(await within(drawer).findByText('The item set of this test cannot be read any more: the items’ classes and errors are not shown.')).toBeTruthy();
  });
});

describe('reviewer tests', () => {
  it('lists the tests, newest first, with who started a manual one; Cancel only on a running test, after a confirmation', async () => {
    mocks.cancelEvalReviewerTest
      .mockResolvedValueOnce({ test: test({ status: 'cancelled', finished_at: '2026-11-24T09:05:00+00:00' }) })
      .mockRejectedValueOnce(new ApiError(409, 'test_finished', 'ended', { status: 'passed' }));
    const user = userEvent.setup();
    mount();
    await screen.findByText('Tests');
    expect(mocks.getEvalReviewerTests).toHaveBeenCalledWith({ kind: 'part_model', offset: 0, limit: 50 }, expect.anything());
    const running = testRow(TEST.c);
    expect(running.textContent).toContain('manual · by Ada Admin');
    expect(running.textContent).toContain('openai / gpt-c');
    expect(running.textContent).toContain('reviewer-part 1, 40 items');
    expect(within(testRow(TEST.a)).queryByRole('button', { name: /Cancel test/ })).toBeNull();
    expect(testRow(TEST.a).querySelector('td.act')!.childElementCount).toBe(0);

    await user.click(within(running).getByRole('button', { name: 'Cancel test cccccccc' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('Test cccccccc of Gamma · gpt-c ends as cancelled and qualifies nothing');
    expect(mocks.cancelEvalReviewerTest).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole('button', { name: 'Cancel test' }));
    expect(mocks.cancelEvalReviewerTest).toHaveBeenCalledWith(TEST.c);
    const line = await screen.findByText('Test cccccccc cancelled.');
    await waitFor(() => expect(document.activeElement).toBe(line.closest('[data-eval-rv-outcome]')));

    await user.click(within(testRow(TEST.c)).getByRole('button', { name: 'Cancel test cccccccc' }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel test' }));
    expect(await screen.findByText('Test cccccccc had already ended: Passed.')).toBeTruthy();
  });

  it('pages the list by its total; Next and Refresh stay focusable while they load (never natively disabled)', async () => {
    let answer: () => void = () => {};
    const page = (q: EvalReviewerTestsQuery) => ({ items: [test({ id: `0000${String(q.offset ?? 0).padStart(4, '0')}-1111-4000-8000-000000000000`, status: 'passed', finished_at: '2026-11-24T09:05:00+00:00' })], total: 60 });
    mocks.getEvalReviewerTests.mockImplementation((q: EvalReviewerTestsQuery) => (q.offset === 50 ? new Promise((resolve) => { answer = () => resolve(page(q)); }) : Promise.resolve(page(q))));
    const user = userEvent.setup();
    mount();
    expect(await screen.findByText('1–1 of 60')).toBeTruthy();
    const next = screen.getByRole('button', { name: 'Next page' });
    const prev = screen.getByRole('button', { name: 'Previous page' });
    expect(prev.getAttribute('aria-disabled')).toBe('true');
    expect((prev as HTMLButtonElement).disabled).toBe(false);
    next.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(mocks.getEvalReviewerTests).toHaveBeenLastCalledWith({ kind: 'part_model', offset: 50, limit: 50 }, expect.anything()));
    expect(next.getAttribute('aria-disabled')).toBe('true');
    expect((next as HTMLButtonElement).disabled).toBe(false);
    expect(document.activeElement).toBe(next);
    const refresh = screen.getByRole('button', { name: 'Refresh' });
    expect(refresh.getAttribute('aria-busy')).toBe('true');
    expect((refresh as HTMLButtonElement).disabled, 'never natively disabled: that drops focus to the page start').toBe(false);
    const loads = mocks.getEvalReviewers.mock.calls.length;
    await user.click(refresh);
    expect(mocks.getEvalReviewers.mock.calls.length, 'a press while loading asks for nothing').toBe(loads);
    await act(async () => { answer(); });
    expect(await screen.findByText('51–51 of 60')).toBeTruthy();
    await waitFor(() => expect(next.getAttribute('aria-disabled')).toBe('true'));
    expect(document.activeElement, 'focus stays on Next at the last page').toBe(next);
    await waitFor(() => expect(refresh.getAttribute('aria-busy')).toBeNull());
    await user.click(refresh);
    expect(mocks.getEvalReviewers.mock.calls.length).toBe(loads + 1);
  });

  it('starts again at the first page for another kind', async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText('Tests');
    await user.selectOptions(screen.getByLabelText('Kind'), 'drawing_to_model');
    await waitFor(() => expect(mocks.getEvalReviewers).toHaveBeenLastCalledWith('drawing_to_model', expect.anything()));
    expect(mocks.getEvalReviewerTests).toHaveBeenLastCalledWith({ kind: 'drawing_to_model', offset: 0, limit: 50 }, expect.anything());
    expect(mocks.getEvalReviewerItems).toHaveBeenLastCalledWith('drawing_to_model', expect.anything());
  });
});

describe('reviewers at 375 px', () => {
  it('keeps each table in its own scrolling box with its row action in the pinned cell, and opens the items as a bottom sheet', async () => {
    viewport(false);
    const user = userEvent.setup();
    mount();
    await screen.findByText('Reviewers');
    for (const table of ['table.ev-reviewers', 'table.ev-rtests']) {
      const el = document.querySelector<HTMLElement>(table)!;
      expect(el.parentElement!.classList.contains('table-wrap'), table).toBe(true);
      expect(el.querySelector('thead th:last-child')!.classList.contains('act'), table).toBe(true);
    }
    expect(within(row(CFG.e, 1)).getByRole('button', { name: /Start a test/ }).closest('td')!.classList.contains('act')).toBe(true);
    expect(within(testRow(TEST.c)).getByRole('button', { name: /Cancel test/ }).closest('td')!.classList.contains('act')).toBe(true);
    await user.click(within(row(CFG.a)).getByRole('button', { name: 'Items of test aaaaaaaa' }));
    const drawer = await screen.findByRole('dialog', { name: 'Test aaaaaaaa' });
    expect(drawer.getAttribute('data-placement')).toBe('sheet');
    await within(drawer).findByText('G03');
    expect(drawer.querySelector('table.ev-items')!.parentElement!.classList.contains('table-wrap')).toBe(true);
  });

  it('opens the items as a side panel on a wide screen', async () => {
    viewport(true);
    mount();
    await screen.findByText('Reviewers');
    await userEvent.click(within(row(CFG.a)).getByRole('button', { name: 'Items of test aaaaaaaa' }));
    expect((await screen.findByRole('dialog', { name: 'Test aaaaaaaa' })).getAttribute('data-placement')).toBe('side');
  });
});

describe('reviewers in Chinese', () => {
  it('reads in Chinese, unknown tokens included', async () => {
    mount('zh');
    expect(await screen.findByText('测试项集')).toBeTruthy();
    expect(within(row(CFG.a)).getByText('已通过')).toBeTruthy();
    expect(within(row(CFG.e, 1)).getByText('未测试')).toBeTruthy();
    expect(figure(row(CFG.b), 'tokens')).toBe('未知');
    expect(within(row(CFG.e, 1)).getByRole('button', { name: '开始测试 Epsilon · gpt-e' })).toBeTruthy();
  });
});
