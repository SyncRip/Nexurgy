// AI workspace cards of the W8 assembly operations.
// - assembly_create: every chain step (spec → assembly → drawings → delivery) with its recorded value and status,
//   the assumptions the products rest on (author AI / rule, never "confirmed") and the open questions with the way
//   forward (answer them on the spec page). A partial or failed chain is shown as such.
// - assembly_modify: the planned W4 edit ops on an exact base revision with their previewed impact; applying writes a
//   new revision, never automatically, and a plan that removes anything needs an explicit confirmation.

import { Check, ExternalLink, TriangleAlert } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { applyAssemblyPlan, type AiAssemblyChain, type AiAssemblyModifyResult, type AiOperation, type AiResultItem } from '../../api/assistant';
import type { AssetLedger, ResultState } from '../../api/types';
import { assemblyRevisionPath, exactSourcePath } from '../../app/versionLinks';
import { Chip } from '../../components/ui/Badges';
import { ErrorNotice } from '../../components/ui/States';
import { useI18n } from '../../i18n/I18nProvider';
import { useAssistantSession } from '../assistant/AssistantProvider';
import { AS_ERRORS, revisionStepText, SimChip } from '../assistant/common';
import { planApplyBody, planConfirmationKey, planOutcome } from '../assistant/planApply';
import { PlanIdentity } from '../assistant/PlanIdentity';
import { AssumptionList } from '../turbo/Turbo';
import { nodeErrorText, nodeStatusLabel } from '../workflow/labels';
import { ChainValueView, DeliveryDownload } from './ChainValue';

/** ``items``: the request's result items (its history is those not current). ``onContinue``: "继续补做" on a partial
 * assembly step (generation supplement B; continues the request's run). */
export function AssemblyChainView({ chain, items, onContinue, resultState }: {
  chain: AiAssemblyChain; items: AiResultItem[]; onContinue?: () => Promise<unknown>; resultState?: ResultState | null;
}) {
  const { t } = useI18n();
  const resolved = chain.questions.filter((q) => q.resolution?.state === 'resolved');
  const openQuestions = chain.questions.filter((q) => q.resolution?.state !== 'resolved');
  const ledger = resultState?.asset_ledger;
  return (
    <div className="orch-chain" aria-label={t('orch.chain.title')}>
      {ledger && <CurrentAssets chain={chain} ledger={ledger} />}
      {chain.steps.map((s) => (
        <section key={s.node_id} className="stack-sm">
          <div className="row wrap">
            <span className="strong small">{t(`orch.step.${s.node_id}` as 'orch.step.spec')}</span>
            <Chip tone={s.status === 'succeeded' ? 'ok' : s.status === 'failed' ? 'err' : s.status === 'skipped' ? 'stale' : 'pending'}>
              {nodeStatusLabel(t, s.status)}
            </Chip>
            {s.error?.code && <span className="small err-text">{nodeErrorText(t, s.error.code, s.error.message)}</span>}
          </div>
          {s.value && <ChainValueView value={s.value} onContinue={s.node_id === 'assembly' ? onContinue : undefined} resultState={resultState} />}
        </section>
      ))}
      {openQuestions.length > 0 && (
        <section className="orch-questions">
          <span className="small strong">{t('orch.questions', { n: openQuestions.length })}</span>
          <ul>
            {openQuestions.map((q, i) => (
              <li key={i}>
                {q.id && <span className="mono">{q.id} </span>}
                {q.definition && <span className="mono">{q.definition} · </span>}
                {q.question}
                {q.resolution?.reason && <span className="faint small"> · {t('resultState.question.kept', { reason: q.resolution.reason })}</span>}
              </li>
            ))}
          </ul>
          <p className="faint small">{t('orch.questions.next')}</p>
        </section>
      )}
      {/* DF-R05: questions a completed step answered, with the evidence (never silently dropped) */}
      {resolved.length > 0 && (
        <details className="orch-questions-resolved small">
          <summary>{t('resultState.question.resolved', { n: resolved.length })}</summary>
          <ul>
            {resolved.map((q, i) => (
              <li key={i}>
                {q.id && <span className="mono">{q.id} </span>}
                {q.question}
                <span className="faint"> · {t('resultState.question.evidence', { evidence: (q.resolution?.evidence ?? []).join('; '), revision: q.resolution?.revision ?? '' })}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      <ChainHistory items={items} />
      <AssumptionList items={chain.assumptions} title={t('orch.assumptions.title')} />
    </div>
  );
}

/** BHD1 WP01 C05 (AC04): what the request's current revision really has, from its asset ledger — the STEP only
 * "exported" with its file, the drawing packages and delivery bound to it, and why a step after it failed. Never a
 * product of an earlier attempt (those are listed apart, :func:`ChainHistory`). */
function CurrentAssets({ chain, ledger }: { chain: AiAssemblyChain; ledger: AssetLedger }) {
  const { t } = useI18n();
  const label = ledger.revision.label;
  const step = t(`orch.current.step.${ledger.step.state}` as 'orch.current.step.missing', { protocol: ledger.step.protocol ?? 'canonical' });
  const none = t('orch.current.none');
  const delivery = ledger.delivery.state === 'none' ? none : `${'label' in ledger.delivery ? ledger.delivery.label ?? '' : ''} (${ledger.delivery.state})`;
  const cov = ledger.revision.coverage;
  const failed = chain.steps.filter((s) => s.status === 'failed' && s.node_id !== 'assembly' && s.error?.code);
  // WP04 AC13-P5: each saved revision of this tree with its canonical STEP state, as the stage last left it
  const stage = chain.assembly_step?.assembly_revision_id === ledger.revision.id ? chain.assembly_step : undefined;
  return (
    <section className="stack-sm" data-chain-current data-asset-ledger={label} aria-label={t('orch.current.title', { label })}>
      <span className="small strong">{t('orch.current.title', { label })}</span>
      <span className="small" data-step-state={ledger.step.state}>
        {t('orch.current.assets', { label, step, drawings: ledger.drawings.map((d) => `${d.label} (${d.check_status})`).join(', ') || none, delivery })}
      </span>
      {stage && (
        <ul className="small" data-step-revisions>
          {stage.revisions.map((r) => (
            <li key={r.assembly_revision_id} data-step-revision={r.assembly_revision_id} data-step-state={r.state}>
              {revisionStepText(t, `${r.number ?? r.name ?? ''} A${r.rev_no ?? '?'}`, r.state, r.error ? nodeErrorText(t, r.error.code, r.error.message) : undefined)}
            </li>
          ))}
        </ul>
      )}
      {cov && <span className="small faint">{t('orch.current.coverage', { installed: cov.installed, target: cov.target, arranged: cov.arranged_only, without: cov.without_geometry })}</span>}
      {failed.map((s) => (
        <span key={s.node_id} className="small err-text" data-stage-failed={s.node_id}>
          {t('orch.current.stageFailed', { stage: t(`orch.step.${s.node_id}` as 'orch.step.spec'), reason: nodeErrorText(t, s.error?.code, s.error?.message) })}
        </span>
      ))}
    </section>
  );
}

/** C02 (AC04): the request's history — its result items that are not current (``current: false``: every earlier
 * attempt's product, and one bound to another revision; the one source of it, shown with or without a current revision):
 * each with the revision it is bound to and the attempt that made it, its view link and a delivery's download. */
function ChainHistory({ items }: { items: AiResultItem[] }) {
  const { t } = useI18n();
  const history = items.filter((i) => i.current === false);
  if (!history.length) return null;
  return (
    <section className="stack-sm faint" data-chain-history aria-label={t('orch.history.title')}>
      <span className="small strong">{t('orch.history.title')}</span>
      <ul>
        {history.map((i) => (
          <li key={i.ref.key} className="row wrap small" data-history-item={i.row_id ?? ''} data-bound-revision={i.bound_revision_id ?? ''}>
            <span>{i.bound_revision_label ? t('orch.history.item', { name: i.label, bound: i.bound_revision_label, attempt: i.attempt ?? '?' })
              : t('orch.history.itemUnbound', { name: i.label, attempt: i.attempt ?? '?' })}</span>
            <span className="faint">{i.ref.title}</span>
            {i.ref.source_path && <Link className="btn sm ghost" to={exactSourcePath(i.ref)}><ExternalLink aria-hidden /> {t('as.result.view')}</Link>}
            {i.asset_type === 'delivery_manifest' && i.row_id && <DeliveryDownload id={i.row_id} />}
          </li>
        ))}
      </ul>
    </section>
  );
}

function opLine(t: ReturnType<typeof useI18n>['t'], o: AiAssemblyModifyResult['ops'][number]): string {
  const s = (v: unknown) => (v === undefined || v === null ? '' : typeof v === 'string' ? v : JSON.stringify(v));
  switch (o.op) {
    case 'move_instance':
      return t('orch.op.move', { instance: s(o.instance), delta: s((o.delta as { translate?: unknown } | undefined)?.translate ?? o.placement) });
    case 'remove_instance':
      return t('orch.op.remove', { instance: s(o.instance) });
    case 'set_quantity':
      return t('orch.op.quantity', { n: s(o.quantity) });
    case 'replace_definition':
      return t('orch.op.replace', { instance: s(o.instance) });
    case 'update_definition':
      return t('orch.op.update', { def: s(o.part_id ?? o.assembly_id) });
    default:
      return `${o.op} ${s(o.instance ?? o.mate_id ?? '')}`.trim();
  }
}

export function AssemblyModifyCard({ op, plan, archived }: { op: AiOperation; plan: AiAssemblyModifyResult; archived: boolean }) {
  const { t } = useI18n();
  const { store, bumpList } = useAssistantSession();
  const [busy, setBusy] = useState(false);
  const [confirmedPlan, setConfirmedPlan] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const app = plan.application;
  const undone = planOutcome(op) === 'undone';
  const removals = plan.removals.length > 0;
  const identity = planConfirmationKey(plan);
  const confirm = confirmedPlan === identity;
  useEffect(() => { setConfirmedPlan(null); setError(null); }, [identity]);
  const applyBody = planApplyBody(plan, removals && confirm);
  const invalid = planApplyBody(plan, true) === null;
  const apply = async () => {
    if (!applyBody) return;
    setBusy(true);
    setError(null);
    try {
      await applyAssemblyPlan(op.id, applyBody);
      store.reload();
      bumpList();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={`as-wfe ${undone ? 'undone' : app ? 'applied' : plan.ops.length ? 'pending' : 'empty'}`}>
      <div className="as-wfe-head">
        {app && <Check aria-hidden />}
        <b>{undone ? t('core.plan.undone') : app ? t('orch.plan.applied', { rev: app.rev_no }) : plan.ops.length ? t('orch.plan.pending', { n: plan.ops.length }) : t('orch.plan.empty')}</b>
        <span className="faint small">
          · {plan.assembly_number} A{plan.base_rev_no}
        </span>
        {op.simulated && <SimChip />}
      </div>
      {plan.summary && <p className="as-wfe-summary">{plan.summary}</p>}
      {plan.ops.length > 0 && (
        <ol className="as-wfe-list">
          {plan.ops.map((o, i) => (
            <li key={i}>{opLine(t, o)}</li>
          ))}
        </ol>
      )}
      {plan.questions.length > 0 && (
        <ul className="as-wfe-warn">
          {plan.questions.map((q, i) => (
            <li key={i}>{q}</li>
          ))}
        </ul>
      )}
      {plan.impact && (
        <p className="faint small">
          {t('orch.plan.impact', {
            instances: plan.impact.affected_instances.length,
            bom: plan.impact.bom_changes.length,
            stale: plan.impact.will_be_stale.length,
          })}
        </p>
      )}
      {removals && !app && (
        <label className="as-wfe-warn row">
          <TriangleAlert aria-hidden />
          <input type="checkbox" checked={confirm} onChange={(e) => setConfirmedPlan(e.target.checked ? identity : null)} disabled={busy || archived || invalid} />
          <span>{t('orch.plan.confirmRemovals', { n: plan.removals.length })}</span>
        </label>
      )}
      <PlanIdentity hash={plan.plan_hash} head={plan.base_revision_id} />
      {invalid && !app && <p className="callout err slim">{t('core.plan.invalid')}</p>}
      <div className="as-wfe-acts">
        {!app && plan.ops.length > 0 && (
          <button type="button" className="btn sm primary" onClick={() => void apply()} disabled={busy || archived || !applyBody}>
            <Check /> {busy ? t('orch.plan.applying') : t('orch.plan.apply')}
          </button>
        )}
        {app && (
          <Link to={assemblyRevisionPath(plan.assembly_id, app.revision_id)} className="btn sm">
            <ExternalLink /> {t('orch.plan.open', { rev: app.rev_no })}
          </Link>
        )}
        <span className="faint small">{t('orch.plan.note')}</span>
      </div>
      <ErrorNotice error={error} overrides={{ ...AS_ERRORS, revision_conflict: 'as.err.head_changed' }} />
    </div>
  );
}
