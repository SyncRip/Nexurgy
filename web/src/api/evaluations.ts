// The requester's comparison of live evaluation results (`server/app/api/evaluations.py`, scoring E4). Only the person who
// sent the request reads it, while they can view its project and the `evaluation` flag is on: everyone else, administrators
// included, gets 404, as does every caller with the flag off; 410 `evaluation_expired` after the details expired. Replies
// carry labels (A, B, C), statuses, check counts, file names and opaque tokens: never a model, provider, which result was
// given to the person, a time or a digest. Contract: `.trellis/spec/backend/evaluation-live.md` §2.3, §3.4.

import { request } from './client';
import type { UUID } from './types';

type Opt = { signal?: AbortSignal };

/** The marks a person chooses (`compare.MARK_CHOICES`); `skipped` is written by the skip route only. */
export const COMPARE_MARKS = ['acceptable', 'not_acceptable', 'cannot_tell'] as const;
export type CompareMarkChoice = (typeof COMPARE_MARKS)[number];
export type CompareMark = CompareMarkChoice | 'skipped';
/** A comment's limit (`compare.COMMENT_MAX`); longer is 422 `comment_too_long`. */
export const COMPARE_COMMENT_MAX = 500;
/** The files a result may list (`compare.FILES`), in the server's order. */
export const COMPARE_FILES = ['mesh.json', 'model.glb', 'model.step'] as const;
export type CompareFile = (typeof COMPARE_FILES)[number];

/** The check every built result has, on the keys both writers fill; null for a result that was not built. */
export interface CompareCheck {
  /** `passed`, `passed_limited`, `failed`, `unknown`, ... (`OUTCOME_CHECK_STATUSES`). */
  status: string | null;
  /** `full`, `limited`, `unknown` or null. */
  scope: string | null;
  scope_reasons: string[];
  items_total: number | null;
  items_failed: number | null;
  items_not_evaluated: number | null;
  unrequested: number | null;
  /** The feature check's status code, or null. */
  features: string | null;
}

export interface CompareResult {
  label: string;
  /** `succeeded`, `failed` or `asked`. */
  status: string;
  check: CompareCheck | null;
  /** Only the files this result has; a served result may list a file another lacks. */
  files: string[];
  /** The person's current mark, or null. */
  mark: CompareMark | null;
  /** Sent back with a mark: another token is 409 `subject_changed`. Opaque, never shown. */
  token: string;
  /** A main-agent subject's one result: the reply the person already reads in the conversation. */
  reply_message_id?: string | null;
}

export type CompareSubjectState = 'ready' | 'in_progress' | 'expired';

export interface CompareSubject {
  id: UUID;
  /** `part_model` or `main_agent`. */
  task_kind: string;
  request_kind: string;
  operation_id: UUID;
  state: CompareSubjectState | string;
  expires_at: string;
  /** In label order; empty unless `ready`. */
  results: CompareResult[];
  /** Every result has the person's mark (`skipped` counts). */
  marked: boolean;
  /** Null until `marked`; then the review texts written so far. */
  reviews: { label: string; text: string }[] | null;
}

export interface CompareRequest { root_op_id: UUID; subjects: CompareSubject[] }
export interface CompareWaiting { items: { root_op_id: UUID; subjects: UUID[] }[] }

export interface CompareMarkIn { value: CompareMarkChoice; comment?: string; token: string; client_request_id: UUID }

const BASE = '/evaluations';
const enc = encodeURIComponent;

/** The requests of one of the person's conversations whose comparison is ready and waits for a mark (the card notice). */
export const listCompareRequests = (conversationId: UUID, o: Opt = {}) =>
  request<CompareWaiting>(`${BASE}/requests`, { query: { conversation_id: conversationId }, signal: o.signal });
/** One request's comparison: each subject the person may see. 404 (not theirs, flag off), 410 `evaluation_expired`. */
export const getCompareRequest = (rootOpId: UUID, o: Opt = {}) => request<CompareRequest>(`${BASE}/requests/${enc(rootOpId)}`, { signal: o.signal });
/** One file of a labelled result (streamed by this route, never `/blobs`). */
export const getCompareFile = (subjectId: UUID, label: string, name: string, o: Opt = {}) =>
  request<Blob>(`${BASE}/subjects/${enc(subjectId)}/results/${enc(label)}/${enc(name)}`, { as: 'blob', signal: o.signal });
/** 201 new, 200 a repeat of the `client_request_id`; 409 `not_ready` / `subject_changed` / `idempotency_conflict`, 410. */
export const postCompareMark = (subjectId: UUID, label: string, body: CompareMarkIn, o: Opt = {}) =>
  request<{ mark: { label: string; value: CompareMark }; subject: CompareSubject }>(
    `${BASE}/subjects/${enc(subjectId)}/results/${enc(label)}/marks`, { method: 'POST', body, signal: o.signal });
/** Every result the person has not marked becomes `skipped`; 409 `not_ready`, 410. */
export const postCompareSkip = (subjectId: UUID, body: { client_request_id: UUID }, o: Opt = {}) =>
  request<{ skipped: string[]; subject: CompareSubject }>(`${BASE}/subjects/${enc(subjectId)}/skip`, { method: 'POST', body, signal: o.signal });
