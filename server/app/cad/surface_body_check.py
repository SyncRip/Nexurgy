"""Surface results on the exported STEP (task 11-05-surface-body-lifecycle, parent design §4.4). OCP only: never the
kernel, the workers or the ops builders. Units mm and degrees; findings name faces by their index in the shape's face
order (``#0`` first), like :mod:`app.cad.surface_check`.

- :func:`spec_body_kind` — the body kind a ``ModelSpec`` asks for (pure: its active ops in order, the worker's rule
  ``cad_engines.protocol.requested_kind``); a shape's own kind is ``cad_engines.query.body_kind`` (a face outside every
  solid makes a surface).
- :func:`readback_step` — a surface candidate's exact STEP read alone: at least one face outside a solid, the shape and
  each of its solids and faces valid (``BRepCheck``). A valid zero-volume face is never "an invalid solid".
- :func:`check_surface_result` — the requirement check of a list holding a ``surface`` requirement (the conformance
  entry routes such lists here): per ``surface`` requirement the face validity, count and type, the free-edge loops
  (``cad_engines.query.free_loops``: the intended openings, nothing capped), every stated boundary curve within tolerance
  of a free edge (sampled ≤ ``BOUNDARY_STEP`` mm apart), the area, the deviation of the faces' mesh nodes from the
  analytic ``target``, G0 / G1 across edges shared by two faces; a sewn solid: one valid solid, closed shell (no free
  edge), largest edge / vertex tolerance (the sewing gap) and volume. The envelope is the shape's tight box; other
  geometric kinds are solid checks and stay ``not_evaluated`` here.
- :func:`loft_overshoot` — a smooth loft between its parallel neighbouring sections / stations: sections sampled every
  ≤ ``requirements.OVERSHOOT_STEP_MM`` mm along the axis, their support in ``DIRECTIONS`` in-plane directions against the
  larger of the two neighbours' (exact outlines, ``sketch.loop_support``); the largest excess is the overshoot.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.Bnd import Bnd_Box
from OCP.Extrema import Extrema_ExtPC
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import (GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus)
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt, gp_Vec

from cad_engines.protocol import requested_kind
from cad_engines.query import free_edges, free_faces, free_loops

from .bounds import tight_bounds
from .occ import topo
from .requirements import (GEOMETRIC_KINDS, OVERSHOOT_STEP_MM, BODY_KINDS, contour_loops, parse_requirements,
                           requirements_sha256)
from .sketch import dot3, loop_support

V3 = tuple[float, float, float]

BOUNDARY_STEP = 0.5  # mm: largest spacing of the samples of a stated boundary curve
DIRECTIONS = 64  # in-plane support directions of the overshoot check
_TYPES = {GeomAbs_Plane: "plane", GeomAbs_Cylinder: "cylinder", GeomAbs_Cone: "cone", GeomAbs_Sphere: "sphere",
          GeomAbs_Torus: "torus"}


# --------------------------------------------------------------------------- #
# Body kind
# --------------------------------------------------------------------------- #


def spec_body_kind(spec: Any) -> str:
    """``surface`` when the spec's last surface-relevant active op leaves faces (a surface shape, ``remove_faces``, or
    ``sew`` without ``solidify``), ``solid`` otherwise (no surface op, or ``sew(solidify)`` / ``thicken`` last): the
    worker's ``requested_kind`` on its active ops, which lower one to one (an imported base is a solid). Read by op type
    and ``solidify`` only, so it holds whatever parameters the ops carry."""
    return requested_kind({"op": getattr(op, "type", None), "solidify": getattr(op, "solidify", False)}
                          for op in getattr(spec, "ops", None) or () if not getattr(op, "suppressed", False))


def _read(step_bytes: bytes) -> Any:
    from .assembly_step import read_shape

    return topo.downcast(read_shape(step_bytes))


def _face_validity(faces: Sequence[Any]) -> list[str]:
    return [f"face #{i} is not valid (BRepCheck)" for i, f in enumerate(faces) if not BRepCheck_Analyzer(f).IsValid()]


def readback_step(step_bytes: bytes) -> dict[str, Any]:
    """``{status, code, message, solids, faces, free_faces, body_kind}`` of a surface candidate's STEP read alone: a
    face outside every solid, and the shape, each solid and each face valid (``BRepCheck``)."""
    out: dict[str, Any] = {"status": "failed", "code": "surface_unreadable", "message": "", "solids": None, "faces": None,
                           "free_faces": None, "body_kind": "surface"}
    try:
        shape = _read(step_bytes)
    except Exception as exc:  # noqa: BLE001 - an unreadable file has not passed
        return {**out, "message": f"the STEP does not read ({exc})"[:300]}
    faces, solids, free = topo.faces(shape), topo.solids(shape), free_faces(shape)
    out.update(solids=len(solids), faces=len(faces), free_faces=len(free))
    problems = [f"solid #{i} is not valid (BRepCheck)" for i, s in enumerate(solids) if not BRepCheck_Analyzer(s).IsValid()]
    problems += _face_validity(faces)
    if not problems and not BRepCheck_Analyzer(shape).IsValid():
        problems.append("the shape is not valid (BRepCheck)")
    if not free:
        problems.insert(0, "no face outside a solid: the STEP holds a solid, a surface result was expected")
    if problems:
        return {**out, "code": "surface_invalid", "message": "; ".join(problems[:3])}
    return {**out, "status": "passed", "code": "accepted",
            "message": f"{len(free)} free face(s), {out['solids']} solid(s), every face valid"}


# --------------------------------------------------------------------------- #
# Measures
# --------------------------------------------------------------------------- #


def _f(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") or "0"


def _pt(p: Sequence[float]) -> str:
    return "(" + ", ".join(f"{round(float(c), 3) + 0.0:g}" for c in p) + ")"


def _rv(p: Sequence[float], n: int = 4) -> list[float]:
    return [round(float(c), n) + 0.0 for c in p]


def _area(shape: Any) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return float(props.Mass())


def _volume(shape: Any) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def _length(edge: Any) -> float:
    return float(GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(edge)))


def face_type(face: Any) -> str:
    """``plane`` / ``cylinder`` / ``cone`` / ``sphere`` / ``torus`` by the face's surface type, else ``freeform``."""
    return _TYPES.get(BRepAdaptor_Surface(face).GetType(), "freeform")


class _Edges:
    """Exact point-to-edge distances over a set of edges, edges skipped by their box."""

    def __init__(self, edges: Sequence[Any]):
        self.items = []
        for e in edges:
            box = Bnd_Box()
            BRepBndLib.Add_s(e, box)
            self.items.append((BRepAdaptor_Curve(e), box.Get()))

    def distance(self, p: Sequence[float]) -> float:
        best = math.inf
        order = sorted(((max(b[0] - p[0], 0.0, p[0] - b[3]) ** 2 + max(b[1] - p[1], 0.0, p[1] - b[4]) ** 2
                         + max(b[2] - p[2], 0.0, p[2] - b[5]) ** 2) ** 0.5, i) for i, (_, b) in enumerate(self.items))
        P = gp_Pnt(*p)
        for lb, i in order:
            if lb >= best:
                break
            c = self.items[i][0]
            d = min(P.Distance(c.Value(c.FirstParameter())), P.Distance(c.Value(c.LastParameter())))
            ext = Extrema_ExtPC(P, c)
            if ext.IsDone() and ext.NbExt():
                d = min(d, min(math.sqrt(ext.SquareDistance(k)) for k in range(1, ext.NbExt() + 1)))
            best = min(best, d)
        return best


def boundary_points(b: Any) -> list[V3]:
    """Samples of a stated boundary curve (``SurfaceOutline`` / ``SurfacePath``), at most ``BOUNDARY_STEP`` mm apart."""
    out: list[V3] = []
    if b.kind == "outline":
        f = b.plane.frame()
        for s in contour_loops(b.outline)[0]:
            n = max(8, math.ceil(s.length / BOUNDARY_STEP))
            out += [f.point(*s.point(k / n)) for k in range(n)]
        return out
    for c in b.path.geometry().curves:
        n = max(8, math.ceil(c.length() / BOUNDARY_STEP))
        out += [tuple(float(x) for x in c.at(k / n)) for k in range(n + 1)]  # type: ignore[misc]
    return out


def _mesh_nodes(shape: Any, deflection: float) -> list[tuple[int, V3]]:
    """(face index, point) of every node of the faces' triangulation (nodes lie on the exact surface)."""
    BRepMesh_IncrementalMesh(shape, deflection, False, 0.3, True)
    out: list[tuple[int, V3]] = []
    for i, face in enumerate(topo.faces(shape)):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        for k in range(1, tri.NbNodes() + 1):
            p = tri.Node(k).Transformed(trsf)
            out.append((i, (p.X(), p.Y(), p.Z())))
    return out


def _normal(face: Any, u: float, v: float) -> tuple[V3, V3]:
    p, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(u, v, p, n)
    m = max(n.Magnitude(), 1e-300)
    return (p.X(), p.Y(), p.Z()), (n.X() / m, n.Y() / m, n.Z() / m)


def shared_edge_continuity(shape: Any) -> dict[str, Any]:
    """The largest gap and normal angle across every edge shared by two distinct faces (``seams``), each sampled along
    its length through both faces' pcurves; the worst names its faces."""
    fmap = {topo.key(f): i for i, f in enumerate(topo.faces(shape))}
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(topo.shape_of(shape), TopAbs_EDGE, TopAbs_FACE, emap)
    seams, gap, kink = 0, (0.0, None, ""), (0.0, None, "")
    for i in range(1, emap.Extent() + 1):
        edge = TopoDS.Edge(emap.FindKey(i))
        faces: list[Any] = []
        for f in emap.FindFromIndex(i):
            f = TopoDS.Face(f)
            if not any(f.IsSame(g) for g in faces):
                faces.append(f)
        if len(faces) != 2 or BRep_Tool.Degenerated_s(edge):
            continue
        seams += 1
        names = f"faces #{fmap.get(topo.key(faces[0]), -1)} / #{fmap.get(topo.key(faces[1]), -1)}"
        c = BRepAdaptor_Curve(edge)
        a, b = c.FirstParameter(), c.LastParameter()
        n = max(16, min(400, math.ceil(_length(edge))))
        pcs = [BRepAdaptor_Curve2d(edge, f) for f in faces]
        for s in range(n + 1):
            t = a + (b - a) * s / n
            (p1, n1), (p2, n2) = (_normal(f, pc.Value(t).X(), pc.Value(t).Y()) for f, pc in zip(faces, pcs))
            g = math.dist(p1, p2)
            if g > gap[0]:
                gap = (g, p1, names)
            ang = math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(n1, n2))))))
            if ang > kink[0]:
                kink = (ang, p1, names)
    return {"seams": seams, "gap": gap, "kink": kink}


# --------------------------------------------------------------------------- #
# Requirement items
# --------------------------------------------------------------------------- #


def _item(req: Any, failures: list[str], head: str, ok: str, **kw: Any) -> dict[str, Any]:
    msg = f"{head}: " + ("; ".join(failures[:4]) + (f" (+{len(failures) - 4} more)" if len(failures) > 4 else "")
                         if failures else ok)
    return {"requirement_id": req.id, "kind": req.kind, "status": "failed" if failures else "passed", "message": msg,
            "failures": failures[:12], **kw}


def check_surface_req(shape: Any, req: Any, lin: float) -> dict[str, Any]:
    """One ``surface`` requirement against the read-back shape (module doc)."""
    tol = float(req.tolerance) if req.tolerance is not None else lin
    faces = topo.faces(shape)
    solids = topo.solids(shape)
    failures: list[str] = list(_face_validity(faces))
    measured: dict[str, Any] = {"faces": len(faces), "solids": len(solids)}
    head = f"{req.id} {'open surface' if req.result == 'open' else 'sewn solid'}"
    if not faces:
        return _item(req, ["the STEP holds no face"], head, "", measured=measured)
    loops, chains = free_loops(shape)
    measured.update(openings=loops, open_free_chains=chains)
    if req.result == "open":
        if solids:
            failures.append(f"{len(solids)} solid(s) in the result: an open surface was requested (zero thickness, "
                            "nothing capped or thickened)")
        if req.openings is not None and loops != req.openings:
            failures.append(f"{loops} free-edge loop(s), {req.openings} opening(s) requested"
                            + (" (capped?)" if loops < req.openings else ""))
        elif req.openings is None and not loops:
            failures.append("no free-edge loop: the surface is closed (capped?), an open surface was requested")
        if chains:
            failures.append(f"{chains} free-edge chain(s) that do not close: a torn or unsewn boundary")
    else:
        if len(solids) != 1:
            failures.append(f"{len(solids)} solids, one sewn solid requested")
        else:
            solid = solids[0]
            if not BRepCheck_Analyzer(solid).IsValid():
                failures.append("the sewn solid is not valid (BRepCheck)")
            s_loops, s_chains = free_loops(solid)
            if s_loops or s_chains:
                failures.append(f"the shell is not closed: {s_loops + s_chains} free boundary(ies)")
            gap = max([BRep_Tool.Tolerance_s(e) for e in topo.edges(solid)]
                      + [BRep_Tool.Tolerance_s(v) for v in topo.vertices(solid)], default=0.0)
            vol = _volume(solid)
            measured.update(gap_mm=round(gap, 6), volume_mm3=round(vol, 4))
            if gap > req.gap_mm:
                failures.append(f"sewing gap {_f(gap)} mm (largest edge / vertex tolerance), allowed {_f(req.gap_mm)} mm")
            if req.volume is not None:
                v_tol = max(lin * _area(solid), 1e-6 * req.volume)
                measured["volume_tolerance_mm3"] = round(v_tol, 4)
                if abs(vol - req.volume) > v_tol:
                    failures.append(f"volume {vol:.3f} mm³, required {req.volume:g} ± {v_tol:.3f} mm³")
    if req.faces is not None and len(faces) != req.faces:
        failures.append(f"{len(faces)} face(s), {req.faces} requested")
    types = [face_type(f) for f in faces]
    measured["face_types"] = types[:32]
    if req.face_type is not None:
        bad = [i for i, t in enumerate(types) if t != req.face_type]
        if bad:
            failures.append(f"face(s) {', '.join(f'#{i} ({types[i]})' for i in bad[:6])} are not {req.face_type}")
    if req.area is not None:
        area = _area(topo.compound(faces))
        a_tol = lin * sum(_length(e) for e in topo.edges(shape)) + 1e-6
        measured.update(area_mm2=round(area, 4), area_tolerance_mm2=round(a_tol, 4))
        if abs(area - req.area) > a_tol:
            failures.append(f"area {area:.3f} mm², required {req.area:g} ± {a_tol:.3f} mm²")
    if req.boundaries:
        free = _Edges(free_edges(shape))
        worst: list[float] = []
        for i, b in enumerate(req.boundaries):
            far, at = 0.0, None
            for p in boundary_points(b):
                d = free.distance(p) if free.items else math.inf
                if d > far:
                    far, at = d, p
            worst.append(round(far, 6) if math.isfinite(far) else None)  # type: ignore[arg-type]
            if far > tol:
                failures.append(f"boundary {i + 1} is {'not on any free edge' if not math.isfinite(far) else _f(far) + ' mm'} "
                                f"from the free edges at {_pt(at or (0, 0, 0))}, allowed {_f(tol)} mm")
        measured["boundary_deviation_mm"] = worst
    if req.target is not None:
        defl = max(0.005, tol / 4)
        dev, at, face = 0.0, None, -1
        nodes = _mesh_nodes(shape, defl)
        for k, p in nodes:
            d = req.target.distance(p)
            if d > dev:
                dev, at, face = d, p, k
        measured.update(target_deviation_mm=round(dev, 6), target_samples=len(nodes))
        if not nodes:
            failures.append(f"no sample of the faces against the {req.target.kind} target (meshing failed)")
        elif dev > tol:
            failures.append(f"face #{face} deviates {_f(dev)} mm from the {req.target.kind} target at {_pt(at or (0, 0, 0))}, "
                            f"allowed {_f(tol)} mm")
    if req.continuity is not None:
        spec = req.continuity
        cont = shared_edge_continuity(shape)
        (g, gp_, gn), (k, kp, kn) = cont["gap"], cont["kink"]
        measured.update(seams=cont["seams"], seam_gap_mm=round(g, 6), seam_kink_deg=round(k, 4))
        if g > spec.gap_mm:
            failures.append(f"G0 gap {_f(g)} mm across the edge of {gn} at {_pt(gp_ or (0, 0, 0))}, allowed {_f(spec.gap_mm)} mm")
        if spec.level == "G1" and k > spec.angle_deg:
            failures.append(f"G1 kink {k:.2f}° between the normals of {kn} at {_pt(kp or (0, 0, 0))}, allowed {_f(spec.angle_deg)}°")
    ok = (f"{len(faces)} valid face(s)" + (f", {loops} opening(s)" if req.result == "open" else ", closed and sewn")
          + (f", {len(req.boundaries)} boundary curve(s) on free edges" if req.boundaries else ""))
    return _item(req, failures, head, ok, measured=measured,
                 expected={k: v for k, v in req.model_dump(mode="json").items()
                           if k in ("result", "faces", "face_type", "area", "openings", "volume", "gap_mm") and v is not None},
                 tolerance={"linear_mm": tol})


def _envelope(shape: Any, req: Any, lin: float) -> dict[str, Any]:
    lo, hi = tight_bounds(shape)
    size = [hi[k] - lo[k] for k in range(3)]
    limit = getattr(req, "max", None) or (None, None, None)
    failures: list[str] = []
    for i, n in enumerate("XYZ"):
        if req.size[i] is not None and abs(size[i] - req.size[i]) > lin:
            failures.append(f"size {n} measured {_f(size[i])} mm, required {_f(req.size[i])} mm")
        if limit[i] is not None and size[i] > limit[i] + lin:
            failures.append(f"size {n} measured {_f(size[i])} mm, limit {_f(limit[i])} mm")
        if req.min is not None and abs(lo[i] - req.min[i]) > lin:
            failures.append(f"bounding box starts at {n} {_f(lo[i])}, required {n} {_f(req.min[i])}")
    return _item(req, failures, f"{req.id} envelope", f"ok (measured {' × '.join(_f(s) for s in size)} mm)",
                 measured={"size": _rv(size), "min": _rv(lo), "max": _rv(hi)}, tolerance={"linear_mm": lin})


def check_surface_result(step_bytes: bytes, reqs: Sequence[Any], *, tol: Any = None, mode: str = "create") -> Any:
    """The :class:`app.cad.conformance.CheckReport` of a requirement list holding a ``surface`` requirement (module
    doc). ``passed`` only when every geometric item passed."""
    from .conformance import CheckItem, CheckReport, SolidSummary, Tolerance, _notes

    tol = tol or Tolerance()
    reqs = parse_requirements(reqs)
    report = CheckReport(step_sha256=hashlib.sha256(step_bytes).hexdigest(), requirements_sha256=requirements_sha256(reqs),
                         mode=mode, tolerance=tol, status="not_evaluated", notes=_notes(reqs))  # type: ignore[arg-type]
    geometric = [r for r in reqs if r.kind in GEOMETRIC_KINDS]
    try:
        shape = _read(step_bytes)
    except Exception as exc:  # noqa: BLE001 - an unreadable file fails every item
        msg = f"STEP is not readable: {exc}"[:300]
        report.items.append(CheckItem(kind="surface", status="failed", message=msg, failures=[msg]))
        report.items += [CheckItem(requirement_id=r.id, kind=r.kind, status="not_evaluated", message=f"{r.id} not evaluated: {msg}")
                         for r in geometric]
        report.status = "failed"
        return report
    solids = topo.solids(shape)
    lo, hi = tight_bounds(shape)
    report.solid = SolidSummary(solids=len(solids), valid=bool(BRepCheck_Analyzer(shape).IsValid()),
                                volume_mm3=round(sum(_volume(s) for s in solids), 6), bbox_min=_rv(lo, 6), bbox_max=_rv(hi, 6))
    for req in geometric:
        try:
            if req.kind == "surface":
                item = check_surface_req(shape, req, tol.linear)
            elif req.kind == "envelope":
                item = _envelope(shape, req, tol.linear)
            else:
                item = {"requirement_id": req.id, "kind": req.kind, "status": "not_evaluated",
                        "message": f"{req.id} not evaluated: a {req.kind} requirement is checked on solid results; this list "
                                   "states a surface result"}
        except Exception as exc:  # pragma: no cover - OCCT failure on unusual geometry
            item = {"requirement_id": req.id, "kind": req.kind, "status": "not_evaluated",
                    "message": f"{req.id} not evaluated: checker error {exc}"[:300]}
        report.items.append(CheckItem(**item))
    statuses = {i.status for i in report.items}
    report.status = ("failed" if "failed" in statuses else
                     "not_evaluated" if not geometric or "not_evaluated" in statuses else "passed")
    return report


# --------------------------------------------------------------------------- #
# Smooth-loft overshoot between stations (SB-R03)
# --------------------------------------------------------------------------- #


def _section_points(shape: Any, origin: Sequence[float], normal: Sequence[float], deflection: float = 1e-3) -> np.ndarray:
    """World points on the section of ``shape`` (the loft's side faces) by a plane: every section edge sampled by
    ``GCPnts_TangentialDeflection`` (chords within ``deflection`` mm of the edge, so a support read from the points
    is at most that short of the exact one)."""
    from OCP.GCPnts import GCPnts_TangentialDeflection

    sec = BRepAlgoAPI_Section(shape, gp_Pln(gp_Pnt(*origin), gp_Dir(*normal)), False)
    sec.Approximation(False)
    sec.Build()
    pts: list[tuple[float, float, float]] = []
    exp = TopExp_Explorer(sec.Shape(), TopAbs_EDGE)
    while exp.More():
        q = GCPnts_TangentialDeflection(BRepAdaptor_Curve(TopoDS.Edge(exp.Current())), 0.1, deflection, 8)
        for k in range(1, q.NbPoints() + 1):
            p = q.Value(k)
            pts.append((p.X(), p.Y(), p.Z()))
        exp.Next()
    return np.array(pts, dtype=float).reshape(-1, 3)


def loft_overshoot(solid: Any, req: Any, reqs: Sequence[Any] = ()) -> dict[str, Any]:
    """The overshoot item of a smooth loft with ``overshoot_mm`` (module doc). Brackets: its sections and stations in
    order along the common normal. Only the side faces between the first and last bracket are cut (no cap across the
    axis); per gap at most ``COARSE`` evenly spaced planes (every ``OVERSHOOT_STEP_MM`` when that is fewer), then
    planes halving the spacing around the gap's worst until it is at most ``OVERSHOOT_STEP_MM``. When other body
    requirements share the part, only section points within the two brackets' box grown by max(5, 10 × bound) mm count
    (the window is recorded)."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    coarse, deflection = 16, 1e-3  # planes per gap before refining; mm, section sampling (≪ any bound)
    n = req.sections[0].plane.frame().z
    brackets = sorted(((p.frame(), contour_loops(o)[0]) for p, o in
                       [(s.plane, s.outline) for s in req.sections] + [(st.plane, st.outline) for st in req.stations]),
                      key=lambda b: dot3(b[0].origin, n))
    f0 = brackets[0][0]
    th = np.linspace(0.0, 2 * math.pi, DIRECTIONS, endpoint=False)
    E = np.array([[math.cos(t) * f0.x[k] + math.sin(t) * f0.y[k] for k in range(3)] for t in th])  # (D, 3), ⟂ n

    def support(frame: Any, loop: Any) -> np.ndarray:
        return np.array([dot3(frame.origin, e) + loop_support(loop, (dot3(frame.x, e), dot3(frame.y, e))) for e in E])

    sup = [support(f, lp) for f, lp in brackets]
    others = any(r.kind in BODY_KINDS and r.id != req.id for r in reqs)
    margin = max(5.0, 10.0 * float(req.overshoot_mm))
    s_lo, s_hi = dot3(brackets[0][0].origin, n), dot3(brackets[-1][0].origin, n)
    side, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(side)
    for face in topo.faces(solid):
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() == GeomAbs_Plane:
            d = surf.Plane().Axis().Direction()
            if abs(d.X() * n[0] + d.Y() * n[1] + d.Z() * n[2]) > 1 - 1e-9:
                continue  # a cap across the axis: no sampled plane between the brackets meets it
        box = Bnd_Box()
        BRepBndLib.Add_s(face, box)
        lo, hi = box.CornerMin(), box.CornerMax()
        along = [dot3((x, y, z), n) for x in (lo.X(), hi.X()) for y in (lo.Y(), hi.Y()) for z in (lo.Z(), hi.Z())]
        if max(along) >= s_lo and min(along) <= s_hi:
            builder.Add(side, face)
    worst, at, between, planes, empty = 0.0, None, None, 0, []

    def excess_at(fa: Any, sa: float, s: float, cap: np.ndarray) -> tuple[float, Any]:
        """(largest excess over ``cap``, its point) of the section at ``s``; -inf when it cuts no material."""
        nonlocal planes
        pts = _section_points(side, tuple(fa.origin[m] + (s - sa) * n[m] for m in range(3)), n, deflection)
        planes += 1
        if others and len(pts):  # keep the points inside the brackets' support box grown by the margin
            pts = pts[np.all(pts @ E.T <= cap + margin, axis=1)]
        if not len(pts):
            empty.append(round(s, 4))
            return -math.inf, None
        excess = np.max(pts @ E.T, axis=0) - cap
        m = int(np.argmax(excess))
        return float(excess[m]), pts[int(np.argmax(pts @ E[m]))]

    for j in range(len(brackets) - 1):
        (fa, _), (fb, _) = brackets[j], brackets[j + 1]
        sa, sb = dot3(fa.origin, n), dot3(fb.origin, n)
        k = min(max(1, math.ceil((sb - sa) / OVERSHOOT_STEP_MM - 1e-9)), coarse + 1)
        cap = np.maximum(sup[j], sup[j + 1])
        found = {s: excess_at(fa, sa, s, cap) for s in (sa + (sb - sa) * i / k for i in range(1, k))}
        h = (sb - sa) / k
        while found and max(v for v, _ in found.values()) > -math.inf and h > OVERSHOOT_STEP_MM + 1e-9:
            h /= 2  # halve the spacing around the gap's worst
            best = max(found, key=lambda s: found[s][0])
            for s in (best - h, best + h):
                if sa < s < sb and s not in found:
                    found[s] = excess_at(fa, sa, s, cap)
        for value, point in found.values():
            if value > worst:
                worst, between, at = value, (j, j + 1), point
    bound = float(req.overshoot_mm)
    failures: list[str] = []
    if empty:
        failures.append(f"{len(empty)} sampled plane(s) between the sections cut no material (first at {_f(empty[0])} mm "
                        "along the axis)")
    if worst > bound:
        failures.append(f"the loft bulges {_f(worst)} mm beyond the larger neighbouring section between brackets "
                        f"{between[0] + 1} and {between[1] + 1} at {_pt(at)}, allowed {_f(bound)} mm")  # type: ignore[index]
    head = f"{req.id} smooth loft overshoot between {len(brackets)} sections / stations"
    return {"requirement_id": req.id, "kind": "overshoot", "status": "failed" if failures else "passed",
            "message": f"{head}: " + ("; ".join(failures) if failures else
                                      f"{planes} sampled sections within {_f(bound)} mm of their neighbours (worst {_f(worst)} mm)"),
            "failures": failures,
            "expected": {"overshoot_mm": bound, "brackets": len(brackets)},
            "measured": {"planes": planes, "overshoot_mm": round(worst, 6), "at": _rv(at) if at is not None else None,
                         "between": [between[0] + 1, between[1] + 1] if between else None, "empty_planes": empty[:8],
                         "window_margin_mm": margin if others else None},
            "tolerance": {"step_mm": OVERSHOOT_STEP_MM, "coarse_planes_per_gap": float(coarse),
                          "directions": float(DIRECTIONS), "section_deflection_mm": deflection}}


__all__ = ["BOUNDARY_STEP", "check_surface_req", "check_surface_result", "face_type", "loft_overshoot", "readback_step",
           "shared_edge_continuity", "spec_body_kind"]
