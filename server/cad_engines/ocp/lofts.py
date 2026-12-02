"""Lofts of the ``ocp`` route (R1 §2.6, §2.7). Builders take the op dict and the trace's ``api`` list and return a
raw TopoDS_Shape or a :class:`~cad_engines.ocp.Made` (sub-labels ``side<i>of<n>`` / ``start`` / ``end`` by face index).
"""

from __future__ import annotations

from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS_Shape
from OCP.TopTools import TopTools_IndexedMapOfShape

from cad_engines.ocp import Made, bounded_loft, frame, name, wire
from cad_engines.ocp.commit import checked, valid
from cad_engines.protocol import COINCIDE_TOL, fail

_CHECK = "the loft does not give one valid solid (sections twisted against each other, or a section too far from " \
         "its neighbours' shape?)"


def thru_sections(o: dict, api: list[str], solid: bool = True) -> TopoDS_Shape:
    """``loft`` with pairing ``default``: BRepOffsetAPI_ThruSections(solid, ruled, 1e-6) with OCCT's
    wire-compatibility check on (build123d ``Solid.make_loft``); not one valid solid -> loft_failed. ``solid`` False
    (surface_loft): the open shell without caps, which must be valid."""
    mk = BRepOffsetAPI_ThruSections(solid, o["ruled"], COINCIDE_TOL)
    for s in o["sections"]:
        mk.AddWire(wire(frame(s["plane"]), s["loop"], api))
    mk.Build()
    if not mk.IsDone():
        raise fail("loft_failed", "ThruSections could not be built through its sections")
    api.append(name(BRepOffsetAPI_ThruSections))
    return _checked(mk.Shape(), solid)


def _checked(shape: TopoDS_Shape, solid: bool) -> TopoDS_Shape:
    """A loft as the kernel's tool-level check accepts it: one valid solid, or (surface_loft) a valid open shell."""
    if solid:
        return checked(shape, "loft_failed", _CHECK)
    if not valid(shape):
        raise fail("loft_failed", "the open loft is not a valid shell (sections twisted against each other?)")
    return shape


def _edge_count(loop: dict) -> int:
    """The number of edges :func:`~cad_engines.ocp.wire` makes of a LOOP (the ModelSpec segment count)."""
    (kind, v), = loop.items()
    return len(v) if kind in ("polygon", "segments") else 1


def ordered(o: dict, api: list[str], solid: bool = True) -> Made:
    """``loft`` with pairing ``ordered`` (kernel ``_ordered_loft`` + ``_label_sides``): ThruSections with
    ``CheckCompatibility(False)``, every loop as stated. Sub-labels: per wire (BRepTools_WireExplorer) its edge i
    (1-based) -> ``mk.GeneratedFace(edge)`` -> ``side<i>of<n>`` (n = the first section's edge count; another count ->
    loft_failed); ``FirstShape`` / ``LastShape`` -> ``start`` / ``end`` (none without caps). Then the
    :func:`thru_sections` check."""
    mk = BRepOffsetAPI_ThruSections(solid, o["ruled"], COINCIDE_TOL)
    mk.CheckCompatibility(False)
    wires = [wire(frame(s["plane"]), s["loop"], api) for s in o["sections"]]
    for w in wires:
        mk.AddWire(w)
    mk.Build()
    if not mk.IsDone():
        raise fail("loft_failed", "the ordered loft could not be built through its sections")
    api.append(name(BRepOffsetAPI_ThruSections))
    shape, n = mk.Shape(), _edge_count(o["sections"][0]["loop"])
    index = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, index)
    subs: dict[int, str] = {}

    def label(face, sub: str) -> None:
        k = 0 if face.IsNull() else index.FindIndex(face)
        if k:
            subs[k - 1] = sub

    for k, w in enumerate(wires):
        edges, i = BRepTools_WireExplorer(w), 0
        while edges.More():
            i += 1
            label(mk.GeneratedFace(edges.Current()), f"side{i}of{n}")
            edges.Next()
        if i != n:
            raise fail("loft_failed", f"section {k + 1} gives {i} edges for its {n} segments")
    label(mk.FirstShape(), "start")
    label(mk.LastShape(), "end")
    return Made(_checked(shape, solid), subs=subs)


def bounded_c1(o: dict, api: list[str], solid: bool = True) -> Made:
    """``loft`` with interpolation ``bounded_c1``: :func:`cad_engines.ocp.bounded_loft.make_bounded_loft` on the op's
    sections (C1 patches sewn into one solid, or without caps one open shell; every face labelled); failure:
    loft_failed."""
    body, subs = bounded_loft.make_bounded_loft(o["sections"], closed=solid)
    api += [name(c) for c in bounded_loft.CALLS]
    return Made(body, subs=subs)
