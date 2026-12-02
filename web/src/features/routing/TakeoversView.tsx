// Settings → Evaluation → Takeovers (administrators, `routing` flag; routing R2, `GET /admin/routing/served`): per routed kind
// the period's requests by the step that served them, with a person's stop and the requests no step could serve counted
// apart; then the takeovers, newest first and paged: both steps' models (current labels), reason, class, stop, time lost,
// the step that served and the request's duration. Metadata only: the server's reply holds no request or reply text, no
// person, project, conversation, operation, run or node, and this view shows nothing else. Period and kind filter both
// parts, step and reason the takeovers only. Refresh, the selects and the pager's buttons stay rendered and focusable while
// a page loads (the previous page stays shown), so a keyboard user keeps their place.

import { ChevronLeft, ChevronRight, RefreshCw } from 'lucide-react';
import { useEffect, useState } from 'react';
import {
  getRoutingServed, ROUTED_KINDS, ROUTING_SERVED_PAGE,
  type RoutedKind, type RoutingServedStep, type RoutingServedTotals, type RoutingTakeover,
} from '../../api/routing';
import { Chip } from '../../components/ui/Badges';
import { Button, IconButton } from '../../components/ui/Button';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { clampOffset } from '../evaluation/model';
import { useRoutingLabels } from './labels';
import { periodStart, reasonFilter, SERVED_PERIODS, STEP_OF_RANK, type ServedPeriod } from './model';
import './routing.css';

type StepFilter = '' | '2' | '3';

export function TakeoversView() {
  const { t, tn, fmt } = useI18n();
  const labels = useRoutingLabels();
  const [days, setDays] = useState<ServedPeriod>(7);
  const [kind, setKind] = useState<RoutedKind | ''>('');
  const [step, setStep] = useState<StepFilter>('');
  const [reasonText, setReasonText] = useState('');
  const [reason, setReason] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  // `from` is computed when the page is read, so Refresh moves the period's end to now
  const served = useResource((signal) => getRoutingServed({
    kind: kind || null, from: periodStart(days), step: step ? (Number(step) as 2 | 3) : null, reason, offset, limit: ROUTING_SERVED_PAGE,
  }, { signal }), [days, kind, step, reason, offset]);
  const total = served.data?.total;
  // The list shrank under the current page (a refresh moved the period): go to its last page.
  useEffect(() => {
    if (total !== undefined && offset > 0 && offset >= total) setOffset(clampOffset(total, ROUTING_SERVED_PAGE, offset));
  }, [total, offset]);

  if (!served.data) return served.error ? <ErrorState error={served.error} onRetry={served.reload} /> : <SkeletonRows rows={4} cols={4} />;
  const view = served.data;
  const applyReason = () => { setReason(reasonFilter(reasonText)); setOffset(0); };
  return (
    <div className="stack rt-view" data-rt-served>
      <p className="ev-note">{t('routing.served.intro')}</p>
      <div className="ev-filters">
        <label className="field">
          <span>{t('routing.served.period')}</span>
          <select className="select sm" value={days} onChange={(e) => { setDays(Number(e.target.value) as ServedPeriod); setOffset(0); }}>
            {SERVED_PERIODS.map((d) => <option key={d} value={d}>{tn('routing.served.days', d, { count: fmt.number(d) })}</option>)}
          </select>
        </label>
        <label className="field">
          <span>{t('routing.served.kind')}</span>
          <select className="select sm" value={kind} onChange={(e) => { setKind(e.target.value as RoutedKind | ''); setOffset(0); }}>
            <option value="">{t('routing.served.allKinds')}</option>
            {ROUTED_KINDS.map((k) => <option key={k} value={k}>{labels.kind(k)}</option>)}
          </select>
        </label>
        <span className="grow" />
        {/* `loading`, not `disabled`: a natively disabled button drops a keyboard user's focus to the page start */}
        <Button size="sm" icon={<RefreshCw />} loading={served.loading} onClick={served.reload}>{t('routing.served.refresh')}</Button>
      </div>
      <p className="faint small" data-rt-served-period>
        {t('routing.served.periodShown', { from: fmt.dateTime(view.period.from), to: fmt.dateTime(view.period.to) })}
      </p>
      <ErrorNotice error={served.error} onRetry={served.reload} />

      <section className="panel">
        <div className="panel-h"><h2>{t('routing.served.totals')}</h2></div>
        <div className="panel-b stack-sm">
          <p className="ev-note">{t('routing.served.totalsHint')}</p>
          <Totals totals={view.totals} />
        </div>
      </section>

      <section className="panel">
        <div className="panel-h"><h2>{t('routing.served.rows')}</h2></div>
        <div className="panel-b stack">
          <div className="ev-filters">
            <label className="field">
              <span>{t('routing.served.step')}</span>
              <select className="select sm" value={step} onChange={(e) => { setStep(e.target.value as StepFilter); setOffset(0); }}>
                <option value="">{t('routing.served.anyStep')}</option>
                {(['2', '3'] as const).map((n) => <option key={n} value={n}>{t('routing.served.stepN', { n })}</option>)}
              </select>
            </label>
            <form className="rt-reason-filter" onSubmit={(e) => { e.preventDefault(); applyReason(); }}>
              <label className="field">
                <span>{t('routing.served.reason')}</span>
                <input className="input" value={reasonText} maxLength={40} autoComplete="off" spellCheck={false}
                  onChange={(e) => setReasonText(e.target.value)} />
              </label>
              <button type="submit" className="btn sm">{t('routing.served.reasonApply')}</button>
            </form>
          </div>
          {view.items.length === 0 ? <p className="faint" data-rt-served-none>{t('routing.served.none')}</p> : (
            <ul className="rt-takeovers">
              {view.items.map((row) => <TakeoverRow key={row.id} row={row} />)}
            </ul>
          )}
          {view.total > 0 && (
            <nav className="ev-pager" aria-label={t('routing.served.rows')}>
              <span className="faint small">{t('routing.served.range', {
                from: fmt.number(Math.min(offset + 1, view.total)), to: fmt.number(Math.min(offset + view.items.length, view.total)), total: fmt.number(view.total),
              })}</span>
              <span className="grow" />
              <IconButton size="sm" icon={<ChevronLeft />} label={t('routing.served.prev')} focusableWhenDisabled disabled={offset <= 0 || served.loading}
                onClick={() => setOffset(Math.max(0, offset - ROUTING_SERVED_PAGE))} />
              <IconButton size="sm" icon={<ChevronRight />} label={t('routing.served.next')} focusableWhenDisabled
                disabled={offset + ROUTING_SERVED_PAGE >= view.total || served.loading} onClick={() => setOffset(offset + ROUTING_SERVED_PAGE)} />
            </nav>
          )}
        </div>
      </section>
    </div>
  );
}

/** One row per kind; the table scrolls inside its own box at 375 px (the page never does). */
function Totals({ totals }: { totals: RoutingServedTotals[] }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const n = (value: number) => fmt.number(value);
  return (
    <div className="table-wrap">
      <table className="t dense rt-totals" data-rt-totals>
        <thead>
          <tr>
            <th>{t('routing.served.col.kind')}</th>
            <th className="num">{t('routing.served.col.requests')}</th>
            <th className="num">{t('routing.served.col.first')}</th>
            <th className="num">{t('routing.served.col.fallback')}</th>
            <th className="num">{t('routing.served.col.final')}</th>
            <th className="num">{t('routing.served.col.startedLater')}</th>
            <th className="num">{t('routing.served.col.stopped')}</th>
            <th className="num">{t('routing.served.col.exhausted')}</th>
            <th className="num">{t('routing.served.col.takeovers')}</th>
            <th className="num">{t('routing.served.col.personStops')}</th>
          </tr>
        </thead>
        <tbody>
          {totals.map((row) => (
            <tr key={row.kind} data-rt-total={row.kind}>
              <td>{labels.kind(row.kind)}</td>
              <td className="num">{n(row.requests)}</td>
              <td className="num">{n(row.served.first)}</td>
              <td className="num">{n(row.served.fallback)}</td>
              <td className="num">{n(row.served.final)}</td>
              <td className="num">{n(row.started_later)}</td>
              <td className="num">{n(row.stopped_by_user)}</td>
              <td className="num">{n(row.exhausted)}</td>
              <td className="num">{n(row.takeovers)}</td>
              <td className="num">{n(row.person_stops)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function StepModel({ n, step }: { n: number; step: RoutingServedStep }) {
  const { t } = useI18n();
  const labels = useRoutingLabels();
  return (
    <div className="rt-served-step">
      <span className="rt-step-n">{t('routing.served.stepN', { n })}</span>
      {step.model_id === null && step.label === null ? <span className="faint">{t('routing.served.noModel')}</span> : (
        <>
          <strong className="ev-wrap">{step.label ?? t('routing.served.removed')}</strong>
          {step.model_id && <span className="mono faint small ev-wrap">{step.model_id}</span>}
          {step.route_id && <span className="tag mono" title={t('routing.route.title')}>{labels.route(step.route_id)}</span>}
        </>
      )}
    </div>
  );
}

/** Seconds with one decimal ("2.5 s"); a missing value is "unknown". */
function useSeconds() {
  const { t, fmt } = useI18n();
  return (ms: number | null) => (ms === null ? t('eval.unknown') : t('routing.served.seconds', { n: fmt.number(ms / 1000, { maximumFractionDigits: 1 }) }));
}

function TakeoverRow({ row }: { row: RoutingTakeover }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const seconds = useSeconds();
  return (
    <li className="rt-takeover" data-rt-takeover={row.id}>
      <div className="rt-takeover-head">
        <strong>{labels.kind(row.kind)}</strong>
        <span className="faint small">{labels.slot(row.slot)}</span>
        <time className="faint small" dateTime={row.at}>{fmt.dateTime(row.at)}</time>
        {row.at_start && <Chip tone="pending">{t('routing.served.atStart')}</Chip>}
        {row.person_stop && <Chip tone="warn">{t('routing.served.personStop')}</Chip>}
      </div>
      <div className="rt-takeover-steps">
        <StepModel n={row.from_step} step={row.from} />
        <span aria-hidden className="faint">→</span>
        <StepModel n={row.to_step} step={row.to} />
      </div>
      <div className="rt-takeover-facts faint small">
        <span>{t('routing.served.reasonShown', { code: row.reason_code })}</span>
        {row.failure_class && <span>{t('routing.served.classShown', { code: row.failure_class })}</span>}
        {row.stop_reason && <span>{t('routing.served.stopShown', { code: row.stop_reason })}</span>}
        <span>{t('routing.served.lost', { time: seconds(row.lost_ms) })}</span>
        <span>{row.served_rank ? t('routing.served.servedBy', { n: STEP_OF_RANK[row.served_rank] }) : t('routing.served.notFinished')}</span>
        {row.served_rank && <span>{t('routing.served.duration', { time: seconds(row.duration_ms) })}</span>}
      </div>
    </li>
  );
}
