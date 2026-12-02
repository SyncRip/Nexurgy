// BHD1 AC28: a definition the checker could not evaluate (D-36 G1, replayed as the progress view serves it) reads
// "the checker could not evaluate" with what it could not do, and counts logical repairs apart from call retries.
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ProgressTimeline } from './ProgressTimeline';
import { calls, run, stage, unit } from './test-fixtures';

const render = (language: string, stageName: string) => {
  vi.stubGlobal('localStorage', { getItem: () => language });
  const d36 = unit('definition:D-36', 'failed', {
    title: '压盘（Ø60）', quantity: 2, calls: calls(4, { failed: 1, repairs: 2 }),
    decisions: [{ kind: 'repair', count: 2, retries: 1 }],
    error: { code: 'requirements_not_evaluated', stage: 'modeling', recovery: 'recheck_after_checker_fix',
      failure_class: 'checker_error', checker_stage: stageName },
  });
  const p = run('partial', [stage('assembly', 'failed', [d36], { node_type: 'assembly_from_spec' })]);
  return renderToStaticMarkup(createElement(I18nProvider, null, createElement(ProgressTimeline, { progress: p, variant: 'full' })))
    .replace(/<[^>]+>/g, ' ');
};
afterEach(() => vi.unstubAllGlobals());

describe('checker error of a definition (BHD1 AC28)', () => {
  it('counts logical repairs apart from call retries (AC28-P1)', () => {
    const zh = render('zh', 'selection');
    expect(zh, 'AC28-P1').toContain('逻辑修复 2 次（另有 1 次调用重试）');
    expect(zh).not.toContain('修复 3 次');
  });

  it('says the checker could not evaluate and what it could not do, never that requirements failed (AC28-P2)', () => {
    expect(render('zh', 'selection'), 'AC28-P2').toContain('检查器无法评估：参照边歧义');
    const zh = render('zh', 'reference');
    expect(zh, 'AC28-P2').toContain('检查器无法评估：参照体构造失败');
    expect(zh).not.toContain('要求不合格');
    expect(render('en', 'reference')).toContain('the checker could not evaluate: its reference solid could not be built');
  });
});
