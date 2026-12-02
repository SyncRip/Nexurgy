"""Independent acceptance oracle for the unified complementary CAD modeling round (acceptance runbook 2026-11-03,
sections 1-4 and 7 plus the mandatory migration subcases).

``check(fixture, state, step_path)`` reads one STEP file with OCP 7.9 (the target stack) and judges it item by item
against analytic truth written below from the runbook text, never against a shape built by a system under test:
nothing here imports ``app.*`` or ``cad_engines.*``. ``check_assembly(state, step_path)`` does the same for the UC-H3
AP214 assembly (instances, poses, colours, BOM, part geometry).

Fixtures and states: UC-M01..M04 ``G0``..``G3`` (mixed-tool chains), UC-H1/H2/H4 ``in`` (the sender's artifact) and
``out`` (after the receiver's edit), UC-G01..G10 ``G0``, UC-R-CSK and UC-R-NEAR ``in`` / ``out`` (imported base, then
the edit). Items: exactly one valid solid (no loose faces, sealed voids, self-interference or inflated sub-shape
tolerances), volume and bounding box (cross-checks only), sections at named stations matched both ways against the
analytic outline and their areas, bore centres / radii / axes from rings of rays, material runs along lines (through,
blind, floors, walls, semi-axes, entry direction), material probes 0.1 mm off true boundaries, dense radial rays and
analytic surface normals (smooth targets, seams, joints), curve equations on section boundaries (rational arc,
ellipse), planar chamfers and face types. Thresholds are runbook section 1: linear 0.01 mm, angle 0.1 deg, volume
max(0.01 mm3, 1e-4 truth), sampling <= 0.5 mm with end points and extrema. Finite sampling is not a Hausdorff or G2
proof.

``placement`` ({"rz_deg", "translate"}: rotate about world Z, then translate, mm) states the rigid motion of a placed
variant; a fixture with an intrinsic placement (UC-H2) composes it first. The read solid is moved back by the exact
inverse before judging, i.e. the truth is moved once. ``units`` is the length unit the file must declare; OCCT
converts lengths to mm on reading and all judging is in mm, so a file whose unit label and numbers disagree fails the
geometry, not only the label.
"""

from __future__ import annotations

import math
from functools import partial
from pathlib import Path

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check, BRepAlgoAPI_Common
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_Transform
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.Bnd import Bnd_Box
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Ellipse, GeomAbs_Line, GeomAbs_Plane
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Ax1, gp_Ax3, gp_Dir, gp_Lin, gp_Pln, gp_Pnt, gp_Pnt2d, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.IntTools import IntTools_FClass2d
from OCP.STEPControl import STEPControl_Reader
from OCP.TColStd import TColStd_SequenceOfAsciiString
from OCP.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_OUT, TopAbs_SHELL, TopAbs_SOLID,
                        TopAbs_VERTEX)
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from scipy.spatial import cKDTree

VERSION = "nexurgy.uc-oracle/1"
LIN = 0.01  # mm: linear error
ANG = 0.1  # deg: axis / attitude error
SMOOTH = 0.5  # deg: normal angle against the analytic normal / across a declared smooth join (G1 sampling basis)
PROBE = 0.1  # mm: material probes sit this far off a true boundary
ARC = 0.5  # mm: max arc length between truth samples (plus end points and extrema)
DENSE = 0.004  # mm between samples of section edges and of the outline union (nearest-sample error <= DENSE / 2)
PI, R2 = math.pi, math.sqrt(2.0)
X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
STATES = {TopAbs_IN: "IN", TopAbs_OUT: "OUT", TopAbs_ON: "ON"}
DIRS8 = [(math.cos(a), math.sin(a), 0.0) for a in np.radians(np.arange(0, 360, 45))]


def vol_tol(v: float) -> float:
    return max(0.01, 1e-4 * abs(v))


# --------------------------------------------------------------------------- #
# Analytic outlines in a station's (u, v) frame
# --------------------------------------------------------------------------- #


def seg(a, b) -> tuple:
    return ("seg", a, b)


def arc(c, r: float, a0: float, a1: float) -> tuple:
    """Counter-clockwise from a0 to a1 degrees."""
    return ("arc", c, r, a0, a1)


def circle(c, r: float) -> tuple:
    return ("arc", c, r, 0.0, 360.0)


def ellipse(c, a: float, b: float) -> tuple:
    """Semi-axis a along u, b along v."""
    return ("ell", c, a, b)


def point(p) -> tuple:
    return ("pt", p)


def rect(x0: float, y0: float, x1: float, y1: float) -> list[tuple]:
    return [seg((x0, y0), (x1, y0)), seg((x1, y0), (x1, y1)), seg((x1, y1), (x0, y1)), seg((x0, y1), (x0, y0))]


def samples(curve: tuple, step: float) -> np.ndarray:
    """Points along an outline primitive at most ``step`` apart in arc length, with its end points and extrema."""
    kind = curve[0]
    if kind == "pt":
        return np.array([curve[1]], float)
    if kind == "seg":
        a, b = np.asarray(curve[1], float), np.asarray(curve[2], float)
        return a + np.linspace(0, 1, int(np.linalg.norm(b - a) / step) + 2)[:, None] * (b - a)
    if kind == "arc":
        _, c, r, a0, a1 = curve
        t0, t1 = math.radians(a0), math.radians(a1)
        quad = np.arange(math.ceil(t0 / (PI / 2)), math.floor(t1 / (PI / 2)) + 1) * PI / 2
        t = np.concatenate([np.linspace(t0, t1, int(r * (t1 - t0) / step) + 2), quad])
        return np.asarray(c, float) + r * np.c_[np.cos(t), np.sin(t)]
    _, c, a, b = curve
    t = np.concatenate([np.linspace(0, 2 * PI, int(2 * PI * max(a, b) / step) + 2), np.arange(4) * PI / 2])
    return np.asarray(c, float) + np.c_[a * np.cos(t), b * np.sin(t)]


def length(curve: tuple) -> float:
    kind = curve[0]
    if kind == "pt":
        return 0.0
    if kind == "seg":
        return math.dist(curve[1], curve[2])
    if kind == "arc":
        return curve[2] * math.radians(curve[4] - curve[3])
    a, b = curve[2], curve[3]
    return PI * (3 * (a + b) - math.sqrt((3 * a + b) * (a + 3 * b)))


def zplane(z: float) -> tuple:
    return ((0.0, 0.0, z), Z, X)


def frame(plane: tuple) -> tuple[np.ndarray, ...]:
    o, n, x = (np.asarray(v, float) for v in plane)
    n = n / np.linalg.norm(n)
    x = x - (x @ n) * n
    x /= np.linalg.norm(x)
    return o, n, x, np.cross(n, x)


def unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


# --------------------------------------------------------------------------- #
# Measurement on the read solid
# --------------------------------------------------------------------------- #


def _xyz(p) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()])


def _subshapes(shape, kind) -> list:
    out, ex = [], TopExp_Explorer(shape, kind)
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


def _edge_points(edge, step: float) -> np.ndarray:
    c = BRepAdaptor_Curve(edge)
    t0, t1 = c.FirstParameter(), c.LastParameter()
    n = int(GCPnts_AbscissaPoint.Length_s(c) / step) + 2
    kind = c.GetType()
    if kind == GeomAbs_Line:
        a, b = _xyz(c.Value(t0)), _xyz(c.Value(t1))
        return a + np.linspace(0, 1, n)[:, None] * (b - a)
    if kind in (GeomAbs_Circle, GeomAbs_Ellipse):
        g = c.Circle() if kind == GeomAbs_Circle else c.Ellipse()
        ra, rb = (g.Radius(), g.Radius()) if kind == GeomAbs_Circle else (g.MajorRadius(), g.MinorRadius())
        ax, t = g.Position(), np.linspace(t0, t1, 2 * n)
        return (_xyz(ax.Location()) + np.outer(ra * np.cos(t), _xyz(ax.XDirection()))
                + np.outer(rb * np.sin(t), _xyz(ax.YDirection())))
    return np.array([_xyz(c.Value(u)) for u in np.linspace(t0, t1, 2 * n)])  # non-uniform speed: twice as dense


def _area(face) -> float:
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return g.Mass()


def _max_tolerance(shape) -> float:
    tols = [BRep_Tool.Tolerance_s(TopoDS.Vertex_s(v)) for v in _subshapes(shape, TopAbs_VERTEX)]
    tols += [BRep_Tool.Tolerance_s(TopoDS.Edge_s(e)) for e in _subshapes(shape, TopAbs_EDGE)]
    tols += [BRep_Tool.Tolerance_s(TopoDS.Face_s(f)) for f in _subshapes(shape, TopAbs_FACE)]
    return max(tols, default=0.0)


def _fit_circle(xy: np.ndarray) -> tuple[float, float, float, float]:
    """Least-squares (Kasa) circle: centre, radius and the largest radial residual; exact for points on a circle."""
    a = np.c_[2 * xy, np.ones(len(xy))]
    (cx, cy, c), *_ = np.linalg.lstsq(a, (xy ** 2).sum(1), rcond=None)
    r = math.sqrt(max(c + cx * cx + cy * cy, 0.0))
    return cx, cy, r, float(np.abs(np.hypot(xy[:, 0] - cx, xy[:, 1] - cy) - r).max())


def _clean(v):
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, np.ndarray)):
        return [_clean(x) for x in v]
    if isinstance(v, (float, np.floating)):
        return round(float(v), 6) if math.isfinite(v) else None
    return v


def _item(iid: str, what: str, measured, expected, tol, ok: bool) -> dict:
    return {"id": iid, "what": what, "measured": _clean(measured), "expected": _clean(expected), "tol": tol,
            "ok": bool(ok)}


def _runs_match(got: list, want: list) -> bool:
    return len(got) == len(want) and all(abs(a - c) <= LIN and abs(b - e) <= LIN for (a, b), (c, e) in zip(got, want))


class Judge:
    """Measures one solid (in the fixture's own frame, mm) and records one item per stated requirement."""

    def __init__(self, solid, items: list[dict]):
        self.solid, self.items = solid, items
        self.rays = IntCurvesFace_ShapeIntersector()
        self.rays.Load(solid, 1e-7)
        self.cls = BRepClass3d_SolidClassifier(solid)
        self.faces = [TopoDS.Face_s(f) for f in _subshapes(solid, TopAbs_FACE)]
        self._sections: dict = {}
        g = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, g, 1e-7)  # adaptive: exact to ~1e-9 relative on B-spline faces too
        b = Bnd_Box()
        BRepBndLib.AddOptimal_s(solid, b, False, False)
        valid = BRepCheck_Analyzer(solid).IsValid()
        self.summary = {
            "valid": valid, "shells": len(_subshapes(solid, TopAbs_SHELL)), "volume": g.Mass(),
            "bbox": [*_xyz(b.CornerMin()), *_xyz(b.CornerMax())], "max_tolerance": _max_tolerance(solid),
            # BRepAlgoAPI_Check repeats BRepCheck first, so it isolates self-interference only on a valid solid
            "self_interference": (not BRepAlgoAPI_Check(solid, False, True).IsValid()) if valid else None}

    def add(self, iid: str, what: str, measured, expected, tol, ok: bool | None = None) -> None:
        if ok is None:
            ok = measured is not None and abs(measured - expected) <= tol
        self.items.append(_item(iid, what, measured, expected, tol, ok))

    # --- primitive measurements ---

    def state(self, p) -> str:
        self.cls.Perform(gp_Pnt(*map(float, p)), 1e-7)
        return STATES.get(self.cls.State(), "UNKNOWN")

    def inside(self, p) -> bool:
        return self.state(p) == "IN"

    def along(self, p, d, reach: float) -> list[tuple[float, float]]:
        """Material intervals (distances from p) along the segment p + t d, t in [0, reach]: exact face crossings,
        each piece classified at its midpoint."""
        p, d = np.asarray(p, float), unit(d)
        self.rays.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), 0.0, reach)
        ws = sorted({0.0, reach, *(self.rays.WParameter(i) for i in range(1, self.rays.NbPnt() + 1))})
        out: list[tuple[float, float]] = []
        for a, b in zip(ws, ws[1:]):
            if b - a > 1e-9 and self.inside(p + d * (a + b) / 2):
                if out and abs(out[-1][1] - a) < 1e-9:
                    out[-1] = (out[-1][0], b)
                else:
                    out.append((a, b))
        return out

    def section_uv(self, plane: tuple, cap: bool = False) -> tuple[np.ndarray, float]:
        """Dense boundary points (u, v) and area of the solid's region in the plane: its planar faces on the plane
        for a cap station, else its common with the plane."""
        key = (tuple(map(tuple, plane)), cap)
        if key not in self._sections:
            o, n, x, y = frame(plane)
            if cap:
                faces = []
                for f in self.faces:
                    s = BRepAdaptor_Surface(f)
                    if s.GetType() == GeomAbs_Plane:
                        ax = s.Plane().Axis()
                        if abs(abs(_xyz(ax.Direction()) @ n) - 1) < 1e-9 and abs((_xyz(ax.Location()) - o) @ n) < 1e-6:
                            faces.append(f)
            else:
                tool = BRepBuilderAPI_MakeFace(gp_Pln(gp_Ax3(gp_Pnt(*o), gp_Dir(*n), gp_Dir(*x))), -1e3, 1e3, -1e3, 1e3)
                faces = _subshapes(BRepAlgoAPI_Common(self.solid, tool.Face()).Shape(), TopAbs_FACE)
            edges = [TopoDS.Edge_s(e) for f in faces for e in _subshapes(f, TopAbs_EDGE)]
            # the region's boundary: edges of exactly one face (a split coplanar face's shared edge is interior)
            pts = [_edge_points(e, DENSE) for e in edges if not BRep_Tool.Degenerated_s(e)
                   and sum(e.IsSame(other) for other in edges) == 1]
            uv = (np.vstack(pts) - o) @ np.c_[x, y] if pts else np.empty((0, 2))
            self._sections[key] = (uv, sum(_area(f) for f in faces))
        return self._sections[key]

    def _faces_at(self, p, tol: float = LIN) -> list[np.ndarray]:
        """Outward unit normals of every face whose surface passes within ``tol`` of p inside the face's domain."""
        ns = []
        for f in self.faces:
            proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, p)), BRep_Tool.Surface_s(f))
            if proj.NbPoints() and proj.LowerDistance() <= tol:
                u, v = proj.LowerDistanceParameters()
                if IntTools_FClass2d(f, 1e-7).Perform(gp_Pnt2d(u, v)) != TopAbs_OUT:
                    q, nv = gp_Pnt(), gp_Vec()
                    BRepGProp_Face(f).Normal(u, v, q, nv)
                    if nv.Magnitude() > 1e-12:
                        ns.append(unit(_xyz(nv)))
        return ns

    # --- requirement items ---

    def volume(self, v: float) -> None:
        self.add("volume", "solid volume (cross-check only; local items decide)", self.summary["volume"], v, vol_tol(v))

    def bbox(self, lo, hi) -> None:
        got, want = self.summary["bbox"], [*lo, *hi]
        dev = max(abs(a - b) for a, b in zip(got, want))
        self.add("bbox", "bounding box [xmin, ymin, zmin, xmax, ymax, zmax]", got, want, LIN, dev <= LIN)

    def section(self, sid: str, label: str, plane: tuple, pieces: dict[str, list], area: float, cap: bool = False):
        """Each named piece of the stated outline lies on the section (truth sampled every ARC mm with end points
        and extrema), the section has no boundary away from the stated outline, and its area matches."""
        uv, got = self.section_uv(plane, cap)
        curves = [c for cs in pieces.values() for c in cs]
        self.add(f"{sid}.area", f"{label}: region area", got, area, LIN * sum(map(length, curves)))
        tree = cKDTree(uv) if len(uv) else None
        for name, cs in pieces.items():
            truth = np.vstack([samples(c, ARC) for c in cs])
            dev = float(tree.query(truth)[0].max()) if tree else math.inf
            self.add(f"{sid}.{name}", f"{label}: stated {name} lies on the section boundary (max distance)", dev, 0.0,
                     LIN)
        extra = float(cKDTree(np.vstack([samples(c, DENSE) for c in curves])).query(uv)[0].max()) if tree else math.inf
        self.add(f"{sid}.extra", f"{label}: no section boundary away from the stated outline (max distance)", extra,
                 0.0, LIN)

    def on_curve(self, cid: str, label: str, plane: tuple, dist, keep) -> None:
        """Every section boundary point selected by ``keep(uv)`` satisfies the stated curve equation: ``dist(uv)``
        is its (first-order) distance from the curve."""
        uv, _ = self.section_uv(plane)
        sel = uv[keep(uv)] if len(uv) else uv
        dev = float(np.abs(dist(sel)).max()) if len(sel) else None
        self.add(cid, f"{label} ({len(sel)} boundary points)", dev, 0.0, LIN)

    def bore(self, bid: str, label: str, centre, axis, r: float, stations, sweep=(0.0, 360.0), n: int = 24):
        """Rings of rays from the stated axis (perpendicular to it) at each station: the first wall hits fit a circle
        whose centre must sit on the axis with radius r; the fitted centres give the axis direction."""
        c0, d = np.asarray(centre, float), unit(axis)
        ref = np.array(X if abs(d[0]) < 0.9 else Y)
        e1 = unit(ref - (ref @ d) * d)  # +x for a vertical axis, so sweep angles are the usual ones
        e2 = np.cross(d, e1)
        full = sweep[1] - sweep[0] >= 360
        ang = np.radians(np.linspace(sweep[0], sweep[1], n, endpoint=not full))
        fits = []
        for s in stations:
            a = c0 + s * d
            h = np.array([(runs[0][0] if runs else math.inf) for runs in
                          (self.along(a, math.cos(t) * e1 + math.sin(t) * e2, r + 20.0) for t in ang)])
            ok = np.isfinite(h).all() and h.min() > 1e-6  # the axis point is open and every ray meets a wall
            fits.append((s, *_fit_circle(np.c_[h * np.cos(ang), h * np.sin(ang)])) if ok else None)
        good = [f for f in fits if f is not None]
        if len(good) < len(fits):
            off = rad = res = None
        else:
            off = max(math.hypot(cx, cy) for _, cx, cy, _, _ in good)
            rad = max((f[3] for f in good), key=lambda v: abs(v - r))
            res = max(f[4] for f in good)
        where = f"{label} (axis through {np.round(c0, 4).tolist()} along {np.round(d, 4).tolist()})"
        self.add(f"{bid}.centre", f"{where}: fitted centre offset from the axis", off, 0.0, LIN)
        self.add(f"{bid}.radius", f"{where}: fitted radius", rad, r, LIN)
        self.add(f"{bid}.round", f"{where}: largest radial residual of the wall hits", res, 0.0, LIN)
        if len(stations) > 1:
            angle = None
            if off is not None:
                pts = [c0 + s * d + cx * e1 + cy * e2 for s, cx, cy, _, _ in good]
                v = pts[-1] - pts[0]
                angle = math.degrees(math.acos(min(1.0, abs(v @ d) / np.linalg.norm(v))))
            self.add(f"{bid}.axis", f"{where}: fitted centre line vs the axis (deg)", angle, 0.0, ANG)

    def column(self, cid: str, label: str, point, direction, s0: float, s1: float, runs: list) -> None:
        """Material intervals along the line through ``point`` for s in [s0, s1], s the coordinate along the
        direction (point . d + t; the world coordinate for an axis-aligned line)."""
        p, d = np.asarray(point, float), unit(direction)
        start = p + (s0 - p @ d) * d
        got = [(a + s0, b + s0) for a, b in self.along(start, d, s1 - s0)]
        self.add(cid, f"{label}: material intervals along the line", got, runs, LIN, _runs_match(got, runs))

    def ring(self, rid: str, label: str, origin, dirs, reach: float, runs: list) -> None:
        """Material intervals (distance from ``origin``) along each ray; every ray must show ``runs``."""
        got = [self.along(origin, d, reach) for d in dirs]
        worst = next((g for g in got if not _runs_match(g, runs)), got[0])
        self.add(rid, f"{label}: material intervals along {len(dirs)} rays (worst shown)", worst, runs, LIN,
                 _runs_match(worst, runs))

    def radial(self, rid: str, label: str, stations) -> None:
        """Dense stations ``(origin, direction, (r_in, r_out))``: along each ray the only material is the wall from
        r_in to r_out; the measured value is the largest boundary deviation (inf where the run count differs)."""
        worst = 0.0
        for origin, d, (ri, ro) in stations:
            got = self.along(origin, d, ro + 10.0)
            worst = max(worst, max(abs(got[0][0] - ri), abs(got[0][1] - ro)) if len(got) == 1 else math.inf)
        self.add(rid, f"{label}: {len(stations)} rays, largest wall boundary deviation", worst, 0.0, LIN)

    def probe(self, p, material: bool, label: str = "") -> None:
        want = "IN" if material else "OUT"
        got = self.state(p)
        self.add(f"probe({','.join(f'{v:g}' for v in p)})", f"{'material' if material else 'void'} {label}".strip(),
                 got, want, None, got == want)

    def count(self, cid: str, what: str, failures: list) -> None:
        self.add(cid, what, len(failures), 0, 0, not failures)

    def normals(self, nid: str, label: str, points) -> None:
        """At each stated boundary point ``(p, n)`` some face passes within LIN, and every face holding the point has
        the analytic outward normal n (largest angle, deg; a crease or a wrong tangent shows as a large angle)."""
        worst = 0.0
        for p, n in points:
            ns = self._faces_at(p)
            if not ns:
                worst = math.inf
                break
            worst = max(worst, *(math.degrees(math.acos(min(1.0, float(m @ unit(n))))) for m in ns))
        self.add(nid, f"{label}: {len(points)} points, largest angle to the analytic normal (deg)", worst, 0.0, SMOOTH)

    def smooth(self, sid: str, label: str, points) -> None:
        """At each stated join point, every face holding it has the same outward normal (largest angle, deg)."""
        worst = 0.0
        for p in points:
            ns = self._faces_at(p, 1e-6)
            if len(ns) < 2:
                worst = math.inf  # no join at the stated point
                break
            pairs = (min(1.0, a @ b) for i, a in enumerate(ns) for b in ns[i + 1:])
            worst = max(worst, *(math.degrees(math.acos(c)) for c in pairs))
        self.add(sid, f"{label}: normal angle across the join (deg)", worst, 0.0, SMOOTH)

    def planar(self, pid: str, label: str, normal, points) -> None:
        """The boundary meets each ray cast inward along -normal from 1 mm outside the stated plane exactly on it."""
        n, worst = unit(normal), 0.0
        for q in points:
            runs = self.along(np.asarray(q, float) + n, -n, 2.0)
            worst = max(worst, abs(1.0 - runs[0][0]) if runs else math.inf)
        self.add(pid, f"{label}: boundary distance from the stated plane", worst, 0.0, LIN)

    def all_planar(self, fid: str, label: str) -> None:
        bent = [i for i, f in enumerate(self.faces) if BRepAdaptor_Surface(f).GetType() != GeomAbs_Plane]
        self.add(fid, f"{label}: faces that are not planes", len(bent), 0, 0, not bent)


# --------------------------------------------------------------------------- #
# Truth per fixture state (runbook sections 2-4 and the mandatory subcases)
# --------------------------------------------------------------------------- #


def through_hole(j: Judge, hid: str, xy, r: float, zs, z0: float, z1: float) -> None:
    label = f"{hid} R{r:g} at ({xy[0]:g},{xy[1]:g})"
    j.bore(hid, label, (*xy, 0.0), Z, r, zs)
    j.column(f"{hid}.through", f"{label}, through z {z0:g}..{z1:g}", (*xy, 0.0), Z, z0 - 1, z1 + 1, [])


def rim_probes(j: Judge, name: str, cx: float, cy: float, r: float, z: float) -> None:
    """0.1 mm inside (void) and outside (material) a vertical hole's rim on the line y = cy, both sides."""
    for side in (-1, 1):
        j.probe((cx + side * (r - PROBE), cy, z), False, f"{name}, 0.1 inside its rim")
        j.probe((cx + side * (r + PROBE), cy, z), True, f"{name}, 0.1 outside its rim")


M01 = {"G0": (25, 5, 5), "G1": (25, 6, 5), "G2": (30, 6, 5), "G3": (30, 6, 7)}  # left x, left R, right R


def m01(j: Judge, st: str) -> None:
    """100x60x10 plate, left hole at (lx,30), right hole at (75,30), both through."""
    lx, rl, rr = M01[st]
    j.volume(60000 - 10 * PI * (rl * rl + rr * rr))
    j.bbox((0, 0, 0), (100, 60, 10))
    j.section("z5", f"z=5 section, left hole R{rl:g} at ({lx},30), right hole R{rr:g} at (75,30)", zplane(5),
              {"outline": rect(0, 0, 100, 60), "hole_left": [circle((lx, 30), rl)],
               "hole_right": [circle((75, 30), rr)]}, 6000 - PI * (rl * rl + rr * rr))
    through_hole(j, "hole_left", (lx, 30), rl, (1, 5, 9), 0, 10)
    through_hole(j, "hole_right", (75, 30), rr, (1, 5, 9), 0, 10)
    rim_probes(j, "left hole", lx, 30, rl, 5)
    rim_probes(j, "right hole", 75, 30, rr, 5)
    if st in ("G2", "G3"):  # the moved hole: old opening refilled, new one open (runbook probes)
        j.probe((20, 30, 5), True, "west of the moved left hole (old opening refilled)")
        j.probe((35, 30, 5), False, "inside the moved left hole")
    else:  # (20,30,5) lies exactly on the G0 rim: no probe there
        if st == "G1":
            j.probe((20, 30, 5), False, "inside the left R6 hole")
        j.probe((35, 30, 5), True, "east of the left hole")


M02 = {"G0": (18, 2, 50), "G1": (17, 2, 50), "G2": (17, 3, 50), "G3": (17, 3, 55)}  # inner R, floor, height


def m02(j: Judge, st: str) -> None:
    """Open cup: outer R20 from z=0, inner R ri from the floor to the open top."""
    ri, fl, h = M02[st]
    j.volume(PI * (400 * h - ri * ri * (h - fl)))
    j.bbox((-20, -20, 0), (20, 20, h))
    j.section("z25", f"z=25 section, wall R{ri:g}..R20", zplane(25),
              {"outer": [circle((0, 0), 20)], "inner": [circle((0, 0), ri)]}, PI * (400 - ri * ri))
    j.ring("wall_z25", f"z=25 radial rays from the axis: side wall {20 - ri:g} thick", (0, 0, 25), DIRS8, 30, [(ri, 20)])
    j.column("floor", f"axis z -1..{fl + 1:g}: floor z 0..{fl:g}", (0, 0, 0), Z, -1, fl + 1, [(0, fl)])
    j.column("cavity", f"axis z {fl + 1:g}..{h - 1:g}: empty cavity", (0, 0, 0), Z, fl + 1, h - 1, [])
    j.column("open_top", f"axis z {h - 1:g}..{h + 5:g}: open top, no lid", (0, 0, 0), Z, h - 1, h + 5, [])
    j.column("wall_height", f"mid-wall line r={(ri + 20) / 2:g}: wall z 0..{h:g}", ((ri + 20) / 2, 0, 0), Z, -1, h + 1,
             [(0, h)])
    j.probe((0, 0, fl - PROBE), True, "floor, 0.1 below the cavity bottom")
    j.probe((0, 0, fl + PROBE), False, "cavity, 0.1 above its bottom")


M03 = {"G0": (40, 20, 60), "G1": (40, 24, 60), "G2": (40, 24, 70), "G3": (44, 24, 70)}  # bottom x, top x, height


def m03(j: Judge, st: str) -> None:
    """Ruled loft: centred bw x 30 at z=0 to tw x 20 at z=h; section at t=z/h is (bw+(tw-bw)t) x (30-10t)."""
    bw, tw, h = M03[st]
    j.volume(h / 6 * (bw * 30 + 4 * (bw + tw) / 2 * 25 + tw * 20))  # prismatoid (exact for a ruled rectangle loft)
    j.bbox((-bw / 2, -15, 0), (bw / 2, 15, h))
    for k in range(13):  # end faces and the 11 layers between
        t = k / 12
        hx, hy = (bw + (tw - bw) * t) / 2, (30 - 10 * t) / 2
        sid = "bottom" if k == 0 else "top" if k == 12 else f"layer{k:02d}"
        j.section(sid, f"z={h * t:g} {'face' if k in (0, 12) else 'section'}, {2 * hx:g}x{2 * hy:g} centred, unturned",
                  zplane(h * t), {"rect": rect(-hx, -hy, hx, hy),
                                  "corners": [point(c) for c in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy))]},
                  4 * hx * hy, cap=k in (0, 12))


M04 = {"G0": (2, 30, 4), "G1": (2.5, 30, 4), "G2": (2.5, 35, 4), "G3": (2.5, 35, 4.5)}  # inner R, path R, outer R


def m04(j: Judge, st: str) -> None:
    """Quarter bend: centreline (rp cos t, rp sin t, 0), t 0..90 deg, ring ro / ri, bore open at both ends."""
    ri, rp, ro = M04[st]
    j.volume(PI * (ro * ro - ri * ri) * rp * PI / 2)
    j.bbox((0, 0, -ro), (rp + ro, rp + ro, ro))
    for deg in (0, 45, 90):
        t = math.radians(deg)
        radial = (math.cos(t), math.sin(t), 0.0)
        plane = ((rp * radial[0], rp * radial[1], 0.0), (-math.sin(t), math.cos(t), 0.0), radial)
        j.section(f"theta{deg}", f"normal section at theta={deg}: outer R{ro:g} / inner R{ri:g} on the R{rp:g} arc",
                  plane, {"outer": [circle((0, 0), ro)], "inner": [circle((0, 0), ri)]}, PI * (ro * ro - ri * ri),
                  cap=deg in (0, 90))
    th = np.linspace(PROBE / rp, PI / 2 - PROBE / rp, int(rp * PI / 2 / ARC) + 2)
    centre = [np.array([rp * math.cos(t), rp * math.sin(t), 0.0]) for t in th]
    j.count("bore.continuous", f"centreline on R{rp:g} void at {len(th)} points (open bore)",
            [c for c in centre if j.state(c) != "OUT"])
    rm = (ri + ro) / 2
    wall = [c + rm * u for c in centre for u in (unit(c), -unit(c), np.array(Z), -np.array(Z))]
    j.count("wall.material", f"mid-wall points {rm:g} from the centreline in material", [w for w in wall if not j.inside(w)])


def sector(j: Judge, h: float) -> None:
    """Quarter disc R32 (rational quadratic arc, weights 1, sqrt2/2, 1) extruded z 0..h."""
    r = 32.0
    j.volume(PI * r * r / 4 * h)
    j.bbox((0, 0, 0), (r, r, h))
    pieces = {"arc": [arc((0, 0), r, 0, 90)], "edge_x": [seg((0, 0), (r, 0))], "edge_y": [seg((0, r), (0, 0))],
              "arc_end_x": [point((r, 0))], "arc_end_y": [point((0, r))], "arc45": [point((r / R2, r / R2))]}
    for sid, z, cap in (("bottom", 0, True), ("mid", h / 2, False), ("top", h, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}, quarter disc R{r:g}", zplane(z), pieces,
                  PI * r * r / 4, cap)
    j.on_curve("arc.radius", f"z={h / 2:g} section: boundary points off the straight edges satisfy x^2+y^2={r * r:g}",
               zplane(h / 2), lambda uv: np.hypot(uv[:, 0], uv[:, 1]) - r,
               lambda uv: (uv[:, 0] > PROBE) & (uv[:, 1] > PROBE))
    j.column("height", f"(10,10): material z 0..{h:g}", (10, 10, 0), Z, -1, h + 1, [(0, h)])


def g01(j: Judge) -> None:
    j.volume(60000 - 250 * (4 - PI))
    j.bbox((0, 0, 0), (100, 60, 10))
    pieces = {"side_y0": [seg((5, 0), (95, 0))], "side_x100": [seg((100, 5), (100, 55))],
              "side_y60": [seg((95, 60), (5, 60))], "side_x0": [seg((0, 55), (0, 5))],
              "fillet_x100y0": [arc((95, 5), 5, -90, 0)], "fillet_x100y60": [arc((95, 55), 5, 0, 90)],
              "fillet_x0y60": [arc((5, 55), 5, 90, 180)], "fillet_x0y0": [arc((5, 5), 5, 180, 270)]}
    for sid, z, cap in (("z5", 5, False), ("z0", 0, True), ("z10", 10, True)):
        j.section(sid, f"z={z} {'face' if cap else 'section'}, 100x60 R5 rounded rectangle", zplane(z), pieces,
                  6000 - (4 - PI) * 25, cap)
    joins = [(5, 0), (95, 0), (100, 5), (100, 55), (95, 60), (5, 60), (0, 55), (0, 5)]
    j.smooth("fillets.tangent", "R5 fillets meet the flat sides tangentially at z=5", [(*p, 5.0) for p in joins])
    for x, y in ((50, PROBE), (50, 60 - PROBE), (PROBE, 30), (100 - PROBE, 30)):  # horizontal edges stay sharp
        for z in (PROBE, 10 - PROBE):
            j.probe((x, y, z), True, "0.1 inside a horizontal edge (not rounded)")


def g02(j: Judge) -> None:
    j.volume(9500 * PI)
    j.bbox((-15, -15, 0), (15, 15, 60))
    for z, ro in ((20, 15), (50, 10)):
        j.section(f"z{z}", f"z={z} section, outer R{ro} / bore R5 coaxial", zplane(z),
                  {"outer": [circle((0, 0), ro)], "inner": [circle((0, 0), 5)]}, PI * (ro * ro - 25))
    through_hole(j, "bore", (0, 0), 5.0, (10, 30, 50, 57.5), 0, 60)
    j.probe((0, 0, 57.5), False, "bore open near the top end (no material left at z 55..60)")
    j.column("shoulder", "x=12.5 (between R10 and R15): material z 0..40, step at z=40", (12.5, 0, 0), Z, -1, 61,
             [(0, 40)])


def g03(j: Judge) -> None:
    j.volume(48000 - 308 * PI)
    j.bbox((0, 0, 0), (80, 50, 12))
    j.section("z5", "z=5 section, through hole R3", zplane(5),
              {"outline": rect(0, 0, 80, 50), "hole": [circle((30, 25), 3)]}, 4000 - 9 * PI)
    j.section("z9", "z=9 section, counterbore R7", zplane(9),
              {"outline": rect(0, 0, 80, 50), "cbore": [circle((30, 25), 7)]}, 4000 - 49 * PI)
    through_hole(j, "hole", (30, 25), 3.0, (1, 4, 6), 0, 12)
    j.bore("cbore", "counterbore R7 entered from z=12", (30, 25, 9.5), Z, 7.0, (-2, 0, 2))
    j.column("cbore.floor", "x=34.5 in the counterbore: material z 0..7 (step at z=7, entered from the top face)",
             (34.5, 25, 0), Z, -1, 13, [(0, 7)])
    j.probe((34.5, 25, 7 + PROBE), False, "counterbore, 0.1 above its floor")
    j.probe((34.5, 25, 7 - PROBE), True, "plate, 0.1 below the counterbore floor")


def g05(j: Judge) -> None:
    j.volume(23884 / 3)
    j.bbox((0, 0, 0), (20, 20, 20))
    for sid, z, h, cap in (("z0", 0, 10, True), ("z19", 19, 10, False), ("z19.5", 19.5, 9.5, False), ("z20", 20, 9, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}, {2 * h:g}x{2 * h:g} centred", zplane(z),
                  {"square": rect(10 - h, 10 - h, 10 + h, 10 + h)}, 4 * h * h, cap)
    ws, ss = (0.2, 0.5, 0.8), (3, 6.5, 10, 13.5, 17)
    sides = (("y0", (0, -1, 1), lambda s, w: (s, w, 19 + w)), ("y20", (0, 1, 1), lambda s, w: (s, 20 - w, 19 + w)),
             ("x0", (-1, 0, 1), lambda s, w: (w, s, 19 + w)), ("x20", (1, 0, 1), lambda s, w: (20 - w, s, 19 + w)))
    for side, n, pt in sides:  # (s along the edge, w across the chamfer) -> point on the ideal chamfer plane
        j.planar(f"chamfer_{side}", f"top edge at {side}: flat 1x45 deg chamfer plane", n,
                 [pt(s, w) for s in ss for w in ws])
    j.all_planar("faces.planar", "chamfered cube (a fillet would add cylinder / torus / B-spline faces)")


def g06(j: Judge) -> None:
    j.volume(8460 * PI)
    j.bbox((-20, -30, 0), (40, 30, 60))
    _tube_checks(j, lambda t: (10 * t, 20 + 10 * t, 17 + 10 * t))


def _g09(t: float) -> tuple[float, float, float]:
    r = 20 + 40 * t * (1 - t)
    return 10 * t, r, r - 3


def g09(j: Judge) -> None:
    j.volume(9060 * PI)
    j.bbox((-25.625, -30, 0), (35.625, 30, 60))  # x extremes at t=0.375 / 0.625, y at t=0.5
    _tube_checks(j, _g09)
    zs = np.arange(PROBE, 60, 0.5)  # every 0.5 mm in z: covers t=0.375 / 0.5 / 0.625 (extrema) to within 0.05 mm
    j.radial("radial.dense", "radial rays every 0.5 mm in z, 8 directions, wall R(t)-3..R(t) (same-z radial)",
             [((c, 0.0, z), d, (ri, ro)) for z in zs for c, ro, ri in [_g09(z / 60)] for d in DIRS8])
    pts_o, pts_i = [], []
    for z in (5, 15, 22.5, 30, 37.5, 45, 55):
        t = z / 60
        c, ro, ri = _g09(t)
        dr = (40 - 80 * t) / 60  # dR/dz, the same for both walls; dc/dz = 1/6
        for a in np.radians((0, 90, 180, 270)):  # 0 / 180 deg: where loft seams sit
            ca, sa = math.cos(a), math.sin(a)
            n = (ca, sa, -(ca / 6 + dr))  # gradient of (x-c(z))^2 + y^2 - R(z)^2, divided by 2R
            pts_o.append(((c + ro * ca, ro * sa, z), n))
            pts_i.append(((c + ri * ca, ri * sa, z), tuple(-v for v in n)))
    j.normals("outer.normal", "outer surface on the smooth target (seams at 0/180 deg included)", pts_o)
    j.normals("inner.normal", "inner surface on the smooth target", pts_i)


def _tube_checks(j: Judge, law) -> None:
    """Open-ended tube about a slanted centre line; ``law(t) -> (centre x, outer R, inner R)``, t = z/60: sections at
    t = 0, .25, .5, .75, 1, same-z radial wall rays there and a hollow centre line from end to end."""
    for t in (0, 0.25, 0.5, 0.75, 1):
        z = 60 * t
        c, ro, ri = law(t)
        j.section(f"z{z:g}", f"z={z:g} {'face' if t in (0, 1) else 'section'}: outer R{ro:g} / inner R{ri:g} about "
                  f"({c:g},0)", zplane(z), {"outer": [circle((c, 0), ro)], "inner": [circle((c, 0), ri)]},
                  PI * (ro * ro - ri * ri), cap=t in (0, 1))
        zr = min(max(z, PROBE), 60 - PROBE)  # rays off the end faces
        c, ro, ri = law(zr / 60)
        j.ring(f"radial_z{z:g}", f"z={zr:g}: rays from ({c:g},0) meet the wall R{ri:g}..R{ro:g} (radial thickness "
               f"{ro - ri:g})", (c, 0, zr), DIRS8, ro + 10, [(ri, ro)])
    j.column("cavity", "centre line (10t, 0, 60t): hollow end to end (both ends open, not filled)", (0, 0, 0),
             (10, 0, 60), -1, math.hypot(10, 60) + 1, [])


def g07(j: Judge) -> None:
    """S tube: arc 1 about (30,0,0) from (0,0,0) to (30,0,30), arc 2 about (30,0,60) to (60,0,60), ring 4 / 2."""
    j.volume(360 * PI * PI)
    j.bbox((-4, -4, 0), (64, 4, 60))
    s = 30 / R2
    stations = (("start", (0, 0, 0), (0, 0, 1)), ("arc1_mid", (30 - s, 0, s), (1 / R2, 0, 1 / R2)),
                ("joint", (30, 0, 30), (1, 0, 0)), ("arc2_mid", (30 + s, 0, 60 - s), (1 / R2, 0, 1 / R2)),
                ("end", (60, 0, 60), (0, 0, 1)))
    for sid, p, t in stations:
        cap = sid in ("start", "end")
        j.section(sid, f"normal section at {sid} {p}: outer R4 / inner R2 on the path", (p, t, Y),
                  {"outer": [circle((0, 0), 4)], "inner": [circle((0, 0), 2)]}, 12 * PI, cap)
    th = np.linspace(PROBE / 30, PI / 2 - PROBE / 30, int(15 * PI / ARC) + 2)
    path = [(np.array([30 - 30 * math.cos(t), 0, 30 * math.sin(t)]), np.array([-math.cos(t), 0, math.sin(t)]))
            for t in th]  # arc 1, normal pointing away from its centre
    path += [(np.array([30 + 30 * math.sin(t), 0, 60 - 30 * math.cos(t)]), np.array([math.sin(t), 0, -math.cos(t)]))
             for t in th]  # arc 2
    j.count("bore.continuous", f"path centre line void at {len(path)} points (one continuous open bore)",
            [p for p, _ in path if j.state(p) != "OUT"])
    wall = [p + 3 * u for p, n in path for u in (n, -n, np.array(Y), -np.array(Y))]
    j.count("wall.material", "mid-wall points 3 from the path in material", [w for w in wall if not j.inside(w)])
    ring = [(np.array([30, 0, 30]) + 4 * np.asarray(u), u) for u in ((0, 0, 1), (0, 0, -1), (0, 1, 0), (0, -1, 0))]
    j.normals("joint.tangent", "outer surface at the joint (30,0,30): radial normals of a tube running along +x", ring)


def g08(j: Judge) -> None:
    j.volume(15360 - 36 * PI)
    j.bbox((0, 0, 0), (40, 40, 24))
    j.section("z22", "z=22 upper plate with the R3 hole at (20,20)", zplane(22),
              {"outline": rect(0, 0, 40, 40), "hole": [circle((20, 20), 3)]}, 1600 - 9 * PI)
    j.section("z12", "z=12 bridge only", zplane(12), {"bridge": rect(0, 0, 4, 40)}, 160)
    j.section("z2", "z=2 lower plate intact (protected)", zplane(2), {"outline": rect(0, 0, 40, 40)}, 1600)
    j.bore("hole", "upper-plate hole R3", (20, 20, 22), Z, 3.0, (-1.5, 0, 1.5))
    j.column("hole.column", "(20,20): lower plate z 0..4, gap, hole through the upper plate", (20, 20, 0), Z, -1, 25,
             [(0, 4)])
    j.probe((20, 20, 22), False, "inside the upper-plate hole")
    j.probe((20, 20, 2), True, "protected lower plate under the hole")
    rim_probes(j, "upper-plate hole", 20, 20, 3, 22)


def g10(j: Judge) -> None:
    j.volume(4650 * PI)
    j.bbox((-40, -20, 0), (40, 20, 6))
    j.section("z3", "z=3 section, x^2/1600+y^2/400=1 with central hole R5", zplane(3),
              {"ellipse": [ellipse((0, 0), 40, 20)], "hole": [circle((0, 0), 5)]}, PI * 775)

    def dist(uv):  # first-order distance |F| / |grad F| of F = x^2/a^2 + y^2/b^2 - 1
        f = uv[:, 0] ** 2 / 1600 + uv[:, 1] ** 2 / 400 - 1
        return f / np.hypot(2 * uv[:, 0] / 1600, 2 * uv[:, 1] / 400)

    j.on_curve("ellipse.equation", "z=3 section: outer boundary satisfies x^2/1600+y^2/400=1", zplane(3), dist,
               lambda uv: np.hypot(uv[:, 0], uv[:, 1]) > 5 + 1)
    j.ring("semi_a", "z=3 along +-x from the centre: hole to semi-axis 40", (0, 0, 3), [X, (-1, 0, 0)], 50, [(5, 40)])
    j.ring("semi_b", "z=3 along +-y from the centre: hole to semi-axis 20", (0, 0, 3), [Y, (0, -1, 0)], 50, [(5, 20)])
    through_hole(j, "hole", (0, 0), 5.0, (1, 3, 5), 0, 6)


def csk_in(j: Judge) -> None:
    j.volume(48000)
    j.bbox((0, 0, 0), (80, 50, 12))
    j.section("z6", "z=6 section, plain 80x50 plate", zplane(6), {"outline": rect(0, 0, 80, 50)}, 4000)


def csk_out(j: Judge) -> None:
    """R3 through hole at (30,25) with a 90 deg countersink entering at z=12: cone R6 at z=12 to R3 at z=9."""
    j.volume(48000 - 144 * PI)
    j.bbox((0, 0, 0), (80, 50, 12))
    j.section("z5", "z=5 section, through hole R3", zplane(5),
              {"outline": rect(0, 0, 80, 50), "hole": [circle((30, 25), 3)]}, 4000 - 9 * PI)
    j.section("z10.5", "z=10.5 section, countersink cone R4.5", zplane(10.5),
              {"outline": rect(0, 0, 80, 50), "cone": [circle((30, 25), 4.5)]}, 4000 - 20.25 * PI)
    j.section("z12", "z=12 top face, countersink mouth R6", zplane(12),
              {"outline": rect(0, 0, 80, 50), "mouth": [circle((30, 25), 6)]}, 4000 - 36 * PI, cap=True)
    through_hole(j, "hole", (30, 25), 3.0, (1, 5, 8), 0, 12)
    for z in (9.5, 10.5, 11.5):
        j.bore(f"cone_z{z:g}", f"countersink cone at z={z:g}: R{z - 6:g}", (30, 25, z), Z, z - 6, (0,))
    j.column("entry", "(35,25): material z 0..11, cone mouth above (entered from the top, depth 3)", (35, 25, 0), Z, -1,
             13, [(0, 11)])


TRUTH = {
    **{f"UC-M0{i}": {s: partial(f, st=s) for s in table}
       for i, (f, table) in enumerate(((m01, M01), (m02, M02), (m03, M03), (m04, M04)), 1)},
    "UC-H1": {"in": partial(m01, st="G1"), "out": partial(m01, st="G2")},
    "UC-H2": {"in": partial(sector, h=10.0), "out": partial(sector, h=12.0)},
    "UC-H4": {"in": partial(m02, st="G1"), "out": partial(m02, st="G2")},
    **{f"UC-G{i:02d}": {"G0": f} for i, f in
       enumerate((g01, g02, g03, partial(sector, h=10.0), g05, g06, g07, g08, g09, g10), 1)},
    "UC-R-CSK": {"in": csk_in, "out": csk_out},
    "UC-R-NEAR": {"in": partial(m01, st="G1"), "out": partial(m01, st="G2")},
}
#: placements that belong to the fixture itself (H2 is sent rotated Rz 90 then translated (100, 20, 5) mm)
INTRINSIC = {"UC-H2": {"rz_deg": 90.0, "translate": [100.0, 20.0, 5.0]}}


# --------------------------------------------------------------------------- #
# Entry points
# --------------------------------------------------------------------------- #


def _units(names) -> str:
    declared = {names.Value(i).ToCString().lower() for i in range(1, names.Length() + 1)}
    return ",".join(sorted({"millimetre": "mm", "inch": "inch"}.get(u, u) for u in declared))


def _read(path: Path):
    reader = STEPControl_Reader()
    if not path.exists() or reader.ReadFile(str(path)) != IFSelect_RetDone or reader.TransferRoots() < 1:
        raise ValueError(f"cannot read STEP {path.name}")
    names = [TColStd_SequenceOfAsciiString() for _ in range(3)]
    reader.FileUnits(*names)
    return reader.OneShape(), _units(names[0])


def _trsf(p: dict | None) -> gp_Trsf:
    t = gp_Trsf()
    if p:
        t.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(*Z)), math.radians(p.get("rz_deg", 0.0)))
        t.SetTranslationPart(gp_Vec(*map(float, p.get("translate", (0, 0, 0)))))
    return t


def check(fixture_id: str, state: str, step_path, *, placement: dict | None = None, units: str = "mm") -> dict:
    """Judge one STEP artifact; ``ok`` only when every item passes."""
    if state not in TRUTH.get(fixture_id, {}):
        raise ValueError(f"unknown fixture/state {fixture_id!r}/{state!r}")
    items: list[dict] = []
    out = {"ok": False, "fixture": fixture_id, "state": state, "oracle": VERSION, "placement": placement,
           "units": units, "items": items, "solid": {}}
    try:
        shape, declared = _read(Path(step_path))
    except Exception as e:  # OCCT raises its own exception types on corrupt data: an unreadable file is a rejection
        items.append(_item("file.read", "one readable STEP model", f"{type(e).__name__}: {e}", "readable", None, False))
        return out
    items.append(_item("file.length_unit", "length unit the file declares (read as mm by OCCT)", declared, units, None,
                       declared == units))
    solids = _subshapes(shape, TopAbs_SOLID)
    items.append(_item("solid.count", "exactly one solid", len(solids), 1, None, len(solids) == 1))
    out["solid"]["count"] = len(solids)
    if len(solids) != 1:
        return out
    loose = len(_subshapes(shape, TopAbs_FACE)) - len(_subshapes(solids[0], TopAbs_FACE))
    items.append(_item("file.loose_geometry", "faces outside the solid", loose, 0, None, loose == 0))
    motion = _trsf(placement).Multiplied(_trsf(INTRINSIC.get(fixture_id)))  # intrinsic first, then the variant's
    solid = TopoDS.Solid_s(BRepBuilderAPI_Transform(solids[0], motion.Inverted(), True).Shape())
    j = Judge(solid, items)
    s = j.summary
    j.add("solid.valid", "BRepCheck_Analyzer validity", s["valid"], True, None, s["valid"])
    j.add("solid.shells", "one closed shell (no sealed internal void)", s["shells"], 1, None, s["shells"] == 1)
    j.add("solid.self_interference", "no self-interference (BOP check)", s["self_interference"], False, None,
          s["self_interference"] is False)
    j.add("solid.tolerance", "largest vertex / edge / face tolerance (no healing inflation)", s["max_tolerance"], 0.0,
          LIN, s["max_tolerance"] <= LIN)
    TRUTH[fixture_id][state](j)
    out["solid"].update({k: _clean(v) for k, v in s.items()})
    out["ok"] = all(i["ok"] for i in items)
    return out


# --------------------------------------------------------------------------- #
# UC-H3: AP214 assembly occurrence edit
# --------------------------------------------------------------------------- #

RED, BLUE = (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)
#: frozen hierarchy: root "H3" with three occurrences of two part definitions (20x10x5 boxes from their origin)
ASSEMBLY = {state: {"root": "H3", "parts": {"red_block": RED, "blue_block": BLUE}, "size": (20.0, 10.0, 5.0),
                    "instances": {"red-1": ("red_block", (0.0, 0.0, 0.0)), "red-2": ("red_block", (x2, 0.0, 0.0)),
                                  "blue-1": ("blue_block", (0.0, 30.0, 0.0))}}
            for state, x2 in (("in", 40.0), ("out", 45.0))}


def _xcaf_read(path: Path):
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFApp import XCAFApp_Application

    reader = STEPCAFControl_Reader()
    reader.SetColorMode(True)
    reader.SetNameMode(True)
    doc = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
    XCAFApp_Application.GetApplication_s().InitDocument(doc)
    if not path.exists() or reader.ReadFile(str(path)) != IFSelect_RetDone or not reader.Transfer(doc):
        raise ValueError(f"cannot read STEP assembly {path.name}")
    names = [TColStd_SequenceOfAsciiString() for _ in range(3)]
    reader.Reader().FileUnits(*names)
    return doc, _units(names[0])


def check_assembly(state: str, step_path, *, units: str = "mm") -> dict:
    """Judge the UC-H3 AP214 assembly: root name, one level of occurrences with frozen ids, each occurrence's part
    definition, pose (pure translation) and colour, the BOM, and every part definition's geometry (one 20x10x5
    solid). Occurrence edits change poses only; geometry definitions, colours and paths must stay."""
    from OCP.Quantity import Quantity_Color
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.XCAFDoc import XCAFDoc_ColorCurv, XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_ColorTool, XCAFDoc_ShapeTool
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    truth = ASSEMBLY[state]
    items: list[dict] = []
    out = {"ok": False, "fixture": "UC-H3", "state": state, "oracle": VERSION, "units": units, "items": items,
           "assembly": {}}
    try:
        doc, declared = _xcaf_read(Path(step_path))
    except Exception as e:
        items.append(_item("file.read", "one readable STEP assembly", f"{type(e).__name__}: {e}", "readable", None,
                           False))
        return out
    items.append(_item("file.length_unit", "length unit the file declares", declared, units, None, declared == units))

    def name(label) -> str | None:
        n = TDataStd_Name()
        return n.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), n) else None

    def colour(*labels):
        for lab in labels:
            for kind in (XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_ColorCurv):
                c = Quantity_Color()
                if XCAFDoc_ColorTool.GetColor_s(lab, kind, c):
                    return (c.Red(), c.Green(), c.Blue())
        return None

    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    free = TDF_LabelSequence()
    st.GetFreeShapes(free)
    roots = [free.Value(i) for i in range(1, free.Length() + 1)]
    items.append(_item("asm.root", "one root assembly named H3", [name(r) for r in roots], [truth["root"]], None,
                       len(roots) == 1 and name(roots[0]) == truth["root"] and XCAFDoc_ShapeTool.IsAssembly_s(roots[0])))
    if len(roots) != 1:
        return out
    comps = TDF_LabelSequence()
    XCAFDoc_ShapeTool.GetComponents_s(roots[0], comps, False)
    found, parts = {}, {}
    for i in range(1, comps.Length() + 1):
        c, ref = comps.Value(i), TDF_Label()
        XCAFDoc_ShapeTool.GetReferredShape_s(c, ref)
        t = XCAFDoc_ShapeTool.GetLocation_s(c).Transformation()
        q = t.GetRotation()
        turn = 2 * math.degrees(math.acos(min(1.0, abs(q.W()))))
        found[name(c)] = {"part": name(ref), "translate": _xyz(t.TranslationPart()).tolist(), "turn_deg": turn,
                          "colour": colour(c, ref), "nested": XCAFDoc_ShapeTool.IsAssembly_s(ref)}
        parts.setdefault(name(ref), XCAFDoc_ShapeTool.GetShape_s(ref))
    out["assembly"] = _clean(found)
    items.append(_item("asm.instances", "occurrence ids directly under the root", sorted(found, key=str),
                       sorted(truth["instances"]), None, sorted(found, key=str) == sorted(truth["instances"])))
    bom = {}
    for f in found.values():
        bom[f["part"]] = bom.get(f["part"], 0) + 1
    want_bom = {}
    for part, _ in truth["instances"].values():
        want_bom[part] = want_bom.get(part, 0) + 1
    items.append(_item("asm.bom", "occurrences per part definition", bom, want_bom, None, bom == want_bom))
    for iid, (part, xyz) in truth["instances"].items():
        f = found.get(iid)
        dev = math.dist(f["translate"], xyz) if f else None
        items.append(_item(f"inst.{iid}.pose", f"{iid}: part {part}, pure translation to {xyz}",
                           f and {"part": f["part"], "translate": f["translate"], "turn_deg": f["turn_deg"]},
                           {"part": part, "translate": xyz, "turn_deg": 0.0}, LIN,
                           bool(f) and f["part"] == part and not f["nested"] and dev <= LIN and f["turn_deg"] <= ANG))
        got = f and f["colour"]
        items.append(_item(f"inst.{iid}.colour", f"{iid}: displayed RGB", got, truth["parts"][part], 0.01,
                           bool(got) and max(abs(a - b) for a, b in zip(got, truth["parts"][part])) <= 0.01))
    for part in truth["parts"]:
        shape = parts.get(part)
        solids = _subshapes(shape, TopAbs_SOLID) if shape is not None else []
        got = None
        if len(solids) == 1:
            g, b = GProp_GProps(), Bnd_Box()
            BRepGProp.VolumeProperties_s(solids[0], g, 1e-7)
            BRepBndLib.AddOptimal_s(solids[0], b, False, False)
            got = {"volume": g.Mass(), "bbox": [*_xyz(b.CornerMin()), *_xyz(b.CornerMax())]}
        want = {"volume": math.prod(truth["size"]), "bbox": [0.0, 0.0, 0.0, *truth["size"]]}
        ok = got is not None and abs(got["volume"] - want["volume"]) <= vol_tol(want["volume"]) and max(
            abs(a - b) for a, b in zip(got["bbox"], want["bbox"])) <= LIN
        items.append(_item(f"part.{part}.geometry", f"{part}: one 20x10x5 solid from its origin (definition unchanged)",
                           got, want, LIN, ok))
    out["ok"] = all(i["ok"] for i in items)
    return out
