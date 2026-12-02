// @vitest-environment jsdom
// Prompt enhancer in the composer (task 11-05-prompt-enhancer; PE-R01, R05, A04, A05): the button and the review, a quick
// choice, Esc keeps the original as typed, nothing is sent until Send, and the send carries the enhancement id.
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiEnhancement, AiSendBody } from '../../api/assistant';
import { I18nProvider } from '../../i18n/I18nProvider';
import { AssistantProvider } from './AssistantProvider';
import { Composer } from './Composer';
import { EnhanceReview, enhancerEnabled, enhanceSegments, mergeScopeChoices } from './EnhanceReview';

const api = vi.hoisted(() => ({ policy: vi.fn(), detail: vi.fn(), capabilities: vi.fn(), send: vi.fn(), preflight: vi.fn(), enhance: vi.fn(), choose: vi.fn(), create: vi.fn() }));
vi.mock('../../api/assistant', async (original) => ({
  ...await original<typeof import('../../api/assistant')>(), getAiAttachmentPolicy: api.policy, getAiConversation: api.detail,
  getAiCapabilities: api.capabilities, sendAiMessage: api.send, preflightAiMessage: api.preflight, enhanceAiPrompt: api.enhance,
  chooseAiEnhancement: api.choose, createAiConversation: api.create,
}));
const caps = vi.hoisted(() => ({ enhancer: true }));
vi.mock('../../api/capabilities', async (original) => ({
  ...await original<typeof import('../../api/capabilities')>(), useCapabilities: () => ({ status: 'ready', data: { features: { prompt_enhancer: caps.enhancer } } }),
}));
vi.mock('../../auth/AuthProvider', () => ({ useAuth: () => ({ user: { id: 'user' } }) }));
vi.mock('../../components/shell/ShellContext', () => ({ useShell: () => ({ project: null }) }));
vi.mock('../../components/shell/CurrentProject', () => ({ useOptionalCurrentProject: () => null }));
vi.mock('../../api/limits', () => ({ useLimits: () => null, inputLimit: () => undefined }));

const TIME = '2026-11-05T00:00:00Z';
const ORIGINAL = '  Make a smooth boat model ';
const PROMPT = 'Make a smooth boat model\nFidelity: a display concept. Overall size: about 300 mm long.';
const enhancement = (id: string, prompt = PROMPT, fidelity = 'display_concept'): AiEnhancement => {
  const cut = prompt.indexOf('Overall');
  return { schema: 'enhancement/1', id, parent_id: null, conversation_id: 'conversation', original: ORIGINAL.trim(), prompt, warnings: [], scope_preview: {},
    model: { label: 'simulated', simulated: true, calls: [] },
    spans: [{ start: 0, end: 25, kind: 'kept', topic: '', note: '' }, { start: 25, end: cut, kind: 'assumption', topic: 'fidelity', note: 'no use stated' },
      { start: cut, end: prompt.length, kind: 'added', topic: 'scale', note: '' }],
    choices: [{ id: 'fidelity', question: 'How detailed?', default: fidelity, affects: [1],
      options: [{ value: 'display_concept', label: 'Display concept' }, { value: 'engineering', label: 'Engineering' }] }] };
};
function detail(): AiConversationDetail {
  return { conversation: { id: 'conversation', title: '', project: { id: 'project', code: 'QA', name: 'Boats' }, task: null, archived: false,
    archived_at: null, constraints: [], version: 1, forked_from: null, summary_status: null, last_activity_at: TIME, created_at: TIME },
  operations: [], messages: [], composer: { target_key: null, references: [], ref_status: {} } };
}
let saved: Map<string, string>;
beforeEach(() => {
  vi.resetAllMocks();
  caps.enhancer = true;
  saved = new Map();
  vi.stubGlobal('localStorage', { getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value), removeItem: (key: string) => saved.delete(key) });
  api.policy.mockResolvedValue({ extensions: [], max_files: 8, max_upload_bytes: 1, max_visual_bytes: 1, pdf_max_pages: 1 });
  api.detail.mockResolvedValue(detail()); api.create.mockResolvedValue(detail()); api.capabilities.mockResolvedValue({});
  api.preflight.mockResolvedValue({ missing: [], references: [], target: { type: 'none' } });
  api.enhance.mockResolvedValue(enhancement('enh-1'));
  api.choose.mockResolvedValue(enhancement('enh-2', PROMPT.replace('a display concept', 'engineering-grade'), 'engineering'));
  api.send.mockImplementation(async (_id: string, body: AiSendBody) => ({
    message: { id: 'request', conversation_id: 'conversation', seq: 1, role: 'user', type: 'text', text: body.text, created_at: TIME },
    operation: null, assistant_message: null }));
});
afterEach(() => vi.unstubAllGlobals());

describe('prompt enhancer helpers', () => {
  it('cuts the prompt along its spans and merges structured scope choices', () => {
    expect(enhanceSegments(enhancement('e')).map((s) => s.kind)).toEqual(['kept', 'assumption', 'added']);
    expect(enhanceSegments(enhancement('e')).map((s) => s.text).join('')).toBe(PROMPT);
    const merged = mergeScopeChoices({ structure: 'assembly', deliverables: { drawings: 'excluded' } }, { fidelity: 'engineering', deliverables: { quote: 'excluded' } });
    expect(merged).toEqual({ structure: 'assembly', fidelity: 'engineering', deliverables: { drawings: 'excluded', quote: 'excluded' } });
    expect(enhancerEnabled({ status: 'ready', data: { features: { prompt_enhancer: true } } as never })).toBe(true);
    expect(enhancerEnabled({ status: 'ready', data: { features: {} } as never })).toBe(false); // absent = off
    expect(enhancerEnabled({ status: 'loading', data: { features: { prompt_enhancer: true } } as never })).toBe(false);
  });

  it('tags the selected chip as the AI suggestion until chosen, says when no option is chosen yet and notes an AI estimate unlike the text (RC-06 D11)', () => {
    const scale = { id: 'scale' as const, question: 'How big?', affects: [2],
      options: [{ value: 'desk', label: 'about 300 mm long' }, { value: 'large', label: 'about 1200 mm long' }] };
    const base = enhancement('e');
    const view = (e: AiEnhancement) => render(<I18nProvider><EnhanceReview enhancement={e} busy={false} onChoose={vi.fn()} onUse={vi.fn()} onOriginal={vi.fn()} /></I18nProvider>);
    const { unmount } = view({ ...base, choices: [...base.choices, { ...scale, default: '' }] });
    const pending = screen.getByRole('group', { name: 'How big?' });
    expect(pending.querySelector('[aria-pressed="true"]')).toBeNull();
    expect(pending.textContent).toContain('Not chosen yet');
    expect(pending.textContent).not.toContain('own estimate');
    expect(screen.getByRole('group', { name: 'How detailed?' }).textContent).toContain('AI suggestion'); // the text states it
    unmount();
    view({ ...base, spans: base.spans.map((s) => s.topic === 'fidelity' ? { ...s, choice: 'fidelity' } : s), choices: [...base.choices, { ...scale, default: 'desk' }],
      scope_preview: { scale: { overall_mm: [300], basis: '', declared_mm: [60, 30, 60] } } });
    expect(screen.getByRole('group', { name: 'How detailed?' }).textContent).not.toContain('AI suggestion'); // the person chose it
    expect(screen.getByRole('group', { name: 'How big?' }).textContent).toContain('AI suggestion');
    expect(screen.getByRole('group', { name: 'How big?' }).textContent).toContain('The AI\'s own estimate was 60 × 30 × 60 mm; the size the text states is shown.');
    expect(screen.getByRole('button', { name: 'about 300 mm long' }).getAttribute('aria-pressed')).toBe('true');
  });
});

describe('composer prompt enhancer', () => {
  it('reviews, chooses, keeps the original on Esc, and sends only on Send with the enhancement id', async () => {
    const { container } = render(<MemoryRouter><I18nProvider><AssistantProvider><Composer detail={detail()} projectId="project" /></AssistantProvider></I18nProvider></MemoryRouter>);
    fireEvent.change(screen.getByRole('textbox'), { target: { value: ORIGINAL } });
    fireEvent.click(screen.getByRole('button', { name: 'Make specific' }));
    const review = await screen.findByRole('group', { name: 'Specific request' });
    expect(api.enhance).toHaveBeenCalledWith('conversation', { text: ORIGINAL.trim(), locale: 'en', target_key: null, reference_keys: [] });
    expect(container.querySelector('.as-enhance-prompt mark.as-enh-assumption')?.textContent).toBe('Fidelity: a display concept. ');
    expect(container.querySelector('.as-enhance-prompt mark.as-enh-added')?.getAttribute('data-kind')).toBe('added');
    expect(screen.queryByRole('textbox')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Engineering' }));
    await waitFor(() => expect(review.textContent).toContain('engineering-grade'));
    expect(api.choose).toHaveBeenCalledWith('enh-1', { choice_id: 'fidelity', value: 'engineering' });
    expect(screen.getByRole('button', { name: 'Engineering' }).getAttribute('aria-pressed')).toBe('true');

    fireEvent.keyDown(screen.getByRole('group', { name: 'Specific request' }), { key: 'Escape' });
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(ORIGINAL); // exactly as typed
    expect(api.send).not.toHaveBeenCalled();

    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'E', ctrlKey: true, shiftKey: true });
    await screen.findByRole('group', { name: 'Specific request' });
    expect(api.send).not.toHaveBeenCalled(); // making it specific never sends (PE-A05)
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    expect(api.send.mock.calls[0][1]).toMatchObject({ text: PROMPT, enhancement_id: 'enh-1', operation: 'auto' });
  });

  it('reviews in place in a start composer and sends to the enhancement conversation', async () => {
    render(<MemoryRouter><I18nProvider><AssistantProvider><Composer detail={null} projectId="project" /></AssistantProvider></I18nProvider></MemoryRouter>);
    fireEvent.change(screen.getByRole('textbox'), { target: { value: ORIGINAL } });
    fireEvent.click(screen.getByRole('button', { name: 'Make specific' }));
    await screen.findByRole('group', { name: 'Specific request' }); // the workbench "Start with a request" composer too
    expect(api.create).toHaveBeenCalledOnce();
    expect(api.enhance.mock.calls[0][0]).toBe('conversation');
    expect(screen.getByRole('group', { name: 'How detailed?' })).toBeTruthy(); // the quick choices as chips
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    expect(api.create).toHaveBeenCalledOnce(); // no second conversation: the enhancement's own
    expect(api.send.mock.calls[0][0]).toBe('conversation');
    expect(api.send.mock.calls[0][1]).toMatchObject({ text: PROMPT, enhancement_id: 'enh-1' });
  });

  it('hides the enhancer and drops the enhancement id once the feature is off (RC06-A07)', async () => {
    const tree = () => <MemoryRouter><I18nProvider><AssistantProvider><Composer detail={detail()} projectId="project" /></AssistantProvider></I18nProvider></MemoryRouter>;
    const { rerender } = render(tree());
    fireEvent.change(screen.getByRole('textbox'), { target: { value: ORIGINAL } });
    fireEvent.click(screen.getByRole('button', { name: 'Make specific' }));
    await screen.findByRole('group', { name: 'Specific request' });
    fireEvent.click(screen.getByRole('button', { name: 'Use and edit' })); // the draft now carries the enhancement
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(PROMPT);
    expect(api.send).not.toHaveBeenCalled(); // RC06-A03: Use and edit only fills the draft
    caps.enhancer = false;
    rerender(tree());
    expect(screen.queryByRole('button', { name: 'Make specific' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.send).toHaveBeenCalledOnce());
    expect(api.send.mock.calls[0][1]).toMatchObject({ text: PROMPT });
    expect(api.send.mock.calls[0][1]).not.toHaveProperty('enhancement_id');
  });
});
