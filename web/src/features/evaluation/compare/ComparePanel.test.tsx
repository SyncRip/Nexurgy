// @vitest-environment jsdom
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../api/client';
import type { CompareRequest, CompareResult, CompareSubject } from '../../../api/evaluations';
import { I18nProvider } from '../../../i18n/I18nProvider';
import { CompareNotice, CompareProvider } from './CompareContext';
import ComparePanel from './ComparePanel';
import { canSave, editDraft, emptyDraft, markBody, previewFile, refusalOf } from './model';

const mocks = vi.hoisted(() => ({
  listCompareRequests: vi.fn(), getCompareRequest: vi.fn(), getCompareFile: vi.fn(), postCompareMark: vi.fn(), postCompareSkip: vi.fn(),
}));
vi.mock('../../../api/evaluations', async (original) => ({ ...(await original<typeof import('../../../api/evaluations')>()), ...mocks }));
const caps = vi.hoisted(() => ({ evaluation: true as boolean | undefined }));
vi.mock('../../../api/capabilities', async (original) => {
  const real = await original<typeof import('../../../api/capabilities')>();
  return {
    ...real,
    useCapabilities: () => ({
      status: 'ready', data: { features: caps.evaluation === undefined ? {} : { evaluation: caps.evaluation } }, features: {}, error: null,
      loading: false, checkedAt: null, legacy: false, settled: null, refresh: () => {},
    }),
  };
});
vi.mock('../../../prefs/ThemeProvider', () => ({ useTheme: () => ({ resolved: 'light' }) }));
const viewer = vi.hoisted(() => ({ setMesh: vi.fn(), setAppearance: vi.fn(), dispose: vi.fn() }));
vi.mock('../../../three/viewer', () => ({
  MeshViewer: class {
    setGridVisible() {}
    setAppearance = viewer.setAppearance;
    setMesh = viewer.setMesh;
    async setGlb() {}
    snapshot() { return 'data:image/png;base64,AAAA'; }
    dispose = viewer.dispose;
  },
}));

const ROOT = 'aaaaaaaa-0000-4000-8000-000000000001';
const SUBJECT = 'bbbbbbbb-0000-4000-8000-000000000002';
const CONVERSATION = 'cccccccc-0000-4000-8000-000000000003';
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// Values a careless view could leak: the panel must never render any of them, even when a newer server sent them.
const CANARY = {
  model: 'gpt-canary-7', provider: 'canary-provider', model_config_id: 'dddddddd-0000-4000-8000-00000000c0f1', origin: 'served',
  served: true, served_rank: 'first', wall_ms: 98765, produced_at: '2026-11-23T08:09:10+00:00', content_digest: 'feedface'.repeat(8),
  config_version: 4242, prompt_versions: { modeling: 'canary-prompt-v9' },
};
const LEAKS = ['gpt-canary-7', 'canary-provider', 'dddddddd-0000-4000-8000-00000000c0f1', '98765', 'feedface', '4242', 'canary-prompt-v9', 'tok-A-secret', 'tok-B-secret'];

const check = { status: 'passed', scope: 'full', scope_reasons: [], items_total: 4, items_failed: 0, items_not_evaluated: 1, unrequested: 0, features: 'passed' };
const result = (label: string, over: Partial<CompareResult> = {}): CompareResult =>
  ({ label, status: 'succeeded', check, files: ['model.step'], mark: null, token: `tok-${label}-secret`, ...CANARY, ...over } as CompareResult);
const subject = (over: Partial<CompareSubject> = {}): CompareSubject => ({
  id: SUBJECT, task_kind: 'part_model', request_kind: 'model_create', operation_id: ROOT, state: 'ready',
  expires_at: '2026-12-23T00:00:00+00:00', results: [result('A'), result('B', { status: 'failed', check: null, files: [] })],
  marked: false, reviews: null, ...over,
});
const request = (...subjects: CompareSubject[]): CompareRequest => ({ root_op_id: ROOT, subjects: subjects.length ? subjects : [subject()] });

const renderPanel = (onClose = vi.fn()) => {
  localStorage.setItem('partroute.lang', 'en');
  return render(<I18nProvider><ComparePanel rootOpId={ROOT} onClose={onClose} /></I18nProvider>);
};
const dialog = () => screen.findByRole('dialog');
const card = async (label: string) => (await dialog()).querySelector<HTMLElement>(`[data-cmp-label="${label}"]`)!;

beforeEach(() => {
  vi.clearAllMocks();
  caps.evaluation = true;
  mocks.getCompareRequest.mockResolvedValue(request());
  mocks.listCompareRequests.mockResolvedValue({ items: [] });
});

describe('comparison panel', () => {
  it('shows results by label only: no model, provider, served flag, time, digest or token, even when sent', async () => {
    renderPanel();
    const box = await dialog();
    expect(await within(box).findByText('Result A')).toBeTruthy();
    expect(within(box).getByText('Result B')).toBeTruthy();
    expect(within(box).getByText('Built')).toBeTruthy();
    expect(within(box).getByText('Not built')).toBeTruthy();
    expect(within(box).getByText('Check: passed')).toBeTruthy();
    expect(within(box).getByText('No check: nothing was built.')).toBeTruthy();
    const html = box.outerHTML;
    for (const leak of LEAKS) expect(html).not.toContain(leak);
    // no word that names who made a result or which one the person was given
    expect(box.textContent).not.toMatch(/served|provider|model|gpt|openai|gemini/i);
    const attributes = [...box.querySelectorAll('*')].flatMap((el) => ['aria-label', 'title', 'alt'].map((a) => el.getAttribute(a) ?? ''));
    expect(attributes.join(' ')).not.toMatch(/served|provider|model|gpt/i);
    // files only as listed: A offers STEP, B (not built) nothing
    expect(within(await card('A')).getByRole('button', { name: 'Download result A as STEP' })).toBeTruthy();
    expect(within(await card('B')).queryByRole('button', { name: /Download/ })).toBeNull();
    expect(within(await card('A')).queryByRole('button', { name: /GLB/ })).toBeNull();
  });

  it('draws the 3D view from the listed mesh in the default colours, the same for every result', async () => {
    mocks.getCompareRequest.mockResolvedValue(request(subject({ results: [result('A', { files: ['mesh.json', 'model.step'] })] })));
    mocks.getCompareFile.mockResolvedValue({ text: async () => JSON.stringify({ vertices: [] }) } as unknown as Blob);
    renderPanel();
    expect(await screen.findByAltText('3D view of result A')).toBeTruthy();
    expect(mocks.getCompareFile).toHaveBeenCalledWith(SUBJECT, 'A', 'mesh.json', expect.anything());
    expect(viewer.setAppearance).toHaveBeenCalledWith(null);
    expect(viewer.setMesh).toHaveBeenCalledTimes(1);
  });

  it('sends a mark with the result token, a client request id and a trimmed comment, and keeps focus on save', async () => {
    const marked = subject({ results: [result('A', { mark: 'acceptable' }), result('B', { status: 'failed', check: null, files: [] })] });
    mocks.postCompareMark.mockResolvedValue({ mark: { label: 'A', value: 'acceptable' }, subject: marked });
    const user = userEvent.setup();
    renderPanel();
    const a = await card('A');
    await waitFor(() => expect(within(a).getByText('Your mark: not marked yet')).toBeTruthy());
    const save = within(a).getByRole('button', { name: 'Save mark' });
    expect(save.getAttribute('aria-disabled')).toBe('true');
    await user.click(within(a).getByRole('radio', { name: 'Acceptable' }));
    await user.type(within(a).getByLabelText('Comment (optional)'), '  looks right  ');
    await user.click(save);
    await waitFor(() => expect(mocks.postCompareMark).toHaveBeenCalledTimes(1));
    const [subjectId, label, body] = mocks.postCompareMark.mock.calls[0];
    expect(subjectId).toBe(SUBJECT);
    expect(label).toBe('A');
    expect(body).toEqual({ value: 'acceptable', comment: 'looks right', token: 'tok-A-secret', client_request_id: expect.stringMatching(UUID_RE) });
    expect(await within(a).findByText('Your mark: Acceptable')).toBeTruthy();
    expect(screen.getByText('Mark saved for result A.')).toBeTruthy();
    const after = within(await card('A')).getByRole('button', { name: 'Change mark' });
    expect(document.activeElement).toBe(after);
    // the person's own comment is never read back; the field is empty again
    expect((within(a).getByLabelText('Comment (optional)') as HTMLTextAreaElement).value).toBe('');
  });

  it('skips every unmarked result and shows review texts only once the server returns them', async () => {
    const done = subject({
      results: [result('A', { mark: 'skipped' }), result('B', { status: 'failed', check: null, files: [], mark: 'skipped' })],
      marked: true, reviews: [{ label: 'A', text: 'Holes are where the drawing puts them.' }],
    });
    mocks.postCompareSkip.mockResolvedValue({ skipped: ['A', 'B'], subject: done });
    const user = userEvent.setup();
    renderPanel();
    const box = await dialog();
    await within(box).findByText('Result A');
    expect(within(box).queryByText('Reviews')).toBeNull();
    const skip = within(box).getByRole('button', { name: 'Skip the rest' });
    await user.click(skip);
    await waitFor(() => expect(mocks.postCompareSkip).toHaveBeenCalledTimes(1));
    expect(mocks.postCompareSkip.mock.calls[0][0]).toBe(SUBJECT);
    expect(mocks.postCompareSkip.mock.calls[0][1]).toEqual({ client_request_id: expect.stringMatching(UUID_RE) });
    expect(await within(box).findByText('Skipped: A, B.')).toBeTruthy();
    expect(within(box).getByText('Reviews')).toBeTruthy();
    expect(within(box).getByText('Holes are where the drawing puts them.')).toBeTruthy();
    expect(within(box).getAllByText('Your mark: Skipped')).toHaveLength(2);
    // the button stays (disabled but focusable), so keyboard focus never falls to <body>
    expect(document.activeElement).toBe(skip);
    expect(skip.getAttribute('aria-disabled')).toBe('true');
  });

  it('on subject_changed asks to reload and keeps the draft through the reload', async () => {
    mocks.postCompareMark.mockRejectedValue(new ApiError(409, 'subject_changed', 'changed'));
    const user = userEvent.setup();
    renderPanel();
    const a = await card('A');
    await waitFor(() => expect(within(a).getByRole('radio', { name: 'Not acceptable' })).toBeTruthy());
    await user.click(within(a).getByRole('radio', { name: 'Not acceptable' }));
    await user.type(within(a).getByLabelText('Comment (optional)'), 'wall too thin');
    await user.click(within(a).getByRole('button', { name: 'Save mark' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('The results changed since you opened them.');
    mocks.getCompareRequest.mockResolvedValue(request(subject({ results: [result('A', { token: 'tok-A-new' }), result('B')] })));
    await user.click(within(alert).getByRole('button', { name: 'Reload' }));
    await waitFor(() => expect(mocks.getCompareRequest).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    const fresh = await card('A');
    expect((within(fresh).getByRole('radio', { name: 'Not acceptable' }) as HTMLInputElement).checked).toBe(true);
    expect((within(fresh).getByLabelText('Comment (optional)') as HTMLTextAreaElement).value).toBe('wall too thin');
    await waitFor(() => expect((document.activeElement as HTMLElement).getAttribute('data-cmp-heading')).toBe(SUBJECT));
    mocks.postCompareMark.mockResolvedValue({ mark: { label: 'A', value: 'not_acceptable' }, subject: subject() });
    await user.click(within(fresh).getByRole('button', { name: 'Save mark' }));
    await waitFor(() => expect(mocks.postCompareMark).toHaveBeenCalledTimes(2));
    expect(mocks.postCompareMark.mock.calls[1][2]).toMatchObject({ value: 'not_acceptable', comment: 'wall too thin', token: 'tok-A-new' });
  });

  it('on not_ready shows the subject in progress and moves focus to its heading', async () => {
    mocks.postCompareMark.mockRejectedValue(new ApiError(409, 'not_ready', 'not ready'));
    const user = userEvent.setup();
    renderPanel();
    const a = await card('A');
    await waitFor(() => expect(within(a).getByRole('radio', { name: 'Cannot tell' })).toBeTruthy());
    await user.click(within(a).getByRole('radio', { name: 'Cannot tell' }));
    await user.click(within(a).getByRole('button', { name: 'Save mark' }));
    expect(await screen.findByText('The results are still being produced. Come back later to compare them.')).toBeTruthy();
    expect(screen.queryByText('Result A')).toBeNull();
    await waitFor(() => expect((document.activeElement as HTMLElement).getAttribute('data-cmp-heading')).toBe(SUBJECT));
  });

  it('on a 410 while marking shows the subject expired', async () => {
    mocks.postCompareMark.mockRejectedValue(new ApiError(410, 'evaluation_expired', 'expired'));
    const user = userEvent.setup();
    renderPanel();
    const a = await card('A');
    await waitFor(() => expect(within(a).getByRole('radio', { name: 'Acceptable' })).toBeTruthy());
    await user.click(within(a).getByRole('radio', { name: 'Acceptable' }));
    await user.click(within(a).getByRole('button', { name: 'Save mark' }));
    expect(await screen.findByText('This comparison has expired; its results are no longer kept.')).toBeTruthy();
    expect(screen.queryByRole('radio')).toBeNull();
  });

  it('shows the in-progress, expired and not-available states of a load without any mark control', async () => {
    mocks.getCompareRequest.mockResolvedValue(request(subject({ state: 'in_progress', results: [] })));
    const first = renderPanel();
    expect(await screen.findByText('The results are still being produced. Come back later to compare them.')).toBeTruthy();
    expect(screen.queryByRole('radio')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Skip the rest' })).toBeNull();
    first.unmount();

    mocks.getCompareRequest.mockRejectedValue(new ApiError(410, 'evaluation_expired', 'expired'));
    const second = renderPanel();
    expect(await screen.findByText('This comparison has expired; its results are no longer kept.')).toBeTruthy();
    // nothing to turn on: the empty state's default admin line is not shown (E6 step 12)
    expect(screen.queryByText('An admin can turn it on in Settings.')).toBeNull();
    second.unmount();

    mocks.getCompareRequest.mockRejectedValue(new ApiError(404, 'not_found', 'no'));
    renderPanel();
    expect(await screen.findByText('This comparison is not available.')).toBeTruthy();
  });

  it('names an unknown mark refusal in words and keeps the draft', async () => {
    mocks.postCompareMark.mockRejectedValue(new ApiError(409, 'idempotency_conflict', 'used'));
    const user = userEvent.setup();
    renderPanel();
    const a = await card('A');
    await waitFor(() => expect(within(a).getByRole('radio', { name: 'Acceptable' })).toBeTruthy());
    await user.click(within(a).getByRole('radio', { name: 'Acceptable' }));
    await user.click(within(a).getByRole('button', { name: 'Save mark' }));
    expect((await screen.findByRole('alert')).textContent).toContain('This mark was already sent with another choice.');
    expect((within(a).getByRole('radio', { name: 'Acceptable' }) as HTMLInputElement).checked).toBe(true);
  });

  it('shows Chinese strings', async () => {
    localStorage.setItem('partroute.lang', 'zh');
    render(<I18nProvider><ComparePanel rootOpId={ROOT} onClose={() => {}} /></I18nProvider>);
    expect(await screen.findByText('结果 A')).toBeTruthy();
    expect(screen.getByText('比较结果')).toBeTruthy();
    expect(screen.getAllByText('可接受').length).toBeGreaterThan(0);
  });
});

describe('the card notice and the link', () => {
  const host = (props: { linked?: string | null; onLinkedClose?: () => void } = {}) => {
    localStorage.setItem('partroute.lang', 'en');
    return render(
      <I18nProvider>
        <CompareProvider conversationId={CONVERSATION} endedKey="x" {...props}>
          <CompareNotice opId={ROOT} />
          <CompareNotice opId="other-op" />
        </CompareProvider>
      </I18nProvider>,
    );
  };

  it('shows "Compare results" on the waiting request only and opens the panel from it', async () => {
    mocks.listCompareRequests.mockResolvedValue({ items: [{ root_op_id: ROOT, subjects: [SUBJECT] }] });
    const user = userEvent.setup();
    const { container } = host();
    const button = await screen.findByRole('button', { name: 'Compare results' });
    expect(mocks.listCompareRequests).toHaveBeenCalledWith(CONVERSATION);
    expect(container.querySelectorAll('[data-compare-notice]')).toHaveLength(1);
    expect(container.querySelector(`[data-compare-notice="${ROOT}"]`)).toBeTruthy();
    await user.click(button);
    expect(await screen.findByText('Result A')).toBeTruthy();
    expect(mocks.getCompareRequest).toHaveBeenCalledWith(ROOT, expect.anything());
  });

  it('opens at once from the link and reports the close', async () => {
    const onLinkedClose = vi.fn();
    const user = userEvent.setup();
    host({ linked: ROOT, onLinkedClose });
    expect(await screen.findByText('Result A')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Close dialog' }));
    await waitFor(() => expect(onLinkedClose).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('is hidden with the evaluation flag off or absent: no request, no notice, no panel from the link', async () => {
    for (const flag of [false, undefined]) {
      caps.evaluation = flag;
      mocks.listCompareRequests.mockResolvedValue({ items: [{ root_op_id: ROOT, subjects: [SUBJECT] }] });
      const view = host({ linked: ROOT });
      await act(async () => { await Promise.resolve(); });
      expect(mocks.listCompareRequests).not.toHaveBeenCalled();
      expect(mocks.getCompareRequest).not.toHaveBeenCalled();
      expect(view.container.querySelector('[data-compare-notice]')).toBeNull();
      expect(screen.queryByRole('dialog')).toBeNull();
      view.unmount();
    }
  });

  it('renders nothing outside a provider', () => {
    localStorage.setItem('partroute.lang', 'en');
    const { container } = render(<I18nProvider><CompareNotice opId={ROOT} /></I18nProvider>);
    expect(container.innerHTML).toBe('');
  });
});

describe('pure helpers', () => {
  let n = 0;
  const id = () => `id-${++n}`;

  it('draws a new client request id on every edit and keeps it otherwise', () => {
    const d0 = emptyDraft(id);
    const d1 = editDraft(d0, { value: 'acceptable' }, id);
    expect(d1.requestId).not.toBe(d0.requestId);
    expect(markBody(d1, { mark: null, token: 't' })).toEqual({ value: 'acceptable', token: 't', client_request_id: d1.requestId });
    expect(markBody(d1, { mark: null, token: 't' })!.client_request_id).toBe(d1.requestId);
  });

  it('saves only a choice that changes the mark or adds a comment, within the limit', () => {
    expect(canSave(undefined, null)).toBe(false);
    expect(canSave(editDraft(emptyDraft(id), { comment: 'x' }, id), null)).toBe(false);
    expect(canSave(editDraft(emptyDraft(id), { value: 'acceptable' }, id), 'acceptable')).toBe(false);
    expect(canSave(editDraft(emptyDraft(id), { value: 'cannot_tell' }, id), 'acceptable')).toBe(true);
    expect(canSave(editDraft(emptyDraft(id), { comment: 'more' }, id), 'acceptable')).toBe(true);
    expect(canSave(editDraft(emptyDraft(id), { value: 'acceptable', comment: 'x'.repeat(501) }, id), null)).toBe(false);
    expect(canSave(editDraft(emptyDraft(id), { value: 'acceptable' }, id), 'skipped')).toBe(true);
  });

  it('maps refusals and picks the view file', () => {
    expect(refusalOf(new ApiError(409, 'subject_changed', ''))).toBe('changed');
    expect(refusalOf(new ApiError(409, 'not_ready', ''))).toBe('not_ready');
    expect(refusalOf(new ApiError(410, 'evaluation_expired', ''))).toBe('expired');
    expect(refusalOf(new ApiError(404, 'not_found', ''))).toBe('gone');
    expect(refusalOf(new ApiError(409, 'idempotency_conflict', ''))).toBeNull();
    expect(previewFile(['model.step', 'model.glb', 'mesh.json'])).toBe('mesh.json');
    expect(previewFile(['model.glb'])).toBe('model.glb');
    expect(previewFile(['model.step'])).toBeNull();
  });
});
