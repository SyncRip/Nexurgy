"""OCCT construction of a space sweep (surface S1, task 10-27-surface-modeling design §1.3 / §3).

Shared, like :mod:`app.cad.coil_occ`, by the kernel (frames from :mod:`app.cad.space_path`) and the requirement
checker's reference solid (its own RK4 frames, :mod:`app.cad.conformance_w3`): the caller supplies the frame law as
points of an auxiliary spine, so this module never decides where the section stands.

- The OCP construction (path wire, auxiliary spine, pipe) lives in :mod:`cad_engines.ocp.space_sweep` (one
  implementation for the kernel, the checker and the ``ocp`` worker); :func:`make_pipe` hands it the path as protocol
  curves (:func:`curve_dict`: a line, or the exact B-spline of each :class:`app.cad.curves.Curve`, a Bezier as its
  one-span B-spline on [0, 1], which the builder makes the ``Geom_BezierCurve`` again). :func:`curve_edge` stays here for the curve segments of the kernel's sketches.
- The section is swept by ``BRepOffsetAPI_MakePipeShell`` with the auxiliary spine in plane mode
  (``SetMode(aux, False, BRepFill_NoContact)``): at every path point P OCCT intersects the path's normal plane with the
  auxiliary curve in Q and turns the section so that its u axis points along PQ. The auxiliary curve interpolates
  C(s) + d·x(s) (cubic, by arc length), so PQ ⟂ T exactly and the section turns as the frame law says, to the
  interpolation error over d (below 0.001° on the G01 path).
- Curvilinear-equivalence mode is not used: it pairs P and Q by the ratio of arc lengths, and the offset curve's arc
  length differs from the path's by d·∫κ along it, which tilts the section out of the normal plane (probe on G01 with a
  30° twist: 0.16° in-plane error and a 4 % smaller section; CorrectedFrenet fails on that path and ConstantBiNormal is
  another law).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.TColStd import TColStd_Array1OfReal, TColStd_Array1OfInteger
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.Geom import Geom_BezierCurve, Geom_BSplineCurve
from OCP.gp import gp_Pnt

from cad_engines.ocp import space_sweep as occ_sweep
from cad_engines.protocol import PlanError

from .curves import Curve


class SpaceSweepBuildError(Exception):
    pass


def _same(*p: float) -> Sequence[float]:
    return p


def _distinct(knots: Sequence[float]) -> tuple[list[float], list[int]]:
    distinct: list[float] = []
    mults: list[int] = []
    for k in knots:
        if distinct and k == distinct[-1]:
            mults[-1] += 1
        else:
            distinct.append(float(k))
            mults.append(1)
    return distinct, mults


def curve_edge(c: Curve, to3: Callable[..., Sequence[float]] = _same) -> Any:
    """The exact OCCT edge of a curve: a line (degree 1), a Bezier (no knots; rational when it has weights) or a clamped B-spline (its knots as
    distinct values with multiplicities). ``to3`` maps the poles to world points: the identity for a 3D path, a sketch
    frame's ``point`` for a 2D segment (an affine map, so the curve maps exactly)."""
    if c.degree == 1:
        return BRepBuilderAPI_MakeEdge(gp_Pnt(*to3(*c.start)), gp_Pnt(*to3(*c.end))).Edge()
    poles = TColgp_Array1OfPnt(1, len(c.poles))
    for i, p in enumerate(c.poles):
        poles.SetValue(i + 1, gp_Pnt(*to3(*p)))
    if c.knots is None and c.weights is not None:
        weights = TColStd_Array1OfReal(1, len(c.weights))
        for i, w in enumerate(c.weights):
            weights.SetValue(i + 1, w)
        return BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles, weights)).Edge()
    if c.knots is None:
        return BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles)).Edge()
    distinct, mults = _distinct(c.knots)
    kn, mu = TColStd_Array1OfReal(1, len(distinct)), TColStd_Array1OfInteger(1, len(distinct))
    for i, (k, m) in enumerate(zip(distinct, mults)):
        kn.SetValue(i + 1, k)
        mu.SetValue(i + 1, m)
    return BRepBuilderAPI_MakeEdge(Geom_BSplineCurve(poles, kn, mu, c.degree)).Edge()


def bspline_dict(c: Curve) -> dict:
    """A Bezier or B-spline (2D or 3D poles) as the protocol BSPLINE :func:`cad_engines.ocp.curve_edge` builds: a
    Bezier = its one-span B-spline (knots [0, 1], multiplicity degree + 1, its weights or 1); a B-spline = distinct
    knots with multiplicities, weights 1. The one serializer of the kernel side and the planner."""
    poles = [[float(x) + 0.0 for x in p] for p in c.poles]
    if c.knots is None:
        n = c.degree + 1
        return {"degree": c.degree, "poles": poles, "weights": [float(w) for w in c.weights or [1.0] * n],
                "knots": [0.0, 1.0], "mults": [n, n]}
    knots, mults = _distinct(c.knots)
    return {"degree": c.degree, "poles": poles, "weights": [1.0] * len(poles), "knots": knots, "mults": mults}


def curve_dict(c: Curve) -> dict:
    """A 3D path curve as the protocol space curve :func:`cad_engines.ocp.space_sweep.curve_edge` builds: degree 1 =
    the line from start to end, else :func:`bspline_dict`."""
    if c.degree == 1:
        return {"line": [[float(x) + 0.0 for x in c.start], [float(x) + 0.0 for x in c.end]]}
    return {"bspline": bspline_dict(c)}


def make_pipe(curves: Sequence[Curve], section: Any, params: Sequence[float], points: Sequence[Sequence[float]]) -> Any:
    """The built ``BRepOffsetAPI_MakePipeShell`` (its ``Shape()`` one valid solid; ``Generated`` / ``FirstShape`` /
    ``LastShape`` name the faces) of ``section`` (a closed wire placed at the path start in the frame law's start
    frame) along the exact path of ``curves``, turned by the auxiliary spine through ``points``
    (:func:`cad_engines.ocp.space_sweep.make_pipe`). Raises :class:`SpaceSweepBuildError`."""
    try:
        return occ_sweep.make_pipe([curve_dict(c) for c in curves], section, params, points)
    except PlanError as exc:
        raise SpaceSweepBuildError(str(exc)) from exc
