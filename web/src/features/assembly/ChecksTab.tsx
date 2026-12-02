// Checks tab: each engineering check of this exact revision with its own status chip (a skipped or missing check
// never reads as passed), the findings (interference pairs and volumes, contacts, clearance, mate problems and how far
// the mates position the instances, BOM / spec problems), notes and the assumptions to confirm (S5). Standard runs
// real checks; on a Turbo revision a standard run appends real results while the skipped records stay in history.

import { useState } from 'react';
import { runChecks, type AssemblyRevision, type CheckRecord } from '../../api/assemblies';
import { CheckStatusChip, PolicyChip, UnverifiedChip } from '../../components/engineering/EngineeringChips';
import { Chip } from '../../components/ui/Badges';
import { Field } from '../../components/ui/Form';
import { ErrorNotice } from '../../components/ui/States';
import { useI18n } from '../../i18n/I18nProvider';
import { embeddingText } from '../cad/ResultState';
import { AssemblyAssumptionsPanel } from './AssumptionsPanel';
import { EngineeringReviewPanel } from './EngineeringReviewPanel';
import { checkRows, fmtNum, matePositioning, revisionUnverified, safeCheckStatus, shownList, type PositioningWarning } from './model';
import { RevisionCheckChip } from './RevisionCheckChip';

type Pair = { a: { names: string[] }; b: { names: string[] }; volume_mm3?: number; distance_mm?: number; required_mm?: number;
  code?: string; declared?: { key?: string | null; max_volume_mm3?: unknown } | null };
const nm = (p: { names: string[] }) => p.names.join(' / ');
const SHOWN = 30;

export function ChecksTab({ rev, projectId, canRun, onUpdated, onReload }: { rev: AssemblyRevision; projectId: string; canRun: boolean; onUpdated: (r: AssemblyRevision) => void; onReload?: () => void }) {
  const { t } = useI18n();
  const [clearance, setClearance] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const interference = rev.checks['assembly.interference'];
  const run = async (policy?: 'standard') => {
    setBusy(true);
    setError(null);
    try {
      const c = clearance.trim() === '' ? null : Number(clearance);
      onUpdated(await runChecks(rev.id, { execution_policy: policy, clearance_mm: c !== null && Number.isFinite(c) ? c : null }));
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-h row">
          <strong>{t('asm.checks.title')}</strong>
          <span className="grow" />
          <span className="faint small">{t('asm.checks.overall')}</span>
          {/* CAP-08: the revision's one result state wins (the check with its scope, failures first); the stored
              check status and verification only for revisions from before it */}
          <RevisionCheckChip rev={rev} />
          <PolicyChip policy={rev.execution_policy} />
          {revisionUnverified(rev) && <UnverifiedChip />}
        </div>
        {canRun && (
          <div className="panel-b row asm-run">
            <Field label={t('asm.checks.clearance')} hint={t('asm.checks.clearanceHint')} optional>
              <input className="input mono" inputMode="decimal" value={clearance} onChange={(e) => setClearance(e.target.value)} placeholder="0.1" />
            </Field>
            <button type="button" className="btn primary" disabled={busy} onClick={() => void run()}>
              {busy ? t('asm.checks.running') : t('asm.checks.run')}
            </button>
            {rev.execution_policy === 'turbo' && (
              <button type="button" className="btn" disabled={busy} onClick={() => void run('standard')}>
                {t('asm.checks.runStandard')}
              </button>
            )}
          </div>
        )}
        {error ? <ErrorNotice error={error} /> : null}
        <ul className="asm-checks">
          {checkRows(rev).map(({ name, record }) => (
            <li key={name}>
              <div className="row">
                <strong>{t(`asm.checks.name.${name}` as 'asm.checks.name.assembly.bom')}</strong>
                {name === 'assembly.interference' && embeddedPass(record) ? (
                  <Chip tone="warn">{t('resultState.check.passed_limited')}</Chip>
                ) : (
                  <CheckStatusChip status={record ? safeCheckStatus(record.status) : 'not_requested'} />
                )}
                {!record && <span className="faint small">{t('asm.checks.notRun')}</span>}
                {rev.check_history[name] > 1 && <span className="faint small">{t('asm.checks.history', { n: rev.check_history[name] })}</span>}
              </div>
              {record && <Findings name={name} record={record} />}
            </li>
          ))}
        </ul>
      </section>
      {/* BHD1 WP05 (AC19): what the checks measured, decided item by item against this revision's fingerprint */}
      {interference ? <EngineeringReviewPanel key={`review:${rev.id}:${interference.at ?? ''}`} rev={rev} canReview={canRun} /> : null}
      {(rev.notes.length > 0 || (rev.solve.notes ?? []).length > 0) && (
        <section className="panel">
          <div className="panel-h">
            <strong>{t('asm.notes.title')}</strong>
          </div>
          <ul className="panel-b small stack-sm">
            {[...rev.notes, ...(rev.solve.notes ?? [])].map((n, i) => (
              <li key={i}>
                <span className="mono faint">{n.code}</span> {n.message}
              </li>
            ))}
          </ul>
        </section>
      )}
      {/* S5: 确认假设 of this exact revision (its own, its spec's and its parts' values) under the W0 §2.2 rule */}
      <AssemblyAssumptionsPanel key={`${rev.id}:${rev.check_status}`} rev={rev} projectId={projectId} canConfirm={canRun} onChanged={onReload} />
    </div>
  );
}

/** CAP-08 (ISS-09): a passed interference check with declared embeddings is a limited pass, never "no overlap". */
export function embeddedPass(record: CheckRecord | null | undefined): boolean {
  return !!record && record.status === 'passed' && Number((record as Record<string, unknown>).declared_count ?? 0) > 0;
}

export function Findings({ name, record }: { name: string; record: CheckRecord }) {
  const { t } = useI18n();
  const r = record as CheckRecord & Record<string, unknown>;
  if (name === 'assembly.interference') {
    const clashes = (r.interferences as Pair[] | undefined) ?? [];
    const embedded = (r.declared_overlaps as Pair[] | undefined) ?? [];
    const errors = typeof r.error_count === 'number' ? r.error_count : Array.isArray(r.errors) ? r.errors.length : 0; // the list is capped
    const v = (p: Pair) => fmtNum(p.volume_mm3 ?? 0, 3);
    const cap = (p: Pair) => String(p.declared?.max_volume_mm3 ?? '—');
    const key = (p: Pair) => p.declared?.key ?? '—';
    // the three classes in one view (CAP-08): undeclared overlaps (and declared ones over / without a valid maximum)
    // fail; declared embeddings within their maximum pass limited with measured ≤ limit; contacts are no overlap
    return (
      <div className="small stack-sm">
        {typeof r.pairs_checked === 'number' && (
          <span className="faint">{t('asm.checks.pairs', { checked: r.pairs_checked as number, candidates: r.candidate_pairs as number, s: r.elapsed_s as number })}</span>
        )}
        {r.budget_exceeded ? <p className="callout slim warn">{t('asm.checks.budget')}</p> : null}
        {clashes.length > 0 && (
          <ul className="asm-findings">
            {clashes.slice(0, SHOWN).map((p, i) => (
              <li key={i}>
                {p.code === 'declared_max_exceeded' ? t('asm.checks.clashOver', { a: nm(p.a), b: nm(p.b), v: v(p), max: cap(p), key: key(p) })
                  : p.code === 'declared_invalid' ? t('asm.checks.clashInvalid', { a: nm(p.a), b: nm(p.b), v: v(p), key: key(p) })
                  : t('asm.checks.clash', { a: nm(p.a), b: nm(p.b), v: v(p) })}
              </li>
            ))}
            {Number(r.interference_count ?? clashes.length) > SHOWN && <li className="faint">… {Number(r.interference_count ?? clashes.length) - SHOWN}</li>}
          </ul>
        )}
        {embedded.length > 0 && (
          <>
            <span className="strong">{t('asm.checks.embeddedTitle', { n: Number(r.declared_count ?? embedded.length) })}</span>
            <ul className="asm-findings">
              {embedded.slice(0, SHOWN).map((p, i) => (
                <li key={i}>{embeddingText(t, { a: p.a, b: p.b, volume_mm3: p.volume_mm3, max_volume_mm3: p.declared?.max_volume_mm3, key: p.declared?.key })}</li>
              ))}
            </ul>
          </>
        )}
        {typeof r.contact_count === 'number' && r.contact_count > 0 && <span className="faint">{t('asm.checks.contacts', { n: r.contact_count as number })}</span>}
        {errors > 0 && <span className="faint">{t('asm.checks.errors', { n: errors })}</span>}
      </div>
    );
  }
  if (name === 'assembly.clearance') {
    const v = (r.violations as Pair[] | undefined) ?? [];
    return v.length ? (
      <ul className="asm-findings small">
        {v.map((p, i) => (
          <li key={i}>{t('asm.checks.tight', { a: nm(p.a), b: nm(p.b), d: fmtNum(p.distance_mm ?? 0, 4), req: p.required_mm ?? 0 })}</li>
        ))}
      </ul>
    ) : null;
  }
  if (name === 'assembly.mate_residual') {
    const probs = (r.problems as { mate_id: string; status: string; message?: string }[] | undefined) ?? [];
    const under = (r.under_constrained as { instance: string; dof: number }[] | undefined) ?? [];
    const unplaced = (r.unplaced as string[] | undefined) ?? [];
    const positioning = matePositioning(record);
    return (
      <div className="small stack-sm">
        {probs.length > 0 && (
          <ul className="asm-findings">
            {probs.map((p) => (
              <li key={p.mate_id}>
                <span className="mono">{p.mate_id}</span> {t(`asm.mates.status.${p.status}` as 'asm.mates.status.conflict')} {p.message ?? ''}
              </li>
            ))}
          </ul>
        )}
        {under.length > 0 && <span className="faint">{t('asm.checks.under', { list: under.map((u) => `${u.instance} (${u.dof})`).join(', ') })}</span>}
        {unplaced.length > 0 && <span className="faint">{t('asm.checks.unplaced', { list: unplaced.join(', ') })}</span>}
        {/* Local DOF holds every other instance: a passed check does not say the instances are positioned in the frame */}
        {positioning ? (
          <>
            {positioning.counts.length > 0 && (
              <span className="faint">
                {t('asm.checks.positioning.summary', {
                  list: positioning.counts.map((c) => t(`asm.checks.positioning.${c.bucket}` as 'asm.checks.positioning.unknown', { n: c.n })).join(' · '),
                })}
              </span>
            )}
            {/* capped like the interference findings: the record caps its lists, the page shows at most SHOWN of them */}
            {positioning.warnings.slice(0, SHOWN).map((w, i) => (
              <p key={i} className="callout slim warn">
                <PositioningWarningText warning={w} />
              </p>
            ))}
            {positioning.warningCount > SHOWN && <span className="faint">… {t('asm.checks.warn.more', { n: positioning.warningCount - SHOWN })}</span>}
          </>
        ) : (
          <span className="faint">{t('asm.checks.positioning.notRecorded')}</span>
        )}
      </div>
    );
  }
  const problems = (r.problems as { code: string; message: string }[] | undefined) ?? [];
  return problems.length ? (
    <ul className="asm-findings small">
      {problems.map((p, i) => (
        <li key={i}>
          <span className="mono faint">{p.code}</span> {p.message}
        </li>
      ))}
    </ul>
  ) : null;
}

const WARNING_CODES = ['not_positioned', 'turns_with_group', 'auto_placed', 'positioning_unknown'] as const;

/** One positioning warning of the mate check, by its code (an unknown code shows the server's message): its instances,
 *  local free motions and motions with the group, at most SHOWN of each with the totals the record gives (none claimed
 *  for a record made before the motions were counted). */
export function PositioningWarningText({ warning }: { warning: PositioningWarning }) {
  const { t, lang } = useI18n();
  const code = WARNING_CODES.find((c) => c === warning.code);
  if (!code) return <>{warning.message}</>;
  // Chinese sentences end in "。" and run on without a space; their list items are separated by "；"
  const zh = lang === 'zh';
  const next = zh ? '' : ' ';
  const moves = (list: PositioningWarning['free'], total: number | null) =>
    shownList(
      list.map((f) => `${f.instance} ${t(`asm.props.free.${f.motion}` as 'asm.props.free.translate')} (${f.axis.map((n) => fmtNum(n, 3)).join(', ')})`),
      total,
      SHOWN,
      zh ? '；' : '; ',
    );
  return (
    <>
      {t(`asm.checks.warn.${code}`, { list: shownList(warning.instances, warning.instanceCount, SHOWN) })}
      {warning.free.length > 0 && `${next}${t('asm.checks.warn.free', { list: moves(warning.free, warning.freeCount) })}`}
      {warning.jointFree.length > 0 && `${next}${t('asm.checks.warn.joint', { list: moves(warning.jointFree, warning.jointFreeCount) })}`}
    </>
  );
}
