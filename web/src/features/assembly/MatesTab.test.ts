import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Mate } from '../../api/assemblies';
import { I18nProvider } from '../../i18n/I18nProvider';
import { MateStatusCell } from './MatesTab';
import { mateRedundancy } from './model';

type Row = Pick<Mate, 'status' | 'result'>;
const residual = { position_mm: 0, angle_rad: 0 };
const OLD_MESSAGE = 'consistent but adds no constraint (over-defined)';
// EC-A-02: the joint check confirmed it / did not reach it within its budget / a label stored by the older local check
const CONFIRMED: Row = { status: 'redundant', result: { residual, message: OLD_MESSAGE, redundancy: 'confirmed' } };
const NOT_VERIFIED: Row = {
  status: 'solved',
  result: { residual, redundancy: 'not_verified', message: 'redundancy not verified (local check only): with every other instance held it adds no constraint; the joint check did not run within its budget' },
};
const STORED_LOCAL: Row = { status: 'redundant', result: { residual, message: OLD_MESSAGE } };
const SOLVED: Row = { status: 'solved', result: { residual } };
const CONFLICT: Row = { status: 'conflict', result: { residual, message: 'conflicts with higher-priority mates; not applied to the pose' } };

function render(lang: 'en' | 'zh', mate: Row): string {
  vi.stubGlobal('localStorage', { getItem: () => lang, setItem: () => {} });
  return renderToStaticMarkup(h(I18nProvider, null, h(MateStatusCell, { mate })));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('mate redundancy (EC-A-02)', () => {
  it('reads the stored result: confirmed, not verified, an older local label, or no claim', () => {
    expect(mateRedundancy(CONFIRMED)).toBe('confirmed');
    expect(mateRedundancy(NOT_VERIFIED)).toBe('not_verified');
    expect(mateRedundancy(STORED_LOCAL)).toBe('local_only');
    expect(mateRedundancy(SOLVED)).toBeNull();
    expect(mateRedundancy(CONFLICT)).toBeNull();
  });

  it('says a not-verified mate is solved, never redundant or over-defined', () => {
    const en = render('en', NOT_VERIFIED);
    expect(en).toContain('>solved</span>');
    expect(en).toContain('Redundancy not verified (local check only)');
    expect(en).not.toContain('>redundant</span>');
    expect(en).not.toContain('over-defined');
    const zh = render('zh', NOT_VERIFIED);
    expect(zh).toContain('>已求解</span>');
    expect(zh).toContain('冗余未验证（仅局部检查）');
    expect(zh).not.toContain('>冗余</span>');
    expect(zh).not.toContain('过定义');
  });

  it('shows "over-defined" only for a redundancy the joint check confirmed', () => {
    const en = render('en', CONFIRMED);
    expect(en).toContain('>redundant</span>');
    expect(en).toContain('Adds no constraint to the linearised system at the solved pose (over-defined)');
    const zh = render('zh', CONFIRMED);
    expect(zh).toContain('>冗余</span>');
    expect(zh).toContain('在求解位姿的线性化系统里不增加约束（过定义）');
    for (const row of [NOT_VERIFIED, STORED_LOCAL, SOLVED, CONFLICT]) {
      expect(render('en', row)).not.toContain('over-defined');
      expect(render('zh', row)).not.toContain('过定义');
    }
  });

  it('marks a redundant label stored by the older local check as such, not as confirmed', () => {
    const en = render('en', STORED_LOCAL);
    expect(en).toContain('>redundant</span>');
    expect(en).toContain('Computed by an older local check');
    expect(en).toContain('not confirmed');
    expect(en).not.toContain(OLD_MESSAGE);
    expect(render('zh', STORED_LOCAL)).toContain('由旧版局部检查得出');
  });

  it('keeps the solver message of every other mate', () => {
    expect(render('en', CONFLICT)).toContain('conflicts with higher-priority mates');
    expect(render('en', SOLVED)).toContain('>solved</span>');
    expect(render('en', SOLVED)).not.toContain('faint small');
  });
});
