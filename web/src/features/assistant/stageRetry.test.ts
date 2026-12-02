// @vitest-environment jsdom
// WP04 (BHD1 fresh build remediation) C16 / C17: "retry only drawings and delivery" is offered on the G2 state, and the
// continue preview names what it does per object (will retry / needs the spec / needs a decision / kept).
import { render } from '@testing-library/react';
import { createElement as h } from 'react';
import { describe, expect, it } from 'vitest';
import type { AiOperation, AiRecoveryItem, AiRecoveryRecord } from '../../api/assistant';
import { I18nProvider } from '../../i18n/I18nProvider';
import { RecoveryItems } from './FollowUpActions';
import { showRecoveryPlan, shownRecoveryPlan, stageRetryBase } from './followUps';

const control = { code: 'control_unavailable', message: 'the server could not read its cancel state', retryable: true, recovery: 'retry_stage' };
const g2 = (drawings: object | null = control, status = 'failed') => ({
  id: 'op', kind: 'assembly_create', status, run: { id: 'run' },
  result: { kind: 'assembly', items: [], chain: { steps: [
    { node_id: 'assembly', node_type: 'assembly_from_spec', status: 'failed', value: { type: 'assembly', assembly_revision_id: 'A2' },
      error: { code: 'assembly_partial', message: '', retryable: false, recovery: 'fix_spec' } },
    { node_id: 'drawings', node_type: 'assembly_drawing', status: drawings ? 'failed' : 'succeeded', value: null, error: drawings },
    { node_id: 'delivery', node_type: 'delivery_package', status: 'succeeded', value: null, error: null },
  ] } },
}) as unknown as AiOperation;

describe('stage retry (WP04)', () => {
  it('is offered on the saved revision when drawings or delivery failed retryably, whatever the assembly gap', () => {
    expect(stageRetryBase(g2())).toBe('A2');
    expect(stageRetryBase(g2({ ...control, retryable: false }))).toBeNull();  // it would fail the same way
    expect(stageRetryBase(g2(null))).toBeNull();
    expect(stageRetryBase(g2(control, 'running'))).toBeNull();
  });

  it('sends the stage preview\'s plan, never the plain continue\'s', () => {
    const record = (stages?: string[]) => ({ of_operation: 'op', kind: 'continue', failure_point: null, plan_sha256: stages ? 'staged' : 'plain',
      preview: { redo: [], change: [], keep: [], side_effects: [] }, ...(stages ? { stages } : {}) }) as unknown as AiRecoveryRecord;
    const off = [showRecoveryPlan(record(), () => {}), showRecoveryPlan(record(['assembly_step', 'drawings', 'delivery']), () => {})];
    expect([shownRecoveryPlan('op', 'continue'), shownRecoveryPlan('op', 'continue', false, true)]).toEqual(['plain', 'staged']);
    off.forEach((f) => f());
  });

  it('lists per object what the continue does, with each revision\'s STEP state', () => {
    const items: AiRecoveryItem[] = [
      { object: 'D-27', kind: 'definition', action: 'needs_spec', reason: 'unsupported' },
      { object: 'D-38', kind: 'placement', action: 'needs_spec', reason: 'host_part_missing', instances: ['I-55', 'I-56', 'I-57', 'I-58'],
        waits_for: ['D-27'] },
      { object: 'D-43', kind: 'placement', action: 'needs_decision', reason: 'quantity_exceeds_positions', instances: ['I-69', 'I-70'] },
      { object: 'D-60', kind: 'placement', action: 'needs_decision', reason: 'duplicate_definition_candidate', instances: ['I-134'],
        questions: ['Q-002', 'Q-003'] },
      { object: 'BHD1 A2', kind: 'revision', action: 'retry', reason: 'step_not_exported', step: 'failed', error: 'step_export_failed' },
      { object: 'drawings', kind: 'stage', action: 'retry', reason: 'control_unavailable' },
      ...Array.from({ length: 43 }, (_, n) => ({ object: `D-${n}`, kind: 'definition' as const, action: 'skip' as const, reason: 'succeeded' })),
    ];
    const { container } = render(h(I18nProvider, null, h(RecoveryItems, { items })));
    const row = (action: string) => container.querySelector(`[data-action="${action}"]`)?.textContent ?? '';
    expect(row('needs_spec')).toContain('D-27');
    expect(row('needs_spec')).toContain('D-38 (I-55、I-56、I-57、I-58) · waits for D-27');  // AC15-P1
    expect(row('needs_decision')).toContain('D-43 (I-69、I-70)');
    expect(row('needs_decision')).toContain('D-60 (I-134) · open questions Q-002、Q-003');
    expect(row('retry')).toMatch(/BHD1 A2 · .*STEP.*\(step_export_failed\)/);
    expect(row('skip')).toContain('43');
  });
});
