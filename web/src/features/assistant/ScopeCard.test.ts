// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { AiOperation } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { readValues, requestScope, ScopeCard, scopeChoiceOf, switchBody, switches, switchText, valuesDraft, type AiScope } from './ScopeCard';

const session = vi.hoisted(() => ({ store: { send: vi.fn(async () => ({})), detail: undefined as unknown } }));
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session }));
// each recovery preview the server computes keeps the cover under a newer name, with its own plan
const previews = vi.hoisted(() => ({ n: 0 }));
vi.mock('../../api/assistant', async (importOriginal) => ({ ...(await importOriginal<object>()),
  previewAiRecovery: async (id: string, kind: string) => ({ of_operation: id, kind, failure_point: null, plan_sha256: `plan-${++previews.n}`,
    preview: { redo: ['request'], change: [], side_effects: [], keep: [{ key: 'part:q', object_type: 'part', object_id: 'q', version_id: 'q', title: `Cover v${previews.n}` }] } }),
}));
// the prompt enhancer and surface bodies off: the scope card sends without them (RC05-A06)
const caps = vi.hoisted(() => ({ status: 'ready', features: { surface_bodies: false }, data: { features: { prompt_enhancer: false } } }));
vi.mock('../../api/capabilities', async (importOriginal) => ({ ...(await importOriginal<object>()), useCapabilities: () => caps }));

const scope: AiScope = {
  fidelity: 'display_concept', fidelity_basis: 'a model to look at', product_intent: 'whole_product', structure: 'single_part',
  structure_basis: 'one fused display part',
  components: [{ name: 'hull', role: 'body', count: 1, separate: false, basis: 'minimal plan' }], topology: 'solid',
  scale: { overall_mm: [600, 120, 90], basis: 'desk model' },
  deliverables: { drawings: { state: 'default', source: 'project_default', quote: '' }, quote: { state: 'excluded', source: 'user_text', quote: '不要报价' } },
  names: { assembly: null, parts: { hull: 'QA-HULL-01' } },
  reuse: [{ part_id: null, revision_id: null, binding: 'failed', ref: 'QA-PIN R9', label: 'QA-PIN R9', reason: 'no such ready revision' }],
  reuse_only: true, omitted: ['propulsion'], assumptions: ['scope.fidelity = display_concept; trigger: missing; basis: no use stated; affects: scope'],
  capability: { verdict: 'supported', missing: [] }, enhancement_id: null,
  material: { value: 'AL6061', source: 'ai_assumption', quote: '' },
};
const ref = (key: string) => ({ key, kind: 'part', object_id: key }) as never;
const op = (patch: Record<string, unknown> = {}): AiOperation =>
  ({ id: 'turn', conversation_id: 'conv', kind: 'ask', request: { text: 'Make a ship, no quote', runtime: 'orchestrator', scope,
    target: null, references: [], ...patch } }) as unknown as AiOperation;
const view = (o: AiOperation | undefined) => renderToStaticMarkup(h(I18nProvider, null, h(ScopeCard, { op: o })));

describe('scope card', () => {
  it('shows fidelity and structure as separate facts with their bases, the product intent and every adopted value', () => {
    const html = view(op());
    expect(html).toContain('Fidelity: Display concept');
    expect(html).toContain('Structure: One part');
    expect(html).toContain('Fidelity: a model to look at');
    expect(html).toContain('Structure: one fused display part');
    expect(html).toContain('Whole product');
    expect(html).toContain('data-scope-item="drawings" data-scope-state="default"');
    expect(html).toContain('data-scope-item="quote" data-scope-state="excluded"');
    expect(html).toContain('not bound: no such ready revision');
    expect(html).toContain('AI decisions (1)');
    expect(html).toContain('600 × 120 × 90 mm');
    // RC05-A07: an assumed material is labelled as one, never as the person's
    expect(html).toContain('data-material-source="ai_assumption"');
    expect(html).toContain('Material: AL6061 <span class="tag">AI assumption, not your requirement</span>');
    expect(html).not.toContain('Switch to an assembly'); // no actions on an archived conversation
  });

  it('shows the requested instance names and reused exact revisions apart from earlier builds (RC01-A04 / A07)', () => {
    const reused = (reuse_result: AiScope['reuse_result']) => view(op({ scope: {
      ...scope, names: { assembly: 'QA-ASM', parts: {}, instances: ['Shaft-1', 'Washer-1', 'Washer-2'] }, reuse_result } }));
    const html = reused({ built: 0, reused: 2, exact: 1, bindings: [] });
    expect(html).toContain('Requested names: assembly QA-ASM; instances Shaft-1, Washer-1, Washer-2');
    expect(html).toContain('built in this run: 0 · reused: 2 (exact revisions 1, earlier builds 1)');
    // an older scope counted only exact revisions as reused
    expect(reused({ built: 1, reused: 1, bindings: [] })).toContain('reused: 1 (exact revisions 1, earlier builds 0)');
  });

  it("says a chosen overall size is the person's by its tag, never by the server's English basis (RC08-A07)", () => {
    const html = view(op({ scope: { ...scope, scale: { overall_mm: [300, 120, 90], basis: "the person's structured choice" } },
      scope_choices: { scale_mm: [300, 120, 90] } }));
    expect(html).toContain('Overall size: 300 × 120 × 90 mm <span class="tag">your choice</span>');
    expect(html).not.toContain('structured choice');
    expect(view(op())).toContain('600 × 120 × 90 mm — desk model'); // the AI's own basis stays
  });

  it('renders nothing for an operation without a declared scope', () => {
    expect(requestScope(op({ scope: undefined }))).toBeNull();
    expect(view(op({ scope: undefined }))).toBe('');
    expect(view(undefined)).toBe('');
  });

  it('builds the new request of a switch from the original one: words plus the choice, references and frozen choices', () => {
    expect(switchText('做一艘船', { structure: 'assembly' })).toBe('做一艘船\n改为装配体：各部件分别建模后装配。');
    expect(switchText('Make a ship', { item: 'drawings', state: 'excluded' })).toBe('Make a ship\nDo not produce drawings.');
    expect(switchText('Make a ship', { topology: 'surface' })).toContain('open surface');
    expect(scopeChoiceOf({ item: 'drawings', state: 'included' })).toEqual({ deliverables: { drawings: 'included' } });
    const body = switchBody(op({ target: ref('t'), references: [ref('t'), ref('r1')], requested_execution_policy: 'turbo',
      model_config_id: 'm', reuse_earlier_builds: false, enhancement_id: 'enh', scope_choices: { deliverables: { quote: 'excluded' } } }).request,
    { structure: 'assembly' }, 'req-1');
    expect(body).toMatchObject({ client_request_id: 'req-1', text: 'Make a ship, no quote\nMake it an assembly: model each component as a separate part, then assemble them.',
      target_key: 't', reference_keys: ['r1'], auto_references: false, execution_policy: 'turbo', model_config_id: 'm',
      reuse_earlier_builds: false, enhancement_id: 'enh', scope_choices: { structure: 'assembly', deliverables: { quote: 'excluded' } } });
    // RC06-A06: beside an enhancement only the person's own choices are sent again; its chips are derived from the text
    expect(switchBody(op({ scope_choices: { deliverables: { drawings: 'excluded', quote: 'excluded' } },
      scope_choices_own: { deliverables: { quote: 'excluded' } } }).request, { structure: 'assembly' }, 'req-4').scope_choices)
      .toEqual({ structure: 'assembly', deliverables: { quote: 'excluded' } });
    // A01-11: anything else is one adjustment line in the person's words, with no structured choice of its own
    const adjusted = switchBody(op().request, { note: ' 船头朝 +X，不要船舱 ' }, 'req-2', false);
    expect(adjusted.text).toBe('Make a ship, no quote\n船头朝 +X，不要船舱');
    expect(scopeChoiceOf({ note: 'x' })).toBeNull();
    expect('scope_choices' in adjusted || 'enhancement_id' in adjusted).toBe(false);
    // a change of an existing object keeps its structure: no structure switch
    expect(switches(scope, false, true).some(({ change }) => 'structure' in change)).toBe(false);
    expect(switches(scope, false)[0].change).toEqual({ structure: 'assembly' });
  });

  it('asks once, then really sends the new request (X-01)', async () => {
    render(h(I18nProvider, null, h(ScopeCard, { op: op(), actions: true })));
    expect(screen.getByRole('button', { name: 'Include' })).toBeTruthy(); // the excluded quote can come back
    fireEvent.click(screen.getByRole('button', { name: 'Switch to an assembly' }));
    expect(session.store.send).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Send' }));
    await waitFor(() => expect(session.store.send).toHaveBeenCalledTimes(1));
    const [conversation, body] = session.store.send.mock.calls[0] as unknown as [string, { text: string; scope_choices: object }];
    expect(conversation).toBe('conv');
    expect(body.scope_choices).toEqual({ structure: 'assembly' });
    expect(body.text.startsWith('Make a ship, no quote\n')).toBe(true);
    expect(await screen.findByText('Sent as a new request; it runs below.')).toBeTruthy();
  });

  it('blocks invalid structured values in the control and sends only the changed ones with their old values (RC05-A05 / A08)', () => {
    const draft = valuesDraft(scope);
    expect(draft).toMatchObject({ l: '600', w: '120', h: '90', front: '', up: '', thickness: '', material: 'AL6061' });
    expect(readValues(scope, draft)).toEqual({ change: null, errors: [] }); // nothing changed: nothing to send
    for (const [patch, error] of [[{ l: '30cm' }, 'number'], [{ l: '0' }, 'number'], [{ l: '-5' }, 'number'], [{ h: '' }, 'size'],
      [{ thickness: '2 in' }, 'number'], [{ front: '+X' }, 'orientation'], [{ front: '+X', up: '-X' }, 'axes']] as const) {
      expect(readValues(scope, { ...draft, ...patch })).toEqual({ change: null, errors: [error] });
    }
    const { change } = readValues(scope, { ...draft, l: '300', w: '200', h: '100.5', front: '+X', up: '+Z', thickness: '3' });
    expect(change).toEqual({ values: { scale_mm: [300, 200, 100.5], orientation: { front: '+X', up: '+Z' }, thickness_mm: 3 },
      was: { scale_mm: [600, 120, 90] } });
    // both values are in the new request's words, in the person's language, and the choice is structured
    expect(switchText('做一艘船', change!)).toBe('做一艘船\n整体尺寸（长 × 宽 × 高）改为 300 × 200 × 100.5 mm（原为 600 × 120 × 90 mm）。'
      + '朝向（模型坐标系，Z 向上）改为 前方 +X，上方 +Z（原为 未指定）。厚度（实体）改为 3 mm（原为 未指定）。');
    const body = switchBody(op({ scope_choices: { deliverables: { quote: 'excluded' } } }).request, change!, 'req-3', false);
    expect(body.scope_choices).toEqual({ deliverables: { quote: 'excluded' }, scale_mm: [300, 200, 100.5],
      orientation: { front: '+X', up: '+Z' }, thickness_mm: 3 });
  });

  it('shows old → new before one send that keeps the references and settings, with the enhancer off (RC05-A05 / A06)', async () => {
    session.store.send.mockClear();
    const refs = [ref('part_revision:a'), ref('part_revision:b')];
    render(h(I18nProvider, null, h(ScopeCard, { op: op({ references: refs, requested_execution_policy: 'standard', model_config_id: 'm',
      reuse_earlier_builds: true, enhancement_id: 'enh' }), actions: true })));
    const apply = screen.getByRole('button', { name: 'Send with these values' });
    expect((apply as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Length (mm)'), { target: { value: '30cm' } });
    expect(screen.getByRole('alert').textContent).toContain('numbers above 0, in mm');
    expect((apply as HTMLButtonElement).disabled).toBe(true); // blocked in the control
    fireEvent.change(screen.getByLabelText('Length (mm)'), { target: { value: '300' } });
    fireEvent.change(screen.getByLabelText('Material'), { target: { value: '6061-T6' } });
    fireEvent.click(apply);
    expect(session.store.send).not.toHaveBeenCalled();
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('Overall size (L × W × H): 300 × 120 × 90 mm (was 600 × 120 × 90 mm). Material: 6061-T6 (was AL6061).');
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(session.store.send).toHaveBeenCalledTimes(1));
    const [, body] = session.store.send.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(body).toMatchObject({ reference_keys: ['part_revision:a', 'part_revision:b'], auto_references: false, operation: 'auto',
      execution_policy: 'standard', model_config_id: 'm', reuse_earlier_builds: true,
      scope_choices: { scale_mm: [300, 120, 90], material: '6061-T6' } });
    expect('enhancement_id' in body).toBe(false); // the enhancer is off: nothing of it is sent
    expect(String(body.text)).toBe('Make a ship, no quote\nOverall size (L × W × H): 300 × 120 × 90 mm (was 600 × 120 × 90 mm). '
      + 'Material: 6061-T6 (was AL6061).');
    expect(await screen.findByText('Sent as a new request; it runs below.')).toBeTruthy();
  });

  it('reads the values again when the scope is declared again: a stale reading is never sent as a choice', async () => {
    session.store.send.mockClear();
    const card = (o: AiOperation) => h(I18nProvider, null, h(ScopeCard, { op: o, actions: true }));
    const { rerender } = render(card(op()));
    rerender(card(op({ scope: { ...scope, scale: { overall_mm: [300, 120, 90], basis: 'corrected' } } })));
    expect((screen.getByLabelText('Length (mm)') as HTMLInputElement).value).toBe('300');
    fireEvent.change(screen.getByLabelText('Material'), { target: { value: '6061-T6' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send with these values' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Send' }));
    await waitFor(() => expect(session.store.send).toHaveBeenCalledTimes(1));
    const [, body] = session.store.send.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(body.scope_choices).toEqual({ material: '6061-T6' });
  });

  it('a switch of a failed request sends the recovery plan it showed, and once that plan changed shows the new one and asks again (RC09-A01)', async () => {
    session.store.send.mockClear();
    const turn = { ...op(), message_id: 'm1' } as AiOperation;
    const failed = { id: 'child', conversation_id: 'conv', message_id: 'm1', kind: 'assembly_create', status: 'failed',
      request: { root_op_id: 'turn' }, recovery: { attempt: null, entry: { stage: 'offered', operation_id: null } } };
    session.store.detail = { conversation: { id: 'conv' }, operations: [turn, failed],
      messages: [{ id: 'm1', seq: 1, role: 'user', kind: 'request', operation_id: 'turn', payload: {} }] };
    try {
      render(h(I18nProvider, null, h(ScopeCard, { op: turn, actions: true })));
      fireEvent.click(screen.getByRole('button', { name: 'Switch to an assembly' }));
      const dialog = await screen.findByRole('alertdialog');
      await waitFor(() => expect(dialog.textContent).toContain('Cover v1'));
      session.store.send.mockRejectedValueOnce(new ApiError(409, 'recovery_plan_changed', 'not what was previewed'));
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() => expect(dialog.textContent).toContain('Cover v2'));  // the preview loads again, nothing was sent
      expect(dialog.textContent).toContain('The preview was updated');
      expect(dialog.textContent).not.toContain('not what was previewed');
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() => expect(session.store.send).toHaveBeenCalledTimes(2));
      const sent = (session.store.send.mock.calls as unknown as [string, Record<string, unknown>][]).map(([, body]) => body.recovery);
      expect(sent).toEqual([{ of_operation: 'child', kind: 'follow_up', expected_plan: 'plan-1' },
        { of_operation: 'child', kind: 'follow_up', expected_plan: 'plan-2' }]);
    } finally {
      session.store.detail = undefined;
    }
  });
});
