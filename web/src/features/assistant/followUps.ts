import {
  isOrchestratorTurn, type AiConversationDetail, type AiMessage, type AiOperation, type AiRecoveryKind, type AiRecoveryRecord,
  type AiRecoveryStage, type AiSendBody,
} from '../../api/assistant';
import { ApiError, isApiError } from '../../api/client';
import { EMPTY_DRAFT, prepareSend, type ComposerDraft } from './drafts';
import { conversationEntries, journeyRecovery } from './journey';

/** Duplicate labels are one action; answer identity keeps identical choices in different replies separate. */
export function answerFollowUps(message: Pick<AiMessage, 'payload'>): string[] {
  const values = message.payload.follow_ups;
  return Array.isArray(values)
    ? [...new Set(values.filter((value): value is string => typeof value === 'string').map((value) => value.trim()).filter(Boolean))]
    : [];
}

/** The caller supplies the existing user/conversation draft key, never the mutable composer draft itself. */
export function followUpDraftKey(conversationDraftKey: string, messageId: string, text: string): string {
  return `${conversationDraftKey}.followup.${encodeURIComponent(JSON.stringify([messageId, text]))}`;
}

/** Agent replies can omit snapshots; only their exact owning operation can supply the saved context. */
export function followUpContext(message: Pick<AiMessage, 'operation_id' | 'target' | 'references'>,
  detail: Pick<AiConversationDetail, 'conversation' | 'operations'>): Pick<AiMessage, 'target' | 'references'> | null {
  if (!message.operation_id) return { target: message.target, references: message.references };
  const owner = detail.operations.find((op) => op.id === message.operation_id
    && op.conversation_id === detail.conversation.id);
  return owner ? { target: owner.request.target, references: owner.request.references } : null;
}

export type FollowUpAttempt = ComposerDraft & { attemptedBody: AiSendBody };

/** A retry replays the persisted envelope even if later messages, context or settings have changed. RC09-A03: under a
 * failed task the body names the failed operation it recovers (`recovery`), persisted with the rest. */
export function prepareFollowUp(message: Pick<AiMessage, 'target' | 'references'> | null, text: string,
  saved: ComposerDraft, gen: () => string, recovery?: AiSendBody['recovery']): FollowUpAttempt {
  if (saved.attemptedBody) return { ...saved, attemptedBody: saved.attemptedBody };
  if (!message) throw new ApiError(422, 'follow_up_context_missing', 'The saved option context is unavailable.');
  const target = message.target;
  if ((target && !target.key) || message.references.some((ref) => !ref.key)) {
    throw new ApiError(422, 'ref_not_in_composer', 'The saved option context has no reference key.');
  }
  const targetKey = target?.key ?? null;
  const referenceKeys = [...new Set(message.references.map((ref) => ref.key).filter((key) => key !== targetKey))];
  const draft = prepareSend({ ...EMPTY_DRAFT, text }, gen);
  return {
    ...draft,
    attemptedBody: {
      client_request_id: draft.requestId!, text, operation: 'auto', target_key: targetKey,
      reference_keys: referenceKeys, auto_references: false, ...(recovery ? { recovery } : {}),
    },
  };
}

/** RC09-A03: the failed operation a send from an answer's task recovers — in the task of the answer (or of the
 * operation that offers it), the failure the server derived (its focus first); null when it has none or the server
 * re-checked it as recovered (the failure stays as history: later sends are plain follow-ups). */
export function recoveryTarget(message: Pick<AiMessage, 'id' | 'operation_id'>, detail: Pick<AiConversationDetail, 'messages' | 'operations'>): AiOperation | null {
  const entry = conversationEntries(detail).find((e) => e.kind === 'journey' && (e.journey.messages.some((m) => m.id === message.id)
    || e.journey.operations.some((op) => op.id === message.operation_id)));
  const failure = entry?.kind === 'journey' ? journeyRecovery(entry.journey).failure : null;
  return failure?.recovery?.entry?.stage === 'recovered' ? null : failure;
}

/** RC09-A03: a recovery option's stage up to sending — offered (shown), drafted (its exact body persisted before the
 * network call, not yet recorded by the server), sent (recorded); recovered is the failure's (its task shows it). */
export function followUpStage(draft: Pick<ComposerDraft, 'attemptedBody'>, submitted: boolean): AiRecoveryStage {
  return submitted ? 'sent' : draft.attemptedBody ? 'drafted' : 'offered';
}

/** The server checks idempotency before its busy gate, so an uncertain attempt must remain retryable. */
export function followUpBlock(detail: Pick<AiConversationDetail, 'conversation' | 'operations'>,
  saved: Pick<ComposerDraft, 'attemptedBody'>): 'archived' | 'busy' | null {
  if (detail.conversation.archived) return 'archived';
  if (!saved.attemptedBody && detail.operations.some((op) => isOrchestratorTurn(op) && (op.status === 'pending' || op.status === 'running'))) return 'busy';
  return null;
}

// RC09-A01: the recovery previews on screen, so each recovery action sends the plan the person was shown
// (`expected_plan`) and a refused one reloads them (the move dialog's rewind_plan_changed handling).
const shownPlans = new Set<{ record: AiRecoveryRecord; reload: () => void; extend: boolean }>();

/** A recovery preview is on screen showing `record` (`extend`: a continue with more time, K4); the returned function
 * takes it off. */
export function showRecoveryPlan(record: AiRecoveryRecord, reload: () => void, extend = false): () => void {
  const shown = { record, reload, extend };
  shownPlans.add(shown);
  return () => { shownPlans.delete(shown); };
}

/** The plan_sha256 of the recovery of `operationId` with `kind` on screen (undefined: none is shown); `extend`: the
 * preview of a continue with more time, never the plain continue's; `staged`: of a stage retry (WP04), never the plain
 * continue's. */
export function shownRecoveryPlan(operationId: string, kind: AiRecoveryKind, extend = false, staged = false): string | undefined {
  return [...shownPlans].reverse().find((s) => s.record.of_operation === operationId && s.record.kind === kind && s.extend === extend
    && !!s.record.stages === staged)?.record.plan_sha256;
}

/** WP04 C16: the assembly revision an AI assembly request's run saved, when its drawing or delivery step failed in a way
 * another attempt can fix — "retry only drawings and delivery" runs those stages again on it (the canonical STEP stage
 * first; no part rebuilt, nothing placed, no model call), whatever the assembly step's own gaps (C17). Else null. The
 * server checks again (409 not_continuable / stale_base). */
export function stageRetryBase(op: AiOperation): string | null {
  if (op.status !== 'failed' || op.kind !== 'assembly_create' || !op.run || op.result?.kind !== 'assembly') return null;
  const steps = op.result.chain?.steps ?? [];
  const value = steps.find((s) => s.node_id === 'assembly')?.value;
  const revision = value && 'assembly_revision_id' in value ? value.assembly_revision_id ?? null : null;
  const failed = steps.some((s) => (s.node_id === 'drawings' || s.node_id === 'delivery') && s.status === 'failed' && s.error?.retryable !== false);
  return revision && failed ? revision : null;
}

/** Whether `error` is a 409 `recovery_plan_changed` of that recovery (nothing was written); its previews load again
 * and say so, and the person acts again on what they now show. */
export function recoveryPlanRefused(error: unknown, operationId: string, kind: AiRecoveryKind): boolean {
  if (!isApiError(error) || error.code !== 'recovery_plan_changed') return false;
  shownPlans.forEach(({ record, reload }) => { if (record.of_operation === operationId && record.kind === kind) reload(); });
  return true;
}
