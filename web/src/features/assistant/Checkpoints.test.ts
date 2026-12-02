import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import {
  conversationBranches as conversationBranchesOf, type AiConversationDetail, type AiMessage, type AiMovePreview, type AiRewindObject,
} from '../../api/assistant';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import {
  BranchSwitcher, changeTarget, CheckpointProvider, checkpointsEnabled, isCheckpointNotice, isPlanChanged, isRewindBusy, moveCounts,
  MovePreview, previewedBody, requestOf, resolvedBody, retryWhileBusy, rewindConflicts, UserMessageActions,
} from './Checkpoints';
import { mergeDetail } from './model';

const caps = vi.hoisted(() => ({ on: true }));
vi.mock('../../api/capabilities', () => ({
  useCapabilities: () => ({ status: 'ready', data: { features: { conversation_checkpoints: caps.on } } }),
}));
vi.mock('./AssistantProvider', () => ({
  useAssistantSession: () => ({ store: {} }),
  useAssistant: () => ({ queuePending: vi.fn() }),
}));

const conflict = (key: string, current: string): AiRewindObject => ({
  key, object_type: 'part_model', object_id: key.split(':')[1], title: 'P', status: 'conflict',
  current_version_id: current, ours_version_id: 'ours', target_version_id: 'target',
});

const user = { id: 'm1', seq: 3, role: 'user', kind: 'request', text: 'make it 50 wide', target: null, references: [],
  operation_id: 'op-1', payload: {}, created_at: '2026-11-05T00:00:00Z' } as unknown as AiMessage;

function detail(branches: number): AiConversationDetail {
  return {
    conversation: { id: 'c1', archived: false, project: { id: 'p1', code: 'P', name: 'P' } },
    messages: [user], operations: [], composer: { target_key: null, references: [] },
    branches: Array.from({ length: branches }, (_, i) => ({ key: i ? `b-${i}` : 'main', parent: i ? 'main' : null, fork_seq: i ? 3 : null,
      active: i === branches - 1, in_view: true, messages: 2, first_request: { seq: 3, text: `request ${i}` }, last_seq: 4 })),
  } as unknown as AiConversationDetail;
}

function render(d: AiConversationDetail): string {
  return renderToStaticMarkup(h(I18nProvider, null, h(CheckpointProvider, { detail: d, onPrefill: () => {} },
    h(BranchSwitcher, { detail: d }), h(UserMessageActions, { m: user }))));
}

describe('conversation checkpoints', () => {
  it('reads the switch from the raw capability map, off when absent', () => {
    expect(checkpointsEnabled({ status: 'ready', data: { features: { conversation_checkpoints: true } } as never })).toBe(true);
    expect(checkpointsEnabled({ status: 'ready', data: { features: {} } as never })).toBe(false);
    expect(checkpointsEnabled({ status: 'loading', data: null })).toBe(false);
  });

  it('turns a 409 rewind_conflict into its objects and resends pinned to the heads shown', () => {
    const listed = [conflict('part_model:a', 'v9'), conflict('part_model:b', 'v7')];
    expect(rewindConflicts(new ApiError(409, 'rewind_conflict', 'x', { conflicts: listed }))).toEqual(listed);
    expect(rewindConflicts(new ApiError(409, 'head_changed', 'x'))).toBeNull();
    const body = resolvedBody({ idempotency_key: 'k1', mode: 'models_and_conversation' }, listed, { 'part_model:b': 'restore' });
    expect(body).toEqual({ idempotency_key: 'k1', mode: 'models_and_conversation',
      choices: { 'part_model:a': 'keep', 'part_model:b': 'restore' }, expected_heads: { 'part_model:a': 'v9', 'part_model:b': 'v7' } });
  });

  it('counts what a move did and finds the request of a result', () => {
    const objects = ['restored', 'restored', 'archived', 'kept', 'skipped', 'unchanged']
      .map((status, i) => ({ ...conflict(`part:${i}`, 'v'), status })) as AiRewindObject[];
    expect(moveCounts(objects)).toEqual({ restored: 2, archived: 1, kept: 2 });
    expect(requestOf(detail(1), { message_id: 'm1' })).toBe(user);
    expect(requestOf(detail(1), { message_id: 'folded' })).toBeNull();
    expect(changeTarget({ object_type: 'part_model', version_id: 'r' })).toBe('part_revision');
    expect(changeTarget({ object_type: 'part_drawing', version_id: 'd' })).toBeNull();
    expect(isCheckpointNotice({ kind: 'notice', payload: { code: 'rewind' } })).toBe(true);
    expect(isCheckpointNotice({ kind: 'notice', payload: { code: 'task_changed' } })).toBe(false);
  });

  it('sends a move again while the stopped work is still ending, and only then', async () => {
    const busy = new ApiError(409, 'rewind_busy', 'x');
    expect(isRewindBusy(busy)).toBe(true);
    expect(isRewindBusy(new ApiError(409, 'rewind_conflict', 'x'))).toBe(false);
    const send = vi.fn().mockRejectedValueOnce(busy).mockRejectedValueOnce(busy).mockResolvedValue('done');
    const onBusy = vi.fn();
    await expect(retryWhileBusy(send, { onBusy, stopped: () => false, waitMs: 0 })).resolves.toBe('done');
    expect([send.mock.calls.length, onBusy.mock.calls.length]).toEqual([3, 2]);
    const other = vi.fn().mockRejectedValue(new ApiError(409, 'rewind_conflict', 'x'));
    await expect(retryWhileBusy(other, { onBusy, stopped: () => false, waitMs: 0 })).rejects.toMatchObject({ code: 'rewind_conflict' });
    const closed = vi.fn().mockRejectedValue(busy);
    await expect(retryWhileBusy(closed, { onBusy, stopped: () => true, waitMs: 0 })).rejects.toBe(busy);
    expect(closed).toHaveBeenCalledTimes(1);  // closed dialog: no resend
  });

  it('keeps the branch list through incremental polls, which do not carry it', () => {
    const prev = detail(2);
    const polled = { ...detail(0), conversation: { ...prev.conversation, version: 1 }, messages: [] } as unknown as AiConversationDetail;
    delete (polled as { branches?: unknown }).branches;
    (prev.conversation as { version: number }).version = 1;
    expect(conversationBranchesOf(mergeDetail(prev, polled, { incremental: true }))).toHaveLength(2);
    expect(conversationBranchesOf(mergeDetail(prev, detail(3), { incremental: false }))).toHaveLength(3);
  });

  it('shows message actions and the branch switcher only while the switch is on', () => {
    caps.on = true;
    const html = render(detail(2));
    expect(html).toContain('Rewind to before this');
    expect(html).toContain('Edit and rerun');
    expect(html).toContain('Branches (2)');
    expect(render(detail(1))).not.toContain('Branches');
    caps.on = false;
    expect(render(detail(2))).toBe('');
  });

  it('shows what a move changes and keeps before it runs and sends it as previewed (RC09-A01)', () => {
    const listed = [conflict('part_model:a', 'v9')];
    const preview: AiMovePreview = { action: 'rewind', mode: 'models_and_conversation', plan_sha256: 'plan-1', conflict: listed,
      change: [{ ...conflict('part:q', 'q'), title: 'Cover', status: 'archived' }],
      keep: [{ ...conflict('part_model:q', 'q1'), title: 'Cover R1', status: 'unchanged', reason: 'archived_with_part' }],
      side_effects: ['folds_messages', 'new_versions'], snapshot: { as_of: '2026-11-11T05:00:00+00:00', active_branch_key: 'main', through_seq: 7 } };
    expect(previewedBody({ idempotency_key: 'k1' }, preview, listed, {})).toEqual({ idempotency_key: 'k1', expected_plan: 'plan-1',
      choices: { 'part_model:a': 'keep' }, expected_heads: { 'part_model:a': 'v9' } });
    expect(previewedBody({ idempotency_key: 'k1' }, null, null, {})).toEqual({ idempotency_key: 'k1' });
    expect(isPlanChanged(new ApiError(409, 'rewind_plan_changed', 'x'))).toBe(true);
    const html = renderToStaticMarkup(h(I18nProvider, null, h(MovePreview, { preview, error: null, changed: true })));
    expect(html).toContain('role="note"');
    expect(html.indexOf('Cover</b>')).toBeLessThan(html.indexOf('Cover R1</b>'));  // what changes, then what stays
    expect(html.match(/<li>/g)).toHaveLength(2);
    expect(html).toContain('class="warn-text small"');  // the plan moved since the last preview
    expect(html).toContain('through message #7');  // AC36: the view the preview read
  });
});
