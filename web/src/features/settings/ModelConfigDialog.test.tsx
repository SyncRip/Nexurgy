// @vitest-environment jsdom
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { createModelConfig, listProviderModels, updateModelConfig } from '../../api/endpoints';
import type { ModelConfig } from '../../api/types';
import { en } from '../../i18n/en';
import { I18nProvider } from '../../i18n/I18nProvider';
import { zh } from '../../i18n/zh';
import type { ModelsRouting, SlotLocks } from '../routing/slotLock';
import { ModelConfigDialog } from './ModelConfigDialog';
import { GEMINI_OPENAI_BASE_URL, OPENAI_BASE_URL } from './modelConfigForm';

vi.mock('../../api/endpoints', () => ({
  createModelConfig: vi.fn(),
  listProviderModels: vi.fn(),
  updateModelConfig: vi.fn(),
}));

function renderDialog(gatewayConfigured?: boolean) {
  localStorage.setItem('partroute.lang', 'en');
  return render(
    <I18nProvider>
      <ModelConfigDialog isFirst={false} gatewayConfigured={gatewayConfigured} onClose={() => {}} onSaved={() => {}} />
    </I18nProvider>,
  );
}

const baseUrl = () => screen.getByLabelText(/^Base URL/) as HTMLInputElement;
const protocol = () => screen.getByLabelText(en['cred.protocol.label']) as HTMLSelectElement;

// Dummy keys only; never a real key.
describe('ModelConfigDialog: Gemini — OpenAI-compatible (AC1)', () => {
  it('the preset shows the fixed, read-only address without a routing hint', async () => {
    const user = userEvent.setup();
    renderDialog(true);
    await user.click(screen.getByRole('button', { name: en['mc.preset.geminiOpenai'] }));
    expect(protocol().value).toBe('gemini_openai_compatible');
    expect((screen.getByLabelText(en['settings.models.col.model']) as HTMLInputElement).value).toBe('gemini-3.8-flash');
    expect((screen.getByLabelText(en['mc.keyVar']) as HTMLInputElement).value).toBe('GEMINI_API_KEY');
    expect(baseUrl().value).toBe(GEMINI_OPENAI_BASE_URL);
    expect(baseUrl().readOnly).toBe(true);
    expect(baseUrl().getAttribute('aria-describedby')).toBeNull(); // no hint under the field
    expect(screen.queryByText(/Official Google keys/)).toBeNull();
    expect(screen.queryByText(en['mc.gatewayMissing'])).toBeNull();
  });

  it('choosing the kind in the protocol list fills the address; another kind clears it', async () => {
    const user = userEvent.setup();
    renderDialog(true);
    await user.selectOptions(protocol(), 'gemini_openai_compatible');
    expect(baseUrl().value).toBe(GEMINI_OPENAI_BASE_URL);
    expect(baseUrl().readOnly).toBe(true);
    await user.selectOptions(protocol(), 'openai');
    expect(baseUrl().value).toBe('');
    expect(baseUrl().readOnly).toBe(false);
    expect(screen.getByText(en['mc.baseUrlHint'])).toBeTruthy();
  });

  it('warns when the server has no gateway, only for the routed kind', async () => {
    const user = userEvent.setup();
    renderDialog(false);
    expect(screen.queryByText(en['mc.gatewayMissing'])).toBeNull();
    await user.click(screen.getByRole('button', { name: en['mc.preset.geminiOpenai'] }));
    expect(screen.getByText(en['mc.gatewayMissing'])).toBeTruthy();
  });

  it('previews where a typed direct key goes', async () => {
    const user = userEvent.setup();
    renderDialog(true);
    await user.click(screen.getByRole('button', { name: en['mc.preset.geminiOpenai'] }));
    await user.click(screen.getByRole('button', { name: en['cred.source.direct'] }));
    const key = screen.getByLabelText(en['cred.apiKey']);
    await user.type(key, 'AQ.Ab-dummy-key-0001');
    expect(screen.getByText(en['mc.routePreview.official'])).toBeTruthy();
    await user.clear(key);
    await user.type(key, 'sk-dummy-key-0001');
    expect(screen.getByText(en['mc.routePreview.gateway'])).toBeTruthy();
    expect(screen.queryByText(en['mc.routePreview.official'])).toBeNull();
  });

  it('names the gateway setting to the administrator when listing fails on it (any other viewer reads diag.code.*)', async () => {
    const user = userEvent.setup();
    vi.mocked(listProviderModels).mockResolvedValue({ ok: false, models: [], error_code: 'gateway_not_configured', error_message: null, retryable: false });
    renderDialog(false);
    await user.click(screen.getByRole('button', { name: en['mc.preset.geminiOpenai'] }));
    await user.click(screen.getByRole('button', { name: en['mc.models.fetch'] }));
    expect(await screen.findByText(en['mc.code.gateway_not_configured'])).toBeTruthy();
    expect(en['diag.code.gateway_not_configured']).not.toContain('PARTROUTE_');
  });
});

describe('ModelConfigDialog: plain OpenAI-compatible', () => {
  beforeEach(() => {
    vi.mocked(createModelConfig).mockReset();
    vi.mocked(updateModelConfig).mockReset();
  });

  it("a new configuration shows OpenAI's standard address read-only and always sends it", async () => {
    const user = userEvent.setup();
    vi.mocked(createModelConfig).mockImplementation(async (body) => ({ ...body, id: 'new' }) as unknown as ModelConfig);
    renderDialog(true);
    await user.selectOptions(protocol(), 'openai_compatible');
    expect(baseUrl().value).toBe(OPENAI_BASE_URL);
    expect(baseUrl().readOnly).toBe(true);
    expect(screen.getByText(en['mc.baseUrlHintOpenai'])).toBeTruthy();
    await user.type(baseUrl(), 'x'); // read-only: typing changes nothing
    expect(baseUrl().value).toBe(OPENAI_BASE_URL);
    await user.click(screen.getByRole('button', { name: en['common.save'] }));
    expect(vi.mocked(createModelConfig)).toHaveBeenCalledTimes(1);
    expect(vi.mocked(createModelConfig).mock.calls[0][0]).toMatchObject({ provider: 'openai_compatible', base_url: OPENAI_BASE_URL });
  });

  it('an existing configuration shows its stored address read-only and never patches it', async () => {
    const user = userEvent.setup();
    const saved: ModelConfig = {
      id: 'c1', label: 'Hub', provider: 'openai_compatible', model_id: 'gpt-a', base_url: 'https://stored.example.test/v1', secret_ref: 'env:HUB_KEY',
      credential_source: 'env', credential_status: 'active', credential_version: null, config_version: 4, capabilities: {}, is_default: false,
      default_for: [], enabled: true, key_present: true, ready: true, issues: [], last_test: null,
    };
    vi.mocked(updateModelConfig).mockResolvedValue(saved);
    localStorage.setItem('partroute.lang', 'en');
    render(<I18nProvider><ModelConfigDialog config={saved} isFirst={false} onClose={() => {}} onSaved={() => {}} /></I18nProvider>);
    expect(baseUrl().value).toBe('https://stored.example.test/v1');
    expect(baseUrl().readOnly).toBe(true);
    const label = screen.getByLabelText(en['settings.models.col.label']);
    await user.clear(label);
    await user.type(label, 'Hub 2');
    await user.click(screen.getByRole('button', { name: en['common.save'] }));
    expect(vi.mocked(updateModelConfig)).toHaveBeenCalledWith('c1', { label: 'Hub 2', expected_config_version: 4 });
  });

  it('names the new settings in both languages', () => {
    expect(en['mc.baseUrlHintOpenai']).toContain('PARTROUTE_AI_GATEWAY_URL_OPENAI');
    expect(zh['mc.baseUrlHintOpenai']).toContain('PARTROUTE_AI_GATEWAY_URL_OPENAI');
    expect(en['mc.gatewayMissing']).toContain('PARTROUTE_AI_GATEWAY_URL_GEMINI');
    expect(zh['mc.code.gateway_not_configured']).toContain('PARTROUTE_AI_GATEWAY_URL_GEMINI');
  });
});

// While the `routing` flag is on, a slot whose owner kind has a list is set by that list (AC7); U10's wording: the routing
// list named with a link to "Lists and order", the slot's holder, the note under "Default for", and routing's uses.
describe('ModelConfigDialog: slots a routing list sets (AC7, U10)', () => {
  const holder: ModelConfig = {
    id: 'cfg-a', label: 'Alpha', provider: 'openai_compatible', model_id: 'gpt-a', base_url: 'https://api.example.test/v1', secret_ref: 'env:R1_KEY_A',
    credential_source: 'env', credential_status: 'active', credential_version: null, config_version: 3, capabilities: {}, is_default: false,
    default_for: ['modeling'], enabled: true, key_present: true, ready: true, issues: [], last_test: null,
  };
  const other: ModelConfig = { ...holder, id: 'cfg-s', label: 'Sol', model_id: 'gpt-s', default_for: [], config_version: 2 };
  const LOCKED: SlotLocks = { modeling: { kind: 'part_model', list_version: 2, config_id: 'cfg-a', label: 'Alpha', applied: true }, assistant: null, intake: null, planning: null };
  const LISTS = '/settings?section=evaluation&view=lists-order';
  const SET_BY = 'Set by the routing list of Part model (Evaluation → Lists and order)';
  const BOXES = 'While takeover is on, a kind of request that has its own list (Evaluation → Lists and order) starts on that list’s first model, whatever these boxes say; the boxes choose the model for the other kinds.';
  const routing = (over: Partial<ModelsRouting> = {}): ModelsRouting => ({ tab: 'eval.tab', slots: LOCKED, ...over });
  const renderEdit = (r: ModelsRouting | undefined, config: ModelConfig = holder, lang: 'en' | 'zh' = 'en', onClose = () => {}) => {
    localStorage.setItem('partroute.lang', lang);
    return render(<MemoryRouter><I18nProvider><ModelConfigDialog config={config} isFirst={false} routing={r} onClose={onClose} onSaved={() => {}} /></I18nProvider></MemoryRouter>);
  };
  const purpose = (name: string) => screen.getByRole('checkbox', { name }) as HTMLInputElement;
  const lockNote = () => document.body.querySelector('[data-slot-lock="modeling"] span[id]') as HTMLElement;
  beforeEach(() => vi.mocked(updateModelConfig).mockReset());

  it('shows a locked slot read-only, named by its routing list with a link to Lists and order, others editable', () => {
    renderEdit(routing());
    expect(purpose('Modeling').checked).toBe(true);
    expect(purpose('Modeling').disabled).toBe(true);
    // the holder's own dialog: its box is ticked, so the text does not name the holder again
    expect(lockNote().textContent).toBe(SET_BY);
    expect(purpose('Modeling').getAttribute('aria-describedby')).toBe(lockNote().id);
    const link = within(lockNote()).getByRole('link', { name: 'Evaluation → Lists and order' });
    expect(link.getAttribute('href')).toBe(LISTS);
    for (const name of ['Assistant', 'Drawing intake', 'Process planning']) expect(purpose(name).disabled, name).toBe(false);
  });

  it('names the model that holds the slot now in another configuration’s dialog, and on a new configuration', () => {
    const first = renderEdit(routing(), other);
    expect(purpose('Modeling').checked).toBe(false);
    expect(purpose('Modeling').disabled).toBe(true);
    expect(lockNote().textContent).toBe(`${SET_BY}. Now: Alpha.`);
    first.unmount();
    render(<MemoryRouter><I18nProvider><ModelConfigDialog isFirst={false} routing={routing()} onClose={() => {}} onSaved={() => {}} /></I18nProvider></MemoryRouter>);
    expect(purpose('Modeling').checked).toBe(false);
    expect(purpose('Modeling').disabled).toBe(true);
    expect(lockNote().textContent).toBe(`${SET_BY}. Now: Alpha.`);
    expect(purpose('Assistant').disabled).toBe(false);
  });

  it('names the tab as the flags name it, and following the link closes the dialog', async () => {
    const onClose = vi.fn();
    const user = userEvent.setup();
    renderEdit(routing({ tab: 'routing.tab' }), other, 'en', onClose);
    expect(lockNote().textContent).toBe('Set by the routing list of Part model (Routing → Lists and order). Now: Alpha.');
    await user.click(within(lockNote()).getByRole('link', { name: 'Routing → Lists and order' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('says when another model holds the slot and saving the list again applies it', () => {
    renderEdit(routing({ slots: { ...LOCKED, modeling: { ...LOCKED.modeling!, applied: false } } }), other);
    expect(lockNote().textContent).toBe(`${SET_BY}. Another model holds it now: save that list again to apply its first model, Alpha.`);
  });

  it('says under "Default for" that a kind with its own list ignores the boxes while takeover is on, only with routing on', () => {
    const first = renderEdit(routing({ slots: undefined }));
    const note = document.body.querySelector('[data-routing-boxes]') as HTMLElement;
    expect(note.textContent).toBe(BOXES);
    expect(within(note).getByRole('link').getAttribute('href')).toBe(LISTS);
    expect(note.previousElementSibling?.tagName).toBe('LEGEND'); // directly under the legend, above the boxes
    first.unmount();
    renderEdit(undefined);
    expect(document.body.querySelector('[data-routing-boxes]')).toBeNull();
  });

  it('leaves every slot editable without a lock map (flag off, or the map could not be read)', () => {
    const first = renderEdit(undefined);
    for (const name of ['Modeling', 'Assistant', 'Drawing intake', 'Process planning']) expect(purpose(name).disabled, name).toBe(false);
    expect(document.body.querySelector('[data-slot-lock]')).toBeNull();
    first.unmount();
    const second = renderEdit(routing({ slots: { modeling: null, assistant: null, intake: null, planning: null } }));
    for (const name of ['Modeling', 'Assistant', 'Drawing intake', 'Process planning']) expect(purpose(name).disabled, name).toBe(false);
    expect(document.body.querySelector('[data-slot-lock]')).toBeNull();
    second.unmount();
    renderEdit(routing({ slots: undefined }));
    expect(document.body.querySelector('[data-slot-lock]')).toBeNull();
  });

  it('saves another slot with the locked one unchanged, and names the slot and its list when the server refuses', async () => {
    vi.mocked(updateModelConfig).mockRejectedValueOnce(new ApiError(409, 'slot_set_by_routing', 'set by routing', {
      slot: 'modeling', kind: 'part_model', list_version: 2, config_id: 'cfg-a', label: 'Alpha', applied: false,
    }));
    const user = userEvent.setup();
    renderEdit(routing());
    await user.click(purpose('Assistant'));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(updateModelConfig).toHaveBeenCalledWith('cfg-a', { default_for: ['modeling', 'assistant'], expected_config_version: 3 });
    expect(await screen.findByText(en['error.slot_set_by_routing'])).toBeTruthy();
    expect(screen.getByText(`Modeling: ${SET_BY}. Another model holds it now: save that list again to apply its first model, Alpha.`)).toBeTruthy();
  });

  it('names where routing uses the configuration, and warns without refusing when it is being disabled', async () => {
    vi.mocked(updateModelConfig).mockResolvedValueOnce({ ...other, enabled: false });
    const uses = { 'cfg-s': { fallback: true, lists: [{ kind: 'part_model' as const, position: 2 }, { kind: 'drawing_2d' as const, position: 1 }] } };
    const user = userEvent.setup();
    renderEdit(routing({ uses }), other);
    expect(document.body.querySelector('[data-routing-uses]')?.textContent)
      .toBe('Used by routing: final fallback; Part model list, position 2; 2D drawing list, position 1.');
    expect(screen.queryByRole('alert')).toBeNull();
    const enabled = screen.getByRole('checkbox', { name: 'Enabled' });
    await user.click(enabled);
    const warning = screen.getByRole('alert');
    expect(warning.textContent).toBe('Routing uses this configuration. Disabled, it can no longer serve: every chain that holds it skips that step (Lists and order shows it as unusable).');
    expect(enabled.getAttribute('aria-describedby')).toBe(warning.id);
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(updateModelConfig).toHaveBeenCalledWith('cfg-s', { enabled: false, expected_config_version: 2 });
  });

  it('says nothing of routing’s uses for a configuration it does not use, or while the uses are unknown', async () => {
    const user = userEvent.setup();
    const first = renderEdit(routing({ uses: { 'cfg-a': { fallback: true, lists: [] } } }), other);
    expect(document.body.querySelector('[data-routing-uses]')).toBeNull();
    await user.click(screen.getByRole('checkbox', { name: 'Enabled' }));
    expect(screen.queryByRole('alert')).toBeNull();
    first.unmount();
    renderEdit(routing({ uses: null }), other);
    expect(document.body.querySelector('[data-routing-uses]')).toBeNull();
    await user.click(screen.getByRole('checkbox', { name: 'Enabled' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('has its routing texts in Chinese, names set off with quotation marks', async () => {
    const uses = { 'cfg-s': { fallback: true, lists: [{ kind: 'part_model' as const, position: 2 }] } };
    const user = userEvent.setup();
    renderEdit(routing({ uses }), other, 'zh');
    expect(lockNote().textContent).toBe('由“零件建模”的路由列表设定（模型评测 → 列表与顺序）。当前：Alpha。');
    expect(document.body.querySelector('[data-routing-boxes]')?.textContent)
      .toBe('接管开启时，有自己列表（模型评测 → 列表与顺序）的请求类别先使用该列表的第一个模型，不受这里的勾选影响；这里的勾选决定其他类别使用的模型。');
    expect(document.body.querySelector('[data-routing-uses]')?.textContent).toBe('路由中的用途：最终兜底；“零件建模”列表第 2 位。');
    await user.click(screen.getByRole('checkbox', { name: zh['settings.models.enabled'] }));
    expect(screen.getByRole('alert').textContent).toBe('路由正在使用此配置。停用后它无法再处理请求：包含它的每条链都会跳过这一步（“列表与顺序”中会显示为不可用）。');
  });
});
