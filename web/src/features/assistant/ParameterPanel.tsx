// 11-27-ux-first-minutes E (design §7.2, §7.3; AC21, AC22): the parameter panel of an adopted design. One row per
// parameter that drives a binding (the server's `parameters`, at most 8): its label, a number input with its unit and
// bounds, whether it moves other parts and its static covering check — never its key. Defaults, Undo last change and
// Apply, which sends a NEW request with typed `{parameter_key, value}` answers and the change-only text (design §6.2).
// One component: at journey level in DesignAfterBuild, and beside the model stage's assembly view (a sheet on phones).
// A refused revision shows its failed constraint or check (DesignValidationFailure) with real options, never "reword";
// one refused for values the Apply did not send (R17-15, RF-4) names each by the design's own words with what was sent,
// what the revision carried and what the design holds; an Apply that saved no revision at all (R17-12) says it was not
// applied, the values below unchanged.
import { Check, Loader2, RotateCcw, SlidersHorizontal, Undo2 } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import type { AiOperation, AiSendBody, DesignPlanParameter, DesignPlanSummary } from '../../api/assistant';
import { isApiError } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';
import { useMediaQuery } from '../../prefs/ThemeProvider';
import { useAssistantSession } from './AssistantProvider';
import { AsError } from './common';
import { changedParameters, designAnswersBody, designApplyText, emptyDesignDraft, notSentChanges, parameterDraftScope, parameterOutcome, parameterQuestion, parameterText, type DesignChoiceDraft, type NotSentChange } from './designChoices';
import { DesignValidationFailure } from './DesignValidationFailure';
import { newRequestId } from './model';
import './designAfterBuild.css';

/** Phones: the rows stack and, on the stage, the panel is a sheet opened on demand (the stage's part list stacks at
 * the same width). */
export const PHONE_QUERY = '(max-width: 720px)';

/** A parameter's bounds as shown: "min–max unit", one side, or null when it has none. */
export function parameterBounds(p: Pick<DesignPlanParameter, 'min' | 'max' | 'unit'>): string | null {
  const unit = p.unit ? ` ${p.unit}` : '';
  if (p.min !== null && p.max !== null) return `${p.min}–${p.max}${unit}`;
  if (p.min !== null) return `≥ ${p.min}${unit}`;
  if (p.max !== null) return `≤ ${p.max}${unit}`;
  return null;
}

type Values = DesignChoiceDraft['values'];

/** RF-4: a revision refused for values the Apply did not send (server `design_change_not_sent`): what the Apply sent
 * (`sent`, "label = value unit"), then each changed value by its owner's name, with what the revision carried and what
 * the current design holds for a plain value, else how many changed. Never a key or a field path. */
function NotSentRefusal({ changes, sent, truncated }: { changes: readonly NotSentChange[]; sent: string; truncated: boolean }) {
  const { t, tn } = useI18n();
  const owner = (c: NotSentChange) => !c.label ? t('fm.param.notSent.other')
    : c.item ? t('fm.param.notSent.of', { label: c.label, item: c.item }) : c.label;
  return (
    <div className="fm-param-not-sent" data-parameter-not-sent="">
      <p className="small">{sent ? t('fm.param.notSent.lead', { sent }) : t('fm.param.notSent.leadAny')}</p>
      <ul className="small">
        {changes.map((c, index) => <li key={index}>{
          c.kind === 'value' ? t('fm.param.notSent.value', { label: owner(c), carried: c.carried ?? '', current: c.current ?? '' })
            : c.kind === 'binding' ? tn('fm.param.notSent.binding', c.n, { label: owner(c) })
              : c.kind === 'constraint' ? t('fm.param.notSent.constraint', { label: owner(c) })
                : tn('fm.param.notSent.count', c.n, { label: owner(c) })}</li>)}
      </ul>
      {truncated && <p className="faint small">{t('as.designFailure.truncated')}</p>}
    </div>
  );
}

export interface ParameterPanelProps {
  /** The request root that adopted the design: its words choose the text's language, its request the Apply body. */
  op: AiOperation;
  plan: DesignPlanSummary;
  /** The conversation's operations (a refused revision of this version). */
  operations: readonly AiOperation[];
  /** A request of the conversation has not ended: Apply waits. */
  running: boolean;
  archived: boolean;
  /** `stage`: beside the stage's assembly view, a sheet on phones. */
  placement?: 'journey' | 'stage';
}

/** The draft is the provider's `designDrafts` entry of this version (`parameterDraftScope`): values only, by key. Undo
 * steps back one change at a time (consecutive typing in one input is one change; Defaults and Adjust are one each).
 * An unknown outcome replays the same body (one client_request_id); a refusal (4xx) makes the next Apply new. */
export function ParameterPanel({ op, plan, operations, running, archived, placement = 'journey' }: ParameterPanelProps) {
  const { t } = useI18n();
  const { store, designDrafts } = useAssistantSession();
  const parameters = plan.parameters ?? [];
  const scope = parameterDraftScope(op.conversation_id, plan.ref.version_id);
  const [draft, setDraft] = useState(() => designDrafts.read(scope, parameterQuestion(plan, parameters)));
  const [history, setHistory] = useState<Values[]>([]);
  const lastField = useRef<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState(false);
  const attempt = useRef<AiSendBody | null>(null);
  const mounted = useRef(true);
  const inputs = useRef(new Map<string, HTMLInputElement>());
  const phone = useMediaQuery(PHONE_QUERY);
  const id = useId();
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const values = draft.values;
  const { changes, errors } = changedParameters(parameters, values);
  const text = designApplyText(op.request.text, changes);
  const outcome = parameterOutcome(operations, plan.ref.version_id);
  const notSent = outcome?.kind === 'refused' ? notSentChanges(outcome.error) : null;
  const disabled = archived || busy;
  const canApply = !archived && !running && !busy && changes.length > 0 && Object.keys(errors).length === 0;
  const sheet = placement === 'stage' && phone;

  const save = (next: Values) => {
    const saved = { ...emptyDesignDraft(), values: next };
    designDrafts.write(scope, saved);
    setDraft(saved);
    setError(null);
    setSent(null);
  };
  /** One change: `field` set while typing into one input (its keystrokes coalesce), null for Defaults and Adjust. */
  const change = (next: Values, field: string | null) => {
    if (field === null || field !== lastField.current) setHistory((past) => [...past, values]);
    lastField.current = field;
    save(next);
  };
  const edit = (key: string, value: string) => {
    if (!disabled) change({ ...values, [key]: { kind: 'value', text: value } }, key);
  };
  const defaults = () => {
    if (!disabled && Object.keys(values).length) change({}, null);
  };
  const undo = () => {
    if (disabled || !history.length) return;
    setHistory(history.slice(0, -1));
    lastField.current = null;
    save(history[history.length - 1]);
  };
  const adjust = () => {
    if (disabled || !outcome) return;
    const next: Values = {};
    for (const p of parameters) {
      if (Object.hasOwn(outcome.tried, p.key)) next[p.key] = { kind: 'value', text: String(outcome.tried[p.key]) };
    }
    change(next, null);
    inputs.current.get(parameters.find((p) => Object.hasOwn(next, p.key))?.key ?? '')?.focus();
  };
  const apply = async () => {
    if (!canApply) return;
    const answers = changes.map((c) => c.answer);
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
      if (mounted.current) {
        setDraft(emptyDesignDraft());
        setHistory([]);
        lastField.current = null;
        setSent(text);
      }
    } catch (e) {
      if (isApiError(e) && e.status >= 400 && e.status < 500) attempt.current = null;
      if (mounted.current) setError(e);
    } finally {
      if (mounted.current) setBusy(false);
    }
  };

  const idle = plan.parameters_hidden?.idle ?? [];
  const more = Math.max(0, (plan.parameters_hidden?.count ?? 0) - idle.length);
  const idleLine = idle.length ? t('fm.param.idle', { labels: idle.join(t('fm.param.sep')) }) : '';
  const hiddenLine = [idleLine, more > 0 ? t('fm.param.more', { n: more }) : ''].filter(Boolean).join(' ');
  const className = ['as-design-choice', 'fm-params', `fm-params-${placement}`, phone ? 'fm-params-phone' : '',
    sheet ? 'fm-params-sheet' : '', sheet && open ? 'open' : ''].filter(Boolean).join(' ');

  const body = parameters.length === 0 ? (
    // AC21: a design without a parameter that drives a binding says so in one line
    <p className="small faint" data-parameters-none="">{[t('fm.param.none'), hiddenLine].filter(Boolean).join(' ')}</p>
  ) : <>
    <p className="small faint">{t(archived ? 'fm.design.archived' : 'fm.param.hint')}</p>
    <div className="fm-param-rows">
      {parameters.map((p) => {
        const inputId = `${id}-p${p.index}`;
        const bounds = parameterBounds(p);
        const invalid = errors[p.key];
        const describedBy = [`${inputId}-meta`, invalid ? `${inputId}-error` : ''].filter(Boolean).join(' ');
        return (
          <div key={p.key} className="fm-param-row" data-parameter-index={p.index}>
            <label htmlFor={inputId} className="fm-param-label">{p.label}</label>
            <span className="fm-param-value">
              <input id={inputId} ref={(el) => { if (el) inputs.current.set(p.key, el); else inputs.current.delete(p.key); }}
                className={`input${Object.hasOwn(values, p.key) ? '' : ' as-design-prefill'}`} inputMode="decimal"
                value={parameterText(p, values)} disabled={disabled} aria-invalid={!!invalid} aria-describedby={describedBy}
                onChange={(e) => edit(p.key, e.target.value)} />
              {p.unit && <span className="fm-param-unit">{p.unit}</span>}
            </span>
            <span id={`${inputId}-meta`} className="fm-param-meta small">
              {bounds && <span className="faint">{t('fm.param.bounds', { range: bounds })}</span>}
              {!p.moves_parts && <span className="fm-param-stays" data-parameter-stays="">{t('fm.param.stays')}</span>}
              <span className={`fm-param-check ck-${p.check}`} data-parameter-check={p.check}>{t(`fm.param.check.${p.check}`)}</span>
            </span>
            {invalid && <p id={`${inputId}-error`} className="small error-text" role="alert">
              {t(`fm.param.invalid.${invalid}`, { range: bounds ?? '' })}</p>}
          </div>
        );
      })}
    </div>
    {hiddenLine && <p className="small faint" data-parameters-hidden="">{hiddenLine}</p>}
    {outcome && (
      <div className="fm-param-refused" {...(outcome.kind === 'refused' ? { 'data-parameter-refusal': outcome.requestId }
        : { 'data-parameter-not-applied': outcome.requestId })}>
        {outcome.kind === 'refused' ? <>
          <p className="small strong">{t('fm.param.refused')}</p>
          {notSent ? <NotSentRefusal changes={notSent.changes} truncated={notSent.truncated} sent={parameters
            .filter((p) => Object.hasOwn(outcome.tried, p.key))
            .map((p) => t('fm.param.notSent.sent', { label: p.label, value: `${outcome.tried[p.key]}${p.unit ? ` ${p.unit}` : ''}` }))
            .join(t('fm.param.sep'))} /> : <DesignValidationFailure error={outcome.error} />}
        </> : <p className="small strong">{t('fm.param.notApplied')}</p>}
        {!archived && <p className="small faint">{t('fm.param.refusedHint')}</p>}
        {!archived && Object.keys(outcome.tried).length > 0 && (
          <div className="as-design-actions">
            <button type="button" className="btn sm" disabled={disabled} onClick={adjust}>{t('fm.param.adjust')}</button>
          </div>
        )}
      </div>
    )}
    {changes.length > 0 && <p className="small as-design-copy" data-parameter-preview="">{t('fm.design.preview', { text })}</p>}
    {sent && <p className="small as-design-receipt" role="status"><Check aria-hidden />{t('fm.design.sent', { text: sent })}</p>}
    {running && !archived && <p className="small faint" role="status">{t('fm.design.running')}</p>}
    {!archived && (
      <div className="as-design-actions">
        <button type="button" className="btn sm" disabled={disabled || !Object.keys(values).length} onClick={defaults}>
          <RotateCcw aria-hidden />{t('fm.param.defaults')}
        </button>
        <button type="button" className="btn sm" disabled={disabled || !history.length} onClick={undo}>
          <Undo2 aria-hidden />{t('fm.param.undo')}
        </button>
        <button type="button" className="btn sm primary" disabled={!canApply} onClick={() => void apply()}>
          {busy ? <Loader2 className="spin-icon" /> : <Check />}{t(busy ? 'fm.design.applying' : 'fm.param.apply')}
        </button>
      </div>
    )}
    <AsError error={error} />
  </>;

  return (
    <section className={className} data-parameter-panel={plan.ref.version_id} aria-labelledby={`${id}-title`}>
      <div className="as-design-heading">
        <SlidersHorizontal aria-hidden /><strong id={`${id}-title`}>{t('fm.param.title')}</strong>
        {sheet && (
          <button type="button" className="btn sm fm-param-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
            {t(open ? 'fm.param.close' : 'fm.param.open', { n: parameters.length })}
          </button>
        )}
      </div>
      {(!sheet || open) && body}
    </section>
  );
}
