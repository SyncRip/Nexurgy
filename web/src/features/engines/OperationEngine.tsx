// The CAD modeling loop of an operation whose request froze a tool policy: the policy and outcome, the four facts
// U / D / F / C, the operations in order (tool actually used, accepted / failed, review summary), the worker races, heal
// steps and diagnoses, budget, tools used, policy changes, a stop reason, the useful models kept when the loop
// stopped short of full conformance (AC01: the server's candidate layer — each with the attempt that made it and
// whether it can be had now: a model no longer stored says so instead of a dead button), and — while it runs — a
// tool policy change posted with the last change seq the page saw (it applies from the next operation). RC08-A02 (D12): "fully conformant" means the requirements the AI
// generated are met; it is shown with the scope of the saved result's check (full only for a full pass, else limited
// with its reasons) and a line that original intent and human acceptance are separate.

import './engines.css';
import { AlertTriangle, Ban, CheckCircle2, Circle, Cpu, Download, Gauge, Shuffle, XCircle } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { AI_TERMINAL, type AiOperation } from '../../api/assistant';
import type { KeptCandidate } from '../../api/types';
import {
  downloadBestStep, switchOperationTools,
  type CadToolPolicy, type ModelingOperation, type ModelingRecord, type ModelingStatus, type ToolSwitch,
} from '../../api/cadTools';
import { isApiError } from '../../api/client';
import { Chip, type Tone } from '../../components/ui/Badges';
import { ErrorNotice } from '../../components/ui/States';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { conformScope, limitedReasons } from '../cad/ResultState';
import { attemptFailureLabel, executorLabel, failureLabel, policyText, reviewText, sourceLabel, stageLabel, toolLabel } from './labels';
import { RaceList } from './RaceList';
import { ToolPolicyFields, useCadTools } from './ToolPolicyFields';
import { ENGINE_KINDS, useOperationEngine } from './useOperationEngine';

const STATUS: Record<ModelingStatus, { tone: Tone; icon: ReactNode }> = {
  fully_conformant: { tone: 'ok', icon: <CheckCircle2 aria-hidden /> },
  failed: { tone: 'err', icon: <XCircle aria-hidden /> },
  cancelled: { tone: 'pending', icon: <Ban aria-hidden /> },
  budget_exhausted: { tone: 'warn', icon: <Gauge aria-hidden /> },
};
const OP_TONE: Record<ModelingOperation['status'], Tone> = { running: 'pending', accepted: 'ok', failed: 'err' };

type FactState = 'met' | 'unmet' | 'open';
const FACT_ICON: Record<FactState, ReactNode> = { met: <CheckCircle2 aria-hidden />, unmet: <XCircle aria-hidden />, open: <Circle aria-hidden /> };

const SWITCH_ERRORS = {
  not_running: 'ct.err.not_running', invalid_cad_tools: 'ct.err.invalid_cad_tools',
  tool_unavailable: 'ct.err.tool_unavailable', seq_conflict: 'ct.err.seq_conflict',
} as const;

const policyOf = (p: CadToolPolicy): CadToolPolicy => ({ preferred_tool: p.preferred_tool, allowed_tools: p.allowed_tools });

/** U, D, F, C as separate facts: met only when the record says so; unmet once the request ended or its time passed. */
function facts(record: ModelingRecord, done: boolean) {
  const f = record.facts ?? {};
  const { limits = {}, used = {} } = record.ledger ?? {};
  const late = (s?: number) => s != null && (used.seconds ?? 0) > s;
  const d: FactState = f.timely_delivery ? 'met' : done || f.useful || late(limits.first_useful_s) ? 'unmet' : 'open';
  return [
    { letter: 'U', key: 'ct.fact.useful', state: (f.useful ? 'met' : done ? 'unmet' : 'open') as FactState, unmet: 'err' as Tone, s: undefined },
    { letter: 'D', key: 'ct.fact.timely_delivery', state: d, unmet: 'warn' as Tone, s: limits.first_useful_s ?? 300 },
    { letter: 'F', key: 'ct.fact.fully_conformant', state: (f.fully_conformant ? 'met' : done ? 'unmet' : 'open') as FactState, unmet: 'err' as Tone, s: undefined },
    { letter: 'C', key: 'ct.fact.timely_conformance', state: (f.timely_conformance ? 'met' : done || d === 'unmet' || late(limits.seconds) ? 'unmet' : 'open') as FactState, unmet: 'warn' as Tone, s: limits.seconds ?? 1200 },
  ] as const;
}

function budgetText(t: TFunction, { limits = {}, used = {} }: ModelingRecord['ledger']): string {
  return [
    limits.candidates != null && t('ct.budget.candidates', { used: used.candidates ?? 0, limit: limits.candidates }),
    limits.tool_jobs != null && t('ct.budget.jobs', { used: used.tool_jobs ?? 0, limit: limits.tool_jobs }),
    limits.seconds != null && t('ct.budget.seconds', { used: Math.round(used.seconds ?? 0), limit: Math.round(limits.seconds) }),
  ].filter(Boolean).join(' · ');
}

export function OperationEngine({ op, archived }: { op: AiOperation; archived: boolean }) {
  const { t } = useI18n();
  const { record, reload } = useOperationEngine(op);
  const [submitted, setSubmitted] = useState<ToolSwitch | null>(null);
  const frozen = op.request?.cad_tools;
  if (!frozen || !(ENGINE_KINDS.has(op.kind) || record)) return null;
  const finished = AI_TERMINAL.has(op.status);
  const done = finished || !!record?.status;
  const policy = record?.policy ?? frozen;
  // The change just posted stays shown until the record reports it (or a newer one).
  const shownSwitch = submitted && (!record?.switch || record.switch.seq < submitted.seq) ? submitted : record?.switch ?? null;
  const live = shownSwitch && shownSwitch.status !== 'rejected' ? shownSwitch : null;
  const status = record?.status ? STATUS[record.status] : undefined;
  // AC01: the kept candidates as the server projects them (the operation's state, else the engine record's)
  const kept = finished && record && record.status !== 'fully_conformant' ? (op.result_state?.candidates ?? record.kept)?.items ?? [] : [];
  const budget = record ? budgetText(t, record.ledger) : '';
  const started = !!record && (record.operations.length > 0 || !!record.status);
  const conformant = record?.status === 'fully_conformant' || !!record?.facts?.fully_conformant;
  const scope = conformScope(op.result_state);
  const scopeReasons = conformant && scope !== 'full' && op.result_state ? limitedReasons(t, op.result_state) : [];
  return (
    <div className="ct-op">
      <p className="ct-line small" title={t('ct.source', { source: sourceLabel(t, policy.source ?? frozen.source) })}>
        <Cpu aria-hidden />
        <span className="faint">{t('ct.line')}</span>
        <span>{policyText(t, policy)}</span>
        {status && record?.status && (
          <Chip tone={record.status === 'fully_conformant' && scope !== 'full' ? 'warn' : status.tone} icon={status.icon}>
            {t(`ct.status.${record.status}`)}{record.status === 'fully_conformant' ? t(`ct.scope.${scope}`) : ''}
          </Chip>
        )}
        {!finished && record?.stage && <span className="faint">{t('ct.stageNow', { stage: stageLabel(t, record.stage) })}</span>}
      </p>
      {record && started && (
        <div className="ct-facts" role="list" aria-label={t('ct.facts')}>
          {facts(record, done).map((f) => (
            <span role="listitem" key={f.letter} title={t(`${f.key}.title` as Parameters<TFunction>[0])}>
              <Chip tone={f.state === 'met' ? (f.letter === 'F' && scope !== 'full' ? 'warn' : 'ok') : f.state === 'unmet' ? f.unmet : 'pending'} icon={FACT_ICON[f.state]}>
                <b>{f.letter}</b> {t(f.key, f.s == null ? undefined : { s: Math.round(f.s) })}{f.letter === 'F' && f.state === 'met' ? t(`ct.scope.${scope}`) : ''} · {t(`ct.fact.${f.state}`)}
              </Chip>
            </span>
          ))}
        </div>
      )}
      {conformant && (
        <div className="ct-scope small faint">
          {scopeReasons.length > 0 && <ul>{scopeReasons.map((r) => <li key={r}>{r}</li>)}</ul>}
          <p>{t('ct.scope.note')}</p>
        </div>
      )}
      {record && record.operations.length > 0 && (
        <ol className="ct-ops small" aria-label={t('ct.operations')}>
          {record.operations.map((o) => <OperationRow key={o.n} rec={o} record={record} />)}
        </ol>
      )}
      {record && <RaceList record={record} />}
      {record && (record.tools_used.length > 0 || budget) && (
        <p className="ct-line small faint">
          {[record.tools_used.length > 0 && t('ct.toolsUsed', { tools: record.tools_used.map((id) => toolLabel(t, id)).join(t('ct.sep')) }),
            budget && t('ct.budget', { items: budget })].filter(Boolean).join(' · ')}
        </p>
      )}
      {record?.policy_changes.map((c, i) => (
        <p key={i} className="ct-line small"><Shuffle aria-hidden />
          <span>{t(c.operation ? 'ct.change.after' : 'ct.change.first', { n: c.operation ?? 0, from: policyText(t, c.from), to: policyText(t, c.to) })}</span>
        </p>
      ))}
      {shownSwitch && shownSwitch.status !== 'applied' && (
        <p className="ct-line small" role="status"><Shuffle aria-hidden />
          <span>{t('ct.switch.line', { seq: shownSwitch.seq, policy: policyText(t, shownSwitch), status: t(`ct.switch.status.${shownSwitch.status}`) })}</span>
        </p>
      )}
      {record?.error && record.status !== 'cancelled' && (
        <div className="callout err slim" role="status">
          <AlertTriangle aria-hidden />
          <div className="grow">
            <div>{t('ct.failed', { category: failureLabel(t, record.error.category) })}</div>
            {record.error.message && <div className="faint">{record.error.message}</div>}
            {!!record.error.alternatives?.length && <div>{t('ct.alternatives', { tools: record.error.alternatives.map((id) => toolLabel(t, id)).join(t('ct.sep')) })}</div>}
          </div>
        </div>
      )}
      {kept.map((c) => <BestModel key={c.step_sha256} opId={op.id} item={c} />)}
      {op.status === 'running' && !archived && (
        <ChangeTools opId={op.id} current={policyOf(live ?? policy)} seq={shownSwitch?.seq ?? 0} onConflict={reload}
          onSubmitted={(s) => { setSubmitted(s); reload(); }} />
      )}
    </div>
  );
}

function OperationRow({ rec, record }: { rec: ModelingOperation; record: ModelingRecord }) {
  const { t } = useI18n();
  const cands = record.candidates.filter((c) => c.operation === rec.n);
  const cand = cands.find((c) => c.g === rec.candidate) ?? cands.at(-1) ?? null;
  const attempts = rec.attempts.flatMap((id) => record.attempts.filter((a) => a.id === id));
  const last = attempts.at(-1);
  const selected = rec.decisions.at(-1)?.selected;
  const tool = cand ? executorLabel(t, cand.tool, cand.executor) : last ? executorLabel(t, last.tool, last.executor) : selected ? toolLabel(t, selected) : null;
  const tried = attempts.length > 1 || (rec.status === 'failed' && attempts.length > 0)
    ? attempts.map((a) => (a.error ? t('ct.attempt.failed', { tool: executorLabel(t, a.tool, a.executor), category: attemptFailureLabel(t, a.error) }) : executorLabel(t, a.tool, a.executor))).join(' → ')
    : null;
  return (
    <li>
      <span className="mono faint">#{rec.n}</span>
      <span>{t(`ct.purpose.${rec.purpose}`)}</span>
      {tool && <span>{tool}</span>}
      <Chip tone={OP_TONE[rec.status]}>{t(`ct.op.${rec.status}`)}</Chip>
      {cand?.review && <span className="faint ct-detail">{reviewText(t, cand.review)}</span>}
      {tried && <span className="faint ct-detail">{t('ct.attempts', { list: tried })}</span>}
    </li>
  );
}

function BestModel({ opId, item }: { opId: string; item: KeptCandidate }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const sha = item.available === 'available' ? item.blob_sha256 : null;
  const save = async () => {
    if (!sha) return;
    setBusy(true);
    setError(null);
    try { await downloadBestStep(opId, sha); } catch (e) { setError(e); } finally { setBusy(false); }
  };
  const by = executorLabel(t, item.tool, item.executor ?? 'worker');
  return (
    <div className="ct-best" data-candidate={item.g ?? ''} data-available={item.available}>
      <div className="row wrap">
        {sha ? (
          <button type="button" className="btn sm" disabled={busy} onClick={() => void save()}>
            <Download aria-hidden /> {t('ct.best.download')}
          </button>
        ) : <span className="small">{t(`ct.kept.${item.available as Exclude<KeptCandidate['available'], 'available'>}`)}</span>}
        <span className="faint small">
          {t('ct.best.hint', { by })}{item.attempt?.n != null ? ` ${t('ct.kept.attempt', { n: item.attempt.n })}` : ''}
        </span>
      </div>
      <ErrorNotice error={error} />
    </div>
  );
}

function ChangeTools({ opId, current, seq, onSubmitted, onConflict }: {
  opId: string;
  current: CadToolPolicy;
  seq: number;
  onSubmitted: (s: ToolSwitch) => void;
  onConflict: () => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState(current);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const tools = useCadTools(open);
  if (!open) {
    return (
      <div className="row wrap">
        <button type="button" className="btn sm" onClick={() => { setChoice(current); setError(null); setOpen(true); }}>
          <Shuffle aria-hidden /> {t('ct.switch.open')}
        </button>
      </div>
    );
  }
  const body: Partial<CadToolPolicy> = {};
  if (choice.preferred_tool !== current.preferred_tool) body.preferred_tool = choice.preferred_tool;
  if (choice.allowed_tools.join() !== current.allowed_tools.join()) body.allowed_tools = choice.allowed_tools;
  const apply = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await switchOperationTools(opId, { ...body, expected_seq: seq });
      onSubmitted({ seq: res.seq, ...choice, requested_at: new Date().toISOString(), status: 'pending' });
      setOpen(false);
    } catch (e) {
      setError(e);
      if (isApiError(e) && e.code === 'seq_conflict') onConflict();
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="ct-switch">
      <ToolPolicyFields value={choice} tools={tools.data} disabled={busy} onChange={setChoice} />
      <p className="faint small">{t('ct.switch.hint')}</p>
      <div className="row wrap">
        <button type="button" className="btn sm primary" disabled={busy || !Object.keys(body).length} onClick={() => void apply()}>
          {busy ? t('ct.switch.applying') : t('ct.switch.apply')}
        </button>
        <button type="button" className="btn sm ghost" disabled={busy} onClick={() => setOpen(false)}>{t('common.cancel')}</button>
      </div>
      <ErrorNotice error={tools.error} onRetry={tools.reload} />
      <ErrorNotice error={error} overrides={SWITCH_ERRORS} />
    </div>
  );
}
