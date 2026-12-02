import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ArtifactVerification } from '../../api/turbo';
import { ToastProvider } from '../../components/ui/Toast';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ArtifactVerificationPanel } from './ArtifactVerification';

const verification: ArtifactVerification = {
  execution_policy: 'turbo', check_status: 'skipped_turbo', acceptance_status: 'not_requested',
  unverified: true, assumptions: [], pending_checks: ['model.source_fidelity'],
  checks: { 'model.source_fidelity': 'pending' }, source_fidelity: { status: 'unverified' },
};

function render(lang: 'zh' | 'en', value: ArtifactVerification): string {
  vi.stubGlobal('localStorage', { getItem: () => lang, setItem: () => {} });
  return renderToStaticMarkup(h(I18nProvider, null, h(ToastProvider, null,
    h(ArtifactVerificationPanel, { kind: 'revision', id: 'saved-revision', verification: value, canCheck: true }))));
}

afterEach(() => vi.unstubAllGlobals());

describe('saved drawing fidelity status', () => {
  it.each([
    ['zh', '原图一致性：待核对原图（未验证）', '检查中'],
    ['en', 'Drawing fidelity: awaiting comparison with the original drawing (not verified)', 'checking'],
  ] as const)('shows an unverified source comparison as awaiting review in %s', (lang, label, running) => {
    const before = structuredClone(verification);
    const html = render(lang, verification);
    expect(html).toContain(label);
    expect(html).not.toContain(running);
    expect(html).not.toContain('<button');
    expect(verification).toEqual(before);
  });

  it.each(['zh', 'en'] as const)('keeps ordinary pending checks running in %s', (lang) => {
    const html = render(lang, { ...verification, checks: { 'model.conformance': 'pending' },
      pending_checks: ['model.conformance'] });
    expect(html).toContain(lang === 'zh' ? 'model.conformance · 检查中' : 'model.conformance · checking');
    expect(html).not.toContain(lang === 'zh' ? '待核对原图' : 'awaiting comparison');
  });

  it('does not relabel an actually pending source check or a legacy status without source metadata', () => {
    for (const source_fidelity of [undefined, { status: 'pending' as const }]) {
      const html = render('zh', { ...verification, source_fidelity });
      expect(html).toContain('model.source_fidelity · 检查中');
      expect(html).not.toContain('待核对原图');
    }
  });

  it('preserves a failed source check even when old unverified metadata remains', () => {
    const html = render('zh', { ...verification, checks: { 'model.source_fidelity': 'failed' }, check_status: 'failed' });
    expect(html).toContain('model.source_fidelity · 检查失败');
    expect(html).not.toContain('待核对原图');
  });
});
