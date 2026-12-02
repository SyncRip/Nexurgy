"""The ``bounded_c1`` loft on protocol data (R1 §2.7, §7; moved from ``app/cad/bounded_loft.make_bounded_loft``).

In the first section's frame the axial coordinate is linear in station and every transverse point follows the same
H(t) = 3t^2 - 2t^3, so each patch is an exact tensor-product B-spline: u the section piece (its Bezier poles and
weights), v 4 poles ``p0, p0 + h/3 n, p3 - h/3 n, p3`` over the station interval. Zero transverse station derivatives
give C1 joins; corners stay corners. The validation of the sections (``app/cad/bounded_loft.bounded_sections``, the
protocol's ``_bounded``) happens before; this builds the declared law and never heals, clips, retries or relaxes.
OCP + stdlib only.
"""

from __future__ import annotations

from OCP.BRep import BRep_Tool
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_Sewing,
)
from OCP.Geom import Geom_BSplineSurface
from OCP.gp import gp_Vec
from OCP.TColgp import TColgp_Array2OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal, TColStd_Array2OfReal
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedMapOfShape

from cad_engines.ocp import frame, uv
from cad_engines.ocp.commit import valid, volume
from cad_engines.protocol import MIN_VOLUME, fail

PRECISION = 1e-7  # construction / sewing tolerance (app CONSTRUCTION_PRECISION)
CALLS = (Geom_BSplineSurface, BRepBuilderAPI_MakeFace, BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid)


def _array(cls, values):
    arr = cls(1, len(values))
    for i, value in enumerate(values, 1):
        arr.SetValue(i, value)
    return arr


def _faces(shape: TopoDS_Shape) -> TopTools_IndexedMapOfShape:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, found)
    return found


def _failed(what: str):
    return fail("loft_failed", f"bounded_c1 loft failed: {what}")


def make_bounded_loft(sections: list[dict], closed: bool = True) -> tuple[TopoDS_Shape, dict[int, str]]:
    """``sections``: ``[{"plane": PLANE, "pieces": [[PIECE, ...] per segment]}, ...]`` (protocol bounded_c1 form,
    PIECE ``{"poles": [[u, v], ...], "weights": [...]}``). Returns the solid and its sub-labels by face index
    (TopExp order): ``side<e>of<n>`` for the patches of segment e (1-based), ``start`` / ``end`` for the caps.
    ``closed`` False (surface_loft): no caps, the side patches sewn into one open shell. Raises loft_failed."""
    axes = [frame(s["plane"]) for s in sections]
    n_axis, o0 = gp_Vec(axes[0].Direction()), axes[0].Location()
    stations = [gp_Vec(o0, ax.Location()).Dot(n_axis) for ax in axes]
    n_edges = len(sections[0]["pieces"])
    sew = BRepBuilderAPI_Sewing(PRECISION, True, True, True, False)
    patches, labels = [], []
    for span in range(len(sections) - 1):
        h = stations[span + 1] - stations[span]
        lift = n_axis.Multiplied(h / 3)
        rows = zip(sections[span]["pieces"], sections[span + 1]["pieces"])
        for edge, (aa, bb) in enumerate(rows):
            for a, b in zip(aa, bb):
                n = len(a["poles"])
                poles, weights = TColgp_Array2OfPnt(1, n, 1, 4), TColStd_Array2OfReal(1, n, 1, 4)
                for u, (pa, pb, w) in enumerate(zip(a["poles"], b["poles"], a["weights"]), 1):
                    p0, p3 = uv(axes[span], pa), uv(axes[span + 1], pb)
                    for v, p in enumerate((p0, p0.Translated(lift), p3.Translated(lift.Reversed()), p3), 1):
                        poles.SetValue(u, v, p)
                        weights.SetValue(u, v, float(w))
                surf = Geom_BSplineSurface(poles, weights, _array(TColStd_Array1OfReal, [0.0, 1.0]),
                                           _array(TColStd_Array1OfReal, [stations[span], stations[span + 1]]),
                                           _array(TColStd_Array1OfInteger, [n, n]),
                                           _array(TColStd_Array1OfInteger, [4, 4]), n - 1, 3)
                mk = BRepBuilderAPI_MakeFace(surf, PRECISION)
                if not mk.IsDone():
                    raise _failed("side face construction failed")
                side = mk.Face()
                sew.Add(side)
                labels.append((side, f"side{edge + 1}of{n_edges}"))
                patches.append((span, surf))
    caps = ((0, stations[0], True, "start"), (len(sections) - 2, stations[-1], False, "end")) if closed else ()
    for span, v, reverse, label in caps:
        mw = BRepBuilderAPI_MakeWire()
        for i, surf in patches:
            if i == span:
                mw.Add(BRepBuilderAPI_MakeEdge(surf.VIso(v)).Edge())
        if not mw.IsDone():
            raise _failed("cap boundary construction failed")
        mk = BRepBuilderAPI_MakeFace(mw.Wire(), True)
        if not mk.IsDone():
            raise _failed("planar cap construction failed")
        cap = mk.Face()
        if reverse:
            cap.Reverse()
        sew.Add(cap)
        labels.append((cap, label))
    sew.Perform()
    body = sew.SewedShape()
    if not closed:
        if body.ShapeType() not in (TopAbs_SHELL, TopAbs_FACE) or not valid(body):
            raise _failed("patches did not form one valid open shell")
    else:
        if body.ShapeType() != TopAbs_SHELL or not BRep_Tool.IsClosed_s(body):
            raise _failed("patches did not form one closed shell")
        mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(body))
        if not mk.IsDone():
            raise _failed("solid construction failed")
        body = mk.Solid()
        if volume(body) < 0:  # the outward orientation changes no surface or tolerance
            body = TopoDS.Solid_s(body.Reversed())
        if not valid(body) or not volume(body) > MIN_VOLUME:
            raise _failed("does not give one valid positive-volume solid")
    index, subs = _faces(body), {}
    for f, label in labels:
        changed = sew.ModifiedSubShape(f)
        made = _faces(changed if not changed.IsNull() else f)
        for i in range(1, made.Extent() + 1):
            k = index.FindIndex(made.FindKey(i))
            if k:
                subs[k - 1] = label
    if len(subs) != index.Extent():
        raise _failed("could not preserve every side/cap face label")
    return body, subs
