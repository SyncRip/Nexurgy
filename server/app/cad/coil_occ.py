"""OCCT construction of a coil (:mod:`app.cad.coil`) — the kernel's ``coil`` op and the requirement checker's
reference solid for the volume accounting (no build123d, so :mod:`app.cad.conformance_w3` can use it).

The OCP construction lives in :mod:`cad_engines.ocp.coil` (one implementation for the kernel, the checker and the
``ocp`` worker); this module turns a :class:`~app.cad.coil.CoilLaw` and its frame into that builder's plain data
(:func:`coil_data`, the same numbers the planner sends as the protocol ``coil`` op). The centre line is exact: a
degree-2 B-spline in the turn parameter t, drawn in the (angle, height) parameters of the cylinder of the mean radius
(angle linear in t, height piecewise quadratic and C1, one quadratic Bézier per span of the pitch law), turned into a
3D edge. The section is placed normal to it at the start with its first axis radially outward, and swept in the Frenet
frame; ground ends are the intersection with the slab 0 ≤ z ≤ length of the coil frame.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.TopAbs import TopAbs_IN

from cad_engines.ocp import coil as occ_coil
from cad_engines.protocol import PlanError

from .coil import CoilLaw
from .sketch import Frame


class CoilBuildError(Exception):
    pass


def _l(v: Sequence[float]) -> list[float]:
    return [float(c) + 0.0 for c in v]


def coil_data(law: CoilLaw, f: Frame, kind: str, mm: float = 1.0) -> dict:
    """The coil as plain data (:func:`cad_engines.ocp.coil.coil_solid`, the protocol ``coil`` op): the cylinder
    ``plane`` (origin on the axis in the seating plane, normal = axis, xdir = start reference) and ``radius``, the
    centre line in the cylinder's parameters, the section at its start (normal = tangent T, xdir = first axis U,
    so the plane's second axis is V = T x U; circle of diameter s_rad or the s_rad x s_ax rectangle) and the ground
    slab (radius R + s_rad + 1 mm, ``mm`` = one millimetre in the law's units)."""
    tt, uu, _ = law.frame(0.0)
    a, b = law.s_rad / 2.0, law.s_ax / 2.0
    loop = {"circle": {"c": [0.0, 0.0], "r": a}} if kind == "circle" else {"polygon": [[-a, -b], [a, -b], [a, b], [-a, b]]}
    section = {"plane": {"origin": _l(f.point(*law.point(0.0))), "normal": _l(f.vector(*tt)), "xdir": _l(f.vector(*uu))},
               "loop": loop}
    slab = {"length": law.length, "r": law.radius + law.s_rad + 1.0 * mm} if law.ground else None
    return {"plane": {"origin": _l(f.origin), "normal": _l(f.z), "xdir": _l(f.x)}, "radius": law.radius,
            "centre": law.centre_line(), "section": section, "slab": slab}


class RobustInside:
    """Point-in-solid by majority vote of the solid classifier and ray parity along four skew directions. The
    classifier alone misjudges some points inside long swept B-spline faces (its ray grazes a seam); a coil check must
    not fail on that."""

    DIRS = ((0.5773502692, 0.5773502692, 0.5773502692), (-0.2672612419, 0.5345224838, 0.8017837257),
            (0.8164965809, -0.4082482905, 0.4082482905), (-0.4472135955, -0.8944271910, 0.0))

    def __init__(self, shape: Any):
        self.shape = getattr(shape, "wrapped", shape)
        self._cls = BRepClass3d_SolidClassifier(self.shape)
        self._int = IntCurvesFace_ShapeIntersector()
        self._int.Load(self.shape, 1e-7)

    def __call__(self, p: Sequence[float]) -> bool:
        pt = gp_Pnt(float(p[0]), float(p[1]), float(p[2]))
        self._cls.Perform(pt, 1e-7)
        yes = int(self._cls.State() == TopAbs_IN)
        no = 1 - yes
        for d in self.DIRS:  # stop as soon as three of the five votes agree
            self._int.Perform(gp_Lin(pt, gp_Dir(*d)), 0.0, 1e9)
            hits = sum(1 for k in range(self._int.NbPnt()) if self._int.WParameter(k + 1) > 1e-9)
            yes, no = yes + hits % 2, no + 1 - hits % 2
            if yes >= 3 or no >= 3:
                break
        return yes >= 3


def coil_solid(law: CoilLaw, f: Frame, kind: str) -> Any:
    """The coil as one OCCT solid in the frame ``f`` (origin on the axis in the seating plane, z = axis, x = start
    reference); ``kind`` is the section kind (circle / rect). Raises :class:`CoilBuildError`."""
    d = coil_data(law, f, kind)
    try:
        return occ_coil.coil_solid(d["plane"], d["radius"], d["centre"], occ_coil.section_wire(d["section"]), d["slab"])
    except PlanError as exc:
        raise CoilBuildError(str(exc)) from exc
