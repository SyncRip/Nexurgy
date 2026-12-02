// @vitest-environment jsdom
import { act, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiOperation } from '../../api/assistant';
import type { CadTool, CadToolCatalog, CadToolsSnapshot, Finding, ModelingRecord } from '../../api/cadTools';
import type { CheckScopeReason, KeptCandidate, ResultCheck, ResultState } from '../../api/types';
import { I18nProvider } from '../../i18n/I18nProvider';
import { OperationEngine } from './OperationEngine';
import { LATE_PREVIEW_MS, useOperationEngine } from './useOperationEngine';

const api = vi.hoisted(() => ({ getOperationEngine: vi.fn(), getCadTools: vi.fn(), switchOperationTools: vi.fn(), downloadBestStep: vi.fn() }));
vi.mock('../../api/cadTools', async (original) => ({ ...(await original<typeof import('../../api/cadTools')>()), ...api }));

const TIME = '2026-11-03T00:00:00Z';
const ALL = ['cadquery', 'build123d', 'ocp'] as const;
const frozen = (over: Partial<CadToolsSnapshot> = {}): CadToolsSnapshot =>
  ({ v: 2, preferred_tool: 'auto', allowed_tools: [...ALL], source: 'project', project_version: 3, ...over });
const review = (passed: number, failed: number) => ({
  readback: { status: 'passed' }, intended: { status: 'passed' },
  requirements: { status: failed ? 'failed' : 'passed', passed: Array(passed).fill('r'), failed: Array(failed).fill('r'), unknown: [] },
});
const record = (over: Partial<ModelingRecord> = {}): ModelingRecord => ({
  v: 3, policy: { preferred_tool: 'auto', allowed_tools: [...ALL] }, status: null, stage: 'execute', error: null,
  facts: { useful: false, timely_delivery: false, fully_conformant: false, timely_conformance: false },
  operations: [], candidates: [], attempts: [], best: null, tools_used: [], policy_changes: [], races: [], heals: [], diagnoses: [],
  ledger: { limits: { candidates: 8, tool_jobs: 16, seconds: 1200, first_useful_s: 300 }, used: { candidates: 0, tool_jobs: 0, seconds: 10 } },
  ...over,
});
const operation = (status: AiOperation['status'], cad_tools: CadToolsSnapshot, engine?: ModelingRecord): AiOperation => ({
  id: 'op1', conversation_id: 'c1', message_id: 'm1', kind: 'model_modify', status,
  request: { text: 'Add a rib', operation: 'model_modify', requested_operation: 'auto', target: null, references: [], constraints: [],
    task_id: null, model_config_id: null, client_request_id: 'r1', cad_tools },
  task: null, part: null, run: null, question: null, result: engine ? { kind: 'model', items: [], engine } : null, error: null,
  simulated: false, retry_of: null, context_build: null, created_at: TIME, updated_at: TIME, finished_at: status === 'running' ? null : TIME,
});
const show = (op: AiOperation) => {
  localStorage.setItem('partroute.lang', 'en');
  return render(<I18nProvider><OperationEngine op={op} archived={false} /></I18nProvider>);
};

beforeEach(() => vi.resetAllMocks());

describe('operation CAD modeling loop', () => {
  it('shows the operations, the four facts separately and the best useful model of a stopped request without polling', async () => {
    const engine = record({
      status: 'budget_exhausted', stage: 'complete',
      error: { category: 'budget_exhausted', message: 'the candidate budget is used up', alternatives: [] },
      facts: { useful: true, timely_delivery: true, fully_conformant: false, timely_conformance: false, t_useful_s: 42 },
      operations: [
        { n: 1, kind: 'create', purpose: 'create', decisions: [], attempts: ['a1'], status: 'accepted', candidate: 'G1' },
        { n: 2, kind: 'edit', purpose: 'edit', decisions: [], attempts: ['a2', 'a3'], status: 'failed', candidate: null },
      ],
      attempts: [
        { id: 'a1', tool: 'cadquery', kind: 'create', executor: 'worker', operation: 1, status: 'ok', error: null, ms: 900 },
        { id: 'a2', tool: 'ocp', kind: 'edit', executor: 'worker', operation: 2, status: 'failed', error: { category: 'modeling_failed', message: 'boolean' }, ms: 300 },
        { id: 'a3', tool: 'build123d', kind: 'edit', executor: 'worker', operation: 2, status: 'failed', error: { category: 'modeling_failed', message: 'boolean' }, ms: 200 },
      ],
      candidates: [{ g: 'G1', operation: 1, attempt: 'a1', tool: 'cadquery', executor: 'worker', step_sha256: 's1', review: review(3, 1), accepted: true }],
      best: { g: 'G1', step_sha256: 's1', tool: 'cadquery', executor: 'worker', at_s: 42, blob_sha256: 'abcdef0123456789' },
      // the server's candidate layer (a best alone is never shown as downloadable)
      kept: { v: 1, formal_revisions: 0, downloadable: 1, formal_checks: {}, items: [{ g: 'G1', step_sha256: 's1', blob_sha256: 'abcdef0123456789',
        size: 10, available: 'available', tool: 'cadquery', executor: 'worker', attempt: null, check: null }] },
      tools_used: ['cadquery'],
      ledger: { limits: { candidates: 8, tool_jobs: 16, seconds: 1200, first_useful_s: 300 }, used: { candidates: 8, tool_jobs: 3, seconds: 410.4 } },
    });
    show(operation('failed', frozen(), engine));
    expect(screen.getByText('preferred Auto · allowed CadQuery 2.8, Build123d 0.12, OCP 7.9')).toBeTruthy();
    expect(screen.getByText('Budget used up')).toBeTruthy();
    const facts = within(screen.getByRole('list', { name: 'Outcome facts' })).getAllByRole('listitem').map((li) => li.textContent);
    expect(facts).toEqual(['U Useful · yes', 'D Useful within 300 s · yes', 'F Meets the generated requirements · no', 'C Conformant within 1200 s · no']);
    const fChip = screen.getByText(/Meets the generated requirements · no/).closest('.chip');
    expect(fChip?.classList.contains('ok')).toBe(false);
    const ops = within(screen.getByRole('list', { name: 'Modeling operations' })).getAllByRole('listitem');
    expect(ops[0].textContent).toContain('#1CreateCadQuery 2.8Accepted');
    expect(ops[0].textContent).toContain('Requirements: 3 passed · 1 failed · 0 unknown · Intended geometry: matches');
    expect(ops[1].textContent).toContain('#2EditBuild123d 0.12Failed');
    expect(ops[1].textContent).toContain('Attempts: OCP 7.9 (modeling failed) → Build123d 0.12 (modeling failed)');
    expect(screen.getByText('Tools used: CadQuery 2.8 · Budget: 8/8 candidates · 3/16 tool jobs · 410/1200 s')).toBeTruthy();
    await userEvent.setup().click(screen.getByRole('button', { name: /Download best useful model/ }));
    expect(api.downloadBestStep).toHaveBeenCalledWith('op1', 'abcdef0123456789');
    expect(api.getOperationEngine).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /Change tools/ })).toBeNull();
  });

  it('polls a running request and posts a tool change with the last seen seq, applied from the next operation', async () => {
    api.getOperationEngine.mockResolvedValue(record({
      stage: 'review_exact_artifact',
      operations: [{ n: 1, kind: 'create', purpose: 'create', decisions: [], attempts: [], status: 'running', candidate: null }],
      switch: { seq: 2, preferred_tool: 'build123d', allowed_tools: ['cadquery', 'build123d'], requested_at: TIME, status: 'applied' },
      policy: { preferred_tool: 'build123d', allowed_tools: ['cadquery', 'build123d'] },
      policy_changes: [{ at: TIME, from: { preferred_tool: 'auto', allowed_tools: [...ALL] }, to: { preferred_tool: 'build123d', allowed_tools: ['cadquery', 'build123d'] }, operation: null }],
    }));
    api.getCadTools.mockResolvedValue({ checked_at: TIME, api: { profile: {}, runtime: {}, problems: [] },
      tools: ALL.map((id) => ({ id, label: id, available: true, reason: null, versions: {}, capabilities: {} })) } satisfies CadToolCatalog);
    api.switchOperationTools.mockResolvedValue({ seq: 3 });
    show(operation('running', frozen()));
    expect(await screen.findByText('Stage: reviewing the candidate')).toBeTruthy();
    expect(screen.getByText(/Tools changed before the first operation: preferred Auto/)).toBeTruthy();
    // Nothing is shown as met while the loop runs.
    expect(screen.getAllByText(/· not yet$/)).toHaveLength(4);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Change tools/ }));
    const preferred = await screen.findByRole('combobox', { name: 'Preferred CAD tool' });
    await waitFor(() => expect(preferred).toHaveProperty('disabled', false));
    expect(screen.getByRole('option', { name: 'OCP 7.9 — not allowed' })).toHaveProperty('disabled', true);
    await user.click(screen.getByRole('checkbox', { name: 'Build123d 0.12' }));
    // The preferred tool is no longer allowed: it falls back to Auto; the last allowed tool cannot be unchecked.
    expect(preferred).toHaveProperty('value', 'auto');
    expect(screen.getByRole('checkbox', { name: 'CadQuery 2.8' })).toHaveProperty('disabled', true);
    await user.click(screen.getByRole('button', { name: 'Apply change' }));
    expect(api.switchOperationTools).toHaveBeenCalledWith('op1', { preferred_tool: 'auto', allowed_tools: ['cadquery'], expected_seq: 2 });
    expect(await screen.findByText('Tool change #3: preferred Auto · allowed CadQuery 2.8 · takes effect from the next operation')).toBeTruthy();
  });

  it('shows the worker races: members, agreement groups, the winner rule and the Turbo decision', () => {
    const attempt = (id: string, tool: CadTool, error: { category: string; message: string } | null = null) =>
      ({ id, tool, kind: 'create', executor: 'worker' as const, operation: 1, status: error ? error.category : 'ok', error, ms: 900 });
    const cand = (g: string, tool: CadTool) => ({ g, operation: 1, attempt: null, tool, executor: 'worker' as const, step_sha256: `s-${g}`,
      review: { readback: { status: 'passed' }, requirements: { status: 'passed', passed: ['R1', 'R2'], failed: [], unknown: [] } }, accepted: g === 'G3' });
    const engine = record({
      status: 'fully_conformant', stage: 'complete',
      facts: { useful: true, timely_delivery: true, fully_conformant: true, timely_conformance: true },
      operations: [{ n: 1, kind: 'create', purpose: 'create', decisions: [], attempts: ['a3'], status: 'accepted', candidate: 'G3' }],
      attempts: [attempt('a1', 'cadquery'), attempt('a2', 'build123d'), attempt('a3', 'ocp'),
        attempt('a4', 'simplecadapi', { category: 'crashed', message: 'abort' }), attempt('a5', 'ocp'), attempt('a6', 'cadquery')],
      candidates: [cand('G1', 'cadquery'), cand('G2', 'build123d'), cand('G3', 'ocp'), cand('G4', 'ocp'), cand('G5', 'cadquery')],
      races: [
        { n: 1, round: 1, members: ['cadquery', 'build123d', 'ocp', 'simplecadapi'], window_s: 180, waited_s: 3.2, attempts: ['a1', 'a2', 'a3', 'a4'],
          candidates: ['G1', 'G2', 'G3'], groups: [['G1', 'G2', 'G3']], winner: 'G3', rule: 'turbo_ai', single_source: false,
          decision: { id: 'RACE-1', adopted: 'G3', tool: 'ocp', basis: 'G3 is in the group of three', author: 'ai_turbo', alternatives: ['G1', 'G2'], fallback: null } },
        { n: 2, round: 2, members: ['ocp', 'cadquery'], window_s: 150, waited_s: 0, attempts: ['a5', 'a6'], candidates: ['G4', 'G5'],
          groups: [['G4'], ['G5']], winner: 'G4', rule: 'turbo_fallback', single_source: true,
          decision: { id: 'RACE-2', adopted: 'G4', tool: 'ocp', basis: 'standard rule', author: 'rule', alternatives: ['G5'],
            fallback: { code: 'invalid_choice', message: "'X' is not an eligible candidate" } } },
      ],
    });
    show(operation('succeeded', frozen(), engine));
    const [r1, r2] = within(screen.getByRole('list', { name: 'Worker races' })).getAllByRole('listitem').map((li) => li.textContent);
    expect(r1).toContain('Race #1 · round 1 · window 180 s · waited 3 s for a worker slotWinner: OCP 7.9');
    expect(r1).toContain('Members: CadQuery 2.8, Build123d 0.12, OCP 7.9, SimpleCADAPI 2.2 (tool crashed)');
    expect(r1).toContain('Agreement groups: CadQuery 2.8 = Build123d 0.12 = OCP 7.9');
    expect(r1).toContain('Turbo: chosen by an AI decision');
    expect(r1).toContain('AI decision (not confirmed by a person): G3 is in the group of three');
    expect(r2).toContain('Race #2 · round 2 · window 150 sWinner: OCP 7.9 · single source');
    expect(r2).toContain('Agreement groups: OCP 7.9 · CadQuery 2.8');
    expect(r2).toContain('Turbo: the AI answer was not usable, so the standard rule decided');
    expect(r2).toContain('AI answer not used: it named a candidate that is not eligible.');
    expect(screen.getByText(/single source/).closest('.chip')?.classList.contains('warn')).toBe(true);
    // A race candidate's review has no intended-geometry check.
    const op1 = within(screen.getByRole('list', { name: 'Modeling operations' })).getByRole('listitem').textContent;
    expect(op1).toContain('Requirements: 2 passed · 0 failed · 0 unknown');
    expect(op1).not.toContain('Intended geometry');
  });

  it('shows the heal steps and diagnoses: accepted or why not, hashes, helper states and top findings', () => {
    const finding = (id: string, kind: Finding['kind'], severity: number, op: string | null, entities: Finding['entities'], detail: string): Finding =>
      ({ id, source: 'occt', kind, severity, op, entities, measured: null, expected: null, detail });
    const engine = record({
      status: 'failed', stage: 'complete',
      operations: [{ n: 1, kind: 'create', purpose: 'create', decisions: [], attempts: ['h1'], status: 'accepted', candidate: 'G2' }],
      attempts: [
        { id: 'h1', tool: 'ocp', kind: 'heal', executor: 'worker', operation: 1, status: 'ok', error: null, ms: 400 },
        { id: 'h2', tool: 'ocp', kind: 'heal', executor: 'worker', operation: 2, status: 'failed', error: { category: 'modeling_failed', message: 'fillet_failed' }, ms: 900 },
      ],
      candidates: [{ g: 'G2', operation: 1, attempt: 'h1', tool: 'ocp', executor: 'heal', step_sha256: 'b'.repeat(64), review: null, accepted: true }],
      heals: [
        { n: 1, step: 'H1', tool: 'ocp', input_sha256: 'a'.repeat(64), output_sha256: 'b'.repeat(64), strategy: null, attempt: 'h1',
          review: { readback: { status: 'passed' }, requirements: { status: 'passed', passed: ['R1'], failed: [], unknown: [] } },
          accepted: true, round: 1, op: null, candidate: 'G2', report: { rejected_reason: null } },
        { n: 2, step: 'H2', tool: 'ocp', input_sha256: 'c'.repeat(64), output_sha256: null, strategy: null, attempt: 'h2', review: null,
          accepted: false, round: 2, op: 'F-03', candidate: null, report: { rejected_reason: ['no_strategy'] } },
      ],
      diagnoses: [{ n: 1, round: 2, candidate: null, input_sha256: 'c'.repeat(64), attempts: ['d1', 'i1'], report_sha256: 'e'.repeat(64),
        findings: [finding('D1', 'fillet_failure', 3, 'F-03', { edge: [4, 7] }, 'contour 1 failed'),
          finding('D2', 'small_entity', 6, null, { face: [12] }, 'face narrower than 0.01 mm')],
        helpers: { simplecadapi: 'unavailable' }, used_by: 'h2' }],
    });
    show(operation('failed', frozen(), engine));
    expect(within(screen.getByRole('list', { name: 'Modeling operations' })).getByRole('listitem').textContent).toContain('OCP 7.9 (processed)');
    const [h1, h2] = within(screen.getByRole('list', { name: 'Processing steps' })).getAllByRole('listitem').map((li) => li.textContent);
    expect(h1).toContain('H1Routine processingOCP 7.9Accepted'); // RC08-A03: only H2 is a repair
    expect(h1).toContain('round 1 · input aaaaaaaa → output bbbbbbbb');
    expect(h1).toContain('Requirements: 1 passed · 0 failed · 0 unknown');
    expect(h2).toContain('H2Feature repairOCP 7.9Rejected');
    expect(h2).toContain('round 2 · op F-03 · strategy: none succeeded · input cccccccc → output none');
    expect(h2).toContain('Reason: no repair strategy succeeded');
    const diagnosis = within(screen.getByRole('list', { name: 'Diagnoses' })).getByRole('listitem').textContent;
    expect(diagnosis).toContain("Diagnosis #1 · round 2of the failing operation's inputgiven to feature repair");
    expect(diagnosis).toContain('Helpers: SimpleCADAPI 2.2 unavailable');
    expect(diagnosis).toContain('fillet failure op F-03 · edge 4, 7 · contour 1 failed');
    expect(diagnosis).toContain('small entity face 12 · face narrower than 0.01 mm');
    expect(screen.getByText('fillet failure').closest('.chip')?.classList.contains('err')).toBe(true);
    expect(screen.queryByRole('list', { name: 'Worker races' })).toBeNull();
  });

  it('says "meets the generated requirements" with the scope of the saved result\'s check, never a bare conformant (RC08-A02)', () => {
    const engine = record({ status: 'fully_conformant', stage: 'complete',
      facts: { useful: true, timely_delivery: true, fully_conformant: true, timely_conformance: true } });
    const checked = (result: ResultCheck, scope: 'full' | 'limited', reasons: CheckScopeReason[] = []): ResultState => ({
      v: 1, subject: { type: 'model_revision', id: 'r1', label: 'R1' }, policy: 'standard', status: 'checked', skipped: [], failures: [],
      stages: [{ stage: 'checked', state: 'done', result, scope: { scope, reasons, mode: null } }], summary: { lines: [], facts: null } });
    const limited = { ...operation('succeeded', frozen(), engine), result_state: checked('passed_limited', 'limited', [{ code: 'modify_mode', detail: '' }]) };
    const view = show(limited);
    expect(screen.getByText(/^Meets the generated requirements \(limited check\)$/)).toBeTruthy();
    const fFact = () => within(screen.getByRole('list', { name: 'Outcome facts' })).getAllByRole('listitem')[2];
    expect(fFact().textContent).toBe('F Meets the generated requirements (limited check) · yes');
    expect(fFact().querySelector('.chip')?.classList.contains('ok')).toBe(false);
    expect(screen.getByText(/Modify check:/)).toBeTruthy(); // what the limited pass did not cover
    expect(screen.getByText(/original intent is in the intent coverage table and human acceptance is recorded separately/)).toBeTruthy();
    expect(view.container.textContent).not.toMatch(/Fully conformant/);
    view.unmount();
    show({ ...operation('succeeded', frozen(), engine), result_state: checked('passed', 'full') });
    expect(fFact().textContent).toBe('F Meets the generated requirements (full check) · yes');
    expect(fFact().querySelector('.chip')?.classList.contains('ok')).toBe(true);
  });

  it('AC01 / AC39: lists every kept candidate from the operation state: a download only for one stored now, the attempt that made it', async () => {
    const engine = record({ status: 'budget_exhausted', stage: 'complete',
      best: { g: 'G3', step_sha256: 's3', tool: 'ocp', executor: 'worker', at_s: 90, blob_sha256: 'c3' } });
    const kept = (g: string, sha: string, available: KeptCandidate['available'], n: number): KeptCandidate =>
      ({ g, step_sha256: sha, blob_sha256: sha, size: 10, available, tool: 'ocp', executor: 'worker', attempt: { root: 'r', n }, check: null });
    const state: ResultState = { v: 1, subject: { type: 'part', id: 'p1', label: 'P-1' }, policy: 'turbo', status: 'failed', skipped: [],
      failures: [], stages: [], summary: { lines: [], facts: null },
      candidates: { v: 1, items: [kept('G1', 'c1', 'gone', 1), kept('G3', 'c3', 'available', 2)], formal_revisions: 0, downloadable: 1, formal_checks: {} } };
    show({ ...operation('failed', frozen(), engine), result_state: state });
    const rows = document.querySelectorAll('.ct-best');
    expect([...rows].map((r) => [r.getAttribute('data-candidate'), r.getAttribute('data-available')])).toEqual([['G1', 'gone'], ['G3', 'available']]);
    expect(rows[0].textContent).toContain('This kept model is no longer stored.');
    expect(rows[0].textContent).toContain('(attempt 1)');
    expect(screen.getAllByRole('button', { name: /Download best useful model/ })).toHaveLength(1);
    await userEvent.setup().click(screen.getByRole('button', { name: /Download best useful model/ }));
    expect(api.downloadBestStep).toHaveBeenCalledWith('op1', 'c3');
  });

  it('offers no download once fully conformant', () => {
    const engine = record({ status: 'fully_conformant', stage: 'complete',
      facts: { useful: true, timely_delivery: true, fully_conformant: true, timely_conformance: true },
      best: { g: 'G1', step_sha256: 's1', tool: 'ocp', executor: 'worker', at_s: 5, blob_sha256: 'abc' } });
    show(operation('succeeded', frozen({ preferred_tool: 'ocp' }), engine));
    expect(screen.getAllByText(/· yes$/)).toHaveLength(4);
    expect(screen.queryByRole('button', { name: /Download best useful model/ })).toBeNull();
  });
});

describe('a late refined preview (RC07-A06)', () => {
  const sha = 'a'.repeat(64);
  const withPreview = (status: 'coarse' | 'ready') => record({ status: 'fully_conformant', stage: 'complete',
    candidates: [{ g: 'G0', operation: 1, attempt: 'a1', tool: 'ocp', executor: 'worker', step_sha256: 's0', review: null, accepted: true,
      preview: { sha256: sha, status, bytes: 10, faces: 6, edges: 12 } } as ModelingRecord['candidates'][number]] });
  const previewOf = (r: ModelingRecord | null) => (r?.candidates[0] as { preview?: { status: string } } | undefined)?.preview?.status;

  it('reads a finished record again every 2 s while it names a coarse preview, until 60 s after the request ended', async () => {
    vi.useFakeTimers();
    try {
      api.getOperationEngine.mockResolvedValue(withPreview('coarse'));
      const op = { ...operation('succeeded', frozen(), withPreview('coarse')), finished_at: new Date().toISOString() };
      const { result } = renderHook(() => useOperationEngine(op));
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(api.getOperationEngine).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
      expect(api.getOperationEngine).toHaveBeenCalledTimes(3);
      api.getOperationEngine.mockResolvedValue(withPreview('ready')); // the server wrote the final level into the record
      await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
      expect(previewOf(result.current.record)).toBe('ready');
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
      expect(api.getOperationEngine).toHaveBeenCalledTimes(4); // nothing changes any more: no further reads

      api.getOperationEngine.mockClear();
      api.getOperationEngine.mockResolvedValue(withPreview('coarse')); // a level that never lands
      // mounted 16 s after the end: the window is the end's
      const later = renderHook((o: AiOperation) => useOperationEngine(o), { initialProps: { ...op, id: 'op2' } });
      await act(async () => { await vi.advanceTimersByTimeAsync(LATE_PREVIEW_MS); });
      expect(api.getOperationEngine.mock.calls.length).toBeLessThanOrEqual((LATE_PREVIEW_MS - 16_000) / 2000 + 2);
      const calls = api.getOperationEngine.mock.calls.length;
      await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
      expect(api.getOperationEngine).toHaveBeenCalledTimes(calls);
      expect(previewOf(later.result.current.record)).toBe('coarse');
      later.rerender({ ...op, id: 'op2', result: { kind: 'model', items: [], engine: withPreview('ready') } }); // the card's op refreshed later
      expect(previewOf(later.result.current.record)).toBe('ready');
    } finally {
      vi.useRealTimers();
    }
  });

  it('never reads a finished record whose previews are final, or one whose request ended over 60 s ago', async () => {
    const ended = new Date(Date.now() - 120_000).toISOString();
    for (const op of [operation('succeeded', frozen(), withPreview('ready')), { ...operation('succeeded', frozen(), withPreview('coarse')), finished_at: ended }]) {
      const { result, unmount } = renderHook(() => useOperationEngine(op));
      await act(async () => {});
      expect(api.getOperationEngine).not.toHaveBeenCalled();
      expect(previewOf(result.current.record)).toBe(previewOf(op.result!.engine!));
      unmount();
    }
  });
});

