// Pure helpers of the requester's comparison panel (scoring E4 step 15): mark drafts, the bodies sent, the refusals that
// change what the panel shows, and the files a result lists. No React, no request.

import { isApiError } from '../../../api/client';
import {
  COMPARE_COMMENT_MAX, COMPARE_MARKS, type CompareMark, type CompareMarkChoice, type CompareMarkIn, type CompareRequest,
  type CompareResult, type CompareSubject,
} from '../../../api/evaluations';

/** What the person entered for one result. `requestId` is the mark's `client_request_id`: kept while the draft is unchanged
 * (a retry after a lost reply returns the first mark), drawn again on every edit (a changed mark is a new one). */
export interface MarkDraft { value: CompareMarkChoice | null; comment: string; requestId: string }

export const draftKey = (subjectId: string, label: string) => `${subjectId}:${label}`;

export const emptyDraft = (newId: () => string): MarkDraft => ({ value: null, comment: '', requestId: newId() });

export function editDraft(draft: MarkDraft, patch: Partial<Pick<MarkDraft, 'value' | 'comment'>>, newId: () => string): MarkDraft {
  return { ...draft, ...patch, requestId: newId() };
}

export const isChoice = (mark: CompareMark | string | null | undefined): mark is CompareMarkChoice =>
  (COMPARE_MARKS as readonly string[]).includes(mark ?? '');

/** The radio shown checked: the draft's choice, else the current mark when it is one of the choices (not `skipped`). */
export function shownChoice(draft: MarkDraft | undefined, current: CompareMark | null): CompareMarkChoice | null {
  return draft?.value ?? (isChoice(current) ? current : null);
}

/** A draft can be saved when it names a choice and differs from the current mark (another value, or a comment). */
export function canSave(draft: MarkDraft | undefined, current: CompareMark | null): boolean {
  if (!draft) return false;
  const value = shownChoice(draft, current);
  const comment = draft.comment.trim();
  if (value === null || comment.length > COMPARE_COMMENT_MAX) return false;
  return (draft.value !== null && draft.value !== current) || comment !== '';
}

/** The body of a mark: the result's current token, the draft's `client_request_id`, a trimmed comment only when given. */
export function markBody(draft: MarkDraft, result: Pick<CompareResult, 'mark' | 'token'>): CompareMarkIn | null {
  const value = shownChoice(draft, result.mark);
  if (value === null) return null;
  const comment = draft.comment.trim();
  return { value, ...(comment ? { comment } : {}), token: result.token, client_request_id: draft.requestId };
}

/** A refusal the panel answers with a state instead of an error line: the results changed (reload, draft kept), not all
 * in yet (in progress), expired, or not available (404: not the requester, no view, flag off). */
export type Refusal = 'changed' | 'not_ready' | 'expired' | 'gone';

export function refusalOf(e: unknown): Refusal | null {
  if (!isApiError(e)) return null;
  if (e.status === 409 && e.code === 'subject_changed') return 'changed';
  if (e.status === 409 && e.code === 'not_ready') return 'not_ready';
  if (e.status === 410) return 'expired';
  if (e.status === 404) return 'gone';
  return null;
}

/** The file the 3D view is drawn from: the mesh when listed, else the GLB; null when the result has neither. */
export function previewFile(files: readonly string[]): 'mesh.json' | 'model.glb' | null {
  return files.includes('mesh.json') ? 'mesh.json' : files.includes('model.glb') ? 'model.glb' : null;
}

/** The downloads a result offers, only for the files it lists. */
export function downloadsOf(files: readonly string[]): { file: 'model.step' | 'model.glb'; format: 'STEP' | 'GLB'; ext: string }[] {
  const all = [{ file: 'model.step', format: 'STEP', ext: 'step' }, { file: 'model.glb', format: 'GLB', ext: 'glb' }] as const;
  return all.filter((d) => files.includes(d.file));
}

/** The neutral download name the server also sends (`result-<label>.<ext>`). */
export const downloadName = (label: string, ext: string) => `result-${label}.${ext}`;

export const unmarkedCount = (subject: Pick<CompareSubject, 'results'>) => subject.results.filter((r) => r.mark === null).length;

/** The request with one subject replaced by the server's newer view of it. */
export function withSubject(req: CompareRequest, subject: CompareSubject): CompareRequest {
  return { ...req, subjects: req.subjects.map((s) => (s.id === subject.id ? subject : s)) };
}

/** The request with one subject shown in progress or expired (a refusal said so): its results are gone until a reload. */
export function withState(req: CompareRequest, subjectId: string, state: 'in_progress' | 'expired'): CompareRequest {
  return { ...req, subjects: req.subjects.map((s) => (s.id === subjectId ? { ...s, state, results: [], marked: false, reviews: null } : s)) };
}
