// Local, removable context is normalized only when the person sends or enhances a request (one shared normalization, C40).
import { Archive,Hand,RotateCcw,Save,Send,Sparkles,Target,X } from 'lucide-react';
import { useEffect,useId,useMemo,useRef,useState,type ReactNode } from 'react';
import { addAiReference,chooseAiEnhancement,createAiConversation,enhanceAiPrompt,getAiConversation,type AiConversationDetail,type AiRef,type AiRefInput,type AiSendBody } from '../../api/assistant';
import { inputLimit,useLimits } from '../../api/limits';
import type { UUID } from '../../api/types';
import { useI18n } from '../../i18n/I18nProvider';
import { useAssistant,useAssistantSession } from './AssistantProvider';
import { attachIssue,AttachmentNotice,useAttachmentResolve } from './AttachmentNotice';
import { AsError } from './common';
import { ComposerAttachmentPicker,ComposerAttachmentPolicy,ComposerAttachments } from './ComposerAttachments';
import { afterSent,editText,prepareSend,type ComposerDraft,type EnhancedRef } from './drafts';
import { EnhanceReview,useEnhancer } from './EnhanceReview';
import { conversationEntries,currentJourney } from './journey';
import { focusJourney } from './JourneyNavigator';
import { applySendResult,becomesMaterial,newRequestId,operationEvents,requestRecorded,sendBlock,type ComposerOperation } from './model';
import { inputOnly,pendingFromRef,queuePending,refIdentity,sendFingerprint,visibleReferences,type PendingReference } from './pageContext';
import { useWorkPanel } from './panel/WorkPanelContext';
import { preflightBody } from './preflight';
import { PreflightNotice,usePreflight } from './PreflightNotice';
import { clipboardFiles,useComposerUploads } from './useComposerUploads';

export interface ComposerPrefill { text?: string; operation?: ComposerOperation; nonce: number }
let handledFocusNonce = 0;

/** C40 (BHD1-020): the one normalization a send and an enhancement both use — each pending reference added to the
 * conversation (idempotent: an added one keeps its key), returned with its exact key — so both name one snapshot. */
async function normalizeReferences(conversationId: UUID, entries: PendingReference[]) {
  const normalized: PendingReference[] = [];
  let composer: AiConversationDetail['composer'] | null = null;
  for (const entry of entries) {
    const { project_id: _project, ...input } = inputOnly(entry.input);
    const result = await addAiReference(conversationId, { ref: input, as_target: !!entry.target });
    composer = result.composer;
    normalized.push({ ...entry, key: result.added.key });
  }
  return { entries: normalized, composer };
}

/** What the composer shows as its references (identity and label): what an enhancement was made with, kept to compare. */
const shownRefs = (entries: PendingReference[]): EnhancedRef[] => entries.map((r) => ({ identity: refIdentity(r.input), label: r.label }));

/** The explicit keys of normalized references (a request never leaves them to the server's composer). */
function referenceKeys(entries: PendingReference[]): { target_key: string | null; reference_keys: string[] } {
  return { target_key: entries.find((r) => r.target)?.key ?? null,
    reference_keys: entries.filter((r) => !r.target).map((r) => r.key!).filter(Boolean) };
}

/** The references the composer would send now that its enhancement was not made with, and the reverse (AC35-P5). */
function referenceDrift(made: EnhancedRef[] | undefined, now: EnhancedRef[]): { added: string[]; removed: string[] } | null {
  if (!made) return null;
  const added = now.filter((r) => !made.some((m) => m.identity === r.identity)).map((r) => r.label);
  const removed = made.filter((m) => !now.some((r) => r.identity === m.identity)).map((m) => m.label);
  return added.length || removed.length ? { added, removed } : null;
}

function previewRef(entry: PendingReference): AiRef {
  return { ...entry.input, key: entry.key ?? refIdentity(entry.input), title: entry.label, summary: '', part_id: null, task_id: null, version_label: null,
    selection: entry.input.selection ?? null, field: entry.input.field ? { ...entry.input.field, value: null } : null,
    excerpt: entry.input.excerpt ?? null, output: entry.input.output ?? null, source_path: '', snapshot_at: '',
    node: entry.input.node ? { ...entry.input.node, type: '', label: null } : null } as AiRef;
}

export function Composer({ detail, projectId, prefill, compact, onSent, placeholder, variant = 'default', leading, barStart, sendLabel, hint }: {
  detail: AiConversationDetail | null; projectId: UUID | null; prefill?: ComposerPrefill | null; compact?: boolean;
  onSent?: (conversationId: UUID) => void; placeholder?: string; variant?: 'default' | 'line'; leading?: ReactNode;
  barStart?: (operation: ComposerOperation) => ReactNode; sendLabel?: string; hint?: string;
}) {
  const { t, lang } = useI18n();
  const enhancer = useEnhancer();
  const assistant = useAssistant();
  const session = useAssistantSession();
  const { store, drafts } = session;
  const panel = useWorkPanel();
  const conversation = detail?.conversation ?? null;
  const archived = !!conversation?.archived;
  const key = drafts.key(conversation?.id ?? null, conversation ? null : projectId);
  const [draft, setDraft] = useState<ComposerDraft>(() => drafts.read(key));
  const [sending, setSending] = useState(false);
  const [enhancing, setEnhancing] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [dragging, setDragging] = useState(false);
  const sendLock = useRef(false);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const keyRef = useRef(key);
  keyRef.current = key;
  const textId = useId();
  const hintId = useId();
  const decisionHintId = useId();
  const current = useMemo(() => detail ? currentJourney(conversationEntries(detail)) : null, [detail?.messages, detail?.operations]);
  const waiting = current?.status === 'waiting' ? current : null;
  const line = variant === 'line';
  const pid = conversation?.project.id ?? projectId;
  const ctx = assistant.pending;
  const fallback = !ctx.scope && !ctx.references.length ? (detail?.composer.references ?? []).map((r) => pendingFromRef(r, r.key === detail?.composer.target_key)) : [];
  const pending = visibleReferences([...ctx.references, ...fallback].filter((r) => r.input.project_id === pid), ctx.suppressed);
  const contextRef = useRef({ scope: ctx.scope, references: pending, suppressed: ctx.suppressed });
  contextRef.current = { scope: ctx.scope, references: pending, suppressed: ctx.suppressed };
  const refs = pending.map(previewRef);
  const target = refs.find((_, i) => pending[i].target) ?? null;
  const save = (d: ComposerDraft, dest = keyRef.current) => {
    const context = contextRef.current;
    const saved = { ...d, operation: 'auto' as const, modelConfigId: null, pending: context.references, suppressed: context.suppressed, contextScope: context.scope };
    drafts.write(dest, saved);
    if (dest === keyRef.current) setDraft(saved);
  };
  const uploads = useComposerUploads({ scopeKey: `${key}:${pid ?? ''}:${archived}`, projectId: pid,
    pending, enabled: !sending && !archived, onReady: (entry) => {
      const context = queuePending(contextRef.current, entry);
      contextRef.current = context;
      assistant.queuePending(entry);
      save(drafts.read(key));
    } });
  useEffect(() => {
    const d = drafts.read(key);
    setDraft(d);
    setError(null);
    if (d.pending || d.suppressed) assistant.restorePending({ scope: d.contextScope ?? null, references: d.pending ?? [], suppressed: d.suppressed ?? [] });
    // A conversation owns its draft; page changes are handled by the provider's semantic scope.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, drafts]);
  useEffect(() => {
    if (!sending && requestRecorded(draft.requestId, detail)) save(afterSent(draft));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.operations, detail?.messages, draft.requestId, sending]);
  useEffect(() => {
    if (prefill?.text !== undefined) {
      const d = editText(drafts.read(keyRef.current), prefill.text);
      save({ ...d, enhancement: null });
    }
    if (prefill) textRef.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefill?.nonce]);
  useEffect(() => {
    if (session.prefillText) { save(editText(drafts.read(keyRef.current), session.prefillText.text)); session.consumeText(); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session.prefillText?.nonce]);
  useEffect(() => {
    if (session.focusNonce > handledFocusNonce) { handledFocusNonce = session.focusNonce; textRef.current?.focus(); }
  }, [session.focusNonce]);

  const queueFile = async (id: UUID) => {
    const input = { kind: 'file_version' as const, object_id: id, project_id: pid! };
    assistant.queuePending({ input, label: t('as.refKind.file_version') });
    return refIdentity(input);
  };
  const attach = useAttachmentResolve({ conversationId: conversation?.id ?? null, text: draft.text, refs, enabled: !archived, addRef: queueFile, operation: 'auto', target });
  const limits = useLimits();
  const chatLimit = inputLimit(limits, 'chat');
  const materialLimit = inputLimit(limits, 'material');
  const material = becomesMaterial(draft.text, chatLimit);
  const attachmentOnly = !draft.text.trim() && pending.some((ref) => ref.input.kind === 'file_version');
  const requestText = attachmentOnly ? t('as.upload.defaultRequest') : draft.text;
  const block = sendBlock({ archived, text: requestText, sending, targetStatus: target && detail?.composer.ref_status[target.key], hasProject: !!pid, maxChars: materialLimit });
  const panelDraft = panel.draft?.dirty ? panel.draft : null;
  const saveFirst = !!panelDraft && pending.some((r) => r.input.kind === 'workflow' && r.input.object_id === panelDraft.workflowId);
  const bodyFor = (d: ComposerDraft, entries: PendingReference[], revise?: boolean): AiSendBody => ({
    client_request_id: d.requestId!, text: d.text.trim(), operation: 'auto', ...referenceKeys(entries), auto_references: false,
    ...(becomesMaterial(d.text, chatLimit) ? { as_material: true } : {}), ...(revise !== undefined ? { revise } : {}),
  });
  // Prompt enhancer (11-05): only on a send (a preflight takes neither field); dropped while the feature is off.
  const enhanceFields = (d: ComposerDraft): Partial<AiSendBody> => enhancer ? {
    ...(d.enhancement ? { enhancement_id: d.enhancement.result.id } : {}),
  } : {};
  const reviewing = enhancer && draft.enhancement?.reviewing ? draft.enhancement : null;
  const allNormalized = pending.every((r) => r.key && detail?.composer.references.some((v) => v.key === r.key));
  const pf = usePreflight({ conversationId: conversation?.id ?? null,
    body: requestText.trim() && allNormalized ? preflightBody(bodyFor({ ...draft, text: requestText, requestId: draft.requestId ?? 'preflight' }, pending)) : null,
    enabled: !!conversation && !block && !uploads.blocked && !sending && !saveFirst && allNormalized });

  const remove = (identity: string) => {
    assistant.removePending(identity);
    const next = { ...draft, pending: pending.filter((r) => refIdentity(r.input) !== identity), suppressed: [...new Set([...ctx.suppressed, identity])], contextScope: ctx.scope };
    contextRef.current = { scope: ctx.scope, references: next.pending, suppressed: next.suppressed };
    drafts.write(key, next);
    setDraft(next);
  };
  const send = async (revise?: boolean) => {
    if (sendLock.current || block || uploads.isBlocked() || (pf.block && revise === undefined) || !pid) return;
    sendLock.current = true;
    setSending(true);
    setError(null);
    let active = detail;
    let dest = key;
    // Sending while reviewing sends the enhanced prompt (the person's send action; PE-A05).
    let d = reviewing ? { ...draft, text: reviewing.result.prompt, enhancement: { ...reviewing, reviewing: false } } : { ...draft, text: requestText };
    try {
      let entries = pending;
      if (saveFirst && panelDraft) {
        const saved = await panelDraft.save();
        entries = entries.map((r) => {
          if (r.input.kind !== 'workflow' || r.input.object_id !== panelDraft.workflowId) return r;
          if (r.input.node && !saved.graph.nodes.some((node) => node.id === r.input.node!.node_id)) throw new Error(t('fc.composer.unsaved'));
          return { ...r, key: undefined, input: { ...r.input, version: saved.version } };
        });
        assistant.restorePending({ ...ctx, references: entries });
      }
      const fingerprint = sendFingerprint(pid, d.text, entries, revise);
      d = prepareSend({ ...d, pending: entries, suppressed: ctx.suppressed, contextScope: ctx.scope }, newRequestId, fingerprint);
      drafts.write(dest, d);
      setDraft(d);
      if (!active) {
        // A start composer's request goes to the conversation its enhancement made (kept after "Use original" too).
        const own = d.enhancement?.result.conversation_id ?? d.conversationId;
        active = own ? await getAiConversation(own) : await createAiConversation({ project_id: pid });
        dest = drafts.key(active.conversation.id);
        drafts.write(dest, d);
        drafts.remove(key);
      }
      let body = d.attemptedBody;
      if (!body) {
        const normalized = await normalizeReferences(active.conversation.id, entries);
        if (normalized.composer) active = { ...active, composer: normalized.composer };
        body = { ...bodyFor(d, normalized.entries, revise), ...enhanceFields(d) };
        d = { ...d, attemptedBody: body, pending: normalized.entries };
        drafts.write(dest, d); // Write the exact attempted body before network I/O.
        if (dest === keyRef.current) setDraft(d);
      }
      const result = await store.send(active.conversation.id, body);
      drafts.write(dest, afterSent(d));
      if (dest === keyRef.current) setDraft(afterSent(d));
      if (!conversation) {
        const sent = applySendResult(active, result);
        session.adoptConversation(sent);
        // The first send is an explicit action, so a synchronous saved result
        // refreshes its source page even before this conversation is mounted.
        operationEvents(active.operations, sent.operations).forEach((event) => assistant.emitOperationEvent({ ...event, projectId: pid }));
      }
      else session.bumpList();
      attach.clear();
      session.clearError();
      onSent?.(active.conversation.id);
    } catch (e) {
      if (active && !conversation) { session.adoptConversation(active); session.reportError(e); }
      else setError(e);
    } finally { sendLock.current = false; setSending(false); }
  };
  // Prompt enhancer (11-05-prompt-enhancer): writes only an enhancement record; the review replaces the text area of
  // this composer. C40 (BHD1-020): it enhances exactly what a send would carry — the attachments are ready (else the
  // button is off and says why), added to the conversation by the send's own normalization and named by key. A start
  // composer makes its conversation once and keeps it in the draft: its enhancements and its send go there.
  const enhance = async () => {
    const text = draft.text.trim();
    if (!enhancer || !text || enhancing || sending || archived || !pid || uploads.isBlocked()) return;
    setEnhancing(true);
    setError(null);
    try {
      const id = detail?.conversation.id ?? draft.enhancement?.result.conversation_id ?? draft.conversationId
        ?? (await createAiConversation({ project_id: pid })).conversation.id;
      if (!detail) save({ ...drafts.read(key), conversationId: id }, key); // a retry or "Use original" reuses it
      const { entries } = await normalizeReferences(id, pending);
      const result = await enhanceAiPrompt(id, { text, locale: lang, ...referenceKeys(entries) });
      save({ ...drafts.read(key), enhancement: { result, reviewing: true, refs: shownRefs(pending) } }, key);
    } catch (e) { setError(e); } finally { setEnhancing(false); }
  };
  const drift = enhancer && draft.enhancement ? referenceDrift(draft.enhancement.refs, shownRefs(pending)) : null;
  const choose = async (choiceId: string, value: string) => {
    if (!reviewing || enhancing) return;
    setEnhancing(true);
    setError(null);
    try { save({ ...draft, enhancement: { ...reviewing, result: await chooseAiEnhancement(reviewing.result.id, { choice_id: choiceId, value }), reviewing: true } }); }
    catch (e) { setError(e); } finally { setEnhancing(false); }
  };
  const leaveReview = (next: ComposerDraft) => { save(next); requestAnimationFrame(() => textRef.current?.focus()); };
  const restore = async () => {
    setError(null);
    try { await store.patch({ archived: false, expected_version: conversation!.version }); session.bumpList(); }
    catch (e) { setError(e); }
  };
  if (archived) return <div className="as-composer as-archived-bar" role="status"><Archive /><span className="grow">{t('as.archived.banner')}</span><button type="button" className="btn sm" onClick={() => void restore()}><RotateCcw />{t('as.session.restore')}</button><AsError error={error} /></div>;

  return <div className={`as-composer ${line ? 'as-line' : ''} ${compact ? 'compact' : ''} ${sending ? 'is-sending' : ''} ${dragging ? 'is-file-dragging' : ''} ${uploads.jobs.length || pending.some((entry) => entry.input.kind === 'file_version') ? 'has-attachments' : ''}`} aria-busy={sending || enhancing || undefined}
    onPaste={(event) => {
      const files = clipboardFiles(event.clipboardData);
      if (!files.length) return;
      event.preventDefault();
      uploads.add(files);
    }} onDragEnter={(event) => {
      if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); setDragging(true); }
    }} onDragOver={(event) => {
      if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; }
    }} onDragLeave={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
    }} onDrop={(event) => {
      const files = Array.from(event.dataTransfer.files);
      if (!files.length) return;
      event.preventDefault(); setDragging(false); uploads.add(files);
    }}>
    {waiting && <div className="as-journey-composer-note" id={decisionHintId}>
      <Hand aria-hidden /><span>{t('as.journey.composerDecision')}</span>
      <button type="button" className="linkish small" onClick={() => focusJourney(textRef.current?.closest('.as-panel') ?? document, waiting)}>{t('as.journey.jump.waiting')}</button>
    </div>}
    <ComposerAttachments pending={pending} uploads={uploads} disabled={sending} onRemove={remove} />
    {!!pending.some((entry) => entry.input.kind !== 'file_version') && <div className="as-pending" aria-label={t('core.context.label')}>{pending.filter((entry) => entry.input.kind !== 'file_version').map((entry) => {
      const identity = refIdentity(entry.input);
      return <span key={identity} className={`as-pending-chip ${entry.target ? 'is-target' : ''}`} title={entry.label}>
        {entry.target && <Target size={13} aria-label={t('core.context.target')} />}<span>{entry.label}</span>
        <button type="button" className="as-icon-btn" onClick={() => remove(identity)} disabled={sending} aria-label={t('core.context.remove', { name: entry.label })}><X /></button>
      </span>;
    })}</div>}
    {assistant.pageContext?.unavailable && <p className="as-ctx-warn" role="status">{assistant.pageContext.unavailable}</p>}
    {attachmentOnly && <p className="as-upload-default"><span>{t('as.upload.defaultLabel')}</span><span>{requestText}</span></p>}
    <div className="as-input">
      {reviewing ? <EnhanceReview enhancement={reviewing.result} busy={enhancing || sending} onChoose={(id, value) => void choose(id, value)}
        onUse={() => leaveReview(editText({ ...draft, enhancement: { ...reviewing, reviewing: false } }, reviewing.result.prompt))}
        onOriginal={() => leaveReview({ ...draft, enhancement: null })} /> : <>
      <label htmlFor={textId} className="sr-only">{t('as.input.label')}</label>
      <div className={line ? 'as-line-in' : undefined}>{leading}<textarea id={textId} ref={textRef} className="input as-textarea" rows={compact || line ? 2 : 3} maxLength={materialLimit} value={draft.text} placeholder={placeholder ?? t('as.ph.auto')} aria-describedby={waiting ? `${decisionHintId} ${hintId}` : hintId} readOnly={sending}
        onChange={(e) => save(e.target.value.trim() ? editText(draft, e.target.value) : { ...editText(draft, e.target.value), enhancement: null })} onKeyDown={(e) => {
          if (enhancer && e.shiftKey && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'e') { e.preventDefault(); void enhance(); return; }
          if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229
            || (e.altKey && !e.metaKey && !e.ctrlKey)) return;
          e.preventDefault();
          if (!e.repeat) void send();
        }} /></div></>}
      <div className="as-input-bar"><ComposerAttachmentPicker uploads={uploads} disabled={sending || !pid} />{barStart?.('auto')}<span className="grow" /><span className="as-input-hint" id={hintId}>{uploads.blocked ? t('as.upload.wait') : block && block !== 'empty' ? t(`as.block.${block}`) : material ? t('as.material.willSave', { n: draft.text.trim().length, max: chatLimit ?? 0 }) : hint ?? t('as.input.hint')}</span>
        {enhancer && !reviewing && <button type="button" className="btn ghost" onClick={() => void enhance()} disabled={!draft.text.trim() || enhancing || sending || !pid || uploads.blocked}
          title={uploads.blocked ? t('enhance.blocked') : t('enhance.button.title')} aria-keyshortcuts="Control+Shift+E Meta+Shift+E"><Sparkles />{enhancing ? t('enhance.busy') : t('enhance.button')}</button>}
        <button type="button" className="btn primary" onClick={() => void send()} disabled={!!block || uploads.blocked || pf.block || enhancing}>{saveFirst ? <Save /> : <Send />}{sending ? t('as.sending') : saveFirst ? t('fc.composer.saveAndSend') : sendLabel ?? t('as.send')}</button>
      </div>
      <ComposerAttachmentPolicy uploads={uploads} />
    </div>
    {enhancer && draft.enhancement && !reviewing && <p className="as-ctx-note"><Sparkles className="inline-ico" />{t('enhance.attached')}</p>}
    {drift && <p className="as-ctx-warn" role="status" aria-label={t('enhance.refsChanged.label')} data-testid="enhance-refs-changed">
      {t('enhance.refsChanged', { added: drift.added.join(', ') || '—', removed: drift.removed.join(', ') || '—' })}</p>}
    {saveFirst && <p className="as-ctx-warn"><Save className="inline-ico" />{t('fc.composer.unsaved')}</p>}
    <AttachmentNotice state={attach.state} issue={attachIssue(error)} projectId={pid} busy={sending} onUse={(id) => void queueFile(id)} onRemove={(keys) => pending.filter((r) => keys.includes(r.key ?? refIdentity(r.input))).forEach((r) => remove(refIdentity(r.input)))} onRevise={(revise) => void send(revise)} />
    <PreflightNotice preflight={pf.preflight} projectId={pid} busy={sending} attachShown={!!attach.state || !!attachIssue(error)} onAdd={(ref) => { if (pid) assistant.queuePending({ input: { ...(ref as AiRefInput), project_id: pid }, label: t('core.context.label') }); }} />
    {!drafts.persistent && <p className="as-ctx-note">{t('as.draft.noStorage')}</p>}
    <AsError error={error} />
  </div>;
}
