// One shared dock/full assistant; browsing keeps references local until a send.

import { createContext,useCallback,useContext,useEffect,useMemo,useRef,useState,type ReactNode } from 'react';
import { useLocation,useNavigate } from 'react-router-dom';
import {
createAiConversation,
getAiCapabilities,
type AiAutonomy,
type AiCapabilities,
type AiConversationDetail,
type AiRef,
type AiRefInput,
type AiRequestedOperation,
} from '../../api/assistant';
import { isApiError } from '../../api/client';
import type { UUID } from '../../api/types';
import { paths,PROJECT_PARAM } from '../../app/nav';
import { useAuth } from '../../auth/AuthProvider';
import { useOptionalCurrentProject } from '../../components/shell/CurrentProject';
import { useShell } from '../../components/shell/ShellContext';
import { useResource } from '../../hooks/useResource';
import { isProjectId } from '../project/currentProject';
import { draftKey,keptRequestIds,readDraft,removeDraft,safeStorage,writeDraft,type ComposerDraft,type DraftStorage,type KeptRequestIds } from './drafts';
import { createDesignChoiceDrafts, type DesignChoiceDrafts } from './designChoices';
import { newRequestId,type ComposerOperation,type OperationEvent as ModelOperationEvent } from './model';
import { declareContext,EMPTY_CONTEXT,inputOnly,lockPageTarget,queuePending,registerPage,removePending,restoreContext,type PageContext,type PendingContext,type PendingReference } from './pageContext';
import { useConversationStore,type ConversationStore } from './useConversationStore';
import { WorkflowGovernanceProvider } from './WorkflowGovernance';
export type { PageContext } from './pageContext';

export type AssistantLayout = 'dock' | 'full';

export type OperationEvent = ModelOperationEvent;

export interface OpenOptions {
  conversationId?: UUID;
  projectId?: UUID;
  /** With projectId: restore the task's most recent conversation, or start one bound to the task. */
  taskId?: UUID | null;
  newConversation?: boolean;
  focus?: boolean;
  /** Open the full workspace instead of the dock. */
  full?: boolean;
}

export interface AddContextOptions {
  asTarget?: boolean;
  text?: string;
  /** Open the assistant after adding (default true). */
  open?: boolean;
  /** Bind a newly created conversation to this task. */
  taskId?: UUID | null;
  /** Preselect this operation in the composer for the next send (e.g. 'drawing_intake' from "Analyse drawing"). */
  operation?: AiRequestedOperation;
}

export interface AssistantApi {
  isOpen: boolean;
  layout: AssistantLayout;
  conversationId: UUID | null;
  /** Project of the active conversation (null before one exists). */
  conversationProjectId: UUID | null;
  open(opts?: OpenOptions): void;
  close(): void;
  toggle(): void;
  /** Add a reference to the active conversation's composer (switching to / creating a conversation of the ref's project). */
  addContext(ref: AiRefInput & { project_id: UUID }, opts?: AddContextOptions): Promise<AiRef | null>;
  pageContext: PageContext | null;
  setPageContext(ctx: PageContext | null, owner?: symbol): void;
  pending: PendingContext;
  removePending(identity: string): void;
  queuePending(entry: PendingReference): void;
  restorePending(context: PendingContext): void;
  onOperationEvent(cb: (e: OperationEvent) => void): () => void;
  /** Whether an embedded host (the part model page) is mounted. */

  // ── for the assistant's own panels (features/assistant/*) ──
  /** Bumped whenever the composer changed outside the panel (addContext). */
  composerRevision: number;
  /** Last notice from addContext (target preselected / kept, conversation switched) or from following a project. */
  notice: AssistantNotice | null;
  clearNotice(): void;
  selectConversation(id: UUID | null, projectId?: UUID | null): void;
  emitOperationEvent(e: OperationEvent): void;
  /** Error from addContext / open, shown by the panel. */
  lastError: unknown;
}

export type AssistantNotice =
  | { kind: 'target_preselected' | 'target_kept' | 'target_set' | 'already_added'; ref: AiRef }
  | { kind: 'conversation_switched'; projectId: UUID; title?: string }
  /** An explicitly opened conversation of another listed project made that project current. */
  | { kind: 'project_followed'; projectId: UUID; code: string; name: string };

/** What the panels need besides the public API. */
export interface AssistantSession {
  userId: string;
  conversationId: UUID | null;
  store: ConversationStore;
  /**
   * The project the assistant shows: the loaded conversation's, else the selected conversation's, else the start
   * page's. Every conversation list is limited to it.
   */
  projectId: UUID | null;
  /** Code and name of `projectId` when known (loaded conversation, else the current project list). */
  project: { id: UUID; code: string; name: string } | null;
  /** Project of the start page (no conversation yet): explicit choice, else the page's, else the last used. */
  startProjectId: UUID | null;
  setStartProjectId(id: UUID | null): void;
  /** Task a new conversation is bound to (open() from a task page). */
  startTaskId: UUID | null;
  /** AI-native: the main agent's autonomy chosen on the start page for the conversation the first send creates (null =
   * the server's default, `capabilities.autonomy_default`: the person's last one). */
  startAutonomy: AiAutonomy | null;
  setStartAutonomy(a: AiAutonomy | null): void;
  /** Capabilities of the shown project (conversation or start page). */
  capabilities: AiCapabilities | undefined;
  capabilitiesError: unknown;
  createConversation(projectId: UUID, taskId?: UUID | null, title?: string): Promise<AiConversationDetail>;
  /** Show a conversation returned by create / fork. */
  adoptConversation(detail: AiConversationDetail): void;
  /** Bumped after changes that affect the conversation list (create, rename, archive, send). */
  listRevision: number;
  bumpList(): void;
  drafts: {
    key(conversationId: UUID | null, projectId?: UUID | null): string;
    read(key: string): ComposerDraft;
    write(key: string, d: ComposerDraft): void;
    remove(key: string): void;
    /** False when localStorage is unavailable: drafts last only until a reload. */
    persistent: boolean;
  };
  /** client_request_id of choice re-sends and retries, kept until the server confirmed them (survives remounts / reloads). */
  requestIds: KeptRequestIds;
  designDrafts: DesignChoiceDrafts;
  /** Operation a page asked to preselect (addContext({ operation })), applied once by the composer of that conversation. */
  presetOperation: { conversationId: UUID; operation: ComposerOperation; nonce: number } | null;
  consumePreset(nonce: number): void;
  prefillText: { text: string; nonce: number } | null;
  consumeText(): void;
  /** Bumped when a caller asked to focus the composer (open({ focus: true }), shortcut). */
  focusNonce: number;
  requestFocus(): void;
  /** Before a link leaves the full workspace (view a result): keep the conversation beside the page. */
  keepDockOnLeave(): void;
  /** Full workspace → back to the last page with the dock open. */
  collapse(): void;
  /** The page the full workspace was opened from (its "Back" link; the workbench by default). */
  backTo: string;
  /** Dock / embedded → full workspace. */
  expand(): void;
  clearError(): void;
  /** Show an error in the panel (e.g. a start-page send that failed after its conversation was created). */
  reportError(e: unknown): void;
}

const AssistantContext = createContext<AssistantApi | null>(null);
const SessionContext = createContext<AssistantSession | null>(null);

const MOBILE_MAX = 767;

/** Last view of each project: its conversation, or null for its start page. */
type ProjectMemory = Record<UUID, UUID | null>;

/** Projects remembered per user; the least recently written entries are dropped first. */
const MEMORY_MAX = 50;

interface PersistedView {
  open: boolean;
  conversationId: UUID | null;
  projectId: UUID | null;
}

interface Persisted extends PersistedView {
  byProject: ProjectMemory;
}

function storageKey(userId: string): string {
  return `partroute.assistant.v1.${userId}`;
}

function capMemory(memory: ProjectMemory): ProjectMemory {
  const entries = Object.entries(memory);
  return entries.length > MEMORY_MAX ? Object.fromEntries(entries.slice(-MEMORY_MAX)) : memory;
}

/** Only a plain object of string → string | null is memory; anything else (older values, damage) reads as none. */
function parseMemory(v: unknown): ProjectMemory {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return {};
  const entries = Object.entries(v as Record<string, unknown>);
  if (!entries.every(([, id]) => id === null || typeof id === 'string')) return {};
  return capMemory(Object.fromEntries(entries) as ProjectMemory);
}

/** The entry moves to the end, so the cap drops the projects not visited for longest. */
function withEntry(memory: ProjectMemory, projectId: UUID, id: UUID | null): ProjectMemory {
  const next = { ...memory };
  delete next[projectId];
  next[projectId] = id;
  return capMemory(next);
}

function remembered(memory: ProjectMemory, projectId: UUID): UUID | null {
  return Object.prototype.hasOwnProperty.call(memory, projectId) ? memory[projectId] : null;
}

function readPersisted(userId: string): Persisted {
  try {
    const raw = localStorage.getItem(storageKey(userId));
    if (!raw) return { open: false, conversationId: null, projectId: null, byProject: {} };
    const v = JSON.parse(raw) as Partial<Record<keyof Persisted, unknown>>;
    return {
      open: v.open === true,
      conversationId: typeof v.conversationId === 'string' ? v.conversationId : null,
      projectId: typeof v.projectId === 'string' ? v.projectId : null,
      byProject: parseMemory(v.byProject),
    };
  } catch {
    return { open: false, conversationId: null, projectId: null, byProject: {} };
  }
}

/**
 * Read-modify-write: the view replaces the stored one and `entry` replaces one project's memory; every other
 * project's entry stays as stored, so two tabs only race on the same project. Returns the merged memory, or null
 * when storage is unavailable.
 */
function writePersisted(userId: string, view: PersistedView, entry?: { projectId: UUID; conversationId: UUID | null }): ProjectMemory | null {
  try {
    const stored = readPersisted(userId).byProject;
    const byProject = entry ? withEntry(stored, entry.projectId, entry.conversationId) : stored;
    localStorage.setItem(storageKey(userId), JSON.stringify({ ...view, byProject }));
    return byProject;
  } catch {
    /* storage unavailable: the dock simply starts closed next time */
    return null;
  }
}

export function isMobileViewport(): boolean {
  return typeof window !== 'undefined' && window.matchMedia?.(`(max-width: ${MOBILE_MAX}px)`).matches === true;
}

export function isAssistantPath(pathname: string): boolean {
  return pathname === '/assistant' || pathname.startsWith('/assistant/');
}

export function AssistantProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const userId = user?.id ?? 'anonymous';
  const navigate = useNavigate();
  const location = useLocation();
  const { project: shellProject } = useShell();
  // R1.2: without a page project the assistant starts on the current project.
  const currentProject = useOptionalCurrentProject();
  const currentProjectId = currentProject?.projectId ?? null;
  const currentProjects = currentProject?.projects;
  // The current-project value changes on every navigation (and mocks may hand out a new setter per render):
  // effects call its latest setter through a ref instead of depending on it.
  const setCurrentProjectRef = useRef(currentProject?.setProjectId);
  setCurrentProjectRef.current = currentProject?.setProjectId;
  const initial = useMemo(() => readPersisted(userId), [userId]);
  const [isOpen, setIsOpen] = useState(initial.open);
  const [conversationId, setConversationId] = useState<UUID | null>(initial.conversationId);
  /** Project of the active (or, on the start page, the last) conversation. */
  const [lastProjectId, setLastProjectId] = useState<UUID | null>(initial.projectId);
  const conversationProjectId = conversationId ? lastProjectId : null;
  const [pageContext, setPageContextState] = useState<PageContext | null>(null);
  const [pending, setPending] = useState<PendingContext>(EMPTY_CONTEXT);
  const pageOwner = useRef<symbol | undefined>(undefined);
  const handover = useRef(false);
  const pageContextRef = useRef<PageContext | null>(null);
  const removePendingRef = useCallback((identity: string) => setPending((current) => removePending(current, identity)), []);
  const queuePendingRef = useCallback((entry: PendingReference) => setPending((current) => queuePending(current, entry)), []);
  const restorePending = useCallback((context: PendingContext) => setPending((current) => restoreContext(current, context, pageContextRef.current)), []);
  const [composerRevision, setComposerRevision] = useState(0);
  const [notice, setNotice] = useState<AssistantNotice | null>(null);
  const [lastError, setLastError] = useState<unknown>(null);
  const [startProjectChoice, setStartProjectChoice] = useState<UUID | null>(null);
  const [startTaskId, setStartTaskId] = useState<UUID | null>(null);
  const [startAutonomy, setStartAutonomy] = useState<AiAutonomy | null>(null);
  const [listRevision, setListRevision] = useState(0);
  const presetOperation = null;
  const [prefillText, setPrefillText] = useState<AssistantSession['prefillText']>(null);
  const consumeText = useCallback(() => setPrefillText(null), []);
  const listeners = useRef(new Set<(e: OperationEvent) => void>());

  const onAssistantRoute = isAssistantPath(location.pathname);
  const pathRef = useRef(location.pathname);
  pathRef.current = location.pathname;
  const [focusNonce, setFocusNonce] = useState(0);
  const lastPage = useRef<string>(paths.workbench());
  useEffect(() => {
    if (!onAssistantRoute) lastPage.current = `${location.pathname}${location.search}`;
  }, [onAssistantRoute, location.pathname, location.search]);

  // Per-project memory: read from storage once per user, refreshed with other tabs' entries on every write.
  const memoryRef = useRef({ userId, map: initial.byProject });
  if (memoryRef.current.userId !== userId) memoryRef.current = { userId, map: initial.byProject };
  const viewRef = useRef<PersistedView>({ open: isOpen, conversationId, projectId: lastProjectId });
  viewRef.current = { open: isOpen, conversationId, projectId: lastProjectId };

  useEffect(() => {
    const merged = writePersisted(userId, { open: isOpen, conversationId, projectId: lastProjectId });
    if (merged) memoryRef.current = { userId, map: merged };
  }, [userId, isOpen, conversationId, lastProjectId]);

  const remember = useCallback(
    (projectId: UUID, id: UUID | null) => {
      const merged = writePersisted(userId, viewRef.current, { projectId, conversationId: id });
      memoryRef.current = { userId, map: merged ?? withEntry(memoryRef.current.map, projectId, id) };
    },
    [userId],
  );

  const emitOperationEvent = useCallback((e: OperationEvent) => {
    listeners.current.forEach((cb) => {
      try {
        cb(e);
      } catch (err) {
        console.error('assistant operation listener failed', err);
      }
    });
  }, []);

  const store = useConversationStore(
    conversationId,
    useCallback(
      (events: OperationEvent[]) => {
        events.forEach(emitOperationEvent);
        if (events.some((e) => e.type !== 'status' || e.operation.status === 'cancelled')) setListRevision((n) => n + 1);
      },
      [emitOperationEvent],
    ),
  );
  const detail = store.detail?.conversation.id === conversationId ? store.detail : null;
  const detailRef = useRef(detail);
  detailRef.current = detail;
  const conversationIdRef = useRef(conversationId);
  conversationIdRef.current = conversationId;
  const conversationProjectIdRef = useRef(conversationProjectId);
  conversationProjectIdRef.current = conversationProjectId;
  /** The current project as the project-switch effect below last handled it (undefined before its first run). */
  const handledCurrent = useRef<UUID | null | undefined>(undefined);
  // The project the assistant holds: the loaded or selected conversation's, else the start page's own pin or page
  // project, else the current project as last handled, else the shell project, else the last one it showed. Once the
  // switch effect has handled the current project it equals the shown project (a page's shell project is then the
  // current one). The render where the current project changes still holds the old project, even when a page made
  // its shell project current in the same commit, so the switch effect leaves it and the start-page memory is not
  // written for the new project before the switch.
  const handledFallback = currentProjectId !== null ? handledCurrent.current ?? null : null;
  const heldProjectId = detail?.conversation.project.id ?? (conversationId ? conversationProjectId : startProjectChoice ?? pageContext?.projectId ?? handledFallback ?? shellProject?.id ?? lastProjectId);
  const heldRef = useRef(heldProjectId);
  heldRef.current = heldProjectId;
  /** An explicit selection (list, URL, open, create / fork) waiting for its detail to decide whether to follow it. */
  const explicit = useRef<UUID | null>(null);

  // The loaded conversation tells which project it belongs to, and is that project's last conversation.
  const loadedProject = detail?.conversation.project.id ?? null;
  const loadedId = detail?.conversation.id ?? null;
  useEffect(() => {
    if (!loadedProject || !loadedId) return;
    setLastProjectId(loadedProject);
    remember(loadedProject, loadedId);
  }, [loadedProject, loadedId, remember]);

  // The start page of the current project is that project's last view ("New conversation", a conversation gone).
  useEffect(() => {
    if (conversationId === null && currentProjectId !== null && heldProjectId === currentProjectId) remember(currentProjectId, null);
  }, [conversationId, currentProjectId, heldProjectId, remember]);

  const selectConversation = useCallback((id: UUID | null, projectId?: UUID | null, origin: 'explicit' | 'restore' = 'explicit') => {
    // Picking the conversation already loaded leaves no detail to wait for, so nothing is left to follow later.
    const loaded = !!id && detailRef.current?.conversation.id === id;
    explicit.current = id && origin === 'explicit' && !loaded ? id : null;
    if (id !== conversationIdRef.current) setPending(declareContext(EMPTY_CONTEXT, pageContextRef.current));
    setConversationId(id);
    if (projectId !== undefined && projectId !== null) setLastProjectId(projectId);
    // A caller that names the project (a row of a project's list, open() with its project) knows it already: that
    // conversation is the project's last one now, even when the project changes before its detail arrives. Without a
    // project (a URL) only the loaded detail tells, so nothing is remembered yet.
    if (id && projectId && origin === 'explicit') remember(projectId, id);
    if (id !== null) {
      setStartTaskId(null);
      setStartProjectChoice(null);
    }
  }, [remember]);

  /** Move the assistant to a project: its last conversation, else its start page. No notice. */
  const enterProject = useCallback(
    (projectId: UUID) => {
      selectConversation(remembered(memoryRef.current.map, projectId), projectId, 'restore');
      // Pinning the entered project drops any start-page pin of the old one and wins over a lagging shell project.
      setStartProjectChoice(projectId);
      setStartTaskId(null);
      // From one start page to another the selection does not reset the chips: drop the old project's references.
      setPending((p) => (p.references.every((r) => r.input.project_id === projectId) ? p : EMPTY_CONTEXT));
    },
    [selectConversation],
  );

  /** Whether the project list was known when the switch effect last ran for a current project. */
  const handledListed = useRef(false);
  // The current project changed (top bar, ?project= link, object page, new project): leave the old one.
  useEffect(() => {
    // Unknown (loading, no project, rendered alone): keep everything, and the previous value.
    if (currentProjectId === null) return;
    // Boot lasts until the project list arrives: a stored project that is not listed then settles on another one,
    // which is the resolver finishing, not the user switching.
    const boot = handledCurrent.current === undefined || (!handledListed.current && currentProjects !== undefined);
    handledListed.current = currentProjects !== undefined;
    if (currentProjectId === handledCurrent.current) return;
    handledCurrent.current = currentProjectId;
    // A page context handed over to the workspace belongs to the page it came from; once another project is current
    // it no longer applies, so it cannot pull the start page, the list or the composer back to its project.
    const page = pageContextRef.current;
    if (handover.current && page && page.projectId !== currentProjectId) {
      pageOwner.current = undefined;
      handover.current = false;
      pageContextRef.current = null;
      setPageContextState(null);
      setPending((p) => (p.references.every((r) => r.input.project_id === currentProjectId) ? p : EMPTY_CONTEXT));
    }
    if (explicit.current) {
      // At boot an explicit selection resolves first; later, the user's switch wins over an unresolved click.
      if (boot) return;
      explicit.current = null;
    }
    if (heldRef.current === currentProjectId) return;
    enterProject(currentProjectId);
  }, [currentProjectId, currentProjects, enterProject]);

  const setPageContext = useCallback(
    (page: PageContext | null, owner?: symbol) => {
      const previous = { owner: pageOwner.current, page: pageContextRef.current, handedOver: handover.current };
      const next = registerPage(previous, page, owner);
      if (next === previous) return;
      pageOwner.current = next.owner;
      handover.current = next.handedOver;
      pageContextRef.current = next.page;
      setPageContextState(page);
      setPending((current) => declareContext(current, page));
      if (!page) return;
      // An explicit selection still loading has no known project yet (the last project may be stale), so the page is
      // not compared with it: the follow decides once its detail arrives, and a later project change still moves it.
      if (explicit.current !== null && detailRef.current?.conversation.id !== explicit.current) return;
      // An object page of another project moves the assistant there, as a project switch does.
      if (page.projectId !== heldRef.current) enterProject(page.projectId);
      // A page of the shown project pins the start page to it, and never replaces a start page the user chose.
      else if (!conversationIdRef.current) {
        setLastProjectId(page.projectId);
        setStartProjectChoice(page.projectId);
      }
    },
    [enterProject],
  );

  // A remembered conversation that is gone (deleted, other account) → start page.
  useEffect(() => {
    if (isApiError(store.error) && store.error.status === 404 && conversationId) selectConversation(null);
  }, [store.error, conversationId, selectConversation]);

  const reveal = useCallback(
    (full?: boolean, id?: UUID | null) => {
      if (full || isMobileViewport() || isAssistantPath(pathRef.current)) {
        handover.current = true;
        if (!isAssistantPath(pathRef.current) || id) navigate(paths.assistant(id ?? undefined));
        return;
      }
      setIsOpen(true);
    },
    [navigate],
  );

  const adoptConversation = useCallback(
    (d: AiConversationDetail) => {
      store.prime(d);
      explicit.current = d.conversation.id;
      setConversationId(d.conversation.id);
      setLastProjectId(d.conversation.project.id);
      setStartTaskId(null);
      setStartProjectChoice(null);
      setListRevision((n) => n + 1);
    },
    // store.prime is stable
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [selectConversation],
  );

  const createConversation = useCallback(
    async (projectId: UUID, _taskId?: UUID | null, title?: string) => {
      const created = await createAiConversation({ project_id: projectId, ...(title ? { title } : {}) });
      adoptConversation(created);
      return created;
    },
    [adoptConversation],
  );

  const open = useCallback(
    (opts: OpenOptions = {}) => {
      setLastError(null);
      if (opts.focus) setFocusNonce((n) => n + 1);
      if (opts.conversationId) {
        selectConversation(opts.conversationId, opts.projectId ?? null);
        reveal(opts.full, opts.conversationId);
        return;
      }
      if (opts.newConversation) {
        selectConversation(null);
        if (opts.projectId) setStartProjectChoice(opts.projectId);
        setStartTaskId(null);
        reveal(opts.full, null);
        return;
      }
      if (opts.projectId && !conversationIdRef.current) setStartProjectChoice(opts.projectId);
      reveal(opts.full, conversationIdRef.current);
    },
    [reveal, selectConversation, createConversation],
  );

  const close = useCallback(() => setIsOpen(false), []);

  const collapse = useCallback(() => {
    if (!isMobileViewport()) setIsOpen(true);
    navigate(lastPage.current);
  }, [navigate]);

  // Read while on the assistant route, where the ref no longer moves.
  const backTo = lastPage.current;

  const expand = useCallback(() => {
    handover.current = true;
    navigate(paths.assistant(conversationIdRef.current ?? undefined));
  }, [navigate]);

  const toggle = useCallback(() => {
    if (isAssistantPath(location.pathname)) {
      collapse();
      return;
    }
    if (isMobileViewport()) {
      handover.current = true;
      navigate(paths.assistant(conversationIdRef.current ?? undefined));
      return;
    }
    setIsOpen((v) => !v);
  }, [location.pathname, collapse, navigate]);

  const storageRef = useRef<DraftStorage | null | undefined>(undefined);
  if (storageRef.current === undefined) storageRef.current = safeStorage();
  const memoryDrafts = useRef(new Map<string, ComposerDraft>());
  const drafts = useMemo<AssistantSession['drafts']>(
    () => ({
      key: (cid, pid) => draftKey(userId, cid, pid),
      read: (key) => memoryDrafts.current.get(key) ?? readDraft(storageRef.current ?? null, key),
      write: (key, d) => {
        memoryDrafts.current.set(key, d);
        writeDraft(storageRef.current ?? null, key, d);
      },
      remove: (key) => {
        memoryDrafts.current.delete(key);
        removeDraft(storageRef.current ?? null, key);
      },
      persistent: !!storageRef.current,
    }),
    [userId],
  );
  const requestIds = useMemo(() => keptRequestIds(storageRef.current ?? null, userId, newRequestId), [userId]);
  const designDrafts = useMemo(() => createDesignChoiceDrafts(storageRef.current ?? null, userId), [userId]);

  const addContext = useCallback(async (ref: AiRefInput & { project_id: UUID }, opts: AddContextOptions = {}): Promise<AiRef | null> => {
    setLastError(null);
    if (conversationProjectIdRef.current && conversationProjectIdRef.current !== ref.project_id) {
      selectConversation(null, ref.project_id);
      setStartProjectChoice(ref.project_id);
      setNotice({ kind: 'conversation_switched', projectId: ref.project_id });
    } else if (!conversationIdRef.current) setStartProjectChoice(ref.project_id);
    if (opts.text) setPrefillText({ text: opts.text, nonce: Date.now() });
    queuePendingRef({ input: inputOnly(ref), label: pageContext?.label ?? ref.kind, target: opts.asTarget });
    setComposerRevision((n) => n + 1);
    if (opts.open !== false) reveal(false, conversationProjectIdRef.current === ref.project_id ? conversationIdRef.current : null);
    return null;
  }, [pageContext?.label, queuePendingRef, reveal, selectConversation]);

  const onOperationEvent = useCallback((cb: (e: OperationEvent) => void) => {
    listeners.current.add(cb);
    return () => {
      listeners.current.delete(cb);
    };
  }, []);


  const clearNotice = useCallback(() => setNotice(null), []);
  // A notice describes the conversation it came from; switching conversations drops it
  // (addContext sets its own notice after the switch, once the server answered).
  useEffect(() => setNotice(null), [conversationId]);

  // An explicitly opened conversation of another listed project makes that project current, without navigating.
  // Declared after the clearing effect above, so a detail that arrives with its selection keeps the notice.
  const urlProject = new URLSearchParams(location.search).get(PROJECT_PARAM);
  const namedProject = isProjectId(urlProject) ? urlProject : null;
  useEffect(() => {
    const d = detailRef.current;
    if (!d || explicit.current !== d.conversation.id) return;
    // Wait until the current project and the project list are known.
    if (currentProjectId === null || currentProjects === undefined) return;
    explicit.current = null;
    const p = d.conversation.project;
    if (p.id === currentProjectId) return;
    // Archived or unlisted: show the conversation, keep the current project.
    if (!currentProjects.some((x) => x.id === p.id)) return;
    // A ?project= link keeps the project it names current.
    if (namedProject && namedProject !== p.id) return;
    setCurrentProjectRef.current?.(p.id);
    setNotice({ kind: 'project_followed', projectId: p.id, code: p.code, name: p.name });
  }, [loadedId, loadedProject, currentProjectId, currentProjects, namedProject]);
  const layout: AssistantLayout = onAssistantRoute ? 'full' : 'dock';

  const value = useMemo<AssistantApi>(
    () => ({
      isOpen,
      layout,
      conversationId,
      conversationProjectId,
      open,
      close,
      toggle,
      addContext,
      pageContext,
      setPageContext,
      pending,
      removePending: removePendingRef,
      queuePending: queuePendingRef,
      restorePending,
      onOperationEvent,
      composerRevision,
      notice,
      clearNotice,
      selectConversation,
      emitOperationEvent,
      lastError,
    }),
    [isOpen, layout, pending, removePendingRef, queuePendingRef, restorePending, setPageContext, conversationId, conversationProjectId, open, close, toggle, addContext, pageContext, onOperationEvent,
      composerRevision, notice, clearNotice, selectConversation, emitOperationEvent, lastError],
  );

  // ── session (panels only) ──

  const startProjectId = startProjectChoice ?? pageContext?.projectId ?? shellProject?.id ?? currentProjectId ?? lastProjectId ?? null;
  const shownProjectId = detail?.conversation.project.id ?? (conversationId ? conversationProjectId : startProjectId);
  const detailProject = detail?.conversation.project ?? null;
  const shownProject = useMemo<AssistantSession['project']>(() => {
    if (detailProject) return detailProject;
    const listed = shownProjectId ? currentProjects?.find((p) => p.id === shownProjectId) : undefined;
    return listed ? { id: listed.id, code: listed.code, name: listed.name } : null;
  }, [detailProject, shownProjectId, currentProjects]);
  const capsProjectId = detail?.conversation.project.id ?? (conversationId ? null : startProjectId);
  const caps = useResource((signal) => getAiCapabilities(capsProjectId!, { signal }), [capsProjectId], { enabled: !!capsProjectId });

  const bumpList = useCallback(() => setListRevision((n) => n + 1), []);
  const requestFocus = useCallback(() => setFocusNonce((n) => n + 1), []);
  const consumePreset = useCallback((_nonce: number) => {}, []);
  const keepDockOnLeave = useCallback(() => {
    if (isAssistantPath(pathRef.current) && !isMobileViewport()) setIsOpen(true);
  }, []);
  const clearError = useCallback(() => setLastError(null), []);
  const reportError = useCallback((e: unknown) => setLastError(e), []);

  const session = useMemo<AssistantSession>(
    () => ({
      userId,
      conversationId,
      store,
      projectId: shownProjectId,
      project: shownProject,
      startProjectId,
      setStartProjectId: (id) => { setStartProjectChoice(id); setPending((p) => p.references.every((r) => r.input.project_id === id) ? p : EMPTY_CONTEXT); },
      startTaskId,
      startAutonomy,
      setStartAutonomy,
      capabilities: caps.data,
      capabilitiesError: caps.error,
      createConversation,
      adoptConversation,
      listRevision,
      bumpList,
      drafts,
      requestIds,
      designDrafts,
      presetOperation,
      consumePreset,
      prefillText,
      consumeText,
      focusNonce,
      requestFocus,
      keepDockOnLeave,
      collapse,
      backTo,
      expand,
      clearError,
      reportError,
    }),
    // store is a new object per render but its members only change with detail / loading / error
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [userId, conversationId, store.detail, store.loading, store.error, shownProjectId, shownProject, startProjectId, startTaskId, startAutonomy, caps.data, caps.error, createConversation, adoptConversation,
      listRevision, bumpList, drafts, requestIds, designDrafts, presetOperation, consumePreset, prefillText, consumeText, focusNonce, requestFocus, keepDockOnLeave, collapse, backTo, expand, clearError, reportError],
  );

  return (
    <AssistantContext.Provider value={value}>
      <SessionContext.Provider value={session}><WorkflowGovernanceProvider key={userId} userId={userId}>{children}</WorkflowGovernanceProvider></SessionContext.Provider>
    </AssistantContext.Provider>
  );
}

export function useAssistant(): AssistantApi {
  const v = useContext(AssistantContext);
  if (!v) throw new Error('useAssistant must be used inside <AssistantProvider>');
  return v;
}

/** Panel-side state (features/assistant only). */
export function useAssistantSession(): AssistantSession {
  const v = useContext(SessionContext);
  if (!v) throw new Error('useAssistantSession must be used inside <AssistantProvider>');
  return v;
}

/** Declare removable local context. Full-mode handover keeps it across source unmount. */
export function useAssistantPageContext(ctx: PageContext | null, lockTarget = false): void {
  const { setPageContext } = useAssistant();
  const owner = useRef(Symbol());
  const previous = useRef<PageContext | null>(null);
  const next = lockPageTarget(previous.current, ctx, lockTarget);
  previous.current = next;
  const key = JSON.stringify(next);
  useEffect(() => {
    setPageContext(key === 'null' ? null : (JSON.parse(key) as PageContext), owner.current);
  }, [key, setPageContext]);
  useEffect(() => { const token = owner.current; return () => setPageContext(null, token); }, [setPageContext]);
}

