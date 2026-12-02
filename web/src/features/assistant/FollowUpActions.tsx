import { ArrowRight, Check, Clock3, Loader2, RotateCcw, TriangleAlert } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import {
  previewAiRecovery, type AiConversationDetail, type AiFailurePoint, type AiMessage, type AiRecoveryItem, type AiRecoveryKind,
  type AiRecoveryObject, type AiRecoveryRecord, type AiRetryStage,
} from '../../api/assistant';
import { ApiError } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';
import { useAssistantSession } from './AssistantProvider';
import { AsError, opKindLabel, RefChip, revisionStepText, tk } from './common';
import {
  answerFollowUps, followUpBlock, followUpContext, followUpDraftKey, followUpStage, prepareFollowUp, recoveryPlanRefused, recoveryTarget,
  showRecoveryPlan, shownRecoveryPlan,
} from './followUps';
import { conversationEntries } from './journey';
import { focusJourney } from './JourneyNavigator';
import { newRequestId, requestRecorded } from './model';
import { toolLabel } from './TurnCard';

/** Explicit answer actions use their saved context and leave the person's composer draft untouched. */
export function FollowUpActions({ message, detail, historical = false }: {
  message: AiMessage; detail: AiConversationDetail; historical?: boolean;
}) {
  const { t } = useI18n();
  const { drafts, store, bumpList } = useAssistantSession();
  const [sendingKey, setSendingKey] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, unknown>>({});
  const [acknowledged, setAcknowledged] = useState<ReadonlySet<string>>(() => new Set());
  const sending = useRef(false);
  const mounted = useRef(true);
  const revealRequest = useRef<string | null>(null);
  const group = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const hintId = useId();
  const conversationId = detail.conversation.id;
  const draftKey = drafts.key(conversationId);
  const context = followUpContext(message, detail);
  // RC09-A03: under a failed task each option is a recovery of its failed operation (offered → drafted → sent)
  const recovering = recoveryTarget(message, detail);
  const actions = answerFollowUps(message).map((text, index) => {
    const key = followUpDraftKey(draftKey, message.id, text);
    const draft = drafts.read(key);
    const submitted = requestRecorded(draft.requestId, detail) || !!draft.requestId && acknowledged.has(draft.requestId);
    return { text, key, number: index + 1, draft, submitted, block: followUpBlock(detail, draft), contextMissing: !context && !draft.attemptedBody,
      stage: followUpStage(draft, submitted) };
  });

  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  // Only the explicit activation below requests navigation. Polls/restored attempts never send or jump on mount.
  useEffect(() => {
    if (!revealRequest.current || !group.current) return;
    const entry = conversationEntries(detail).find((item) => item.kind === 'journey'
      && item.journey.request.payload.client_request_id === revealRequest.current);
    if (entry?.kind === 'journey' && focusJourney(group.current.closest('.as-panel') ?? group.current, entry.journey)) {
      revealRequest.current = null;
    }
  }, [detail]);

  const submit = async (key: string, text: string) => {
    // Read again: a previous mount (dock/full handover) may already have attempted this action.
    const saved = drafts.read(key);
    if (sending.current || followUpBlock(detail, saved) || (!context && !saved.attemptedBody) || requestRecorded(saved.requestId, detail)
      || saved.requestId && acknowledged.has(saved.requestId)) return;
    sending.current = true;
    setSendingKey(key);
    setErrors((previous) => ({ ...previous, [key]: null }));
    try {
      const attempt = prepareFollowUp(context, text, saved, newRequestId, recovering
        ? { of_operation: recovering.id, kind: 'follow_up', expected_plan: shownRecoveryPlan(recovering.id, 'follow_up') } : undefined);
      drafts.write(key, attempt); // Persist the exact body and identity before the first network operation.
      revealRequest.current = attempt.requestId;
      const result = await store.send(conversationId, attempt.attemptedBody);
      if (!requestRecorded(attempt.requestId, {
        messages: [result.message], operations: result.operation ? [result.operation] : [],
      })) throw new ApiError(0, 'follow_up_response_missing', 'The option submission has not been confirmed.');
      // Keep this one-shot identity after success so reloads continue to show Submitted.
      if (mounted.current) setAcknowledged((previous) => new Set([...previous, attempt.requestId!]));
      bumpList();
    } catch (error) {
      // RC09-A01: not the plan shown any more (nothing was sent): the preview loads again and the option is offered again
      const replanned = !!recovering && recoveryPlanRefused(error, recovering.id, 'follow_up');
      if (replanned) drafts.remove(key);
      if (mounted.current) setErrors((previous) => ({ ...previous, [key]: replanned ? null : error }));
      void store.refresh(conversationId);
    } finally {
      sending.current = false;
      if (mounted.current) setSendingKey(null);
    }
  };

  if (detail.conversation.archived || !actions.length) return null;
  const isUncertain = (action: typeof actions[number]) => !action.submitted && !!action.draft.attemptedBody;
  const renderGroup = (options: typeof actions, section: 'current' | 'retry' | 'history') => {
    if (!options.length) return null;
    const failed = options.find((action) => !action.submitted && errors[action.key]);
    const retry = options.some(isUncertain);
    const busy = options.some((action) => !action.submitted && action.block === 'busy');
    const unavailable = options.some((action) => !action.submitted && action.contextMissing);
    const status = options.some((action) => action.key === sendingKey) ? t('as.followups.sending') : [
      failed || retry ? t('as.followups.retryHint') : '',
      unavailable ? t('as.err.follow_up_context_missing') : '',
      busy ? t('as.followups.busyHint') : '',
      !failed && !retry && !busy && !unavailable && options.some((action) => action.submitted) ? t('as.followups.submittedHint') : '',
    ].filter(Boolean).join(' ');
    return <div className="as-followups-group" role="group" aria-labelledby={`${titleId}-${section}`} aria-describedby={`${hintId}-${section}`}>
      <div className="as-followups-heading">
        <h4 id={`${titleId}-${section}`}>{t(section === 'retry' ? 'as.followups.retry' : 'as.followups.title')}</h4>
        <span id={`${hintId}-${section}`} className="as-followups-hint">{t('as.followups.hint')}</span>
      </div>
      {context && (context.target || context.references.length > 0) && <div className="as-snap as-followups-context">
        <span className="as-snap-label">{t('as.followups.context')}</span>
        {context.target && <RefChip refItem={context.target} status={message.ref_status?.[context.target.key]} target compact />}
        {context.references.filter((ref) => ref.key !== context.target?.key).map((ref) => <RefChip key={ref.key} refItem={ref} status={message.ref_status?.[ref.key]} compact />)}
      </div>}
      {/* RC09-A01 (D13): what an option would run, next to the options that can be sent now; its send carries that plan */}
      {recovering && section !== 'history' && options.some((a) => !a.submitted && !a.block && !a.contextMissing)
        && <RecoveryPreview operationId={recovering.id} kind="follow_up" />}
      <div className="as-followups-list">
        {options.map((action) => {
          const state = action.submitted ? 'submitted' : sendingKey === action.key ? 'sending'
            : action.draft.attemptedBody ? 'retry' : action.contextMissing ? 'unavailable' : action.block ? 'busy' : 'ready';
          const Icon = state === 'submitted' ? Check : state === 'sending' ? Loader2 : state === 'retry' ? RotateCcw
            : state === 'unavailable' ? TriangleAlert : state === 'busy' ? Clock3 : ArrowRight;
          return <button key={action.key} type="button" className="as-followup" data-followup-state={state}
            disabled={action.submitted || !!sendingKey || !!action.block || action.contextMissing} onClick={() => void submit(action.key, action.text)}>
            <span className="as-followup-number" aria-hidden>{action.number}</span>
            <span className="as-followup-copy">
              <span className="as-followup-text">{action.text}</span>
              <span className="as-followup-action"><Icon aria-hidden className={state === 'sending' ? 'spin-icon' : undefined} />{t(`as.followups.${state}`)}</span>
              {recovering && <span className="as-followup-stage faint small" data-recovery-stage={action.stage}>
                {t('as.recovery.stageLabel', { stage: t(`as.recovery.stage.${action.stage}`) })}</span>}
            </span>
          </button>;
        })}
      </div>
      <p className={`as-followups-status${status ? '' : ' sr-only'}`} role="status">{status}</p>
      <AsError error={failed ? errors[failed.key] : null} />
      {failed && <p className="as-ctx-note">{t('as.followups.correctHint')}</p>}
    </div>;
  };
  const previous = historical ? actions.filter((action) => !isUncertain(action)) : [];
  return <div className="as-followups" ref={group}>
    {renderGroup(historical ? actions.filter(isUncertain) : actions, historical ? 'retry' : 'current')}
    {previous.length > 0 && <details className="as-followups-history">
      <summary>{t('as.followups.history')}</summary>
      {renderGroup(previous, 'history')}
    </details>}
    {!drafts.persistent && <p className="as-ctx-warn">{t('as.followups.noStorage')}</p>}
  </div>;
}

/** RC09-A01: where the operation failed and what recovering it redoes, changes, keeps and causes — fetched before the
 * recovery runs and shown next to its action (no extra step). WP04: ``stages`` — the preview of a stage retry; a
 * continue's preview also says per object what it does (C17, :func:`RecoveryItems`). */
export function RecoveryPreview({ operationId, kind, extendBudget = false, stages }: {
  operationId: string; kind: AiRecoveryKind; extendBudget?: boolean; stages?: readonly AiRetryStage[];
}) {
  const { t } = useI18n();
  const [record, setRecord] = useState<AiRecoveryRecord | null>(null);
  const [failedToLoad, setFailedToLoad] = useState(false);
  const [reloads, setReloads] = useState(0);
  const staged = stages?.join(',');
  useEffect(() => {
    const ctrl = new AbortController();
    previewAiRecovery(operationId, kind, { signal: ctrl.signal, extendBudget, stages: staged ? staged.split(',') as AiRetryStage[] : undefined })
      .then(setRecord).catch(() => { if (!ctrl.signal.aborted) setFailedToLoad(true); });
    return () => ctrl.abort();
  }, [operationId, kind, extendBudget, staged, reloads]);
  // RC09-A01: the action next to this preview sends its plan; a refusal because the plan changed loads it again
  useEffect(() => (record ? showRecoveryPlan(record, () => setReloads((n) => n + 1), extendBudget) : undefined), [record, extendBudget]);
  if (!record) return failedToLoad ? null : <p className="faint small" role="status">{t('as.recovery.loading')}</p>;
  const names = (objects: AiRecoveryObject[]) => objects.map((o) => objectName(t, o.object_type, o.title)).join('；') || t('as.recovery.none');
  const { preview } = record;
  const rows: ['failurePoint' | 'redo' | 'change' | 'keep' | 'sideEffects', string][] = [
    ['failurePoint', failurePointText(t, record.failure_point)],
    ['redo', preview.redo.map((step) => tk(t, `as.recovery.redo.${step}`, step)).join(' → ') || t('as.recovery.none')],
    ['change', names(preview.change)],
    ['keep', names(preview.keep)],
    ['sideEffects', preview.side_effects.map((e) => tk(t, `as.recovery.effect.${e}`, e)).join('；')],
  ];
  const title = `${t('as.recovery.title')} · ${t(record.stages ? 'as.recovery.kind.stages' : `as.recovery.kind.${record.kind}`)}`;
  return <div className="as-recovery-impact as-ctx-note" role="note" aria-label={title} data-recovery-kind={record.kind}>
    <strong>{title}</strong>
    {reloads > 0 && <p className="warn-text small" role="status">{t('ck.preview.changed')}</p>}
    <ul>
      {rows.map(([key, value]) => <li key={key} data-impact={key}><span className="faint">{t(`as.recovery.${key}`)}：</span>{value}</li>)}
      <CarriesRow preview={preview} />
    </ul>
    {preview.items && preview.items.length > 0 && <RecoveryItems items={preview.items} />}
  </div>;
}

/** Task 11-26-ai-assembly-p0 (design §5.6, AC15): what a retry / follow-up of a design failure carries to the next
 * attempt — the failed attempt's validation problems and, for a follow-up, its original request — or, for a retry
 * with nothing new of a failure that is not retryable, the warning that the same inputs may fail the same way. */
function CarriesRow({ preview }: { preview: AiRecoveryRecord['preview'] }) {
  const { t, tn, lang } = useI18n();
  if (preview.same_inputs) {
    return <li data-impact="carries" data-same-inputs className="warn-text">{t('as.recovery.carries.same')}</li>;
  }
  const carries = preview.carries;
  const parts = [
    carries && carries.problems > 0 ? tn('as.recovery.carries.problems', carries.problems) : '',
    carries?.source === 'kept' ? t('as.recovery.carries.source') : '',
  ].filter(Boolean);
  return parts.length ? <li data-impact="carries">{parts.join(lang === 'zh' ? '' : ' ')}</li> : null;
}

const ITEM_ACTIONS = ['retry', 'needs_spec', 'needs_decision', 'skip'] as const;

/** WP04 C17: per object, what the continue does — will retry, needs the spec, needs a person's decision, kept as it is
 * (the kept ones as a count: a whole assembly's built parts). A saved revision names its canonical STEP state. */
export function RecoveryItems({ items }: { items: readonly AiRecoveryItem[] }) {
  const { t } = useI18n();
  const name = (i: AiRecoveryItem) => {
    if (i.kind === 'stage') return tk(t, `as.recovery.redo.${i.object}`, i.object);
    if (i.kind === 'revision') return revisionStepText(t, i.object, i.step, i.error);
    const where = i.instances?.length ? ` (${i.instances.join('、')})` : '';
    return `${i.object}${where}${i.waits_for?.length ? ` · ${t('as.recovery.waitsFor', { object: i.waits_for.join('、') })}` : ''}`
      + (i.questions?.length ? ` · ${t('as.recovery.questions', { ids: i.questions.join('、') })}` : '');
  };
  return <ul className="as-recovery-items">
    {ITEM_ACTIONS.map((action) => {
      const these = items.filter((i) => i.action === action);
      if (!these.length) return null;
      return <li key={action} data-action={action}>
        <span className="faint">{t(`as.recovery.action.${action}`, { n: these.length })}：</span>
        {action === 'skip' ? <span title={these.map(name).join('；')}>{these.length}</span> : these.map(name).join('；')}
      </li>;
    })}
  </ul>;
}

/** A failure code in the UI language: a result failure's or reason's short name, else the assistant's or the shared
 * error text, else as recorded. */
function codeLabel(t: ReturnType<typeof useI18n>['t'], code: string): string {
  return tk(t, `as.recovery.code.${code}`, tk(t, `resultState.code.${code}`, tk(t, `as.err.${code}`, tk(t, `error.${code}`, code))));
}

export function failurePointText(t: ReturnType<typeof useI18n>['t'], point: AiFailurePoint | null | undefined): string {
  if (!point) return t('as.recovery.none');
  const codes = [...new Set(point.code ? [point.code] : (point.codes ?? []).filter((c): c is string => !!c))];
  return t(`as.recovery.point.${point.type}`, {
    node: point.node_id ? tk(t, `as.recovery.redo.${point.node_id}`, point.node_id) : '',
    tool: point.tool ? toolLabel(t, point.tool) : '',
    kind: opKindLabel(t, point.operation_kind),
    code: codes.map((c) => codeLabel(t, c)).join('、') || '—',
  });
}

function objectName(t: ReturnType<typeof useI18n>['t'], type: string, title: string): string {
  return `${tk(t, `ck.type.${type}`, type)} ${title}`.trim();
}

/** The objects a recovery changed beyond its preview, named like the preview names its objects (type and title). */
export function driftNames(t: ReturnType<typeof useI18n>['t'], drift: readonly AiRecoveryObject[]): string {
  return drift.map((o) => objectName(t, o.object_type, o.title)).join('、');
}
