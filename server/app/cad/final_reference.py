"""Independent final-material rounds. This module never reads a model op or actual STEP.

The input is a complete requirement material law. All bodies/removals are composed
first, then constant-radius finishes are applied in requirement order. Witnesses
select whole edges of that independent pre-finish reference, not actual topology.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy, BRepBuilderAPI_MakeVertex
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepTools import BRepTools
from OCP.GProp import GProp_GProps
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.IntTools import IntTools_FClass2d
from OCP.TopLoc import TopLoc_Location
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_OUT, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.gp import gp_Pnt, gp_Pnt2d, gp_Vec

MAX_FINISHES = 16
MAX_WITNESSES = 64
MAX_FACES = 1024
MAX_EDGES = 4096
SELECTION_EPS = 1e-7  # numerical uniqueness only; never a material/check tolerance
CLASSIFICATION_EPS = 1e-10
MAX_DIAGNOSTIC_ITEMS = 8


class CheckerReferenceError(ValueError):
    """The checker could not build or use its own independent reference — no verdict on the candidate (BHD1 C31).
    ``stage``: ``reference`` (the composite / finished reference solid) or ``selection`` (a witness edge);
    ``diagnostics``: bounded numbers only (BRepCheck statuses, volume, the failing part / tool, candidate edges)."""

    def __init__(self, message: str, *, stage: str, diagnostics: dict[str, Any]):
        super().__init__(message)
        self.stage, self.diagnostics = stage, diagnostics


def shape_diagnostics(shape: Any) -> dict[str, Any]:
    """BRepCheck statuses of the failing sub-shapes, solid count and volume of ``shape`` (bounded, numbers only)."""
    if shape is None or shape.IsNull():
        return {"null": True}
    analyzer = BRepCheck_Analyzer(shape)
    failing: list[dict[str, Any]] = []
    for kind, name in ((TopAbs_SOLID, "solid"), (TopAbs_FACE, "face"), (TopAbs_EDGE, "edge")):
        exp, index = TopExp_Explorer(shape, kind), 0
        while exp.More() and len(failing) < MAX_DIAGNOSTIC_ITEMS:
            index += 1
            result = analyzer.Result(exp.Current())
            status = [s.name for s in (result.Status() if result is not None else []) if s.name != "BRepCheck_NoError"]
            if status:
                failing.append({"type": name, "index": index, "status": status})
            exp.Next()
    try:
        volume: float | None = _volume(shape)
    except Exception:  # noqa: BLE001 - a diagnostic never raises
        volume = None
    exp, solids = TopExp_Explorer(shape, TopAbs_SOLID), 0
    while exp.More():
        solids += 1
        exp.Next()
    return {"valid": analyzer.IsValid(), "solids": solids,
            "volume_mm3": round(volume, 6) if volume is not None and math.isfinite(volume) else None, "brepcheck": failing}


def has_final_finishes(reqs: Sequence[Any]) -> bool:
    return any(r.kind == "edge_round" for r in reqs)


def _shapes(shape: Any, kind: Any) -> list[Any]:
    result: list[Any] = []
    exp = TopExp_Explorer(shape, kind)
    while exp.More():
        item = exp.Current()
        if not any(item.IsSame(old) for old in result):
            result.append(item)
        if len(result) > (MAX_EDGES if kind == TopAbs_EDGE else MAX_FACES):
            raise ValueError("complete finished reference exceeds the topology limit")
        exp.Next()
    return result


def _volume(shape: Any) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def _valid(shape: Any, stage: str = "composite") -> None:
    if (shape is None or shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid()
            or len(_shapes(shape, TopAbs_SOLID)) != 1
            or not math.isfinite(_volume(shape)) or _volume(shape) <= 0):
        raise CheckerReferenceError("complete finished reference must be one valid positive-volume solid",
                                    stage="reference", diagnostics={"step": stage, **shape_diagnostics(shape)})
    _shapes(shape, TopAbs_FACE)
    _shapes(shape, TopAbs_EDGE)


def _vector(value: Any) -> tuple[float, float, float]:
    return float(value.X()), float(value.Y()), float(value.Z())


def _distance(vertex: Any, edge: Any) -> float:
    measure = BRepExtrema_DistShapeShape(vertex, edge)
    if not measure.IsDone() or measure.NbSolution() == 0:
        raise ValueError("reference edge witness distance is unavailable")
    distance = float(measure.Value())
    if not math.isfinite(distance):
        raise ValueError("nonfinite reference edge witness distance")
    return distance


def _length(edge: Any) -> float:
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    return float(props.Mass())


def _selectable(edge: Any, faces: Sequence[Any]) -> bool:
    """A whole edge a finish can round: two distinct adjacent faces, not a seam of either (a periodic face's own
    parameter line), not degenerate. Seams and degenerate edges are never witnesses, so they leave the ranking before
    its uniqueness test (a seam through a witness point ties the real edge at distance 0)."""
    length = _length(edge)
    return (len(faces) == 2 and not BRep_Tool.Degenerated_s(edge) and not any(BRep_Tool.IsClosed_s(edge, f) for f in faces)
            and math.isfinite(length) and length > 1e-7)


def _edge_geometry(shape: Any, edge: Any, faces: Sequence[Any], radius: float) -> dict[str, Any]:
    length = _length(edge)
    curve = BRepAdaptor_Curve(edge)
    a, b = curve.FirstParameter(), curve.LastParameter()
    if not math.isfinite(a) or not math.isfinite(b) or b <= a:
        raise ValueError("reference edge has no finite parameter interval")
    classifier = BRepClass3d_SolidClassifier(shape)
    epsilon = min(1e-4, length * 1e-4, radius * 1e-3)
    if epsilon < 1e-7:
        raise ValueError("reference edge is too small for a definite convexity measurement")
    kinds: list[str] = []
    angles: list[float] = []
    for fraction in (.2, .5, .8):
        t = a + fraction * (b - a)
        point = curve.Value(t)
        normals: list[Any] = []
        for face in faces:
            uv = BRepAdaptor_Curve2d(edge, face).Value(t)
            p, normal = gp_Pnt(), gp_Vec()
            BRepGProp_Face(face).Normal(uv.X(), uv.Y(), p, normal)
            if normal.Magnitude() <= 1e-12 or point.Distance(p) > SELECTION_EPS:
                raise ValueError("reference edge normal or shared pcurve is unavailable")
            normals.append(normal.Normalized())
        cosine = max(-1., min(1., normals[0].Dot(normals[1])))
        angle = math.degrees(math.acos(cosine))
        if angle <= 1e-3 or angle >= 180 - 1e-3:
            raise ValueError("reference witness must select a sharp edge, not a G1/singular join")
        angles.append(angle)
        plus = normals[0].Added(normals[1]).Normalized()
        cross = normals[0].Subtracted(normals[1]).Normalized()

        def state(direction: Any, sign: float) -> Any:
            classifier.Perform(point.Translated(direction.Multiplied(sign * epsilon)), CLASSIFICATION_EPS)
            return classifier.State()

        if state(plus, 1) != TopAbs_OUT or state(plus, -1) != TopAbs_IN:
            raise ValueError("reference edge has no definite outward normal bisector")
        mixed = (state(cross, 1), state(cross, -1))
        if mixed == (TopAbs_OUT, TopAbs_OUT):
            kinds.append("convex")
        elif mixed == (TopAbs_IN, TopAbs_IN):
            kinds.append("concave")
        else:
            raise ValueError("reference edge convexity is unavailable")
    if len(set(kinds)) != 1:
        raise ValueError("reference edge convexity changes along the selected whole edge")
    return {"convexity": kinds[0], "length_mm": length, "normal_angles_deg": angles,
            "curve_kind": curve.GetType().name,
            "start": _vector(curve.Value(a)), "end": _vector(curve.Value(b))}


def _select(shape: Any, req: Any) -> tuple[list[Any], list[dict[str, Any]]]:
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, emap)
    edges: list[tuple[int, Any, list[Any]]] = []  # (ordinal in the reference, edge, its distinct faces)
    for ordinal, e in enumerate(_shapes(shape, TopAbs_EDGE), 1):
        edge, faces = TopoDS.Edge(e), []
        for face in emap.FindFromKey(edge):
            if not any(face.IsSame(old) for old in faces):
                faces.append(TopoDS.Face(face))
        if _selectable(edge, faces):
            edges.append((ordinal, edge, faces))
    selected: list[Any] = []
    records: list[dict[str, Any]] = []
    for index, witness in enumerate(req.witnesses):
        vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*witness.point)).Vertex()
        ranked = sorted(((_distance(vertex, edge), k) for k, (_, edge, _) in enumerate(edges)), key=lambda row: row[0])

        def candidates(rows: Sequence[tuple[float, int]]) -> dict[str, Any]:
            out = []
            for d, k in rows[:MAX_DIAGNOSTIC_ITEMS]:
                curve = BRepAdaptor_Curve(edges[k][1])
                out.append({"edge": edges[k][0], "distance_mm": d, "curve_kind": curve.GetType().name,
                            "start": _vector(curve.Value(curve.FirstParameter())), "end": _vector(curve.Value(curve.LastParameter()))})
            return {"witness": index + 1, "point": list(witness.point), "candidates": out}

        if not ranked or ranked[0][0] > float(witness.max_distance):
            raise CheckerReferenceError(f"{req.id} witness {index + 1}: no reference edge within max_distance",
                                        stage="selection", diagnostics=candidates(ranked[:3]))
        tied = [row for row in ranked if row[0] - ranked[0][0] <= SELECTION_EPS]
        if len(tied) > 1:
            raise CheckerReferenceError(f"{req.id} witness {index + 1}: nearest reference edge is ambiguous "
                                        f"({len(tied)} edges at {ranked[0][0]:.6g} mm)",
                                        stage="selection", diagnostics=candidates(tied))
        distance, k = ranked[0]
        _, edge, faces = edges[k]
        if any(edge.IsSame(old) for old in selected):
            raise ValueError(f"{req.id}: duplicate witnesses select the same reference edge")
        measured = _edge_geometry(shape, edge, faces, float(req.radius))
        if measured["convexity"] != witness.convexity:
            raise ValueError(f"{req.id} witness {index + 1}: expected {witness.convexity}, measured {measured['convexity']}")
        selected.append(edge)
        records.append({"witness": index + 1, "point": list(witness.point), "distance_mm": distance, **measured})
    return selected, records


class _FinishBoundary:
    """Only generated finish faces, for feature ownership (not whole occupancy)."""

    def __init__(self, req: Any, faces: Sequence[Any]):
        self.req, self.faces = req, faces

    def on_boundary(self, point: Sequence[float], tolerance: float) -> bool:
        vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*(float(v) for v in point))).Vertex()
        return any(_distance(vertex, face) <= tolerance for face in self.faces)


class CompleteMaterialReference:
    """One immutable finished BRep shared by material, boundary and section queries."""

    def __init__(self, solid: Any, stages: list[dict[str, Any]], finish_boundaries: list[Any]):
        self.solid = solid
        self.stages = stages
        self.faces = [TopoDS.Face(f) for f in _shapes(solid, TopAbs_FACE)]
        self._classifier = BRepClass3d_SolidClassifier(solid)
        self.finish_boundaries = finish_boundaries

    def state(self, point: Sequence[float], eps: float = CLASSIFICATION_EPS) -> Any:
        self._classifier.Perform(gp_Pnt(*(float(v) for v in point)), eps)
        return self._classifier.State()

    def contains(self, point: Sequence[float]) -> bool:
        result = self.state(point)
        if result not in (TopAbs_IN, TopAbs_ON, TopAbs_OUT):
            raise ValueError("finished reference point classification is unavailable")
        return result in (TopAbs_IN, TopAbs_ON)

    def on_boundary(self, point: Sequence[float], tolerance: float) -> bool:
        result = self.state(point, tolerance)
        if result not in (TopAbs_IN, TopAbs_ON, TopAbs_OUT):
            raise ValueError("finished reference boundary classification is unavailable")
        return result == TopAbs_ON

    def probe_pairs(self, offset: float) -> tuple[list[tuple[Any, Any, str]], dict[str, int]]:
        pairs = []
        unprobed = 0
        for index, face in enumerate(self.faces):
            trim, normal = IntTools_FClass2d(face, 1e-9), BRepGProp_Face(face)
            u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
            count = 0

            def probe(u: float, v: float) -> None:
                nonlocal count
                if trim.Perform(gp_Pnt2d(u, v)) != TopAbs_IN:
                    return
                p, n = gp_Pnt(), gp_Vec()
                normal.Normal(u, v, p, n)
                if n.Magnitude() <= 1e-12:
                    return
                n.Normalize()
                a, b = p.Translated(n.Multiplied(-offset)), p.Translated(n.Multiplied(offset))
                av, bv = _vector(a), _vector(b)
                if self.state(av) == TopAbs_IN and self.state(bv) == TopAbs_OUT:
                    pairs.append((av, bv, f"finished reference face {index + 1}"))
                    count += 1

            for fu in (.2, .5, .8):
                for fv in (.2, .5, .8):
                    probe(u0 + fu * (u1 - u0), v0 + fv * (v1 - v0))
            if not count:  # a trimmed face (a frame around an opening, a sliver) can miss its whole UV-box grid
                for u, v in self._mesh_points(face):
                    probe(u, v)
            unprobed += not count
        return pairs, {"faces": len(self.faces), "unprobed_faces": unprobed, "pairs": len(pairs)}

    def _mesh_points(self, face: Any, limit: int = 9) -> list[tuple[float, float]]:
        """Parameters inside the trimmed face: the UV centroids of its largest mesh triangles."""
        mesh = BRep_Tool.Triangulation_s(face, TopLoc_Location())
        if mesh is None:
            BRepMesh_IncrementalMesh(face, 0.05, False, 0.3, False)  # this face only, single-threaded (reproducible)
            mesh = BRep_Tool.Triangulation_s(face, TopLoc_Location())
        if mesh is None or not mesh.HasUVNodes():
            return []
        found: list[tuple[float, float, float]] = []
        for i in range(1, mesh.NbTriangles() + 1):
            uv = [mesh.UVNode(k) for k in mesh.Triangle(i).Get()]
            area = abs((uv[1].X() - uv[0].X()) * (uv[2].Y() - uv[0].Y()) - (uv[2].X() - uv[0].X()) * (uv[1].Y() - uv[0].Y()))
            found.append((area, sum(p.X() for p in uv) / 3, sum(p.Y() for p in uv) / 3))
        return [(u, v) for _, u, v in sorted(found, reverse=True)[:limit]]


def build_final_reference(reqs: Sequence[Any], tolerance: Any) -> CompleteMaterialReference:
    """Build only a complete source-declared reference; never an actual-bbox filler.

    V1 supports the complete-material subset of the checker: prisms, revolved and
    planar-swept bodies, coils, ruled/bounded lofts, and fully stated removals.
    Walls, native smooth section-only lofts, text masks, fuzzy space sweeps and
    other unsupported geometric kinds fail closed instead of losing a modifier.
    """
    finishes = [r for r in reqs if r.kind == "edge_round"]
    if not finishes or len(finishes) > MAX_FINISHES or sum(len(r.witnesses) for r in finishes) > MAX_WITNESSES:
        raise ValueError("final rounds need 1..16 modifiers and at most 64 total witnesses")
    supported = {"envelope", "note", "prism", "revolve", "sweep", "coil", "loft", "cut", "hole", "edge_round"}
    if any(r.kind not in supported for r in reqs):
        raise ValueError("final rounds support only complete prism/revolve/sweep/coil/ruled or bounded loft material, "
                         "explicit holes/cuts, envelope and notes; band/pocket/wall/text/space-sweep are unsupported")
    # Deferred to avoid a module cycle. This helper's source seed is constructed
    # from independent requirements; the actual model never enters this function.
    from .conformance import _composite_boundary_reference

    shape, _ = _composite_boundary_reference([r for r in reqs if r.kind != "edge_round"], tolerance)
    _valid(shape)
    stages: list[dict[str, Any]] = []
    generated: dict[str, list[Any]] = {}
    for req in finishes:
        # Keep earlier reference stages immutable even if OCCT changes tolerances
        # while constructing a fillet; no actual or prior stage is healed/mutated.
        copy = BRepBuilderAPI_Copy(shape, True, False)
        generated = {key: [TopoDS.Face(copy.ModifiedShape(face)) for face in faces]
                     for key, faces in generated.items()}
        shape = copy.Shape()
        selected, records = _select(shape, req)
        before = _volume(shape)
        operation = BRepFilletAPI_MakeFillet(shape)
        for edge in selected:
            operation.Add(float(req.radius), edge)
        operation.Build()
        if not operation.IsDone():
            raise CheckerReferenceError(f"{req.id}: independent reference round construction failed", stage="reference",
                                        diagnostics={"step": req.id, "radius_mm": float(req.radius), "selected_edges": records,
                                                     **shape_diagnostics(shape)})
        shape = operation.Shape()
        _valid(shape, req.id)
        def carried(faces: Sequence[Any]) -> list[Any]:
            out: list[Any] = []
            for face in faces:
                replacements = list(operation.Modified(face))
                if not replacements and not operation.IsDeleted(face):
                    replacements = [face]
                for replacement in replacements:
                    if replacement.ShapeType() == TopAbs_FACE and not any(replacement.IsSame(old) for old in out):
                        out.append(TopoDS.Face(replacement))
            return out
        generated = {key: carried(faces) for key, faces in generated.items()}
        new_faces = [TopoDS.Face(face) for edge in selected for face in operation.Generated(edge)
                     if face.ShapeType() == TopAbs_FACE]
        if not new_faces:
            raise ValueError(f"{req.id}: independent reference round has no generated finish faces")
        generated[req.id] = new_faces
        stages.append({"requirement_id": req.id, "radius_mm": float(req.radius), "selected_edges": records,
                       "before_volume_mm3": before, "after_volume_mm3": _volume(shape)})
    final_faces = _shapes(shape, TopAbs_FACE)
    if any(not any(face.IsSame(final) for final in final_faces) for faces in generated.values() for face in faces):
        raise ValueError("generated finish boundary could not be tracked to the final reference")
    return CompleteMaterialReference(shape, stages,
        [_FinishBoundary(req, generated[req.id]) for req in finishes])
