import { AI_TERMINAL, orchestratorResult, type AiOperation, type AiRef, type AiSendBody, type DesignAnswer, type DesignAnswersBody, type DesignChoiceAction, type DesignChoiceBody, type DesignChoiceQuestion, type DesignChoiceReceipt, type DesignPlanParameter, type DesignPlanSummary, type DesignQuestion, type DesignRef, type DesignValue, type OrchestratorStep } from '../../api/assistant';
import { parseDimNumber } from '../../domain/format';
import type { DraftStorage } from './drafts';

export const DESIGN_TEXT_LIMIT = 4000;
export const DESIGN_VALUE_LIMIT = 1000;
export type DesignInput = { kind: 'option'; option_id: string } | { kind: 'value'; text: string };
export interface DesignChoiceDraft {
  values: Record<string, DesignInput>;
  freeText: string;
  attemptedBody: DesignChoiceBody | null;
}
export type DesignInputError = 'number' | 'minimum' | 'maximum' | 'boolean' | 'option' | 'custom' | 'length';
export const emptyDesignDraft = (): DesignChoiceDraft => ({ values: {}, freeText: '', attemptedBody: null });

export function sameDesignRef(a: DesignRef, b: DesignRef): boolean {
  return a.schema_version === b.schema_version && a.plan_id === b.plan_id && a.version_id === b.version_id && a.version === b.version && a.sha256 === b.sha256;
}

/** A new question, version, owner or conversation gets an entirely separate form. */
export function designChoiceScope(conversationId: string, operationId: string, question: Pick<DesignChoiceQuestion, 'design_ref' | 'question_set_id'>): string {
  const ref = question.design_ref;
  return [conversationId, operationId, ref.schema_version, ref.plan_id, ref.version_id, ref.version, ref.sha256, question.question_set_id].map((part) => encodeURIComponent(String(part))).join('.');
}

/** Scalar fields use plain decimal syntax; dimension parsing must not drop a minus or a later qualifier. */
function designNumber(text: string): number | null {
  const trimmed = text.trim();
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(trimmed)) return null;
  const magnitude = parseDimNumber(trimmed.replace(/^[+-]/, ''));
  return magnitude === null ? null : trimmed.startsWith('-') ? -magnitude : magnitude;
}

/** Empty answers remain absent; zero and false are real user values. Recommendations are never fabricated answers. */
export function collectDesignAnswers(questions: readonly DesignQuestion[], values: DesignChoiceDraft['values']): { answers: DesignAnswer[]; errors: Record<string, DesignInputError> } {
  const answers: DesignAnswer[] = [];
  const errors: Record<string, DesignInputError> = Object.create(null);
  for (const q of questions) {
    const input = Object.hasOwn(values, q.id) ? values[q.id] : undefined;
    if (!input) continue;
    if (input.kind === 'option') {
      if (q.options.some((option) => option.id === input.option_id)) answers.push({ question_id: q.id, kind: 'option', option_id: input.option_id });
      else errors[q.id] = 'option';
      continue;
    }
    if (!input.text.trim()) continue;
    if (!q.allow_custom) { errors[q.id] = 'custom'; continue; }
    let value: string | number | boolean = input.text;
    if (q.input_kind === 'number') {
      const number = designNumber(value);
      if (number === null) { errors[q.id] = 'number'; continue; }
      if (q.minimum !== null && number < q.minimum) { errors[q.id] = 'minimum'; continue; }
      if (q.maximum !== null && number > q.maximum) { errors[q.id] = 'maximum'; continue; }
      value = number;
    } else if (q.input_kind === 'boolean') {
      value = value.trim();
      if (value !== 'true' && value !== 'false') { errors[q.id] = 'boolean'; continue; }
      value = value === 'true';
    } else if (value.length > DESIGN_VALUE_LIMIT) {
      errors[q.id] = 'length'; continue;
    }
    answers.push({ question_id: q.id, kind: 'value', value });
  }
  return { answers, errors };
}

/** Once attempted, replay that exact body until the server acknowledges or definitively rejects it. */
export function prepareDesignChoice(question: DesignChoiceQuestion, draft: DesignChoiceDraft, action: DesignChoiceAction, newId: () => string): DesignChoiceBody | null {
  if (!question.can_answer || !question.allowed_actions.includes(action)) return null;
  if (draft.attemptedBody) {
    const body = draft.attemptedBody;
    return body.question_set_id === question.question_set_id && sameDesignRef(body.design_ref, question.design_ref) && question.allowed_actions.includes(body.action) ? body : null;
  }
  const { answers, errors } = collectDesignAnswers(question.questions, draft.values);
  const freeText = draft.freeText;
  if (Object.keys(errors).length || freeText.length > DESIGN_TEXT_LIMIT || (action === 'customize' && !answers.length && !freeText.trim())) return null;
  return { client_request_id: newId(), design_ref: { ...question.design_ref }, question_set_id: question.question_set_id, action, answers, ...(freeText ? { free_text: freeText } : {}) };
}

export function designReceiptMatches(body: DesignChoiceBody | null, receipt: DesignChoiceReceipt | null | undefined): boolean {
  return !!body && !!receipt && receipt.client_request_id === body.client_request_id && receipt.question_set_id === body.question_set_id && receipt.action === body.action && sameDesignRef(receipt.answered_design_ref, body.design_ref);
}

// --- 11-27-ux-first-minutes D (design §6.2, §6.3): the adopted-mode form of an ended request's design ---

/** What the adopted-mode form reads of a design summary: its exact version, question set and questions with `current`. */
export type AdoptedDesign = Pick<DesignPlanSummary, 'ref' | 'question_set_id' | 'questions' | 'title' | 'summary'>;
type AdoptedQuestion = AdoptedDesign['questions'][number];

/** Adopted-mode drafts are keyed by the design version alone: a waiting card's scope never shares one (no leak). */
export function adoptedDesignScope(conversationId: string, versionId: string): string {
  return ['adopted', conversationId, versionId].map((part) => encodeURIComponent(part)).join('.');
}

/** The question set as the drafts store parses it (values only: an adopted-mode form keeps no attempted body). */
export function adoptedDesignQuestion(design: AdoptedDesign): DesignChoiceQuestion {
  return { kind: 'design_choice', design_ref: design.ref, question_set_id: design.question_set_id ?? '', title: design.title,
    description: design.summary, questions: design.questions, can_answer: false, allowed_actions: [], last_response: null };
}

/** The input showing the value the design used at a question's field: the option holding it, else its text (a question
 * without custom values and no such option, or no current value: nothing). */
export function currentDesignInput(q: AdoptedQuestion): DesignInput | null {
  if (q.current === undefined || q.current === null) return null;
  const option = q.options.find((o) => o.value === q.current);
  if (option) return { kind: 'option', option_id: option.id };
  return q.allow_custom ? { kind: 'value', text: String(q.current) } : null;
}

/** What each input shows: the person's edit, else the design's current value. */
export function shownDesignInputs(questions: readonly AdoptedQuestion[], values: DesignChoiceDraft['values']): DesignChoiceDraft['values'] {
  const shown: DesignChoiceDraft['values'] = Object.create(null);
  for (const q of questions) {
    const input = Object.hasOwn(values, q.id) ? values[q.id] : currentDesignInput(q);
    if (input) shown[q.id] = input;
  }
  return shown;
}

export interface DesignChange { label: string; value: DesignValue; unit: string | null; answer: DesignAnswersBody['answers'][number] }

/** The adopted-mode edits: each question whose shown value is valid and differs from the design's current one, as a
 * typed answer with what it changes to. An input left as the design had it sends nothing. */
export function changedDesignAnswers(questions: readonly AdoptedQuestion[], values: DesignChoiceDraft['values']): { changes: DesignChange[]; errors: Record<string, DesignInputError> } {
  const { answers, errors } = collectDesignAnswers(questions, shownDesignInputs(questions, values));
  const changes: DesignChange[] = [];
  for (const answer of answers) {
    const q = questions.find((item) => item.id === answer.question_id)!;
    const value = answer.kind === 'option' ? q.options.find((o) => o.id === answer.option_id)!.value : answer.value;
    if (value !== q.current) changes.push({ label: q.label, value, unit: q.unit, answer });
  }
  return { changes, errors };
}

/** As ScopeCard's switch line: the request's own words decide the language of the text a change adds. */
const CJK = /[㐀-鿿]/;

/** The change-only text of an Apply, in the language of the request's own words (design §6.2): "将{label}改为{value}
 * {unit}" / "Change {label} to {value} {unit}", joined with "；" / "; ". The server reads no statement in a clause that
 * states exactly one of the typed answers (`design_spec._without_answers`: a label such as "齿宽1" or "材料" is no size
 * or material of its own); the original words stay quotable through the design's lineage. */
export function designApplyText(original: string, changes: readonly Pick<DesignChange, 'label' | 'value' | 'unit'>[]): string {
  const zh = CJK.test(original);
  return changes.map(({ label, value, unit }) => {
    const shown = typeof value === 'boolean' ? (zh ? (value ? '是' : '否') : (value ? 'yes' : 'no')) : String(value);
    const said = `${shown}${unit ? ` ${unit}` : ''}`;
    return zh ? `将${label}改为${said}` : `Change ${label} to ${said}`;
  }).join(zh ? '；' : '; ');
}

interface FrozenRequest {
  text: string; references?: AiRef[]; model_config_id?: string | null; requested_execution_policy?: 'standard' | 'turbo' | null;
  scope?: { reuse?: { binding?: string; part_id?: string | null; revision_id?: string | null }[] } | null;
}

/** The NEW request an Apply sends (design §6.2), built like `ScopeCard.switchBody` from the design's root request: no
 * target, only the references its scope bound exactly (the design's own sources; any other reference would take the
 * request off the design path), `auto_references: false`, its explicit policy and model; the change-only text; the
 * typed answers for that exact version. */
export function designAnswersBody(request: AiOperation['request'], design: AdoptedDesign, answers: DesignAnswersBody['answers'], text: string, requestId: string): AiSendBody {
  const r = request as unknown as FrozenRequest;
  const bound = new Set((r.scope?.reuse ?? []).filter((b) => b.binding === 'exact').flatMap((b) => [b.revision_id, b.part_id]).filter(Boolean));
  return {
    client_request_id: requestId, text, operation: 'auto', target_key: null,
    reference_keys: [...new Set((r.references ?? []).filter((ref) => bound.has(ref.object_id)).map((ref) => ref.key))],
    auto_references: false,
    ...(r.model_config_id ? { model_config_id: r.model_config_id } : {}),
    ...(r.requested_execution_policy ? { execution_policy: r.requested_execution_policy } : {}),
    design_answers: { design_ref: { ...design.ref }, question_set_id: answers.some((a) => 'question_id' in a) ? design.question_set_id ?? null : null, answers },
  };
}

// --- 11-27-ux-first-minutes E (design §7.2): the parameter panel's drafts, edits and refused revisions ---

/** The person's own request: its root (a turn or a sub-agent names another root). */
export function isRequestRoot(op: AiOperation): boolean {
  return op.request.root_op_id ? op.request.root_op_id === op.id : op.request.trigger?.type === 'request';
}

/** Parameter drafts are keyed by the design version alone, apart from the adopted-mode form's scope (no leak). */
export function parameterDraftScope(conversationId: string, versionId: string): string {
  return ['parameters', conversationId, versionId].map((part) => encodeURIComponent(part)).join('.');
}

/** The parameters as the drafts store parses a draft: one custom number "question" per parameter, by its key. */
export function parameterQuestion(design: Pick<DesignPlanSummary, 'ref' | 'title' | 'summary'>, parameters: readonly DesignPlanParameter[]): DesignChoiceQuestion {
  return { kind: 'design_choice', design_ref: design.ref, question_set_id: '', title: design.title, description: design.summary,
    questions: parameters.map((p) => ({ id: p.key, key: p.key, label: p.label, description: '', input_kind: 'number' as const,
      unit: p.unit || null, minimum: p.min, maximum: p.max, options: [], recommended: null, allow_custom: true, required: false })),
    can_answer: false, allowed_actions: [], last_response: null };
}

export type ParameterError = 'number' | 'bounds';

/** What a parameter's input shows: the person's text, else the design's value. */
export function parameterText(p: Pick<DesignPlanParameter, 'key' | 'value'>, values: DesignChoiceDraft['values']): string {
  const input = Object.hasOwn(values, p.key) ? values[p.key] : undefined;
  return input?.kind === 'value' ? input.text : String(p.value);
}

/** The panel's edits: each edited parameter whose text is a number inside its min / max and differs from the design's
 * value, as a typed `{parameter_key, value}` answer (the server pins it on the plan's `["parameters", index, "value"]`).
 * A text that is no number, or one outside the bounds, is an error: refused inline, never sent. */
export function changedParameters(parameters: readonly DesignPlanParameter[], values: DesignChoiceDraft['values']): { changes: DesignChange[]; errors: Record<string, ParameterError> } {
  const changes: DesignChange[] = [];
  const errors: Record<string, ParameterError> = Object.create(null);
  for (const p of parameters) {
    if (!Object.hasOwn(values, p.key)) continue;
    const value = designNumber(parameterText(p, values));
    if (value === null) { errors[p.key] = 'number'; continue; }
    if ((p.min !== null && value < p.min) || (p.max !== null && value > p.max)) { errors[p.key] = 'bounds'; continue; }
    if (value !== p.value) changes.push({ label: p.label, value, unit: p.unit || null, answer: { parameter_key: p.key, value } });
  }
  return { changes, errors };
}

/** How the newest request that sent typed answers to a design version ended, when it did not apply them: `refused`, its
 * last design step refused (a `plan_design` step failed with `invalid_design_plan` and no later one saved: the failed
 * constraint or check, `DesignValidationFailure`), or `not_applied`, no revision saved at all (R17-12: it failed with
 * `design_answers_not_applied`, or an older server let it end on another path); `code` is its error code. Both carry the
 * parameter values it tried, by key. */
export type ParameterOutcome =
  | { kind: 'refused'; requestId: string; error: NonNullable<OrchestratorStep['error']>; tried: Record<string, number> }
  | { kind: 'not_applied'; requestId: string; code: string | null; tried: Record<string, number> };

const createdAt = (op: AiOperation) => Date.parse(op.created_at) || 0;

/** The outcome of the newest request root whose frozen `design_answers` answered `versionId`, once it ended. Null when
 * there is none, it still runs, or it saved another design version (its own journey's panel shows the applied values). */
export function parameterOutcome(operations: readonly AiOperation[], versionId: string): ParameterOutcome | null {
  let request: AiOperation | null = null;
  for (const op of operations) {
    if (!isRequestRoot(op) || op.request.design_answers?.design_ref?.version_id !== versionId) continue;
    if (!request || createdAt(op) > createdAt(request) || (createdAt(op) === createdAt(request) && op.id > request.id)) request = op;
  }
  if (!request || !AI_TERMINAL.has(request.status)) return null;
  const saved = request.result?.design_plan?.ref?.version_id;
  if (saved && saved !== versionId) return null;
  const root = request.id;
  const turns = operations.filter((op) => op.id === root || op.request.root_op_id === root)
    .sort((a, b) => createdAt(a) - createdAt(b) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  let error: NonNullable<OrchestratorStep['error']> | null = null;
  for (const turn of turns) {
    for (const step of orchestratorResult(turn)?.steps ?? []) {
      if (step.tool !== 'plan_design') continue;
      if (step.status === 'ok') error = null;
      else if (step.status === 'failed' && step.error?.code === 'invalid_design_plan') error = step.error;
    }
  }
  const tried: Record<string, number> = {};
  for (const o of request.request.design_answers?.overrides ?? []) {
    if (o.parameter_key && typeof o.value === 'number') tried[o.parameter_key] = o.value;
  }
  return error ? { kind: 'refused', requestId: root, error, tried }
    : { kind: 'not_applied', requestId: root, code: request.error?.code ?? null, tried };
}

/** RF-4: one line of a refused Apply revision that changed values the Apply did not send (server
 * `design_answers.exceeded`: issues `design_change_not_sent`, details `{field_path, label?, item?, unit?, value, actual}`),
 * in the design's own words: whose value it is (`label`: a parameter's label or a part's name; `item`: the requirement
 * within that part), and for one value what the revision carried and what the current design holds. `kind`: `value`
 * (one plain value), `count` (`n` values of one owner, or a value that is no plain one), `binding` (how `n` of its
 * values follow the dimensions), `constraint` (a stated requirement changed, added or dropped). */
export interface NotSentChange {
  kind: 'value' | 'count' | 'binding' | 'constraint';
  label: string | null;
  item: string | null;
  carried: string | null;
  current: string | null;
  n: number;
}

const MAX_NOT_SENT_DETAILS = 24000;

function jsonObject(value: unknown): Record<string, unknown> | null {
  if (typeof value !== 'string') return object(value);
  if (value.length > MAX_NOT_SENT_DETAILS) return null;
  try { return object(JSON.parse(value)); } catch { return null; }
}

function plainText(value: unknown, max = 80): string | null {
  if (typeof value !== 'string') return null;
  const line = value.replace(/[\u0000-\u001f\u007f]+/g, ' ').trim();
  return line ? (line.length > max ? `${line.slice(0, max)}…` : line) : null;
}

/** A plain value as the panel shows it (a number with its unit, a short text), else null: a list or a record is
 * counted, never printed. */
function plainValue(value: unknown, unit: string | null): string | null {
  if (typeof value === 'number' && Number.isFinite(value)) return `${Math.round(value * 1e6) / 1e6}${unit ? ` ${unit}` : ''}`;
  if (typeof value === 'boolean') return String(value);
  return plainText(value);
}

/** The refusal's `design_change_not_sent` issues as the panel names them (RF-4): an unsent parameter per line, first;
 * then one line per owner and kind (a part's changed values counted, one plain value shown with both values). Never a
 * key or a field path. `truncated`: the server listed only the first 12. Null when the error carries no such issue
 * (any other refusal: `DesignValidationFailure`). */
export function notSentChanges(error: { details?: unknown } | null | undefined): { changes: NotSentChange[]; truncated: boolean } | null {
  const details = jsonObject(error?.details);
  const parameters: NotSentChange[] = [];
  const groups = new Map<string, NotSentChange>();
  for (const raw of Array.isArray(details?.issues) ? details.issues.slice(0, 13) : []) {
    const issue = object(raw);
    if (issue?.code !== 'design_change_not_sent') continue;
    const d = jsonObject(issue.details) ?? {};
    const path = Array.isArray(d.field_path) ? d.field_path : [];
    const head = path[0] ?? null;
    const label = plainText(d.label), item = plainText(d.item), unit = plainText(d.unit, 16);
    const carried = plainValue(d.actual, unit), current = plainValue(d.value, unit);
    if (head === 'parameters') {
      // Only the parameter's value reads as its value line: a changed bound or label (max, min, label) is counted.
      const plain = path[2] === 'value' && carried !== null && current !== null;
      parameters.push({ kind: plain ? 'value' : 'count', label, item: null, carried: plain ? carried : null, current: plain ? current : null, n: 1 });
      continue;
    }
    const kind = head === 'bindings' ? 'binding' : head === 'hard_constraints' ? 'constraint' : 'count';
    const key = JSON.stringify([kind, label]);
    const group = groups.get(key);
    if (!group) groups.set(key, { kind, label, item, carried, current, n: 1 });
    else {
      group.n += 1;
      if (group.item !== item) group.item = null;
    }
  }
  const changes = [...parameters, ...[...groups.values()].map((g): NotSentChange => g.kind === 'count' && g.n === 1
    && g.carried !== null && g.current !== null ? { ...g, kind: 'value' } : { ...g, carried: null, current: null })];
  const omitted = details?.issues_omitted;
  const truncated = details?.issues_truncated === true || (typeof omitted === 'number' && omitted > 0);
  return changes.length ? { changes, truncated } : null;
}

function object(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

/** Local storage is untrusted. Invalid or foreign attempts must never be sent with a retained id. */
function parseAttempt(value: unknown, question: DesignChoiceQuestion): DesignChoiceBody | null {
  const body = object(value), ref = object(body?.design_ref);
  if (!body || !ref || typeof body.client_request_id !== 'string' || !body.client_request_id || body.question_set_id !== question.question_set_id
      || !sameDesignRef(ref as unknown as DesignRef, question.design_ref)
      || !['customize', 'delegate_remaining', 'accept_recommended'].includes(String(body.action))
      || !Array.isArray(body.answers) || (body.free_text !== undefined && (typeof body.free_text !== 'string' || body.free_text.length > DESIGN_TEXT_LIMIT))) return null;
  const answers: DesignAnswer[] = [];
  const seen = new Set<string>();
  for (const raw of body.answers) {
    const a = object(raw);
    if (!a || typeof a.question_id !== 'string' || seen.has(a.question_id)) return null;
    const q = question.questions.find((item) => item.id === a.question_id);
    if (!q) return null;
    if (a.kind === 'option' && typeof a.option_id === 'string' && q.options.some((option) => option.id === a.option_id)) {
      answers.push({ question_id: a.question_id, kind: 'option', option_id: a.option_id });
    } else if (a.kind === 'value' && q.allow_custom && typeof a.value === q.input_kind && (typeof a.value !== 'number' || Number.isFinite(a.value)) && (typeof a.value !== 'string' || a.value.length <= DESIGN_VALUE_LIMIT)) {
      answers.push({ question_id: a.question_id, kind: 'value', value: a.value as string | number | boolean });
    } else return null;
    seen.add(a.question_id);
  }
  return { client_request_id: body.client_request_id, design_ref: { ...question.design_ref }, question_set_id: question.question_set_id, action: body.action as DesignChoiceAction, answers, ...(typeof body.free_text === 'string' ? { free_text: body.free_text } : {}) };
}

export function parseDesignDraft(raw: string | null, question: DesignChoiceQuestion): DesignChoiceDraft {
  if (!raw) return emptyDesignDraft();
  try {
    const draft = object(JSON.parse(raw));
    if (!draft) return emptyDesignDraft();
    const source = object(draft.values), values: DesignChoiceDraft['values'] = Object.create(null);
    for (const q of question.questions) {
      const input = object(source?.[q.id]);
      if (input?.kind === 'option' && typeof input.option_id === 'string' && q.options.some((option) => option.id === input.option_id)) values[q.id] = { kind: 'option', option_id: input.option_id };
      else if (input?.kind === 'value' && q.allow_custom && typeof input.text === 'string' && input.text.length <= DESIGN_VALUE_LIMIT) values[q.id] = { kind: 'value', text: input.text };
    }
    return { values, freeText: typeof draft.freeText === 'string' && draft.freeText.length <= DESIGN_TEXT_LIMIT ? draft.freeText : '', attemptedBody: parseAttempt(draft.attemptedBody, question) };
  } catch { return emptyDesignDraft(); }
}

export interface DesignChoiceDrafts {
  readonly persistent: boolean;
  read(scope: string, question: DesignChoiceQuestion): DesignChoiceDraft;
  write(scope: string, draft: DesignChoiceDraft): void;
  remove(scope: string): void;
}

/** Provider-owned memory survives dock/full remounts; guarded persistence survives a reload. */
export function createDesignChoiceDrafts(storage: DraftStorage | null, userId: string): DesignChoiceDrafts {
  const memory = new Map<string, string>();
  const key = (scope: string) => `partroute.assistant.design.v1.${encodeURIComponent(userId)}.${scope}`;
  let persistent = !!storage;
  return {
    get persistent() { return persistent; },
    read(scope, question) {
      let raw = memory.get(scope) ?? null;
      if (!memory.has(scope)) {
        try { raw = storage?.getItem(key(scope)) ?? null; } catch { persistent = false; }
      }
      return parseDesignDraft(raw, question);
    },
    write(scope, draft) {
      const raw = JSON.stringify(draft);
      memory.set(scope, raw);
      try { storage?.setItem(key(scope), raw); } catch { persistent = false; }
    },
    remove(scope) {
      // A tombstone prevents failed storage cleanup from reviving an acknowledged request on remount.
      const empty = JSON.stringify(emptyDesignDraft());
      if (memory.get(scope) === empty) return;
      memory.set(scope, empty);
      try { storage?.removeItem(key(scope)); } catch { persistent = false; }
    },
  };
}
