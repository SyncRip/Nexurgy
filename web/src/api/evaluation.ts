// Administrator routes of model evaluation (`server/app/api/evaluation.py`): settings, the per-kind lists of models that
// take part, prices, the queue, and (scoring E4) the scoreboard, its window, resets, reassessments, the score reload and
// the index of benchmark runs, (scoring E5) the reviewers, reviewer tests and reviewer item sets, and (scoring E6) the
// expiry report and its dry-run switch. Every route needs an administrator (403) and the `evaluation` flag (409
// `feature_disabled`), but for `GET` / `PUT /expiry`, which answer with the flag off too. Responses hold ids, numbers,
// codes and configuration labels only; a job never carries its params, and no reply holds a packet, a review text or
// request text (the expiry report: counts and times only, never a key, a text or a person).

import { request } from './client';
import type { UUID } from './types';

type Opt = { signal?: AbortSignal };

/** Equal to the server's `EVAL_MODES`. */
export const EVAL_MODES = ['with_evaluations', 'primary_and_fallback'] as const;
export type EvalMode = (typeof EVAL_MODES)[number];
/** Equal to the server's `EVAL_KINDS`, in the order the views list them. */
export const EVAL_TASK_KINDS = ['part_model', 'drawing_to_model', 'drawing_2d', 'assembly', 'drawing_reading', 'collab_review', 'main_agent', 'design_planning', 'spec_extraction', 'other'] as const;
export type EvalTaskKind = (typeof EVAL_TASK_KINDS)[number];
/** Equal to the server's `EVAL_JOB_KINDS` / `EVAL_JOB_STATUSES` / `EVAL_NOT_RUN_REASONS` / `EVAL_WORKER_ROLES`. */
export const EVAL_JOB_KINDS = ['redo', 'review', 'fixed_case', 'reviewer_test'] as const;
export type EvalJobKind = (typeof EVAL_JOB_KINDS)[number];
export const EVAL_JOB_STATUSES = ['queued', 'running', 'succeeded', 'failed', 'cancelled', 'not_run'] as const;
export type EvalJobStatus = (typeof EVAL_JOB_STATUSES)[number];
export const EVAL_NOT_RUN_REASONS = ['max_wait', 'yielded', 'settings_off', 'model_removed', 'model_unavailable', 'uncommitted_base', 'inputs_unavailable', 'over_budget', 'test_jobs_disabled'] as const;
export type EvalNotRunReason = (typeof EVAL_NOT_RUN_REASONS)[number];
export const EVAL_WORKER_ROLES = ['dedicated', 'fallback'] as const;
export type EvalWorkerRole = (typeof EVAL_WORKER_ROLES)[number];
/** The model slots a kind's configurations are checked under (`MODEL_SLOTS`). */
export type EvalSlot = 'assistant' | 'modeling' | 'intake' | 'planning';

export interface EvalAuthor {
  kind: 'human' | 'agent';
  user_id: UUID | null;
  agent_id: UUID | null;
  /** Null when the person or agent was removed. */
  name: string | null;
}

/** The newest dedicated worker seen within 60 s. */
export interface EvalWorkerSeen { threads: number; cad_slots: number; seen_s: number }

export interface EvalSettings {
  version: number;
  mode: EvalMode;
  parallel_limit: number;
  reviewers_per_result: number;
  max_wait_redo_s: number;
  max_wait_review_s: number;
  detail_days: number;
  expiry_dry_run: boolean;
  /** Null for the seed version. */
  author: EvalAuthor | null;
  created_at: string | null;
  /** Fields stored now and used by a later slice (empty since scoring E6; the view marks none). */
  inactive: string[];
  worker: EvalWorkerSeen | null;
}

export interface EvalSettingsIn {
  expected_version: number;
  mode: EvalMode;
  parallel_limit: number;
  reviewers_per_result: number;
  max_wait_redo_s: number;
  max_wait_review_s: number;
  detail_days: number;
  /** Sent only when changed (absent: the server copies it). `false` turns deletion on: the view asks first. */
  expiry_dry_run?: boolean;
}

/** Equal to the server's `expiry.REASONS`: why a request's details are due. */
export const EVAL_EXPIRY_REASONS = ['lifetime', 'project_removed', 'requester_removed'] as const;
export type EvalExpiryReason = (typeof EVAL_EXPIRY_REASONS)[number];
/** Equal to the server's `EVAL_DETAIL_KINDS`. */
export const EVAL_DETAIL_KINDS = ['inputs', 'check_report', 'review_text', 'mark_comment', 'packet'] as const;
export type EvalDetailKind = (typeof EVAL_DETAIL_KINDS)[number];

/** The newest orphan pass (its audit row): folders and keys removed (dry: that would be), the folders kept and why, and
 * whether its time budget cut it short. */
export interface EvalOrphanPass {
  at: string;
  dry_run: boolean;
  folders: number;
  keys: number;
  young: number;
  unexpired: number;
  not_subject: number;
  cut: boolean;
}

/** `GET /expiry` (scoring E6, P25): database counts on the database's clock (`as_of`); `version` is the settings version
 * the switch names. Counts and times only: no key, no text, no id of a person or a request. */
export interface EvalExpiryReport {
  as_of: string;
  version: number;
  dry_run: boolean;
  detail_days: number;
  due: { subjects: number; oldest_expire_at: string | null } & Record<EvalExpiryReason, number>;
  would_remove: { details: Record<EvalDetailKind, number>; call_bodies: number; open_jobs: number };
  expired: { subjects: number; last_at: string | null };
  /** Null before the first orphan pass. */
  orphans: EvalOrphanPass | null;
}

export interface EvalKindModel {
  config_id: UUID;
  label: string;
  provider: string;
  model_id: string;
  takes_part: boolean;
  /** Written by model routing only. */
  priority_position: number | null;
  enabled: boolean;
  simulated: boolean;
  /** Per slot of the kind: is the configuration usable (no probe is run). */
  ready: Partial<Record<EvalSlot, boolean>>;
}

export interface EvalKind {
  kind: EvalTaskKind;
  roles: string[];
  slots: EvalSlot[];
  window_s: number;
  min_results: number;
  version: number;
  models: EvalKindModel[];
}

export interface EvalPrice {
  config_id: UUID;
  label: string;
  model_id: string;
  /** The newest price row; null when the model never had a price. */
  price_id: UUID | null;
  /** Fen per million tokens; null = unknown, never 0. */
  in_fen_per_mtok: number | null;
  out_fen_per_mtok: number | null;
  created_at: string | null;
}

export interface EvalPriceIn {
  expected_price_id: UUID | null;
  in_fen_per_mtok: number | null;
  out_fen_per_mtok: number | null;
}

export interface EvalJob {
  id: UUID;
  kind: EvalJobKind;
  task_kind: EvalTaskKind | null;
  status: EvalJobStatus;
  priority: number;
  attempt: number;
  max_attempts: number;
  yields: number;
  /** A running job asked to stop: it stays running until its monitor's next tick. */
  cancel_requested: boolean;
  enqueued_at: string | null;
  /** Null for a job that never expires (fixed cases, reviewer tests). */
  deadline_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  not_run_reason: EvalNotRunReason | null;
  error_code: string | null;
  worker_id: string | null;
  model: { config_id: UUID; label: string; model_id: string } | null;
  /** The test executor's name of a test-only job. */
  test: string | null;
  subject_id: UUID | null;
  run_id: UUID | null;
}

export interface EvalWorker {
  worker_id: string;
  role: EvalWorkerRole;
  seen_s: number;
  code_version: string | null;
  threads: number;
  cad_slots: number;
}

export interface EvalQueue {
  limit_now: number;
  counts: Record<EvalJobKind, Record<EvalJobStatus, number>>;
  /** Seconds the oldest queued job of each kind has waited; null when none waits. */
  oldest_wait_s: Record<EvalJobKind, number | null>;
  not_run: Record<EvalNotRunReason, number>;
  running: EvalJob[];
  workers: EvalWorker[];
  /** Seconds within which a presence row counts as a running process (the server's `fallback.WORKER_FRESH_S`). */
  worker_fresh_s: number;
}

export interface EvalJobsPage { items: EvalJob[]; total: number }
export interface EvalJobsQuery { status?: EvalJobStatus | null; kind?: EvalJobKind | null; limit?: number; offset?: number }

/** Page size of the job list (the server's default; its maximum is 200). */
export const EVAL_JOBS_PAGE = 50;

const BASE = '/admin/evaluation';

export const getEvalSettings = (o: Opt = {}) => request<EvalSettings>(`${BASE}/settings`, { signal: o.signal });
export const putEvalSettings = (body: EvalSettingsIn, o: Opt = {}) =>
  request<EvalSettings>(`${BASE}/settings`, { method: 'PUT', body, signal: o.signal });
/** The expiry report; with the flag off too (P4). */
export const getEvalExpiry = (o: Opt = {}) => request<EvalExpiryReport>(`${BASE}/expiry`, { signal: o.signal });
/** The dry-run switch alone (a new settings version; 409 `version_conflict`), with the flag off too. The Settings view
 * (flag on) saves the dry run with its form through `putEvalSettings`; this is the route that stays when the flag is off. */
export const putEvalExpiry = (body: { expected_version: number; expiry_dry_run: boolean }, o: Opt = {}) =>
  request<EvalExpiryReport>(`${BASE}/expiry`, { method: 'PUT', body, signal: o.signal });
export const getEvalKinds = (o: Opt = {}) => request<EvalKind[]>(`${BASE}/kinds`, { signal: o.signal });
export const putEvalKindModels = (kind: EvalTaskKind, body: { expected_version: number; models: { config_id: UUID; takes_part: boolean }[] }, o: Opt = {}) =>
  request<EvalKind>(`${BASE}/kinds/${encodeURIComponent(kind)}/models`, { method: 'PUT', body, signal: o.signal });
export const getEvalPrices = (o: Opt = {}) => request<EvalPrice[]>(`${BASE}/prices`, { signal: o.signal });
export const putEvalPrice = (configId: UUID, body: EvalPriceIn, o: Opt = {}) =>
  request<EvalPrice>(`${BASE}/prices/${encodeURIComponent(configId)}`, { method: 'PUT', body, signal: o.signal });
export const getEvalQueue = (o: Opt = {}) => request<EvalQueue>(`${BASE}/queue`, { signal: o.signal });
export const getEvalJobs = (q: EvalJobsQuery = {}, o: Opt = {}) =>
  request<EvalJobsPage>(`${BASE}/jobs`, { query: { status: q.status, kind: q.kind, limit: q.limit ?? EVAL_JOBS_PAGE, offset: q.offset ?? 0 }, signal: o.signal });
/** A queued job ends cancelled now; a running one gets `cancel_requested`. 404 unknown, 409 `job_finished` (`details.status`). */
export const cancelEvalJob = (id: UUID, o: Opt = {}) =>
  request<{ job: EvalJob }>(`${BASE}/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST', signal: o.signal });

// ─── scores (scoring E4: evaluation-live.md §3.6-§3.8) ──────────────────────

/** Equal to the server's execution policies; a board, a figure and a ranking each hold exactly one (never pooled). */
export const EVAL_POLICIES = ['turbo', 'standard'] as const;
export type EvalPolicy = (typeof EVAL_POLICIES)[number];
/** Bounds of `PATCH /kinds/{kind}` (the server's `WINDOW_RANGE`, `MIN_RESULTS_RANGE`). */
export const EVAL_WINDOW_RANGE = [3600, 2592000] as const;
export const EVAL_MIN_RESULTS_RANGE = [1, 1000] as const;
/** A reset's or a reassessment's reason, trimmed: 1-500 characters. */
export const EVAL_REASON_MAX = 500;

/** A ranking's state. Fixed adds `not_run` (a case family exists, no run ranks yet). */
export type EvalRankState = 'clear' | 'not_separable' | 'not_enough_results' | 'not_ranked' | 'not_run';
/** A rate with its Wilson interval; `rate` null when `of` is 0; `state` `not_enough_results` below the kind's minimum. */
export interface EvalRate { count: number; of: number; rate: number | null; wilson: [number, number] | null; state: 'ok' | 'not_enough_results' }
/** `status` `unknown` when any result lacks its tokens: the sums are then not shown (unknown is never 0). */
export interface EvalTokens { in: number | null; out: number | null; status: 'known' | 'unknown' }
/** Fen; `status` `unknown` without a price or with unknown tokens (never shown as 0). */
export interface EvalCost { fen: number | null; status: 'known' | 'unknown' }
/** Median wall time; null below the minimum of timed results. `basis`: served = the whole operation, redo = `design()`. */
export interface EvalTime { median_wall_ms: number | null; timed: number; basis?: 'operation' | 'redo_design' | string }

export interface EvalLiveFigures {
  config_id: string | null;
  config_version: number | null;
  providers: string[];
  model_ids_reported: string[];
  results: number;
  served: number;
  extra: number;
  /** By outcome class and by the `not_run` reason of ended jobs. */
  availability: { classes: Record<string, number>; not_run: Record<string, number>; total: number };
  asked: number;
  check_fail_rate: EvalRate;
  judged_pass_rate: EvalRate;
  marked_pass_rate: EvalRate;
  reviewed_pass_rate: EvalRate;
  coverage: { judged: number; of: number; share: number | null };
  limited_passes: number;
  tokens: { served: EvalTokens; evaluation: EvalTokens };
  cost: { served: EvalCost; evaluation: EvalCost };
  time: { served: EvalTime; evaluation: EvalTime };
  verdicts: Record<string, number>;
}

/** One live model identity of the period, or a configuration taking part without results (`figures` null). */
export interface EvalBoardModel {
  config_id: UUID | null;
  config_version: number | null;
  label: string | null;
  provider: string | null;
  model_id: string | null;
  takes_part: boolean;
  /** The figures are of an older configuration version (null: removed configuration). */
  earlier_version: boolean | null;
  figures: EvalLiveFigures | null;
  /** Scoring E5: the reviews this identity's results received in the period (counted: by a qualified reviewer of another
   * model), by verdict (`pass`, `fail`, `unknown`, `invalid`). */
  reviews: { received: number; counted: number; by_verdict: Record<string, number> };
  /** The reviews it wrote of this kind in the period, how many count, and their tokens and cost (unknown, never 0; none
   * written is 0 tokens). */
  reviewing: { written: number; counted: number; tokens: EvalTokens; cost: EvalCost };
}

/** A live identity is `<config id>@<config version>`. */
export interface EvalLiveIdentity {
  key: string;
  config_id: UUID | null;
  config_version: number | null;
  earlier_version: boolean | null;
  label: string | null;
  provider: string | null;
  model_id: string | null;
  results: number;
  with_verdict: number;
  passed: number;
  failed: number;
  verdicts: Record<string, number>;
  judged_pass_rate: EvalRate;
}

/** The candidate against one rival over the subjects both have a verdict on (`pairs`); `interval` of the mean d. */
export interface EvalLivePair { a: string; b: string; pairs: number; mean: number | null; interval: [number, number] | null; state: EvalRankState; leader: string | null }

export interface EvalLiveRanking {
  /** False for a kind never ranked from live work (only `part_model` is). */
  source: boolean;
  state: EvalRankState;
  candidate: string | null;
  leader: string | null;
  single_model: boolean;
  min_results: number;
  seed: number;
  resamples: number;
  identities: EvalLiveIdentity[];
  pairs: EvalLivePair[];
  /** Results judged by marks and reviews, and by a failed check. */
  basis: { judged: number; check: number };
}

/** A fixed-case identity is the configuration id when mapped, else `<provider>/<model id>` or `run:<id>`. */
export interface EvalFixedIdentity {
  identity: string;
  config_id: UUID | null;
  recorded_config_id: UUID | null;
  config_version: number | null;
  label: string | null;
  provider: string | null;
  model_id: string | null;
  mapped: boolean;
  earlier_version: boolean | null;
  runs: UUID[];
  figures: { results: number; passed: number; judged: number; rate: number | null; wilson: [number, number] | null; asked: number; availability: Record<string, number> };
}

export interface EvalFixedPair { a: string; b: string; cases: number; mean: number | null; interval: [number, number] | null; state: EvalRankState; leader: string | null; inputs_differ: number; only_a: number; only_b: number }

export interface EvalApartRun { run_id: UUID; identity: string; label: string | null; arm: string; purpose: string; variant: Record<string, unknown>; simulated: boolean; status: string; finished_at: string | null; reason: string }

export interface EvalFixedRanking {
  /** False with neither a case family nor a loaded run: `not_ranked`. */
  source: boolean;
  state: EvalRankState;
  candidate: string | null;
  leader: string | null;
  single_model: boolean;
  min_cases: number;
  seed: number;
  resamples: number;
  identities: EvalFixedIdentity[];
  means: Record<string, number>;
  runs: { run_id: UUID; identity: string; families: string[]; batch_id: UUID | null; arm: string; purpose: string; k: number; finished_at: string | null }[];
  pairs: EvalFixedPair[];
  families: { family: string; runs: Record<string, UUID>; state: EvalRankState; candidate: string | null; leader: string | null; single_model: boolean; means: Record<string, number>; pairs: EvalFixedPair[] }[];
  apart: EvalApartRun[];
  apart_total: number;
  /** Configurations taking part in the kind without a ranked run. */
  not_run: UUID[];
}

export interface EvalPeriod {
  from: string | null;
  to: string | null;
  window_s: number;
  /** `reset`: the period starts at the kind's newest reset (later than now - window). */
  starts_at: 'window' | 'reset';
  results: number;
}

export interface EvalReset { id: UUID; occurred_at: string | null; reason: string | null; reassessment_id: UUID | null; author: EvalAuthor | null }

export interface EvalEpoch {
  epoch: number;
  reset_id: UUID | null;
  from: string | null;
  to: string | null;
  current: boolean;
  results: number;
  models: { config_id: UUID | null; config_version: number | null; results: number; availability: number }[];
}

/** `GET /scoreboard`: one kind under one policy. `fixed` and `live` are two rankings; there is no combined field. */
export interface EvalScoreboard {
  kind: EvalTaskKind;
  policy: EvalPolicy;
  window_s: number;
  min_results: number;
  /** The kind's version (`expected_version` of a window PATCH). */
  version: number;
  period: EvalPeriod;
  /** The kind's newest reset (`expected_reset_id` of the next reset), null when none. */
  reset: EvalReset | null;
  fixed: EvalFixedRanking;
  live: EvalLiveRanking;
  models: EvalBoardModel[];
  epochs: EvalEpoch[];
  time_basis: Record<string, string>;
  notes: string[];
  /** Routing R4's line (null with the `routing` flag off or for a kind that is never routed; absent from an older server). */
  routing?: EvalRoutingLine | null;
}

/** The kind's open proposal (the proposed model's label frozen with it) and the newest hourly check's codes for the kind. */
export interface EvalRoutingLine {
  proposal: { id: UUID; type: 'change' | 'return' | string; policy: string; source: string; label: string | null } | null;
  check: { at: string; change: string | null; return: string | null } | null;
}

export interface EvalVerdictOf { verdict: 'PASSED' | 'FAILED' | null; basis: string }
export interface EvalPairs {
  kind: EvalTaskKind;
  policy: EvalPolicy;
  a: string;
  b: string;
  period: EvalPeriod;
  total: number;
  /** Opaque subject ids, each side's verdict and its basis, d (+1, -1, 0; null without both verdicts). */
  pairs: { subject_id: UUID; a: EvalVerdictOf; b: EvalVerdictOf; d: number | null }[];
}

export interface EvalKindWindowIn { expected_version: number; window_s?: number; min_results?: number }
export interface EvalResetIn { reason: string; expected_reset_id: UUID | null }
export interface EvalReassessmentIn { reason: string; client_request_id: UUID }

/** The commands an operator runs for one kind and policy with case families (nothing is queued). */
export interface EvalReassessCommands {
  kind: EvalTaskKind;
  policy: EvalPolicy;
  k: number;
  families: { family: string; version: string }[];
  pack: string[];
  runs: { config_id: UUID; label: string; model_id: string; command: string }[];
  load: string;
}
export interface EvalReassessment { reassessment_id: UUID; reason: string; resets: (EvalReset & { kind: EvalTaskKind })[]; queued: number; commands: EvalReassessCommands[] }

export interface EvalReloadCounts { files: number; bad_files: number; lines: number; bad_lines: number; repeats: number; inserted: number; present: number; refused: number; exports_restored: number }
/** The score events' counts, and (scoring E5) the closed reviewer tests' under `reviewer_tests`. */
export interface EvalScoresReload extends EvalReloadCounts { reviewer_tests: EvalReloadCounts }

/** Why a loaded run does not rank (the server's `APART_REASONS`). */
export const EVAL_APART_REASONS = ['simulated', 'imported', 'arm', 'variant', 'stopped_cap', 'before_reset'] as const;

/** One loaded benchmark run (`eval_runs`): numbers and codes, never artifact paths. */
export interface EvalRun {
  id: UUID;
  batch_id: UUID | null;
  kind: EvalTaskKind;
  policy: EvalPolicy;
  arm: string;
  purpose: string;
  variant: Record<string, unknown>;
  simulated: boolean;
  status: string;
  k: number;
  model: { identity: string; config_id: UUID | null; recorded_config_id: UUID | null; config_version: number | null; label: string | null; provider: string | null; model_id: string | null; mapped: boolean; earlier_version: boolean | null };
  code_version: string | null;
  code_tree_sha256: string | null;
  case_sets: { family: string | null; version: string | null; manifest_sha256: string | null; cases: number }[];
  cases: number;
  figures: {
    results: number;
    expected: number | null;
    passed: number;
    judged: number;
    rate: number | null;
    wilson: [number, number] | null;
    asked: number;
    availability: Record<string, number>;
    calls: number;
    tokens: EvalTokens;
    cost: EvalCost;
    median_wall_ms: number | null;
  };
  /** Ranks in the Fixed ranking: not removed and no `apart_reason`. */
  eligible: boolean;
  /** One of `EVAL_APART_REASONS` (a newer server's code is shown raw), null when the run may rank. */
  apart_reason: string | null;
  started_at: string | null;
  finished_at: string | null;
  loaded_at: string | null;
  loader: EvalAuthor | null;
  removed_at: string | null;
}
export interface EvalRunsPage { items: EvalRun[]; total: number }
export interface EvalRunsQuery { kind?: EvalTaskKind | null; policy?: EvalPolicy | null; removed?: boolean; limit?: number; offset?: number }
/** Page size of the run list (the server's default; its maximum is 200). */
export const EVAL_RUNS_PAGE = 50;

export const getEvalScoreboard = (q: { kind: EvalTaskKind; policy: EvalPolicy }, o: Opt = {}) =>
  request<EvalScoreboard>(`${BASE}/scoreboard`, { query: { kind: q.kind, policy: q.policy }, signal: o.signal });
/** The period's subjects where the live identities `a` and `b` both have a result. */
export const getEvalPairs = (kind: EvalTaskKind, q: { a: string; b: string; policy: EvalPolicy }, o: Opt = {}) =>
  request<EvalPairs>(`${BASE}/scoreboard/${encodeURIComponent(kind)}/pairs`, { query: { a: q.a, b: q.b, policy: q.policy }, signal: o.signal });
/** The kind's window and / or minimum; 409 `version_conflict` for a stale `expected_version`. Answers the kind. */
export const patchEvalKind = (kind: EvalTaskKind, body: EvalKindWindowIn, o: Opt = {}) =>
  request<EvalKind>(`${BASE}/kinds/${encodeURIComponent(kind)}`, { method: 'PATCH', body, signal: o.signal });
/** One reset of the kind (both policies); 409 `version_conflict` when a reset newer than `expected_reset_id` exists. */
export const postEvalReset = (kind: EvalTaskKind, body: EvalResetIn, o: Opt = {}) =>
  request<{ kind: EvalTaskKind; reset: EvalReset }>(`${BASE}/kinds/${encodeURIComponent(kind)}/reset`, { method: 'POST', body, signal: o.signal });
/** One reset per kind under one id and the benchmark commands to run; queues nothing. A repeat answers the first. */
export const postEvalReassessment = (body: EvalReassessmentIn, o: Opt = {}) =>
  request<EvalReassessment>(`${BASE}/reassessments`, { method: 'POST', body, signal: o.signal });
/** Load the exported score events back (after a database reset); 409 `export_running`. */
export const postEvalScoresReload = (o: Opt = {}) =>
  request<EvalScoresReload>(`${BASE}/scores/reload`, { method: 'POST', signal: o.signal });
export const getEvalRuns = (q: EvalRunsQuery = {}, o: Opt = {}) =>
  request<EvalRunsPage>(`${BASE}/runs`, { query: { kind: q.kind, policy: q.policy, removed: q.removed || undefined, limit: q.limit ?? EVAL_RUNS_PAGE, offset: q.offset ?? 0 }, signal: o.signal });
/** The run leaves the Fixed ranking and the list (its files stay). 404 unknown, 409 `run_removed`. */
export const removeEvalRun = (id: UUID, o: Opt = {}) =>
  request<{ run: EvalRun }>(`${BASE}/runs/${encodeURIComponent(id)}/remove`, { method: 'POST', signal: o.signal });

// ─── reviewers (scoring E5: evaluation-review.md) ─────────────────────────

/** Equal to the server's `PACKET_MODES`: an `image` test qualifies a reviewer; a `text` test is an experiment, never
 * counted. */
export const EVAL_PACKET_MODES = ['image', 'text'] as const;
export type EvalPacketMode = (typeof EVAL_PACKET_MODES)[number];
/** A reviewer identity's status: its qualification (the newest `passed` / `failed` test), else `running`, else
 * `incomplete` (the newest test ended incomplete or cancelled), else `untested`. */
export type EvalReviewerStatus = 'untested' | 'running' | 'passed' | 'failed' | 'incomplete';
export type EvalReviewerTestStatus = 'running' | 'passed' | 'failed' | 'incomplete' | 'cancelled';
/** P17 as the server scores a test (`review_rules`, rule `p17/1`): the Wilson 95 % lower bound of the caught share of the
 * counted wrong items at least `minLowerBound`, and at most `maxRightFailed` of the right items failed. The replies do
 * not carry the rule, so the web repeats it for the lower-bound bar's mark and the rule line. */
export const EVAL_REVIEWER_RULE = { minLowerBound: 0.7, maxRightFailed: 0.2, ruleVersion: 'p17/1' } as const;

/** One item class of a closed test: how many items and how the reviewer answered them. */
export interface EvalClassCounts { items: number; pass: number; fail: number; unknown: number; invalid: number }
/** An item set's counts: `wrong` is the counted wrong items (request, geometry, natural); `check` is in `by_class` only. */
export interface EvalItemSetCounts { right: number; wrong: number; by_class: Record<string, number> }

/** The test an identity's status names (its numbers null while it runs; tokens null: unknown). */
export interface EvalIdentityTest {
  id: UUID;
  status: EvalReviewerTestStatus | string;
  trigger: 'auto' | 'manual' | string;
  /** Counted wrong items caught (`fail`) of `n`. */
  catch: number | null;
  n: number | null;
  lower_bound: number | null;
  right_failed: number | null;
  right_items: number | null;
  by_class: Record<string, EvalClassCounts> | null;
  tokens_in: number | null;
  tokens_out: number | null;
  created_at: string | null;
  finished_at: string | null;
}

/** One reviewer identity (kind, configuration, configuration version, prompt version, packet mode) of an existing
 * configuration. `current`: the configuration's version and the prompt version of now. */
export interface EvalReviewerIdentity {
  config_id: UUID;
  label: string;
  model_id: string;
  config_version: number;
  prompt_version: string;
  packet_mode: EvalPacketMode | string;
  current: boolean;
  status: EvalReviewerStatus | string;
  test: EvalIdentityTest | null;
  /** A test of this identity running now (a re-test never hides a pass). */
  running_test_id: UUID | null;
  /** Every review of the kind this identity wrote, and how many count now. */
  reviews: { written: number; counted: number };
}

export interface EvalReviewers {
  kind: EvalTaskKind;
  prompt_version: string;
  item_set: { id: UUID; family: string; version: string; counts: EvalItemSetCounts } | null;
  identities: EvalReviewerIdentity[];
}

/** One reviewer test (`label` null once the configuration is gone; `provider` / `model_id` its copies). The numbers are
 * null while it runs; tokens null are unknown, never 0. */
export interface EvalReviewerTest {
  id: UUID;
  kind: EvalTaskKind;
  config_id: UUID | null;
  label: string | null;
  provider: string | null;
  model_id: string | null;
  config_version: number;
  prompt_version: string;
  packet_mode: EvalPacketMode | string;
  item_set: { id: UUID; family: string; version: string } | null;
  trigger: 'auto' | 'manual' | string;
  status: EvalReviewerTestStatus | string;
  items: number;
  wrong_items: number | null;
  wrong_caught: number | null;
  right_items: number | null;
  right_failed: number | null;
  unknown: number | null;
  invalid: number | null;
  check_items: number | null;
  check_caught: number | null;
  lower_bound: number | null;
  by_class: Record<string, EvalClassCounts> | null;
  rule_version: string | null;
  tokens_in: number | null;
  tokens_out: number | null;
  /** Who started a manual test (an automatic one has none). */
  actor: EvalAuthor | null;
  created_at: string | null;
  finished_at: string | null;
}
export interface EvalReviewerTestsPage { items: EvalReviewerTest[]; total: number }
export interface EvalReviewerTestsQuery { kind?: EvalTaskKind | null; config_id?: UUID | null; limit?: number; offset?: number }
/** Page size of the test list (the server's default; its maximum is 200). */
export const EVAL_REVIEWER_TESTS_PAGE = 50;

/** One item of a test: the team's item (`class`, `expected`, `what`; null when the set cannot be read) and the reviewer's
 * answer (`status` the item job's; `verdict` / `valid` once it succeeded). Never a packet. */
export interface EvalReviewerTestItem {
  key: string;
  class: string | null;
  expected: 'pass' | 'fail' | string | null;
  what: string | null;
  status: EvalJobStatus | string | null;
  verdict: string | null;
  valid: boolean | null;
}
export interface EvalReviewerTestDetail { test: EvalReviewerTest; items: EvalReviewerTestItem[]; items_available: boolean }

export interface EvalReviewerItemSet {
  id: UUID;
  kind: EvalTaskKind;
  family: string;
  version: string;
  prompt_version: string;
  counts: EvalItemSetCounts;
  manifest_sha256: string;
  /** The newest unarchived set of its kind. */
  current: boolean;
  loaded_at: string | null;
  archived_at: string | null;
  loader: EvalAuthor | null;
}

export interface EvalReviewerTestIn { kind: EvalTaskKind; config_id: UUID; packet_mode: EvalPacketMode }

/** The kind's current item set and its reviewer identities. 404 for an unknown kind. */
export const getEvalReviewers = (kind: EvalTaskKind, o: Opt = {}) =>
  request<EvalReviewers>(`${BASE}/reviewers`, { query: { kind }, signal: o.signal });
/** Reviewer tests, newest first. */
export const getEvalReviewerTests = (q: EvalReviewerTestsQuery = {}, o: Opt = {}) =>
  request<EvalReviewerTestsPage>(`${BASE}/reviewer-tests`, { query: { kind: q.kind, config_id: q.config_id, limit: q.limit ?? EVAL_REVIEWER_TESTS_PAGE, offset: q.offset ?? 0 }, signal: o.signal });
/** The test and its items (the team's truth and the reviewer's answers; never a packet). 404 unknown. */
export const getEvalReviewerTest = (id: UUID, o: Opt = {}) =>
  request<EvalReviewerTestDetail>(`${BASE}/reviewer-tests/${encodeURIComponent(id)}`, { signal: o.signal });
/** A manual test of the configuration's current identity (it spends: one call per item). 404 unknown configuration;
 * 409 `no_item_set` / `item_set_unavailable` / `test_running`; 422 `model_not_usable` (`details.reason`). */
export const postEvalReviewerTest = (body: EvalReviewerTestIn, o: Opt = {}) =>
  request<{ test: EvalReviewerTest }>(`${BASE}/reviewer-tests`, { method: 'POST', body, signal: o.signal });
/** The test ends cancelled. 404 unknown, 409 `test_finished` (`details.status`). */
export const cancelEvalReviewerTest = (id: UUID, o: Opt = {}) =>
  request<{ test: EvalReviewerTest }>(`${BASE}/reviewer-tests/${encodeURIComponent(id)}/cancel`, { method: 'POST', signal: o.signal });
/** The loaded reviewer item sets with their counts (never a packet or a truth). */
export const getEvalReviewerItems = (kind?: EvalTaskKind | null, o: Opt = {}) =>
  request<{ items: EvalReviewerItemSet[] }>(`${BASE}/reviewer-items`, { query: { kind: kind ?? undefined }, signal: o.signal });

