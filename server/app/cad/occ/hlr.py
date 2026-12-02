"""Exact hidden-line removal of a shape seen from a viewpoint (``HLRBRep_Algo`` + ``HLRBRep_HLRToShape``), build123d's
``project_to_viewport``. The polygonal variant for meshed geometry is :mod:`app.cad.hlr_poly`.

:func:`project` looks from ``origin`` towards ``look_at`` with screen +Y along ``up`` (orthographic; a perspective
projection with ``focus``). The camera frame is ``gp_Ax2`` at ``origin`` whose Z points from ``look_at`` to ``origin``
and whose Y direction is ``up``. It returns ``(visible, hidden)`` edge lists in the camera's projection plane
(x, y = screen coordinates, z = 0): visible = sharp, smooth (G1) and outline edges in that order, hidden = sharp,
outline and smooth edges, each as ``TopExp_Explorer`` lists them from the result compounds (no de-duplication), with
3D curves rebuilt (``BRepLib::BuildCurves3d``, tolerance 1e-6) so curve adaptors work on them.

:func:`project_each` runs one hidden-line removal of several shapes from a given camera frame (they hide one another,
as in an assembly view) and reads the same edge lists back per shape.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from OCP.BRepLib import BRepLib
from OCP.gp import gp_Ax1, gp_Ax2
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Edge

from . import topo
from . import vec as v


def camera(origin: Sequence[float], up: Sequence[float], look_at: Sequence[float]) -> gp_Ax2:
    """The camera frame of :func:`project`."""
    ax = gp_Ax2()
    ax.SetAxis(gp_Ax1(v.pnt(origin), v.gdir(v.unit(v.vec(origin) - v.vec(look_at)))))
    ax.SetYDirection(v.gdir(v.unit(up)))
    return ax


def _edges(compound: Any) -> list[TopoDS_Edge]:
    out = []
    if compound.IsNull():
        return out
    exp = TopExp_Explorer(compound, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge_s(exp.Current())
        BRepLib.BuildCurves3d_s(edge, topo.TOLERANCE)
        out.append(edge)
        exp.Next()
    return out


def project(shape: Any, origin: Sequence[float], up: Sequence[float], look_at: Sequence[float],
            focus: float | None = None) -> tuple[list[TopoDS_Edge], list[TopoDS_Edge]]:
    """``(visible, hidden)`` projected edges of ``shape`` (module doc)."""
    algo = HLRBRep_Algo()
    algo.Add(topo.shape_of(shape))
    ax = camera(origin, up, look_at)
    algo.Projector(HLRAlgo_Projector(ax, focus) if focus else HLRAlgo_Projector(ax))
    algo.Update()
    algo.Hide()
    out = HLRBRep_HLRToShape(algo)
    visible = [e for c in (out.VCompound(), out.Rg1LineVCompound(), out.OutLineVCompound()) for e in _edges(c)]
    hidden = [e for c in (out.HCompound(), out.OutLineHCompound(), out.Rg1LineHCompound()) for e in _edges(c)]
    return visible, hidden


def project_each(shapes: Sequence[Any], ax: gp_Ax2, hidden: bool = True) -> list[tuple[list[TopoDS_Edge], list[TopoDS_Edge]]]:
    """``(visible, hidden)`` edges of each of ``shapes`` from one HLR of them all, seen from the camera frame ``ax``
    (:func:`camera`); ``hidden=False`` leaves every hidden list empty."""
    algo = HLRBRep_Algo()
    shapes = [topo.shape_of(s) for s in shapes]
    for s in shapes:
        algo.Add(s)
    algo.Projector(HLRAlgo_Projector(ax))
    algo.Update()
    algo.Hide()
    out = HLRBRep_HLRToShape(algo)
    return [([e for c in (out.VCompound(s), out.Rg1LineVCompound(s), out.OutLineVCompound(s)) for e in _edges(c)],
             [e for c in (out.HCompound(s), out.OutLineHCompound(s), out.Rg1LineHCompound(s)) for e in _edges(c)]
             if hidden else []) for s in shapes]
