// @vitest-environment jsdom
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadCapabilities, setCapabilitiesIdentity } from '../../api/capabilities';
import type { CadToolCatalog, CadToolInfo, CadToolsSnapshot } from '../../api/cadTools';
import type { Capabilities, Project } from '../../api/types';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ProjectSettings } from './ProjectSettings';

const mocks = vi.hoisted(() => ({ getProject: vi.fn(), updateProject: vi.fn(), getCapabilities: vi.fn(), getCadTools: vi.fn() }));
vi.mock('../../api/endpoints', () => ({ getProject: mocks.getProject, updateProject: mocks.updateProject, getCapabilities: mocks.getCapabilities }));
vi.mock('../../api/cadTools', async (original) => ({ ...(await original<typeof import('../../api/cadTools')>()), getCadTools: mocks.getCadTools }));
vi.mock('../../components/shell/CurrentProject', () => ({ useCurrentProject: () => ({ projectId: 'p1', reloadProjects: vi.fn() }) }));
vi.mock('../../pages/project/MembersTab', () => ({ MembersTab: () => null }));

const project = (over: Partial<Project> = {}): Project => ({
  id: 'p1', code: 'DEMO', name: 'Demo', description: '', status: 'active', created_at: '', updated_at: '', archived_at: null,
  my_role: 'owner', part_count: 1, default_execution_policy: 'standard', auto_color: null, auto_color_effective: true, version: 3, ...over,
});

const renderSettings = async () => {
  localStorage.setItem('partroute.lang', 'en');
  render(<I18nProvider><ProjectSettings /></I18nProvider>);
  return screen.findByRole('switch', { name: /Automatic coloring · On \(default\)/ });
};

// A server from before the appearance switch: no `features.appearance`, so appearance stays writable.
const capabilities = async (features?: Record<string, boolean>) => {
  mocks.getCapabilities.mockResolvedValue({ features } as Capabilities);
  setCapabilitiesIdentity('settings-user');
  await loadCapabilities();
};

beforeEach(async () => {
  vi.clearAllMocks();
  await capabilities();
});
afterEach(() => setCapabilitiesIdentity(null));

describe('project auto-color switch', () => {
  it('sends auto_color with the expected version, and is read-only without manage', async () => {
    mocks.getProject.mockResolvedValue(project());
    mocks.updateProject.mockResolvedValue(project({ auto_color: false, auto_color_effective: false, version: 4 }));
    const user = userEvent.setup();
    await user.click(await renderSettings());
    expect(mocks.updateProject).toHaveBeenCalledWith('p1', { auto_color: false, expected_version: 3 });
    await waitFor(() => expect(screen.getByRole('switch', { name: /Automatic coloring · Off/ })).toHaveProperty('checked', false));
    // No cad_tools (the server's CAD tools feature is off): no CAD tools section, no tool table request.
    expect(screen.queryByRole('combobox', { name: 'Preferred CAD tool' })).toBeNull();
    expect(mocks.getCadTools).not.toHaveBeenCalled();
  });

  it('is disabled for members who cannot manage the project', async () => {
    mocks.getProject.mockResolvedValue(project({ my_role: 'designer' }));
    expect(await renderSettings()).toHaveProperty('disabled', true);
  });

  it('is not offered when the server has appearance turned off', async () => {
    setCapabilitiesIdentity(null);
    await capabilities({ collaboration: true, tasks: true, stages: true, process_modules: true, template_library: true, turbo_choice: true, model_choice: true, appearance: false });
    mocks.getProject.mockResolvedValue(project());
    localStorage.setItem('partroute.lang', 'en');
    render(<I18nProvider><ProjectSettings /></I18nProvider>);
    await screen.findByRole('switch', { name: /Turbo/ });
    expect(screen.queryByRole('switch', { name: /Automatic coloring/ })).toBeNull();
  });
});

const tool = (id: CadToolInfo['id'], reason: CadToolInfo['reason'] = null): CadToolInfo =>
  ({ id, label: id, available: !reason, reason, versions: {}, capabilities: {} });
const catalog = (): CadToolCatalog => ({
  checked_at: '', api: { profile: {}, runtime: {}, problems: [] },
  tools: [tool('cadquery'), tool('build123d'), tool('ocp', { code: 'env_missing', detail: 'var/engine-envs/ocp/bin/python is not installed' }), tool('simplecadapi')],
});
const policy = (over: Partial<CadToolsSnapshot> = {}): CadToolsSnapshot =>
  ({ v: 2, preferred_tool: 'auto', allowed_tools: ['cadquery', 'build123d', 'ocp', 'simplecadapi'], source: 'project', ...over });

describe('project CAD tool policy', () => {
  const renderTools = async (cad_tools: CadToolsSnapshot) => {
    mocks.getProject.mockResolvedValue(project({ cad_tools }));
    mocks.getCadTools.mockResolvedValue(catalog());
    localStorage.setItem('partroute.lang', 'en');
    render(<I18nProvider><ProjectSettings /></I18nProvider>);
    const preferred = await screen.findByRole('combobox', { name: 'Preferred CAD tool' });
    await waitFor(() => expect(preferred).toHaveProperty('disabled', false));
    return preferred;
  };

  it('saves the preferred and allowed tools with the expected version, says preference vs hard limit, and shows unavailable reasons', async () => {
    const preferred = await renderTools(policy());
    expect(screen.getByText(/it is a preference, not a lock\. Allowed tools are a hard limit/)).toBeTruthy();
    expect(screen.getByRole('option', { name: 'OCP 7.9 — unavailable: runtime environment not installed' })).toHaveProperty('disabled', true);
    expect(screen.getByText('unavailable: runtime environment not installed · var/engine-envs/ocp/bin/python is not installed')).toBeTruthy();
    expect(screen.queryByRole('combobox', { name: /generation|refinement/i })).toBeNull();
    mocks.updateProject.mockResolvedValue(project({ cad_tools: policy({ preferred_tool: 'build123d' }), version: 4 }));
    const user = userEvent.setup();
    await user.selectOptions(preferred, 'build123d');
    expect(mocks.updateProject).toHaveBeenLastCalledWith('p1', { cad_tools: { preferred_tool: 'build123d', allowed_tools: ['cadquery', 'build123d', 'ocp', 'simplecadapi'] }, expected_version: 3 });
    await waitFor(() => expect(preferred).toHaveProperty('value', 'build123d'));
    // Disallowing the preferred tool sends Auto with it (the server rejects a preferred tool that is not allowed).
    mocks.updateProject.mockResolvedValue(project({ cad_tools: policy({ allowed_tools: ['cadquery', 'ocp', 'simplecadapi'] }), version: 5 }));
    await user.click(screen.getByRole('checkbox', { name: 'Build123d 0.12' }));
    expect(mocks.updateProject).toHaveBeenLastCalledWith('p1', { cad_tools: { preferred_tool: 'auto', allowed_tools: ['cadquery', 'ocp', 'simplecadapi'] }, expected_version: 4 });
  });


  it('lets a writer remove SimpleCADAPI from the allowed tools and add it back', async () => {
    await renderTools(policy());
    const user = userEvent.setup();
    mocks.updateProject.mockResolvedValue(project({ cad_tools: policy({ allowed_tools: ['cadquery', 'build123d', 'ocp'] }), version: 4 }));
    await user.click(screen.getByRole('checkbox', { name: 'SimpleCADAPI 2.2' }));
    expect(mocks.updateProject).toHaveBeenLastCalledWith('p1', { cad_tools: { preferred_tool: 'auto', allowed_tools: ['cadquery', 'build123d', 'ocp'] }, expected_version: 3 });
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'SimpleCADAPI 2.2' })).toHaveProperty('checked', false));
    mocks.updateProject.mockResolvedValue(project({ cad_tools: policy(), version: 5 }));
    await user.click(screen.getByRole('checkbox', { name: 'SimpleCADAPI 2.2' }));
    expect(mocks.updateProject).toHaveBeenLastCalledWith('p1', { cad_tools: { preferred_tool: 'auto', allowed_tools: ['cadquery', 'build123d', 'ocp', 'simplecadapi'] }, expected_version: 4 });
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'SimpleCADAPI 2.2' })).toHaveProperty('checked', true));
  });
});
