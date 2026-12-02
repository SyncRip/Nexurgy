// @vitest-environment jsdom
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import type { DraftCommand, DraftContent, FieldRecord, VersionFull } from '../../api/drafting';
import { I18nProvider } from '../../i18n/I18nProvider';
import type { PanelCtx } from './Panels';
import { RecognitionPanel } from './RecognitionPanel';

const record = (id: string, r: Partial<FieldRecord>): FieldRecord => ({
  field_id: `F-${id.replace(/\D/g, '')}`, entity_id: id, kind: 'dimension', raw: '25', evidence: { source_id: 'S', page_id: 'P-1', bbox: [0, 0, 1, 1] },
  normalized: {}, candidates: [], targets: [], binding: 'resolved', status: 'auto_accepted', critical: true, reasons: [], review: [], ...r,
});

function panel(pending: DraftCommand[]) {
  // a rejected critical field: the server's summary does not count it, so the saved version is exact
  const content = { entities: [], sheets: [], recognition: { 'E-0006': record('E-0006', { status: 'rejected' }), 'E-0007': record('E-0007', {}) }, recognition_pages: [] } as unknown as DraftContent;
  const check = { check: 'drawing.recognition', status: 'passed', replica: 'exact', open_critical: 0, open_items: [], open_conflicts: 0, view_scales: { trusted: 1, calibrated: 0, open: 0 }, pages: { total: 1, selected: 1, not_selected: 0, readers_failed: 0, status: 'complete', open: [] } };
  const ctx = { content, version: { checks: { 'drawing.recognition': check } } as unknown as VersionFull, canEdit: true, selection: [], setSelection: () => {}, push: () => {} } as unknown as PanelCtx;
  localStorage.setItem('partroute.lang', 'en');
  return render(
    <MemoryRouter>
      <I18nProvider>
        <RecognitionPanel ctx={ctx} pending={pending} onWithdraw={() => {}} onFocusRecord={() => {}} onFocusSheet={() => {}} onOpenEditor={() => {}} rebind={null} onRebind={() => {}} />
      </I18nProvider>
    </MemoryRouter>,
  );
}

describe('RecognitionPanel', () => {
  it('shows the server’s verdict, and no verdict of its own while edits are pending (R2-59, R2-60)', () => {
    const saved = panel([]);
    expect(screen.getByText('Exact replica')).toBeTruthy();
    saved.unmount();
    panel([{ op: 'transform', ids: ['E-0007'], dx: 1 }]);
    expect(screen.getByText('Evaluated on save')).toBeTruthy();
    expect(screen.queryByText('Exact replica')).toBeNull();
  });
});
