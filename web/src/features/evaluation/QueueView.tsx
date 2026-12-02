// The evaluation queue: counts by kind and status, the oldest wait, jobs that did not run by reason, running jobs,
// the workers seen (running ones first, stopped ones folded away) and a paged job list. A job shows ids, numbers and codes
// only (never its params). A cancel asks for confirmation: a queued job ends now, a running one is asked to stop; focus
// then lands on the result line, with its ring, since the row loses its cancel button. Refreshes every 15 s while the
// page is visible; Refresh stays focusable while it loads (the shared Button's `loading`), and so do the pager's previous /
// next buttons at their ends and while a page loads (`focusableWhenDisabled`), so a keyboard user keeps their place.

import { AlertTriangle, ChevronLeft, ChevronRight, RefreshCw, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { isApiError } from '../../api/client';
import {
  cancelEvalJob, EVAL_JOB_KINDS, EVAL_JOB_STATUSES, EVAL_JOBS_PAGE, EVAL_NOT_RUN_REASONS, getEvalJobs, getEvalQueue,
  type EvalJob, type EvalJobKind, type EvalJobStatus, type EvalQueue, type EvalWorker,
} from '../../api/evaluation';
import { Chip, type Tone } from '../../components/ui/Badges';
import { Button, IconButton } from '../../components/ui/Button';
import { ConfirmDialog } from '../../components/ui/Dialog';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';
import { cancellable, clampOffset, splitWorkers, stopPending } from './model';

export const QUEUE_REFRESH_MS = 15_000;

const STATUS_TONE: Record<EvalJobStatus, Tone> = { queued: 'pending', running: 'accent', succeeded: 'ok', failed: 'err', cancelled: 'pending', not_run: 'warn' };

// How the result line takes focus. A browser matches :focus-visible on a scripted focus only when the last input was a
// key (Chromium 151, checked 2026-11-22), so after a pointer confirm the line held focus with no ring; `focusVisible`
// (not yet in TypeScript's DOM types) asks for the ring either way, and a browser without it ignores the option.
const FOCUS_WITH_RING: FocusOptions & { focusVisible?: boolean } = { focusVisible: true };

function usePageVisible(): boolean {
  const [visible, setVisible] = useState(() => !document.hidden);
  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    document.addEventListener('visibilitychange', update);
    return () => document.removeEventListener('visibilitychange', update);
  }, []);
  return visible;
}

export function QueueView() {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const [status, setStatus] = useState<EvalJobStatus | ''>('');
  const [kind, setKind] = useState<EvalJobKind | ''>('');
  const [offset, setOffset] = useState(0);
  const queue = useResource((signal) => getEvalQueue({ signal }), []);
  const jobs = useResource((signal) => getEvalJobs({ status: status || null, kind: kind || null, offset, limit: EVAL_JOBS_PAGE }, { signal }), [status, kind, offset]);
  const [confirm, setConfirm] = useState<EvalJob | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ tone: 'ok' | 'warn'; text: string } | null>(null);
  const [cancelError, setCancelError] = useState<unknown>(null);
  // Where focus lands when the dialog closes after a cancel was sent: the result line (the row's cancel button is gone
  // once the row reads cancelled or stop requested), focused once it is rendered; the dialog then moves focus nowhere.
  // A dismissed dialog returns focus to its opener as usual.
  const outcome = useRef<HTMLDivElement>(null);
  const sent = useRef(false);
  const ask = (job: EvalJob) => { sent.current = false; setConfirm(job); };
  useEffect(() => {
    if (confirm !== null || !sent.current) return;
    sent.current = false;
    outcome.current?.focus(FOCUS_WITH_RING);
  }, [confirm]);
  const visible = usePageVisible();
  const { reload: reloadQueue } = queue;
  const { reload: reloadJobs } = jobs;
  useEffect(() => {
    if (!visible) return;
    const timer = window.setInterval(() => { reloadQueue(); reloadJobs(); }, QUEUE_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [visible, reloadQueue, reloadJobs]);
  // The list shrank under the current page (jobs ended or a filter changed elsewhere): go to its last page.
  const total = jobs.data?.total;
  useEffect(() => {
    if (total !== undefined && offset > 0 && offset >= total) setOffset(clampOffset(total, EVAL_JOBS_PAGE, offset));
  }, [total, offset]);

  const refresh = () => { reloadQueue(); reloadJobs(); };
  const cancel = async () => {
    const job = confirm;
    if (!job || busy) return;
    sent.current = true;
    setBusy(true);
    setCancelError(null);
    setResult(null);
    try {
      const { job: next } = await cancelEvalJob(job.id);
      setResult({ tone: 'ok', text: t(next.status === 'cancelled' ? 'eval.job.cancelled' : 'eval.job.stopping') });
    } catch (e) {
      if (isApiError(e) && e.code === 'job_finished') {
        const ended = typeof e.details.status === 'string' ? labels.status(e.details.status) : t('eval.unknown');
        setResult({ tone: 'warn', text: t('eval.job.alreadyEnded', { status: ended }) });
      } else setCancelError(e);
    } finally {
      setBusy(false);
      setConfirm(null);
      refresh();
    }
  };

  if (!queue.data) return queue.error ? <ErrorState error={queue.error} onRetry={queue.reload} /> : <SkeletonRows rows={4} cols={4} />;
  const q = queue.data;
  const page = jobs.data;
  return (
    <div className="stack" data-eval-queue>
      <div className="ev-toolbar">
        <strong>{t('eval.queue.limitNow', { n: fmt.number(q.limit_now) })}</strong>
        <span className="faint small">{t('eval.queue.autoRefresh')}</span>
        <span className="grow" />
        {/* `loading`, not `disabled`: a natively disabled button drops a keyboard user's focus to the page start */}
        <Button size="sm" icon={<RefreshCw />} loading={queue.loading || jobs.loading} onClick={refresh}>{t('eval.queue.refresh')}</Button>
      </div>
      <ErrorNotice error={queue.error} onRetry={queue.reload} />
      {(result !== null || cancelError !== null) && (
        <div ref={outcome} tabIndex={-1} className="stack-sm ev-outcome" data-eval-cancel-outcome>
          {result && <p className={`callout ${result.tone} slim`} role="status">{result.tone === 'warn' && <AlertTriangle aria-hidden />}{result.text}</p>}
          <ErrorNotice error={cancelError} />
        </div>
      )}

      <section className="panel">
        <div className="panel-h"><h2>{t('eval.queue.counts')}</h2></div>
        <div className="panel-b">
          <div className="table-wrap">
            <table className="t dense" data-eval-counts>
              <thead>
                <tr>
                  <th>{t('eval.queue.col.kind')}</th>
                  {EVAL_JOB_STATUSES.map((s) => <th key={s} className="r">{labels.status(s)}</th>)}
                  <th className="r">{t('eval.queue.oldestWait')}</th>
                </tr>
              </thead>
              <tbody>
                {EVAL_JOB_KINDS.map((k) => (
                  <tr key={k} data-eval-count-kind={k}>
                    <th scope="row">{labels.jobKind(k)}</th>
                    {EVAL_JOB_STATUSES.map((s) => <td key={s} className="r mono">{fmt.number(q.counts[k]?.[s] ?? 0)}</td>)}
                    <td className="r">{q.oldest_wait_s[k] == null ? t('common.none') : labels.duration(q.oldest_wait_s[k])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section className="panel">
        <div className="panel-h"><h2>{t('eval.queue.notRun')}</h2></div>
        <div className="panel-b stack-sm">
          <p className="ev-note">{t('eval.queue.notRunHint')}</p>
          <ul className="ev-reasons">
            {EVAL_NOT_RUN_REASONS.map((r) => (
              <li key={r} data-eval-reason={r}><span>{labels.reason(r)}</span><span className="mono">{fmt.number(q.not_run[r] ?? 0)}</span></li>
            ))}
          </ul>
        </div>
      </section>

      <section className="panel">
        <div className="panel-h"><h2>{t('eval.queue.running')}</h2></div>
        <div className="panel-b">
          {q.running.length ? <JobTable jobs={q.running} onCancel={ask} /> : <p className="faint">{t('eval.queue.noRunning')}</p>}
        </div>
      </section>

      <section className="panel">
        <div className="panel-h"><h2>{t('eval.queue.workers')}</h2></div>
        <div className="panel-b"><Workers queue={q} /></div>
      </section>

      <section className="panel">
        <div className="panel-h"><h2>{t('eval.queue.jobs')}</h2></div>
        <div className="panel-b stack">
          <div className="ev-filters">
            <label className="field">
              <span>{t('eval.queue.filter.status')}</span>
              <select className="select sm" value={status} onChange={(e) => { setStatus(e.target.value as EvalJobStatus | ''); setOffset(0); }}>
                <option value="">{t('eval.queue.filter.all')}</option>
                {EVAL_JOB_STATUSES.map((s) => <option key={s} value={s}>{labels.status(s)}</option>)}
              </select>
            </label>
            <label className="field">
              <span>{t('eval.queue.filter.kind')}</span>
              <select className="select sm" value={kind} onChange={(e) => { setKind(e.target.value as EvalJobKind | ''); setOffset(0); }}>
                <option value="">{t('eval.queue.filter.all')}</option>
                {EVAL_JOB_KINDS.map((k) => <option key={k} value={k}>{labels.jobKind(k)}</option>)}
              </select>
            </label>
          </div>
          {jobs.error ? <ErrorNotice error={jobs.error} onRetry={jobs.reload} /> : null}
          {!page ? (!jobs.error && <SkeletonRows rows={3} cols={5} />) : page.items.length === 0 ? <p className="faint">{t('eval.queue.noJobs')}</p> : <JobTable jobs={page.items} onCancel={ask} />}
          {page && page.total > 0 && (
            <nav className="ev-pager" aria-label={t('eval.queue.jobs')}>
              <span className="faint small">{t('eval.queue.range', { from: fmt.number(Math.min(offset + 1, page.total)), to: fmt.number(Math.min(offset + page.items.length, page.total)), total: fmt.number(page.total) })}</span>
              <span className="grow" />
              {/* the shared IconButton with `focusableWhenDisabled`, not native `disabled`: at either end and while a page
                  loads the button stays focusable (aria-disabled, presses ignored), so a keyboard user pressing Next to
                  the last page keeps focus on it instead of losing it to the page start */}
              <IconButton size="sm" icon={<ChevronLeft />} label={t('eval.queue.prev')} focusableWhenDisabled disabled={offset <= 0 || jobs.loading} onClick={() => setOffset(Math.max(0, offset - EVAL_JOBS_PAGE))} />
              <IconButton size="sm" icon={<ChevronRight />} label={t('eval.queue.next')} focusableWhenDisabled disabled={offset + EVAL_JOBS_PAGE >= page.total || jobs.loading} onClick={() => setOffset(offset + EVAL_JOBS_PAGE)} />
            </nav>
          )}
        </div>
      </section>

      {confirm && (
        <ConfirmDialog
          title={t('eval.job.cancelTitle')}
          body={t(confirm.status === 'running' ? 'eval.job.cancelRunning' : 'eval.job.cancelQueued')}
          confirmLabel={t('eval.job.cancelConfirm')}
          danger
          busy={busy}
          finalFocus={() => !sent.current}
          onConfirm={() => void cancel()}
          onClose={() => { if (!busy) setConfirm(null); }}
        />
      )}
    </div>
  );
}

const shortId = (id: string) => id.slice(0, 8);

/** One row per job, built from the documented job fields only. */
export function JobTable({ jobs, onCancel }: { jobs: EvalJob[]; onCancel: (job: EvalJob) => void }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  return (
    <div className="table-wrap">
      <table className="t dense ev-jobs">
        <thead>
          <tr>
            <th>{t('eval.job.id')}</th>
            <th>{t('eval.job.kind')}</th>
            <th>{t('eval.job.status')}</th>
            <th>{t('eval.job.model')}</th>
            <th>{t('eval.job.attempt')}</th>
            <th className="hide-sm">{t('eval.job.enqueued')}</th>
            <th className="hide-md">{t('eval.job.worker')}</th>
            <th>{t('eval.job.outcome')}</th>
            <th className="act" />
          </tr>
        </thead>
        <tbody>
          {jobs.map((j) => (
            <tr key={j.id} data-eval-job={j.id}>
              <td>
                <code className="mono small" title={j.id}>{shortId(j.id)}</code>
                {j.test && <div className="faint small">{t('eval.job.test', { name: j.test })}</div>}
                {j.subject_id && <div className="faint small mono" title={j.subject_id}>{t('eval.job.subject', { id: shortId(j.subject_id) })}</div>}
                {j.run_id && <div className="faint small mono" title={j.run_id}>{t('eval.job.run', { id: shortId(j.run_id) })}</div>}
              </td>
              <td>
                <div>{labels.jobKind(j.kind)}</div>
                {j.task_kind && <div className="faint small">{labels.taskKind(j.task_kind)}</div>}
                <div className="faint small">{t('eval.job.priority', { n: fmt.number(j.priority) })}</div>
              </td>
              <td>
                <span className="tag-list">
                  <Chip tone={STATUS_TONE[j.status] ?? 'pending'}>{labels.status(j.status)}</Chip>
                  {stopPending(j) && <Chip tone="warn" icon={<X aria-hidden />}>{t('eval.job.stopRequested')}</Chip>}
                </span>
              </td>
              <td>{j.model ? <><div className="ev-wrap">{j.model.label}</div><div className="mono faint small ev-wrap">{j.model.model_id}</div></> : t('common.none')}</td>
              <td className="nowrap">
                <div>{t('eval.job.attemptOf', { attempt: fmt.number(j.attempt), max: fmt.number(j.max_attempts) })}</div>
                {j.yields > 0 && <div className="faint small">{t('eval.job.yields', { n: fmt.number(j.yields) })}</div>}
              </td>
              <td className="hide-sm small">
                <div className="ev-times">
                  <span>{fmt.dateTime(j.enqueued_at)}</span>
                  {j.started_at && <span className="faint">{t('eval.job.started')}: {fmt.dateTime(j.started_at)}</span>}
                  {j.finished_at && <span className="faint">{t('eval.job.finished')}: {fmt.dateTime(j.finished_at)}</span>}
                  <span className="faint">{t('eval.job.deadline')}: {j.deadline_at ? fmt.dateTime(j.deadline_at) : t('eval.job.noDeadline')}</span>
                </div>
              </td>
              <td className="hide-md mono small ev-wrap">{j.worker_id ?? t('common.none')}</td>
              <td>
                {j.not_run_reason && <div>{labels.reason(j.not_run_reason)}</div>}
                {j.error_code && <code className="error-code">{j.error_code}</code>}
                {!j.not_run_reason && !j.error_code && t('common.none')}
              </td>
              <td className="act">
                {cancellable(j) && (
                  <button type="button" className="btn sm" aria-label={t('eval.job.cancelAria', { id: shortId(j.id) })} onClick={() => onCancel(j)}>
                    <X /> <span className="hide-sm">{t('eval.job.cancel')}</span>
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The presence rows: those seen within the server's freshness window run now and come first; older ones (a process
 * that stopped, or a container restarted under a new id) are folded away with their count until the daily prune. */
function Workers({ queue }: { queue: EvalQueue }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  if (!queue.workers.length) return <p className="faint">{t('eval.queue.noWorkers')}</p>;
  const { running, stopped } = splitWorkers(queue.workers, queue.worker_fresh_s);
  const fresh = labels.duration(queue.worker_fresh_s);
  return (
    <div className="stack-sm">
      <p className="ev-note">{t('eval.queue.workersHint', { fresh })}</p>
      {running.length ? <WorkerTable workers={running} running /> : <p className="faint" data-eval-no-running-worker>{t('eval.queue.noRunningWorker', { fresh })}</p>}
      {stopped.length > 0 && (
        <details className="ev-stopped" data-eval-stopped-workers>
          <summary>{t('eval.queue.stoppedWorkers', { n: fmt.number(stopped.length) })}</summary>
          <WorkerTable workers={stopped} running={false} />
        </details>
      )}
    </div>
  );
}

function WorkerTable({ workers, running }: { workers: EvalWorker[]; running: boolean }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  return (
    <div className="table-wrap">
      <table className="t dense">
        <thead>
          <tr>
            <th>{t('eval.queue.worker.id')}</th>
            <th>{t('eval.queue.worker.role')}</th>
            <th className="r">{t('eval.queue.worker.threads')}</th>
            <th className="r">{t('eval.queue.worker.cad')}</th>
            <th className="hide-sm">{t('eval.queue.worker.code')}</th>
          </tr>
        </thead>
        <tbody>
          {workers.map((w) => (
            <tr key={w.worker_id} data-eval-worker={w.worker_id} data-eval-worker-state={running ? 'running' : 'stopped'}>
              <td>
                <div className="mono small ev-wrap">{w.worker_id}</div>
                <div className="ev-label small">
                  <Chip tone={running ? 'ok' : 'pending'}>{t(running ? 'eval.queue.workerRunning' : 'eval.queue.workerStopped')}</Chip>
                  <span className="faint">{t(running ? 'eval.queue.seenAgo' : 'eval.queue.lastSeenAgo', { ago: labels.duration(w.seen_s) })}</span>
                </div>
              </td>
              <td>{labels.role(w.role)}</td>
              <td className="r mono">{fmt.number(w.threads)}</td>
              <td className="r mono">{fmt.number(w.cad_slots)}</td>
              <td className="hide-sm mono small">{w.code_version ?? t('common.none')}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
