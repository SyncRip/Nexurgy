// Run progress (server/app/services/run_progress.py): the execution process of a run — its stages, their work
// units, the model calls behind them and the decisions taken — for the conversation card and the run page.
// Metadata only (no prompt or reply text). Also sent as `event: progress` on GET /runs/{id}/events.

import { request } from './client';

type UUID = string;
type Opt = { signal?: AbortSignal };
const enc = encodeURIComponent;

export interface ProgressCalls {
  count: number;
  failed: number;
  /** Calls whose purpose is a repair (e.g. modeling_repair). */
  repairs: number;
  /** Real usage only; a missing provider count keeps that dimension unknown. */
  tokens_in: number | null;
  tokens_out: number | null;
  usage: UsageBreakdown;
  latency_ms: number;
  started_at: string | null;
  purposes: string[];
  last_error: { code: string | null; failure_class: string | null; diagnostic_code?: string | null } | null;
  details: ProgressCall[];
}

/** known: the provider reported both counts; unknown: a count is missing; estimated: an interrupted turn's worst case. */
export type CallUsageKind = 'known' | 'unknown' | 'estimated';

/** RC11-A05 (server trace.Usage): the provider-reported tokens summed per dimension, apart from the calls whose count is
 *  unknown (never 0) and those counted only at their worst case (never known usage). */
export interface UsageBreakdown {
  known_in: number;
  known_out: number;
  unknown_calls: number;
  estimated_calls: number;
}

export interface ProgressCall {
  id: UUID;
  purpose: string | null;
  attempt: number | null;
  /** RC11-A04: the logical call this HTTP request belongs to and its number in it (from 1). */
  call_id?: string | null;
  http_attempt?: number | null;
  /** RC11-A05: null for a simulated call. */
  usage?: CallUsageKind | null;
  status: string;
  simulated: boolean;
  started_at: string | null;
  latency_ms: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
  request_id: string | null;
  error: { code: string | null; failure_class: string | null; diagnostic_code?: string | null } | null;
}

export interface ProgressAssumption {
  kind: 'assumption';
  id?: string | null;
  subject?: string | null;
  field?: string | null;
  text?: string | null;
  basis?: string | null;
  adopted?: unknown;
  unit?: string | null;
  author?: string | null;
  trigger?: string | null;
  affected?: string[] | null;
  sources?: string[] | null;
  alternatives?: unknown[] | null;
  state?: string | null;
  problems?: string[] | null;
  confirmation?: { decision?: string | null } | null;
  replaced_by?: unknown;
  owner?: { type: string; id: string; label?: string; rev_no?: number; version_no?: number } | string | null;
  at?: string | null;
}

export type ProgressDecision =
  | ProgressAssumption
  | { kind: 'check_skipped'; checks: string[] }
  /** BHD1 AC28: `count` logical repairs; `retries` HTTP requests that repeated a call (absent before). */
  | { kind: 'repair'; count: number; retries?: number };

export interface ProgressError {
  code?: string;
  message?: string;
  stage?: string;
  recovery?: string;
  failure_class?: string;
  diagnostic_code?: string | null;
  /** BHD1 AC28: what the checker itself could not do (a checker_error, no verdict on the geometry). */
  checker_stage?: 'reference' | 'selection' | string;
  /** K7: the limit involved — `unit` (the part's own CAD time) or the run / step limit (run_time, node_time, calls,
   * cancelled, lease_lost) — in seconds. */
  budget?: { layer: string | null; limit_s?: number | null; used_s?: number | null; remaining_s?: number | null;
    /** The calls cap counts requests, not seconds. */
    limit?: number | null; used?: number | null; remaining?: number | null };
}

/** K3: a part definition's own CAD time, kept across attempts and restarts. `bound`: the layer that bounded its latest
 * window (unit: its own time; node / run: the step's or the run's deadline came first). */
export interface ProgressUnitBudget {
  cap_s: number | null;
  extended_s: number;
  used_s: number | null;
  remaining_s: number | null;
  window_s: number | null;
  bound: 'unit' | 'node' | 'run' | string | null;
  /** Set while the step's current attempt models it (UTC ISO). */
  running_since: string | null;
  /** AC40 (absent from older servers): the open execution's time so far on the server's clock (null: none runs), what
   * remains once it is charged what its window allows of that time (never below 0; settled: `remaining_s`), and the
   * server time of that estimate. `used_s` / `remaining_s` stay the settled ledger. */
  elapsed_open_s?: number | null;
  remaining_live_s?: number | null;
  server_now?: string;
  extensions: { seq: number; seconds: number; source: 'policy' | 'approval' | string }[];
}

/** built / failed / blocked / needs_clarification / not_started (assembly build steps), pending (not built yet while
 * the stage runs), done (a unit known only from its model calls). */
export type ProgressUnitStatus = 'built' | 'failed' | 'blocked' | 'needs_clarification' | 'not_started' | 'pending' | 'done';

export interface ProgressUnit {
  /** "definition:D-02", "spec_chunk:1", "skeleton:1", "spec_resolve", … */
  key: string;
  kind: string;
  title: string | null;
  quantity: number | null;
  status: ProgressUnitStatus | string;
  attempts: number | null;
  source?: string | null;
  revision: { id: UUID; part_id: UUID; label: string; status: string; size: number[] | null; operations: { op: string; count: number }[] } | null;
  /** Assembly definitions (absent before AC35; null: unknown): its revision was not modeled by this run's step. */
  reused?: boolean | null;
  calls: ProgressCalls | null;
  decisions: ProgressDecision[];
  error: ProgressError | null;
  /** K3 (assembly definitions, absent before round 6): its own CAD time. */
  budget?: ProgressUnitBudget | null;
}

export interface ProgressStage {
  node_id: string;
  node_type: string;
  label: string | null;
  status: string;
  attempt: number;
  started_at: string | null;
  finished_at: string | null;
  /** RC10-A04: each attempt of the stage (its retries apart). */
  attempts?: ProgressAttempt[];
  units: ProgressUnit[];
  units_truncated: boolean;
  calls: ProgressCalls;
  decisions: ProgressDecision[];
  error: ProgressError | null;
  /** J / K7: why the finished step started no further unit (stopped_by: runtime_budget, budget, calls_unverifiable, …)
   * and how many units were started / never started; null while it runs. */
  stop?: { stopped_by: string; not_started: number; started: number | null } | null;
}

export interface ProgressAttempt {
  attempt: number;
  started_at: string | null;
  finished_at: string | null;
  status: string;
  code: string | null;
}

/** Immutable committed outputs; no live/latest lookup is needed to preview a drawing. */
export type ProgressDrawing =
  | { kind: 'drawing'; id: UUID; node_id: string; model_revision_id: UUID | null; manifest_sha256: string | null }
  | { kind: 'assembly_drawing'; id: UUID; node_id: string; assembly_revision_id: UUID; manifest_sha256: string; completeness: string };

export interface RunProgress {
  run_id: UUID;
  status: string;
  policy: string;
  simulated: boolean;
  started_at: string | null;
  finished_at: string | null;
  totals: {
    calls: number;
    failed_calls: number;
    tokens_in: number | null;
    tokens_out: number | null;
    usage: UsageBreakdown;
    assumptions: number;
    units: number;
    units_built: number;
  };
  truncated: boolean;
  stages: ProgressStage[];
  /** Optional for older progress responses. Metadata arrives only after the saved package commits. */
  drawings?: ProgressDrawing[];
  /** RC11-A05: the whole request this run belongs to (main-agent turns and every run it started); null without one. */
  request_usage?: (UsageBreakdown & { operations: number; runs: number; calls: number }) | null;
}

/** GET /runs/{id}/progress — same access as the run detail. */
export const getRunProgress = (runId: UUID, o: Opt = {}) => request<RunProgress>(`/runs/${enc(runId)}/progress`, { signal: o.signal });
