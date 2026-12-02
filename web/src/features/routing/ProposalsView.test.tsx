// @vitest-environment jsdom
// Settings → Evaluation → Proposals (routing R4, AC30's page part): the open and the answered proposals with their filters
// and pager, the last check in words, the selected proposal's frozen evidence (the deciding policy's Fixed and Live
// rankings side by side, the other policy below) and what holds now; approve (a confirmation that is not `danger`)
// sending the hash and list version the page showed, every 409 as a sentence with a reload, decline, the `evaluation`
// flag off (approve disabled), the 375 px stacking container, and Chinese.
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type {
  RoutingEvidence, RoutingEvidenceRanking, RoutingProposal, RoutingProposalCheck, RoutingProposals, RoutingProposalsQuery,
} from '../../api/routing';
import { I18nProvider } from '../../i18n/I18nProvider';
import type { ViewFlags } from '../evaluation/model';
import { ProposalsView } from './ProposalsView';

const mocks = vi.hoisted(() => ({
  getRoutingProposals: vi.fn(), getRoutingProposal: vi.fn(), approveRoutingProposal: vi.fn(), declineRoutingProposal: vi.fn(),
}));
vi.mock('../../api/routing', async (original) => ({ ...(await original<typeof import('../../api/routing')>()), ...mocks }));

const CFG = { a: '11111111-1111-4111-8111-111111111111', b: '22222222-2222-4222-8222-222222222222', c: '33333333-3333-4333-8333-333333333333' };
const HASH = 'ab'.repeat(32);
const ADA = { kind: 'human' as const, user_id: 'u1', agent_id: null, name: 'Ada Admin' };
const ALPHA = { config_id: CFG.a, config_version: 2, label: 'Alpha', provider: 'openai_compatible', model_id: 'gpt-a' };
const BETA = { config_id: CFG.b, config_version: 1, label: 'Beta', provider: 'gemini', model_id: 'gem-b' };
const ON: ViewFlags = { evaluation: true, routing: true };

const fixed = (over: Partial<RoutingEvidenceRanking> = {}): RoutingEvidenceRanking => ({
  state: 'clear', leader: CFG.b, candidate: CFG.b, minimum: 10, reset_id: null,
  identities: [
    { identity: CFG.b, config_id: CFG.b, config_version: 1, earlier_version: false },
    { identity: CFG.a, config_id: CFG.a, config_version: 2, earlier_version: false },
    { identity: CFG.c, config_id: CFG.c, config_version: 1, earlier_version: true },
  ],
  pairs: [
    { a: CFG.b, b: CFG.a, count: 12, mean: 0.25, interval: [0.1, 0.4], state: 'clear', leader: CFG.b },
    { a: CFG.b, b: CFG.c, count: 4, mean: 0.1, interval: null, state: 'not_enough_results', leader: null },
  ],
  runs: [{ run_id: 'run0001abcdef', identity: CFG.b, finished_at: '2026-11-24T08:00:00+00:00' }, { run_id: 'run0002abcdef', identity: CFG.a, finished_at: '2026-11-23T08:00:00+00:00' }],
  ...over,
});
const live = (over: Partial<RoutingEvidenceRanking> = {}): RoutingEvidenceRanking => ({
  state: 'clear', leader: `${CFG.b}@1`, candidate: `${CFG.b}@1`, minimum: 20, reset_id: null,
  identities: [
    { identity: `${CFG.b}@1`, config_id: CFG.b, config_version: 1, earlier_version: false },
    { identity: `${CFG.a}@2`, config_id: CFG.a, config_version: 2, earlier_version: false },
  ],
  pairs: [{ a: `${CFG.b}@1`, b: `${CFG.a}@2`, count: 24, mean: 0.3, interval: [0.12, 0.48], state: 'clear', leader: `${CFG.b}@1` }],
  period: { from: '2026-10-26T09:00:00+00:00', to: '2026-11-25T09:00:00+00:00' },
  ...over,
});
const evidence = (over: Partial<RoutingEvidence> = {}): RoutingEvidence => ({
  rule: 'r4/1', kind: 'part_model', type: 'change', decided_by: { source: 'fixed', policy: 'standard' }, first: ALPHA, proposed: BETA,
  list_version: 3, computed_at: '2026-11-25T09:00:00+00:00',
  rankings: {
    'fixed/standard': fixed(), 'fixed/turbo': fixed({ state: 'not_separable', leader: null }),
    'live/standard': live(), 'live/turbo': { state: 'not_ranked', leader: null, candidate: null, minimum: 20, identities: [], pairs: [], reset_id: null, period: { from: null, to: null } },
  },
  ...over,
});
const proposal = (over: Partial<RoutingProposal> = {}): RoutingProposal => ({
  id: 'p1', kind: 'part_model', type: 'change', policy: 'standard', source: 'fixed', status: 'open', closed_reason: null,
  current: ALPHA, proposed: BETA, list_version: 3, approved_list_version: null, evidence_hash: HASH,
  created_at: '2026-11-25T09:00:00+00:00', closed_at: null, answered_at: null, answered_by: null, answer_reason: null, quiet_until: null,
  ...over,
});
const detail = (over: Partial<RoutingProposal> = {}): RoutingProposal => proposal({
  evidence: evidence(), recheck: null,
  now: { list_version: 3, first: { config_id: CFG.a, label: 'Alpha' }, outcome: 'proposal', checked_at: '2026-11-25T10:00:00+00:00', readiness: { usable: true, issue_codes: [] } },
  ...over,
});
const CHECK: RoutingProposalCheck = {
  id: 'c1', started_at: '2026-11-25T09:00:00+00:00', finished_at: '2026-11-25T09:00:01+00:00', duration_ms: 1500, recorded: 1, closed: 0,
  outcomes: { part_model: { change: 'proposal', return: null }, main_agent: { change: 'not_listed', return: null }, assembly: { change: 'disagree', return: 'earlier_version' } },
};
const openPage = (items: RoutingProposal[] = [proposal()], last_check: RoutingProposalCheck | null = CHECK): RoutingProposals => ({ items, total: items.length, last_check });
const answeredItems = (n: number, offset = 0) => Array.from({ length: n }, (_, i) => proposal({
  id: `a${offset + i}`, kind: 'main_agent', status: i % 2 ? 'declined' : 'approved', answered_by: ADA, answered_at: '2026-11-20T09:00:00+00:00',
  current: { ...ALPHA, label: `Old ${offset + i}` }, approved_list_version: i % 2 ? null : 5,
}));

const mount = (path = '/settings?section=evaluation&view=proposals&proposal=p1', flags: ViewFlags = ON, lang = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<MemoryRouter initialEntries={[path]}><I18nProvider><ProposalsView flags={flags} /></I18nProvider></MemoryRouter>);
};
const panel = () => document.querySelector<HTMLElement>('[data-rt-proposal="p1"]')!;
const card = (key: string) => document.querySelector<HTMLElement>(`[data-rt-evidence-ranking="${key}"]`)!;
const resultLine = () => document.querySelector<HTMLElement>('[data-rt-prop-result]')!;
/** The element once it is rendered. */
const found = (selector: string) => waitFor(() => {
  const el = document.querySelector<HTMLElement>(selector);
  if (!el) throw new Error(`no ${selector}`);
  return el;
});

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getRoutingProposals.mockImplementation((q: RoutingProposalsQuery = {}) => Promise.resolve(
    q.status === 'open' ? openPage() : { items: answeredItems(2), total: 2, last_check: CHECK }));
  mocks.getRoutingProposal.mockResolvedValue(detail());
});

describe('proposals: the selected proposal', () => {
  it('shows the fixed and the live ranking of the deciding policy side by side with the frozen evidence, and what holds now', async () => {
    mount();
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    expect(mocks.getRoutingProposal).toHaveBeenCalledWith('p1', expect.anything());
    const box = panel();
    expect(box.querySelector('[data-rt-prop-model="current"]')!.textContent).toBe('First model when proposedAlphaOpenAI-compatible · gpt-a · v2');
    expect(within(box.querySelector('[data-rt-prop-model="proposed"]') as HTMLElement).getByText('Beta')).toBeTruthy();
    expect(box.querySelector('[data-rt-prop-meta]')!.textContent).toMatch(/^List version 3 · decided by the fixed cases \(Standard\) · proposed /);

    // the two rankings of the deciding policy, side by side in one container, each with its own state
    const pair = box.querySelector('[data-rt-evidence-pair]') as HTMLElement;
    expect(pair.getAttribute('data-rt-evidence-pair')).toBe('standard');
    expect([...pair.children].map((c) => c.getAttribute('data-rt-evidence-ranking'))).toEqual(['fixed/standard', 'live/standard']);
    const f = card('fixed/standard');
    expect(within(f).getByText('Fixed cases · Standard')).toBeTruthy();
    expect(within(f).getByText('Decided')).toBeTruthy();
    expect(f.getAttribute('data-eval-state')).toBe('clear');
    expect(within(f).getByText('Leader: Beta')).toBeTruthy();
    expect(within(f).getByText('At least 10 common cases per comparison.')).toBeTruthy();
    const ident = (key: string) => f.querySelector<HTMLElement>(`[data-rt-identity="${key}"]`)!;
    expect(within(ident(CFG.b)).getByText('Proposed')).toBeTruthy();
    expect(within(ident(CFG.a)).getByText('First when proposed')).toBeTruthy();
    expect(within(ident(CFG.c)).getByText('33333333')).toBeTruthy();  // a model the proposal does not name: its id's start
    expect(within(ident(CFG.c)).getByText('Earlier version')).toBeTruthy();
    const fixedPair = f.querySelector<HTMLElement>(`[data-rt-pair="${CFG.b}|${CFG.a}"]`)!;
    expect(fixedPair.textContent).toContain('Beta vs Alpha');
    expect(fixedPair.textContent).toContain('12 common cases · mean d +0.25 · 95% interval +0.1 to +0.4');
    expect(fixedPair.querySelector('[role="img"]')!.getAttribute('aria-label')).toBe('95% interval +0.1 to +0.4');
    expect(within(f).getByText('2 ranked runs')).toBeTruthy();
    expect(f.textContent).toContain('Run run0001a · Beta · finished');

    const l = card('live/standard');
    expect(within(l).getByText('Live evidence · Standard')).toBeTruthy();
    expect(within(l).queryByText('Decided')).toBeNull();
    expect(within(l).getByText('Leader: Beta · v1')).toBeTruthy();
    expect(l.querySelector(`[data-rt-pair="${CFG.b}@1|${CFG.a}@2"]`)!.textContent).toContain('24 requests compared · mean d +0.3');
    expect(l.querySelector('[data-rt-period]')!.textContent).toMatch(/^Period: .+ to .+\.$/);

    // the other policy's states below; the evidence's time and rule
    expect(box.querySelector('[data-rt-evidence-other="turbo"]')!.textContent).toBe('Under Turbo: fixed cases Not separable; live evidence Not ranked.');
    expect(box.textContent).toMatch(/Computed .+ \(rule r4\/1\)\./);
    // now
    const now = box.querySelector('[data-rt-now]') as HTMLElement;
    expect(now.textContent).toContain('The list is at version 3; its first model is Alpha.');
    expect(now.textContent).toContain('The proposed model can serve this kind now.');
    expect(now.querySelector('[data-rt-now-outcome]')!.textContent).toMatch(/^The last check \(.+\) found the rankings still support this proposal; an approval reads them again\.$/);
  });

  it('says what an approval would find now when the list changed or the rankings no longer hold, and a model that cannot serve', async () => {
    mocks.getRoutingProposal.mockResolvedValue(detail({ now: { list_version: 4, first: null, outcome: 'disagree', checked_at: null, readiness: { usable: false, issue_codes: ['config_disabled'] } } }));
    mount();
    const now = await found('[data-rt-proposal="p1"] [data-rt-now]');
    expect(now.textContent).toContain('The list is at version 4; it has no first model.');
    expect(now.querySelector('[data-rt-now-ready="false"]')!.textContent).toMatch(/^The proposed model cannot serve this kind now: .+\.$/);
    expect(now.querySelector('[data-rt-now-outcome]')!.textContent).toBe('The rankings no longer support it (rankings disagree): an approval would close it as superseded.');
  });

  it('shows an answered proposal without the answer form, with who answered, the reason and the quiet period', async () => {
    mocks.getRoutingProposal.mockResolvedValue(detail({
      status: 'approved', answered_by: ADA, answered_at: '2026-11-25T10:00:00+00:00', answer_reason: 'Beta wins', approved_list_version: 4,
      quiet_until: '2026-12-25T10:00:00+00:00', recheck: evidence({ computed_at: '2026-11-25T10:00:00+00:00' }), closed_at: '2026-11-25T10:00:00+00:00',
    }));
    mount();
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    const closure = panel().querySelector('[data-rt-prop-closure]') as HTMLElement;
    expect(closure.textContent).toMatch(/Approved by Ada Admin .+: list version 4\./);
    expect(within(closure).getByText('Reason: Beta wins')).toBeTruthy();
    expect(closure.textContent).toMatch(/Quiet until .+\./);
    expect(closure.textContent).toMatch(/Checked again at the approval: .+\./);
    expect(panel().querySelector('[data-rt-prop-answer]')).toBeNull();
    expect(within(panel()).queryByRole('button', { name: /Approve/ })).toBeNull();
    expect(panel().querySelector('[data-rt-now-outcome]')).toBeNull();
  });
});

describe('proposals: approve and decline', () => {
  it('approves after a confirmation that opens on its confirm button, sending the hash and list version the page showed', async () => {
    mocks.approveRoutingProposal.mockResolvedValue({ proposal: detail({ status: 'approved', approved_list_version: 4 }), kind: { version: 4 } });
    const user = userEvent.setup();
    mount();
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    const approve = within(panel()).getByRole('button', { name: /Approve/ });
    expect(approve).toHaveProperty('disabled', true);  // a reason first
    await user.type(within(panel()).getByLabelText('Reason'), ' Beta leads both ');
    expect(approve).toHaveProperty('disabled', false);
    await user.click(approve);
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Approve this proposal?')).toBeTruthy();
    expect(within(dialog).getByText('Beta becomes the first model of Part model and Alpha the second; the other models keep their order. Requests that start after the approval use Beta first; requests already running keep their models. Lists and order can undo it.')).toBeTruthy();
    const confirm = within(dialog).getByRole('button', { name: 'Approve' });
    await waitFor(() => expect(document.activeElement).toBe(confirm));  // not `danger`: reversible by an undo or a return
    expect(confirm.className).not.toContain('danger');
    expect(mocks.approveRoutingProposal).not.toHaveBeenCalled();
    mocks.getRoutingProposal.mockResolvedValue(detail({ status: 'approved', approved_list_version: 4 }));
    await user.click(confirm);
    expect(mocks.approveRoutingProposal).toHaveBeenCalledWith('p1', { expected_evidence_hash: HASH, expected_list_version: 3, reason: 'Beta leads both' });
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(resultLine().textContent).toBe('Approved: list version 4 of Part model puts Beta first.');
    await waitFor(() => expect(document.activeElement).toBe(resultLine()));
    // the lists and the proposal are read again
    await waitFor(() => expect(panel().getAttribute('data-rt-proposal-status')).toBe('approved'));
    expect(mocks.getRoutingProposals.mock.calls.filter(([q]) => q.status === 'open').length).toBeGreaterThan(1);
  });

  it('a dismissed confirmation sends nothing and returns focus to Approve', async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    await user.type(within(panel()).getByLabelText('Reason'), 'maybe');
    const approve = within(panel()).getByRole('button', { name: /Approve/ });
    await user.click(approve);
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(mocks.approveRoutingProposal).not.toHaveBeenCalled();
    await waitFor(() => expect(document.activeElement).toBe(approve));
  });

  const refusals: [string, ApiError, string, string[]?][] = [
    ['stale page', new ApiError(409, 'evidence_changed', 'stale', { reason: 'stale_page' }),
      'The evidence changed since this page was loaded; nothing was approved. Reload and read it again.'],
    ['superseded', new ApiError(409, 'evidence_changed', 'gone', { reason: 'disagree', status: 'superseded' }),
      'The rankings no longer support this proposal (rankings disagree); it is closed as superseded and nothing was approved.'],
    ['list changed', new ApiError(409, 'list_changed', 'changed', { current_version: 5 }),
      'The list of this kind changed since the proposal (now version 5); nothing was approved.'],
    ['model not ready', new ApiError(409, 'model_not_ready', 'not ready', { entries: [{ config_id: CFG.b, label: 'Beta', issue_codes: ['config_disabled'] }, { config_id: CFG.c, label: null, issue_codes: ['config_gone'] }] }),
      'A model cannot serve this kind now; nothing was approved.', ['Beta: ', '33333333: ']],
    ['closed', new ApiError(409, 'proposal_closed', 'closed', { status: 'declined' }), 'This proposal is already closed (Declined); nothing changed.'],
    ['evaluation off', new ApiError(409, 'feature_disabled', 'off', { feature: 'evaluation' }), 'Evaluation is off; nothing was approved.'],
  ];
  for (const [name, error, sentence, entries] of refusals) {
    it(`words a 409 (${name}) and offers a reload`, async () => {
      mocks.approveRoutingProposal.mockRejectedValue(error);
      const user = userEvent.setup();
      mount();
      await screen.findByText('Part model: new first model', { selector: 'h2' });
      await user.type(within(panel()).getByLabelText('Reason'), 'go');
      await user.click(within(panel()).getByRole('button', { name: /Approve/ }));
      await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Approve' }));
      const alert = await within(resultLine()).findByRole('alert');
      expect(alert.textContent).toContain(sentence);
      for (const e of entries ?? []) expect(within(alert).getByText(new RegExp(`^${e}`))).toBeTruthy();
      await waitFor(() => expect(document.activeElement).toBe(resultLine()));
      const reads = mocks.getRoutingProposal.mock.calls.length;
      await user.click(within(alert).getByRole('button', { name: 'Reload' }));
      await waitFor(() => expect(mocks.getRoutingProposal.mock.calls.length).toBe(reads + 1));
      expect(within(panel()).getByLabelText('Reason')).toHaveProperty('value', 'go');  // nothing written: the reason stays
    });
  }

  it('declines at once with the reason; the answer changes no list and says until when the model is held', async () => {
    mocks.declineRoutingProposal.mockResolvedValue({ proposal: detail({ status: 'declined', quiet_until: '2026-12-25T10:00:00+00:00' }) });
    const user = userEvent.setup();
    mount();
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    await user.type(within(panel()).getByLabelText('Reason'), 'not yet');
    await user.click(within(panel()).getByRole('button', { name: /Decline/ }));
    expect(mocks.declineRoutingProposal).toHaveBeenCalledWith('p1', 'not yet');
    expect(mocks.approveRoutingProposal).not.toHaveBeenCalled();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    await waitFor(() => expect(resultLine().textContent).toMatch(/^Declined: no list changed\. Beta is not proposed again for Part model before .+ unless new evidence arrives\.$/));
    await waitFor(() => expect(document.activeElement).toBe(resultLine()));
  });

  it('with evaluation off says so and disables approve; decline still works', async () => {
    mocks.declineRoutingProposal.mockResolvedValue({ proposal: detail({ status: 'declined', quiet_until: '2026-12-25T10:00:00+00:00' }) });
    const user = userEvent.setup();
    const { container } = mount(undefined, { evaluation: false, routing: true });
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    expect(container.querySelector('[data-rt-evaluation-off]')!.textContent).toBe('Evaluation is off: proposals can be read and declined, but not approved.');
    await user.type(within(panel()).getByLabelText('Reason'), 'no');
    expect(within(panel()).getByRole('button', { name: /Approve/ })).toHaveProperty('disabled', true);
    const decline = within(panel()).getByRole('button', { name: /Decline/ });
    expect(decline).toHaveProperty('disabled', false);
    await user.click(decline);
    expect(mocks.declineRoutingProposal).toHaveBeenCalledWith('p1', 'no');
  });
});

describe('proposals: the lists and the last check', () => {
  it('lists the open proposals with a link each and words the last check per kind', async () => {
    const { container } = mount('/settings?section=evaluation&view=proposals');
    const open = await found('[data-rt-open]');
    const row = open.querySelector<HTMLElement>('[data-rt-proposal-row="p1"]')!;
    expect(within(row).getByRole('link').getAttribute('href')).toBe('/settings?section=evaluation&view=proposals&proposal=p1');
    expect(row.textContent).toContain('Alpha → Beta');
    expect(within(row).getByText('Open')).toBeTruthy();
    expect(mocks.getRoutingProposal).not.toHaveBeenCalled();  // nothing selected
    const check = container.querySelector('[data-rt-last-check]') as HTMLElement;
    expect(check.textContent).toMatch(/Started .+; took 1\.5 s; 1 recorded, 0 closed\./);
    expect(check.querySelector('[data-rt-check-kind="part_model"]')!.textContent).toBe('Part model: proposal recorded');
    expect(check.querySelector('[data-rt-check-kind="main_agent"]')!.textContent).toBe('Main agent: leads, not on the allowed list');
    expect(check.querySelector('[data-rt-check-kind="assembly"]')!.textContent).toBe('Assembly: rankings disagree (return: evidence is for an earlier version)');
  });

  it('says when nothing is open and no check has run', async () => {
    mocks.getRoutingProposals.mockImplementation((q: RoutingProposalsQuery = {}) => Promise.resolve(
      q.status === 'open' ? openPage([], null) : { items: [], total: 0, last_check: null }));
    const { container } = mount('/settings?section=evaluation&view=proposals');
    expect(await screen.findByText('No open proposal.')).toBeTruthy();
    expect(container.querySelector('[data-rt-last-check]')!.textContent).toContain('No check has run yet.');
    expect(container.querySelector('[data-rt-answered-none]')!.textContent).toBe('No proposal matches.');
  });

  it('pages the answered proposals and filters them by status and kind, the pager keeping focus while it loads', async () => {
    mocks.getRoutingProposals.mockImplementation((q: RoutingProposalsQuery = {}) => Promise.resolve(
      q.status === 'open' ? openPage() : { items: answeredItems(q.offset ? 5 : 20, q.offset ?? 0), total: 25, last_check: CHECK }));
    const user = userEvent.setup();
    mount('/settings?section=evaluation&view=proposals');
    const answered = await found('[data-rt-answered]');
    await waitFor(() => expect(answered.querySelectorAll('[data-rt-proposal-row]')).toHaveLength(20));
    expect(mocks.getRoutingProposals).toHaveBeenCalledWith({ status: 'answered', kind: null, offset: 0 }, expect.anything());
    const first = answered.querySelector<HTMLElement>('[data-rt-proposal-row="a0"]')!;
    expect(first.textContent).toContain('Main agent: new first model');
    expect(within(first).getByText('Approved')).toBeTruthy();
    expect(within(answered.querySelector<HTMLElement>('[data-rt-proposal-row="a1"]')!).getByText('Declined')).toBeTruthy();
    expect(within(answered).getByText('1–20 of 25')).toBeTruthy();
    const next = within(answered).getByRole('button', { name: 'Next page' });
    await user.click(next);
    expect(mocks.getRoutingProposals).toHaveBeenLastCalledWith({ status: 'answered', kind: null, offset: 20 }, expect.anything());
    expect(document.activeElement).toBe(next);
    await waitFor(() => expect(within(answered).getByText('21–25 of 25')).toBeTruthy());
    await user.selectOptions(within(answered).getByLabelText('Status'), 'all');
    expect(mocks.getRoutingProposals).toHaveBeenLastCalledWith({ status: 'all', kind: null, offset: 0 }, expect.anything());
    await user.selectOptions(within(answered).getByLabelText('Kind'), 'main_agent');
    expect(mocks.getRoutingProposals).toHaveBeenLastCalledWith({ status: 'all', kind: 'main_agent', offset: 0 }, expect.anything());
  });

  it('opens a proposal picked from a list and moves focus to its heading', async () => {
    mocks.getRoutingProposal.mockImplementation((id: string) => Promise.resolve(detail({ id })));
    const user = userEvent.setup();
    mount('/settings?section=evaluation&view=proposals');
    const row = await found('[data-rt-open] [data-rt-proposal-row="p1"]');
    await user.click(within(row).getByRole('link'));
    const heading = await screen.findByText('Part model: new first model', { selector: 'h2' });
    expect(mocks.getRoutingProposal).toHaveBeenCalledWith('p1', expect.anything());
    await waitFor(() => expect(document.activeElement).toBe(heading));
    expect(row.getAttribute('aria-current')).toBe('true');
  });

  it('keeps Refresh rendered and focusable while it reads again', async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    const refresh = screen.getByRole('button', { name: 'Refresh' });
    const before = mocks.getRoutingProposals.mock.calls.length;
    await user.click(refresh);
    expect(mocks.getRoutingProposals.mock.calls.length).toBe(before + 2);
    expect(document.activeElement).toBe(refresh);
    await waitFor(() => expect(mocks.getRoutingProposal).toHaveBeenCalledTimes(2));
  });
});

describe('proposals at 375 px', () => {
  it('puts the two rankings in the stacking `.ev-rankings` grid and wraps the models and rows inside their boxes', async () => {
    mount();
    await screen.findByText('Part model: new first model', { selector: 'h2' });
    const pair = panel().querySelector('[data-rt-evidence-pair]') as HTMLElement;
    expect(pair.classList.contains('ev-rankings'), 'one column below two 320 px cards (evaluationLayout.test.ts pins the rule)').toBe(true);
    expect(card('fixed/standard').classList.contains('ev-rank')).toBe(true);
    expect(panel().querySelector('[data-rt-prop-models]')!.classList.contains('rt-prop-models')).toBe(true);
    expect(document.querySelector('[data-rt-proposal-row]')!.classList.contains('rt-prop-row')).toBe(true);
    expect(document.querySelector('table')).toBeNull();  // no wide table to swipe
  });
});

describe('proposals in Chinese', () => {
  it('reads in Chinese', async () => {
    mount(undefined, ON, 'zh');
    expect(await screen.findByText('提议时冻结的证据')).toBeTruthy();
    expect(within(panel()).getByRole('button', { name: /批准/ })).toBeTruthy();
    expect(within(panel()).getByRole('button', { name: /拒绝/ })).toBeTruthy();
    expect(panel().querySelector('[data-rt-now-outcome]')!.textContent).toMatch(/^最近一次检查（.+）时排名仍然支持这条提议；批准时会重新读取排名。$/);
    expect(screen.getByText('待处理的提议')).toBeTruthy();
  });
});
