// @vitest-environment jsdom
// 11-27-ux-first-minutes F3 (design §8, AC27): the next steps under a succeeded request's final reply.
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiMessage, AiOperation, DesignPlanSummary } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { adoptedDesignPlan } from './designChoiceFixtures.test-support';
import type { ConversationEntry, GenerationJourney } from './journey';
import { NextStepChips } from './NextStepChips';
import {
  assemblyWithoutDrawings, DRAWINGS_REQUEST, drawingsBody, drawingsExcluded, MAX_NEXT_STEPS, nextStepJourney, nextSteps,
  requestSucceeded, uncheckedRows,
} from './nextSteps';

const session = { store: { send: vi.fn() } };
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session }));

const AT = '2026-11-29T10:00:00Z';
const plan: DesignPlanSummary = {
  ...adoptedDesignPlan, questions: [], confirmed: [],
  parameters: [
    { index: 1, key: 'bt', label: 'Plate thickness', value: 10, unit: 'mm', min: 5, max: 30, drives: 4, moves_parts: true, check: 'not_checked' },
    { index: 3, key: 'cap_len', label: 'Cap length', value: 20, unit: 'mm', min: 10, max: 40, drives: 3, moves_parts: false, check: 'requirement' },
  ],
  parameters_hidden: { count: 0, idle: [] },
};
type Coverage = { status: string }[];

function rootOf({ text = 'Design a three-part bracket assembly', drawings, coverage = [], design = plan, status = 'succeeded' }: {
  text?: string; drawings?: 'included' | 'excluded' | 'default'; coverage?: Coverage; design?: DesignPlanSummary | null;
  status?: AiOperation['status'];
} = {}): AiOperation {
  return {
    id: 'root', kind: 'ask', conversation_id: 'conversation', status, created_at: AT,
    request: { text, operation: 'ask', target: null, references: [{ key: 'file:1', object_id: 'f1' }], model_config_id: 'config-1',
      requested_execution_policy: 'turbo', runtime: 'orchestrator', root_op_id: 'root', trigger: { type: 'request' },
      scope: { deliverables: drawings ? { drawings: { state: drawings, source: 'user_text', quote: '' } } : {} } },
    result: { kind: 'orchestrator', steps: [], intent_coverage: coverage.map((row, i) => ({ kind: 'constraint', quote: `q${i}`, to: 'structure',
      basis: 'no_check', reason: '', evidence: [], ...row })), ...(design ? { design_plan: design } : {}) },
  } as unknown as AiOperation;
}

/** An assembly_create build of the request: its chain saved an assembly revision, and a drawing package when `drawn`. */
function buildOf({ drawn = false, status = 'succeeded', id = 'build' }: { drawn?: boolean; status?: AiOperation['status']; id?: string } = {}): AiOperation {
  const step = (node_id: string, value: Record<string, unknown> | null) => ({ node_id, node_type: node_id, status: 'succeeded', value, error: null });
  return {
    id, kind: 'assembly_create', conversation_id: 'conversation', status, created_at: AT,
    request: { text: 'build', parent_op_id: 'root', root_op_id: 'root' },
    result: { kind: 'assembly', items: [], chain: { assumptions: [], questions: [], execution_policy: 'turbo', run_status: 'succeeded', steps: [
      step('spec', { type: 'engineering_spec', spec_version_id: 'spec-1' }),
      step('assembly', { type: 'assembly', assembly_revision_id: 'rev-1', parts: [] }),
      ...(drawn ? [step('drawings', { type: 'drawing_package', package_id: 'pkg-1', completeness: 'complete' })] : []),
      step('delivery', { type: 'delivery', delivery_id: 'delivery-1' }),
    ] } },
  } as unknown as AiOperation;
}

const answer = { id: 'answer', role: 'assistant', kind: 'answer', seq: 3, text: 'Saved.', payload: {}, operation_id: 'root',
  target: null, references: [], created_at: AT } as unknown as AiMessage;
const request = { id: 'request', role: 'user', kind: 'request', seq: 1, text: 'Design', payload: {}, operation_id: 'root',
  target: null, references: [], created_at: AT } as unknown as AiMessage;

function journeyOf(root: AiOperation, operations: AiOperation[] = [root, buildOf()], status: GenerationJourney['status'] = 'generated'): GenerationJourney {
  return { id: root.id, request, root, operations, messages: [answer], status, focusOperationId: null, hasSavedResult: true, latestAnswer: answer };
}

const kinds = (journey: GenerationJourney, design: DesignPlanSummary | null = plan) => nextSteps(journey, design).map((s) => s.kind);

describe('nextSteps: each source from the request\'s own records (AC27)', () => {
  it('offers the assembly drawings when the saved assembly has no drawing package and the scope does not exclude drawings', () => {
    for (const drawings of [undefined, 'default', 'included'] as const) {
      expect(kinds(journeyOf(rootOf({ drawings })), null)).toEqual(['drawings']);
    }
    expect(kinds(journeyOf(rootOf(), [rootOf(), buildOf({ drawn: true })]), null)).toEqual([]);
    expect(assemblyWithoutDrawings([buildOf()])).toBe(true);
    expect(assemblyWithoutDrawings([buildOf({ drawn: true })])).toBe(false);
    expect(assemblyWithoutDrawings([rootOf()])).toBe(false); // nothing saved: no assembly to draw
    // the newest succeeded build decides; a failed later build is not a saved result
    expect(assemblyWithoutDrawings([buildOf({ drawn: true }), buildOf({ id: 'later', status: 'failed' })])).toBe(false);
  });

  it('offers no drawing chip when the request\'s scope excluded drawings (as P4)', () => {
    const root = rootOf({ drawings: 'excluded' });
    expect(drawingsExcluded(root)).toBe(true);
    expect(kinds(journeyOf(root), null)).toEqual([]);
    expect(drawingsExcluded(rootOf())).toBe(false);
    expect(drawingsExcluded({ request: { text: 'x' } } as unknown as AiOperation)).toBe(false); // no scope excludes nothing
  });

  it('points to the not-checked coverage rows with their count, never the other statuses', () => {
    const root = rootOf({ coverage: [{ status: 'not_checked' }, { status: 'satisfied' }, { status: 'not_checked' }, { status: 'waived' },
      { status: 'not_satisfied' }] });
    expect(uncheckedRows(root)).toBe(2);
    expect(nextSteps(journeyOf(root, [root, buildOf({ drawn: true })]), null)).toEqual([{ kind: 'unchecked', count: 2 }]);
    expect(uncheckedRows(rootOf({ coverage: [{ status: 'satisfied' }] }))).toBe(0);
    expect(uncheckedRows({ result: null } as unknown as AiOperation)).toBe(0);
  });

  it('points to the parameter panel when the design shown after the answer has parameters', () => {
    const journey = journeyOf(rootOf(), [rootOf(), buildOf({ drawn: true })]);
    expect(nextSteps(journey, plan)).toEqual([{ kind: 'parameters', count: 2 }]);
    expect(nextSteps(journey, { ...plan, parameters: [] })).toEqual([]);
    expect(nextSteps(journey, { ...plan, parameters: undefined })).toEqual([]);
    expect(nextSteps(journey, null)).toEqual([]);
  });

  it('gives nothing when none applies or the request did not succeed', () => {
    expect(nextSteps(journeyOf(rootOf({ design: null }), [rootOf(), buildOf({ drawn: true })]), null)).toEqual([]);
    const all = rootOf({ coverage: [{ status: 'not_checked' }] });
    for (const status of ['partial', 'failed', 'cancelled', 'running', 'waiting', 'plan_ready'] as const) {
      expect(nextSteps(journeyOf(all, [all, buildOf()], status), plan)).toEqual([]);
    }
    expect(requestSucceeded(journeyOf(rootOf({ status: 'failed' })))).toBe(false);
    expect(requestSucceeded({ status: 'complete', root: rootOf() })).toBe(true);
  });

  it('lists at most three, in the order drawings, not-checked rows, parameters', () => {
    const root = rootOf({ coverage: [{ status: 'not_checked' }] });
    const steps = nextSteps(journeyOf(root), plan);
    expect(MAX_NEXT_STEPS).toBe(3);
    expect(steps.map((s) => s.kind)).toEqual(['drawings', 'unchecked', 'parameters']);
    expect(steps.length).toBeLessThanOrEqual(MAX_NEXT_STEPS);
  });

  it('carries next steps only on the conversation\'s newest request', () => {
    const older = journeyOf(rootOf());
    const newer = { ...journeyOf(rootOf()), id: 'newer' };
    const message = { kind: 'message', message: answer } as ConversationEntry;
    expect(nextStepJourney([{ kind: 'journey', journey: older }, { kind: 'journey', journey: newer }, message])?.id).toBe('newer');
    expect(nextStepJourney([message])).toBeNull();
    expect(nextStepJourney([])).toBeNull();
  });
});

describe('the drawing request: a fixed text, never a grant (P0 AC16)', () => {
  it('sends the fixed text in the request\'s language, no target or references, drawings included as a choice', () => {
    const zh = drawingsBody(rootOf({ text: '设计一个三零件支架装配，其余由你决定' }), 'r-1');
    expect(zh).toEqual({ client_request_id: 'r-1', text: DRAWINGS_REQUEST.zh, operation: 'auto', target_key: null, reference_keys: [],
      auto_references: false, model_config_id: 'config-1', execution_policy: 'turbo', scope_choices: { deliverables: { drawings: 'included' } } });
    expect(drawingsBody(rootOf(), 'r-2').text).toBe(DRAWINGS_REQUEST.en);
    // the person's own words (a grant among them) never travel with the chip; neither do answers or a recovery
    expect(zh.text).not.toContain('由你');
    expect(Object.keys(zh)).not.toContain('design_answers');
    expect(Object.keys(zh)).not.toContain('recovery');
    for (const text of Object.values(DRAWINGS_REQUEST)) {
      expect(text).not.toMatch(/自行|由你|授权|决定|补全|authori[sz]e|you decide|your choice|assume/i);
    }
  });
});

// --- the chips (jsdom) ---

const lang = (code: 'en' | 'zh') => vi.stubGlobal('localStorage', {
  getItem: (key: string) => (key === 'partroute.lang' ? code : null), setItem: () => {}, removeItem: () => {} });

function detailOf(operations: AiOperation[], archived = false): AiConversationDetail {
  return { conversation: { id: 'conversation', archived }, messages: [request, answer], operations } as unknown as AiConversationDetail;
}

/** The chips inside a journey article that also holds its coverage table and parameter panel (as JourneyCard renders). */
function mount(journey: GenerationJourney, detail = detailOf(journey.operations)) {
  return render(h(I18nProvider, null, h('article', { 'data-journey-id': journey.id },
    h(NextStepChips, { journey, detail }),
    h('section', { 'data-intent-coverage': '' }, h('div', { className: 'table-wrap', tabIndex: 0, 'data-testid': 'coverage' })),
    h('section', { 'data-parameter-panel': 'v1' }, h('input', { 'aria-label': 'Plate thickness' })))));
}
const chip = (kind: string) => document.querySelector(`[data-next-step="${kind}"]`) as HTMLButtonElement;

beforeEach(() => { vi.clearAllMocks(); lang('en'); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('NextStepChips', () => {
  const full = () => {
    const root = rootOf({ coverage: [{ status: 'not_checked' }, { status: 'not_checked' }] });
    return journeyOf(root, [root, buildOf()]);
  };

  it('shows up to three chips under a label, in order, in en and zh', () => {
    mount(full());
    expect(screen.getByRole('group', { name: 'Next steps' })).toBeTruthy();
    expect([...document.querySelectorAll('[data-next-step]')].map((b) => b.textContent)).toEqual([
      'Make the assembly drawings', 'Review the items not checked (2)', 'Adjust parameters (2)']);
    cleanup();
    lang('zh');
    mount(full());
    expect([...document.querySelectorAll('[data-next-step]')].map((b) => b.textContent)).toEqual(['出装配图纸', '核对未检查项（2）', '调整参数（2）']);
  });

  it('renders nothing when no step applies or the conversation is archived', () => {
    const root = rootOf({ design: null });
    const { container } = mount(journeyOf(root, [root, buildOf({ drawn: true })]));
    expect(container.querySelector('.fm-next')).toBeNull();
    cleanup();
    const journey = full();
    const archived = mount(journey, detailOf(journey.operations, true));
    expect(archived.container.querySelector('.fm-next')).toBeNull();
  });

  it('the drawings chip sends its fixed request once, then says it was sent', async () => {
    session.store.send.mockResolvedValue({});
    const root = rootOf({ text: '设计一个三零件支架装配' });
    mount(journeyOf(root, [root, buildOf()]));
    expect(chip('drawings').title).toBe('Sends “出装配图纸。” as a new request');
    await act(async () => { fireEvent.click(chip('drawings')); });
    expect(session.store.send).toHaveBeenCalledTimes(1);
    const [conversation, body] = session.store.send.mock.calls[0];
    expect(conversation).toBe('conversation');
    expect(body).toMatchObject({ text: '出装配图纸。', target_key: null, reference_keys: [], auto_references: false,
      scope_choices: { deliverables: { drawings: 'included' } } });
    expect(screen.getByRole('status').textContent).toBe('Sent as a new request: 出装配图纸。');
    expect(chip('drawings').disabled).toBe(true);
  });

  it('replays the same request after an unknown outcome and makes a new one after a refusal', async () => {
    session.store.send.mockRejectedValueOnce(new ApiError(0, 'network_error', 'offline'))
      .mockRejectedValueOnce(new ApiError(409, 'conversation_busy', 'busy')).mockResolvedValue({});
    mount(full());
    await act(async () => { fireEvent.click(chip('drawings')); });
    await act(async () => { fireEvent.click(chip('drawings')); });
    await act(async () => { fireEvent.click(chip('drawings')); });
    const ids = session.store.send.mock.calls.map(([, body]) => body.client_request_id);
    expect(ids[0]).toBe(ids[1]);
    expect(ids[2]).not.toBe(ids[1]);
  });

  it('waits while a request of the conversation runs: the drawings chip is disabled and says why', () => {
    const journey = full();
    const running = { ...buildOf({ id: 'other' }), status: 'running' } as AiOperation;
    mount(journey, detailOf([...journey.operations, running]));
    expect(chip('drawings').disabled).toBe(true);
    expect(screen.getByRole('status').textContent).toBe('You can send it once no request of this conversation is running.');
    fireEvent.click(chip('drawings'));
    expect(session.store.send).not.toHaveBeenCalled();
    expect(chip('unchecked').disabled).toBe(false);
  });

  it('the other two send nothing: they focus the coverage table and the first parameter input of the same request', () => {
    mount(full());
    fireEvent.click(chip('unchecked'));
    expect(document.activeElement).toBe(screen.getByTestId('coverage'));
    fireEvent.click(chip('parameters'));
    expect(document.activeElement).toBe(screen.getByLabelText('Plate thickness'));
    expect(session.store.send).not.toHaveBeenCalled();
  });
});
