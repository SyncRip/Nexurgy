// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiMessage, AiSendBody } from '../../api/assistant';
import { I18nProvider } from '../../i18n/I18nProvider';
import { draftKey, EMPTY_DRAFT, type ComposerDraft } from './drafts';
import { FollowUpActions, RecoveryPreview } from './FollowUpActions';
import { followUpDraftKey, prepareFollowUp } from './followUps';

const saved = new Map<string, ComposerDraft>();
const session = {
  store: { send: vi.fn(async (_id: string, body: AiSendBody) => ({ message: { role: 'user', payload: { client_request_id: body.client_request_id } }, operation: null })),
    refresh: vi.fn() },
  bumpList: vi.fn(),
  drafts: { key: (id: string) => draftKey('user', id), read: (key: string) => saved.get(key) ?? EMPTY_DRAFT,
    write: (key: string, draft: ComposerDraft) => saved.set(key, draft), remove: (key: string) => saved.delete(key), persistent: true },
};
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session }));
// each recovery preview the server computes keeps the cover under a newer name, with its own plan
// `extra`: keys a test adds to the preview (task 11-26-ai-assembly-p0: `carries`, `same_inputs`)
const previews = vi.hoisted(() => ({ n: 0, extra: {} as Record<string, unknown> }));
const cover = (n: number) => ({ key: 'part:q', object_type: 'part', object_id: 'q', version_id: 'q', title: `Cover v${n}` });
vi.mock('../../api/assistant', async (importOriginal) => ({ ...(await importOriginal<object>()),
  previewAiRecovery: async (id: string, kind: string) => ({ of_operation: id, kind, failure_point: null, plan_sha256: `plan-${++previews.n}`,
    preview: { redo: ['request'], change: [], side_effects: [], keep: [cover(previews.n)], ...previews.extra } }),
}));

const recovery = { of_operation: 'child', kind: 'follow_up', failure_point: null, plan_sha256: 'plan-0',
  preview: { redo: ['request'], change: [], side_effects: [], keep: [cover(0)] } } as const;
const answer = { id: 'm2', seq: 2, role: 'assistant', kind: 'answer', operation_id: 'turn', text: 'Answer', target: null, references: [],
  payload: { follow_ups: ['Option A', 'Option B'] }, ref_status: {} } as unknown as AiMessage;
// a failed request, and the recovery its option A sent (running, then ended without recovering it)
const detail = (status: 'running' | 'failed') => ({
  conversation: { id: 'conv', archived: false },
  operations: [
    { id: 'turn', conversation_id: 'conv', message_id: 'm1', kind: 'ask', status: 'succeeded',
      request: { runtime: 'orchestrator', target: null, references: [], client_request_id: 'r0' } },
    { id: 'child', conversation_id: 'conv', message_id: 'm1', kind: 'assembly_create', status: 'failed', request: { root_op_id: 'turn' },
      recovery: { attempt: null, entry: { stage: 'sent', operation_id: 'attempt' } } },
    { id: 'attempt', conversation_id: 'conv', message_id: 'm3', kind: 'ask', status,
      request: { runtime: 'orchestrator', target: null, references: [], client_request_id: 'sent-a', recovery },
      recovery: { attempt: { ...recovery, stage: 'sent', outcome: status === 'running' ? 'running' : 'not_recovered', drift: null }, entry: null } },
  ],
  messages: [
    { id: 'm1', seq: 1, role: 'user', kind: 'request', operation_id: 'turn', payload: { client_request_id: 'r0' } }, answer,
    { id: 'm3', seq: 3, role: 'user', kind: 'request', operation_id: 'attempt', payload: { client_request_id: 'sent-a' } },
  ],
}) as unknown as AiConversationDetail;

describe('recovery options of a failed request (RC09-A01)', () => {
  it('shows the preview only while an option can be sent, and sends the next option with the plan of a fresh preview', async () => {
    saved.set(followUpDraftKey(session.drafts.key('conv'), 'm2', 'Option A'), prepareFollowUp({ target: null, references: [] }, 'Option A',
      EMPTY_DRAFT, () => 'sent-a', { of_operation: 'child', kind: 'follow_up', expected_plan: 'plan-0' }));
    const view = (status: 'running' | 'failed') => h(I18nProvider, null, h(FollowUpActions, { message: answer, detail: detail(status) }));
    const { container, rerender } = render(view('running'));
    expect(container.textContent).not.toContain('Cover');  // option A runs: no option can be sent, its task shows the attempt
    expect(previews.n).toBe(0);
    rerender(view('failed'));
    await waitFor(() => expect(container.textContent).toContain('Cover v1'));
    fireEvent.click(screen.getByRole('button', { name: /Option B/ }));
    await waitFor(() => expect(session.store.send).toHaveBeenCalledTimes(1));
    const [, body] = session.store.send.mock.calls[0];
    expect(body.recovery).toEqual({ of_operation: 'child', kind: 'follow_up', expected_plan: 'plan-1' });
  });
});

// Task 11-26-ai-assembly-p0 (design §5.6, AC15): the preview says what a recovery of a design failure carries to the next
// attempt, or warns that a retry sends the same inputs as an attempt that failed in a way it will meet again.
describe('what a recovery carries', () => {
  afterEach(() => { previews.extra = {}; vi.unstubAllGlobals(); });
  const shown = async (kind: 'retry' | 'follow_up', lang: 'en' | 'zh', extra: Record<string, unknown>) => {
    previews.extra = extra;
    vi.stubGlobal('localStorage', { getItem: () => lang, setItem: () => undefined });
    const { container } = render(h(I18nProvider, null, h(RecoveryPreview, { operationId: 'child', kind })));
    await waitFor(() => expect(container.querySelector('[data-impact="keep"]')).not.toBeNull());
    return container.querySelector<HTMLElement>('[data-impact="carries"]');
  };
  const cases = [
    ['follow_up', { problems: 3, source: 'kept' }, {
      en: 'Carries 3 validation problems of the failed attempt. Keeps the original request.', zh: '带上失败尝试的 3 个校验问题。保留原始请求。' }],
    ['follow_up', { problems: 0, source: 'kept' }, { en: 'Keeps the original request.', zh: '保留原始请求。' }],
    ['retry', { problems: 1 }, { en: 'Carries 1 validation problem of the failed attempt.', zh: '带上失败尝试的 1 个校验问题。' }],
  ] as const;
  it.each(cases.flatMap(([kind, carries, text]) => (['en', 'zh'] as const).map((lang) => [kind, carries.problems, lang, carries, text[lang]] as const)))(
    'a %s with %i problems says so in %s', async (kind, _n, lang, carries, text) => {
      const row = await shown(kind, lang, { carries });
      expect(row?.textContent).toBe(text);
      expect(row?.classList.contains('warn-text')).toBe(false);
    });

  it.each([
    ['en', 'Sends the same inputs as the failed attempt; it may fail the same way.'],
    ['zh', '与失败的尝试发送相同的输入，可能以同样方式失败。'],
  ] as const)('warns in %s that a retry with nothing new sends the same inputs', async (lang, text) => {
    const row = await shown('retry', lang, { same_inputs: true });
    expect(row?.textContent).toBe(text);
    expect(row?.classList.contains('warn-text')).toBe(true);
    expect(row?.hasAttribute('data-same-inputs')).toBe(true);
  });

  it('shows no row for a recovery that carries nothing', async () => {
    expect(await shown('retry', 'en', {})).toBeNull();
    expect(await shown('follow_up', 'zh', {})).toBeNull();
  });
});
