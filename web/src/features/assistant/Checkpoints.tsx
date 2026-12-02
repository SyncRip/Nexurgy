// Conversation checkpoints (task 11-05-conversation-checkpoints, parent design §7): rewind to before a message
// (models and conversation, or conversation only), edit a message and rerun it on a new branch, the branch switcher
// with folded branches, and the per-object conflict choice. `CheckpointProvider` (mounted by MessageList) owns the
// dialogs and the one request in flight; message, notice and result-card controls only ask it to open one. Everything
// is hidden while the server's `conversation_checkpoints` switch is off; existing undo / retry / continue / fork stay.

import { GitBranch, History, Pencil, Undo2, Wand2 } from 'lucide-react';
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  activateAiBranch, conversationBranches, getAiBranch, previewAiMove, rerunAiMessage, rewindAiConversation,
  type AiBranch, type AiConversationDetail, type AiMessage, type AiMoveBody, type AiMovePreview, type AiOperation, type AiRefKind,
  type AiResultItem, type AiRewindChoice, type AiRewindMode, type AiRewindObject, type CadResult,
} from '../../api/assistant';
import { useCapabilities, type CapabilityState } from '../../api/capabilities';
import { isApiError } from '../../api/client';
import { Dialog } from '../../components/ui/Dialog';
import { useToast } from '../../components/ui/Toast';
import { useI18n } from '../../i18n/I18nProvider';
import { useAssistant, useAssistantSession } from './AssistantProvider';
import { AsError, tk } from './common';
import type { ComposerPrefill } from './Composer';
import { newRequestId } from './model';
import { pendingFromRef } from './pageContext';
import './checkpoints.css';

type Prefill = (p: Omit<ComposerPrefill, 'nonce'>) => void;
export type Move =
  | { kind: 'rewind'; seq: number }
  | { kind: 'rerun'; seq: number; text: string }
  | { kind: 'activate'; branch: AiBranch };

// ─── pure helpers (unit-tested) ─────────────────────────────────────────────

/** The deployment switch, read from the raw capability map (servers without it: off). */
export function checkpointsEnabled(state: Pick<CapabilityState, 'status' | 'data'>): boolean {
  const map = state.data?.features as Record<string, unknown> | undefined;
  return state.status === 'ready' && map?.conversation_checkpoints === true;
}

/** The objects of a 409 `rewind_conflict` (nothing was changed), or null for any other outcome. */
export function rewindConflicts(error: unknown): AiRewindObject[] | null {
  if (!isApiError(error) || error.code !== 'rewind_conflict') return null;
  const list = error.details.conflicts;
  return Array.isArray(list) ? (list as AiRewindObject[]) : [];
}

/** A 409 `rewind_busy`: the work the move stopped has not ended yet (nothing was changed). */
export function isRewindBusy(error: unknown): boolean {
  return isApiError(error) && error.code === 'rewind_busy';
}

/** `send`, sent again while it is refused with `rewind_busy` (`tries` sends at most, `waitMs` apart; `onBusy` before
 * each wait; no resend once `stopped()`); any other outcome is returned or thrown as it is. */
export async function retryWhileBusy<T>(send: () => Promise<T>, { onBusy, stopped, tries = 20, waitMs = 1500 }: {
  onBusy: () => void; stopped: () => boolean; tries?: number; waitMs?: number;
}): Promise<T> {
  for (let n = 1; ; n++) {
    try {
      return await send();
    } catch (e) {
      if (!isRewindBusy(e) || n >= tries) throw e;
      onBusy();
      await new Promise((resolve) => setTimeout(resolve, waitMs));
      if (stopped()) throw e;
    }
  }
}

/** The same move again with the person's choices, pinned to the heads they were shown (a head that moved meanwhile is
 * listed again instead of being overwritten). */
export function resolvedBody(body: AiMoveBody, conflicts: AiRewindObject[], choices: Record<string, AiRewindChoice>): AiMoveBody {
  return {
    ...body,
    choices: { ...body.choices, ...Object.fromEntries(conflicts.map((c) => [c.key, choices[c.key] ?? 'keep'])) },
    expected_heads: { ...body.expected_heads, ...Object.fromEntries(conflicts.map((c) => [c.key, c.current_version_id])) },
  };
}

/** RC09-A01: the move as it was previewed — sent with the preview's plan (the server refuses, nothing written, once the
 * plan changed) and with the person's choice for each conflict listed, pinned to the head shown. */
export function previewedBody(body: AiMoveBody, preview: AiMovePreview | null, conflicts: AiRewindObject[] | null,
  choices: Record<string, AiRewindChoice>): AiMoveBody {
  const out = conflicts?.length ? resolvedBody(body, conflicts, choices) : body;
  return preview ? { ...out, expected_plan: preview.plan_sha256 } : out;
}

/** A 409 `rewind_plan_changed`: what the move would change is no longer what was previewed (nothing was changed). */
export function isPlanChanged(error: unknown): boolean {
  return isApiError(error) && error.code === 'rewind_plan_changed';
}

/** How many objects a move restored, archived, or kept / skipped. */
export function moveCounts(objects: readonly AiRewindObject[]): { restored: number; archived: number; kept: number } {
  const n = (statuses: string[]) => objects.filter((o) => statuses.includes(o.status)).length;
  return { restored: n(['restored']), archived: n(['archived']), kept: n(['kept', 'skipped']) };
}

/** The person's request that started this operation (null when it is not shown in the active branch). */
export function requestOf(detail: Pick<AiConversationDetail, 'messages'>, op: Pick<AiOperation, 'message_id'>): AiMessage | null {
  return detail.messages.find((m) => m.id === op.message_id && m.role === 'user') ?? null;
}

/** The exact reference "Change this" makes the next request's target. */
export function changeTarget(result: Pick<CadResult, 'object_type' | 'version_id'>): AiRefKind | null {
  return ({ part_model: 'part_revision', assembly: 'assembly_revision', drawing_document: 'drawing_document_version' } as const)[
    result.object_type as 'part_model' | 'assembly' | 'drawing_document'] ?? null;
}

export function isCheckpointNotice(m: Pick<AiMessage, 'kind' | 'payload'>): boolean {
  return m.kind === 'notice' && (m.payload?.code === 'rewind' || m.payload?.code === 'branch_activated');
}

// ─── provider ───────────────────────────────────────────────────────────────

interface CheckpointApi {
  detail: AiConversationDetail;
  open(move: Move): void;
  prefill: Prefill;
}

const Ctx = createContext<CheckpointApi | null>(null);

/** Null outside a conversation's message list or while the switch is off: callers render nothing. */
export function useCheckpoints(): CheckpointApi | null {
  return useContext(Ctx);
}

type Attempt = { move: Move; body: AiMoveBody; requestId: string; conflicts?: AiRewindObject[] };

export function CheckpointProvider({ detail, onPrefill, children }: { detail: AiConversationDetail; onPrefill: Prefill; children?: ReactNode }) {
  const caps = useCapabilities();
  const enabled = checkpointsEnabled(caps) && !detail.conversation.archived;
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const api: CheckpointApi = {
    detail,
    prefill: onPrefill,
    // One key per intent: a resend after a conflict or a lost response is the same rewind on the server.
    open: (move) => setAttempt({ move, body: { mode: 'models_and_conversation', idempotency_key: newRequestId() }, requestId: newRequestId() }),
  };
  return (
    <Ctx.Provider value={enabled ? api : null}>
      {children}
      {enabled && attempt && <MoveDialog key={attempt.body.idempotency_key} attempt={attempt} detail={detail} onPrefill={onPrefill}
        onAttempt={setAttempt} onClose={() => setAttempt(null)} />}
    </Ctx.Provider>
  );
}

function MoveDialog({ attempt, detail, onPrefill, onAttempt, onClose }: {
  attempt: Attempt; detail: AiConversationDetail; onPrefill: Prefill; onAttempt: (a: Attempt) => void; onClose: () => void;
}) {
  const { t } = useI18n();
  const toast = useToast();
  const { store } = useAssistantSession();
  const { move, conflicts } = attempt;
  const [text, setText] = useState(move.kind === 'rerun' ? move.text : '');
  const [mode, setMode] = useState<AiRewindMode>(attempt.body.mode ?? 'models_and_conversation');
  const [choices, setChoices] = useState<Record<string, AiRewindChoice>>({});
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [preview, setPreview] = useState<AiMovePreview | null>(null);
  const [previewError, setPreviewError] = useState<unknown>(null);
  const [previewRound, setPreviewRound] = useState(0);
  const [planChanged, setPlanChanged] = useState(false);
  const inFlight = useRef(false);
  const closed = useRef(false);
  useEffect(() => {
    closed.current = false;
    return () => { closed.current = true; };
  }, []);
  const id = detail.conversation.id;
  const seq = move.kind === 'activate' ? undefined : move.seq;
  const branchKey = move.kind === 'activate' ? move.branch.key : undefined;
  // RC09-A01: what this move would change and keep, shown in this dialog before it runs (again after the plan changed)
  useEffect(() => {
    const ctrl = new AbortController();
    setPreview(null);
    setPreviewError(null);
    previewAiMove(id, { to_seq: seq, branch: branchKey, mode }, { signal: ctrl.signal }).then(setPreview)
      .catch((e) => { if (!ctrl.signal.aborted) setPreviewError(e); });
    return () => ctrl.abort();
  }, [id, seq, branchKey, mode, previewRound]);
  const listed = conflicts ?? (preview?.conflict.length ? preview.conflict : null);

  const submit = async () => {
    if (inFlight.current || (move.kind === 'rerun' && !text.trim())) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    const body = previewedBody({ ...attempt.body, mode }, preview, listed, choices);
    try {
      // The server stops running work first; until it has ended the move is refused (rewind_busy) and sent again.
      const res = await retryWhileBusy(() => move.kind === 'rewind' ? rewindAiConversation(id, { ...body, to_seq: move.seq })
        : move.kind === 'rerun' ? rerunAiMessage(id, move.seq, { ...body, text: text.trim(), client_request_id: attempt.requestId })
        : activateAiBranch(id, move.branch.key, body), { onBusy: () => setWaiting(true), stopped: () => closed.current });
      store.prime(res.detail);
      if (move.kind === 'rewind' && res.result.prefill) onPrefill({ text: res.result.prefill.text });
      toast(t(move.kind === 'rerun' ? 'ck.done.rerun' : `ck.done.${res.result.action}`), { tone: 'info' });
      onClose();
    } catch (e) {
      // With a loaded preview its conflicts are asked for above and a moved head is a changed plan; a 409
      // rewind_conflict comes only when the preview failed to load (no expected_plan sent): the dialog asks for them then.
      const found = rewindConflicts(e);
      if (found || isPlanChanged(e)) setPreviewRound((n) => n + 1);  // show what the move would do now
      if (found) onAttempt({ ...attempt, body, conflicts: found, ...(move.kind === 'rerun' ? { move: { ...move, text } } : {}) });
      else if (isPlanChanged(e)) setPlanChanged(true);
      else setError(e);
    } finally {
      inFlight.current = false;
      setBusy(false);
      setWaiting(false);
    }
  };

  const title = conflicts ? t('ck.conflict.title') : move.kind === 'activate' ? t('ck.dialog.activateTitle', { name: branchName(t, move.branch) })
    : t(`ck.dialog.${move.kind}Title`, { seq: move.seq });
  const submitLabel = conflicts ? t('ck.conflict.submit') : t(`ck.submit.${move.kind}`);
  return (
    <Dialog title={title} onClose={onClose} busy={busy} onSubmit={() => void submit()} size={move.kind === 'activate' ? 'lg' : 'md'}
      footer={<>
        <button type="button" className="btn" onClick={onClose} disabled={busy}>{t('common.cancel')}</button>
        <button type="submit" className="btn primary" disabled={busy || (move.kind === 'rerun' && !text.trim()) || (!preview && !previewError)}>
          {busy ? t('common.working') : submitLabel}
        </button>
      </>}>
      <div className="stack ck-dialog">
        {!conflicts && <>
          <p className="faint small">{t(`ck.dialog.${move.kind}Body`)}</p>
          {move.kind === 'rerun' && <div className="field">
            <label htmlFor="ck-text">{t('ck.text')}</label>
            <textarea id="ck-text" className="input" rows={5} value={text} onChange={(e) => setText(e.target.value)} autoFocus />
          </div>}
          {move.kind === 'activate' && <BranchMessages conversationId={id} branch={move.branch} />}
          <fieldset className="as-fieldset">
            <legend>{t('ck.mode.label')}</legend>
            {(['models_and_conversation', 'conversation_only'] as const).map((value) => (
              <label key={value} className="check as-wrap">
                <input type="radio" name="ck-mode" checked={mode === value} onChange={() => setMode(value)} />
                <span>{t(`ck.mode.${value}`)}</span>
              </label>
            ))}
          </fieldset>
        </>}
        {listed && <ConflictChoices conflicts={listed} choices={choices} onChange={setChoices} />}
        <MovePreview preview={preview} error={previewError} changed={planChanged} />
        {waiting && <p className="faint small" role="status">{t('ck.busy')}</p>}
        <AsError error={error} />
      </div>
    </Dialog>
  );
}

/** RC09-A01: the objects the move changes and keeps (with the reason) and its side effects, before it runs. */
export function MovePreview({ preview, error, changed }: { preview: AiMovePreview | null; error: unknown; changed: boolean }) {
  const { t } = useI18n();
  if (error) return <AsError error={error} />;
  if (!preview) return <p className="faint small" role="status">{t('ck.preview.loading')}</p>;
  const item = (o: AiRewindObject) => <li key={o.key}><b>{o.title || o.object_id}</b> <span className="faint">· {tk(t, `ck.type.${o.object_type}`, o.object_type)}
    {' · '}{o.reason ? tk(t, `ck.reason.${o.reason}`, o.reason) : tk(t, `ck.preview.status.${o.status}`, o.status)}</span></li>;
  return <div className="ck-preview" role="note" aria-label={t('ck.preview.title')}>
    <p className="small"><strong>{t('ck.preview.title')}</strong></p>
    {preview.snapshot && <p className="faint small">{t('ck.preview.snapshot', {
      time: new Date(preview.snapshot.as_of).toLocaleTimeString(), seq: preview.snapshot.through_seq })}</p>}
    {changed &&<p className="warn-text small" role="status">{t('ck.preview.changed')}</p>}
    {preview.mode === 'conversation_only' ? <p className="faint small">{t('ck.preview.modelsUnchanged')}</p> : <>
      <p className="faint small">{t('ck.preview.change', { n: preview.change.length })}</p>
      {preview.change.length > 0 && <ul className="ck-conflicts">{preview.change.map(item)}</ul>}
      <p className="faint small">{t('ck.preview.keep', { n: preview.keep.length })}</p>
      {preview.keep.length > 0 && <ul className="ck-conflicts">{preview.keep.map(item)}</ul>}
    </>}
    <p className="faint small">{preview.side_effects.map((e) => tk(t, `ck.effect.${e}`, e)).join(' · ')}</p>
  </div>;
}

function ConflictChoices({ conflicts, choices, onChange }: {
  conflicts: AiRewindObject[]; choices: Record<string, AiRewindChoice>; onChange: (c: Record<string, AiRewindChoice>) => void;
}) {
  const { t } = useI18n();
  return <>
    <p className="small">{t('ck.conflict.body')}</p>
    <ul className="ck-conflicts">
      {conflicts.map((c) => (
        <li key={c.key}>
          <div><b>{c.title || c.object_id}</b> <span className="faint">· {tk(t, `ck.type.${c.object_type}`, c.object_type)}</span></div>
          <div className="faint small mono">{t('ck.conflict.versions', { current: short(c.current_version_id), target: short(c.target_version_id) })}</div>
          {c.reason === 'head_moved' && <div className="warn-text small">{t('ck.reason.head_moved')}</div>}
          <div className="ck-choices" role="radiogroup" aria-label={c.title || c.key}>
            {(['keep', 'restore', 'skip'] as const).map((choice) => (
              <label key={choice} className="check">
                <input type="radio" name={`ck-${c.key}`} checked={(choices[c.key] ?? 'keep') === choice}
                  onChange={() => onChange({ ...choices, [c.key]: choice })} />
                <span>{t(`ck.choice.${choice}`)}</span>
              </label>
            ))}
          </div>
        </li>
      ))}
    </ul>
  </>;
}

function BranchMessages({ conversationId, branch }: { conversationId: string; branch: AiBranch }) {
  const { t } = useI18n();
  const [messages, setMessages] = useState<AiMessage[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    const ctrl = new AbortController();
    getAiBranch(conversationId, branch.key, { signal: ctrl.signal }).then((r) => setMessages(r.messages)).catch((e) => {
      if (!ctrl.signal.aborted) setError(e);
    });
    return () => ctrl.abort();
  }, [conversationId, branch.key]);
  if (error) return <AsError error={error} />;
  if (!messages) return <p className="faint small">{t('common.loading')}</p>;
  // Only what was said on this branch after it parted (the shared start is in the current view already).
  const own = messages.filter((m) => m.seq >= (branch.fork_seq ?? 0) && (m.role === 'user' || m.kind === 'answer'));
  return <ol className="ck-branch-messages" aria-label={t('ck.branch.messagesLabel')}>
    {own.map((m) => <li key={m.id} className={m.role}><span className="faint small">#{m.seq} · {m.role === 'user' ? t('as.msg.you') : 'AI'}</span>
      <p>{m.text}</p></li>)}
  </ol>;
}

function short(id: string | null): string {
  return id ? (/^\d+$/.test(id) ? `v${id}` : id.slice(0, 8)) : '—';
}

function branchName(t: ReturnType<typeof useI18n>['t'], branch: AiBranch): string {
  if (branch.first_request) return `#${branch.first_request.seq} ${branch.first_request.text.slice(0, 40)}`;
  return branch.key === 'main' ? t('ck.branch.main') : branch.key;
}

// ─── controls ───────────────────────────────────────────────────────────────

/** Rewind / edit-and-rerun icons on a person's message (meta row). */
export function UserMessageActions({ m }: { m: AiMessage }) {
  const ck = useCheckpoints();
  const { t } = useI18n();
  if (!ck || m.role !== 'user') return null;
  return <>
    <button type="button" className="as-icon-btn" onClick={() => ck.open({ kind: 'rewind', seq: m.seq })} aria-label={t('ck.rewind')} title={t('ck.rewind')}>
      <Undo2 />
    </button>
    <button type="button" className="as-icon-btn" onClick={() => ck.open({ kind: 'rerun', seq: m.seq, text: m.text })} aria-label={t('ck.rerun')} title={t('ck.rerun')}>
      <Pencil />
    </button>
  </>;
}

/** The branches of the conversation, each readable and returnable (shown once a rewind made a second branch). */
export function BranchSwitcher({ detail }: { detail: AiConversationDetail }) {
  const ck = useCheckpoints();
  const { t } = useI18n();
  const branches = conversationBranches(detail);
  if (!ck || branches.length < 2) return null;
  const active = branches.find((b) => b.active);
  return (
    <details className="ck-branches">
      <summary><GitBranch aria-hidden /> {t('ck.branch.label', { n: branches.length })}
        {active && <span className="faint"> · {branchName(t, active)}</span>}</summary>
      <ul>
        {branches.map((b) => (
          <li key={b.key} className={b.active ? 'active' : undefined}>
            <span className="ck-branch-name ellip" title={b.first_request?.text}>{branchName(t, b)}</span>
            <span className="faint small">{t('ck.branch.messages', { n: b.messages })}</span>
            {b.active ? <span className="chip sm">{t('ck.branch.active')}</span>
              : <button type="button" className="btn sm ghost" onClick={() => ck.open({ kind: 'activate', branch: b })}>{t('ck.branch.open')}</button>}
          </li>
        ))}
      </ul>
    </details>
  );
}

/** The notice a rewind / branch return wrote, with what it did to the models. */
export function CheckpointNotice({ m }: { m: AiMessage }) {
  const { t, fmt } = useI18n();
  const out = (m.payload?.checkpoint ?? {}) as { action?: string; to_seq?: number; objects?: AiRewindObject[]; mode?: AiRewindMode };
  const counts = moveCounts(out.objects ?? []);
  const changed = counts.restored + counts.archived + counts.kept > 0;
  return (
    <p className="as-notice ck-notice">
      <History aria-hidden /> <span>{out.action === 'branch_activated' ? t('ck.notice.branch_activated') : t('ck.notice.rewind', { seq: out.to_seq ?? '?' })}
        {' · '}{out.mode === 'conversation_only' ? t('ck.mode.conversation_only') : changed ? t('ck.summary', counts) : t('ck.summaryNone')}</span>
      <span className="faint"> · {fmt.time(m.created_at)}</span>
    </p>
  );
}

/** Result-card actions: change this exact version, rewind to before its request, edit that request and rerun. */
export function ResultCheckpointActions({ op, result, item }: { op: AiOperation; result?: CadResult; item?: AiResultItem | null }) {
  const ck = useCheckpoints();
  const assistant = useAssistant();
  const { t } = useI18n();
  if (!ck) return null;
  const request = requestOf(ck.detail, op);
  const kind = result ? changeTarget(result) : null;
  const change = () => {
    if (item) assistant.queuePending(pendingFromRef(item.ref, true));
    else if (result && kind) assistant.queuePending({ input: { kind, object_id: result.version_id, project_id: ck.detail.conversation.project.id },
      label: result.version_label, target: true });
    ck.prefill({});  // focus the composer: the next request changes this exact version
  };
  return (
    <div className="as-result-actions ck-result-actions" aria-label={t('ck.resultActions')}>
      {(item || kind) && <button type="button" className="btn sm ghost" onClick={change}><Wand2 />{t('ck.changeThis')}</button>}
      {request && <button type="button" className="btn sm ghost" onClick={() => ck.open({ kind: 'rewind', seq: request.seq })}><Undo2 />{t('ck.rewind')}</button>}
      {request && <button type="button" className="btn sm ghost" onClick={() => ck.open({ kind: 'rerun', seq: request.seq, text: request.text })}><Pencil />{t('ck.rerunRequest')}</button>}
    </div>
  );
}
