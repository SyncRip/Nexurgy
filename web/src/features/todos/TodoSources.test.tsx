// @vitest-environment jsdom
// The `/todos` source `evaluation_mark` (scoring E4 step 16): its chip, its words in the reader's language, its link to
// the comparison panel, and an answer without it (the `evaluation` flag off) rendered as before. The source
// `routing_proposal` (routing R4, AC29): an administrator's item that belongs to no project renders its kind, in the
// reader's language, links to the proposal page and names no model.
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { TODO_SOURCES, todoHref, type TodoItem, type TodosOut } from '../../api/todos';
import { I18nProvider } from '../../i18n/I18nProvider';
import { TodoCard, TodosProvider } from './Todos';

const api = vi.hoisted(() => ({ listTodos: vi.fn() }));
vi.mock('../../api/todos', async (actual) => ({ ...(await actual<object>()), listTodos: api.listTodos }));
vi.mock('../../auth/AuthProvider', async (actual) => ({ ...(await actual<object>()), useUser: () => ({ id: 'u1' }) }));
vi.mock('../assistant/AssistantProvider', () => ({ useAssistant: () => ({ onOperationEvent: () => () => undefined }) }));

const base = {
  project: { id: 'p1', code: 'P-1', name: 'Bracket' }, created_at: '2026-11-23T08:00:00Z', updated_at: '2026-11-23T08:00:00Z',
  target_hash: null, allowed_actions: ['open'] as ['open'],
};
const question: TodoItem = {
  ...base, key: 'question:node:n1', source: 'question', source_id: 'node:n1', object: { type: 'run', id: 'r1', label: 'Run 1' },
  version: null, title: 'Which bore?', reason: { code: 'question', summary: 'One question waits', count: 1 },
  location: { href: '/runs/r1?node=n1' },
};
const compare: TodoItem = {
  ...base, key: 'evaluation_mark:operation:o1', source: 'evaluation_mark', source_id: 'operation:o1',
  object: { type: 'conversation', id: 'c1', label: 'Flange chat' }, version: { type: 'ai_operation', id: 'o1', label: null },
  title: 'Compare results', reason: { code: 'compare_results', summary: 'Compare results', count: 2 },
  location: { href: '/assistant/c1?operation=o1&compare=1', conversation_id: 'c1', operation_id: 'o1' },
};
const proposal: TodoItem = {
  key: 'routing_proposal:p1', source: 'routing_proposal', source_id: 'p1', project: null,
  object: { type: 'routing_kind', id: 'part_model', label: 'part_model' }, version: { type: 'routing_proposal', id: 'p1', label: null },
  title: 'Model proposal', reason: { code: 'change', summary: 'Model proposal', count: 1 },
  created_at: '2026-11-23T09:00:00Z', updated_at: '2026-11-23T09:00:00Z', target_hash: null, allowed_actions: ['open'],
  location: { href: '/settings?section=evaluation&view=proposals&proposal=p1', proposal_id: 'p1' },
};
const page = (items: TodoItem[], counts: Partial<TodosOut['counts']>): TodosOut => ({
  items, total: items.length, next_cursor: null, as_of: '2026-11-23T08:00:00Z',
  counts: { engineering_approval: 0, agent_confirmation: 0, question: 0, spec_question: 0, turbo_assumption: 0, ...counts },
});

const mount = (lang = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<MemoryRouter initialEntries={['/home']}><I18nProvider><TodosProvider><TodoCard /></TodosProvider></I18nProvider></MemoryRouter>);
};

beforeEach(() => { vi.clearAllMocks(); });

describe('/todos source evaluation_mark', () => {
  it('is a known source whose count may be absent', () => {
    expect(TODO_SOURCES).toContain('evaluation_mark');
    const off = page([question], { question: 1 });
    expect('evaluation_mark' in off.counts).toBe(false);
    expect(off.counts.evaluation_mark ?? 0).toBe(0);
  });

  it('shows the comparison with its chip and the number waiting, and links to the panel of the request', async () => {
    api.listTodos.mockResolvedValue(page([compare, question], { question: 1, evaluation_mark: 1 }));
    mount();
    const link = (await screen.findByText('Compare results')).closest('a')!;
    expect(link.getAttribute('href')).toBe('/assistant/c1?operation=o1&compare=1');
    expect(todoHref(compare)).toBe('/assistant/c1?operation=o1&compare=1');
    const row = within(link);
    expect(row.getByText('Comparison')).toBeTruthy();
    expect(row.getByText('2 parts wait for your mark')).toBeTruthy();
    expect(row.getByText('P-1 · Flange chat')).toBeTruthy();
    // the server's fixed English reason is not repeated under the title
    expect(row.getAllByText('Compare results')).toHaveLength(1);
  });

  it('reads in Chinese', async () => {
    api.listTodos.mockResolvedValue(page([{ ...compare, reason: { ...compare.reason, count: 1 } }], { evaluation_mark: 1 }));
    mount('zh');
    const link = (await screen.findByText('比较结果')).closest('a')!;
    expect(within(link).getByText('结果比较')).toBeTruthy();
    expect(within(link).getByText('1 个零件的结果等待你评价')).toBeTruthy();
  });

  it('with the flag off (no item, no count) renders the other sources as before', async () => {
    api.listTodos.mockResolvedValue(page([question], { question: 1 }));
    const { container } = mount();
    const link = (await screen.findByText('Which bore?')).closest('a')!;
    expect(link.getAttribute('href')).toBe('/runs/r1?node=n1');
    expect(within(link).getByText('One question waits')).toBeTruthy();
    expect(container.textContent).not.toMatch(/Compar/);
  });
});

describe('/todos source routing_proposal (routing R4, AC29)', () => {
  it('is a known source whose count may be absent', () => {
    expect(TODO_SOURCES).toContain('routing_proposal');
    const member = page([question], { question: 1 });
    expect('routing_proposal' in member.counts).toBe(false);
    expect(member.counts.routing_proposal ?? 0).toBe(0);
  });

  it('renders an item without a project by its kind, links to the proposal and names no model', async () => {
    api.listTodos.mockResolvedValue(page([proposal, question], { question: 1, routing_proposal: 1 }));
    const { container } = mount();
    const link = (await screen.findByText('Model proposal')).closest('a')!;
    expect(link.getAttribute('href')).toBe('/settings?section=evaluation&view=proposals&proposal=p1');
    const row = within(link);
    expect(row.getByText('Model routing')).toBeTruthy();
    expect(row.getByText('Part model')).toBeTruthy();  // the kind's label where a project's code would be
    expect(row.getByText('A model leads the rankings of this kind and is proposed as its first model.')).toBeTruthy();
    expect(row.getAllByText('Model proposal')).toHaveLength(1);
    // the other items keep their project
    expect(within((await screen.findByText('Which bore?')).closest('a')!).getByText('P-1 · Run 1')).toBeTruthy();
    expect(container.textContent).not.toMatch(/gpt|gemini|Alpha/i);
  });

  it('words a return and reads in Chinese', async () => {
    api.listTodos.mockResolvedValue(page([{ ...proposal, reason: { ...proposal.reason, code: 'return' } }], { routing_proposal: 1 }));
    mount('zh');
    const link = (await screen.findByText('模型提议')).closest('a')!;
    expect(within(link).getByText('模型路由')).toBeTruthy();
    expect(within(link).getByText('此类型原来的首选模型再次领先，提议将其恢复为首选。')).toBeTruthy();
  });
});
