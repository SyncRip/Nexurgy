// @vitest-environment jsdom
// 11-27-ux-first-minutes E (design §7.2, §7.3; AC21, AC22): the parameter panel.
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiOperation, DesignPlanSummary } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { adoptedDesignPlan } from './designChoiceFixtures.test-support';
import { createDesignChoiceDrafts, emptyDesignDraft, parameterDraftScope, parameterOutcome } from './designChoices';
import { PHONE_QUERY, ParameterPanel, parameterBounds, type ParameterPanelProps } from './ParameterPanel';

const session = { designDrafts: createDesignChoiceDrafts(null, 'user'), store: { send: vi.fn(), refresh: vi.fn() } };
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session }));

/** A Turbo design of a plate, a column and a cap: the plate thickness `bt` moves the column and the cap (its placements:
 * not checked), the cap length `cap_len` only its own part (the part requirement check); a chamfer drives nothing and one
 * more parameter is past the eight listed. */
const plan: DesignPlanSummary = {
  ...adoptedDesignPlan, questions: [], confirmed: [],
  parameters: [
    { index: 1, key: 'bt', label: 'Plate thickness', value: 10, unit: 'mm', min: 5, max: 30, drives: 4, moves_parts: true, check: 'not_checked' },
    { index: 3, key: 'cap_len', label: 'Cap length', value: 20, unit: 'mm', min: 10, max: 40, drives: 3, moves_parts: false, check: 'requirement' },
  ],
  parameters_hidden: { count: 2, idle: ['Edge chamfer'] },
};
const root = { id: 'root', kind: 'ask', conversation_id: 'conversation', status: 'succeeded', created_at: '2026-11-28T10:00:00Z',
  request: { text: 'Design a plate with a column and a cap', operation: 'ask', target: null, references: [],
    requested_execution_policy: 'turbo', runtime: 'orchestrator', root_op_id: 'root', trigger: { type: 'request' } },
  result: { kind: 'orchestrator', steps: [], design_plan: plan } } as unknown as AiOperation;

/** A later request that answered this version's `bt` with `tried`, whose design step the server refused: the plate
 * length constraint the person stated differs from the value its binding gave. */
function refused(tried = 25, status: AiOperation['status'] = 'succeeded'): AiOperation {
  return { ...root, id: 'edit', created_at: '2026-11-28T10:05:00Z', status,
    request: { ...root.request, text: 'Change Plate thickness to 25 mm', root_op_id: 'edit',
      design_answers: { design_ref: plan.ref, body_sha256: 'x', overrides: [{ field_path: ['parameters', 1, 'value'], value: tried, unit: 'mm',
        key: 'bt', label: 'Plate thickness', parameter_key: 'bt' }] } },
    result: { kind: 'orchestrator', steps: [{ index: 0, tool: 'plan_design', title: 'Plan', args: {}, status: 'failed', message: '', refs: {},
      started_at: '2026-11-28T10:05:01Z', finished_at: '2026-11-28T10:05:02Z',
      error: { code: 'invalid_design_plan', message: 'refused', details: { issues: [{ code: 'design_constraint_mismatch',
        message: "a hard constraint's value differs from its field in the design", details: { id: 'U1', failed: 'value_differs',
          field_path: ['part_requirements', 'D-01', 0, 'size', 0], value: 60, actual: 70, source_quote: 'plate length is 60 mm' } }] } } }] },
  } as unknown as AiOperation;
}

/** R17-12: a later request that answered `bt` with `tried` and saved no revision: its write off the route refused, it
 * ended failed with `design_answers_not_applied` (or, from an older server, succeeded with a modify_model step). */
function unapplied(tried = 15, status: 'failed' | 'succeeded' = 'failed'): AiOperation {
  const failed = status === 'failed';
  return { ...refused(tried, status), error: failed ? { code: 'design_answers_not_applied', message: 'not applied' } : null,
    result: { kind: 'orchestrator', steps: [{ index: 0, tool: 'modify_model', title: 'Change', args: {}, status: failed ? 'failed' : 'ok',
      message: '', refs: {}, started_at: '2026-11-28T10:05:01Z', finished_at: '2026-11-28T10:05:02Z',
      error: failed ? { code: 'design_answers_unapplied', message: 'off the route' } : null }] } } as unknown as AiOperation;
}

/** RF-4: the P3 mirror's Apply (ux-fix, the shaft spacing 68 → 60): the agent's revision also carried the wheel's teeth
 * 40 from an earlier chat request and resized the wheel; the server refused it as `design_change_not_sent` (7 issues with
 * the owner names it now adds; the error's details as JSON text, as stored) and the request ended not applied. */
const spacingPlan: DesignPlanSummary = { ...plan, parameters: [{ index: 3, key: 'spacing', label: 'Shaft spacing', value: 68,
  unit: 'mm', min: null, max: null, drives: 8, moves_parts: true, check: 'not_checked' }],
parameters_hidden: { count: 3, idle: ['Module', 'Pinion teeth', 'Wheel teeth'] } };
function carried(zh: boolean): AiOperation {
  const gear = zh ? { label: '大齿轮', item: '大轮包络' } : { label: 'Wheel', item: 'Wheel envelope' };
  const profile = zh ? { label: '大齿轮', item: '48齿直齿轮，齿槽朝向小轮，轴孔20' } : { label: 'Wheel', item: '48-tooth spur gear' };
  const issue = (field_path: unknown[], owner: Record<string, string>, value: unknown, actual: unknown) => ({ code: 'design_change_not_sent',
    message: 'this request sends only 轴线中心距 = 60 mm; keep it', details: { field_path, ...owner, value, actual } });
  const issues = [issue(['parameters', 2, 'value'], zh ? { label: '大齿轮齿数', unit: '齿' } : { label: 'Wheel teeth', unit: 'teeth' }, 48.0, 40.0),
    ...([['size', 0, 99.86, 83.84], ['size', 1, 99.86, 83.84], ['min', 0, -49.93, -41.92], ['min', 1, -49.93, -41.92]] as const)
      .map(([leaf, k, value, actual]) => issue(['part_requirements', 'D-06', 0, leaf, k], gear, value, actual)),
    issue(['part_requirements', 'D-06', 1, 'label'], profile, '48齿直齿轮，齿槽朝向小轮，轴孔20', '40齿直齿轮，齿槽朝向小轮，轴孔20'),
    issue(['part_requirements', 'D-06', 1, 'outer', 'points'], profile, [[45.49, 0.68]], [[37.49, 0.65]])];
  const op = refused();
  const step = (op.result as unknown as { steps: object[] }).steps[0];
  return { ...op, status: 'failed', error: { code: 'design_answers_not_applied', message: 'not applied' },
    request: { ...op.request, text: zh ? '将轴线中心距改为60 mm' : 'Change Shaft spacing to 60 mm', design_answers: { design_ref: plan.ref,
      body_sha256: 'x', overrides: [{ field_path: ['parameters', 3, 'value'], value: 60, unit: 'mm', key: 'spacing',
        label: zh ? '轴线中心距' : 'Shaft spacing', parameter_key: 'spacing' }] } },
    result: { kind: 'orchestrator', steps: [{ ...step, error: { code: 'invalid_design_plan', message: 'the revision changes 7 value(s)',
      details: JSON.stringify({ problems: 'design_change_not_sent: …', issues }) } }] } } as unknown as AiOperation;
}

const panel = (props: Partial<ParameterPanelProps> = {}) => h(I18nProvider, null, h(ParameterPanel, {
  op: root, plan, operations: [root], running: false, archived: false, ...props }));
const mount = (props: Partial<ParameterPanelProps> = {}) => render(panel(props));
const input = (label: string) => screen.getByLabelText(label) as HTMLInputElement;
const type = (label: string, value: string) => fireEvent.change(input(label), { target: { value } });
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const lang = (code: 'en' | 'zh') => vi.stubGlobal('localStorage', {
  getItem: (key: string) => (key === 'partroute.lang' ? code : null), setItem: () => {}, removeItem: () => {} });
const phone = () => vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === PHONE_QUERY, media: query,
  addEventListener: () => {}, removeEventListener: () => {} }));

beforeEach(() => { session.designDrafts = createDesignChoiceDrafts(null, 'user'); vi.clearAllMocks(); lang('en'); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('what the panel shows (AC21)', () => {
  it('shows each parameter by label with its value, unit and bounds, never its key; the design\'s value styled as a value', () => {
    const { container } = mount();
    expect(screen.getByText('Adjustable dimensions')).toBeTruthy();
    expect(input('Plate thickness').value).toBe('10');
    expect(input('Plate thickness').className).toContain('as-design-prefill');
    expect(input('Cap length').value).toBe('20');
    const rows = [...container.querySelectorAll('.fm-param-row')];
    expect(rows.map((r) => r.getAttribute('data-parameter-index'))).toEqual(['1', '3']);
    expect(rows[0].textContent).toContain('mm');
    expect(rows[0].textContent).toContain('range 5–30 mm');
    expect(container.innerHTML).not.toContain('cap_len');
    expect(container.textContent).not.toMatch(/\bbt\b/);
  });

  it('says beside each input whether it moves other parts and which check covers it', () => {
    const { container } = mount();
    const [bt, cap] = [...container.querySelectorAll('.fm-param-row')];
    expect(bt.querySelector('[data-parameter-stays]')).toBeNull();
    expect(bt.querySelector('[data-parameter-check]')!.textContent).toBe('Not checked');
    expect(cap.querySelector('[data-parameter-stays]')!.textContent).toBe('Does not move other parts');
    expect(cap.querySelector('[data-parameter-check]')!.textContent).toBe('Covered by the part requirement check');
    type('Cap length', '25');  // the static covering check stays beside the input before and after an edit
    expect(cap.querySelector('[data-parameter-check]')!.textContent).toBe('Covered by the part requirement check');
  });

  it('names the hidden parameters: one driving nothing, and those past the list', () => {
    const { container } = mount();
    expect(container.querySelector('[data-parameters-hidden]')!.textContent).toBe(
      'Edge chamfer: drives no other dimension; ask in the chat to change it. Further parameters not listed: 1.');
  });

  it('says so in one line when no parameter drives another dimension', () => {
    const { container } = mount({ plan: { ...plan, parameters: [], parameters_hidden: { count: 2, idle: ['Module', 'Teeth'] } } });
    const line = container.querySelector('[data-parameters-none]')!;
    expect(line.tagName).toBe('P');
    expect(line.textContent).toBe('This design has no dimension that drives others. Module, Teeth: drives no other dimension; ask in the chat to change it.');
    expect(container.querySelectorAll('input')).toHaveLength(0);
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('editing and applying (AC22)', () => {
  it('refuses a value outside the bounds inline, showing them, and never sends it', () => {
    mount();
    type('Plate thickness', '50');
    expect(screen.getByRole('alert').textContent).toBe('Outside the allowed range: 5–30 mm.');
    expect(input('Plate thickness').getAttribute('aria-invalid')).toBe('true');
    expect(button('Apply changes').disabled).toBe(true);
    type('Plate thickness', 'thick');
    expect(screen.getByRole('alert').textContent).toBe('Enter a number.');
    type('Plate thickness', '15');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(button('Apply changes').disabled).toBe(false);
  });

  it('Defaults restores the design\'s values; Undo steps back one change at a time', () => {
    mount();
    expect(button('Defaults').disabled).toBe(true);
    expect(button('Undo last change').disabled).toBe(true);
    type('Plate thickness', '1');
    type('Plate thickness', '15');  // typing into one input is one change
    type('Cap length', '30');
    fireEvent.click(button('Defaults'));
    expect([input('Plate thickness').value, input('Cap length').value]).toEqual(['10', '20']);
    expect(input('Plate thickness').className).toContain('as-design-prefill');
    fireEvent.click(button('Undo last change'));  // undoes Defaults
    expect([input('Plate thickness').value, input('Cap length').value]).toEqual(['15', '30']);
    fireEvent.click(button('Undo last change'));
    expect([input('Plate thickness').value, input('Cap length').value]).toEqual(['15', '20']);
    fireEvent.click(button('Undo last change'));
    expect([input('Plate thickness').value, input('Cap length').value]).toEqual(['10', '20']);
    expect(button('Undo last change').disabled).toBe(true);
  });

  it('keeps the draft per design version', () => {
    session.designDrafts.write(parameterDraftScope('conversation', 'another-version'), { ...emptyDesignDraft(), values: { bt: { kind: 'value', text: '22' } } });
    session.designDrafts.write(parameterDraftScope('conversation', plan.ref.version_id), { ...emptyDesignDraft(), values: { cap_len: { kind: 'value', text: '35' } } });
    mount();
    expect([input('Plate thickness').value, input('Cap length').value]).toEqual(['10', '35']);
    type('Plate thickness', '12');
    expect(session.designDrafts.read(parameterDraftScope('conversation', plan.ref.version_id), { questions: plan.parameters!.map((p) => ({
      id: p.key, options: [], allow_custom: true })) } as never).values).toEqual({ cap_len: { kind: 'value', text: '35' }, bt: { kind: 'value', text: '12' } });
  });

  it('sends a NEW request with typed parameter answers and the change-only text; an unknown outcome replays it', async () => {
    session.store.send.mockRejectedValueOnce(new ApiError(0, 'network_error', 'offline')).mockResolvedValueOnce({});
    mount();
    type('Plate thickness', '15');
    expect(screen.getByText('Will send: Change Plate thickness to 15 mm')).toBeTruthy();
    for (let i = 0; i < 2; i++) await act(async () => { fireEvent.click(button('Apply changes')); });
    const bodies = session.store.send.mock.calls.map(([id, body]) => { expect(id).toBe('conversation'); return body; });
    expect(bodies[0]).toEqual({
      client_request_id: expect.any(String), text: 'Change Plate thickness to 15 mm', operation: 'auto', target_key: null,
      reference_keys: [], auto_references: false, execution_policy: 'turbo',
      design_answers: { design_ref: plan.ref, question_set_id: null, answers: [{ parameter_key: 'bt', value: 15 }] },
    });
    expect(bodies[1]).toBe(bodies[0]);
    expect(screen.getByText('Sent as a new request: Change Plate thickness to 15 mm')).toBeTruthy();
    expect(input('Plate thickness').value).toBe('10');  // the draft is gone; the design's value again
  });

  it('keeps Apply disabled while a request runs, with no change, and in an archived conversation', () => {
    const view = mount({ running: true });
    expect(button('Apply changes').disabled).toBe(true);
    type('Plate thickness', '15');
    expect(button('Apply changes').disabled).toBe(true);
    expect(screen.getByText('You can apply once no request of this conversation is running.')).toBeTruthy();
    view.rerender(panel({ running: false }));
    expect(button('Apply changes').disabled).toBe(false);
    cleanup();
    mount({ archived: true });
    expect(screen.queryByRole('button', { name: 'Apply changes' })).toBeNull();
    expect(input('Plate thickness').disabled).toBe(true);
  });

  it('shows a refused revision\'s failed constraint with real options, never "reword"', () => {
    const { container } = mount({ operations: [root, refused()] });
    const box = container.querySelector('[data-parameter-refusal="edit"]') as HTMLElement;
    expect(box.textContent).toContain('The last change was not adopted:');
    expect(box.textContent).toContain('Constraint check failed: the constraint value differs from the value of its field in the design.');
    expect(box.textContent).toContain('plate length is 60 mm');
    expect(container.textContent).not.toMatch(/reword|rephrase/i);
    fireEvent.click(within(box).getByRole('button', { name: 'Adjust values' }));
    expect(input('Plate thickness').value).toBe('25');  // the values it tried, to adjust
    expect(document.activeElement).toBe(input('Plate thickness'));
    expect(button('Defaults').disabled).toBe(false);
    expect(parameterOutcome([root, refused(25, 'running')], plan.ref.version_id)).toBeNull();  // not while it runs
  });

  it('says an Apply that saved no revision was not applied, the values unchanged, with Adjust values (R17-12)', () => {
    const { container } = mount({ operations: [root, unapplied()] });
    const box = container.querySelector('[data-parameter-not-applied="edit"]') as HTMLElement;
    expect(box.textContent).toContain('The last change was not applied: no new design version was saved; the values below are unchanged.');
    expect(box.textContent).toContain('Adjust the values and apply again, or restore the defaults.');
    expect(container.querySelector('[data-parameter-refusal]')).toBeNull();
    expect(input('Plate thickness').value).toBe('10');  // the design's value
    fireEvent.click(within(box).getByRole('button', { name: 'Adjust values' }));
    expect(input('Plate thickness').value).toBe('15');  // the value it tried, to apply again
    cleanup();
    lang('zh');
    const zh = mount({ operations: [root, unapplied(18, 'succeeded')] });  // an older server: served by modify_model
    const line = zh.container.querySelector('[data-parameter-not-applied="edit"]') as HTMLElement;
    expect(line.textContent).toContain('上次的修改没有应用：没有保存新的设计版本，下面仍是原来的数值。');
    fireEvent.click(within(line).getByRole('button', { name: '调整数值' }));
    expect(input('Plate thickness').value).toBe('18');
  });

  it('names each value a refused revision carried that the Apply did not send, with what was sent, carried and current (RF-4)', () => {
    lang('zh');
    const zhPlan = { ...spacingPlan, parameters: [{ ...spacingPlan.parameters![0], label: '轴线中心距' }] };
    const { container } = mount({ plan: zhPlan, operations: [root, carried(true)] });
    const box = container.querySelector('[data-parameter-refusal="edit"]') as HTMLElement;
    expect(box.querySelector('.fm-param-not-sent')).toBeTruthy();
    expect([...box.querySelectorAll('p.small, li')].map((n) => n.textContent)).toEqual([
      '上次的修改没有被采用：',
      '本次只发送了 轴线中心距 = 60 mm。修订还改动了没有发送的数值，因此没有保存：',
      '大齿轮齿数：修订带入了 40 齿，当前设计为 48 齿。',
      '大齿轮：修订改动了 6 个数值。',
      '调整数值后再按此修改，或恢复默认。']);
    // AC21: never a key or a field path; AC22: not the generic validation line
    expect(container.textContent).not.toMatch(/parameters|part_requirements|D-06|spacing|字段|另有设计校验规则/);
    fireEvent.click(within(box).getByRole('button', { name: '调整数值' }));
    expect(input('轴线中心距').value).toBe('60');
    cleanup();
    lang('en');
    const en = mount({ plan: spacingPlan, operations: [root, carried(false)] });
    expect([...en.container.querySelectorAll('[data-parameter-not-sent] p, [data-parameter-not-sent] li')].map((n) => n.textContent)).toEqual([
      'This change sent only Shaft spacing = 60 mm. The revision also changed values it did not send, so nothing was saved:',
      'Wheel teeth: the revision carried 40 teeth; the current design has 48 teeth.',
      'Wheel: the revision changed 6 values.']);
    expect(en.container.textContent).not.toMatch(/parameters|part_requirements|D-06|Field:|Another design validation rule/);
    // any other refusal keeps its failed constraint (DesignValidationFailure)
    cleanup();
    expect(mount({ operations: [root, refused()] }).container.querySelector('[data-parameter-not-sent]')).toBeNull();
  });

  it('shows nothing once the request that answered this version saved its revision', () => {
    const applied = { ...unapplied(15, 'succeeded'), result: { kind: 'orchestrator', steps: [],
      design_plan: { ...plan, ref: { ...plan.ref, version_id: 'version-2', version: 2 } } } } as unknown as AiOperation;
    const { container } = mount({ operations: [root, applied] });
    expect(container.querySelector('[data-parameter-not-applied], [data-parameter-refusal]')).toBeNull();
  });

  it('speaks Chinese to a Chinese reader and writes the change in the request\'s language', () => {
    lang('zh');
    const zhPlan = { ...plan, parameters: [{ ...plan.parameters![0], label: '底板厚度' }, plan.parameters![1]] };
    mount({ plan: zhPlan, op: { ...root, request: { ...root.request, text: '设计一个底板、立柱和顶盖' } } });
    expect(screen.getByText('可调尺寸')).toBeTruthy();
    expect(screen.getByText('不移动其他零件')).toBeTruthy();
    expect(screen.getByText('未检查')).toBeTruthy();
    type('底板厚度', '15');
    expect(screen.getByText('将发送：将底板厚度改为15 mm')).toBeTruthy();
    expect(button('恢复默认').disabled).toBe(false);
    expect(button('撤销上一步').disabled).toBe(false);
  });
});

describe('phones (390 px)', () => {
  it('stacks each row at journey level and is a sheet, opened on demand, on the stage', () => {
    phone();
    const { container } = mount();
    expect(container.querySelector('.fm-params')!.className).toContain('fm-params-phone');
    expect(container.querySelector('.fm-params')!.className).not.toContain('fm-params-sheet');
    cleanup();
    const stage = mount({ placement: 'stage' });
    const section = stage.container.querySelector('.fm-params')!;
    expect(section.className).toContain('fm-params-sheet');
    expect(section.querySelectorAll('input')).toHaveLength(0);
    fireEvent.click(button('Dimensions (2)'));
    expect(section.className).toContain('open');
    expect(input('Plate thickness').value).toBe('10');
    expect(button('Hide dimensions').getAttribute('aria-expanded')).toBe('true');
  });

  it('is no sheet on a wide stage', () => {
    const { container } = mount({ placement: 'stage' });
    expect(container.querySelector('.fm-params')!.className).toBe('as-design-choice fm-params fm-params-stage');
    expect(input('Plate thickness')).toBeTruthy();
  });
});

describe('parameterBounds', () => {
  it('shows both bounds, one side, or none', () => {
    expect(parameterBounds({ min: 5, max: 30, unit: 'mm' })).toBe('5–30 mm');
    expect(parameterBounds({ min: 0, max: null, unit: 'deg' })).toBe('≥ 0 deg');
    expect(parameterBounds({ min: null, max: 8, unit: '' })).toBe('≤ 8');
    expect(parameterBounds({ min: null, max: null, unit: 'mm' })).toBeNull();
  });
});
