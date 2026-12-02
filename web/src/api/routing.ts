// Administrator routes of model routing (`server/app/api/routing.py`): the final fallback and its settings versions, each
// routed kind's ordered allowed list, their history and undo, what served (R2) and the proposals of a new first model (R4:
// their list, one with its frozen evidence and what holds now, approve and decline). Every route needs an administrator
// (403) and the `routing` flag (409 `feature_disabled`). Replies hold ids, versions, labels, provider kinds, model ids, route ids (16 hex
// characters), codes, the author's name and the administrator's reason; never a key, a key prefix, an address or a host.

import { request } from './client';
import type { EvalAuthor, EvalSlot } from './evaluation';
import type { UUID } from './types';

type Opt = { signal?: AbortSignal };

/** Equal to the server's `routing_rules.ROUTED_KINDS` (the evaluation kinds without `collab_review` and `other`), in the
 * order the view lists them. */
export const ROUTED_KINDS = ['part_model', 'drawing_to_model', 'drawing_2d', 'assembly', 'drawing_reading', 'main_agent', 'design_planning', 'spec_extraction'] as const;
export type RoutedKind = (typeof ROUTED_KINDS)[number];
/** At most this many models in one list (the server's `MAX_ENTRIES`). */
export const ROUTING_MAX_ENTRIES = 32;
/** The administrator's reason: 1-500 characters once surrounding spaces are stripped. */
export const ROUTING_REASON_MAX = 500;
/** Page size of a history (the server's default; its maximum is 100). */
export const ROUTING_HISTORY_PAGE = 20;

/** Where a version came from: `edit`, `undo`, or an approved proposal (`approval`, `return`; routing R4). */
export type RoutingSource = 'edit' | 'undo' | 'approval' | 'return';

/** One model of a list (or the final fallback), frozen when the version was written. */
export interface RoutingEntry {
  config_id: UUID;
  config_version: number;
  provider: string;
  model_id: string;
  label: string;
  route_id: string;
}

export interface RoutingSlotReadiness { ready: boolean; issue_codes: string[] }

/** A saved entry of the kind's newest version, checked now (no probe is run). */
export interface RoutingKindEntry extends RoutingEntry {
  position: number;
  /** Positions 1 and 2 are chain steps 1 and 2; later positions are allowed but never in a chain. */
  in_chain: boolean;
  slots: Partial<Record<EvalSlot, RoutingSlotReadiness>>;
  needs_missing: string[];
  simulated: boolean;
  /** Usable for at least one slot of the kind. */
  usable: boolean;
  /** `partial_slots`, `route_unknown`. */
  warnings: string[];
  issue_codes: string[];
}

/** Why a chain step would be skipped: `absent` (no model at this step), `duplicate`, `capability`, `not_ready`. */
export type ChainSkip = 'absent' | 'duplicate' | 'capability' | 'not_ready';
export type ChainStepSource = 'list' | 'default_for' | 'final_fallback';

export interface ChainStep {
  step: number;
  source: ChainStepSource | string;
  config_id: UUID | null;
  label: string | null;
  model_id: string | null;
  route_id: string | null;
  usable: boolean;
  skip: ChainSkip | string | null;
  issue_codes: string[];
}

/** Over the usable steps of a chain: none, one, or several on one route; null when they span two or more routes. */
export type RouteWarning = 'no_step' | 'single_step' | 'single_route';

export interface RoutingFit { usable: boolean; issue_codes: string[] }

interface RoutingVersionMeta {
  /** 0 when nothing was saved yet. */
  version: number;
  source: RoutingSource | string | null;
  undo_of_version: number | null;
  reason: string | null;
  author: EvalAuthor | null;
  created_at: string | null;
}

export interface RoutingKindView extends RoutingVersionMeta {
  kind: RoutedKind;
  slots: EvalSlot[];
  /** The slot whose default this kind's list sets, or null. */
  owns_slot: EvalSlot | null;
  effect: 'default_for' | 'after_takeover';
  entries: RoutingKindEntry[];
  /** Per slot of the kind: the chain built from the saved list (step 3 is the final fallback). */
  chains: Partial<Record<EvalSlot, ChainStep[]>>;
  route_warnings: Partial<Record<EvalSlot, RouteWarning | string | null>>;
  final_fallback_fit: RoutingFit | null;
}

/** A configuration as the add selects show it. */
export interface RoutingModel {
  config_id: UUID;
  label: string;
  provider: string;
  model_id: string;
  enabled: boolean;
  simulated: boolean;
  route_id: string;
  usable_for: Partial<Record<RoutedKind, boolean>>;
  issue_codes_for: Partial<Record<RoutedKind, string[]>>;
}

export interface RoutingKinds { kinds: RoutingKindView[]; models: RoutingModel[] }

/** A slot whose default a routing list sets. `applied` is false when another model holds the slot now (its default was
 * changed while the flag was off): writing the list again applies it. */
export interface RoutingSlotLock {
  kind: RoutedKind;
  list_version: number;
  config_id: UUID;
  label: string | null;
  applied: boolean;
}

export interface RoutingSettings extends RoutingVersionMeta {
  final_fallback: { entry: RoutingEntry; exists: boolean; usable: boolean; fit: Partial<Record<RoutedKind, RoutingFit>> } | null;
  /** Written since routing R2 (the settings write's optional `takeover_enabled`); new roots freeze it. */
  takeover_enabled: boolean;
  /** Written since routing R2 part B (the settings write's optional `hang_cover_enabled`); new roots freeze it. */
  hang_cover_enabled: boolean;
  /** Written since routing R4: the hourly check records proposals only while it is on (default off). */
  proposals_enabled: boolean;
  /** Seconds after an approval or a decline before the kind's next proposal; null: the kind's window. */
  quiet_period_s: number | null;
  /** Settings stored but not used yet; empty since routing R4 (every switch is written). */
  inactive: string[];
  slots: Partial<Record<EvalSlot, RoutingSlotLock | null>>;
}

export interface RoutingListVersion extends RoutingVersionMeta { kind: RoutedKind; entries: RoutingEntry[] }
export interface RoutingSettingsVersion extends RoutingVersionMeta {
  final_fallback: RoutingEntry | null;
  takeover_enabled: boolean;
  hang_cover_enabled: boolean;
  proposals_enabled: boolean;
  quiet_period_s: number | null;
}
export interface RoutingPage<T> { items: T[]; total: number }
export interface RoutingHistoryQuery { limit?: number; offset?: number }

export interface RoutingListIn { expected_version: number; config_ids: UUID[]; reason: string }
export interface RoutingUndoIn { expected_version: number; reason: string }
/** A switch absent: the server keeps the current value (a fallback-only save never turns takeover or hang cover off).
 * `quiet_period_s`: absent keeps it, null sets "the kind's window", else 3600-2592000 seconds. */
export interface RoutingSettingsIn {
  expected_version: number; final_fallback_config_id: UUID | null; takeover_enabled?: boolean; hang_cover_enabled?: boolean;
  proposals_enabled?: boolean; quiet_period_s?: number | null; reason: string;
}

// ─── what served (routing R2, `GET /admin/routing/served`) ─────────────────

/** The served view's page: default and largest (the server's `routing_served.PAGE` / `PAGE_MAX`). */
export const ROUTING_SERVED_PAGE = 50;
export type RoutingServedRank = 'first' | 'fallback' | 'final';
/** One step of a takeover: the configuration's current label (null once deleted), its model id and route id. */
export interface RoutingServedStep { label: string | null; model_id: string | null; route_id: string | null }
/** One takeover row: metadata only (never request or reply text, a person, a project or a link). */
export interface RoutingTakeover {
  id: UUID;
  outcome_id: UUID | null;
  at: string;
  kind: RoutedKind;
  slot: EvalSlot;
  from_step: number;
  to_step: number;
  at_start: boolean;
  from: RoutingServedStep;
  to: RoutingServedStep;
  reason_code: string;
  failure_class: string | null;
  stop_reason: string | null;
  /** The row names a person's stop: counted apart, never as a takeover. */
  person_stop: boolean;
  lost_ms: number;
  /** The step that served the request (null until its outcome is written). */
  served_rank: RoutingServedRank | null;
  duration_ms: number | null;
}
/** Per kind over the period's request outcomes; `requests` = the three `served` + `stopped_by_user` + `exhausted`. */
export interface RoutingServedTotals {
  kind: RoutedKind;
  requests: number;
  served: Record<RoutingServedRank, number>;
  started_later: number;
  stopped_by_user: number;
  exhausted: number;
  takeovers: number;
  person_stops: number;
}
export interface RoutingServed {
  period: { from: string; to: string };
  filters: { kind: RoutedKind | null; step: number | null; reason: string | null };
  items: RoutingTakeover[];
  total: number;
  limit: number;
  offset: number;
  totals: RoutingServedTotals[];
}
export interface RoutingServedQuery {
  kind?: RoutedKind | null;
  from?: string | null;
  to?: string | null;
  step?: 2 | 3 | null;
  reason?: string | null;
  limit?: number;
  offset?: number;
}

// ─── proposals (routing R4, `/admin/routing/proposals`) ─────────────────────

/** Page size of the answered proposals (the server's `PAGE`; its maximum is 100). */
export const ROUTING_PROPOSALS_PAGE = 20;
/** The quiet period's bounds in seconds (the server's `QuietPeriod`). */
export const ROUTING_QUIET_RANGE = { min: 3600, max: 2592000 } as const;
/** `change`: the leader becomes first; `return`: the model an approval moved down leads again and goes back first. */
export type RoutingProposalType = 'change' | 'return';
export type RoutingProposalStatus = 'open' | 'approved' | 'declined' | 'superseded' | 'withdrawn';
/** `answered` = approved or declined; `all` adds the superseded and withdrawn ones. */
export type RoutingProposalFilter = 'open' | 'answered' | 'all';
export type RoutingRankingSource = 'fixed' | 'live';
export type RoutingPolicy = 'standard' | 'turbo';
/** The evidence's four rankings, in the rule's deciding order (fixed before live, Standard before Turbo). */
export const ROUTING_EVIDENCE_KEYS = ['fixed/standard', 'fixed/turbo', 'live/standard', 'live/turbo'] as const;
export type RoutingEvidenceKey = (typeof ROUTING_EVIDENCE_KEYS)[number];

/** A model as the proposal froze it (its label then; null when it was unknown). */
export interface RoutingProposalModel { config_id: UUID | null; config_version: number | null; label: string | null; provider: string | null; model_id: string | null }
/** An identity of a frozen ranking: a configuration id (fixed; `provider/model` when unmapped) or `<id>@<version>` (live). */
export interface RoutingEvidenceIdentity { identity: string; config_id: string | null; config_version: number | null; earlier_version: boolean | null }
/** One comparison: `count` common cases (fixed) or pairs (live), the mean d and its interval. */
export interface RoutingEvidencePair {
  a: string; b: string; count: number | null; mean: number | null; interval: [number, number] | null; state: string; leader: string | null;
}
/** One ranking as the evidence keeps it; fixed adds its runs, live its period. */
export interface RoutingEvidenceRanking {
  state: string;
  leader: string | null;
  candidate: string | null;
  /** Fixed: the minimum of common cases; live: the kind's minimum of results. */
  minimum: number | null;
  identities: RoutingEvidenceIdentity[];
  pairs: RoutingEvidencePair[];
  reset_id: string | null;
  runs?: { run_id: string; identity: string; finished_at: string | null }[];
  period?: { from: string | null; to: string | null };
}
/** What the hourly check froze with a proposal (`evidence_hash` is its hash); an approval's `recheck` has its shape. */
export interface RoutingEvidence {
  rule: string;
  kind: RoutedKind;
  type: RoutingProposalType;
  decided_by: { source: RoutingRankingSource; policy: RoutingPolicy };
  first: RoutingProposalModel;
  proposed: RoutingProposalModel;
  list_version: number;
  rankings: Partial<Record<RoutingEvidenceKey, RoutingEvidenceRanking>>;
  computed_at: string;
  /** A return's approval time: its rankings count only what came after it. */
  after?: string | null;
}
/** What holds now (read when the page loads): the newest list version, its first model and the proposed model's
 * readiness; for an open proposal `outcome` is `list_changed` when the list moved since, else what the newest check found
 * (`proposal`: it held; null: no check names it, or that check skipped the kind as `moved`) and `checked_at` that check's
 * start. The page load never reads the rankings again (routing R4 step 11); an approval does. */
export interface RoutingProposalNow {
  list_version: number;
  first: { config_id: UUID; label: string | null } | null;
  outcome: string | null;
  checked_at: string | null;
  readiness: { usable: boolean; issue_codes: string[] };
}
export interface RoutingProposal {
  id: UUID;
  kind: RoutedKind;
  type: RoutingProposalType;
  policy: RoutingPolicy;
  source: RoutingRankingSource;
  status: RoutingProposalStatus;
  /** Why it closed unanswered (superseded: the rule's code; withdrawn: `list_changed`). */
  closed_reason: string | null;
  current: RoutingProposalModel;
  proposed: RoutingProposalModel;
  /** The list version the proposal was made against (an approval sends it back). */
  list_version: number;
  approved_list_version: number | null;
  evidence_hash: string;
  created_at: string;
  closed_at: string | null;
  answered_at: string | null;
  answered_by: EvalAuthor | null;
  answer_reason: string | null;
  quiet_until: string | null;
  /** One proposal's reply only (a page lists without them). */
  evidence?: RoutingEvidence;
  recheck?: RoutingEvidence | null;
  /** `GET proposals/{id}` only. */
  now?: RoutingProposalNow;
}
/** The codes one check recorded for one kind. */
export interface RoutingCheckOutcome {
  change: string | null;
  return: string | null;
  states?: Record<string, string>;
  proposal_id?: UUID | null;
  closed?: { id: UUID; status: string; reason: string }[];
}
export interface RoutingProposalCheck {
  id: UUID;
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  recorded: number;
  closed: number;
  outcomes: Partial<Record<RoutedKind, RoutingCheckOutcome>>;
}
export interface RoutingProposals { items: RoutingProposal[]; total: number; last_check: RoutingProposalCheck | null }
export interface RoutingProposalsQuery { status?: RoutingProposalFilter; kind?: RoutedKind | null; limit?: number; offset?: number }
/** What the page showed: its evidence hash and list version (a stale page is refused, nothing written). */
export interface RoutingApproveIn { expected_evidence_hash: string; expected_list_version: number; reason: string }
export interface RoutingApproved { proposal: RoutingProposal; kind: RoutingKindView }
export interface RoutingDeclined { proposal: RoutingProposal }

const BASE = '/admin/routing';
const page = (q: RoutingHistoryQuery) => ({ limit: q.limit ?? ROUTING_HISTORY_PAGE, offset: q.offset ?? 0 });

export const getRoutingSettings = (o: Opt = {}) => request<RoutingSettings>(`${BASE}/settings`, { signal: o.signal });
export const putRoutingSettings = (body: RoutingSettingsIn, o: Opt = {}) =>
  request<RoutingSettings>(`${BASE}/settings`, { method: 'PUT', body, signal: o.signal });
export const undoRoutingSettings = (body: RoutingUndoIn, o: Opt = {}) =>
  request<RoutingSettings>(`${BASE}/settings/undo`, { method: 'POST', body, signal: o.signal });
export const getRoutingSettingsHistory = (q: RoutingHistoryQuery = {}, o: Opt = {}) =>
  request<RoutingPage<RoutingSettingsVersion>>(`${BASE}/settings/history`, { query: page(q), signal: o.signal });
export const getRoutingServed = (q: RoutingServedQuery = {}, o: Opt = {}) =>
  request<RoutingServed>(`${BASE}/served`, { query: { ...q, limit: q.limit ?? ROUTING_SERVED_PAGE, offset: q.offset ?? 0 }, signal: o.signal });
export const getRoutingKinds = (o: Opt = {}) => request<RoutingKinds>(`${BASE}/kinds`, { signal: o.signal });
export const getRoutingKind = (kind: RoutedKind, o: Opt = {}) =>
  request<RoutingKindView>(`${BASE}/kinds/${encodeURIComponent(kind)}`, { signal: o.signal });
export const putRoutingList = (kind: RoutedKind, body: RoutingListIn, o: Opt = {}) =>
  request<RoutingKindView>(`${BASE}/kinds/${encodeURIComponent(kind)}/list`, { method: 'PUT', body, signal: o.signal });
export const undoRoutingList = (kind: RoutedKind, body: RoutingUndoIn, o: Opt = {}) =>
  request<RoutingKindView>(`${BASE}/kinds/${encodeURIComponent(kind)}/undo`, { method: 'POST', body, signal: o.signal });
export const getRoutingKindHistory = (kind: RoutedKind, q: RoutingHistoryQuery = {}, o: Opt = {}) =>
  request<RoutingPage<RoutingListVersion>>(`${BASE}/kinds/${encodeURIComponent(kind)}/history`, { query: page(q), signal: o.signal });
export const getRoutingProposals = (q: RoutingProposalsQuery = {}, o: Opt = {}) =>
  request<RoutingProposals>(`${BASE}/proposals`, {
    query: { status: q.status ?? 'open', kind: q.kind ?? null, limit: q.limit ?? ROUTING_PROPOSALS_PAGE, offset: q.offset ?? 0 }, signal: o.signal,
  });
export const getRoutingProposal = (id: UUID, o: Opt = {}) =>
  request<RoutingProposal>(`${BASE}/proposals/${encodeURIComponent(id)}`, { signal: o.signal });
export const approveRoutingProposal = (id: UUID, body: RoutingApproveIn, o: Opt = {}) =>
  request<RoutingApproved>(`${BASE}/proposals/${encodeURIComponent(id)}/approve`, { method: 'POST', body, signal: o.signal });
export const declineRoutingProposal = (id: UUID, reason: string, o: Opt = {}) =>
  request<RoutingDeclined>(`${BASE}/proposals/${encodeURIComponent(id)}/decline`, { method: 'POST', body: { reason }, signal: o.signal });
