import { describe, expect, it } from 'vitest';
import type { CheckRecord, RevisionBrief, SceneNode } from '../../api/assemblies';
import type { AssemblyCoverage } from '../../api/orchestration';
import type { ResultState } from '../../api/types';
import {
  assemblyListStatus, checkRows, decompose, findNode, flattenTree, matePositioning, notPositioned, pathKey, placementMatrix, revisionUnverified,
  safeCheckStatus, shownList, solveStatusKey, turnsWithGroup, underPath,
} from './model';

const node = (path: string[], children: SceneNode[] = []): SceneNode =>
  ({ instance_id: path[path.length - 1], name: path.join('>'), path, children, world: placementMatrix([0, 0, 0], [0, 0, 0]) }) as unknown as SceneNode;

describe('assembly model helpers', () => {
  it('never calls a partial, missing or failed assembly completed, while preserving legacy list behavior', () => {
    const coverage: AssemblyCoverage = {
      status: 'partial',
      target: { basis: 'spec', definitions: 4, instances: 6, subassemblies: 1, subassembly_instances: 1, recognized_definitions: 4 },
      built: { definitions: 4 }, placed: { definitions: 3, instances: 4 },
      local_only: { definitions: 1, instances: 2 }, arranged: { definitions: 0, instances: 0 }, missing: [], missing_counts: {},
    };
    const revision: Pick<RevisionBrief, 'status' | 'coverage' | 'verification' | 'check_status'> = {
      status: 'ready', check_status: 'skipped_turbo', coverage,
      verification: { unverified: true, execution_policy: 'turbo', check_status: 'skipped_turbo', acceptance_status: 'not_requested', assumptions: [] },
    };
    expect(assemblyListStatus(revision)).toEqual({ coverage, failed: false, incompleteUnverified: true, completedUnverified: false });
    expect(assemblyListStatus({ ...revision, coverage: { ...coverage, status: 'none' } })).toMatchObject({ incompleteUnverified: true, completedUnverified: false });
    expect(assemblyListStatus({ ...revision, coverage: { ...coverage, status: 'complete' } })).toMatchObject({ incompleteUnverified: false, completedUnverified: true });
    expect(assemblyListStatus({ ...revision, coverage: undefined })).toMatchObject({ coverage: null, completedUnverified: true });
    expect(assemblyListStatus({ ...revision, check_status: 'failed' })).toMatchObject({ incompleteUnverified: false, completedUnverified: false });
    expect(assemblyListStatus({ ...revision, status: 'failed', coverage: undefined })).toMatchObject({ failed: true, completedUnverified: false });
    expect(assemblyListStatus({ ...revision, verification: { ...revision.verification, unverified: false } })).toMatchObject({ incompleteUnverified: false, completedUnverified: false });
    // CAP-08: the revision's one result state decides, over its stored block (header, history and list read the same)
    const rs = (state: 'open' | 'done') => ({ status: state === 'done' ? 'verified' : 'checked', stages: [{ stage: 'verified', state }] }) as unknown as ResultState;
    const stale = { ...revision, coverage: undefined, verification: { ...revision.verification, unverified: false } };
    expect(revisionUnverified({ ...stale, result_state: rs('open') })).toBe(true);
    expect(assemblyListStatus({ ...stale, result_state: rs('open') })).toMatchObject({ completedUnverified: true });
    expect(revisionUnverified({ ...revision, result_state: rs('done') })).toBe(false);
  });

  it('decomposes what placementMatrix composes (X → Y → Z, then translate)', () => {
    const m = placementMatrix([40, 0, 0], [0, 0, 180]);
    expect(decompose(m)).toEqual({ translate: [40, 0, 0], rotate: [0, 0, 180] });
    const r = decompose(placementMatrix([1.5, -2, 3], [10, 20, 30]));
    expect(r.translate).toEqual([1.5, -2, 3]);
    expect(r.rotate.map((x) => Math.round(x * 1000) / 1000)).toEqual([10, 20, 30]);
    // gimbal lock keeps a valid read-out
    const g = decompose(placementMatrix([0, 0, 0], [0, 90, 45]));
    expect(g.rotate[1]).toBeCloseTo(90, 6);
  });

  it('flattens the tree respecting collapsed nodes and finds nodes by path key', () => {
    const tree = [node(['I-1']), node(['I-2'], [node(['I-2', 'I-1']), node(['I-2', 'I-2'])])];
    expect(flattenTree(tree, new Set()).map((r) => [r.key, r.depth])).toEqual([
      ['I-1', 0],
      ['I-2', 0],
      ['I-2/I-1', 1],
      ['I-2/I-2', 1],
    ]);
    expect(flattenTree(tree, new Set(['I-2'])).map((r) => r.key)).toEqual(['I-1', 'I-2']);
    expect(findNode(tree, 'I-2/I-2')?.instance_id).toBe('I-2');
    expect(underPath('I-2/I-1', 'I-2')).toBe(true);
    expect(underPath('I-20', 'I-2')).toBe(false);
    expect(pathKey(['a', 'b'])).toBe('a/b');
  });

  it('lists the required checks even before they ran and never turns unknown states into success', () => {
    const rows = checkRows({ checks: { 'assembly.bom': { check: 'assembly.bom', status: 'passed' } } });
    expect(rows.map((r) => [r.name, r.record?.status ?? null])).toEqual([
      ['assembly.interference', null],
      ['assembly.mate_residual', null],
      ['assembly.bom', 'passed'],
    ]);
    expect(safeCheckStatus('weird')).toBe('unknown');
    expect(safeCheckStatus('skipped_turbo')).toBe('skipped_turbo');
  });

  it('never reads a passed mate check as fully positioned: groups, Turbo layout and older records stay explicit', () => {
    const record: CheckRecord = {
      check: 'assembly.mate_residual', status: 'passed',
      positioning: { complete: false, counts: { fully_positioned: 1, locally_constrained: 2, under_constrained: 0, auto_placed: 1, unplaced: 0, unknown: 0 } },
      warnings: [
        { code: 'not_positioned', instances: ['I-0002', 'I-0003'], free: [], message: 'm' },
        { code: 'auto_placed', instances: ['I-0004'], message: 'a' },
        'junk',
      ],
    };
    expect(matePositioning(record)).toEqual({
      complete: false,
      counts: [{ bucket: 'fully_positioned', n: 1 }, { bucket: 'locally_constrained', n: 2 }, { bucket: 'auto_placed', n: 1 }],
      warnings: [
        { code: 'not_positioned', instances: ['I-0002', 'I-0003'], instanceCount: 2, free: [], freeCount: null, jointFree: [],
          jointFreeCount: null, message: 'm' },
        { code: 'auto_placed', instances: ['I-0004'], instanceCount: 1, free: [], freeCount: null, jointFree: [], jointFreeCount: null,
          message: 'a' },
      ],
      warningCount: 2, // a record made before the warnings were capped counts its list
    });
    expect(matePositioning({ ...record, positioning: { complete: 'yes', counts: {} } })?.complete).toBeNull();
    expect(matePositioning({ check: 'assembly.mate_residual', status: 'passed' })).toBeNull(); // made before positioning was reported
    expect(matePositioning(null)).toBeNull();
    expect(notPositioned({ status: 'constrained', grounded: false })).toBe(true);
    expect(notPositioned({ status: 'under_constrained', grounded: false })).toBe(true);
    expect(notPositioned({ status: 'constrained', grounded: true })).toBe(false);
    expect(notPositioned({ status: 'constrained' })).toBe(false); // an older solve: not claimed either way here
    expect(notPositioned({ status: 'floating', grounded: false })).toBe(false); // unmated: already its own status
  });

  it('counts the capped motion lists of a mate check warning by the totals the record gives, none claimed without them', () => {
    const slide = { motion: 'translate', axis: [1, 0, 0] };
    const free = Array.from({ length: 200 }, (_, k) => ({ instance: `I-${k}`, ...slide }));
    const record: CheckRecord = {
      check: 'assembly.mate_residual', status: 'passed',
      positioning: { complete: false, counts: { locally_constrained: 250 } },
      warnings: [
        { code: 'not_positioned', instances: ['I-0'], instance_count: 250, free, free_count: 250, joint_free: free.slice(0, 2),
          joint_free_count: 500 },
        { code: 'not_positioned', instances: ['I-0'], free, joint_free: free }, // made before the motions were counted
      ],
    };
    const [counted, older] = matePositioning(record)?.warnings ?? [];
    expect([counted.freeCount, counted.jointFreeCount]).toEqual([250, 500]);
    expect([older.freeCount, older.jointFreeCount]).toEqual([null, null]);
    const motions = (n: number) => Array.from({ length: n }, (_, k) => `m${k}`);
    expect(shownList(motions(counted.free.length), counted.freeCount, 30)).toMatch(/ … \+220$/);
    expect(shownList(motions(older.free.length), older.freeCount, 30)).toMatch(/m29 …$/);
  });

  it('keeps the capped counts of the mate check and never labels an instance whose group still moves fully constrained', () => {
    const turn = { motion: 'rotate', axis: [1, 0, 0] };
    const record: CheckRecord = {
      check: 'assembly.mate_residual', status: 'passed',
      positioning: { complete: false, counts: { fully_positioned: 1, under_constrained: 250 } },
      warnings: [{ code: 'turns_with_group', instances: ['I-0002', 'I-0003'], instance_count: 250, free: [], joint_free: [{ instance: 'I-0002', ...turn }] }],
      warning_count: 240,
      findings_truncated: true,
    };
    const p = matePositioning(record);
    expect(p?.warningCount).toBe(240);
    expect(p?.warnings[0]).toMatchObject({ code: 'turns_with_group', instanceCount: 250, free: [], jointFree: [{ instance: 'I-0002', ...turn }] });
    expect(shownList(['a', 'b', 'c'], 3, 30)).toBe('a, b, c');
    expect(shownList(['a', 'b', 'c'], 250, 2)).toBe('a, b … +248');
    expect(shownList(['x (1, 0, 0)', 'y (0, 1, 0)'], 2, 30, '; ')).toBe('x (1, 0, 0); y (0, 1, 0)');
    expect(shownList(['a', 'b', 'c'], null, 2)).toBe('a, b …'); // total not recorded: no count claimed
    expect(shownList(['a', 'b'], null, 2)).toBe('a, b');
    expect(solveStatusKey({ status: 'constrained', grounded: false })).toBe('asm.solve.locally_constrained');
    expect(solveStatusKey({ status: 'constrained', grounded: true, joint_dof: 1 })).toBe('asm.solve.locally_constrained');
    expect(solveStatusKey({ status: 'constrained', grounded: true, joint_dof: 0 })).toBe('asm.solve.constrained');
    expect(solveStatusKey({ status: 'constrained' })).toBe('asm.solve.constrained'); // an older solve: its local status
    expect(solveStatusKey({ status: 'under_constrained', grounded: false })).toBe('asm.solve.under_constrained');
    expect(turnsWithGroup({ status: 'constrained', grounded: true, joint_dof: 1 })).toBe(true);
    expect(turnsWithGroup({ status: 'under_constrained', grounded: true, joint_dof: 1 })).toBe(false); // its own free turn is shown
    expect(turnsWithGroup({ status: 'constrained', grounded: true })).toBe(false); // an older solve: not claimed either way
  });
});
