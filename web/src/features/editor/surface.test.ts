import { describe, expect, it } from 'vitest';
import type { FaceOp, LoftOp, ShellOp, SketchProfile, SpaceSweepOp } from '../../api/geometry';
import type { SurfaceProfile } from '../../api/surface';
import type { BoxOp, ModelOp, ModelRevision } from '../../api/types';
import { surfaceProfile } from '../../test/surfaceProfile';
import { addLoftSection, closedSketch, defaultGeometryOp, loopPolyline, moveLoftSection, removeLoftSection, usesSurface } from './geometry';
import { canonical, defaultOp, fieldFromLoc, makesBody, normalizeModes, OP_TYPES, SURFACE_EDIT_TYPES, SURFACE_SHAPE_TYPES, validateOps } from './ops';
import { EditorStore } from './store';

const profile = surfaceProfile();
const keys = (ops: ModelOp[], id: string, p: SurfaceProfile | null = profile) => (validateOps(ops, false, p)[id] ?? []).map((i) => `${i.field}:${i.key}`);
const ctx = { first: true, mode: 'new' as const, top: 0, bbox: null, lastBodyId: null, lastTargetId: null };

// An egg-like outline of two cubic Bezier halves (B02-style), closed on its start.
const egg: SketchProfile = {
  kind: 'sketch', start: [20, 0], holes: [],
  segments: [
    { kind: 'bezier', degree: 3, ctrl: [[20, 18], [-16, 18]], to: [-16, 0] },
    { kind: 'bezier', degree: 3, ctrl: [[-16, -18], [20, -18]], to: [20, 0] },
  ],
};

describe('surface constructs in the op list', () => {
  it('permits bounded basic outlines with surface modeling off while retaining curve and native ordered restrictions', () => {
    const off = surfaceProfile(false);
    const base = defaultGeometryOp('loft', 'F-01', ctx) as LoftOp;
    for (const shape of [{ kind: 'circle', radius: 7 }, { kind: 'rect', width: 14, length: 9 },
      { kind: 'polygon', points: [[-7, -4], [7, -4], [0, 5]] }] as LoftOp['sections'][number]['profile'][]) {
      const bounded: LoftOp = { ...base, interpolation: 'bounded_c1', sections: base.sections.map((s) => ({ ...s, profile: shape })) };
      expect(usesSurface(bounded)).toBe(false);
      expect(keys([bounded], bounded.id, off)).toEqual([]);
      expect(keys([{ ...bounded, pairing: 'ordered' }], bounded.id, off)).toEqual([]);
      expect(keys([{ ...bounded, ruled: true }], bounded.id, off)).toEqual(['ruled:surf.v.boundedRuled']);
    }
    const curved: LoftOp = { ...base, interpolation: 'bounded_c1', sections: base.sections.map((s) => ({ ...s, profile: egg })) };
    expect(usesSurface(curved)).toBe(true);
    expect(keys([curved], curved.id, off)).toContain(':surf.v.disabled');
    const native: LoftOp = { ...base, pairing: 'ordered', sections: base.sections.map((s) => ({ ...s, profile: closedSketch(s.profile) })) };
    expect(usesSurface(native)).toBe(true);
    expect(keys([native], native.id, off)).toContain(':surf.v.disabled');
    // a curve anywhere, as the server walks it: a face's outline too
    const eggFace: FaceOp = { id: 'F-01', type: 'face', mode: 'new', plane: 'XY', profile: egg };
    expect(keys([eggFace], 'F-01', off)).toContain(':surf.v.disabled');
    expect(keys([{ ...eggFace, profile: { kind: 'rect', width: 40, length: 30 } }], 'F-01', off)).not.toContain(':surf.v.disabled');
  });

  it('preserves intrinsic sketch closure checks without rejecting different profile labels for compatible wires', () => {
    const base = defaultGeometryOp('loft', 'F-01', ctx) as LoftOp;
    const bounded: LoftOp = { ...base, interpolation: 'bounded_c1' };
    const compatible: LoftOp = { ...bounded, sections: [base.sections[0], { ...base.sections[1], profile: {
      kind: 'polygon', points: [[-8, -6], [8, -6], [8, 6], [-8, 6]],
    } }] };
    expect(keys([compatible], compatible.id)).toEqual([]);
    const implicit: SketchProfile = { kind: 'sketch', start: [0, 0], segments: [
      { kind: 'line', to: [10, 0] }, { kind: 'line', to: [10, 5] }, { kind: 'line', to: [0, 5] },
    ] };
    const open: LoftOp = { ...bounded, sections: base.sections.map((s) => ({ ...s, profile: implicit })) };
    expect(keys([open], open.id)).toEqual(['sections.0.profile.segments.2.to:surf.v.closure', 'sections.1.profile.segments.2.to:surf.v.closure']);
    const oldProfile = { ...profile, loft: { ...profile.loft, interpolation: ['native'] } };
    expect(keys([bounded], bounded.id, oldProfile)).toContain('interpolation:surf.v.interpolation');
  });

  it('requires a curved outline to end on its start, and an ordered loft to pair closed sketches of equal segment count', () => {
    const extrude: ModelOp = { id: 'F-01', type: 'extrude', mode: 'new', profile: egg, plane: 'XY', height: 10 };
    expect(keys([extrude], 'F-01')).toEqual([]);
    const open = { ...egg, segments: [egg.segments[0], { ...egg.segments[1], to: [19, 0] }] } as SketchProfile;
    expect(keys([{ ...extrude, profile: open }], 'F-01')).toEqual(['profile.segments.1.to:surf.v.closure']);

    const loft = defaultGeometryOp('loft', 'F-01', ctx) as LoftOp;
    expect(keys([loft], 'F-01')).toEqual([]);
    const ordered: LoftOp = { ...loft, pairing: 'ordered' };
    expect(keys([ordered], 'F-01')).toEqual(['sections.0.profile:surf.v.orderedSketch', 'sections.1.profile:surf.v.orderedSketch']);
    // written as closed sketches: a rect's 4 lines pair with a circle's 4 quarter arcs from the same 225° direction
    const closed: LoftOp = { ...ordered, sections: ordered.sections.map((s) => ({ ...s, profile: closedSketch(s.profile) })) };
    expect(keys([closed], 'F-01')).toEqual([]);
    expect(closed.sections.map((s) => (s.profile as SketchProfile).start)).toEqual([[-20, -15], [-8.485, -8.485]]);
    const three: LoftOp = { ...closed, sections: [...closed.sections, { ...closed.sections[0], profile: egg }] };
    expect(keys([three], 'F-01')).toContain('sections.2.profile:surf.v.orderedCount');
    // a curved outline 0.5 mm short of its start gets no straight closer, written or drawn (surf.v.closure keeps naming it);
    // a loop of lines and arcs is closed by its implicit line
    const short = { ...egg, segments: [egg.segments[0], { ...egg.segments[1], to: [19.5, 0] }] } as SketchProfile;
    expect(closedSketch(short)).toBe(short);
    expect(loopPolyline(short, 0.01).at(-1)).toEqual([19.5, 0]);
    expect(loopPolyline(open, 0.01).at(-1)).toEqual([19, 0]);
    expect(loopPolyline({ start: [0, 0], segments: [{ kind: 'line', to: [10, 0] }, { kind: 'line', to: [10, 5] }] }, 0.01).at(-1)).toEqual([0, 0]);
    // a line / arc section of an ordered loft must also be closed explicitly
    const implicit: LoftOp = { ...closed, sections: [closed.sections[0], { ...closed.sections[0], plane: closed.sections[1].plane, profile: { kind: 'sketch', start: [-20, -15],
      segments: [{ kind: 'line', to: [20, -15] }, { kind: 'line', to: [20, 15] }, { kind: 'line', to: [-20, 15] }, { kind: 'line', to: [-20, -16] }] } }] };
    expect(keys([implicit], 'F-01')).toEqual(['sections.1.profile.segments.3.to:surf.v.closure']);
    // section count from the profile
    const many = Array.from({ length: 17 }, (_, i) => ({ ...loft.sections[0], plane: { ...loft.sections[0].plane, origin: [0, 0, i * 10] as [number, number, number] } }));
    expect(keys([{ ...loft, sections: many }], 'F-01')).toEqual(['sections:surf.v.loftSections']);
  });

  it('checks a space path: the G01-like default is valid; a corner, a fixed direction near the tangent and an x_dir along the start are named', () => {
    const g01 = defaultGeometryOp('space_sweep', 'F-01', ctx) as SpaceSweepOp;
    expect(g01.path.segments[0]).toEqual({ kind: 'bezier', degree: 3, ctrl: [[0, 100, 0], [100, 100, 30]], to: [100, 0, 30] });
    expect(keys([g01], 'F-01')).toEqual([]);
    const corner: SpaceSweepOp = { ...g01, path: { ...g01.path, segments: [...g01.path.segments, { kind: 'line', to: [100, 0, 60] }] } };
    expect(keys([corner], 'F-01')).toEqual(['path.segments.1:surf.v.pathTangent']);
    // the path ends running along −Y at (100, 0, 30): a line continuing along −Y is tangent
    const smooth: SpaceSweepOp = { ...g01, path: { ...g01.path, segments: [...g01.path.segments, { kind: 'line', to: [100, -20, 30] }] } };
    expect(keys([smooth], 'F-01')).toEqual([]);
    expect(keys([{ ...g01, frame: 'fixed', x_dir: [0, 0, 1] }], 'F-01')).toEqual([]);
    // mid-path the tangent is (50, 0, 15): a fixed direction there is the tangent itself
    expect(keys([{ ...g01, frame: 'fixed', x_dir: [1, 0, 0] }], 'F-01')).toEqual([]);
    expect(keys([{ ...g01, frame: 'fixed', x_dir: [50, 0, 15] }], 'F-01')).toEqual(['x_dir:surf.v.fixedAngle']);
    expect(keys([{ ...g01, x_dir: [0, 2, 0] }], 'F-01')).toEqual(['x_dir:surf.v.xdirAlong']);
    // the parallel frame keeps the same fixed_min_angle_deg from the start tangent (+Y) as the server; twist within its range
    expect(keys([{ ...g01, x_dir: [0.05, 1, 0], twist: 4000 }], 'F-01')).toEqual(['x_dir:surf.v.xdirAlong', 'twist:surf.v.twist']);
    expect(keys([{ ...g01, x_dir: [0.1, 1, 0], twist: -3600 }], 'F-01')).toEqual([]);
    // the section is one outline: no ring, no inner loop
    expect(keys([{ ...g01, profile: { kind: 'ring', outer_radius: 4, inner_radius: 2 } }], 'F-01')).toEqual(['profile:surf.v.sweepHoles']);
    const holed: SketchProfile = { ...egg, holes: [{ start: [1, 0], segments: [{ kind: 'arc', to: [1, 0], center: [0, 0], ccw: true }] }] };
    expect(keys([{ ...g01, profile: holed }], 'F-01')).toEqual(['profile:surf.v.sweepHoles']);
    const tooMany: SpaceSweepOp = { ...g01, path: { start: [0, 0, 0], segments: Array.from({ length: 17 }, (_, i) => ({ kind: 'line' as const, to: [0, i + 1, 0] as [number, number, number] })) } };
    expect(keys([tooMany], 'F-01')).toEqual(['path:surf.v.pathSegments']);
  });

  it('marks surface constructs when the server switched them off; without a profile only the mathematics is checked', () => {
    const g01 = defaultGeometryOp('space_sweep', 'F-01', ctx) as SpaceSweepOp;
    const box: BoxOp = { id: 'F-02', type: 'box', mode: 'add', size: [10, 10, 10] };
    const shell: ShellOp = { id: 'F-03', type: 'shell', thickness: 2, open_faces: [[0, 0, 1]], face_thickness: [{ normal: [0, 0, -1], thickness: 3 }] };
    const off = surfaceProfile(false);
    expect(validateOps([g01, box, shell], false, off)).toEqual({ 'F-01': [{ field: '', key: 'surf.v.disabled' }], 'F-03': [{ field: '', key: 'surf.v.disabled' }] });
    expect(validateOps([g01, box, { ...shell, face_thickness: undefined }], false, off)).toEqual({ 'F-01': [{ field: '', key: 'surf.v.disabled' }] });
    expect(validateOps([g01, box, shell], false, null)).toEqual({});
    // an x_dir along the start tangent (+Y) gives no u axis: mathematics; 2.9° from it only breaks the profile's limit
    expect(keys([{ ...g01, x_dir: [0, 2, 0] }], 'F-01', null)).toEqual(['x_dir:surf.v.xdirTangent']);
    expect(keys([{ ...g01, x_dir: [0.05, 1, 0] }], 'F-01', null)).toEqual([]);
  });

  it('adds a moved copy, reorders and removes loft sections; the store undoes and redoes each step', () => {
    const loft = defaultGeometryOp('loft', 'F-01', ctx) as LoftOp;
    const store = new EditorStore();
    store.load({ id: 'R-1', base: null, ops: [loft], next_op_id: 'F-02' } as unknown as ModelRevision);
    const sections = () => (store.getState().ops[0] as LoftOp).sections;
    const z = () => sections().map((s) => s.plane.origin?.[2]);
    store.updateOp('F-01', (o) => addLoftSection(o as LoftOp));
    expect(z()).toEqual([0, 30, 60]);
    expect(sections()[2].profile).toEqual(sections()[1].profile);
    store.updateOp('F-01', (o) => moveLoftSection(o as LoftOp, 2, -1));
    expect(z()).toEqual([0, 60, 30]); // the user's order, not re-sorted
    store.updateOp('F-01', (o) => removeLoftSection(o as LoftOp, 0));
    expect(z()).toEqual([60, 30]);
    // now running against its +Z normals (top down): the next section continues downwards, it never folds back
    expect(addLoftSection(store.getState().ops[0] as LoftOp).sections.map((s) => s.plane.origin?.[2])).toEqual([60, 30, 0]);
    store.undo();
    expect(z()).toEqual([0, 60, 30]);
    store.undo();
    expect(z()).toEqual([0, 30, 60]);
    store.undo();
    expect(store.getState().ops[0]).toEqual(loft);
    expect(store.getState().dirty).toBe(false);
    store.redo();
    store.redo();
    expect(z()).toEqual([0, 60, 30]);
    // automatic pairing is the field left out: a loft saved before pairing existed is unchanged
    expect(canonical(loft)).not.toContain('pairing');
  });

  it('maps server error locations to editor fields by walking the op', () => {
    const loft: LoftOp = { ...(defaultGeometryOp('loft', 'F-07', ctx) as LoftOp), pairing: 'ordered' };
    loft.sections[1] = { ...loft.sections[1], profile: { kind: 'sketch', start: [0, 0], segments: [{ kind: 'bspline', degree: 3, ctrl: [[1, 1], [2, 1]], to: [0, 0], knots: [0, 1] }] } };
    const ops: ModelOp[] = [{ id: 'F-06', type: 'box', size: [1, 1, 1] }, loft];
    expect(fieldFromLoc('ops.1.loft.sections.1.profile.sketch.segments.0.bspline.knots', ops)).toEqual({ opId: 'F-07', field: 'sections.1.profile.segments.0.knots' });
    expect(fieldFromLoc('ops.1.loft.sections.0.plane.origin.2', ops)).toEqual({ opId: 'F-07', field: 'sections.0.plane.origin.2' });
    expect(fieldFromLoc('ops.0.extrude.plane.Workplane.origin', [{ id: 'F-06', type: 'extrude', profile: { kind: 'circle', radius: 1 }, plane: { origin: [0, 0, 0] }, height: 1 }]))
      .toEqual({ opId: 'F-06', field: 'plane.origin' });
    expect(fieldFromLoc('ops.1.loft', ops)).toEqual({ opId: 'F-07', field: '' });
    expect(fieldFromLoc('ops.1.loft.function-after[_check(), LoftOp].sections', ops)).toEqual({ opId: 'F-07', field: 'sections' });
    expect(fieldFromLoc('base.blob_sha256', ops)).toBeNull();
    // the server's own shapes: a space sweep rule at its field's loc (space_path.FieldError), the shell's model validator
    // at the op naming its row first
    const sweep = [defaultGeometryOp('space_sweep', 'F-02', ctx), { id: 'F-03', type: 'shell', thickness: 2, open_faces: [[0, 0, 1]], face_thickness: [{ normal: [0, 0, 1], thickness: 3 }] }] as ModelOp[];
    const at = (loc: string, msg: string) => fieldFromLoc(loc, sweep, msg)?.field;
    expect(at('ops.0.space_sweep.x_dir', "Value error, x_dir (0.05, 1, 0) is parallel to the path's start tangent (0, 1, 0) (within 5°): it gives no u axis; pick a direction across the path")).toBe('x_dir');
    expect(at('ops.0.space_sweep.twist', 'Value error, twist must be a finite angle of at most 3600 degrees either way')).toBe('twist');
    expect(at('ops.0.space_sweep.path.segments.0.knots', 'Value error, path segment 1 (bspline): knots: the end knot 1 repeats 4 times; a clamped degree 2 B-spline repeats each end knot exactly 3 times (degree + 1)')).toBe('path.segments.0.knots');
    expect(at('ops.0.space_sweep.profile', 'Value error, space sweep section: one closed outline without inner loops (hollow the body with shell)')).toBe('profile');
    expect(at('ops.1.shell', 'Value error, face_thickness[0]: the faces facing [0.0, 0.0, 1.0] are open (open_faces); an open face has no wall')).toBe('face_thickness.0');
  });
});

/** WEB-F-003: one 40 × 30 face, no imported base, at Z = 0. */
const face: FaceOp = { id: 'F-01', type: 'face', mode: 'new', plane: 'XY', offset: 0, profile: { kind: 'rect', width: 40, length: 30 } };

describe('the surface ops support contract (RC-02)', () => {
  it('classifies the 8 surface ops as the server does: a legal open face needs no solid first', () => {
    expect([...SURFACE_SHAPE_TYPES, ...SURFACE_EDIT_TYPES].every((t) => OP_TYPES.includes(t))).toBe(true);
    expect(validateOps([face], false, profile)).toEqual({});
    expect(validateOps([{ ...face, offset: 1 }], false, profile)).toEqual({});
    expect(makesBody(face)).toBe(true);
    // a shape after a body adds to it, the first one is "new"; an edit needs an earlier body
    const box: BoxOp = { id: 'F-01', type: 'box', mode: 'new', size: [10, 10, 10] };
    expect((normalizeModes([box, { ...face, id: 'F-02' }], false)[1] as FaceOp).mode).toBe('add');
    expect((normalizeModes([{ ...face, mode: 'add' }], false)[0] as FaceOp).mode).toBe('new');
    const thicken: ModelOp = { id: 'F-02', type: 'thicken', thickness: 2 };
    expect(validateOps([face, thicken], false, profile)).toEqual({});
    expect(keys([{ ...thicken, id: 'F-01' }], 'F-01')).toEqual([':ws.v.needsBody']);
    // sew joins every loose face: targets, when listed, name exactly the earlier face ops
    const sew: ModelOp = { id: 'F-03', type: 'sew', tolerance: 0.01, targets: ['F-01'] };
    expect(validateOps([face, { ...face, id: 'F-02', mode: 'add' }, sew], false, profile)['F-03']).toEqual([
      { field: 'targets', key: 'surf.v.sewTargets', vars: { faces: 'F-01, F-02' } }]);
    expect(validateOps([face, { ...sew, targets: null }], false, profile)).toEqual({});
    // the forms' create defaults are valid as they come
    for (const type of ['face', 'surface_extrude', 'surface_revolve'] as const) expect(validateOps([defaultOp(type, 'F-01', { hasBase: false, bodies: 0 })], false, profile)).toEqual({});
    for (const type of ['sew', 'thicken'] as const) expect(validateOps([face, defaultOp(type, 'F-02', { hasBase: false, bodies: 1 })], false, profile)).toEqual({});
  });

  it('blocks illegal surface parameters on the op and field, and marks every surface op while surface_bodies is off', () => {
    expect(keys([{ ...face, profile: { kind: 'rect', width: 0, length: 30 } }], 'F-01')).toContain('profile.width:ws.v.range');
    const patch = { kind: 'sphere' as const, plane: { origin: [0, 0, 0] as [number, number, number] }, radius: 5, span: [0, 90] as [number, number] };
    expect(keys([{ ...face, patch }], 'F-01')).toEqual(['profile:surf.v.faceSource']);
    expect(keys([{ ...face, profile: null }], 'F-01')).toEqual(['profile:surf.v.faceSource']);
    // a ring is no wire (the type says so too): what an older client or a hand-written list could still post
    const strip = { id: 'F-01', type: 'surface_extrude', mode: 'new', height: 0, profile: { kind: 'ring', outer_radius: 4, inner_radius: 2 } } as unknown as ModelOp;
    expect(keys([strip], 'F-01')).toEqual(['height:ws.v.range', 'profile:surf.v.wireHoles']);
    const dome = defaultOp('surface_revolve', 'F-01', { hasBase: false, bodies: 0 });
    expect(keys([{ ...dome, angle: 0, ref_dir: [0, 0, 2] } as ModelOp], 'F-01')).toEqual(['angle:geo.v.angle', 'ref_dir:surf.v.refDir']);
    // one revolve frame check and one placement check for the solid and the surface ops alike
    expect(keys([{ ...defaultGeometryOp('revolve', 'F-01', ctx), ref_dir: [0, 0, 2] } as ModelOp], 'F-01')).toEqual(['ref_dir:surf.v.refDir']);
    for (const op of [{ ...face, plane: { ref: 'F-02.top' } }, { id: 'F-01', type: 'extrude', mode: 'new', profile: face.profile, plane: { ref: 'F-02.top' }, height: 5 }] as ModelOp[])
      expect(keys([op], 'F-01')).toEqual(['plane:geo.v.datumRef']);
    expect(keys([face, { id: 'F-02', type: 'sew', tolerance: 0 }], 'F-02')).toEqual(['tolerance:surf.v.sewTolerance']);
    // off: shown and readable, never savable; a solid op beside it is not marked
    const box: BoxOp = { id: 'F-02', type: 'box', mode: 'add', size: [10, 10, 10] };
    expect(validateOps([face, box, { id: 'F-03', type: 'fill', start: [0, 0, 0], boundary: [] }], false, profile, false)).toEqual({
      'F-01': [{ field: '', key: 'surf.v.bodiesDisabled' }], 'F-03': [{ field: '', key: 'surf.v.bodiesDisabled' }] });
  });
});

