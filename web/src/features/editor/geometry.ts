// Pure helpers for the W3 geometry-library ops and the surface profile constructs (mirror of server/app/cad/sketch.py,
// space_path.py and the ops in ops.py): planes, sketches with curves, lofts, space sweeps, defaults and early
// client-side validation. Surface limits come from the profile (api/surface.ts), never from copied numbers; without it
// only the rules that are mathematics are checked. The server stays the authority (preview / save re-validate and the
// kernel builds). Units mm and degrees, world +Z up.

import type { BentPlateOp, CurveSegment, CutOp, DatumRef, FaceOp, LineArcSegment, LoftOp, LoftSection, PathSpec, PatternOp, PlaneSpec, RevolveOp,
  SewOp, ShellOp, SketchLoop, SketchProfile, SpaceSweepOp, SurfaceExtrudeOp, SurfaceLoftOp, SurfaceRevolveOp, SweepOp, TemplateParamSpec, ThickenOp,
  Workplane } from '../../api/geometry';
import type { SurfaceProfile } from '../../api/surface';
import type { ModelOp, ModelOpType, Vec2, Vec3 } from '../../api/types';
import type { MessageKey } from '../../i18n/en';
import { closureGap, curveIssues, endTangents, flatten, sampleTangents, segmentCurve } from './curves';

type Push = (field: string, key: MessageKey, vars?: Record<string, string | number>) => void;
type Check = (field: string, v: unknown) => void;

const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const r3 = (v: number) => Math.round(v * 1000) / 1000 + 0;

// ─── planes ─────────────────────────────────────────────────────────────────

export const isNamedPlane = (p: PlaneSpec | undefined | null): p is 'XY' | 'XZ' | 'YZ' => p === 'XY' || p === 'XZ' || p === 'YZ';
export const isDatumRef = (p: PlaneSpec | undefined | null): p is DatumRef => !!p && typeof p === 'object' && 'ref' in p;
export const isWorkplane = (p: PlaneSpec | undefined | null): p is Workplane => !!p && typeof p === 'object' && !('ref' in p);

/** Two non-zero directions facing the same way (the server's rule for shell faces: unit vectors within 1e-6). */
export function sameFacing(a: readonly number[], b: readonly number[]): boolean {
  const la = Math.hypot(...a);
  const lb = Math.hypot(...b);
  return la > 1e-9 && lb > 1e-9 && a.reduce((s, x, i) => s + x * b[i], 0) / (la * lb) >= 1 - 1e-6;
}

/** build123d named planes: XY (u X, v Y, n +Z), XZ (u X, v Z, n −Y), YZ (u Y, v Z, n +X). */
export const NAMED_FRAMES: Record<'XY' | 'XZ' | 'YZ', { x: Vec3; y: Vec3; z: Vec3 }> = {
  XY: { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] },
  XZ: { x: [1, 0, 0], y: [0, 0, 1], z: [0, -1, 0] },
  YZ: { x: [0, 1, 0], y: [0, 0, 1], z: [1, 0, 0] },
};

export function planeToWorkplane(name: 'XY' | 'XZ' | 'YZ', origin: Vec3 = [0, 0, 0]): Workplane {
  const f = NAMED_FRAMES[name];
  return { origin, normal: f.z, x_dir: f.x };
}

/** The plane moved by a world vector (a datum plane cannot move by itself: null). */
export function translatePlane(p: PlaneSpec, d: Vec3): PlaneSpec | null {
  if (isDatumRef(p)) return null;
  const wp = isNamedPlane(p) ? planeToWorkplane(p) : p;
  const o = wp.origin ?? [0, 0, 0];
  return { ...wp, origin: [r3(o[0] + d[0]), r3(o[1] + d[1]), r3(o[2] + d[2])] };
}

export function planeText(p: PlaneSpec | undefined | null): string {
  if (!p || isNamedPlane(p)) return p ?? 'XY';
  if (isDatumRef(p)) return `${p.ref}${p.offset ? ` ${p.offset > 0 ? '+' : ''}${p.offset}` : ''}${p.flip ? ' ⇅' : ''}`;
  const n = p.normal ?? [0, 0, 1];
  return `⊥(${n.map((c) => r3(c)).join(', ')})`;
}

// ─── sketches ───────────────────────────────────────────────────────────────

const dist = (a: readonly number[], b: readonly number[]) => Math.hypot(a[0] - b[0], a[1] - b[1]);

export const isCurve = (s: { kind: string }): s is CurveSegment<Vec2> | CurveSegment<Vec3> => s.kind === 'bezier' || s.kind === 'bspline';

export function sketchSummary(p: SketchProfile): { segments: number; arcs: number; curves: number; holes: number } {
  return { segments: p.segments.length, arcs: p.segments.filter((s) => s.kind === 'arc').length, curves: p.segments.filter(isCurve).length, holes: p.holes?.length ?? 0 };
}

/** A closed loop of lines and arcs is closed by an implicit straight line; a loop with a curve never is (it must end on
 * its start: a silent straight closer would change a free-form outline). */
export const closesImplicitly = (loop: SketchLoop): boolean => !loop.segments.some(isCurve);

export interface LoopCheck {
  /** false for an open path (no closing rule) */
  closed?: boolean;
  /** limits of the curves and the closure distance */
  surface?: SurfaceProfile | null;
  /** the loop must end on its start even without a curve (sections of an ordered loft) */
  explicitClose?: boolean;
}

/** Per-segment problems of a loop / path (zero length, arc ends off one circle, curve data); a closed loop with a curve
 * (or `explicitClose`) must end on its start: no line is added to close it. */
export function validateLoop(loop: SketchLoop, field: string, push: Push, { closed = true, surface = null, explicitClose = false }: LoopCheck = {}) {
  if (!loop.segments.length) {
    push(field, 'geo.v.segments');
    return;
  }
  if (!loop.start.every(finite)) push(`${field}.start`, 'ws.v.number');
  let cur: Vec2 = loop.start;
  loop.segments.forEach((s, i) => {
    const f = `${field}.segments.${i}`;
    if (isCurve(s)) {
      for (const c of curveIssues(cur, s, surface)) push(c.field ? `${f}.${c.field}` : f, c.key, { n: i + 1, ...c.vars });
      cur = s.to;
      return;
    }
    if (!s.to.every(finite) || (s.kind === 'arc' && !s.center.every(finite))) {
      push(f, 'ws.v.number');
      return;
    }
    if (s.kind === 'line' && dist(cur, s.to) < 1e-6) push(f, 'geo.v.zeroSegment', { n: i + 1 });
    if (s.kind === 'arc') {
      const r0 = dist(cur, s.center);
      const r1 = dist(s.to, s.center);
      if (r0 < 1e-3) push(f, 'geo.v.zeroSegment', { n: i + 1 });
      else if (Math.abs(r0 - r1) > Math.max(1e-3, 1e-4 * r0)) push(f, 'geo.v.arcRadius', { n: i + 1, r0: r3(r0), r1: r3(r1) });
      else if (dist(cur, s.to) < 1e-6 && (!closed || loop.segments.length !== 1)) push(f, 'geo.v.fullCircle', { n: i + 1 });
    }
    cur = s.to;
  });
  if (closed && surface && (explicitClose || !closesImplicitly(loop))) {
    const gap = closureGap(loop.start, loop.segments);
    if (gap > surface.curves.closure_mm) push(`${field}.segments.${loop.segments.length - 1}.to`, 'surf.v.closure', { gap: r3(gap) });
  }
}

export function validateSketch(p: SketchProfile, field: string, push: Push, check: Omit<LoopCheck, 'closed'> = {}) {
  validateLoop(p, field, push, check);
  (p.holes ?? []).forEach((h, i) => validateLoop(h, `${field}.holes.${i}`, push, check));
}

/** Unit tangent at the start (t = 0) / end (t = 1) of a segment starting at `from`. */
function tangent(from: Vec2, s: LineArcSegment, t: 0 | 1): Vec2 {
  if (s.kind === 'line') {
    const l = dist(from, s.to) || 1;
    return [(s.to[0] - from[0]) / l, (s.to[1] - from[1]) / l];
  }
  const p = t === 0 ? from : s.to;
  const rx = p[0] - s.center[0];
  const ry = p[1] - s.center[1];
  const r = Math.hypot(rx, ry) || 1;
  const sgn = s.ccw === false ? -1 : 1;
  return [(-ry / r) * sgn, (rx / r) * sgn];
}

export function validatePath(path: PathSpec, field: string, push: Push) {
  validateLoop(path, field, push, { closed: false });
  let cur = path.start;
  for (let i = 0; i + 1 < path.segments.length; i++) {
    const a = tangent(cur, path.segments[i], 1);
    const next = path.segments[i].to;
    const b = tangent(next, path.segments[i + 1], 0);
    if (a[0] * b[0] + a[1] * b[1] < Math.cos((0.05 * Math.PI) / 180)) push(`${field}.segments.${i + 1}`, 'geo.v.tangent', { n: i + 1 });
    cur = next;
  }
}

export const lineSeg = (to: Vec2): LineArcSegment => ({ kind: 'line', to });

/** An arc from `from` to `to` through the given bulge side: centre on the perpendicular bisector at radius r. */
export function arcSeg(from: Vec2, to: Vec2, radius: number, ccw: boolean): LineArcSegment {
  const mx = (from[0] + to[0]) / 2;
  const my = (from[1] + to[1]) / 2;
  const half = dist(from, to) / 2;
  const h = Math.sqrt(Math.max(0, radius * radius - half * half));
  const ux = (to[0] - from[0]) / (2 * half || 1);
  const uy = (to[1] - from[1]) / (2 * half || 1);
  const side = ccw ? 1 : -1; // centre to the left of travel for a counter-clockwise (short) arc
  return { kind: 'arc', to, center: [r3(mx - uy * h * side), r3(my + ux * h * side)], ccw };
}

// ─── defaults ───────────────────────────────────────────────────────────────

export interface GeometryDefaultContext {
  first: boolean;
  mode: 'new' | 'add';
  top: number;
  bbox: { min: number[]; max: number[] } | null;
  lastBodyId: string | null;
  lastTargetId: string | null;
}

export function defaultGeometryOp(type: ModelOpType, id: string, ctx: GeometryDefaultContext): ModelOp {
  const z = ctx.first ? 0 : ctx.top;
  switch (type) {
    case 'revolve':
      return {
        id, type, mode: ctx.mode, at: [0, 0, z], axis: [0, 0, 1], angle: 360, rotate: [0, 0, 0],
        profile: { kind: 'sketch', start: [0, 6], segments: [lineSeg([20, 6]), lineSeg([20, 12]), lineSeg([0, 12])], holes: [] },
      } satisfies RevolveOp;
    case 'sweep':
      return {
        id, type, mode: ctx.mode, rotate: [0, 0, 0], profile: { kind: 'circle', radius: 3 },
        plane: ctx.first ? 'XY' : planeToWorkplane('XY', [0, 0, r3(z + 3)]),
        path: { start: [0, 0], segments: [lineSeg([30, 0]), { kind: 'arc', to: [40, 10], center: [30, 10], ccw: true }, lineSeg([40, 40])] },
      } satisfies SweepOp;
    case 'bent_plate':
      return {
        id, type, mode: ctx.mode, rotate: [0, 0, 0], thickness: 3, width: 30, legs: [40, 30], bends: [90], inner_radius: 2,
        leg_length: 'outside', plane: { origin: [40, -15, z], normal: [0, 1, 0], x_dir: [-1, 0, 0] },
      } satisfies BentPlateOp;
    case 'cut':
      return { id, type, profile: { kind: 'rect', width: 20, length: 10, corner_radius: 0 }, plane: planeToWorkplane('XY', [0, 0, ctx.top]), depth: 5 } satisfies CutOp;
    case 'shell':
      return { id, type, thickness: 2, open_faces: [[0, 0, 1]] } satisfies ShellOp;
    case 'pattern':
      return { id, type, target: ctx.lastTargetId ?? '', layout: { kind: 'linear', direction: [1, 0, 0], spacing: 20, count: 3 } } satisfies PatternOp;
    case 'loft': {
      const plane = (dz: number): Workplane => ({ origin: [0, 0, r3(z + dz)], normal: [0, 0, 1], x_dir: [1, 0, 0] });
      return {
        id, type, mode: ctx.mode, rotate: [0, 0, 0], ruled: false,
        sections: [{ plane: plane(0), profile: { kind: 'rect', width: 40, length: 30, corner_radius: 0 } }, { plane: plane(30), profile: { kind: 'circle', radius: 12 } }],
      } satisfies LoftOp;
    }
    case 'space_sweep':
      // a handle-like cubic path (the G01 sample's control points) with a round section
      return {
        id, type, mode: ctx.mode, rotate: [0, 0, 0], profile: { kind: 'circle', radius: 3 }, frame: 'parallel', x_dir: [1, 0, 0], twist: 0,
        path: { start: [0, 0, z], segments: [{ kind: 'bezier', degree: 3, ctrl: [[0, 100, z], [100, 100, r3(z + 30)]], to: [100, 0, r3(z + 30)] }] },
      } satisfies SpaceSweepOp;
    // surface results (the ops the add menu offers): the WEB-F-003 40 × 30 face, an open half-tube strip, a dome
    case 'face':
      return { id, type, mode: ctx.mode, profile: { kind: 'rect', width: 40, length: 30, corner_radius: 0 }, plane: 'XY', offset: z, at: [0, 0], rotate_profile: 0 } satisfies FaceOp;
    case 'surface_extrude':
      return { id, type, mode: ctx.mode, profile: { kind: 'curve', start: [-20, 0], segments: [{ kind: 'arc', to: [20, 0], center: [0, 0], ccw: false }] },
        plane: 'XY', offset: z, at: [0, 0], height: 30, rotate_profile: 0 } satisfies SurfaceExtrudeOp;
    case 'surface_revolve':
      return { id, type, mode: ctx.mode, profile: { kind: 'curve', start: [0, 20], segments: [{ kind: 'arc', to: [20, 0], center: [0, 0], ccw: false }] },
        at: [0, 0, z], axis: [0, 0, 1], angle: 360 } satisfies SurfaceRevolveOp;
    case 'sew':
      return { id, type, tolerance: 0.01, solidify: false } satisfies SewOp;
    case 'thicken':
      return { id, type, thickness: 2, side: 'normal', join: 'arc' } satisfies ThickenOp;
    default:
      throw new Error(`no default for ${type}`);
  }
}

// ─── validation ─────────────────────────────────────────────────────────────

/** server PATTERN_TARGET_TYPES: the bodies (ops.ts BODY_TYPES) plus hole and cut. */
export const PATTERN_TARGETS: ReadonlySet<string> = new Set(['box', 'cylinder', 'extrude', 'revolve', 'sweep', 'bent_plate', 'coil', 'loft', 'space_sweep', 'hole', 'cut']);

export function validatePlane(p: PlaneSpec | undefined, earlier: Set<string>, push: Push, num: Check, field = 'plane') {
  if (!p || isNamedPlane(p)) return;
  if (isDatumRef(p)) {
    const op = p.ref.split('.')[0];
    if (p.ref !== 'origin' && (!/^F-\d{2,}\.[A-Za-z0-9_.[\]]+$/.test(p.ref) || !earlier.has(op))) push(field, 'geo.v.datumRef', { ref: p.ref });
    num(`${field}.offset`, p.offset ?? 0);
    return;
  }
  const n = p.normal ?? [0, 0, 1];
  if (!n.every(finite) || Math.hypot(...n) < 1e-9) push(`${field}.normal`, 'ws.v.zeroVector');
  (p.origin ?? [0, 0, 0]).forEach((c, i) => num(`${field}.origin.${i}`, c));
}

/** The frame rules a revolve and a surface revolve share (server RevolveOp / SurfaceRevolveOp): the outline at v ≥ 0,
 * 0 < angle ≤ 360°, a finite base point, a non-zero axis and a reference direction neither zero nor parallel to it. */
export function validateRevolve(op: RevolveOp | SurfaceRevolveOp, push: Push, num: Check) {
  if ([op.profile.start, ...op.profile.segments.map((s) => s.to)].some((q) => finite(q[1]) && q[1] < -1e-9)) push('profile', 'geo.v.radial');
  const a = op.angle ?? 360;
  if (!finite(a) || a <= 0 || a > 360) push('angle', 'geo.v.angle');
  (op.at ?? [0, 0, 0]).forEach((c, i) => num(`at.${i}`, c));
  const ax = op.axis ?? [0, 0, 1];
  if (!ax.every(finite) || Math.hypot(...ax) < 1e-9) push('axis', 'ws.v.zeroVector');
  const rd = op.ref_dir;
  if (rd && (!rd.every(finite) || Math.hypot(...rd) < 1e-9)) push('ref_dir', 'ws.v.zeroVector');
  else if (rd && Math.abs(rd[0] * ax[0] + rd[1] * ax[1] + rd[2] * ax[2]) > Math.cos(Math.PI / 180) * Math.hypot(...rd) * Math.hypot(...ax))
    push('ref_dir', 'surf.v.refDir');
}

/** Early checks of the geometry-library ops (the profiles of sweep / cut / space sweep / loft sections are checked by
 * validateProfile). */
export function validateGeometryOp(op: ModelOp, ops: ModelOp[], push: Push, dim: Check, num: Check, surface: SurfaceProfile | null = null) {
  const idx = ops.findIndex((o) => o.id === op.id);
  const earlierOps = idx >= 0 ? ops.slice(0, idx) : ops;
  const earlier = new Set(earlierOps.map((o) => o.id));
  switch (op.type) {
    case 'revolve':
      validateSketch(op.profile, 'profile', push);
      validateRevolve(op, push, num);
      break;
    case 'sweep':
      validatePath(op.path, 'path', push);
      validatePlane(op.plane, earlier, push, num);
      break;
    case 'bent_plate': {
      dim('thickness', op.thickness);
      dim('width', op.width);
      op.legs.forEach((l, i) => dim(`legs.${i}`, l));
      if (op.legs.length < 2 || op.bends.length !== op.legs.length - 1) push('bends', 'geo.v.bends');
      op.bends.forEach((b, i) => {
        if (!finite(b) || Math.abs(b) < 1 || Math.abs(b) > 175) push(`bends.${i}`, 'geo.v.bendAngle');
      });
      const r = op.inner_radius ?? 0;
      if (!finite(r) || r < 0) push('inner_radius', 'ws.v.number');
      validatePlane(op.plane, earlier, push, num);
      break;
    }
    case 'cut':
      if (op.depth !== null && op.depth !== undefined) dim('depth', op.depth);
      num('offset', op.offset ?? 0);
      validatePlane(op.plane, earlier, push, num);
      break;
    case 'shell': {
      dim('thickness', op.thickness);
      const open = op.open_faces ?? [];
      open.forEach((d, i) => {
        if (!d.every(finite) || Math.hypot(...d) < 1e-9) push(`open_faces.${i}`, 'ws.v.zeroVector');
      });
      // a face thickness names faces that keep a wall: not open ones, and each facing once (the server's rule)
      const rows = op.face_thickness ?? [];
      rows.forEach((f, i) => {
        const at = `face_thickness.${i}.normal`;
        const twice = rows.findIndex((q) => sameFacing(q.normal, f.normal));
        if (!f.normal.every(finite) || Math.hypot(...f.normal) < 1e-9) push(at, 'ws.v.zeroVector');
        else if (open.some((d) => sameFacing(d, f.normal))) push(at, 'surf.v.faceOpen');
        else if (twice < i) push(at, 'surf.v.faceTwice', { n: twice + 1 });
        dim(`face_thickness.${i}.thickness`, f.thickness);
      });
      break;
    }
    case 'loft':
    case 'surface_loft':
      validateLoft(op, push, num, surface);
      break;
    case 'space_sweep':
      validateSpaceSweep(op, push, num, surface);
      break;
    case 'coil': {
      dim('mean_diameter', op.mean_diameter);
      if (!finite(op.turns) || op.turns < 0.05 || op.turns > 100) push('turns', 'ws.v.number');
      const given = [op.pitch, op.length].filter((v) => v !== null && v !== undefined);
      if (given.length !== 1) push('pitch', 'geo.v.coilPitchOrLength');
      given.forEach((v) => dim(op.pitch !== null && op.pitch !== undefined ? 'pitch' : 'length', v));
      const ax = op.axis ?? [0, 0, 1];
      if (!ax.every(finite) || Math.hypot(...ax) < 1e-9) push('axis', 'ws.v.zeroVector');
      break;
    }
    case 'text':
      // read-only in the editor: a dangling plane reference is reported on the op (field '' shows in its panel)
      if (isDatumRef(op.plane) && op.plane.ref !== 'origin' && !earlier.has(op.plane.ref.split('.')[0]))
        push('', 'geo.v.datumRef', { ref: op.plane.ref });
      break;
    case 'pattern': {
      const target = earlierOps.find((o) => o.id === op.target);
      if (!target || !PATTERN_TARGETS.has(target.type)) push('target', 'geo.v.patternTarget');
      const l = op.layout;
      if (!Number.isInteger(l.count) || l.count < 2 || l.count > 360) push('layout.count', 'ws.v.countRange', { min: 2, max: 360 });
      if (l.kind === 'linear') {
        if (!finite(l.spacing) || l.spacing === 0) push('layout.spacing', 'ws.v.number');
        if (!l.direction.every(finite) || Math.hypot(...l.direction) < 1e-9) push('layout.direction', 'ws.v.zeroVector');
      } else {
        const ax = l.axis ?? [0, 0, 1];
        if (!ax.every(finite) || Math.hypot(...ax) < 1e-9) push('layout.axis', 'ws.v.zeroVector');
      }
      break;
    }
    default:
      break;
  }
}

// ─── loft ───────────────────────────────────────────────────────────────────

/** Section count, planes and the ordered-pairing rules of a loft or a surface loft: every section a sketch without inner
 * loops, all with the same number of segments (each closed explicitly: validateProfile checks the closure).
 * Orientation, layout and self-intersection are the server's. */
function validateLoft(op: LoftOp | SurfaceLoftOp, push: Push, num: Check, surface: SurfaceProfile | null) {
  const range = surface?.loft.sections;
  if (range && (op.sections.length < range[0] || op.sections.length > range[1])) push('sections', 'surf.v.loftSections', { min: range[0], max: range[1], got: op.sections.length });
  const bounded = op.interpolation === 'bounded_c1';
  const ordered = !bounded && op.pairing === 'ordered';
  if (bounded && op.ruled) push('ruled', 'surf.v.boundedRuled');
  if (bounded && surface?.loft.interpolation && !surface.loft.interpolation.includes('bounded_c1')) push('interpolation', 'surf.v.interpolation');
  if (ordered && surface && !surface.loft.pairing.includes('ordered')) push('pairing', 'surf.v.pairing');
  const first = op.sections[0]?.profile;
  op.sections.forEach((s, i) => {
    const f = `sections.${i}`;
    validatePlane(s.plane, new Set(), push, num, `${f}.plane`);
    if (s.profile.kind === 'sketch' && (s.profile.holes?.length ?? 0) > 0) push(`${f}.profile`, 'surf.v.loftHoles', { n: i + 1 });
    if (bounded && s.profile.kind === 'sketch' && i > 0 && first?.kind === 'sketch' && s.profile.segments.length !== first.segments.length)
      push(`${f}.profile`, 'surf.v.orderedCount', { n: i + 1, got: s.profile.segments.length, need: first.segments.length });
    if (!ordered) return;
    if (s.profile.kind !== 'sketch') push(`${f}.profile`, 'surf.v.orderedSketch', { n: i + 1 });
    else if (i > 0 && first?.kind === 'sketch' && s.profile.segments.length !== first.segments.length)
      push(`${f}.profile`, 'surf.v.orderedCount', { n: i + 1, got: s.profile.segments.length, need: first.segments.length });
  });
}

const dist3 = (a: readonly number[], b: readonly number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
const unit3 = (v: readonly number[]): Vec3 | null => {
  const l = Math.hypot(v[0], v[1], v[2]);
  return l > 1e-12 ? [v[0] / l, v[1] / l, v[2] / l] : null;
};

/** A copy of the last section moved along its normal by the spacing of the last two sections, the way the loft runs
 * (against the normal when the last step went against it); after a single section 20 mm along the normal. */
export function addLoftSection<T extends LoftOp | SurfaceLoftOp>(op: T): T {
  const last = op.sections[op.sections.length - 1];
  const prev = op.sections[op.sections.length - 2];
  const o = last.plane.origin ?? [0, 0, 0];
  const n = unit3(last.plane.normal ?? [0, 0, 1]) ?? [0, 0, 1];
  const run = prev ? o.map((c, i) => c - (prev.plane.origin ?? [0, 0, 0])[i]) : [0, 0, 0];
  const step = (Math.hypot(run[0], run[1], run[2]) || 20) * (run[0] * n[0] + run[1] * n[1] + run[2] * n[2] < 0 ? -1 : 1);
  const plane: Workplane = { ...last.plane, origin: [r3(o[0] + step * n[0]), r3(o[1] + step * n[1]), r3(o[2] + step * n[2])] };
  return { ...op, sections: [...op.sections, { plane, profile: structuredClone(last.profile) }] };
}

export function removeLoftSection<T extends LoftOp | SurfaceLoftOp>(op: T, i: number): T {
  return { ...op, sections: op.sections.filter((_, j) => j !== i) };
}

/** Swap section i with its neighbour (dir −1 = earlier); the order is the user's, never re-sorted. */
export function moveLoftSection<T extends LoftOp | SurfaceLoftOp>(op: T, i: number, dir: -1 | 1): T {
  const j = i + dir;
  if (j < 0 || j >= op.sections.length) return op;
  const sections = [...op.sections];
  [sections[i], sections[j]] = [sections[j], sections[i]];
  return { ...op, sections };
}

/** The same outline as an explicitly closed sketch (for ordered pairing): a rect becomes its lines (and corner arcs) from
 * the lower left, a circle four quarter arcs from the same 225° direction, a polygon its edges; a sketch of lines and
 * arcs gets its implicit closing line written out (unless it ends within `snap` of its start). A sketch with a curve
 * has no implicit closer and an ellipse no sketch of lines and arcs, so each is returned as it is (`p` itself: nothing
 * to write). The direction of travel is the source outline's. */
export function closedSketch(p: LoftSection['profile'], snap = 0): LoftSection['profile'] {
  const pt = (u: number, v: number): Vec2 => [r3(u), r3(v)];
  switch (p.kind) {
    case 'rect': {
      const [w, l, r] = [p.width / 2, p.length / 2, p.corner_radius ?? 0];
      if (r <= 0) return { kind: 'sketch', start: pt(-w, -l), segments: [lineSeg(pt(w, -l)), lineSeg(pt(w, l)), lineSeg(pt(-w, l)), lineSeg(pt(-w, -l))], holes: [] };
      const arc = (to: Vec2, c: Vec2): LineArcSegment => ({ kind: 'arc', to, center: c, ccw: true });
      return {
        kind: 'sketch', start: pt(-w + r, -l), holes: [],
        segments: [lineSeg(pt(w - r, -l)), arc(pt(w, -l + r), pt(w - r, -l + r)), lineSeg(pt(w, l - r)), arc(pt(w - r, l), pt(w - r, l - r)),
          lineSeg(pt(-w + r, l)), arc(pt(-w, l - r), pt(-w + r, l - r)), lineSeg(pt(-w, -l + r)), arc(pt(-w + r, -l), pt(-w + r, -l + r))],
      };
    }
    case 'circle': {
      const at = (a: number) => pt(p.radius * Math.cos((a * Math.PI) / 180), p.radius * Math.sin((a * Math.PI) / 180));
      return { kind: 'sketch', start: at(225), segments: [315, 45, 135, 225].map((a): LineArcSegment => ({ kind: 'arc', to: at(a), center: [0, 0], ccw: true })), holes: [] };
    }
    case 'polygon':
      return { kind: 'sketch', start: p.points[0], segments: [...p.points.slice(1), p.points[0]].map(lineSeg), holes: [] };
    case 'sketch': {
      const last = p.segments[p.segments.length - 1]?.to ?? p.start;
      return closesImplicitly(p) && dist(last, p.start) > snap ? { ...p, segments: [...p.segments, lineSeg(p.start)] } : p;
    }
    case 'ellipse':
      return p;
  }
}

// ─── space sweep ────────────────────────────────────────────────────────────

const deg = (c: number) => (Math.acos(Math.max(-1, Math.min(1, c))) * 180) / Math.PI;

/** One section outline without inner loops, path segment count and kinds, curve data, zero-length lines, tangent
 * continuity at the joints, the frame law and its direction (at least the profile's angle from the start tangent for
 * the parallel frame, from every path tangent for the fixed one), the twist within the profile's range. */
function validateSpaceSweep(op: SpaceSweepOp, push: Push, num: Check, surface: SurfaceProfile | null) {
  const sp = surface?.space_sweep;
  const path = op.path;
  if (op.profile.kind === 'ring' || (op.profile.kind === 'sketch' && (op.profile.holes?.length ?? 0) > 0)) push('profile', 'surf.v.sweepHoles');
  path.start.forEach((c, i) => num(`path.start.${i}`, c));
  const n = path.segments.length;
  if (!n) push('path', 'geo.v.segments');
  else if (sp && (n < sp.segments[0] || n > sp.segments[1])) push('path', 'surf.v.pathSegments', { min: sp.segments[0], max: sp.segments[1], got: n });
  let cur: Vec3 = path.start;
  const ends: [number[] | null, number[] | null][] = [];
  const tangents: number[][] = [];
  path.segments.forEach((s, i) => {
    const f = `path.segments.${i}`;
    const from = cur;
    cur = s.to;
    if (sp && !sp.segment_kinds.includes(s.kind)) {
      push(f, 'surf.v.segmentKind', { n: i + 1, kind: s.kind });
      ends.push([null, null]);
      return;
    }
    if (s.kind === 'line') {
      const d = s.to.every(finite) ? unit3([s.to[0] - from[0], s.to[1] - from[1], s.to[2] - from[2]]) : null;
      if (!s.to.every(finite)) push(`${f}.to`, 'ws.v.number');
      else if (!d || dist3(from, s.to) < 1e-6) push(f, 'geo.v.zeroSegment', { n: i + 1 });
      ends.push([d, d]);
      if (d) tangents.push(d);
      return;
    }
    const issues = curveIssues(from, s, surface);
    for (const c of issues) push(c.field ? `${f}.${c.field}` : f, c.key, { n: i + 1, ...c.vars });
    const c = issues.length ? null : segmentCurve(from, s);
    ends.push(c ? endTangents(c) : [null, null]);
    if (c) tangents.push(...sampleTangents(c));
  });
  if (sp)
    for (let i = 0; i + 1 < ends.length; i++) {
      const a = ends[i][1];
      const b = ends[i + 1][0];
      const angle = a && b ? deg(a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) : 0;
      if (angle > sp.tangent_tol_deg) push(`path.segments.${i + 1}`, 'surf.v.pathTangent', { n: i + 1, angle: r3(angle), tol: sp.tangent_tol_deg });
    }
  if (sp && !sp.frames.includes(op.frame)) push('frame', 'surf.v.frame', { allowed: sp.frames.join(', ') });
  const x = op.x_dir.every(finite) ? unit3(op.x_dir) : null;
  if (!x) push('x_dir', 'ws.v.zeroVector');
  else {
    // x_dir is projected across the start tangent (parallel) or every tangent (fixed): along one it gives no u axis
    // (mathematics, checked without a profile too); the profile's fixed_min_angle_deg is the server's margin around that
    const t0 = ends[0]?.[0];
    const along = op.frame === 'parallel' ? (t0 ? [t0] : []) : op.frame === 'fixed' ? tangents : [];
    const cos = Math.max(0, ...along.map((t) => Math.abs(x[0] * t[0] + x[1] * t[1] + x[2] * t[2])));
    if (sp && deg(cos) < sp.fixed_min_angle_deg)
      push('x_dir', op.frame === 'parallel' ? 'surf.v.xdirAlong' : 'surf.v.fixedAngle', { angle: r3(deg(cos)), min: sp.fixed_min_angle_deg });
    else if (cos > 1 - 1e-12) push('x_dir', 'surf.v.xdirTangent');
  }
  const twist = op.twist ?? 0;
  num('twist', twist);
  if (sp && finite(twist) && Math.abs(twist) > sp.twist_max_deg) push('twist', 'surf.v.twist', { max: sp.twist_max_deg });
}

// ─── surface profile use, outline preview ───────────────────────────────────

const hasCurve = (node: unknown): boolean => Array.isArray(node) ? node.some(hasCurve)
  : typeof node === 'object' && node !== null && (isCurve(node as { kind: string }) || Object.values(node).some(hasCurve));

/** The op uses a surface-profile construct (the server's surface_constructs walk): a curve segment anywhere in it, an
 * ordered loft, a space sweep, or shell face thicknesses. */
export function usesSurface(op: ModelOp): boolean {
  switch (op.type) {
    case 'space_sweep':
      return true;
    case 'loft':
      if (op.interpolation !== 'bounded_c1' && op.pairing) return true;
      break;
    case 'shell':
      if (op.face_thickness?.length) return true;
      break;
  }
  return hasCurve(op);
}

/** One loop as a polyline for drawing: arcs by their angle, curves flattened within `eps`; a closed loop of lines and
 * arcs gets its implicit closing line, a loop with a curve none (an open end shows as open). A curve whose data define
 * none is drawn as its control polygon. */
export function loopPolyline(loop: SketchLoop, eps: number, closed = true): Vec2[] {
  const out: Vec2[] = [loop.start];
  let cur: Vec2 = loop.start;
  for (const s of loop.segments) {
    if (s.kind === 'arc') {
      const a0 = Math.atan2(cur[1] - s.center[1], cur[0] - s.center[0]);
      const a1 = Math.atan2(s.to[1] - s.center[1], s.to[0] - s.center[0]);
      const ccw = s.ccw !== false;
      let sweep = ccw ? a1 - a0 : a0 - a1;
      while (sweep <= 1e-12) sweep += 2 * Math.PI;
      const r = Math.hypot(cur[0] - s.center[0], cur[1] - s.center[1]);
      const steps = Math.max(2, Math.ceil(sweep / (Math.PI / 24)));
      for (let k = 1; k <= steps; k++) {
        const a = a0 + ((ccw ? 1 : -1) * sweep * k) / steps;
        out.push([s.center[0] + r * Math.cos(a), s.center[1] + r * Math.sin(a)]);
      }
    } else if (isCurve(s)) {
      const c = segmentCurve(cur, s);
      out.push(...(c ? flatten(c, eps).slice(1) : [...s.ctrl, s.to]).map((p): Vec2 => [p[0], p[1]]));
    } else out.push(s.to);
    cur = s.to;
  }
  if (closed && closesImplicitly(loop) && dist(cur, loop.start) > 0) out.push(loop.start);
  return out;
}

// ─── templates ──────────────────────────────────────────────────────────────

/** Client-side check of one template parameter (the server re-checks, including cross-parameter rules). */
export function templateParamIssue(spec: TemplateParamSpec, value: unknown): { key: MessageKey; vars?: Record<string, string | number> } | null {
  if (spec.type === 'choice') return spec.choices?.includes(String(value)) ? null : { key: 'geo.tpl.v.choice' };
  if (spec.type === 'text') return null;
  if (!finite(value)) return { key: 'ws.v.number' };
  if (spec.type === 'int' && !Number.isInteger(value)) return { key: 'geo.tpl.v.integer' };
  if ((spec.min !== undefined && value < spec.min) || (spec.max !== undefined && value > spec.max))
    return { key: 'geo.tpl.v.range', vars: { min: spec.min ?? '−∞', max: spec.max ?? '∞' } };
  return null;
}
