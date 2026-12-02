// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createElement as h } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiConversationSummary, AiOperation, AiOperationStatus } from '../../api/assistant';
import { I18nProvider } from '../../i18n/I18nProvider';
import { AssistantProvider, useAssistantSession } from './AssistantProvider';
import { SessionList } from './Sessions';

const api = vi.hoisted(() => ({ list: vi.fn(), detail: vi.fn(), cancel: vi.fn(), capabilities: vi.fn() }));
vi.mock('../../api/assistant', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/assistant')>(),
  listAiConversations: api.list, getAiConversation: api.detail, cancelAiOperation: api.cancel,
  getAiCapabilities: api.capabilities,
}));
vi.mock('../../auth/AuthProvider', () => ({ useAuth: () => ({ user: { id: 'user' } }) }));
vi.mock('../../components/shell/ShellContext', () => ({ useShell: () => ({ project: null }) }));
// One stable value per case: the conversation's own project current, or none (pages rendered alone). A fresh
// object per call would re-run the provider's project effects on every render.
const currentProject = vi.hoisted(() => ({ value: null as null | { projectId: string; projects: { id: string; code: string; name: string }[]; setProjectId: (id: string) => void } }));
vi.mock('../../components/shell/CurrentProject', () => ({ useOptionalCurrentProject: () => currentProject.value }));

const TIME = '2026-10-24T00:00:00Z';
const project = { id: 'project', code: 'QA', name: 'Stop regression' };
let serverStatus: AiOperationStatus;
function operation(): AiOperation {
  return { id: 'operation', conversation_id: 'conversation', message_id: 'request', kind: 'ask', status: serverStatus,
    request: { text: 'Create a model', operation: 'ask', requested_operation: 'auto', target: null, references: [],
      constraints: [], task_id: null, model_config_id: null, client_request_id: 'client-request', runtime: 'orchestrator',
      root_op_id: 'operation', trigger: { type: 'request' } },
    task: null, part: null, run: null, question: null, result: null, error: null, simulated: false,
    retry_of: null, context_build: null, created_at: TIME,
    updated_at: serverStatus === 'pending' ? TIME : '2026-10-24T00:00:01Z', finished_at: null };
}
function conversation(): AiConversationDetail {
  return { conversation: { id: 'conversation', title: 'Current conversation', project, task: null,
    archived: false, archived_at: null, constraints: [], version: 1, forked_from: null, summary_status: null,
    last_activity_at: TIME, created_at: TIME }, operations: [operation()], messages: [],
    composer: { target_key: null, references: [], ref_status: {} } };
}
function summary(): AiConversationSummary {
  return { id: 'conversation', title: 'Current conversation', project, task: null, archived: false,
    last_activity_at: TIME, message_count: 1, last_status: serverStatus,
    active_operations: ['pending', 'running', 'waiting_input'].includes(serverStatus) ? 1 : 0 };
}
function SessionProbe() {
  const { store, listRevision } = useAssistantSession();
  return <>
    <output data-testid="list-revision">{listRevision}</output>
    <output data-testid="operation-state">{store.detail?.operations[0]?.status}</output>
    <button onClick={() => void store.cancel('operation')}>Cancel current task</button>
    <button onClick={() => void store.refresh('conversation')}>Refresh operation</button>
  </>;
}
function mount() {
  return render(h(MemoryRouter, { initialEntries: ['/assistant/conversation'] }, h(I18nProvider, null,
    h(AssistantProvider, null, h(SessionProbe), h(SessionList, { onSelect: vi.fn(), onNew: vi.fn() })))));
}

beforeEach(() => {
  vi.resetAllMocks();
  const saved = new Map<string, string>([['partroute.assistant.v1.user', JSON.stringify({
    open: true, conversationId: 'conversation', projectId: 'project',
  })]]);
  vi.stubGlobal('localStorage', { getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value), removeItem: (key: string) => saved.delete(key) });
  serverStatus = 'pending';
  api.detail.mockImplementation(async () => conversation());
  api.list.mockImplementation(async () => [summary()]);
  api.capabilities.mockResolvedValue({});
  api.cancel.mockImplementation(async () => { serverStatus = 'cancelled'; return operation(); });
});
afterEach(() => { vi.unstubAllGlobals(); });

const setProjectId = vi.fn();
describe.each([
  ['without a current project', () => null],
  ["with the conversation's project current", () => ({ projectId: 'project', projects: [project], setProjectId })],
])('assistant operation events and session list refresh (%s)', (_label, value) => {
  beforeEach(() => {
    currentProject.value = value();
  });
  afterEach(() => {
    // The shown conversation already belongs to the current project: nothing switches or follows.
    expect(setProjectId).not.toHaveBeenCalled();
  });

  it("lists only the shown conversation's project", async () => {
    mount();
    await screen.findByText('1 running');
    expect(api.list).toHaveBeenCalledExactlyOnceWith({ project_id: 'project', archived: 'all', limit: 100 }, expect.anything());
    expect(await screen.findByRole('heading', { name: 'Conversations · QA' })).toBeDefined();
  });

  it('refreshes the sidebar after cancellation and clears its running marker without reloading the page', async () => {
    mount();
    await screen.findByText('1 running');
    await waitFor(() => expect(screen.getByTestId('operation-state').textContent).toBe('pending'));
    expect(screen.getByTestId('list-revision').textContent).toBe('0');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel current task' }));
    await waitFor(() => expect(screen.getByTestId('operation-state').textContent).toBe('cancelled'));
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId('list-revision').textContent).toBe('1');
    expect(screen.queryByText('1 running')).toBeNull();
    expect(api.cancel).toHaveBeenCalledExactlyOnceWith('operation');
  });

  it('does not refetch the sidebar for an ordinary running status event or initial hydration', async () => {
    mount();
    await screen.findByText('1 running');
    await waitFor(() => expect(screen.getByTestId('operation-state').textContent).toBe('pending'));
    serverStatus = 'running';
    fireEvent.click(screen.getByRole('button', { name: 'Refresh operation' }));
    await waitFor(() => expect(screen.getByTestId('operation-state').textContent).toBe('running'));
    expect(screen.getByTestId('list-revision').textContent).toBe('0');
    expect(api.list).toHaveBeenCalledTimes(1);
    expect(screen.getByText('1 running')).toBeDefined();
  });

  it.each(['succeeded', 'failed'] as const)('retains the existing sidebar refresh for a %s event', async (status) => {
    mount();
    await screen.findByText('1 running');
    await waitFor(() => expect(screen.getByTestId('operation-state').textContent).toBe('pending'));
    serverStatus = status;
    fireEvent.click(screen.getByRole('button', { name: 'Refresh operation' }));
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId('list-revision').textContent).toBe('1');
    expect(screen.queryByText('1 running')).toBeNull();
  });
});
