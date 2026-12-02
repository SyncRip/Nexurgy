"""Revolves, sweeps and coils of the ``ocp`` route (R1 §2.2-2.5), with the in-process kernel's constructions. Every
builder takes the op dict and the trace's ``api`` list and returns a raw TopoDS_Shape or a
:class:`~cad_engines.ocp.Made` (first-body sub-labels); run.Build COMMITs it.

Profiles with inner loops are the kernel's sketch faces (:func:`cad_engines.ocp.face`: each hole cut out of the
outline by a 2D boolean + CLEAN), so a hole drawn as two arcs becomes one circular edge as in the kernel. OCCT failures inside a
builder become the kernel's code for that op (revolve_failed, sweep_failed, space_sweep_failed, coil_failed).
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire, BRepBuilderAPI_RightCorner
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipeShell
from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GC import GC_MakeArcOfCircle, GC_MakeSegment
from OCP.gp import gp_Ax1, gp_Ax3
from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS, TopoDS_Shape, TopoDS_Wire
from OCP.TopTools import TopTools_IndexedMapOfShape

from cad_engines.ocp import Made, boolean, direction, face, frame, name, point, wire
from cad_engines.ocp.coil import coil_solid, section_wire
from cad_engines.ocp.commit import checked, clean, keep_solids, volume
from cad_engines.ocp.space_sweep import make_pipe
from cad_engines.protocol import MIN_VOLUME, PlanError, fail


@contextmanager
def _failing(code: str, what: str) -> Iterator[None]:
    """An OCCT exception inside the block is the op's kernel failure ``code``; protocol errors pass unchanged."""
    try:
        yield
    except PlanError:
        raise
    except Exception as exc:  # OCP maps OCCT failures to plain exceptions
        raise fail(code, f"{what} failed: {type(exc).__name__}: {exc}") from exc


def _shapes(shape: TopoDS_Shape, kind) -> list[TopoDS_Shape]:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


def _revolve(prof, axis: gp_Ax1, angle: float, api: list[str]) -> TopoDS_Shape:
    api.append(name(BRepPrimAPI_MakeRevol))
    try:
        mk = BRepPrimAPI_MakeRevol(prof, axis) if angle >= 360 else BRepPrimAPI_MakeRevol(prof, axis, math.radians(angle))
        return mk.Shape()
    except Exception as exc:
        raise fail("revolve_failed", f"revolve failed: {type(exc).__name__}: {exc}") from exc


def revolve_profile(o: dict, api: list[str]) -> TopoDS_Shape:
    """``revolve`` with ``profile`` (kernel ``bd.Solid.revolve(face, angle, Axis(origin, axis))``): the profile face
    on ``gp_Ax3(origin, N = dir x radial, X = dir)``, so (u, v) -> origin + u*dir + v*radial, turned by
    ``BRepPrimAPI_MakeRevol`` right-handed about ``dir``. Failures: invalid_profile, revolve_failed."""
    origin, d, radial = point(o["axis"]["origin"]), direction(o["axis"]["dir"]), direction(o["radial"])
    prof = face(gp_Ax3(origin, d.Crossed(radial), d), o["profile"], api)
    return _revolve(prof, gp_Ax1(origin, d), float(o["angle"]), api)


def _chain(segments: list[dict], api: list[str]) -> TopoDS_Wire:
    mk = BRepBuilderAPI_MakeWire()
    for seg in segments:
        (k, v), = seg.items()
        curve = GC_MakeSegment(*map(point, v)) if k == "line" else GC_MakeArcOfCircle(*map(point, v))
        if not curve.IsDone():
            raise fail("sweep_failed", f"path {k} through {v} is degenerate")
        mk.Add(BRepBuilderAPI_MakeEdge(curve.Value()).Edge())
    if not mk.IsDone():
        raise fail("sweep_failed", "the sweep path does not form one connected wire")
    api += [name(GC_MakeSegment), name(GC_MakeArcOfCircle), name(BRepBuilderAPI_MakeWire)]
    return mk.Wire()


def chain_sweep(o: dict, api: list[str]) -> TopoDS_Shape:
    """``sweep`` along a line / arc ``segments`` chain (kernel ``bd.Solid.sweep(face, wire, transition=RIGHT)``): the
    wires of the profile face (:func:`cad_engines.ocp.face`), each by BRepOffsetAPI_MakePipeShell (corrected Frenet, right
    corners) + MakeSolid, the outer solid minus all inner ones in ONE cut, CLEAN; not one valid solid above
    MIN_VOLUME -> sweep_failed."""
    spine, prof = _chain(o["path"]["segments"], api), face(frame(o["plane"]), o["profile"], api)
    outer = BRepTools.OuterWire_s(prof)
    inner = [w for w in _shapes(prof, TopAbs_WIRE) if not w.IsSame(outer)]
    api.append(name(BRepOffsetAPI_MakePipeShell))

    def solid(w: TopoDS_Shape) -> TopoDS_Shape:
        shell = BRepOffsetAPI_MakePipeShell(spine)
        shell.SetMode(False)  # corrected Frenet
        shell.SetTransitionMode(BRepBuilderAPI_RightCorner)
        shell.Add(TopoDS.Wire_s(w), False, False)
        shell.Build()
        if not shell.IsDone() or not shell.MakeSolid():
            raise fail("sweep_failed", "MakePipeShell failed")
        return shell.Shape()

    with _failing("sweep_failed", "sweep"):
        out, holes = solid(outer), [solid(w) for w in inner]
        if holes:
            cut = boolean(BRepAlgoAPI_Cut, out, holes, "sweep_failed", api)
            kept = keep_solids(cut.Shape())
            if kept is None:
                raise fail("sweep_failed", "cutting the inner loops leaves no material")
            out = clean(kept)[0]
    return checked(out, "sweep_failed", "the sweep does not give a valid solid (does the section fold on a tight arc?)")


def _loop_edges(loop: dict) -> int:
    """Edges of a LOOP's wire (:func:`wire`): one for a circle / ellipse, one per polygon side or segment."""
    (kind, v), = loop.items()
    return 1 if kind in ("circle", "ellipse") else len(v)


def space_sweep(o: dict, api: list[str]) -> Made:
    """``sweep`` with ``path.space`` (kernel ``_space_sweep_tool``): the section wire of ``profile.outer`` on ``plane``
    swept by :func:`~cad_engines.ocp.space_sweep.make_pipe`. Sub-labels: the faces ``Generated`` by section edge i
    (BRepTools_WireExplorer order, 1-based) are ``side<i>of<n>``, the faces of FirstShape / LastShape ``start`` /
    ``end``. Failures: space_sweep_failed (no valid solid above MIN_VOLUME, edge count != n)."""
    outer, sp = o["profile"]["outer"], o["path"]["space"]
    section = wire(frame(o["plane"]), outer, api)
    with _failing("space_sweep_failed", "space sweep"):
        pipe = make_pipe(sp["curves"], section, sp["aux"]["params"], sp["aux"]["points"], api)
        shape = pipe.Shape()
        if volume(shape) <= MIN_VOLUME:
            raise fail("space_sweep_failed", "the space sweep gives no material")
        index = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, TopAbs_FACE, index)
        subs: dict[int, str] = {}
        n, i, edges = _loop_edges(outer), 0, BRepTools_WireExplorer(section)
        while edges.More():
            i += 1
            for f in pipe.Generated(edges.Current()):
                if not f.IsNull() and index.FindIndex(f):
                    subs[index.FindIndex(f) - 1] = f"side{i}of{n}"
            edges.Next()
        if i != n:
            raise fail("space_sweep_failed", f"space sweep: the section gives {i} edges for its {n} segments")
        for cap, label in ((pipe.FirstShape(), "start"), (pipe.LastShape(), "end")):
            for f in [] if cap.IsNull() else _shapes(cap, TopAbs_FACE):
                if index.FindIndex(f):
                    subs[index.FindIndex(f) - 1] = label
    return Made(shape, subs=subs)


def coil(o: dict, api: list[str]) -> TopoDS_Shape:
    """``coil`` (kernel ``_coil_tool``): :func:`~cad_engines.ocp.coil.coil_solid` of the op's plane, radius, centre
    line, section wire (``section.loop`` on ``section.plane``) and slab. Failures: coil_failed (not one solid above
    MIN_VOLUME, invalid)."""
    sec = o["section"]
    section = section_wire(sec, api)
    with _failing("coil_failed", "coil sweep"):
        shape = coil_solid(o["plane"], o["radius"], o["centre"], section, o.get("slab"), api)
    return checked(shape, "coil_failed", "the coil does not give a valid solid (section too large for the coil?)")
