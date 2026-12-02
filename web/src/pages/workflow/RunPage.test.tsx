// Run page section order: the run's status, its pending actions, the stages and the execution timeline come before
// the frozen inputs / output assets, the result and drawing previews and the AI call ledger.

import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { RunProgress } from '../../api/progress';
import type { WorkflowRun } from '../../api/types';
import { ToastProvider } from '../../components/ui/Toast';
import { run as progressRun, stage, unit } from '../../features/progress/test-fixtures';
import { I18nProvider } from '../../i18n/I18nProvider';
import { progressEn } from '../../i18n/messages/progress.en';
import RunPage from './RunPage';

const live = vi.hoisted(() => ({ progressError: null as unknown }));
afterEach(() => { live.progressError = null; });

vi.mock('../../features/workflow/run/useLiveRun', () => ({
  useLiveRun: () => ({
    run: RUN, progress: PROGRESS, progressError: live.progressError, error: null,
    mode: 'live', reload: () => {}, setRun: () => {}, lastUpdate: null,
  }),
}));
vi.mock('../../components/shell/ShellContext', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useCrumbs: () => {},
  useShellProject: () => {},
}));
vi.mock('../../features/assistant/AssistantProvider', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useAssistant: () => ({ addContext: vi.fn() }),
  useAssistantPageContext: () => {},
}));
vi.mock('../../api/capabilities', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useFeature: () => true,
}));
vi.mock('../../features/workflow/run/RunCanvas', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  RunCanvas: () => <div className="test-canvas" />,
}));
vi.mock('../../features/workflow/run/Timeline', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  Timeline: () => <ol className="test-timeline" />,
}));
vi.mock('../../features/workflow/run/NodeDrawer', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  NodeDrawer: () => <aside className="test-drawer" />,
}));
vi.mock('../../features/workflow/run/Review', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ReviewPanel: () => <div className="test-review" />,
}));
vi.mock('../../features/progress/ProgressTimeline', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ProgressTimeline: () => <section className="test-execution" />,
}));
vi.mock('../../features/progress/ProgressResults', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ProgressResults: () => <section className="test-results" />,
}));
vi.mock('../../features/templates/RunContext', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  RunIoPanels: () => <div className="test-io" />,
}));
vi.mock('../../features/cad/AiCallLedger', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  AiCallLedger: () => <details className="test-ledger" />,
}));
vi.mock('../../features/templates/SaveRunTemplateAction', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  SaveRunTemplateAction: () => null,
}));

const AT = '2026-11-17T09:00:00Z';
const RUN = {
  id: 'run-1',
  project_id: 'proj-1',
  part_id: null,
  workflow_id: 'w1',
  workflow_version: 1,
  origin: 'workflow',
  title: 'Bracket run',
  status: 'waiting',
  cancel_requested: false,
  node_counts: { succeeded: 1, waiting_human: 1 },
  created_at: AT,
  started_at: AT,
  finished_at: null,
  updated_at: AT,
  graph: {
    nodes: [
      { id: 'n1', type: 'model_3d', position: { x: 0, y: 0 }, params: {} },
      { id: 'n2', type: 'approval', position: { x: 300, y: 0 }, params: {} },
    ],
    edges: [],
    groups: [],
  },
  nodes: [
    { id: 'nr1', node_id: 'n1', node_type: 'model_3d', status: 'succeeded', attempt: 1, max_attempts: 1, inputs: {}, outputs: {}, error: null, steps: [], started_at: AT, finished_at: AT, updated_at: AT },
    {
      id: 'nr2', node_id: 'n2', node_type: 'approval', status: 'waiting_human', attempt: 1, max_attempts: 1, inputs: {}, outputs: {}, error: null, steps: [],
      started_at: AT, finished_at: null, updated_at: AT, review: { kind: 'approval', can_decide: true },
    },
  ],
  error: null,
  input_bindings: [],
  outputs: [],
} as unknown as WorkflowRun;
const PROGRESS: RunProgress = { ...progressRun('running', [stage('n1', 'succeeded', [unit('part:bracket', 'built')])]), run_id: 'run-1' };

function page() {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/runs/run-1?node=n1']}>
      <I18nProvider>
        <ToastProvider>
          <Routes>
            <Route path="/runs/:runId" element={<RunPage />} />
          </Routes>
        </ToastProvider>
      </I18nProvider>
    </MemoryRouter>,
  );
}

/** Position of the first element whose class list holds `cls`. */
function at(html: string, cls: string): number {
  const m = new RegExp(`class="(?:[^"]*\\s)?${cls}(?=[\\s"])`).exec(html);
  expect(m, cls).not.toBeNull();
  return m!.index;
}

function expectOrder(positions: [string, number][]) {
  for (let i = 1; i < positions.length; i++) {
    expect(positions[i][1], `${positions[i - 1][0]} before ${positions[i][0]}`).toBeGreaterThan(positions[i - 1][1]);
  }
}

describe('RunPage section order', () => {
  it('shows status, pending actions, stages and execution before inputs / outputs, previews and AI calls', () => {
    const html = page();
    const marks = ['wf-run-head', 'wf-pending', 'wf-run-toolbar', 'wf-run-body', 'test-timeline', 'test-drawer', 'test-execution', 'test-io', 'test-results', 'test-ledger'];
    expectOrder(marks.map((cls) => [cls, at(html, cls)]));
    expect(html).not.toContain(progressEn['prog.loadError']);
  });

  it('puts the execution load-error note with the execution timeline, after the stages and before inputs / outputs', () => {
    live.progressError = new Error('progress unavailable');
    const html = page();
    const note = html.indexOf(progressEn['prog.loadError']);
    expect(note).toBeGreaterThan(-1);
    expectOrder([
      ['wf-run-body', at(html, 'wf-run-body')],
      ['test-drawer', at(html, 'test-drawer')],
      ['prog.loadError', note],
      ['test-execution', at(html, 'test-execution')],
      ['test-io', at(html, 'test-io')],
    ]);
  });
});
