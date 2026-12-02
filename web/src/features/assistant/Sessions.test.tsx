// @vitest-environment jsdom
// The conversation manager lists the shown project only and names it once, in the heading.
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationSummary } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { SessionList, SessionSwitcher } from './Sessions';

const api = vi.hoisted(() => ({ list: vi.fn(), patch: vi.fn() }));
vi.mock('../../api/assistant', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/assistant')>(),
  listAiConversations: api.list, patchAiConversation: api.patch,
}));
// A stable session object per shown project; the test swaps it like a project switch does.
const session = vi.hoisted(() => ({ value: {} as Record<string, unknown> }));
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session.value }));

const A = '0000000a-0000-4000-8000-00000000000a';
const B = '0000000b-0000-4000-8000-00000000000b';
const DEMO = { id: A, code: 'DEMO', name: 'Demo project' };
const OTHER = { id: B, code: 'OTHER', name: 'Other project' };
const TIME = '2026-11-17T00:00:00Z';

function row(id: string, project: typeof DEMO, archived = false): AiConversationSummary {
  return { id, title: `Conversation ${id}`, project, task: null, archived, last_activity_at: TIME, message_count: 1, active_operations: 0, last_status: null };
}
function show(project: typeof DEMO | null, conversationId: string | null = null) {
  session.value = { projectId: project?.id ?? null, project, conversationId, listRevision: 0, store: { detail: null }, bumpList: vi.fn() };
}
function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}
const list = (props: { onSelect?: (id: string, projectId?: string) => void } = {}) => (
  <MemoryRouter><I18nProvider><SessionList onSelect={props.onSelect ?? vi.fn()} onNew={vi.fn()} /></I18nProvider></MemoryRouter>
);

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
});

describe('SessionList', () => {
  it('requests the shown project only and names it in the heading, not on the rows', async () => {
    show(DEMO, 'a1');
    // A row of another project in the answer is never shown.
    api.list.mockResolvedValue([row('a1', DEMO), row('b1', OTHER)]);
    const onSelect = vi.fn();
    render(list({ onSelect }));
    const item = await screen.findByRole('button', { name: /^Conversation a1/ });
    expect(api.list).toHaveBeenCalledExactlyOnceWith({ project_id: A, archived: 'all', limit: 100 }, expect.anything());
    expect(screen.getByRole('heading', { name: 'Conversations · DEMO' }).getAttribute('title')).toBe("Only this project's conversations are listed. Switch project to see others.");
    expect(item.textContent).not.toContain('DEMO');
    expect(screen.queryAllByText('Conversation b1')).toHaveLength(0);
    // Phones: the select carries the label and its options name no project.
    const mobile = document.querySelector('.as-sessions-mobile') as HTMLElement;
    expect(within(mobile).getByText('Conversations · DEMO')).toBeDefined();
    expect(within(mobile).getAllByRole('option').map((o) => o.textContent)).toEqual(['+ New conversation', 'Conversation a1']);
    await userEvent.click(item);
    expect(onSelect).toHaveBeenCalledWith('a1', A);
  });

  it('shows a skeleton, never the previous project\'s rows or a false empty state, while another project loads', async () => {
    show(DEMO);
    api.list.mockResolvedValueOnce([row('a1', DEMO)]);
    const view = render(list());
    await screen.findByRole('button', { name: /^Conversation a1/ });

    const other = deferred<AiConversationSummary[]>();
    api.list.mockReturnValueOnce(other.promise);
    show(OTHER);
    view.rerender(list());
    expect(screen.getByRole('heading', { name: 'Conversations · OTHER' })).toBeDefined();
    expect(screen.queryAllByText('Conversation a1')).toHaveLength(0);
    expect(screen.queryByText('No conversations in this project yet.')).toBeNull();
    expect(document.querySelector('.as-sessions .skel')).not.toBeNull();
    expect(api.list).toHaveBeenLastCalledWith({ project_id: B, archived: 'all', limit: 100 }, expect.anything());

    other.resolve([row('b1', OTHER)]);
    expect(await screen.findByRole('button', { name: /^Conversation b1/ })).toBeDefined();
    expect(screen.queryAllByText('Conversation a1')).toHaveLength(0);
  });

  it('shows the empty state for a project the user cannot see', async () => {
    show(OTHER);
    api.list.mockRejectedValue(new ApiError(404, 'not_found', 'Project not found'));
    render(list());
    expect(await screen.findByText('No conversations in this project yet.')).toBeDefined();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says when every conversation of the project is archived', async () => {
    show(DEMO);
    api.list.mockResolvedValue([row('a1', DEMO, true)]);
    render(list());
    expect(await screen.findByText('All conversations in this project are archived. They can still be read and restored.')).toBeDefined();
  });

  it('asks for a project instead of loading forever when there is none', async () => {
    show(null);
    render(list());
    expect(screen.getByText('Choose a project to see its conversations.')).toBeDefined();
    expect(screen.getByRole('heading', { name: 'Conversations' })).toBeDefined();
    expect(document.querySelector('.as-sessions .skel')).toBeNull();
    expect(api.list).not.toHaveBeenCalled();
  });
});

describe('SessionSwitcher', () => {
  it('lists the shown project under its label, without per-row codes', async () => {
    show(DEMO, 'a1');
    api.list.mockResolvedValue([row('a1', DEMO), row('a2', DEMO)]);
    const onSelect = vi.fn();
    render(<MemoryRouter><I18nProvider><SessionSwitcher title="Conversation a1" onSelect={onSelect} onNew={vi.fn()} /></I18nProvider></MemoryRouter>);
    await userEvent.click(screen.getByRole('button', { name: 'Switch conversation' }));
    const panel = await screen.findByRole('region', { name: 'Switch conversation' });
    const items = await within(panel).findByRole('list', { name: 'Conversations · DEMO' });
    const second = await within(items).findByRole('button', { name: /Conversation a2/ });
    expect(within(panel).getByText('Conversations · DEMO')).toBeDefined();
    expect(items.textContent).not.toContain('DEMO');
    expect(api.list).toHaveBeenCalledWith({ project_id: A, archived: 'all', limit: 100 }, expect.anything());
    await userEvent.click(second);
    expect(onSelect).toHaveBeenCalledWith('a2', A);
  });
});
