// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useSyncExternalStore } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRevision } from '../../../api/endpoints';
import type { FaceOp, FillOp, LoftOp, ShellOp, SketchProfile, SpaceSegment, SpaceSweepOp, SurfaceLoftOp, TextOp } from '../../../api/geometry';
import { setSurfaceProfileForTest, useSurfaceProfile } from '../../../api/surface';
import type { ModelOp, ModelRevision } from '../../../api/types';
import { I18nProvider } from '../../../i18n/I18nProvider';
import { surfaceProfile } from '../../../test/surfaceProfile';
import { defaultGeometryOp } from '../../editor/geometry';
import { canonical, fieldFromLoc, validateOps } from '../../editor/ops';
import { SimpleEditorAdapter } from '../../editor/simpleAdapter';
import { EditorStore } from '../../editor/store';
import { FeatureTree } from './FeatureTree';
import { OpEditor, type ServerIssue } from './OpEditor';

const loft: LoftOp = {
  id: 'F-01', type: 'loft', mode: 'new', rotate: [0, 0, 0], ruled: true,
  sections: [
    { plane: { origin: [0, 0, 0], normal: [0, 0, 1] }, profile: { kind: 'rect', width: 40, length: 20 } },
    { plane: { origin: [0, 0, 60], normal: [0, 0, 1] }, profile: { kind: 'circle', radius: 12 } },
  ],
};
const text: TextOp = { id: 'F-02', type: 'text', text: 'NX-1', height: 8, depth: 0.5, plane: { ref: 'F-01.end' } };
const ctx = { first: true, mode: 'new' as const, top: 0, bbox: null, lastBodyId: null, lastTargetId: null };

vi.mock('../../../api/endpoints', async (orig) => ({ ...(await orig<typeof import('../../../api/endpoints')>()), createRevision: vi.fn() }));

/** The editor panel of the selected op on a real editor store, with the client checks the model tab runs. */
function Panel({ store, serverIssues = [], surfaceBodies = true }: { store: EditorStore; serverIssues?: ServerIssue[]; surfaceBodies?: boolean }) {
  const st = useSyncExternalStore(store.subscribe, store.getState);
  const { profile } = useSurfaceProfile();
  const op = st.ops.find((o) => o.id === st.selectedOpId)!;
  return (
    <OpEditor op={op} ops={st.ops} editable hasBase={false} issues={validateOps(st.ops, false, profile, surfaceBodies)[op.id] ?? []} serverIssues={serverIssues}
      update={(fn, key) => store.updateOp(op.id, fn, { coalesce: key })} remove={vi.fn()} pickFace={vi.fn()} pickEdge={vi.fn()} picking={null} />
  );
}

function open(ops: ModelOp[], serverIssues?: ServerIssue[], surfaceBodies?: boolean) {
  const store = new EditorStore();
  store.load({ id: 'R-1', base: null, ops, next_op_id: 'F-09' } as unknown as ModelRevision);
  store.selectOp(ops[0].id);
  render(<I18nProvider><Panel store={store} serverIssues={serverIssues} surfaceBodies={surfaceBodies} /></I18nProvider>);
  return store;
}

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const select = (name: string, value: string) => fireEvent.change(screen.getByRole('combobox', { name }), { target: { value } });
const type = (name: string, value: string) => fireEvent.change(screen.getByRole('textbox', { name }), { target: { value } });

beforeEach(() => setSurfaceProfileForTest(surfaceProfile()));
afterEach(() => setSurfaceProfileForTest(null));

describe('surface editing in the part editor', () => {
  it('does not advertise bounded interpolation to an older server that omits its capability', () => {
    const oldProfile = surfaceProfile();
    delete oldProfile.loft.interpolation;
    setSurfaceProfileForTest(oldProfile);
    const store = open([loft]);
    expect(screen.queryByRole('combobox', { name: 'Interpolation' })).toBeNull();
    expect(store.getState().ops[0]).not.toHaveProperty('interpolation');
  });

  it('edits bounded interpolation without converting outlines and retains it through undo, redo and serialization', () => {
    setSurfaceProfileForTest(surfaceProfile(false));
    const initial: LoftOp = { ...loft, sections: loft.sections.map((s) => ({ ...s, profile: { kind: 'circle', radius: 9 } })) };
    const originalSections = structuredClone(initial.sections);
    const store = open([initial]);
    const cur = () => store.getState().ops[0] as LoftOp;
    select('Interpolation', 'bounded_c1');
    expect(cur()).toMatchObject({ interpolation: 'bounded_c1', ruled: false });
    expect(cur().sections).toEqual(originalSections);
    expect(cur()).not.toHaveProperty('pairing');
    expect(validateOps([cur()], false, surfaceProfile(false))).toEqual({});
    expect((screen.getByRole('checkbox', { name: 'Ruled (straight between sections)' }) as HTMLInputElement).disabled).toBe(true);
    expect(screen.queryByRole('combobox', { name: 'Section pairing' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Write sections as closed sketches' })).toBeNull();

    type('Label', 'Edited transition');
    expect(JSON.parse(canonical(store.getState().ops))[0]).toMatchObject({ interpolation: 'bounded_c1', label: 'Edited transition' });
    act(() => store.undo());
    expect(cur().interpolation).toBe('bounded_c1');
    act(() => store.undo());
    expect(cur()).toEqual(initial);
    act(() => store.redo());
    expect(cur()).toMatchObject({ interpolation: 'bounded_c1', ruled: false });
    select('Interpolation', 'native');
    expect(cur()).not.toHaveProperty('interpolation');
    expect(cur().sections).toEqual(originalSections);
    expect(canonical(cur())).not.toContain('interpolation');
  });

  it('shows an existing bounded mode on an older capability document and keeps its explicit correspondence on ordinary edits', () => {
    const oldProfile = surfaceProfile(false);
    delete oldProfile.loft.interpolation;
    setSurfaceProfileForTest(oldProfile);
    const initial: LoftOp = { ...loft, interpolation: 'bounded_c1', pairing: 'ordered', ruled: false,
      sections: loft.sections.map((s) => ({ ...s, profile: { kind: 'circle', radius: 6 } })) };
    const store = open([initial]);
    expect((screen.getByRole('combobox', { name: 'Interpolation' }) as HTMLSelectElement).value).toBe('bounded_c1');
    type('Label', 'Retained bounded mode');
    expect(JSON.parse(canonical(store.getState().ops))[0]).toMatchObject({ interpolation: 'bounded_c1', pairing: 'ordered' });
    expect(validateOps(store.getState().ops, false, oldProfile)).toEqual({});
  });

  it('edits a loft: a moved copy is added, sections reorder and delete, ordered pairing writes closed sketches, undo restores', () => {
    const store = open([loft]);
    const cur = () => store.getState().ops[0] as LoftOp;
    const z = () => cur().sections.map((s) => s.plane.origin?.[2]);
    expect(screen.getByRole('combobox', { name: 'Boolean' })).toBeTruthy();

    click('Add section');
    expect(z()).toEqual([0, 60, 120]);
    expect(cur().sections[2].profile).toEqual({ kind: 'circle', radius: 12 });
    click('Move section 3 earlier');
    expect(z()).toEqual([0, 120, 60]);
    click('Remove section 1');
    expect(z()).toEqual([120, 60]);
    expect((screen.getByRole('button', { name: 'Remove section 1' }) as HTMLButtonElement).disabled).toBe(true); // the profile's minimum

    select('Section pairing', 'ordered');
    expect(cur().pairing).toBe('ordered');
    expect(screen.getAllByText(/Ordered pairing: section \d must be a sketch/)).toHaveLength(2);
    click('Write sections as closed sketches');
    expect(cur().sections.map((s) => (s.profile as SketchProfile).segments.length)).toEqual([4, 4]);
    // the outline preview fits the drawn circle (±12, 8 % margin), not just the arc ends at 45° + k·90°
    const previews = document.querySelectorAll('svg.ws-geo-preview');
    expect(previews).toHaveLength(2);
    for (const v of previews)
      v.getAttribute('viewBox')!.split(' ').forEach((x, i) => expect(Number(x)).toBeCloseTo([-13.92, -13.92, 27.84, 27.84][i], 2));
    expect(screen.queryByText(/Ordered pairing/)).toBeNull();
    select('Section pairing', 'auto');
    expect(cur()).not.toHaveProperty('pairing');

    for (let i = 0; i < 6; i++) store.undo();
    expect(cur()).toEqual(loft);
    expect(store.getState().dirty).toBe(false);
  });

  it('edits a space sweep: control point, curve kind, knots, frame and twist; the client check names the field', () => {
    const g01 = defaultGeometryOp('space_sweep', 'F-01', ctx) as SpaceSweepOp;
    const store = open([g01]);
    const cur = () => store.getState().ops[0] as SpaceSweepOp;

    type('Control point 2 Z', '10');
    expect(cur().path.segments[0]).toMatchObject({ kind: 'bezier', ctrl: [[0, 100, 0], [100, 100, 10]] });
    type('Twist', '30');
    select('Frame law', 'fixed');
    expect(cur()).toMatchObject({ frame: 'fixed', twist: 30 });

    select('Segment 1', 'bspline');
    expect(cur().path.segments[0]).toEqual({ kind: 'bspline', degree: 3, ctrl: [[33.333, 0, 10], [66.667, 0, 20]], to: [100, 0, 30], knots: [0, 0, 0, 0, 1, 1, 1, 1] });
    click('Add control point');
    expect(screen.getByText('A degree 3 B-spline with 5 control points needs 9 knots (points + degree + 1); there are 8')).toBeTruthy();
    click('Uniform clamped');
    expect(cur().path.segments[0]).toMatchObject({ knots: [0, 0, 0, 0, 1, 2, 2, 2, 2] });
    expect(screen.queryByText(/needs 9 knots/)).toBeNull();
    // knots another hand wrote are shown exactly, and editing one writes the others back unchanged (never rounded)
    const third = { ...cur().path.segments[0], knots: [0, 0, 0, 0, 1 / 3, 2, 2, 2, 2] } as SpaceSegment;
    act(() => store.updateOp('F-01', (o) => ({ ...o, path: { ...g01.path, segments: [third] } }) as SpaceSweepOp));
    const knots = screen.getByRole('textbox', { name: 'Knots' }) as HTMLInputElement;
    expect(knots.value).toBe(`0, 0, 0, 0, ${1 / 3}, 2, 2, 2, 2`);
    type('Knots', knots.value.replace(/2$/, '3'));
    expect(cur().path.segments[0]).toMatchObject({ knots: [0, 0, 0, 0, 1 / 3, 2, 2, 2, 3] });

    type('Knots', '0, 0, 0, 0, 1, 2, 2, 2');
    expect(screen.getByText(/needs 9 knots/)).toBeTruthy();
    select('Degree', '2');
    expect(cur().path.segments[0]).toMatchObject({ degree: 2, knots: [0, 0, 0, 0, 1, 2, 2, 2] }); // the knots stay as typed

    // the section is one outline: no ring offered, and a sketch section offers no inner loop
    expect(screen.queryByRole('option', { name: 'Ring' })).toBeNull();
    select('Profile', 'sketch');
    expect(cur().profile.kind).toBe('sketch');
    expect(screen.queryByRole('button', { name: /Add inner loop/ })).toBeNull();
  });

  it('flags face thickness rows on an open face or a repeated facing at the row, and adds rows only while a facing is free', () => {
    const shell: ShellOp = { id: 'F-01', type: 'shell', thickness: 2, open_faces: [[0, 0, 1]], face_thickness: [{ normal: [0, 0, -1], thickness: 3 }] };
    const store = open([shell]);
    const cur = () => store.getState().ops[0] as ShellOp;
    fireEvent.click(screen.getByRole('checkbox', { name: '−Z' }));
    expect(screen.getByText('The faces facing this way are open; an open face has no wall')).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox', { name: '−Z' }));
    for (let i = 0; i < 4; i++) click('Add face thickness');
    expect(cur().face_thickness?.map((r) => r.normal)).toEqual([[0, 0, -1], [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0]]);
    expect((screen.getByRole('button', { name: 'Add face thickness' }) as HTMLButtonElement).disabled).toBe(true); // +Z is open
    act(() => store.updateOp('F-01', (o) => ({ ...o, face_thickness: [...(o as ShellOp).face_thickness!.slice(0, 4), { normal: [0, 0, -2], thickness: 1 }] }) as ShellOp));
    expect(screen.getByText('Face thickness 1 already sets the faces facing this way')).toBeTruthy();
  });

  it('reads open faces and face rows by direction, as the server does: [0, 0, 2] is +Z', () => {
    const shell: ShellOp = { id: 'F-01', type: 'shell', thickness: 2, open_faces: [[0, 0, 2]], face_thickness: [{ normal: [0, 0, -3], thickness: 3 }] };
    const store = open([shell]);
    const cur = () => store.getState().ops[0] as ShellOp;
    expect((screen.getByRole('checkbox', { name: '+Z' }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole('combobox', { name: 'Faces facing' }) as HTMLSelectElement).value).toBe('−Z');
    click('Add face thickness');
    expect(cur().face_thickness?.map((r) => r.normal)).toEqual([[0, 0, -3], [1, 0, 0]]); // neither +Z (open) nor −Z (a row)
    fireEvent.click(screen.getByRole('checkbox', { name: '+Z' }));
    expect(cur().open_faces).toEqual([]);
  });

  it("shows the shell's server error on the face thickness row its message names", () => {
    const shell: ShellOp = { id: 'F-01', type: 'shell', thickness: 2, open_faces: [], face_thickness: [{ normal: [0, 0, 1], thickness: 3 }] };
    const message = 'Value error, face_thickness[0]: the faces facing [0.0, 0.0, 1.0] are open (open_faces); an open face has no wall';
    open([shell], [{ code: 'invalid_ops', message, field: fieldFromLoc('ops.0.shell', [shell], message)?.field }]);
    expect(document.querySelector('.ws-geo-seg .ws-f-err')?.textContent).toBe(message);
  });

  it('shows a server error on the field it names', () => {
    const g01 = defaultGeometryOp('space_sweep', 'F-01', ctx) as SpaceSweepOp;
    open([g01], [{ code: 'invalid_ops', message: 'the path turns back on itself here', field: 'path.segments.0.to' }]);
    expect(screen.getAllByText('the path turns back on itself here')).toHaveLength(2); // in the op's list and on the field
    const field = screen.getByRole('textbox', { name: /^To\b.* X$/ }).closest('.ws-f');
    expect(field?.classList.contains('has-error')).toBe(true);
    expect(field?.textContent).toContain('the path turns back on itself here');
  });

  it('shows a text op read-only', () => {
    open([text]);
    expect(screen.getByText(/Lettering made by the AI/)).toBeTruthy();
    expect(screen.getByText('“NX-1” · h8 · raised 0.5 · F-01.end')).toBeTruthy();
  });

  it('offers loft and space sweep creation only while surface modeling is on', () => {
    const tree = (surface: boolean) =>
      render(
        <I18nProvider>
          <FeatureTree ops={[loft, text]} base={null} selectedOpId={null} statuses={{}} editable hasBody canUndo={false} canRedo={false} dirty={false} saveDisabledReason={null}
            onSelect={vi.fn()} onSuppress={vi.fn()} onRemove={vi.fn()} onAdd={vi.fn()} onUndo={vi.fn()} onRedo={vi.fn()} onSave={vi.fn()} onRevert={vi.fn()} surface={surface} />
        </I18nProvider>,
      );
    const off = tree(false);
    expect(screen.getByText('2 sections · ruled')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Loft/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Space sweep/ })).toBeNull();
    off.unmount();
    tree(true);
    expect(screen.getByRole('button', { name: /^Loft/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Space sweep/ })).toBeTruthy();
  });
});

/** WEB-F-003: one 40 × 30 face, no imported base, at Z = 0. */
const face: FaceOp = { id: 'F-01', type: 'face', mode: 'new', plane: 'XY', offset: 0, profile: { kind: 'rect', width: 40, length: 30 } };

describe('surface results in the part editor (RC-02)', () => {
  afterEach(() => localStorage.removeItem('partroute.lang'));

  it('names a saved face in Chinese, shows its parameters and moves it Z 0 -> 1 without asking for a solid', () => {
    localStorage.setItem('partroute.lang', 'zh');
    const store = open([face]);
    expect(document.querySelector('.ws-op-title')?.textContent).toBe('F-01 面');
    expect(document.body.textContent).not.toMatch(/ws\.op\.|请先添加一个实体|参数无效/);
    expect((screen.getByRole('textbox', { name: '宽（U）' }) as HTMLInputElement).value).toBe('40');
    type('沿法向偏移', '1');
    expect(store.getState().ops[0]).toMatchObject({ type: 'face', offset: 1, profile: { kind: 'rect', width: 40, length: 30 } });
    expect(store.getState().dirty).toBe(true);
    expect(validateOps(store.getState().ops, false, surfaceProfile())).toEqual({});
  });

  it('saves the moved face as a child of the revision it was loaded from', async () => {
    vi.mocked(createRevision).mockResolvedValue({ id: 'R-2' } as ModelRevision);
    const adapter = new SimpleEditorAdapter({ partId: 'P-1', canDesign: true });
    await adapter.loadModel({ id: 'R-1', base: null, ops: [face], next_op_id: 'F-02' } as unknown as ModelRevision);
    adapter.store.updateOp('F-01', (o) => ({ ...o, offset: 1 }) as FaceOp);
    await adapter.saveRevision('Z 0 -> 1');
    expect(vi.mocked(createRevision)).toHaveBeenCalledWith('P-1', { parent_id: 'R-1', base: null, ops: [{ ...face, offset: 1 }], note: 'Z 0 -> 1' });
    adapter.dispose();
  });

  it('shows the surface ops without a form read-only, named with the reason, and marks surface ops while the switch is off', () => {
    const fill: FillOp = { id: 'F-02', type: 'fill', mode: 'add', start: [0, 0, 0],
      boundary: [{ curve: { kind: 'line', to: [10, 0, 0] } }, { curve: { kind: 'line', to: [0, 10, 0] }, continuity: 'G1' }, { curve: { kind: 'line', to: [0, 0, 0] } }] };
    open([fill, face]);
    expect(screen.getByText('Fill surface: read-only in this editor')).toBeTruthy();
    expect(screen.getByText(/boundary chain of 3D curves with G0 \/ G1 continuity has no form here/)).toBeTruthy();
    expect(screen.getByText('3 boundary curves · 1 G1')).toBeTruthy();
    cleanup();
    open([face], undefined, false);
    expect(screen.getByText(/Surface results are switched off on this server/)).toBeTruthy();
  });

  it('edits a surface loft with the loft form (an ellipse section offered) and checks it with the loft rules', () => {
    const duct: SurfaceLoftOp = { id: 'F-01', type: 'surface_loft', mode: 'new', sections: [
      { plane: { origin: [0, 0, 0], normal: [0, 0, 1] }, profile: { kind: 'ellipse', a: 20, b: 10 } },
      { plane: { origin: [0, 0, 40], normal: [0, 0, 1] }, profile: { kind: 'circle', radius: 8 } }] };
    const store = open([duct]);
    const cur = () => store.getState().ops[0] as SurfaceLoftOp;
    expect(screen.queryByText(/read-only in this editor/)).toBeNull();
    const kinds = screen.getAllByRole('combobox', { name: 'Profile' }).map((s) => [...(s as HTMLSelectElement).options].map((o) => o.value));
    expect(kinds.every((k) => k.includes('ellipse'))).toBe(true);
    click('Add section');
    expect(cur().sections.map((s) => s.plane.origin?.[2])).toEqual([0, 40, 80]);
    select('Section pairing', 'ordered');
    expect(screen.getByText(/Ordered pairing: section 1 must be a sketch/)).toBeTruthy(); // the ellipse: no sketch to write
    expect(validateOps(store.getState().ops, false, surfaceProfile())['F-01']?.map((i) => `${i.field}:${i.key}`))
      .toEqual(['sections.0.profile:surf.v.orderedSketch', 'sections.1.profile:surf.v.orderedSketch', 'sections.2.profile:surf.v.orderedSketch']);
  });

  it('counts an earlier face as the first body: a box after it adds, and the face shows its plane axes', () => {
    const store = open([face, { id: 'F-02', type: 'box', mode: 'add', size: [10, 10, 10] }]);
    expect(screen.getByRole('textbox', { name: 'Profile origin U·X' })).toBeTruthy();
    act(() => store.selectOp('F-02'));
    const mode = screen.getByRole('combobox', { name: 'Boolean' }) as HTMLSelectElement;
    expect(mode.value).toBe('add');
    expect([...mode.options].map((o) => o.value)).toEqual(['add', 'subtract', 'intersect']);
    expect(screen.queryByText('The first body starts the model.')).toBeNull();
  });

  it("shows a solid revolve's reference direction and its error once the axis is turned parallel to it", () => {
    const store = open([{ ...defaultGeometryOp('revolve', 'F-01', ctx), angle: 90, ref_dir: [1, 0, 0] } as ModelOp]);
    expect(screen.queryByText('The reference direction must not be parallel to the axis')).toBeNull();
    type('Axis direction X', '1');
    type('Axis direction Z', '0');
    expect(store.getState().ops[0]).toMatchObject({ axis: [1, 0, 0], ref_dir: [1, 0, 0] });
    expect(screen.getByText('The reference direction must not be parallel to the axis')).toBeTruthy();
    type('Reference direction (v axis) Y', '1');
    type('Reference direction (v axis) X', '0');
    expect(screen.queryByText('The reference direction must not be parallel to the axis')).toBeNull();
  });

  it('offers creating face, surface extrude / revolve, sew and thicken only while surface_bodies is on', () => {
    const tree = (surfaceBodies: boolean) =>
      render(
        <I18nProvider>
          <FeatureTree ops={[{ ...face, offset: 1 }]} base={null} selectedOpId={null} statuses={{}} editable hasBody canUndo={false} canRedo={false} dirty={false} saveDisabledReason={null}
            onSelect={vi.fn()} onSuppress={vi.fn()} onRemove={vi.fn()} onAdd={vi.fn()} onUndo={vi.fn()} onRedo={vi.fn()} onSave={vi.fn()} onRevert={vi.fn()} surface surfaceBodies={surfaceBodies} />
        </I18nProvider>,
      );
    const off = tree(false);
    expect(screen.getByText('Rectangle 40×30 · XY +1')).toBeTruthy(); // a saved face is listed either way
    expect(screen.queryByRole('button', { name: /^Face/ })).toBeNull();
    off.unmount();
    tree(true);
    for (const name of ['Face', 'Surface extrude', 'Surface revolve', 'Sew', 'Thicken']) expect(screen.getByRole('button', { name: new RegExp(`^${name}`) })).toBeTruthy();
    for (const name of ['Surface loft', 'Fill surface', 'Remove faces']) expect(screen.queryByRole('button', { name: new RegExp(`^${name}`) })).toBeNull();
  });
});

