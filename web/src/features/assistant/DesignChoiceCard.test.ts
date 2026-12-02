// @vitest-environment jsdom
import { act, cleanup, fireEvent, render as mount, screen } from '@testing-library/react';
import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiOperation, DesignChoiceQuestion, DesignPlanSummary as DesignPlan } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { DesignChoiceCard, designPathRecovery } from './DesignChoiceCard';
import { DICTS, translate } from '../../i18n/core';
import { DesignPlanSummary } from './DesignPlanSummary';
import { adoptedDesignScope, createDesignChoiceDrafts, designChoiceScope, emptyDesignDraft, prepareDesignChoice } from './designChoices';
import { adoptedDesignPlan, designChoiceQuestion } from './designChoiceFixtures.test-support';

const session = { designDrafts: createDesignChoiceDrafts(null, 'user'), store: { answerDesign: vi.fn(), refresh: vi.fn(), send: vi.fn() } };
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session }));

const question: DesignChoiceQuestion = { ...designChoiceQuestion, questions: designChoiceQuestion.questions.slice(0, 1) };
const operation = (patch: Partial<AiOperation> = {}): AiOperation => ({ id: 'op', conversation_id: 'conversation', status: 'waiting_input', result: null, ...patch }) as AiOperation;
const render = (q = question, disabled = false, op = operation()) => renderToStaticMarkup(h(I18nProvider, null, h(DesignChoiceCard, { op, question: q, disabled })));

beforeEach(() => { session.designDrafts = createDesignChoiceDrafts(null, 'user'); vi.clearAllMocks(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('design choice presentation and authority', () => {
  it('renders server-defined questions, recommendations and free text without preselecting a user answer', () => {
    const html = render();
    expect(html).toContain('Mounting width (mm)');
    expect(html).toContain('Medium width');
    expect(html).toContain('Recommended');
    expect(html).not.toContain('checked=""');
    expect(html).toContain('Additional preferences (optional)');
    expect(html).toMatch(/maxlength="4000"/i);
    expect(html).toContain('Use recommendations');
    expect(html).toContain('Choose the parameters for me');
    expect(session.store.answerDesign).not.toHaveBeenCalled();
  });

  it('renders only server-allowed actions and makes closed or archived questions read-only', () => {
    const restricted = render({ ...question, allowed_actions: ['delegate_remaining'] });
    expect(restricted).toContain('Choose the parameters for me');
    expect(restricted).not.toContain('Use recommendations');
    expect(restricted).not.toContain('Submit my choices');
    for (const html of [render({ ...question, can_answer: false }), render(question, true), render(question, false, operation({ status: 'cancelled' }))]) {
      expect(html).toContain('These choices are read-only');
      expect(html).toContain('<fieldset class="as-design-field" disabled=""');
      expect(html).not.toContain('as-design-actions');
      expect(html).toContain('Medium width');
    }
  });

  it('retains submitted edits during an unknown outcome and exposes only an exact retry', () => {
    const scope = designChoiceScope('conversation', 'op', question);
    const draft = { ...emptyDesignDraft(), values: { width: { kind: 'value' as const, text: '42' } }, freeText: 'Make the remaining choices' };
    session.designDrafts.write(scope, { ...draft, attemptedBody: prepareDesignChoice(question, draft, 'delegate_remaining', () => 'request') });
    const html = render();
    expect(html).toContain('value="42"');
    expect(html).toContain('Make the remaining choices');
    expect(html).toContain('Retry submitted choices');
    expect(html).not.toContain('Use recommendations');
    expect(html).toContain('<fieldset class="as-design-field" disabled=""');
    const nextQuestion = { ...question, question_set_id: 'set2', design_ref: { ...question.design_ref, version_id: 'v2', version: 2 } };
    expect(render(nextQuestion)).not.toContain('value="42"');
  });
});

describe('saved design history', () => {
  it('retains actual origins and prior options without claiming CAD acceptance', () => {
    const plan: DesignPlan = {
      ref: question.design_ref, title: 'Fixture design', summary: 'A reusable fixture with two supports.', status: 'adopted',
      structure: { root: 'fixture', definitions: 3, part_definitions: 2, assembly_definitions: 1, instances: 3 },
      decisions: [{ id: 'width', key: 'width', label: 'Mounting width', value: 80, unit: 'mm', reason: 'Fits the envelope', origin: 'ai_design' },
        { id: 'material', key: 'material', label: 'Material', value: 'Steel', unit: null, reason: 'User requirement', origin: 'user_input' }],
      questions: question.questions, last_response: null,
    };
    const html = renderToStaticMarkup(h(I18nProvider, null, h(DesignPlanSummary, { plan })));
    expect(html).toContain('AI design');
    expect(html).toContain('Your input');
    expect(html).toContain('80 mm');
    expect(html).toContain('Planned structure: 1 assembly definitions, 2 part definitions, 3 instance records.');
    expect(html).toContain('Saved design questions (1)');
    expect(html).toContain('Medium width');
    expect(html).not.toMatch(/accepted|passed|confirmed|<button|<input/);
  });
});

describe('the adopted-mode form (11-27-ux-first-minutes D, AC17)', () => {
  // A Standard design adopted without a wait, by a request that ended (adoptedDesignPlan: width 120, coat false, S235).
  const root = operation({ status: 'succeeded', execution_policy: 'standard', request: { text: 'Design a fixture with two supports',
    operation: 'ask', target: null, references: [], requested_execution_policy: 'standard' } as unknown as AiOperation['request'] });
  const adopted = ({ running = false, archived = false, op = root }: { running?: boolean; archived?: boolean; op?: AiOperation } = {}) =>
    h(I18nProvider, null, h(DesignChoiceCard, { mode: 'adopted', op, plan: adoptedDesignPlan, running, archived }));
  const html = (props: Parameters<typeof adopted>[0] = {}) => renderToStaticMarkup(adopted(props));
  const edit = (values: Record<string, { kind: 'value'; text: string } | { kind: 'option'; option_id: string }>) =>
    session.designDrafts.write(adoptedDesignScope('conversation', adoptedDesignPlan.ref.version_id), { ...emptyDesignDraft(), values });
  const applyDisabled = (markup: string, label = 'Apply changes') =>
    new RegExp(`<button type="button" class="btn sm primary" disabled="">(?:(?!</button>).)*${label}</button>`).test(markup);
  const lang = (code: 'en' | 'zh') => vi.stubGlobal('localStorage', {
    getItem: (key: string) => (key === 'partroute.lang' ? code : null), setItem: () => {}, removeItem: () => {} });

  it('prefills each question with the value the design used, styled as a value, and keeps a waiting draft out', () => {
    session.designDrafts.write(designChoiceScope('conversation', 'op', designChoiceQuestion), { ...emptyDesignDraft(), values: { width: { kind: 'value', text: '42' } } });
    const markup = html();
    expect(markup).toContain('data-design-mode="adopted"');
    expect(markup).toContain('Values this design used');
    expect(markup).toMatch(/<input class="input as-design-prefill"[^>]*value="120"/);
    expect(markup).not.toContain('value="42"');
    expect(markup).toContain('class="as-design-option selected as-design-prefill"');  // S235: its option
    expect(markup).toMatch(/<select class="input as-design-prefill"[^>]*>(?:(?!<\/select>).)*<option value="false" selected="">/);
    expect(markup).not.toContain('Clear');
    expect(markup).toContain('>Keep</button>');
    expect(applyDisabled(markup)).toBe(true);  // nothing differs yet
    expect(markup).not.toContain('Use recommendations');
  });

  it('enables Apply only once a value differs and no request runs, and shows the change-only text it sends', () => {
    edit({ width: { kind: 'value', text: '150' } });
    const changed = html();
    expect(applyDisabled(changed)).toBe(false);
    expect(changed).toContain('Will send: Change Mounting width to 150 mm');
    expect(changed).toMatch(/<input class="input"[^>]*value="150"/);  // the person's value, no longer the prefill
    const running = html({ running: true });
    expect(applyDisabled(running)).toBe(true);
    expect(running).toContain('You can apply once no request of this conversation is running.');
    const archived = html({ archived: true });
    expect(archived).not.toContain('Apply changes');
    expect(archived).toContain('these values are read-only');
  });

  it('speaks Chinese to a Chinese reader and writes the change in the request\'s own language', () => {
    lang('zh');
    edit({ width: { kind: 'value', text: '150' } });
    const zh = html({ op: { ...root, request: { ...root.request, text: '设计一个带两个支撑的夹具' } } });
    expect(zh).toContain('本设计采用的取值');
    expect(zh).toContain('>保持</button>');
    expect(applyDisabled(zh, '按此修改')).toBe(false);
    expect(zh).toContain('将发送：将Mounting width改为150 mm');
    expect(html({ running: true })).toContain('本会话没有正在运行的请求时才能修改。');
  });

  it('sends the NEW request with typed answers; an unknown outcome retries it, a refusal makes the next one new', async () => {
    edit({ width: { kind: 'value', text: '150' }, material: { kind: 'option', option_id: 'aluminium' } });
    session.store.send.mockRejectedValueOnce(new ApiError(0, 'network_error', 'offline'))
      .mockRejectedValueOnce(new ApiError(409, 'agent_busy', 'busy')).mockResolvedValueOnce({});
    mount(adopted());
    for (let i = 0; i < 3; i++) await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Apply changes' })); });
    const bodies = session.store.send.mock.calls.map(([id, body]) => { expect(id).toBe('conversation'); return body; });
    expect(bodies[0]).toEqual({
      client_request_id: expect.any(String), text: 'Change Mounting width to 150 mm; Change Support material to 6061-T6',
      operation: 'auto', target_key: null, reference_keys: [], auto_references: false, execution_policy: 'standard',
      design_answers: { design_ref: adoptedDesignPlan.ref, question_set_id: adoptedDesignPlan.question_set_id, answers: [
        { question_id: 'width', kind: 'value', value: 150 }, { question_id: 'material', kind: 'option', option_id: 'aluminium' }] },
    });
    expect(bodies[1]).toEqual(bodies[0]);
    expect(bodies[2]).toEqual({ ...bodies[0], client_request_id: expect.not.stringMatching(bodies[0].client_request_id) });
    expect(screen.getByText(/Sent as a new request: Change Mounting width to 150 mm/)).toBeTruthy();
    expect((screen.getByDisplayValue('120') as HTMLInputElement).className).toContain('as-design-prefill');  // the draft is gone
  });

  it('"Keep" sends nothing, drops the edits and folds the form', async () => {
    edit({ width: { kind: 'value', text: '150' } });
    mount(adopted());
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Keep' })); });
    expect(session.store.send).not.toHaveBeenCalled();
    expect(screen.getByText('Kept as designed.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Apply changes' })).toBeNull();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Change values' })); });
    expect((screen.getByDisplayValue('120') as HTMLInputElement).className).toContain('as-design-prefill');
  });
});

describe('the recovery of a selected revision that concept planning does not handle (CAP-05 A05-10)', () => {
  const zh = (key: Parameters<typeof translate>[1], vars?: Parameters<typeof translate>[2]) => translate(DICTS.zh, key, vars);
  const target = { key: 't1', kind: 'part_revision', title: 'Hull', version_label: 'R1' };
  const turn = (steps: { tool: string; status: string; error?: { code: string; message: string } }[], patch: Partial<AiOperation> = {}) => ({
    kind: 'ask', status: 'succeeded', request: { runtime: 'orchestrator', text: '船头再尖一点，别的先不动。', target, references: [] },
    result: { kind: 'orchestrator', steps }, ...patch }) as unknown as AiOperation;
  const refused = { tool: 'plan_design', status: 'failed', error: { code: 'design_path_unsupported', message: 'call modify_model' } };

  it('offers to change the selected revision directly with the same words, keeping everything else', () => {
    expect(designPathRecovery(zh, turn([refused]))).toBe('直接修改现有 Hull R1，其余保持不变：船头再尖一点，别的先不动。');
    expect(translate(DICTS.zh, 'as.err.design_path_unsupported')).not.toContain('权限');
  });

  it('offers nothing while the turn runs, once it changed the revision itself, without a selected revision or for a permission refusal', () => {
    expect(designPathRecovery(zh, turn([refused], { status: 'running' }))).toBeNull();
    expect(designPathRecovery(zh, turn([refused, { tool: 'modify_model', status: 'ok' }]))).toBeNull();
    expect(designPathRecovery(zh, turn([refused], { request: { runtime: 'orchestrator', text: 'x', target: null, references: [] } as never }))).toBeNull();
    expect(designPathRecovery(zh, turn([{ tool: 'plan_design', status: 'failed', error: { code: 'forbidden', message: 'no' } }]))).toBeNull();
  });
});
