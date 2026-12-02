// AC08 (C09): the spec readiness line of a spec_extract card counts buildable definitions, definitions blocked by
// questions and unanswered blocking questions separately — never "0 waiting for answers" while blocking questions are open.
import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AiOperation } from '../../api/assistant';
import type { SpecValue } from '../../api/orchestration';
import { ToastProvider } from '../../components/ui/Toast';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ThemeProvider } from '../../prefs/ThemeProvider';
import { OperationCard } from './OperationCard';

vi.mock('./AssistantProvider', () => ({
  useAssistantSession: () => ({ store: { detail: null }, keepDockOnLeave: vi.fn(), requestIds: { forget: vi.fn() } }),
  useAssistant: () => ({ pending: { references: [] } }),
}));

// SP-3 v1 of the BHD1 case: Turbo skipped the readiness gate, 52 definitions buildable, 0 blocked, and two blocking
// questions without an answer (Q-002 → D-24/D-60, Q-003 → D-24/D-61).
const q2 = { id: 'Q-002', subject: 'D-24.structure_scope[D-60]', question: '撤回此前将此声明作为已可合并代表的结论。', affects: ['D-24', 'D-60'], blocking: true, answer: null as unknown };
const q3 = { id: 'Q-003', subject: 'D-24.structure_scope[D-61]', question: '撤回此前duplicate_visual决定。', affects: ['D-24', 'D-61'], blocking: true, answer: null as unknown };
function spec(questions: SpecValue['open_questions']): SpecValue {
  return {
    type: 'engineering_spec', spec_id: 'sp3', spec_version_id: 'sp3-v1', code: 'SP-3', title: 'BHD1', version_no: 1,
    status: 'ready', execution_policy: 'turbo', simulated: false, counts: { definitions: 62, instances: 131, facts: 657 },
    path: '/specs/sp3?version=sp3-v1', open_questions: questions, assumptions: [],
    readiness: { gate: 'skipped_turbo', blocked_definitions: [], buildable_definitions: Array.from({ length: 52 }, (_, i) => `D-${i + 1}`) },
  };
}
function operation(value: SpecValue): AiOperation {
  return {
    id: 'op-spec', conversation_id: 'c', kind: 'spec_extract', status: 'succeeded', execution_policy: 'turbo',
    request: { references: [] }, question: null, error: null, run: null, task: null, part: null,
    result: { kind: 'spec_extract', items: [], spec: value },
  } as unknown as AiOperation;
}
function render(lang: 'zh' | 'en', value: SpecValue): string {
  vi.stubGlobal('localStorage', { getItem: () => lang, setItem: () => {} });
  return renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ThemeProvider, null,
    h(ToastProvider, null, h(OperationCard, { op: operation(value), archived: false }))))));
}

afterEach(() => vi.unstubAllGlobals());

describe('AC08 spec readiness counts', () => {
  it('SP-3: 52 buildable, 0 blocked definitions, 2 unanswered blocking questions; Turbo continued on assumptions', () => {
    const html = render('zh', spec([q2, q3]));
    expect(html).not.toContain('0 项待回答');
    expect(html).toContain('可构建定义 52 · 被问题阻断的定义 0 · 未回答的阻断问题 2');
    expect(html).toContain('data-unanswered-blocking="2"');
    expect(html).toContain('Turbo 已按假设继续构建，这 2 个阻断问题仍未回答（影响 D-24、D-60、D-61）');
    // regression: the question list and its entry stay
    expect(html).toContain('2 个待回答问题');
    expect(html).toContain('Q-002');
    expect(html).toContain('Q-003');
    expect(html).toContain('去规格页回答');
  });

  it('counts the saved spec value as recorded (open questions without blocking / answer fields)', () => {
    const recorded = [q2, q3].map(({ id, subject, question, affects }) => ({ id, subject, question, affects }));
    expect(render('zh', spec(recorded))).toContain('data-unanswered-blocking="2"');
  });

  it('negative: answering Q-002 leaves one; a non-blocking question is not counted', () => {
    const html = render('zh', spec([{ ...q2, answer: { value: 'one base' } }, q3, { ...q3, id: 'Q-004', blocking: false }] as SpecValue['open_questions']));
    expect(html).toContain('未回答的阻断问题 1');
    expect(html).toContain('data-unanswered-blocking="1"');
    expect(html).toContain('（影响 D-24、D-61）');
  });

  it('labels the three counts in English', () => {
    const html = render('en', spec([q2, q3]));
    expect(html).toContain('Buildable definitions 52 · definitions blocked by questions 0 · unanswered blocking questions 2');
    expect(html).not.toContain('0 waiting for answers');
  });
});
