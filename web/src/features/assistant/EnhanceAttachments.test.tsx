// @vitest-environment jsdom
// WP10 (BHD1-020 / 021): the prompt enhancer and the send name one exact attachment snapshot (C40); the review shows the
// capability and the overall size with its basis (C42 / C43).
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiEnhancement, AiRef, AiSendBody } from '../../api/assistant';
import type { ProjectFile } from '../../api/types';
import { I18nProvider } from '../../i18n/I18nProvider';
import { AssistantProvider } from './AssistantProvider';
import { Composer } from './Composer';
import { EnhanceReview } from './EnhanceReview';

const api = vi.hoisted(() => ({ policy: vi.fn(), upload: vi.fn(), detail: vi.fn(), add: vi.fn(), send: vi.fn(), preflight: vi.fn(),
  create: vi.fn(), enhance: vi.fn(), capabilities: vi.fn() }));
vi.mock('../../api/assistant', async (original) => ({
  ...await original<typeof import('../../api/assistant')>(), getAiAttachmentPolicy: api.policy, getAiConversation: api.detail,
  addAiReference: api.add, sendAiMessage: api.send, preflightAiMessage: api.preflight, createAiConversation: api.create,
  enhanceAiPrompt: api.enhance, getAiCapabilities: api.capabilities,
}));
vi.mock('../../api/endpoints', async (original) => ({ ...await original<typeof import('../../api/endpoints')>(), uploadFile: api.upload }));
vi.mock('../../api/capabilities', async (original) => ({
  ...await original<typeof import('../../api/capabilities')>(), useCapabilities: () => ({ status: 'ready', data: { features: { prompt_enhancer: true } } }),
}));
vi.mock('../../auth/AuthProvider', () => ({ useAuth: () => ({ user: { id: 'user' } }) }));
vi.mock('../../components/shell/ShellContext', () => ({ useShell: () => ({ project: null }) }));
vi.mock('../../components/shell/CurrentProject', () => ({ useOptionalCurrentProject: () => null }));
vi.mock('../../api/limits', () => ({ useLimits: () => null, inputLimit: () => undefined }));

const TIME = '2026-11-12T00:00:00Z';
const TEXT = '根据所附图纸从头新建完整三维装配体';
const POLICY = { extensions: ['.pdf', '.dwg'], max_files: 8, max_upload_bytes: 1 << 20, max_visual_bytes: 1 << 20, pdf_max_pages: 6 };
function detail(id = 'conversation', references: AiRef[] = []): AiConversationDetail {
  return { conversation: { id, title: '', project: { id: 'project', code: 'QA', name: 'BHD1' }, task: null, archived: false, archived_at: null,
    constraints: [], version: 1, forked_from: null, summary_status: null, last_activity_at: TIME, created_at: TIME },
  operations: [], messages: [], composer: { target_key: null, references, ref_status: {} } };
}
function uploaded(name: string, id: string): ProjectFile {
  const version = { id, file_id: `file-${id}`, version: 1, blob_sha256: 'a'.repeat(64), original_name: name, note: '', created_at: TIME, size: 9, content_type: 'application/octet-stream' };
  return { id: `file-${id}`, project_id: 'project', part_id: null, kind: 'other', name, source_file_id: null, created_at: TIME, archived_at: null, versions: [version] };
}
function enhancement(keys: string[] = [], over: Partial<AiEnhancement> = {}): AiEnhancement {
  return { schema: 'enhancement/1', id: 'enh-1', parent_id: null, conversation_id: 'conversation', original: TEXT, prompt: TEXT, warnings: [],
    scope_preview: {}, model: { label: 'simulated', simulated: true, calls: [] }, spans: [{ start: 0, end: TEXT.length, kind: 'kept', topic: '', note: '' }],
    choices: [], target_key: null, reference_keys: keys, ...over } as AiEnhancement;
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((a) => { resolve = a; });
  return { promise, resolve };
}
function tree(value: AiConversationDetail | null) {
  return <MemoryRouter><I18nProvider><AssistantProvider><Composer detail={value} projectId="project" /></AssistantProvider></I18nProvider></MemoryRouter>;
}
async function attach(name: string) {
  await waitFor(() => expect(screen.getByRole('button', { name: 'Attach drawings' }).getAttribute('disabled')).toBeNull());
  fireEvent.change(screen.getByLabelText('Choose drawing files'), { target: { files: [new File(['dwg bytes'], name)] } });
}
const enhanceButton = () => screen.getByRole('button', { name: 'Make specific' });
let saved: Map<string, string>;
beforeEach(() => {
  vi.resetAllMocks();
  saved = new Map();
  vi.stubGlobal('localStorage', { getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value), removeItem: (key: string) => saved.delete(key) });
  api.policy.mockResolvedValue(POLICY); api.capabilities.mockResolvedValue({});
  api.detail.mockImplementation(async (id: string) => detail(id)); api.create.mockResolvedValue(detail());
  api.preflight.mockResolvedValue({ missing: [], references: [], target: { type: 'none' } });
  api.upload.mockImplementation(async (_pid: string, up: { file: File }) => uploaded(up.file.name, `fv-${up.file.name}`));
  api.add.mockImplementation(async (_id: string, body: { ref: { object_id: string } }) => {
    const ref = { ...body.ref, key: `file_version:${body.ref.object_id}`, title: body.ref.object_id, version_label: 'v1' } as AiRef;
    return { added: ref, composer: { target_key: null, references: [ref], ref_status: {} } };
  });
  api.enhance.mockImplementation(async (_id: string, body: { reference_keys?: string[] }) => enhancement(body.reference_keys ?? []));
  api.send.mockImplementation(async (_id: string, body: AiSendBody) => ({
    message: { id: 'request', conversation_id: 'conversation', seq: 1, role: 'user', type: 'text', text: body.text, created_at: TIME },
    operation: null, assistant_message: null }));
});
afterEach(() => vi.unstubAllGlobals());

describe('AC35 the enhancer and the send name one exact attachment snapshot', () => {
  it('path A: a new conversation adds the uploaded version before enhancing, and both sends go to that conversation', async () => {
    render(tree(null));
    await attach('BHD1.dwg');
    await screen.findByText('BHD1.dwg · v1');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: TEXT } });
    fireEvent.click(enhanceButton());
    await screen.findByRole('group', { name: 'Specific request' });
    expect(api.enhance.mock.calls[0][1], 'AC35-P1: explicit keys with the exact file version')
      .toEqual({ text: TEXT, locale: 'en', target_key: null, reference_keys: ['file_version:fv-BHD1.dwg'] });
    expect(api.add).toHaveBeenCalledWith('conversation', { ref: { kind: 'file_version', object_id: 'fv-BHD1.dwg' }, as_target: false });
    fireEvent.click(screen.getByRole('button', { name: 'Use original' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    expect(api.create, 'AC35-P4: no orphan conversation').toHaveBeenCalledOnce();
    expect(api.send.mock.calls[0][0]).toBe('conversation');
    expect(api.send.mock.calls[0][1].reference_keys, 'AC35-P5').toEqual(['file_version:fv-BHD1.dwg']);
  });

  it('path B: the enhancer is disabled with a reason while an upload is not ready, then enhances the ready version', async () => {
    const upload = deferred<ProjectFile>(); api.upload.mockReturnValueOnce(upload.promise);
    render(tree(detail()));
    await attach('BHD1.dwg');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: TEXT } });
    expect(enhanceButton().hasAttribute('disabled'), 'AC35-P2: disabled while the upload is not ready').toBe(true);
    expect(enhanceButton().getAttribute('title'), 'AC35-P2: says why').toBe('Wait until the attachments are ready');
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'E', ctrlKey: true, shiftKey: true });
    expect(api.enhance).not.toHaveBeenCalled();
    await act(async () => upload.resolve(uploaded('BHD1.dwg', 'fv-BHD1.dwg')));
    await waitFor(() => expect(enhanceButton().hasAttribute('disabled')).toBe(false));
    fireEvent.click(enhanceButton());
    await waitFor(() => expect(api.enhance).toHaveBeenCalledOnce());
    expect(api.enhance.mock.calls[0][1].reference_keys).toEqual(['file_version:fv-BHD1.dwg']);
  });

  it('path C: an existing conversation enhances only what the composer shows, and says when the attachments changed since', async () => {
    const old = { kind: 'file_version', object_id: 'fv-old', key: 'file_version:fv-old', title: 'old.pdf', version_label: 'v1' } as AiRef;
    render(tree(detail('conversation', [old])));
    await attach('BHD1.dwg');
    await screen.findByText('BHD1.dwg · v1');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: TEXT } });
    fireEvent.click(enhanceButton());
    await screen.findByRole('group', { name: 'Specific request' });
    expect(api.enhance.mock.calls[0][1].reference_keys, 'AC35-P1 / P6: the new version only, the old one not carried in')
      .toEqual(['file_version:fv-BHD1.dwg']);
    fireEvent.click(screen.getByRole('button', { name: 'Use and edit' }));
    expect(screen.queryByRole('status', { name: 'Attachments changed' })).toBeNull();
    await attach('extra.pdf');
    await screen.findByText('extra.pdf · v1');
    const notice = await screen.findByRole('status', { name: 'Attachments changed' });
    expect(notice.textContent, 'AC35-P5: a send unlike the enhancement is said before sending').toContain('extra.pdf');
  });
});

describe('AC36 the review shows the capability and the overall size with its basis', () => {
  const view = (e: AiEnhancement) => render(<I18nProvider><EnhanceReview enhancement={e} busy={false} onChoose={vi.fn()} onUse={vi.fn()} onOriginal={vi.fn()} /></I18nProvider>);

  it('names what is missing or unconfirmed and a sourceless size as a proposal not adopted', () => {
    view(enhancement([], { scope_preview: {
      capability: { verdict: 'partial', missing: ['drawings'], unknown: ['export'], needs: ['read:dwg', 'drawings', 'export'], source: 'pipeline_registry@1' },
      scale: { overall_mm: [], basis: 'no_source', adopted: false, note: '', declared_mm: [600, 400, 500] } },
    choices: [{ id: 'scale', question: 'How big?', default: '', affects: [], options: [{ value: '600×400×500 mm', label: 'about 600×400×500 mm' }] }] }));
    const cap = screen.queryByRole('note', { name: 'Capability' });
    expect(cap?.textContent, 'AC36-P3: missing shown').toContain('Drawings');
    expect(cap?.textContent, 'AC36-P2: unknown shown').toContain('STEP export');
    const size = screen.queryByRole('note', { name: 'Overall size' });
    expect(size?.textContent, 'AC36-P4: size and basis shown').toContain('600 × 400 × 500 mm');
    expect(size?.textContent).toContain('no source drawing, not adopted');
    expect(screen.getByRole('group', { name: 'How big?' }).textContent, 'AC36 negative: the impact is said before choosing')
      .toContain('becomes the overall size of the request');
  });

  it('labels an adopted size by its source', () => {
    view(enhancement([], { scope_preview: { capability: { verdict: 'supported', missing: [], unknown: [], needs: ['read'], source: 'pipeline_registry@1' },
      scale: { overall_mm: [1140, 660, 420], basis: 'drawing', adopted: true, note: '' } } }));
    expect(screen.queryByRole('note', { name: 'Overall size' })?.textContent, 'AC36-P5').toContain('from the read drawing');
  });
});
