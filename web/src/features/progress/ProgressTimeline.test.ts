import { createElement, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ProgressCall } from '../../api/progress';
import type { AiCallRecord } from '../../api/types';
import { I18nProvider } from '../../i18n/I18nProvider';
import { CallGroups, groupCalls } from '../cad/AiCallLedger';
import { ProgressTimeline } from './ProgressTimeline';
import { calls, run, stage, unit } from './test-fixtures';

const html = (element: ReactElement, language = 'zh') => {
  vi.stubGlobal('localStorage', { getItem: () => language });
  return renderToStaticMarkup(createElement(I18nProvider, null, element));
};
const text = (markup: string) => markup.replace(/<[^>]+>/g, ' ');
afterEach(() => vi.unstubAllGlobals());

const call = (extra: Partial<ProgressCall> = {}): ProgressCall => ({
  id: 'call-1', purpose: 'modeling', attempt: 1, status: 'error', simulated: false,
  started_at: '2026-10-17T12:00:00Z', latency_ms: 1400, tokens_in: null, tokens_out: 44,
  request_id: 'provider-request-1', error: { code: 'bad_response', failure_class: 'unparsable', diagnostic_code: 'output_truncated' }, ...extra,
});

describe('rendered progress', () => {
  it("shows a part's own CAD time, the limit it hit and why the step stopped (K3 / K4 / K7)", () => {
    const timed = unit('definition:D-03', 'failed', {
      title: 'Housing', error: { code: 'unit_budget_exhausted', recovery: 'extend_budget', failure_class: 'budget',
        budget: { layer: 'unit', limit_s: 1200, used_s: 1150, remaining_s: 50 } },
      budget: { cap_s: 1200, extended_s: 600, used_s: 1150, remaining_s: 650, window_s: 650, bound: 'node',
        running_since: null, extensions: [{ seq: 1, seconds: 600, source: 'approval' }] },
    });
    const p = run('partial', [stage('assembly', 'failed', [timed], { node_type: 'assembly_from_spec',
      stop: { stopped_by: 'runtime_budget', not_started: 22, started: 3 } })]);
    const en = text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' }), 'en'));
    expect(en).toContain('Own CAD time: 19 min 10 s of 30 min 0 s used, 10 min 50 s left');
    expect(en).toContain('last window 10 min 50 s, bounded by the step deadline');
    expect(en).toContain('extension 1: +10 min 0 s (approved by a person)');
    expect(en).toMatch(/Limit reached — this part\S+ own CAD time: 19 min 10 s of 20 min 0 s used/);
    expect(en).toContain('Stopped (stopped: the run time was used up): 22 not started · 3 started');
    const zh = text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' }), 'zh'));
    expect(zh).toContain('自身 CAD 时间：已用 19 min 10 s / 30 min 0 s，剩余 10 min 50 s');
    expect(zh).toContain('这个零件自己的 CAD 时间');
  });

  it('AC40: a running definition shows settled time, the server\'s live estimate and what is left, labelled as an estimate', () => {
    const budget = { cap_s: 1200, extended_s: 0, used_s: 0, remaining_s: 1200, window_s: 1200, bound: 'unit',
      running_since: '2026-11-12T07:29:19Z', extensions: [] };
    const render = (b: object, language = 'zh') => text(html(createElement(ProgressTimeline, { variant: 'full', progress:
      run('running', [stage('assembly', 'running', [unit('definition:D-03', 'pending', { title: 'D-03', budget: b as never })],
        { node_type: 'assembly_from_spec' })]) }), language));
    const live = { ...budget, elapsed_open_s: 644.4, remaining_live_s: 555.6, server_now: '2026-11-12T07:40:03Z' };
    const zh = render(live);
    expect(zh, 'AC40-P1: settled · running about · remaining about, marked as an estimate')
      .toContain('自身 CAD 时间（估算）：已结算 0 ms · 运行中约 10 min 44 s · 剩余约 9 min 16 s，共 20 min 0 s');
    expect(zh).not.toContain('已用 0 ms / 20 min 0 s，剩余 20 min 0 s');
    expect(render(live, 'en')).toContain('Own CAD time (estimate): 0 ms settled · running about 10 min 44 s · about 9 min 16 s left of 20 min 0 s');
    expect(render({ ...live, elapsed_open_s: 1500, remaining_live_s: 0 }), 'AC40: the deadline, never a negative remainder')
      .toContain('运行中约 25 min 0 s · 已到截止');
    expect(render(budget), 'AC40-P4: an older server without the estimate: the settled figure, said to be settled')
      .toContain('自身 CAD 时间：已结算 0 ms / 20 min 0 s，剩余 20 min 0 s（不含运行中的时间）');
  });

  it('keeps the real specialist stages within a manager-coordinated assembly workflow', () => {
    const p = run('running', [
      stage('spec', 'succeeded', [], { node_type: 'engineering_spec' }),
      stage('assembly', 'running', [], { node_type: 'assembly_from_spec' }),
      stage('drawing', 'pending', [], { node_type: 'assembly_drawing', started_at: null, finished_at: null }),
      stage('delivery', 'pending', [], { node_type: 'delivery_package', started_at: null, finished_at: null }),
    ]);
    const markup = html(createElement(ProgressTimeline, { progress: p, variant: 'full' }), 'en');
    const rows = markup.match(/<li class="prog-stage[^>]*>[\s\S]*?<\/li>/g) ?? [];
    expect(rows).toHaveLength(4);
    for (const [index, role, status] of [[0, 'design', 'Succeeded'], [1, 'assembly', 'Running'],
      [2, 'drawing', 'Pending'], [3, 'manager', 'Pending']] as const) {
      expect(rows[index]).toContain(`data-engineering-role="${role}"`);
      expect(rows[index]).toContain(status);
    }
  });

  it('shows each actual stage role beside its real state, leaving human and custom stages alone', () => {
    const p = run('partial', [
      stage('process', 'failed', [], { node_type: 'assembly_process_plan', error: { code: 'missing_geometry' } }),
      stage('quote', 'pending', [], { node_type: 'assembly_quote', started_at: null, finished_at: null }),
      stage('drawing', 'skipped', [], { node_type: 'assembly_drawing', started_at: null, finished_at: null }),
      stage('review', 'waiting_human', [], { node_type: 'human_review' }),
      stage('custom', 'pending', [], { node_type: 'business_task', label: 'Custom model engineer', started_at: null, finished_at: null }),
    ]);
    const markup = html(createElement(ProgressTimeline, { progress: p, variant: 'full' }), 'en');
    const rows = markup.match(/<li class="prog-stage[^>]*>[\s\S]*?<\/li>/g) ?? [];
    expect(rows).toHaveLength(5);
    expect(rows[0]).toContain('data-engineering-role="process"');
    expect(rows[0]).toContain('Failed');
    expect(rows[0]).toContain('class="prog-err"');
    expect(rows[1]).toContain('data-engineering-role="quote"');
    expect(rows[1]).toContain('Pending');
    expect(rows[2]).toContain('data-engineering-role="drawing"');
    expect(rows[2]).toContain('Skipped');
    expect(rows[3]).toContain('Waiting for a person');
    expect(rows[4]).toContain('Custom model engineer');
    for (const row of rows.slice(3)) expect(row).not.toContain('data-engineering-role');
    for (const row of rows) expect(row).not.toContain('Succeeded');
    const chinese = html(createElement(ProgressTimeline, { progress: p, variant: 'full' }));
    expect(chinese).toContain('工艺拆解工程师');
    expect(chinese).toContain('报价工程师');
    expect(chinese).not.toContain('team.role.');
  });

  it('renders legacy modeling text in a standard run without inventing a Turbo decision or missing-field problems', () => {
    const p = run('failed', [stage('assembly', 'failed', [unit('definition:D-03', 'built', {
      decisions: [{ kind: 'assumption', text: '车轴轴线沿 Z 轴，底面置于 Z=0，中心位于原点', subject: null, field: null,
        adopted: null, author: null, state: null, confirmation: null, problems: null, owner: { type: 'model_revision', id: 'revision-1', rev_no: 1 } }],
    })])], { assumptions: 1 });
    p.policy = 'standard';
    const markup = html(createElement(ProgressTimeline, { progress: p, variant: 'full' }));
    const content = text(markup);
    expect(content).toContain('建模说明');
    expect(content).toContain('车轴轴线沿 Z 轴，底面置于 Z=0，中心位于原点');
    for (const invented of ['Turbo', 'AI 判断', '没有写明判断对象', '未给出采用值']) expect(content).not.toContain(invented);
    expect(markup).not.toContain('data-problems');
    expect(content).not.toContain('1 条假设');
    expect(text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' }), 'en'))).toContain('Modeling notes');
  });

  it('keeps explicit correction and problem records in the shared decision view even if their old fields are incomplete', () => {
    const p = run('failed', [stage('model_3d', 'failed', [unit('model', 'failed', {
      decisions: [{ kind: 'assumption', text: 'Original modeling note', confirmation: { decision: 'corrected' }, problems: ['no_subject'] }],
    })])]);
    const markup = html(createElement(ProgressTimeline, { progress: p }));
    expect(markup).toContain('data-state="corrected"');
    expect(markup).toContain('data-problems="1"');
    expect(text(markup)).toContain('已由人更正');
  });

  it('shows individual failed/repair calls, the safe truncation explanation and unknown provider usage', () => {
    const history = calls(2, { failed: 1, repairs: 1, tokens_in: null, tokens_out: 88, usage: { known_in: 0, known_out: 88, unknown_calls: 2, estimated_calls: 0 }, details: [call(), call({ id: 'call-2', purpose: 'modeling_repair', attempt: 2, status: 'ok', error: null })] });
    const p = run('succeeded', [stage('model_3d', 'succeeded', [unit('model', 'built', { calls: history })])], { calls: 2, tokens_in: null, tokens_out: 88, usage: { known_in: 0, known_out: 88, unknown_calls: 2, estimated_calls: 0 } });
    const zh = text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' })));
    expect(zh).toContain('输入 未知 · 输出 88 token');  // the unknown input is never 0, the reported output stays shown
    expect(zh).toContain('未知 / 44');
    expect(zh).toContain('模型回复被截断');
    expect(zh).toContain('建模修复');
    expect(zh).toContain('第 2 次尝试');
    expect(zh).toContain('provider-request-1');
    expect(zh).toContain('1 次调用失败后已恢复');
    const en = text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' }), 'en'));
    expect(en).toContain('unknown in · 88 out tokens');
    expect(en).toContain('The model’s reply was cut off');
    expect(en).toContain('Modeling repair');
  });

  it('shows reported tokens with unknown and estimated calls apart, and the whole request beside the run (RC11-A05)', () => {
    const usage = { known_in: 1000, known_out: 200, unknown_calls: 1, estimated_calls: 1 };
    const p = run('succeeded', [stage('model_3d', 'succeeded', [], { calls: calls(3, { tokens_in: null, tokens_out: null, usage }) })],
      { calls: 3, tokens_in: null, tokens_out: null, usage });
    p.request_usage = { operations: 2, runs: 1, calls: 5, known_in: 3000, known_out: 400, unknown_calls: 1, estimated_calls: 1 };
    const zh = text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' })));
    expect(zh).toContain('输入 1k · 输出 200 token (未知: 1 次调用, 估算: 1 次调用)');
    expect(zh).toContain('整个请求: 5 次模型调用, 输入 3k · 输出 400 token (未知: 1 次调用, 估算: 1 次调用)');
    expect(zh).not.toContain('Token 用量未知');
  });

  it('uses the shared assumption view with correction, trigger, unit, impact and recorded problems intact', () => {
    const p = run('failed', [stage('model_3d', 'failed', [unit('model', 'failed', {
      decisions: [{ kind: 'assumption', subject: 'shaft', field: 'length', adopted: 30, unit: 'mm',
        text: 'Fits the available envelope', trigger: 'conflict', affected: ['wheel-clearance'],
        state: 'corrected', problems: ['no_basis'], confirmation: { decision: 'corrected' },
        owner: { type: 'model_revision', id: 'revision-1', rev_no: 1 } }],
    })])]);
    const markup = html(createElement(ProgressTimeline, { progress: p }));
    expect(markup).toContain('data-state="corrected"');
    expect(markup).toContain('data-problems="1"');
    const content = text(markup);
    for (const expected of ['30 mm', 'Fits the available envelope', 'wheel-clearance', '已由人更正', '冲突', '没有给出理由', 'length']) expect(content).toContain(expected);
  });

  it('shows saved modeling operations and keeps simulated calls out of token usage', () => {
    const p = run('succeeded', [stage('model_3d', 'succeeded', [unit('model', 'built', {
      revision: { id: 'revision-1', part_id: 'part-1', label: 'R1', status: 'draft', size: [40, 20, 10], operations: [{ op: 'box', count: 1 }, { op: 'hole', count: 4 }] },
      calls: calls(1, { details: [call({ simulated: true, tokens_in: 998877, tokens_out: 665544 })] }),
    })])]);
    const content = text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' })));
    expect(content).toContain('建模操作：长方体 ×1 · 孔 ×4');
    expect(content).toContain('不计入用量（模拟）');
    expect(content).not.toContain('998877');
    expect(content).not.toContain('665544');
  });

  it('names the layers Turbo skipped, never a bare "checks skipped" (RC08-A03)', () => {
    const p = run('succeeded', [stage('model_3d', 'succeeded', [], { decisions: [{ kind: 'check_skipped', checks: ['model.grounding', 'review.human'] }] })]);
    const markup = html(createElement(ProgressTimeline, { progress: p, variant: 'full' }));
    expect(text(markup)).toContain('Turbo 已跳过：来源核对、人工审批');
    expect(text(markup)).toContain('已跳过：来源核对、人工审批');
    expect(markup).toContain('自动几何/装配检查照常运行'); // the chip's note: geometry and assembly checks still ran
  });

  it('lists each attempt of a retried stage apart (RC10-A04)', () => {
    const retried = stage('model', 'succeeded', [], {
      node_type: 'model_3d', attempt: 3,
      attempts: [
        { attempt: 1, started_at: '2026-10-17T13:01:00Z', finished_at: '2026-10-17T13:01:12Z', status: 'failed', code: 'model_timeout' },
        { attempt: 2, started_at: '2026-10-17T13:01:20Z', finished_at: '2026-10-17T13:01:50Z', status: 'failed', code: 'model_timeout' },
        { attempt: 3, started_at: '2026-10-17T13:02:00Z', finished_at: '2026-10-17T13:02:30Z', status: 'succeeded', code: null },
      ],
    });
    const shown = text(html(createElement(ProgressTimeline, { progress: run('succeeded', [retried]), variant: 'full' })));
    expect(shown).toContain('第 1 次尝试 · 失败 · 12 s');
    expect(shown).toContain('第 2 次尝试 · 失败 · 30 s');
    expect(shown).toContain('第 3 次尝试 · 已完成 · 30 s');
  });

  it('reveals a late failed unit in a compact card and labels generic done as completed calls', () => {
    const units = Array.from({ length: 14 }, (_, i) => unit(`definition:D-${i}`, i === 13 ? 'failed' : 'built', { title: `part-${i}` }));
    units.push(unit('spec_chunk:1', 'done', { calls: calls(1) }));
    const p = run('partial', [stage('assembly', 'failed', units, { error: { code: 'bad_response', diagnostic_code: 'output_truncated' } })]);
    const compact = html(createElement(ProgressTimeline, { progress: p }));
    expect(compact).toContain('aria-expanded="true"');
    expect(text(compact)).toContain('part-13');
    const full = text(html(createElement(ProgressTimeline, { progress: p, variant: 'full' })));
    expect(full).toContain('调用完成');
    expect(full).toContain('模型回复被截断');
  });
});

const ledgerCall = (id: string, unitKey: string, node = 'assembly'): AiCallRecord => ({
  id, unit: unitKey, node_id: node, node_run_id: `${node}-run`, agent_execution_id: null, purpose: 'modeling', provider: 'gemini', model_id: 'model',
  status: 'ok', error_code: null, attempt: 1, failure_class: null, latency_ms: 2000, tokens_in: null, tokens_out: 10,
  provider_request_id: `request-${id}`, simulated: false, created_at: '2026-10-17T12:00:00Z',
});

describe('model call ledger groups', () => {
  it('collects interleaved attempts under their visible node and unit without merging different stages', () => {
    const records = [ledgerCall('a', 'definition:D-01'), ledgerCall('b', 'definition:D-02'), ledgerCall('c', 'definition:D-01'), ledgerCall('d', 'definition:D-01', 'other-stage')];
    records[2].attempt = 2;
    expect(groupCalls(records).map((g) => g.calls.map((c) => c.id))).toEqual([['a', 'c'], ['b'], ['d']]);
    const markup = html(createElement(CallGroups, { calls: records }));
    expect(markup.match(/scope="rowgroup"/g)).toHaveLength(3);
    const content = text(markup);
    expect(content).toContain('definition:D-01');
    expect(content).toContain('definition:D-02');
    expect(content).toContain('other-stage');
    expect(content).toContain('第 2 次尝试');
    expect(content).toContain('未知 / 10');
  });
});
