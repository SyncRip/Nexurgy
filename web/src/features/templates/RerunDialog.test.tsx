// @vitest-environment jsdom
// Template rerun (run page / part template runs, POST /runs/{id}/rerun): the same policy preview as the part workflow
// rerun, and the request carries the person's explicit choice only where the deployment offers one.

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FEATURE_NAMES, loadCapabilities, setCapabilitiesIdentity } from '../../api/capabilities';
import type { PolicyResolution } from '../../api/turbo';
import type { Capabilities, FeatureFlags, WorkflowRun } from '../../api/types';
import { I18nProvider } from '../../i18n/I18nProvider';
import { RerunDialog } from './RerunDialog';

const mocks = vi.hoisted(() => ({
  getCapabilities: vi.fn(),
  getPolicyResolution: vi.fn(),
  rerunRun: vi.fn(),
}));
vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getCapabilities: mocks.getCapabilities,
  getWorkflow: vi.fn().mockResolvedValue({ id: 'w1', can_manage: false, graph: { nodes: [], edges: [] }, policy: null, version: 1 }),
  listTemplateVersions: vi.fn().mockResolvedValue([{ id: 'v1', version_no: 1, status: 'published', published_at: '2026-10-01T00:00:00Z' }]),
  getTemplateVersion: vi.fn().mockResolvedValue({ id: 'v1', graph: { nodes: [], edges: [] }, input_schema: { inputs: [], overridable: {} }, policy: null }),
  listWorkflowNodeTypes: vi.fn().mockResolvedValue([]),
  listFiles: vi.fn().mockResolvedValue([]),
  listModelConfigs: vi.fn().mockResolvedValue([]),
  rerunRun: mocks.rerunRun,
}));
vi.mock('../../api/turbo', async (importOriginal) => ({ ...(await importOriginal<object>()), getPolicyResolution: mocks.getPolicyResolution }));

const RUN = {
  id: 'run-1',
  project_id: 'proj-1',
  workflow_id: 'w1',
  title: 'Quote run',
  purpose: '',
  task_id: null,
  task: null,
  execution_policy: 'standard',
  policy_source: 'project_default',
  template_version: { id: 'v1', version_no: 1, status: 'published', workflow_id: 'w1', name: 'Quote' },
  graph: { nodes: [], edges: [] },
} as unknown as WorkflowRun;

const turboNow: PolicyResolution = {
  execution_policy: 'turbo',
  policy_source: 'project_default',
  source_version: { type: 'run', id: RUN.id, label: RUN.title, execution_policy: 'standard' },
  project_default: 'turbo',
  upstream: null,
};

async function withChoice(enabled: boolean) {
  const features = Object.fromEntries(FEATURE_NAMES.map((name) => [name, name === 'turbo_choice' ? enabled : false])) as FeatureFlags;
  mocks.getCapabilities.mockResolvedValue({ features } as Capabilities);
  await loadCapabilities();
}

function renderDialog() {
  localStorage.setItem('partroute.lang', 'en');
  render(
    <I18nProvider>
      <RerunDialog run={RUN} onClose={() => {}} onStarted={() => {}} />
    </I18nProvider>,
  );
}

const dialogText = () => screen.getByRole('dialog').innerHTML.replace(/<[^>]+>/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ');

beforeEach(() => {
  vi.clearAllMocks();
  setCapabilitiesIdentity('template-rerun-test');
  mocks.getPolicyResolution.mockResolvedValue(turboNow);
  mocks.rerunRun.mockResolvedValue({ id: 'run-2' });
});
afterEach(() => setCapabilitiesIdentity(null));

describe('RerunDialog execution policy', () => {
  it('shows the original policy next to the one the rerun will use and sends no policy when choice is off', async () => {
    await withChoice(false);
    renderDialog();
    await waitFor(() => expect(dialogText()).toContain('This rerun Turbo Current project default'));
    expect(mocks.getPolicyResolution).toHaveBeenCalledWith('proj-1', { source_type: 'run', source_id: 'run-1' }, expect.anything());
    expect(dialogText()).toContain('Original run Standard');
    expect(dialogText()).toContain('This rerun will not use the original run’s Standard');
    await waitFor(() => expect(screen.getByRole('button', { name: /Start rerun/ })).toBeTruthy());
    await waitFor(() => expect(screen.getByText(/Inputs default to the versions this run used/)).toBeTruthy());
    await userEvent.setup().click(screen.getByRole('button', { name: /Start rerun/ }));
    await waitFor(() => expect(mocks.rerunRun).toHaveBeenCalled());
    expect(mocks.rerunRun.mock.calls[0][1]).not.toHaveProperty('execution_policy');
  });

  it('sends the policy the person picked when choice is on', async () => {
    await withChoice(true);
    const user = userEvent.setup();
    renderDialog();
    await waitFor(() => expect(dialogText()).toContain('Pick Standard above to keep the original policy.'));
    await waitFor(() => expect(screen.getByText(/Inputs default to the versions this run used/)).toBeTruthy());
    await user.click(screen.getByRole('radio', { name: /Standard/ }));
    await user.click(screen.getByRole('button', { name: /Start rerun/ }));
    await waitFor(() => expect(mocks.rerunRun).toHaveBeenCalled());
    expect(mocks.rerunRun.mock.calls[0][1]).toMatchObject({ template_version_id: 'v1', execution_policy: 'standard' });
  });
});
