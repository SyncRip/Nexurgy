"""Mode heal on the ``ocp`` route (child ``11-04-native-ocp-healing``; parent design 7, research R4): the request's
ops in order on the exact input, OCP only. Healing never changes a spec value; every repair runs on a fresh copy.

* ``shape_repair`` (H1, :func:`shape_repair`): on a copy of the part, the H1_STAGES that apply: ``sew`` (free edges:
  BRepBuilderAPI_Sewing at the tolerance bound), ``solid`` (one closed shell: ShapeFix_Solid), ``fix``
  (ShapeFix_Shape, only on an invalid shape), ``tolerance`` (above the bound: LimitTolerance(1e-7, 1e-4), R4) and
  ``unify`` (UnifySameDomain keeping every edge between faces of different labels: faces of different ops never
  merge). Guard against the input: valid, one solid (an open result: ``not_closed``), volume, bbox, the tolerance
  rule, and the surface deviation (sample points of each result face against the input faces it came from, or every
  input face; R4 saw a merge move a face 0.052 mm while volume and bbox held). A failed guard keeps the input:
  ``heal_rejected``. ``body_kind: "surface"`` (a face / shell result, 11-05-surface-body-lifecycle): ``fix`` and
  ``tolerance`` only (no sewing of its boundary, no solid, no unify), and the guard asks the solid count to stay as it
  was instead of one solid; COMMIT keeps it a surface body.
* ``feature_repair`` (H2, :func:`feature_repair`) of its target op on the part (the failing op's prefix): pre-check
  (fillet / chamfer: the value against the room on the adjacent faces, ``ocp.corners.limit``; an empty cut / common:
  the distance between the arguments), the plain op, then STRATEGIES in R4 order (a tolerance / boolean-argument
  finding of the request names the strategy it points to). Each attempt runs on its own copy and is reviewed: one
  valid solid, the tolerance rule, and for a fillet / chamfer the blends against the selection (:func:`_blends`).
  The first success is committed as the target op; its record notes faces of different ops it merged.
* plan ops: ``build.op`` (H3 edits, and the plan after a repaired op).

The report is accepted once every heal op committed; a heal op that raised before its guard judged it is not accepted
(shape_repair: ``valid``, feature_repair: ``no_strategy``).

Tolerances (acceptance 2): LIN 0.01 mm; a result's measured tolerance <= max(input max, 1e-4) and <= 0.01.
Never import ``cad_engines.run`` here (the worker runs it as ``__main__``): ``build`` is handed in.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy, BRepBuilderAPI_Sewing
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.GeomAbs import GeomAbs_Plane
from OCP.gp import gp_Vec
from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
from OCP.ShapeFix import ShapeFix_Shape, ShapeFix_ShapeTolerance, ShapeFix_Solid
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_ON, TopAbs_SHELL, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape, TopTools_MapOfShape

from cad_engines import history, query
from cad_engines.ocp import Made, commit, corners, features, made, name, run_boolean
from cad_engines.protocol import ANCHOR_TOL, EXPECT_FAILED, H2_STRATEGIES, SHAPE_OPS, PlanError, fail

LIN = 0.01  # mm, acceptance 2: bbox / surface moves of H1, blend radius / chamfer setback of H2
TOL_FLOOR, TOL_CEILING = 1e-4, 0.01  # acceptance 2 tolerance rule
FUZZY = (1e-6, 1e-5, 1e-4)  # R4 boolean ladder, each value its own attempt
#: the finding kind that names a strategy (child design: a tolerance finding -> fix tolerances first, a boolean
#: argument -> fuzzy); a finding about the target op, or about no op, is recorded and moves that strategy first
FINDING_STRATEGY = {"tolerance": "limit_tolerance", "boolean_argument": "fuzzy"}
#: why a heal op that raised before its guard judged it is not accepted
UNJUDGED = {"shape_repair": "valid", "feature_repair": "no_strategy"}


def run_heal(request: dict, build: Any) -> Any:
    """Run ``request["ops"]`` on ``build`` (``run.Build`` of the exact input, faces labelled) and return its part. The
    input is one solid before the first plan op unless its ``body_kind`` says it is a surface (never read from its
    faces)."""
    surface_input = (request.get("input") or {}).get("body_kind") == "surface"
    for o in request["ops"]:
        repair = {"shape_repair": shape_repair, "feature_repair": feature_repair}.get(o["op"])
        try:
            if repair is None:
                if not build.trace and not surface_input:
                    _one_solid(build)  # the input; between ops a part may hold more solids (run.py's final rule)
                build.op(o)  # a surface input stays as read: surface ops edit it, solid ops refuse it (needs_solid)
                continue
            if build.heal is None:
                build.heal = {"stages": [], "attempts": [], "precheck": None, "accepted": False,
                              "rejected_reason": None}
            repair(build, o)
            build.heal.update(accepted=True, rejected_reason=None)
        except Exception as e:
            if isinstance(e, PlanError):
                e.op = e.op or o["id"]
            if repair is not None and build.heal["rejected_reason"] is None:
                build.heal.update(accepted=False, rejected_reason=[UNJUDGED[o["op"]]])
            raise
    return build.bodies["part"]


# Measures.


def tolerance(shape: Any) -> float:
    """The largest vertex / edge / face tolerance (measured, never a parameter)."""
    return ShapeAnalysis_ShapeTolerance().Tolerance(shape, 1)


def cap(before: float) -> float:
    """The tolerance rule's bound for a result of an input whose largest tolerance is ``before``."""
    return min(max(before, TOL_FLOOR), TOL_CEILING)


def stats(shape: Any) -> dict:
    """STATS: the H1 guard's measures."""
    return {"valid": commit.valid(shape), "solids": len(commit.solids(shape)), "faces": len(history.faces_of(shape)),
            "free_edges": len(query.free_edges(shape)), "volume": commit.volume(shape),
            "bbox": list(query.box(shape)), "max_tolerance": tolerance(shape)}


def _copy(shape: Any) -> tuple[Any, BRepBuilderAPI_Copy, Any]:
    """A fresh copy of ``shape``, its copier and the history ``shape`` -> copy."""
    cp = BRepBuilderAPI_Copy(shape)
    return cp.Shape(), cp, history.record(cp, shape)


def _faces_map(shape: Any) -> TopTools_IndexedMapOfShape:
    found = TopTools_IndexedMapOfShape()
    for f in history.faces_of(shape):
        found.Add(f)
    return found


def _ancestry(src: Any, hist: Any, out: Any) -> list[list[int]]:
    """For each face of ``out`` (MapShapes order), the indices of the ``src`` faces it came from by ``hist``."""
    index, anc = _faces_map(out), [[] for _ in history.faces_of(out)]
    for i, f in enumerate(history.faces_of(src)):
        mods = history._listed(hist.Modified(f))
        for m in mods or ([] if hist.IsRemoved(f) else [f]):
            j = index.FindIndex(m)
            if j:
                anc[j - 1].append(i)
    return anc


def _labels(build: Any, shape: Any) -> list[tuple]:
    """The current label of each face of ``shape`` as (origin, source, sub); unknown when labels were lost."""
    labels = build.tracker.labels(shape) if build.tracker is not None else None
    return [(lab["origin"], lab["source"], lab["sub"]) for lab in labels] if labels else \
        [history.UNKNOWN] * len(history.faces_of(shape))


def _solid_of(part: Any) -> Any | None:
    """``part`` as its one solid when it holds one solid and no other face (a BREP solid or a STEP compound)."""
    solids = commit.solids(part)
    return solids[0] if len(solids) == 1 and len(history.faces_of(solids[0])) == len(history.faces_of(part)) else None


def _one_solid(build: Any) -> Any:
    """Body "part" as one solid for an op (the same faces, so their labels hold); refused otherwise."""
    part = build.bodies["part"]
    solid = _solid_of(part)
    if solid is None:
        raise PlanError("invalid_request", f"the part holds {len(commit.solids(part))} solid(s) and other faces, not "
                                           "one solid: repair it first (shape_repair)")
    build.bodies["part"] = solid
    return solid


def _reject(build: Any, reasons: list[str], err: PlanError, op: str) -> None:
    build.heal.update(accepted=False, rejected_reason=reasons)
    err.op = err.op or op
    raise err


# H1 shape repair.


def shape_repair(build: Any, o: dict) -> None:
    """H1 on body "part": the stages that apply on a copy, the guard, then COMMIT and ``build.apply``. A
    ``body_kind`` "surface" repair keeps the body a surface: fix and tolerance only, no one-solid rule."""
    t0, api, surface = time.perf_counter(), [], o.get("body_kind") == "surface"
    part = build.bodies["part"]
    src = _solid_of(part)
    src = part if src is None or surface else src
    before = stats(src)
    shape, hist, stages = _repair(src, _labels(build, src), before, o["id"], api, surface)
    build.heal["stages"] += stages
    reasons, deviation = _guard(src, before, shape, hist, surface)
    if reasons:
        _reject(build, reasons, fail("heal_rejected", f"shape repair rejected ({', '.join(reasons)}); the input is "
                                                      "kept", {"reasons": reasons, "surface_deviation": deviation}),
                o["id"])
    build.apply(o, commit.commit(shape, hist, surface=surface), api, t0)


def _same_faces(a: Any, b: Any) -> bool:
    fa = _faces_map(a)
    fb = history.faces_of(b)
    return len(fb) == fa.Extent() and all(fa.Contains(f) for f in fb)


def _repair(src: Any, labels: list[tuple], before: dict, op: str, api: list[str],
            surface: bool = False) -> tuple[Any, Any, list[dict]]:
    """The H1 stages that apply, on a copy of ``src`` (``labels``: its faces'): (result, history src -> result,
    stage records). ``surface``: fix (ShapeFix_Shape: ShapeFix_Shell / ShapeFix_Face) and tolerance only."""
    cur, _, hist = _copy(src)
    api.append(name(BRepBuilderAPI_Copy))
    bound, stages, now = cap(before["max_tolerance"]), [], before

    def stage(kind: str, out: Any, h: Any = None, call: Any = None) -> None:
        nonlocal cur, now
        if h is not None:
            hist.Merge(h)
        after = stats(out)
        stages.append({"op": op, "name": kind, "changed": after != now or not _same_faces(cur, out),
                       "before": now, "after": after})
        api.append(name(call))
        cur, now = out, after

    if now["free_edges"] and not surface:  # a surface's free edges are its boundary, not a gap
        sew = BRepBuilderAPI_Sewing(bound)
        sew.Add(cur)
        sew.Perform()
        stage("sew", sew.SewedShape(), sew.GetContext().History(), BRepBuilderAPI_Sewing)
    shell = None if now["solids"] or now["free_edges"] or surface else _only(cur, TopAbs_SHELL)
    if shell is not None:  # one closed shell: its solid, oriented
        stage("solid", ShapeFix_Solid().SolidFromShell(TopoDS.Shell_s(shell)), None, ShapeFix_Solid)
    if not now["valid"]:  # on a valid shape ShapeFix still rewrites wires of faces with holes (measured on M01)
        fixer = ShapeFix_Shape(cur)
        fixer.Perform()
        stage("fix", fixer.Shape(), fixer.Context().History(), ShapeFix_Shape)
    if now["max_tolerance"] > bound:  # in place: ``cur`` is this job's copy
        ShapeFix_ShapeTolerance().LimitTolerance(cur, 1e-7, TOL_FLOOR)
        stage("tolerance", cur, None, ShapeFix_ShapeTolerance)
    if now["solids"] and not surface:
        own = _labels_by(labels, _ancestry(src, hist, cur))
        usd = ShapeUpgrade_UnifySameDomain(cur, True, True, True)
        usd.AllowInternalEdges(False)
        usd.KeepShapes(_between_labels(cur, own))
        usd.Build()
        stage("unify", usd.Shape(), usd.History(), ShapeUpgrade_UnifySameDomain)
    return cur, hist, stages


def _only(shape: Any, kind: Any) -> Any | None:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return found.FindKey(1) if found.Extent() == 1 else None


def _labels_by(labels: list[tuple], ancestry: list[list[int]]) -> list[tuple]:
    return [history.merge_labels([labels[i] for i in a]) if a else history.UNKNOWN for a in ancestry]


def _between_labels(shape: Any, labels: list[tuple]) -> TopTools_MapOfShape:
    """The edges between faces whose labels differ or are unknown (UnifySameDomain keeps them)."""
    index, keep = _faces_map(shape), TopTools_MapOfShape()
    found = corners.ancestors(shape, TopAbs_EDGE, TopAbs_FACE)
    for i in range(1, found.Extent() + 1):
        labs = {labels[index.FindIndex(f) - 1] for f in history._listed(found.FindFromIndex(i))}
        if len(labs) > 1 or any(lab[0] is None for lab in labs):
            keep.Add(found.FindKey(i))
    return keep


def _guard(src: Any, before: dict, out: Any, hist: Any, surface: bool = False) -> tuple[list[str], float]:
    """The H1 guard, measured on the result itself: rejection reasons (HEAL_REASONS) and the surface deviation (mm).
    ``surface``: the solid count must not change (never a silent solid) instead of the one-solid rule."""
    reasons, after = [], stats(out)
    if not after["valid"]:
        reasons.append("valid")
    if surface and after["solids"] != before["solids"]:
        reasons.append("solids")
    elif not surface and after["solids"] != 1:
        reasons.append("not_closed" if after["free_edges"] else "solids")
    if before["solids"] and abs(after["volume"] - before["volume"]) > max(LIN, 1e-4 * abs(before["volume"])):
        reasons.append("volume")  # an input without a solid has no volume to keep
    if max(abs(a - b) for a, b in zip(after["bbox"], before["bbox"])) > LIN:
        reasons.append("bbox")
    if after["max_tolerance"] > cap(before["max_tolerance"]):
        reasons.append("tolerance")
    deviation = _deviation(src, out, hist)
    if deviation > LIN:
        reasons.append("surface")
    return reasons, deviation


def _deviation(src: Any, out: Any, hist: Any) -> float:
    """The largest distance from sample points of each face of ``out`` to the ``src`` faces it came from (a face with
    no ancestor: to every ``src`` face; never to the solid, inside which every point is at distance 0)."""
    faces, worst = history.faces_of(src), 0.0
    for face, anc in zip(history.faces_of(out), _ancestry(src, hist, out)):
        for p in history.interior_points(face, 3):
            worst = max(worst, min(history.face_distance(p, faces[i], ANCHOR_TOL) for i in anc or range(len(faces))))
    return worst


# H2 feature repair.


class _Skip(Exception):
    """A strategy that does not apply to this target (recorded as a failed attempt with the reason)."""


@dataclass
class _Job:
    """One feature_repair: the target op on the prefix, its selected edges (fillet / chamfer) and value."""

    build: Any
    target: dict
    prefix: Any
    api: list[str] = field(default_factory=list)
    edges: list = field(default_factory=list)
    value: float | None = None

    @property
    def kind(self) -> str:
        return self.target["op"]

    def code(self) -> str:
        """The target's own failure code (the kernel's)."""
        t = self.target
        if self.kind in ("fillet", "chamfer", "hole", "pattern", "text"):
            return f"{self.kind}_failed"
        return EXPECT_FAILED.get(next(iter(t["expect"].values())), "boolean_failed") if t.get("expect") \
            else "boolean_failed"


def feature_repair(build: Any, o: dict) -> None:
    """H2 on the prefix (body "part"): pre-check, the plain op, then the strategies; the first reviewed success is
    committed as the target op, else the target's own failure is raised (rejected: precheck or no_strategy)."""
    t0, target = time.perf_counter(), o["target"]
    job = _Job(build, target, _one_solid(build))
    vanish, error = False, None
    if job.kind in ("fillet", "chamfer"):
        job.value = float(target["r"] if job.kind == "fillet" else target["d"])
        try:
            job.edges = query.selected(job.prefix, target["edges"])
        except PlanError as e:
            e.op, e.code = target["id"], e.code or "no_edges_selected"
            raise
        room = corners.limit(job.prefix, job.edges, job.kind)
        if room is not None and job.value > room + ANCHOR_TOL:  # P-1: no blend of this value fits
            build.heal["precheck"] = {"op": target["id"], "kind": "infeasible_by_value", "measured": job.value,
                                      "limit": room}
            _reject(build, ["infeasible_by_value"], fail(job.code(), f"a {job.kind} of {job.value:g} mm needs more "
                    f"room than the faces beside the edges give: at most {room:g} mm fits"), target["id"])
        vanish = room is not None and job.value > room - ANCHOR_TOL  # a face vanishes: OCCT's maker fails (R4)
    if not vanish:
        try:
            c, tools, _ = _attempt(job, _plain, None)
        except PlanError as e:
            error = e
        else:
            return _commit(job, c, tools, {}, t0)
    apart = _apart(job) if error is not None and error.code == "empty_result" else None
    if apart is not None and apart > FUZZY[-1]:  # P-2: no fuzzy value reaches the other argument
        build.heal["precheck"] = {"op": target["id"], "kind": "empty_by_position", "measured": apart,
                                  "limit": FUZZY[-1]}
        _reject(build, ["empty_by_position"], error, target["id"])
    for strategy, used in _order(o, vanish):
        for param in (FUZZY if strategy == "fuzzy" else (None,)):
            label = f"fuzzy {param:g}: " if param else ""
            try:
                done = _attempt(job, STRATEGIES[strategy], param)
            except _Skip as why:
                _record(build, target, strategy, False, f"not applicable: {why}", used)
                break
            except PlanError as e:
                _record(build, target, strategy, False, f"{label}{e}", used)
                error = error or e
                continue
            _record(build, target, strategy, True, done[2], used)
            return _commit(job, done[0], done[1], {"strategy": strategy, **({"fuzzy": param} if param else {})}, t0)
    _reject(build, ["no_strategy"], error or fail(job.code(), f"no H2 strategy built {target['id']}"), target["id"])


def _record(build: Any, target: dict, strategy: str, ok: bool, reason: str | None, used: list[str]) -> None:
    build.heal["attempts"].append({"op": target["id"], "strategy": strategy, "ok": ok, "reason": reason,
                                   "findings_used": used})


def _order(o: dict, vanish: bool) -> list[tuple[str, list[str]]]:
    """(strategy, ids of the findings that name it) in the order of tries: the request's one strategy, or every
    strategy of the target's kind in R4 order, those the findings (or a vanishing face, for constructive) name first."""
    kind = "edge" if o["target"]["op"] in ("fillet", "chamfer") else "boolean"
    names = [o["strategy"]] if o.get("strategy") else [s for s, k in H2_STRATEGIES.items() if k == kind]
    used = {s: [f["id"] for f in o.get("findings") or [] if FINDING_STRATEGY.get(f["kind"]) == s
                and f["op"] in (None, o["target"]["id"])] for s in names}
    first = [s for s in names if used[s] or (vanish and s == "constructive")]
    return [(s, used[s]) for s in first + [s for s in names if s not in first]]


def _attempt(job: _Job, build_fn: Any, param: Any) -> tuple[Any, list, str | None]:
    """One attempt on a fresh copy of the prefix: (reviewed Committed, tools for labels, the note of a result that
    merged faces of different ops, R4-S Q-SPLIT: the record must say so)."""
    copy, cp, hist = _copy(job.prefix)
    try:
        made, tools = build_fn(job, copy, [TopoDS.Edge_s(cp.ModifiedShape(e)) for e in job.edges], param)
    except (PlanError, _Skip):
        raise
    except Exception as exc:  # OCP maps OCCT failures to plain exceptions
        raise fail(job.code(), f"{type(exc).__name__}: {exc}") from exc
    if made.history is None:
        return _review(job, made), tools, None
    hist.Merge(made.history)
    c = _review(job, Made(made.shape, hist, boolean=made.boolean, extra=made.extra))
    labels, mixed = _labels(job.build, job.prefix), set()
    for a in _ancestry(job.prefix, c.history, c.made):  # prefix -> result, CLEAN included
        origins = {labels[i][0] for i in a}
        mixed |= origins if len(origins) > 1 else set()
    note = f"unified faces of different ops ({', '.join(sorted(o for o in mixed if o))})" if mixed else None
    return c, tools, note


def _commit(job: _Job, c: Any, tools: list, extra: dict, t0: float) -> None:
    """The reviewed (COMMITted) result as the target op on body "part" (the tool body of a boolean op consumed
    unless kept)."""
    t, build = job.target, job.build
    if t["op"] == "boolean" and not t.get("keep_tool", False):
        build.bodies.pop(t["tool_body"])
    if "backoffs" in c.extra:
        build.backoffs[t["id"]] = c.extra["backoffs"]
    if job.edges:
        extra = {**extra, "edges": len(job.edges)}
    build.apply(t, c, job.api, t0, tools=tools, edges=(job.edges, job.value) if job.edges else None,
                extra={**c.extra, **extra})


def _review(job: _Job, made: Made) -> Any:
    """COMMIT's checks plus one solid, the tolerance rule and (fillet / chamfer) the blends; the Committed result
    (``extra`` carried) or the failure."""
    if job.edges and (commit.keep_solids(made.shape) is None or not commit.valid(made.shape)):
        raise fail(job.code(), f"{job.kind} produced an invalid solid")  # as run.Build.op refuses it
    c = commit.commit(made.shape, made.history, boolean=made.boolean)
    c.extra = made.extra
    n = len(commit.solids(c.shape))
    if n != 1:
        raise fail("multiple_solids", f"the result has {n} separate solids", {"solids": n})
    tol, bound = tolerance(c.shape), cap(tolerance(job.prefix))
    if tol > bound:
        raise fail(job.code(), f"result tolerance {tol:.3g} mm above the bound {bound:.3g} mm")
    if job.edges:
        _blends(job, c)
    return c


def _mid(edge: Any):
    curve = BRepAdaptor_Curve(TopoDS.Edge_s(edge))
    return curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2)


def _blends(job: _Job, c: Any) -> None:
    """The blends are the selection's, with its value (frozen H2_RULE.review; R4: sequential makers blended unselected
    edges with radius exactly r and passed BRepCheck): every selected edge blended; the new faces (that no prefix face
    became) at most one per selected edge plus one per vertex selected edges share, each within the blends' setback
    of a selected edge; a fillet's curved new faces of radius r (1 / largest principal curvature at 3 x 3 samples); a
    chamfer's planar new faces along a straight selected edge through both of its setback lines (d into each face)."""
    cls = BRepClass3d_SolidClassifier(c.shape)

    def on(p) -> bool:
        cls.Perform(p, ANCHOR_TOL)
        return cls.State() == TopAbs_ON

    if any(on(_mid(e)) for e in job.edges):
        raise fail(job.code(), "a selected edge is not blended")
    ends = TopTools_IndexedDataMapOfShapeListOfShape()
    for e in job.edges:
        TopExp.MapShapesAndUniqueAncestors_s(e, TopAbs_VERTEX, TopAbs_EDGE, ends)
    shared = sum(ends.FindFromIndex(i).Size() > 1 for i in range(1, ends.Extent() + 1))
    new = [f for f, a in zip(history.faces_of(c.made), _ancestry(job.prefix, c.history, c.made)) if not a]
    if not new or len(new) > len(job.edges) + shared:
        raise fail(job.code(), f"{len(new)} new faces for {len(job.edges)} selected edge(s) sharing {shared} "
                               "vertex(es): the blends are not the selection's")
    faces = corners.ancestors(job.prefix, TopAbs_EDGE, TopAbs_FACE)
    frames = [corners.corner(job.prefix, e, faces) for e in job.edges]
    reach = job.value * max(2.0 if f is None else corners.setback(f, job.kind) for f in frames) + LIN
    for f in new:
        far = max((min(history.distance(p, e) for e in job.edges) for p in history.interior_points(f, 3)), default=0)
        if far > reach:
            raise fail(job.code(), f"a new face lies {far:.4g} mm from the selected edges, beyond the blends' "
                                   f"{reach:.4g} mm: another edge or face is changed")
    surfaces = [BRepAdaptor_Surface(f) for f in new]
    if job.kind == "fillet":
        radii = [_radius(f) for f, s in zip(new, surfaces) if s.GetType() != GeomAbs_Plane]
        if not radii or any(abs(r - job.value) > LIN for r in radii):
            raise fail(job.code(), f"blend radius {sorted({round(r, 6) for r in radii})} mm is not {job.value:g} mm")
        return
    for pl in (s.Plane() for s in surfaces if s.GetType() == GeomAbs_Plane):
        along = [fr for fr in frames if fr is not None and abs(gp_Vec(pl.Axis().Direction()).Dot(fr["t"])) <= 1e-6]
        off = min((max(pl.Distance(fr["p0"].Translated(w.Multiplied(job.value))) for _, w in fr["sides"])
                   for fr in along), default=0.0)  # a corner face is along no selected edge
        if off > LIN:
            raise fail(job.code(), f"a chamfer face lies {off:.4g} mm off the {job.value:g} mm setback lines")


def _radius(face: Any) -> float:
    s = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = s.FirstUParameter(), s.LastUParameter(), s.FirstVParameter(), s.LastVParameter()
    k = 0.0
    for a in (0.25, 0.5, 0.75):
        for b in (0.25, 0.5, 0.75):
            props = BRepLProp_SLProps(s, u0 + a * (u1 - u0), v0 + b * (v1 - v0), 2, 1e-9)
            if props.IsCurvatureDefined():
                k = max(k, abs(props.MaxCurvature()), abs(props.MinCurvature()))
    return 1.0 / k if k > 0 else math.inf


def _apart(job: _Job) -> float | None:
    """P-2: the distance between the prefix and the other argument of a cut / common shape or boolean op."""
    t = job.target
    if t["op"] not in SHAPE_OPS + ("boolean",) or t.get("mode") not in ("cut", "common"):
        return None
    if t["op"] == "boolean":
        other = job.build.bodies[t["tool_body"]]
    else:
        other = made(job.build.route.shape(t, [])).shape
    dist = BRepExtrema_DistShapeShape(job.prefix, other)
    return float(dist.Value()) if dist.IsDone() else None


def _boolean(job: _Job, copy: Any, _: list, value: float) -> tuple[Made, list]:
    """B1 (and the plain op, ``value`` 0): the target boolean op on ``copy``, non-destructive with fuzzy ``value``
    (R4: a destructive run changed its arguments in place and faked a later rescue). R4 measured fuzzy on shape and
    body booleans only: a hole / pattern / text target runs its plain op alone."""
    t, build = job.target, job.build
    if t["op"] not in SHAPE_OPS + ("boolean",):
        if value:
            raise _Skip("fuzzy is measured on shape and body booleans only (R4)")
        out = made(build.route.feature(t, copy, build.context(), job.api))
        return out, [(s, None) for s in out.tools]
    if t["op"] == "boolean":
        tool, subs = build.bodies[t["tool_body"]], None
    else:
        piece = made(build.route.shape(t, job.api))
        tool, subs = piece.shape, piece.subs
        if t.get("expect"):
            features.expect(copy, tool, t["expect"])
    cls = build.route.BOOLEANS[t["mode"]]
    try:
        alg = run_boolean(cls, copy, [tool], fuzzy=value)
    except Exception as exc:
        raise fail(job.code(), f"{t['mode']} failed: {type(exc).__name__}: {exc}") from exc
    job.api.append(name(cls))
    return Made(alg.Shape(), alg.History(), boolean=True), [(tool, subs)]


def _plain(job: _Job, copy: Any, edges: list, _: Any) -> tuple[Made, list]:
    """The target op as the race ran it (booleans non-destructive, on the copy)."""
    if job.edges:
        return job.build.route.edge_op(job.kind, copy, edges, job.value, job.api), []
    return _boolean(job, copy, edges, 0.0)


def _limit_tolerance(job: _Job, copy: Any, edges: list, _: Any) -> tuple[Made, list]:
    """S1b: the prefix's tolerances limited to [1e-7, 1e-4], checked valid again, then the op."""
    if tolerance(job.prefix) <= TOL_FLOOR:
        raise _Skip(f"the prefix tolerance {tolerance(job.prefix):.3g} mm is within {TOL_FLOOR:g} mm")
    ShapeFix_ShapeTolerance().LimitTolerance(copy, 1e-7, TOL_FLOOR)
    job.api.append(name(ShapeFix_ShapeTolerance))
    if not commit.valid(copy):
        raise fail(job.code(), "the prefix is invalid once its tolerances are limited (a real gap)")
    return job.build.route.edge_op(job.kind, copy, edges, job.value, job.api), []


def _unify_first(job: _Job, copy: Any, edges: list, _: Any) -> tuple[Made, list]:
    """S6: UnifySameDomain on the prefix (across op labels: the attempt's note says which), the selected edges found
    again (an edge merged into a longer one: that one), then the op."""
    usd = ShapeUpgrade_UnifySameDomain(copy, True, True, True)
    usd.AllowInternalEdges(False)
    usd.Build()
    out, hist = usd.Shape(), usd.History()
    if len(history.faces_of(out)) == len(history.faces_of(copy)):
        raise _Skip("the prefix has no faces to unify")
    job.api.append(name(ShapeUpgrade_UnifySameDomain))
    found: list = []
    for e in edges:
        for m in history._listed(hist.Modified(e)) or ([] if hist.IsRemoved(e) else [e]):
            if not any(m.IsSame(x) for x in found):
                found.append(TopoDS.Edge_s(m))
    made = job.build.route.edge_op(job.kind, out, found, job.value, job.api)
    hist.Merge(made.history)
    return Made(made.shape, hist), []


def _constructive(job: _Job, copy: Any, edges: list, _: Any) -> tuple[Made, list]:
    """S9: the material of each blend (``ocp.corners.tool``) cut out of the prefix in one boolean."""
    faces = corners.ancestors(copy, TopAbs_EDGE, TopAbs_FACE)
    try:
        tools = [corners.tool(copy, e, edges, job.kind, job.value, faces) for e in edges]
    except ValueError as why:
        raise _Skip(str(why)) from None
    made = job.build.route.boolean(copy, "cut", tools, job.api)
    return made, [(t, None) for t in tools]


#: H2 strategy builders by protocol name (H2_STRATEGIES): (job, prefix copy, its selected edges, param) -> (Made with
#: the history copy -> result, tools for labels); raise _Skip when the strategy does not apply.
STRATEGIES = {"limit_tolerance": _limit_tolerance, "unify_first": _unify_first, "constructive": _constructive,
              "fuzzy": _boolean}
