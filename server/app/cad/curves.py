"""Curves of the surface profile (``sf-s1``): Bezier curves (optionally rational) and clamped, non-rational B-splines in
2D or 3D.

Pure Python (math only, no geometry kernel), so sketches, space paths, the kernel (exact OCCT curves from the same
poles and knots) and the checks share one definition of what a curve *is*. A curve is held as its exact Bezier pieces
(a B-spline is split at its interior knots by knot insertion), so every measure works on polynomials:

- ``point`` / ``deriv`` by de Casteljau on the piece holding the parameter, interpolating as (1 − s)·a + s·b, which is
  exact at both ends: a piece starts and ends bit-exactly on its end control points, so pieces and segments meet
  exactly where they are stated to (the half-open crossing rule of ``point_in_loop`` relies on it);
- ``length`` by Gauss–Legendre quadrature per piece, subdivided until two levels agree;
- ``flatten(eps)``: a polyline whose deviation from the curve is certified ≤ ``eps`` (a Bezier piece lies in the convex
  hull of its control points, so its distance from the chord is at most its control points' distance from it).

Conventions: the Bezier curve of degree n has exactly n + 1 control points and the parameter domain [0, 1]; a B-spline
of degree p (2 or 3) has 4–16 poles and ``len(poles) + p + 1`` explicit knots, clamped (the first and the last knot
value each repeat exactly p + 1 times), non-decreasing, interior multiplicity at most p; its domain is
[knots[p], knots[-p-1]]. A B-spline is non-rational; a Bezier curve may carry positive ``weights`` (one per control
point, dimensionless: a rational Bezier, e.g. an exact conic arc), all 1 when omitted. A rational piece is evaluated in
homogeneous coordinates; it still lies in the convex hull of its control points, so flattening and every hull bound hold
unchanged. Curves are never periodic. Invalid data raises :class:`CurveError` naming the field.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

Point = tuple[float, ...]

BEZIER_DEGREES = (2, 3)
BSPLINE_DEGREES = (2, 3)
BSPLINE_MIN_POLES, BSPLINE_MAX_POLES = 4, 16
FLAT_EPS = 1e-4  # mm: default certified deviation of a flattened curve

# 5-point Gauss–Legendre on [0, 1]: exact for polynomials up to degree 9 (nodes, weights)
GL_X = (0.04691007703066800, 0.23076534494715845, 0.5, 0.76923465505284155, 0.95308992296933200)
GL_W = (0.11846344252809454, 0.23931433524968324, 0.28444444444444444, 0.23931433524968324, 0.11846344252809454)


class CurveError(ValueError):
    """Invalid curve data; ``field`` names the offending input (``degree``, ``ctrl``, ``knots``, ``weights``, ``to``)."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def _lerp(a: Point, b: Point, s: float) -> Point:
    """(1 − s)·a + s·b: exactly a at s = 0 and exactly b at s = 1 (a + s·(b − a) misses b by an ulp at s = 1)."""
    return tuple((1.0 - s) * x + s * y for x, y in zip(a, b))


def _sub(a: Point, b: Point) -> Point:
    return tuple(x - y for x, y in zip(a, b))


def _norm(a: Point) -> float:
    return math.sqrt(sum(x * x for x in a))


def _dot(a: Point, b: Point) -> float:
    return sum(x * y for x, y in zip(a, b))


def _seg_dist(p: Point, a: Point, b: Point) -> float:
    d = _sub(b, a)
    L2 = _dot(d, d)
    t = 0.0 if L2 <= 0 else max(0.0, min(1.0, _dot(_sub(p, a), d) / L2))
    return _norm(_sub(p, tuple(x + t * y for x, y in zip(a, d))))


@dataclass(frozen=True)
class Piece:
    """One Bezier piece: ``pts`` are its degree + 1 control points, ``w`` their weights (None: polynomial); it covers
    the source curve's parameter interval [``u0``, ``u1``] (local parameter s ∈ [0, 1] maps linearly onto it)."""

    pts: tuple[Point, ...]
    u0: float = 0.0
    u1: float = 1.0
    w: tuple[float, ...] | None = None

    @property
    def degree(self) -> int:
        return len(self.pts) - 1

    def _homogeneous(self) -> tuple["Piece", "Piece"]:
        """(numerator, denominator) polynomial pieces of a rational piece: Σ Bᵢ wᵢ pᵢ and Σ Bᵢ wᵢ."""
        assert self.w is not None
        return (Piece(tuple(tuple(wi * c for c in p) for wi, p in zip(self.w, self.pts))),
                Piece(tuple((wi,) for wi in self.w)))

    def point(self, s: float) -> Point:
        if self.w is not None:
            num, den = self._homogeneous()
            d = den.point(s)[0]
            return tuple(c / d for c in num.point(s))
        q = list(self.pts)
        for k in range(1, len(q)):
            q = [_lerp(q[i], q[i + 1], s) for i in range(len(q) - 1)]
        return q[0]

    def deriv(self, s: float) -> Point:
        """dC/ds (local parameter)."""
        if self.w is not None:  # C' = (N' − C·D') / D
            num, den = self._homogeneous()
            d, d1 = den.point(s)[0], den.deriv(s)[0]
            return tuple((n1 - c * d1) / d for n1, c in zip(num.deriv(s), self.point(s)))
        n = self.degree
        h = [tuple(n * c for c in _sub(self.pts[i + 1], self.pts[i])) for i in range(n)]
        return Piece(tuple(h)).point(s) if n > 1 else h[0]

    def deriv2(self, s: float) -> Point:
        if self.w is not None:  # C'' = (N'' − 2·C'·D' − C·D'') / D
            num, den = self._homogeneous()
            d, d1, d2 = den.point(s)[0], den.deriv(s)[0], den.deriv2(s)[0]
            return tuple((n2 - 2 * c1 * d1 - c * d2) / d
                         for n2, c1, c in zip(num.deriv2(s), self.deriv(s), self.point(s)))
        n = self.degree
        if n < 2:
            return tuple(0.0 for _ in self.pts[0])
        h = [tuple(n * c for c in _sub(self.pts[i + 1], self.pts[i])) for i in range(n)]
        return Piece(tuple(h)).deriv(s)

    def split(self, s: float) -> tuple["Piece", "Piece"]:
        pts = self.pts if self.w is None else self._homogeneous_points()
        left, right = [pts[0]], [pts[-1]]
        q = list(pts)
        while len(q) > 1:
            q = [_lerp(q[i], q[i + 1], s) for i in range(len(q) - 1)]
            left.append(q[0])
            right.append(q[-1])
        um = self.u0 + s * (self.u1 - self.u0)
        right.reverse()
        if self.w is None:
            return Piece(tuple(left), self.u0, um), Piece(tuple(right), um, self.u1)
        return Piece._projected(left, self.u0, um), Piece._projected(right, um, self.u1)

    def _homogeneous_points(self) -> tuple[Point, ...]:
        assert self.w is not None
        return tuple((*(wi * c for c in p), wi) for wi, p in zip(self.w, self.pts))

    @staticmethod
    def _projected(hom: Sequence[Point], u0: float, u1: float) -> "Piece":
        return Piece(tuple(tuple(c / h[-1] for c in h[:-1]) for h in hom), u0, u1, tuple(h[-1] for h in hom))

    def flatness(self) -> float:
        """Upper bound of the piece's distance from its chord (convex hull property; positive weights keep it)."""
        a, b = self.pts[0], self.pts[-1]
        return max((_seg_dist(p, a, b) for p in self.pts[1:-1]), default=0.0)

    def length(self) -> float:
        def gl(pc: Piece) -> float:
            return sum(w * _norm(pc.deriv(x)) for x, w in zip(GL_X, GL_W))

        def rec(pc: Piece, whole: float, depth: int) -> float:
            a, b = pc.split(0.5)
            la, lb = gl(a), gl(b)
            if depth >= 12 or abs(la + lb - whole) <= 1e-9 * max(1.0, whole):
                return la + lb
            return rec(a, la, depth + 1) + rec(b, lb, depth + 1)

        return rec(self, gl(self), 0)

    def reversed(self) -> "Piece":
        return Piece(tuple(reversed(self.pts)), self.u0, self.u1, None if self.w is None else tuple(reversed(self.w)))


def _check_point(p: Sequence[float], dim: int, field: str) -> Point:
    if len(p) != dim:
        raise CurveError(field, f"{field}: expected {dim} coordinates, got {len(p)}")
    q = tuple(float(c) for c in p)
    if not all(math.isfinite(c) for c in q):
        raise CurveError(field, f"{field}: coordinates must be finite numbers")
    return q


def check_bspline_knots(degree: int, n_poles: int, knots: Sequence[float]) -> tuple[float, ...]:
    """Validate clamped, non-periodic knots for ``n_poles`` poles of ``degree``; returns them as floats."""
    k = tuple(float(x) for x in knots)
    want = n_poles + degree + 1
    if len(k) != want:
        raise CurveError("knots", f"knots: a degree {degree} B-spline with {n_poles} control points needs {want} knots "
                                  f"(control points + degree + 1), got {len(k)}")
    if not all(math.isfinite(x) for x in k):
        raise CurveError("knots", "knots must be finite numbers")
    if any(b < a for a, b in zip(k, k[1:])):
        raise CurveError("knots", "knots must be non-decreasing")
    if any(abs(x - k[0]) > 0 for x in k[: degree + 1]) or any(abs(x - k[-1]) > 0 for x in k[-degree - 1:]):
        raise CurveError("knots", f"knots must be clamped: the first {degree + 1} and the last {degree + 1} knots equal "
                                  "(non-periodic, the curve starts and ends on its end control points)")
    if not k[-1] > k[0]:
        raise CurveError("knots", "knots span no parameter range")
    for end, run in ((k[0], k[: degree + 2]), (k[-1], k[-degree - 2:])):  # a (p + 2)-th end value is no interior knot
        if all(x == end for x in run):
            m = sum(1 for x in k if x == end)
            raise CurveError("knots", f"knots: the end knot {end:g} repeats {m} times; a clamped degree {degree} B-spline "
                                      f"repeats each end knot exactly {degree + 1} times (degree + 1)")
    inner = k[degree + 1: -degree - 1]
    i = 0
    while i < len(inner):
        j = i
        while j < len(inner) and inner[j] == inner[i]:
            j += 1
        if j - i > degree:
            raise CurveError("knots", f"knot {inner[i]:g} repeats {j - i} times; an interior knot repeats at most {degree} "
                                      "times (degree)")
        i = j
    return k


def _bspline_pieces(degree: int, poles: Sequence[Point], knots: Sequence[float]) -> list[Piece]:
    """Exact Bezier pieces of a clamped B-spline (knot insertion until every interior knot has multiplicity p)."""
    p = degree
    P = [tuple(q) for q in poles]
    U = list(knots)
    inner = sorted(set(U[p + 1: -p - 1]))
    for u in inner:
        while U.count(u) < p:  # Boehm: insert u once into the span U[k] <= u < U[k+1] (multiplicity s so far)
            k = max(i for i in range(len(U) - 1) if U[i] <= u < U[i + 1])
            s = U.count(u)
            P = (P[: k - p + 1]
                 + [_lerp(P[i - 1], P[i], (u - U[i]) / (U[i + p] - U[i])) for i in range(k - p + 1, k - s + 1)]
                 + P[k - s:])
            U.insert(k + 1, u)
    breaks = [U[p]] + inner + [U[-p - 1]]
    return [Piece(tuple(P[j * p: j * p + p + 1]), breaks[j], breaks[j + 1]) for j in range(len(breaks) - 1)]


@dataclass(frozen=True)
class Curve:
    """A Bezier (``knots`` None) or clamped B-spline curve, held as exact Bezier ``pieces`` over its domain; ``weights``
    of a rational Bezier (None: polynomial)."""

    degree: int
    poles: tuple[Point, ...]
    knots: tuple[float, ...] | None = None
    pieces: tuple[Piece, ...] = field(default=(), compare=False, repr=False)
    weights: tuple[float, ...] | None = None

    @staticmethod
    def bezier(points: Sequence[Sequence[float]], degree: int, dim: int = 2,
               weights: Sequence[float] | None = None) -> "Curve":
        if degree not in BEZIER_DEGREES:
            raise CurveError("degree", f"degree: a Bezier curve is quadratic (2) or cubic (3), got {degree}")
        if len(points) != degree + 1:
            raise CurveError("ctrl", f"a degree {degree} Bezier curve has exactly {degree + 1} control points (start, "
                                     f"{degree - 1} between, end), got {len(points)}")
        pts = tuple(_check_point(p, dim, "ctrl") for p in points)
        w = None if weights is None else tuple(float(x) for x in weights)
        if w is not None:
            if len(w) != len(pts):
                raise CurveError("weights", f"weights: one per control point ({len(pts)}), got {len(w)}")
            if not all(math.isfinite(x) and x > 0 for x in w):
                raise CurveError("weights", "weights must be positive finite numbers")
            if all(x == 1.0 for x in w):
                w = None  # all 1: the polynomial curve
        c = Curve(degree, pts, None, (Piece(pts, 0.0, 1.0, w),), w)
        c._check_regular()
        return c

    @staticmethod
    def bspline(poles: Sequence[Sequence[float]], knots: Sequence[float], degree: int, dim: int = 2) -> "Curve":
        if degree not in BSPLINE_DEGREES:
            raise CurveError("degree", f"degree: a B-spline is of degree 2 or 3, got {degree}")
        if not BSPLINE_MIN_POLES <= len(poles) <= BSPLINE_MAX_POLES:
            raise CurveError("ctrl", f"a B-spline has {BSPLINE_MIN_POLES} to {BSPLINE_MAX_POLES} control points "
                                     f"(start, those between, end), got {len(poles)}")
        pts = tuple(_check_point(p, dim, "ctrl") for p in poles)
        k = check_bspline_knots(degree, len(pts), knots)
        c = Curve(degree, pts, k, tuple(_bspline_pieces(degree, pts, k)))
        c._check_regular()
        return c

    def _check_regular(self) -> None:
        if self.length() < 1e-6:
            raise CurveError("ctrl", "the control points coincide: the curve has no length")

    # -- evaluation ------------------------------------------------------------ #

    @property
    def domain(self) -> tuple[float, float]:
        return self.pieces[0].u0, self.pieces[-1].u1

    @property
    def start(self) -> Point:
        return self.poles[0]

    @property
    def end(self) -> Point:
        return self.poles[-1]

    def _locate(self, u: float) -> tuple[Piece, float]:
        a, b = self.domain
        u = min(max(u, a), b)
        for pc in self.pieces:
            if u <= pc.u1 or pc is self.pieces[-1]:
                return pc, (u - pc.u0) / (pc.u1 - pc.u0)
        raise AssertionError  # pragma: no cover

    def point(self, u: float) -> Point:
        pc, s = self._locate(u)
        return pc.point(s)

    def deriv(self, u: float) -> Point:
        """dC/du in the curve's own parameter."""
        pc, s = self._locate(u)
        return tuple(c / (pc.u1 - pc.u0) for c in pc.deriv(s))

    def at(self, t: float) -> Point:
        """Point at the normalized parameter t ∈ [0, 1] of the domain."""
        a, b = self.domain
        return self.point(a + t * (b - a))

    def length(self) -> float:
        return sum(pc.length() for pc in self.pieces)

    def reversed(self) -> "Curve":
        """The same curve run backwards (parameter u → a + b − u over the domain [a, b])."""
        a, b = self.domain
        knots = None if self.knots is None else tuple(a + b - k for k in reversed(self.knots))
        pieces = tuple(Piece(tuple(reversed(pc.pts)), a + b - pc.u1, a + b - pc.u0, pc.reversed().w)
                       for pc in reversed(self.pieces))
        weights = None if self.weights is None else tuple(reversed(self.weights))
        return Curve(self.degree, tuple(reversed(self.poles)), knots, pieces, weights)

    # -- certified flattening -------------------------------------------------- #

    def flat_pieces(self, eps: float = FLAT_EPS) -> list[Piece]:
        """The pieces subdivided until each lies within ``eps`` of its chord."""
        out: list[Piece] = []
        stack = list(reversed(self.pieces))
        while stack:
            pc = stack.pop()
            if pc.flatness() <= eps or pc.u1 - pc.u0 <= 1e-12 * max(1.0, abs(pc.u1)):
                out.append(pc)
            else:
                a, b = pc.split(0.5)
                stack += [b, a]
        return out

    def flatten(self, eps: float = FLAT_EPS) -> list[Point]:
        """Polyline vertices (start and end included) within ``eps`` of the curve everywhere."""
        fp = self.flat_pieces(eps)
        return [fp[0].pts[0]] + [pc.pts[-1] for pc in fp]


def gauss_legendre(fn: Callable[[float], float]) -> float:
    """∫₀¹ fn(s) ds by 5-point Gauss–Legendre (exact for polynomial integrands up to degree 9)."""
    return sum(w * fn(x) for x, w in zip(GL_X, GL_W))
