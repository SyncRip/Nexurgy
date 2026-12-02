import { Check, Loader2, MessageSquareText, RotateCcw, SlidersHorizontal, Sparkles } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import { orchestratorResult, type AiConversationDetail, type AiMessage, type AiOperation, type AiSendBody, type DesignChoiceAction, type DesignChoiceQuestion, type DesignChoiceReceipt, type DesignPlanSummary, type DesignQuestion } from '../../api/assistant';
import { ApiError, isApiError } from '../../api/client';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { useAssistantSession } from './AssistantProvider';
import { AsError } from './common';
import { FollowUpActions } from './FollowUpActions';
import { EDIT_TOOLS } from './journey';
import { adoptedDesignQuestion, adoptedDesignScope, changedDesignAnswers, collectDesignAnswers, DESIGN_TEXT_LIMIT, DESIGN_VALUE_LIMIT, designAnswersBody, designApplyText, designChoiceScope, designReceiptMatches, emptyDesignDraft, prepareDesignChoice, shownDesignInputs, type DesignChoiceDraft, type DesignInput, type DesignInputError } from './designChoices';
import { designValueText } from './DesignPlanSummary';
import { newRequestId } from './model';
import './designAfterBuild.css';

/** `waiting` (default): the design waits for the person's choice (`op.question`). `adopted` (11-27-ux-first-minutes D,
 * design §6.3): an ended request's adopted design, each question prefilled with the value it used; Apply sends a NEW
 * request with typed `design_answers` (`running`: a request of the conversation has not ended). */
export type DesignChoiceCardProps =
  | { mode?: 'waiting'; op: AiOperation; question: DesignChoiceQuestion; disabled: boolean }
  | { mode: 'adopted'; op: AiOperation; plan: DesignPlanSummary; running: boolean; archived: boolean };

export function DesignChoiceCard(props: DesignChoiceCardProps) {
  return props.mode === 'adopted' ? <AdoptedDesignCard {...props} /> : <WaitingDesignCard {...props} />;
}

function WaitingDesignCard({ op, question, disabled }: { op: AiOperation; question: DesignChoiceQuestion; disabled: boolean }) {
  const { t } = useI18n();
  const { store, designDrafts } = useAssistantSession();
  const scope = designChoiceScope(op.conversation_id, op.id, question);
  const [draft, setDraft] = useState(() => designDrafts.read(scope, question));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [acknowledged, setAcknowledged] = useState<DesignChoiceReceipt | null>(null);
  const sending = useRef(false);
  const mounted = useRef(true);
  const formId = useId();
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const receipt = op.result?.design_plan?.last_response ?? question.last_response;
  const seen = designReceiptMatches(draft.attemptedBody, receipt);
  useEffect(() => {
    if (!seen || !receipt) return;
    designDrafts.remove(scope);
    setDraft(emptyDesignDraft());
    setAcknowledged(receipt);
    setError(null);
  }, [seen, receipt, designDrafts, scope]);

  const active = op.status === 'waiting_input' && question.can_answer && !disabled && !acknowledged;
  const inputDisabled = !active || busy || !!draft.attemptedBody;
  const { answers, errors } = collectDesignAnswers(question.questions, draft.values);
  const hasErrors = Object.keys(errors).length > 0 || draft.freeText.length > DESIGN_TEXT_LIMIT;
  const hasEdits = answers.length > 0 || !!draft.freeText.trim();
  const save = (next: DesignChoiceDraft) => { designDrafts.write(scope, next); setDraft(next); setError(null); };
  const editValue = (id: string, value: DesignInput | null) => {
    if (inputDisabled) return;
    const values = { ...draft.values };
    if (value) values[id] = value;
    else delete values[id];
    save({ ...draft, values });
  };
  const submit = async (action: DesignChoiceAction) => {
    if (!active || sending.current || !question.allowed_actions.includes(action)) return;
    const body = prepareDesignChoice(question, draft, action, newRequestId);
    if (!body) return;
    const attempted = { ...draft, attemptedBody: body };
    // Persist before I/O. Unknown outcomes can only replay this exact body, including free text.
    designDrafts.write(scope, attempted);
    setDraft(attempted);
    sending.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await store.answerDesign(op.id, body);
      const received = result.result?.design_plan?.last_response ?? (result.question?.kind === 'design_choice' ? result.question.last_response : null);
      if (!designReceiptMatches(body, received)) throw new ApiError(0, 'design_response_missing', 'The design response is not yet confirmed.');
      designDrafts.remove(scope);
      if (mounted.current) { setDraft(emptyDesignDraft()); setAcknowledged(received); }
    } catch (e) {
      // Invalid inputs can be corrected. Unknown outcomes and identity conflicts retain the submitted identity.
      if (isApiError(e) && e.status === 422) {
        const refused = { ...attempted, attemptedBody: null };
        designDrafts.write(scope, refused);
        if (mounted.current) setDraft(refused);
      }
      if (mounted.current) setError(e);
      void store.refresh(op.conversation_id);
    } finally {
      sending.current = false;
      if (mounted.current) setBusy(false);
    }
  };
  return (
    <section className="as-design-choice" aria-labelledby={`${formId}-title`}>
      <div className="as-design-heading"><MessageSquareText aria-hidden /><strong id={`${formId}-title`}>{question.title || t('as.design.choice')}</strong></div>
      {question.description && <p className="small as-design-copy">{question.description}</p>}
      <p className="small faint">{t('as.design.choiceHint')}</p>
      {question.questions.map((q) => (
        <DesignField key={q.id} question={q} value={draft.values[q.id]} disabled={inputDisabled} error={errors[q.id]} onChange={(value) => editValue(q.id, value)} />
      ))}
      <label className="as-design-free">
        <span className="small strong">{t('as.design.freeText')}</span>
        <textarea className="input" rows={2} maxLength={DESIGN_TEXT_LIMIT} value={draft.freeText} disabled={inputDisabled} placeholder={t('as.design.freeTextHint')} onChange={(event) => save({ ...draft, freeText: event.target.value })} />
      </label>
      {acknowledged && <p className="small as-design-receipt" role="status"><Check aria-hidden />{t(`as.design.receipt.${acknowledged.action}`)}</p>}
      {!active && !acknowledged && <p className="small faint">{t('as.design.closed')}</p>}
      {draft.attemptedBody && !seen && <p className="small faint" role="status">{t('as.design.pendingReply')}</p>}
      {!designDrafts.persistent && <p className="small faint">{t('as.design.noStorage')}</p>}
      {active && (
        <div className="as-design-actions">
          {draft.attemptedBody ? (
            <button type="button" className="btn sm primary" disabled={busy || !question.allowed_actions.includes(draft.attemptedBody.action)} onClick={() => void submit(draft.attemptedBody!.action)}>
              {busy ? <Loader2 className="spin-icon" /> : <RotateCcw />} {t(busy ? 'as.design.sending' : 'as.design.retry')}
            </button>
          ) : (
            <>
              {question.allowed_actions.includes('accept_recommended') && <button type="button" className="btn sm primary" disabled={busy || hasErrors} onClick={() => void submit('accept_recommended')}><Sparkles />{t(hasEdits ? 'as.design.recommendWithEdits' : 'as.design.recommend')}</button>}
              {question.allowed_actions.includes('delegate_remaining') && <button type="button" className="btn sm" disabled={busy || hasErrors} onClick={() => void submit('delegate_remaining')}><Sparkles />{t(hasEdits ? 'as.design.delegateRemaining' : 'as.design.delegateAll')}</button>}
              {question.allowed_actions.includes('customize') && <button type="button" className="btn sm" disabled={busy || hasErrors || !hasEdits} onClick={() => void submit('customize')}><Check />{t('as.design.customize')}</button>}
            </>
          )}
        </div>
      )}
      <AsError error={error} />
    </section>
  );
}

/** The adopted-mode form (design §6.3). Its draft is keyed by the design version (a waiting card's draft never leaks in).
 * "Keep" sends nothing and folds the form. Apply is enabled only while nothing of the conversation runs and a value
 * differs from the design's; it sends §6.2's NEW request with `store.send`. An unknown outcome replays the same body
 * (one client_request_id); a refusal (4xx) leaves the inputs editable and a later Apply a new request. */
function AdoptedDesignCard({ op, plan, running, archived }: { op: AiOperation; plan: DesignPlanSummary; running: boolean; archived: boolean }) {
  const { t } = useI18n();
  const { store, designDrafts } = useAssistantSession();
  const scope = adoptedDesignScope(op.conversation_id, plan.ref.version_id);
  const [draft, setDraft] = useState(() => designDrafts.read(scope, adoptedDesignQuestion(plan)));
  const [open, setOpen] = useState(true);
  const [kept, setKept] = useState(false);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const attempt = useRef<AiSendBody | null>(null);
  const mounted = useRef(true);
  const formId = useId();
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const { changes, errors } = changedDesignAnswers(plan.questions, draft.values);
  const shown = shownDesignInputs(plan.questions, draft.values);
  const text = designApplyText(op.request.text, changes);
  const inputDisabled = archived || busy;
  const canApply = !archived && !running && !busy && changes.length > 0 && Object.keys(errors).length === 0;
  const edit = (id: string, value: DesignInput | null) => {
    if (inputDisabled) return;
    const values = { ...draft.values };
    if (value) values[id] = value;
    else delete values[id];
    const next = { ...emptyDesignDraft(), values };
    designDrafts.write(scope, next);
    setDraft(next);
    setError(null);
    setSent(null);
  };
  const keep = () => {
    designDrafts.remove(scope);
    setDraft(emptyDesignDraft());
    setError(null);
    setOpen(false);
    setKept(true);
  };
  const apply = async () => {
    if (!canApply) return;
    const answers = changes.map((change) => change.answer);
    const last = attempt.current;
    const body = last && last.text === text && JSON.stringify(last.design_answers?.answers) === JSON.stringify(answers)
      ? last : designAnswersBody(op.request, plan, answers, text, newRequestId());
    attempt.current = body;
    setBusy(true);
    setError(null);
    try {
      await store.send(op.conversation_id, body);
      attempt.current = null;
      designDrafts.remove(scope);
      if (mounted.current) { setDraft(emptyDesignDraft()); setSent(text); }
    } catch (e) {
      if (isApiError(e) && e.status >= 400 && e.status < 500) attempt.current = null;
      if (mounted.current) setError(e);
    } finally {
      if (mounted.current) setBusy(false);
    }
  };
  return (
    <section className="as-design-choice as-design-adopted" data-design-mode="adopted" aria-labelledby={`${formId}-title`}>
      <div className="as-design-heading"><SlidersHorizontal aria-hidden /><strong id={`${formId}-title`}>{t('fm.design.title')}</strong></div>
      {!open ? (
        <div className="as-design-actions">
          {kept && <span className="small faint" role="status">{t('fm.design.kept')}</span>}
          <button type="button" className="btn sm" onClick={() => { setOpen(true); setKept(false); }}>{t('fm.design.reopen')}</button>
        </div>
      ) : <>
        <p className="small faint">{t(archived ? 'fm.design.archived' : 'fm.design.hint')}</p>
        {plan.questions.map((q) => (
          <DesignField key={q.id} question={q} value={shown[q.id]} prefilled={!Object.hasOwn(draft.values, q.id)} clearable={false}
            disabled={inputDisabled} error={errors[q.id]} onChange={(value) => edit(q.id, value)} />
        ))}
        {changes.length > 0 && <p className="small as-design-copy" data-design-preview="">{t('fm.design.preview', { text })}</p>}
        {sent && <p className="small as-design-receipt" role="status"><Check aria-hidden />{t('fm.design.sent', { text: sent })}</p>}
        {running && !archived && <p className="small faint" role="status">{t('fm.design.running')}</p>}
        {!archived && (
          <div className="as-design-actions">
            <button type="button" className="btn sm" disabled={busy} onClick={keep}>{t('fm.design.keep')}</button>
            <button type="button" className="btn sm primary" disabled={!canApply} onClick={() => void apply()}>
              {busy ? <Loader2 className="spin-icon" /> : <Check />}{t(busy ? 'fm.design.applying' : 'fm.design.apply')}
            </button>
          </div>
        )}
        <AsError error={error} />
      </>}
    </section>
  );
}

/** Exact saved targets a request changes in place (server `design_plans._EDIT_TOOL`); `EDIT_TOOLS` do it. */
const EDITABLE = new Set(['part_revision', 'cad_selection', 'assembly_revision']);

/** The recovery request of a finished turn whose design planning answered `design_path_unsupported` for its selected
 * exact revision and that did not go on to change it: the same words, as a direct change of that revision that keeps
 * everything else; null otherwise. A permission refusal (`forbidden`) never offers it. */
export function designPathRecovery(t: TFunction, op: Pick<AiOperation, 'kind' | 'request' | 'result' | 'status'>): string | null {
  const steps = orchestratorResult(op)?.steps ?? [];
  const at = steps.findIndex((s) => s.error?.code === 'design_path_unsupported');
  const target = op.request?.target;
  if (at < 0 || !target?.key || !EDITABLE.has(target.kind) || op.status === 'pending' || op.status === 'running') return null;
  if (steps.slice(at + 1).some((s) => EDIT_TOOLS.has(s.tool) && s.status !== 'failed')) return null;
  const rev = [target.title, target.version_label].filter(Boolean).join(' ') || t('as.design.pathRecoveryTarget');
  // a long request stays in the conversation the agent reads; the action then names only the path
  const said = op.request.text.trim();
  return said && said.length <= 500 ? t('as.design.pathRecovery', { rev, text: said }) : t('as.design.pathRecoveryBare', { rev });
}

/** The recovery offered through the saved follow-up flow (exact turn context, one-shot identity, retry). */
export function DesignPathRecovery({ op, detail }: { op: AiOperation; detail: AiConversationDetail }) {
  const { t } = useI18n();
  const text = designPathRecovery(t, op);
  if (!text) return null;
  const message = { id: `${op.id}.design-path`, operation_id: op.id, target: null, references: [], ref_status: {},
    payload: { follow_ups: [text] } } as unknown as AiMessage;
  return <FollowUpActions message={message} detail={detail} />;
}

/** `prefilled` (adopted mode): the shown value is the one the design used, styled as a value (`as-design-prefill`), never
 * a placeholder; `clearable` false hides "Clear" (that mode's "Keep" restores every value). */
function DesignField({ question: q, value, error, disabled, onChange, prefilled = false, clearable = true }: { question: DesignQuestion; value?: DesignInput; error?: DesignInputError; disabled: boolean; onChange: (value: DesignInput | null) => void; prefilled?: boolean; clearable?: boolean }) {
  const { t } = useI18n();
  const id = useId();
  const recommendation = q.recommended;
  const customText = value?.kind === 'value' ? value.text : '';
  const prefill = prefilled && customText ? ' as-design-prefill' : '';
  const descriptionId = q.description ? `${id}-description` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [descriptionId, errorId].filter(Boolean).join(' ') || undefined;
  return (
    <fieldset className="as-design-field" disabled={disabled} aria-describedby={describedBy}>
      <legend>{q.label}{q.unit ? ` (${q.unit})` : ''}</legend>
      {q.description && <p id={descriptionId} className="small faint as-design-copy">{q.description}</p>}
      <div className="as-design-options">
        {q.options.map((option) => (
          <label key={option.id} className={`as-design-option ${value?.kind === 'option' && value.option_id === option.id ? `selected${prefilled ? ' as-design-prefill' : ''}` : ''}`}>
            <input type="radio" name={id} checked={value?.kind === 'option' && value.option_id === option.id} onChange={() => onChange({ kind: 'option', option_id: option.id })} />
            <span><span className="as-design-option-label">{option.label}{recommendation?.kind === 'option' && recommendation.option_id === option.id && <span className="tag">{t('as.design.recommended')}</span>}</span>{option.reason && <span className="small faint as-design-copy">{option.reason}</span>}</span>
          </label>
        ))}
      </div>
      {recommendation?.kind === 'value' && <p className="small faint">{t('as.design.recommendedValue', { value: `${designValueText(recommendation.value, t)}${q.unit ? ` ${q.unit}` : ''}` })}</p>}
      {q.allow_custom && (
        <label className="as-design-custom">
          <span className="small">{t('as.design.customValue')}</span>
          {q.input_kind === 'boolean' ? (
            <select className={`input${prefill}`} value={customText} onChange={(e) => onChange(e.target.value ? { kind: 'value', text: e.target.value } : null)} aria-invalid={!!error} aria-describedby={describedBy}>
              <option value="">{t('as.design.unanswered')}</option><option value="true">{t('as.design.yes')}</option><option value="false">{t('as.design.no')}</option>
            </select>
          ) : (
            <input className={`input${prefill}`} inputMode={q.input_kind === 'number' ? 'decimal' : undefined} value={customText} maxLength={DESIGN_VALUE_LIMIT} placeholder={t('as.design.unanswered')} onChange={(e) => onChange({ kind: 'value', text: e.target.value })} aria-invalid={!!error} aria-describedby={describedBy} />
          )}
        </label>
      )}
      {value && clearable && <button type="button" className="linkish small" onClick={() => onChange(null)}>{t('as.design.clear')}</button>}
      {error && <p id={errorId} className="small error-text" role="alert">{t(`as.design.invalid.${error}`, { min: q.minimum ?? '', max: q.maximum ?? '' })}</p>}
    </fieldset>
  );
}
