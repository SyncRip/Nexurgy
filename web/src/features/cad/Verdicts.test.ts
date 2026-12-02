import { createElement as h, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { ArtifactVerification } from '../../api/turbo';
import type { CheckSummary } from '../../api/types';
import { ToastProvider } from '../../components/ui/Toast';
import { DICTS, translate } from '../../i18n/core';
import { I18nProvider, type TFunction } from '../../i18n/I18nProvider';
import { ArtifactVerificationPanel } from '../turbo/ArtifactVerification';
import { CheckSummaryView, GeomCheckChip, scopeReasonText } from './Verdicts';

const render = (el: ReactElement) => renderToStaticMarkup(h(I18nProvider, null, h(ToastProvider, null, el)));

const FILLET = { code: 'accounting_skipped', detail: 'edge breaks present: partial cylinder R3 (axis Z): a fillet?' };

describe('a limited pass never reads as a full verification (Q-02 / review F04)', () => {
  it('qualifies a passed chip by the scope the server sent', () => {
    const full = render(h(GeomCheckChip, { status: 'passed', scope: { scope: 'full', scope_reasons: [] } }));
    expect(full).toContain('Geometry check: passed (full)<');
    expect(full).not.toContain('limited');
    const limited = render(h(GeomCheckChip, { status: 'passed', scope: { scope: 'limited', scope_reasons: [FILLET] } }));
    expect(limited).toContain('Geometry check: passed (limited)');
    expect(limited).toContain('Material accounting skipped: edge breaks present: partial cylinder R3 (axis Z): a fillet?');
    expect(limited).toContain('chip warn');
    expect(render(h(GeomCheckChip, { status: 'passed', short: true, scope: { scope: 'limited', scope_reasons: [FILLET] } }))).toContain('Passed (limited)');
    // a pass without a scope (made before it existed) is unknown, never full; a failure stays a failure
    expect(render(h(GeomCheckChip, { status: 'passed' }))).toContain('Geometry check: passed (scope unknown)');
    expect(render(h(GeomCheckChip, { status: 'failed', scope: { scope: 'limited', scope_reasons: [FILLET] } }))).toContain('Geometry check: failed');
  });

  it('lists the reasons, the check mode and the accounting in the check summary', () => {
    const modify: CheckSummary = {
      status: 'passed', items: { passed: 1 }, mode: 'modify', accounting: null, validator_version: 'partroute-conformance-2/ocp-7.9.3',
      scope: 'limited', scope_reasons: [{ code: 'modify_mode', detail: 'modify mode checks the stated (changed) features only' }],
    };
    const html = render(h(CheckSummaryView, { summary: modify }));
    expect(html).toContain('Geometry check: passed (limited)');
    expect(html).toContain('Limited verification');
    expect(html).toContain('Modify check: only the changed features were checked');
    expect(html).toContain('Check mode modify · material accounting not run');
    const full = render(h(CheckSummaryView, { summary: { ...modify, mode: 'create', accounting: { status: 'passed', reason: '' }, scope: 'full', scope_reasons: [] } }));
    expect(full).not.toContain('Limited verification');
    expect(full).toContain('Check mode create · material accounting passed');
    const historic = render(h(CheckSummaryView, { summary: { status: 'passed', items: { passed: 3 }, mode: 'create' } }));
    expect(historic).toContain('Geometry check: passed (scope unknown)');
    expect(historic).toContain('Verification scope unknown');
    expect(historic).toContain('never assumed full');
  });

  it('names the fields an older check did not record in the reader\'s language, never as raw field names', () => {
    const old = { code: 'not_recorded', detail: 'mode, validator_version, accounting' };
    const en = ((k, v) => translate(DICTS.en, k, v)) as TFunction;
    const zh = ((k, v) => translate(DICTS.zh, k, v)) as TFunction;
    expect(scopeReasonText(en, old)).toBe('Not recorded by this older check: check mode, checker version, material accounting');
    expect(scopeReasonText(zh, old)).toBe('较早的检查未记录：检查模式、检查器版本、材料核算');
    expect(scopeReasonText(zh, { code: 'not_recorded', detail: 'accounting, something_new' })).toBe('较早的检查未记录：材料核算、something_new');
    // other reasons keep the server's detail text (the accounting reason is the checker's own words)
    expect(scopeReasonText(zh, FILLET)).toBe(`材料核算已跳过：${FILLET.detail}`);
    // RC04-A07 / A09 (RC08-A07): a requirement a repair dropped or loosened (with the quote it was stated in) and an
    // adopted value the final check measured differently are worded from their params, never shown as their code
    const removed = { code: 'requirement_removed', detail: 'R3 (四个 Ø9 通孔)', params: { requirement: 'R3', field: null, quote: '四个 Ø9 通孔' } };
    expect(scopeReasonText(zh, removed)).toBe('修复时改写的要求删掉了原题的要求：R3（“四个 Ø9 通孔”）');
    expect(scopeReasonText(en, { code: 'requirement_loosened', detail: 'R2.tolerance', params: { requirement: 'R2', field: 'tolerance', quote: null } }))
      .toBe('A repair rewrite loosened a requirement of the request: R2 tolerance');
    const loosened = (field: string, after: number | null = 0.1) =>
      ({ code: 'requirement_loosened', detail: `R2.${field}`, params: { requirement: 'R2', field, quote: null, before: 0.02, after } });
    expect(scopeReasonText(zh, loosened('continuity.gap_mm'))).toBe('修复时改写的要求放宽了原题的要求：R2 连续性 最大缝隙由 0.02 改为 0.1');
    expect(scopeReasonText(zh, loosened('stations[1].tolerance'))).toBe('修复时改写的要求放宽了原题的要求：R2 检查站[1] 容差由 0.02 改为 0.1');
    expect(scopeReasonText(zh, loosened('tolerance', null))).toBe('修复时改写的要求放宽了原题的要求：R2 容差由 0.02 改为 检查器默认值');
    const mismatch = (value: unknown, unit: string | null, measured: unknown, field = 'diameter') =>
      ({ code: 'parameter_mismatch', detail: 'R1…', params: { requirement: 'R1', field, value, unit, measured } });
    expect(scopeReasonText(zh, mismatch(9, 'mm', 9.5))).toBe('采用值与最终检查的实测值不一致：R1 直径采用 9 mm，实测 9.5 mm');
    expect(scopeReasonText(zh, mismatch([120, 80, 15], 'mm', [120, 80, 16], 'size'))).toBe('采用值与最终检查的实测值不一致：R1 尺寸采用 (120, 80, 15) mm，实测 (120, 80, 16) mm');
    expect(scopeReasonText(zh, mismatch(true, null, [true, false], 'through'))).toBe('采用值与最终检查的实测值不一致：R1 通孔采用 是，实测 (是, 否（盲孔）)');
    expect(scopeReasonText(en, mismatch(9, 'mm', 9.5))).toBe('An adopted value is not what the final check measured: R1 diameter adopted 9 mm, measured 9.5 mm');
    // a reason stored before it carried params keeps the detail it was written with
    expect(scopeReasonText(zh, { code: 'parameter_mismatch', detail: 'R1.diameter: adopted 9 mm, measured 9.5' }))
      .toBe('采用值与最终检查的实测值不一致：R1.diameter: adopted 9 mm, measured 9.5');
  });

  it('has the same labels in Chinese', () => {
    expect(translate(DICTS.zh, 'cad.scope.limited')).toBe('几何检查：通过（有限验证）');
    expect(translate(DICTS.zh, 'cad.scope.short.limited')).toBe('通过（有限验证）');
    expect(translate(DICTS.zh, 'cad.scope.reason.accounting_skipped', { detail: FILLET.detail })).toBe(`材料核算已跳过：${FILLET.detail}`);
    expect(translate(DICTS.zh, 'tb.verify.satisfiedNoAssumptions', { list: 'model.gate' })).not.toContain('人工确认');
  });
});

describe('a skipped check satisfied without any decision never says a person confirmed it (review F01)', () => {
  const v = (by: string): ArtifactVerification => ({
    execution_policy: 'turbo', check_status: 'passed', acceptance_status: 'not_requested', unverified: false, assumptions: [],
    pending_checks: [], unconfirmed_assumptions: [],
    checks: { 'model.conformance': 'passed', 'model.grounding': 'skipped_turbo', 'model.gate': 'skipped_turbo' },
    check_scopes: { 'model.conformance': { scope: 'limited', scope_reasons: [FILLET], accounting: { status: 'skipped', reason: FILLET.detail }, mode: 'create', validator_version: 'v2' } },
    satisfied_checks: {
      'model.grounding': { by, assumptions: by === 'person_confirmation' ? ['A-01'] : [], rechecked: ['model.conformance'] },
      'model.gate': { by, assumptions: by === 'person_confirmation' ? ['A-01'] : [], rechecked: ['model.conformance'] },
    },
  });
  const panel = (verification: ArtifactVerification) => render(h(ArtifactVerificationPanel, { kind: 'revision', id: 'r1', verification, canCheck: true }));

  it('says nobody confirmed anything when there was no assumption to confirm', () => {
    const html = panel(v('no_open_assumptions'));
    expect(html).toContain('Not re-run, and no person confirmed anything (there was no AI assumption to confirm): model.grounding, model.gate');
    expect(html).not.toContain('Confirmed by a person');
  });

  it('never shows a limited conformance pass as a plain green pass in the verification panel', () => {
    const html = panel(v('no_open_assumptions'));
    // the check chip and the overall chip read like the short geometry chip: warn tone, "Passed (limited)"
    expect(html).toContain('model.conformance · Passed (limited)');
    expect(html).toContain('Material accounting skipped: edge breaks present');
    expect(html).not.toMatch(/model\.conformance · (<!-- -->)?passed/);
    expect(html).not.toContain('chip ok');
    expect(html.match(/chip warn[^>]*>(?:<svg[^]*?<\/svg>)?Passed \(limited\)</g)?.length).toBe(1);
    // the verdicts themselves are unchanged
    const full: ArtifactVerification = { ...v('no_open_assumptions'), check_scopes: { 'model.conformance': { scope: 'full', scope_reasons: [], accounting: { status: 'passed', reason: '' }, mode: 'create', validator_version: 'v2' } } };
    const ok = panel(full);
    expect(ok).toMatch(/model\.conformance · (<!-- -->)?passed/);
    expect(ok).toContain('chip ok');
    expect(ok).not.toContain('limited');
  });

  it('keeps the person confirmation when a person confirmed the assumptions', () => {
    const html = panel(v('person_confirmation'));
    expect(html).toContain('Confirmed by a person instead of re-run: model.grounding, model.gate');
    expect(html).not.toContain('no person confirmed anything');
  });
});
