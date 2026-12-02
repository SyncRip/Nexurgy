import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiMessage, AiOperation, OrchestratorStep } from '../../api/assistant';
import { ToastProvider } from '../../components/ui/Toast';
import { DICTS, translate } from '../../i18n/core';
import { I18nProvider, type TFunction } from '../../i18n/I18nProvider';
import { adoptedDesignPlan, designChoicePlan } from './designChoiceFixtures.test-support';
import { createDesignChoiceDrafts } from './designChoices';
import { draftKey, EMPTY_DRAFT, type ComposerDraft } from './drafts';
import { driftNames, failurePointText } from './FollowUpActions';
import { followUpDraftKey, prepareFollowUp } from './followUps';
import { conversationEntries, type GenerationJourney, type JourneyStatus } from './journey';
import { prominentJourneyOperation } from './JourneyCard';
import { JourneyNavigator } from './JourneyNavigator';
import { MessageList } from './MessageList';

// The existing operation suites own form semantics. Here their identities make accidental duplicate mounts visible.
const savedDrafts = new Map<string, ComposerDraft>();
const session = {
  store: { send: vi.fn(), refresh: vi.fn() }, capabilities: null, bumpList: vi.fn(),
  drafts: { key: (id: string) => draftKey('user', id), read: (key: string) => savedDrafts.get(key) ?? EMPTY_DRAFT,
    write: (key: string, draft: ComposerDraft) => savedDrafts.set(key, draft), persistent: true },
  designDrafts: createDesignChoiceDrafts(null, 'user'),
};
vi.mock('./AssistantProvider', () => ({ useAssistantSession: () => session }));
vi.mock('./OperationCard', () => ({
  OperationCard: ({ op, presentation }: { op: AiOperation; presentation?: string }) => h('article', {
    'data-op-id': op.id, 'data-presentation': presentation,
  }, op.question ? h('input', { 'data-form-id': op.id }) : `Saved operation ${op.id}`),
  revealOperation: vi.fn(),
}));
vi.mock('./TurnCard', () => ({
  TurnCard: ({ op, presentation }: { op: AiOperation; presentation?: string }) => h('article', {
    'data-op-id': op.id, 'data-presentation': presentation,
  }, op.question ? h('input', { 'data-form-id': op.id }) : `Saved turn ${op.id}`),
  toolLabel: (_t: unknown, tool: string) => tool,
}));

const TIME = '2026-10-18T00:00:00Z';
function operation(id: string, patch: Partial<AiOperation> = {}): AiOperation {
  return {
    id, conversation_id: 'conversation', message_id: 'request', kind: 'ask', status: 'succeeded',
    request: { text: 'One short request', operation: 'ask', requested_operation: 'auto', target: null, references: [],
      constraints: [], task_id: null, model_config_id: null, client_request_id: 'request-id', runtime: 'orchestrator',
      root_op_id: 'root', trigger: id === 'root' ? { type: 'request' } : { type: 'sub_agent', operation_id: 'child', status: 'succeeded' } },
    task: null, part: null, run: null, question: null, result: null, error: null, simulated: true,
    retry_of: null, context_build: null, created_at: TIME, updated_at: TIME, finished_at: TIME, ...patch,
  };
}
function message(id: string, seq: number, patch: Partial<AiMessage> = {}): AiMessage {
  return { id, seq, role: 'assistant', kind: 'operation', text: id, target: null, references: [], operation_id: null,
    payload: {}, created_at: TIME, ref_status: {}, ...patch };
}
function fixture(childPatch: Partial<AiOperation> = {}): AiConversationDetail {
  return {
    conversation: { id: 'conversation', title: 'Conversation', project: { id: 'project', code: 'TEST', name: 'Simulated QA' }, task: null,
      archived: false, archived_at: null, constraints: [], summary_status: null, forked_from: null, version: 1,
      last_activity_at: TIME, created_at: TIME },
    operations: [operation('root'), operation('child', { kind: 'model_create', parent_operation_id: 'root',
      request: { ...operation('root').request, operation: 'model_create', runtime: 'tool_agent', trigger: undefined },
      result: { kind: 'model', items: [] }, ...childPatch }), operation('wake')],
    messages: [message('request', 1, { role: 'user', kind: 'request', operation_id: 'root', text: 'One short request' }),
      message('root-message', 2, { operation_id: 'root' }), message('child-message', 3, { operation_id: 'child' }),
      message('earlier-answer', 4, { kind: 'answer', operation_id: 'root', text: 'Earlier explanation' }),
      message('notice', 5, { kind: 'notice', payload: { event: 'sub_agent_finished', operation_id: 'child' } }),
      message('wake-message', 6, { operation_id: 'wake' }),
      message('latest-answer', 7, { kind: 'answer', operation_id: 'wake', text: 'Latest explanation' })],
    composer: { target_key: null, references: [], ref_status: {} },
  };
}
function render(detail: AiConversationDetail): string {
  return renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ToastProvider, null,
    h(MessageList, { detail, onPrefill: () => {} })))));
}
function journey(detail: AiConversationDetail): GenerationJourney {
  const entry = conversationEntries(detail)[0];
  if (entry.kind !== 'journey') throw new Error('Expected a projected journey');
  return entry.journey;
}

beforeEach(() => { savedDrafts.clear(); vi.clearAllMocks(); });

describe('task journey composition', () => {
  it('renders every operation and saved message once, with latest explanation before folded activity', () => {
    const detail = fixture();
    const html = render(detail);
    expect(html.match(/data-journey-id=/g)).toHaveLength(1);
    for (const op of detail.operations) expect(html.match(new RegExp(`data-op-id="${op.id}"`, 'g'))).toHaveLength(1);
    for (const m of detail.messages) expect(html.match(new RegExp(`data-message-id="${m.id}"`, 'g'))).toHaveLength(1);
    const [visible, activity] = html.split('<details class="as-journey-activity">');
    expect(visible).toContain('Saved operation child');
    expect(visible).toContain('Latest explanation');
    expect(visible).not.toContain('Earlier explanation');
    expect(activity).toContain('Earlier explanation');
    expect(activity).toContain('Saved turn root');
    expect(activity).toContain('Saved turn wake');
    expect(html.match(/data-presentation="journey"/g)).toHaveLength(3);
  });

  it('shows the request root\'s intent-coverage table under the final reply once the request ended (CAP-01 A01-10)', () => {
    const covered = (childPatch: Partial<AiOperation>) => {
      const detail = fixture(childPatch);
      detail.operations[0].result = { kind: 'orchestrator', steps: [], intent_coverage: [{ kind: 'component', quote: '驾驶舱', to: '驾驶舱',
        status: 'not_satisfied', basis: 'check', reason: '', evidence: [{ check: 'component', status: 'failed', message: 'component 驾驶舱: missing' }] }],
      } as unknown as AiOperation['result'];
      return render(detail).split('<details class="as-journey-activity">')[0];
    };
    const shown = covered({});
    expect(shown.indexOf('data-intent-coverage')).toBeGreaterThan(shown.indexOf('Latest explanation'));
    expect(shown).toContain('component 驾驶舱: missing');
    expect(covered({ status: 'running' })).not.toContain('data-intent-coverage');
  });

  it('formats current and historical answers while keeping user text literal and follow-ups unchanged', () => {
    const detail = fixture();
    detail.messages[0].text = '**用户要求**：保留 * 原字符';
    detail.messages[3].text = '**历史说明**：模型仍在生成。';
    detail.messages[6].text = '### 交付资料\n\n1. **零件 R1**：50×50×50 mm。\n\n未经工程审核。';
    detail.messages[6].payload.follow_ups = ['查看工程图', '修改尺寸'];
    const html = render(detail);
    const [current, history] = html.split('<details class="as-journey-activity">');
    expect(current).toContain('<p class="as-msg-text">**用户要求**：保留 * 原字符</p>');
    expect(current).toContain('<h3>交付资料</h3>');
    expect(current).toContain('<strong>零件 R1</strong>：50×50×50 mm。');
    expect(current).toContain('未经工程审核。');
    expect(history).toContain('<strong>历史说明</strong>：模型仍在生成。');
    expect(html.match(/class="as-msg-text as-markdown"/g)).toHaveLength(2);
    expect(current.match(/class="as-followup-text"/g)).toHaveLength(2);
    expect(current).toContain('<span class="as-followup-text">查看工程图</span>');
    expect(current).toContain('<span class="as-followup-text">修改尺寸</span>');
    expect(session.store.send).not.toHaveBeenCalled();
  });

  it('keeps active child work visible after the main reply ended', () => {
    const html = render(fixture({ status: 'running' }));
    expect(html).toContain('data-journey-state="running"');
    expect(html).toContain('View progress');
    expect(html.split('<details class="as-journey-activity">')[0]).toContain('data-op-id="child"');
    expect(html.split('<details class="as-journey-activity">')[0]).toContain('data-engineering-role="modeling"');
    expect(html).toContain('data-answer-role="progress"');
    expect(html).toContain('Progress update');
  });

  it.each(['running', 'failed', 'cancelled'] as const)('keeps task coordination distinct from %s assembly workflow activity', (status) => {
    const html = render(fixture({ kind: 'assembly_create', status, result: { kind: 'assembly', items: [] } }));
    const heading = html.match(/<header class="as-journey-head">[\s\S]*?<\/header>/)?.[0];
    expect(heading).toContain('data-engineering-role="manager"');
    expect(heading).toContain('Task coordinator');
    expect(heading).not.toContain('data-engineering-role="assembly"');
    expect(html).toContain(`data-journey-state="${status}"`);
    if (status === 'running') {
      const activity = html.match(/<div class="as-journey-current">[\s\S]*?<\/div>/)?.[0];
      expect(activity).toContain('Current activity');
      expect(activity).toContain('Assembly generation workflow');
      expect(activity).not.toContain('data-engineering-role');
    }
  });

  it('shows one current delivery summary and omits only its redundant generated-state paragraph', () => {
    const detail = fixture({ result: { kind: 'model', items: [], cad_result: {
      event_id: 'saved-model', object_type: 'part_model', object_id: 'part', version_id: 'revision',
      base_version_id: null, version_label: 'R1', asset_version_id: null, requirements: [], changes: [], checks: {},
      artifacts: [], undo: { eligible: false, expected_head: 'revision' },
    } }, completion_events: [{ event_id: 'completion', generation: 1, event_seq: 1,
      phase: 'terminal', outcome: 'succeeded', wake_state: 'consumed', notice_seq: 5 }] });
    detail.operations[2].result = { kind: 'orchestrator', steps: [], trigger: detail.operations[2].request.trigger!,
      simulated: true, completion_context: ['completion'] } as unknown as AiOperation['result'];
    const html = render(detail);
    expect(html.match(/data-answer-role="delivery"/g)).toHaveLength(1);
    expect(html).toContain('Delivery summary');
    expect(html).not.toContain('class="as-journey-state"');
    expect(html.match(/Latest explanation/g)).toHaveLength(1);
    expect(html.match(/Earlier explanation/g)).toHaveLength(1);
    expect(html).toContain('Earlier update');
    // Existing records without exact consumption evidence still retain their useful saved-result hint.
    detail.operations[2].result = null;
    expect(render(detail)).toContain('class="as-journey-state"');
    expect(render(detail)).toContain('data-answer-role="response"');
  });

  it('folds old suggestions but keeps an uncertain historical retry accessible with its original draft', () => {
    const detail = fixture();
    detail.operations[0].status = 'running';
    const old = detail.messages[3];
    old.payload.follow_ups = ['Old suggestion', 'Retry original action', 'Already submitted'];
    detail.messages[6].payload.follow_ups = ['Current suggestion'];
    const original = prepareFollowUp({ target: null, references: [] }, 'Retry original action', EMPTY_DRAFT, () => 'lost-request');
    const uncertainKey = followUpDraftKey(session.drafts.key(detail.conversation.id), old.id, 'Retry original action');
    session.drafts.write(uncertainKey, original);
    session.drafts.write(followUpDraftKey(session.drafts.key(detail.conversation.id), old.id, 'Already submitted'),
      prepareFollowUp({ target: null, references: [] }, 'Already submitted', EMPTY_DRAFT, () => 'recorded-request'));
    detail.messages.push(message('acknowledgement', 8, { role: 'user', kind: 'request', text: 'Recorded action',
      payload: { client_request_id: 'recorded-request' } }));
    const html = render(detail);
    const [current, history] = html.split('<details class="as-journey-activity">');
    expect(current).toContain('Current suggestion');
    expect(current).not.toContain('Old suggestion');
    const [retry, suggestions] = history.split('<details class="as-followups-history">');
    expect(retry).toContain('data-followup-state="retry"');
    expect(retry).not.toContain('data-followup-state="retry" disabled');
    expect(retry).toContain('Retry original action');
    expect(suggestions).toContain('Old suggestion');
    expect(suggestions).toContain('data-followup-state="submitted" disabled=""');
    expect(html.match(/<span class="as-followup-text">Retry original action<\/span>/g)).toHaveLength(1);
    expect(savedDrafts.get(uncertainKey)).toEqual(original);
    expect(savedDrafts.get(uncertainKey)?.requestId).toBe('lost-request');
    expect(session.store.send).not.toHaveBeenCalled();
    expect(render(detail)).toContain('data-followup-state="retry"');
    detail.messages.push(message('late-ack', 9, { role: 'user', kind: 'request', text: 'Recorded retry',
      payload: { client_request_id: 'lost-request' } }));
    const acknowledged = render(detail);
    expect(acknowledged).not.toContain('data-followup-state="retry"');
    expect(acknowledged.match(/data-followup-state="submitted" disabled=""/g)).toHaveLength(2);
    expect(savedDrafts.get(uncertainKey)).toEqual(original);
  });

  it.each(['waiting_input', 'failed', 'cancelled'] as const)('keeps the %s hint and avoids a delivery claim', (status) => {
    const html = render(fixture({ status }));
    expect(html).toContain('class="as-journey-state"');
    expect(html).not.toContain('data-answer-role="delivery"');
  });

  it('keeps the manager reply and immutable engineer failure notice truthful even after later child success', () => {
    const detail = fixture();
    const notice = detail.messages.find((m) => m.kind === 'notice')!;
    notice.payload = { event: 'sub_agent_finished', operation_id: 'child', kind: 'model_create', status: 'failed' };
    const html = render(detail);
    expect(html).toContain('data-engineering-role="manager"');
    expect(html).toContain('3D modeling engineer · AI: operation failed');
    expect(html).not.toContain('the project manager continues');
    expect(html).toContain('Latest explanation');
    expect(html).toContain('Earlier explanation');
  });

  it.each([
    ['succeeded', 'Assembly generation workflow finished. Generated results remain in the work record.'],
    ['failed', 'Assembly generation workflow failed. See the error in the work record.'],
    ['cancelled', 'Assembly generation workflow ended (Cancelled).'],
  ])('names the workflow in its immutable %s notice instead of another manager employee', (status, expected) => {
    const detail = fixture({ kind: 'assembly_create', status: 'running', result: { kind: 'assembly', items: [] } });
    detail.messages.find((m) => m.kind === 'notice')!.payload = {
      event: 'sub_agent_finished', operation_id: 'child', kind: 'assembly_create', status,
    };
    const html = render(detail);
    expect(html).toContain(expected);
    expect(html).not.toContain('Project manager · AI: operation');
    expect(html).not.toContain('Assembly engineer · AI: operation');
    expect(html).toContain('data-journey-state="running"');
  });

  it('keeps a bound decision form outside activity with its single operation identity', () => {
    const detail = fixture({ status: 'waiting_input', question: { kind: 'clarification', questions: ['Choose the material'], can_answer: true } });
    const html = render(detail);
    expect(html).toContain('Go to choices');
    expect(html.match(/data-form-id="child"/g)).toHaveLength(1);
    expect(html.split('<details class="as-journey-activity">')[0]).toContain('data-form-id="child"');
  });

  it('retains an extra operation message without mounting another form and leaves unknown history readable', () => {
    const detail = fixture();
    detail.messages.push(message('extra', 8, { operation_id: 'child', text: 'Extra saved operation notice' }),
      message('legacy', 9, { kind: 'answer', text: 'Unrelated legacy answer' }));
    const html = render(detail);
    expect(html.match(/data-op-id="child"/g)).toHaveLength(1);
    expect(html.match(/Extra saved operation notice/g)).toHaveLength(1);
    expect(html).toContain('data-message-id="legacy"');
    expect(html).toContain('Unrelated legacy answer');
  });

  it('keeps a failed tool in the main work even when its containing turn succeeded', () => {
    const detail = fixture();
    detail.operations[0].result = { kind: 'orchestrator', steps: [{ index: 0, tool: 'plan_design', status: 'failed' } as OrchestratorStep] } as unknown as AiOperation['result'];
    const html = render(detail);
    expect(html).toContain('data-journey-state="failed"');
    expect(html.split('<details class="as-journey-activity">')[0]).toContain('data-op-id="root"');
  });

  it('keeps an unresolved tool error visible alongside running child work, while recovered calls stay in history', () => {
    const detail = fixture({ status: 'running' });
    const steps = [{ index: 0, tool: 'plan_design', status: 'failed' } as OrchestratorStep];
    detail.operations[0].result = { kind: 'orchestrator', steps } as unknown as AiOperation['result'];
    const active = render(detail);
    expect(active).toContain('data-journey-state="running"');
    expect(active.split('<details class="as-journey-activity">')[0]).toContain('data-op-id="root"');
    steps.push({ index: 1, tool: 'plan_design', status: 'ok' } as OrchestratorStep);
    expect(render(detail).split('<details class="as-journey-activity">')[0]).toContain('data-op-id="root"');
    const refs: OrchestratorStep['refs'] & { design_version_id: string } = { design_version_id: designChoicePlan.ref.version_id };
    steps[1].refs = refs;
    detail.operations[0].result = { ...detail.operations[0].result!, design_plan: { ...designChoicePlan, status: 'adopted' } };
    const recovered = render(detail);
    expect(recovered.split('<details class="as-journey-activity">')[0]).not.toContain('data-op-id="root"');
    expect(recovered.split('<details class="as-journey-activity">')[1]).toContain('data-op-id="root"');
  });

  it('does not fold terminal orchestration with current questions, saved CAD or Undo actions', () => {
    const detail = fixture();
    const j = journey(detail);
    const turn = detail.operations[0];
    expect(prominentJourneyOperation(turn, j)).toBe(false);
    expect(prominentJourneyOperation({ ...turn, question: { kind: 'confirm', tool: 'create_part', args: {} } }, j)).toBe(true);
    const undo = { kind: 'orchestrator', steps: [{ index: 0, tool: 'create_part', status: 'ok', undo: true }] } as unknown as AiOperation['result'];
    expect(prominentJourneyOperation({ ...turn, result: undo }, j)).toBe(true);
  });
});

describe('current task navigation', () => {
  it.each<[JourneyStatus, string]>([
    ['waiting', 'Go to choices'], ['running', 'View progress'], ['plan_ready', 'Review plan'],
    ['failed', 'View issue'], ['partial', 'View unfinished work'], ['generated', 'View results'],
    ['complete', 'View reply'], ['cancelled', 'View record'],
  ])('gives %s a specific navigation action', (status, label) => {
    const html = renderToStaticMarkup(h(I18nProvider, null, h(JourneyNavigator, { journey: { ...journey(fixture()), status }, onNavigate: () => {} })));
    expect(html).toContain(label);
    expect(html.match(/<button/g)).toHaveLength(status === 'running' || status === 'waiting' ? 2 : 1);
    expect(html).not.toContain('<input');
  });

  it('shows a failed task\'s options as recovery stages and its failure recovered only once the server re-checked it (RC09-A03)', () => {
    const detail = fixture({ status: 'failed', recovery: { attempt: null, entry: { stage: 'offered', operation_id: null } } });
    detail.messages[6].payload.follow_ups = ['Only redo the mates', 'Drawings only'];
    session.drafts.write(followUpDraftKey(session.drafts.key(detail.conversation.id), 'latest-answer', 'Drawings only'),
      prepareFollowUp({ target: null, references: [] }, 'Drawings only', EMPTY_DRAFT, () => 'draft-1', { of_operation: 'child', kind: 'follow_up' }));
    expect(journey(detail).status).toBe('failed');
    const html = render(detail);
    expect(html).toContain('data-recovery-stage="offered"');
    expect(html).toContain('data-recovery-stage="drafted"');
    expect(html).not.toContain('data-recovery-stage="recovered"');
    detail.operations[1].recovery = { attempt: null, entry: { stage: 'sent', operation_id: 'later' } };
    expect(journey(detail).status).toBe('failed');  // sent is not recovered
    detail.operations[1].recovery = { attempt: null, entry: { stage: 'recovered', operation_id: 'later' } };
    expect(journey(detail).status).toBe('complete');  // the failure stays in the history as recovered
    expect(render(detail)).toContain('data-recovery-stage="recovered"');
  });
});

describe('recovery impact and missing results in the reader\'s words', () => {
  const zh: TFunction = (key, vars) => translate(DICTS.zh, key, vars);

  it('names the failure point and the drifted objects without raw identifiers (RC08-A07)', () => {
    const node = failurePointText(zh, { operation_id: 'a', operation_kind: 'assembly_create', type: 'node', node_id: 'assembly', code: 'assembly_partial' });
    const result = failurePointText(zh, { operation_id: 'a', operation_kind: 'model_create', type: 'result', codes: ['check_failed', 'check_failed', 'relation_failed'] });
    const operationPoint = failurePointText(zh, { operation_id: 'a', operation_kind: 'assembly_create', type: 'operation', code: 'relation_failed' });
    expect([node, result]).toEqual(['运行步骤 装配（装配未包含全部目标）', '结果检查未通过（检查未通过、配合关系未满足）']);
    expect(operationPoint).not.toMatch(/assembly_create|relation_failed/);
    // each drifted object by its type and title, also one the preview never listed (the part)
    expect(driftNames(zh, [{ key: 'part_model:p', object_type: 'part_model', object_id: 'p', version_id: 'r3', title: 'CK-P R3' },
      { key: 'part:q', object_type: 'part', object_id: 'q', version_id: 'q', title: 'CK-Q · Cover' }])).toBe('模型 CK-P R3、零件 CK-Q · Cover');
  });

  it('says why a declared scope that saved nothing needs attention (RC08-A04)', () => {
    const detail = fixture();
    const scope = { fidelity: 'display_concept', fidelity_basis: '', structure: 'assembly', structure_basis: '', components: [], topology: 'solid',
      scale: { overall_mm: [], basis: '' }, deliverables: {}, names: { assembly: null, parts: {} }, reuse: [], reuse_only: false, omitted: [],
      assumptions: [], capability: { verdict: 'supported', missing: [] }, enhancement_id: null };
    detail.operations[0].request = { ...detail.operations[0].request, scope } as AiOperation['request'];
    expect(journey(detail).status).toBe('failed');
    expect(render(detail)).toContain('The result this request&#x27;s scope asks for was not saved.');
  });
});

describe('the current request marker (11-27-ux-first-minutes A)', () => {
  const clock = (accepted: string, terminal: string | null): NonNullable<AiOperation['timing']> => ({
    accepted_at: accepted, terminal_at: terminal, chain: { attempt: 1, first_operation_id: 'x', accepted_at: accepted }, activity: null });
  /** fixture()'s finished request, then two later requests of their own (`second`, `third`), each with its clock. */
  function requests(third: string | null, second: string | null = null): AiConversationDetail {
    const detail = fixture();
    const later = (id: string, at: string, terminal: string | null) => operation(id, {
      status: terminal ? 'succeeded' : 'running', message_id: `request-${id}`, finished_at: terminal, created_at: at, updated_at: at,
      request: { ...operation('root').request, client_request_id: `crid-${id}`, root_op_id: id, trigger: { type: 'request' } },
      timing: clock(at, terminal), request_operation_id: id });
    return { ...detail,
      operations: [...detail.operations.map((op) => op.id === 'root' ? { ...op, timing: clock(TIME, TIME), request_operation_id: 'root' } : op),
        later('second', '2026-10-18T00:01:00Z', second), later('third', '2026-10-18T00:02:00Z', third)],
      messages: [...detail.messages, message('request-second', 8, { role: 'user', kind: 'request', operation_id: 'second', text: 'Second request' }),
        message('request-third', 9, { role: 'user', kind: 'request', operation_id: 'third', text: 'Third request' })] };
  }
  const marked = (html: string) => [...html.matchAll(/<article [^>]*data-journey-id="([^"]+)"[^>]*>/g)]
    .filter(([tag]) => tag.includes('data-request-current')).map(([, id]) => id);

  it('marks only the newest request that has not ended, and none once every request ended', () => {
    const running = render(requests(null));
    expect(running.match(/data-journey-id=/g)).toHaveLength(3);
    expect(marked(running)).toEqual(['third']);
    expect(marked(render(requests('2026-10-18T00:03:00Z')))).toEqual(['second']);
    expect(marked(render(requests('2026-10-18T00:03:00Z', '2026-10-18T00:02:30Z')))).toEqual([]);
  });
});

describe('the adopted design\'s values after the answer (11-27-ux-first-minutes D, AC17, AC19)', () => {
  /** fixture()'s ended request whose root adopted `plan` under `policy` (Turbo never waits; Standard adopted without a wait). */
  function designed(policy: 'turbo' | 'standard', { plan = adoptedDesignPlan, child = {}, root = {} }: {
    plan?: typeof adoptedDesignPlan; child?: Partial<AiOperation>; root?: Partial<AiOperation> } = {}): AiConversationDetail {
    const detail = fixture(child);
    detail.operations[0] = { ...detail.operations[0], execution_policy: policy,
      result: { kind: 'orchestrator', steps: [], design_plan: plan } as unknown as AiOperation['result'], ...root };
    return detail;
  }
  /** The marker is rendered, and not inside any <details> left open before it. */
  const outsideDetails = (html: string, marker: string) => {
    const before = html.slice(0, html.indexOf(marker));
    return html.includes(marker) && (before.match(/<details[ >]/g) ?? []).length === (before.match(/<\/details>/g) ?? []).length;
  };

  it.each(['turbo', 'standard'] as const)('shows the prefilled form under the final answer of an ended %s request, outside every <details>', (policy) => {
    const html = render(designed(policy));
    expect(outsideDetails(html, 'data-design-mode="adopted"')).toBe(true);
    expect(html.indexOf('data-design-after-build')).toBeGreaterThan(html.indexOf('Latest explanation'));
    expect(html).toMatch(/<input class="input as-design-prefill"[^>]*value="120"/);
    expect(html.match(/data-design-mode="adopted"/g)).toHaveLength(1);
  });

  it('shows nothing while the request runs, for a design awaiting a choice, after a cancel, or once a newer design exists', () => {
    expect(render(designed('turbo', { child: { status: 'running' } }))).not.toContain('data-design-after-build');
    expect(render(designed('standard', { plan: { ...adoptedDesignPlan, status: 'awaiting_choice' } }))).not.toContain('data-design-after-build');
    expect(render(designed('turbo', { root: { status: 'cancelled' } }))).not.toContain('data-design-after-build');
    const newer = designed('turbo');
    newer.operations.push(operation('later', { created_at: '2026-10-18T00:05:00Z', message_id: 'request-later',
      request: { ...operation('root').request, root_op_id: 'later', trigger: { type: 'request' }, client_request_id: 'crid-later' },
      result: { kind: 'orchestrator', steps: [], design_plan: { ...adoptedDesignPlan, ref: { ...adoptedDesignPlan.ref, version_id: 'later-version', version: 2 } } } as unknown as AiOperation['result'] }));
    newer.messages.push(message('request-later', 8, { role: 'user', kind: 'request', operation_id: 'later', text: 'Later request' }));
    const html = render(newer);
    expect(html.match(/data-design-after-build=/g)).toHaveLength(1);
    expect(html).toContain('data-design-after-build="later-version"');
  });

  it('lists each value the person set with the check that covered it, one state per value', () => {
    const html = render(designed('turbo', { plan: { ...adoptedDesignPlan, confirmed: [
      { decision_key: 'width', label: 'Mounting width', value: 150, unit: 'mm', state: 'checked',
        check: { name: 'model.compile_check', status: 'passed', subject: 'Support R2' } },
      { decision_key: 'gap', label: 'Gap', value: 12, unit: 'mm', state: 'failed',
        check: { name: 'assembly.mate_residual', status: 'conflict', subject: 'A2 M-01' } },
      { decision_key: 'height', label: 'Base height', value: 15, unit: 'mm', state: 'not_checked', check: null, reason: 'no_product_check' },
    ] } }));
    expect(outsideDetails(html, 'data-confirmed=""')).toBe(true);
    expect([...html.matchAll(/data-confirmed-state="([a-z_]+)"/g)].map(([, state]) => state)).toEqual(['checked', 'failed', 'not_checked']);
    expect(html).toContain('compile check · Support R2');
    expect(html).toContain('mate check · A2 M-01');
    expect(html).toContain('Check failed');
    expect(html).toContain('No product check covers this value');
  });
  it('shows the parameter panel (E, AC21) after the answer, outside every <details>; a design without one says so in one line', () => {
    const parameters = [{ index: 0, key: 'bt', label: 'Plate thickness', value: 10, unit: 'mm', min: 5, max: 30, drives: 3,
      moves_parts: true, check: 'not_checked' as const }];
    const html = render(designed('turbo', { plan: { ...adoptedDesignPlan, questions: [], parameters,
      parameters_hidden: { count: 0, idle: [] } } }));
    expect(outsideDetails(html, 'data-parameter-panel=')).toBe(true);
    expect(html.indexOf('data-parameter-panel=')).toBeGreaterThan(html.indexOf('Latest explanation'));
    expect(html).toMatch(/<input[^>]*class="input as-design-prefill"[^>]*value="10"/);
    expect(html).not.toContain('data-design-mode="adopted"');  // no questions: no adopted-mode form
    const none = render(designed('standard', { plan: { ...adoptedDesignPlan, questions: [], parameters: [],
      parameters_hidden: { count: 1, idle: ['Module'] } } }));
    expect(outsideDetails(none, 'data-parameters-none=""')).toBe(true);
    expect(none).toContain('This design has no dimension that drives others. Module: drives no other dimension; ask in the chat to change it.');
    expect(render(designed('turbo', { plan: { ...adoptedDesignPlan, questions: [] } }))).not.toContain('data-design-after-build');  // an older summary
    expect(render(designed('turbo', { child: { status: 'running' }, plan: { ...adoptedDesignPlan, parameters } }))).not.toContain('data-parameter-panel');
  });
});
