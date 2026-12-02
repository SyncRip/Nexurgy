// @vitest-environment jsdom
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type { ChainStep, RoutingEntry, RoutingKindEntry, RoutingKinds, RoutingKindView, RoutingListVersion, RoutingModel, RoutingSettings } from '../../api/routing';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ListsView } from './ListsView';

const mocks = vi.hoisted(() => ({
  getRoutingSettings: vi.fn(), putRoutingSettings: vi.fn(), undoRoutingSettings: vi.fn(), getRoutingSettingsHistory: vi.fn(),
  getRoutingKinds: vi.fn(), putRoutingList: vi.fn(), undoRoutingList: vi.fn(), getRoutingKindHistory: vi.fn(),
}));
vi.mock('../../api/routing', async (original) => ({ ...(await original<typeof import('../../api/routing')>()), ...mocks }));

const KIND_NOTICE = 'Requests of this kind (text, context, private context and drawings) may be sent to every model on this list. Putting a model on the list is the permission to send it this content.';
const FALLBACK_NOTICE = 'This model may receive the request content of every kind (text, context, private context and drawings). Choosing it is the permission to send it this content.';
const TAKEOVER_NOTICE = 'With takeover on, a request’s content can be sent to the second model of its kind and to the final fallback when the first cannot serve.';
const TAKEOVER = /^Takeover: when a model cannot serve a request/;
const HANG_COVER = /^Hang cover: when a request’s first model sends no output/;
const PROPOSALS = /^Proposals: the hourly check proposes a new first model/;
const QUIET = 'Quiet period after an approval or a decline (hours)';
const HANG_COVER_NOTICE = 'With hang cover on, the first model waits a shorter time for its first output and part of every request’s time is kept for the next model, so a healthy but slow first model can be cut too.';
const SINGLE_ROUTE = 'Every step of this chain uses the same provider route; an outage of that route stops this kind.';
const CONFLICT = 'Changed by someone else; reload to see the current values.';
const AFTER_TAKEOVER = 'Takes effect while takeover is on (a switch of the final fallback panel). With it off, requests of this kind use';
const ADA = { kind: 'human' as const, user_id: 'u1', agent_id: null, name: 'Ada Admin' };
// Values a configuration may carry elsewhere; the routing view must never show them.
const LEAKS = ['https://gw.example.test/v1', 'gw.example.test', 'env:R1_SECRET_KEY', 'sk-test-0123456789'];

const ROUTES = { a: 'aaaaaa1111111111', b: 'bbbbbb2222222222', c: 'cccccc3333333333', d: 'dddddd4444444444' };
const entry = (id: 'a' | 'b' | 'c' | 'd', label: string, model_id: string): RoutingEntry =>
  ({ config_id: id, config_version: 1, provider: 'openai_compatible', model_id, label, route_id: ROUTES[id] });
const ALPHA = entry('a', 'Alpha', 'gpt-a');
const BETA = entry('b', 'Beta', 'gem-b');

const kindEntry = (e: RoutingEntry, position: number, over: Partial<RoutingKindEntry> = {}): RoutingKindEntry => ({
  ...e, position, in_chain: position <= 2, slots: { modeling: { ready: true, issue_codes: [] } }, needs_missing: [], simulated: false,
  usable: true, warnings: [], issue_codes: [], ...over,
});
const step = (n: number, source: string, e: RoutingEntry | null, over: Partial<ChainStep> = {}): ChainStep => ({
  step: n, source, config_id: e?.config_id ?? null, label: e?.label ?? null, model_id: e?.model_id ?? null, route_id: e?.route_id ?? null,
  usable: e !== null, skip: e === null ? 'absent' : null, issue_codes: [], ...over,
});

const partModel = (over: Partial<RoutingKindView> = {}): RoutingKindView => ({
  kind: 'part_model', slots: ['modeling'], owns_slot: 'modeling', effect: 'default_for', version: 2, source: 'edit', undo_of_version: null,
  reason: 'Beta is cheaper', author: ADA, created_at: '2026-11-22T08:00:00+00:00',
  entries: [kindEntry(ALPHA, 1), kindEntry(BETA, 2, { warnings: ['route_unknown'] })],
  chains: { modeling: [step(1, 'list', ALPHA), step(2, 'list', BETA, { usable: false, skip: 'not_ready', issue_codes: ['model_probe_failed'] }), step(3, 'final_fallback', null)] },
  route_warnings: { modeling: 'single_step' }, final_fallback_fit: { usable: true, issue_codes: [] }, ...over,
});
const assembly = (): RoutingKindView => ({
  kind: 'assembly', slots: ['modeling', 'assistant', 'planning'], owns_slot: null, effect: 'after_takeover', version: 0, source: null,
  undo_of_version: null, reason: null, author: null, created_at: null, entries: [],
  chains: {
    modeling: [step(1, 'default_for', ALPHA), step(2, 'list', null), step(3, 'final_fallback', { ...ALPHA, config_id: 'a2', route_id: ROUTES.a })],
    assistant: [step(1, 'default_for', null), step(2, 'list', null), step(3, 'final_fallback', null)],
    planning: [step(1, 'default_for', BETA), step(2, 'list', null), step(3, 'final_fallback', ALPHA, { usable: false, skip: 'teleported', issue_codes: ['brand_new_code'] })],
  },
  route_warnings: { modeling: 'single_route', assistant: 'no_step', planning: null }, final_fallback_fit: null,
});
const mainAgent = (): RoutingKindView => ({
  kind: 'main_agent', slots: ['assistant'], owns_slot: 'assistant', effect: 'default_for', version: 0, source: null, undo_of_version: null,
  reason: null, author: null, created_at: null, entries: [], chains: { assistant: [step(1, 'default_for', null), step(2, 'list', null), step(3, 'final_fallback', null)] },
  route_warnings: { assistant: 'no_step' }, final_fallback_fit: null,
});
const routingModel = (id: 'a' | 'b' | 'c' | 'd', label: string, model_id: string, part: boolean, codes: string[] = [], over: Partial<RoutingModel> = {}): RoutingModel => ({
  config_id: id, label, provider: 'openai_compatible', model_id, enabled: part, simulated: false, route_id: ROUTES[id],
  usable_for: { part_model: part, assembly: part, main_agent: id === 'a' }, issue_codes_for: { part_model: codes, assembly: codes, main_agent: id === 'a' ? [] : ['kind_needs_tools'] },
  ...over,
});
const kinds = (part = partModel()): RoutingKinds => ({
  kinds: [part, assembly(), mainAgent()],
  models: [
    { ...routingModel('a', 'Alpha', 'gpt-a', true), base_url: LEAKS[0], secret_ref: LEAKS[2], key_prefix: LEAKS[3] } as RoutingModel,
    routingModel('b', 'Beta', 'gem-b', true),
    routingModel('c', 'Gamma', 'gam-c', false, ['config_disabled'], { usable_for: {}, issue_codes_for: { part_model: ['config_disabled'] } }),
    routingModel('d', 'Delta', 'del-d', true),
  ],
});
const settings = (over: Partial<RoutingSettings> = {}): RoutingSettings => ({
  version: 1, source: 'edit', undo_of_version: null, reason: 'first fallback', author: ADA, created_at: '2026-11-21T08:00:00+00:00',
  final_fallback: { entry: { ...ALPHA, host: LEAKS[1] } as RoutingEntry, exists: true, usable: true, fit: { part_model: { usable: true, issue_codes: [] }, drawing_reading: { usable: false, issue_codes: ['kind_needs_vision'] } } },
  takeover_enabled: false, hang_cover_enabled: false, proposals_enabled: false, quiet_period_s: null, inactive: [],
  slots: { modeling: { kind: 'part_model', list_version: 2, config_id: 'a', label: 'Alpha', applied: true }, assistant: null, intake: null, planning: null },
  ...over,
});
const listVersion = (version: number, entries: RoutingEntry[], over: Partial<RoutingListVersion> = {}): RoutingListVersion => ({
  version, source: 'edit', undo_of_version: null, reason: `reason ${version}`, author: ADA, created_at: '2026-11-22T08:00:00+00:00',
  kind: 'part_model', entries, ...over,
});

const renderView = (lang = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<I18nProvider><ListsView /></I18nProvider>);
};
const panel = (container: HTMLElement, kind: string) => container.querySelector(`[data-rt-kind="${kind}"]`) as HTMLElement;
const fallbackPanel = (container: HTMLElement) => container.querySelector('[data-rt-fallback]') as HTMLElement;
const rows = (scope: HTMLElement) => [...scope.querySelectorAll<HTMLElement>('[data-rt-entry]')];
const conflict = () => new ApiError(409, 'version_conflict', 'changed', { current_version: 3 });

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getRoutingSettings.mockResolvedValue(settings());
  mocks.getRoutingKinds.mockResolvedValue(kinds());
});

describe('lists and order: reading', () => {
  it('shows the final fallback with its fit per kind, the notice, the takeover switch and the two proposal switches as controls', async () => {
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    expect(within(box).getByText('Settings version 1')).toBeTruthy();
    expect(box.querySelector('[data-rt-fallback-current]')?.textContent).toContain('Alpha');
    expect(within(box).getByText('Part model: yes')).toBeTruthy();
    expect(within(box).getByText('Drawing reading: no').getAttribute('title')).toBe('Needs image input');
    expect(within(box).getByText(FALLBACK_NOTICE)).toBeTruthy();
    expect(within(box).getByText('Reason: first fallback')).toBeTruthy();
    expect(within(box).getByText('by Ada Admin')).toBeTruthy();
    // routing R4: nothing is "stored, not used yet" any more (`inactive` is empty); both switches are controls
    expect(box.querySelector('[data-rt-switches]')).toBeNull();
    expect(within(box).queryByText('Stored, not used yet')).toBeNull();
    expect((within(box).getByRole('checkbox', { name: PROPOSALS }) as HTMLInputElement).checked).toBe(false);
    expect(box.querySelector('[data-rt-proposals-saved]')?.textContent).toBe('Saved: off. The next hourly check uses it; open proposals can still be answered.');
    const quiet = within(box).getByLabelText(QUIET) as HTMLInputElement;
    expect(quiet.value).toBe('');
    expect(document.getElementById(quiet.getAttribute('aria-describedby') ?? '')?.textContent).toBe('Empty: the kind’s window. Saved: the kind’s window.');
    const takeover = within(box).getByRole('checkbox', { name: TAKEOVER }) as HTMLInputElement;
    expect(takeover.checked).toBe(false);
    expect(document.getElementById(takeover.getAttribute('aria-describedby') ?? '')?.textContent).toBe(TAKEOVER_NOTICE);
    expect(box.querySelector('[data-rt-takeover-saved]')?.textContent).toBe('Saved: off. A change applies to requests that start after it.');
  });

  it('puts the privacy notice above every list and names what each list sets', async () => {
    const { container } = renderView();
    await screen.findByText('Part model');
    for (const kind of ['part_model', 'assembly', 'main_agent']) {
      const box = panel(container, kind);
      const notice = box.querySelector('[data-rt-notice]') as HTMLElement;
      const list = box.querySelector('[data-rt-list]') as HTMLElement;
      expect(notice.textContent).toBe(KIND_NOTICE);
      expect(notice.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING, `${kind}: notice above the list`).toBeTruthy();
    }
    expect(panel(container, 'part_model').querySelector('[data-rt-effect]')?.textContent)
      .toBe('Saving this list sets the default model of Modeling to its first model at once.');
    // Part model has a list, Main agent has none: each slot is worded by what decides it with takeover off (U10 finding 3)
    expect(panel(container, 'assembly').querySelector('[data-rt-effect]')?.textContent)
      .toBe(`${AFTER_TAKEOVER} the default model of Modeling, which the list of Part model sets, and the default model of Assistant, set in Model management (the list of Main agent sets it once that list is saved).`);
    expect(within(panel(container, 'assembly')).getByText('Version 0: nothing saved yet')).toBeTruthy();
    expect(within(panel(container, 'assembly')).getByText('No list: requests of this kind use the model currently set for its slot.')).toBeTruthy();
  });

  it('words the effect line by the number of slots and by whether their owner lists hold a model, in English and Chinese', async () => {
    const drawing2d: RoutingKindView = {
      ...assembly(), kind: 'drawing_2d', slots: ['assistant'], entries: [kindEntry(ALPHA, 1)], version: 1,
      chains: { assistant: [step(1, 'list', ALPHA), step(2, 'list', null), step(3, 'final_fallback', null)] }, route_warnings: { assistant: 'single_step' },
    };
    const specExtraction: RoutingKindView = { ...mainAgent(), kind: 'spec_extraction', slots: ['planning'], owns_slot: 'planning', chains: {}, route_warnings: {} };
    const data = kinds();
    mocks.getRoutingKinds.mockResolvedValue({ ...data, kinds: [...data.kinds, drawing2d, specExtraction] });
    const effect = (container: HTMLElement, kind: string) => panel(container, kind).querySelector('[data-rt-effect]')?.textContent;
    const en = renderView();
    await screen.findByText('2D drawing', { selector: 'h2' });
    // one slot whose owner has no list: the Model management default, never "the list of Main agent" (U10 finding 3)
    expect(effect(en.container, 'drawing_2d'))
      .toBe(`${AFTER_TAKEOVER} the default model of Assistant, set in Model management (the list of Main agent sets it once that list is saved).`);
    // two such slots: the plural form, chosen by their number
    expect(effect(en.container, 'assembly')).toBe(`${AFTER_TAKEOVER} the default model of Modeling, which the list of Part model sets, and the default models of Assistant, Process planning, set in Model management (the lists of Main agent, Spec extraction set them once those lists are saved).`);
    en.unmount();

    const zh = renderView('zh');
    await screen.findByText('二维出图', { selector: 'h2' });
    // one owner: no "等" (Chinese has one plural form, so the form is never chosen by Intl.PluralRules); names in quotation marks
    expect(effect(zh.container, 'drawing_2d'))
      .toBe('接管开启时生效（“最终兜底模型”面板中的开关）。关闭时，这类请求使用“助手”用途的默认模型（在模型管理中设定；“主 Agent”的列表保存后由该列表设定）。');
    expect(effect(zh.container, 'assembly')).toBe('接管开启时生效（“最终兜底模型”面板中的开关）。关闭时，这类请求使用“建模”用途的默认模型（由“零件建模”的列表设定），以及“助手”、“工艺规划”用途的默认模型（在模型管理中设定；“主 Agent”、“规格提取”的列表保存后分别由这些列表设定）。');
    zh.unmount();

    // once Main agent has a list, 2D drawing names that list
    mocks.getRoutingKinds.mockResolvedValue({ ...data, kinds: [data.kinds[0], data.kinds[1], { ...mainAgent(), version: 1, entries: [kindEntry(ALPHA, 1)] }, drawing2d] });
    const listed = renderView();
    await screen.findByText('2D drawing', { selector: 'h2' });
    expect(effect(listed.container, 'drawing_2d')).toBe(`${AFTER_TAKEOVER} the default model of Assistant, which the list of Main agent sets.`);
  });

  it('marks each position, the readiness per slot and only the warnings the server sent', async () => {
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    expect(within(box).getByText('List version 2')).toBeTruthy();
    expect(within(box).getByText('Reason: Beta is cheaper')).toBeTruthy();
    const [alpha, beta] = rows(box);
    expect(alpha.dataset.rtRole).toBe('first');
    expect(within(alpha).getByText('First')).toBeTruthy();
    expect(within(alpha).getByText('Ready: Modeling')).toBeTruthy();
    expect(within(alpha).getByText('Can serve this kind')).toBeTruthy();
    expect(within(alpha).getByText('route aaaaaa')).toBeTruthy();
    expect(alpha.querySelector('[data-rt-warning]')).toBeNull();
    expect(within(beta).getByText('Fallback')).toBeTruthy();
    expect(beta.querySelector('[data-rt-warning="route_unknown"]')?.textContent).toContain('Its provider route is not known yet: run the connection test again.');
  });

  it('shows the partial_slots warning of a model ready for only some of a kind’s slots (Review G2, step 13 O4)', async () => {
    const asm = { ...assembly(), version: 1, source: 'edit', entries: [kindEntry(ALPHA, 1, {
      slots: { modeling: { ready: true, issue_codes: [] }, assistant: { ready: false, issue_codes: ['unsupported_capability'] }, planning: { ready: true, issue_codes: [] } },
      warnings: ['partial_slots'],
    })] } as RoutingKindView;
    mocks.getRoutingKinds.mockResolvedValue({ ...kinds(), kinds: [partModel(), asm, mainAgent()] });
    const { container } = renderView();
    await screen.findByText('Part model');
    const [alpha] = rows(panel(container, 'assembly'));
    expect(alpha.querySelector('[data-rt-warning="partial_slots"]')?.textContent).toContain('Ready for only some of this kind’s slots; the others skip it.');
    expect(within(alpha).getByText('Can serve this kind')).toBeTruthy();
    expect(within(alpha).getByText('Not ready: Assistant')).toBeTruthy();
  });

  it('shows the chain preview of the saved list with skip reasons and the route warning of each chain', async () => {
    const { container } = renderView();
    await screen.findByText('Part model');
    const part = panel(container, 'part_model').querySelector('[data-rt-chain="modeling"]') as HTMLElement;
    expect(within(part).getByText('Chain preview')).toBeTruthy();
    const steps = [...part.querySelectorAll<HTMLElement>('[data-rt-step]')];
    expect(steps.map((s) => s.dataset.rtSkip)).toEqual(['none', 'not_ready', 'absent']);
    expect(within(steps[0]).getByText('Can serve')).toBeTruthy();
    expect(within(steps[1]).getByText('Skipped: not ready')).toBeTruthy();
    expect(within(steps[1]).getByText('Model detection failed; retry detection').getAttribute('title')).toBe('model_probe_failed');
    expect(within(steps[2]).getByText('Final fallback')).toBeTruthy();
    expect(within(steps[2]).getByText('No model at this step')).toBeTruthy();
    expect(part.querySelector('[data-rt-route-warning]')?.textContent).toBe('Only one step of this chain can serve now; if it fails, no other step takes over.');

    const asm = panel(container, 'assembly');
    expect([...asm.querySelectorAll('[data-rt-chain] > h3')].map((h) => h.textContent)).toEqual(['Chain preview: Modeling', 'Chain preview: Assistant', 'Chain preview: Process planning']);
    expect(asm.querySelector('[data-rt-chain="modeling"] [data-rt-route-warning="single_route"]')?.textContent).toBe(SINGLE_ROUTE);
    expect(asm.querySelector('[data-rt-chain="assistant"] [data-rt-route-warning="no_step"]')?.textContent).toBe('No step of this chain can serve now.');
    expect(asm.querySelector('[data-rt-chain="planning"] [data-rt-route-warning]')).toBeNull();
    expect(within(asm.querySelector('[data-rt-chain="modeling"] [data-rt-step="1"]') as HTMLElement).getByText('Current default')).toBeTruthy();
    // a code or skip this web does not know is shown as sent
    const planning3 = asm.querySelector('[data-rt-chain="planning"] [data-rt-step="3"]') as HTMLElement;
    expect(within(planning3).getByText('Skipped: teleported')).toBeTruthy();
    expect(within(planning3).getByText('brand_new_code')).toBeTruthy();
  });

  it('never shows an address, a key or a host: a route is the first characters of its id', async () => {
    const { container } = renderView();
    await screen.findByText('Part model');
    const text = container.textContent ?? '';
    for (const leak of LEAKS) expect(text, leak).not.toContain(leak);
    expect(container.innerHTML).not.toContain('gw.example.test');
    expect(text).toContain('route aaaaaa');
    expect(text).not.toContain(ROUTES.a);
  });

  it('shows a failed load with a retry that reads both again', async () => {
    mocks.getRoutingKinds.mockRejectedValueOnce(new ApiError(500, 'server_error', 'boom'));
    const user = userEvent.setup();
    renderView();
    await user.click(await screen.findByRole('button', { name: /Retry/ }));
    expect(await screen.findByText('Part model')).toBeTruthy();
    expect(mocks.getRoutingKinds).toHaveBeenCalledTimes(2);
    expect(mocks.getRoutingSettings).toHaveBeenCalledTimes(2);
  });

  it('has its strings in Chinese', async () => {
    const { container } = renderView('zh');
    await screen.findByText('最终兜底模型', { selector: 'h2' });
    expect(within(fallbackPanel(container)).getByText('此模型可能收到所有类别请求的内容（文字、上下文、私有上下文和图纸）。选择它，即表示允许向它发送这些内容。')).toBeTruthy();
    const box = panel(container, 'part_model');
    expect(within(box).getByText('这类请求的内容（文字、上下文、私有上下文和图纸）可能发送给此列表中的每个模型。把模型加入列表，即表示允许向它发送这些内容。')).toBeTruthy();
    expect(within(rows(box)[0]).getByText('首选')).toBeTruthy();
    expect(within(rows(box)[1]).getByText('备选')).toBeTruthy();
    expect(within(box).getByText('跳过：未就绪')).toBeTruthy();
    expect(within(box).getByRole('button', { name: /保存列表/ })).toBeTruthy();
    const fallback = fallbackPanel(container);
    expect(within(fallback).getByRole('checkbox', { name: /^接管：/ })).toBeTruthy();
    expect(within(fallback).getByText('开启接管后，当第一个模型无法处理时，请求的内容可能会发送给该类别的第二个模型以及最终兜底模型。')).toBeTruthy();
    expect(within(fallback).getByRole('button', { name: /保存设置/ })).toBeTruthy();
  });
});

describe('lists and order: editing a list', () => {
  it('reorders, removes and adds, offers an unusable model disabled with its reasons, and saves the whole list with a reason', async () => {
    const after = partModel({ version: 3, entries: [kindEntry(BETA, 1), kindEntry(entry('d', 'Delta', 'del-d'), 2)] });
    mocks.putRoutingList.mockResolvedValue(after);
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    const save = within(box).getByRole('button', { name: /Save list/ });
    expect(save).toHaveProperty('disabled', true);
    await user.click(within(box).getByRole('button', { name: 'Move Beta up' }));
    expect(rows(box).map((r) => r.dataset.rtEntry)).toEqual(['b', 'a']);
    expect(within(rows(box)[0]).getByText('First')).toBeTruthy();
    expect(within(box).getByRole('button', { name: 'Move Beta up' })).toHaveProperty('disabled', true);
    await user.click(within(box).getByRole('button', { name: 'Remove Alpha from the list' }));
    const add = within(box).getByLabelText('Add a model') as HTMLSelectElement;
    const gamma = [...add.options].find((o) => o.value === 'c') as HTMLOptionElement;
    expect(gamma.disabled).toBe(true);
    expect(gamma.textContent).toBe('Gamma — cannot serve this kind: The model configuration is disabled');
    expect([...add.options].map((o) => o.value)).toEqual(['', 'a', 'c', 'd']);
    await user.selectOptions(add, 'd');
    await user.click(within(box).getByRole('button', { name: /^Add$/ }));
    expect(rows(box).map((r) => r.dataset.rtEntry)).toEqual(['b', 'd']);
    expect(within(rows(box)[1]).getByText('Not saved yet')).toBeTruthy();
    expect(within(box).getByText('Unsaved changes')).toBeTruthy();
    expect(save).toHaveProperty('disabled', true); // no reason yet
    await user.type(within(box).getByLabelText('Reason'), '  Delta replaces Alpha ');
    mocks.getRoutingKinds.mockResolvedValue(kinds(after)); // what the server holds once the write committed
    await user.click(save);
    expect(mocks.putRoutingList).toHaveBeenCalledWith('part_model', { expected_version: 2, config_ids: ['b', 'd'], reason: 'Delta replaces Alpha' });
    expect(await within(box).findByText('Saved as list version 3.')).toBeTruthy();
    expect(within(box).getByText('List version 3')).toBeTruthy();
    // an owner list moves its slot's default: both reads run again in the background, and the same version keeps the view
    await waitFor(() => expect(mocks.getRoutingKinds).toHaveBeenCalledTimes(2));
    expect(mocks.getRoutingSettings).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(within(box).getByText('Saved as list version 3.')).toBeTruthy());
    expect(rows(box).map((r) => r.dataset.rtEntry)).toEqual(['b', 'd']);
  });

  it('on a version conflict keeps the draft and offers a reload, which replaces it with the current list', async () => {
    mocks.putRoutingList.mockRejectedValue(conflict());
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    await user.click(within(box).getByRole('button', { name: 'Move Beta up' }));
    await user.type(within(box).getByLabelText('Reason'), 'Beta first');
    await user.click(within(box).getByRole('button', { name: /Save list/ }));
    const alert = await within(box).findByRole('alert');
    expect(alert.textContent).toContain(CONFLICT);
    expect(rows(box).map((r) => r.dataset.rtEntry)).toEqual(['b', 'a']);
    expect((within(box).getByLabelText('Reason') as HTMLInputElement).value).toBe('Beta first');
    expect(within(box).getByRole('button', { name: /Save list/ })).toHaveProperty('disabled', true);
    mocks.getRoutingKinds.mockResolvedValue(kinds(partModel({ version: 3, reason: 'someone else', entries: [kindEntry(ALPHA, 1)] })));
    await user.click(within(alert).getByRole('button', { name: /Reload/ }));
    await waitFor(() => expect(within(panel(container, 'part_model')).getByText('List version 3')).toBeTruthy());
    expect(rows(panel(container, 'part_model')).map((r) => r.dataset.rtEntry)).toEqual(['a']);
    expect(within(panel(container, 'part_model')).queryByText(CONFLICT)).toBeNull();
  });

  it('names every model a refusal names, with its reasons', async () => {
    mocks.putRoutingList.mockRejectedValue(new ApiError(409, 'model_not_usable', 'a model cannot serve this kind', {
      kind: 'part_model', entries: [{ config_id: 'b', label: 'Beta', issue_codes: ['config_disabled', 'brand_new_code'] }, { config_id: 'e', label: null, issue_codes: ['config_gone'] }],
    }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    await user.click(within(box).getByRole('button', { name: 'Move Beta up' }));
    await user.type(within(box).getByLabelText('Reason'), 'Beta first');
    await user.click(within(box).getByRole('button', { name: /Save list/ }));
    expect(await within(box).findByText('A model cannot serve this kind; nothing was saved.')).toBeTruthy();
    const refused = box.querySelector('[data-rt-refused]') as HTMLElement;
    expect([...refused.querySelectorAll('li')].map((li) => li.textContent)).toEqual([
      'Beta: The model configuration is disabled, brand_new_code',
      'e: Configuration removed',
    ]);
    expect(rows(box).map((r) => r.dataset.rtEntry)).toEqual(['b', 'a']); // the draft stays
  });

  it('asks to save the list again when another model holds its slot, and lets the same list be saved', async () => {
    mocks.getRoutingSettings.mockResolvedValue(settings({ slots: { modeling: { kind: 'part_model', list_version: 2, config_id: 'a', label: 'Alpha', applied: false }, assistant: null, intake: null, planning: null } }));
    mocks.putRoutingList.mockResolvedValue(partModel({ version: 3 }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    expect(box.querySelector('[data-rt-reapply]')?.textContent).toBe('The Modeling slot is held by another model, not by this list’s first model (Alpha). Save the list again to apply it.');
    expect(panel(container, 'assembly').querySelector('[data-rt-reapply]')).toBeNull();
    const save = within(box).getByRole('button', { name: /Save list/ });
    expect(save).toHaveProperty('disabled', true);
    await user.type(within(box).getByLabelText('Reason'), 'apply again');
    expect(save).toHaveProperty('disabled', false);
    await user.click(save);
    expect(mocks.putRoutingList).toHaveBeenCalledWith('part_model', { expected_version: 2, config_ids: ['a', 'b'], reason: 'apply again' });
  });
});

describe('lists and order: history and undo', () => {
  it('shows the versions with author, time and reason, and undoes the newest after a confirmation with a reason', async () => {
    mocks.getRoutingKindHistory.mockResolvedValue({ items: [listVersion(2, [ALPHA, BETA]), listVersion(1, [ALPHA], { reason: 'Alpha alone' })], total: 2 });
    const undone = partModel({ version: 3, source: 'undo', undo_of_version: 2, reason: 'back to Alpha', entries: [kindEntry(ALPHA, 1)] });
    mocks.undoRoutingList
      .mockRejectedValueOnce(new ApiError(409, 'undo_model_unusable', 'no longer usable', { kind: 'part_model', entries: [{ config_id: 'a', label: 'Alpha', issue_codes: ['config_disabled'] }] }))
      .mockResolvedValueOnce(undone);
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    await user.click(within(box).getByRole('button', { name: /History/ }));
    const history = await waitFor(() => box.querySelector('[data-rt-history]') as HTMLElement);
    await within(history).findByText('Reason: Alpha alone');
    expect(mocks.getRoutingKindHistory).toHaveBeenCalledWith('part_model', { limit: 20, offset: 0 }, expect.anything());
    const versions = [...history.querySelectorAll<HTMLElement>('[data-rt-history-version]')];
    expect(versions.map((v) => v.dataset.rtHistoryVersion)).toEqual(['2', '1']);
    expect(within(versions[0]).getByText('by Ada Admin')).toBeTruthy();
    expect(versions[0].querySelector('time')?.getAttribute('dateTime')).toBe('2026-11-22T08:00:00+00:00');
    expect(within(versions[1]).queryByRole('button', { name: /Undo/ })).toBeNull(); // only the newest can be undone

    await user.click(within(versions[0]).getByRole('button', { name: 'Undo version 2' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Version 3 will hold the models of version 1, checked again now: Alpha.')).toBeTruthy();
    const confirm = within(dialog).getByRole('button', { name: /^Undo$/ });
    expect(confirm).toHaveProperty('disabled', true);
    await user.type(within(dialog).getByLabelText('Reason'), 'back to Alpha');
    await user.click(confirm);
    expect(await within(dialog).findByText('A model of the version before is no longer usable; nothing was undone.')).toBeTruthy();
    expect(within(dialog).getByText('Alpha: The model configuration is disabled')).toBeTruthy();
    expect(mocks.undoRoutingList).toHaveBeenLastCalledWith('part_model', { expected_version: 2, reason: 'back to Alpha' });

    mocks.getRoutingKinds.mockResolvedValue(kinds(undone));
    mocks.getRoutingKindHistory.mockResolvedValue({ items: [listVersion(3, [ALPHA], { source: 'undo', undo_of_version: 2 }), listVersion(2, [ALPHA, BETA]), listVersion(1, [ALPHA])], total: 3 });
    await user.click(within(dialog).getByRole('button', { name: /^Undo$/ }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    const done = within(box).getByText('Version 2 undone.');
    await waitFor(() => expect(document.activeElement).toBe(done)); // the result line takes the focus, not the page start
    expect(within(box.querySelector('[data-rt-version="3"]') as HTMLElement).getByText('Undo of version 2')).toBeTruthy();
    const newest = await waitFor(() => history.querySelector('[data-rt-history-version="3"]') as HTMLElement);
    expect(within(newest).getByText('Undo of version 2')).toBeTruthy();
    expect(within(newest).getByRole('button', { name: 'Undo version 3' })).toBeTruthy();
    expect(within(box).getByText('List version 3')).toBeTruthy();
    expect(rows(box).map((r) => r.dataset.rtEntry)).toEqual(['a']);
  });

  it('a version conflict on undo offers the reload', async () => {
    mocks.getRoutingKindHistory.mockResolvedValue({ items: [listVersion(2, [ALPHA, BETA]), listVersion(1, [])], total: 2 });
    mocks.undoRoutingList.mockRejectedValue(conflict());
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    await user.click(within(box).getByRole('button', { name: /History/ }));
    await user.click(await within(box).findByRole('button', { name: 'Undo version 2' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Version 3 will hold no list.')).toBeTruthy();
    await user.type(within(dialog).getByLabelText('Reason'), 'undo');
    await user.click(within(dialog).getByRole('button', { name: /^Undo$/ }));
    expect(await within(dialog).findByText(CONFLICT)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: /Reload/ }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(mocks.getRoutingKinds).toHaveBeenCalledTimes(2);
  });

  it('pages a history longer than 20 versions, and offers Undo only for the newest on the first page (Review G2, O4)', async () => {
    const versions = (from: number, to: number) => Array.from({ length: from - to + 1 }, (_, i) => listVersion(from - i, [ALPHA]));
    mocks.getRoutingKinds.mockResolvedValue(kinds(partModel({ version: 25 })));
    mocks.getRoutingKindHistory.mockImplementation((_kind: string, q: { offset: number }) =>
      Promise.resolve({ items: q.offset === 0 ? versions(25, 6) : versions(5, 1), total: 25 }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Part model');
    const box = panel(container, 'part_model');
    await user.click(within(box).getByRole('button', { name: /History/ }));
    const history = await waitFor(() => box.querySelector('[data-rt-history]') as HTMLElement);
    await within(history).findByText('1–20 of 25');
    expect(history.querySelectorAll('[data-rt-history-version]')).toHaveLength(20);
    expect(within(history).getAllByRole('button', { name: /^Undo version/ }).map((b) => b.textContent?.trim())).toEqual(['Undo version 25']);
    expect(within(history).getByRole('button', { name: 'Newer versions' })).toHaveProperty('disabled', true);
    await user.click(within(history).getByRole('button', { name: 'Older versions' }));
    await within(history).findByText('21–25 of 25');
    expect(mocks.getRoutingKindHistory).toHaveBeenLastCalledWith('part_model', { limit: 20, offset: 20 }, expect.anything());
    expect([...history.querySelectorAll<HTMLElement>('[data-rt-history-version]')].map((v) => v.dataset.rtHistoryVersion)).toEqual(['5', '4', '3', '2', '1']);
    expect(within(history).queryByRole('button', { name: /^Undo version/ })).toBeNull();
    expect(within(history).getByRole('button', { name: 'Older versions' })).toHaveProperty('disabled', true);
    await user.click(within(history).getByRole('button', { name: 'Newer versions' }));
    await within(history).findByText('1–20 of 25');
  });
});

describe('lists and order: the final fallback', () => {
  it('offers every configuration with whether it can serve a kind, and saves the choice or none with a reason', async () => {
    mocks.putRoutingSettings.mockResolvedValueOnce(settings({ version: 2, final_fallback: { entry: BETA, exists: true, usable: true, fit: { part_model: { usable: true, issue_codes: [] } } } }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    const select = within(box).getByLabelText('Final fallback model') as HTMLSelectElement;
    expect(select.value).toBe('a');
    expect([...select.options].map((o) => [o.value, o.textContent, o.disabled])).toEqual([
      ['', 'None (no final fallback)', false],
      ['a', 'Alpha — can serve 3 kinds', false],
      ['b', 'Beta — can serve 2 kinds', false],
      ['c', 'Gamma — can serve no kind', true],
      ['d', 'Delta — can serve 2 kinds', false],
    ]);
    const save = within(box).getByRole('button', { name: /Save settings/ });
    await user.selectOptions(select, 'b');
    expect(save).toHaveProperty('disabled', true);
    await user.type(within(box).getByLabelText('Reason'), 'Beta as fallback');
    await user.click(save);
    expect(mocks.putRoutingSettings).toHaveBeenCalledWith({ expected_version: 1, final_fallback_config_id: 'b', reason: 'Beta as fallback' });
    expect(await within(box).findByText('Saved as settings version 2.')).toBeTruthy();
    await waitFor(() => expect(mocks.getRoutingKinds).toHaveBeenCalledTimes(2)); // the chains' step 3 changed

    mocks.putRoutingSettings.mockResolvedValueOnce(settings({ version: 3, final_fallback: null }));
    await user.selectOptions(within(box).getByLabelText('Final fallback model'), '');
    await user.type(within(box).getByLabelText('Reason'), 'no fallback');
    await user.click(within(box).getByRole('button', { name: /Save settings/ }));
    expect(mocks.putRoutingSettings).toHaveBeenLastCalledWith({ expected_version: 2, final_fallback_config_id: null, reason: 'no fallback' });
    expect(await within(box).findByText('No final fallback: no chain has a step 3.')).toBeTruthy();
  });

  it('names a final fallback whose configuration was removed, in the panel and in the select', async () => {
    const zeta = { ...ALPHA, config_id: 'z', label: 'Zeta', model_id: 'zet-z' };
    mocks.getRoutingSettings.mockResolvedValue(settings({ final_fallback: { entry: zeta, exists: false, usable: false, fit: { part_model: { usable: false, issue_codes: ['config_gone'] } } } }));
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    expect(within(box.querySelector('[data-rt-fallback-current]') as HTMLElement).getByText('Configuration removed')).toBeTruthy();
    expect(within(box).getByText('Part model: no').getAttribute('title')).toBe('Configuration removed');
    const select = within(box).getByLabelText('Final fallback model') as HTMLSelectElement;
    expect(select.value).toBe('z');
    const option = select.selectedOptions[0];
    expect([option.textContent, option.disabled]).toEqual(['Zeta — configuration removed', true]);
  });

  it('keeps the choice on a version conflict and undoes the newest settings version from its history', async () => {
    mocks.putRoutingSettings.mockRejectedValue(conflict());
    mocks.getRoutingSettingsHistory.mockResolvedValue({ items: [
      { version: 1, source: 'edit', undo_of_version: null, reason: 'first fallback', author: ADA, created_at: '2026-11-21T08:00:00+00:00', final_fallback: ALPHA, takeover_enabled: false, proposals_enabled: false, quiet_period_s: null },
    ], total: 1 });
    mocks.undoRoutingSettings.mockResolvedValue(settings({ version: 2, source: 'undo', undo_of_version: 1, final_fallback: null }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    await user.selectOptions(within(box).getByLabelText('Final fallback model'), 'd');
    await user.type(within(box).getByLabelText('Reason'), 'Delta');
    await user.click(within(box).getByRole('button', { name: /Save settings/ }));
    expect((await within(box).findByRole('alert')).textContent).toContain(CONFLICT);
    expect((within(box).getByLabelText('Final fallback model') as HTMLSelectElement).value).toBe('d');

    await user.click(within(box).getByRole('button', { name: /History/ }));
    await user.click(await within(box).findByRole('button', { name: 'Undo version 1' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Version 2 will have no final fallback.')).toBeTruthy();
    await user.type(within(dialog).getByLabelText('Reason'), 'remove it');
    await user.click(within(dialog).getByRole('button', { name: /^Undo$/ }));
    expect(mocks.undoRoutingSettings).toHaveBeenCalledWith({ expected_version: 1, reason: 'remove it' });
    await waitFor(() => expect(within(box).getByText('Settings version 2')).toBeTruthy());
    expect(within(box).getByText('No final fallback: no chain has a step 3.')).toBeTruthy();
  });
});

describe('lists and order: the takeover switch (routing R2)', () => {
  it('turns takeover on with a reason, sending the switch with the current fallback, and shows the saved value', async () => {
    mocks.putRoutingSettings.mockResolvedValueOnce(settings({ version: 2, takeover_enabled: true }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    const save = within(box).getByRole('button', { name: /Save settings/ });
    expect(save).toHaveProperty('disabled', true);
    await user.click(within(box).getByRole('checkbox', { name: TAKEOVER }));
    expect(within(box).getByText('Unsaved changes')).toBeTruthy();
    expect(save).toHaveProperty('disabled', true); // a reason first
    await user.type(within(box).getByLabelText('Reason'), 'second route works');
    await user.click(save);
    expect(mocks.putRoutingSettings).toHaveBeenCalledWith({ expected_version: 1, final_fallback_config_id: 'a', takeover_enabled: true, reason: 'second route works' });
    expect(await within(box).findByText('Saved as settings version 2.')).toBeTruthy();
    expect(box.querySelector('[data-rt-takeover-saved]')?.textContent).toBe('Saved: on. A change applies to requests that start after it.');
    expect((within(box).getByRole('checkbox', { name: TAKEOVER }) as HTMLInputElement).checked).toBe(true);
  });

  it('unticking back to the saved value is not a change; a conflict keeps the draft', async () => {
    mocks.putRoutingSettings.mockRejectedValue(conflict());
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    const takeover = within(box).getByRole('checkbox', { name: TAKEOVER }) as HTMLInputElement;
    await user.click(takeover);
    await user.click(takeover);
    expect(within(box).queryByText('Unsaved changes')).toBeNull();
    await user.click(takeover);
    await user.type(within(box).getByLabelText('Reason'), 'on');
    await user.click(within(box).getByRole('button', { name: /Save settings/ }));
    expect((await within(box).findByRole('alert')).textContent).toContain(CONFLICT);
    expect(takeover.checked).toBe(true);
  });

  it('names the takeover state an undo restores, and marks history versions with takeover on', async () => {
    mocks.getRoutingSettings.mockResolvedValue(settings({ version: 2, takeover_enabled: true }));
    mocks.getRoutingSettingsHistory.mockResolvedValue({ items: [
      { version: 2, source: 'edit', undo_of_version: null, reason: 'on', author: ADA, created_at: '2026-11-22T08:00:00+00:00', final_fallback: ALPHA, takeover_enabled: true, proposals_enabled: false, quiet_period_s: null },
      { version: 1, source: 'edit', undo_of_version: null, reason: 'first fallback', author: ADA, created_at: '2026-11-21T08:00:00+00:00', final_fallback: ALPHA, takeover_enabled: false, proposals_enabled: false, quiet_period_s: null },
    ], total: 2 });
    mocks.undoRoutingSettings.mockResolvedValue(settings({ version: 3, source: 'undo', undo_of_version: 2 }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    expect((within(box).getByRole('checkbox', { name: TAKEOVER }) as HTMLInputElement).checked).toBe(true);
    await user.click(within(box).getByRole('button', { name: /History/ }));
    expect(await within(box).findByText('Final fallback: Alpha, takeover on')).toBeTruthy();
    await user.click(await within(box).findByRole('button', { name: 'Undo version 2' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Version 3 will have the final fallback of version 1, checked again now: Alpha. Takeover will be off.')).toBeTruthy();
  });
});

describe('lists and order: the hang-cover switch (routing R2 part B)', () => {
  it('shows the switch beside the takeover switch with its own notice and saved value', async () => {
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    const cover = within(box).getByRole('checkbox', { name: HANG_COVER }) as HTMLInputElement;
    expect(cover.checked).toBe(false);
    expect(document.getElementById(cover.getAttribute('aria-describedby') ?? '')?.textContent).toBe(HANG_COVER_NOTICE);
    expect(box.querySelector('[data-rt-hang-cover-saved]')?.textContent).toBe('Saved: off. A change applies to requests that start after it.');
    expect(box.querySelector('[data-rt-switches]')).toBeNull();  // written now, not "stored for later"
  });

  it('turns hang cover on with a reason, sending only that switch with the current fallback, and shows the saved value', async () => {
    mocks.putRoutingSettings.mockResolvedValueOnce(settings({ version: 2, hang_cover_enabled: true }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    const save = within(box).getByRole('button', { name: /Save settings/ });
    const cover = within(box).getByRole('checkbox', { name: HANG_COVER }) as HTMLInputElement;
    await user.click(cover);
    await user.click(cover);
    expect(within(box).queryByText('Unsaved changes')).toBeNull();  // back to the saved value: no change
    await user.click(cover);
    expect(within(box).getByText('Unsaved changes')).toBeTruthy();
    expect(save).toHaveProperty('disabled', true); // a reason first
    await user.type(within(box).getByLabelText('Reason'), 'cover hangs');
    await user.click(save);
    expect(mocks.putRoutingSettings).toHaveBeenCalledWith({ expected_version: 1, final_fallback_config_id: 'a', hang_cover_enabled: true, reason: 'cover hangs' });
    expect(await within(box).findByText('Saved as settings version 2.')).toBeTruthy();
    expect(box.querySelector('[data-rt-hang-cover-saved]')?.textContent).toBe('Saved: on. A change applies to requests that start after it.');
    expect((within(box).getByRole('checkbox', { name: HANG_COVER }) as HTMLInputElement).checked).toBe(true);
    expect((within(box).getByRole('checkbox', { name: TAKEOVER }) as HTMLInputElement).checked).toBe(false);
  });

  it('names the hang-cover state an undo restores, and marks history versions with hang cover on', async () => {
    mocks.getRoutingSettings.mockResolvedValue(settings({ version: 2, takeover_enabled: true, hang_cover_enabled: true }));
    mocks.getRoutingSettingsHistory.mockResolvedValue({ items: [
      { version: 2, source: 'edit', undo_of_version: null, reason: 'on', author: ADA, created_at: '2026-11-22T08:00:00+00:00', final_fallback: ALPHA, takeover_enabled: true, hang_cover_enabled: true, proposals_enabled: false, quiet_period_s: null },
      { version: 1, source: 'edit', undo_of_version: null, reason: 'first fallback', author: ADA, created_at: '2026-11-21T08:00:00+00:00', final_fallback: ALPHA, takeover_enabled: true, hang_cover_enabled: false, proposals_enabled: false, quiet_period_s: null },
    ], total: 2 });
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    await user.click(within(box).getByRole('button', { name: /History/ }));
    expect(await within(box).findByText('Final fallback: Alpha, takeover on, hang cover on')).toBeTruthy();
    await user.click(await within(box).findByRole('button', { name: 'Undo version 2' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Version 3 will have the final fallback of version 1, checked again now: Alpha. Hang cover will be off.')).toBeTruthy();
  });
});

describe('lists and order: the proposal switch and the quiet period (routing R4)', () => {
  it('turns proposals on with a reason, sending only that switch, and shows the saved value', async () => {
    mocks.putRoutingSettings.mockResolvedValueOnce(settings({ version: 2, proposals_enabled: true }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    const save = within(box).getByRole('button', { name: /Save settings/ });
    const proposals = within(box).getByRole('checkbox', { name: PROPOSALS }) as HTMLInputElement;
    await user.click(proposals);
    await user.click(proposals);
    expect(within(box).queryByText('Unsaved changes')).toBeNull();  // back to the saved value: no change
    await user.click(proposals);
    expect(within(box).getByText('Unsaved changes')).toBeTruthy();
    await user.type(within(box).getByLabelText('Reason'), 'propose');
    await user.click(save);
    expect(mocks.putRoutingSettings).toHaveBeenCalledWith({ expected_version: 1, final_fallback_config_id: 'a', proposals_enabled: true, reason: 'propose' });
    expect(await within(box).findByText('Saved as settings version 2.')).toBeTruthy();
    expect(box.querySelector('[data-rt-proposals-saved]')?.textContent).toBe('Saved: on. The next hourly check uses it.');
  });

  it('sends the quiet period in seconds only when changed, refuses a value out of range, and empties it back to the kind’s window', async () => {
    mocks.getRoutingSettings.mockResolvedValue(settings({ quiet_period_s: 86400 }));
    mocks.putRoutingSettings.mockResolvedValueOnce(settings({ version: 2, quiet_period_s: 172800 }))
      .mockResolvedValueOnce(settings({ version: 3, quiet_period_s: null }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    const quiet = within(box).getByLabelText(QUIET) as HTMLInputElement;
    expect(quiet.value).toBe('24');
    const hint = () => document.getElementById(quiet.getAttribute('aria-describedby') ?? '')?.textContent;
    expect(hint()).toBe('Empty: the kind’s window. Saved: 1 d.');
    const save = within(box).getByRole('button', { name: /Save settings/ });
    await user.type(within(box).getByLabelText('Reason'), 'longer quiet');
    expect(save).toHaveProperty('disabled', true);  // nothing changed yet
    await user.clear(quiet);
    await user.type(quiet, '721');
    expect(quiet.getAttribute('aria-invalid')).toBe('true');
    expect(hint()).toBe('Whole hours from 1 to 720, or empty for the kind’s window.');
    expect(save).toHaveProperty('disabled', true);
    await user.clear(quiet);
    await user.type(quiet, '48');
    await user.click(save);
    expect(mocks.putRoutingSettings).toHaveBeenLastCalledWith({ expected_version: 1, final_fallback_config_id: 'a', quiet_period_s: 172800, reason: 'longer quiet' });
    await within(box).findByText('Saved as settings version 2.');
    expect((within(box).getByLabelText(QUIET) as HTMLInputElement).value).toBe('48');

    await user.clear(within(box).getByLabelText(QUIET));
    await user.type(within(box).getByLabelText('Reason'), 'window');
    await user.click(save);
    // null: the kind's window (absent would keep the stored value)
    expect(mocks.putRoutingSettings).toHaveBeenLastCalledWith({ expected_version: 2, final_fallback_config_id: 'a', quiet_period_s: null, reason: 'window' });
    await within(box).findByText('Saved as settings version 3.');
  });

  it('a fallback-only save sends neither proposal switch', async () => {
    mocks.getRoutingSettings.mockResolvedValue(settings({ proposals_enabled: true, quiet_period_s: 7200 }));
    mocks.putRoutingSettings.mockResolvedValueOnce(settings({ version: 2, proposals_enabled: true, quiet_period_s: 7200, final_fallback: null }));
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    await user.selectOptions(within(box).getByLabelText('Final fallback model'), '');
    await user.type(within(box).getByLabelText('Reason'), 'no fallback');
    await user.click(within(box).getByRole('button', { name: /Save settings/ }));
    expect(mocks.putRoutingSettings).toHaveBeenCalledWith({ expected_version: 1, final_fallback_config_id: null, reason: 'no fallback' });
  });

  it('names the proposal switches an undo restores, and marks history versions with them', async () => {
    mocks.getRoutingSettings.mockResolvedValue(settings({ version: 2, proposals_enabled: true, quiet_period_s: 7200 }));
    mocks.getRoutingSettingsHistory.mockResolvedValue({ items: [
      { version: 2, source: 'edit', undo_of_version: null, reason: 'on', author: ADA, created_at: '2026-11-22T08:00:00+00:00', final_fallback: ALPHA, takeover_enabled: false, hang_cover_enabled: false, proposals_enabled: true, quiet_period_s: 7200 },
      { version: 1, source: 'edit', undo_of_version: null, reason: 'first fallback', author: ADA, created_at: '2026-11-21T08:00:00+00:00', final_fallback: ALPHA, takeover_enabled: false, hang_cover_enabled: false, proposals_enabled: false, quiet_period_s: null },
    ], total: 2 });
    const user = userEvent.setup();
    const { container } = renderView();
    await screen.findByText('Final fallback', { selector: 'h2' });
    const box = fallbackPanel(container);
    await user.click(within(box).getByRole('button', { name: /History/ }));
    expect(await within(box).findByText('Final fallback: Alpha, proposals on, quiet period 2 h')).toBeTruthy();
    await user.click(await within(box).findByRole('button', { name: 'Undo version 2' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Version 3 will have the final fallback of version 1, checked again now: Alpha. Proposals will be off. The quiet period will be the kind’s window.')).toBeTruthy();
  });
});
