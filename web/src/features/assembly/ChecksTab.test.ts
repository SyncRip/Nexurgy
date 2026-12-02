import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n/I18nProvider';
import type { CheckRecord } from '../../api/assemblies';
import { embeddedPass, Findings, PositioningWarningText } from './ChecksTab';
import type { PositioningWarning } from './model';

// a sleeve and a plate fixed to it, coaxial with the shaft but not positioned along it (A-02)
const SLIDES: PositioningWarning = {
  code: 'not_positioned', instances: ['I-0002', 'I-0003'], instanceCount: 2, free: [], freeCount: 0,
  jointFree: [
    { instance: 'I-0002', motion: 'rotate', axis: [1, 0, 0] },
    { instance: 'I-0002', motion: 'translate', axis: [1, 0, 0] },
  ],
  jointFreeCount: 2, message: '',
};

function render(lang: 'en' | 'zh', warning: PositioningWarning): string {
  vi.stubGlobal('localStorage', { getItem: () => lang, setItem: () => {} });
  return renderToStaticMarkup(h(I18nProvider, null, h(PositioningWarningText, { warning })));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('positioning warning text', () => {
  it('runs Chinese sentences on after "。" and separates the motions with "；"', () => {
    const html = render('zh', SLIDES);
    expect(html).toContain('仍可整体移动。随组运动：I-0002 绕轴转动 (1, 0, 0)；I-0002 沿方向平移 (1, 0, 0)。');
    expect(html).not.toContain('。 ');
  });

  it('keeps the English sentence space and "; " list separator', () => {
    const html = render('en', SLIDES);
    expect(html).toContain('can still move as a whole. Motions with the group: I-0002 rotate about (1, 0, 0); I-0002 translate along (1, 0, 0).');
  });
});

describe('interference classes (CAP-08)', () => {
  it('shows contacts, undeclared overlaps and declared embeddings apart, an embedding as a limited pass with measured ≤ limit', () => {
    const end = (n: string) => ({ names: [n] });
    const record = {
      status: 'passed', contact_count: 2, declared_count: 1, interference_count: 0, interferences: [],
      declared_overlaps: [{ a: end('hull'), b: end('shaft'), volume_mm3: 147.4741, declared: { key: 'O-1', max_volume_mm3: 200 } }],
    } as unknown as CheckRecord;
    expect(embeddedPass(record)).toBe(true);
    expect(embeddedPass({ ...record, declared_count: 0 } as CheckRecord)).toBe(false);
    vi.stubGlobal('localStorage', { getItem: () => 'en', setItem: () => {} });
    const html = renderToStaticMarkup(h(I18nProvider, null, h(Findings, { name: 'assembly.interference', record })));
    expect(html).toContain('Declared embeddings (1): passed (limited), these parts do overlap');
    expect(html).toContain('hull ↔ shaft: measured 147.474 mm³ ≤ limit 200 mm³ (declared O-1)');
    expect(html).toContain('2 contacts (touching, no overlap)');
    const failed = { status: 'failed', interference_count: 3, interferences: [
      { a: end('a'), b: end('b'), volume_mm3: 5 },
      { a: end('c'), b: end('d'), volume_mm3: 250, code: 'declared_max_exceeded', declared: { key: 'O-2', max_volume_mm3: 200 } },
      { a: end('e'), b: end('f'), volume_mm3: 9, code: 'declared_invalid', declared: { key: 'O-3', max_volume_mm3: null } },
    ] } as unknown as CheckRecord;
    const out = renderToStaticMarkup(h(I18nProvider, null, h(Findings, { name: 'assembly.interference', record: failed })));
    expect(out).toContain('a ↔ b: 5 mm³ overlap (undeclared)');
    expect(out).toContain('c ↔ d: 250 mm³ overlap, over the declared maximum 200 mm³ (O-2)');
    expect(out).toContain('e ↔ f: 9 mm³ overlap; declaration O-3 has no valid maximum, so it is not allowed');
  });
});
