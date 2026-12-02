// The requester's comparison of one request's results (scoring E4 step 15; design §7, `evaluation-live.md` §3.4). Opened
// from the request's card ("Compare results") or a `?operation=<root>&compare=1` link, loaded lazily (CompareContext).
// Blind by construction: it renders the documented fields one by one (label, status, check, files, the person's mark, the
// review texts once marked) and never a model, provider, which result was given to the person, a time or a digest; the
// token only goes back with a mark. Blindness is partial (P28): the result given to the person is the one in their
// project, and its STEP is that revision's; the panel adds nothing that names it.

import { Box, Download, RefreshCw, RotateCw } from 'lucide-react';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { saveBlob } from '../../../api/blobs';
import {
  COMPARE_COMMENT_MAX, COMPARE_MARKS, getCompareFile, getCompareRequest, postCompareMark, postCompareSkip,
  type CompareCheck, type CompareMark, type CompareMarkChoice, type CompareRequest, type CompareResult, type CompareSubject,
} from '../../../api/evaluations';
import { Button } from '../../../components/ui/Button';
import { Dialog } from '../../../components/ui/Dialog';
import { EmptyState, ErrorNotice, ErrorState, Skeleton } from '../../../components/ui/States';
import { StatusChip, type StatusKind } from '../../../components/ui/StatusChip';
import { hasKey } from '../../../i18n/core';
import type { MessageKey } from '../../../i18n/en';
import type { ErrorOverrides } from '../../../i18n/errors';
import { useI18n } from '../../../i18n/I18nProvider';
import { useTheme } from '../../../prefs/ThemeProvider';
import type { MeshDoc, MeshViewer } from '../../../three/viewer';
import {
  canSave, downloadName, downloadsOf, draftKey, editDraft, emptyDraft, markBody, previewFile, refusalOf, shownChoice, unmarkedCount,
  withState, withSubject, type MarkDraft,
} from './model';
import './compare.css';

const newId = () => crypto.randomUUID();
/** Focus moved by script shows the ring also after a pointer press (as the queue view's outcome line). */
const FOCUS_WITH_RING: FocusOptions & { focusVisible?: boolean } = { focusVisible: true };

const ERRORS: ErrorOverrides = {
  invalid_mark: 'eval.cmp.err.invalid_mark',
  comment_too_long: 'eval.cmp.err.comment_too_long',
  idempotency_conflict: 'eval.cmp.err.idempotency_conflict',
};

const RESULT_TONE: Record<string, StatusKind> = { succeeded: 'ok', failed: 'err', asked: 'warn' };
const CHECK_TONE: Record<string, StatusKind> = { passed: 'ok', passed_limited: 'warn', failed: 'err' };

type Load = { status: 'loading' } | { status: 'ready'; data: CompareRequest } | { status: 'error'; error: unknown };
/** What one subject's last action left to say: the results changed (reload), an error, or a saved / skipped line. */
type Note = { kind: 'changed' } | { kind: 'error'; error: unknown } | { kind: 'saved'; label: string } | { kind: 'skipped'; labels: string[] };

type Coded = (prefix: string, code: string | null | undefined) => string;

export default function ComparePanel({ rootOpId, onClose }: { rootOpId: string; onClose: () => void }) {
  const { t, fmt } = useI18n();
  const [load, setLoad] = useState<Load>({ status: 'loading' });
  const [drafts, setDrafts] = useState<Record<string, MarkDraft>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, Note>>({});
  const [reloading, setReloading] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const focusNext = useRef<string | null>(null);
  const seq = useRef(0);

  const coded: Coded = useCallback((prefix, code) => {
    if (!code) return t('eval.unknown');
    return hasKey(`${prefix}${code}`) ? t(`${prefix}${code}` as MessageKey) : code;
  }, [t]);

  const fetchRequest = useCallback(async (signal?: AbortSignal) => {
    const n = ++seq.current;
    try {
      const data = await getCompareRequest(rootOpId, { signal });
      if (n === seq.current) setLoad({ status: 'ready', data });
    } catch (error) {
      if (n === seq.current && !signal?.aborted) setLoad({ status: 'error', error });
    }
  }, [rootOpId]);

  useEffect(() => {
    const controller = new AbortController();
    setLoad({ status: 'loading' });
    void fetchRequest(controller.signal);
    return () => controller.abort();
  }, [fetchRequest]);

  // After a state change that removes the control the person pressed (a reload, a refusal), focus goes to the subject's
  // heading: never to <body>.
  useEffect(() => {
    const id = focusNext.current;
    if (!id || load.status !== 'ready') return;
    focusNext.current = null;
    root.current?.querySelector<HTMLElement>(`[data-cmp-heading="${id}"]`)?.focus(FOCUS_WITH_RING);
  }, [load]);

  const setData = (fn: (req: CompareRequest) => CompareRequest) =>
    setLoad((cur) => (cur.status === 'ready' ? { status: 'ready', data: fn(cur.data) } : cur));
  const note = (subjectId: string, value: Note | null) => setNotes((cur) => {
    const next = { ...cur };
    if (value) next[subjectId] = value;
    else delete next[subjectId];
    return next;
  });

  /** A refusal that changes what the subject shows; false when the error is an ordinary one. */
  const refused = (subject: CompareSubject, e: unknown): boolean => {
    const kind = refusalOf(e);
    if (kind === 'changed') { note(subject.id, { kind: 'changed' }); return true; }
    if (kind === 'not_ready' || kind === 'expired') {
      note(subject.id, null);
      focusNext.current = subject.id;
      setData((req) => withState(req, subject.id, kind === 'not_ready' ? 'in_progress' : 'expired'));
      return true;
    }
    return false;
  };

  const setDraft = (subjectId: string, label: string, patch: Partial<Pick<MarkDraft, 'value' | 'comment'>>) => {
    const key = draftKey(subjectId, label);
    setDrafts((cur) => ({ ...cur, [key]: editDraft(cur[key] ?? emptyDraft(newId), patch, newId) }));
  };

  const saveMark = async (subject: CompareSubject, result: CompareResult) => {
    const key = draftKey(subject.id, result.label);
    const draft = drafts[key];
    const body = draft && markBody(draft, result);
    if (!body || busy) return;
    setBusy(`mark:${key}`);
    note(subject.id, null);
    try {
      const out = await postCompareMark(subject.id, result.label, body);
      setData((req) => withSubject(req, out.subject));
      setDrafts((cur) => {
        const next = { ...cur };
        delete next[key];
        return next;
      });
      note(subject.id, { kind: 'saved', label: result.label });
    } catch (e) {
      if (!refused(subject, e)) note(subject.id, { kind: 'error', error: e });
    } finally {
      setBusy(null);
    }
  };

  const skip = async (subject: CompareSubject) => {
    if (busy) return;
    setBusy(`skip:${subject.id}`);
    note(subject.id, null);
    try {
      const out = await postCompareSkip(subject.id, { client_request_id: newId() });
      setData((req) => withSubject(req, out.subject));
      note(subject.id, out.skipped.length ? { kind: 'skipped', labels: out.skipped } : null);
    } catch (e) {
      if (!refused(subject, e)) note(subject.id, { kind: 'error', error: e });
    } finally {
      setBusy(null);
    }
  };

  const reload = async (subjectId: string) => {
    setReloading(subjectId);
    // set before the fetch: its answer re-renders (and runs the focus effect) before this function resumes
    focusNext.current = subjectId;
    await fetchRequest();
    setReloading(null);
    note(subjectId, null);
  };

  const download = async (subject: CompareSubject, label: string, file: string, ext: string) => {
    const key = `file:${subject.id}:${label}:${file}`;
    if (busy) return;
    setBusy(key);
    note(subject.id, null);
    try {
      saveBlob(await getCompareFile(subject.id, label, file), downloadName(label, ext));
    } catch (e) {
      if (!refused(subject, e)) note(subject.id, { kind: 'error', error: e });
    } finally {
      setBusy(null);
    }
  };

  let body;
  if (load.status === 'loading') {
    body = <div className="stack-sm" role="status" aria-label={t('common.loading')}><Skeleton h={18} w="40%" /><Skeleton h={160} /></div>;
  } else if (load.status === 'error') {
    const kind = refusalOf(load.error);
    // body null: the "disabled" kind's default line ("An admin can turn it on in Settings") is wrong here (E6 step 12)
    body = kind === 'expired' ? <EmptyState kind="disabled" title={t('eval.cmp.expired')} body={null} compact />
      : kind === 'gone' ? <EmptyState kind="no-permission" title={t('eval.cmp.gone')} compact />
      : <ErrorState error={load.error} onRetry={() => { setLoad({ status: 'loading' }); void fetchRequest(); }} />;
  } else if (load.data.subjects.length === 0) {
    body = <EmptyState kind="empty" title={t('eval.cmp.empty')} compact />;
  } else {
    body = load.data.subjects.map((subject) => (
      <SubjectSection
        key={subject.id}
        subject={subject}
        drafts={drafts}
        busy={busy}
        note={notes[subject.id] ?? null}
        reloading={reloading === subject.id}
        coded={coded}
        until={fmt.date(subject.expires_at)}
        onDraft={(label, patch) => setDraft(subject.id, label, patch)}
        onSave={(result) => void saveMark(subject, result)}
        onSkip={() => void skip(subject)}
        onReload={() => void reload(subject.id)}
        onDownload={(label, file, ext) => void download(subject, label, file, ext)}
      />
    ));
  }

  const sending = busy !== null && !busy.startsWith('file:');
  return (
    <Dialog title={t('eval.cmp.title')} subtitle={t('eval.cmp.intro')} size="lg" onClose={onClose} busy={sending}>
      <div className="cmp" ref={root} data-autofocus tabIndex={-1} data-cmp-root={rootOpId}>
        {body}
      </div>
    </Dialog>
  );
}

function SubjectSection({ subject, drafts, busy, note, reloading, coded, until, onDraft, onSave, onSkip, onReload, onDownload }: {
  subject: CompareSubject;
  drafts: Record<string, MarkDraft>;
  busy: string | null;
  note: Note | null;
  reloading: boolean;
  coded: Coded;
  until: string;
  onDraft: (label: string, patch: Partial<Pick<MarkDraft, 'value' | 'comment'>>) => void;
  onSave: (result: CompareResult) => void;
  onSkip: () => void;
  onReload: () => void;
  onDownload: (label: string, file: string, ext: string) => void;
}) {
  const { t } = useI18n();
  const headingId = useId();
  const ready = subject.state === 'ready';
  const left = unmarkedCount(subject);
  return (
    <section className="cmp-subject" aria-labelledby={headingId} data-cmp-subject={subject.id} data-cmp-state={subject.state}>
      <div className="cmp-subject-h">
        <h3 id={headingId} tabIndex={-1} data-cmp-heading={subject.id}>{coded('eval.cmp.kind.', subject.task_kind)}</h3>
        {ready && <span className="faint small">{t('eval.cmp.until', { date: until })}</span>}
      </div>
      {subject.state === 'in_progress' && <p className="callout" role="status">{t('eval.cmp.inProgress')}</p>}
      {subject.state === 'expired' && <p className="callout warn" role="status">{t('eval.cmp.expired')}</p>}
      {!ready && subject.state !== 'in_progress' && subject.state !== 'expired' && <p className="callout">{subject.state}</p>}
      {note?.kind === 'changed' && (
        <div className="callout warn cmp-changed" role="alert">
          <RefreshCw aria-hidden />
          <span className="grow">{t('eval.cmp.changed')}</span>
          <Button size="sm" loading={reloading} onClick={onReload}>{t('eval.cmp.reload')}</Button>
        </div>
      )}
      {note?.kind === 'error' && <ErrorNotice error={note.error} overrides={ERRORS} />}
      {ready && (
        <>
          <div className="cmp-results">
            {subject.results.map((result) => (
              <ResultCard
                key={result.label}
                subject={subject}
                result={result}
                draft={drafts[draftKey(subject.id, result.label)]}
                busy={busy}
                coded={coded}
                onDraft={(patch) => onDraft(result.label, patch)}
                onSave={() => onSave(result)}
                onDownload={(file, ext) => onDownload(result.label, file, ext)}
              />
            ))}
          </div>
          <div className="cmp-subject-actions">
            <Button
              size="sm"
              variant="ghost"
              loading={busy === `skip:${subject.id}`}
              disabled={left === 0 || (busy !== null && busy !== `skip:${subject.id}`)}
              focusableWhenDisabled
              title={t('eval.cmp.skipHint')}
              onClick={onSkip}
            >
              {t('eval.cmp.skip')}
            </Button>
            {left === 0 && <span className="faint small">{t('eval.cmp.allMarked')}</span>}
          </div>
          {subject.reviews !== null && (
            <div className="cmp-reviews">
              <h4>{t('eval.cmp.reviews')}</h4>
              {subject.reviews.length === 0 ? <p className="faint small">{t('eval.cmp.reviewsNone')}</p> : (
                <ul>
                  {subject.reviews.map((r, i) => (
                    <li key={`${r.label}:${i}`} data-cmp-review={r.label}>
                      <strong>{t('eval.cmp.reviewOf', { label: r.label })}</strong>
                      <p>{r.text}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </>
      )}
      <p className="cmp-status" role="status">
        {note?.kind === 'saved' ? t('eval.cmp.saved', { label: note.label })
          : note?.kind === 'skipped' ? t('eval.cmp.skipped', { labels: note.labels.join(', ') }) : ''}
      </p>
    </section>
  );
}

function ResultCard({ subject, result, draft, busy, coded, onDraft, onSave, onDownload }: {
  subject: CompareSubject;
  result: CompareResult;
  draft: MarkDraft | undefined;
  busy: string | null;
  coded: Coded;
  onDraft: (patch: Partial<Pick<MarkDraft, 'value' | 'comment'>>) => void;
  onSave: () => void;
  onDownload: (file: string, ext: string) => void;
}) {
  const { t } = useI18n();
  const headingId = useId();
  const commentId = useId();
  const key = draftKey(subject.id, result.label);
  const saving = busy === `mark:${key}`;
  const chosen = shownChoice(draft, result.mark);
  const comment = draft?.comment ?? '';
  const view = subject.task_kind === 'main_agent' ? null : previewFile(result.files);
  const markText = (mark: CompareMark | null) => (mark ? coded('eval.cmp.mark.', mark) : t('eval.cmp.notMarked'));
  return (
    <article className="cmp-result" aria-labelledby={headingId} data-cmp-label={result.label}>
      <header className="cmp-result-h">
        <h4 id={headingId}>{t('eval.cmp.result', { label: result.label })}</h4>
        <StatusChip status={RESULT_TONE[result.status] ?? 'info'} label={coded('eval.cmp.status.', result.status)} />
      </header>
      {subject.task_kind === 'main_agent'
        ? <p className="faint small">{t('eval.cmp.replyNote')}</p>
        : view ? <ResultView subjectId={subject.id} label={result.label} file={view} />
        : <div className="cmp-view cmp-view-empty"><Box aria-hidden /> <span className="faint small">{t('eval.cmp.noView')}</span></div>}
      <CheckLines check={result.check} coded={coded} />
      {downloadsOf(result.files).length > 0 && (
        <div className="cmp-downloads">
          {downloadsOf(result.files).map((d) => (
            <Button
              key={d.file}
              size="sm"
              variant="ghost"
              icon={<Download />}
              loading={busy === `file:${subject.id}:${result.label}:${d.file}`}
              aria-label={t('eval.cmp.downloadAria', { label: result.label, format: d.format })}
              onClick={() => onDownload(d.file, d.ext)}
            >
              {t('eval.cmp.download', { format: d.format })}
            </Button>
          ))}
        </div>
      )}
      <p className="cmp-mark-now small">{t('eval.cmp.yourMark', { mark: markText(result.mark) })}</p>
      <fieldset className="cmp-mark" disabled={saving}>
        <legend>{t('eval.cmp.markLegend', { label: result.label })}</legend>
        {COMPARE_MARKS.map((value: CompareMarkChoice) => (
          <label key={value} className="cmp-choice">
            <input
              type="radio"
              name={`cmp-${key}`}
              value={value}
              checked={chosen === value}
              onChange={() => onDraft({ value })}
            />
            {coded('eval.cmp.mark.', value)}
          </label>
        ))}
      </fieldset>
      <div className="cmp-comment">
        <label htmlFor={commentId}>{t('eval.cmp.comment')}</label>
        <textarea
          id={commentId}
          rows={2}
          maxLength={COMPARE_COMMENT_MAX}
          value={comment}
          readOnly={saving}
          onChange={(e) => onDraft({ comment: e.target.value })}
        />
        <span className="faint small cmp-comment-meta">
          <span>{t('eval.cmp.commentNote')}</span>
          <span>{t('eval.cmp.commentCount', { n: comment.length, max: COMPARE_COMMENT_MAX })}</span>
        </span>
      </div>
      <Button
        size="sm"
        variant="primary"
        loading={saving}
        disabled={!canSave(draft, result.mark) || (busy !== null && !saving)}
        focusableWhenDisabled
        onClick={onSave}
        data-cmp-save={result.label}
      >
        {result.mark && result.mark !== 'skipped' ? t('eval.cmp.change') : t('eval.cmp.save')}
      </Button>
    </article>
  );
}

function CheckLines({ check, coded }: { check: CompareCheck | null; coded: Coded }) {
  const { t, fmt } = useI18n();
  if (!check) return <p className="faint small cmp-check">{t('eval.cmp.check.none')}</p>;
  const lines: string[] = [];
  if (check.items_total !== null && check.items_failed !== null) {
    lines.push(t('eval.cmp.check.items', { failed: fmt.number(check.items_failed), total: fmt.number(check.items_total) }));
  }
  if (check.items_not_evaluated) lines.push(t('eval.cmp.check.notEvaluated', { n: fmt.number(check.items_not_evaluated) }));
  if (check.unrequested) lines.push(t('eval.cmp.check.unrequested', { n: fmt.number(check.unrequested) }));
  if (check.scope) lines.push(coded('eval.cmp.scope.', check.scope) + (check.scope_reasons.length ? ` (${check.scope_reasons.join(', ')})` : ''));
  if (check.features) lines.push(t('eval.cmp.check.features', { status: check.features }));
  return (
    <div className="cmp-check">
      <StatusChip status={CHECK_TONE[check.status ?? ''] ?? 'pending'} label={t('eval.cmp.check.label', { status: coded('eval.cmp.check.', check.status) })} />
      {lines.length > 0 && <ul className="small">{lines.map((line) => <li key={line}>{line}</li>)}</ul>}
    </div>
  );
}

/** The result's 3D view: a still picture drawn once from its mesh (or GLB) in the default display colours, the same for
 * every result (the saved colours of the person's revision would name it); "Rotate" swaps it for a live view. */
function ResultView({ subjectId, label, file }: { subjectId: string; label: string; file: 'mesh.json' | 'model.glb' }) {
  const { t } = useI18n();
  const { resolved } = useTheme();
  const host = useRef<HTMLDivElement>(null);
  const data = useRef<{ key: string; value: MeshDoc | ArrayBuffer } | null>(null);
  const [live, setLive] = useState(false);
  const [state, setState] = useState<{ status: 'loading' | 'failed' | 'live' } | { status: 'still'; url: string }>({ status: 'loading' });
  useEffect(() => {
    const controller = new AbortController();
    let viewer: MeshViewer | null = null;
    const draw = async () => {
      try {
        const key = `${subjectId}:${label}:${file}`;
        if (data.current?.key !== key) {
          const blob = await getCompareFile(subjectId, label, file, { signal: controller.signal });
          const value = file === 'mesh.json' ? JSON.parse(await blob.text()) as MeshDoc : await blob.arrayBuffer();
          data.current = { key, value };
        }
        const { MeshViewer: Viewer } = await import('../../../three/viewer');
        if (controller.signal.aborted || !host.current) return;
        viewer = new Viewer(host.current, { theme: resolved });
        viewer.setGridVisible(false);
        viewer.setAppearance(null);
        if (file === 'mesh.json') viewer.setMesh(data.current.value as MeshDoc, { fit: true });
        else await viewer.setGlb(data.current.value as ArrayBuffer, { fit: true });
        if (controller.signal.aborted) return;
        if (live) setState({ status: 'live' });
        else {
          setState({ status: 'still', url: viewer.snapshot() });
          viewer.dispose();
          viewer = null;
        }
      } catch {
        if (!controller.signal.aborted) setState({ status: 'failed' });
      }
    };
    void draw();
    return () => { controller.abort(); viewer?.dispose(); viewer = null; };
  }, [subjectId, label, file, resolved, live]);
  return (
    <div className={`cmp-view${live ? ' cmp-view-live' : ''}`} data-cmp-view={state.status}>
      <div className="cmp-view-host" ref={host} aria-label={live ? t('eval.cmp.view', { label }) : undefined} aria-hidden={!live || undefined} />
      {state.status === 'still' && <img src={state.url} alt={t('eval.cmp.view', { label })} />}
      {state.status === 'loading' && <span className="faint small">{t('common.loading')}</span>}
      {state.status === 'failed' && <span className="faint small">{t('eval.cmp.noView')}</span>}
      {state.status !== 'failed' && (
        <Button
          size="sm"
          variant="ghost"
          className="cmp-rotate"
          icon={<RotateCw />}
          aria-pressed={live}
          aria-label={t('eval.cmp.rotateAria', { label })}
          onClick={() => setLive((v) => !v)}
        >
          {t('eval.cmp.rotate')}
        </Button>
      )}
    </div>
  );
}
