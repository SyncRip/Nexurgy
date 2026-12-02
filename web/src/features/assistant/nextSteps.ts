// 11-27-ux-first-minutes F3 (design §8, AC27): up to three next steps under a succeeded request's final reply, each
// derived from that request's own records — never from the model's words. An assembly the request saved without a
// drawing package, its scope not excluding drawings, offers the assembly drawings (a NEW request with a fixed text);
// intent-coverage rows the request left not checked point to that table; a design with adjustable parameters points to
// its parameter panel. The two pointers send nothing. No chip text is written by the model, so none can be a grant (P0
// AC16). Pure: the chips' component (NextStepChips.tsx) reads the design summary and sends.
import type { AiOperation, AiScopeChoices, AiSendBody, DesignPlanSummary } from '../../api/assistant';
import type { IntentCoverageRow } from './IntentCoverage';
import type { ConversationEntry, GenerationJourney } from './journey';
import type { AiScope } from './ScopeCard';

export const MAX_NEXT_STEPS = 3;

export type NextStep =
  | { kind: 'drawings' }
  | { kind: 'unchecked'; count: number }
  | { kind: 'parameters'; count: number };

const CJK = /[㐀-鿿]/;

/** The fixed text of the drawing request, in the language of the request's own words (the main agent answers in it and
 * the server's deliverable reader reads it as drawings included). */
export const DRAWINGS_REQUEST = { zh: '出装配图纸。', en: 'Make the assembly drawings.' } as const;

/** The journey whose final reply may carry next steps: the conversation's newest request. An older request's chips
 * would act on work a later request has already moved on from. */
export function nextStepJourney(entries: readonly ConversationEntry[]): GenerationJourney | null {
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    const entry = entries[index];
    if (entry.kind === 'journey') return entry.journey;
  }
  return null;
}

/** The request ended without a failure (its journey generated a result or completed) and its root turn succeeded. */
export function requestSucceeded(journey: Pick<GenerationJourney, 'status' | 'root'>): boolean {
  return (journey.status === 'generated' || journey.status === 'complete') && journey.root.status === 'succeeded';
}

/** Whether the request's declared scope (scope/1 on its main-agent turn) excludes drawings — `deliverables.excluded`
 * of services/deliverables.py: the item's state is `excluded`. No scope excludes nothing. */
export function drawingsExcluded(root: Pick<AiOperation, 'request'>): boolean {
  const scope = (root.request as { scope?: Partial<AiScope> | null }).scope;
  return scope?.deliverables?.drawings?.state === 'excluded';
}

/** The request's newest succeeded assembly build saved an assembly revision and holds no drawing package. */
export function assemblyWithoutDrawings(operations: readonly AiOperation[]): boolean {
  const build = [...operations].reverse().find((op) => op.kind === 'assembly_create' && op.status === 'succeeded'
    && op.result?.kind === 'assembly');
  const steps = build?.result?.kind === 'assembly' ? build.result.chain?.steps ?? [] : [];
  const saved = steps.some((s) => s.value?.type === 'assembly' && !!s.value.assembly_revision_id);
  const drawn = steps.some((s) => s.value?.type === 'drawing_package' && !!s.value.package_id);
  return saved && !drawn;
}

/** The request's intent-coverage rows whose status is not checked (stored on its root turn when it ended). */
export function uncheckedRows(root: Pick<AiOperation, 'result'>): number {
  const rows = (root.result as { intent_coverage?: unknown } | null | undefined)?.intent_coverage;
  return Array.isArray(rows) ? (rows as IntentCoverageRow[]).filter((row) => row?.status === 'not_checked').length : 0;
}

/** The next steps of a request, in this order: the assembly drawings, the not-checked rows, the parameter panel; at
 * most three, none unless the request succeeded. `design`: the design the journey shows after its answer
 * (`DesignAfterBuild.afterBuildPlan`), whose panel lists `parameters`. */
export function nextSteps(journey: Pick<GenerationJourney, 'status' | 'root' | 'operations'>,
  design: Pick<DesignPlanSummary, 'parameters'> | null): NextStep[] {
  if (!requestSucceeded(journey)) return [];
  const out: NextStep[] = [];
  if (assemblyWithoutDrawings(journey.operations) && !drawingsExcluded(journey.root)) out.push({ kind: 'drawings' });
  const unchecked = uncheckedRows(journey.root);
  if (unchecked > 0) out.push({ kind: 'unchecked', count: unchecked });
  const parameters = design?.parameters?.length ?? 0;
  if (parameters > 0) out.push({ kind: 'parameters', count: parameters });
  return out.slice(0, MAX_NEXT_STEPS);
}

/** The drawing request's text: fixed, in the language of `original` (the request's own words). */
export function drawingsText(original: string): string {
  return CJK.test(original) ? DRAWINGS_REQUEST.zh : DRAWINGS_REQUEST.en;
}

interface FrozenRequest {
  text: string;
  model_config_id?: string | null;
  requested_execution_policy?: 'standard' | 'turbo' | null;
}

/** The NEW request the drawings chip sends: the fixed text, no target and no references (it continues the
 * conversation's work), `auto_references: false`, drawings included as the person's structured choice (the server
 * holds the declared scope to it), and the root request's explicit policy and model. */
export function drawingsBody(root: Pick<AiOperation, 'request'>, requestId: string): AiSendBody & { scope_choices: AiScopeChoices } {
  const r = root.request as unknown as FrozenRequest;
  return {
    client_request_id: requestId, text: drawingsText(r.text ?? ''), operation: 'auto', target_key: null, reference_keys: [],
    auto_references: false,
    ...(r.model_config_id ? { model_config_id: r.model_config_id } : {}),
    ...(r.requested_execution_policy ? { execution_policy: r.requested_execution_policy } : {}),
    scope_choices: { deliverables: { drawings: 'included' } },
  };
}
