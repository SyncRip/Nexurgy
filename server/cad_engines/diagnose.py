"""Mode diagnose on the ``ocp`` route (child ``11-04-native-ocp-healing``, HL-R08; parent design 7A): OCCT analyzers
on the exact input as findings, no geometry written. OCP only.

Every job runs the shape analyzers on the input (any topology); the focus adds one op's analysis, the only op run
again: a fillet / chamfer focus re-runs that maker on the input (the op's prefix), a boolean focus checks both
arguments and re-runs the boolean. Each finding is one analyzer statement:

    invalid_topology  one BRepCheck_Analyzer status on every sub-shape that has it (alone or in the context of an
                      ancestor, which is listed too): measured {"status": "BRepCheck_<name>", "count"}
    open_edges        the edges bounded by one face (``query.free_edges``, the H1 report's count), one finding:
                      measured {"count", "total_length", "loops", "open_chains" (``query.free_loops``), "body_kind"
                      (a surface body's free edges are its boundary)}
    boolean_argument  BRepAlgoAPI_Check (BOPAlgo_ArgumentAnalyzer: types, self-interference, small edges) per argument
                      and check status: measured {"argument": "object" | "tool", "check": "BOPAlgo_<name>" (or the
                      code that refused to build the tool), "count"}; and when the re-run boolean (BOPAlgo_BOP) fails,
                      leaves no solid or an invalid
                      one, one finding measured {"argument": "both", "check": "boolean_failed" | "empty_result" |
                      "invalid_result", "alerts", "distance", "object", "tool"} with each operand's solids / faces /
                      edges / validity / volume / bbox (the kernel's boolean-failure/1 operand snapshot)
    fillet_failure    the focus fillet / chamfer re-run on the input fails: measured {"phase": "selection" (+ "code")
                      | "native_operation" | "result_validation", "is_done", "selected"}, expected {"r" | "d": size};
                      a failed fillet maker adds its own report (``route_ocp.faults``, the one reader of it):
                      "has_result", "contours", "faulty": [{"contour", "status": "ChFiDS_<name>", "edges": [{"index",
                      "rank", "curve", "start", "end"}]}], "vertices": [{"index", "point", "edges"}] (rank: 1-based
                      position in the op's selection). A chamfer maker has no fault report: entities = selected edges
    tolerance         ShapeAnalysis_ShapeTolerance: every vertex / edge / face above TOLERANCE_BOUND_MM, one finding:
                      measured {"max", "count"}, expected {"max": TOLERANCE_BOUND_MM}
    small_entity      one per edge shorter than SMALL_MM (measured {"length"}) and per face that
                      ShapeAnalysis_CheckSmallFace finds a spot or a strip narrower than SMALL_MM (measured {"area",
                      "width", "shape": "spot" | "strip"})

Entities are 1-based TopExp::MapShapes indices of the input (of focus.tool for argument "tool"). The op of an entity is
the latest plan op (``ops`` order, then label order) among the labels of the faces that hold it: the op that made
that edge or vertex. A finding's op is the one op all its entities map to; when they map to several, op is null and
measured["ops"] = {kind: {index: [ops of its faces]}}. A focus finding names the focus op (an object argument fault:
the op its entities map to). Wire checks are BRepCheck's (ShapeAnalysis_Wire flags order and 3D gaps on valid wires
whose edges are not stored in sequence, e.g. a prism's side faces, so it is not a source).
"""

from __future__ import annotations

from OCP.BOPAlgo import BOPAlgo_BOP, BOPAlgo_Operation
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.Message import Message_Gravity
from OCP.ShapeAnalysis import ShapeAnalysis_CheckSmallFace, ShapeAnalysis_ShapeTolerance
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Edge
from OCP.TopTools import TopTools_IndexedMapOfShape

from cad_engines import history, query, route_ocp
from cad_engines.ocp import commit
from cad_engines.ocp import made as _made  # the route contract's one unwrap
from cad_engines.occ_io import KINDS
from cad_engines.protocol import SEVERITY_ORDER, SHAPE_OPS, PlanError

SMALL_MM = 0.01  # frozen fixtures_diagnosis SMALL (edge_mm, face_width_mm): the acceptance 2 linear tolerance
TOLERANCE_BOUND_MM = 0.01  # frozen fixtures_diagnosis TOLERANCE_BOUND_MM (acceptance 2)
OPERATIONS = {"add": BOPAlgo_Operation.BOPAlgo_FUSE, "cut": BOPAlgo_Operation.BOPAlgo_CUT,
              "common": BOPAlgo_Operation.BOPAlgo_COMMON}


def run_diagnose(request: dict, shape, tool) -> list[dict]:
    """The findings (protocol FINDING, source ``occt``) on ``shape``: the exact input as read (any topology; its faces
    are ``request["labels"]``, count checked), and for a boolean focus ``tool``: ``focus.tool`` as read (None when the
    request gave none: a shape op's tool is built from the op). Every finding is returned (the API bounds them)."""
    ix = _Index(shape, request.get("labels"), request["ops"])
    focus = request["focus"]
    o = next((o for o in request["ops"] if o["id"] == focus.get("op")), None)
    found = _brepcheck(shape, ix) + _free_edges(shape, ix)
    if focus["kind"] == "boolean":
        found += _boolean(shape, tool, o, ix)
    elif focus["kind"] == "fillet":
        found += _edge_op(shape, o, ix)
    found += _tolerance(shape, ix) + _small(shape, ix)
    return [{"id": f"occt-{n}", "source": "occt", "kind": f["kind"], "severity": SEVERITY_ORDER.index(f["kind"]),
             "op": f["op"], "entities": f["entities"], "measured": f["measured"], "expected": f["expected"],
             "detail": f["detail"]} for n, f in enumerate(found, 1)]


def _finding(kind: str, op: str | None, entities: dict, measured: dict | None, expected: dict | None,
             detail: str) -> dict:
    return {"kind": kind, "op": op, "entities": {k: v for k, v in entities.items() if v}, "measured": measured,
            "expected": expected, "detail": detail}


def _name(enum) -> str:
    return getattr(enum, "name", str(enum).rsplit(".", 1)[-1])


def _length(e) -> float:
    g = GProp_GProps()
    BRepGProp.LinearProperties_s(e, g)
    return g.Mass()


def _subs(shape, kind: str):
    ex = TopExp_Explorer(shape, KINDS[kind])
    while ex.More():
        yield ex.Current()
        ex.Next()


class _Index:
    """The MapShapes indices of one shape and, from the face labels, the ops of each entity."""

    def __init__(self, shape, labels: list[dict] | None, ops: list[dict]):
        self.shape, self.maps, self._owners = shape, {}, {}
        for kind, t in KINDS.items():
            self.maps[kind] = m = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(shape, t, m)
        self.face_ops = None if labels is None else [lab.get("origin") for lab in labels]
        self.order = {o["id"]: n for n, o in enumerate(ops)}
        for op in self.face_ops or []:
            if op is not None:
                self.order.setdefault(op, len(self.order))

    def index(self, kind: str, s) -> int:
        return self.maps[kind].FindIndex(s)

    def count(self, kind: str) -> int:
        return self.maps[kind].Extent()

    def key(self, kind: str, i: int):
        return self.maps[kind].FindKey(i)

    def faces(self, kind: str, i: int) -> set[int]:
        """The faces holding entity ``kind`` ``i`` (a face: itself; a shell / solid: its faces)."""
        if kind == "face":
            return {i}
        if kind in ("shell", "solid"):
            return {self.index("face", f) for f in _subs(self.key(kind, i), "face")}
        if kind not in self._owners:
            owners: dict[int, set[int]] = {}
            for j in range(1, self.count("face") + 1):
                for s in _subs(self.key("face", j), kind):
                    owners.setdefault(self.index(kind, s), set()).add(j)
            self._owners[kind] = owners
        return self._owners[kind].get(i, set())

    def ops(self, kind: str, i: int) -> list[str]:
        """The ops of the faces holding the entity, in plan order (none without labels)."""
        if self.face_ops is None:
            return []
        found = {self.face_ops[f - 1] for f in self.faces(kind, i)} - {None}
        return sorted(found, key=self.order.__getitem__)

    def op_of(self, entities: dict, measured: dict | None = None) -> str | None:
        """The one op every entity was made by (the latest op of its faces); else None and, when any entity maps,
        ``measured["ops"]`` = {kind: {index: [ops]}}."""
        per = {k: {i: self.ops(k, i) for i in idx} for k, idx in entities.items()}
        made = {ops[-1] if ops else None for idx in per.values() for ops in idx.values()}
        if len(made) == 1 and None not in made:
            return made.pop()
        if measured is not None and made - {None}:
            measured["ops"] = {k: {str(i): ops for i, ops in idx.items()} for k, idx in per.items()}
        return None


def _entities(ix: _Index, shapes) -> dict[str, list[int]]:
    """ENTITIES of ``shapes`` in ``ix`` (shapes of other types or not in the map are left out)."""
    out: dict[str, set[int]] = {}
    for s in shapes:
        kind = next((k for k, t in KINDS.items() if s.ShapeType() == t), None)
        if kind is not None and ix.index(kind, s):
            out.setdefault(kind, set()).add(ix.index(kind, s))
    return {k: sorted(out[k]) for k in KINDS if k in out}


def _brepcheck(shape, ix: _Index) -> list[dict]:
    """invalid_topology: one finding per BRepCheck status other than NoError, naming every sub-shape with it."""
    an = BRepCheck_Analyzer(shape)
    if an.IsValid():
        return []
    by_status: dict[str, dict] = {}
    for kind in KINDS:
        for i in range(1, ix.count(kind) + 1):
            res = an.Result(ix.key(kind, i))
            if res is None:
                continue
            hits = [(_name(s), None) for s in res.Status()]
            res.InitContextIterator()
            while res.MoreShapeInContext():
                hits += [(_name(s), res.ContextualShape()) for s in res.StatusOnShape()]
                res.NextShapeInContext()
            for status, context in hits:
                if status == "BRepCheck_NoError":
                    continue
                g = by_status.setdefault(status, {"own": {}, "shapes": []})
                g["own"].setdefault(kind, set()).add(i)
                if context is not None:
                    g["shapes"].append(context)
    out = []
    for status, g in by_status.items():
        entities = _entities(ix, g["shapes"])
        for kind, idx in g["own"].items():
            entities[kind] = sorted(set(entities.get(kind, [])) | idx)
        entities = {k: entities[k] for k in KINDS if k in entities}
        count = sum(len(v) for v in g["own"].values())
        measured = {"status": status, "count": count}
        names = ", ".join(f"{k} {', '.join(map(str, sorted(v)))}" for k, v in g["own"].items())
        out.append(_finding("invalid_topology", ix.op_of(entities, measured), entities, measured, None,
                            f"{status} on {names}"))
    return out


def _free_edges(shape, ix: _Index) -> list[dict]:
    """open_edges: the edges bounded by one face only (an open shell, ``query.free_edges``), with their total length,
    the loops they form (``query.free_loops``: closed loops, open chains) and the shape's ``body_kind`` (a surface
    body's free edges are its boundary: an open face is valid, never an invalid solid)."""
    edges = sorted(ix.index("edge", e) for e in query.free_edges(shape))
    if not edges:
        return []
    entities = {"edge": edges}
    total = sum(_length(ix.key("edge", i)) for i in edges)
    loops, chains = query.free_loops(shape)
    measured = {"count": len(edges), "total_length": total, "loops": loops, "open_chains": chains,
                "body_kind": query.body_kind(shape)}
    return [_finding("open_edges", ix.op_of(entities, measured), entities, measured, None,
                     f"{len(edges)} edges bound only one face ({total:.6g} mm, {loops} closed loop(s), {chains} open "
                     "chain(s)): the shell is open")]


def _snapshot(ix: _Index) -> dict:
    """One boolean operand: the kernel's boolean-failure/1 snapshot (conservative BRep bounds), OCP only."""
    s = ix.shape
    box = Bnd_Box()
    BRepBndLib.Add_s(s, box, False)
    return {"solids": ix.count("solid"), "faces": ix.count("face"), "edges": ix.count("edge"), "valid": commit.valid(s),
            "volume": commit.volume(s), "bbox": None if box.IsVoid() else list(box.Get())}


def _boolean(shape, tool, o: dict, ix: _Index) -> list[dict]:
    """boolean_argument: the argument check of the focus boolean and, with a tool, the boolean itself re-run."""
    kind, out = o["op"], []
    mode = "cut" if kind == "hole" else ("add" if o["depth"] > 0 else "cut") if kind == "text" else o.get("mode", "add")
    if tool is None and kind in SHAPE_OPS:
        try:
            tool = _made(route_ocp.shape(o, [])).shape
        except PlanError as e:  # the tool cannot be built: that is the finding, the object is still checked
            measured = {"argument": "tool", "check": e.code or e.category, "count": 1}
            out.append(_finding("boolean_argument", o["id"], {}, measured, None, f"the tool of {o['id']}: {e}"))
    tix = None if tool is None else _Index(tool, None, [])
    check = (BRepAlgoAPI_Check(shape, True, True) if tool is None
             else BRepAlgoAPI_Check(shape, tool, OPERATIONS[mode], True, True))
    groups: dict[tuple[str, str], dict] = {}
    for r in check.Result():
        status = _name(r.GetCheckStatus())
        for arg, s, faulty, aix in (("object", r.GetShape1(), r.GetFaultyShapes1(), ix),
                                    ("tool", r.GetShape2(), r.GetFaultyShapes2(), tix)):
            if s.IsNull():
                continue
            g = groups.setdefault((arg, status), {"count": 0, "shapes": [], "ix": aix})
            g["count"] += 1
            g["shapes"] += list(faulty)
    for (arg, status), g in groups.items():
        entities = _entities(g["ix"], g["shapes"])
        measured = {"argument": arg, "check": status, "count": g["count"]}
        op = (ix.op_of(entities) or o["id"]) if arg == "object" else o["id"]
        out.append(_finding("boolean_argument", op, entities, measured, None,
                            f"{status} on the {arg} argument of {mode} {o['id']}"))
    if tool is not None:
        out += _rerun(shape, tool, mode, o, ix, tix)
    return out


def _rerun(shape, tool, mode: str, o: dict, ix: _Index, tix: _Index) -> list[dict]:
    """The focus boolean again (BOPAlgo_BOP: its alerts); a finding when it fails, leaves no solid or an invalid one."""
    bop = BOPAlgo_BOP()
    bop.AddArgument(shape)
    bop.AddTool(tool)
    bop.SetOperation(OPERATIONS[mode])
    bop.Perform()
    alerts = [a.DynamicType().Name() for g in (Message_Gravity.Message_Fail, Message_Gravity.Message_Warning)
              for a in bop.GetReport().GetAlerts(g)]
    kept = None if bop.HasErrors() else commit.keep_solids(bop.Shape())
    check = "boolean_failed" if bop.HasErrors() else "empty_result" if kept is None else (
        None if commit.valid(kept) else "invalid_result")
    if check is None:
        return []
    distance = BRepExtrema_DistShapeShape(shape, tool).Value()
    measured = {"argument": "both", "check": check, "alerts": alerts, "distance": distance,
                "object": _snapshot(ix), "tool": _snapshot(tix)}
    what = {"boolean_failed": f"fails ({', '.join(alerts) or 'no alert'})", "invalid_result": "gives an invalid solid",
            "empty_result": f"leaves no solid; the arguments are {distance:.6g} mm apart"}[check]
    return [_finding("boolean_argument", o["id"], {}, measured, None, f"{mode} {o['id']} {what}")]


def _edge_op(shape, o: dict, ix: _Index) -> list[dict]:
    """fillet_failure: the focus fillet / chamfer run again on the input and, when it fails, the maker's report."""
    kind, size = o["op"], float(o["r"] if o["op"] == "fillet" else o["d"])
    want = {"r" if kind == "fillet" else "d": size}
    try:
        edges = query.selected(shape, o["edges"])
    except PlanError as e:
        return [_finding("fillet_failure", o["id"], {}, {"phase": "selection", "code": e.code}, want, str(e))]
    selected = [ix.index("edge", e) for e in edges]
    try:  # the route's own maker call; a failed fillet's details carry the maker's report (route_ocp.faults)
        made = commit.keep_solids(route_ocp.edge_op(kind, shape, edges, size, []).shape)
    except PlanError as e:
        report = (e.details or {}).get("faults") or {}
    else:
        if made is not None and commit.valid(made):
            return []
        return [_finding("fillet_failure", o["id"], {"edge": sorted(selected)},
                         {"phase": "result_validation", "is_done": True, "selected": len(edges)}, want,
                         f"{kind} {size:g} on {len(edges)} edge(s) gives no valid solid")]
    measured = {"phase": "native_operation", "is_done": False, "selected": len(edges), **report}
    faulty = {e["index"] for c in report.get("faulty", []) for e in c["edges"]}
    entities = {"edge": sorted(faulty or selected), "vertex": sorted(v["index"] for v in report.get("vertices", []))}
    statuses = sorted({c["status"] for c in measured.get("faulty", [])})
    return [_finding("fillet_failure", o["id"], entities, measured, want,
                     f"{kind} {size:g} on {len(edges)} edge(s) failed"
                     + (f": {len(measured['faulty'])} of {measured['contours']} contours faulty ({', '.join(statuses)})"
                        if statuses else ""))]


def _tolerance(shape, ix: _Index) -> list[dict]:
    """tolerance: the vertices / edges / faces whose tolerance is above the acceptance bound, in one finding."""
    st = ShapeAnalysis_ShapeTolerance()
    entities = {}
    for kind in ("vertex", "edge", "face"):
        seq = st.OverTolerance(shape, TOLERANCE_BOUND_MM, KINDS[kind])
        entities[kind] = sorted({ix.index(kind, seq.Value(j)) for j in range(1, seq.Length() + 1)})
    count = sum(len(v) for v in entities.values())
    if not count:
        return []
    top = st.Tolerance(shape, 1)
    measured = {"max": top, "count": count}
    return [_finding("tolerance", ix.op_of({k: v for k, v in entities.items() if v}, measured), entities, measured,
                     {"max": TOLERANCE_BOUND_MM},
                     f"{count} sub-shapes have a tolerance above {TOLERANCE_BOUND_MM} mm (max {top:.6g} mm)")]


def _small(shape, ix: _Index) -> list[dict]:
    """small_entity: one finding per edge shorter than SMALL_MM and per spot / strip face narrower than it."""
    out = []
    for i in range(1, ix.count("edge") + 1):
        e = TopoDS.Edge_s(ix.key("edge", i))
        length = _length(e)
        if not BRep_Tool.Degenerated_s(e) and length < SMALL_MM:
            out.append(_finding("small_entity", ix.op_of({"edge": [i]}), {"edge": [i]}, {"length": length},
                                {"min_length": SMALL_MM}, f"edge {i} is {length:.6g} mm long"))
    for i in range(1, ix.count("face") + 1):
        f = TopoDS.Face_s(ix.key("face", i))
        check, e1, e2 = ShapeAnalysis_CheckSmallFace(), TopoDS_Edge(), TopoDS_Edge()
        if check.CheckSpotFace(f, SMALL_MM):
            box = Bnd_Box()
            BRepBndLib.AddOptimal_s(f, box, False, False)
            x0, y0, z0, x1, y1, z1 = box.Get()
            what, width = "spot", max(x1 - x0, y1 - y0, z1 - z0)
        elif check.CheckStripFace(f, e1, e2, SMALL_MM):
            what, width = "strip", BRepExtrema_DistShapeShape(e1, e2).Value()
        else:
            continue
        area = history.face_props(f)[3]
        out.append(_finding("small_entity", ix.op_of({"face": [i]}), {"face": [i]},
                            {"area": area, "width": width, "shape": what}, {"min_width": SMALL_MM},
                            f"face {i} is a {what} {width:.6g} mm wide (area {area:.6g} mm2)"))
    return out
