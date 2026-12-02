// S6 rendered: the chips people actually see (zh), via server-side rendering (no DOM needed).
import { createElement, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { Verification } from '../../api/engineering';
import type { ArtifactVerification } from '../../api/turbo';
import type { CheckScope } from '../../api/types';
import { I18nProvider } from '../../i18n/I18nProvider';
import type { GeomScopeInfo } from '../cad/status';
import { PhaseChip } from '../collaboration/common';
import { RunStatusChip } from '../workflow/icons';
import { VerificationChips } from './Turbo';

const g = globalThis as { localStorage?: unknown };
let saved: unknown;
beforeAll(() => {
  saved = g.localStorage;
  g.localStorage = { getItem: () => 'zh', setItem: () => undefined, removeItem: () => undefined };
});
afterAll(() => {
  g.localStorage = saved;
});

const html = (el: ReactElement) => renderToStaticMarkup(createElement(I18nProvider, null, el));
const text = (el: ReactElement) => html(el).replace(/<[^>]+>/g, ' ');

const verification = (v: Partial<Verification>): Verification => ({
  execution_policy: 'turbo',
  check_status: 'skipped_turbo',
  acceptance_status: 'not_requested',
  unverified: true,
  assumptions: [],
  pending_checks: [],
  unconfirmed_assumptions: [],
  ...v,
});

describe('VerificationChips (artifact level)', () => {
  it('check_status=failed + unverified=true reads 检查失败, never 未经校验', () => {
    const s = text(createElement(VerificationChips, { verification: verification({ check_status: 'failed' }) }));
    expect(s).toContain('检查失败');
    expect(s).not.toContain('未经校验');
    expect(s).toContain('Turbo');
  });
});

describe('VerificationChips reads the requirement check scope from the block (Q-02)', () => {
  const LIMITED: CheckScope = { scope: 'limited', scope_reasons: [{ code: 'modify_mode', detail: 'changed features only' }], accounting: null,
    mode: 'modify', validator_version: 'v2' };
  const revision: Partial<ArtifactVerification> = { checks: { 'model.conformance': 'passed' }, check_scopes: { 'model.conformance': LIMITED } };
  const passed = (v: Partial<ArtifactVerification>, scope?: GeomScopeInfo) =>
    html(createElement(VerificationChips, { verification: { ...verification({ execution_policy: 'standard', check_status: 'passed', unverified: false }), ...v }, scope }));

  it('qualifies a model revision pass by its check_scopes, and by scope unknown when the block has none', () => {
    const limited = passed(revision);
    expect(limited).toContain('通过（有限验证）');
    expect(limited).not.toContain('chip ok');
    const unknown = passed({ checks: { 'model.conformance': 'passed' } });
    expect(unknown).toContain('通过（范围未知）');
    expect(unknown).not.toContain('chip ok');
  });

  it('shows a pass without the requirement check as it is, and an explicit scope still wins', () => {
    const assembly = passed({ checks: { 'assembly.interference': 'passed' } });
    expect(assembly).toContain('chip ok');
    expect(assembly).not.toContain('范围');
    const full = passed(revision, { scope: 'full' });
    expect(full).toContain('chip ok');
    expect(full).not.toContain('有限验证');
  });
});

describe('run and node level', () => {
  it('a failed or partial run never shows the word 完成', () => {
    for (const status of ['failed', 'partial'] as const) {
      const s = text(createElement(RunStatusChip, { status, large: true }));
      expect(s).toContain('失败');
      expect(s).not.toContain('完成');
    }
    expect(html(createElement(RunStatusChip, { status: 'partial' }))).toContain('rs-partial');
  });

  it('a Turbo node whose check failed reads 检查失败', () => {
    const s = text(createElement(PhaseChip, { phase: 'check_failed' }));
    expect(s).toContain('检查失败');
    expect(s).not.toContain('完成');
  });
});
