"""Python worker entry: ``python -I cad_engines/run.py <job_dir>``.

Reads ``<job_dir>/request.json``, runs the ops with the tool's route module (:class:`Build`; a request with an
``input`` edits that exact part, one without creates from nothing) and writes the artifacts plus
``<job_dir>/result.json`` (see protocol.py). Modes heal / diagnose / inspect are run by their own module
(:data:`MODE_MODULES`): ``heal.run_heal(request, build)`` on a :class:`Build` of the exact input, whose part then
goes through the same final rule, face labels and artifacts as an edit; ``diagnose.run_diagnose(request, shape,
tool)`` and ``inspect_simplecadapi.run_inspect(request, shape, job_dir)`` on the exact input as read (no part
written). The API launches this in its own process group and enforces time, memory and cancellation from outside;
this process never touches the database or the API's files. Mode modules never import this module (it runs as
``__main__``).
"""

from __future__ import annotations

import importlib
import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from OCP.BRep import BRep_Builder  # noqa: E402
from OCP.BRepTools import BRepTools_History  # noqa: E402
from OCP.TopAbs import TopAbs_COMPOUND  # noqa: E402
from OCP.TopoDS import TopoDS_Compound, TopoDS_Iterator  # noqa: E402

from cad_engines import history, occ_io, protocol, query  # noqa: E402
from cad_engines.ocp import Context, Made, commit, features  # noqa: E402
from cad_engines.ocp import made as _made  # noqa: E402  (the route contract's one unwrap)
from cad_engines.protocol import PlanError, fail  # noqa: E402

ROUTE_MODULES = {"build123d": "cad_engines.route_build123d", "cadquery": "cad_engines.route_cadquery",
                 "ocp": "cad_engines.route_ocp", "simplecadapi": "cad_engines.route_simplecadapi"}
#: The module that runs each mode other than create / edit (imported on use: inspect pulls in simplecadapi.inspect).
MODE_MODULES = {"heal": "cad_engines.heal", "diagnose": "cad_engines.diagnose",
                "inspect": "cad_engines.inspect_simplecadapi"}
#: Failures after which the body before the failing op is returned as the build prefix (R1 §5).
PREFIX_CATEGORIES = ("modeling_failed", "target_not_found")


class Build:
    """One job's ops on one route (README section 2), with the kernel's rules applied the same way on every route.

    Per op: the route's builder (``shape`` / ``combine`` / ``edge_op`` / ``feature``, each returning its body or a
    ``Made``), then COMMIT (``ocp.commit``: sliver drop and CLEAN after booleans, empty / invalid checks, ShapeFix,
    multiple-solids warning); SELECT / GROUP / require are the shared ``query``; a shape op's ``expect`` is the shared
    ``ocp.features.expect``. Keeps the named bodies, one trace entry per op, the warnings, each op's tools (geometric
    labels), the backoffs hole ops measured, and on a failing op whose body existed the ``prefix`` (that body).
    A heal job also keeps its report in ``heal`` (protocol HEAL, written by ``cad_engines.heal``). The ops named in
    ``steps`` get their protocol STEP record when COMMIT adopts them on body "part" (:meth:`_step`, written at once)."""

    def __init__(self, route, part=None, job_dir: Path | None = None, labels: list[dict] | None = None,
                 steps: list[str] | None = None):
        self.route, self.job_dir, self.ops = route, job_dir, []
        self.want, self.steps = set(steps or ()), []
        self.bodies = {} if part is None else {"part": route.body(part)}
        self.trace, self.warnings, self.tools, self.backoffs = [], [], {}, {}
        self.prefix: dict | None = None
        self.heal: dict | None = None
        self.tracker = route.labeller() if hasattr(route, "labeller") else None
        self._fonts: dict[tuple[str, str], Path] = {}
        if part is not None:  # the input's faces: origin F-00, source = input face index (both label methods) ...
            self.tools["F-00"] = {"shapes": [route.raw(self.bodies["part"])]}
            if labels is None:
                self._label("start", part, "F-00", sources=True)
            else:  # ... or a heal input's own labels (history; the geometric fallback still says F-00)
                self._label("seed", part, labels)

    def run(self, ops: list[dict]):
        """Run ``ops`` and return the raw OCP shape of body ``part``."""
        for o in ops:
            self.op(o)
        return self.route.raw(self.bodies["part"])

    def apply(self, o: dict, c: commit.Committed, api: list[str], t0: float, tools: list = (),
              edges: tuple | None = None, extra: dict | None = None) -> None:
        """Body ``part`` := ``c`` for op ``o`` whose shape was made outside the route builders and COMMITted by its
        caller (an H1 result, a reviewed H2 strategy result of its target op): the same face labels (through
        ``c.history``) and trace entry (``extra`` added) as :meth:`op` (``t0``: its ``time.perf_counter()`` start).
        ``tools``: (raw tool shape, sub-labels by face index or None) pairs; ``edges``: (raw edges, size) of a fillet /
        chamfer."""
        self.ops.append(o)
        self._trace(o, api, t0, {**(extra or {}), **self._adopt(o, "part", self.bodies["part"], c, list(tools),
                                                                edges=edges)})

    def _trace(self, o: dict, api: list[str], t0: float, extra: dict) -> None:
        self.trace.append({"op": o["id"], "kind": o["op"], "api": list(dict.fromkeys(api)),
                           "ms": round((time.perf_counter() - t0) * 1000, 3), **extra})

    def op(self, o: dict) -> None:
        """Run one plan op on its route (recorded in ``ops`` first: the prefix labels use the ops before it)."""
        self.ops.append(o)
        route, raw = self.route, self.route.raw
        t0, api, extra = time.perf_counter(), [], {}
        kind, name = o["op"], o.get("body", "part")
        before, phase = self.bodies.get(name), None
        try:
            if kind not in route.CAPABILITIES["ops"]:
                raise PlanError("unsupported", f"this tool does not build {kind!r}")
            if kind not in protocol.SURFACE_OPS and kind != "require":
                self._solid_bodies(before, self.bodies.get(o["tool_body"]) if kind == "boolean" else None)
            if kind in protocol.SURFACE_OPS:
                extra |= self._surface(o, name, before, api)
            elif kind in protocol.SHAPE_OPS:
                tool = _made(route.shape(o, api))
                if o.get("mode", "add") == "new" or before is None:
                    extra |= self._commit(o, name, None, tool, [(raw(tool.shape), tool.subs)], first=True)
                else:
                    if o.get("expect"):
                        features.expect(raw(before), raw(tool.shape), o["expect"])
                    try:
                        made = _made(route.combine(before, o["mode"], tool.shape, api), boolean=True)
                    except PlanError as e:  # a ModelSpec cut fails as the kernel's cut_failed, not boolean_failed
                        if e.code == "boolean_failed" and o.get("expect"):
                            e.code = protocol.EXPECT_FAILED.get(next(iter(o["expect"].values())), e.code)
                        raise
                    extra |= self._commit(o, name, before, made, [(raw(tool.shape), tool.subs)])
            elif kind == "boolean":
                other = self.bodies[o["tool_body"]] if o.get("keep_tool", False) else self.bodies.pop(o["tool_body"])
                made = _made(route.combine(before, o["mode"], other, api), boolean=True)
                extra |= self._commit(o, name, before, made, [(raw(other), None)])
            elif kind == "require":
                extra["matched"] = query.require(raw(before), o, api)
            elif kind in ("fillet", "chamfer"):
                phase = "selection"
                edges = _edges(raw(before), o["edges"])
                phase, size = "native_operation", float(o["r"] if kind == "fillet" else o["d"])
                made = _made(route.edge_op(kind, before, edges, size, api))
                phase, shape = "result_validation", raw(made.shape)
                if commit.keep_solids(shape) is None or not commit.valid(shape):
                    raise fail(f"{kind}_failed", f"{kind} produced an invalid solid; inspect selected edges, "
                                                 "neighboring blends and size")
                phase = "commit"
                extra |= self._commit(o, name, before, made, [], edges=(edges, size))
                extra["edges"] = len(edges)
            else:  # hole / pattern / text / shell
                made = _made(route.feature(o, before, self.context(), api))
                extra |= self._commit(o, name, before, made, [(t, None) for t in made.tools])
                if "backoffs" in made.extra:
                    self.backoffs[o["id"]] = made.extra["backoffs"]
        except PlanError as e:
            e.op = e.op or o["id"]
            if phase is not None:
                e.details = {"phase": phase, **(e.details or {})}  # a route's own phase wins
                if phase == "selection" and e.category == "target_not_found":
                    e.code = e.code or "no_edges_selected"
            self._failed(e.category, o, name, before)
            raise
        except Exception as e:
            if phase is not None:  # a fillet / chamfer library failure: the kernel's code, with the phase
                err = fail(f"{kind}_failed", f"{kind} failed ({type(e).__name__}: {e}); inspect selected edges, "
                                             "neighboring blends and size", {"phase": phase})
                err.op = o["id"]
                self._failed(err.category, o, name, before)
                raise err from e
            e.op_id = o["id"]
            self._failed("modeling_failed", o, name, before)
            raise
        self._trace(o, api, t0, extra)

    def _solid_bodies(self, *bodies) -> None:
        """A solid op (shape, feature, fillet / chamfer, boolean) needs solid bodies: on a body with a face outside
        every solid it is unsupported (needs_solid), never a boolean with loose faces (``query.body_kind``: at once for
        a solid)."""
        if any(b is not None and query.body_kind(self.route.raw(b)) == "surface" for b in bodies):
            raise PlanError("unsupported", "a surface body takes surface ops only: sew it with solidify, or thicken "
                                           "it, before solid ops", code="needs_solid")

    def _surface(self, o: dict, name: str, before, api: list[str]) -> dict:
        """A surface op (protocol "Surface ops"): a shape's faces as the new body, or joined to the body as one
        compound (mode add: no boolean, the body's faces keep their labels); an edit's new body. COMMIT as a surface
        body when the result is one."""
        made = _made(self.route.surface(o, before, api))
        if o["op"] not in protocol.SURFACE_SHAPES:
            return self._commit(o, name, before, made, [], surface=True)
        tools = [(self.route.raw(made.shape), made.subs)]
        if o.get("mode", "add") == "new" or before is None:
            return self._commit(o, name, None, made, tools, first=True, surface=True)
        joined = Made(_joined(self.route.raw(before), self.route.raw(made.shape)), BRepTools_History(),
                      extra=made.extra)
        return self._commit(o, name, before, joined, tools, surface=True)

    def _commit(self, o: dict, name: str, before, made, tools: list, first: bool = False,
                edges: tuple | None = None, surface: bool = False) -> dict:
        """COMMIT ``made`` as body ``name`` (``surface``: a surface op's result); returns the trace extras."""
        raw = self.route.raw(made.shape)
        c = commit.commit(raw, made.history, boolean=made.boolean and not first, surface=surface)
        extra = {**made.extra, **self._adopt(o, name, before, c, tools, first, edges)}
        if c.shape is raw:  # unchanged by COMMIT: keep the route's own body
            self.bodies[name] = made.shape
        return extra

    def _adopt(self, o: dict, name: str, before, c: commit.Committed, tools: list, first: bool = False,
               edges: tuple | None = None) -> dict:
        """Body ``name`` := the COMMITted ``c`` of op ``o``: its warnings, tools and face labels; returns COMMIT's
        trace extras. Face labels never break a build."""
        self.warnings += [{"op": o["id"], **w} for w in c.warnings]
        self.bodies[name] = self.route.body(c.shape)
        self.tools[o["id"]] = {"edges": edges[0], "size": edges[1]} if edges else {"shapes": [t for t, _ in tools]}
        # A first body is labelled from the faces its sub-labels index (c.made), then carried over a ShapeFix repair.
        self._label("step", o["id"], None if first else self.route.raw(before), tools, c.made, c.history, c.shape)
        if o["id"] in self.want and name == "part":
            self._step(o["id"], None if first or before is None else self.route.raw(before), c.shape,
                       [t for t, _ in tools])
        return {"fixed": True} if c.fixed else {}

    def _step(self, oid: str, before, after, tools: list) -> None:
        """The STEP record of op ``oid``: ``step-<op>.{before,after,tools}.brep`` in the job folder (tools: one
        compound, in order), written now so no shape is kept."""
        def file(shape, part: str) -> dict:
            art = occ_io.write(shape, self.job_dir, ["brep"], stem=f"step-{oid}.{part}")[0]
            return {k: art[k] for k in ("path", "sha256", "bytes")}

        compound = None
        if tools:
            compound, builder = TopoDS_Compound(), BRep_Builder()
            builder.MakeCompound(compound)
            for t in tools:
                builder.Add(compound, t)
        self.steps.append({"op": oid, "before": None if before is None else file(before, "before"),
                           "after": file(after, "after"), "tools": None if compound is None else file(compound, "tools")})

    def _label(self, method: str, *args, **kwargs) -> None:
        if self.tracker is None:
            return
        try:
            getattr(self.tracker, method)(*args, **kwargs)
        except Exception as exc:  # labels are evidence, not geometry: drop them, keep building
            self.tracker = None
            self.warnings.append({"op": None, "code": "face_labels_lost", "details": {"message": f"{type(exc).__name__}: {exc}"}})

    def faces(self, shape, written, copier, ops: list[dict] | None = None) -> dict | None:
        """The result's ``faces`` field: labels of ``written`` (``shape`` after ``occ_io.writable_copy``) as made by
        ``ops`` (default: every op run)."""
        try:
            if self.tracker is not None:
                labels, method = self.tracker.labels(shape, copier), self.tracker.method
            else:
                labels, method = history.label_geometric(written, self.ops if ops is None else ops, self.tools), "geometric"
        except Exception as exc:
            self.warnings.append({"op": None, "code": "face_labels_lost", "details": {"message": f"{type(exc).__name__}: {exc}"}})
            return None
        return None if labels is None else {"method": method, "labels": labels}

    def _failed(self, category: str, o: dict, name: str, before) -> None:
        if category in PREFIX_CATEGORIES and before is not None:
            self.prefix = {"op": o["id"], "body": name, "shape": self.route.raw(before)}

    def context(self) -> Context:
        return Context(job_dir=self.job_dir, backoffs=self.backoffs, font=self.font,
                       shape=lambda s, api: self.route.raw(_made(self.route.shape(s, api)).shape))

    def font(self, o: dict) -> Path:
        """The job folder's font file of a text op, checked against its SHA-256 (once per file and hash)."""
        f = o["font"]
        path = Path(self.job_dir or ".") / f["path"]
        if (str(path), f["sha256"]) not in self._fonts:
            if not path.is_file() or occ_io.sha256(path) != f["sha256"]:
                raise fail("font_hash_mismatch", f"font {f['path']} is missing or does not match its SHA-256")
            self._fonts[(str(path), f["sha256"])] = path
        return path


def _joined(*shapes):
    """One compound of ``shapes`` (a compound contributes its children: no nesting); each sub-shape kept as is."""
    out, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(out)
    for s in shapes:
        if s.ShapeType() != TopAbs_COMPOUND:
            builder.Add(out, s)
            continue
        it = TopoDS_Iterator(s)
        while it.More():
            builder.Add(out, it.Value())
            it.Next()
    return out


def _edges(shape, sel: dict) -> list:
    """SELECT (``query.select``) or GROUP (``query.group``) on the body before the op."""
    return query.selected(shape, sel)


def _read(job_dir: Path, ref: dict):
    """The exact shape of a job file a REF names (any topology), checked against its SHA-256."""
    src = job_dir / ref["path"]
    if not src.is_file() or occ_io.sha256(src) != ref["sha256"]:
        raise PlanError("invalid_request", f"{ref['path']} does not match its declared SHA-256")
    return occ_io.read_brep(src) if ref["format"] == "brep" else occ_io.read_step(src)


def _labelled(shape, labels: list[dict] | None):
    """``shape`` once ``labels`` (heal / diagnose) name exactly its faces."""
    if labels is not None and len(labels) != len(history.faces_of(shape)):
        raise PlanError("invalid_request", f"labels name {len(labels)} faces, the input has "
                                           f"{len(history.faces_of(shape))}")
    return shape


def _read_input(job_dir: Path, inp: dict, caps: dict) -> tuple:
    """The edit input: its exact one solid, (``prepare: "base"``) the prepared base, or (``body_kind: "surface"``, a
    tool whose CAPABILITIES ``inputs`` list "surface") the surface body as read; plus warnings. Only the request says
    an input is a surface: faces beside a solid never do."""
    shape = _read(job_dir, inp)
    if inp.get("prepare") == "base":
        shape, warnings = commit.prepare_base(shape)
        return shape, [{"op": "F-00", **w} for w in warnings]
    if inp.get("body_kind") == "surface":
        if "surface" not in caps.get("inputs", []):
            raise PlanError("unsupported", "this tool does not edit a surface body (faces or shells)")
        return shape, []
    solids = commit.solids(shape)
    if len(solids) != 1:
        raise PlanError("invalid_request", f"the input holds {len(solids)} solids, not one")
    return solids[0], []


def _prefix(build: Build, job_dir: Path) -> dict:
    p = build.prefix
    art = occ_io.write(p["shape"], job_dir, ["brep"], stem="prefix")[0]
    labels = build.faces(p["shape"], p["shape"], None, build.ops[:-1])  # the ops before the failing one
    return {"op": p["op"], "body": p["body"], "path": art["path"], "sha256": art["sha256"], "bytes": art["bytes"],
            "faces": labels["labels"] if labels else None}


def _renders(job_dir: Path, inspect: dict) -> list[dict]:
    """The render files ``run_inspect`` wrote, hashed: each render gets its sha256 / bytes and is an artifact."""
    out = []
    for r in inspect.get("renders") or []:
        path = job_dir / r["path"]
        r.update(sha256=occ_io.sha256(path), bytes=path.stat().st_size)
        out.append({"format": "png", "path": r["path"], "sha256": r["sha256"], "bytes": r["bytes"]})
    return out


def main(job_dir: Path) -> int:
    req, build = {}, None
    result = {"protocol": protocol.PROTOCOL, "mode": None, "ok": False, "runtime": None, "artifacts": [], "trace": [],
              "measured": None, "error": None, "warnings": [], "faces": None, "prefix": None, "steps": None,
              "heal": None, "findings": None, "inspect": None, "body_kind": None}
    try:
        req = json.loads((job_dir / "request.json").read_text())
        result.update(job_id=req.get("job_id"), tool=req.get("tool"))
        protocol.validate_request(req)
        mod = importlib.import_module(ROUTE_MODULES[req["tool"]])
        result["mode"] = mode = protocol.request_mode(req)
        if mode not in mod.CAPABILITIES["modes"]:
            raise PlanError("unsupported", f"{req['tool']} has no {mode} mode", code="unsupported_tool_mode")
        runner = importlib.import_module(MODE_MODULES[mode]) if mode in MODE_MODULES else None
        if mode == "diagnose":
            focus_tool = req["focus"].get("tool")
            result["findings"] = runner.run_diagnose(req, _labelled(_read(job_dir, req["input"]), req.get("labels")),
                                                     _read(job_dir, focus_tool) if focus_tool else None)
        elif mode == "inspect":
            result["inspect"] = runner.run_inspect(req, _read(job_dir, req["input"]), job_dir)
            result["artifacts"] = _renders(job_dir, result["inspect"])
        else:
            if mode == "heal":
                part, warnings = _labelled(_read(job_dir, req["input"]), req.get("labels")), []
            else:
                part, warnings = (_read_input(job_dir, req["input"], mod.CAPABILITIES) if req.get("input") is not None
                                  else (None, []))
            build = Build(mod, part, job_dir, labels=req.get("labels") if mode == "heal" else None,
                          steps=req.get("steps"))
            build.warnings += warnings
            shape = runner.run_heal(req, build) if mode == "heal" else build.run(req["ops"])
            written, copier = occ_io.writable_copy(shape)
            result["measured"] = m = occ_io.measure(written)  # judged before anything is written
            kind = protocol.requested_kind(req["ops"], (req.get("input") or {}).get("body_kind", "solid"))
            if kind == "surface":  # faces / shells (with any solids): valid, never judged as one solid
                if m["body_kind"] != "surface" or not m["valid"]:
                    raise fail("invalid_surface", f"result is not a valid surface: {m}", category="invalid_result")
            elif m["solids"] > 1:
                raise fail("multiple_solids", f"the part has {m['solids']} separate solids", {"solids": m["solids"]})
            elif m["solids"] != 1 or not m["valid"] or m["body_kind"] != "solid":
                raise fail("invalid_solid", f"result is not one valid solid: {m}", category="invalid_result")
            result["body_kind"] = kind
            result["faces"] = build.faces(shape, written, copier)
            result["artifacts"] = occ_io.write(written, job_dir, req["outputs"])
        result["ok"] = True
    except PlanError as e:
        result["error"] = {"category": e.category, "op": e.op, "code": e.code, "message": str(e), "details": e.details}
        if e.__cause__ is not None:
            result["error"]["traceback"] = "".join(traceback.format_exception(e.__cause__, limit=6))
    except Exception as e:
        result["error"] = {"category": "modeling_failed", "op": getattr(e, "op_id", None), "code": None,
                           "message": f"{type(e).__name__}: {e}", "details": None,
                           "traceback": traceback.format_exc(limit=6)}
    finally:
        if build is not None:
            result["trace"], result["warnings"], result["heal"] = build.trace, build.warnings, build.heal
            result["steps"] = build.steps if build.want else None
            if build.prefix is not None and not result["ok"]:
                try:
                    result["prefix"] = _prefix(build, job_dir)
                except Exception as exc:  # the prefix is evidence: a failure to write it never hides the error
                    result["warnings"].append({"op": build.prefix["op"], "code": "prefix_failed",
                                               "details": {"message": f"{type(exc).__name__}: {exc}"}})
        try:
            protocol.validate_result(result)
        except PlanError as e:  # a malformed heal / findings / inspect section is this worker's own bug
            result.update(ok=False, error={"category": e.category, "op": None, "code": None, "message": str(e),
                                           "details": None})
        from cad_engines import probe

        result["runtime"] = probe.runtime(req.get("tool", "?"))
        tmp = job_dir / "result.json.tmp"
        tmp.write_text(json.dumps(result, sort_keys=True))
        tmp.replace(job_dir / "result.json")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
