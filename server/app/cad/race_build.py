"""Worker race -> ``BuildResult`` (native OCP kernel design §6.4-§6.5; child ``11-04-worker-first-generation``).

:func:`to_build_result` turns one race of the create plan of ``spec`` into the :class:`app.cad.results.BuildResult`
that the LLM repair loop (the ``build(spec)`` feedback) and the save path already consume. Nothing is built here:
the geometry is a worker's exact BREP, read and measured API-side with the native OCP helpers (:mod:`app.cad.occ`).

The result describes one candidate: ``choice`` when it is an ``ok`` attempt (the review's winner, else its best useful
candidate; ``artifacts["brep"]``, ``result["faces"]``, ``result["trace"]`` are read). Otherwise the result describes
the failure, as the in-process kernel did: errors per failing op and the last good state (the
``prefix`` BREP of the failing op on the first failed attempt, ``ocp`` first). A lowering problem stops before any
worker runs: ``choice`` may then be an attempt that built the ops before the problem (its geometry is the last good
state); without one the result has no geometry.

| Field | Source |
| --- | --- |
| ``ok`` | no plan problem, and ``choice`` is an ``ok`` attempt with a valid solid that exports (a spec that asks for a surface, ``surface_body_check.spec_body_kind``: a valid shape of faces / open shells; a spec with a base and no op to build: the base itself, prepared here as the worker prepares an input, labelled ``F-00``) |
| ``errors`` | the first plan problem; else failed attempts merged by op (``ocp`` first), worded as the kernel words them (:func:`_kernel_message`), and the tools listed when they disagree. Fillet / chamfer: ``edge-op-failure/1`` (+ ``native-fillet-fault/1``) measured on the attempt's ``prefix``. Body booleans: ``boolean-failure/1`` on the ``prefix`` (:mod:`app.cad.boolean_diagnostics`), its ``tool`` / ``raw`` from a diagnosis of that prefix when one ran. Last, one ``diagnosis`` error: the server's feature repair (H2) outcome and the bounded diagnosis block |
| ``warnings`` | plan warnings (``font_substituted``, ``max_count_ignored``), the attempt's worker warnings, ``target_suppressed`` |
| ``metrics`` | ``occ.props.compute_metrics`` of the described BREP |
| ``features`` / ``holes`` | the spec walked in op order (status from the attempt's trace, failing op, suppression; summaries :func:`op_summary`; a pattern's ``instances``: the copies + target its trace entry says the worker executed, never the layout — a suppressed op or explicit copies claim no pattern); hole records are analytic from the hole ops |
| ``detected_holes``, ``source_colors`` | the imported base (``F-00`` state): ``occ.io.import_step_solid``, ``occ.features.detect_holes``, the file's colors |
| ``face_regions`` | ``face_regions.face_map`` of the BREP with the worker's face labels (base faces: source index -> source color group) |
| ``artifacts`` | ``occ.io.export_artifacts`` of the BREP (the STEP / GLB / mesh_json writers and settings) |
| ``kernel_version`` / ``build_key`` | :data:`KERNEL_VERSION`; :func:`race_build_key` (spec + kernel version + frozen tool policy) |
| ``shape`` | the BREP's ``TopoDS`` shape (``checked_step``, drawings) |
| ``body_kind`` | what the spec asks for (``surface_body_check.spec_body_kind``), never read from the shape: the worker judged its result by the same kind (``protocol.requested_kind``) |
| ``build_prefix`` | ``capture_build_prefix=True`` and a failed edge op: the receipt of the attempt's ``prefix`` (``build_prefix_evidence``) |
| ``trace`` | an ``ok`` result: one :class:`app.cad.results.OpTrace` per W3 op (``feature_checks.feature_ops``) from the attempt's per-op STEP records (``Attempt.steps``: body before / after, tool solids) with the op's ``info`` from the spec and its plan op (a pattern: its target's tool solids too, from the target's record); empty when any W3 op has no record (every W3 kind is then ``unknown``, never a pass) |

Specs are in millimetres (the plan's ``units`` scaling is not applied to the analytic records). Failures and features
are worded as the retired in-process kernel worded them (the LLM loop's feedback did not change with the switch):
:func:`op_summary` per op, :func:`_kernel_message` per failure. :func:`describe` measures and exports one exact shape
alone (a modify request's final state: metrics, face map without labels, artifacts). :func:`base_attempt` is the race's
candidate of a plan with an imported base and no op for a worker: the base itself, as a worker attempt without a job.
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterable

import OCP

from OCP.TopoDS import TopoDS_Iterator

from cad_engines import query
from cad_engines.protocol import PROTOCOL, PlanError

from . import boolean_diagnostics
from . import datums as dt
from .build_prefix import bind_build_prefix_failure, capture_build_prefix
from .edge_diagnostics import prefix_edge_failure
from .face_regions import face_map, face_props, faces_of, match_faces, shape_key
from .occ import features as occ_features
from .occ import io as occ_io
from .occ import props as occ_props
from .occ import topo as occ_topo
from .ops import (
    BODY_TYPES,
    BentPlateOp,
    BoxOp,
    ChamferOp,
    CoilOp,
    CutOp,
    CylinderOp,
    ExtrudeOp,
    FilletOp,
    HoleOp,
    LoftOp,
    PatternOp,
    RevolveOp,
    ShellOp,
    SpaceSweepOp,
    SweepOp,
    TextOp,
    TransformOp,
    build_key,
    canonical_json,
    hole_entry,
    hole_positions,
    hole_world_frame,
)
from .results import BuildArtifacts, BuildResult, FeatureRecord, HoleRecord, Issue, OpTrace
from .surface_body_check import spec_body_kind


def _short(v: str, parts: int = 3) -> str:
    return ".".join(str(v).split(".")[:parts])


#: ``ocp-7.9.3/cad-engine-3``: the API's OCP and the worker protocol that made the geometry.
KERNEL_VERSION = f"ocp-{_short(OCP.__version__)}/cad-engine-{PROTOCOL.rsplit('/', 1)[-1]}"
#: Lowering problem codes -> the kernel's codes for the same failure.
PROBLEM_CODES = {"transform_target": "invalid_transform_target", "pattern_target": "invalid_pattern_target",
                 "base_step": "base_missing"}
_DESIGN = ("target_not_found", "modeling_failed")
_WARNING_TEXT = {"solid_fixed": "result was repaired by ShapeFix", "base_fixed": "imported solid was repaired by ShapeFix",
                 "base_invalid": "imported solid fails the validity check",
                 "surface_fixed": "surface result was repaired by ShapeFix (shell / face fixes)"}


def race_build_key(spec: Any, policy: Any) -> str:
    """``build_key(spec, KERNEL_VERSION)`` bound to the frozen tool policy (``ToolPolicy`` or its snapshot dict): the
    race members, and so the result, depend on it."""
    p = policy.frozen() if hasattr(policy, "frozen") else dict(policy)
    tools = {"preferred_tool": p.get("preferred_tool") or "auto", "allowed_tools": list(p.get("allowed_tools") or [])}
    data = {"build_key": build_key(spec, KERNEL_VERSION), "tools": tools}
    return hashlib.sha256(canonical_json(data).encode()).hexdigest()


def to_build_result(spec: Any, plan: Any, choice: Any, attempts: Iterable[Any], *, policy: Any,
                    base_step: bytes | None = None, capture_build_prefix: bool = False,
                    diagnosis: dict[str, Any] | None = None, repair: str | None = None,
                    tolerance: float | None = None, angular_tolerance: float = 0.2) -> BuildResult:
    """The ``BuildResult`` of one race (module doc). ``plan``: ``engine_plan.lower(spec, ...)``; ``choice``: the
    ``engine_runner.Attempt`` the result describes (the winner, else the best useful candidate), None when no candidate
    is usable; ``attempts``: every attempt of the race; ``policy``: the frozen tool policy; ``base_step``: the imported
    base's bytes of a spec with a base; ``capture_build_prefix``: keep the failed edge op's prefix receipt
    (source-diagnostics flow); ``diagnosis``: the bounded ``diagnosis/1`` report of the failing op's prefix (its
    boolean finding completes ``boolean-failure/1``) and ``repair``: what the server's feature repair (H2) of that op
    said; a failed result ends with one ``diagnosis`` error carrying both for the LLM (design §6.5);
    ``tolerance`` / ``angular_tolerance``: mesh / GLB tessellation (default ``cad_tolerance``)."""
    from . import diagnosis as dg

    attempts = sorted(attempts, key=lambda a: a.tool != "ocp")  # stable: ocp first, then the race's order
    ops = {op.id: op for op in spec.ops}
    plan_ops = {o["id"]: o for o in plan.ops}
    base = _base(spec, base_step)
    issues: list[Issue] = [base["problem"]] if base.get("problem") else []
    if not issues and plan.problems:
        issues = [_problem_issue(spec, plan.problems[0])]
    source = choice if choice is not None and choice.status == "ok" else None
    brep, labels, receipt = None, None, None
    if source is not None:
        if not source.artifacts.get("brep"):
            raise ValueError("the chosen attempt has no BREP artifact (race members output brep + step)")
        brep, labels = source.artifacts["brep"], (_result(source).get("faces") or {}).get("labels")
    if not issues and source is None:
        if any(a.status == "ok" for a in attempts):
            raise ValueError("members built but no choice was given: pass the winner or the best useful candidate")
        issues, primary, receipt = _attempt_issues(spec, plan_ops, attempts, capture_build_prefix,
                                                   (diagnosis or {}).get("findings"))
        if primary is not None and primary.prefix:
            source, brep, labels = primary, primary.prefix, (_result(primary).get("prefix") or {}).get("faces")
        elif primary is not None:  # the trace of the attempt that failed says how far it got, without geometry
            source = primary
    if not issues and source is None and not plan.ops and "shape" in base:  # a base and no op: the base itself
        base_only = _prepared(base)
    else:
        base_only = None
    if not issues and source is None and base_only is None:
        issues = [Issue(op_id=None, code="empty_result", message="no geometry: there is no base and no active body op")]
    failed_op = issues[0].op_id if issues else None
    trace = {t.get("op"): t for t in _result(source).get("trace") or []} if source is not None else {}
    features = _features(spec, ops, plan_ops, trace, failed_op, issues[0].message if issues else "", base)
    status = {f.op_id: f.status for f in features}
    warnings = _warnings(spec, plan, source, status, base)
    holes = [h for op in spec.ops if status.get(op.id) == "ok" for h in _holes(op, ops)]

    shape, kind = occ_io.read_brep_bytes(brep) if brep else base_only, spec_body_kind(spec)
    if base_only is not None:  # its faces, as the worker labels an input: F-00 + their index in the base
        labels = [{"origin": "F-00", "source": i, "sub": None} for i in range(len(faces_of(base_only)))]
    metrics, artifacts, face_regions = None, BuildArtifacts(), None
    if shape is not None:
        metrics, face_regions, artifacts, failed = _geometry(shape, spec, labels, base.get("groups"), warnings,
                                                             tolerance, angular_tolerance)
        if not issues and not metrics.valid:
            last = next((op.id for op in reversed(spec.ops) if not op.suppressed), "F-00")
            issues.append(_invalid(kind, last, "final"))
        issues += failed
    ok = not issues
    said = [repair] if repair else []
    if diagnosis is not None and diagnosis["findings"]:
        said.append(dg.llm_block(diagnosis))
    if not ok and said:  # the server's own analysis of this failure, after the per-op errors
        issues.append(Issue(op_id=None, code="diagnosis", message="\n".join(said)))
    result = BuildResult(ok=ok, build_key=race_build_key(spec, policy), kernel_version=KERNEL_VERSION, errors=issues,
                         warnings=warnings, metrics=metrics, features=features, holes=holes,
                         detected_holes=base.get("detected", []), artifacts=artifacts, face_regions=face_regions,
                         source_colors=base.get("source_colors"), body_kind=kind)
    result._shape = shape
    result._trace = _trace(spec, plan_ops, source.steps if source is not None else {}) if ok else []
    result._build_prefix = None if ok else receipt
    return result


def describe(shape: Any, spec: Any, *, tolerance: float | None = None, angular_tolerance: float = 0.2) -> BuildResult:
    """``shape`` (an exact TopoDS shape that realizes ``spec``) measured and exported alone, as :func:`to_build_result`
    describes a candidate's BREP: ``ok`` when it is valid and exports; metrics, a face map without labels, artifacts
    and ``shape``. No op records: the caller takes those from the build that made the geometry."""
    metrics, face_regions, artifacts, issues = _geometry(shape, spec, None, None, [], tolerance, angular_tolerance)
    kind = spec_body_kind(spec)
    if not metrics.valid:
        issues.insert(0, _invalid(kind, None, "the"))
    result = BuildResult(ok=not issues, build_key=build_key(spec, KERNEL_VERSION), kernel_version=KERNEL_VERSION,
                         errors=issues, metrics=metrics, artifacts=artifacts, face_regions=face_regions,
                         body_kind=kind)
    result._shape = shape
    return result


def _invalid(kind: str, op_id: str | None, which: str) -> Issue:
    """A geometry that fails ``BRepCheck``: ``invalid_solid``, or ``invalid_surface`` for a spec that asks for a surface
    (a valid zero-volume face is never an invalid solid; task 11-05-surface-body-lifecycle)."""
    return Issue(op_id=op_id, code=f"invalid_{kind}", message=f"{which} {kind} fails the validity check")


def _geometry(shape: Any, spec: Any, labels: list[dict] | None, groups: list[int | None] | None,
              warnings: list[Issue], tolerance: float | None,
              angular_tolerance: float) -> tuple[Any, dict[str, Any] | None, BuildArtifacts, list[Issue]]:
    """Metrics, face map and artifacts of ``shape``, and ``export_failed`` when the export raised."""
    from ..config import get_settings

    metrics, artifacts, failed = occ_props.compute_metrics(shape), BuildArtifacts(), []
    props = [face_props(f) for f in faces_of(shape)]
    face_regions = _face_map(shape, spec, labels, groups, props, warnings)
    try:
        artifacts = occ_io.export_artifacts(shape, get_settings().cad_tolerance if tolerance is None else tolerance,
                                            angular_tolerance, props)
    except Exception as exc:
        failed.append(Issue(op_id=None, code="export_failed", message=f"{type(exc).__name__}: {exc}"))
    return metrics, face_regions, artifacts, failed


# --------------------------------------------------------------------------- #
# Per-op records of the W3 ops
# --------------------------------------------------------------------------- #


def _trace(spec: Any, plan_ops: dict[str, dict], steps: dict[str, dict[str, bytes | None]]) -> list[OpTrace]:
    """One :class:`OpTrace` per W3 op from the worker's per-op STEP records, all or none (a W3 op without a record
    leaves every W3 kind unchecked rather than one op silently unchecked)."""
    from .feature_checks import feature_ops, w3_kind

    ops = {op.id: op for op in spec.ops}
    ids = [i for i in feature_ops(spec) if w3_kind(ops[i])]  # a pattern's target alone gives its tools
    if not all(i in steps for i in ids):
        return []
    out = []
    for i in ids:
        s = steps[i]
        before = occ_io.read_brep_bytes(s["before"]) if s["before"] else None
        info = _info(ops[i], plan_ops.get(i) or {}, before)
        if isinstance(ops[i], PatternOp):  # the target's own tool solids: what the spec's matrices place
            info["base_tools"] = _tools(steps.get(ops[i].target) or {})
        out.append(OpTrace(ops[i], before, occ_io.read_brep_bytes(s["after"]), _tools(s), info))
    return out


def _tools(record: dict[str, bytes | None]) -> list[Any]:
    """The tool solids of a worker per-op record (none when it has no tools or there is no record)."""
    return _children(occ_io.read_brep_bytes(record["tools"])) if record.get("tools") else []


def _children(compound: Any) -> list[Any]:
    """The shapes a compound holds, in order (not opened further)."""
    out, it = [], TopoDS_Iterator(compound)
    while it.More():
        out.append(occ_topo.downcast(it.Value()))
        it.Next()
    return out


def _info(op: Any, plan_op: dict, before: Any) -> dict[str, Any]:
    """What the feature check reads besides the shapes: a through cut's ``length`` (its plan prism less the backoff),
    a shell's ``open_faces`` / ``face_walls`` (faces of the body before it, chosen by the worker's own rule
    ``query.outermost_planar``), a pattern's ``matrices`` (copies 1 .. n-1) and target ``mode`` (:func:`_trace` adds
    its ``base_tools``: the tool solids of the target's own record)."""
    from .engine_plan import HOLE_BACKOFF

    if isinstance(op, CutOp):
        return {"length": float(plan_op["height"]) - HOLE_BACKOFF}
    if isinstance(op, ShellOp):
        return {"open_faces": [f for d in op.open_faces for f in query.outermost_planar(before, d)],
                "face_walls": [(query.outermost_planar(before, ft.normal), ft.thickness) for ft in op.face_thickness or []]}
    if isinstance(op, PatternOp):
        return {"matrices": dt.pattern_matrices(op.layout), "mode": "subtract" if plan_op.get("mode") == "cut" else "add"}
    return {}


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


def _result(a: Any) -> dict[str, Any]:
    return (getattr(a, "result", None) or {}) if a is not None else {}


def _design(error: dict[str, Any] | None) -> bool:
    """A failure of the design itself (what the LLM fixes), not of a tool or the environment."""
    e = error or {}
    return e.get("category") in _DESIGN or (e.get("category") == "invalid_result" and bool(e.get("code")))


def _code(a: Any) -> str:
    e = a.error or {}
    return (e.get("code") or "internal_error") if _design(e) else (e.get("code") or e.get("category") or a.status)


def _attempt_issues(spec: Any, plan_ops: dict[str, dict], attempts: list[Any], capture: bool,
                    findings: list[dict[str, Any]] | None = None) -> tuple[list[Issue], Any, Any]:
    """Failed attempts -> one Issue per failing op (design failures first, then ``unsupported``, then the rest), the
    attempt of the first Issue and its build-prefix receipt. ``findings``: a diagnosis of the failing op's prefix."""
    failed = [a for a in attempts if a.status != "ok"]
    pool = ([a for a in failed if _design(a.error)]
            or [a for a in failed if (a.error or {}).get("category") == "unsupported"] or failed)
    if not pool:
        return [], None, None
    by_op: dict[Any, Any] = {}
    for a in pool:
        by_op.setdefault((a.error or {}).get("op"), a)
    issues, receipt = [], None
    for a in by_op.values():
        issue, r = _attempt_issue(spec, plan_ops, a, capture and not issues, findings)
        issues.append(issue)
        receipt = receipt or r
    told = [(a.tool, (a.error or {}).get("op"), _code(a)) for a in failed]
    if len({(op, code) for _, op, code in told}) > 1:
        issues[0].message += " [tools: " + "; ".join(f"{t}: {op} {c}" if op else f"{t}: {c}" for t, op, c in told) + "]"
    return issues, pool[0], receipt


def _attempt_issue(spec: Any, plan_ops: dict[str, dict], a: Any, capture: bool,
                   findings: list[dict[str, Any]] | None = None) -> tuple[Issue, Any]:
    e, code = a.error or {}, _code(a)
    op = next((o for o in spec.ops if o.id == e.get("op")), None)
    details, receipt, edges = e.get("details"), None, None
    if op is not None and a.prefix and _design(e):
        prefix = occ_io.read_brep_bytes(a.prefix)
        last = _last_committed(spec, op.id)
        if op.type in ("fillet", "chamfer"):
            phase = (details or {}).get("phase") or "selection"
            edges = [] if phase == "selection" else _selected(prefix, (plan_ops.get(op.id) or {}).get("edges") or {})
            labels = _labels(prefix, (_result(a).get("prefix") or {}).get("faces"))
            details = prefix_edge_failure(prefix, edges, op, last, phase, labels, spec,
                                          faults=(details or {}).get("faults"))
            if capture:
                receipt = bind_build_prefix_failure(capture_build_prefix(spec, op, prefix, last), error_code=code,
                                                    phase=phase)
        elif op.type in BODY_TYPES and code in boolean_diagnostics.PHASES:
            details = boolean_diagnostics.from_prefix(op, code, prefix, last, _tool_frame(spec, op))
            details = details and boolean_diagnostics.with_finding(details, findings)
    message = _kernel_message(spec, op, code, details, e.get("message") or code, edges) if op is not None else (
        e.get("message") or code)
    return Issue(op_id=e.get("op"), code=code, message=message, details=details), receipt


def _problem_issue(spec: Any, problem: dict[str, Any]) -> Issue:
    """The first lowering problem as the kernel reports that op's failure: its own ``details`` (an unsupported font:
    the requested font, why, the fonts tried), a missing datum with its ``ref`` and the ``available`` datums."""
    code, details = PROBLEM_CODES.get(problem["code"], problem["code"]), problem.get("details")
    op = next((o for o in spec.ops if o.id == problem.get("op")), None)
    if code == "datum_missing" and op is not None:
        try:
            _frame(spec, op)
        except dt.DatumError as exc:
            details = {"ref": exc.ref, "available": exc.available[:40]}
    message = problem.get("detail") or code
    return Issue(op_id=problem.get("op"), code=code, details=details,
                 message=_kernel_message(spec, op, code, details, message, None) if op is not None else message)


def _selected(prefix: Any, sel: dict[str, Any]) -> list[Any]:
    """The edges a worker selects on ``prefix`` for a fillet / chamfer (``run._edges``: GROUP or SELECT)."""
    try:
        return query.group(prefix, sel) if "group" in sel else query.select(prefix, sel)
    except PlanError:
        return []


def _kernel_message(spec: Any, op: Any, code: str, details: Any, message: str, edges: list[Any] | None) -> str:
    """The failure worded as the in-process kernel worded it for ``op`` where that wording is a function of the op and
    the failure's details; the worker's own message otherwise."""
    d = details if isinstance(details, dict) else {}
    try:
        if code == "hole_missed" and isinstance(op, HoleOp) and d.get("missed_instances") is not None:
            return _missed_text(op, hole_positions(op), list(d["missed_instances"]))
        if code == "pattern_instance_missed" and d.get("instances"):
            missed = list(d.get("missed_instances") or [])
            listed = ", ".join(str(i) for i in missed[:12]) + (", …" if len(missed) > 12 else "")
            return (f"{len(missed)} of {d['instances'] - 1} pattern copies change nothing (instances {listed}; instance 0 "
                    f"is {op.target} itself): check direction, spacing / axis and count")
        if code == "cut_missed" and op.type == "cut":
            return (f"the cut at {_fmt_vec(_frame(spec, op).origin)} removes no material; it enters at the plane "
                    "and goes against its normal — check plane, offset and at")
        if code == "empty_result":
            return {"hole": "the hole removes all material", "cut": "the cut removes all material",
                    "pattern": "the pattern leaves no material", "text": "the engraved text removes all material"}.get(
                op.type, f"{op.mode} leaves no material" if op.type in BODY_TYPES else message)
        if code == "invalid_profile" and getattr(getattr(op, "profile", None), "kind", "sketch") != "sketch":
            return f"{op.profile.kind} profile does not form one valid region (self-intersecting?)"
        if code == "no_edges_selected" and op.type in ("fillet", "chamfer"):
            return f"edge selector {op.edges.group!r} matched no edges"
        if code == f"{op.type}_failed" and d.get("phase") == "native_operation" and edges:
            size = op.radius if op.type == "fillet" else op.distance
            return (f"{op.type} of {_fmt(size)} mm on {len(edges)} edge(s) failed; inspect selected edges, neighboring "
                    "blends and size")
    except Exception:  # the worker's message stays when the kernel's cannot be formed
        pass
    return message


def _known(spec: Any, op: Any) -> dict[str, Any] | None:
    return dt.op_datums(spec, upto=op.id) if isinstance(getattr(op, "plane", None), dt.DatumRef) else None


def _frame(spec: Any, op: Any) -> Any:
    """The frame the kernel places an op's profile / tool on (raises ``datums.DatumError`` for a missing datum, as the
    kernel does); None for an op without one (box, cylinder, hole, edge ops)."""
    known = _known(spec, op)
    if op.type in ("extrude", "cut"):
        return dt.placed_frame(op.plane, op.offset, op.at, op.rotate_profile, known)
    if op.type in ("bent_plate", "text"):
        return dt.placed_frame(op.plane, op.offset, op.at, op.rotation if op.type == "text" else 0.0, known)
    if op.type in ("revolve", "coil"):
        return op.frame()
    if op.type == "sweep":
        return dt.sweep_frames(op, known)[0]
    if op.type == "loft":
        return op.layout().sections[0].frame
    if op.type == "space_sweep":
        return op.law().frame_at(0.0)
    return None


def _tool_frame(spec: Any, op: Any) -> Any:
    """:func:`_frame`, None when it cannot be placed (diagnostics never raise)."""
    try:
        return _frame(spec, op)
    except Exception:
        return None


def _last_committed(spec: Any, op_id: str) -> str | None:
    """The last op the kernel would have committed before ``op_id`` (``OpTrace`` order), ``F-00`` for a base."""
    by_id = {op.id: op for op in spec.ops}
    last = "F-00" if spec.base is not None else None
    for op in spec.ops:
        if op.id == op_id:
            break
        if _no_effect(op, by_id) is None:
            last = op.id
    return last


# --------------------------------------------------------------------------- #
# Features, holes, warnings
# --------------------------------------------------------------------------- #


def _no_effect(op: Any, by_id: dict[str, Any]) -> str | None:
    """Why the kernel builds nothing for an op (``suppressed`` itself, or a pattern / transform of a suppressed
    target: ``target``); None when it is built."""
    if op.suppressed:
        return "suppressed"
    target = by_id.get(getattr(op, "target", None)) if op.type in ("pattern", "transform") else None
    return "target" if target is not None and target.suppressed else None


def _features(spec: Any, ops: dict[str, Any], plan_ops: dict[str, dict], trace: dict[str, dict], failed_op: str | None,
              failure: str, base: dict[str, Any]) -> list[FeatureRecord]:
    """The kernel's feature records: ops before the failing op are ``ok`` when the described attempt built them (a
    lowered op missing from its trace was not built: ``skipped``), the failing op ``error``, later ops ``skipped``."""
    out: list[FeatureRecord] = []
    stopped = False
    if spec.base is not None:
        if failed_op == "F-00":
            out.append(FeatureRecord(op_id="F-00", type="base_step", status="error", summary=failure))
            stopped = True
        else:
            n = base.get("solids") or 0
            summary = f"imported STEP base ({n} solid{'s' if n != 1 else ''}{', fused' if n > 1 else ''})"
            detected = sum(h.count for h in base.get("detected", []))
            out.append(FeatureRecord(op_id="F-00", type="base_step", status="ok", summary=summary,
                                     detail={"solids": n, "detected_holes": detected}))
    for op in spec.ops:
        why, detail = _no_effect(op, ops), {}
        if op.id == failed_op:
            stopped, status, summary = True, "error", failure
        elif stopped:
            status, summary = "skipped", "not built (an earlier op failed)"
        elif op.id in plan_ops and op.id not in trace:  # no tool got this far (a plan problem, a timeout)
            status, summary = "skipped", "not built (no tool built it)"
        elif why is not None:
            status, summary = "suppressed", op_summary(op) if why == "suppressed" else f"target {op.target} is suppressed"
        else:
            status, detail = "ok", _detail(spec, op, trace.get(op.id) or {})
            summary = op_summary(op) + (f" (applied at {op.target})" if op.type == "transform" else "")
        out.append(FeatureRecord(op_id=op.id, type=op.type, status=status, summary=summary, detail=detail))
    return out


def _detail(spec: Any, op: Any, extra: dict[str, Any]) -> dict[str, Any]:
    """The kernel's per-op feature detail, from the op and the worker's trace extras."""
    if op.type == "hole":
        return {"count": len(hole_positions(op))}
    if op.type in ("fillet", "chamfer"):
        return {"edge_count": extra["edges"]} if "edges" in extra else {}
    if op.type == "pattern":  # what the worker executed (its trace), never the layout: no entry, no claim
        return {"instances": extra["instances"]} if "instances" in extra else {}
    if op.type == "shell":
        return {"open_faces": extra["opened"]} if "opened" in extra else {}
    if op.type == "sew":  # the sewing report (face creation -> sewing at its gap -> solid or shell)
        return {"op": "sew", "tolerance": op.tolerance, "max_gap_mm": extra["max_gap"], "free_edges": extra["free_edges"],
                "solid": op.solidify} if "max_gap" in extra else {}
    if op.type == "text":
        from . import text_geometry as tg

        f = _frame(spec, op)
        return {"text": op.text, "height": op.height, "depth": op.depth, "font": tg.resolve_font(op.text, op.font).brief(),
                "glyph_faces": extra.get("glyphs"), "block": extra.get("block"), "glyph_area_mm2": extra.get("glyph_area"),
                "frame": {"origin": [_r6(c) for c in f.origin], "x": [_r6(c) for c in f.x], "z": [_r6(c) for c in f.z]}}
    return {}


def _r6(x: float) -> float:
    return round(float(x), 6) + 0.0


def _cb(h: HoleOp) -> dict | None:
    return {"diameter": h.counterbore.diameter, "depth": h.counterbore.depth} if h.counterbore else None


def _cs(h: HoleOp) -> dict | None:
    return {"diameter": h.countersink.diameter, "angle": h.countersink.angle} if h.countersink else None


def _holes(op: Any, ops: dict[str, Any]) -> list[HoleRecord]:
    """The kernel's hole records of a built op: one per hole op, one per drilling direction of a hole pattern."""
    if isinstance(op, HoleOp):
        _, _, d = hole_world_frame(op)
        pos = hole_positions(op)
        return [HoleRecord(op_id=op.id, diameter=op.diameter, depth=op.depth, through=op.depth is None,
                           axis=[_r6(c) for c in d], entry=[float(c) for c in hole_entry(op)], count=len(pos),
                           counterbore=_cb(op), countersink=_cs(op), positions=[list(p) for p in pos])]
    target = ops.get(getattr(op, "target", None)) if op.type == "pattern" else None
    if not isinstance(target, HoleOp):
        return []
    _, _, d = hole_world_frame(target)
    groups: dict[tuple[float, ...], list[list[float]]] = {}
    for m in dt.pattern_matrices(op.layout):
        axis = tuple(_r6(c) for c in dt.apply_dir(m, d))
        groups.setdefault(axis, []).extend([_r6(c) for c in dt.apply(m, p)] for p in hole_positions(target))
    return [HoleRecord(op_id=op.id, diameter=target.diameter, depth=target.depth, through=target.depth is None,
                       axis=list(axis), entry=pts[0], count=len(pts), counterbore=_cb(target), countersink=_cs(target),
                       positions=pts) for axis, pts in groups.items()]


def _warnings(spec: Any, plan: Any, source: Any, status: dict[str, str], base: dict[str, Any]) -> list[Issue]:
    """Warnings in op order: the plan's (``font_substituted``, ``max_count_ignored``) of the ops reached, the described
    attempt's worker warnings, ``target_suppressed`` and the base import's."""
    out = list(base.get("warnings", []))
    for w in plan.warnings:
        if status.get(w.get("op")) in ("ok", "error"):
            out.append(Issue(op_id=w.get("op"), code=w["code"], message=w.get("detail") or w["code"], details=w.get("details")))
    for w in _result(source).get("warnings") or []:
        d = w.get("details") or {}
        text = (_WARNING_TEXT.get(w["code"]) or (f"the part now has {d['solids']} separate solids" if "solids" in d else None)
                or (f"face merge skipped: {d['message']}" if w["code"] == "clean_failed" and "message" in d else None)
                or d.get("message") or w["code"])
        out.append(Issue(op_id=w.get("op"), code=w["code"], message=text, details=w.get("details")))
    for op in spec.ops:
        if status.get(op.id) == "suppressed" and not op.suppressed:
            out.append(Issue(op_id=op.id, code="target_suppressed", message=f"target {op.target} is suppressed; no effect"))
    order = {"F-00": -1, **{op.id: i for i, op in enumerate(spec.ops)}}
    return sorted(out, key=lambda i: order.get(i.op_id, len(order)))


# --------------------------------------------------------------------------- #
# Op summaries and failure wording (the retired kernel's, unchanged for the LLM loop)
# --------------------------------------------------------------------------- #


def _fmt(x: float) -> str:
    return f"{x:g}"


def _fmt_vec(v: Iterable[float]) -> str:
    return "(" + ", ".join(_fmt(c) for c in v) + ")"


def _profile_text(p: Any) -> str:
    if p.kind == "rect":
        return f"rect {_fmt(p.width)}×{_fmt(p.length)}" + (f" r{_fmt(p.corner_radius)}" if p.corner_radius else "")
    if p.kind == "circle":
        return f"circle r{_fmt(p.radius)}"
    if p.kind == "slot":
        return f"slot {_fmt(p.length)}×{_fmt(p.width)}"
    if p.kind == "ring":
        return f"ring r{_fmt(p.outer_radius)}/{_fmt(p.inner_radius)}"
    if p.kind == "ellipse":
        return f"ellipse {_fmt(p.a)}×{_fmt(p.b)}"
    if p.kind == "sketch":
        arcs = sum(1 for s in p.segments if s.kind == "arc")
        curves = sum(1 for s in p.segments if s.kind in ("bezier", "bspline"))
        return (f"sketch {len(p.segments)} seg ({arcs} arc" + (f", {curves} curve" if curves else "") + ")"
                + (f" − {len(p.holes)} loop(s)" if p.holes else ""))
    return f"polygon {len(p.points)} pts"


def _plane_text(plane: Any) -> str:
    if isinstance(plane, str):
        return plane
    if hasattr(plane, "ref"):
        return (f"datum {plane.ref}" + (" (flipped)" if plane.flip else "")
                + (f" {'+' if plane.offset >= 0 else ''}{_fmt(plane.offset)}" if plane.offset else ""))
    return f"plane {_fmt_vec(plane.origin)} n{_fmt_vec(plane.normal)}"


def op_summary(op: Any) -> str:
    """One line per op (a feature record's ``summary``): kind, sizes, placement and mode, e.g. ``box 10×20×5 at (0,
    0, 0), new`` or a hole's drawing callout."""
    if isinstance(op, BoxOp):
        s = f"box {_fmt(op.size[0])}×{_fmt(op.size[1])}×{_fmt(op.size[2])} at {_fmt_vec(op.at)}"
    elif isinstance(op, CylinderOp):
        s = f"cylinder r{_fmt(op.radius)} h{_fmt(op.height)} along {op.axis} at {_fmt_vec(op.at)}"
    elif isinstance(op, ExtrudeOp):
        s = (f"extrude {_profile_text(op.profile)} on {_plane_text(op.plane)}{'+' if op.offset >= 0 else ''}"
             f"{_fmt(op.offset)} h{_fmt(op.height)}")
    elif isinstance(op, RevolveOp):
        s = f"revolve {_profile_text(op.profile)} about {_fmt_vec(op.axis)} at {_fmt_vec(op.at)}" + (
            f" {_fmt(op.angle)}°" if op.angle < 360 else "")
    elif isinstance(op, SweepOp):
        s = f"sweep {_profile_text(op.profile)} along {len(op.path.segments)}-segment path on {_plane_text(op.plane)}"
    elif isinstance(op, CoilOp):
        law = op.law()
        sec = (f"Ø{_fmt(2 * op.section.radius)}" if op.section.kind == "circle"
               else f"{_fmt(op.section.width)}×{_fmt(op.section.length)}")
        s = (f"coil {sec} Dm{_fmt(op.mean_diameter)} n{_fmt(op.turns)} p{law.pitch:.4g} L{law.length:.4g} "
             f"{op.handedness} {op.end_form}")
    elif isinstance(op, BentPlateOp):
        s = (f"bent plate t{_fmt(op.thickness)} w{_fmt(op.width)} legs {'/'.join(_fmt(x) for x in op.legs)} "
             f"bends {'/'.join(_fmt(x) for x in op.bends)}° ri{_fmt(op.inner_radius)}")
    elif isinstance(op, LoftOp):
        s = (f"{'ruled' if op.ruled else 'smooth'}{' ordered' if op.pairing else ''} loft through "
             f"{' → '.join(_profile_text(x.profile) for x in op.sections)}")
    elif isinstance(op, SpaceSweepOp):
        s = (f"space sweep {_profile_text(op.profile)} along a {len(op.path.segments)}-segment 3D path, {op.frame} frame"
             + (f", twist {_fmt(op.twist)}°" if op.twist else ""))
    elif isinstance(op, CutOp):
        return (f"cut {_profile_text(op.profile)} from {_plane_text(op.plane)}"
                + (f"{'+' if op.offset >= 0 else ''}{_fmt(op.offset)}" if op.offset else "")
                + (" THRU" if op.depth is None else f" ↧{_fmt(op.depth)}"))
    elif isinstance(op, ShellOp):
        return (f"shell t{_fmt(op.thickness)}"
                + (f", open {', '.join(_fmt_vec(d) for d in op.open_faces)}" if op.open_faces else ", closed")
                + "".join(f", t{_fmt(ft.thickness)} facing {_fmt_vec(ft.normal)}" for ft in op.face_thickness or []))
    elif isinstance(op, TextOp):
        shown = op.text if len(op.text) <= 24 else op.text[:23] + "…"
        return (f"text \"{shown}\" h{_fmt(op.height)} {'raised' if op.depth > 0 else 'engraved'} {_fmt(abs(op.depth))} on "
                f"{_plane_text(op.plane)}" + (f" font {op.font}" if op.font else ""))
    elif isinstance(op, PatternOp):
        lay = op.layout
        if lay.kind == "linear":
            return f"pattern {op.target} ×{lay.count * lay.count2} linear {_fmt(lay.spacing)} along {_fmt_vec(lay.direction)}"
        return f"pattern {op.target} ×{lay.count} circular {_fmt(lay.step)}° about {_fmt_vec(lay.axis)}"
    elif isinstance(op, HoleOp):
        return occ_features.hole_callout_text(op.diameter, op.depth, len(hole_positions(op)), _cb(op), _cs(op))
    elif isinstance(op, FilletOp):
        return f"fillet r{_fmt(op.radius)} on {op.edges.group} edges" + (" (near point)" if op.edges.near else "")
    elif isinstance(op, ChamferOp):
        return f"chamfer {_fmt(op.distance)} on {op.edges.group} edges" + (" (near point)" if op.edges.near else "")
    elif isinstance(op, TransformOp):
        return f"move {op.target} by {_fmt_vec(op.translate)} rotate {_fmt_vec(op.rotate)}"
    else:  # pragma: no cover
        return op.type
    if any(abs(a) > 1e-12 for a in op.rotate):
        s += f" rot {_fmt_vec(op.rotate)}"
    return f"{s}, {op.mode}"


def _missed_text(op: HoleOp, positions: list[Any], missed: list[int]) -> str:
    """``hole_missed``: which instances remove no material, with the pattern's placement rule."""
    n = len(positions)
    if n == 1:
        return (f"the hole at {_fmt_vec(positions[0])} removes no material; check 'at' (entry point on the surface) "
                "and 'direction'")
    listed = ", ".join(f"#{i} {_fmt_vec(positions[i])}" for i in missed[:8]) + (", …" if len(missed) > 8 else "")
    msg = f"{len(missed)} of {n} hole instances remove no material: {listed}"
    if op.pattern is not None and op.pattern.kind == "linear":
        return msg + ("; linear pattern: 'at' is the FIRST instance (index 0) and instances step by +pitch along "
                      "the in-plane axes — it is not the grid centre")
    return msg + "; circular pattern: 'at' is the pattern centre, instances lie on 'radius' around it"


# --------------------------------------------------------------------------- #
# Imported base, face labels
# --------------------------------------------------------------------------- #


def _base(spec: Any, data: bytes | None) -> dict[str, Any]:
    """The imported base (``F-00`` state): solid count, detected holes, the color group of
    each of its faces and the source colors; ``problem`` when its bytes are missing or wrong."""
    if spec.base is None:
        return {}
    if data is None:
        return {"problem": Issue(op_id="F-00", code="base_missing", message="spec has a STEP base but no base bytes were given")}
    if hashlib.sha256(data).hexdigest() != spec.base.blob_sha256:
        return {"problem": Issue(op_id="F-00", code="base_hash_mismatch", message="base bytes do not match base.blob_sha256")}
    out: dict[str, Any] = {"warnings": []}
    try:
        shape, out["solids"] = occ_io.import_step_solid(data)
    except Exception as exc:
        return {"problem": Issue(op_id="F-00", code="base_import_failed", message=str(getattr(exc, "message", exc)))}
    out["shape"] = shape
    try:
        out["detected"] = occ_features.detect_holes(shape)
    except Exception as exc:  # pragma: no cover - the heuristic never breaks a build
        out["warnings"].append(Issue(op_id="F-00", code="hole_detection_failed", message=str(exc)))
    try:
        from .assembly_step import source_colors

        colors = source_colors(data)
        if colors is not None:
            groups: list[int | None] = [None] * len(faces_of(shape))
            hits = match_faces(shape, [fc.sig for fc in colors["faces"]])
            for fc, i in zip(colors["faces"], hits):
                if i is not None:
                    groups[i] = fc.group
            out["groups"] = groups
            out["source_colors"] = {"body": colors["body"].brief() if colors["body"] else None, "groups": colors["groups"],
                                    "unmatched_faces": sum(1 for i in hits if i is None)}
    except Exception as exc:  # colors never break an import; their loss is reported
        out["warnings"].append(Issue(op_id="F-00", code="source_colors_unread",
                                     message=f"the source colors could not be read: {exc}"))
    return out


def _prepared(base: dict[str, Any]) -> Any:
    """The imported base as the worker prepares an input (``cad_engines.ocp.commit.prepare_base``: fused, repaired by
    ShapeFix or kept invalid), its warnings added to ``base``'s: the geometry of a spec with a base and no op to build,
    made here without a worker job (nothing is built)."""
    from cad_engines.ocp.commit import prepare_base

    shape, notes = prepare_base(base["shape"])
    base["warnings"] += [Issue(op_id="F-00", code=n["code"], message=_WARNING_TEXT[n["code"]]) for n in notes]
    return shape


def base_attempt(plan: Any, base_step: bytes) -> Any:
    """The race candidate of a plan with an imported STEP base and no op for a worker (``plan.ops`` empty: the workers
    refuse an empty plan, protocol ``_plan``), as the ``ocp`` worker represents an edit of its input: an ``ok``
    ``engine_runner.Attempt`` (tool ``ocp``, kind ``edit``, no process: ``pid`` None) of the base prepared as the worker
    prepares an input (``prepare_base``: fused, repaired by ShapeFix or kept invalid, its notes the attempt's ``F-00``
    warnings), its faces labelled ``F-00`` + their index as :func:`to_build_result` labels a base alone. Its STEP is the
    base's own bytes when the base is one valid solid as read (``plan.prepare`` None); a base the worker fuses or fixes
    first (``prepare: "base"``) is not what its bytes hold, so its STEP is the export of the prepared part. A base that
    holds no solid fails the attempt as the worker refuses it (``invalid_request``). Nothing is built; call under the
    kernel lock."""
    import time
    import uuid
    from datetime import UTC, datetime

    from cad_engines.ocp.commit import prepare_base

    from .engine_runner import Attempt

    if plan.base is None or plan.ops:
        raise ValueError("only a plan with an imported base and no op for a worker is the base alone")
    t0 = time.monotonic()
    att = Attempt(id=uuid.uuid4().hex, tool="ocp", kind="edit", started_at=datetime.now(UTC).isoformat(),
                  runtime={"tool": "ocp", "process": "api", "ocp_version": OCP.__version__},
                  input_sha256=hashlib.sha256(base_step).hexdigest(), waited_s=0.0)
    try:
        part, notes = prepare_base(occ_io.import_step_solid(base_step)[0])
    except (occ_io.StepImportError, PlanError) as exc:  # no solid: refused as the worker refuses such an input
        att.fail("failed", "invalid_request", str(getattr(exc, "message", exc))[:500])
    else:
        if plan.prepare is None:
            step = base_step
        else:
            part = occ_io.step_writable(part)
            step = occ_io.export_step_bytes(part)
        brep = occ_io.brep_bytes(part)
        labels = [{"origin": "F-00", "source": i, "sub": None} for i in range(len(faces_of(part)))]
        att.result = {"ok": True, "body_kind": "solid", "trace": [], "warnings": [{"op": "F-00", **n} for n in notes],
                      "faces": {"method": "history", "labels": labels}}
        att.artifacts = {"brep": brep, "step": step}
        att.output = {"brep_sha256": hashlib.sha256(brep).hexdigest(), "step_sha256": hashlib.sha256(step).hexdigest()}
    att.ms, att.finished_at = round((time.monotonic() - t0) * 1000), datetime.now(UTC).isoformat()
    return att


def _labels(shape: Any, labels: list[dict] | None, groups: list[int | None] | None = None) -> dict[Any, Any]:
    """Worker face labels (one per face, ``TopExp::MapShapes`` order) as :func:`face_regions.face_map` labels; a base
    face's ``source`` (its index in the imported base) becomes that face's color group."""
    faces = faces_of(shape)
    if not labels or len(labels) != len(faces):
        return {}
    def group(s: Any) -> int | None:
        return groups[s] if groups is not None and isinstance(s, int) and 0 <= s < len(groups) else None
    return {shape_key(f): (lb.get("origin"), group(lb.get("source")), lb.get("sub")) for f, lb in zip(faces, labels)}


def _face_map(shape: Any, spec: Any, labels: list[dict] | None, groups: list[int | None] | None,
              props: list[tuple[float, float, float, float]], warnings: list[Issue]) -> dict[str, Any] | None:
    try:
        return face_map(shape, spec, _labels(shape, labels, groups), props)
    except Exception as exc:  # pragma: no cover - the face map never breaks a build
        warnings.append(Issue(op_id=None, code="face_regions_failed", message=f"{type(exc).__name__}: {exc}"))
        return None


__all__ = ["KERNEL_VERSION", "PROBLEM_CODES", "base_attempt", "describe", "op_summary", "race_build_key",
           "to_build_result"]
