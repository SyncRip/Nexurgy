"""Measurements of plain OCP shapes: volume, area, length, centre, bounding box, distance and the build metrics.

:func:`volume` / :func:`area` / :func:`length` are OCCT's global properties (``BRepGProp``) as build123d reads them;
the precise volume of the save path is :func:`app.cad.bounds.volume`. :func:`center` is the centre of mass by the
shape's dimension (edges and wires: of the curve; faces and shells: of the surface; solids: of the volume; a compound:
of its highest-dimension content), build123d ``center(CenterOf.MASS)``. :func:`bbox` is build123d's
``bounding_box()``: the optimal box of the exact geometry (``BRepBndLib::AddOptimal``, no triangulation, no shape
tolerance), zeros for an empty shape. :func:`distance` is the minimum distance between a shape and another shape or
a point (``BRepExtrema_DistShapeShape``, build123d ``distance_to``).

:func:`compute_metrics` is the kernel's exact metrics of a built solid (``Metrics``): validity, solid / face / edge
counts (edges without degenerated ones), the precise volume of its solids, area, the tightened box of
:func:`app.cad.bounds.tight_bounds` and the centre of mass, rounded to 1e-6.
"""

from __future__ import annotations

from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.TopAbs import (TopAbs_COMPOUND, TopAbs_COMPSOLID, TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID,
                        TopAbs_VERTEX, TopAbs_WIRE)
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS_Shape

from ..results import BBox, Metrics
from . import topo
from . import vec as v

_LINEAR, _SURFACE, _VOLUME = BRepGProp.LinearProperties_s, BRepGProp.SurfaceProperties_s, BRepGProp.VolumeProperties_s
_BY_TYPE = {TopAbs_EDGE: _LINEAR, TopAbs_WIRE: _LINEAR, TopAbs_FACE: _SURFACE, TopAbs_SHELL: _SURFACE,
            TopAbs_SOLID: _VOLUME, TopAbs_COMPSOLID: _VOLUME}


def _props(shape: Any, calc: Any) -> GProp_GProps:
    props = GProp_GProps()
    calc(topo.shape_of(shape), props)
    return props


def volume(shape: Any) -> float:
    return _props(shape, _VOLUME).Mass()


def area(shape: Any) -> float:
    return _props(shape, _SURFACE).Mass()


def length(shape: Any) -> float:
    return _props(shape, _LINEAR).Mass()


def _has(shape: Any, kind: Any) -> bool:
    return TopExp_Explorer(shape, kind).More()


def center(shape: Any) -> v.P3:
    """Centre of mass by dimension (module doc); a vertex is its point."""
    s = topo.shape_of(shape)
    t = s.ShapeType()
    if t == TopAbs_VERTEX:
        return topo.vertex_point(s)
    if t == TopAbs_COMPOUND:
        calc = _VOLUME if _has(s, TopAbs_SOLID) else _SURFACE if _has(s, TopAbs_FACE) else _LINEAR
    else:
        calc = _BY_TYPE[t]
    return v.vec(_props(s, calc).CentreOfMass())


def bbox(shape: Any) -> tuple[v.P3, v.P3]:
    """(lo, hi) corners of the optimal box of the exact geometry; zeros for an empty shape."""
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(topo.shape_of(shape), box, False, False)
    if box.IsVoid():
        return v.vec(0, 0, 0), v.vec(0, 0, 0)
    x0, y0, z0, x1, y1, z1 = box.Get()
    return v.vec(x0, y0, z0), v.vec(x1, y1, z1)


def diagonal(shape: Any) -> float:
    lo, hi = bbox(shape)
    return v.dist(lo, hi)


def distance(shape: Any, other: Any) -> float:
    """Minimum distance from ``shape`` to another shape or to a point (3-sequence)."""
    if not isinstance(other, TopoDS_Shape) and not hasattr(other, "wrapped"):
        other = BRepBuilderAPI_MakeVertex(v.pnt(other)).Vertex()
    return BRepExtrema_DistShapeShape(topo.shape_of(shape), topo.shape_of(other)).Value()


def _r6(x: float) -> float:
    return round(float(x), 6) + 0.0


def compute_metrics(shape: Any) -> Metrics:
    """Exact (B-rep) metrics of a solid (or of a surface result: the volume is that of its solids only, as the worker's
    ``occ_io.measure``). The box is the optimal one, tightened on trimmed free-form faces
    (:func:`app.cad.bounds.tight_bounds`: ground coil ends)."""
    from ..bounds import tight_bounds
    from ..bounds import volume as precise_volume
    from ..meshing import bbox_dict

    s = topo.shape_of(shape)
    lo, hi = tight_bounds(s)
    com = center(s)
    return Metrics(
        valid=topo.is_valid(s),
        solids=len(topo.solids(s)),
        faces=len(topo.faces(s)),
        edges=len(topo.edges(s)),
        volume_mm3=_r6(precise_volume(topo.compound(topo.solids(s)))),  # of its solids: a face / open shell has none
        area_mm2=_r6(area(s)),
        bbox=BBox(**bbox_dict(list(lo), list(hi))),
        center_of_mass=[_r6(com[0]), _r6(com[1]), _r6(com[2])],
    )
