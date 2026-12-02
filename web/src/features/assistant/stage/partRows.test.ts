// B1 of task 11-27-ux-first-minutes (AC6, AC9): the part-row projection, from fixture run progress shaped as
// services/run_progress.py writes it and fixture PlannedPart arrays (the design summary's definitions, wave B).
import { describe, expect, it } from 'vitest';
import type { ProgressUnit, RunProgress } from '../../../api/progress';
import { calls, run, stage, unit } from '../../progress/test-fixtures';
import { partRows, type PlannedPart } from './partRows';

const T0 = Date.parse('2026-11-28T10:00:00Z');
const iso = (ms: number) => new Date(ms).toISOString();
const revision = (id: string) => ({ id, part_id: `part-${id}`, label: 'R1', status: 'ready', size: null, operations: [] });
const budget = (running_since: string | null, extra: Partial<NonNullable<ProgressUnit['budget']>> = {}): NonNullable<ProgressUnit['budget']> => ({
  cap_s: 600, extended_s: 0, used_s: 0, remaining_s: 600, window_s: null, bound: null, running_since, extensions: [], ...extra,
});
const def = (key: string, status: string, extra: Partial<ProgressUnit> = {}) => unit(`definition:${key}`, status, { title: `Part ${key}`, quantity: 1, ...extra });
/** An assembly run: the spec step, the assembly step holding the definition units, the delivery step. */
function asm(status: string, units: ProgressUnit[], stages: { spec?: string; assembly?: string; delivery?: string } = {}): RunProgress {
  return { ...run(status, [
    stage('spec', stages.spec ?? 'succeeded', [], { node_type: 'engineering_spec', started_at: iso(T0 - 300_000), finished_at: iso(T0 - 240_000) }),
    stage('assembly', stages.assembly ?? 'running', units, { node_type: 'assembly_from_spec', started_at: iso(T0 - 240_000), finished_at: null }),
    stage('delivery', stages.delivery ?? 'pending', [], { node_type: 'delivery_package', started_at: null, finished_at: null }),
  ]), started_at: iso(T0 - 300_000), finished_at: null };
}
const plan: PlannedPart[] = [
  { key: 'D-01', name: 'Base plate', kind: 'part', count: 1 },
  { key: 'D-02', name: 'Column', kind: 'part', count: 2 },
  { key: 'A-01', name: 'Bracket', kind: 'assembly', count: 1 },
  { key: 'D-03', name: 'Cap', kind: 'part', count: 1 },
];

describe('partRows: states (AC6)', () => {
  it('maps every unit status to one row state; anything it does not know reads unknown, never done', () => {
    const view = partRows(null, asm('running', [
      def('D-01', 'pending'),
      def('D-02', 'pending', { budget: budget(iso(T0 - 50_000), { elapsed_open_s: 40, server_now: iso(T0 - 10_000) }) }),
      def('D-03', 'built', { reused: true, revision: revision('3') }),
      def('D-04', 'built', { reused: null, revision: revision('4') }),
      def('D-05', 'failed', { error: { code: 'modeling_failed', failure_class: 'timeout' } }),
      def('D-06', 'blocked'),
      def('D-07', 'needs_clarification'),
      def('D-08', 'not_started'),
      def('D-09', 'done'),
      def('D-10', 'something_new'),
      unit('spec_chunk:1', 'done', { calls: calls(1) }),
    ]), T0);
    expect(view.rows.map((r) => [r.key, r.state])).toEqual([
      ['D-01', 'queued'], ['D-02', 'modelling'], ['D-03', 'reused'], ['D-04', 'built'], ['D-05', 'failed'], ['D-06', 'failed'],
      ['D-07', 'failed'], ['D-08', 'unknown'], ['D-09', 'unknown'], ['D-10', 'unknown'],
    ]);
    expect([view.done, view.total]).toEqual([2, 10]);
    const [, modelling, reused, built, failed, blocked] = view.rows;
    expect(modelling.elapsedS, 'the server estimate advanced from its server_now').toBe(50);
    expect([reused.revisionId, built.revisionId]).toEqual(['3', '4']);
    expect(failed.error).toEqual({ code: 'modeling_failed', failure_class: 'timeout' });
    expect([blocked.status, blocked.error], 'the reason in words comes from the unit status').toEqual(['blocked', null]);
    expect(view.rows.filter((r) => r.state !== 'modelling').every((r) => r.elapsedS === null)).toBe(true);
  });

  it('measures modelling since running_since when the server sent no estimate', () => {
    const view = partRows(null, asm('running', [def('D-01', 'pending', { budget: budget(iso(T0 - 75_000)) })]), T0);
    expect(view.rows[0]).toMatchObject({ state: 'modelling', elapsedS: 75 });
  });

  it('after the terminal: not started reads not started, and nothing reads queued or modelling', () => {
    const view = partRows(null, { ...asm('failed', [
      def('D-01', 'not_started'),
      def('D-02', 'pending', { budget: budget(iso(T0 - 5_000)) }),
      def('D-03', 'pending'),
      def('D-04', 'built', { revision: revision('4') }),
    ], { assembly: 'failed' }), finished_at: iso(T0) }, T0);
    expect(view.rows.map((r) => r.state)).toEqual(['not_started', 'unknown', 'unknown', 'built']);
    expect(view.phase).toBe('done');
  });

  it('takes the failure of the last model call when the unit has no error of its own', () => {
    const last_error = { code: 'provider_timeout', failure_class: 'no_response', diagnostic_code: null };
    const view = partRows(null, asm('running', [def('D-01', 'failed', { calls: calls(2, { failed: 1, last_error }) })]), T0);
    expect(view.rows[0].error).toEqual(last_error);
  });
});

describe('partRows: planned rows and units (AC6, AC8 input)', () => {
  it('reads planned rows from the plan alone, parts only, in plan order', () => {
    const view = partRows(plan, null, T0);
    expect(view.rows.map((r) => [r.key, r.name, r.count, r.state])).toEqual([
      ['D-01', 'Base plate', 1, 'planned'], ['D-02', 'Column', 2, 'planned'], ['D-03', 'Cap', 1, 'planned'],
    ]);
    expect([view.phase, view.done, view.total, view.quietFor]).toEqual(['design', 0, 3, null]);
  });

  it('lets a unit win over its planned part; plan-only rows stay planned after the units', () => {
    const view = partRows(plan, asm('running', [
      def('D-03', 'built', { title: 'Cap with lip', quantity: 1, revision: revision('3') }),
      def('D-02', 'pending', { title: 'D-02', quantity: null }),
      def('D-09', 'pending', { title: 'Spacer', quantity: 4 }),
    ]), T0);
    expect(view.rows.map((r) => [r.key, r.name, r.count, r.state])).toEqual([
      ['D-03', 'Cap with lip', 1, 'built'], // the unit's own name and count
      ['D-02', 'Column', 2, 'queued'], // a key for a name and no count: the plan fills them, the state is the unit's
      ['D-09', 'Spacer', 4, 'queued'], // a unit the plan does not have
      ['D-01', 'Base plate', 1, 'planned'], // plan only
    ]);
    expect([view.done, view.total]).toEqual([1, 4]);
  });

  it('lists a definition once and ignores units that are not part definitions', () => {
    const progress = asm('running', [def('D-01', 'pending'), unit('placement:1', 'pending', { calls: calls(1) })]);
    progress.stages.push(stage('assembly-2', 'running', [def('D-01', 'built', { revision: revision('x') })], { node_type: 'assembly_from_spec' }));
    expect(partRows(null, progress, T0).rows.map((r) => [r.key, r.state])).toEqual([['D-01', 'queued']]);
  });

  it('gives the same rows for the same input and changes none of it', () => {
    const progress = asm('running', [def('D-02', 'pending'), def('D-01', 'built', { revision: revision('1') })]);
    const before = JSON.stringify([plan, progress]);
    expect(partRows(plan, progress, T0)).toEqual(partRows(plan, progress, T0));
    expect(JSON.stringify([plan, progress])).toBe(before);
  });
});

describe('partRows: phase (AC6)', () => {
  it('goes design → parts → placement → delivery → done from the run stages only', () => {
    const phase = (p: RunProgress | null) => partRows(plan, p, T0).phase;
    expect(phase(null), 'no run yet').toBe('design');
    // design only while there is no run: the spec step builds parts, as the request skeleton on the same card says
    expect(phase(asm('running', [], { spec: 'running', assembly: 'pending' })), 'the spec step runs').toBe('parts');
    expect(phase({ ...asm('running', []), stages: [] }), 'a run with no stage started').toBe('parts');
    expect(phase(asm('running', [])), 'the assembly step runs, no definition listed yet').toBe('parts');
    expect(phase(asm('running', [def('D-01', 'built', { revision: revision('1') }), def('D-02', 'pending')])), 'a part queued').toBe('parts');
    expect(phase(asm('running', [def('D-01', 'pending', { budget: budget(iso(T0)) })])), 'a part modelling').toBe('parts');
    expect(phase(asm('running', [def('D-01', 'needs_clarification')], { assembly: 'waiting_human' })), 'a part waits for answers').toBe('parts');
    expect(phase(asm('running', [def('D-01', 'built', { revision: revision('1') })])), 'every part built, the step runs').toBe('placement');
    expect(phase(asm('running', [def('D-01', 'built', { revision: revision('1') })], { assembly: 'succeeded' })),
      'the assembly step succeeded, the delivery step not started yet').toBe('delivery');
    expect(phase(asm('running', [def('D-01', 'built', { revision: revision('1') })], { assembly: 'succeeded', delivery: 'running' }))).toBe('delivery');
    expect(phase({ ...asm('succeeded', [def('D-01', 'built', { revision: revision('1') })], { assembly: 'succeeded', delivery: 'succeeded' }),
      finished_at: iso(T0) })).toBe('done');
  });
});

describe('partRows: quietFor (AC9)', () => {
  it('is the time since the latest server event the run or the request carries', () => {
    const quiet = (units: ProgressUnit[], since: (string | null)[] = []) => partRows(null, asm('running', units), T0, since).quietFor;
    expect(quiet([def('D-01', 'pending')]), 'the assembly step started').toBe(240_000);
    expect(quiet([def('D-01', 'pending', { budget: budget(iso(T0 - 90_000)) })]), 'a part started modelling').toBe(90_000);
    expect(quiet([def('D-01', 'pending', { calls: calls(1, { details: [{ id: 'c1', purpose: 'modeling', attempt: 1, status: 'succeeded',
      simulated: false, started_at: iso(T0 - 70_000), latency_ms: 30_000, tokens_in: 1, tokens_out: 1, request_id: null, error: null }] }) })]),
    'a model call ended').toBe(40_000);
    expect(quiet([def('D-01', 'pending')], [iso(T0 - 12_000), null]), 'the request activity').toBe(12_000);
    expect(partRows(null, null, T0).quietFor, 'nothing known').toBeNull();
    expect(partRows(null, null, T0, [iso(T0 + 5_000)]).quietFor, 'never negative').toBe(0);
  });
});
