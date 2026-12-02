// The versions of a kind's list or of the settings, newest first, paged by the server's `total`; the newest version can be
// undone after a confirmation with a reason. An undo writes a new version equal to the one before (the server checks
// every model again and refuses, naming it, a model that is no longer usable).

import { Undo2 } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { ROUTING_HISTORY_PAGE, type RoutingHistoryQuery, type RoutingPage, type RoutingUndoIn } from '../../api/routing';
import type { EvalAuthor } from '../../api/evaluation';
import { Dialog } from '../../components/ui/Dialog';
import { ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { reasonValue } from './model';
import { ReasonField, RoutingError, VersionMeta } from './parts';

interface Version {
  version: number;
  source: string | null;
  undo_of_version: number | null;
  reason: string | null;
  author: EvalAuthor | null;
  created_at: string | null;
}

export interface HistoryPanelProps<V extends Version, R> {
  /** "the final fallback", or a kind's name. */
  subject: string;
  /** The newest version the panel's owner shows (a change reloads the history). */
  version: number;
  load: (q: RoutingHistoryQuery, o: { signal?: AbortSignal }) => Promise<RoutingPage<V>>;
  /** What a version holds (its models, or its final fallback). */
  describe: (item: V) => ReactNode;
  /** The confirmation text: what version n + 1 will hold (`previous` is version n - 1, null for version 0). */
  undoText: (previous: V | null, next: number, previousVersion: number) => string;
  undo: (body: RoutingUndoIn) => Promise<R>;
  onUndone: (result: R) => void;
  /** Reload the owner's view (after a conflict). */
  onReload: () => void;
}

export function HistoryPanel<V extends Version, R>({ subject, version, load, describe, undoText, undo, onUndone, onReload }: HistoryPanelProps<V, R>) {
  const { t, fmt } = useI18n();
  const [offset, setOffset] = useState(0);
  const res = useResource((signal) => load({ limit: ROUTING_HISTORY_PAGE, offset }, { signal }), [offset, version]);
  const [confirming, setConfirming] = useState(false);
  const [done, setDone] = useState<number | null>(null);
  const doneRef = useRef<HTMLParagraphElement>(null);
  // The undo button's row is replaced by the new version: once an undo succeeded the dialog returns focus nowhere and the
  // result line takes it after it renders (never the page start); a dismissed dialog returns focus to the button.
  const sent = useRef(false);
  useEffect(() => { if (done !== null) doneRef.current?.focus(); }, [done]);

  const page = res.data;
  const items = page?.items ?? [];
  const newest = offset === 0 && items[0]?.version === version ? items[0] : null;
  return (
    <section className="rt-history" aria-label={t('routing.history.title', { subject })} data-rt-history>
      <h3>{t('routing.history.title', { subject })}</h3>
      {done !== null && <p ref={doneRef} tabIndex={-1} className="callout ok slim" role="status">{t('routing.undo.done', { version: done })}</p>}
      {!page ? (res.error ? <ErrorState error={res.error} onRetry={res.reload} /> : <SkeletonRows rows={2} cols={3} />) : page.total === 0 ? (
        <p className="faint">{t('routing.history.empty')}</p>
      ) : (
        <>
          <ol className="rt-versions">
            {items.map((item) => (
              <li key={item.version} className="rt-version" data-rt-history-version={item.version}>
                <VersionMeta meta={item} />
                <div className="small ev-wrap">{describe(item)}</div>
                {newest === item && item.version > 0 && (
                  <div className="ev-actions">
                    <button type="button" className="btn sm" onClick={() => { sent.current = false; setDone(null); setConfirming(true); }}><Undo2 /> {t('routing.undo', { version: item.version })}</button>
                  </div>
                )}
              </li>
            ))}
          </ol>
          {page.total > ROUTING_HISTORY_PAGE && (
            <div className="ev-pager">
              <span className="faint small">{t('routing.history.range', { from: fmt.number(offset + 1), to: fmt.number(Math.min(offset + items.length, page.total)), total: fmt.number(page.total) })}</span>
              <button type="button" className="btn sm" disabled={offset === 0 || res.loading} onClick={() => setOffset(Math.max(0, offset - ROUTING_HISTORY_PAGE))}>{t('routing.history.newer')}</button>
              <button type="button" className="btn sm" disabled={offset + ROUTING_HISTORY_PAGE >= page.total || res.loading} onClick={() => setOffset(offset + ROUTING_HISTORY_PAGE)}>{t('routing.history.older')}</button>
            </div>
          )}
        </>
      )}
      {confirming && newest && (
        <UndoDialog
          version={newest.version}
          text={undoText(newest.version > 1 ? items[1] ?? null : null, newest.version + 1, newest.version - 1)}
          undo={undo}
          finalFocus={() => !sent.current}
          onClose={() => setConfirming(false)}
          onUndone={(result) => { sent.current = true; setConfirming(false); setDone(newest.version); onUndone(result); }}
          onReload={() => { setConfirming(false); onReload(); }}
        />
      )}
    </section>
  );
}

function UndoDialog<R>({ version, text, undo, finalFocus, onClose, onUndone, onReload }: {
  version: number;
  text: string;
  undo: (body: RoutingUndoIn) => Promise<R>;
  finalFocus: () => boolean;
  onClose: () => void;
  onUndone: (result: R) => void;
  onReload: () => void;
}) {
  const { t } = useI18n();
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const value = reasonValue(reason);
  const confirm = async () => {
    if (value === null || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await undo({ expected_version: version, reason: value });
      onUndone(result);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      title={t('routing.undo.title', { version })}
      onClose={onClose}
      size="sm"
      busy={busy}
      role="alertdialog"
      finalFocus={finalFocus}
      onSubmit={() => void confirm()}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>{t('common.cancel')}</button>
          <button type="submit" className="btn primary" disabled={busy || value === null}><Undo2 /> {busy ? t('common.working') : t('routing.undo.confirm')}</button>
        </>
      }
    >
      <div className="stack-sm">
        <p className="muted" data-rt-undo-text>{text}</p>
        <ReasonField value={reason} onChange={setReason} disabled={busy} showInvalid />
        <RoutingError error={error} onReload={onReload} />
      </div>
    </Dialog>
  );
}
