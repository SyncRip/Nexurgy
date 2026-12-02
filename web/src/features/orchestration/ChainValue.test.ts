import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CheckRecord } from '../../api/assemblies';
import type { AssemblyValue, DeliveryLevels, DeliveryValue, DrawingPackageValue, LevelFile, SpecValue } from '../../api/orchestration';
import type { ResultState } from '../../api/types';
import { ToastProvider } from '../../components/ui/Toast';
import { I18nProvider } from '../../i18n/I18nProvider';
import { Findings } from '../assembly/ChecksTab';
import { ChainValueView } from './ChainValue';

afterEach(() => vi.unstubAllGlobals());

function specCard(derived: SpecValue['derived'], lang = 'en'): string {
  vi.stubGlobal('localStorage', { getItem: () => lang });
  const value: SpecValue = {
    type: 'engineering_spec', spec_id: 'spec', spec_version_id: 'version', code: 'SP-5', title: 'Lift platform',
    version_no: 2, status: 'ready', execution_policy: 'standard', simulated: false,
    counts: { definitions: 12, instances: 17, facts: 5 }, path: '/specs/spec?version=version',
    open_questions: [], assumptions: [], derived,
  };
  return renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ChainValueView, { value }))));
}

describe('derived engineering spec card', () => {
  it('describes authorized design as unconfirmed AI choices in English', () => {
    const html = specCard({ rule: 'authorized_engineering_design' });
    expect(html).toContain('Engineering design added under explicit human authorization');
    expect(html).toContain('AI choices are not yet confirmed by a person');
    expect(html).not.toContain('put under the root assembly');
  });

  it('words a spec error by its code in zh, the server text on hover (RC08-A07)', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const card = (error: SpecValue['error']) => renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ChainValueView, { value: {
      type: 'engineering_spec', spec_id: 'spec', spec_version_id: 'version', code: 'SP-5', title: 'Lift platform', version_no: 2,
      status: 'failed', execution_policy: 'standard', simulated: false, counts: {}, path: '/specs/spec', open_questions: [], assumptions: [], error,
    } as SpecValue }))));
    expect(card({ code: 'ai_unavailable', message: 'no AI model is usable' }))
      .toContain('<span class="small err-text" title="no AI model is usable">当前没有可用的 AI 模型。</span>');
    expect(card({ code: 'spec_invalid', message: 'the model reply did not pass the server checks' })).toContain('模型回复未通过服务器校验。');
  });

  it('describes authorized design accurately in Chinese', () => {
    const html = specCard({ rule: 'authorized_engineering_design' }, 'zh');
    expect(html).toContain('依据用户明确授权补充工程设计');
    expect(html).toContain('AI 选择尚未经人工确认');
    expect(html).not.toContain('挂到根装配下');
  });

  it('keeps root-placement and alias-resolution explanations for their own rules', () => {
    expect(specCard({ rule: 'hang_unplaced_under_root', definitions: ['D-04'] }))
      .toContain('definitions that sat nowhere (D-04) were put under the root assembly');
    const aliases = specCard({ rule: 'turbo_alias_resolution', merged: [{ alias: 'D-02', into: 'D-01' }], hung: [] });
    expect(aliases).toContain('Derived by the Turbo structure decision');
    expect(aliases).not.toContain('explicit human authorization');
  });
});

describe('assembly counts (CAP-08, A03-03 / A08-06)', () => {
  it('labels two exactly reused revisions in two instances as such — never as built, never as four parts', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const def = (key: string, rid: string) => ({
      key, name: key, kind: 'part', status: 'built', source: 'existing', part_id: `p${rid}`, part_number: `P${rid}`, revision_id: rid,
      rev_no: 1, reused: true, reused_from: { existing: { part_id: `p${rid}`, revision_id: rid } },
    });
    const value: AssemblyValue = {
      type: 'assembly', spec_version_id: 'v', execution_policy: 'standard', complete: true, simulated: false,
      definitions: [def('D-01', 'r1'), def('D-02', 'r2')], parts: [], unplaced_definitions: [],
      assembly_id: 'a', assembly_revision_id: 'ar', label: 'A1', number: 'ASM', name: 'ASM',
      stats: { part_definitions: 2, leaf_instances: 2, assembly_definitions: 1 }, progress: { built: 0, reused: 2, total: 2 },
    };
    const html = renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ChainValueView, { value }))));
    expect(html).toContain('2 个复用版本 · 本次新建 0 个零件 · 2 个实例 · 1 个装配定义');
    expect(html).not.toContain('已建');
    expect(html).not.toContain('沿用'); // "kept from an earlier attempt" is for a revision this step built, not an existing one
    expect(html.match(/复用版本/g)).toHaveLength(3); // the count line and one chip per definition
  });

  it('words an assembly failure by its node code in zh, the server text on hover (RC08-A07)', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const card = (failure: AssemblyValue['failure']) => renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ChainValueView, { value: {
      type: 'assembly', spec_version_id: 'v', execution_policy: 'standard', complete: false, simulated: false, definitions: [], parts: [],
      unplaced_definitions: [], failure } as AssemblyValue }))));
    expect(card({ code: 'definitions_failed', message: '2 definitions failed' }))
      .toContain('<span class="small err-text" title="2 definitions failed">部分零件定义没能建出，因此没有生成装配。</span>');
  });
});

describe('declared embedding on the delivery card (CAP-08, A08-09)', () => {
  it('says passed (limited) with measured ≤ limit in the checks page\'s own words', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const end = (n: string) => ({ path: [n], names: [n], part_key: n });
    const pair = { a: end('hull'), b: end('shaft'), volume_mm3: 147.4741 };
    const reason = { code: 'declared_overlap', detail: '', ...pair, max_volume_mm3: 200, key: 'O-1' };
    const rs: ResultState = {
      v: 1, subject: { type: 'assembly_revision', id: 'ar', label: 'A1' }, policy: 'standard', status: 'checked', skipped: [], failures: [],
      stages: [
        { stage: 'record_created', state: 'done' }, { stage: 'geometry_built', state: 'done' }, { stage: 'saved', state: 'done' },
        { stage: 'checked', state: 'done', result: 'passed_limited', scope: { scope: 'limited', reasons: [reason], mode: null } },
        { stage: 'verified', state: 'open', check_limited: true }, { stage: 'accepted', state: 'open', acceptance_status: 'not_requested' },
      ],
      summary: { lines: [], facts: null },
    };
    const value: DeliveryValue = {
      type: 'delivery', delivery_id: 'd', number: 'DL-1', completeness: 'complete', execution_policy: 'standard', check_status: 'passed',
      simulated: false, files: 3, missing: [], manifest_sha256: '', zip_sha256: '', verification: {}, assembly_revision_id: 'ar',
    };
    const card = renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ToastProvider, null, h(ChainValueView, { value, resultState: rs })))));
    const record = { status: 'passed', declared_count: 1, declared_overlaps: [{ ...pair, declared: { key: 'O-1', max_volume_mm3: 200 } }] } as unknown as CheckRecord;
    const checks = renderToStaticMarkup(h(I18nProvider, null, h(Findings, { name: 'assembly.interference', record })));
    const words = 'hull ↔ shaft：实测 147.474 mm³ ≤ 上限 200 mm³（声明 O-1）';
    expect(checks).toContain(words);
    expect(card).toContain('检查通过（有限验证）');
    expect(card).toContain(`<li>已声明的嵌入：${words}</li>`); // on the card itself, not only in the chip's hover
  });

  it('words each missing entry in zh with what it names, the server detail on hover and in the levels hover (RC08-A07)', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const ok = { status: 'generated' };
    const obj = (key: string, dwg: LevelFile) => ({ key, number: key, name: null, rev: 'R1', rev_no: 1, step: ok, dwg });
    const value: DeliveryValue = {
      type: 'delivery', delivery_id: 'd', number: 'DL-3', completeness: 'partial', execution_policy: 'standard', check_status: 'failed',
      simulated: false, files: 3, manifest_sha256: '', zip_sha256: '', verification: {}, assembly_revision_id: 'ar',
      missing: [{ item: 'drawings', code: 'drawing_page_incomplete', message: 'page GA is partial', page: 'GA', formats: ['dwg'] },
        { item: 'drawings', code: 'drawing_page_incomplete', message: 'page BOM is partial', page: 'BOM', formats: [] },
        { item: 'part_drawings', code: 'drawing_generation_failed', message: 'P-001 R2: boom', source: { part_id: 'p', part_number: 'P-001', rev_no: 2 } },
        { item: 'drawings', code: 'package_file_missing', message: 'GA.dwg is missing from storage' },
        { item: 'relation', code: 'relation_broken', message: 'coaxial broken: datum F-09 missing', kind: 'relation', key: 'M-01' }],
      levels: { assembly: [obj('ASM', { status: 'failed', code: 'dwg_timeout', message: 'DWG conversion timed out after 60 s' })], subassembly: [],
        part: [], counts: {} as DeliveryLevels['counts'] },
    };
    const card = renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ToastProvider, null, h(ChainValueView, { value })))));
    expect(card).toContain('<span class="strong">图纸 GA (dwg)</span>'); // the entry's own params name what is missing
    expect(card).toContain('<span class="strong">图纸 BOM</span>');
    expect(card).toContain('<span class="strong">零件图 P-001 R2</span>');
    expect(card).toContain('<span class="faint">有图纸页不完整</span>');
    expect(card).toContain('<span class="faint">图包中的文件在存储中缺失；图包未交付。</span>'); // an API error code: its words
    expect(card).toContain('配合关系 M-01'); // CAP-08 / A08-07: a failed relation, never a missing part
    expect(card).toContain('<span class="faint">断开</span>');
    expect(card).toContain('title="coaxial broken: datum F-09 missing"');
    expect(card).toContain('title="DWG 转换超时\nDWG conversion timed out after 60 s"'); // the detail stays reachable
  });

  it('words a drawing step\'s root and sub-assembly failures and a spec source\'s error in zh, never as a bare code (RC08-A07)', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    const render = (value: DrawingPackageValue | SpecValue) => renderToStaticMarkup(h(MemoryRouter, null, h(I18nProvider, null, h(ChainValueView, { value }))));
    const drawings = render({
      type: 'drawing_package', package_id: null, completeness: 'failed', manifest_sha256: null, pages: 0, files: 0,
      error: { code: 'drawing_generation_crashed', message: 'the drawing process ended without a result' },
      subassembly_packages: [{ assembly_id: 'a', assembly_revision_id: 'ar2', number: 'SA-1', name: null, rev_no: 1, depth: 1, instances: 1,
        package_id: null, completeness: 'failed', error: { code: 'bom_missing', message: 'the flattened BOM is empty' } }],
    });
    const spec = render({
      type: 'engineering_spec', spec_id: 'spec', spec_version_id: 'version', code: 'SP-5', title: 'Lift platform', version_no: 2,
      status: 'failed', execution_policy: 'standard', simulated: false, counts: {}, path: '/specs/spec', open_questions: [], assumptions: [],
      sources: [{ id: 's1', kind: 'file_version', file_version_id: 'f', name: 'a.txt', label: 'a.txt', version: 1, read_status: 'failed', ranges: [],
        error: { code: 'file_archived', message: 'the file is archived' } }],
    } as SpecValue);
    expect(drawings).toContain('总装图包没有生成 · <span class="small err-text" title="the drawing process ended without a result">出图进程结束时没有给出结果。</span>');
    expect(drawings).toContain('BOM 为空。');
    expect(spec).toContain('文件已归档。');
    for (const raw of ['>drawing_generation_crashed<', '>bom_missing<', '>file_archived<', '较早版本']) expect(drawings + spec).not.toContain(raw);
  });
});
