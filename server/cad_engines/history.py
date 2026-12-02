"""Face labels of a worker result: which op made each face of the written part (R1 §4). OCP + stdlib only.

A LABEL is ``{"origin": op id | None, "sub": str | None, "source": int | None}`` (kernel ``face_regions`` label:
origin op, sub-label such as ``side0of4`` / ``start`` / ``end``, face index of the edit input / prepared base it
descends from). ``labels`` lists one per face of the written part in ``TopExp::MapShapes(TopAbs_FACE)`` order.

Two methods:
* ``history`` (:class:`Tracker`, the ``ocp`` route; ``route_ocp.labeller``): the port of
  ``app/cad/face_regions.FaceTracker`` + ``match_faces``: per op its maker's ``BRepTools_History`` (booleans:
  ``alg.History()`` merged with CLEAN's; fillet / chamfer: :func:`record`; shell: :func:`offset_record`; ShapeFix and
  a missing record: carried by signature = surface type + centre within :func:`sig_tolerance` + area within
  :data:`AREA_REL_TOL` relative). A face kept, trimmed or split from one input face keeps that face's label; a face
  of a fresh tool, or one the op made from nothing (a fillet, a shell wall), is the op's; a face merged from faces
  with different labels keeps only the fields they agree on. A label is never guessed.
* ``geometric`` (:func:`label_geometric`, every other route): faces matched to the op whose tool surface they lie on.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools, BRepTools_History
from OCP.GeomAbs import (GeomAbs_BezierSurface, GeomAbs_BSplineSurface, GeomAbs_Cone, GeomAbs_Cylinder,
                         GeomAbs_OffsetSurface, GeomAbs_OtherSurface, GeomAbs_Plane, GeomAbs_Sphere,
                         GeomAbs_SurfaceOfExtrusion, GeomAbs_SurfaceOfRevolution, GeomAbs_Torus)
from OCP.gp import gp_Pnt, gp_Pnt2d
from OCP.GProp import GProp_GProps
from OCP.IntTools import IntTools_FClass2d
from OCP.ShapeAnalysis import ShapeAnalysis_Surface
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_SOLID, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape, TopTools_MapOfShape

from cad_engines.protocol import ANCHOR_TOL

#: (origin op id, source face index, sub-label) of one face; ``(None, None, None)`` is unknown.
Label = tuple[str | None, int | None, str | None]
UNKNOWN: Label = (None, None, None)
#: Relative area difference within which two faces are the same face (kernel ``face_regions``).
AREA_REL_TOL = 1e-6
#: Sample grids (cells per UV direction) tried in turn for interior points: a narrow face has none on the coarse grid.
_GRIDS = (5, 17, 65)
#: The sub-shape kinds a BRepTools_History records (build123d ``TRACKED_TYPES``).
_TRACKED = (TopAbs_VERTEX, TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID)
#: GeomAbs surface type -> the name ``mesh_json`` / build123d ``geom_type`` gives it (the ``sig`` surface field).
SURFACES = {GeomAbs_Plane: "plane", GeomAbs_Cylinder: "cylinder", GeomAbs_Cone: "cone", GeomAbs_Sphere: "sphere",
            GeomAbs_Torus: "torus", GeomAbs_BezierSurface: "bezier", GeomAbs_BSplineSurface: "bspline",
            GeomAbs_SurfaceOfRevolution: "revolution", GeomAbs_SurfaceOfExtrusion: "extrusion",
            GeomAbs_OffsetSurface: "offset", GeomAbs_OtherSurface: "other"}


class _Same:
    """A dict key for a sub-shape with ``IsSame`` semantics (same TShape and location, any orientation): OCP hashes
    shapes that way but compares them by Python identity."""

    __slots__ = ("shape", "_hash")

    def __init__(self, shape: Any):
        self.shape = shape
        self._hash = hash(shape)

    def __hash__(self) -> int:
        return self._hash

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Same) and self.shape.IsSame(other.shape)


def _map(shape: Any, kinds: Iterable[Any]) -> TopTools_IndexedMapOfShape:
    found = TopTools_IndexedMapOfShape()
    for kind in kinds:
        TopExp.MapShapes_s(shape, kind, found)
    return found


def faces_of(shape: Any) -> list[Any]:
    """The faces of ``shape`` in ``TopExp::MapShapes(TopAbs_FACE)`` order (= build123d ``faces()`` = mesh_json id)."""
    found = _map(shape, (TopAbs_FACE,))
    return [TopoDS.Face_s(found.FindKey(i)) for i in range(1, found.Extent() + 1)]


def _listed(shapes: TopTools_ListOfShape) -> list[Any]:
    """A TopTools_ListOfShape as a list (popping a copy: iterating the binding costs a millisecond per list)."""
    out, rest = [], TopTools_ListOfShape()
    rest.Assign(shapes)
    while not rest.IsEmpty():
        out.append(rest.First())
        rest.RemoveFirst()
    return out


def _bnd(shape: Any, gap: float = 0.0) -> Bnd_Box:
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)  # the geometry, never a mesh the shape may carry
    if gap:
        box.Enlarge(gap)
    return box


def _diag(shape: Any) -> float:
    box = _bnd(shape)
    return 0.0 if box.IsVoid() else box.CornerMin().Distance(box.CornerMax())


def sig_tolerance(shape: Any) -> float:
    """Centre tolerance (mm) of :func:`match_faces`: 1e-3 mm per 100 mm of the shape's box diagonal, at least 1e-3."""
    return 1e-3 * max(1.0, _diag(shape) / 100.0)


def surface(face: Any) -> str:
    """The surface type name of a face (:data:`SURFACES`)."""
    return SURFACES[BRepAdaptor_Surface(TopoDS.Face_s(face), True).GetType()]


def face_props(face: Any) -> tuple[float, float, float, float]:
    """Centre of mass and area of a face."""
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    c = props.CentreOfMass()
    return c.X(), c.Y(), c.Z(), props.Mass()


def face_sig(face: Any, props: tuple[float, float, float, float] | None = None) -> list[Any]:
    """``[surface, cx, cy, cz, area]``: surface type (:data:`SURFACES`), centre of mass rounded to 1e-6 mm, area to 10
    significant digits (finer than the matching tolerances). ``props``: :func:`face_props` when known. The one
    signature of the kernel's ``face_regions`` and the workers."""
    cx, cy, cz, area = props or face_props(face)
    return [surface(face), round(cx, 6) + 0.0, round(cy, 6) + 0.0, round(cz, 6) + 0.0, float(f"{area:.10g}")]


def match_faces(shape: Any, sigs: Iterable[list[Any]], *, tol: float | None = None) -> list[int | None]:
    """For each signature, the index of the one face of ``shape`` with the same surface type, its centre within ``tol``
    (default :func:`sig_tolerance`) and its area within :data:`AREA_REL_TOL`; None when no face or several match, or
    when the face matched is also claimed by another signature."""
    return match_sigs([face_sig(f) for f in faces_of(shape)], sigs, sig_tolerance(shape) if tol is None else tol)


def match_sigs(own: list[list[Any]], sigs: Iterable[list[Any]], ctol: float) -> list[int | None]:
    """:func:`match_faces` against the signatures ``own`` of a shape's faces. Candidates come from ``own`` sorted by
    area per surface type (a window twice the area tolerance, bisected), then the exact rule picks."""
    by_kind: dict[str, tuple[list[float], list[int]]] = {}
    for i in sorted(range(len(own)), key=lambda i: own[i][4]):
        areas, ids = by_kind.setdefault(own[i][0], ([], []))
        areas.append(own[i][4])
        ids.append(i)
    hits: list[int | None] = []
    for s in sigs:
        area = float(s[4])
        atol = AREA_REL_TOL * max(abs(area), 1e-12)
        areas, ids = by_kind.get(s[0], ((), ()))
        window = ids[bisect_left(areas, area - 2 * atol):bisect_right(areas, area + 2 * atol)]
        idx = [i for i in window if abs(own[i][4] - area) <= atol
               and max(abs(own[i][k] - float(s[k])) for k in (1, 2, 3)) <= ctol]
        hits.append(idx[0] if len(idx) == 1 else None)
    claimed = Counter(h for h in hits if h is not None)
    return [h if h is not None and claimed[h] == 1 else None for h in hits]


def interior_points(face: Any, n: int = 3) -> list[tuple[float, float, float]]:
    """Up to ``n`` points inside a face, spread over the cell centres of a grid on its UV box (the first of
    :data:`_GRIDS` that has any; each point confirmed by the exact face classifier)."""
    face = TopoDS.Face_s(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    fast = IntTools_FClass2d(face, 1e-7)
    surf = BRepAdaptor_Surface(face)
    exact = BRepClass_FaceClassifier()
    for cells in _GRIDS:
        grid = [(u0 + (i + 0.5) * (u1 - u0) / cells, v0 + (j + 0.5) * (v1 - v0) / cells)
                for i in range(cells) for j in range(cells)]
        inside = [uv for uv in grid if fast.Perform(gp_Pnt2d(*uv), False) == TopAbs_IN]
        out: list[tuple[float, float, float]] = []
        for u, v in inside[::max(1, len(inside) // max(1, n))]:
            exact.Perform(face, gp_Pnt2d(u, v), 1e-9)
            if exact.State() == TopAbs_IN:
                p = surf.Value(u, v)
                out.append((p.X(), p.Y(), p.Z()))
                if len(out) == n:
                    break
        if out:
            return out
    return []


def distance(point: tuple[float, float, float], shape: Any) -> float:
    """Distance (mm) from a point to a shape's boundary entities (a face, an edge)."""
    dist = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex(), shape)
    return float(dist.Value()) if dist.IsDone() else math.inf


def _into(x: float, lo: float, hi: float, period: float) -> float:
    """``x`` moved by whole periods to the value nearest the middle of [lo, hi] when it lies outside (the one inside,
    if any is)."""
    return x if lo <= x <= hi else x + period * round(((lo + hi) / 2 - x) / period)


def _project(point: tuple[float, float, float], face: Any, tol: float) -> tuple[Any, Any, gp_Pnt2d]:
    """(face, its ShapeAnalysis_Surface, uv) of a point projected onto a face's surface. On a periodic surface
    ValueOfUV may answer in another period than the face's (a torus face on v in [-pi/2, pi/2] got v = 5.03): u / v
    are moved by whole periods into the face's BRepTools.UVBounds, so the face classifier judges the right point."""
    face = TopoDS.Face_s(face)
    geom = BRep_Tool.Surface_s(face)
    surf = ShapeAnalysis_Surface(geom)
    uv = surf.ValueOfUV(gp_Pnt(*point), tol)
    u, v = uv.X(), uv.Y()
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    if geom.IsUPeriodic():
        u = _into(u, u0, u1, geom.UPeriod())
    if geom.IsVPeriodic():
        v = _into(v, v0, v1, geom.VPeriod())
    return face, surf, gp_Pnt2d(u, v)


def face_distance(point: tuple[float, float, float], face: Any, tol: float) -> float:
    """Distance (mm) from a point to a face: the projection onto its surface when that lands inside the face (fast),
    else :func:`distance`."""
    face, surf, uv = _project(point, face, tol)
    cls = BRepClass_FaceClassifier()
    cls.Perform(face, uv, tol)
    if cls.State() in (TopAbs_IN, TopAbs_ON):
        return float(surf.Gap())
    return distance(point, face)


def merge_labels(labels: list[Label]) -> Label:
    """One label for a face made from several: each field kept only where every ancestor agrees."""
    fields = [{lab[k] for lab in labels} for k in range(3)]
    return tuple(f.pop() if len(f) == 1 else None for f in fields)  # type: ignore[return-value]


def _out(label: Label) -> dict:
    return {"origin": label[0], "sub": label[2], "source": label[1]}


class Tracker:
    """Face labels by OCCT history (kernel ``FaceTracker``), keyed by face identity (``IsSame``) across bodies: the
    labels of every body built so far are kept, so a tool body and an edit's ``part`` keep theirs side by side."""

    method = "history"

    def __init__(self) -> None:
        self._labels: dict[_Same, Label] = {}

    def start(self, shape: Any, op: str, subs: dict[int, str] | None = None, sources: bool = False) -> None:
        """A new body ``shape`` made by ``op`` (a first body, or ``"F-00"`` for an edit input / prepared base): every
        face gets origin ``op``; ``subs`` gives the sub-label by face index of ``shape``; ``sources``: each face's
        ``source`` is its own face index (the input the API maps to its source groups)."""
        for i, f in enumerate(faces_of(shape)):
            self._labels[_Same(f)] = (op, i if sources else None, (subs or {}).get(i))

    def seed(self, shape: Any, labels: list[dict]) -> None:
        """An input whose faces already carry LABELs (a heal input: ``labels`` in face order, ``sub`` / ``source``
        may be omitted): later ops carry them as any label."""
        for f, lab in zip(faces_of(shape), labels):
            self._labels[_Same(f)] = (lab.get("origin"), lab.get("source"), lab.get("sub"))

    def step(self, op: str, before: Any, tools: list[tuple[Any, dict[int, str] | None]], made: Any, history: Any,
             final: Any) -> None:
        """Op ``op`` turned ``before`` (and its ``tools``: raw tool shape with its sub-labels by face index, None
        for a tool body that already has labels) into ``made`` with ``history`` (BRepTools_History or None), then
        COMMIT gave ``final`` (``made`` itself, or the ShapeFix repair). Kernel ``FaceTracker.apply``: every face of
        ``before`` / a tool passes its label to each face in ``history.Modified(face)`` (a face named by several
        inputs: fields kept only where all agree); a face named by none keeps its label if it is an untouched input
        face, else gets ``op`` (new faces: fillet surfaces, shell walls); ``made`` -> ``final`` by signature.
        ``before`` None: ``made`` is a first body (kernel ``step`` without a part: :meth:`start` with the first
        tool's sub-labels)."""
        if before is None:
            self.start(made, op, subs=tools[0][1] if tools else None)
        elif history is None:
            self._carry(before, made)
        else:
            self._apply(op, before, tools, made, history)
        if final is not None and final is not made and not final.IsSame(made):
            self._carry(made, final)

    def _apply(self, op: str, before: Any, tools: list, result: Any, history: BRepTools_History) -> None:
        came_from: dict[_Same, list[Label]] = defaultdict(list)
        kept: dict[_Same, Label] = {}

        def passes(face: Any, label: Label) -> None:
            kept[_Same(face)] = label
            for m in _listed(history.Modified(face)):
                came_from[_Same(m)].append(label)

        for f in faces_of(before):
            passes(f, self._labels.get(_Same(f), UNKNOWN))
        own: Label = (op, None, None)
        for tool, subs in tools:
            for i, f in enumerate(faces_of(tool)):
                k = _Same(f)
                passes(f, self._labels[k] if subs is None and k in self._labels else (op, None, (subs or {}).get(i)))
        for f in faces_of(result):
            k = _Same(f)
            self._labels[k] = merge_labels(came_from[k]) if k in came_from else kept.get(k, own)

    def _carry(self, old: Any, new: Any) -> None:
        """Labels of ``new`` from the faces of ``old`` (a repair, or an op without a record): the same face keeps its
        label, another face takes the label of the one ``old`` face with its signature, else none."""
        olds = faces_of(old)
        ids = {_Same(f) for f in olds}
        news = faces_of(new)
        index = match_faces(old, [face_sig(f) for f in news])
        for f, i in zip(news, index):
            k = _Same(f)
            if k not in ids:
                self._labels[k] = self._labels.get(_Same(olds[i]), UNKNOWN) if i is not None else UNKNOWN

    def labels(self, shape: Any, copy: Any = None) -> list[dict] | None:
        """LABELs of ``shape``'s faces in TopExp order, or None when unknown. ``copy``: the ``BRepBuilderAPI_Copy`` of
        ``occ_io.writable_copy`` (labels follow ``copy.ModifiedShape(face)``; the order is the copy's)."""
        if not self._labels:
            return None
        known = self._labels
        if copy is not None:
            known = {_Same(copy.ModifiedShape(f)): self._labels.get(_Same(f), UNKNOWN) for f in faces_of(shape)}
            shape = copy.Shape()
        return [_out(known.get(_Same(f), UNKNOWN)) for f in faces_of(shape)]


def _answers(query: Any, shape: Any) -> list[Any]:
    """What a maker says about one sub-shape (``Modified`` / ``Generated``), nothing when it will not say."""
    try:
        return _listed(query(shape))
    except Exception:  # OCP maps each OCCT failure to a plain exception: no answer for that kind
        return []


def record(maker: Any, shape: Any) -> BRepTools_History:
    """BRepTools_History of a ``BRepFilletAPI_MakeFillet`` / ``MakeChamfer`` run on ``shape`` (build123d
    ``ShapeHistory.from_algorithm``): for every vertex / edge / face / solid of ``shape``, ``Modified`` -> AddModified,
    ``Generated`` -> AddGenerated, absent and unmodified -> Remove."""
    out = BRepTools_History()
    present = TopTools_MapOfShape()
    result = _map(maker.Shape(), _TRACKED)
    for i in range(1, result.Extent() + 1):
        present.Add(result.FindKey(i))
    inputs = _map(shape, _TRACKED)
    for i in range(1, inputs.Extent() + 1):
        sub = inputs.FindKey(i)
        modified = _answers(maker.Modified, sub)
        for m in modified:
            out.AddModified(sub, m)
        for g in _answers(maker.Generated, sub):
            if BRepTools_History.IsSupportedType_s(g):
                out.AddGenerated(sub, g)
        if not modified and not present.Contains(sub):
            out.Remove(sub)
    return out


def offset_pairs(before: Any, after: Any) -> list[tuple[Any, Any]]:
    """What a thick solid / offset (OCCT gives no usable record) did to the faces of ``before``, read from the
    geometry, as (``before`` face, ``after`` face) Modified pairs: a face of ``after`` not in ``before`` that lies on
    exactly one same-type ``before`` face (an interior point, distance <= max(1e-4, 1e-7 * diagonal)); the other new
    faces (inner walls) were made by the shell. Only the faces of ``before`` whose box holds the point are measured,
    so the cost follows the faces the shell rebuilt, not their product with the faces it kept."""
    tol = max(1e-4, 1e-7 * _diag(before))
    olds = faces_of(before)
    kept = {_Same(f) for f in olds}
    hosts_of: dict[str, list[tuple[Any, Bnd_Box]]] = defaultdict(list)
    for f in olds:
        hosts_of[surface(f)].append((f, _bnd(f, tol)))
    pairs = []
    for face in faces_of(after):
        if _Same(face) in kept:
            continue
        pts = interior_points(face, 1)
        if not pts:
            continue
        p = gp_Pnt(*pts[0])
        hosts = [f for f, box in hosts_of[surface(face)] if not box.IsOut(p) and face_distance(pts[0], f, tol) <= tol]
        if len(hosts) == 1:
            pairs.append((hosts[0], face))
    return pairs


def offset_record(before: Any, after: Any) -> BRepTools_History:
    """:func:`offset_pairs` as a BRepTools_History (the new faces have no record: :meth:`Tracker.step` gives them the
    op)."""
    out = BRepTools_History()
    for old, new in offset_pairs(before, after):
        out.AddModified(old, new)
    return out


class _OnFaces:
    """Which face of some tool shapes holds a point (same surface type, within ANCHOR_TOL); its index in the shapes'
    face order (the source index for an edit input)."""

    def __init__(self, shapes: list[Any]):
        self.faces = [(i, surface(f), f, _bnd(f, ANCHOR_TOL)) for i, f in enumerate(f for s in shapes for f in faces_of(s))]
        self._samples: dict[int, list] = {}

    def host(self, p: tuple[float, float, float], kind: str) -> int | None:
        q = gp_Pnt(*p)
        for i, k, f, box in self.faces:
            if k == kind and not box.IsOut(q) and face_distance(p, f, ANCHOR_TOL) <= ANCHOR_TOL:
                return i
        return None

    def samples_on(self, face: Any, kind: str, box: Bnd_Box) -> list[tuple[float, float, float]]:
        """The interior points of this tool's faces of surface ``kind`` that lie on the part face ``face`` (box
        ``box``): a tool face that became part of ``face`` (merged into it) speaks for itself, however small."""
        out = []
        for i, k, f, b in self.faces:
            if k != kind or b.IsOut(box):
                continue
            if i not in self._samples:
                self._samples[i] = interior_points(f)
            out += [p for p in self._samples[i] if not box.IsOut(gp_Pnt(*p)) and _inside(p, face)]
        return out


def _inside(point: tuple[float, float, float], face: Any) -> bool:
    """Whether a point lies on a face's surface (within ANCHOR_TOL) strictly inside its boundary (a sample on an edge
    of the face says nothing about it)."""
    face, surf, uv = _project(point, face, ANCHOR_TOL)
    if surf.Gap() > ANCHOR_TOL:
        return False
    cls = BRepClass_FaceClassifier()
    cls.Perform(face, uv, 1e-9)
    return cls.State() == TopAbs_IN


class _NearEdges:
    """Whether a point lies within ``reach`` of one of a fillet / chamfer's selected edges."""

    def __init__(self, edges: list[Any], reach: float):
        self.edges, self.reach = [(e, _bnd(e, reach)) for e in edges], reach

    def holds(self, p: tuple[float, float, float]) -> bool:
        q = gp_Pnt(*p)
        return any(not box.IsOut(q) and distance(p, e) <= self.reach for e, box in self.edges)


def _owner(p: tuple[float, float, float], kind: str, entries: list) -> tuple[str | None, int | None]:
    """The op (and tool face index) a point of a part face of surface ``kind`` belongs to, ``entries`` last op first.
    A tool's op holds the points on its faces; a fillet / chamfer the points within its reach, and a toolless op
    (shell) any point, that no earlier op holds (the op made that surface from nothing)."""
    for n, (op, test) in enumerate(entries):
        if isinstance(test, _OnFaces):
            i = test.host(p, kind)
            if i is not None:
                return op, i
        elif test is None or test.holds(p):
            earlier = _owner(p, kind, entries[n + 1:])
            return earlier if earlier[0] is not None else (op, None)
    return None, None


def label_geometric(part: Any, ops: list[dict], tools: dict[str, dict]) -> list[dict] | None:
    """LABELs of ``part``'s faces by geometry (R1 §4.3) for routes without OCCT history. ``tools``: per op id
    ``{"shapes": [raw tool solids]}`` or, for fillet / chamfer, ``{"edges": [raw edges], "size": r | d}`` (as
    ``run.Build`` records them); ``tools["F-00"] = {"shapes": [input]}`` for an edit input / prepared base. The points
    of a face: up to 3 of its interior points plus those of every tool face (same surface type) lying on it; each is
    given to an op by :func:`_owner` (walking ops from last to first: op X takes a point on a face of its tool, same
    surface type, distance <= ANCHOR_TOL; a fillet / chamfer X a point within r (or d*sqrt(2)) + ANCHOR_TOL of one of
    its edges that no earlier tool holds; a toolless op such as an open shell a point no earlier tool holds; the input
    F-00 last). Points of one face given to different ops, or to none -> origin None (the kernel's merge); ``source``:
    for F-00 faces, the input face index holding every point; ``sub`` is None (not derived from geometry)."""
    entries: list[tuple[str, Any]] = []
    for o in reversed(ops):
        t = tools.get(o["id"])
        if t is None:
            continue
        if "edges" in t:
            reach = float(t["size"]) * (math.sqrt(2.0) if o.get("op") == "chamfer" else 1.0) + ANCHOR_TOL
            entries.append((o["id"], _NearEdges(t["edges"], reach)))
        else:
            entries.append((o["id"], _OnFaces(t["shapes"]) if t.get("shapes") else None))
    if tools.get("F-00"):
        entries.append(("F-00", _OnFaces(tools["F-00"]["shapes"])))
    out = []
    surfaces = [t for _, t in entries if isinstance(t, _OnFaces)]
    for face in faces_of(part):
        kind, box = surface(face), _bnd(face, ANCHOR_TOL)
        points = interior_points(face) + [p for t in surfaces for p in t.samples_on(face, kind, box)]
        owners = {_owner(p, kind, entries) for p in points}
        origin = merge_labels([(op, None, None) for op, _ in owners])[0] if owners else None
        hosts = {i for _, i in owners}
        out.append(_out((origin, hosts.pop() if origin == "F-00" and len(hosts) == 1 else None, None)))
    return out
