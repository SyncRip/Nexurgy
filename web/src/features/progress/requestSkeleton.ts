// A of task 11-27-ux-first-minutes (.trellis/spec/frontend/assistant-first-minutes.md §3.7; design §3.1, AC1): the usual
// steps of a main-agent request (understand → design → build parts → assemble and check → deliver) as fixed chips from
// the send response on. Pure. A step reads current or done only from a server event: the turns' declare_scope /
// plan_design steps, the design plan, a child operation and its run's stages, or the request's terminal; every other
// step stays planned. Never a percentage; the labels name no deliverable.

import { AI_TERMINAL, isOrchestratorTurn, orchestratorResult, type AiOperation, type AiRequestTiming } from '../../api/assistant';
import type { ProgressStage, RunProgress } from '../../api/progress';
import type { PlannedPart } from '../assistant/stage/partRows';

export const SKELETON_STEPS = ['understand', 'design', 'parts', 'assemble', 'deliver'] as const;
export type SkeletonStepId = (typeof SKELETON_STEPS)[number];
/** `stopped`: the step a failed or stopped request ended at. */
export type SkeletonState = 'planned' | 'current' | 'done' | 'skipped' | 'stopped';

export interface SkeletonStep {
  id: SkeletonStepId;
  state: SkeletonState;
}

export interface RequestSkeleton {
  steps: SkeletonStep[];
  /** The declared scope is one part (`structure = single_part`): no assemble step. */
  single: boolean;
}

const ENDED_BAD = new Set(['failed', 'cancelled']);
const RUN_BAD = new Set(['failed', 'partial', 'cancelled']);
/** The child operations that build: a part (created or changed) or an assembly run. */
const BUILDS = new Set(['model_create', 'model_modify', 'assembly_create']);
/** A main-agent step under way: running, or waiting for the person's design choice. */
const OPEN_STEP = new Set(['running', 'waiting_design']);

const created = (o: AiOperation) => Date.parse(o.created_at) || 0;
const childBad = (o: AiOperation) => ENDED_BAD.has(o.status) || RUN_BAD.has(o.run?.status ?? '');
const childOk = (o: AiOperation) => o.status === 'succeeded' && !childBad(o);

/** The request whose clock a card shows: the operation itself when it carries the clock, else its request's root. */
export function requestRootOf(op: AiOperation, operations: readonly AiOperation[]): AiOperation | null {
  if (op.timing) return op;
  const id = op.request_operation_id;
  return (id ? operations.find((o) => o.id === id) : null) ?? null;
}

/** The step a started stage of an assembly run stands for: the spec, and the assembly step while a part definition is
 * still pending (or none is listed yet, or it waits for the person), build parts; the assembly step once every
 * definition settled, assemble and check; the assembly step succeeded (the run goes on to drawings and delivery),
 * drawings and the delivery package, deliver. */
function stageStep(nodeType: string | null | undefined, stage?: ProgressStage): SkeletonStepId | null {
  switch (nodeType) {
    case 'engineering_spec': return 'parts';
    case 'assembly_from_spec': {
      if (stage?.status === 'succeeded') return 'deliver';
      const defs = stage?.units.filter((u) => u.kind === 'definition') ?? [];
      return stage?.status === 'running' && defs.length > 0 && !defs.some((u) => u.status === 'pending') ? 'assemble' : 'parts';
    }
    case 'assembly_drawing':
    case 'delivery_package': return 'deliver';
    default: return null;
  }
}

/** The step an assembly run is at: its latest started stage's (`stageStep`); null while none started or when that
 * stage stands for no step. The one mapping of run stages to steps: the skeleton's current step on an assembly card and
 * the part phase of that card's header and of the stage's part list (`partRows`) both read it, so they never differ. */
export function runStep(progress: RunProgress): SkeletonStepId | null {
  const stage = progress.stages.filter((s) => s.status === 'running' || s.status === 'waiting_human' || !!s.started_at).at(-1);
  return stage ? stageStep(stage.node_type, stage) : null;
}

/** A running assembly child's step: from the run progress its card polls (`runStep`), else from the request's activity
 * when it is a stage attempt (the stage type only, so the assembly step reads parts), else parts. */
function runningStep(child: AiOperation, progress: RunProgress | null, timing: AiRequestTiming | null): SkeletonStepId {
  if (progress && child.run && progress.run_id === child.run.id) {
    const step = runStep(progress);
    if (step) return step;
  }
  const activity = timing?.activity;
  return (activity?.source === 'node_attempt' ? stageStep(activity.detail) : null) ?? 'parts';
}

/** The furthest step an ended assembly child's saved chain finished: its assembly step (parts and assemble), its
 * delivery package (deliver). */
function chainThrough(child: AiOperation): SkeletonStepId | null {
  const steps = child.result && 'chain' in child.result ? child.result.chain?.steps ?? [] : [];
  const ok = (type: string) => steps.some((s) => s.node_type === type && s.status === 'succeeded');
  return ok('delivery_package') ? 'deliver' : ok('assembly_from_spec') ? 'assemble' : null;
}

/**
 * The usual steps of the request `root` (a main-agent turn the person's message started) and their states, from the
 * request's own operations among `operations` (`request_operation_id`), its `timing` and, on an assembly child's card,
 * that run's `progress`. Null for a request that is not a main-agent turn, and for one that ended without reaching any
 * step (an answer with nothing built).
 *
 * - `understand`: done once the request has a scope or a declare_scope step ended ok; current while one runs.
 * - `design`: current while a plan_design step runs or waits for the person's choice; done once a design plan exists;
 *   skipped without one once a build child exists.
 * - `parts` / `assemble`: current while a model_create / model_modify child runs (parts) or an assembly_create child
 *   runs, by its run's stage; a step before the current one is done.
 * - `deliver`: current while the run's drawings or delivery package stage runs.
 * - At `timing.terminal_at`: every step is done when the request built something; when it failed (the root or the
 *   newest operation ended failed / cancelled, or a build child did with no later build child succeeding) the steps it
 *   reached are done, the next one reads stopped and the rest stay planned; when it built nothing the steps it reached
 *   are done and the rest skipped.
 */
export function requestSkeleton(root: AiOperation, operations: readonly AiOperation[], timing: AiRequestTiming | null,
  progress: RunProgress | null = null): RequestSkeleton | null {
  if (!isOrchestratorTurn(root)) return null;
  const ops = [root, ...operations.filter((o) => o.id !== root.id && o.request_operation_id === root.id)
    .sort((a, b) => created(a) - created(b) || a.id.localeCompare(b.id))];
  const scope = (root.request as { scope?: { structure?: unknown } | null }).scope;
  const single = !!scope && scope.structure === 'single_part';
  const ids: SkeletonStepId[] = SKELETON_STEPS.filter((id) => !single || id !== 'assemble');
  const index = (id: SkeletonStepId) => ids.indexOf(single && id === 'assemble' ? 'parts' : id);
  let reached = -1;
  let current = -1;
  const done = (id: SkeletonStepId) => { reached = Math.max(reached, index(id)); };
  const now = (id: SkeletonStepId) => { current = Math.max(current, index(id)); };

  if (scope) done('understand');
  let design = false;
  for (const turn of ops.filter(isOrchestratorTurn)) {
    const live = !AI_TERMINAL.has(turn.status);
    for (const s of orchestratorResult(turn)?.steps ?? []) {
      if (s.tool === 'declare_scope' && s.status === 'ok') done('understand');
      else if (s.tool === 'declare_scope' && live && OPEN_STEP.has(s.status)) now('understand');
      else if (s.tool === 'plan_design' && live && OPEN_STEP.has(s.status)) now('design');
    }
    if (turn.result?.design_plan) design = true;
  }
  if (design) done('design');
  const builds = ops.filter((o) => !isOrchestratorTurn(o) && BUILDS.has(o.kind));
  for (const b of builds) {
    const assembly = b.kind === 'assembly_create';
    if (!AI_TERMINAL.has(b.status)) now(assembly ? runningStep(b, progress, timing) : 'parts');
    else if (childOk(b)) done(assembly ? 'deliver' : 'parts');
    else if (assembly) {
      const through = chainThrough(b);
      if (through) done(through);
    }
  }

  const skipDesign = !design && builds.length > 0;
  const passed = (id: SkeletonStepId): SkeletonState => (id === 'design' && skipDesign ? 'skipped' : 'done');
  const out = (state: (id: SkeletonStepId, i: number) => SkeletonState): RequestSkeleton => ({
    steps: ids.map((id, i) => ({ id, state: state(id, i) })), single,
  });

  if (!timing?.terminal_at) {
    return out((id, i) => (i === current ? 'current' : id === 'design' && skipDesign ? 'skipped'
      : i <= reached || i < current ? 'done' : 'planned'));
  }
  const newest = ops[ops.length - 1];
  const failed = ENDED_BAD.has(root.status) || ENDED_BAD.has(newest.status)
    || builds.some((b, i) => childBad(b) && !builds.slice(i + 1).some(childOk));
  if (failed) {
    let stop = Math.max(reached + 1, current);
    if (ids[stop] === 'design' && skipDesign) stop += 1;
    return out((id, i) => (i < stop ? passed(id) : i === stop ? 'stopped' : 'planned'));
  }
  if (builds.some(childOk)) return out((id) => passed(id));
  if (reached < 0) return null;
  return out((id, i) => (i <= reached ? passed(id) : 'skipped'));
}

/** The part definitions of the request's adopted design as planned part rows (`partRows`' `planned`): its root's
 * design summary `definitions` (implement step 8). Null without an adopted design, or for an older summary without
 * them. Assembly definitions stay in (`partRows` lists parts only). */
export function plannedParts(root: AiOperation | null | undefined): PlannedPart[] | null {
  const plan = root?.result?.design_plan;
  if (!plan || plan.status !== 'adopted' || !plan.definitions?.length) return null;
  return plan.definitions.map(({ key, name, kind, count }) => ({ key, name, kind, count }));
}

/** The planned part rows under the skeleton's chips (design §3.1): an adopted assembly design's parts, from its
 * adoption until the request has an assembly_create child (whose card lists them from then on). Null otherwise: no
 * main-agent request, no adopted design, a single-part design, or an assembly child exists. */
export function skeletonPlan(root: AiOperation, operations: readonly AiOperation[]): PlannedPart[] | null {
  if (!isOrchestratorTurn(root)) return null;
  const plan = root.result?.design_plan;
  if (plan?.definitions?.find((d) => d.key === plan.structure.root)?.kind !== 'assembly') return null;
  if (operations.some((o) => o.id !== root.id && o.request_operation_id === root.id && o.kind === 'assembly_create')) return null;
  const parts = plannedParts(root)?.filter((p) => p.kind !== 'assembly') ?? [];
  return parts.length ? parts : null;
}

/** The newest request of the conversation that has not ended (its clock has no terminal yet): its journey card carries
 * `data-request-current`, for measurement only (design §3.1). Null when every request ended. */
export function currentRequestId(operations: readonly AiOperation[]): string | null {
  let best: AiOperation | null = null;
  let bestAt = -Infinity;
  for (const op of operations) {
    if (!op.timing || op.timing.terminal_at) continue;
    const at = Date.parse(op.timing.accepted_at) || 0;
    if (at > bestAt || (at === bestAt && best !== null && op.id > best.id)) {
      best = op;
      bestAt = at;
    }
  }
  return best?.id ?? null;
}
