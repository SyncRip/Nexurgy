// The server sources are read from disk, not imported (see drafting/recognition.test.ts); @types/node is absent.
// @ts-expect-error no @types/node in this browser-only project
import { readFileSync } from 'node:fs';
// @ts-expect-error no @types/node in this browser-only project
import { fileURLToPath } from 'node:url';
import { createElement as h, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { ResultStageEntry, ResultState } from '../../api/types';
import { hasKey } from '../../i18n/core';
import type { TFunction } from '../../i18n/I18nProvider';
import { I18nProvider } from '../../i18n/I18nProvider';
import { itemLabels } from '../assistant/ResultCard';
import { codeText, evidenceText, ResultCheckChip, ResultStateTrail, resultFailed, resultUnverified, resultVerified } from './ResultState';
import { GeomCheckChip } from './Verdicts';

const render = (el: ReactElement) => renderToStaticMarkup(h(I18nProvider, null, el));
const server = (path: string): string => readFileSync(fileURLToPath(new URL(`../../../../server/app/${path}`, import.meta.url)), 'utf8');
const found = (text: string, re: RegExp) => [...text.matchAll(re)].flatMap((m) => m.slice(1).filter(Boolean));

function state(status: ResultState['status'], checked: Partial<ResultStageEntry>, extra: Partial<ResultState> = {}): ResultState {
  return {
    v: 1, subject: { type: 'assembly_revision', id: 'a', label: 'A1' }, policy: 'turbo', status, skipped: [], failures: [],
    stages: [
      { stage: 'record_created', state: 'done' }, { stage: 'geometry_built', state: 'done' }, { stage: 'saved', state: 'done' },
      { stage: 'checked', state: 'done', result: 'passed', scope: { scope: 'full', reasons: [], mode: null }, ...checked },
      { stage: 'verified', state: 'open', pending_checks: [], unconfirmed: 2, corrected: 0, upstream_unverified: false },
      { stage: 'accepted', state: 'open', acceptance_status: 'not_requested' },
    ],
    summary: { lines: [], facts: null }, ...extra,
  };
}

describe('one ordered result state (RD-S09)', () => {
  it('shows the stages in order, the failure first and the summary from the records', () => {
    const html = render(h(ResultStateTrail, { state: state('generated_with_failures', { state: 'failed', result: 'failed', scope: null }, {
      failures: [{ code: 'check_failed', message: 'A1 assembly.interference failed: hull ↔ propeller 477.522 mm³' }],
      skipped: ['model.gate'],
      summary: { lines: [], facts: { parts: 3, built: 2, reused: 1, with_record: 2, without_record: 1, stages: { modeling: ['ocp'], repair: ['ocp'] },
        candidates: 5, tool_jobs: 9, repairs_tried: 2, repairs_accepted: 1, routine_heals: 1, edits: 2 } },
    }) }));
    const order = ['Generated with failures', '477.522 mm³', 'Record created', 'Geometry built', 'Saved', 'Check failed', 'Not verified', 'Not accepted'];
    const at = order.map((s) => html.indexOf(s));
    expect(at.every((i) => i >= 0)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
    expect(html).toContain('2 AI decision(s) not confirmed');
    // RC08-A03: the skipped layer by name, with the note that the automatic checks still ran; H1 / H3 apart from repairs
    expect(html).toContain('Skipped by Turbo, still open: missing-fact gate Automatic geometry and assembly checks still run.');
    expect(html).toContain('Tools used: modeling ocp; repair ocp');
    expect(html).toContain('Candidates 5 · tool jobs 9 · repairs accepted 1 of 2 · routine heals 1 · edits 2');
    expect(html).toContain('3 part revision(s) · 2 built in this run, 1 reused · 1 without a modeling record');
  });

  it('never says "check passed" without its scope', () => {
    const full = render(h(ResultCheckChip, { state: state('checked', {}) }));
    expect(full).toContain('Check passed (full)');
    // A08-09: the declared embedding in the checks page's words (one formatter), measured ≤ limit
    const embedding = { code: 'declared_overlap', detail: 'hull ↔ propeller: measured 477.5 mm³ ≤ limit 600.0 mm³ (declared O-1)',
      a: { names: ['hull'] }, b: { names: ['propeller'] }, volume_mm3: 477.5, max_volume_mm3: 600, key: 'O-1' };
    const limitedState = state('checked', { result: 'passed_limited', scope: { scope: 'limited', mode: null, reasons: [embedding] } });
    const limited = render(h(ResultStateTrail, { state: limitedState }));
    expect(limited).toContain('Check passed (limited)');
    expect(limited).toContain('Declared embedding: hull ↔ propeller: measured 477.5 mm³ ≤ limit 600 mm³ (declared O-1)');
    // the compact chip (assembly header, history, list, delivery card) opens onto the same reasons and why not verified
    const chip = render(h(ResultCheckChip, { state: limitedState }));
    expect(chip).toContain('Check passed (limited)');
    expect(chip).toMatch(/title="[^"]*Declared embedding: hull ↔ propeller: measured 477.5 mm³ ≤ limit 600 mm³ \(declared O-1\)[^"]*2 AI decision/);
    // a state stored before the reason named its ends keeps its own detail
    expect(render(h(ResultStateTrail, { state: state('checked', { result: 'passed_limited', scope: { scope: 'limited', mode: null,
      reasons: [{ code: 'declared_overlap', detail: 'hull ↔ propeller 477.5 mm³ ≤ 600 mm³ declared' }] } }) }))).toContain(
      'Declared embedding: hull ↔ propeller 477.5 mm³ ≤ 600 mm³ declared');
    const unknown = render(h(ResultCheckChip, { state: state('checked', { result: 'passed_limited', scope: { scope: 'unknown', reasons: [], mode: null } }) }));
    expect(unknown).toContain('Check passed (scope unknown)');
    expect(render(h(ResultCheckChip, { state: state('generated_with_failures', { state: 'failed', result: 'failed' }) }))).toContain('Generated with failures');
    // the chip the other pages use says its scope too
    expect(render(h(GeomCheckChip, { status: 'passed', short: true, scope: { scope: 'full', scope_reasons: [] } }))).toContain('Check passed (full)');
    for (const html of [full, limited, unknown]) expect(html).not.toMatch(/Check passed</);
  });

  it('reads six kinds of result one way: never "verified" beside "not verified" (CAP-08)', () => {
    const verified = (st: ResultStageEntry['state'], extra: Partial<ResultStageEntry> = {}) =>
      ({ stage: 'verified', state: st, pending_checks: [], unconfirmed: 0, corrected: 0, upstream_unverified: false, ...extra }) as ResultStageEntry;
    const of = (status: ResultState['status'], checked: Partial<ResultStageEntry>, v: ResultStageEntry, failures: ResultState['failures'] = []) => {
      const s = state(status, checked, { failures });
      s.stages[4] = v;
      return s;
    };
    const kinds: [string, ResultState, string, 'verified' | 'unverified' | 'failed'][] = [
      ['full pass', of('verified', {}, verified('done')), 'Check passed (full)', 'verified'],
      ['limited pass', of('checked', { result: 'passed_limited', scope: { scope: 'limited', reasons: [], mode: null } }, verified('open', { check_limited: true })),
        'Check passed (limited)', 'unverified'],
      ['partial failure', of('generated_with_failures', {}, verified('open'), [{ code: 'check_failed', message: 'A1 assembly.mate_residual failed: mate M-01 broken' }]),
        'Generated with failures', 'failed'],
      ['needs review', of('saved', { state: 'open', result: 'needs_review', scope: null }, verified('open')), 'Check needs review', 'unverified'],
      ['excluded deliverable', of('verified', {}, verified('done')), 'Check passed (full)', 'verified'],
      ['not run', of('saved', { state: 'skipped', result: 'not_evaluated', scope: null }, verified('open')), 'Nothing geometric to check', 'unverified'],
    ];
    for (const [kind, s, chip, reading] of kinds) {
      expect(render(h(ResultCheckChip, { state: s })), kind).toContain(chip);
      expect([resultVerified(s), resultUnverified(s), resultFailed(s)], kind).toEqual([reading === 'verified', reading === 'unverified', reading === 'failed']);
      const trail = render(h(ResultStateTrail, { state: s }));
      expect(trail.includes('>Verified<') && trail.includes('Not verified'), kind).toBe(false);
      // the stored "unverified" label follows the state: shown only while the verified stage is open
      expect(itemLabels(['unverified', 'simulated'], s), kind).toEqual(reading === 'unverified' ? ['simulated', 'unverified'] : ['simulated']);
    }
    expect(render(h(ResultStateTrail, { state: kinds[1][1] }))).toContain('the check pass is limited (only a full pass verifies)');
    expect(itemLabels(['unverified'], null)).toEqual(['unverified']); // no state: the stored label
  });

  it('words failures and reasons from code + params in zh; an earlier record keeps its words, labelled (RC08-A07)', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'zh' });
    try {
      const failures: ResultState['failures'] = [
        { code: 'check_failed', check: 'assembly.interference', message: 'A1 assembly.interference failed: hull ↔ prop 12.5 mm³',
          params: { subject: 'A1', check: 'assembly.interference', findings: [{ code: 'overlap', a: 'hull', b: 'prop', volume_mm3: 12.5, declared: null }] } },
        { code: 'relation_failed', message: 'relation M-01 failed: coaxial broken: datum F-09 missing', params: { key: 'M-01', reason: 'relation_broken' } },
        { code: 'scope_check_failed', message: "result differs from the request scope: instance '左翼': 2 saved component(s) named so, 1 requested",
          params: { items: [{ code: 'name', expected: '左翼', actual: 2, subject: 'instance' }, { code: 'name', expected: 'QA-A01', actual: null }] } },
      ];
      const reasons = [{ code: 'input_not_covered', detail: 'SH-01 R2 check limited pass', params: { subject: 'SH-01 R2', result: 'passed_limited' } }];
      const s = state('generated_with_failures', { result: 'passed_limited', scope: { scope: 'limited', mode: null, reasons } },
        { failures, skipped: ['model.grounding', 'review.human'] });
      const text = render(h(ResultStateTrail, { state: s })).replace(/<[^>]+>/g, '\n');
      expect(text).toContain('A1 干涉检查未通过：hull ↔ prop 重叠 12.5 mm³');
      expect(text).toContain('配合关系 M-01 未满足（断开）');
      expect(text).toContain('结果与请求范围不一致：名称 左翼：已保存的组件中有 2 个用这个名字，要求恰好 1 个');
      expect(text).toContain('名称 QA-A01：结果为 —'); // an assembly name (no instance subject) saved without an assembly
      expect(text).toContain('组成件未覆盖：SH-01 R2 检查通过（有限验证）');
      expect(text).toContain('Turbo 跳过、仍待完成：来源核对、人工审批 自动几何/装配检查照常运行。');
      expect(text).not.toMatch(/[A-Za-z]+ [A-Za-z]+ [A-Za-z]+/); // no English sentence in the zh trail
      // a failure stored before failures carried params keeps its own words, labelled as an earlier version's
      const legacy = state('generated_with_failures', {}, { failures: [{ code: 'relation_failed', message: 'relation M-01 failed: coaxial broken' }] });
      expect(render(h(ResultStateTrail, { state: legacy }))).toContain('原始记录（由较早版本写入）：relation M-01 failed: coaxial broken');
      // a code this page has no words for is shown as recorded, without claiming it is older
      const unknown = state('generated_with_failures', {}, { failures: [{ code: 'not_a_known_code', message: 'raw text', params: {} }] });
      expect(render(h(ResultStateTrail, { state: unknown }))).toContain('原始信息：raw text');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('names who accepted and when; a verified result still reads not accepted (RC08-A04)', () => {
    const s = state('accepted', {});
    s.stages[5] = { stage: 'accepted', state: 'done', acceptance_status: 'accepted', by: { id: 'u', name: 'Dana Designer' }, at: '2026-11-07T08:30:00Z' };
    expect(render(h(ResultStateTrail, { state: s }))).toMatch(/Accepted by Dana Designer · 2026-11-0\d \d\d:\d\d/);
    expect(render(h(ResultStateTrail, { state: state('verified', {}) }))).toContain('Not accepted');
  });

  it('reads a formal result with a failed request scope as not complete, by dimension (K16, AC-22)', () => {
    // X15 R03: a ready revision with a geometry pass and a failed scope check read as one headline; now each dimension
    // says its own state, the UI stays unknown on the server and "complete" names what blocks it
    const dims: NonNullable<ResultState['dimensions']> = {
      execution: { state: 'pass', required: true }, formal_artifact: { state: 'pass', required: true },
      coverage: { state: 'not_applicable', reason: 'single_part', required: true }, geometry: { state: 'pass', required: true },
      process: { state: 'not_applicable', reason: 'no_process_contract', required: true },
      scope: { state: 'fail', reason: 'scope_check_failed', items: ['drawings', 'name'], required: true },
      physical_assembly: { state: 'not_applicable', reason: 'single_part', required: true },
      assets: { state: 'fail', reason: 'missing', items: ['drawings'], required: true }, ui: { state: 'unknown', reason: 'not_observed' },
      human_acceptance: { state: 'not_assessed', reason: 'not_requested' }, publication: { state: 'pending', reason: 'draft' },
    };
    const x15 = state('generated_with_failures', {}, { dimensions: dims, complete: false, blocking: ['scope', 'assets'] });
    const html = render(h(ResultStateTrail, { state: x15 }));
    expect(html).toContain('data-complete="false"');
    expect(html).toMatch(/Not complete: Request scope.{1,3}Files/);
    expect(html).toContain('Files: failed (missing: Drawings)');
    expect(html).toContain('Request scope: failed (differs from the request: Drawings, Name)');
    expect(html).toContain('Formal artifact: passed');
    expect(html).toContain('Page display: unknown (checked in the browser only)');
    expect(html).toContain('Human acceptance: not assessed (not requested)');
    expect(html).not.toContain('data-dim="coverage"'); // a dimension that does not apply is not listed
    const done = render(h(ResultStateTrail, { state: state('verified', {}, { dimensions: { ...dims, scope: { state: 'pass', required: true },
      assets: { state: 'pass', required: true } }, complete: true, blocking: [] }) }));
    expect(done).toContain('Complete (every required dimension passed)');
    expect(render(h(ResultStateTrail, { state: state('verified', {}) }))).not.toContain('rs-dims'); // an older state has none
    // an assembly's physics as L4 states it, in words (never the raw code)
    const unbound = render(h(ResultStateTrail, { state: state('verified', {}, { dimensions: { ...dims,
      physical_assembly: { state: 'unknown', reason: 'check_not_bound', required: true },
      assets: { state: 'not_assessed', reason: 'no_delivery_for_revision', required: true } }, complete: false, blocking: ['physical_assembly'] }) }));
    expect(unbound).toContain('Assembly physics: unknown (the measurement is not of this revision)');
    expect(unbound).toContain('Files: not assessed (no delivery of this revision)'); // BHD1 WP01 C03, never the raw code
    const counted = render(h(ResultStateTrail, { state: state('verified', {}, { dimensions: { ...dims, coverage: { state: 'fail',
      reason: 'mismatch', required: true }, geometry: { state: 'unknown', reason: 'unknown', required: true } }, complete: false }) }));
    expect(counted).toContain('Coverage: failed (the built counts differ from the target)');
    expect(counted).toContain('Geometry: unknown (no verdict recorded)'); // a dimension's own word, never a model-call diagnostic
  });

  it('AC01: names kept candidates apart from formal revisions on the card and in the coverage evidence', () => {
    const item = (g: string, available: 'available' | 'gone') => ({ g, step_sha256: `${g}sha0123456789`, blob_sha256: 'b', size: 1, available,
      tool: 'ocp', executor: 'worker', attempt: { root: 'r', n: 1 }, check: null });
    const failed = state('failed', { state: 'not_reached', result: 'none', scope: null }, {
      candidates: { v: 1, items: [item('G1', 'available'), item('G2', 'gone')], formal_revisions: 0, downloadable: 1, formal_checks: {} } });
    expect(render(h(ResultStateTrail, { state: failed }))).toContain(
      'Kept candidates (not formal revisions): G1 · downloadable, G2 · no longer stored; formal revisions: 0');
    const t = ((key: string, v?: Record<string, unknown>) => `${key}${v ? JSON.stringify(v) : ''}`) as TFunction;
    // by identity only: a table row stored with an availability (an earlier one) never shows that frozen state
    expect(evidenceText(t, { params: { code: 'candidate', g: 'G1', step_sha256: 'abcdef0123456789', available: 'available' } }))
      .toBe('resultState.ev.candidate{"g":"G1","sha":"abcdef012345"}');
  });

  it('has words for every failure code the server stores on the spec, source, drawing, assembly and delivery surfaces (RC08-A07)', () => {
    // a live failure without words would read only "as recorded"
    const spec = server('services/engineering_spec.py');
    const orch = server('services/orchestration.py');
    const codes = new Set([
      ...found(spec, /_Failed\(\s*[^,]+,\s*"([a-z0-9_]+)"/g), // (stage, code, …)
      ...found(spec, /_fail\(run, [^,]+, "([a-z0-9_]+)"/g),
      ...found(spec, /"stage": "[a-z_]+", "code": "([a-z0-9_]+)"/g), // extraction_interrupted
      ...found(server('ai/providers/base.py').split('ProviderErrorCode = Literal[')[1].split(']')[0], /"([a-z0-9_]+)"/g), // passed through
      ...found(spec + server('services/source_reader.py'), /error\s*=\s*\{"code":\s*"([a-z0-9_]+)"/g),
      ...found(server('cad/assembly_drawing.py') + server('cad/dwg.py') + server('cad/drawing_evidence.py'),
        /(?:AssemblyDrawingError|DwgError|DrawingEvidenceError)\(\s*"([a-z0-9_]+)"/g),
      ...found(server('cad/assembly_drawing.py'), /\{"code":\s*"([a-z0-9_]+)"/g), // a page's or document's error
      ...found(server('services/assembly_drawing_evidence.py'), /AppError\(\d+,\s*"([a-z0-9_]+)"/g), // a definition's drawing evidence
      ...found(orch, /\.lack\(\s*"[a-z_]+",\s*"([a-z0-9_]+)"/g),
    ]);
    // the assembly step's own failures (either branch of a conditional code), read in the node catalogue first
    const step = found(orch, /_failure_info\(\s*"([a-z0-9_]+)"(?:\s+if \w+ else\s+"([a-z0-9_]+)")?/g);
    for (const known of ['no_readable_source', 'internal_error', 'extraction_interrupted', 'missing_key', 'sha_mismatch', 'bom_missing', 'no_sheets',
      'dwg_timeout', 'dxf_too_large', 'visual_drawing_changed', 'not_utf8', 'blob_mismatch']) {
      expect(codes, known).toContain(known); // every pattern still finds its raisers
    }
    expect(step).toEqual(expect.arrayContaining(['provider_deferred', 'assembly_physical_check_incomplete', 'assembly_physical_conflicts']));
    // round 6 (K4 / K5 / K8 / K10 / K13): the codes the other lanes emit have words too
    for (const code of ['unit_budget_exhausted', 'calls_unverifiable', 'stale_base', 'requirements_not_evaluated', 'repair_no_progress',
      'verification_pending', 'input_invalid']) codes.add(code);
    // the engine record's attempt failures: a memory / slot wait and a STEP round trip that differs (class export_error)
    for (const key of ['ct.fail.memory_wait', 'ct.fail.slot_wait', 'ct.fail.exchange_infidelity', 'cad.fclass.export_error',
      'resultState.finding.undeclared_region', 'recovery.code.retry']) expect(hasKey(key), key).toBe(true);
    const t = ((key: string) => key) as TFunction;
    expect([...codes].filter((c) => codeText(t, c) === null)).toEqual([]);
    expect(step.filter((c) => codeText(t, c, 'wf.nerr.') === null)).toEqual([]);
  });
});
