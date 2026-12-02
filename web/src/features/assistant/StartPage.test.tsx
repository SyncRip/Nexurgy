// @vitest-environment jsdom
// The start page names the shown project read-only when a current project exists (switching happens in the top bar
// or the area's scope picker), keeps the selector only without one, and lists recents of its own project only.
// 11-27-ux-first-minutes F1 / F2 (AC25, AC26): the scope statement (two lines, this server's stages read only once
// opened, a dismissal remembered per browser, storage that throws) and the examples by input type (fill, never send).
import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationSummary, AiScopeStatement } from '../../api/assistant';
import { en } from '../../i18n/en';
import { I18nProvider } from '../../i18n/I18nProvider';
import { zh } from '../../i18n/zh';
import type { ComposerPrefill } from './Composer';
import { START_EXAMPLES } from './StartExamples';
import { SCOPE_DISMISSED_KEY, StartPage } from './StartPage';

const api = vi.hoisted(() => ({ list: vi.fn(), projects: vi.fn(), scope: vi.fn(), send: vi.fn() }));
vi.mock('../../api/assistant', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/assistant')>(),
  listAiConversations: api.list,
  getAiScopeStatement: api.scope,
  sendAiMessage: api.send,
}));
vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/endpoints')>(),
  listProjects: api.projects,
}));
const state = vi.hoisted(() => ({ session: {} as Record<string, unknown>, current: null as unknown, prefills: [] as unknown[] }));
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => state.session }));
vi.mock('../../components/shell/CurrentProject', () => ({ useOptionalCurrentProject: () => state.current }));
vi.mock('./Composer', () => ({ Composer: ({ projectId, prefill }: { projectId: string; prefill?: unknown }) => {
  state.prefills.push(prefill ?? null);
  return <output data-testid="composer">{projectId}</output>;
} }));

const A = '0000000a-0000-4000-8000-00000000000a';
const B = '0000000b-0000-4000-8000-00000000000b';
const DEMO = { id: A, code: 'DEMO', name: 'Demo project' };
const OTHER = { id: B, code: 'OTHER', name: 'Other project' };
const TIME = '2026-11-17T00:00:00Z';

function row(id: string, project: typeof DEMO): AiConversationSummary {
  return { id, title: `Conversation ${id}`, project, task: null, archived: false, last_activity_at: TIME, message_count: 1, active_operations: 0, last_status: null };
}
function show(project: typeof DEMO, current: boolean) {
  state.session = { startProjectId: project.id, project, startTaskId: null, listRevision: 0, setStartProjectId: vi.fn() };
  state.current = current ? { projectId: project.id, projects: [DEMO, OTHER] } : null;
}
const page = () => <I18nProvider><StartPage onSelect={vi.fn()} /></I18nProvider>;

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  state.prefills = [];
  api.projects.mockResolvedValue([]);
});

describe('StartPage project', () => {
  it('shows the current project read-only, without a selector or a project request', async () => {
    show(DEMO, true);
    api.list.mockResolvedValue([row('a1', DEMO), row('b1', OTHER)]);
    render(page());
    expect(await screen.findByRole('button', { name: /Conversation a1/ })).toBeDefined();
    expect(screen.getByTitle('DEMO · Demo project').textContent).toBe('DEMO · Demo project');
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(api.projects).not.toHaveBeenCalled();
    expect(screen.getByTestId('composer').textContent).toBe(A);
    // A row of another project in the answer is never shown.
    expect(screen.queryByText('Conversation b1')).toBeNull();
    expect(api.list).toHaveBeenCalledWith({ project_id: A, archived: 'false', limit: 5 }, expect.anything());
  });

  it('keeps the selector when there is no current project', async () => {
    show(DEMO, false);
    api.projects.mockResolvedValue([{ ...DEMO, archived_at: null }]);
    api.list.mockResolvedValue([]);
    render(page());
    const select = await screen.findByRole('combobox', { name: 'Project' });
    expect(api.projects).toHaveBeenCalledTimes(1);
    expect(select).toBeDefined();
  });

  it('never shows the previous project\'s recents while the next project\'s recents load', async () => {
    show(DEMO, true);
    api.list.mockResolvedValueOnce([row('a1', DEMO)]);
    const view = render(page());
    await screen.findByRole('button', { name: /Conversation a1/ });

    api.list.mockReturnValueOnce(new Promise(() => {}));
    show(OTHER, true);
    view.rerender(page());
    expect(screen.getByTitle('OTHER · Other project')).toBeDefined();
    expect(screen.queryByText('Conversation a1')).toBeNull();
    expect(api.list).toHaveBeenLastCalledWith({ project_id: B, archived: 'false', limit: 5 }, expect.anything());
  });

  it('says "Loading" for a current project missing from a list that is still reloading, and "not in your list" after', () => {
    // A project just created: the shell's previous list lacks it until the reload finishes.
    const N = '0000000c-0000-4000-8000-00000000000c';
    state.session = { startProjectId: N, project: null, startTaskId: null, listRevision: 0, setStartProjectId: vi.fn() };
    api.list.mockReturnValue(new Promise(() => {}));
    state.current = { projectId: N, projects: [DEMO, OTHER], projectsLoading: true };
    const view = render(page());
    expect(screen.getByText('Loading…')).toBeDefined();
    expect(screen.queryByText('This project is not in your list (archived or no access).')).toBeNull();

    state.current = { projectId: N, projects: [DEMO, OTHER], projectsLoading: false };
    view.rerender(page());
    expect(screen.getByText('This project is not in your list (archived or no access).')).toBeDefined();
  });
});

const STAGES: AiScopeStatement = { version: 'pipeline_registry@1', stages: [
  { stage: 'read', state: 'available', formats: { dwg: 'unavailable' } },
  { stage: 'assembly', state: 'unavailable', formats: {} },
  { stage: 'later_stage', state: 'unknown', formats: {} },
] };
const statement = (label: string = en['fm.scope.label']) => screen.queryByRole('region', { name: label });

describe('StartPage scope statement (F1, AC25)', () => {
  it('shows what it builds today and what not, in English and Chinese', () => {
    show(DEMO, true);
    api.list.mockResolvedValue([]);
    const view = render(page());
    const region = statement();
    expect(region?.querySelectorAll('.fm-scope-lines > p').length).toBe(2);
    expect(region?.textContent).toContain(en['fm.scope.builds']);
    expect(region?.textContent).toContain(en['fm.scope.limits']);
    view.unmount();

    localStorage.setItem('partroute.lang', 'zh');
    render(page());
    expect(statement(zh['fm.scope.label'])?.textContent).toContain(zh['fm.scope.builds']);
    expect(statement(zh['fm.scope.label'])?.textContent).toContain(zh['fm.scope.limits']);
  });

  it("reads this server's stages only when the details are opened, each with its live state", async () => {
    show(DEMO, true);
    api.list.mockResolvedValue([]);
    api.scope.mockResolvedValue(STAGES);
    render(page());
    const details = statement()!.querySelector('details')!;
    expect(details.open).toBe(false);
    expect(api.scope).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText(en['fm.scope.details']));
    expect(await screen.findByText(en['fm.scope.stage.read'])).toBeDefined();
    expect(api.scope).toHaveBeenCalledTimes(1);
    const row = (stage: string) => details.querySelector(`li[data-stage="${stage}"]`)!;
    expect(row('read').getAttribute('data-state')).toBe('available');
    expect(row('read').textContent).toContain('available');
    expect(row('read').querySelector('[data-format="dwg"]')!.textContent).toBe('DWG: unavailable now');
    expect(row('assembly').textContent).toBe(`${en['fm.scope.stage.assembly']}unavailable now`);
    // A stage this page has no words for keeps its server name; its state still shows.
    expect(row('later_stage').textContent).toBe('later_stagenot confirmed');
  });

  it('remembers a dismissal in this browser', () => {
    show(DEMO, true);
    api.list.mockResolvedValue([]);
    const view = render(page());
    fireEvent.click(screen.getByRole('button', { name: en['fm.scope.dismiss'] }));
    expect(statement()).toBeNull();
    expect(localStorage.getItem(SCOPE_DISMISSED_KEY)).toBe('1');
    view.unmount();

    render(page());
    expect(statement()).toBeNull();
    expect(screen.getByTestId('composer')).toBeDefined();
    expect(api.scope).not.toHaveBeenCalled();
  });

  it('shows and dismisses the statement when storage throws', () => {
    const blocked = () => { throw new Error('storage blocked'); };
    const get = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked);
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked);
    try {
      show(DEMO, true);
      api.list.mockResolvedValue([]);
      render(page());
      expect(statement()?.textContent).toContain(en['fm.scope.builds']);
      fireEvent.click(screen.getByRole('button', { name: en['fm.scope.dismiss'] }));
      expect(statement()).toBeNull();
      expect(set).toHaveBeenCalledWith(SCOPE_DISMISSED_KEY, '1');
    } finally {
      get.mockRestore();
      set.mockRestore();
    }
  });
});

describe('StartPage examples by input type (F2, AC26)', () => {
  const examples = () => screen.getByRole('region', { name: en['fm.examples.title'] });
  const filled = () => examples().querySelector('[role="status"]')!;
  const lastPrefill = () => state.prefills[state.prefills.length - 1] as ComposerPrefill | null;

  it('shows five cards, each saying which file to attach', () => {
    show(DEMO, true);
    api.list.mockResolvedValue([]);
    render(page());
    const cards = [...examples().querySelectorAll<HTMLButtonElement>('button.fm-example')];
    expect(cards.map((c) => c.dataset.example)).toEqual(['text', 'image', 'pdf', 'cad', 'step']);
    expect(START_EXAMPLES.map((e) => e.kind)).toEqual(['text', 'image', 'pdf', 'cad', 'step']);
    expect(cards[0].textContent).toContain(en['fm.examples.text.attach']);
    for (const [i, e] of START_EXAMPLES.entries()) {
      expect(cards[i].textContent).toContain(en[`fm.examples.${e.kind}.prompt`]);
      if (e.file) expect(cards[i].textContent).toContain(e.file);
    }
    expect(cards[3].textContent).toContain('samples/cad/2d-drawings/');
    expect(cards[4].textContent).toContain('plate-bracket/truth.step');
  });

  it('fills the composer on a click (again on a second click), says the file, and never sends', () => {
    show(DEMO, true);
    api.list.mockResolvedValue([]);
    render(page());
    expect(lastPrefill()).toBeNull();
    const card = (kind: string) => examples().querySelector<HTMLButtonElement>(`[data-example="${kind}"]`)!;

    act(() => card('pdf').click());
    expect(lastPrefill()).toEqual({ text: en['fm.examples.pdf.prompt'], nonce: 1 });
    expect(card('pdf').getAttribute('aria-pressed')).toBe('true');
    expect(filled().textContent)
      .toBe('Filled in: PDF drawing. Attach validation/autonomous-pdf/cases/plate-bracket/drawing.pdf.');

    act(() => card('pdf').click());
    expect(lastPrefill()).toEqual({ text: en['fm.examples.pdf.prompt'], nonce: 2 });

    act(() => card('text').click());
    expect(lastPrefill()).toEqual({ text: en['fm.examples.text.prompt'], nonce: 3 });
    expect(card('pdf').getAttribute('aria-pressed')).toBe('false');
    expect(filled().textContent).toBe('Filled in: Text. Nothing to attach.');
    expect(api.send).not.toHaveBeenCalled();
  });

  it('fills the Chinese example in Chinese', () => {
    localStorage.setItem('partroute.lang', 'zh');
    show(DEMO, true);
    api.list.mockResolvedValue([]);
    render(page());
    const region = screen.getByRole('region', { name: zh['fm.examples.title'] });
    act(() => region.querySelector<HTMLButtonElement>('[data-example="step"]')!.click());
    expect(lastPrefill()?.text).toBe(zh['fm.examples.step.prompt']);
    expect(region.querySelector('[role="status"]')!.textContent).toBe('已填入：修改 STEP。附上 validation/autonomous-pdf/cases/plate-bracket/truth.step。');
    expect(api.send).not.toHaveBeenCalled();
  });

  it('shows no examples without a project (there is no input to fill)', () => {
    state.session = { startProjectId: null, project: null, startTaskId: null, listRevision: 0, setStartProjectId: vi.fn() };
    state.current = null;
    render(page());
    expect(screen.queryByRole('region', { name: en['fm.examples.title'] })).toBeNull();
    expect(statement()).not.toBeNull();
  });
});
