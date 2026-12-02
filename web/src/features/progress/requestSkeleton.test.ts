// A of task 11-27-ux-first-minutes (AC1): a main-agent request's usual steps from the send response on, each step
// current or done only from a server event (a declare_scope / plan_design step, the design plan, a child operation and
// its run's stages, the terminal). Fixtures are shaped as the conversation detail returns operations
// (services/assistant.py: `timing` on the request's root, `request_operation_id` on each of its operations).
import { describe, expect, it } from 'vitest';
import type { AiOperation, AiRequestActivity, AiRequestTiming, OrchestratorStep } from '../../api/assistant';
import type { RunProgress } from '../../api/progress';
import { partRows } from '../assistant/stage/partRows';
import { currentRequestId, requestRootOf, requestSkeleton, type RequestSkeleton, type SkeletonState } from './requestSkeleton';
import { run, stage, unit } from './test-fixtures';

const T0 = Date.parse('2026-11-28T10:00:00Z');
const iso = (s: number) => new Date(T0 + s * 1000).toISOString();

function op(id: string, patch: Partial<AiOperation> = {}): AiOperation {
  return {
    id, conversation_id: 'c', message_id: 'm', kind: 'ask', status: 'running',
    request: { text: '设计一个小型支架', operation: 'ask', requested_operation: 'auto', target: null, references: [], constraints: [],
      task_id: null, model_config_id: null, client_request_id: `crid-${id}`, runtime: 'orchestrator', trigger: { type: 'request' } },
    task: null, part: null, run: null, question: null, result: null, error: null, simulated: true, retry_of: null,
    context_build: null, created_at: iso(0), updated_at: iso(0), finished_at: null, request_operation_id: 'root', ...patch,
  };
}
const step = (index: number, tool: string, status: OrchestratorStep['status']): OrchestratorStep => ({
  index, tool, title: tool, args: {}, status, message: '', refs: {}, started_at: iso(index), finished_at: status === 'running' ? null : iso(index + 1),
});
const turnResult = (steps: OrchestratorStep[], extra: Record<string, unknown> = {}) =>
  ({ kind: 'orchestrator', steps, trigger: { type: 'request' }, simulated: true, ...extra }) as unknown as AiOperation['result'];
const designPlan = { ref: { plan_id: 'p', version_id: 'v', version: 1, sha256: 'x' }, title: 'Bracket', summary: '', status: 'adopted',
  structure: { root: 'A-01', definitions: 4, part_definitions: 3, assembly_definitions: 1, instances: 5 }, decisions: [], questions: [], last_response: null };
const scope = (structure: 'assembly' | 'single_part') => ({ structure, fidelity: 'functional_concept', components: [] });
const timing = (over: Partial<AiRequestTiming> = {}): AiRequestTiming => ({
  accepted_at: iso(0), terminal_at: null, chain: { attempt: 1, first_operation_id: 'root', accepted_at: iso(0) }, activity: null, ...over,
});
const activity = (detail: string): AiRequestActivity => ({ kind: 'worker_job', detail, since: iso(60), source: 'node_attempt' });

/** The root turn: `steps` its timeline, `scope` / `design` what it recorded. */
function root(steps: OrchestratorStep[] = [], o: { status?: AiOperation['status']; scope?: 'assembly' | 'single_part'; design?: boolean; at?: number } = {}): AiOperation {
  const base = op('root', { status: o.status ?? 'running', timing: timing() });
  return { ...base, request: { ...base.request, ...(o.scope ? { scope: scope(o.scope) } : {}) } as AiOperation['request'],
    result: steps.length || o.design ? turnResult(steps, o.design ? { design_plan: designPlan } : {}) : null };
}
function child(id: string, kind: AiOperation['kind'], status: AiOperation['status'], patch: Partial<AiOperation> = {}): AiOperation {
  const base = op(id, { kind, status, created_at: iso(30), parent_operation_id: 'root', run: { id: `run-${id}`, status: status === 'running' ? 'running' : status === 'succeeded' ? 'succeeded' : 'failed', title: kind } });
  return { ...base, request: { ...base.request, operation: kind, runtime: 'tool_agent', trigger: undefined }, ...patch };
}
const wake = (status: AiOperation['status']) => op('wake', { status, created_at: iso(300),
  request: { ...op('wake').request, trigger: { type: 'sub_agent', operation_id: 'asm', status: 'succeeded' } }, result: turnResult([]) });
/** An assembly run's progress with the stages started so far (`at`: the running one), its id that of child `asm`. */
function asmRun(at: 'spec' | 'parts' | 'placement' | 'drawings' | 'delivery'): RunProgress {
  const order = ['spec', 'assembly', 'drawings', 'delivery'] as const;
  const types = { spec: 'engineering_spec', assembly: 'assembly_from_spec', drawings: 'assembly_drawing', delivery: 'delivery_package' };
  const running = at === 'parts' || at === 'placement' ? 'assembly' : at;
  const defs = [unit('definition:D-01', 'built'), unit('definition:D-02', at === 'parts' ? 'pending' : 'built')];
  return { ...run('running', order.map((id, i) => {
    const status = i < order.indexOf(running) ? 'succeeded' : i === order.indexOf(running) ? 'running' : 'pending';
    return stage(id, status, id === 'assembly' && status !== 'pending' ? defs : [],
      { node_type: types[id], started_at: status === 'pending' ? null : iso(60 + i) });
  })), run_id: 'run-asm' };
}
const states = (s: RequestSkeleton | null): Record<string, SkeletonState> | null => s && Object.fromEntries(s.steps.map((x) => [x.id, x.state]));
const at = (r: AiOperation, ops: AiOperation[], t: AiRequestTiming | null = r.timing ?? null, p: RunProgress | null = null) =>
  states(requestSkeleton(r, ops, t, p));
const ended = (terminal: number) => timing({ terminal_at: iso(terminal) });

describe('requestSkeleton (AC1)', () => {
  it('lists the five usual steps, all planned, from the send response alone', () => {
    const sent = op('root', { status: 'pending', timing: timing() });
    const skeleton = requestSkeleton(sent, [sent], sent.timing!);
    expect(skeleton).toEqual({ single: false, steps: [
      { id: 'understand', state: 'planned' }, { id: 'design', state: 'planned' }, { id: 'parts', state: 'planned' },
      { id: 'assemble', state: 'planned' }, { id: 'deliver', state: 'planned' }] });
  });

  it('marks understand current while declare_scope runs and done once it ended ok or the request has a scope', () => {
    expect(at(root([step(0, 'declare_scope', 'running')]), [])).toMatchObject({ understand: 'current', design: 'planned' });
    expect(at(root([step(0, 'declare_scope', 'ok')]), [])).toMatchObject({ understand: 'done', design: 'planned', parts: 'planned' });
    expect(at(root([], { scope: 'assembly' }), [])).toMatchObject({ understand: 'done', design: 'planned' });
    // a refused declaration marks nothing
    expect(at(root([step(0, 'declare_scope', 'failed')]), [])).toMatchObject({ understand: 'planned' });
  });

  it('marks design current while plan_design runs or waits for the choice, and done once a design plan exists', () => {
    const planning = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'running')], { scope: 'assembly' });
    expect(at(planning, [])).toEqual({ understand: 'done', design: 'current', parts: 'planned', assemble: 'planned', deliver: 'planned' });
    const waiting = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'waiting_design')], { scope: 'assembly', status: 'waiting_input' });
    expect(at(waiting, [])).toMatchObject({ design: 'current' });
    // a turn that ended with its step still marked running is not current
    expect(at(root([step(1, 'plan_design', 'running')], { scope: 'assembly', status: 'failed' }), [])).toMatchObject({ design: 'planned' });
    const adopted = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'ok')], { scope: 'assembly', design: true });
    expect(at(adopted, [])).toEqual({ understand: 'done', design: 'done', parts: 'planned', assemble: 'planned', deliver: 'planned' });
  });

  it('follows a running assembly child by its run stage: spec and pending parts build parts, placement assembles, drawings and the package deliver', () => {
    const r = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'ok'), step(2, 'create_assembly', 'ok')], { scope: 'assembly', design: true, status: 'succeeded' });
    const asm = child('asm', 'assembly_create', 'running');
    const ops = [r, asm];
    expect(at(r, ops)).toEqual({ understand: 'done', design: 'done', parts: 'current', assemble: 'planned', deliver: 'planned' });
    expect(at(r, ops, r.timing!, asmRun('spec'))).toMatchObject({ parts: 'current', assemble: 'planned' });
    expect(at(r, ops, r.timing!, asmRun('parts'))).toMatchObject({ parts: 'current', assemble: 'planned' });
    expect(at(r, ops, r.timing!, asmRun('placement'))).toEqual({ understand: 'done', design: 'done', parts: 'done', assemble: 'current', deliver: 'planned' });
    expect(at(r, ops, r.timing!, asmRun('drawings'))).toEqual({ understand: 'done', design: 'done', parts: 'done', assemble: 'done', deliver: 'current' });
    // another run's progress is not this child's
    expect(at(r, ops, r.timing!, { ...asmRun('placement'), run_id: 'other' })).toMatchObject({ parts: 'current', assemble: 'planned' });
  });

  it('names the same step as the part header on the same assembly card, with or without a design (one mapping)', () => {
    const placing = asmRun('placement');
    const between: RunProgress = { ...placing, stages: placing.stages.map((s) => (s.node_id === 'assembly' ? { ...s, status: 'succeeded', finished_at: iso(70) } : s)) };
    const noDefs: RunProgress = { ...placing, stages: placing.stages.map((s) => (s.node_id === 'assembly' ? { ...s, units: [] } : s)) };
    const notStarted: RunProgress = { ...placing, stages: placing.stages.map((s) => ({ ...s, status: 'pending', started_at: null, finished_at: null })) };
    const stepOf = { parts: 'parts', placement: 'assemble', delivery: 'deliver' } as const;
    for (const design of [true, false]) {
      const r = root([step(0, 'declare_scope', 'ok'), step(1, design ? 'plan_design' : 'create_assembly', 'ok')], { scope: 'assembly', design, status: 'succeeded' });
      const ops = [r, child('asm', 'assembly_create', 'running')];
      for (const [name, p] of [['spec', asmRun('spec')], ['parts', asmRun('parts')], ['placement', placing], ['between', between],
        ['no definitions', noDefs], ['not started', notStarted], ['drawings', asmRun('drawings')], ['delivery', asmRun('delivery')]] as const) {
        const current = Object.entries(at(r, ops, r.timing!, p)!).find(([, s]) => s === 'current')?.[0];
        const phase = partRows(null, p, T0).phase;
        expect(phase, `${name}: the header names a run phase, never design`).not.toBe('design');
        expect(current, `${name} (design ${design})`).toBe(stepOf[phase as keyof typeof stepOf]);
      }
    }
    // the spec step without a design: the skeleton skips design and builds parts, the header says building parts
    const direct = root([step(0, 'declare_scope', 'ok')], { scope: 'assembly', status: 'succeeded' });
    expect(at(direct, [direct, child('asm', 'assembly_create', 'running')], direct.timing!, asmRun('spec')))
      .toMatchObject({ design: 'skipped', parts: 'current' });
    expect(partRows(null, asmRun('spec'), T0).phase).toBe('parts');
    // the assembly step succeeded and the run goes on: deliver, not back to parts
    expect(at(direct, [direct, child('asm', 'assembly_create', 'running')], direct.timing!, between))
      .toMatchObject({ parts: 'done', assemble: 'done', deliver: 'current' });
  });

  it('marks deliver current while the run\'s delivery stage runs, from its progress or from the request activity', () => {
    const r = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'ok')], { scope: 'assembly', design: true, status: 'succeeded' });
    const ops = [r, child('asm', 'assembly_create', 'running')];
    const delivering = { understand: 'done', design: 'done', parts: 'done', assemble: 'done', deliver: 'current' };
    expect(at(r, ops, r.timing!, asmRun('delivery'))).toEqual(delivering);
    expect(at(r, ops, timing({ activity: activity('delivery_package') }))).toEqual(delivering);
    // the activity names only the stage type: the assembly step reads build parts
    expect(at(r, ops, timing({ activity: activity('assembly_from_spec') }))).toMatchObject({ parts: 'current', assemble: 'planned' });
    expect(at(r, ops, timing({ activity: { ...activity('delivery_package'), source: 'operation' } }))).toMatchObject({ parts: 'current' });
  });

  it('marks every step done at the terminal of a request that built, design skipped when there was none', () => {
    const r = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'ok')], { scope: 'assembly', design: true, status: 'succeeded' });
    const ops = [r, child('asm', 'assembly_create', 'succeeded'), wake('succeeded')];
    expect(at(r, ops, ended(400))).toEqual({ understand: 'done', design: 'done', parts: 'done', assemble: 'done', deliver: 'done' });
    // while the wake turn still writes the reply, the run's steps are done and nothing is current
    expect(at(r, [r, child('asm', 'assembly_create', 'succeeded'), wake('running')])).toEqual(
      { understand: 'done', design: 'done', parts: 'done', assemble: 'done', deliver: 'done' });
    const direct = root([step(0, 'declare_scope', 'ok'), step(1, 'create_assembly', 'ok')], { scope: 'assembly', status: 'succeeded' });
    expect(at(direct, [direct, child('asm', 'assembly_create', 'running')])).toMatchObject({ design: 'skipped', parts: 'current' });
    expect(at(direct, [direct, child('asm', 'assembly_create', 'succeeded')], ended(400))).toEqual(
      { understand: 'done', design: 'skipped', parts: 'done', assemble: 'done', deliver: 'done' });
  });

  it('reads stopped at the step a failed or stopped request ended at, the later steps still planned', () => {
    const r = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'ok')], { scope: 'assembly', design: true, status: 'succeeded' });
    const chain = (assembly: string, delivery: string) => ({ kind: 'assembly', items: [], chain: { steps: [
      { node_id: 'spec', node_type: 'engineering_spec', status: 'succeeded', value: null, error: null },
      { node_id: 'assembly', node_type: 'assembly_from_spec', status: assembly, value: null, error: null },
      { node_id: 'delivery', node_type: 'delivery_package', status: delivery, value: null, error: null }],
      assumptions: [], questions: [], execution_policy: 'turbo', run_status: 'failed' } }) as unknown as AiOperation['result'];
    const inParts = [r, child('asm', 'assembly_create', 'failed', { result: chain('failed', 'pending') }), wake('succeeded')];
    expect(at(r, inParts, ended(400))).toEqual({ understand: 'done', design: 'done', parts: 'stopped', assemble: 'planned', deliver: 'planned' });
    const inDelivery = [r, child('asm', 'assembly_create', 'failed', { result: chain('succeeded', 'failed') }), wake('succeeded')];
    expect(at(r, inDelivery, ended(400))).toEqual({ understand: 'done', design: 'done', parts: 'done', assemble: 'done', deliver: 'stopped' });
    // a later successful build recovers an earlier failed one
    expect(at(r, [...inParts, child('asm2', 'assembly_create', 'succeeded', { created_at: iso(500) })], ended(600)))
      .toMatchObject({ parts: 'done', deliver: 'done' });
    // the person stopped the request while it planned: the design step reads stopped
    const stopped = root([step(0, 'declare_scope', 'ok'), step(1, 'plan_design', 'running')], { scope: 'assembly', status: 'cancelled' });
    expect(at(stopped, [], ended(90))).toEqual({ understand: 'done', design: 'stopped', parts: 'planned', assemble: 'planned', deliver: 'planned' });
    // a failed root turn before any step: understanding reads stopped
    expect(at(root([], { status: 'failed' }), [], ended(20))).toMatchObject({ understand: 'stopped', design: 'planned' });
    // a failed part build without a design: design stays skipped, parts reads stopped
    const direct = root([step(0, 'declare_scope', 'ok')], { scope: 'assembly', status: 'succeeded' });
    expect(at(direct, [direct, child('p', 'model_create', 'failed')], ended(90))).toMatchObject({ design: 'skipped', parts: 'stopped', assemble: 'planned' });
  });

  it('drops assemble for a single-part scope', () => {
    const r = root([step(0, 'declare_scope', 'ok'), step(1, 'create_model', 'ok')], { scope: 'single_part', status: 'succeeded' });
    const building = requestSkeleton(r, [r, child('part', 'model_create', 'running')], r.timing!);
    expect(building?.single).toBe(true);
    expect(states(building)).toEqual({ understand: 'done', design: 'skipped', parts: 'current', deliver: 'planned' });
    expect(at(r, [r, child('part', 'model_create', 'succeeded'), wake('succeeded')], ended(200)))
      .toEqual({ understand: 'done', design: 'skipped', parts: 'done', deliver: 'done' });
    // before the scope is declared the assembly step is still listed
    expect(requestSkeleton(root(), [], timing())?.single).toBe(false);
  });

  it('shows no skeleton for a request that is not a main-agent turn, nor for one that ended without reaching a step', () => {
    const direct = child('direct', 'model_create', 'running', { timing: timing(), parent_operation_id: null, request_operation_id: 'direct' });
    expect(requestSkeleton(direct, [direct], direct.timing!)).toBeNull();
    const answered = root([step(0, 'search_parts', 'ok')], { status: 'succeeded' });
    expect(requestSkeleton(answered, [answered], ended(15))).toBeNull();
    // one that declared a scope and built nothing: the steps it reached are done, the others skipped
    const declared = root([step(0, 'declare_scope', 'ok')], { scope: 'assembly', status: 'succeeded' });
    expect(at(declared, [declared], ended(30))).toEqual({ understand: 'done', design: 'skipped', parts: 'skipped', assemble: 'skipped', deliver: 'skipped' });
  });

  it('reads only the request\'s own operations, the same input giving the same output and nothing mutated', () => {
    const r = root([step(0, 'declare_scope', 'ok')], { scope: 'assembly', status: 'succeeded' });
    const other = child('other', 'assembly_create', 'running', { request_operation_id: 'another-request' });
    const ops = [r, other];
    const before = JSON.stringify(ops);
    expect(at(r, ops)).toEqual({ understand: 'done', design: 'planned', parts: 'planned', assemble: 'planned', deliver: 'planned' });
    expect(requestSkeleton(r, ops, r.timing!)).toEqual(requestSkeleton(r, [...ops].reverse(), r.timing!));
    expect(JSON.stringify(ops)).toBe(before);
  });

  it('finds the request a card counts for and the newest request that has not ended', () => {
    const r = root();
    const asm = child('asm', 'assembly_create', 'running');
    expect(requestRootOf(asm, [r, asm])).toBe(r);
    expect(requestRootOf(r, [r, asm])).toBe(r);
    expect(requestRootOf({ ...asm, request_operation_id: 'gone' }, [r, asm])).toBeNull();
    const older = op('older', { timing: timing({ accepted_at: iso(-600) }), request_operation_id: 'older' });
    const done = op('done', { status: 'succeeded', timing: timing({ accepted_at: iso(60), terminal_at: iso(90) }), request_operation_id: 'done' });
    expect(currentRequestId([older, r, asm, done])).toBe('root');
    expect(currentRequestId([older, asm, done])).toBe('older');
    expect(currentRequestId([done, asm])).toBeNull();
  });
});
