"""Mode inspect on the ``simplecadapi`` route (child ``11-04-native-ocp-healing``, HL-R09; parent design 7A, research R6
``research/simplecadapi-inspect.md``): ``simplecadapi.inspect.brep`` on the exact input, no part written.

The input read by OCP is indexed once (``index_shape_rbrepmodel``). Each named OCP entity is matched to a SimpleCADAPI
id by geometry: the entity of the same kind whose centroid and size (area, length, volume; a vertex its point) agree
within MATCH_TOL x the model diagonal; the id at the same position wins a tie (R6: ids follow MapShapes order on the
same file), several other matches or none leave it unmatched (descriptor null; wires and shells have no SimpleCADAPI
id). Output:

    summary      model.summary() plus "topology": inspect_topology_rdescriptor (closure, edge uses, problem edges and
                 small faces, at most TOPOLOGY_LIMIT each)
    descriptors  model.describe_entity of each matched entity, in request order
    sections     three compact plane sections (normals x, y, z) through the centre of the matched entities' box,
                 scoped to the faces that hold them (solids left out); none when no such face
    renders      one PNG per requested view (IMAGE size): render_entity_map_rpath of the matched entities (its legend
                 names their SimpleCADAPI ids, the descriptors' entity_id), or the plain shape when none matched

Only bounded calls run (no full inspection, manufacturing hints or unscoped sections: R6 measured those at 1 MB / 23 s
/ 9 s on a 978-face part); the runner's inspect timeout bounds the rest. A library failure is the job's error result.
"""

from __future__ import annotations

from pathlib import Path

from OCP.BRep import BRep_Tool
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape
from simplecadapi.inspect import brep

from cad_engines.occ_io import KINDS
from cad_engines.protocol import ENTITY_KINDS, VIEWS, PlanError

SCA_KINDS = {"vertex": "vertex", "edge": "edge", "face": "face", "solid": "body"}  # wire / shell: no SimpleCADAPI id
SIZE = {"vertex": None, "edge": "length", "face": "area", "body": "volume"}  # descriptor geometry size field
MATCH_TOL = 1e-6  # x max(1, model diagonal): the same OCCT geometry, copied exactly into SimpleCADAPI
TOPOLOGY_LIMIT = 20
IMAGE = {"image_size": (6.0, 4.0), "dpi": 100}  # 600 x 400 px per view (R6: 6 ms, 16 KB on a small part)


def run_inspect(request: dict, shape, job_dir: Path) -> dict:
    """The INSPECT section (protocol.py) for ``shape``, the exact input read by OCP: the entities
    ``request["entities"]`` (1-based MapShapes indices) and the views ``request["renders"]`` (PNGs in ``job_dir``)."""
    model = brep.index_shape_rbrepmodel(shape)
    summary = model.summary()
    tol = MATCH_TOL * max(1.0, summary["bounding_box"]["diagonal"])
    named = _named(shape, request["entities"])
    keys: dict[str, list] = {}
    descriptors, matched = [], []
    for kind, i, s in named:
        found = _match(model, kind, i, s, keys, tol)
        descriptors.append({"type": kind, "index": i, "descriptor": found})
        if found is not None:
            matched.append((kind, i, found))
    summary["topology"] = brep.inspect_topology_rdescriptor(model, max_problem_edges=TOPOLOGY_LIMIT,
                                                            max_small_faces=TOPOLOGY_LIMIT)
    return {"summary": summary, "descriptors": descriptors, "sections": _sections(model, matched),
            "renders": _renders(model, shape, matched, request["renders"], job_dir)}


def _named(shape, entities: dict) -> list[tuple[str, int, object]]:
    """(kind, index, OCP shape) of each requested entity, kinds in ENTITY_KINDS order, each once."""
    out = []
    for kind in ENTITY_KINDS:
        if not entities.get(kind):
            continue
        m = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, KINDS[kind], m)
        for i in dict.fromkeys(entities[kind]):
            if i > m.Extent():
                raise PlanError("invalid_request", f"entities name {kind} {i}, the input has {m.Extent()}")
            out.append((kind, i, m.FindKey(i)))
    return out


def _ocp_key(kind: str, s) -> tuple[list[float], float | None]:
    """(centroid, size) of an OCP entity: a vertex's point; an edge's length, a face's area, a solid's volume."""
    if kind == "vertex":
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(s))
        return [p.X(), p.Y(), p.Z()], None
    g = GProp_GProps()
    {"edge": BRepGProp.LinearProperties_s, "face": BRepGProp.SurfaceProperties_s,
     "solid": BRepGProp.VolumeProperties_s}[kind](s, g)
    c = g.CentreOfMass()
    return [c.X(), c.Y(), c.Z()], g.Mass()


def _sca_key(d: dict) -> tuple[list[float] | None, float | None]:
    geo = d.get("geometry") or {}
    size = SIZE.get(d.get("kind"))
    return geo.get("coordinates") or geo.get("centroid"), None if size is None else geo.get(size)


def _same(a: tuple, b: tuple, tol: float) -> bool:
    (ca, sa), (cb, sb) = a, b
    if ca is None or cb is None or (sa is None) != (sb is None):
        return False
    return max(abs(x - y) for x, y in zip(ca, cb)) <= tol and (sa is None or abs(sa - sb) <= tol * max(1.0, abs(sa)))


def _match(model, kind: str, i: int, s, keys: dict, tol: float) -> dict | None:
    """The SimpleCADAPI descriptor of OCP entity ``kind`` ``i`` (shape ``s``) by geometry (module doc), or None."""
    sca = SCA_KINDS.get(kind)
    if sca is None:
        return None
    want = _ocp_key(kind, s)
    if sca not in keys:  # every entity of this kind described once: (id, descriptor, key)
        rows = []
        for n in range(len(model.entity_list(sca))):
            d = model.describe_entity(f"{sca}:{n}")
            rows.append((f"{sca}:{n}", d, _sca_key(d)))
        keys[sca] = rows
    hits = [(sid, d) for sid, d, key in keys[sca] if _same(want, key, tol)]
    same_place = [d for sid, d in hits if sid == f"{sca}:{i - 1}"]
    return same_place[0] if same_place else hits[0][1] if len(hits) == 1 else None


def _sections(model, matched: list) -> list[dict]:
    """Plane sections x / y / z through the matched entities' box centre, scoped to the faces holding them."""
    faces, lo, hi = set(), [float("inf")] * 3, [float("-inf")] * 3
    for kind, _, d in matched:
        if kind == "solid":  # a body's faces are the whole part: unscoped sections are unbounded (R6: 9 s, 257 KB)
            continue
        adj = d.get("adjacency") or {}
        faces |= {d["entity_id"]} if kind == "face" else set(adj.get("faces") or [])
        box = d.get("bounding_box") or {}
        if box:
            lo = [min(a, b) for a, b in zip(lo, box["min"])]
            hi = [max(a, b) for a, b in zip(hi, box["max"])]
    if not faces:
        return []
    centre = [(a + b) / 2 for a, b in zip(lo, hi)]
    scope = sorted(faces, key=lambda f: int(f.split(":")[1]))
    return [brep.inspect_section_rdescriptor(model, centre, normal, compact=True, face_ids=scope)
            for normal in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))]


def _renders(model, shape, matched: list, views: list[str], job_dir: Path) -> list[dict]:
    ids = [d["entity_id"] for _, _, d in matched]
    highlights: dict[str, list[int]] = {}
    for kind, i, _ in matched:
        highlights.setdefault(kind, []).append(i)
    out = []
    for view in views:
        path = job_dir / f"render-{view}.png"
        angles = ((*VIEWS[view], view),)
        if ids:
            brep.render_entity_map_rpath(model, ids, path, title=f"{len(ids)} entities", views=angles, legend_columns=1,
                                         **IMAGE)
        else:
            brep.render_shape_views_rpath(shape, path, title="no entity matched", views=angles, **IMAGE)
        out.append({"view": view, "highlights": highlights, "path": path.name})
    return out
