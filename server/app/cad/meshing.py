"""Tessellation and the ``mesh_json`` preview format.

``mesh_json`` (format ``partroute-mesh/1``) is what the editor uses for display
and picking. Coordinates are mm, world +Z up, rounded to 1e-4 mm::

    {
      "format": "partroute-mesh/1", "units": "mm", "up": "+z",
      "bbox": {"min": [x,y,z], "max": [...], "size": [...]},
      "faces": [{"id": 0, "surface": "plane", "normal": [0,0,1],
                 "center": [...], "area": 12.5,
                 "positions": [x0,y0,z0, x1,...], "indices": [0,1,2, ...]}, ...],
      "edges": [{"id": 0, "kind": "line", "points": [[x,y,z], ...]}, ...]
    }

Face and edge ids are the 0-based indices of :func:`app.cad.occ.topo.faces` /
:func:`app.cad.occ.topo.edges` of the shape (explorer order, each once; edges without the degenerated ones); they are
stable for one build only (selectors in ops use geometry, not ids). ``indices`` are local to each face's
``positions``. Cylinder and cone faces also carry ``radius`` and ``axis`` (origin + direction) to help hole picking;
seam edges carry ``"seam": true``; the free edges of a surface result (an edge of one face only, the boundary of an open
shell: :func:`cad_engines.query.free_edges`) carry ``"free": true`` instead (shown and pickable, never a hidden seam),
which the viewer also draws as a layer of its own.
Triangles are counter-clockwise seen from outside the solid (a surface has no outside: the viewer renders both sides).

Shapes are plain OCP shapes (a build123d object is unwrapped by :func:`app.cad.occ.topo.shape_of`). The triangulation
is OCCT's ``BRepMesh_IncrementalMesh`` with an absolute linear deflection, face centres and areas one ``BRepGProp``
surface integration per face (:func:`cad_engines.history.face_props`).
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np

# OCP is imported inside the functions that need it so that the pure helpers (used by mesh-file inspection) stay
# cheap to import.

MESH_FORMAT = "partroute-mesh/1"
ROUND = 4  # decimals, i.e. 1e-4 mm


def _round_list(values: np.ndarray | list[float], ndigits: int = ROUND) -> list[float]:
    arr = np.round(np.asarray(values, dtype=float), ndigits) + 0.0  # + 0.0 drops -0.0
    return arr.reshape(-1).tolist()


def _vec(v: Any, ndigits: int = 6) -> list[float]:
    return [round(float(v[0]), ndigits) + 0.0, round(float(v[1]), ndigits) + 0.0, round(float(v[2]), ndigits) + 0.0]


def bbox_dict(lo: list[float] | np.ndarray, hi: list[float] | np.ndarray, ndigits: int = 6) -> dict[str, list[float]]:
    lo_l = [round(float(x), ndigits) + 0.0 for x in lo]
    hi_l = [round(float(x), ndigits) + 0.0 for x in hi]
    return {"min": lo_l, "max": hi_l, "size": [round(b - a, ndigits) + 0.0 for a, b in zip(lo_l, hi_l)]}


def mesh_shape(shape: Any, tolerance: float, angular_tolerance: float) -> None:
    """Triangulate ``shape`` in place with an absolute linear deflection.

    Running this before :func:`app.cad.occ.gltf.export_glb_bytes` with the same tolerances makes the GLB reuse exactly
    this triangulation (the GLB export only re-meshes when the stored deflection is coarser than requested).
    """
    from OCP.BRepMesh import BRepMesh_IncrementalMesh

    from .occ.topo import shape_of

    BRepMesh_IncrementalMesh(shape_of(shape), tolerance, False, angular_tolerance, True)


def face_triangles(face: Any) -> tuple[np.ndarray, np.ndarray]:
    """Positions (N,3) and outward-oriented triangles (M,3) of a meshed face."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_Orientation
    from OCP.TopLoc import TopLoc_Location

    from .occ.topo import shape_of

    face = shape_of(face)
    loc = TopLoc_Location()
    poly = BRep_Tool.Triangulation_s(face, loc)
    if poly is None:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    trsf = loc.Transformation()
    identity = loc.IsIdentity()
    n = poly.NbNodes()
    pts = np.empty((n, 3))
    for i in range(1, n + 1):
        p = poly.Node(i)
        if not identity:
            p = p.Transformed(trsf)
        pts[i - 1] = (p.X(), p.Y(), p.Z())
    m = poly.NbTriangles()
    tris = np.empty((m, 3), dtype=np.int64)
    for i in range(1, m + 1):
        a, b, c = poly.Triangle(i).Get()
        tris[i - 1] = (a - 1, b - 1, c - 1)
    if face.Orientation() == TopAbs_Orientation.TopAbs_REVERSED:
        tris = tris[:, [0, 2, 1]]
    return pts, tris


def edge_polyline(edge: Any, tolerance: float, angular_tolerance: float) -> list[list[float]]:
    """Polyline approximation of an edge (empty for degenerate edges)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_TangentialDeflection

    from .occ import topo

    edge = topo.shape_of(edge)
    if BRep_Tool.Degenerated_s(edge):
        return []
    if topo.geom_name(edge) == "LINE":
        return [_round_list(topo.start_point(edge)), _round_list(topo.end_point(edge))]
    curve = BRepAdaptor_Curve(edge)
    disc = GCPnts_TangentialDeflection(curve, angular_tolerance, tolerance, 2)
    out = []
    for i in range(1, disc.NbPoints() + 1):
        p = disc.Value(i)
        out.append(_round_list([p.X(), p.Y(), p.Z()]))
    return out


def _surface_info(face: Any) -> dict[str, Any]:
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    from .occ import topo

    kind = topo.geom_name(face).lower()
    info: dict[str, Any] = {"surface": kind}
    if kind == "plane":
        info["normal"] = _vec(topo.normal_at(face))  # a plane's normal is the same at every point
    elif kind in ("cylinder", "cone"):
        adaptor = BRepAdaptor_Surface(topo.shape_of(face))  # the elementary surface, also under a trimmed one
        surf = adaptor.Cylinder() if kind == "cylinder" else adaptor.Cone()
        ax = surf.Axis()
        loc = ax.Location()
        d = ax.Direction()
        info["axis"] = {
            "origin": [round(loc.X(), 6) + 0.0, round(loc.Y(), 6) + 0.0, round(loc.Z(), 6) + 0.0],
            "direction": [round(d.X(), 6) + 0.0, round(d.Y(), 6) + 0.0, round(d.Z(), 6) + 0.0],
        }
        if kind == "cylinder":
            info["radius"] = round(float(surf.Radius()), 6)
        else:
            info["ref_radius"] = round(float(surf.RefRadius()), 6)
            info["semi_angle_deg"] = round(float(np.degrees(surf.SemiAngle())), 6)
    return info


def shape_mesh_json(shape: Any, tolerance: float, angular_tolerance: float,
                    face_props: list[tuple[float, float, float, float]] | None = None) -> bytes:
    """Serialise a (meshed or not yet meshed) solid to ``mesh_json`` bytes. ``face_props``: the centre of mass and area
    of each face when already computed (:func:`app.cad.face_regions.face_props`, the same integration)."""
    from cad_engines.history import face_props as props_of
    from cad_engines.query import body_kind, free_edges

    from .bounds import tight_bounds
    from .occ import topo

    shape = topo.shape_of(shape)
    mesh_shape(shape, tolerance, angular_tolerance)
    faces_out = []
    for idx, face in enumerate(topo.faces(shape)):
        pts, tris = face_triangles(face)
        cx, cy, cz, area = face_props[idx] if face_props else props_of(face)
        entry: dict[str, Any] = {"id": idx, **_surface_info(face), "center": _vec((cx, cy, cz), ROUND),
                                 "area": round(float(area), 4), "positions": _round_list(pts),
                                 "indices": tris.reshape(-1).tolist()}
        faces_out.append(entry)
    edges_out = []
    seams = {topo.key(e) for e in topo.seam_edges(shape)}
    free = {topo.key(e) for e in free_edges(shape)} if body_kind(shape) == "surface" else set()  # a solid: at once
    for idx, edge in enumerate(topo.edges(shape)):
        item: dict[str, Any] = {"id": idx, "kind": topo.geom_name(edge).lower(),
                                "points": edge_polyline(edge, tolerance, angular_tolerance)}
        if topo.key(edge) in free:
            item["free"] = True  # boundary of an open face / shell (surface results): shown, never a hidden seam
        elif topo.key(edge) in seams:
            item["seam"] = True  # parametric seam, usually hidden by viewers
        edges_out.append(item)
    lo, hi = tight_bounds(shape)
    doc = {
        "format": MESH_FORMAT,
        "units": "mm",
        "up": "+z",
        "bbox": bbox_dict(list(lo), list(hi), ROUND),
        "faces": faces_out,
        "edges": edges_out,
    }
    return json.dumps(doc, separators=(",", ":")).encode()


def triangle_mesh_json(positions: np.ndarray, triangles: np.ndarray) -> bytes:
    """``mesh_json`` for a plain triangle mesh (reference STL/OBJ previews).

    The whole mesh is one face with ``surface: "mesh"``; there are no edges.
    """
    positions = np.asarray(positions, dtype=float).reshape(-1, 3)
    triangles = np.asarray(triangles, dtype=np.int64).reshape(-1, 3)
    if len(positions):
        lo, hi = positions.min(axis=0), positions.max(axis=0)
        center = (lo + hi) / 2.0
    else:
        lo = hi = center = np.zeros(3)
    area = triangle_area(positions, triangles)
    doc = {
        "format": MESH_FORMAT,
        "units": "mm",
        "up": "+z",
        "bbox": bbox_dict(lo, hi, ROUND),
        "faces": [
            {
                "id": 0,
                "surface": "mesh",
                "center": _round_list(center),
                "area": round(area, 4),
                "positions": _round_list(positions),
                "indices": triangles.reshape(-1).tolist(),
            }
        ],
        "edges": [],
    }
    return json.dumps(doc, separators=(",", ":")).encode()


def triangle_area(positions: np.ndarray, triangles: np.ndarray) -> float:
    if len(triangles) == 0:
        return 0.0
    a, b, c = positions[triangles[:, 0]], positions[triangles[:, 1]], positions[triangles[:, 2]]
    return float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2.0)
