// Pure helpers of the assembly workspace (unit-tested): transform read-out, tree flattening, path keys,
// check summaries. Transforms are 4x4 row-major rigid matrices, rotation order X → Y → Z (R = Rz·Ry·Rx),
// the same convention as server/app/cad/assembly_model.py.

import type { AssemblyRevision, CheckRecord, Mate, RevisionBrief, SceneNode, SolveInstanceInfo } from '../../api/assemblies';
import type { CheckStatus, Matrix4 } from '../../api/engineering';
import { resultUnverified } from '../cad/ResultState';
import { coverageOf } from '../orchestration/coverageModel';
import { unverifiedBesideCheck } from '../turbo/model';

type VerdictFields = Pick<RevisionBrief, 'status' | 'verification' | 'check_status' | 'result_state'>;

/** CAP-08: "not verified" exactly as the revision's one result state says (header, history, list read the same
 * verdict); the stored verification block only for a server without it. Never beside a failed check or build. */
export function revisionUnverified(revision: VerdictFields): boolean {
  if (revision.status === 'failed') return false;
  return revision.result_state ? resultUnverified(revision.result_state) : unverifiedBesideCheck(revision.verification, revision.check_status);
}

/** Build completeness and check status are separate: a usable partial revision is not a completed assembly. */
export function assemblyListStatus(revision: VerdictFields & Pick<RevisionBrief, 'coverage'>) {
  const coverage = coverageOf({ coverage: revision.coverage });
  const unverified = revisionUnverified(revision);
  const incomplete = !!coverage && coverage.status !== 'complete';
  return { coverage, failed: revision.status === 'failed', incompleteUnverified: unverified && incomplete, completedUnverified: unverified && !incomplete };
}

export const pathKey = (path: readonly string[]): string => path.join('/');

/** True when `key` is `prefix` itself or a leaf / node below it. */
export function underPath(key: string, prefix: string): boolean {
  return key === prefix || key.startsWith(`${prefix}/`);
}

const round = (v: number, d = 4) => {
  const r = Math.round(v * 10 ** d) / 10 ** d;
  return Object.is(r, -0) ? 0 : r;
};

/** Translation and X→Y→Z rotation angles (degrees) of a rigid transform. */
export function decompose(m: Matrix4): { translate: [number, number, number]; rotate: [number, number, number] } {
  const r20 = Math.max(-1, Math.min(1, m[2][0]));
  const b = Math.asin(-r20);
  let a: number;
  let c: number;
  if (Math.abs(Math.cos(b)) > 1e-9) {
    a = Math.atan2(m[2][1], m[2][2]);
    c = Math.atan2(m[1][0], m[0][0]);
  } else {
    // gimbal lock: put everything into the Z angle
    a = 0;
    c = Math.atan2(-m[0][1], m[1][1]);
  }
  const deg = (x: number) => round((x * 180) / Math.PI);
  return { translate: [round(m[0][3]), round(m[1][3]), round(m[2][3])], rotate: [deg(a), deg(b), deg(c)] };
}

/** Rotation X → Y → Z (degrees) then translation, as a row-major 4x4 (server `placement`). */
export function placementMatrix(translate: readonly number[], rotate: readonly number[]): Matrix4 {
  const [ax, ay, az] = rotate.map((d) => (d * Math.PI) / 180);
  const [cx, sx, cy, sy, cz, sz] = [Math.cos(ax), Math.sin(ax), Math.cos(ay), Math.sin(ay), Math.cos(az), Math.sin(az)];
  // R = Rz · Ry · Rx
  const r = [
    [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
    [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
    [-sy, cy * sx, cy * cx],
  ];
  return [
    [r[0][0], r[0][1], r[0][2], translate[0]],
    [r[1][0], r[1][1], r[1][2], translate[1]],
    [r[2][0], r[2][1], r[2][2], translate[2]],
    [0, 0, 0, 1],
  ];
}

export interface TreeRow {
  node: SceneNode;
  key: string;
  depth: number;
  hasChildren: boolean;
  position: number;
  siblings: number;
}

/** Depth-first rows of the instance tree; children of collapsed keys are skipped. */
export function flattenTree(nodes: SceneNode[], collapsed: ReadonlySet<string>, depth = 0, out: TreeRow[] = []): TreeRow[] {
  for (const [index, n] of nodes.entries()) {
    const key = pathKey(n.path);
    const hasChildren = n.children.length > 0;
    out.push({ node: n, key, depth, hasChildren, position: index + 1, siblings: nodes.length });
    if (hasChildren && !collapsed.has(key)) flattenTree(n.children, collapsed, depth + 1, out);
  }
  return out;
}

/** The node at a path key (or undefined). */
export function findNode(nodes: SceneNode[], key: string): SceneNode | undefined {
  for (const n of nodes) {
    const k = pathKey(n.path);
    if (k === key) return n;
    if (underPath(key, k)) {
      const hit = findNode(n.children, key);
      if (hit) return hit;
    }
  }
  return undefined;
}

export const CHECK_ORDER = ['assembly.interference', 'assembly.clearance', 'assembly.mate_residual', 'assembly.bom', 'assembly.spec'] as const;
export type CheckName = (typeof CHECK_ORDER)[number];

/** Known checks in display order with their latest record (null = not run on this revision). */
export function checkRows(rev: Pick<AssemblyRevision, 'checks'>): { name: CheckName; record: CheckRecord | null }[] {
  return CHECK_ORDER.filter((n) => n in rev.checks || n === 'assembly.interference' || n === 'assembly.mate_residual' || n === 'assembly.bom').map(
    (name) => ({ name, record: rev.checks[name] ?? null }),
  );
}

const KNOWN: readonly CheckStatus[] = ['not_requested', 'skipped_turbo', 'pending', 'passed', 'failed', 'unknown'];

/** An unknown enum value from the server never reads as success. */
export function safeCheckStatus(s: unknown): CheckStatus {
  return (KNOWN as readonly unknown[]).includes(s) ? (s as CheckStatus) : 'unknown';
}

export function fmtNum(v: number, digits = 3): string {
  return String(round(v, digits));
}

/** Mated, yet not positioned in the assembly frame: no local freedom does not stop its group from moving as a whole. */
export function notPositioned(info: Pick<SolveInstanceInfo, 'status' | 'grounded'>): boolean {
  return info.grounded === false && (info.status === 'constrained' || info.status === 'under_constrained');
}

/** Positioned with no local freedom, yet its group can still turn as a whole (absent `joint_dof`: an older solve, no claim). */
export function turnsWithGroup(info: Pick<SolveInstanceInfo, 'status' | 'grounded' | 'joint_dof'>): boolean {
  return info.status === 'constrained' && info.grounded === true && typeof info.joint_dof === 'number' && info.joint_dof > 0;
}

/** The label of an instance's solve status: a mated instance whose group still moves is constrained only relative to the
 *  other parts, never "fully constrained". */
export function solveStatusKey(info: Pick<SolveInstanceInfo, 'status' | 'grounded' | 'joint_dof'>) {
  return info.status === 'constrained' && (notPositioned(info) || turnsWithGroup(info))
    ? ('asm.solve.locally_constrained' as const)
    : (`asm.solve.${info.status}` as const);
}

/** What a mate's stored result says about redundancy (EC-A-02). `confirmed`: redundant by the joint check — its rows add
 *  no rank to the linearised system at the solved pose (a mate that only touches can still read so). `not_verified`: the local check (every other instance held) flagged it, the joint
 *  check did not reach it within its budget; never shown as redundant. `local_only`: a `redundant` label stored before the
 *  joint check existed — the older local check also marks mates that hold a group in place. Null: no claim. */
export type MateRedundancy = 'confirmed' | 'not_verified' | 'local_only' | null;

export function mateRedundancy(mate: Pick<Mate, 'status' | 'result'>): MateRedundancy {
  const recorded = mate.result?.redundancy;
  if (recorded === 'not_verified') return 'not_verified';
  if (mate.status !== 'redundant') return null;
  return recorded === 'confirmed' ? 'confirmed' : 'local_only';
}

/** At most `max` of `items`, with how many more of the `total` there are (a server list may be capped already); a null
 *  total (not recorded) claims no count, only that more are left out. */
export function shownList(items: string[], total: number | null, max: number, sep = ', '): string {
  const shown = items.slice(0, max);
  if (total === null) return shown.join(sep) + (items.length > shown.length ? ' …' : '');
  return shown.join(sep) + (total > shown.length ? ` … +${total - shown.length}` : '');
}

export const POSITIONING_ORDER = ['fully_positioned', 'locally_constrained', 'under_constrained', 'auto_placed', 'unplaced', 'unknown'] as const;
export type PositioningBucket = (typeof POSITIONING_ORDER)[number];

type Motion = { instance: string; motion: string; axis: number[] };

export interface PositioningWarning {
  code: string;
  /** Capped by the server; `instanceCount` counts them all. */
  instances: string[];
  instanceCount: number;
  /** Local free motions (every other instance held), capped by the server; `freeCount` counts them all. */
  free: Motion[];
  /** Null in a record made before the motions were counted (its list may be capped). */
  freeCount: number | null;
  /** Motions with the group (absent in records made before they were reported), capped like `free`. */
  jointFree: Motion[];
  jointFreeCount: number | null;
  message: string;
}

export interface MatePositioning {
  /** True only when every instance is fully positioned; null when the record leaves it unknown. */
  complete: boolean | null;
  /** Non-empty buckets in display order. */
  counts: { bucket: PositioningBucket; n: number }[];
  warnings: PositioningWarning[];
  /** All the warnings; the list is capped. */
  warningCount: number;
}

const objects = (v: unknown): Record<string, unknown>[] =>
  Array.isArray(v) ? v.filter((x): x is Record<string, unknown> => !!x && typeof x === 'object') : [];

/** The positioning summary of an `assembly.mate_residual` record; null for a record made before it was reported. */
export function matePositioning(record: CheckRecord | null): MatePositioning | null {
  const p = record?.positioning as { complete?: unknown; counts?: Record<string, unknown> } | null | undefined;
  if (!p || typeof p !== 'object') return null;
  const counts = p.counts ?? {};
  const motions = (v: unknown): Motion[] =>
    objects(v).map((f) => ({ instance: String(f.instance ?? ''), motion: String(f.motion ?? ''), axis: Array.isArray(f.axis) ? f.axis.map(Number) : [] }));
  const counted = (n: unknown, list: unknown[]) => (typeof n === 'number' ? Math.max(n, list.length) : null);
  const warnings = objects(record?.warnings).map((w) => {
    const instances = Array.isArray(w.instances) ? w.instances.map(String) : [];
    const free = motions(w.free);
    const jointFree = motions(w.joint_free);
    return {
      code: String(w.code ?? ''),
      instances,
      instanceCount: typeof w.instance_count === 'number' ? Math.max(w.instance_count, instances.length) : instances.length,
      free,
      freeCount: counted(w.free_count, free),
      jointFree,
      jointFreeCount: counted(w.joint_free_count, jointFree),
      message: String(w.message ?? ''),
    };
  });
  return {
    complete: typeof p.complete === 'boolean' ? p.complete : null,
    counts: POSITIONING_ORDER.map((bucket) => ({ bucket, n: Number(counts[bucket] ?? 0) || 0 })).filter((c) => c.n > 0),
    warnings,
    warningCount: typeof record?.warning_count === 'number' ? Math.max(record.warning_count, warnings.length) : warnings.length,
  };
}
