// CAD tools of unified complementary CAD modeling (server app/cad/tool_policy.py, app/cad/tool_registry.py,
// services/engine_pipeline.py): the tool table, the tool policy of a project / request, and the modeling record of an
// operation. Four tools each create and edit; a request runs review → edit → re-review and picks a tool per
// operation. `preferred_tool` is a preference (never a lock); `allowed_tools` is a hard limit for every operation and
// recovery. The AI provider / model is a different setting.

import { request } from './client';
import { saveBlob } from './blobs';
import type { CandidateLayer, ISODateTime, UUID } from './types';

type Opt = { signal?: AbortSignal };
const enc = encodeURIComponent;

/** Canonical order (server cad_engines/protocol.py TOOLS). */
export const CAD_TOOLS = ['cadquery', 'build123d', 'ocp', 'simplecadapi'] as const;
export type CadTool = (typeof CAD_TOOLS)[number];
export type PreferredTool = 'auto' | CadTool;

/** What a person sets (project PATCH body, running change): `preferred_tool` is `auto` or one of `allowed_tools`. */
export interface CadToolPolicy {
  preferred_tool: PreferredTool;
  allowed_tools: CadTool[];
}

/** project.cad_tools and op.request.cad_tools: the v2 policy snapshot. */
export interface CadToolsSnapshot extends CadToolPolicy {
  v: 2;
  source: 'project' | 'node' | 'default';
  project_version?: number | null;
}

export type Reason = { code: string; detail: string };

/** One tool of GET /cad/tools; `reason` is set exactly when it is unavailable (env_missing, unhealthy). */
export interface CadToolInfo {
  id: CadTool;
  label: string;
  available: boolean;
  reason: Reason | null;
  versions: Record<string, string | null>;
  capabilities: { ops?: string[]; loops?: string[]; segments?: string[]; paths?: string[]; modes?: string[]; notes?: string[] };
}

/** GET /cad/tools. */
export interface CadToolCatalog {
  tools: CadToolInfo[];
  api: { profile: Record<string, string>; runtime: Record<string, unknown>; problems: string[] };
  checked_at: ISODateTime;
}

export type ModelingStatus = 'fully_conformant' | 'failed' | 'cancelled' | 'budget_exhausted';
/** Who built a candidate: a tool's worker, a heal job (always `ocp`), the parent revision, or nothing changed
 *  (`unchanged`: the current model reviewed as the new design). */
export type Executor = 'parent' | 'worker' | 'heal' | 'unchanged';

/** U useful, D useful within `first_useful_s`, F fully conformant, C D and F within `seconds` (empty while planning). */
export interface ModelingFacts {
  useful?: boolean;
  timely_delivery?: boolean;
  fully_conformant?: boolean;
  timely_conformance?: boolean;
  t_useful_s?: number | null;
  t_conformant_s?: number | null;
  no_change_needed?: boolean;
}

export interface ToolDecision {
  kind: 'create' | 'edit';
  preferred: PreferredTool;
  allowed: CadTool[];
  order: CadTool[];
  selected: CadTool | null;
  reason: Reason;
  candidates: { tool: CadTool; available: boolean; supported: boolean | null; reason: Reason | null }[];
}

export interface ModelingOperation {
  n: number;
  kind: 'create' | 'edit';
  purpose: 'create' | 'edit' | 'rebuild';
  source?: string | null;
  reason?: string | null;
  decisions: ToolDecision[];
  /** Attempt ids (ModelingRecord.attempts). */
  attempts: string[];
  status: 'running' | 'accepted' | 'failed';
  /** The accepted candidate's `g`. */
  candidate: string | null;
}

type Check = { status: string; [k: string]: unknown };

export interface CandidateReview {
  readback: Check & { message?: string };
  /** The design review's check against the race result: passed / not_applicable / unknown / failed / not_run. A race
   *  candidate's or a heal's review has none: agreement between the race's candidates replaces it. */
  intended?: Check & { reason?: string };
  requirements: Check & { passed?: string[]; failed?: string[]; unknown?: string[] };
  regressed?: string[];
}

export interface ModelingCandidate {
  g: string;
  operation: number | null;
  attempt: string | null;
  tool: CadTool | null;
  executor: Executor;
  step_sha256: string;
  review: CandidateReview | null;
  accepted: boolean;
}

export interface ModelingAttempt {
  id: string;
  tool: CadTool;
  kind: string;
  executor: Executor;
  operation: number;
  status: string;
  /** `detail`: why a job never launched (memory_wait, slot_wait …); `code`: a finer failure (exchange_infidelity). */
  error: { category: string; message: string; code?: string; detail?: string } | null;
  ms: number | null;
}

/** The last policy change of a running request; `pending` takes effect from the next operation. */
export interface ToolSwitch extends CadToolPolicy {
  seq: number;
  requested_at: ISODateTime;
  status: 'pending' | 'applied' | 'rejected';
}

export type Budget = { candidates?: number; tool_jobs?: number; seconds?: number; first_useful_s?: number; reserve_s?: number };

/** standard = largest agreement group, then tool preference; turbo_ai = the AI decision; turbo_single = the only
 *  eligible candidate (no AI call); turbo_fallback = the AI answer was not usable, so the standard rule decided. */
export type RaceRule = 'standard' | 'turbo_ai' | 'turbo_single' | 'turbo_fallback';

/** The Turbo decision (server app/ai/race_decision.py): an AI decision (`ai_turbo`), or the standard rule's pick after
 *  an unusable answer (`rule`, with `fallback`). Never a person's choice. */
export interface RaceDecision {
  id: string;
  /** The winning candidate id. */
  adopted: string;
  tool: string;
  basis: string;
  author: 'ai_turbo' | 'rule';
  alternatives: string[];
  fallback: { code: string; message: string; answer?: string | null } | null;
  simulated?: boolean;
}

/** One race = one candidate round of the LLM loop. Ids point into the record's `attempts` / `candidates`. */
export interface Race {
  n: number;
  round: number;
  members: CadTool[];
  window_s: number;
  /** Time spent waiting for a worker slot (counted against the window). */
  waited_s: number;
  attempts: string[];
  /** Candidate ids (`g`) reviewed in this race. */
  candidates: string[];
  /** Agreement groups: candidate ids that are geometrically equivalent. */
  groups: string[][];
  winner: string | null;
  rule: RaceRule | null;
  /** The winner's agreement group is the winner alone (server `candidate_review.Choice.single_source`). */
  single_source?: boolean;
  decision: RaceDecision | null;
  agreement_tolerance_mm?: number;
}

/** One heal job (server app/cad/healing.HealRecord): H1 shape repair, H2 feature repair or H3 confined edit, always
 *  on `ocp`; an H2 / H3 job ends with H1 in the same job. */
export interface HealRecord {
  n: number;
  step: 'H1' | 'H2' | 'H3';
  tool: 'ocp';
  /** The exact bytes healed (STEP or BREP). */
  input_sha256: string;
  /** The healed STEP; null when the job wrote no part. */
  output_sha256: string | null;
  /** H2: the strategy that succeeded; null for H1, H3, a plain-op success, or when none succeeded. */
  strategy: string | null;
  attempt: string;
  review: CandidateReview | null;
  /** The output replaced its input from here on. */
  accepted: boolean;
  round: number;
  /** H2: the target op; H3: the edited op; H1: null. */
  op: string | null;
  candidate: string | null;
  /** The worker's heal report (protocol HEAL; only what the panel reads); null when the job ended without a result. */
  report: { rejected_reason: string[] | null } | null;
}

/** Finding kinds (server cad_engines/protocol.py SEVERITY_ORDER), most severe first. */
export type FindingKind = 'invalid_topology' | 'open_edges' | 'boolean_argument' | 'fillet_failure' | 'requirement'
  | 'tolerance' | 'small_entity';
export type EntityKind = 'vertex' | 'edge' | 'wire' | 'face' | 'shell' | 'solid';

/** A protocol FINDING: `entities` are 1-based MapShapes indices of the diagnosed file; `severity` is the kind's index. */
export interface Finding {
  id: string;
  source: 'occt' | 'requirements' | 'simplecadapi';
  kind: FindingKind;
  severity: number;
  op: string | null;
  entities: Partial<Record<EntityKind, number[]>>;
  measured: Record<string, unknown> | null;
  expected: Record<string, unknown> | null;
  detail: string;
}

/** One diagnosis (server app/cad/diagnosis.DiagnosisRecord): every finding of the full report, ranked; diagnosis never
 *  decides eligibility, the winner or acceptance. */
export interface DiagnosisRecord {
  n: number;
  round: number;
  /** The diagnosed candidate; null for a failing op's prefix. */
  candidate: string | null;
  input_sha256: string;
  /** Attempt ids, diagnose first, then the helpers' inspect jobs. */
  attempts: string[];
  report_sha256: string;
  findings: Finding[];
  /** Helper tool -> its state ({} without helpers). */
  helpers: Record<string, 'ok' | 'unavailable' | 'timeout' | 'failed'>;
  used_by: 'llm' | 'h2';
}

/** op.result.engine once finished; GET /ai/operations/{id}/engine while it runs (plus `switch`). Every
 *  build of a design is a race of the allowed workers (server services/engine_pipeline.py RaceBuilder), with
 *  agreement groups, a winner rule and — under Turbo — the AI decision, then heal jobs and diagnoses. */
export interface ModelingRecord {
  v: 3;
  policy: CadToolPolicy & { source?: string };
  status: ModelingStatus | null;
  stage: string;
  error: { category: string; message: string; alternatives?: string[] } | null;
  facts: ModelingFacts;
  operations: ModelingOperation[];
  candidates: ModelingCandidate[];
  attempts: ModelingAttempt[];
  /** The best useful candidate; `blob_sha256` once stored for a request that stopped before it was fully conformant. */
  best: { g: string; step_sha256: string; tool: CadTool | null; executor: Executor; at_s: number; blob_sha256?: string } | null;
  tools_used: CadTool[];
  policy_changes: { at: ISODateTime; from: CadToolPolicy; to: CadToolPolicy; operation: number | null }[];
  ledger: { limits: Budget; used: Budget };
  races: Race[];
  heals: HealRecord[];
  diagnoses: DiagnosisRecord[];
  switch?: ToolSwitch | null;
  /** AC01: the kept candidates as the result state reads them (GET engine only; older servers: absent). */
  kept?: CandidateLayer | null;
}

/** A v3 record, else null (records of the retired flows are not shown). */
export const modelingRecord = (x: unknown): ModelingRecord | null =>
  x && typeof x === 'object' && (x as { v?: unknown }).v === 3 ? (x as ModelingRecord) : null;

export const getCadTools = (o: Opt = {}) => request<CadToolCatalog>('/cad/tools', { signal: o.signal });

export const getOperationEngine = (id: UUID, o: Opt = {}) => request<ModelingRecord>(`/ai/operations/${enc(id)}/engine`, { signal: o.signal });

/**
 * Change the tool policy of a running operation (202 {seq}); it applies from the next operation on. A field left out
 * keeps the last one. `expected_seq` is the last change's seq the page saw (0: none).
 * 409 not_running / invalid_cad_tools / tool_unavailable / seq_conflict.
 */
export const switchOperationTools = (id: UUID, body: Partial<CadToolPolicy> & { expected_seq: number }, o: Opt = {}) =>
  request<{ seq: number }>(`/ai/operations/${enc(id)}/cad-tools`, { method: 'POST', body, signal: o.signal });

/** Download a kept useful (not fully conformant) model of a stopped request as STEP: the one stored as `sha256`
 * (AC39: the server serves it only when its bytes still match; 410 once gone, 503 while the storage is away). */
export async function downloadBestStep(id: UUID, sha256: string, o: Opt = {}): Promise<void> {
  const blob = await request<Blob>(`/ai/operations/${enc(id)}/engine/best.step?sha=${enc(sha256)}`, { as: 'blob', signal: o.signal });
  saveBlob(blob, `useful-${sha256.slice(0, 12)}.step`);
}
