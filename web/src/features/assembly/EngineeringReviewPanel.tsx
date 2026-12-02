// BHD1 WP05 (AC19): a person's engineering review of what this exact revision's own checks measured — every
// interference pair, the contacts, the motion objects of every level and the arranged-only instances with their cause —
// each decided one by one (a disposition or an approval with its basis), recorded against the current fingerprint and
// appended to the audit. A changed revision (409) or an object that cannot be approved (422) is said so; nothing is
// accepted in bulk.

import { useState } from 'react';
import {
  getEngineeringWorksheet,
  submitEngineeringReview,
  type AssemblyRevision,
  type Disposition,
  type EngineeringReviewBody,
  type MotionObject,
  type ReviewPair,
} from '../../api/assemblies';
import { ApiError } from '../../api/client';
import { Chip } from '../../components/ui/Badges';
import { ErrorNotice } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { fmtNum } from './model';

const PAGE = 100;
const label = (names: string[] | null | undefined, path: string) => (names && names.length ? names.join(' / ') : path);

export function EngineeringReviewPanel({ rev, canReview }: { rev: AssemblyRevision; canReview: boolean }) {
  const { t } = useI18n();
  const [offset, setOffset] = useState(0);
  const [nonce, setNonce] = useState(0);
  const res = useResource((signal) => getEngineeringWorksheet(rev.id, { offset, limit: PAGE }, { signal }), [rev.id, offset, nonce]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const sheet = res.data;

  const record = async (key: string, body: EngineeringReviewBody) => {
    setBusy(key);
    setError(null);
    try {
      await submitEngineeringReview(rev.id, body);
      setNonce((n) => n + 1);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(null);
    }
  };

  if (res.error) return <ErrorNotice error={res.error} />;
  if (!sheet) return null;
  const pairs = sheet.interference.pairs;
  const objects = sheet.motion.objects;
  const total = Math.max(pairs.total, objects.total);
  const editable = canReview && sheet.current;
  return (
    <section className="panel" aria-label={t('asm.review.title')}>
      <div className="panel-h row">
        <strong>{t('asm.review.title')}</strong>
        <span className="grow" />
        {sheet.engineering && (
          <Chip tone={sheet.engineering.verdict === 'pass' ? 'ok' : sheet.engineering.verdict === 'fail' ? 'err' : 'warn'}>
            {t('asm.review.verdict', { verdict: sheet.engineering.verdict })}
          </Chip>
        )}
        <span className="faint small">{t('asm.review.reviews', { n: sheet.reviews })}</span>
      </div>
      <div className="panel-b stack-sm small">
        {!sheet.current && <p className="callout slim warn" role="alert">{t('asm.review.stale')}</p>}
        <ReviewError error={error} />
        {sheet.engineering && sheet.engineering.open.length > 0 && (
          <span className="faint">{t('asm.review.open', { list: sheet.engineering.open.join(', ') })}</span>
        )}
        <strong>{t('asm.review.pairs', { n: sheet.interference.count ?? pairs.total })}</strong>
        <ul className="asm-findings" aria-label={t('asm.review.pairs', { n: pairs.total })}>
          {pairs.items.map((p) => (
            <PairRow key={p.key} pair={p} editable={editable} busy={busy === p.key} dispositions={sheet.dispositions}
              onRecord={(disposition, basis) => record(p.key, { dispositions: [{ a: p.a.path, b: p.b.path, disposition, basis }] })} />
          ))}
        </ul>
        <span className="faint">{t('asm.review.contacts', { n: sheet.contacts.count ?? 0 })}</span>
        <strong>{t('asm.review.motion', { n: objects.total })}</strong>
        <span className="faint">
          {/* per level, the same buckets as the list (their sum is its total) */}
          {sheet.motion.levels.map((lv) => t('asm.review.level', { level: lv.path || t('asm.review.root'),
            n: (lv.counts.under_constrained ?? 0) + (lv.counts.locally_constrained ?? 0) })).join(' · ')}
        </span>
        <ul className="asm-findings" aria-label={t('asm.review.motion', { n: objects.total })}>
          {objects.items.map((o) => (
            <MotionRow key={o.instance} object={o} editable={editable} busy={busy === o.instance}
              onApprove={(basis) => record(o.instance, { allowed_dof: [{ instance: o.instance, basis }] })} />
          ))}
        </ul>
        {total > PAGE && (
          <div className="row">
            <button type="button" className="btn small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>{t('asm.review.prev')}</button>
            <span className="faint">{t('asm.review.page', { from: offset + 1, to: Math.min(total, offset + PAGE), total })}</span>
            <button type="button" className="btn small" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>{t('asm.review.next')}</button>
          </div>
        )}
        {(sheet.placement.findings ?? []).length > 0 && (
          <>
            <strong>{t('asm.review.findings')}</strong>
            <ul className="asm-findings">
              {(sheet.placement.findings ?? []).map((f) => (
                <li key={f.id}>{t('asm.review.coincident', { a: f.instances[0].join('/'), b: f.instances[1].join('/'), d: fmtNum(f.distance_mm, 4) })}</li>
              ))}
            </ul>
          </>
        )}
        {sheet.arranged.length > 0 && (
          <>
            <strong>{t('asm.review.arranged', { n: sheet.arranged.length })}</strong>
            <ul className="asm-findings">
              {sheet.arranged.map((a) => (
                <li key={a.instance}>
                  <span className="mono">{a.instance}</span> {t(`asm.review.cause.${a.cause}` as 'asm.review.cause.placement_left_open')}
                  {' → '}{t(`asm.review.recovery.${a.recovery}` as 'asm.review.recovery.needs_decision')}
                  {a.depends_on?.length ? ` ${t('asm.review.dependsOn', { list: a.depends_on.join(', ') })}` : ''}
                  {a.questions?.length ? ` ${t('asm.review.questions', { list: a.questions.join(', ') })}` : ''}
                  {a.related?.length ? ` ${t('asm.review.related', { list: a.related.join(', ') })}` : ''}
                  {a.question && (
                    <div className="faint">
                      {a.question.kind === 'replace_existing'
                        ? t('asm.review.question.replace_existing', { name: a.question.name, list: a.question.replaces.join(', ') })
                        : t('asm.review.question.confirm_quantity', { name: a.question.name })}
                    </div>
                  )}
                  {a.cause === 'placement_left_open' && a.reason ? <div className="faint">{a.reason}</div> : null}
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </section>
  );
}

function ReviewError({ error }: { error: unknown }) {
  const { t } = useI18n();
  if (!error) return null;
  if (error instanceof ApiError && error.status === 409) return <p className="callout slim warn" role="alert">{t('asm.review.stale')}</p>;
  if (error instanceof ApiError && error.status === 422) {
    const codes = ((error.details.errors as { code?: string }[] | undefined) ?? []).map((e) => e.code).filter(Boolean);
    return <p className="callout slim err" role="alert">{t('asm.review.refused', { list: codes.join(', ') || error.code })}</p>;
  }
  return <ErrorNotice error={error} />;
}

function PairRow({ pair, editable, busy, dispositions, onRecord }: {
  pair: ReviewPair; editable: boolean; busy: boolean; dispositions: Disposition[]; onRecord: (d: Disposition, basis: string) => void;
}) {
  const { t } = useI18n();
  const [choice, setChoice] = useState<Disposition>(pair.decision?.disposition ?? 'intended_fit');
  const [basis, setBasis] = useState('');
  const needsBasis = choice !== 'real_conflict';
  return (
    <li>
      {t('asm.review.pair', { a: label(pair.a.names, pair.a.path.join('/')), b: label(pair.b.names, pair.b.path.join('/')),
        v: fmtNum(pair.volume_mm3 ?? 0, 3), level: pair.level || t('asm.review.root') })}
      {pair.decision ? <Chip tone={pair.decision.disposition === 'real_conflict' ? 'err' : 'ok'}>{t(`asm.review.disp.${pair.decision.disposition}`)}</Chip>
        : <Chip tone="warn">{t('asm.review.undecided')}</Chip>}
      {editable && (
        <span className="row">
          <select className="input" aria-label={t('asm.review.disposition')} value={choice} onChange={(e) => setChoice(e.target.value as Disposition)}>
            {dispositions.map((d) => <option key={d} value={d}>{t(`asm.review.disp.${d}`)}</option>)}
          </select>
          <input className="input" aria-label={t('asm.review.basis')} placeholder={t('asm.review.basis')} value={basis} onChange={(e) => setBasis(e.target.value)} />
          <button type="button" className="btn small" disabled={busy || (needsBasis && !basis.trim())} onClick={() => onRecord(choice, basis.trim())}>
            {t('asm.review.record')}
          </button>
        </span>
      )}
    </li>
  );
}

function MotionRow({ object, editable, busy, onApprove }: { object: MotionObject; editable: boolean; busy: boolean; onApprove: (basis: string) => void }) {
  const { t } = useI18n();
  const [basis, setBasis] = useState('');
  return (
    <li>
      {t('asm.review.object', { name: label(object.names, object.instance), positioning: object.positioning, n: object.free.length,
        level: object.level || t('asm.review.root') })}
      {object.decision ? <Chip tone="ok">{t('asm.review.approved')}</Chip>
        : <Chip tone="warn">{t('asm.review.undecided')}</Chip>}
      {editable && !object.decision && (
        <span className="row">
          <input className="input" aria-label={t('asm.review.basis')} placeholder={t('asm.review.basis')} value={basis} onChange={(e) => setBasis(e.target.value)} />
          <button type="button" className="btn small" disabled={busy || !basis.trim()} onClick={() => onApprove(basis.trim())}>{t('asm.review.approve')}</button>
        </span>
      )}
    </li>
  );
}
