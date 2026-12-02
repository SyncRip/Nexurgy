// Bezier and clamped B-spline curves of the surface profile in 2D or 3D (mirror of server/app/cad/curves.py), for the
// editor's previews and early checks. A curve is held as its exact Bezier pieces (a B-spline is split at its interior
// knots by knot insertion), so points come from de Casteljau on one piece and `flatten(eps)` is certified by the convex
// hull property (a piece lies within its control points' distance from its chord). The server stays the authority.

import type { CurveSegment } from '../../api/geometry';
import type { SurfaceProfile } from '../../api/surface';
import type { Vec2, Vec3 } from '../../api/types';
import type { MessageKey } from '../../i18n/en';

export type Pt = readonly number[];

export interface Piece {
  /** degree + 1 control points */
  pts: number[][];
  /** the source curve's parameter interval this piece covers */
  u0: number;
  u1: number;
}

export interface Curve {
  degree: number;
  pieces: Piece[];
}

const lerp = (a: Pt, b: Pt, s: number): number[] => a.map((x, i) => x + s * (b[i] - x));
const sub = (a: Pt, b: Pt): number[] => a.map((x, i) => x - b[i]);
const dot = (a: Pt, b: Pt): number => a.reduce((acc, x, i) => acc + x * b[i], 0);
const norm = (a: Pt): number => Math.sqrt(dot(a, a));

/** de Casteljau: the point of the Bezier curve with control points `pts` at t ∈ [0, 1]. */
export function bezierPoint(pts: readonly Pt[], t: number): number[] {
  let q = pts.map((p) => [...p]);
  while (q.length > 1) q = q.slice(1).map((p, i) => lerp(q[i], p, t));
  return q[0];
}

function split(pc: Piece, s: number): [Piece, Piece] {
  const left = [pc.pts[0]];
  const right = [pc.pts[pc.pts.length - 1]];
  let q = pc.pts;
  while (q.length > 1) {
    q = q.slice(1).map((p, i) => lerp(q[i], p, s));
    left.push(q[0]);
    right.push(q[q.length - 1]);
  }
  const um = pc.u0 + s * (pc.u1 - pc.u0);
  return [{ pts: left, u0: pc.u0, u1: um }, { pts: right.reverse(), u0: um, u1: pc.u1 }];
}

function segDist(p: Pt, a: Pt, b: Pt): number {
  const d = sub(b, a);
  const l2 = dot(d, d);
  const t = l2 <= 0 ? 0 : Math.max(0, Math.min(1, dot(sub(p, a), d) / l2));
  return norm(sub(p, lerp(a, b, t)));
}

/** Upper bound of a piece's distance from its chord (convex hull property). */
const flatness = (pc: Piece) => Math.max(0, ...pc.pts.slice(1, -1).map((p) => segDist(p, pc.pts[0], pc.pts[pc.pts.length - 1])));

export function bezierCurve(points: readonly Pt[]): Curve {
  return { degree: points.length - 1, pieces: [{ pts: points.map((p) => [...p]), u0: 0, u1: 1 }] };
}

/** Exact Bezier pieces of a clamped B-spline (Boehm insertion until every interior knot has multiplicity p). The knots
 * must be valid (`knotIssue` is null). */
export function bsplineCurve(degree: number, poles: readonly Pt[], knots: readonly number[]): Curve {
  const p = degree;
  let P = poles.map((q) => [...q]);
  const U = [...knots];
  const inner = [...new Set(U.slice(p + 1, U.length - p - 1))].sort((a, b) => a - b);
  for (const u of inner) {
    while (U.filter((x) => x === u).length < p) {
      let k = 0;
      for (let i = 0; i < U.length - 1; i++) if (U[i] <= u && u < U[i + 1]) k = i;
      const s = U.filter((x) => x === u).length;
      const q: number[][] = [];
      for (let i = k - p + 1; i <= k - s; i++) q.push(lerp(P[i - 1], P[i], (u - U[i]) / (U[i + p] - U[i])));
      P = [...P.slice(0, k - p + 1), ...q, ...P.slice(k - s)];
      U.splice(k + 1, 0, u);
    }
  }
  const breaks = [U[p], ...inner, U[U.length - p - 1]];
  return { degree: p, pieces: breaks.slice(1).map((u1, j) => ({ pts: P.slice(j * p, j * p + p + 1), u0: breaks[j], u1 })) };
}

/** The curve of a segment starting at `from` (its poles: from, ctrl…, to); null when its data define no curve (a
 * B-spline with too few poles or invalid knots). */
export function segmentCurve(from: Pt, seg: CurveSegment<Vec2> | CurveSegment<Vec3>): Curve | null {
  const poles = [from, ...seg.ctrl, seg.to];
  if (!poles.every((p) => p.every((c) => Number.isFinite(c)))) return null;
  if (seg.kind === 'bezier') return bezierCurve(poles);
  if (!Number.isInteger(seg.degree) || seg.degree < 1 || poles.length < seg.degree + 1 || knotIssue(seg.degree, poles.length, seg.knots)) return null;
  return bsplineCurve(seg.degree, poles, seg.knots);
}

/** Polyline vertices (both ends included) within `eps` of the curve everywhere. */
export function flatten(c: Curve, eps: number): number[][] {
  const out = [c.pieces[0].pts[0]];
  const stack = [...c.pieces].reverse();
  while (stack.length) {
    const pc = stack.pop()!;
    if (flatness(pc) <= eps || pc.u1 - pc.u0 <= 1e-12 * Math.max(1, Math.abs(pc.u1))) out.push(pc.pts[pc.pts.length - 1]);
    else {
      const [a, b] = split(pc, 0.5);
      stack.push(b, a);
    }
  }
  return out;
}

/** Unit tangent (direction of travel) at a local parameter of one piece; a vanishing derivative takes the next
 * non-zero difference of the control points (the curve's actual direction there). */
function pieceTangent(pc: Piece, s: number): number[] | null {
  const n = pc.pts.length - 1;
  const h = pc.pts.slice(1).map((p, i) => sub(p, pc.pts[i]).map((x) => n * x));
  const d = h.length > 1 ? bezierPoint(h, s) : h[0];
  const l = norm(d);
  if (l > 1e-12) return d.map((x) => x / l);
  const diffs = s < 0.5 ? h : [...h].reverse();
  const nz = diffs.find((v) => norm(v) > 1e-12);
  return nz ? nz.map((x) => x / norm(nz)) : null;
}

/** Unit tangents at the start and the end of a curve. */
export function endTangents(c: Curve): [number[] | null, number[] | null] {
  return [pieceTangent(c.pieces[0], 0), pieceTangent(c.pieces[c.pieces.length - 1], 1)];
}

/** Unit tangents at `perPiece` + 1 evenly spaced local parameters of every piece. */
export function sampleTangents(c: Curve, perPiece = 16): number[][] {
  const out: number[][] = [];
  for (const pc of c.pieces)
    for (let i = 0; i <= perPiece; i++) {
      const tv = pieceTangent(pc, i / perPiece);
      if (tv) out.push(tv);
    }
  return out;
}

// ─── knots ──────────────────────────────────────────────────────────────────

/** Uniform clamped knots for `poles` control points: p + 1 zeros, 1 … n − p − 1, p + 1 times n − p. */
export function uniformClampedKnots(degree: number, poles: number): number[] {
  const inner = Math.max(0, poles - degree - 1);
  return [...Array(degree + 1).fill(0), ...Array.from({ length: inner }, (_, i) => i + 1), ...Array(degree + 1).fill(inner + 1)];
}

export interface CurveIssue {
  /** sub-field of the segment: degree / ctrl / knots / to, '' for the whole segment */
  field: '' | 'degree' | 'ctrl' | 'knots' | 'to';
  key: MessageKey;
  vars?: Record<string, string | number>;
}

/** The problem of a clamped, non-periodic knot vector (the rules of curves.check_bspline_knots, in its order), or null. */
export function knotIssue(degree: number, poles: number, knots: readonly number[]): CurveIssue | null {
  const need = poles + degree + 1;
  const at = (key: MessageKey, vars?: Record<string, string | number>): CurveIssue => ({ field: 'knots', key, vars });
  if (knots.length !== need) return at('surf.v.knotCount', { degree, poles, need, got: knots.length });
  if (!knots.every((k) => Number.isFinite(k))) return at('ws.v.number');
  if (knots.some((k, i) => i > 0 && k < knots[i - 1])) return at('surf.v.knotOrder');
  const n = knots.length;
  const first = knots.slice(0, degree + 1);
  const last = knots.slice(-degree - 1);
  if (first.some((k) => k !== knots[0]) || last.some((k) => k !== knots[n - 1])) return at('surf.v.knotClamped', { m: degree + 1 });
  if (!(knots[n - 1] > knots[0])) return at('surf.v.knotSpan');
  // a (degree + 2)-th equal end value is no interior knot: each end value repeats exactly degree + 1 times
  for (const end of [knots[0], knots[n - 1]]) {
    const m = knots.filter((k) => k === end).length;
    if (m > degree + 1) return at('surf.v.knotEnd', { u: end, m, need: degree + 1, degree });
  }
  const inner = knots.slice(degree + 1, n - degree - 1);
  for (let i = 0; i < inner.length; ) {
    let j = i;
    while (j < inner.length && inner[j] === inner[i]) j++;
    if (j - i > degree) return at('surf.v.knotMult', { u: inner[i], m: j - i, degree });
    i = j;
  }
  return null;
}

// ─── segment checks ─────────────────────────────────────────────────────────

/** Problems of one curve segment starting at `from`: degree (profile), control point count (Bezier: degree − 1 between
 * the ends; B-spline: the profile's pole range), knots, finite coordinates and a curve of no length. Without a profile
 * only the rules that are mathematics, not limits, are checked. Nothing is corrected. */
export function curveIssues(from: Pt, seg: CurveSegment<Vec2> | CurveSegment<Vec3>, profile: SurfaceProfile | null): CurveIssue[] {
  const out: CurveIssue[] = [];
  const lim = profile?.curves;
  const degrees = seg.kind === 'bezier' ? lim?.bezier.degrees : lim?.bspline.degrees;
  if (!Number.isInteger(seg.degree) || seg.degree < 1 || (degrees && !degrees.includes(seg.degree))) {
    out.push({ field: 'degree', key: 'surf.v.degree', vars: { degree: seg.degree, allowed: (degrees ?? []).join(', ') } });
    return out;
  }
  const poles = seg.ctrl.length + 2;
  if (seg.kind === 'bezier' && seg.ctrl.length !== seg.degree - 1) {
    out.push({ field: 'ctrl', key: 'surf.v.bezierPoints', vars: { degree: seg.degree, need: seg.degree - 1, got: seg.ctrl.length } });
  }
  if (seg.kind === 'bspline') {
    const range = lim?.bspline.points;
    if (range && (poles < range[0] || poles > range[1])) out.push({ field: 'ctrl', key: 'surf.v.bsplinePoints', vars: { min: range[0], max: range[1], got: poles } });
    else if (poles < seg.degree + 1) out.push({ field: 'ctrl', key: 'surf.v.bsplineFew', vars: { degree: seg.degree, need: seg.degree + 1, got: poles } });
  }
  const coords = [from, ...seg.ctrl, seg.to];
  if (!coords.every((p) => p.every((c) => Number.isFinite(c)))) {
    out.push({ field: seg.to.every((c) => Number.isFinite(c)) ? 'ctrl' : 'to', key: 'ws.v.number' });
    return out;
  }
  if (seg.kind === 'bspline') {
    const k = knotIssue(seg.degree, poles, seg.knots);
    if (k) out.push(k);
  }
  if (!out.length && coords.every((p) => norm(sub(p, from)) < 1e-6)) out.push({ field: '', key: 'geo.v.zeroSegment' });
  return out;
}

/** The gap (mm) between a loop's last point and its start. */
export function closureGap(start: Pt, segments: readonly { to: Pt }[]): number {
  return segments.length ? norm(sub(segments[segments.length - 1].to, start)) : 0;
}

// ─── degree change (an explicit user action) ─────────────────────────────────

/** A Bezier from `from` with another degree: 2 → 3 is the exact degree elevation (same curve); 3 → 2 keeps the ends and
 * puts the middle point where an elevated quadratic would have it (exact when the cubic is one). */
export function bezierWithDegree<V extends Vec2 | Vec3>(from: V, seg: { ctrl: V[]; to: V }, degree: number): V[] {
  const poles = [from, ...seg.ctrl, seg.to];
  const r = (v: number[]) => v.map((x) => Math.round(x * 1000) / 1000 + 0) as V;
  if (poles.length === 3 && degree === 3) return [r(lerp(poles[0], poles[1], 2 / 3)), r(lerp(poles[1], poles[2], 1 / 3))];
  if (poles.length === 4 && degree === 2) return [r(poles[0].map((x, i) => (3 * (poles[1][i] + poles[2][i]) - (x + poles[3][i])) / 4))];
  // any other count: points evenly along the chord
  return Array.from({ length: Math.max(0, degree - 1) }, (_, i) => r(lerp(from, seg.to, (i + 1) / degree)));
}
