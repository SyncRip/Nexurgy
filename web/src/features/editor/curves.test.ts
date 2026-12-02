import { describe, expect, it } from 'vitest';
import type { CurveSegment } from '../../api/geometry';
import type { Vec2 } from '../../api/types';
import { surfaceProfile } from '../../test/surfaceProfile';
import { bezierCurve, bezierPoint, bsplineCurve, curveIssues, flatten, knotIssue, uniformClampedKnots, type Curve } from './curves';

// Independent oracles: Bernstein polynomials and the Cox–de Boor recursion, written here (never the module's algorithms).
const binom = (n: number, k: number): number => (k === 0 || k === n ? 1 : binom(n - 1, k - 1) + binom(n - 1, k));
const bernstein = (pts: number[][], t: number) => {
  const n = pts.length - 1;
  return [0, 1].map((c) => pts.reduce((acc, p, i) => acc + binom(n, i) * (1 - t) ** (n - i) * t ** i * p[c], 0));
};
function basis(i: number, p: number, u: number, U: number[]): number {
  if (p === 0) {
    const last = U[U.length - 1];
    return (U[i] <= u && u < U[i + 1]) || (u === last && U[i] < u && u <= U[i + 1]) ? 1 : 0;
  }
  const a = U[i + p] > U[i] ? ((u - U[i]) / (U[i + p] - U[i])) * basis(i, p - 1, u, U) : 0;
  const b = U[i + p + 1] > U[i + 1] ? ((U[i + p + 1] - u) / (U[i + p + 1] - U[i + 1])) * basis(i + 1, p - 1, u, U) : 0;
  return a + b;
}
const coxDeBoor = (p: number, P: number[][], U: number[], u: number) => [0, 1].map((c) => P.reduce((acc, q, i) => acc + basis(i, p, u, U) * q[c], 0));

/** The module's curve at the normalized parameter t ∈ [0, 1] of its domain, read from its exact Bezier pieces. */
function curveAt(c: Curve, t: number): number[] {
  const a = c.pieces[0].u0;
  const b = c.pieces[c.pieces.length - 1].u1;
  const u = a + t * (b - a);
  const pc = c.pieces.find((q) => u <= q.u1) ?? c.pieces[c.pieces.length - 1];
  return bezierPoint(pc.pts, (u - pc.u0) / (pc.u1 - pc.u0));
}

// SURF-T03 fixtures
const CUBIC = [[0, 0], [0, 20], [20, 20], [20, 0]];
const QUAD = [[0, 0], [10, 20], [20, 0]];
const POLES = [[0, 0], [0, 10], [10, 20], [20, 20], [30, 10], [30, 0]];
const KNOTS = [0, 0, 0, 0, 1, 2, 3, 3, 3, 3];

const close = (a: number[], b: number[], tol = 1e-9) => a.every((x, i) => Math.abs(x - b[i]) <= tol);

describe('surface curves (T03 numbers, Bernstein / Cox–de Boor oracles)', () => {
  it('evaluates the Bezier curves: cubic t = .5 → (10, 15), quadratic t = .5 → (10, 10), equal to Bernstein everywhere', () => {
    expect(bezierPoint(CUBIC, 0.5)).toEqual([10, 15]);
    expect(bezierPoint(QUAD, 0.5)).toEqual([10, 10]);
    for (let k = 0; k <= 32; k++) {
      expect(close(curveAt(bezierCurve(CUBIC), k / 32), bernstein(CUBIC, k / 32), 1e-12)).toBe(true);
      expect(close(curveAt(bezierCurve(QUAD), k / 32), bernstein(QUAD, k / 32), 1e-12)).toBe(true);
    }
  });

  it('evaluates the clamped cubic B-spline: u = 1.5 → (15, 19.375); the exact Bezier pieces equal Cox–de Boor', () => {
    expect(close(coxDeBoor(3, POLES, KNOTS, 1.5), [15, 19.375], 1e-12)).toBe(true);
    const c = bsplineCurve(3, POLES, KNOTS);
    expect(c.pieces.map((pc) => [pc.u0, pc.u1])).toEqual([[0, 1], [1, 2], [2, 3]]);
    expect(close(curveAt(c, 0.5), [15, 19.375], 1e-12)).toBe(true);
    // a quadratic with a double interior knot (multiplicity = degree: a corner allowed by the rules) exercises insertion
    const P2 = [[0, 0], [5, 10], [10, 0], [15, 10], [20, 0]];
    const U2 = [0, 0, 0, 1, 1, 2, 2, 2];
    const c2 = bsplineCurve(2, P2, U2);
    for (let k = 0; k <= 60; k++) {
      const u = (3 * k) / 60;
      expect(close(curveAt(c, k / 60), coxDeBoor(3, POLES, KNOTS, u))).toBe(true);
      expect(close(curveAt(c2, k / 60), coxDeBoor(2, P2, U2, (2 * k) / 60))).toBe(true);
    }
  });

  it('flattens within the certified deviation', () => {
    const eps = 0.01;
    const poly = flatten(bsplineCurve(3, POLES, KNOTS), eps);
    expect(poly[0]).toEqual([0, 0]);
    expect(poly[poly.length - 1]).toEqual([30, 0]);
    const toPoly = (p: number[]) =>
      Math.min(...poly.slice(1).map((b, i) => {
        const a = poly[i];
        const d = [b[0] - a[0], b[1] - a[1]];
        const s = Math.max(0, Math.min(1, ((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / (d[0] ** 2 + d[1] ** 2)));
        return Math.hypot(p[0] - a[0] - s * d[0], p[1] - a[1] - s * d[1]);
      }));
    for (let k = 0; k <= 600; k++) expect(toPoly(coxDeBoor(3, POLES, KNOTS, (3 * k) / 600))).toBeLessThanOrEqual(eps + 1e-12);
  });

  it('writes uniform clamped knots and names each knot problem without correcting it', () => {
    expect(uniformClampedKnots(3, 6)).toEqual(KNOTS);
    expect(uniformClampedKnots(2, 4)).toEqual([0, 0, 0, 1, 2, 2, 2]);
    expect(knotIssue(3, 6, KNOTS)).toBeNull();
    expect(knotIssue(3, 7, KNOTS)).toEqual({ field: 'knots', key: 'surf.v.knotCount', vars: { degree: 3, poles: 7, need: 11, got: 10 } });
    expect(knotIssue(3, 6, [0, 0, 0, 0, 2, 1, 3, 3, 3, 3])?.key).toBe('surf.v.knotOrder');
    expect(knotIssue(3, 6, [0, 0, 0, 0.5, 1, 2, 3, 3, 3, 3])?.key).toBe('surf.v.knotClamped');
    // the server's order: clamped ends, then a span, then each end value exactly degree + 1 times
    expect(knotIssue(2, 4, [0, 0, 0, 0, 0, 0, 0])?.key).toBe('surf.v.knotSpan');
    expect(knotIssue(2, 4, [0, 0, 0, 1, 1, 1, 1])).toEqual({ field: 'knots', key: 'surf.v.knotEnd', vars: { u: 1, m: 4, need: 3, degree: 2 } });
    expect(knotIssue(2, 4, [0, 0, 0, 0, 1, 1, 1])?.vars).toMatchObject({ u: 0, m: 4 });
    expect(knotIssue(2, 6, [0, 0, 0, 1, 1, 1, 2, 2, 2])?.vars).toEqual({ u: 1, m: 3, degree: 2 });
  });

  it('checks degree and point counts against the profile; without it only the mathematics', () => {
    const profile = surfaceProfile();
    const start: Vec2 = [0, 0];
    // degree 2 with the 2 middle points of a cubic: refused, never re-read as a cubic
    const quadWithFour: CurveSegment = { kind: 'bezier', degree: 2, ctrl: [[0, 20], [20, 20]], to: [20, 0] };
    expect(curveIssues(start, quadWithFour, profile)).toEqual([{ field: 'ctrl', key: 'surf.v.bezierPoints', vars: { degree: 2, need: 1, got: 2 } }]);
    expect(curveIssues(start, quadWithFour, null).map((i) => i.key)).toEqual(['surf.v.bezierPoints']);
    const ctrl17 = Array.from({ length: 15 }, (_, i): Vec2 => [i + 1, (i % 2) * 5]);
    const long: CurveSegment = { kind: 'bspline', degree: 3, ctrl: ctrl17, to: [16, 0], knots: uniformClampedKnots(3, 17) };
    expect(curveIssues(start, long, profile)).toEqual([{ field: 'ctrl', key: 'surf.v.bsplinePoints', vars: { min: 4, max: 16, got: 17 } }]);
    expect(curveIssues(start, long, null)).toEqual([]);
    const quartic: CurveSegment = { kind: 'bezier', degree: 4, ctrl: [[1, 1], [2, 2], [3, 1]], to: [4, 0] };
    expect(curveIssues(start, quartic, profile).map((i) => [i.field, i.key])).toEqual([['degree', 'surf.v.degree']]);
    expect(curveIssues(start, { kind: 'bezier', degree: 3, ctrl: [[0, 0], [0, 0]], to: [0, 0] }, profile).map((i) => i.key)).toEqual(['geo.v.zeroSegment']);
  });
});
