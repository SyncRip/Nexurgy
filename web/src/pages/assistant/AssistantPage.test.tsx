// @vitest-environment jsdom
// The full workspace: a row of the conversation list tells the provider the conversation's project at once, so the
// project keeps that conversation as its last one even when the project changes before the conversation loaded, and
// the URL and the provider pick it once, without a second selection.
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiConversationSummary } from '../../api/assistant';
import { AssistantProvider, useAssistant, type AssistantApi } from '../../features/assistant/AssistantProvider';
import { I18nProvider } from '../../i18n/I18nProvider';
import AssistantPage from './AssistantPage';

const api = vi.hoisted(() => ({ list: vi.fn(), detail: vi.fn(), capabilities: vi.fn() }));
vi.mock('../../api/assistant', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/assistant')>(),
  listAiConversations: api.list, getAiConversation: api.detail, getAiCapabilities: api.capabilities,
}));
vi.mock('../../auth/AuthProvider', () => ({ useAuth: () => ({ user: { id: 'user' } }) }));
vi.mock('../../features/assistant/Composer', () => ({ Composer: ({ projectId }: { projectId: string }) => <output data-testid="composer">{projectId}</output> }));
vi.mock('../../features/assistant/MessageList', () => ({ MessageList: () => null }));
vi.mock('../../features/agent-team/EngineeringTeam', () => ({ EngineeringTeam: () => null }));

// A referentially stable current project that the test switches like the top bar does.
const current = vi.hoisted(() => {
  type Listed = { id: string; code: string; name: string };
  type Value = { projectId: string; projects: Listed[]; setProjectId: (id: string) => void } | null;
  const listeners = new Set<() => void>();
  const state: { value: Value } = { value: null };
  const notify = () => listeners.forEach((l) => l());
  const setProjectId = vi.fn((id: string) => {
    if (state.value) state.value = { ...state.value, projectId: id };
    notify();
  });
  return {
    setProjectId,
    get: () => state.value,
    set(projectId: string, projects: Listed[]) {
      state.value = { projectId, projects, setProjectId };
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
vi.mock('../../components/shell/ShellContext', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../components/shell/ShellContext')>(),
  useShell: () => ({ project: null }),
  useCrumbs: () => {},
}));

const A = '0000000a-0000-4000-8000-00000000000a';
const B = '0000000b-0000-4000-8000-00000000000b';
const DEMO = { id: A, code: 'DEMO', name: 'Demo project' };
const OTHER = { id: B, code: 'OTHER', name: 'Other project' };
const LISTED = [DEMO, OTHER];
const PROJECT_OF: Record<string, typeof DEMO> = { a1: DEMO, a2: DEMO, b1: OTHER };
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
const stored = (): { byProject: Record<string, string | null> } => JSON.parse(saved.get(KEY) ?? '{}');

let probe: { assistant: AssistantApi; pathname: string; navigate: (to: string) => void };
function Probe() {
  probe = { assistant: useAssistant(), pathname: useLocation().pathname, navigate: useNavigate() };
  return null;
}
function tree(path: string) {
  return (
    <MemoryRouter initialEntries={[path]}>
      <I18nProvider>
        <AssistantProvider>
          <Probe />
          <Routes>
            <Route path="/assistant" element={<AssistantPage />} />
            <Route path="/assistant/:conversationId" element={<AssistantPage />} />
          </Routes>
        </AssistantProvider>
      </I18nProvider>
    </MemoryRouter>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  saved = new Map();
  vi.stubGlobal('localStorage', { getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value), removeItem: (key: string) => saved.delete(key) });
  api.list.mockImplementation(async (f: { project_id?: string }) => Object.keys(PROJECT_OF).filter((id) => PROJECT_OF[id].id === f.project_id).map(summary));
  api.capabilities.mockResolvedValue({});
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('the full workspace\'s conversation list', () => {
  it('remembers a clicked row for its project before it loads, and selects it once', async () => {
    saved.set(KEY, JSON.stringify({ open: false, conversationId: null, projectId: A, byProject: { [A]: null } }));
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.detail.mockImplementation(async (id: string) => {
      if (id === 'a2') await gate;
      return detail(id);
    });
    current.set(A, LISTED);
    render(tree('/assistant'));

    const list = await screen.findByRole('navigation', { name: 'Conversations' });
    await userEvent.click(await within(list).findByRole('button', { name: /^Conversation a2/ }));
    await waitFor(() => expect(probe.pathname).toBe('/assistant/a2'));
    expect(probe.assistant.conversationId).toBe('a2');
    expect(probe.assistant.conversationProjectId).toBe(A);
    expect(stored().byProject[A]).toBe('a2');

    // The top bar switches project before a2 has loaded (the switch leaves /assistant/<id> for /assistant).
    act(() => {
      current.set(B, LISTED);
      probe.navigate('/assistant');
    });
    await waitFor(() => expect(probe.assistant.conversationId).toBeNull());
    act(() => current.set(A, LISTED));
    await waitFor(() => expect(probe.pathname).toBe('/assistant/a2'));
    expect(probe.assistant.conversationId).toBe('a2');

    await act(async () => {
      release();
      await gate;
    });
    await waitFor(() => expect(screen.getByTestId('composer').textContent).toBe(A));
    // One request per selection of a2 (the click and the return), never a second one from the URL.
    expect(api.detail.mock.calls.filter(([id]) => id === 'a2')).toHaveLength(2);
    expect(current.setProjectId).not.toHaveBeenCalled();
  });
});
