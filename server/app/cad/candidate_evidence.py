"""Bounded, read-only pictures and sections of an actual exported part STEP.

This module never reconstructs a specification. Its pixels and measurements come
from the exact supplied bytes. It is not a drawing-conformance verdict. Callers
own the normal kernel lock and must keep the original drawing evidence separate.
Native kernel calls cannot be interrupted: the deadline is checked between stages.
"""

from __future__ import annotations

import hashlib
import io
import math
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import GeomAbs_BezierCurve, GeomAbs_BezierSurface, GeomAbs_BSplineCurve, GeomAbs_BSplineSurface
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from PIL import Image, ImageDraw, ImageFont

from . import hlr_poly
from .bounds import tight_bounds, volume
from .section_check import region_area, window_face
from .sketch import Frame

SCHEMA = "partroute.candidate_geometry_evidence/1"
RENDERER_VERSION = "actual-step-projection/2"
MAX_STEP_BYTES = 32 << 20
MAX_FACES = 1500
MAX_EDGES = 8000
MAX_TRIANGLES = 300_000
MAX_POINTS = 500_000
MAX_IMAGE_BYTES = 12 << 20
# Exact HLR intersects surfaces instead of mesh triangles. Keep its separate,
# smaller work limit; exceeding it is an explicit refusal, not a partial view.
MAX_EXACT_FACES = 128
MAX_EXACT_EDGES = 800
MAX_EXACT_POLES = 12_000
MAX_EXACT_DEGREE = 8
DEFAULT_SECONDS = 90.0
OVERVIEW_SIZE = (1800, 1400)
SECTIONS_SIZE = (2200, 800)
STATIONS = (0.1, 0.3, 0.5, 0.7, 0.9)
VIEWS = {
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "iso": ((1.0, -1.0, 1.0), (0.0, 0.0, 1.0)),
}


class CandidateEvidenceError(ValueError):
    """Evidence is unavailable; the caller must not claim a geometry review."""

    def __init__(self, code: str, message: str, stage: str = "input") -> None:
        super().__init__(message)
        self.code, self.stage = code, stage


@dataclass(frozen=True)
class CandidateEvidence:
    images: tuple[bytes, ...] = field(repr=False)
    manifest: dict[str, Any]


def _normalize_manifest_zeros(value: Any) -> Any:
    """Keep new evidence identities stable through JSONB's loss of zero's sign.

    Projection frames legitimately contain -0.0. PostgreSQL stores that as 0.0,
    which otherwise changes the JSON digest after persistence. Only the sign of
    floating zero changes here, before any manifest digest is taken. Geometry,
    images, nonzero numbers and existing hash-validation rules stay untouched.
    """
    if isinstance(value, float) and value == 0.0:
        return 0.0
    if isinstance(value, dict):
        return {key: _normalize_manifest_zeros(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_manifest_zeros(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_normalize_manifest_zeros(item) for item in value)
    return value


def _fence(deadline: float, stage: str) -> None:
    if time.monotonic() >= deadline:
        raise CandidateEvidenceError("candidate_evidence_timeout", "Candidate geometry evidence exceeded its deadline", stage)


def _shapes(shape: Any, kind: Any, limit: int) -> list[Any]:
    out: list[Any] = []
    exp = TopExp_Explorer(shape, kind)
    while exp.More():
        out.append(exp.Current())
        if len(out) > limit:
            raise CandidateEvidenceError("candidate_evidence_complexity", "Candidate topology exceeds the evidence limit", "read_step")
        exp.Next()
    return out


def _read(data: bytes, deadline: float) -> tuple[Any, dict[str, Any]]:
    if not data or len(data) > MAX_STEP_BYTES:
        raise CandidateEvidenceError("candidate_evidence_input_size", "STEP is empty or exceeds the evidence byte limit")
    if not data.lstrip()[:16].upper().startswith(b"ISO-10303-21"):
        raise CandidateEvidenceError("candidate_evidence_invalid_step", "Input is not a STEP file")
    _fence(deadline, "read_step")
    reader = STEPControl_Reader()
    if reader.ReadStream("candidate.step", io.BytesIO(data)) != IFSelect_RetDone:
        raise CandidateEvidenceError("candidate_evidence_invalid_step", "STEP could not be read", "read_step")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        raise CandidateEvidenceError("candidate_evidence_invalid_step", "STEP contains no geometry", "read_step")
    solids = _shapes(shape, TopAbs_SOLID, 2)
    if len(solids) != 1:
        raise CandidateEvidenceError("candidate_evidence_solid_count", "Part evidence requires exactly one actual solid", "read_step")
    solid = solids[0]
    faces, edges = _shapes(solid, TopAbs_FACE, MAX_FACES), _shapes(solid, TopAbs_EDGE, MAX_EDGES)
    _fence(deadline, "validate_step")
    if not BRepCheck_Analyzer(solid).IsValid():
        raise CandidateEvidenceError("candidate_evidence_invalid_solid", "Actual STEP solid is not valid", "validate_step")
    lo, hi = (np.asarray(p, dtype=float) for p in tight_bounds(solid))
    vol = volume(solid)
    if not np.isfinite([*lo, *hi, vol]).all() or vol <= 1e-9 or (hi <= lo).any():
        raise CandidateEvidenceError("candidate_evidence_invalid_solid", "STEP has no finite positive material extent", "validate_step")
    _fence(deadline, "validate_step")
    return solid, {"solids": 1, "valid": True, "faces": len(faces), "edges": len(edges), "volume_mm3": float(vol),
                   "bbox": {"min": lo.tolist(), "max": hi.tolist(), "size": (hi - lo).tolist()}}


def _axes(direction: tuple[float, ...], up: tuple[float, ...]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = np.asarray(direction, dtype=float)
    n /= np.linalg.norm(n)
    v = np.asarray(up, dtype=float)
    v -= n * np.dot(v, n)
    v /= np.linalg.norm(v)
    return np.cross(v, n), v, n


def _exact_guard(solid: Any, deadline: float) -> None:
    """Bound native exact-HLR work before its non-interruptible calls."""
    faces = _shapes(solid, TopAbs_FACE, MAX_EXACT_FACES)
    edges = _shapes(solid, TopAbs_EDGE, MAX_EXACT_EDGES)
    poles = 0
    for face in faces:
        _fence(deadline, "projection_exact_guard")
        surface = BRepAdaptor_Surface(TopoDS.Face(face))
        kind = surface.GetType()
        if kind in (GeomAbs_BSplineSurface, GeomAbs_BezierSurface):
            spline = surface.BSpline() if kind == GeomAbs_BSplineSurface else surface.Bezier()
            poles += spline.NbUPoles() * spline.NbVPoles()
            if max(spline.UDegree(), spline.VDegree()) > MAX_EXACT_DEGREE:
                raise CandidateEvidenceError("candidate_evidence_complexity", "Exact projection surface degree exceeds the evidence limit", "projection_exact_guard")
    for edge in edges:
        _fence(deadline, "projection_exact_guard")
        adaptor = BRepAdaptor_Curve(TopoDS.Edge(edge))
        kind = adaptor.GetType()
        if kind in (GeomAbs_BSplineCurve, GeomAbs_BezierCurve):
            curve = adaptor.BSpline() if kind == GeomAbs_BSplineCurve else adaptor.Bezier()
            poles += curve.NbPoles()
            if curve.Degree() > MAX_EXACT_DEGREE:
                raise CandidateEvidenceError("candidate_evidence_complexity", "Exact projection curve degree exceeds the evidence limit", "projection_exact_guard")
    if poles > MAX_EXACT_POLES:
        raise CandidateEvidenceError("candidate_evidence_complexity", "Exact projection poles exceed the evidence limit", "projection_exact_guard")


def _exact_project(solid: Any, lo: np.ndarray, hi: np.ndarray, lin: float, deadline: float) -> list[dict[str, Any]]:
    """Project every face of the unchanged BRep; tessellate only the resulting 2D curves."""
    _exact_guard(solid, deadline)
    size, center = hi - lo, (hi + lo) / 2
    views: list[dict[str, Any]] = []
    points = 0
    for name, (direction, up) in VIEWS.items():
        _fence(deadline, "projection_exact_" + name)
        u, v, n = _axes(direction, up)
        origin = center + n * (np.linalg.norm(size) * 2 + 100)
        camera = gp_Ax2(gp_Pnt(*origin), gp_Dir(*n))
        camera.SetYDirection(gp_Dir(*v))
        algorithm = HLRBRep_Algo()
        algorithm.Add(solid)
        algorithm.Projector(HLRAlgo_Projector(camera))
        algorithm.Update()
        _fence(deadline, "projection_exact_" + name)
        algorithm.Hide()
        _fence(deadline, "projection_exact_" + name)
        result = HLRBRep_HLRToShape(algorithm)
        groups: list[list[list[tuple[float, float]]]] = []
        for compounds in ((result.VCompound(), result.Rg1LineVCompound(), result.OutLineVCompound()),
                          (result.HCompound(), result.Rg1LineHCompound(), result.OutLineHCompound())):
            polygons = []
            for compound in compounds:
                if compound is None or compound.IsNull():
                    continue
                for edge in _shapes(compound, TopAbs_EDGE, MAX_EXACT_EDGES):
                    _fence(deadline, "projection_exact_" + name)
                    curve = BRepAdaptor_Curve(TopoDS.Edge(edge))
                    if not math.isfinite(curve.FirstParameter()) or not math.isfinite(curve.LastParameter()):
                        raise CandidateEvidenceError("candidate_evidence_projection_failed", "Exact projection has an unbounded curve", "projection_exact_" + name)
                    samples = GCPnts_TangentialDeflection(curve, hlr_poly.ANG_DEFL, lin, 2)
                    if samples.NbPoints() < 2:
                        raise CandidateEvidenceError("candidate_evidence_projection_failed", "Exact projection curve could not be sampled", "projection_exact_" + name)
                    points += samples.NbPoints()
                    if points > MAX_POINTS:
                        raise CandidateEvidenceError("candidate_evidence_complexity", "Exact projected curves exceed the point limit", "projection_exact_" + name)
                    polygon = [(samples.Value(i).X(), samples.Value(i).Y()) for i in range(1, samples.NbPoints() + 1)]
                    if not all(math.isfinite(x) and math.isfinite(y) for x, y in polygon):
                        raise CandidateEvidenceError("candidate_evidence_projection_failed", "Exact projection has non-finite coordinates", "projection_exact_" + name)
                    polygons.append(polygon)
            groups.append(polygons)
        if not groups[0]:
            raise CandidateEvidenceError("candidate_evidence_projection_failed", "Exact candidate projection has no visible edges", "projection_exact_" + name)
        views.append({"name": name, "visible": groups[0], "hidden": groups[1] if name != "iso" else [],
                      "center": center.tolist(), "u": u.tolist(), "v": v.tolist(), "toward_viewer": n.tolist()})
    return views


def _project(solid: Any, lo: np.ndarray, hi: np.ndarray, deadline: float) -> tuple[list[dict[str, Any]], float, float, dict[str, Any]]:
    size, center = hi - lo, (hi + lo) / 2
    lin, ang = hlr_poly.deflection(float(max(size)))
    _fence(deadline, "mesh")
    meshed = hlr_poly.mesh(solid, lin, ang)
    triangles = 0
    from OCP.TopLoc import TopLoc_Location

    faces = _shapes(meshed, TopAbs_FACE, MAX_FACES)
    actual_faces = len(_shapes(solid, TopAbs_FACE, MAX_FACES))
    if len(faces) != actual_faces:
        raise CandidateEvidenceError("candidate_evidence_projection_failed", "Native mesh copy changed the actual face count", "mesh")
    missing = []
    for i, face in enumerate(faces):
        poly = BRep_Tool.Triangulation_s(TopoDS.Face(face), TopLoc_Location())
        if poly is None or poly.NbTriangles() == 0:
            missing.append(i)
            continue
        triangles += poly.NbTriangles()
        if triangles > MAX_TRIANGLES:
            raise CandidateEvidenceError("candidate_evidence_complexity", "Candidate mesh exceeds the triangle limit", "mesh")
    _fence(deadline, "mesh")
    projection: dict[str, Any] = {"method": "polygonal_HLR", "renderer_version": RENDERER_VERSION,
                                  "surface_counts": {"actual_faces": actual_faces, "native_mesh_faces": len(faces),
                                                     "triangulated_faces": len(faces) - len(missing),
                                                     "missing_face_indices": missing, "triangles": triangles,
                                                     "triangulation_complete": not missing}}
    if missing:
        # A valid curved trim can defeat the native mesher. Never hide against
        # its incomplete surface mesh: use the complete original BRep instead.
        views = _exact_project(solid, lo, hi, lin, deadline)
        projection.update(method="exact_BRep_HLR", fallback={"reason": "incomplete_native_triangulation",
                          "missing_face_indices": missing, "face_count": len(faces),
                          "meshed_face_count": len(faces) - len(missing)})
        return views, lin, ang, projection
    views = []
    for name, (direction, up) in VIEWS.items():
        _fence(deadline, "projection_" + name)
        u, v, n = _axes(direction, up)
        origin = center + n * (np.linalg.norm(size) * 2 + 100)
        camera = gp_Ax2(gp_Pnt(*origin), gp_Dir(*n))
        camera.SetYDirection(gp_Dir(*v))
        ((visible, hidden),) = hlr_poly.hide([meshed], [0], camera, lin)
        if sum(map(len, visible + hidden)) > MAX_POINTS:
            raise CandidateEvidenceError("candidate_evidence_complexity", "Projected line evidence exceeds the point limit", "projection_" + name)
        if not visible:
            raise CandidateEvidenceError("candidate_evidence_projection_failed", "Actual candidate projection has no visible edges", "projection_" + name)
        views.append({"name": name, "visible": visible, "hidden": hidden if name != "iso" else [],
                      "center": center.tolist(), "u": u.tolist(), "v": v.tolist(), "toward_viewer": n.tolist()})
        _fence(deadline, "projection_" + name)
    return views, lin, ang, projection


def _wire(wire: Any, frame: Frame, lin: float, deadline: float) -> list[tuple[float, float]]:
    exp = BRepTools_WireExplorer(wire)
    points = []
    while exp.More():
        _fence(deadline, "section_boundary")
        edge = exp.Current()
        curve = BRepAdaptor_Curve(edge)
        samples = GCPnts_TangentialDeflection(curve, 0.1, lin, 2)
        if len(points) + samples.NbPoints() > MAX_POINTS:
            raise CandidateEvidenceError("candidate_evidence_complexity", "Section boundary exceeds the point limit", "sections")
        part = [samples.Value(i) for i in range(1, samples.NbPoints() + 1)]
        if edge.Orientation() == TopAbs_REVERSED:
            part.reverse()
        points.extend(frame.local((p.X(), p.Y(), p.Z()))[:2] for p in part)
        exp.Next()
    return points


def _sections(solid: Any, lo: np.ndarray, hi: np.ndarray, lin: float, deadline: float) -> list[dict[str, Any]]:
    axis = int(np.argmax(hi - lo))
    u_axis, v_axis = [i for i in range(3) if i != axis]
    u, v = np.eye(3)[u_axis], np.eye(3)[v_axis]
    n = np.cross(u, v)
    sections = []
    point_count = 0
    for i, station in enumerate(STATIONS):
        _fence(deadline, "section_" + str(i + 1))
        origin = np.zeros(3)
        origin[axis] = lo[axis] + station * (hi[axis] - lo[axis])
        frame = Frame(tuple(origin), tuple(u), tuple(v), tuple(n))
        margin = max(float(max(hi - lo)) * 0.01, 1e-3)
        plane = window_face(frame, (lo[u_axis] - margin, lo[v_axis] - margin, hi[u_axis] + margin, hi[v_axis] + margin))
        common = BRepAlgoAPI_Common(solid, plane)
        common.Build()
        if not common.IsDone():
            raise CandidateEvidenceError("candidate_evidence_section_failed", "Actual STEP section failed", "sections")
        region = common.Shape()
        area, centroid = region_area(region)
        polygons = []
        for raw in _shapes(region, TopAbs_FACE, MAX_FACES):
            face = TopoDS.Face(raw)
            outer = BRepTools.OuterWire_s(face)
            inner = [w for w in _shapes(face, TopAbs_WIRE, MAX_EDGES) if not w.IsSame(outer)]
            polygon = [_wire(outer, frame, lin, deadline)] + [_wire(TopoDS.Wire(w), frame, lin, deadline) for w in inner]
            point_count += sum(map(len, polygon))
            if point_count > MAX_POINTS:
                raise CandidateEvidenceError("candidate_evidence_complexity", "Section evidence exceeds the total point limit", "sections")
            polygons.append(polygon)
        if area > 1e-12:
            a, b = tight_bounds(region)
            extents = [float(a[u_axis]), float(a[v_axis]), float(b[u_axis]), float(b[v_axis])]
        else:
            extents = None
        sections.append({"id": f"S{i + 1}", "axis": "XYZ"[axis], "station_fraction": station,
                         "coordinate_mm": float(origin[axis]), "origin_mm": origin.tolist(), "normal": n.tolist(),
                         "u_axis": "XYZ"[u_axis], "v_axis": "XYZ"[v_axis], "u": u.tolist(), "v": v.tolist(),
                         "area_mm2": area, "centroid_mm": centroid, "extents_uv_mm": extents,
                         "size_uv_mm": [extents[2] - extents[0], extents[3] - extents[1]] if extents else None,
                         "status": "material_section" if area > 1e-12 and polygons else "empty_section",
                         "material_regions": len(polygons), "loops": sum(map(len, polygons)), "polygons": polygons})
        _fence(deadline, "section_" + str(i + 1))
    return sections


def _font(size: int) -> Any:
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _fit(points: list[tuple[float, float]], box: tuple[float, float, float, float]) -> tuple[Any, float]:
    p = np.asarray(points)
    a, b = p.min(axis=0), p.max(axis=0)
    scale = min((box[2] - box[0]) / max(b[0] - a[0], 1e-9), (box[3] - box[1]) / max(b[1] - a[1], 1e-9))
    center, screen = (a + b) / 2, ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    return lambda q: (screen[0] + (q[0] - center[0]) * scale, screen[1] - (q[1] - center[1]) * scale), scale


def _dashed(draw: Any, points: list[tuple[float, float]], color: str, width: int = 1) -> None:
    for a, b in zip(points, points[1:]):
        length = math.dist(a, b)
        if length < 0.1:
            continue
        for d in np.arange(0, length, 12):
            end = min(d + 6, length)
            draw.line([(a[0] + (b[0] - a[0]) * t / length, a[1] + (b[1] - a[1]) * t / length) for t in (d, end)], fill=color, width=width)


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    data = out.getvalue()
    if len(data) > MAX_IMAGE_BYTES:
        raise CandidateEvidenceError("candidate_evidence_output_size", "Evidence PNG exceeds the byte limit", "render")
    return data


def _render(views: list[dict[str, Any]], sections: list[dict[str, Any]], sha: str, lin: float,
            metrics: dict[str, Any], *, projection_method: str = "polygonal_HLR") -> tuple[bytes, bytes]:
    image = Image.new("RGB", OVERVIEW_SIZE, "white")
    draw = ImageDraw.Draw(image)
    draw.text((35, 20), "ACTUAL STEP | orthographic + isometric | mm", fill="#18324c", font=_font(27))
    draw.text((35, 60), "STEP SHA256 " + sha, fill="#34495e", font=_font(18))
    method = "Exact BRep HLR; curve" if projection_method == "exact_BRep_HLR" else "Polygonal HLR"
    draw.text((35, 91), f"Solid: visible edges   Dashed: hidden edges   {method} deflection {lin:.5g} mm; no envelope snapping", fill="#34495e", font=_font(18))
    draw.text((35, 117), "Actual XYZ envelope: " + " x ".join(f"{v:.6g}" for v in metrics["bbox"]["size"]) +
              f" mm | volume {metrics['volume_mm3']:.7g} mm3 | red: section stations", fill="#34495e", font=_font(17))
    for i, view in enumerate(views):
        x, y = (i % 2) * 900 + 30, (i // 2) * 610 + 140
        draw.rectangle((x, y, x + 840, y + 580), outline="#ced8e0", width=2)
        draw.text((x + 18, y + 12), view["name"].upper(), fill="#18324c", font=_font(24))
        pts = [p for line in view["visible"] + view["hidden"] for p in line]
        project, scale = _fit(pts, (x + 45, y + 80, x + 795, y + 510))
        for line in view["hidden"]:
            _dashed(draw, [project(p) for p in line], "#99a5b0")
        for line in view["visible"]:
            draw.line([project(p) for p in line], fill="#193e64", width=2)
        axis = "XYZ".index(sections[0]["axis"])
        if view["name"] != "iso" and abs(view["toward_viewer"][axis]) < 1e-6:
            u, v, center = (np.asarray(view[k]) for k in ("u", "v", "center"))
            a, b = (np.asarray(metrics["bbox"][k]) for k in ("min", "max"))
            corners = [np.asarray([px, py, pz]) - center for px in (a[0], b[0]) for py in (a[1], b[1]) for pz in (a[2], b[2])]
            us, vs = [float(p @ u) for p in corners], [float(p @ v) for p in corners]
            for s in sections:
                p = center.copy()
                p[axis] = s["coordinate_mm"]
                q = p - center
                endpoints = ([(float(q @ u), min(vs)), (float(q @ u), max(vs))] if abs(u[axis]) > 0.9 else
                             [(min(us), float(q @ v)), (max(us), float(q @ v))])
                points = [project(p) for p in endpoints]
                _dashed(draw, points, "#c06558")
                draw.text((points[1][0] + 3, points[1][1] - 22), s["id"], fill="#a34940", font=_font(14))
        draw.text((x + 18, y + 540), f"screen U={np.round(view['u'], 3).tolist()}  V={np.round(view['v'], 3).tolist()} | {1 / scale:.5g} mm/px", fill="#34495e", font=_font(16))

    section_image = Image.new("RGB", SECTIONS_SIZE, "white")
    sd = ImageDraw.Draw(section_image)
    sd.text((30, 20), "ACTUAL STEP MATERIAL SECTIONS | filled material / white openings | mm", fill="#18324c", font=_font(26))
    sd.text((30, 62), "STEP SHA256 " + sha, fill="#34495e", font=_font(18))
    all_points = [p for s in sections for face in s["polygons"] for loop in face for p in loop]
    for i, s in enumerate(sections):
        x = 20 + i * 438
        sd.rectangle((x, 120, x + 420, 740), outline="#ced8e0", width=2)
        sd.text((x + 15, 137), f"{s['id']} | {s['axis']}={s['coordinate_mm']:.5g}", fill="#18324c", font=_font(23))
        sd.text((x + 15, 175), f"U=+{s['u_axis']} / V=+{s['v_axis']} | {s['station_fraction']:.0%} length", fill="#34495e", font=_font(18))
        if all_points:
            project, _ = _fit(all_points, (x + 28, 235, x + 392, 570))
            for face in s["polygons"]:
                for j, loop in enumerate(face):
                    if len(loop) >= 3:
                        points = [project(p) for p in loop]
                        sd.polygon(points, fill="#b6d4ed" if j == 0 else "white")
                        sd.line(points + points[:1], fill="#193e64", width=2)
        if s["size_uv_mm"]:
            a, b = s["size_uv_mm"]
            sd.text((x + 15, 610), f"U x V: {a:.5g} x {b:.5g} mm", fill="#18324c", font=_font(20))
        else:
            sd.text((x + 15, 610), "EMPTY SECTION AT THIS PLANE", fill="#a34940", font=_font(18))
        sd.text((x + 15, 650), f"Area: {s['area_mm2']:.6g} mm2", fill="#18324c", font=_font(20))
        sd.text((x + 15, 688), f"Regions: {s['material_regions']} | loops: {s['loops']}", fill="#34495e", font=_font(18))
    sd.text((30, 766), "Five generic stations on the longest world axis; local details between stations may be absent. No drawing conformity is implied.", fill="#34495e", font=_font(18))
    return _png(image), _png(section_image)


def make_candidate_evidence(step_bytes: bytes, *, check: dict | None = None, deadline: float | None = None) -> CandidateEvidence:
    """Two bounded PNGs and actual-STEP facts, or an explicit evidence error.

    ``check`` is an optional caller's existing check report, never a substitute for
    actual geometry. Only its boolean status is copied, with its separate scope.
    ``deadline`` is an absolute monotonic deadline (default: 90 seconds).
    """
    started = time.monotonic()
    if deadline is not None and not math.isfinite(deadline):
        raise CandidateEvidenceError("candidate_evidence_deadline", "Evidence deadline must be finite")
    until = min(deadline, started + DEFAULT_SECONDS) if deadline is not None else started + DEFAULT_SECONDS
    stage = "read_step"
    try:
        _fence(until, stage)
        solid, metrics = _read(step_bytes, until)
        read_at = time.monotonic()
        sha = hashlib.sha256(step_bytes).hexdigest()
        lo, hi = (np.asarray(metrics["bbox"][k]) for k in ("min", "max"))
        stage = "projection"
        views, lin, ang, projection = _project(solid, lo, hi, until)
        project_at = time.monotonic()
        stage = "sections"
        sections = _sections(solid, lo, hi, lin, until)
        section_at = time.monotonic()
        stage = "render"
        images = _render(views, sections, sha, lin, metrics, projection_method=projection["method"])
        if sum(map(len, images)) > MAX_IMAGE_BYTES:
            raise CandidateEvidenceError("candidate_evidence_output_size", "Evidence images exceed the package byte limit", stage)
        _fence(until, stage)
        manifest = {"schema": SCHEMA, "step_sha256": sha, "step_bytes": len(step_bytes), "units": "mm",
                    "geometry_origin": "exact_exported_step_readback", "metrics": metrics,
                    "projection": {**projection, "linear_deflection_mm": lin, "angular_deflection_rad": ang,
                                   "envelope_snapping": False},
                    "views": [{k: v for k, v in view.items() if k not in ("visible", "hidden")} for view in views],
                    "sections": [{k: v for k, v in s.items() if k != "polygons"} for s in sections],
                    "images": [{"name": name, "mime_type": "image/png", "width": size[0], "height": size[1],
                                "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
                               for name, size, data in zip(("candidate_views.png", "candidate_sections.png"), (OVERVIEW_SIZE, SECTIONS_SIZE), images)],
                    "limitations": [("Hidden-line removal uses every face of the original BRep; displayed projection curves use the stated sampling deflection."
                                     if projection["method"] == "exact_BRep_HLR" else
                                     "Views approximate the actual STEP using the stated mesh deflection; numeric metrics use the STEP."),
                                    "Five generic longest-axis stations do not cover every local feature or certify original drawing conformity; an empty station proves no feature absence elsewhere.",
                                    "View registration to the original drawing has not been established; world axes are explicit."],
                    "timings_s": {"step_readback": read_at - started, "projection": project_at - read_at,
                                  "sections": section_at - project_at, "render": time.monotonic() - section_at}}
        if check is not None:
            manifest["caller_check"] = {"scope": "separate caller-supplied check report", "passed": check.get("passed") if isinstance(check.get("passed"), bool) else None}
        return CandidateEvidence(images=images, manifest=_normalize_manifest_zeros(manifest))
    except CandidateEvidenceError:
        raise
    except Exception as exc:
        raise CandidateEvidenceError("candidate_evidence_failed", f"Candidate geometry evidence failed at {stage}: {type(exc).__name__}", stage) from exc
