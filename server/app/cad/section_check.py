"""Bidirectional deviation between a solid's planar cross-section and a stated outline (surface S1, design §4).

OCP only (never the kernel): the solid is cut by the stated plane inside a window around the outline
(:func:`window`, ``BRepAlgoAPI_Section``), the section edges are sampled densely, and

- every section sample is measured to the stated outline exactly (:func:`outline_distances`, vectorized: lines and
  arcs in closed form, curves by their nearest point; a rational Bezier, e.g. an exact ellipse quarter, through its
  homogeneous form, so a conic is measured as the conic);
- the stated outline, flattened within ``FLAT_EPS`` (:func:`app.cad.sketch.polygonize`) and sampled every ``STEP`` mm,
  is measured to the section samples (KD-tree; the samples lie on the exact section edges ``SAMPLE`` mm apart, so this
  side reads at most ``FLAT_EPS + SAMPLE / 2`` high).

The larger of the two maxima is the deviation: a bulge, a dent, a missing or extra loop or a twisted section all
show. Units mm, plane coordinates (u, v) of ``frame``.

Where other requirements change the material in the window (a walled body's own cavity among them), the section is
compared with the material the requirement list implies there instead (:func:`region_deviation`: two planar regions,
each one's whole boundary sampled and measured to the other's, both read at most ``SAMPLE / 2`` high).
"""

from __future__ import annotations

import functools
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BOPAlgo import BOPAlgo_BOP, BOPAlgo_Operation
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeVertex
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.Bnd import Bnd_Box
from OCP.BRepGProp import BRepGProp
from OCP.TopTools import TopTools_HSequenceOfShape, TopTools_ListOfShape
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape as _EdgeFaces
from OCP.GCPnts import GCPnts_AbscissaPoint, GCPnts_QuasiUniformAbscissa
from OCP.gp import gp_Ax3, gp_Dir, gp_Pln, gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.Message import Message_Fail, Message_Warning
from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_OUT, TopAbs_WIRE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Compound
from scipy.spatial import cKDTree

from .curves import FLAT_EPS, Curve, Piece
from .sketch import Frame, Seg, loop_support, polygonize

STEP = 0.2  # mm between stated-outline samples
SAMPLE = 0.01  # mm between section-edge samples

# Diagnostic data only. These limits never change the section verdict or its
# tolerance; overflow is explicit rather than a clipped JSON report.
SECTION_DIAGNOSTIC_MAX_BYTES = 16_000
_DIAGNOSTIC_FACE_SCAN = 128
_DIAGNOSTIC_FACE_RECORDS = 4
_DIAGNOSTIC_EDGE_RECORDS = 6


@dataclass
class Deviation:
    """``out``: largest distance of the section from the outline (material beyond / short of it); ``inside``: largest
    distance of the outline from the section; ``worst``: plane point (u, v) of the larger one; ``loops``: section loops
    found in the window."""

    out: float
    inside: float
    worst: tuple[float, float] | None
    loops: int

    @property
    def max(self) -> float:
        return max(self.out, self.inside)


class SectionExtractionError(RuntimeError):
    """A native query did not establish a planar material region, including an empty one."""

    def __init__(self, message: str, diagnostic: dict[str, object]):
        super().__init__(message)
        self.diagnostic = diagnostic


def _native_alerts(operation: object) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, severity in (("errors", Message_Fail), ("warnings", Message_Warning)):
        alerts = list(operation.GetReport().GetAlerts(severity))
        result[name] = [item.DynamicType().Name() for item in alerts[:4]]
        result["omitted_" + name] = max(0, len(alerts) - 4)
    return result


def _strict_planar_boolean(a: object, b: object, kind: object) -> object:
    """No fuzzy tolerance, healing, mutation or retry; a failed query is not empty material."""
    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(_w(a))
    tools.Append(_w(b))
    operation = BOPAlgo_BOP()
    operation.SetArguments(args)
    operation.SetTools(tools)
    operation.SetOperation(kind)
    operation.SetNonDestructive(True)
    operation.Perform()
    evidence = {"has_errors": operation.HasErrors(), "has_warnings": operation.HasWarnings(),
                **_native_alerts(operation)}
    if evidence["has_errors"] or evidence["has_warnings"]:
        raise SectionExtractionError("planar material boolean has native errors or warnings", evidence)
    result = operation.Shape()
    if result.IsNull() or not BRepCheck_Analyzer(result).IsValid():
        raise SectionExtractionError("planar material boolean is null or invalid",
                                     {**evidence, "null": result.IsNull(), "valid": False})
    return result


def _extraction_boundary(edges: Sequence[object], complete: bool) -> dict[str, object]:
    """Bounded evidence about native edges; never permission to connect an open wire."""
    records = []
    for index, raw in enumerate(edges[:6], 1):
        edge = TopoDS.Edge(raw)
        curve = BRepAdaptor_Curve(edge)
        samples = []
        for parameter, vertex in ((curve.FirstParameter(), TopExp.FirstVertex_s(edge, True)),
                                  (curve.LastParameter(), TopExp.LastVertex_s(edge, True))):
            p = curve.Value(parameter)
            samples.append({"world": [p.X(), p.Y(), p.Z()],
                            "vertex_tolerance_mm": BRep_Tool.Tolerance_s(vertex)})
        records.append({"index": index, "curve_type": str(curve.GetType()),
                        "edge_tolerance_mm": BRep_Tool.Tolerance_s(edge), "endpoints": samples})
    # Match native vertex identity, never coordinate proximity. The degree is
    # the number of endpoint incidences: a closed circle contributes twice at
    # its single vertex and therefore is not an open endpoint.
    vertices: list[dict[str, object]] = []
    observed_edges: list[object] = []
    for edge_index, raw in enumerate(edges, 1):
        edge = TopoDS.Edge(raw)
        if any(edge.IsSame(old) for old in observed_edges):
            continue
        observed_edges.append(edge)
        for vertex in (TopExp.FirstVertex_s(edge, True), TopExp.LastVertex_s(edge, True)):
            if vertex.IsNull():
                raise ValueError("section boundary endpoint has no native vertex")
            row = next((row for row in vertices if row["_vertex"].IsSame(vertex)), None)
            if row is None:
                p = BRep_Tool.Pnt_s(vertex)
                world = [float(p.X()) + 0.0, float(p.Y()) + 0.0, float(p.Z()) + 0.0]
                tolerance = float(BRep_Tool.Tolerance_s(vertex)) + 0.0
                if not all(math.isfinite(v) for v in (*world, tolerance)):
                    raise ValueError("section boundary endpoint measurement is nonfinite")
                row = {"_vertex": vertex, "vertex_index": len(vertices) + 1, "world": world,
                       "vertex_tolerance_mm": tolerance, "observed_endpoint_incidence_count": 0,
                       "incident_section_edge_indices": []}
                vertices.append(row)
            row["observed_endpoint_incidence_count"] += 1
            if edge_index not in row["incident_section_edge_indices"]:
                row["incident_section_edge_indices"].append(edge_index)
    degree_one = [row for row in vertices if row["observed_endpoint_incidence_count"] == 1]
    endpoints = [{key: value for key, value in row.items() if key != "_vertex"} for row in degree_one[:8]]
    pairs = sorted(({"vertex_indices": [a["vertex_index"], b["vertex_index"]],
                     "distance_mm": math.dist(a["world"], b["world"])}
                    for i, a in enumerate(endpoints) for b in endpoints[i + 1:]),
                   key=lambda row: row["distance_mm"])
    graph = {"vertex_identity": "TopoDS_IsSame_no_geometric_merging", "edge_scan_complete": complete,
             "observed_unique_edges": len(observed_edges), "observed_vertices": len(vertices),
             "observed_degree_one_endpoint_count": len(degree_one),
             "classification": (("open_in_complete_section_graph" if degree_one else
                                 "no_degree_one_endpoints_in_complete_section_graph") if complete else
                                "degree_one_in_partial_observation"),
             "open_endpoint_count": len(degree_one) if complete else None,
             "endpoints": endpoints, "omitted_endpoint_records": len(degree_one) - len(endpoints),
             "nearest_recorded_endpoint_pairs": pairs[:8], "omitted_recorded_pairs": max(0, len(pairs) - 8),
             "pair_search_scope": "recorded_degree_one_endpoints_only_not_global_nearest",
             "all_observed_degree_one_endpoints_recorded": len(degree_one) == len(endpoints),
             "automatic_closing": False, "acceptance_authority": False}
    return {"observed_edges": len(edges), "edge_scan_complete": complete,
            "edge_count_is_lower_bound": not complete, "edges": records,
            "omitted_edge_records": len(edges) - len(records), "automatic_closing": False,
            "endpoint_graph": graph}


def planar_material_region(material: object, frame: Frame,
                           box: tuple[float, float, float, float]) -> object:
    """Measure exact-plane material, refusing contradictory native empty results.

    Section boundaries do not themselves define a region here. In particular an
    open native boundary is never closed using the declared linear tolerance.
    A nonempty Section alongside an empty Common is unavailable, not zero area.
    """
    evidence: dict[str, object] = {"schema": "planar-section-extraction/1", "status": "unavailable",
        "diagnostic_only": True, "method": "non_destructive_native_common_with_empty_boundary_check",
        "frame": {"origin": frame.origin, "normal": frame.z, "x_dir": frame.x}, "window_uv": box,
        "limits": {"max_scanned_edges": 128, "max_edge_records": 6},
        "authority": "native measurement availability; not drawing facts, repair or acceptance authority"}
    try:
        face = window_face(frame, box)
        result = _strict_planar_boolean(material, face, BOPAlgo_Operation.BOPAlgo_COMMON)
        if not TopExp_Explorer(result, TopAbs_FACE).More():
            section = BRepAlgoAPI_Section(_w(material), face, False)
            section.SetNonDestructive(True)
            section.Build()
            if not section.IsDone():
                raise SectionExtractionError("empty material result could not be independently checked",
                                             {"section_is_done": False})
            boundary = section.Shape()
            if boundary.IsNull() or not BRepCheck_Analyzer(boundary).IsValid():
                raise SectionExtractionError("empty material result has an invalid section boundary",
                                             {"section_is_done": True, "boundary_valid": False})
            edges, complete = _diagnostic_shapes(boundary, TopAbs_EDGE, 128)
            midpoint = frame.point((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
            classifier = BRepClass3d_SolidClassifier(_w(material))
            classifier.Perform(gp_Pnt(*midpoint), 1e-7)
            midpoint_state = classifier.State()
            empty_evidence = {"section_is_done": True, "common_face_count": 0,
                "boundary": _extraction_boundary(edges, complete),
                "window_midpoint": {"world": midpoint, "classification": str(midpoint_state),
                    "classification_epsilon_mm": 1e-7, "can_only_refute_empty": True}}
            if edges:
                raise SectionExtractionError("native Common returned no faces but Section returned boundary edges",
                                             empty_evidence)
            if midpoint_state != TopAbs_OUT:
                # A window fully inside material can have no Section edges.
                # This single point can refute emptiness, never establish a region.
                raise SectionExtractionError("native empty material result has no strictly OUT window midpoint",
                                             empty_evidence)
        return result
    except SectionExtractionError as exc:
        raise SectionExtractionError(str(exc), {**evidence, "native_query": exc.diagnostic}) from exc
    except Exception as exc:
        raise SectionExtractionError("exact planar material query is unavailable",
            {**evidence, "native_exception_type": type(exc).__name__, "native_message": str(exc)[:300]}) from exc


def _w(shape: object) -> object:
    return getattr(shape, "wrapped", shape)


def _edge_points(edge: object, frame: Frame) -> list[tuple[float, float]]:
    curve = BRepAdaptor_Curve(TopoDS.Edge(edge))
    n = max(8, min(200_000, math.ceil(_length(curve) / SAMPLE)))
    pts = GCPnts_QuasiUniformAbscissa(curve, n)
    out = []
    for i in range(1, pts.NbPoints() + 1):
        p = curve.Value(pts.Parameter(i))
        u, v, _ = frame.local((p.X(), p.Y(), p.Z()))
        out.append((u, v))
    return out


def _length(curve: BRepAdaptor_Curve) -> float:
    return float(GCPnts_AbscissaPoint.Length_s(curve))


def section_loops(solid: object, frame: Frame, box: tuple[float, float, float, float]) -> list[list[tuple[float, float]]]:
    """Sampled loops (plane coordinates) of the solid's section by ``frame``'s plane inside ``box``
    (u0, v0, u1, v1)."""
    sec = BRepAlgoAPI_Section(_w(solid), window_face(frame, box))
    sec.Build()
    if not sec.IsDone():
        raise RuntimeError("planar section failed")
    edges = TopTools_HSequenceOfShape()
    exp = TopExp_Explorer(sec.Shape(), TopAbs_EDGE)
    while exp.More():
        edges.Append(exp.Current())
        exp.Next()
    if edges.Length() == 0:
        return []
    wires = TopTools_HSequenceOfShape()
    ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(edges, 1e-6, False, wires)
    loops = []
    for i in range(1, wires.Length() + 1):
        pts: list[tuple[float, float]] = []
        wexp = TopExp_Explorer(wires.Value(i), TopAbs_EDGE)
        while wexp.More():
            pts += _edge_points(wexp.Current(), frame)
            wexp.Next()
        if pts:
            loops.append(pts)
    return loops


def window(outline: Sequence[Seg], margin: float) -> tuple[float, float, float, float]:
    """(u0, v0, u1, v1): the outline's box grown by ``margin`` mm and 5 % of its size."""
    u0, u1 = -loop_support(outline, (-1.0, 0.0)), loop_support(outline, (1.0, 0.0))
    v0, v1 = -loop_support(outline, (0.0, -1.0)), loop_support(outline, (0.0, 1.0))
    g = margin + 0.05 * max(u1 - u0, v1 - v0)
    return (u0 - g, v0 - g, u1 + g, v1 + g)


def window_face(frame: Frame, box: tuple[float, float, float, float]) -> object:
    """The rectangle ``box`` of ``frame``'s plane as a face."""
    pln = gp_Pln(gp_Ax3(gp_Pnt(*frame.origin), gp_Dir(*frame.z), gp_Dir(*frame.x)))
    return BRepBuilderAPI_MakeFace(pln, box[0], box[2], box[1], box[3]).Face()


def deviation(solid: object, frame: Frame, outline: Sequence[Seg], *, margin: float = 2.0) -> Deviation:
    """Bidirectional deviation of the solid's section by ``frame``'s plane from ``outline`` (see the module doc)
    inside :func:`window` (``margin``)."""
    loops = section_loops(solid, frame, window(outline, margin))
    found = len(loops)
    if not loops:
        return Deviation(math.inf, math.inf, None, 0)
    pts = np.array([p for lp in loops for p in lp])
    d_out = outline_distances(pts, outline)
    k = int(np.argmax(d_out))
    stated = _outline_samples(outline)
    d_in, idx = cKDTree(pts).query(stated)
    j = int(np.argmax(d_in))
    out, inside = float(d_out[k]), float(d_in[j])
    worst = tuple(pts[k]) if out >= inside else tuple(stated[j])
    return Deviation(out, inside, worst, found)  # type: ignore[arg-type]


def region_area(region: object) -> tuple[float, tuple[float, float, float] | None]:
    """(area, centroid) of a planar region (faces)."""
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(_w(region), props)
    area, c = float(props.Mass()), props.CentreOfMass()
    return area, ((c.X(), c.Y(), c.Z()) if area > 1e-12 else None)


def _boundary(region: object, frame: Frame) -> tuple[np.ndarray, int]:
    """(plane samples of the region's boundary: the edges of one face only, ``SAMPLE`` apart; its loop count)."""
    faces = []
    exp = TopExp_Explorer(_w(region), TopAbs_FACE)
    while exp.More():
        faces.append(TopoDS.Face(exp.Current()))
        exp.Next()
    if not faces:
        return np.zeros((0, 2)), 0
    loops = sum(1 for f in faces for _ in _wires(f))
    emap = _EdgeFaces()
    TopExp.MapShapesAndAncestors_s(_w(region), TopAbs_EDGE, TopAbs_FACE, emap)
    edges = [emap.FindKey(i) for i in range(1, emap.Extent() + 1) if emap.FindFromIndex(i).Size() == 1]
    pts = [p for e in edges for p in _edge_points(e, frame)]
    return np.array(pts, dtype=float).reshape(-1, 2), loops


def _wires(face: object) -> list[object]:
    out = []
    exp = TopExp_Explorer(face, TopAbs_WIRE)
    while exp.More():
        out.append(exp.Current())
        exp.Next()
    return out


def region_deviation(got: object, want: object, frame: Frame) -> Deviation:
    """Bidirectional deviation between two planar regions in ``frame``'s plane (each a set of faces cut to the same
    window, so the window's own edges appear in both where both hold material there): ``out`` = the largest distance of
    ``got``'s boundary samples from ``want``'s, ``inside`` the reverse (each at most ``SAMPLE / 2`` high). An empty
    region against a non-empty one reads infinite; two empty ones agree. ``loops``: ``got``'s boundary loops."""
    a, loops = _boundary(got, frame)
    b, _ = _boundary(want, frame)
    if not len(a) and not len(b):
        return Deviation(0.0, 0.0, None, 0)
    if not len(a) or not len(b):
        return Deviation(math.inf, math.inf, None, loops)
    d_out, _ = cKDTree(b).query(a)
    d_in, _ = cKDTree(a).query(b)
    k, j = int(np.argmax(d_out)), int(np.argmax(d_in))
    out, inside = float(d_out[k]), float(d_in[j])
    worst = tuple(a[k]) if out >= inside else tuple(b[j])
    return Deviation(out, inside, worst, loops)  # type: ignore[arg-type]


def _diagnostic_shapes(shape: object, kind: object, limit: int) -> tuple[list[object], bool]:
    exp = TopExp_Explorer(_w(shape), kind)
    shapes = []
    while exp.More() and len(shapes) < limit:
        shapes.append(exp.Current())
        exp.Next()
    return shapes, not exp.More()


def _diagnostic_box(shape: object, frame: Frame) -> dict[str, object] | None:
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(_w(shape), box, False, False)
    if box.IsVoid():
        return None
    a, b = box.CornerMin(), box.CornerMax()
    lo, hi = (a.X(), a.Y(), a.Z()), (b.X(), b.Y(), b.Z())
    uv = [frame.local((x, y, z))[:2] for x in (lo[0], hi[0])
          for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    return {"method": "world_axis_aligned_BRep_box_corners_projected_to_section_frame",
            "uv_conservative": True, "world_min": lo, "world_max": hi,
            "uv_min": [min(p[k] for p in uv) for k in range(2)],
            "uv_max": [max(p[k] for p in uv) for k in range(2)]}


def _diagnostic_region(region: object, frame: Frame) -> dict[str, object]:
    faces, complete = _diagnostic_shapes(region, TopAbs_FACE, _DIAGNOSTIC_FACE_SCAN)
    if not complete:
        return {"status": "record_limit", "observed_faces_at_least": len(faces) + 1,
                "face_scan_complete": False, "faces": [], "area_centroid_available": False}
    area, center = region_area(region)
    rows = []
    edge_budget = _DIAGNOSTIC_EDGE_RECORDS
    for index, raw in enumerate(faces[:_DIAGNOSTIC_FACE_RECORDS], 1):
        face = TopoDS.Face(raw)
        a, c = region_area(face)
        edges, edge_scan_complete = _diagnostic_shapes(face, TopAbs_EDGE, _DIAGNOSTIC_FACE_SCAN)
        curves = []
        for edge in edges[:edge_budget]:
            curve = BRepAdaptor_Curve(TopoDS.Edge(edge))
            first, last = float(curve.FirstParameter()), float(curve.LastParameter())
            samples = []
            for fraction in (0.0, 0.5, 1.0):
                p = curve.Value(first + fraction * (last - first))
                world = (p.X(), p.Y(), p.Z())
                samples.append({"fraction": fraction, "world": world, "uv": frame.local(world)[:2]})
            curves.append({"curve_type": str(curve.GetType()), "trimmed_parameters": [first, last],
                           "length_mm": _length(curve), "samples": samples})
        edge_budget -= len(curves)
        rows.append({"index": index, "area_mm2": a, "centroid_world": c,
                     "bounds": _diagnostic_box(face, frame), "edge_occurrence_count": len(edges),
                     "edge_scan_complete": edge_scan_complete, "curves": curves,
                     "omitted_edge_records": len(edges) - len(curves),
                     "edge_count_is_lower_bound": not edge_scan_complete})
    return {"status": "measured", "area_mm2": area, "centroid_world": center,
            "bounds": _diagnostic_box(region, frame), "face_count": len(faces),
            "face_scan_complete": True, "faces": rows,
            "omitted_face_records": len(faces) - len(rows)}


def _diagnostic_difference(a: object, b: object) -> object:
    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(_w(a))
    tools.Append(_w(b))
    op = BOPAlgo_BOP()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetOperation(BOPAlgo_Operation.BOPAlgo_CUT)
    op.SetNonDestructive(True)
    op.Perform()
    if op.HasErrors() or op.HasWarnings():
        raise RuntimeError("section difference has native errors or warnings")
    result = op.Shape()
    if result.IsNull() or not BRepCheck_Analyzer(result).IsValid():
        raise RuntimeError("section difference is null or invalid")
    return result


def _diagnostic_distance(point: tuple[float, ...], shape: object) -> dict[str, object]:
    op = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex(), _w(shape))
    op.Perform()
    if not op.IsDone() or op.NbSolution() < 1:
        return {"status": "unavailable"}
    p = op.PointOnShape2(1)
    return {"status": "measured", "distance_mm": float(op.Value()),
            "nearest_world": [p.X(), p.Y(), p.Z()], "solution_count": op.NbSolution()}


def _diagnostic_boundary(region: object) -> object:
    emap = _EdgeFaces()
    TopExp.MapShapesAndAncestors_s(_w(region), TopAbs_EDGE, TopAbs_FACE, emap)
    if emap.Extent() > _DIAGNOSTIC_FACE_SCAN:
        raise RuntimeError("boundary edge record limit")
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    for i in range(1, emap.Extent() + 1):
        if emap.FindFromIndex(i).Size() == 1:
            builder.Add(compound, emap.FindKey(i))
    return compound


def section_material_diagnostic(got: object | None, want: object | None, frame: Frame, deviation: Deviation | None, *,
                                actual_material: object, reference_material: object,
                                linear_tolerance: float,
                                extraction_error: dict[str, object] | None = None) -> dict[str, object]:
    """Bounded local measurements for a *failed* full-reference section, never an acceptance test.

    Distinguish distance to a planar boundary from distance to the remaining 3D
    material: a very thin roof can be far from that material. No sampled curve,
    small area, matching centroid or diagnostic failure can override the verdict.
    """
    result: dict[str, object] = {
        "schema": "section-material-failure/1", "status": "measured", "diagnostic_only": True,
        "authority": "server measurements of the failed candidate and independent requirement reference; not drawing facts, repair authority or acceptance",
        "frame": {"origin": frame.origin, "normal": frame.z, "x_dir": frame.x},
        "linear_tolerance_mm": linear_tolerance,
        "limits": {"max_bytes": SECTION_DIAGNOSTIC_MAX_BYTES, "max_scanned_faces_per_region": _DIAGNOSTIC_FACE_SCAN,
                   "max_face_records_per_region": _DIAGNOSTIC_FACE_RECORDS,
                   "max_curve_records_per_region": _DIAGNOSTIC_EDGE_RECORDS, "samples_per_curve": 3,
                   "curve_samples_are_complete_bounds": False, "changes_verdict": False},
    }
    regions: dict[str, object] = {}
    result["regions"] = regions
    if extraction_error is not None:
        result["extraction_error"] = extraction_error
    # Preserve each independently available measurement before attempting any
    # difference. One native failure must not erase the other region's evidence.
    for name, region in (("actual", got), ("reference", want)):
        try:
            if region is None:
                raise ValueError("exact material region was not established")
            regions[name] = _diagnostic_region(region, frame)
        except Exception as exc:
            regions[name] = {"status": "unavailable", "native_exception_type": type(exc).__name__,
                             "native_message": str(exc)[:300]}
    for name, a, b in (("actual_minus_reference", got, want), ("reference_minus_actual", want, got)):
        try:
            if a is None or b is None:
                raise ValueError("both exact material regions are required for a difference")
            regions[name] = _diagnostic_region(_diagnostic_difference(a, b), frame)
        except Exception as exc:
            regions[name] = {"status": "unavailable", "native_exception_type": type(exc).__name__,
                             "native_message": str(exc)[:300]}
    try:
        if deviation is not None and deviation.worst is not None:
            p = frame.point(*deviation.worst)
            critical: dict[str, object] = {"world": p, "uv": deviation.worst,
                "boundary_direction": "actual_to_reference" if deviation.out >= deviation.inside else "reference_to_actual",
                "planar_boundary_deviation_mm": deviation.max, "classification_epsilon_mm": 1e-7}
            for name, material in (("actual", actual_material), ("reference", reference_material)):
                faces, complete = _diagnostic_shapes(material, TopAbs_FACE, _DIAGNOSTIC_FACE_SCAN)
                if not complete:
                    critical[name + "_material"] = {"status": "record_limit"}
                    continue
                classifier = BRepClass3d_SolidClassifier(_w(material))
                classifier.Perform(gp_Pnt(*p), 1e-7)
                critical[name + "_material"] = {"classification": str(classifier.State()),
                                                **_diagnostic_distance(p, material)}
            for name, region in (("actual", got), ("reference", want)):
                if region is None:
                    critical[name + "_section_region"] = {"status": "unavailable"}
                    critical[name + "_section_boundary"] = {"status": "unavailable"}
                else:
                    critical[name + "_section_region"] = _diagnostic_distance(p, region)
                    critical[name + "_section_boundary"] = _diagnostic_distance(p, _diagnostic_boundary(region))
            result["critical_point"] = critical
    except Exception as exc:
        # Diagnostics cannot turn either a failed measurement or a native error
        # into a successful check. Keep bounded explicit unavailable metadata.
        result.update(status="unavailable", unavailable_reason=type(exc).__name__,
                      measurements_may_be_partial=True)
    if extraction_error is not None or any(row.get("status") == "unavailable" for row in regions.values()):
        result.update(status="unavailable", measurements_may_be_partial=True)
    try:
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError):
        return {"schema": "section-material-failure/1", "status": "unavailable",
                "diagnostic_only": True, "unavailable_reason": "nonfinite_or_unserializable_measurement",
                "changes_verdict": False}
    if len(encoded) > SECTION_DIAGNOSTIC_MAX_BYTES:
        for row in result.get("regions", {}).values():
            rows = row.pop("faces", [])
            row["omitted_face_records"] = row.get("omitted_face_records", 0) + len(rows)
        result.update(status="record_limit", detail_records_omitted_for_byte_limit=True,
                      unbounded_record_bytes=len(encoded))
        if len(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) > SECTION_DIAGNOSTIC_MAX_BYTES:
            return {"schema": "section-material-failure/1", "status": "record_limit", "diagnostic_only": True,
                    "detail_records_omitted_for_byte_limit": True, "unbounded_record_bytes": len(encoded),
                    "max_bytes": SECTION_DIAGNOSTIC_MAX_BYTES, "changes_verdict": False}
    return result


def outline_distances(pts: np.ndarray, outline: Sequence[Seg]) -> np.ndarray:
    """Distance of every point (rows of ``pts``, plane coordinates) to the outline, vectorized: lines and arcs in closed
    form; a Bezier / B-spline by Newton on (C − p) · C′ = 0 in its Bezier pieces (a rational one, e.g. an exact conic
    arc, through its homogeneous form), started from the two nearest of its flattening vertices (KD-tree) and never
    above the nearest one's distance. Every value is the distance to an
    actual outline point, so it never reads below the true distance (:func:`app.cad.sketch.loop_distance` point by
    point, at section sample counts)."""
    p = np.asarray(pts, dtype=float).reshape(-1, 2)
    best = np.full(len(p), np.inf)
    for s in outline:
        if s.curve is not None:
            continue
        a = np.array(s.p0)
        if s.kind == "line":
            d = np.array(s.p1) - a
            L2 = float(d @ d)
            t = np.clip(((p - a) @ d) / L2, 0.0, 1.0) if L2 > 0 else np.zeros(len(p))
            best = np.minimum(best, np.hypot(*(p - a - t[:, None] * d).T))
            continue
        c = np.array(s.center)
        w = p - c
        ang = np.arctan2(w[:, 1], w[:, 0])
        if abs(s.sweep) >= 2 * math.pi - 1e-12:
            on = np.ones(len(p), dtype=bool)
        elif s.sweep > 0:
            on = np.mod(ang - s.a0, 2 * math.pi) <= s.sweep + 1e-12
        else:
            on = np.mod(s.a0 - ang, 2 * math.pi) <= -s.sweep + 1e-12
        ends = np.minimum(np.hypot(*(p - a).T), np.hypot(*(p - np.array(s.p1)).T))
        best = np.minimum(best, np.where(on, np.abs(np.hypot(*w.T) - s.radius), ends))
    for s in outline:
        if s.curve is not None:
            _curve_distances(p, s, best)
    return best


def _cubic(pc: Piece) -> np.ndarray:
    """A piece's homogeneous control points (x·w, y·w, w; w = 1 for a polynomial piece) as a cubic (a quadratic
    degree-elevated, exactly)."""
    w = np.ones(len(pc.pts)) if pc.w is None else np.array(pc.w, dtype=float)
    q = np.column_stack([np.array(pc.pts, dtype=float) * w[:, None], w])
    if len(q) == 4:
        return q
    return np.array([q[0], q[0] / 3 + 2 * q[1] / 3, 2 * q[1] / 3 + q[2] / 3, q[2]])


@functools.lru_cache(maxsize=256)
def _curve_index(c: Curve) -> tuple[np.ndarray, np.ndarray, np.ndarray, cKDTree, float]:
    """(homogeneous cubic control points per piece, piece breaks, flattening vertex parameters, KD-tree of the
    vertices, reach: half the longest chord plus ``FLAT_EPS``) of a curve."""
    ctrl = np.array([_cubic(pc) for pc in c.pieces])  # (pieces, 4, 3)
    breaks = np.array([pc.u0 for pc in c.pieces] + [c.pieces[-1].u1])
    flat = c.flat_pieces(FLAT_EPS)
    us = np.array([fp.u0 for fp in flat] + [flat[-1].u1])
    verts = np.array([fp.pts[0] for fp in flat] + [flat[-1].pts[-1]], dtype=float)
    reach = 0.5 * float(np.max(np.hypot(*np.diff(verts, axis=0).T))) + FLAT_EPS
    return ctrl, breaks, us, cKDTree(verts), reach


def _curve_distances(p: np.ndarray, s: Seg, best: np.ndarray) -> None:
    """Lower ``best`` (in place) to the curve's distance where the curve is nearer. The curve lies within ``FLAT_EPS``
    of its flattening, whose points lie within half the longest chord of a vertex, so a point whose nearest vertex is
    farther than ``best`` + that cannot be nearer to this curve and is skipped."""
    assert s.curve is not None
    ctrl, breaks, us, tree, reach = _curve_index(s.curve)
    k = min(2, len(us))
    d0, idx = tree.query(p, k=k)
    d0, idx = d0.reshape(len(p), k), idx.reshape(len(p), k)
    near = np.nonzero(d0[:, 0] - reach < best)[0]
    q0 = p[near]
    got = d0[near, 0]
    for j in range(k):
        u = us[idx[near, j]]
        piece = np.clip(np.searchsorted(breaks, u, side="right") - 1, 0, len(ctrl) - 1)
        P = ctrl[piece]  # (n, 4, 3) homogeneous
        span = (breaks[piece + 1] - breaks[piece])[:, None]
        t = np.clip((u - breaks[piece])[:, None] / span, 0.0, 1.0)
        for _ in range(10):
            q, d1, d2 = _bezier3(P, t)
            r = q - q0
            f = np.sum(r * d1, axis=1, keepdims=True)
            df = np.sum(d1 * d1, axis=1, keepdims=True) + np.sum(r * d2, axis=1, keepdims=True)
            ok = df > 1e-18
            t = np.clip(t - np.where(ok, f / np.where(ok, df, 1.0), 0.0), 0.0, 1.0)
        got = np.minimum(got, np.hypot(*(_bezier3(P, t)[0] - q0).T))
    best[near] = np.minimum(best[near], got)


def _bezier3(P: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Point, first and second derivative of homogeneous cubic Beziers ``P`` (n, 4, 3) at local parameters ``t``
    (n, 1), projected: C = N / D, C′ = (N′ − C·D′) / D, C″ = (N″ − 2·C′·D′ − C·D″) / D (D ≡ 1: the polynomial case)."""
    m = 1.0 - t
    h = (m ** 3) * P[:, 0] + 3 * (m * m * t) * P[:, 1] + 3 * (m * t * t) * P[:, 2] + (t ** 3) * P[:, 3]
    d = P[:, 1:] - P[:, :-1]
    h1 = 3 * ((m * m) * d[:, 0] + 2 * (m * t) * d[:, 1] + (t * t) * d[:, 2])
    dd = d[:, 1:] - d[:, :-1]
    h2 = 6 * (m * dd[:, 0] + t * dd[:, 1])
    w, w1, w2 = h[:, 2:], h1[:, 2:], h2[:, 2:]
    q = h[:, :2] / w
    d1 = (h1[:, :2] - q * w1) / w
    d2 = (h2[:, :2] - 2 * d1 * w1 - q * w2) / w
    return q, d1, d2


def _outline_samples(outline: Sequence[Seg]) -> np.ndarray:
    """The outline flattened within ``FLAT_EPS``, with points every STEP mm along every polyline edge."""
    poly = polygonize(outline)
    out = []
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        n = max(1, math.ceil(math.dist(a, b) / STEP))
        out += [(a[0] + (b[0] - a[0]) * t / n, a[1] + (b[1] - a[1]) * t / n) for t in range(n)]
    return np.array(out)
