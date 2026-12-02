// @vitest-environment jsdom
// Surface results (task 11-05-surface-body-lifecycle): the viewer's free-edge layer, the surface badge and BREP
// download of the revision bar, and no mass properties for a surface in the inspect panel or the revision comparison.
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ModelRevision } from '../../../api/types';
import { I18nProvider } from '../../../i18n/I18nProvider';
import { freeEdgeSegments, type MeshDoc } from '../../../three/viewer';
import { DiffView } from './ComparePanel';
import { InspectPanel } from './InspectPanel';
import { RevisionBar } from './RevisionBar';

const mocks = vi.hoisted(() => ({ brep: vi.fn(async () => new Blob(['brep'])), save: vi.fn() }));
vi.mock('../../../api/endpoints', async (orig) => ({ ...(await orig<object>()), getRevisionBrep: mocks.brep }));
vi.mock('../../../api/blobs', async (orig) => ({ ...(await orig<object>()), saveBlob: mocks.save }));
vi.mock('../../../api/capabilities', async (orig) => ({ ...(await orig<object>()), useFeature: () => false }));
vi.mock('../../../components/ui/Toast', () => ({ useToast: () => vi.fn() }));

const doc: MeshDoc = {
  bbox: { min: [0, 0, 0], max: [40, 20, 0], size: [40, 20, 0] },
  faces: [],
  edges: [
    { id: 0, kind: 'line', points: [[0, 0, 0], [40, 0, 0]], free: true },
    { id: 1, kind: 'circle', points: [[0, 0, 0], [1, 1, 0], [2, 0, 0]], free: true },
    { id: 2, kind: 'line', points: [[0, 0, 0], [0, 0, 5]] },
  ],
};

describe('free-edge layer', () => {
  it('draws only the free edges, one segment per polyline step', () => {
    expect(freeEdgeSegments(doc)).toEqual([0, 0, 0, 40, 0, 0, 0, 0, 0, 1, 1, 0, 1, 1, 0, 2, 0, 0]);
    expect(freeEdgeSegments({ ...doc, edges: doc.edges.map((e) => ({ ...e, free: undefined })) })).toEqual([]);
    expect(freeEdgeSegments(null)).toEqual([]);
  });
});

const rev = (over: Partial<ModelRevision>) =>
  ({ id: 'r1', rev_no: 1, label: 'R1', source: 'ai', created_at: '2026-11-05T00:00:00Z', note: '', request_text: null,
     step_sha: 'a'.repeat(64), glb_sha: 'b'.repeat(64), mesh_only: false, ai_summary: null, ...over }) as ModelRevision;

describe('revision bar', () => {
  it('badges a surface revision and downloads its BREP', async () => {
    render(
      <I18nProvider>
        <RevisionBar revisions={[rev({ body_kind: 'surface' })]} selectedId="r1" blank={false} partNumber="P-1" canDesign={false}
          onSelect={vi.fn()} onBlank={vi.fn()} onImport={vi.fn()} exportAppearance={null as never} />
      </I18nProvider>,
    );
    expect(screen.getByTitle(/open shells/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /BREP/ }));
    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith(expect.any(Blob), 'P-1_R1.brep'));
    expect(mocks.brep).toHaveBeenCalledWith('r1');
  });
});

describe('inspect panel', () => {
  const metrics = { valid: true, solids: 0, faces: 1, edges: 4, volume_mm3: 0, area_mm2: 800, center_of_mass: [20, 10, 0], bbox: { size: [40, 20, 0] } };
  const panel = (bodyKind: 'solid' | 'surface') => (
    <I18nProvider>
      <InspectPanel sourceLabel="R1" metrics={metrics} holes={[]} detected={[]} warnings={[]} kernelVersion={null} meshOnly={false}
        bodyKind={bodyKind} selection={null} />
    </I18nProvider>
  );

  it('shows no volume, validity of a solid or centre of mass for a surface, and says why', () => {
    const { container, rerender } = render(panel('surface'));
    expect(container.textContent).not.toMatch(/mm³/);
    expect(container.textContent).toMatch(/no volume, mass or centre of mass/);
    rerender(panel('solid'));
    expect(container.textContent).toMatch(/mm³/);
    expect(container.textContent).not.toMatch(/no volume, mass/);
  });
});

describe('revision comparison', () => {
  const area = { before: 1200, after: 1200, delta: 0, pct: 0 };
  const view = (volume?: { before: number | null; after: number | null; delta: number | null; pct: number | null }) => (
    <I18nProvider>
      <DiffView diff={{ from: 'r1', to: 'r2', ops: [], metrics: { area_mm2: area, ...(volume ? { volume_mm3: volume } : {}) } }} />
    </I18nProvider>
  );

  it('shows no volume row when neither revision has a volume (surface results)', () => {
    const { container, rerender } = render(view({ before: null, after: null, delta: null, pct: null }));
    expect(container.textContent).not.toMatch(/mm³/);
    rerender(view({ before: 8000, after: null, delta: null, pct: null }));  // a solid made into a surface: its volume stays shown
    expect(container.textContent).toMatch(/mm³/);
  });
});
