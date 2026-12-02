import { Box, RotateCcw, TriangleAlert } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { isApiError } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';
import { useTheme } from '../../prefs/ThemeProvider';
import { useAssemblyAppearance } from '../appearance/hooks';
import {
  loadSavedAssemblyGeometry, PREVIEW_TIMEOUT_MS, PreviewMismatch, previewGone, renderSavedAssembly,
  type PreviewCache, type PreviewProgress, type SavedAssemblyGeometry, type SavedAssemblyTarget,
} from './assemblyPreviewSnapshot';

type Load = { key: string; started: number; progress?: PreviewProgress; geometry?: SavedAssemblyGeometry; error?: unknown };

/** The time now, ticking each second while `active` (the waiting time shown while loading). */
function useTicker(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active]);
  return now;
}

/** Static saved-version preview in the revision's saved colors (AC39): while loading it says the phase, done / total, the
 * time waited and what it waits on; the geometry load has a total timeout, after which it offers a retry that fetches
 * only what is still missing (never a rebuild); a version the server does not have says so and is not retried. The first
 * picture is drawn in display colors when the saved colors are not loaded yet and redrawn when they arrive (or change),
 * from the same geometry. The surrounding result link owns navigation, never the temporary canvas. */
export default function SavedAssemblyPreview({ assemblyId, revisionId, label }: SavedAssemblyTarget & { label: string }) {
  const { t } = useI18n();
  const { resolved } = useTheme();
  const host = useRef<HTMLDivElement>(null);
  const appearance = useAssemblyAppearance(revisionId).shown;
  const [attempt, setAttempt] = useState(0);
  const target = `${assemblyId}:${revisionId}`;
  const cache = useMemo<PreviewCache>(() => ({ docs: new Map() }), [target]); // eslint-disable-line react-hooks/exhaustive-deps
  const key = `${target}:${attempt}`;
  const [load, setLoad] = useState<Load>({ key: '', started: 0 });
  useEffect(() => {
    const controller = new AbortController();
    const started = Date.now();
    const settle = (next: Omit<Load, 'key' | 'started'>) => { if (!controller.signal.aborted) setLoad((s) => ({ ...(s.key === key ? s : {}), key, started, ...next })); };
    void loadSavedAssemblyGeometry({ assemblyId, revisionId }, { signal: controller.signal, cache, onProgress: (progress) => settle({ progress }) })
      .then((geometry) => settle({ geometry }), (error: unknown) => settle({ error }));
    return () => controller.abort();
  }, [assemblyId, revisionId, cache, key]);
  const current = load.key === key ? load : null;
  const geometry = current?.geometry;

  const look = appearance ?? null; // undefined while the saved colors load: the first picture does not wait (AC39-P3)
  const [picture, setPicture] = useState<{ key: string; url?: string; error?: unknown }>({ key: '' });
  useEffect(() => {
    if (!geometry?.occurrences.length || !host.current) return;
    let live = true;
    renderSavedAssembly(geometry, host.current, resolved, look).then(
      (url) => { if (live) setPicture({ key, url }); },
      (error: unknown) => { if (live) setPicture({ key, error }); });
    return () => { live = false; };
  }, [geometry, resolved, look, key]);
  const shown = picture.key === key ? picture : null; // a repaint keeps the earlier picture until the new one is drawn

  const loading = !!current && !geometry && !current.error;
  const now = useTicker(loading);
  const progress = current?.progress;
  const seconds = Math.max(0, Math.floor((now - (current?.started ?? now)) / 1000));
  const phase = (p: PreviewProgress | undefined) => t(`core.result.assemblyPhase.${p?.phase ?? 'revision'}`);
  const retry = <button type="button" className="btn sm" onClick={() => setAttempt((n) => n + 1)}><RotateCcw aria-hidden />{t('core.result.assemblyRetry')}</button>;
  const error = current?.error ?? shown?.error;
  const timedOut = (error as { name?: string } | undefined)?.name === 'TimeoutError';
  const state = shown?.url ? 'ready' : error ? (previewGone(error) ? 'gone' : timedOut ? 'timeout' : 'failed')
    : geometry ? (geometry.total ? (geometry.occurrences.length ? 'render' : 'unavailable') : 'empty') : 'loading';

  const status = (icon: ReactNode, text: string, action?: ReactNode) =>
    <span className="as-cad-preview-status faint small" role="status">{icon}<span>{text}</span>{action}</span>;
  const shownPhase = shown?.url ? (appearance === undefined ? 'appearance' : undefined) : state === 'render' ? 'render' : progress?.phase;
  return <div className="as-assembly-preview" data-state={state} data-phase={shownPhase}>
    <div className="as-cad-preview-host" ref={host} aria-hidden />
    {shown?.url ? <>
      <img src={shown.url} alt={t('core.result.preview', { version: label })} />
      {(geometry?.missing || appearance === undefined) && <span className="as-cad-preview-status as-cad-preview-note small" role="status">
        <TriangleAlert aria-hidden />
        <span>{[geometry?.missing ? t('core.result.assemblyIncomplete', { missing: geometry.missing, total: geometry.total }) : '',
          appearance === undefined ? t('core.result.assemblyPhase.appearance') : ''].filter(Boolean).join(' · ')}</span>
        {!!geometry?.missing && geometry.retryable && retry}
      </span>}
    </> : state === 'gone' ? status(<TriangleAlert aria-hidden />, error instanceof PreviewMismatch ? t('core.result.assemblyMismatch')
      : t('core.result.assemblyGone', { status: isApiError(error) ? error.status : '—' }))
      : state === 'timeout' ? status(<TriangleAlert aria-hidden />, t('core.result.assemblyTimeout', { seconds: PREVIEW_TIMEOUT_MS / 1000,
        phase: phase(progress), done: progress?.done ?? 0, total: progress?.total ?? 0 }), retry)
      : state === 'failed' ? status(<TriangleAlert aria-hidden />, t('core.result.assemblyFailed', {
        reason: isApiError(error) ? `${error.code}${error.status ? ` · HTTP ${error.status}` : ''}` : String((error as Error | undefined)?.message ?? error) }), retry)
      : state === 'empty' ? status(<Box aria-hidden />, t('core.result.assemblyEmpty'))
      : state === 'unavailable' ? status(<TriangleAlert aria-hidden />, t('core.result.assemblyIncomplete', { missing: geometry!.missing, total: geometry!.total }), geometry!.retryable ? retry : undefined)
      : status(<span className="spinner" aria-hidden />, state === 'render' ? t('core.result.assemblyPhase.render')
        : !progress ? t('core.result.assemblyLoading')
          : [progress.total ? t('core.result.assemblyProgress', { phase: phase(progress), done: progress.done, total: progress.total, seconds })
            : t('core.result.assemblyProgressPlain', { phase: phase(progress), seconds }),
          ...(progress.waiting_on ? [t('core.result.assemblyWaiting', { name: progress.waiting_on })] : [])].join(' · '))}
  </div>;
}
