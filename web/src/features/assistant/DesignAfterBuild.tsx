// 11-27-ux-first-minutes D (design §6.3, §6.4): under an ended request's final answer, the values its adopted design
// used — one row per value the person set with the check that covered it, and the adopted-mode form for the design's
// questions — and E (design §7.2): the parameter panel of its dimensions. It sits at journey level, never inside the
// closed design <details> (DesignPlanSummary) or the activity record, under any policy (Standard waits only when the
// design asks to). A design awaiting a choice keeps its card.
import type { AiConversationDetail, AiOperation, DesignConfirmedRow, DesignPlanSummary } from '../../api/assistant';
import type { MessageKey } from '../../i18n/en';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { currentRequestId } from '../progress/requestSkeleton';
import { DesignChoiceCard } from './DesignChoiceCard';
import { isRequestRoot } from './designChoices';
import { designValueText } from './DesignPlanSummary';
import type { GenerationJourney } from './journey';
import { isTerminal } from './model';
import { ParameterPanel } from './ParameterPanel';
import './designAfterBuild.css';

/** The conversation's current design as `root` adopted it, running or not: `root`'s adopted design while `root` is the
 * newest request root carrying a design (an older one would be refused as stale) and was not cancelled (the server
 * refuses answers to a cancelled request's design). Null otherwise. */
export function currentDesign(root: AiOperation, operations: readonly AiOperation[]): DesignPlanSummary | null {
  const plan = root.result?.design_plan;
  if (!plan || plan.status !== 'adopted' || root.status === 'cancelled') return null;
  let newest: AiOperation | null = null;
  for (const op of operations) {
    if (!isRequestRoot(op) || !op.result?.design_plan) continue;
    const at = Date.parse(op.created_at) || 0, best = newest ? Date.parse(newest.created_at) || 0 : -Infinity;
    if (!newest || at > best || (at === best && op.id > newest.id)) newest = op;
  }
  return newest?.id === root.id ? plan : null;
}

/** A request of the conversation has not ended: Apply waits (the server's one-active-turn rule would refuse it). */
export function conversationRunning(operations: readonly AiOperation[]): boolean {
  return currentRequestId(operations) !== null || operations.some((op) => !isTerminal(op));
}

/** The design summary a journey shows after its answer: its root's current design (:func:`currentDesign`), once the
 * request ended, when it has questions with their set, confirmed rows or the parameter projection (a design without
 * an editable parameter says so in one line). Null otherwise. */
export function afterBuildPlan(journey: GenerationJourney, operations: readonly AiOperation[]): DesignPlanSummary | null {
  if (journey.status === 'running' || journey.status === 'waiting' || !isTerminal(journey.root)) return null;
  const plan = currentDesign(journey.root, operations);
  if (!plan) return null;
  return (plan.questions.length > 0 && plan.question_set_id) || plan.confirmed?.length || plan.parameters ? plan : null;
}

const CHECK_NAMES: Record<string, MessageKey> = {
  'model.compile_check': 'fm.confirm.name.compile', 'model.conformance': 'fm.confirm.name.conformance',
  'assembly.mate_residual': 'fm.confirm.name.mate',
};

/** What covered a confirmed value: the check and its subject, else why none did (one line). */
export function confirmedDetail(t: TFunction, row: DesignConfirmedRow): string {
  const reason = row.reason ? t(`fm.confirm.reason.${row.reason}`) : '';
  if (!row.check) return reason;
  const name = CHECK_NAMES[row.check.name] ? t(CHECK_NAMES[row.check.name]) : row.check.name;
  return [t('fm.confirm.by', { check: name, subject: row.check.subject }), reason].filter(Boolean).join(' · ');
}

function ConfirmedValues({ rows }: { rows: DesignConfirmedRow[] }) {
  const { t } = useI18n();
  return (
    <section className="fm-confirmed" aria-label={t('fm.confirm.title')} data-confirmed="">
      <h4>{t('fm.confirm.title')}</h4>
      <ul>
        {rows.map((row) => (
          <li key={row.decision_key} data-confirmed-state={row.state}>
            <div className="fm-confirm-line">
              <strong>{row.label}</strong>
              <span>{designValueText(row.value, t)}{row.unit ? ` ${row.unit}` : ''}</span>
              <span className={`fm-confirm-state st-${row.state}`}>{t(`fm.confirm.state.${row.state}`)}</span>
            </div>
            {(row.check || row.reason) && <span className="fm-confirm-check">{confirmedDetail(t, row)}</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function DesignAfterBuild({ journey, detail }: { journey: GenerationJourney; detail: AiConversationDetail }) {
  const plan = afterBuildPlan(journey, detail.operations);
  if (!plan) return null;
  const running = conversationRunning(detail.operations);
  return (
    <div className="fm-after-build" data-design-after-build={plan.ref.version_id}>
      {!!plan.confirmed?.length && <ConfirmedValues rows={plan.confirmed} />}
      {plan.questions.length > 0 && plan.question_set_id && (
        <DesignChoiceCard key={plan.ref.version_id} mode="adopted" op={journey.root} plan={plan} running={running}
          archived={detail.conversation.archived} />
      )}
      {plan.parameters && (
        <ParameterPanel key={`parameters.${plan.ref.version_id}`} op={journey.root} plan={plan} operations={detail.operations}
          running={running} archived={detail.conversation.archived} />
      )}
    </div>
  );
}
