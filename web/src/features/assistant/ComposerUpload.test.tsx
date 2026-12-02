// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiRef, AiSendBody } from '../../api/assistant';
import { ApiError } from '../../api/client';
import type { ProjectFile } from '../../api/types';
import { I18nProvider } from '../../i18n/I18nProvider';
import { AssistantProvider } from './AssistantProvider';
import { Composer } from './Composer';
import { draftKey, parseDraft } from './drafts';

const api = vi.hoisted(() => ({ policy: vi.fn(), upload: vi.fn(), detail: vi.fn(), capabilities: vi.fn(), add: vi.fn(), send: vi.fn(), preflight: vi.fn(), create: vi.fn() }));
vi.mock('../../api/assistant', async (original) => ({
  ...await original<typeof import('../../api/assistant')>(), getAiAttachmentPolicy: api.policy,
  getAiConversation: api.detail, getAiCapabilities: api.capabilities, addAiReference: api.add,
  sendAiMessage: api.send, preflightAiMessage: api.preflight,
  createAiConversation: api.create,
}));
vi.mock('../../api/endpoints', async (original) => ({ ...await original<typeof import('../../api/endpoints')>(), uploadFile: api.upload }));
vi.mock('../../auth/AuthProvider', () => ({ useAuth: () => ({ user: { id: 'user' } }) }));
vi.mock('../../components/shell/ShellContext', () => ({ useShell: () => ({ project: null }) }));
vi.mock('../../components/shell/CurrentProject', () => ({ useOptionalCurrentProject: () => null }));
vi.mock('../../api/limits', () => ({ useLimits: () => null, inputLimit: () => undefined }));

const POLICY = { extensions: ['.png', '.jpg', '.jpeg', '.webp', '.pdf', '.step', '.stp', '.dxf', '.dwg'], max_files: 8,
  max_upload_bytes: 100 * 1024 * 1024, max_visual_bytes: 20 * 1024 * 1024, pdf_max_pages: 6 };
const TIME = '2026-10-24T00:00:00Z';
let saved: Map<string, string>;
function detail(id = 'conversation', projectId = 'project'): AiConversationDetail {
  return { conversation: { id, title: 'Drawing discussion', project: { id: projectId, code: 'QA', name: 'Attachments' }, task: null,
    archived: false, archived_at: null, constraints: [], version: 1, forked_from: null, summary_status: null,
    last_activity_at: TIME, created_at: TIME }, operations: [], messages: [], composer: { target_key: null, references: [], ref_status: {} } };
}
function uploaded(name = 'drawing.png', id = 'version-3'): ProjectFile {
  const fileId = `file-${id}`;
  const version = { id, file_id: fileId, version: 3, blob_sha256: 'a'.repeat(64), original_name: name, note: '', created_at: TIME, size: 12, content_type: 'image/png' };
  return { id: fileId, project_id: 'project', part_id: null, kind: 'drawing_image', name, source_file_id: null, created_at: TIME, archived_at: null,
    versions: [version, { ...version, id: 'older-version', version: 2 }] };
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((a, b) => { resolve = a; reject = b; });
  return { promise, resolve, reject };
}
function tree(value: AiConversationDetail | null = detail(), projectId = 'project') {
  return <MemoryRouter><I18nProvider><AssistantProvider><Composer detail={value} projectId={projectId} /></AssistantProvider></I18nProvider></MemoryRouter>;
}
function paste(file: File) {
  return fireEvent.paste(screen.getByRole('textbox'), { clipboardData: { files: [file], items: [] } });
}
async function ready() {
  await waitFor(() => expect(screen.getByRole('button', { name: 'Attach drawings' }).getAttribute('disabled')).toBeNull());
}
beforeEach(() => {
  vi.resetAllMocks();
  saved = new Map();
  vi.stubGlobal('localStorage', { getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value), removeItem: (key: string) => saved.delete(key) });
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:preview'), revokeObjectURL: vi.fn() }));
  api.policy.mockResolvedValue(POLICY);
  api.detail.mockResolvedValue(detail()); api.capabilities.mockResolvedValue({});
  api.create.mockResolvedValue(detail());
  api.upload.mockResolvedValue(uploaded());
  api.add.mockImplementation(async (_id: string, body: { ref: { object_id: string } }) => {
    const ref = { ...body.ref, key: `file_version:${body.ref.object_id}`, title: 'drawing.png', version_label: 'v3' } as AiRef;
    return { added: ref, composer: { target_key: null, references: [ref], ref_status: {} } };
  });
  api.send.mockImplementation(async (_id: string, body: AiSendBody) => ({
    message: { id: 'request', conversation_id: 'conversation', seq: 1, role: 'user', type: 'text', text: body.text, created_at: TIME },
    operation: null, assistant_message: null,
  }));
  api.preflight.mockResolvedValue({ missing: [], references: [], target: { type: 'none' } });
});
afterEach(() => vi.unstubAllGlobals());

describe('composer drawing uploads', () => {
  it('pastes a screenshot into the project draft and normalizes only its exact uploaded version on send', async () => {
    render(tree());
    await ready();
    const file = new File(['image bytes'], 'drawing.png', { type: 'image/png' });
    paste(file);
    await screen.findByText('drawing.png · v3');
    expect(screen.getByText('Ready')).toBeDefined();
    expect(screen.getByRole('img', { name: 'drawing.png' }).getAttribute('src')).toBe('blob:preview');
    expect(api.upload).toHaveBeenCalledWith('project', { file }, { signal: expect.any(AbortSignal) });
    expect(api.add).not.toHaveBeenCalled(); expect(api.send).not.toHaveBeenCalled();
    const draft = parseDraft(saved.get(draftKey('user', 'conversation')) ?? null);
    expect(draft.pending?.[0].input).toEqual({ kind: 'file_version', project_id: 'project', object_id: 'version-3' });
    expect(JSON.stringify(draft)).not.toContain('image bytes'); expect(JSON.stringify(draft)).not.toContain('blob:preview');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'What does this drawing show?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    expect(api.add).toHaveBeenCalledExactlyOnceWith('conversation', { ref: { kind: 'file_version', object_id: 'version-3' }, as_target: false });
    expect(api.send.mock.calls[0][1]).toMatchObject({ text: 'What does this drawing show?', reference_keys: ['file_version:version-3'], auto_references: false, operation: 'auto' });
  });

  it('keeps typing available during upload and stops Enter from sending until the upload completes', async () => {
    const request = deferred<ProjectFile>(); api.upload.mockReturnValue(request.promise);
    render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Measure the envelope' } });
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).readOnly).toBe(false);
    expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(true);
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' }); expect(api.send).not.toHaveBeenCalled();
    await act(async () => request.resolve(uploaded()));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(false));
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('Measure the envelope');
  });

  it('shows the default attachment-only instruction and replays its exact body and id after a lost response', async () => {
    api.send.mockRejectedValueOnce(new ApiError(0, 'network', 'response lost'));
    render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    await screen.findByText('drawing.png · v3');
    const instruction = screen.getByText('Analyze the attached drawings or models. Describe their contents and key information, and state anything you could not read.');
    expect(instruction).toBeDefined();
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(false));
    const body = api.send.mock.calls[0][1];
    expect(body.text).toBe(instruction.textContent);
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledTimes(2));
    expect(api.send.mock.calls[1][1]).toEqual(body);
    expect(api.add).toHaveBeenCalledTimes(1);
  });

  it('removes an in-flight upload without reattaching its late result and releases its preview', async () => {
    const request = deferred<ProjectFile>(); api.upload.mockReturnValue(request.promise);
    render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    fireEvent.click(screen.getByRole('button', { name: 'Remove drawing.png' }));
    expect(api.upload.mock.calls[0][2].signal.aborted).toBe(true);
    await act(async () => request.resolve(uploaded()));
    expect(screen.queryByText('drawing.png · v3')).toBeNull(); expect(api.add).not.toHaveBeenCalled();
    expect(parseDraft(saved.get(draftKey('user', 'conversation')) ?? null).pending ?? []).toHaveLength(0);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:preview');
  });

  it('keeps a failed attachment visible and blocks sending until it is retried or removed', async () => {
    api.upload.mockRejectedValueOnce(new ApiError(0, 'network', 'offline'));
    render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    await screen.findByText('Upload failed');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Inspect this drawing' } });
    expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Retry drawing.png' }));
    await screen.findByText('drawing.png · v3');
    expect(api.upload).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(false);
  });

  it.each([['another', 'project'], ['conversation', 'another-project']])('discards an abandoned upload when conversation/project scope changes to %s/%s', async (conversationId, projectId) => {
    const request = deferred<ProjectFile>(); api.upload.mockReturnValue(request.promise);
    const view = render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    view.rerender(tree(detail(conversationId, projectId), projectId));
    await act(async () => request.resolve(uploaded()));
    expect(screen.queryByText('drawing.png · v3')).toBeNull();
    expect(api.upload.mock.calls[0][2].signal.aborted).toBe(true);
    expect([...saved.values()].join('')).not.toContain('version-3');
  });

  it('leaves text paste native and accepts clipboard file items, dropped files and the multiple chooser', async () => {
    api.upload.mockImplementation(async (_id, up) => uploaded(up.file.name, up.file.name));
    const view = render(tree()); await ready();
    expect(fireEvent.paste(screen.getByRole('textbox'), { clipboardData: { files: [], items: [], getData: () => 'plain text' } })).toBe(true);
    expect(api.upload).not.toHaveBeenCalled();
    const file = new File(['x'], 'one.step');
    fireEvent.paste(screen.getByRole('textbox'), { clipboardData: { files: [], items: [{ kind: 'file', getAsFile: () => file }] } });
    await screen.findByText('one.step · v3');
    const input = screen.getByLabelText('Choose drawing files') as HTMLInputElement;
    expect(input.multiple).toBe(true); expect(input.accept).toContain('.dwg');
    fireEvent.change(input, { target: { files: [new File(['x'], 'two.pdf'), new File(['x'], 'three.dxf')] } });
    await screen.findByText('three.dxf · v3');
    fireEvent.drop(view.container.querySelector('.as-composer')!, { dataTransfer: { files: [new File(['x'], 'four.dwg')], types: ['Files'] } });
    await screen.findByText('four.dwg · v3'); expect(api.send).not.toHaveBeenCalled();
  });

  it('rejects unsupported, empty and oversized files using the server policy and exposes removal', async () => {
    api.policy.mockResolvedValue({ ...POLICY, max_upload_bytes: 4 });
    render(tree()); await ready();
    const input = screen.getByLabelText('Choose drawing files');
    fireEvent.change(input, { target: { files: [new File(['x'], 'bad.exe'), new File([], 'empty.pdf'), new File(['12345'], 'big.step')] } });
    await screen.findByText('This file format is not supported.');
    expect(screen.getByText('This file is empty.')).toBeDefined(); expect(screen.getByText(/This file exceeds/)).toBeDefined();
    expect(api.upload).not.toHaveBeenCalled();
    for (const name of ['bad.exe', 'empty.pdf', 'big.step']) fireEvent.click(screen.getByRole('button', { name: `Remove ${name}` }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Hello' } });
    expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(false);
  });

  it('persists ready names/versions for a restored draft without keeping a binary or sending automatically', async () => {
    const first = render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    await screen.findByText('drawing.png · v3'); first.unmount();
    render(tree()); await screen.findByText('drawing.png · v3');
    expect(screen.getByText('Ready')).toBeDefined(); expect(api.upload).toHaveBeenCalledTimes(1); expect(api.send).not.toHaveBeenCalled();
  });

  it('creates a conversation only when a start-page attachment is explicitly sent', async () => {
    render(tree(null)); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    await screen.findByText('drawing.png · v3');
    expect(api.create).not.toHaveBeenCalled();
    expect(parseDraft(saved.get(draftKey('user', null, 'project')) ?? null).pending).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    expect(api.create).toHaveBeenCalledExactlyOnceWith({ project_id: 'project' });
    expect(api.send.mock.calls[0][1].reference_keys).toEqual(['file_version:version-3']);
    expect(saved.has(draftKey('user', null, 'project'))).toBe(false);
  });

  it('keeps simultaneous upload completions in the captured draft and persists them together', async () => {
    const first = deferred<ProjectFile>(); const second = deferred<ProjectFile>();
    api.upload.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    render(tree()); await ready();
    fireEvent.change(screen.getByLabelText('Choose drawing files'), { target: { files: [new File(['x'], 'one.png'), new File(['x'], 'two.pdf')] } });
    await act(async () => { first.resolve(uploaded('one.png', 'one')); second.resolve(uploaded('two.pdf', 'two')); });
    const draft = parseDraft(saved.get(draftKey('user', 'conversation')) ?? null);
    expect(draft.pending?.map((ref) => ref.input.object_id).sort()).toEqual(['one', 'two']);
    expect(screen.getAllByText('Ready')).toHaveLength(2);
  });

  it('aborts an upload on unmount and ignores a transport that still returns successfully', async () => {
    const request = deferred<ProjectFile>(); api.upload.mockReturnValue(request.promise);
    const view = render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    view.unmount(); await act(async () => request.resolve(uploaded()));
    expect(api.upload.mock.calls[0][2].signal.aborted).toBe(true);
    expect([...saved.values()].join('')).not.toContain('version-3');
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:preview');
  });

  it('uses policy file-count and aggregate-image limits without making rejected uploads', async () => {
    api.policy.mockResolvedValue({ ...POLICY, max_files: 2, max_visual_bytes: 3 });
    api.upload.mockImplementation(async (_id, up) => uploaded(up.file.name, up.file.name));
    render(tree()); await ready();
    fireEvent.change(screen.getByLabelText('Choose drawing files'), { target: { files: [new File(['xx'], 'one.png'), new File(['xx'], 'two.png')] } });
    await screen.findByText('one.png · v3'); await screen.findByText(/These images exceed/);
    expect(api.upload).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Remove two.png' }));
    fireEvent.change(screen.getByLabelText('Choose drawing files'), { target: { files: [new File(['x'], 'two.pdf'), new File(['x'], 'three.step')] } });
    await screen.findByText('two.pdf · v3'); expect(screen.getByText(/You can attach up to 2 files/)).toBeDefined();
    expect(api.upload).toHaveBeenCalledTimes(2);
  });

  it('reports a failed policy load, leaves text sending usable, and retries attachment options', async () => {
    api.policy.mockRejectedValueOnce(new ApiError(0, 'network', 'offline'));
    render(tree()); await screen.findByText('Attachment options could not be loaded. You can still send text.');
    expect(screen.getByRole('button', { name: 'Attach drawings' }).hasAttribute('disabled')).toBe(true);
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'A text request' } });
    expect(screen.getByRole('button', { name: 'Send' }).hasAttribute('disabled')).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Reload attachment options' }));
    await ready(); expect(api.policy).toHaveBeenCalledTimes(2);
  });

  it('invalidates a lost-response request identity when an attachment is removed', async () => {
    api.send.mockRejectedValueOnce(new ApiError(0, 'network', 'response lost'));
    render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    await screen.findByText('drawing.png · v3');
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Inspect this drawing' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Remove drawing.png' }).hasAttribute('disabled')).toBe(false));
    const body = api.send.mock.calls[0][1];
    fireEvent.click(screen.getByRole('button', { name: 'Remove drawing.png' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledTimes(2));
    expect(api.send.mock.calls[1][1].client_request_id).not.toBe(body.client_request_id);
    expect(api.send.mock.calls[1][1].reference_keys).toEqual([]);
  });

  it('keeps IME, Shift+Enter and held Enter from sending an attached request, then submits one explicit Enter', async () => {
    render(tree()); await ready(); paste(new File(['x'], 'drawing.png', { type: 'image/png' }));
    await screen.findByText('drawing.png · v3');
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Inspect the drawing' } });
    fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(input, { key: 'Enter', keyCode: 229 });
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    fireEvent.keyDown(input, { key: 'Enter', repeat: true });
    expect(api.send).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
  });
});
