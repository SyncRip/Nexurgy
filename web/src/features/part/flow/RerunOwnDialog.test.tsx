// @vitest-environment jsdom
// Rerun of a part workflow run: the dialog shows the original run's frozen policy next to the policy the rerun will be
// frozen with (the server's answer for "a rerun of this run", GET /projects/{id}/execution-policy?source_type=run),
// says so when they differ, and sends an explicit policy only when the person may choose one (turbo_choice).

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FEATURE_NAMES, loadCapabilities, setCapabilitiesIdentity } from '../../../api/capabilities';
import type { PolicyResolution } from '../../../api/turbo';
import type { Capabilities, FeatureFlags } from '../../../api/types';
import { I18nProvider } from '../../../i18n/I18nProvider';
import { RerunOwnDialog } from './RerunOwnDialog';

const mocks = vi.hoisted(() => ({ getCapabilities: vi.fn(), getPolicyResolution: vi.fn() }));
vi.mock('../../../api/endpoints', async (importOriginal) => ({ ...(await importOriginal<object>()), getCapabilities: mocks.getCapabilities }));
vi.mock('../../../api/turbo', async (importOriginal) => ({ ...(await importOriginal<object>()), getPolicyResolution: mocks.getPolicyResolution }));

const RUN = { id: 'run-1', project_id: 'proj-1', title: 'BRK-1 notes', execution_policy: 'standard' as const, policy_source: 'project_default' as const };

const preview = (policy: 'standard' | 'turbo', original: 'standard' | 'turbo' = 'standard'): PolicyResolution => ({
  execution_policy: policy,
  policy_source: 'project_default',
  source_version: { type: 'run', id: RUN.id, label: RUN.title, execution_policy: original },
  project_default: policy,
  upstream: null,
});

async function withChoice(enabled: boolean) {
  const features = Object.fromEntries(FEATURE_NAMES.map((name) => [name, name === 'turbo_choice' ? enabled : false])) as FeatureFlags;
  mocks.getCapabilities.mockResolvedValue({ features } as Capabilities);
  await loadCapabilities();
}

function renderDialog(run: Parameters<typeof RerunOwnDialog>[0]['run'] = RUN, lang: 'en' | 'zh' = 'en') {
  localStorage.setItem('partroute.lang', lang);
  const onSubmit = vi.fn().mockResolvedValue(undefined);
  render(
    <I18nProvider>
      <RerunOwnDialog run={run} onClose={() => {}} onSubmit={onSubmit} />
    </I18nProvider>,
  );
  return { onSubmit };
}

/** The dialog's visible text, one space between elements. */
const dialogText = () => screen.getByRole('dialog').innerHTML.replace(/<[^>]+>/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ');

beforeEach(() => {
  vi.clearAllMocks();
  setCapabilitiesIdentity('rerun-dialog-test');
});
afterEach(() => setCapabilitiesIdentity(null));

describe('RerunOwnDialog execution policy', () => {
  it('asks the server what a rerun of this run is frozen with', async () => {
    await withChoice(false);
    mocks.getPolicyResolution.mockResolvedValue(preview('standard'));
    renderDialog();
    await waitFor(() => expect(dialogText()).toContain('Current project default'));
    expect(mocks.getPolicyResolution).toHaveBeenCalledWith('proj-1', { source_type: 'run', source_id: 'run-1' }, expect.anything());
  });

  it('shows the original policy next to the one the rerun will use, and says when the project default changed it', async () => {
    await withChoice(false);
    mocks.getPolicyResolution.mockResolvedValue(preview('turbo'));
    const { onSubmit } = renderDialog();
    await waitFor(() => expect(dialogText()).toContain('This rerun'));
    const text = dialogText();
    expect(text).toContain('Original run Standard');
    expect(text).toContain('This rerun Turbo Current project default');
    expect(text).toContain('This rerun will not use the original run’s Standard: a rerun that names no policy uses the current project default (Turbo).');
    // choice is off: the resolved policy is read-only and nothing explicit is offered or sent
    expect(screen.queryByRole('radiogroup')).toBeNull();
    expect(text).not.toContain('Pick Standard above');
    await userEvent.setup().click(screen.getByRole('button', { name: /Start rerun/ }));
    expect(onSubmit).toHaveBeenCalledWith({});
  });

  it('shows no difference notice when the rerun keeps the original policy', async () => {
    await withChoice(false);
    mocks.getPolicyResolution.mockResolvedValue(preview('turbo', 'turbo'));
    renderDialog({ ...RUN, execution_policy: 'turbo' });
    await waitFor(() => expect(dialogText()).toContain('This rerun Turbo'));
    expect(dialogText()).toContain('Original run Turbo');
    expect(dialogText()).not.toContain('will not use the original');
  });

  it('with choice enabled, sends the policy the person picked (and nothing once they follow the project default again)', async () => {
    await withChoice(true);
    mocks.getPolicyResolution.mockResolvedValue(preview('turbo'));
    const user = userEvent.setup();
    const { onSubmit } = renderDialog();
    await waitFor(() => expect(dialogText()).toContain('Pick Standard above to keep the original policy.'));
    await user.click(screen.getByRole('radio', { name: /Standard/ }));
    expect(dialogText()).toContain('This rerun Standard Chosen for this request');
    expect(dialogText()).not.toContain('will not use the original');
    await user.click(screen.getByRole('button', { name: /Start rerun/ }));
    expect(onSubmit).toHaveBeenLastCalledWith({ execution_policy: 'standard' });

    await user.click(screen.getByRole('radio', { name: /Turbo/ }));
    expect(dialogText()).toContain('You chose Turbo; the original run used Standard.');
    await user.click(screen.getByRole('button', { name: /Use the project default/ }));
    expect(dialogText()).toContain('This rerun Turbo Current project default');
    await user.click(screen.getByRole('button', { name: /Start rerun/ }));
    expect(onSubmit).toHaveBeenLastCalledWith({});
  });

  it('never guesses the policy while the server has not answered, and offers a retry when it failed', async () => {
    await withChoice(false);
    let fail: (e: unknown) => void = () => {};
    mocks.getPolicyResolution.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
    renderDialog();
    await waitFor(() => expect(dialogText()).toContain('Checking the policy…'));
    expect(dialogText()).not.toContain('This rerun Standard');
    fail(new Error('offline'));
    await waitFor(() => expect(dialogText()).toContain('Could not check which policy this rerun will use'));
    expect(dialogText()).not.toContain('This rerun Standard');
    mocks.getPolicyResolution.mockResolvedValue(preview('turbo'));
    await userEvent.setup().click(screen.getByRole('button', { name: /Retry/ }));
    await waitFor(() => expect(dialogText()).toContain('This rerun Turbo Current project default'));
  });

  it('still offers the project default after an explicit pick when the server could not be asked', async () => {
    // the rerun's source is the run it repeats whatever the preview says, so dropping the choice never depends on it
    await withChoice(true);
    mocks.getPolicyResolution.mockRejectedValue(new Error('offline'));
    const user = userEvent.setup();
    const { onSubmit } = renderDialog();
    await waitFor(() => expect(dialogText()).toContain('Could not check which policy this rerun will use'));
    await user.click(screen.getByRole('radio', { name: /Turbo/ }));
    expect(dialogText()).toContain('This rerun Turbo Chosen for this request · BRK-1 notes ran in Standard.');
    expect(dialogText()).toContain('You chose Turbo; the original run used Standard.');
    await user.click(screen.getByRole('button', { name: /Use the project default/ }));
    expect(dialogText()).toContain('Could not check which policy this rerun will use');
    await user.click(screen.getByRole('button', { name: /Start rerun/ }));
    expect(onSubmit).toHaveBeenLastCalledWith({});
  });

  it('names the policies as modes in Chinese', async () => {
    await withChoice(true);
    mocks.getPolicyResolution.mockResolvedValue(preview('turbo'));
    const user = userEvent.setup();
    renderDialog(RUN, 'zh');
    await waitFor(() => expect(dialogText()).toContain('本次重跑不会沿用原执行的正常模式：未指定策略的重跑使用项目当前默认（Turbo）。'));
    await user.click(screen.getByRole('radio', { name: /Turbo/ }));
    expect(dialogText()).toContain('本次请求选择 · BRK-1 notes 用的是正常模式。');
    expect(dialogText()).toContain('已选择Turbo模式；原执行用的是正常模式。');
  });
});
