"""Face regions of a built part: the face map ``face_regions/1`` (task 10-27-automatic-coloring design §4).

Every face of a built solid is labelled with the op that created it (``origin``), the named plane datum of that op the
face lies on (``datum``, :mod:`app.cad.datums`), the imported source face group it came from (``source``) and a
geometric signature ``sig = [surface, cx, cy, cz, area]`` (mm, centre of mass)::

    {"v": 1, "map": "face_regions/1",
     "faces": [{"origin": "F-02" | null, "datum": "top" | null, "source": 3 | null, "sig": [...]}, ...]}

A face's index is its index in :func:`faces_of` of the built shape, i.e. its ``mesh_json`` face id.

The labels come from the worker that built the solid: it carries them op by op through the record of what each
operation did to the faces of its inputs (:mod:`cad_engines.history`) and reports one per face of its BREP;
:func:`face_map` adds the datum and the signature. A face merged from faces with different labels has none (``null``):
a label is never guessed. The imported base ``F-00`` is the origin of every imported face; its ``source`` is the
colored source face group whose signature it has.

Signatures also bind regions to another copy of the same geometry (the solid read back from its stored STEP):
:func:`match_faces`. Pure geometry: no database.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Iterable

from OCP.Bnd import Bnd_Box
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

from cad_engines import history as engine_history
from cad_engines.history import AREA_REL_TOL, match_sigs  # noqa: F401  (one matching rule: kernel and workers)
from cad_engines.history import _Same

from ..appearance.contract import MAP_VERSION
from . import datums as dt

#: (origin op id, source face group, construction sub-label) of one face; ``(None, None, None)`` is unknown. The
#: sub-label names the part of its op's tool the face came from (``side3of4``: the side face of an ordered loft's or a
#: space sweep's third of four section segments), given by the op from its construction, never guessed from geometry.
Label = tuple[str | None, int | None, str | None]
_UNKNOWN: Label = (None, None, None)
#: Parallel planes: |n · d| at least this.
_PARALLEL = 1.0 - 1e-9


def _w(shape: Any) -> Any:
    return getattr(shape, "wrapped", shape)


def shape_key(face: Any) -> Any:
    """Dict key of a sub-shape with ``IsSame`` semantics (same TShape and location, any orientation: OCP hashes shapes
    that way but compares them by Python identity)."""
    return _Same(face)


def faces_of(shape: Any) -> list[Any]:
    """The faces of a shape in explorer order, each face once."""
    out: dict[Any, Any] = {}
    exp = TopExp_Explorer(_w(shape), TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face(exp.Current())
        out.setdefault(shape_key(face), face)
        exp.Next()
    return list(out.values())


def _bnd(shape: Any, gap: float = 0.0) -> Bnd_Box:
    box = Bnd_Box()
    BRepBndLib.Add_s(_w(shape), box, False)  # the geometry, never a mesh the shape may carry: same shape, same box
    if gap:
        box.Enlarge(gap)
    return box


def bounds(shape: Any) -> tuple[list[float], list[float]]:
    """Corners (mm) of the shape's bounding box from its geometry; zeros for an empty shape."""
    box = _bnd(shape)
    if box.IsVoid():
        return [0.0] * 3, [0.0] * 3
    lo, hi = box.CornerMin(), box.CornerMax()
    return [lo.X(), lo.Y(), lo.Z()], [hi.X(), hi.Y(), hi.Z()]


def _diag(shape: Any) -> float:
    return math.dist(*bounds(shape))


# The OCP-only face geometry is cad_engines.history's (one implementation for the API and the workers, so labels
# and signatures agree by construction).


def sig_tolerance(shape: Any) -> float:
    """Centre tolerance (mm) of :func:`match_faces` (design §4): 1e-3 mm per 100 mm of the shape's box diagonal, at
    least 1e-3."""
    return engine_history.sig_tolerance(_w(shape))


def face_props(face: Any) -> tuple[float, float, float, float]:
    """Centre of mass and area of a face (one surface integration)."""
    return engine_history.face_props(_w(face))


def face_sig(face: Any, props: tuple[float, float, float, float] | None = None) -> list[Any]:
    """``[surface, cx, cy, cz, area]`` (:func:`cad_engines.history.face_sig`): surface type as ``mesh_json`` names it,
    centre of mass rounded to 1e-6 mm, area to 10 significant digits. ``props``: :func:`face_props` when known."""
    return engine_history.face_sig(_w(face), props)


def match_faces(shape: Any, sigs: Iterable[list[Any]], *, tol: float | None = None) -> list[int | None]:
    """For each signature, the index of the one face of ``shape`` with the same surface type, its centre within ``tol``
    (default :func:`sig_tolerance`) and its area within :data:`AREA_REL_TOL`; None when no face or several faces match,
    or when the face matched is also claimed by another signature."""
    return match_sigs([face_sig(f) for f in faces_of(shape)], sigs, sig_tolerance(shape) if tol is None else tol)


def interior_points(face: Any, n: int = 3) -> list[tuple[float, float, float]]:
    """Up to ``n`` points inside a face (:func:`cad_engines.history.interior_points`)."""
    return engine_history.interior_points(_w(face), n)


def distance(point: tuple[float, float, float], shape: Any) -> float:
    """Distance (mm) from a point to a face or a shape's boundary entities (a point inside a solid may be at 0: pass
    its faces for the distance to its boundary)."""
    return engine_history.distance(point, _w(shape))


def face_distance(point: tuple[float, float, float], face: Any, tol: float) -> float:
    """Distance (mm) from a point to a face (:func:`cad_engines.history.face_distance`)."""
    return engine_history.face_distance(point, _w(face), tol)


def face_map(shape: Any, spec: Any, labels: dict[Any, Label],
             props: list[tuple[float, float, float, float]] | None = None) -> dict[str, Any]:
    """The face map of ``shape`` (the built solid) for the ops of ``spec``: ``labels`` by :func:`shape_key` of its faces
    (a face without one is unknown); ``props``: :func:`face_props` of its faces when already computed."""
    planes: dict[str, list[Any]] = defaultdict(list)
    for name, d in dt.op_datums(spec).items():
        if d.kind == "plane" and "." in name:
            planes[name.split(".", 1)[0]].append(d)
    tol = max(1e-4, 1e-7 * _diag(shape))
    faces = []
    for i, face in enumerate(faces_of(shape)):
        origin, source, sub = labels.get(shape_key(face), _UNKNOWN)
        sig = face_sig(face, props[i] if props else None)
        datum = (_datum_of(face, planes.get(origin, []), tol) if origin and sig[0] == "plane" else None) or sub
        faces.append({"origin": origin, "datum": datum, "source": source, "sig": sig})
    return {"v": 1, "map": MAP_VERSION, "faces": faces}


def _datum_of(face: Any, planes: list[Any], tol: float) -> str | None:
    """The one plane datum of the face's op its plane coincides with (normals parallel either way: a removing tool's
    datum may face into the material), as the name after the op id; None when no datum or several match."""
    pln = BRepAdaptor_Surface(TopoDS.Face(_w(face)), True).Plane()
    d0, o = pln.Axis().Direction(), pln.Location()
    n = (d0.X(), d0.Y(), d0.Z())
    hits = []
    for d in planes:
        u = d.direction
        dot = n[0] * u[0] + n[1] * u[1] + n[2] * u[2]
        off = (o.X() - d.origin[0]) * u[0] + (o.Y() - d.origin[1]) * u[1] + (o.Z() - d.origin[2]) * u[2]
        if abs(dot) >= _PARALLEL and abs(off) <= tol:
            hits.append(d.name.split(".", 1)[1])
    return hits[0] if len(hits) == 1 else None
