import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AiOperation } from '../../api/assistant';
import { I18nProvider } from '../../i18n/I18nProvider';
import { IntentCoverage, intentCoverage, type IntentCoverageRow } from './IntentCoverage';

const row = (patch: Partial<IntentCoverageRow>): IntentCoverageRow => ({
  kind: 'component', quote: '驾驶舱', to: '驾驶舱', status: 'satisfied', basis: 'check', reason: '',
  evidence: [{ check: 'component', status: 'passed', message: 'component 驾驶舱: 1 instance(s), 1 requested' }], ...patch,
});

afterEach(() => vi.unstubAllGlobals());

describe('intent coverage table', () => {
  it('lists every named item with where it went, its status and the evidence or reason', () => {
    const html = renderToStaticMarkup(h(I18nProvider, null, h(IntentCoverage, { rows: [
      row({}),
      row({ kind: 'constraint', quote: '长 200', to: 'scale', status: 'not_checked', basis: 'no_check', evidence: [] }),
      row({ kind: 'constraint', quote: '不要烟囱', to: 'omitted', status: 'waived', basis: 'omitted', reason: 'the person excluded it', evidence: [] }),
      row({ kind: 'constraint', quote: '出图', to: 'deliverables.drawings', status: 'not_satisfied',
        evidence: [{ check: 'deliverable', status: 'failed', message: 'drawings was requested but is missing' }] }),
    ] })));
    expect(html).toContain('data-coverage-status="satisfied"');
    expect(html).toContain('component 驾驶舱: 1 instance(s), 1 requested');
    expect(html).toContain('Overall size</td><td><span class="chip warn ">Not checked</span>');
    expect(html).toContain('No automatic check reads this');
    expect(html).toContain('Waived</span></td><td class="small">the person excluded it');
    expect(html).toContain('Drawings</td><td><span class="chip err ">Not satisfied');
  });

  it('words the evidence from its code + params in zh; a row stored before them keeps its words, labelled (RC08-A07)', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const html = renderToStaticMarkup(h(I18nProvider, null, h(IntentCoverage, { rows: [
      row({ evidence: [{ check: 'component', status: 'passed', message: 'component 驾驶舱: 1 instance(s), 1 requested',
        params: { code: 'component', name: '驾驶舱', count: 1, found: 1, result: null } }] }),
      row({ kind: 'product', quote: '法兰盘', to: 'structure', status: 'not_checked', basis: 'result', evidence: [{ check: 'result', status: 'checked',
        message: 'QA-1 R1: checked, check passed_limited', params: { code: 'result', subject: 'QA-1 R1', status: 'checked', result: 'passed_limited' } }] }),
      row({}),
      row({ kind: 'constraint', quote: '左翼', to: 'names', evidence: [1, null].map((actual) => ({ check: 'name', status: actual ? 'passed' : 'not_covered',
        message: "instance '左翼': …", params: { code: 'name', expected: '左翼', actual, subject: 'instance', result: null } })) }),
    ] })));
    expect(html).toContain('<td class="small">组件 驾驶舱：实际 1 个，要求 1 个</td>');
    expect(html).toContain('名称 左翼：已保存的组件中有 1 个用这个名字，要求恰好 1 个');
    expect(html).toContain('名称 左翼：没有已保存的结果可比较');
    expect(html).toContain('<td class="small">QA-1 R1：已保存并检查；检查通过（有限验证）</td>');
    expect(html).toContain('<td class="small">原始记录（由较早版本写入）：component 驾驶舱: 1 instance(s), 1 requested</td>');
  });

  it('AC07-P3 / C06-C07: shows each sub-condition of a compound requirement; a package\'s own pass is never a full verification', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const quote = '完成装配定位、检查、图纸及可下载的STEP和交付包';
    const cov = { code: 'placement', subject: 'A1', status: 'partial', target: 156, installed: 76, arranged_only: 73, without_geometry: 7 };
    const html = renderToStaticMarkup(h(I18nProvider, null, h(IntentCoverage, { rows: [
      row({ kind: 'constraint', quote, to: 'placement', status: 'not_satisfied', evidence: [], conditions: [
        { target: 'placement', status: 'not_satisfied', basis: 'check', evidence: [{ check: 'revision', status: 'placement', message: 'A1: …', params: cov }] },
        { target: 'deliverables.assembly_step', status: 'satisfied', basis: 'check',
          evidence: [{ check: 'revision', status: 'step', message: 'A1: STEP exported', params: { code: 'step', subject: 'A1', state: 'exported' } }] },
        { target: 'deliverables.delivery', status: 'not_satisfied', basis: 'check',
          evidence: [{ check: 'revision', status: 'delivery', message: 'A1: DL-7 partial', params: { code: 'delivery', subject: 'A1', state: 'partial', label: 'DL-7' } }] },
        { target: 'deliverables.drawings', status: 'not_checked', basis: 'check', evidence: [{ check: 'revision', status: 'drawings',
          message: 'A2: AD2v1 own check passed, upstream unverified, not verified, 10 warning(s)', params: { code: 'drawings', subject: 'A2', packages: [
            { label: 'AD2v1', completeness: 'complete', check_status: 'passed', unverified: true, upstream_unverified: true, warnings: 10 }] } }] },
      ] }),
      row({ kind: 'constraint', quote: '出图纸', to: 'deliverables.drawings', status: 'not_checked', evidence: [{ check: 'deliverable', status: 'passed',
        message: 'drawings delivered; check passed', params: { code: 'deliverable', item: 'drawings', requirement: 'included', delivered: true, result: 'passed' } }] }),
    ] })));
    expect(html).not.toContain('完整验证'); // AC07-P3
    expect(html).toContain('data-condition="placement" data-condition-status="not_satisfied"');
    expect(html).toContain('data-condition="deliverables.assembly_step" data-condition-status="satisfied"');
    expect(html).toContain('A1：已安装 76/156，仅示意 73，无几何 7');
    expect(html).toContain('A1：总装 STEP 已导出');
    expect(html).toContain('图包自身检查通过');
    // C08: each current package's layers in words, never the server's English message
    expect(html).toContain('A2：AD2v1 自身检查通过、上游装配未验证、未验证、10 条警告');
    expect(html).not.toContain('own check');
  });

  it('reads the rows of a request root only when it stored some', () => {
    const op = (result: unknown) => ({ result }) as unknown as AiOperation;
    expect(intentCoverage(op({ kind: 'orchestrator', intent_coverage: [row({})] }))).toHaveLength(1);
    expect(intentCoverage(op({ kind: 'orchestrator', intent_coverage: [] }))).toBeNull();
    expect(intentCoverage(op(null))).toBeNull();
  });
});
