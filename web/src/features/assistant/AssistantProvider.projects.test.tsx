// @vitest-environment jsdom
// The assistant shows one project at a time and keeps it equal to the current project: a project change restores
// that project's last conversation (or start page), an explicitly opened conversation of another listed project
// makes its project current once, and a null current project changes nothing.
import { act, render, waitFor } from '@testing-library/react';
import { useEffect, type ReactNode } from 'react';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiConversationSummary } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { AssistantProvider, useAssistant, useAssistantPageContext, useAssistantSession, type AssistantApi, type AssistantSession, type PageContext } from './AssistantProvider';

const api = vi.hoisted(() => ({ list: vi.fn(), detail: vi.fn(), capabilities: vi.fn() }));
vi.mock('../../api/assistant', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/assistant')>(),
  listAiConversations: api.list, getAiConversation: api.detail, getAiCapabilities: api.capabilities,
}));
vi.mock('../../auth/AuthProvider', () => ({ useAuth: () => ({ user: { id: 'user' } }) }));

// A referentially stable current-project value that the test changes like the shell does; setProjectId makes the
// project current without navigating, as the real provider does. The shell project is part of the same store, so a
// page that declares its project can change it together with the current project in one commit.
const current = vi.hoisted(() => {
  type Listed = { id: string; code: string; name: string };
  type Value = { projectId: string | null; projects: Listed[] | undefined; setProjectId: (id: string) => void } | null;
  const listeners = new Set<() => void>();
  const state: { value: Value; shell: { project: Listed | null } } = { value: null, shell: { project: null } };
  const notify = () => listeners.forEach((l) => l());
  const setProjectId = vi.fn((id: string) => {
    if (state.value) state.value = { ...state.value, projectId: id };
    notify();
  });
  return {
    setProjectId,
    get: () => state.value,
    shell: () => state.shell,
    set(projectId: string | null, projects?: Listed[]) {
      state.value = { projectId, projects, setProjectId };
      notify();
    },
    /** A page without assistant context that declares its project to the shell, which also makes it current. */
    setShellPage(project: Listed, projects: Listed[]) {
      state.shell = { project };
      state.value = { projectId: project.id, projects, setProjectId };
      notify();
    },
    clear() {
      state.value = null;
      state.shell = { project: null };
      notify();
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
});
vi.mock('../../components/shell/CurrentProject', async () => {
  const { useSyncExternalStore } = await import('react');
  return { useOptionalCurrentProject: () => useSyncExternalStore(current.subscribe, current.get) };
});
vi.mock('../../components/shell/ShellContext', async () => {
  const { useSyncExternalStore } = await import('react');
  return { useShell: () => useSyncExternalStore(current.subscribe, current.shell) };
});

const A = '0000000a-0000-4000-8000-00000000000a';
const B = '0000000b-0000-4000-8000-00000000000b';
const Z = '0000000f-0000-4000-8000-00000000000f';
const DEMO = { id: A, code: 'DEMO', name: 'Demo project' };
const OTHER = { id: B, code: 'OTHER', name: 'Other project' };
const OLD = { id: Z, code: 'OLD', name: 'Archived project' };
const LISTED = [DEMO, OTHER];
const PROJECT_OF: Record<string, typeof DEMO> = { a1: DEMO, a2: DEMO, b1: OTHER, z1: OLD };
const TIME = '2026-11-17T00:00:00Z';
const KEY = 'partroute.assistant.v1.user';

function detail(id: string): AiConversationDetail {
  return { conversation: { id, title: `Conversation ${id}`, project: PROJECT_OF[id], task: null, archived: false, archived_at: null,
    constraints: [], version: 1, forked_from: null, summary_status: null, last_activity_at: TIME, created_at: TIME },
  operations: [], messages: [], composer: { target_key: null, references: [], ref_status: {} } };
}
function summary(id: string): AiConversationSummary {
  return { id, title: `Conversation ${id}`, project: PROJECT_OF[id], task: null, archived: false, last_activity_at: TIME,
    message_count: 1, active_operations: 0, last_status: null };
}

let saved: Map<string, string>;
function persist(value: unknown) {
  saved.set(KEY, typeof value === 'string' ? value : JSON.stringify(value));
}
function stored(): { conversationId: string | null; byProject: Record<string, string | null> } {
  return JSON.parse(saved.get(KEY) ?? '{}');
}

let handle: { assistant: AssistantApi; session: AssistantSession };
function Probe() {
  handle = { assistant: useAssistant(), session: useAssistantSession() };
  return null;
}
function Page({ page }: { page: PageContext }) {
  useAssistantPageContext(page);
  return null;
}
/** Selects a conversation from a child effect at mount, as the full workspace does for its URL. */
function UrlSelection({ id }: { id: string }) {
  const { selectConversation } = useAssistant();
  useEffect(() => selectConversation(id), [id, selectConversation]);
  return null;
}
let navigateTo: (to: string) => void;
function Navigator() {
  navigateTo = useNavigate();
  return null;
}
function tree(children?: ReactNode, path = '/home') {
  return <MemoryRouter initialEntries={[path]}><I18nProvider><AssistantProvider><Probe />{children}</AssistantProvider></I18nProvider></MemoryRouter>;
}

const shown = () => handle.assistant.conversationId;
async function settled(conversationId: string | null) {
  await waitFor(() => expect(shown()).toBe(conversationId));
  if (conversationId) await waitFor(() => expect(handle.session.store.detail?.conversation.id).toBe(conversationId));
}

beforeEach(() => {
  vi.clearAllMocks();
  saved = new Map();
  vi.stubGlobal('localStorage', { getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value), removeItem: (key: string) => saved.delete(key) });
  api.detail.mockImplementation(async (id: string) => {
    if (!PROJECT_OF[id]) throw new ApiError(404, 'not_found', 'Not found');
    return detail(id);
  });
  api.list.mockImplementation(async (f: { project_id?: string }) => Object.keys(PROJECT_OF).filter((id) => PROJECT_OF[id].id === f.project_id).map(summary));
  api.capabilities.mockResolvedValue({});
  current.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('switching the current project', () => {
  it('restores the new project\'s last conversation, and the old one on the way back, without a notice', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');
    expect(handle.session.projectId).toBe(A);

    act(() => current.set(B, LISTED));
    await settled('b1');
    expect(handle.session.projectId).toBe(B);
    expect(handle.session.project).toEqual(OTHER);

    act(() => current.set(A, LISTED));
    await settled('a1');
    expect(handle.assistant.notice).toBeNull();
    expect(current.setProjectId).not.toHaveBeenCalled();
  });

  it('shows the start page of a project without memory, and the composer targets that project', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');

    act(() => current.set(B, LISTED));
    await settled(null);
    expect(handle.session.projectId).toBe(B);
    expect(handle.session.startProjectId).toBe(B);
    expect(handle.session.project).toEqual(OTHER);
    expect(stored().byProject).toEqual({ [A]: 'a1', [B]: null });

    act(() => current.set(A, LISTED));
    await settled('a1');
  });

  it('after "New conversation" in a project, returning to it shows its start page again', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');

    act(() => handle.assistant.selectConversation(null));
    await settled(null);
    expect(stored().byProject[A]).toBeNull();

    act(() => current.set(B, LISTED));
    await settled('b1');
    act(() => current.set(A, LISTED));
    await settled(null);
    expect(handle.session.projectId).toBe(A);
  });

  it('a remembered conversation that is gone falls back to the start page and is forgotten', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'gone' } });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');

    act(() => current.set(B, LISTED));
    await settled(null);
    expect(handle.session.projectId).toBe(B);
    await waitFor(() => expect(stored().byProject[B]).toBeNull());
  });

  it('drops the old project\'s chips when one start page replaces another', async () => {
    persist({ open: true, conversationId: null, projectId: A });
    current.set(A, LISTED);
    render(tree());
    await settled(null);
    act(() => handle.assistant.queuePending({ label: 'Part A', input: { kind: 'part', object_id: 'part-a', project_id: A } }));
    expect(handle.assistant.pending.references).toHaveLength(1);

    act(() => current.set(B, LISTED));
    await waitFor(() => expect(handle.session.projectId).toBe(B));
    expect(shown()).toBeNull();
    expect(handle.assistant.pending.references).toEqual([]);
  });

  it('restores the new project\'s memory when a page makes its shell project current in the same commit', async () => {
    // A start page without a pin (a conversation picked, then "New conversation"), then a cross-project item opens a
    // page that declares only its shell project: the shell project and the current project change together.
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');
    act(() => handle.assistant.selectConversation(null));
    await settled(null);
    expect(stored().byProject).toEqual({ [A]: null, [B]: 'b1' });

    act(() => current.setShellPage(OTHER, LISTED));
    await settled('b1');
    expect(handle.session.projectId).toBe(B);
    expect(stored().byProject[B]).toBe('b1');
    expect(current.setProjectId).not.toHaveBeenCalled();
  });
});

describe('a page context handed over to the workspace', () => {
  it('no longer applies once another project is current: "New conversation" starts in the current project', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    const view = render(tree(<Page page={{ projectId: A, label: 'Part A' }} />));
    await settled('a1');
    await waitFor(() => expect(handle.assistant.pageContext?.projectId).toBe(A));
    act(() => handle.session.expand());
    // The object page unmounts; the handed-over context stays for the workspace.
    view.rerender(tree());
    expect(handle.assistant.pageContext?.projectId).toBe(A);

    // A to-do link opens a conversation of B, which the assistant follows.
    act(() => handle.assistant.selectConversation('b1'));
    await settled('b1');
    await waitFor(() => expect(current.get()?.projectId).toBe(B));
    expect(handle.assistant.pageContext).toBeNull();

    act(() => handle.assistant.selectConversation(null));
    await settled(null);
    expect(handle.session.startProjectId).toBe(B);
    expect(handle.session.projectId).toBe(B);
    expect(handle.session.project).toEqual(OTHER);
  });

  it('is dropped by a top-bar switch, so a later "New conversation" after a list click stays in that project', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(A, LISTED);
    const view = render(tree(<Page page={{ projectId: A, label: 'Part A' }} />));
    await settled('a1');
    await waitFor(() => expect(handle.assistant.pageContext?.projectId).toBe(A));
    act(() => handle.session.expand());
    view.rerender(tree());

    act(() => current.set(B, LISTED));
    await settled('b1');
    act(() => handle.assistant.selectConversation('b1', B));
    act(() => handle.assistant.selectConversation(null));
    await settled(null);
    expect(handle.session.startProjectId).toBe(B);
    expect(handle.session.projectId).toBe(B);
  });
});

describe('opening a conversation of another project', () => {
  it('follows an explicit open once, without a loop, and keeps the notice', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');

    act(() => handle.assistant.selectConversation('b1'));
    await settled('b1');
    await waitFor(() => expect(current.setProjectId).toHaveBeenCalledTimes(1));
    expect(current.setProjectId).toHaveBeenCalledWith(B);
    expect(current.get()?.projectId).toBe(B);
    await waitFor(() => expect(handle.assistant.notice).toEqual({ kind: 'project_followed', projectId: B, code: 'OTHER', name: 'Other project' }));

    // The follow does not trigger a project switch back or away.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(shown()).toBe('b1');
    expect(current.setProjectId).toHaveBeenCalledTimes(1);
    expect(handle.assistant.notice?.kind).toBe('project_followed');
  });

  it('shows a conversation of an unlisted project without following it', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');

    act(() => handle.assistant.selectConversation('z1'));
    await settled('z1');
    expect(handle.session.projectId).toBe(Z);
    expect(handle.session.project).toEqual(OLD);
    expect(current.setProjectId).not.toHaveBeenCalled();
    expect(handle.assistant.notice).toBeNull();
    expect(current.get()?.projectId).toBe(A);
  });

  it('does not follow while a ?project= link names another project', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    render(tree(null, `/assistant?project=${A}`));
    await settled('a1');

    act(() => handle.assistant.selectConversation('b1'));
    await settled('b1');
    expect(current.setProjectId).not.toHaveBeenCalled();
    expect(handle.assistant.notice).toBeNull();
  });

  it('does not follow later, on navigation, when the shown conversation is selected again', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    render(tree(<Navigator />, `/parts?project=${A}`));
    await settled('a1');
    act(() => handle.assistant.selectConversation('b1', B));
    await settled('b1');

    // Picking the open conversation again leaves nothing to wait for; leaving the ?project= page is not an open.
    act(() => handle.assistant.selectConversation('b1', B));
    act(() => navigateTo('/home'));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(shown()).toBe('b1');
    expect(current.setProjectId).not.toHaveBeenCalled();
    expect(handle.assistant.notice).toBeNull();
  });

  it('follows a conversation selected at mount even when the persisted one belongs to the current project', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    render(tree(<UrlSelection id="b1" />, '/assistant/b1'));
    await settled('b1');
    await waitFor(() => expect(current.setProjectId).toHaveBeenCalledExactlyOnceWith(B));
    expect(handle.assistant.notice?.kind).toBe('project_followed');
  });
});

describe('the start page after a conversation that was not followed', () => {
  // The conversation leaves its project as the last one shown; the new start page still belongs to the current one.
  it('a later switch to that conversation\'s project restores its memory (?project= link)', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(A, LISTED);
    render(tree(null, `/assistant?project=${A}`));
    await settled('a1');
    act(() => handle.assistant.selectConversation('b1'));
    await settled('b1');
    act(() => handle.assistant.selectConversation(null));
    await settled(null);
    expect(handle.session.projectId).toBe(A);

    act(() => current.set(B, LISTED));
    await settled('b1');
    expect(stored().byProject[B]).toBe('b1');
  });

  it('is remembered for the current project, and a page of that project keeps it (unlisted project)', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(A, LISTED);
    const view = render(tree());
    await settled('a1');
    act(() => handle.assistant.selectConversation('z1'));
    await settled('z1');
    act(() => handle.assistant.selectConversation(null));
    await settled(null);
    expect(handle.session.projectId).toBe(A);
    await waitFor(() => expect(stored().byProject[A]).toBeNull());

    view.rerender(tree(<Page page={{ projectId: A, label: 'Part A' }} />));
    await waitFor(() => expect(handle.assistant.pageContext?.projectId).toBe(A));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(shown()).toBeNull();
    expect(handle.session.startProjectId).toBe(A);
  });
});

describe('boot and stored state', () => {
  it('shows the current project\'s remembered conversation instead of a persisted one of another project', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(B, LISTED);
    render(tree());
    await settled('b1');
    expect(handle.session.projectId).toBe(B);
    expect(current.setProjectId).not.toHaveBeenCalled();
  });

  it('shows the current project\'s start page when it has no memory', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A });
    current.set(B, LISTED);
    render(tree());
    await settled(null);
    expect(handle.session.projectId).toBe(B);
    expect(current.setProjectId).not.toHaveBeenCalled();
  });

  it('keeps the URL\'s conversation when it is selected before the first project check, and follows it', async () => {
    // Without the explicit guard the boot check would replace it with the current project's remembered view.
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(B, LISTED);
    render(tree(<UrlSelection id="a2" />, '/assistant/a2'));
    await settled('a2');
    await waitFor(() => expect(current.setProjectId).toHaveBeenCalledExactlyOnceWith(A));
    expect(handle.assistant.notice?.kind).toBe('project_followed');
    expect(api.detail).not.toHaveBeenCalledWith('b1', expect.anything());
  });

  // A stored current project that is not listed (archived, access lost) is current until the list arrives, then the
  // resolver settles on the first listed project: that is still boot, so the URL's conversation stays and is followed.
  it('keeps the URL\'s conversation when the list then settles a stale stored project on another one', async () => {
    persist({ open: true, conversationId: null, projectId: Z, byProject: { [B]: 'b1' } });
    current.set(Z, undefined);
    render(tree(<UrlSelection id="a1" />, '/assistant/a1'));
    await settled('a1');
    act(() => current.set(B, LISTED));
    await waitFor(() => expect(current.setProjectId).toHaveBeenCalledExactlyOnceWith(A));
    expect(shown()).toBe('a1');
    expect(handle.assistant.notice?.kind).toBe('project_followed');
    expect(api.detail).not.toHaveBeenCalledWith('b1', expect.anything());
  });

  it('keeps the URL\'s conversation when the list settles before its detail arrives', async () => {
    persist({ open: true, conversationId: null, projectId: Z, byProject: { [B]: 'b1' } });
    current.set(Z, undefined);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.detail.mockImplementation(async (id: string) => {
      if (id === 'a1') await gate;
      return detail(id);
    });
    render(tree(<UrlSelection id="a1" />, '/assistant/a1'));
    await waitFor(() => expect(shown()).toBe('a1'));
    act(() => current.set(B, LISTED));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(shown()).toBe('a1');

    await act(async () => {
      release();
      await gate;
    });
    await settled('a1');
    await waitFor(() => expect(current.setProjectId).toHaveBeenCalledExactlyOnceWith(A));
    expect(handle.assistant.notice?.kind).toBe('project_followed');
  });

  it('after boot, a switch made by the user still wins over an unresolved click', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.detail.mockImplementation(async (id: string) => {
      if (id === 'a2') await gate;
      return detail(id);
    });
    act(() => handle.assistant.selectConversation('a2'));
    act(() => current.set(B, LISTED));
    await settled('b1');
    await act(async () => {
      release();
      await gate;
    });
    expect(shown()).toBe('b1');
    expect(current.setProjectId).not.toHaveBeenCalled();
  });

  it('ignores malformed memory and still loads older stored values', async () => {
    // One bad value discards the whole memory, including the well-formed entry for B.
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1', [Z]: 42 } });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');
    act(() => current.set(B, LISTED));
    await settled(null);
    expect(stored().byProject).toEqual({ [A]: 'a1', [B]: null });
  });

  it.each([['an array', ['b1']], ['a string', 'b1'], ['null', null]])('treats %s as no memory', async (_label, byProject) => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');
    act(() => current.set(B, LISTED));
    await settled(null);
    // Read as entries, an array or a string would leave keys such as '0' behind.
    expect(stored().byProject).toEqual({ [A]: 'a1', [B]: null });
  });

  it('survives unreadable stored JSON', async () => {
    persist('{not json');
    current.set(A, LISTED);
    render(tree());
    await settled(null);
    expect(handle.session.projectId).toBe(A);
  });

  it('merges memory with entries another tab wrote and keeps at most 50 projects', async () => {
    const many = Object.fromEntries(Array.from({ length: 60 }, (_, i) => [`p${i}`, `c${i}`]));
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: many });
    current.set(A, LISTED);
    render(tree());
    await settled('a1');
    // Another tab remembers a conversation meanwhile.
    persist({ ...stored(), byProject: { ...stored().byProject, [Z]: 'z1' } });
    act(() => handle.assistant.selectConversation('a2'));
    await settled('a2');
    const memory = stored().byProject;
    expect(Object.keys(memory)).toHaveLength(50);
    expect(memory[Z]).toBe('z1');
    expect(memory[A]).toBe('a2');
    expect(memory.p0).toBeUndefined();
    expect(memory.p59).toBe('c59');
  });
});

describe('remembering a selection before its detail arrives', () => {
  /** Holds every detail request for `id` until released. */
  function holdDetail(id: string) {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.detail.mockImplementation(async (requested: string) => {
      if (requested === id) await gate;
      if (!PROJECT_OF[requested]) throw new ApiError(404, 'not_found', 'Not found');
      return detail(requested);
    });
    return async () => {
      await act(async () => {
        release();
        await gate;
      });
    };
  }

  it('a selection that names its project is restored after a switch away and back made before its detail loaded', async () => {
    persist({ open: true, conversationId: null, projectId: A, byProject: { [A]: null } });
    current.set(A, LISTED);
    render(tree());
    await settled(null);
    const release = holdDetail('a2');

    // A row of DEMO's list is clicked; the user switches project before the conversation has loaded.
    act(() => handle.assistant.selectConversation('a2', A));
    expect(stored().byProject[A]).toBe('a2');
    act(() => current.set(B, LISTED));
    await settled(null);
    expect(handle.session.projectId).toBe(B);
    expect(stored().byProject).toEqual({ [A]: 'a2', [B]: null });

    act(() => current.set(A, LISTED));
    await waitFor(() => expect(shown()).toBe('a2'));
    await release();
    await settled('a2');
    expect(handle.session.projectId).toBe(A);
    expect(current.setProjectId).not.toHaveBeenCalled();
  });

  it('a selection without a project (a URL) is remembered only once its detail names the project', async () => {
    // The last project shown is DEMO while the URL names OTHER's conversation: nothing may be written for DEMO.
    persist({ open: true, conversationId: null, projectId: A, byProject: { [A]: null } });
    current.set(A, LISTED);
    render(tree());
    await settled(null);
    const release = holdDetail('b1');

    act(() => handle.assistant.selectConversation('b1'));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(shown()).toBe('b1');
    expect(stored().byProject).toEqual({ [A]: null });

    await release();
    await settled('b1');
    await waitFor(() => expect(stored().byProject).toEqual({ [A]: null, [B]: 'b1' }));
  });
});

describe('without a current project', () => {
  it('changes nothing: no switch, no follow, no notice', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    render(tree());
    await settled('a1');
    expect(handle.session.projectId).toBe(A);

    act(() => handle.assistant.selectConversation('b1'));
    await settled('b1');
    expect(current.setProjectId).not.toHaveBeenCalled();
    expect(handle.assistant.notice).toBeNull();
    expect(handle.session.projectId).toBe(B);
  });
});

describe('object pages', () => {
  it('a page of another project moves the assistant to that project\'s last conversation', async () => {
    persist({ open: true, conversationId: 'a1', projectId: A, byProject: { [B]: 'b1' } });
    current.set(A, LISTED);
    const view = render(tree());
    await settled('a1');

    view.rerender(tree(<Page page={{ projectId: B, label: 'Part B' }} />));
    await settled('b1');
    // The page then makes its project current; that is not a second switch.
    act(() => current.set(B, LISTED));
    await settled('b1');
    expect(current.setProjectId).not.toHaveBeenCalled();
  });

  it('a page of the shown project keeps a start page the user chose', async () => {
    // No current project, so the memory still names b1 while B's start page is shown: only the pin may happen.
    persist({ open: true, conversationId: 'b1', projectId: B, byProject: { [B]: 'b1' } });
    const view = render(tree());
    await settled('b1');
    act(() => handle.assistant.selectConversation(null));
    await settled(null);

    view.rerender(tree(<Page page={{ projectId: B, label: 'Part B' }} />));
    await waitFor(() => expect(handle.session.startProjectId).toBe(B));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(shown()).toBeNull();
    expect(api.detail).toHaveBeenCalledTimes(1);
  });

  it('a page declared while an explicit selection still loads waits for it, and the selection is followed', async () => {
    // Back to /assistant/a1 with a work-panel pane of A: the pane declares A before a1's detail arrives, while the
    // last project shown is still B's.
    persist({ open: true, conversationId: 'b1', projectId: B, byProject: { [A]: 'a2', [B]: 'b1' } });
    current.set(B, LISTED);
    const view = render(tree());
    await settled('b1');
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.detail.mockImplementation(async (id: string) => {
      if (id === 'a1') await gate;
      return detail(id);
    });

    view.rerender(tree(<><UrlSelection id="a1" /><Page page={{ projectId: A, label: 'Run A' }} /></>));
    await waitFor(() => expect(handle.assistant.pageContext?.projectId).toBe(A));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(shown()).toBe('a1');

    await act(async () => {
      release();
      await gate;
    });
    await settled('a1');
    await waitFor(() => expect(current.setProjectId).toHaveBeenCalledExactlyOnceWith(A));
    expect(handle.assistant.notice?.kind).toBe('project_followed');
    expect(api.detail).not.toHaveBeenCalledWith('a2', expect.anything());
  });
});
