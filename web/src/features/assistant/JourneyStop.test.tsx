// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiMessage, AiOperation } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { ToastProvider } from '../../components/ui/Toast';
import { I18nProvider } from '../../i18n/I18nProvider';
import { AsError } from './common';
import { JourneyCard } from './JourneyCard';
import { conversationEntries } from './journey';
import { MessageList } from './MessageList';

const session = vi.hoisted(() => ({ store: { cancel: vi.fn() } }));
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session }));
vi.mock('./OperationCard', () => ({ OperationCard: () => null }));
vi.mock('./TurnCard', () => ({ TurnCard: () => null, toolLabel: (_t: unknown, tool: string) => tool }));

const TIME = '2026-10-24T00:00:00Z';
function operation(id: string, root = id, patch: Partial<AiOperation> = {}): AiOperation {
  return { id, conversation_id: 'conversation', message_id: `request-${root}`, kind: 'ask', status: 'succeeded',
    request: { text: 'A request', operation: 'ask', requested_operation: 'auto', target: null, references: [],
      constraints: [], task_id: null, model_config_id: null, client_request_id: `client-${root}`, runtime: 'orchestrator',
      root_op_id: root, trigger: id === root ? { type: 'request' } : { type: 'sub_agent', operation_id: 'child', status: 'succeeded' } },
    task: null, part: null, run: null, question: null, result: null, error: null, simulated: true,
    retry_of: null, context_build: null, created_at: TIME, updated_at: TIME, finished_at: TIME, ...patch };
}
function request(id: string, seq: number): AiMessage {
  return { id: `request-${id}`, seq, role: 'user', kind: 'request', text: id, operation_id: id,
    target: null, references: [], payload: {}, ref_status: {}, created_at: TIME };
}
function detail(patch: Partial<AiOperation> = {}): AiConversationDetail {
  return { conversation: { id: 'conversation', title: 'Task stop', project: { id: 'project', code: 'QA', name: 'Stop regression' },
    task: null, archived: false, archived_at: null, constraints: [], version: 1, forked_from: null,
    summary_status: null, last_activity_at: TIME, created_at: TIME },
    composer: { target_key: null, references: [], ref_status: {} }, messages: [request('root', 1)],
    operations: [operation('root'), operation('child', 'root', { kind: 'model_create', parent_operation_id: 'root',
      request: { ...operation('child', 'root').request, operation: 'model_create', runtime: 'tool_agent', trigger: undefined },
      status: 'running', ...patch })] };
}
function cards(value: AiConversationDetail) {
  return h(I18nProvider, null, conversationEntries(value).flatMap((entry) => entry.kind === 'journey'
    ? [h(JourneyCard, { key: entry.journey.id, journey: entry.journey, detail: value, retried: new Map(),
      renderMessage: (message) => h('p', null, message.text) })] : []));
}
function messageList(value: AiConversationDetail) {
  return h(I18nProvider, null, h(ToastProvider, null, h(MessageList, { detail: value, onPrefill: () => {} })));
}
const stopMarker = { requested_at: TIME, requested_by: 'user', operation_id: 'root' };
const stoppedResult = { kind: 'orchestrator', steps: [], trigger: { type: 'request' }, simulated: true,
  task_stop: stopMarker } as unknown as NonNullable<AiOperation['result']>;
beforeEach(() => { vi.resetAllMocks(); });
afterEach(() => { vi.unstubAllGlobals(); });

describe('stop an assistant request journey', () => {
  it('keeps the current Stop outside the scrolling message log and sends its root once', async () => {
    const value = detail();
    session.store.cancel.mockResolvedValue(value.operations[0]);
    const { container, rerender } = render(messageList(value));
    const nav = screen.getByRole('navigation', { name: 'Current task' });
    const stop = within(nav).getByRole('button', { name: 'Stop task' });
    expect(stop.closest('[role="log"]')).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Stop task' })).toHaveLength(1);
    expect(within(container.querySelector('[data-journey-id="root"]') as HTMLElement)
      .queryByRole('button', { name: 'Stop task' })).toBeNull();
    const log = screen.getByRole('log');
    log.scrollTop = 2000;
    fireEvent.scroll(log);
    rerender(messageList({ ...value, operations: [...value.operations] }));
    fireEvent.click(stop);
    await waitFor(() => expect(session.store.cancel).toHaveBeenCalledExactlyOnceWith('root'));
    expect(within(nav).getByRole('button', { name: 'Stopping…' }).hasAttribute('disabled')).toBe(true);
  });

  it('retains another active task Stop on its card while the current task has only its fixed control', () => {
    const value = detail();
    value.operations.push(operation('independent', 'independent', { status: 'running' }));
    value.messages.push(request('independent', 2));
    const { container } = render(messageList(value));
    expect(within(screen.getByRole('navigation', { name: 'Current task' }))
      .getAllByRole('button', { name: 'Stop task' })).toHaveLength(1);
    expect(within(container.querySelector('[data-journey-id="root"]') as HTMLElement)
      .getAllByRole('button', { name: 'Stop task' })).toHaveLength(1);
    expect(within(container.querySelector('[data-journey-id="independent"]') as HTMLElement)
      .queryByRole('button', { name: 'Stop task' })).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Stop task' })).toHaveLength(2);
  });

  it('shows a failed stop and allows retry in the fixed task bar, resetting only for a new root', async () => {
    const value = detail();
    session.store.cancel.mockRejectedValueOnce(new ApiError(503, 'server_error', 'Unavailable'))
      .mockResolvedValue(value.operations[0]);
    const { rerender } = render(messageList(value));
    let nav = screen.getByRole('navigation', { name: 'Current task' });
    fireEvent.click(within(nav).getByRole('button', { name: 'Stop task' }));
    await waitFor(() => expect(within(nav).getByRole('alert')).toBeDefined());
    fireEvent.click(within(nav).getByRole('button', { name: 'Stop task' }));
    await waitFor(() => expect(session.store.cancel).toHaveBeenCalledTimes(2));
    expect(within(nav).queryByRole('alert')).toBeNull();
    expect(within(nav).getByRole('button', { name: 'Stopping…' }).hasAttribute('disabled')).toBe(true);
    value.operations.push(operation('independent', 'independent', { status: 'running' }));
    value.messages.push(request('independent', 2));
    rerender(messageList({ ...value, operations: [...value.operations], messages: [...value.messages] }));
    nav = screen.getByRole('navigation', { name: 'Current task' });
    expect(within(nav).getByRole('button', { name: 'Stop task' }).hasAttribute('disabled')).toBe(false);
    fireEvent.click(within(nav).getByRole('button', { name: 'Stop task' }));
    await waitFor(() => expect(session.store.cancel).toHaveBeenLastCalledWith('independent'));
  });

  it('passes archival state to the fixed current task stop', () => {
    const value = detail();
    value.conversation.archived = true;
    render(messageList(value));
    expect(within(screen.getByRole('navigation', { name: 'Current task' }))
      .getByRole('button', { name: 'Stop task' }).hasAttribute('disabled')).toBe(true);
  });

  it.each(['en', 'zh'] as const)('explains a stopped-task retry refusal in %s', (lang) => {
    vi.stubGlobal('localStorage', { getItem: () => lang });
    render(h(I18nProvider, null, h(AsError, { error: new ApiError(409, 'task_stopped', 'Internal refused retry') })));
    expect(screen.getByRole('alert').textContent).toContain(lang === 'zh'
      ? '此任务已停止，请发送新请求继续。' : 'This task was stopped. Send a new request to continue.');
  });
  it('stops the human task root after its manager reply ended, preserving an independent request', async () => {
    const value = detail();
    value.operations.push(operation('independent', 'independent', { status: 'running' }));
    value.messages.push(request('independent', 2));
    session.store.cancel.mockResolvedValue(value.operations[0]);
    const { container } = render(cards(value));
    const selected = container.querySelector('[data-journey-id="root"]') as HTMLElement;
    fireEvent.click(within(selected).getByRole('button', { name: 'Stop task' }));
    await waitFor(() => expect(session.store.cancel).toHaveBeenCalledExactlyOnceWith('root'));
    expect(within(container.querySelector('[data-journey-id="independent"]') as HTMLElement)
      .getByRole('button', { name: 'Stop task' }).hasAttribute('disabled')).toBe(false);
  });

  it('uses the explicit human retry identity even when its snapshot copied old lineage', async () => {
    const value = detail({ status: 'succeeded' });
    const retry = operation('retry');
    retry.retry_of = 'old-wake';
    retry.request = { ...retry.request, root_op_id: 'root', parent_op_id: 'root',
      trigger: { type: 'sub_agent', operation_id: 'child', status: 'failed' } };
    value.operations.push(retry, operation('new-wake', 'root', { status: 'running', parent_operation_id: retry.id,
      request: { ...operation('new-wake', 'root').request, trigger: { type: 'confirmed', operation_id: retry.id, step: 0 } } }));
    value.messages.push(request('retry', 2));
    session.store.cancel.mockResolvedValue(retry);
    const { container } = render(cards(value));
    const selected = container.querySelector('[data-journey-id="retry"]') as HTMLElement;
    fireEvent.click(within(selected).getByRole('button', { name: 'Stop task' }));
    await waitFor(() => expect(session.store.cancel).toHaveBeenCalledExactlyOnceWith('retry'));
  });

  it.each(['pending', 'running', 'waiting_input'] as const)('allows stopping a %s manager task', async (status) => {
    const value = detail({ status: 'succeeded' });
    value.operations[0].status = status;
    session.store.cancel.mockResolvedValue({ ...value.operations[0], status: 'cancelled' });
    render(cards(value));
    fireEvent.click(screen.getByRole('button', { name: 'Stop task' }));
    await waitFor(() => expect(session.store.cancel).toHaveBeenCalledExactlyOnceWith('root'));
  });

  it.each(['running', 'waiting_input'] as const)('keeps an accepted stop disabled while a %s child is settling, even for a successful root response', async (status) => {
    const value = detail({ status });
    let resolve!: (op: AiOperation) => void;
    session.store.cancel.mockReturnValue(new Promise<AiOperation>((done) => { resolve = done; }));
    const { rerender } = render(cards(value));
    fireEvent.click(screen.getByRole('button', { name: 'Stop task' }));
    expect(screen.getByRole('button', { name: 'Stopping…' }).hasAttribute('disabled')).toBe(true);
    resolve({ ...value.operations[0], result: stoppedResult });
    await waitFor(() => expect(screen.getByText('Stop requested; waiting for the run to stop.')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Stopping…' }).hasAttribute('disabled')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Stopping…' }));
    expect(session.store.cancel).toHaveBeenCalledTimes(1);
    value.operations[0].result = stoppedResult;
    value.operations[1].status = 'cancelled';
    rerender(cards(value));
    expect(screen.queryByRole('button', { name: /Stop/ })).toBeNull();
    expect(screen.getByText('Stopped')).toBeDefined();
    expect(value.operations[0].status).toBe('succeeded');
  });

  it('retains an accepted stopping state after remount from the saved root marker', () => {
    const value = detail();
    value.operations[0].result = stoppedResult;
    render(cards(value));
    expect(screen.getByRole('button', { name: 'Stopping…' }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByText('Stop requested; waiting for the run to stop.')).toBeDefined();
  });

  it('confirms the task stopped when partial saved results remain', () => {
    const value = detail({ status: 'cancelled', result: { kind: 'model', items: [], cad_result: {
      event_id: 'saved', object_type: 'assembly', object_id: 'assembly', version_id: 'revision', version_label: 'A1',
      base_version_id: null, asset_version_id: null, requirements: [], changes: [], checks: {}, artifacts: [],
      undo: { eligible: false, expected_head: 'revision' },
    } } });
    value.operations[0].result = stoppedResult;
    render(cards(value));
    expect(screen.getByText('Partial results · needs attention')).toBeDefined();
    expect(screen.getByText('The task stopped. Saved results and activity remain available.')).toBeDefined();
    expect(screen.queryByRole('button', { name: /Stop/ })).toBeNull();
  });

  it('allows retrying a rejected stop and never pretends it was accepted', async () => {
    const value = detail();
    session.store.cancel.mockRejectedValue(new Error('offline'));
    render(cards(value));
    fireEvent.click(screen.getByRole('button', { name: 'Stop task' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Stop task' }).hasAttribute('disabled')).toBe(false));
    expect(screen.queryByText('Stop requested; waiting for the run to stop.')).toBeNull();
  });

  it('disables archived tasks and offers no stop for a terminal task', () => {
    const value = detail();
    value.conversation.archived = true;
    const { rerender } = render(cards(value));
    expect(screen.getByRole('button', { name: 'Stop task' }).hasAttribute('disabled')).toBe(true);
    value.operations[1].status = 'succeeded';
    rerender(cards(value));
    expect(screen.queryByRole('button', { name: /Stop/ })).toBeNull();
  });
});
