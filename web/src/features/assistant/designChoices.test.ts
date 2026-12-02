import { afterEach, describe, expect, it, vi } from 'vitest';
import { answerAiDesignChoice, type AiOperation, type DesignChoiceQuestion, type DesignChoiceReceipt, type DesignQuestion } from '../../api/assistant';
import { setTokenProvider } from '../../api/client';
import { adoptedDesignScope, changedDesignAnswers, changedParameters, isRequestRoot, notSentChanges, parameterDraftScope, parameterOutcome, collectDesignAnswers, createDesignChoiceDrafts, currentDesignInput, DESIGN_TEXT_LIMIT, DESIGN_VALUE_LIMIT, designAnswersBody, designApplyText, designChoiceScope, designReceiptMatches, emptyDesignDraft, parseDesignDraft, prepareDesignChoice, shownDesignInputs, type DesignChoiceDraft } from './designChoices';

const question = (id: string, input_kind: DesignQuestion['input_kind'] = 'number', extra: Partial<DesignQuestion> = {}): DesignQuestion => ({
  id, key: id, label: id, description: '', input_kind, unit: null, minimum: null, maximum: null,
  options: [], recommended: null, allow_custom: true, required: true, ...extra,
});
const choices: DesignChoiceQuestion = {
  kind: 'design_choice', title: 'Choose design details', description: '',
  design_ref: { schema_version: 1, plan_id: 'plan', version_id: 'version-1', version: 1, sha256: 'a'.repeat(64) },
  question_set_id: 'question-set-1', can_answer: true, allowed_actions: ['customize', 'delegate_remaining', 'accept_recommended'], last_response: null,
  questions: [question('width', 'number', { unit: 'mm', minimum: 0, recommended: { kind: 'value', value: 40 } }), question('coat', 'boolean'), question('material', 'string', { options: [{ id: 'steel', label: 'Steel', value: 'S235' }], recommended: { kind: 'option', option_id: 'steel' } })],
};
const input = (text: string) => ({ kind: 'value' as const, text });
const draft = (patch: Partial<DesignChoiceDraft> = {}): DesignChoiceDraft => ({ ...emptyDesignDraft(), ...patch });

afterEach(() => { vi.unstubAllGlobals(); setTokenProvider(() => null); });

describe('dynamic design answers', () => {
  it('allows partial answers, preserves zero and false, and never submits untouched recommendations', () => {
    const result = collectDesignAnswers(choices.questions, { width: input('0'), coat: input('false') });
    expect(result).toEqual({ answers: [{ question_id: 'width', kind: 'value', value: 0 }, { question_id: 'coat', kind: 'value', value: false }], errors: {} });
    expect(collectDesignAnswers(choices.questions, { width: input('  '), coat: input('') }).answers).toEqual([]);
    expect(prepareDesignChoice(choices, draft(), 'accept_recommended', () => 'new')?.answers).toEqual([]);
    expect(prepareDesignChoice(choices, draft(), 'delegate_remaining', () => 'new')?.answers).toEqual([]);
    expect(prepareDesignChoice(choices, draft(), 'customize', () => 'new')).toBeNull();
  });

  it.each(['NaN', 'Infinity', '1e300', '12 mm', '12 + 3', '2×20', '1,2'])('refuses ambiguous or invalid scalar %s without silently extracting a number', (text) => {
    expect(collectDesignAnswers(choices.questions, { width: input(text) }).errors.width).toBe('number');
  });

  it('preserves signed decimals and checks bounds without coercing negative numbers positive', () => {
    const fields = [question('offset', 'number', { minimum: -2, maximum: 2 })];
    expect(collectDesignAnswers(fields, { offset: input(' -.5 ') }).answers[0]).toMatchObject({ value: -0.5 });
    expect(collectDesignAnswers(fields, { offset: input('-3') }).errors.offset).toBe('minimum');
    expect(collectDesignAnswers(fields, { offset: input('3') }).errors.offset).toBe('maximum');
    expect(collectDesignAnswers(fields, { offset: input('9'.repeat(400)) }).errors.offset).toBe('number');
  });

  it('sends option ids rather than option labels and validates custom-entry authority and booleans', () => {
    expect(collectDesignAnswers(choices.questions, { material: { kind: 'option', option_id: 'steel' } }).answers).toEqual([{ question_id: 'material', kind: 'option', option_id: 'steel' }]);
    expect(collectDesignAnswers(choices.questions, { material: { kind: 'option', option_id: 'S235' } }).errors.material).toBe('option');
    expect(collectDesignAnswers([question('fixed', 'string', { allow_custom: false })], { fixed: input('custom') }).errors.fixed).toBe('custom');
    expect(collectDesignAnswers(choices.questions, { coat: input('0') }).errors.coat).toBe('boolean');
  });

  it('keeps explicit edits and raw free text with recommendations or delegation', () => {
    const edited = draft({ values: { width: input('32') }, freeText: '  Make it lighter.\nChoose the rest.  ' });
    for (const action of ['accept_recommended', 'delegate_remaining', 'customize'] as const) {
      const body = prepareDesignChoice(choices, edited, action, () => 'request');
      expect(body).toMatchObject({ action, answers: [{ question_id: 'width', kind: 'value', value: 32 }], free_text: edited.freeText, design_ref: choices.design_ref });
    }
    expect(prepareDesignChoice(choices, draft({ freeText: 'Choose a lighter design' }), 'customize', () => 'request')?.answers).toEqual([]);
    expect(prepareDesignChoice(choices, draft({ freeText: 'x'.repeat(DESIGN_TEXT_LIMIT + 1) }), 'delegate_remaining', () => 'request')).toBeNull();
    expect(collectDesignAnswers(choices.questions, { material: input('x'.repeat(DESIGN_VALUE_LIMIT + 1)) }).errors.material).toBe('length');
  });

  it('keeps authority on the server projection, including retry attempts', () => {
    const attemptedBody = prepareDesignChoice(choices, draft(), 'delegate_remaining', () => 'request')!;
    expect(prepareDesignChoice({ ...choices, can_answer: false }, draft({ attemptedBody }), 'delegate_remaining', () => 'new')).toBeNull();
    expect(prepareDesignChoice({ ...choices, allowed_actions: ['customize'] }, draft(), 'accept_recommended', () => 'new')).toBeNull();
    expect(prepareDesignChoice({ ...choices, question_set_id: 'other' }, draft({ attemptedBody }), 'delegate_remaining', () => 'new')).toBeNull();
  });

  it('treats server question ids as data even when they match object property names', () => {
    expect(collectDesignAnswers([question('constructor')], {}).answers).toEqual([]);
    expect(collectDesignAnswers([question('__proto__')], { ['__proto__']: input('invalid') }).errors.__proto__).toBe('number');
  });
});

describe('durable design choice attempts', () => {
  const storage = () => {
    const map = new Map<string, string>();
    return { getItem: (key: string) => map.get(key) ?? null, setItem: (key: string, value: string) => { map.set(key, value); }, removeItem: (key: string) => { map.delete(key); } };
  };

  it('replays the exact body and id after provider remount or page reload', () => {
    const disk = storage(), scope = designChoiceScope('conversation', 'op', choices);
    const first = createDesignChoiceDrafts(disk, 'alice');
    const original = draft({ values: { width: input('32') }, freeText: 'leave the rest to the Agent' });
    const attemptedBody = prepareDesignChoice(choices, original, 'delegate_remaining', () => 'request')!;
    first.write(scope, { ...original, attemptedBody });
    const restored = createDesignChoiceDrafts(disk, 'alice').read(scope, choices);
    expect(restored).toEqual({ ...original, attemptedBody });
    const newId = vi.fn(() => 'wrong');
    expect(prepareDesignChoice(choices, restored, 'delegate_remaining', newId)).toEqual(attemptedBody);
    expect(newId).not.toHaveBeenCalled();
    expect(createDesignChoiceDrafts(disk, 'bob').read(scope, choices)).toEqual(emptyDesignDraft());
    expect(first.read(designChoiceScope('different-conversation', 'op', choices), choices)).toEqual(emptyDesignDraft());
    expect(first.read(designChoiceScope('conversation', 'different-op', choices), choices)).toEqual(emptyDesignDraft());
    const next = { ...choices, design_ref: { ...choices.design_ref, version_id: 'version-2', version: 2 } };
    expect(first.read(designChoiceScope('conversation', 'op', next), next)).toEqual(emptyDesignDraft());
  });

  it('does not restore malformed, foreign or duplicate-answer attempts', () => {
    const attemptedBody = prepareDesignChoice(choices, draft({ values: { width: input('10') } }), 'customize', () => 'request')!;
    expect(parseDesignDraft('{broken', choices)).toEqual(emptyDesignDraft());
    for (const bad of [
      { ...attemptedBody, design_ref: { ...choices.design_ref, sha256: 'b'.repeat(64) } },
      { ...attemptedBody, question_set_id: 'other' },
      { ...attemptedBody, answers: [...attemptedBody.answers, ...attemptedBody.answers] },
      { ...attemptedBody, free_text: null },
      { ...attemptedBody, answers: [{ question_id: 'coat', kind: 'value', value: 'false' }] },
    ]) expect(parseDesignDraft(JSON.stringify(draft({ attemptedBody: bad as typeof attemptedBody })), choices).attemptedBody).toBeNull();
  });

  it('uses answered identity to reconcile a receipt before or after the new plan exists', () => {
    const attemptedBody = prepareDesignChoice(choices, draft(), 'delegate_remaining', () => 'request')!;
    const receipt: DesignChoiceReceipt = { client_request_id: 'request', question_set_id: choices.question_set_id, answered_design_ref: choices.design_ref, design_ref: null, action: 'delegate_remaining', resume_operation_id: 'wake' };
    expect(designReceiptMatches(attemptedBody, receipt)).toBe(true);
    expect(designReceiptMatches(attemptedBody, { ...receipt, design_ref: { ...choices.design_ref, version_id: 'new', version: 2 } })).toBe(true);
    expect(designReceiptMatches(attemptedBody, { ...receipt, answered_design_ref: { ...choices.design_ref, version: 2 } })).toBe(false);
    expect(designReceiptMatches(attemptedBody, { ...receipt, client_request_id: 'another' })).toBe(false);
    expect(designReceiptMatches(attemptedBody, { ...receipt, question_set_id: 'another' })).toBe(false);
  });

  it('retains drafts across remounts when storage fails and clears acknowledged bodies', () => {
    const disk = { getItem: () => { throw Error('disabled'); }, setItem: () => { throw Error('disabled'); }, removeItem: () => { throw Error('disabled'); } };
    const drafts = createDesignChoiceDrafts(disk, 'alice');
    const original = draft({ values: { coat: input('false') } });
    drafts.write('scope', original);
    expect(drafts.persistent).toBe(false);
    expect(drafts.read('scope', choices)).toEqual(original);
    drafts.remove('scope');
    expect(drafts.read('scope', choices)).toEqual(emptyDesignDraft());
  });

  it('posts the exact bound design body to its additive endpoint', async () => {
    const result = { id: 'op', status: 'succeeded' };
    const fetcher = vi.fn(async () => new Response(JSON.stringify(result), { headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetcher);
    const body = prepareDesignChoice(choices, draft({ freeText: '  Keep this text.  ' }), 'delegate_remaining', () => 'request')!;
    await expect(answerAiDesignChoice('op', body)).resolves.toEqual(result);
    const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/ai\/operations\/op\/design-choice$/);
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual(body);
  });
});

describe('the adopted-mode form (11-27-ux-first-minutes D, design §6.2, §6.3)', () => {
  const adopted = {
    ref: choices.design_ref, question_set_id: choices.question_set_id, title: 'Fixture', summary: '',
    questions: [{ ...choices.questions[0], current: 40 }, { ...choices.questions[1], current: false }, { ...choices.questions[2], current: 'S235' }],
  };
  const root = {
    text: '做一个支架，底板厚度 10 mm', target: { key: 'target', object_id: 'rev-t' }, requested_execution_policy: 'turbo', model_config_id: 'model-1',
    references: [{ key: 'bound', object_id: 'rev-1' }, { key: 'part', object_id: 'part-2' }, { key: 'loose', object_id: 'rev-9' }],
    scope: { reuse: [{ binding: 'exact', revision_id: 'rev-1', part_id: 'part-1' }, { binding: 'exact', revision_id: null, part_id: 'part-2' },
      { binding: 'failed', revision_id: 'rev-9', part_id: null }] },
  } as unknown as AiOperation['request'];

  it('keys its drafts by the design version, never by a waiting card\'s scope', () => {
    expect(adoptedDesignScope('conversation', 'version-1')).toBe('adopted.conversation.version-1');
    expect(adoptedDesignScope('conversation', 'version-1')).not.toBe(designChoiceScope('conversation', 'op', choices));
    expect(adoptedDesignScope('conversation', 'version-2')).not.toBe(adoptedDesignScope('conversation', 'version-1'));
  });

  it('shows the value the design used: the option holding it, else its text; nothing without one', () => {
    expect(adopted.questions.map(currentDesignInput)).toEqual([input('40'), input('false'), { kind: 'option', option_id: 'steel' }]);
    expect(currentDesignInput({ ...adopted.questions[0], current: null })).toBeNull();
    expect(currentDesignInput({ ...adopted.questions[0], current: 7, allow_custom: false })).toBeNull();
    expect(shownDesignInputs(adopted.questions, { width: input('55') })).toEqual({ width: input('55'), coat: input('false'), material: { kind: 'option', option_id: 'steel' } });
  });

  it('sends only the values that differ from the design, each typed; an invalid one is an error', () => {
    expect(changedDesignAnswers(adopted.questions, {})).toEqual({ changes: [], errors: {} });
    expect(changedDesignAnswers(adopted.questions, { width: input('40.0'), coat: input('false') }).changes).toEqual([]);
    expect(changedDesignAnswers(adopted.questions, { width: input('55'), coat: input('true') }).changes).toEqual([
      { label: 'width', value: 55, unit: 'mm', answer: { question_id: 'width', kind: 'value', value: 55 } },
      { label: 'coat', value: true, unit: null, answer: { question_id: 'coat', kind: 'value', value: true } }]);
    expect(changedDesignAnswers(adopted.questions, { width: input('-1') }).errors).toEqual({ width: 'minimum' });
  });

  it('writes the change-only text in the language of the request\'s own words', () => {
    expect(designApplyText('做一个支架', [{ label: '底板厚度', value: 15, unit: 'mm' }])).toBe('将底板厚度改为15 mm');
    expect(designApplyText('A boss flange', [{ label: 'boss outer diameter', value: 72, unit: 'mm' }])).toBe('Change boss outer diameter to 72 mm');
    expect(designApplyText('做一个支架', [{ label: '底板厚度', value: 15, unit: 'mm' }, { label: '喷涂', value: false, unit: null }]))
      .toBe('将底板厚度改为15 mm；将喷涂改为否');
    expect(designApplyText('A plate', [{ label: 'Width', value: 55, unit: 'mm' }, { label: 'Material', value: 'S355', unit: null }]))
      .toBe('Change Width to 55 mm; Change Material to S355');
  });

  it('builds a NEW request with no target, only the exactly bound references and the typed answers of that version', () => {
    const answers = [{ question_id: 'width', kind: 'value' as const, value: 55 }];
    expect(designAnswersBody(root, adopted, answers, '将width改为55 mm', 'request')).toEqual({
      client_request_id: 'request', text: '将width改为55 mm', operation: 'auto', target_key: null, reference_keys: ['bound', 'part'],
      auto_references: false, model_config_id: 'model-1', execution_policy: 'turbo',
      design_answers: { design_ref: choices.design_ref, question_set_id: 'question-set-1', answers },
    });
    const parameters = designAnswersBody({ ...root, scope: null, model_config_id: null, requested_execution_policy: null } as unknown as AiOperation['request'],
      adopted, [{ parameter_key: 'base_height', value: 15 }], 'Change Base height to 15 mm', 'request-2');
    expect(parameters).toEqual({ client_request_id: 'request-2', text: 'Change Base height to 15 mm', operation: 'auto', target_key: null,
      reference_keys: [], auto_references: false,
      design_answers: { design_ref: choices.design_ref, question_set_id: null, answers: [{ parameter_key: 'base_height', value: 15 }] } });
  });
});

describe('the parameter panel edits and refusals (11-27-ux-first-minutes E, AC22)', () => {
  const bt = { index: 2, key: 'bt', label: 'Plate thickness', value: 10, unit: 'mm', min: 5, max: 30, drives: 3, moves_parts: true, check: 'not_checked' as const };
  const text = (value: string) => ({ kind: 'value' as const, text: value });

  it('keys drafts by version apart from the adopted-mode form', () => {
    expect(parameterDraftScope('c 1', 'v1')).toBe('parameters.c%201.v1');
    expect(parameterDraftScope('c', 'v1')).not.toBe(adoptedDesignScope('c', 'v1'));
  });

  it('sends a typed answer only for a number inside the bounds that differs from the design', () => {
    expect(changedParameters([bt], {})).toEqual({ changes: [], errors: {} });
    expect(changedParameters([bt], { bt: text('10.0') }).changes).toEqual([]);
    expect(changedParameters([bt], { bt: text('15') }).changes).toEqual([
      { label: 'Plate thickness', value: 15, unit: 'mm', answer: { parameter_key: 'bt', value: 15 } }]);
    expect(changedParameters([bt], { bt: text('31') }).errors).toEqual({ bt: 'bounds' });
    expect(changedParameters([bt], { bt: text('') }).errors).toEqual({ bt: 'number' });
    expect(changedParameters([{ ...bt, min: null, max: null }], { bt: text('-4') }).changes[0].value).toBe(-4);
  });

  it('says how the newest ended request that answered the version failed to apply it: refused, or not applied (R17-12)', () => {
    const error = { code: 'invalid_design_plan', message: 'refused', details: {} };
    const step = (status: 'ok' | 'failed', tool = 'plan_design') => ({ index: 0, tool, title: '', args: {}, status, message: '',
      refs: {}, started_at: '', finished_at: '', error: status === 'failed' ? error : null });
    const op = (id: string, patch: Record<string, unknown>) => ({ id, kind: 'ask', status: 'succeeded', created_at: '2026-11-28T10:00:00Z',
      request: { runtime: 'orchestrator', root_op_id: 'edit' }, result: { kind: 'orchestrator', steps: [] }, error: null, ...patch }) as unknown as AiOperation;
    const answered = { design_ref: choices.design_ref, body_sha256: 'x', overrides: [
      { field_path: ['parameters', 2, 'value'], value: 15, unit: 'mm', key: 'bt', label: 'Plate thickness', parameter_key: 'bt' }] };
    const edit = op('edit', { request: { runtime: 'orchestrator', root_op_id: 'edit', design_answers: answered },
      result: { kind: 'orchestrator', steps: [step('failed')] } });
    const v2 = { ref: { ...choices.design_ref, version_id: 'version-2', version: 2 } };
    expect(isRequestRoot(edit)).toBe(true);
    // (iii) a refused design step
    expect(parameterOutcome([edit], 'version-1')).toEqual({ kind: 'refused', requestId: 'edit', error, tried: { bt: 15 } });
    expect(parameterOutcome([edit], 'version-2')).toBeNull();
    // (iv) a later turn of the request saved a design: its root carries the new version
    const later = op('wake', { created_at: '2026-11-28T10:01:00Z', result: { kind: 'orchestrator', steps: [step('ok')] } });
    const saved = { ...edit, result: { ...edit.result!, design_plan: v2 } } as unknown as AiOperation;
    expect(parameterOutcome([saved, later], 'version-1')).toBeNull();
    // (v) still running
    expect(parameterOutcome([{ ...edit, status: 'running' }], 'version-1')).toBeNull();
    // (i) R17-12 replayed: served by modify_model on one part, succeeded, no design saved
    const modified = op('edit', { request: edit.request, result: { kind: 'orchestrator', steps: [step('ok', 'modify_model')] } });
    expect(parameterOutcome([modified], 'version-1')).toEqual({ kind: 'not_applied', requestId: 'edit', code: null, tried: { bt: 15 } });
    // (ii) the server ended it failed: design_answers_not_applied
    const failed = { ...modified, status: 'failed', error: { code: 'design_answers_not_applied', message: 'not applied' } } as AiOperation;
    expect(parameterOutcome([failed], 'version-1')).toEqual({ kind: 'not_applied', requestId: 'edit', code: 'design_answers_not_applied',
      tried: { bt: 15 } });
    // (vi) an older request that applied nothing, then a newer one that applied its revision
    const newer = op('edit-2', { created_at: '2026-11-28T10:05:00Z', request: { ...edit.request, root_op_id: 'edit-2' },
      result: { kind: 'orchestrator', steps: [step('ok')], design_plan: v2 } });
    expect(parameterOutcome([failed, newer], 'version-1')).toBeNull();
  });

  it('names each value a refused revision changed but the Apply did not send, by its owner, never a key or a path (RF-4)', () => {
    const issue = (field_path: unknown[], owner: Record<string, string>, value: unknown, actual: unknown) => ({ code: 'design_change_not_sent',
      message: 'this request sends only Shaft spacing = 60 mm; …', details: { field_path, ...owner, value, actual } });
    const gear = { label: 'Wheel', item: 'Wheel envelope' };
    // the P3 mirror's refusal (ux-fix): the wheel's teeth carried from an earlier message, and its gear's size with them;
    // the server stores the error's details as JSON text
    const error = { code: 'invalid_design_plan', message: 'the revision changes 7 value(s)', details: JSON.stringify({ problems: '…', issues: [
      issue(['part_requirements', 'D-06', 0, 'size', 0], gear, 99.86, 83.84),
      issue(['parameters', 2, 'value'], { label: 'Wheel teeth', unit: 'teeth' }, 48.0, 40.0),
      issue(['part_requirements', 'D-06', 0, 'min', 0], gear, -49.93, -41.92),
      issue(['part_requirements', 'D-06', 1, 'outer', 'points'], { label: 'Wheel', item: 'Gear profile' }, [[45.49, 0.68]], [[37.49, 0.65]]),
      issue(['part_requirements', 'D-01', 0, 'size', 2], { label: 'Base plate', item: 'Envelope' }, 10, 12.0000000004),
      issue(['bindings', 4], { label: 'Bearing block', item: 'Bores' }, 'spacing/2', null),
      issue(['bindings', 5], { label: 'Bearing block', item: 'Bores' }, '-spacing/2', '-spacing'),
      issue(['hard_constraints', 1], { label: 'Bearing block count' }, { label: 'Bearing block count', value: 2 }, null),
      issue(['title'], {}, 'Gearbox', 'Gearbox, 40 teeth'),
      { code: 'design_static_conflict', message: 'not this kind', details: {} }] }) };
    expect(notSentChanges(error)).toEqual({ truncated: false, changes: [
      { kind: 'value', label: 'Wheel teeth', item: null, carried: '40 teeth', current: '48 teeth', n: 1 },  // the parameter first
      { kind: 'count', label: 'Wheel', item: null, carried: null, current: null, n: 3 },  // one part's values counted
      { kind: 'value', label: 'Base plate', item: 'Envelope', carried: '12', current: '10', n: 1 },  // one plain value: both
      { kind: 'binding', label: 'Bearing block', item: 'Bores', carried: null, current: null, n: 2 },
      { kind: 'constraint', label: 'Bearing block count', item: null, carried: null, current: null, n: 1 },
      { kind: 'value', label: null, item: null, carried: 'Gearbox, 40 teeth', current: 'Gearbox', n: 1 },  // no named owner
    ] });
    expect(JSON.stringify(notSentChanges(error))).not.toMatch(/D-06|parameters|field_path|spacing/);
    // details as an object, the server's truncation, an unsent parameter whose value is no plain one
    expect(notSentChanges({ details: { issues_truncated: true, issues: [issue(['parameters', 0, 'value'], { label: 'Teeth' }, [1], 2)] } }))
      .toEqual({ truncated: true, changes: [{ kind: 'count', label: 'Teeth', item: null, carried: null, current: null, n: 1 }] });
    // a parameter's bound or label changed (Gate GC2): counted, never read as its value ("Teeth: carried 200, now 100")
    expect(notSentChanges({ details: { issues: [
      issue(['parameters', 2, 'max'], { label: 'Wheel teeth', unit: 'teeth' }, 100, 200),
      issue(['parameters', 2, 'label'], { label: 'Wheel teeth', unit: 'teeth' }, 'Wheel teeth', 'Teeth'),
      issue(['parameters', 2], { label: 'Wheel teeth', unit: 'teeth' }, 48, 40)] } }))
      .toEqual({ truncated: false, changes: [0, 1, 2].map(() => ({ kind: 'count', label: 'Wheel teeth', item: null, carried: null,
        current: null, n: 1 })) });
    // any other refusal is DesignValidationFailure's
    expect(notSentChanges({ details: { issues: [{ code: 'design_constraint_mismatch', details: {} }] } })).toBeNull();
    for (const details of [undefined, null, '{not json', 'x'.repeat(30000), [], { issues: 'none' }]) expect(notSentChanges({ details })).toBeNull();
    expect(notSentChanges(null)).toBeNull();
  });
});
