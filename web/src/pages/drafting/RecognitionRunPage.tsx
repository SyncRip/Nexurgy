// /drafting/recognitions/:runId — one drawing recognition run: every chosen page with its status, error and cache
// mark, polling until the run is terminal, cancel, retry of failed, canceled or degraded pages (a reader did not read
// them completely), the recorded data flow (what was sent to which model), and turning the results into a drawing
// ("Open as drawing") or merging them into the drawing it already made ("Update drawing", against that drawing's
// head). A 409 is told by its code: a stale base or a run that changed is applied again on the reloaded state, a run
// already opened as a drawing points to that drawing, an unfinished run shows its pages; anything else is an error.

import { ExternalLink, FileScan, RotateCcw, Square } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useFeature } from '../../api/capabilities';
import { isApiError } from '../../api/client';
import { getDrawingDocument, pageConditions } from '../../api/drafting';
import { getProject } from '../../api/endpoints';
import {
  applyRecognitionRun,
  cancelRecognitionRun,
  getRecognitionRun,
  pageThumbnailUrl,
  retryRecognitionPages,
  type RecognitionRun,
  type RecognitionRunPage,
} from '../../api/recognition';
import { paths } from '../../app/nav';
import { projectCapabilities } from '../../auth/permissions';
import { PolicyChip } from '../../components/engineering/EngineeringChips';
import { useCrumbs, useShellProject } from '../../components/shell/ShellContext';
import { Chip } from '../../components/ui/Badges';
import { ErrorNotice, ErrorState, Spinner } from '../../components/ui/States';
import { FeatureNotice } from '../../features/capabilities/FeatureGate';
import { ConditionChip, RecognitionStatusChip } from '../../features/drafting/chips';
import '../../features/drafting/drafting.css';
import { PageThumb } from '../../features/drafting/RecognitionSetup';
import { flowRows, isDegraded, isRunTerminal, pageCounts, pageSeconds, retryablePages, runHasResults } from '../../features/drafting/recognition';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import type { MessageKey } from '../../i18n/en';

const POLL_MS = 2000;

/** The 409s of `apply` that a reload answers, with what the person is told (services/drawing_recognition.apply). */
const APPLY_CONFLICTS: Record<string, MessageKey> = {
  version_conflict: 'dr.rec.apply.conflict',
  run_changed: 'dr.rec.apply.runChanged',
  run_not_finished: 'dr.rec.apply.notFinished',
  already_applied: 'dr.rec.apply.applied',
};

/** Call `tick` every `ms` while enabled and the tab is visible (a hidden tab polls once when it returns). */
function usePoll(tick: () => void, ms: number, enabled: boolean) {
  const ref = useRef(tick);
  ref.current = tick;
  useEffect(() => {
    if (!enabled) return;
    let h: number | null = null;
    const start = () => {
      if (h === null) h = window.setInterval(() => ref.current(), ms);
    };
    const stop = () => {
      if (h !== null) window.clearInterval(h);
      h = null;
    };
    const onVis = () => {
      if (document.visibilityState === 'visible') {
        ref.current();
        start();
      } else stop();
    };
    if (document.visibilityState === 'visible') start();
    document.addEventListener('visibilitychange', onVis);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [ms, enabled]);
}

const stem = (name: string) => name.replace(/\.[^.]+$/, '');

export default function RecognitionRunPage() {
  const { runId } = useParams();
  return runId ? <RunView key={runId} runId={runId} /> : null;
}

function RunView({ runId }: { runId: string }) {
  const { t, fmt } = useI18n();
  const navigate = useNavigate();
  const enabled = useFeature('drawing_recognition');
  const res = useResource((signal) => getRecognitionRun(runId, { signal }), [runId]);
  const run = res.data?.id === runId ? res.data : undefined;
  const projectRes = useResource((signal) => getProject(run!.project_id, { signal }), [run?.project_id], { enabled: !!run?.project_id });
  const project = projectRes.data?.id === run?.project_id ? projectRes.data : undefined;
  const caps = projectCapabilities(project);
  useShellProject(project);
  useCrumbs([
    { label: t('area.resources'), to: paths.materials(run?.project_id, { type: 'drawing', subtype: 'drawing_document' }) },
    { label: run?.source.name ?? '…', mono: true },
  ]);
  const doc = useResource((signal) => getDrawingDocument(run!.document_id!, { signal }), [run?.document_id], { enabled: !!run?.document_id });
  const terminal = run ? isRunTerminal(run) : false;
  usePoll(res.reload, POLL_MS, !!run && !terminal);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [conflict, setConflict] = useState<{ message: MessageKey; documentId: string | null } | null>(null);
  const [title, setTitle] = useState<string | null>(null);
  const [number, setNumber] = useState('');

  if (res.error && !run) return <div className="page"><ErrorState error={res.error} onRetry={res.reload} /></div>;
  if (!run) return <div className="page"><Spinner label={t('dr.rec.run.loading')} /></div>;

  const canWrite = enabled && caps.design;
  const retry = retryablePages(run);
  const counts = run.counts ?? pageCounts(run);
  const pages = [...(run.pages ?? [])].sort((a, b) => a.index - b.index);
  const name = run.source.name;
  const modelUsed = run.options.readers?.model !== false;
  const flow = flowRows(run.data_flow);
  const snapshot = flowRows(run.model_snapshot);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
      res.reload();
    }
  };

  const apply = async (update: boolean) => {
    setBusy(true);
    setError(null);
    setConflict(null);
    try {
      const body = update
        ? { document_id: run.document_id!, base_version_id: doc.data?.head?.id }
        : { title: (title ?? stem(name)).trim() || stem(name), ...(number.trim() ? { number: number.trim() } : {}) };
      const next = await applyRecognitionRun(run.id, body);
      navigate(paths.drawingDocument(next.id));
    } catch (e) {
      const message = isApiError(e) && e.status === 409 ? APPLY_CONFLICTS[e.code] : undefined;
      if (message && isApiError(e)) {
        const documentId = typeof e.details.document_id === 'string' ? e.details.document_id : null;
        setConflict({ message, documentId });
        doc.reload();
        res.reload();
      } else setError(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page dr-run">
      <header className="dr-head">
        <div className="dr-titles">
          <span className="eyebrow-sm">{t('dr.rec.run.eyebrow')}</span>
          <h1>
            <FileScan aria-hidden /> <span className="mono">{name}</span>
          </h1>
          <span className="dr-chips">
            <RecognitionStatusChip status={run.status} />
            <PolicyChip policy={run.execution_policy} />
            {run.cancel_requested && !terminal && <Chip tone="stale">{t('dr.rec.run.canceling')}</Chip>}
          </span>
        </div>
        <div className="dr-head-actions">
          {canWrite && !terminal && !run.cancel_requested && (
            <button type="button" className="btn sm" disabled={busy} onClick={() => void act(() => cancelRecognitionRun(run.id))}>
              <Square aria-hidden /> {t('dr.rec.run.cancel')}
            </button>
          )}
          {canWrite && terminal && retry.length > 0 && (
            <button type="button" className="btn sm" disabled={busy} onClick={() => void act(() => retryRecognitionPages(run.id, retry))}>
              <RotateCcw aria-hidden /> {t('dr.rec.run.retry', { n: retry.length })}
            </button>
          )}
          {run.document_id && (
            <button type="button" className="btn sm ghost" onClick={() => navigate(paths.drawingDocument(run.document_id!))}>
              <ExternalLink aria-hidden /> {t('dr.rec.run.openDoc')}
            </button>
          )}
        </div>
      </header>

      <FeatureNotice feature="drawing_recognition" />
      {error != null && <ErrorNotice error={error} />}
      {run.error && <p className="callout err" role="alert"><span className="mono">{run.error.code}</span> {run.error.message ?? ''}</p>}

      <section className="dr-run-summary">
        <p className="small">
          {t('dr.rec.run.pages', { n: pages.length, total: run.page_count })}
          {(['succeeded', 'needs_review', 'running', 'queued', 'failed', 'canceled'] as const)
            .filter((s) => counts[s])
            .map((s) => ` · ${t(`dr.rec.status.${s}`)} ${counts[s]}`)
            .join('')}
        </p>
        <p className="faint small">
          {t('dr.rec.run.meta', { profile: run.profile, sha: run.source.sha256.slice(0, 12), at: fmt.dateTime(run.created_at) })}
        </p>
        {!terminal && <p className="faint small">{t('dr.rec.run.polling')}</p>}
      </section>

      <section className="dr-sec dr-run-flow">
        <header className="dr-sec-h">
          <h3>{t('dr.rec.flow.title')}</h3>
        </header>
        <p className="small">{t(modelUsed ? 'dr.rec.flow.modelOn' : 'dr.rec.flow.modelOff')}</p>
        {flow.length === 0 ? (
          <p className="faint small">{t(terminal ? 'dr.rec.flow.none' : 'dr.rec.flow.pending')}</p>
        ) : (
          <ul className="dr-list small">
            {flow.map((r, i) => (
              <li key={i}>
                {r.label && <b className="mono">{r.label} </b>}
                {r.fields.map(([k, v]) => `${k}: ${v}`).join(' · ')}
              </li>
            ))}
          </ul>
        )}
        {modelUsed && snapshot.length > 0 && (
          <p className="faint small">
            {t('dr.rec.flow.snapshot')} {snapshot.flatMap((r) => r.fields.map(([k, v]) => `${r.label ? `${r.label}.` : ''}${k}: ${v}`)).join(' · ')}
          </p>
        )}
      </section>

      <ul className="dr-run-pages" aria-label={t('dr.rec.new.pages')}>
        {pages.map((p) => (
          <PageCard key={p.index} run={run} page={p} />
        ))}
      </ul>

      {terminal && canWrite && runHasResults(run) && (
        <section className="dr-sec dr-run-apply">
          <header className="dr-sec-h">
            <h3>{t(run.document_id ? 'dr.rec.apply.updateTitle' : 'dr.rec.apply.openTitle')}</h3>
          </header>
          {conflict && (
            <p className="callout warn small" role="alert">
              {t(conflict.message)}{' '}
              {conflict.documentId && (
                <button type="button" className="btn sm" onClick={() => navigate(paths.drawingDocument(conflict.documentId!))}>
                  <ExternalLink aria-hidden /> {t('dr.rec.run.openDoc')}
                </button>
              )}
            </p>
          )}
          {run.document_id ? (
            <>
              <p className="faint small">{t('dr.rec.apply.updateHint', { v: doc.data?.head?.label ?? '…' })}</p>
              <div className="dr-row wrap">
                <button type="button" className="btn primary" disabled={busy || !doc.data?.head} onClick={() => void apply(true)}>
                  {t('dr.rec.apply.update')}
                </button>
              </div>
            </>
          ) : (
            <>
              <p className="faint small">{t('dr.rec.apply.openHint')}</p>
              <div className="form-grid">
                <label className="field">
                  <span>{t('dr.new.docTitle')}</span>
                  <input className="input" value={title ?? stem(name)} onChange={(e) => setTitle(e.target.value)} maxLength={200} />
                </label>
                <label className="field">
                  <span>
                    {t('dr.new.number')} <span className="opt">{t('dr.new.optional')}</span>
                  </span>
                  <input className="input mono" value={number} onChange={(e) => setNumber(e.target.value)} maxLength={80} placeholder="DD-0001" />
                </label>
              </div>
              <div className="dr-row wrap">
                <button type="button" className="btn primary" disabled={busy} onClick={() => void apply(false)}>
                  {t('dr.rec.apply.open')}
                </button>
              </div>
            </>
          )}
        </section>
      )}
    </div>
  );
}

function PageCard({ run, page }: { run: RecognitionRun; page: RecognitionRunPage }) {
  const { t } = useI18n();
  const summary = Object.entries(page.summary ?? {}).filter(([, v]) => typeof v === 'number' || typeof v === 'string' || typeof v === 'boolean');
  const conditions = pageConditions(page.summary?.conditions).map((c) => c.code);
  const seconds = pageSeconds(page);
  return (
    <li className={`dr-run-page is-${page.status}`}>
      <PageThumb load={(signal) => pageThumbnailUrl(run.project_id, run.file_version_id, page.index, 200, { signal })} label={page.page_id} />
      <div className="dr-run-page-h">
        <b className="mono">{page.page_id}</b>
        <RecognitionStatusChip status={page.status} />
      </div>
      <div className="dr-chips">
        {page.cached && (
          <Chip tone="measure" title={t('dr.rec.page.cacheHint', { from: page.cache_from ?? '—' })}>
            {t('dr.rec.page.cached')}
          </Chip>
        )}
        {page.attempt > 1 && <span className="faint small">{t('dr.rec.page.attempt', { n: page.attempt })}</span>}
        {seconds != null && <span className="faint small">{t('dr.rec.page.seconds', { s: seconds.toFixed(1) })}</span>}
        {conditions.map((code) => (
          <ConditionChip key={code} code={code} />
        ))}
      </div>
      {page.error && (
        <p className="small dr-rec-err">
          <span className="mono">{page.error.code}</span> {page.error.message ?? ''}
        </p>
      )}
      {isDegraded(page) && <p className="small dr-rec-err">{t('dr.rec.page.degraded')}</p>}
      {summary.length > 0 && <p className="faint small">{summary.map(([k, v]) => `${k}: ${String(v)}`).join(' · ')}</p>}
    </li>
  );
}
