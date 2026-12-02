// @vitest-environment jsdom
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FEATURE_NAMES, loadCapabilities, setCapabilitiesIdentity } from '../api/capabilities';
import { ApiError } from '../api/client';
import type { Capabilities, FeatureName, Project } from '../api/types';
import { ToastProvider } from '../components/ui/Toast';
import { I18nProvider } from '../i18n/I18nProvider';
import Projects from './Projects';

const mocks = vi.hoisted(() => ({
  listProjects: vi.fn(),
  createProject: vi.fn(),
  archiveProject: vi.fn(),
  getCapabilities: vi.fn(),
  createProjectWithStages: vi.fn(),
  reloadProjects: vi.fn(),
}));

vi.mock('../api/endpoints', () => ({
  listProjects: mocks.listProjects,
  createProject: mocks.createProject,
  archiveProject: mocks.archiveProject,
  getCapabilities: mocks.getCapabilities,
}));
vi.mock('../api/stages', () => ({ createProjectWithStages: mocks.createProjectWithStages }));
vi.mock('../components/shell/CurrentProject', () => ({
  useCurrentProject: () => ({ projectId: null, reloadProjects: mocks.reloadProjects }),
}));
vi.mock('../components/shell/ShellContext', () => ({ useCrumbs: () => {}, useHideProjectSwitcher: () => {} }));

const EXISTING = '11111111-1111-4111-8111-111111111111';
const CREATED = '22222222-2222-4222-8222-222222222222';

const project = (over: Partial<Project> = {}): Project => ({
  id: EXISTING, code: 'OLD1', name: 'Existing', description: '', status: 'active', created_at: '2026-11-01T08:00:00Z',
  updated_at: '2026-11-01T08:00:00Z', archived_at: null, my_role: 'owner', part_count: 2, ...over,
});

/** A complete feature map (a missing map means a legacy server with every switch on). */
const capabilities = async (on: FeatureName[] = []) => {
  const features = Object.fromEntries(FEATURE_NAMES.map((name) => [name, on.includes(name)]));
  mocks.getCapabilities.mockResolvedValue({ features } as unknown as Capabilities);
  setCapabilitiesIdentity('projects-user');
  await loadCapabilities();
};

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="location">{`${location.pathname}${location.search}`}</output>;
}

const location = () => screen.getByTestId('location').textContent;

const renderProjects = async () => {
  localStorage.setItem('partroute.lang', 'en');
  render(
    <MemoryRouter initialEntries={['/projects']}>
      <I18nProvider>
        <ToastProvider>
          <Projects />
          <LocationProbe />
        </ToastProvider>
      </I18nProvider>
    </MemoryRouter>,
  );
  await screen.findByText('OLD1');
};

const fillAndCreate = async () => {
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: 'New project' }));
  const dialog = await screen.findByRole('dialog', { name: 'New project' });
  await user.type(screen.getByLabelText('Project code'), 'NEW1');
  await user.type(screen.getByLabelText('Name'), 'New bracket');
  await user.click(screen.getByRole('button', { name: 'Create' }));
  return { user, dialog };
};

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.removeItem('partroute.projects.view');
  mocks.listProjects.mockResolvedValue([project()]);
  const created = project({ id: CREATED, code: 'NEW1', name: 'New bracket', part_count: 0 });
  mocks.createProject.mockResolvedValue(created);
  mocks.createProjectWithStages.mockResolvedValue(created);
});
afterEach(() => setCapabilitiesIdentity(null));

describe('creating a project', () => {
  it('opens the new project on the Workbench, reloads the shell list and confirms', async () => {
    await capabilities();
    await renderProjects();
    await fillAndCreate();
    await waitFor(() => expect(location()).toBe(`/home?project=${CREATED}`));
    expect(mocks.createProject).toHaveBeenCalledWith({ code: 'NEW1', name: 'New bracket', description: '' });
    expect(mocks.createProjectWithStages).not.toHaveBeenCalled();
    expect(mocks.reloadProjects).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('Project NEW1 created')).toBeTruthy();
    // The toast is a non-modal dialog of its own; the create dialog is the named one.
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'New project' })).toBeNull());
  });

  it('lands on the Workbench when the task board is on', async () => {
    await capabilities(['tasks']);
    await renderProjects();
    await fillAndCreate();
    await waitFor(() => expect(location()).toBe(`/home?project=${CREATED}`));
    expect(mocks.createProject).toHaveBeenCalledTimes(1);
  });

  it('creates with the stage list when stages are on and lands the same way', async () => {
    await capabilities(['stages']);
    await renderProjects();
    await fillAndCreate();
    await waitFor(() => expect(location()).toBe(`/home?project=${CREATED}`));
    expect(mocks.createProjectWithStages).toHaveBeenCalledWith(expect.objectContaining({ code: 'NEW1', name: 'New bracket', lang: 'en', stage_template: 'default' }));
    expect(mocks.createProject).not.toHaveBeenCalled();
    expect(mocks.reloadProjects).toHaveBeenCalledTimes(1);
  });

  it('keeps the dialog open and stays on the list when the code is taken', async () => {
    mocks.createProject.mockRejectedValue(new ApiError(409, 'project_code_taken', 'taken'));
    await capabilities();
    await renderProjects();
    const { dialog } = await fillAndCreate();
    expect(await screen.findByText('That project code is already used.')).toBeTruthy();
    expect(dialog.isConnected).toBe(true);
    expect(location()).toBe('/projects');
    expect(mocks.reloadProjects).not.toHaveBeenCalled();
  });
});

describe('opening an existing project', () => {
  it('goes to its Workbench from a card click', async () => {
    await capabilities(['tasks']);
    await renderProjects();
    await userEvent.setup().click(screen.getByRole('article', { name: 'OLD1 Existing' }));
    expect(location()).toBe(`/home?project=${EXISTING}`);
  });

  it('goes to its Workbench on Enter in a table row', async () => {
    localStorage.setItem('partroute.projects.view', 'table');
    await capabilities();
    await renderProjects();
    const row = screen.getByText('OLD1').closest('tr');
    expect(row).toBeTruthy();
    row!.focus();
    await userEvent.setup().keyboard('{Enter}');
    expect(location()).toBe(`/home?project=${EXISTING}`);
  });

  it('opens an archived project on its read-only Parts area, which names it; an active one still on its Workbench', async () => {
    // The shell's project list leaves archived projects out, so the Workbench could not name this one.
    const ARCHIVED = '33333333-3333-4333-8333-333333333333';
    mocks.listProjects.mockImplementation(async (f: { include_archived?: boolean }) => [
      project(),
      ...(f.include_archived ? [project({ id: ARCHIVED, code: 'ARC1', name: 'Shelved', status: 'archived', archived_at: '2026-11-10T08:00:00Z' })] : []),
    ]);
    await capabilities();
    await renderProjects();
    const user = userEvent.setup();
    await user.click(screen.getByRole('checkbox', { name: 'Show archived' }));
    await user.click(await screen.findByRole('article', { name: 'ARC1 Shelved' }));
    expect(location()).toBe(`/parts?project=${ARCHIVED}`);

    await user.click(screen.getByRole('article', { name: 'OLD1 Existing' }));
    expect(location()).toBe(`/home?project=${EXISTING}`);
  });
});
