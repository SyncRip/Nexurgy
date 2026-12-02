// The scoreboard's writes besides the window (evaluation-live.md §3.6, §3.7): a reset of the kind (a reason, guarded by the
// newest reset the board showed: 409 `version_conflict` keeps the reason and offers a reload), the overall reassessment
// (a reason and a `client_request_id`; it shows the benchmark commands it returns and queues nothing) and the reload of the
// exported scores. Results are inline lines; once a write was sent, focus goes to the result line, never the page start.

import { AlertTriangle, Calculator, DatabaseBackup, RefreshCw, RotateCcw } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import { isApiError } from '../../api/client';
import {
  EVAL_REASON_MAX, postEvalReassessment, postEvalReset, postEvalScoresReload,
  type EvalReassessment, type EvalScoreboard,
} from '../../api/evaluation';
import { Button } from '../../components/ui/Button';
import { ConfirmDialog, Dialog } from '../../components/ui/Dialog';
import { ErrorNotice } from '../../components/ui/States';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';
import { scoreReason } from './model';
import { useScoreFormat } from './scoreLabels';

// A scripted focus shows the ring only after a key unless asked (QueueView, evaluation-pages.md §3.3).
const FOCUS_WITH_RING: FocusOptions & { focusVisible?: boolean } = { focusVisible: true };
const newId = () => crypto.randomUUID();

type Open = 'reset' | 'reassess' | 'reload' | null;
type Outcome = { tone: 'ok' | 'warn'; text: string; reassessment?: EvalReassessment } | null;

export function ScoreActions({ board, onChanged }: { board: EvalScoreboard; onChanged: () => void }) {
  const { t, fmt, tn } = useI18n();
  const labels = useEvalLabels();
  const id = useId();
  const [open, setOpen] = useState<Open>(null);
  const [outcome, setOutcome] = useState<Outcome>(null);
  const [error, setError] = useState<unknown>(null);
  const outcomeRef = useRef<HTMLDivElement>(null);
  const sent = useRef(false);
  useEffect(() => {
    if (open !== null || !sent.current) return;
    sent.current = false;
    outcomeRef.current?.focus(FOCUS_WITH_RING);
  }, [open]);
  const show = (which: Open) => { sent.current = false; setOpen(which); };
  const done = (next: Outcome, failure: unknown = null) => {
    sent.current = true;
    setOutcome(next);
    setError(failure);
    setOpen(null);
    onChanged();
  };
  const reset = board.reset;
  const kindName = labels.taskKind(board.kind);
  return (
    <section className="panel" aria-labelledby={id} data-eval-actions>
      <div className="panel-h"><h2 id={id}>{t('eval.sb.actions')}</h2></div>
      <div className="panel-b stack-sm">
        <p className="ev-wrap" data-eval-reset={reset?.id ?? ''}>
          {reset ? t('eval.sb.reset.last', {
            when: fmt.dateTime(reset.occurred_at),
            who: reset.author?.name ?? t('eval.sb.reset.removed'),
            reason: reset.reason ?? '—',
          }) : t('eval.sb.reset.none')}
        </p>
        <div className="ev-actions">
          <Button size="sm" variant="danger" icon={<RotateCcw />} onClick={() => show('reset')}>{t('eval.sb.reset.open')}</Button>
          <Button size="sm" icon={<Calculator />} onClick={() => show('reassess')}>{t('eval.sb.reassess.open')}</Button>
          <Button size="sm" icon={<DatabaseBackup />} onClick={() => show('reload')}>{t('eval.sb.reload.open')}</Button>
        </div>
        {(outcome !== null || error !== null) && (
          <div ref={outcomeRef} tabIndex={-1} className="stack-sm ev-outcome" data-eval-score-outcome>
            {outcome && <p className={`callout ${outcome.tone} slim`} role="status">{outcome.tone === 'warn' && <AlertTriangle aria-hidden />}{outcome.text}</p>}
            {outcome?.reassessment && <Commands result={outcome.reassessment} />}
            <ErrorNotice error={error} overrides={{ export_running: 'eval.sb.err.export_running' }} />
          </div>
        )}
      </div>
      {open === 'reset' && (
        <ReasonDialog
          title={t('eval.sb.reset.title', { kind: kindName })}
          body={t('eval.sb.reset.body')}
          confirmLabel={t('eval.sb.reset.confirm')}
          danger
          finalFocus={() => !sent.current}
          conflictText={t('eval.sb.reset.conflict')}
          onReload={onChanged}
          send={async (reason) => {
            const out = await postEvalReset(board.kind, { reason, expected_reset_id: reset?.id ?? null });
            done({ tone: 'ok', text: t('eval.sb.reset.done', { kind: labels.taskKind(out.kind) }) });
          }}
          onClose={() => setOpen(null)}
        />
      )}
      {open === 'reassess' && (
        <ReasonDialog
          title={t('eval.sb.reassess.title')}
          body={t('eval.sb.reassess.body')}
          confirmLabel={t('eval.sb.reassess.confirm')}
          finalFocus={() => !sent.current}
          withRequestId
          send={async (reason, requestId) => {
            const out = await postEvalReassessment({ reason, client_request_id: requestId });
            done({ tone: 'ok', text: tn('eval.sb.reassess.done', out.resets.length), reassessment: out });
          }}
          onClose={() => setOpen(null)}
        />
      )}
      {open === 'reload' && (
        <ReloadDialog
          finalFocus={() => !sent.current}
          onDone={(next, failure) => done(next, failure)}
          onClose={() => setOpen(null)}
        />
      )}
    </section>
  );
}

/** A dialog asking for a reason (1-500 characters once trimmed). A 409 `version_conflict` keeps the reason and offers the
 * board's reload; other refusals show in the dialog. `withRequestId`: a `client_request_id` drawn per reason edit, so a
 * retry after a lost reply repeats the first write. */
function ReasonDialog({ title, body, confirmLabel, danger, finalFocus, conflictText, onReload, withRequestId, send, onClose }: {
  title: string;
  body: string;
  confirmLabel: string;
  danger?: boolean;
  finalFocus: () => boolean;
  conflictText?: string;
  onReload?: () => void;
  withRequestId?: boolean;
  send: (reason: string, requestId: string) => Promise<void>;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const fieldId = useId();
  const [text, setText] = useState('');
  const [requestId, setRequestId] = useState(newId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [tried, setTried] = useState(false);
  const reason = scoreReason(text);
  const conflict = isApiError(error) && error.code === 'version_conflict';
  const bad = tried && reason === null;
  const submit = async () => {
    setTried(true);
    if (reason === null || busy) return;
    setBusy(true);
    setError(null);
    try {
      await send(reason, requestId);
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };
  const reload = () => { setError(null); onReload?.(); };
  return (
    <Dialog
      title={title}
      onClose={onClose}
      size="md"
      busy={busy}
      finalFocus={finalFocus}
      onSubmit={() => void submit()}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>{t('common.cancel')}</button>
          <Button type="submit" variant={danger ? 'danger' : 'primary'} loading={busy} focusableWhenDisabled disabled={conflict}>{confirmLabel}</Button>
        </>
      }
    >
      <div className="stack-sm">
        <p>{body}</p>
        <div className="field">
          <label htmlFor={fieldId}>{t('eval.sb.reason')}</label>
          <textarea id={fieldId} className="input" rows={3} maxLength={EVAL_REASON_MAX} value={text} disabled={busy} data-autofocus
            aria-invalid={bad || undefined} aria-describedby={`${fieldId}-hint`}
            onChange={(e) => { setText(e.target.value); if (withRequestId) setRequestId(newId()); }} />
          <span id={`${fieldId}-hint`} className={bad ? 'field-error' : 'field-hint'}>{t(bad ? 'eval.sb.reason.invalid' : 'eval.sb.reason.hint')}</span>
        </div>
        {conflict && conflictText ? (
          <div className="callout warn" role="alert">
            <AlertTriangle aria-hidden />
            <p className="grow">{conflictText}</p>
            {onReload && <button type="button" className="btn sm" onClick={reload}><RefreshCw /> {t('eval.reload')}</button>}
          </div>
        ) : <ErrorNotice error={error} />}
      </div>
    </Dialog>
  );
}

function ReloadDialog({ finalFocus, onDone, onClose }: { finalFocus: () => boolean; onDone: (next: Outcome, failure?: unknown) => void; onClose: () => void }) {
  const { t, fmt } = useI18n();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const c = await postEvalScoresReload();
      const rt = c.reviewer_tests;
      const text = t('eval.sb.reload.done', { inserted: fmt.number(c.inserted), present: fmt.number(c.present), refused: fmt.number(c.refused), files: fmt.number(c.files) });
      // the closed reviewer tests come back with the events (scoring E5), so reloaded reviews keep counting
      onDone({ tone: 'ok', text: rt ? `${text} ${t('eval.sb.reload.tests', { inserted: fmt.number(rt.inserted), present: fmt.number(rt.present), refused: fmt.number(rt.refused), files: fmt.number(rt.files) })}` : text });
    } catch (e) {
      onDone(null, e);
    }
  };
  return (
    <ConfirmDialog
      title={t('eval.sb.reload.title')}
      body={t('eval.sb.reload.body')}
      confirmLabel={t('eval.sb.reload.confirm')}
      busy={busy}
      finalFocus={finalFocus}
      onConfirm={() => void run()}
      onClose={() => { if (!busy) onClose(); }}
    />
  );
}

/** The commands a reassessment returned, per kind and policy with case families; nothing was queued. */
function Commands({ result }: { result: EvalReassessment }) {
  const { t } = useI18n();
  const labels = useEvalLabels();
  const fmtS = useScoreFormat();
  if (result.commands.length === 0) return <p className="faint small">{t('eval.sb.reassess.none')}</p>;
  return (
    <div className="stack-sm ev-commands" data-eval-reassessment={result.reassessment_id}>
      {result.commands.map((c) => (
        <div key={`${c.kind}:${c.policy}`} className="ev-editor stack-sm" data-eval-commands={`${c.kind}:${c.policy}`}>
          <h3>{t('eval.sb.reassess.group', { kind: labels.taskKind(c.kind), policy: fmtS.policy(c.policy), k: c.k })}</h3>
          <p className="small strong">{t('eval.sb.reassess.pack')}</p>
          <pre className="mono ev-cmd">{c.pack.join('\n')}</pre>
          <p className="small strong">{t('eval.sb.reassess.run')}</p>
          {c.runs.length === 0 ? <p className="faint small">{t('eval.sb.reassess.noModels')}</p> : (
            <pre className="mono ev-cmd">{c.runs.map((r) => `# ${r.label} (${r.model_id})\n${r.command}`).join('\n')}</pre>
          )}
          <p className="small strong">{t('eval.sb.reassess.load')}</p>
          <pre className="mono ev-cmd">{c.load}</pre>
        </div>
      ))}
    </div>
  );
}
