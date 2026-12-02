import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { NodeRun } from '../../../api/types';
import { I18nProvider } from '../../../i18n/I18nProvider';
import { NodeFooter, ResultBlock } from './NodeResult';

const FILLET = { code: 'accounting_skipped', detail: 'edge breaks present: partial cylinder R3 (axis Z): a fillet?' };

const model = (requirements_check: Record<string, unknown>) =>
  ({ node_type: 'model_3d', status: 'succeeded', inputs: {}, outputs: { model: { type: 'model', rev_no: 3 }, requirements_check } }) as unknown as NodeRun;
const render = (nr: NodeRun) => renderToStaticMarkup(h(I18nProvider, null, h(ResultBlock, { nr, runs: undefined })));

describe('the canvas model result says how much a passed check covered (Q-02 / review)', () => {
  const base = { status: 'passed', items: { passed: 3 }, requirements: { total: 3 } };

  it('shows a limited pass as limited, with its reasons, never as a plain pass', () => {
    const html = render(model({ ...base, scope: 'limited', scope_reasons: [FILLET] }));
    expect(html).toContain('Passed (limited)');
    expect(html).toContain('Material accounting skipped: edge breaks present');
    expect(html).toContain('warn');
    expect(html).not.toContain('>passed<');
  });

  it('shows a pass recorded before scopes existed as scope unknown, and a full pass as passed', () => {
    expect(render(model(base))).toContain('Passed (scope unknown)');
    const full = render(model({ ...base, scope: 'full', scope_reasons: [] }));
    expect(full).toContain('>passed<');
    expect(full).not.toContain('limited');
    expect(render(model({ ...base, status: 'failed', scope: null }))).toContain('>failed<');
  });
});

describe('the node footer notes a takeover (routing R2, AC17)', () => {
  afterEach(() => { vi.unstubAllGlobals(); });
  const node = (outputs: Record<string, unknown>) =>
    ({ node_type: 'model_3d', status: 'succeeded', attempt: 1, max_attempts: 1, inputs: {}, outputs, steps: [] }) as unknown as NodeRun;
  const foot = (nr: NodeRun, code: 'en' | 'zh' = 'en') => {
    vi.stubGlobal('localStorage', { getItem: (key: string) => (key === 'partroute.lang' ? code : null), setItem: () => {}, removeItem: () => {} });
    return renderToStaticMarkup(h(I18nProvider, null, h(NodeFooter, { nr, nodeType: 'model_3d', usesAi: true })));
  };

  it('says another approved model produced the result, in English and Chinese, without naming it', () => {
    const nr = node({ ai_model: 'model-c', served_by_fallback: true });
    const en = foot(nr);
    expect(en).toContain('title="The usual AI model was unavailable, so another approved model produced this result."');
    expect(foot(nr, 'zh')).toContain('本结果由另一个已批准的模型生成');
    expect(en.match(/model-c/g)).toHaveLength(1);  // only today's actor line names the model that served
  });

  it('shows nothing without a takeover', () => {
    expect(foot(node({ ai_model: 'model-a' }))).not.toContain('approved model');
  });
});
