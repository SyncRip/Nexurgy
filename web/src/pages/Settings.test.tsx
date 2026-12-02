// @vitest-environment jsdom
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadCapabilities, refreshCapabilities, setCapabilitiesIdentity } from '../api/capabilities';
import type { Capabilities, ModelConfig } from '../api/types';
import { ToastProvider } from '../components/ui/Toast';
import { I18nProvider } from '../i18n/I18nProvider';
import Settings from './Settings';

const mocks = vi.hoisted(() => ({ user: { id: 'u1', is_admin: true }, getCapabilities: vi.fn(), listModelConfigs: vi.fn(), updateModelConfig: vi.fn(), getRoutingSettings: vi.fn(), getRoutingKinds: vi.fn() }));
vi.mock('../auth/AuthProvider', () => ({ useUser: () => mocks.user }));
vi.mock('../api/endpoints', () => ({ getCapabilities: mocks.getCapabilities, listModelConfigs: mocks.listModelConfigs, updateModelConfig: mocks.updateModelConfig }));
vi.mock('../api/routing', async (original) => ({ ...(await original<typeof import('../api/routing')>()), getRoutingSettings: mocks.getRoutingSettings, getRoutingKinds: mocks.getRoutingKinds }));
// The service list needs a full capabilities reply; Model management is tested here for its configurations only.
vi.mock('../components/shell/ServiceStatus', async (original) => ({ ...(await original<typeof import('../components/shell/ServiceStatus')>()), CapabilityList: () => <p>capability-list</p> }));
vi.mock('../components/shell/ShellContext', () => ({ useCrumbs: () => undefined }));
vi.mock('../features/settings/PersonalSettings', () => ({ PersonalSettings: () => <p>personal-view</p> }));
vi.mock('../features/settings/ProjectSettings', () => ({ ProjectSettings: () => <p>project-view</p> }));
// The tab holds an unsaved draft, as its settings form does: a remount would lose it. It names the views it would show.
vi.mock('../features/evaluation/EvaluationTab', async () => {
  const { useState } = await import('react');
  const { visibleViews } = await import('../features/evaluation/model');
  return {
    EvaluationTab: function EvaluationTab({ flags }: { flags: { evaluation: boolean; routing: boolean } }) {
      const [draft, setDraft] = useState('');
      return <div><p>evaluation-view</p><p>views: {visibleViews(flags).join(',')}</p><input aria-label="Evaluation draft" value={draft} onChange={(e) => setDraft(e.target.value)} /></div>;
    },
  };
});

const CORE = { collaboration: false, tasks: false, stages: false, process_modules: false, template_library: false, turbo_choice: false, model_choice: false };

const reply = (features: Record<string, boolean> | undefined) => ({ features }) as Capabilities;
const capabilities = async (features: Record<string, boolean> | undefined) => {
  mocks.getCapabilities.mockResolvedValue({ features } as Capabilities);
  setCapabilitiesIdentity('settings-page');
  await loadCapabilities();
};

const renderSettings = (search = '', lang: 'en' | 'zh' = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<MemoryRouter initialEntries={[`/settings${search}`]}><I18nProvider><ToastProvider><Settings /></ToastProvider></I18nProvider></MemoryRouter>);
};
const tabs = (name = 'Settings') => within(screen.getByRole('navigation', { name })).getAllByRole('link').map((l) => l.textContent);

beforeEach(() => {
  vi.clearAllMocks();
  mocks.user = { id: 'u1', is_admin: true };
  mocks.listModelConfigs.mockResolvedValue([]);
});
afterEach(() => setCapabilitiesIdentity(null));

describe('settings evaluation tab', () => {
  it('is offered to an administrator while the server has the flag on', async () => {
    await capabilities({ ...CORE, evaluation: true });
    renderSettings();
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management', 'Evaluation']);
    expect(screen.getByRole('link', { name: 'Evaluation' }).getAttribute('href')).toBe('/settings?section=evaluation');
  });

  it('is hidden with the flag off or absent, and its link then shows the personal view', async () => {
    await capabilities({ ...CORE, evaluation: false });
    const off = renderSettings('?section=evaluation');
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management']);
    expect(screen.getByText('personal-view')).toBeTruthy();
    expect(screen.queryByText('evaluation-view')).toBeNull();
    off.unmount();

    setCapabilitiesIdentity(null);
    await capabilities(CORE); // a server that does not name the flag
    renderSettings('?section=evaluation');
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management']);
    expect(screen.getByText('personal-view')).toBeTruthy();
  });

  it('is hidden from a person who is not an administrator, flag on or not', async () => {
    mocks.user = { id: 'u2', is_admin: false };
    await capabilities({ ...CORE, evaluation: true });
    renderSettings('?section=evaluation');
    expect(tabs()).toEqual(['Personal', 'Project']);
    expect(screen.getByText('personal-view')).toBeTruthy();
    expect(screen.queryByText('evaluation-view')).toBeNull();
  });

  it('shows the tab for its link, and the other tabs drop the view', async () => {
    await capabilities({ ...CORE, evaluation: true });
    renderSettings('?section=evaluation&view=queue');
    expect(screen.getByText('evaluation-view')).toBeTruthy();
    expect(screen.queryByText('personal-view')).toBeNull();
    expect(screen.getByRole('link', { name: 'Evaluation' }).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('link', { name: 'Personal' }).getAttribute('href')).toBe('/settings?section=personal');
  });

  it('keeps the open tab and its unsaved draft while the capabilities are read again when the page comes back', async () => {
    await capabilities({ ...CORE, evaluation: true });
    const user = userEvent.setup();
    renderSettings('?section=evaluation&view=settings');
    await user.type(screen.getByLabelText('Evaluation draft'), '7');
    let answer!: (c: Capabilities) => void;
    mocks.getCapabilities.mockReturnValue(new Promise<Capabilities>((resolve) => { answer = resolve; }));
    const calls = mocks.getCapabilities.mock.calls.length;
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); }); // the browser tab is shown again
    expect(mocks.getCapabilities.mock.calls.length).toBe(calls + 1);
    // while the re-read runs: the same tab, the same draft, no skeleton, the tab still in the bar
    expect((screen.getByLabelText('Evaluation draft') as HTMLInputElement).value).toBe('7');
    expect(screen.queryByRole('status', { name: 'Loading…' })).toBeNull();
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management', 'Evaluation']);
    await act(async () => { answer(reply({ ...CORE, evaluation: true })); });
    expect((screen.getByLabelText('Evaluation draft') as HTMLInputElement).value).toBe('7');
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management', 'Evaluation']);
  });

  it('hides the tab once a re-read answers the flag off, and shows the retry when the re-read fails', async () => {
    await capabilities({ ...CORE, evaluation: true });
    const user = userEvent.setup();
    const first = renderSettings('?section=evaluation');
    await user.type(screen.getByLabelText('Evaluation draft'), '7');
    mocks.getCapabilities.mockResolvedValue(reply({ ...CORE, evaluation: false }));
    await act(async () => { refreshCapabilities(); }); // as after a `feature_disabled` refusal
    await waitFor(() => expect(screen.getByText('personal-view')).toBeTruthy());
    expect(screen.queryByLabelText('Evaluation draft')).toBeNull();
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management']);
    first.unmount();

    setCapabilitiesIdentity(null);
    await capabilities({ ...CORE, evaluation: true });
    renderSettings('?section=evaluation');
    expect(screen.getByLabelText('Evaluation draft')).toBeTruthy();
    mocks.getCapabilities.mockRejectedValue(new Error('offline'));
    await act(async () => { refreshCapabilities(); });
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeTruthy();
    expect(screen.queryByLabelText('Evaluation draft')).toBeNull();
  });

  it('scrolls the tab bar so the active tab shows whole on a narrow screen', async () => {
    const boxes = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const [left, right] = this.matches('nav.tabs') ? [0, 351] : this.getAttribute('aria-current') === 'page' ? [330, 420] : [0, 0];
      return { left, right, top: 0, bottom: 40, width: right - left, height: 40, x: left, y: 0, toJSON: () => ({}) } as DOMRect;
    });
    try {
      await capabilities({ ...CORE, evaluation: true });
      renderSettings('?section=evaluation');
      expect(screen.getByRole('navigation', { name: 'Settings' }).scrollLeft).toBe(69);
    } finally {
      boxes.mockRestore();
    }
  });

  it('is offered with only the routing flag on, showing the routing view alone, named after what it holds', async () => {
    await capabilities({ ...CORE, evaluation: false, routing: true });
    renderSettings('?section=evaluation');
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management', 'Routing']);
    // the same URL as the evaluation tab, so links made with either name keep working
    const tab = screen.getByRole('link', { name: 'Routing' });
    expect(tab.getAttribute('href')).toBe('/settings?section=evaluation');
    expect(tab.getAttribute('aria-current')).toBe('page');
    expect(screen.queryByRole('link', { name: 'Evaluation' })).toBeNull();
    expect(screen.getByText('evaluation-view')).toBeTruthy();
    expect(screen.getByText('views: lists-order,takeovers,proposals')).toBeTruthy();
  });

  it('names the tab in Chinese: 模型路由 with only routing, 模型评测 with an evaluation view', async () => {
    await capabilities({ ...CORE, evaluation: false, routing: true });
    const routingOnly = renderSettings('?section=evaluation&view=lists-order', 'zh');
    expect(tabs('设置')).toEqual(['个人设置', '项目设置', '模型管理', '模型路由']);
    expect(screen.getByRole('link', { name: '模型路由' }).getAttribute('href')).toBe('/settings?section=evaluation');
    routingOnly.unmount();

    setCapabilitiesIdentity(null);
    await capabilities({ ...CORE, evaluation: true, routing: true });
    renderSettings('?section=evaluation', 'zh');
    expect(tabs('设置')).toEqual(['个人设置', '项目设置', '模型管理', '模型评测']);
  });

  it('shows the views of both flags when both are on, and the evaluation views alone without routing', async () => {
    await capabilities({ ...CORE, evaluation: true, routing: true });
    const both = renderSettings('?section=evaluation');
    expect(screen.getByText('views: settings,models,prices,queue,scoreboard,runs,reviewers,lists-order,takeovers,proposals')).toBeTruthy();
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management', 'Evaluation']);
    both.unmount();

    setCapabilitiesIdentity(null);
    await capabilities({ ...CORE, evaluation: true, routing: false });
    renderSettings('?section=evaluation');
    expect(screen.getByText('views: settings,models,prices,queue,scoreboard,runs,reviewers')).toBeTruthy();
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management', 'Evaluation']);
  });

  it('is hidden with both flags off, and from a person who is not an administrator with the routing flag on', async () => {
    await capabilities({ ...CORE, evaluation: false, routing: false });
    const off = renderSettings('?section=evaluation&view=lists-order');
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management']);
    expect(screen.getByText('personal-view')).toBeTruthy();
    expect(screen.queryByText('evaluation-view')).toBeNull();
    off.unmount();

    setCapabilitiesIdentity(null);
    mocks.user = { id: 'u2', is_admin: false };
    await capabilities({ ...CORE, evaluation: false, routing: true });
    renderSettings('?section=evaluation&view=lists-order');
    expect(tabs()).toEqual(['Personal', 'Project']);
    expect(screen.getByText('personal-view')).toBeTruthy();
    expect(screen.queryByText('evaluation-view')).toBeNull();
  });

  it('keeps the routing-only tab while a re-read runs, and hides it once the re-read answers routing off', async () => {
    await capabilities({ ...CORE, routing: true });
    const user = userEvent.setup();
    renderSettings('?section=evaluation&view=lists-order');
    await user.type(screen.getByLabelText('Evaluation draft'), '5');
    let answer!: (c: Capabilities) => void;
    mocks.getCapabilities.mockReturnValue(new Promise<Capabilities>((resolve) => { answer = resolve; }));
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
    expect((screen.getByLabelText('Evaluation draft') as HTMLInputElement).value).toBe('5');
    expect(screen.getByText('views: lists-order,takeovers,proposals')).toBeTruthy();
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management', 'Routing']);
    await act(async () => { answer(reply({ ...CORE, routing: false })); });
    await waitFor(() => expect(screen.getByText('personal-view')).toBeTruthy());
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management']);
  });

  it('waits for the capabilities instead of flashing the personal view, and never shows the tab before them', async () => {
    mocks.getCapabilities.mockReturnValue(new Promise(() => undefined));
    setCapabilitiesIdentity('settings-page');
    renderSettings('?section=evaluation');
    expect(await screen.findByRole('status', { name: 'Loading…' })).toBeTruthy();
    expect(screen.queryByText('personal-view')).toBeNull();
    expect(screen.queryByText('evaluation-view')).toBeNull();
    expect(tabs()).toEqual(['Personal', 'Project', 'Model management']);
  });
});

describe('settings model management: slots a routing list sets (AC7)', () => {
  const alpha = {
    id: 'cfg-a', label: 'Alpha', provider: 'openai_compatible', model_id: 'gpt-a', base_url: 'https://api.example.test/v1', secret_ref: 'env:R1_KEY_A',
    credential_source: 'env', credential_status: 'active', credential_version: null, config_version: 3, capabilities: {}, is_default: false,
    default_for: ['modeling'], ready_for: { modeling: true, assistant: false, intake: false, planning: false }, enabled: true, key_present: true,
    ready: true, issues: [], last_test: null,
  } as ModelConfig;
  const lockedModeling = { slots: { modeling: { kind: 'part_model', list_version: 2, config_id: 'cfg-a', label: 'Alpha', applied: true }, assistant: null, intake: null, planning: null } };
  const withFlags = async (features: Record<string, boolean>) => {
    mocks.getCapabilities.mockResolvedValue({ features: { ...CORE, ...features }, ai: {} } as unknown as Capabilities);
    setCapabilitiesIdentity('settings-page');
    await loadCapabilities();
  };
  const modelingChip = async () => {
    await screen.findByText('Alpha');
    return within(screen.getByRole('table')).getByText('Modeling').closest('.chip') as HTMLElement;
  };
  const openNew = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(screen.getByRole('button', { name: /New model/ }));
    return screen.findByRole('dialog');
  };
  beforeEach(() => {
    mocks.listModelConfigs.mockResolvedValue([alpha]);
    mocks.getRoutingSettings.mockResolvedValue(lockedModeling);
    mocks.getRoutingKinds.mockResolvedValue({ kinds: [], models: [] });
  });

  it('with routing on, names the routing list on a locked slot’s chip and shows the slot read-only in the dialog', async () => {
    await withFlags({ routing: true });
    const user = userEvent.setup();
    renderSettings('?section=models');
    const chip = await modelingChip();
    // only the routing flag on: the tab is named "Routing"
    await waitFor(() => expect(chip.getAttribute('title')).toBe('Set by the routing list of Part model (Routing → Lists and order)'));
    expect(mocks.getRoutingSettings).toHaveBeenCalledTimes(1);
    expect(mocks.getRoutingKinds).toHaveBeenCalledTimes(1);
    const dialog = await openNew(user);
    expect((within(dialog).getByRole('checkbox', { name: 'Modeling' }) as HTMLInputElement).disabled).toBe(true);
    expect(dialog.querySelector('[data-slot-lock="modeling"] span[id]')?.textContent)
      .toBe('Set by the routing list of Part model (Routing → Lists and order). Now: Alpha.');
    expect((within(dialog).getByRole('checkbox', { name: 'Assistant' }) as HTMLInputElement).disabled).toBe(false);
    // the link leaves the dialog for the view
    await user.click(within(dialog).getAllByRole('link', { name: 'Routing → Lists and order' })[0]);
    expect(await screen.findByText('evaluation-view')).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('names the evaluation tab in the lock text while both flags are on', async () => {
    await withFlags({ evaluation: true, routing: true });
    renderSettings('?section=models');
    const chip = await modelingChip();
    await waitFor(() => expect(chip.getAttribute('title')).toBe('Set by the routing list of Part model (Evaluation → Lists and order)'));
  });

  it('says in the dialog where routing uses a configuration, and asks before the row menu disables it', async () => {
    const beta = { ...alpha, id: 'cfg-b', label: 'Beta', model_id: 'gpt-b', default_for: [], config_version: 1 } as ModelConfig;
    mocks.listModelConfigs.mockResolvedValue([alpha, beta]);
    mocks.getRoutingSettings.mockResolvedValue({ ...lockedModeling, final_fallback: { entry: { config_id: 'cfg-b' }, exists: true, usable: true, fit: {} } });
    mocks.getRoutingKinds.mockResolvedValue({ kinds: [{ kind: 'part_model', entries: [{ config_id: 'cfg-a', position: 1, in_chain: true },
      { config_id: 'cfg-b', position: 2, in_chain: true }] }], models: [] });
    mocks.updateModelConfig.mockResolvedValue({ ...beta, enabled: false });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    try {
      await withFlags({ routing: true });
      const user = userEvent.setup();
      renderSettings('?section=models');
      await screen.findByText('Beta');
      await user.click(screen.getByRole('button', { name: 'Actions for Beta' }));
      await user.click(await screen.findByRole('menuitem', { name: 'Edit' }));
      const dialog = await screen.findByRole('dialog');
      await waitFor(() => expect(dialog.querySelector('[data-routing-uses]')?.textContent).toBe('Used by routing: final fallback; Part model list, position 2.'));
      await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));

      // a refused confirmation sends nothing; an accepted one disables
      await user.click(screen.getByRole('button', { name: 'Actions for Beta' }));
      await user.click(await screen.findByRole('menuitem', { name: 'Disable' }));
      expect(confirm).toHaveBeenCalledWith('Routing uses Beta (final fallback; Part model list, position 2). Disabled, it can no longer serve: every chain that holds it skips that step. Disable it?');
      expect(mocks.updateModelConfig).not.toHaveBeenCalled();
      confirm.mockReturnValue(true);
      await user.click(screen.getByRole('button', { name: 'Actions for Beta' }));
      await user.click(await screen.findByRole('menuitem', { name: 'Disable' }));
      await waitFor(() => expect(mocks.updateModelConfig).toHaveBeenCalledWith('cfg-b', { enabled: false, expected_config_version: 1 }));
    } finally {
      confirm.mockRestore();
    }
  });

  it('disables a configuration routing does not use without asking', async () => {
    // the Part model list holds Beta (it sets the modeling slot) and Alpha only at position 3, which no chain holds
    const unused = { ...alpha, default_for: [] } as ModelConfig;
    const beta = { ...alpha, id: 'cfg-b', label: 'Beta', model_id: 'gpt-b', default_for: ['modeling'], config_version: 1 } as ModelConfig;
    mocks.listModelConfigs.mockResolvedValue([unused, beta]);
    mocks.getRoutingSettings.mockResolvedValue({ ...lockedModeling, final_fallback: null,
      slots: { ...lockedModeling.slots, modeling: { ...lockedModeling.slots.modeling, config_id: 'cfg-b', label: 'Beta' } } });
    mocks.getRoutingKinds.mockResolvedValue({ kinds: [{ kind: 'part_model', entries: [{ config_id: 'cfg-b', position: 1, in_chain: true },
      { config_id: 'cfg-c', position: 2, in_chain: true }, { config_id: 'cfg-a', position: 3, in_chain: false }] }], models: [] });
    mocks.updateModelConfig.mockResolvedValue({ ...unused, enabled: false });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    try {
      await withFlags({ routing: true });
      const user = userEvent.setup();
      renderSettings('?section=models');
      await screen.findByText('Beta');
      // the uses are known (unknown uses ask nothing either): Beta's dialog names them, and its row asks
      await user.click(screen.getByRole('button', { name: 'Actions for Beta' }));
      await user.click(await screen.findByRole('menuitem', { name: 'Edit' }));
      const dialog = await screen.findByRole('dialog');
      await waitFor(() => expect(dialog.querySelector('[data-routing-uses]')?.textContent).toBe('Used by routing: Part model list, position 1.'));
      await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
      await user.click(screen.getByRole('button', { name: 'Actions for Beta' }));
      await user.click(await screen.findByRole('menuitem', { name: 'Disable' }));
      expect(confirm).toHaveBeenCalledTimes(1);
      confirm.mockClear();
      // Alpha is only at position 3: no chain holds it, so disabling it asks nothing
      await user.click(screen.getByRole('button', { name: 'Actions for Alpha' }));
      await user.click(await screen.findByRole('menuitem', { name: 'Disable' }));
      await waitFor(() => expect(mocks.updateModelConfig).toHaveBeenCalledWith('cfg-a', { enabled: false, expected_config_version: 3 }));
      expect(confirm).not.toHaveBeenCalled();
      expect(mocks.updateModelConfig).toHaveBeenCalledTimes(1); // Beta's refused confirmation sent nothing
    } finally {
      confirm.mockRestore();
    }
  });

  it('reads the slots again each time Model management is shown', async () => {
    await withFlags({ routing: true });
    const user = userEvent.setup();
    renderSettings('?section=models');
    await modelingChip();
    await user.click(screen.getByRole('link', { name: 'Personal' }));
    expect(screen.getByText('personal-view')).toBeTruthy();
    await user.click(screen.getByRole('link', { name: 'Model management' }));
    await modelingChip();
    await waitFor(() => expect(mocks.getRoutingSettings).toHaveBeenCalledTimes(2));
  });

  it('reads the model rows again on return with routing on, so a slot a list moved shows its new holder (D1)', async () => {
    await withFlags({ routing: true });
    const user = userEvent.setup();
    renderSettings('?section=models');
    await modelingChip();
    expect(mocks.listModelConfigs).toHaveBeenCalledTimes(1);
    const beta = { ...alpha, id: 'cfg-b', label: 'Beta', model_id: 'gpt-b', default_for: ['modeling'] } as ModelConfig;
    mocks.listModelConfigs.mockResolvedValue([{ ...alpha, default_for: [] }, beta]);
    mocks.getRoutingSettings.mockResolvedValue({ slots: { ...lockedModeling.slots, modeling: { ...lockedModeling.slots.modeling, config_id: 'cfg-b', label: 'Beta' } } });
    await user.click(screen.getByRole('link', { name: 'Personal' }));
    await user.click(screen.getByRole('link', { name: 'Model management' }));
    await waitFor(() => expect(mocks.listModelConfigs).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('Beta')).toBeTruthy();
  });

  it('reads the model rows again on the first view of a page opened on the evaluation tab (D1, Review G2)', async () => {
    await withFlags({ routing: true });
    const user = userEvent.setup();
    renderSettings('?section=evaluation&view=lists-order');
    expect(await screen.findByText('views: lists-order,takeovers,proposals')).toBeTruthy();
    await waitFor(() => expect(mocks.listModelConfigs).toHaveBeenCalledTimes(1)); // the page's own load, at mount
    // a list saved in the evaluation tab moved the Modeling slot from Alpha to Beta
    const beta = { ...alpha, id: 'cfg-b', label: 'Beta', model_id: 'gpt-b', default_for: ['modeling'] } as ModelConfig;
    mocks.listModelConfigs.mockResolvedValue([{ ...alpha, default_for: [] }, beta]);
    mocks.getRoutingSettings.mockResolvedValue({ slots: { ...lockedModeling.slots, modeling: { ...lockedModeling.slots.modeling, config_id: 'cfg-b', label: 'Beta' } } });
    await user.click(screen.getByRole('link', { name: 'Model management' }));
    await waitFor(() => expect(mocks.listModelConfigs).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('Beta')).toBeTruthy();
    const chip = within(screen.getByRole('table')).getByText('Modeling').closest('.chip') as HTMLElement;
    expect(chip.closest('tr')?.textContent).toContain('Beta');
  });

  it('with routing off does not read the model rows again on return', async () => {
    await withFlags({ evaluation: true, routing: false });
    const user = userEvent.setup();
    renderSettings('?section=models');
    await modelingChip();
    await user.click(screen.getByRole('link', { name: 'Personal' }));
    await user.click(screen.getByRole('link', { name: 'Model management' }));
    await modelingChip();
    expect(mocks.listModelConfigs).toHaveBeenCalledTimes(1);
  });

  it('with routing off reads no slots and leaves every slot editable', async () => {
    await withFlags({ evaluation: true, routing: false });
    const user = userEvent.setup();
    renderSettings('?section=models');
    expect((await modelingChip()).getAttribute('title')).toBeNull();
    const dialog = await openNew(user);
    for (const name of ['Modeling', 'Assistant', 'Drawing intake', 'Process planning']) {
      expect((within(dialog).getByRole('checkbox', { name }) as HTMLInputElement).disabled, name).toBe(false);
    }
    expect(mocks.getRoutingSettings).not.toHaveBeenCalled();
    expect(mocks.getRoutingKinds).not.toHaveBeenCalled();
    expect(dialog.querySelector('[data-routing-boxes]')).toBeNull();
  });

  it('locks nothing when the slots cannot be read (the server still refuses a locked change)', async () => {
    mocks.getRoutingSettings.mockRejectedValue(new Error('offline'));
    await withFlags({ routing: true });
    const user = userEvent.setup();
    renderSettings('?section=models');
    const chip = await modelingChip();
    await waitFor(() => expect(mocks.getRoutingSettings).toHaveBeenCalledTimes(1));
    expect(chip.getAttribute('title')).toBeNull();
    const dialog = await openNew(user);
    expect((within(dialog).getByRole('checkbox', { name: 'Modeling' }) as HTMLInputElement).disabled).toBe(false);
  });
});
