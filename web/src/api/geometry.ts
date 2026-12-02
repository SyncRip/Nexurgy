// W3 geometry library: op / sketch / workplane types (mirror of server/app/cad/sketch.py and ops.py), the part
// template catalog and the feature-check report. Units mm and degrees, world +Z up.

import { request } from './client';
import type { BodyMode, ModelRevision, Profile, UUID, Vec2, Vec3 } from './types';

// ─── planes and sketches ─────────────────────────────────────────────────────

/** An arbitrary plane: origin, normal and the in-plane x direction (projected; default by the dominant-axis rule). */
export interface Workplane {
  origin?: Vec3;
  normal?: Vec3;
  x_dir?: Vec3 | null;
}

/** A plane from a named datum of an earlier op ("F-01.top"), shifted along its normal. */
export interface DatumRef {
  ref: string;
  offset?: number;
  flip?: boolean;
}

export type PlaneName = 'XY' | 'XZ' | 'YZ';
export type PlaneSpec = PlaneName | Workplane | DatumRef;

export type LineArcSegment = { kind: 'line'; to: Vec2 } | { kind: 'arc'; to: Vec2; center: Vec2; ccw?: boolean };

/** A polynomial curve segment of the surface profile (sf-s1): it starts at the current point and ends at `to`; `ctrl`
 * are the control points between them. Bezier: exactly degree − 1 of them. B-spline: poles = current point + ctrl + to
 * (limits in the profile), `knots` explicit and clamped (poles + degree + 1 values). Non-rational, never periodic. */
export type CurveSegment<V extends Vec2 | Vec3 = Vec2> =
  | { kind: 'bezier'; degree: number; ctrl: V[]; to: V }
  | { kind: 'bspline'; degree: number; ctrl: V[]; to: V; knots: number[] };

export type Segment = LineArcSegment | CurveSegment;

export interface SketchLoop {
  start: Vec2;
  segments: Segment[];
}

/** Closed outline of lines, arcs and curves, optional inner loops. A loop of lines and arcs is auto-closed with a line;
 * a loop with a curve must end on its start (no implicit closer). */
export interface SketchProfile extends SketchLoop {
  kind: 'sketch';
  holes?: SketchLoop[];
}

/** Planar sweep path: lines and arcs only. */
export interface PathSpec {
  start: Vec2;
  segments: LineArcSegment[];
}

/** 3D path of a space sweep: lines and curves, tangent continuous. */
export type SpaceSegment = { kind: 'line'; to: Vec3 } | CurveSegment<Vec3>;

export interface SpacePath {
  start: Vec3;
  segments: SpaceSegment[];
}

// ─── ops ───────────────────────────────────────────────────────────────────

interface OpBase {
  id: string;
  label?: string | null;
  suppressed?: boolean;
}

interface BodyBase extends OpBase {
  mode?: BodyMode;
  rotate?: Vec3;
}

export interface CutOp extends OpBase {
  type: 'cut';
  profile: Profile;
  plane?: PlaneSpec;
  offset?: number;
  at?: Vec2;
  rotate_profile?: number;
  /** null = through all material ahead (against the plane normal). */
  depth?: number | null;
}

export interface RevolveOp extends BodyBase {
  type: 'revolve';
  /** Sketch in (u axial, v radius ≥ 0). */
  profile: SketchProfile;
  at?: Vec3;
  axis?: Vec3;
  ref_dir?: Vec3 | null;
  angle?: number;
}

export interface SweepOp extends BodyBase {
  type: 'sweep';
  profile: Profile;
  path: PathSpec;
  plane?: PlaneSpec;
}

export interface BentPlateOp extends BodyBase {
  type: 'bent_plate';
  thickness: number;
  width: number;
  legs: number[];
  bends: number[];
  inner_radius?: number;
  leg_length?: 'outside' | 'flat';
  plane?: PlaneSpec;
  offset?: number;
  at?: Vec2;
}

/** A local wall thickness: the outermost planar faces facing `normal` (the open_faces selection rule) get wall `thickness`. */
export interface FaceThickness {
  normal: Vec3;
  thickness: number;
}

export interface ShellOp extends OpBase {
  type: 'shell';
  thickness: number;
  open_faces?: Vec3[];
  /** Surface profile: per planar face thickness (e.g. a 3 mm bottom); omitted when unset. */
  face_thickness?: FaceThickness[] | null;
}

export interface LinearLayout {
  kind: 'linear';
  direction: Vec3;
  spacing: number;
  count: number;
  direction2?: Vec3 | null;
  spacing2?: number;
  count2?: number;
}

export interface CircularLayout {
  kind: 'circular';
  axis_origin?: Vec3;
  axis?: Vec3;
  count: number;
  step_angle?: number | null;
}

export interface PatternOp extends OpBase {
  type: 'pattern';
  target: string;
  layout: LinearLayout | CircularLayout;
}

/** A round or rectangular wire swept along a helix (server/app/cad/coil.py): springs, split lock washers. Made by the
 * spring templates or the AI; the editor shows it read-only. */
export interface CoilOp extends BodyBase {
  type: 'coil';
  section: { kind: 'circle'; radius: number } | { kind: 'rect'; width: number; length: number; corner_radius?: number };
  mean_diameter: number;
  turns: number;
  pitch?: number | null;
  length?: number | null;
  handedness?: 'right' | 'left';
  start_angle?: number;
  end_form?: 'open' | 'closed' | 'closed_ground';
  at?: Vec3;
  axis?: Vec3;
}

/** One loft or surface loft section (server LoftOpSection): a closed outline without inner loops on its workplane (rect /
 * circle / ellipse centred on the plane origin). */
export interface LoftSection {
  plane: Workplane;
  profile: Extract<Profile, { kind: 'rect' | 'circle' | 'polygon' | 'sketch' }> | EllipseProfile;
}

export type LoftPairing = 'ordered';
export type LoftInterpolation = 'native' | 'bounded_c1';

/** A body lofted through closed sections in order (count limits in the surface profile), ruled (straight between
 * sections) or smooth: wings, nose cones, ducts, shells. `pairing: "ordered"`: every section is a sketch with the same
 * number of segments, each closed explicitly; segment i of every section forms side face i (omitted = automatic). */
export interface LoftOp extends BodyBase {
  type: 'loft';
  sections: LoftSection[];
  ruled?: boolean;
  pairing?: LoftPairing | null;
  /** Bounded smooth interpolation uses parallel, cooriented sections and intrinsic ordered correspondence. */
  interpolation?: LoftInterpolation;
}

export type SpaceFrame = 'parallel' | 'fixed';

/** A section swept along a 3D path (surface profile). The section is drawn in (u, v) of the section frame, (0, 0) on the
 * path: `parallel` transports the start u axis (`x_dir` projected across the start tangent) without rotation; `fixed`
 * keeps u = `x_dir` projected across the tangent. `twist` (degrees) turns the section about the travel direction,
 * linear in arc length. */
export interface SpaceSweepOp extends BodyBase {
  type: 'space_sweep';
  profile: Profile;
  path: SpacePath;
  frame: SpaceFrame;
  x_dir: Vec3;
  twist?: number;
}

/** One line of lettering on `plane`: raised (depth > 0) or engraved (depth < 0); `height` is the font size, `at` the
 * centre of the text block in plane coordinates. Made by the AI; the editor shows it read-only. */
export interface TextOp extends OpBase {
  type: 'text';
  text: string;
  height: number;
  depth: number;
  plane?: PlaneSpec;
  offset?: number;
  at?: Vec2;
  rotation?: number;
  font?: string | null;
}

// ─── surface bodies (server ops.py, 11-05-surface-body-lifecycle; offered while the `surface_bodies` flag is on) ───
// A surface shape makes faces / open shells (the revision's body_kind "surface"), never capped or thickened; only sew
// with solidify and thicken make solids. Shapes take mode new / add (the first one says "new"); edits need a body.

/** An ellipse centred on the profile origin: semi-axis `a` along u, `b` along v. */
export interface EllipseProfile {
  kind: 'ellipse';
  a: number;
  b: number;
}

/** An open chain of lines, arcs and curves (never closed with a line): the wire of an open surface strip. */
export interface CurveProfile extends SketchLoop {
  kind: 'curve';
}

/** Every outline a form can edit: the solid profiles plus the ellipse and the surface-only open curve. */
export type AnyProfile = Profile | EllipseProfile | CurveProfile;
/** The wire a surface sweeps: one closed outline (no inner loops) gives a tube without caps, a curve an open strip. */
export type WireProfile = Exclude<Profile, { kind: 'ring' }> | EllipseProfile | CurveProfile;

/** A face on an analytic surface: the axis frame `plane` (normal = axis, x_dir = angle 0), `radius` (a cone's at
 * height 0), `angles` [from, to] about the normal, `span` heights (cylinder, cone) or latitudes (sphere). */
export interface SurfacePatch {
  kind: 'cylinder' | 'cone' | 'sphere';
  plane: Workplane;
  radius: number;
  half_angle?: number | null;
  angles?: Vec2;
  span: Vec2;
}

interface SurfaceShapeBase extends OpBase {
  mode?: 'new' | 'add';
}

/** One zero-thickness face: the closed `profile` (inner loops are holes) placed as extrude places it, or a `patch`. */
export interface FaceOp extends SurfaceShapeBase {
  type: 'face';
  profile?: Profile | EllipseProfile | null;
  plane?: PlaneSpec;
  offset?: number;
  at?: Vec2;
  rotate_profile?: number;
  patch?: SurfacePatch | null;
}

/** The open surface a wire sweeps along the plane normal, `height` long, without caps. */
export interface SurfaceExtrudeOp extends SurfaceShapeBase {
  type: 'surface_extrude';
  profile: WireProfile;
  plane?: PlaneSpec;
  offset?: number;
  at?: Vec2;
  height: number;
  rotate_profile?: number;
}

/** The open surface of a wire in (u axial, v radial ≥ 0) turned about the axis (revolve's frame), without caps. */
export interface SurfaceRevolveOp extends SurfaceShapeBase {
  type: 'surface_revolve';
  profile: SketchProfile | CurveProfile;
  at?: Vec3;
  axis?: Vec3;
  ref_dir?: Vec3 | null;
  angle?: number;
}

/** The loft's surface without end caps: the loft's sections and rules. */
export interface SurfaceLoftOp extends SurfaceShapeBase {
  type: 'surface_loft';
  sections: LoftSection[];
  ruled?: boolean;
  pairing?: LoftPairing | null;
  interpolation?: LoftInterpolation;
}

/** One boundary curve of a fill (3D, from where the previous ended); G1 also tangent to the face it borders. */
export interface FillCurve {
  curve: SpaceSegment;
  continuity?: 'G0' | 'G1';
}

/** A patch bounded by a closed chain of 3D curves from `start` (the last ends on it). */
export interface FillOp extends SurfaceShapeBase {
  type: 'fill';
  start: Vec3;
  boundary: FillCurve[];
}

/** Sew every face of the part at `tolerance` (mm); `solidify`: the sewn faces must close into the solid. `targets` only
 * lists the face ops it joins (all of them, or left out). */
export interface SewOp extends OpBase {
  type: 'sew';
  tolerance?: number;
  solidify?: boolean;
  targets?: string[] | null;
}

/** `normal`: the outermost planar faces facing it; `near`: the one face nearest the point. Exactly one. */
export interface FaceSelector {
  normal?: Vec3 | null;
  near?: Vec3 | null;
}

/** Remove the selected faces and keep the rest as a surface. */
export interface RemoveFacesOp extends OpBase {
  type: 'remove_faces';
  faces: FaceSelector[];
}

/** Thicken the part's one face or connected shell into a solid. */
export interface ThickenOp extends OpBase {
  type: 'thicken';
  thickness: number;
  side?: 'normal' | 'reverse' | 'both';
  join?: 'arc' | 'intersection';
}

export type SurfaceShapeOp = FaceOp | SurfaceExtrudeOp | SurfaceRevolveOp | SurfaceLoftOp | FillOp;
export type SurfaceEditOp = SewOp | RemoveFacesOp | ThickenOp;

export type GeometryOp = CutOp | RevolveOp | SweepOp | BentPlateOp | ShellOp | PatternOp | CoilOp | LoftOp | SpaceSweepOp | TextOp
  | SurfaceShapeOp | SurfaceEditOp;

// ─── datums, feature checks, templates ────────────────────────────────────

export interface Datum {
  name: string;
  kind: 'frame' | 'axis' | 'plane' | 'point';
  origin: number[];
  direction: number[];
  x_dir: number[];
}

export type FeatureCheckStatus = 'passed' | 'failed' | 'unknown' | 'skipped_turbo';

export interface FeatureCheckItem {
  op_id: string;
  kind: string;
  status: 'passed' | 'failed' | 'not_evaluated';
  expected: Record<string, unknown>;
  measured: Record<string, unknown>;
  tolerance: Record<string, number>;
  probes: number;
  message: string;
  failures: string[];
}

/** checks.features of a revision / feature_check of a preview (server/app/cad/feature_checks.py). */
export interface FeatureCheckReport {
  schema: string;
  checker_version: string;
  execution_policy: 'standard' | 'turbo';
  status: FeatureCheckStatus;
  build_key: string | null;
  checks: { check: string; status: FeatureCheckStatus; items?: FeatureCheckItem[] }[];
}

export type Representation = 'exact' | 'nominal' | 'simplified';
export type Procurement = 'standard' | 'buy' | 'make';

export interface TemplateParamSpec {
  name: string;
  type: 'float' | 'int' | 'choice' | 'text';
  default: number | string;
  unit: string | null;
  min?: number;
  max?: number;
  choices?: string[];
  label: { en: string; zh: string };
}

export interface TemplateCatalogEntry {
  id: string;
  version: number;
  title: { en: string; zh: string };
  category: string;
  representation: Representation;
  procurement: Procurement;
  standard: string | null;
  params: TemplateParamSpec[];
  ports: string[];
}

/** checks.template of a revision / meta of an instantiation (server/app/cad/templates.py). */
export interface TemplateMeta {
  template_id: string;
  template_version: number;
  title: { en: string; zh: string };
  category: string;
  params: Record<string, number | string>;
  representation: Representation;
  procurement: Procurement;
  material: string | null;
  material_source: 'parameter' | 'unspecified';
  standard: string | null;
  spec_label: string;
  notes: string[];
  ports: Datum[];
  op_ids: string[];
  modified_ops?: string[];
  removed_ops?: string[];
}

export type TemplateParams = Record<string, number | string>;

export interface TemplateRevisionCreate {
  template_id: string;
  params: TemplateParams;
  parent_id?: UUID | null;
  mode?: 'replace' | 'append';
  note?: string;
}

type Opt = { signal?: AbortSignal };

/** GET /cad/templates — the part template catalog. */
export const listTemplates = (o: Opt = {}) => request<{ templates: TemplateCatalogEntry[] }>('/cad/templates', { signal: o.signal });

/** POST /cad/templates/{id}/instantiate — ops + meta, nothing saved; 422 template_param_invalid with details.problems. */
export const instantiateTemplate = (templateId: string, params: TemplateParams, o: Opt = {}) =>
  request<{ ops: unknown[]; meta: TemplateMeta }>(`/cad/templates/${encodeURIComponent(templateId)}/instantiate`, {
    method: 'POST',
    body: { params },
    signal: o.signal,
  });

/** POST /parts/{id}/revisions/template — new revision from a template (replace the design or append). */
export const createTemplateRevision = (partId: UUID, body: TemplateRevisionCreate, o: Opt = {}) =>
  request<ModelRevision>(`/parts/${encodeURIComponent(partId)}/revisions/template`, { method: 'POST', body, signal: o.signal });

/** GET /revisions/{id}/datums — semantic datums (origin, <op>.<side>, <op>.axis[i], port.<name>). */
export const getRevisionDatums = (revisionId: UUID, o: Opt = {}) =>
  request<{ datums: Datum[] }>(`/revisions/${encodeURIComponent(revisionId)}/datums`, { signal: o.signal });

/** Typed views of the W3 parts of a revision's checks. */
export function revisionTemplate(rev: Pick<ModelRevision, 'checks'> | null | undefined): TemplateMeta | null {
  const tpl = rev?.checks ? (rev.checks as Record<string, unknown>).template : null;
  return tpl && typeof tpl === 'object' ? (tpl as TemplateMeta) : null;
}

export function revisionFeatureCheck(rev: Pick<ModelRevision, 'checks'> | null | undefined): FeatureCheckReport | null {
  const rep = rev?.checks ? (rev.checks as Record<string, unknown>).features : null;
  return rep && typeof rep === 'object' ? (rep as FeatureCheckReport) : null;
}
