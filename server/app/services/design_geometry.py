"""Typed geometry completeness for new plans, and the authoring-time preflight: the build, STEP and feature checks of
every part, then the assembly interference rule on the planned poses."""

from __future__ import annotations

import logging
import math
import threading
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from ..ai.providers.base import clip
from ..cad import assembly_checks as chk, assembly_model as am
from ..cad.conformance_w3 import contour_loops
from ..cad.datums import interface_datums
from ..cad.requirements import (
    BODY_KINDS,
    BandReq,
    CutReq,
    HoleReq,
    PocketReq,
    PrismReq,
    RevolveReq,
    SweepReq,
    requirements_sha256,
)
from ..cad.sketch import Frame, cross3, resolve_path, unit3
from ..errors import AppError

if TYPE_CHECKING:
    from ..ai.design_contracts import DesignPlanContent

log = logging.getLogger(__name__)
POSITIVE_BODY_KINDS = set(BODY_KINDS)
Axis = tuple[Sequence[float], Sequence[float]]


def _arc_centres(contour: Any) -> Iterable[tuple[float, float]]:
    outer, holes = contour_loops(contour)
    for loop in [outer, *holes]:
        for segment in loop:
            if segment.kind == "arc" and segment.center is not None:
                yield segment.center


def _requirement_axes(requirements: Sequence[Any]) -> Iterable[Axis]:
    """Only surfaces explicitly described by typed dimensions; no inferred CAD model."""
    for requirement in requirements:
        if isinstance(requirement, HoleReq):
            for point in requirement.entries:
                yield point, unit3(requirement.direction)
        elif isinstance(requirement, (PrismReq, BandReq, CutReq, PocketReq)):
            if isinstance(requirement, BandReq):
                frame = Frame.make((0, 0, requirement.z0), (0, 0, 1))
                contours = [requirement.outer, *requirement.voids]
            elif isinstance(requirement, PocketReq):
                frame = Frame.make((0, 0, requirement.entry_z), (0, 0, 1))
                contours = [requirement.contour]
            else:
                frame = requirement.plane.frame()
                contours = [requirement.outline, *(requirement.voids if isinstance(requirement, PrismReq) else [])]
            for contour in contours:
                for centre in _arc_centres(contour):
                    yield frame.point(*centre), frame.z
        elif isinstance(requirement, RevolveReq):
            outer, holes = requirement.section.loops()
            # A horizontal positive-radius edge revolves to a cylinder. A cone or torus alone does not.
            if any(segment.kind == "line" and segment.p0[1] > 1e-7
                   and abs(segment.p1[1] - segment.p0[1]) <= 1e-7
                   for loop in [outer, *holes] for segment in loop):
                yield requirement.axis_origin, unit3(requirement.axis)
        elif isinstance(requirement, SweepReq):
            frame = requirement.plane.frame()
            centres = list(_arc_centres(requirement.section))
            for segment in resolve_path(requirement.path.start, requirement.path.segments):
                if segment.kind != "line":
                    continue
                tx, ty = segment.tangent(0)
                for u, v in centres:
                    yield frame.point(segment.p0[0] - ty * u, segment.p0[1] + tx * u, v), frame.vector(tx, ty)


def _same_axis(a: Axis, b: Axis) -> bool:
    displacement = tuple(a[0][i] - b[0][i] for i in range(3))
    return (math.dist(cross3(a[1], b[1]), (0, 0, 0)) <= 1e-7
            and math.dist(cross3(displacement, b[1]), (0, 0, 0)) <= 1e-5)


PREFLIGHT_CACHE_SIZE = 256
# Bounded so the whole refusal fits one planner repair message (design_agent clips feedback at 3000 characters).
MAX_PART_PROBLEMS = 3
MAX_PREFLIGHT_PROBLEMS = 8
MAX_PROBLEM_CHARS = 280
#: Authoring-time cap of the interference rule; past it the verdict is unknown and the post-build check decides.
PREFLIGHT_INTERFERENCE_BUDGET_S = 30.0


class PartVerdict(NamedTuple):
    """One compile + build + check. ``shape`` is the B-rep read back from the exact exported STEP bytes (what the
    assembly check loads for the saved revision) and ``bbox`` the build's metrics box; both only for a passing part."""

    problems: tuple[str, ...]
    shape: Any = None
    bbox: tuple[Sequence[float], Sequence[float]] | None = None


#: requirements sha256 → verdict, kept per process (bounded).
_PREFLIGHT: OrderedDict[str, PartVerdict] = OrderedDict()
_PREFLIGHT_LOCK = threading.Lock()


def _part_verdict(requirements: Sequence[Any]) -> PartVerdict:
    """The requirement compiler's compile, build (:func:`app.services.revisions.build`: the ``ocp`` worker, as a save
    builds) and independent STEP check (what it runs at execution), then the W3 feature checks a saved revision must
    pass (:func:`app.services.revisions.checked_features`, the save gate). A part the compiler cannot express has no
    problems and no shape: the modeling agent builds it at execution."""
    from ..ai.modeling_engines import compile_part
    from ..cad.assembly_step import read_shape
    from . import revisions

    key = requirements_sha256(requirements)
    with _PREFLIGHT_LOCK:
        if key in _PREFLIGHT:
            _PREFLIGHT.move_to_end(key)
            return _PREFLIGHT[key]
    built: dict[str, Any] = {}

    def build(spec: Any) -> dict[str, Any]:
        built["result"] = result = revisions.build(spec, None)
        return {"ok": result.ok, "errors": [e.model_dump() for e in result.errors]}

    def check(spec: Any, reqs: list[Any], mode: str) -> dict[str, Any] | None:
        step = built["result"].artifacts.step
        return revisions.check_step(step, reqs, mode=mode) if step else None

    part = compile_part(requirements, build, check)
    verdict = PartVerdict(tuple(part.problems))
    if part.ok:
        result = built["result"]
        try:
            revisions.checked_features(part.spec, result)
        except AppError as exc:
            verdict = PartVerdict(tuple(exc.details["problems"]))
        else:
            with revisions.KERNEL_LOCK:
                shape = read_shape(result.artifacts.step)
            verdict = PartVerdict((), shape, (result.metrics.bbox.min, result.metrics.bbox.max))
    with _PREFLIGHT_LOCK:
        _PREFLIGHT[key] = verdict
        while len(_PREFLIGHT) > PREFLIGHT_CACHE_SIZE:
            _PREFLIGHT.popitem(last=False)
    return verdict


def planned_leaves(content: dict[str, Any]) -> list[chk.CheckLeaf]:
    """Every part occurrence of the plan (canonical content or its occurrence view) in the root frame, keyed by
    definition: instance paths and world transforms composed root-first from the stored local placements (mirrored
    modules and pattern copies included), as the assembly service expands a built revision."""
    from .design_spec import expand_patterns

    view = expand_patterns(content)
    kinds = {d["key"]: d["kind"] for d in view["definitions"]}
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for instance in view["instances"]:
        children[instance["parent"]].append(instance)
    out: list[chk.CheckLeaf] = []

    def walk(key: str, acc: am.Matrix4, path: tuple[str, ...], names: tuple[str, ...]) -> None:
        for child in children[key]:
            pose = child["placement"]
            world = am.compose(acc, am.placement(tuple(pose["translate"]), tuple(pose["rotate"])))
            at, labels = path + (child["key"],), names + (child["name"],)
            if kinds[child["definition"]] == "assembly":
                walk(child["definition"], world, at, labels)
            else:
                out.append(chk.CheckLeaf(path=at, names=labels, part_key=child["definition"], world=world, keys=at))

    walk(view["root"], am.IDENTITY, (), ())
    return out


def _num(value: float, digits: int) -> str:
    """Fixed decimals without trailing zeros (``digits`` ≥ 1); ``-0`` prints as ``0``."""
    return f"{round(float(value), digits) + 0.0:.{digits}f}".rstrip("0").rstrip(".")


def _span(lo: Sequence[float], hi: Sequence[float]) -> str:
    return " ".join(f"{axis}[{_num(lo[i], 1)},{_num(hi[i], 1)}]" for i, axis in enumerate("xyz"))


def preflight_geometry(plan: DesignPlanContent) -> None:
    """Authoring-time build of every part, then the assembly interference rule on the planned poses.

    Each part definition is compiled from its frozen requirements, built and checked as at execution and save
    (:func:`_part_verdict`); any mismatch refuses the plan (``422 design_geometry_mismatch``) with repairable problems
    naming the definition, the requirement and what was measured. Then :func:`app.cad.assembly_checks.interference`
    (its tolerances, contact semantics and no allowances) runs over every planned occurrence of the built parts, the
    scope the post-build check judges a design build by: any positive common volume refuses the plan
    (``422 design_interference``) naming both occurrences, the overlap volume and box, and each part's world box (root
    frame), except a declared embedding (the plan's ``overlaps``, RD-A02) within its maximum volume, which the check
    reports apart; an unknown verdict (budget, kernel error) passes and leaves the decision to the post-build check.
    Mirrored modules take part through the occurrence view: their derived handed copies are built like any part. A
    ``source.existing`` definition (IS-R06) is that revision's stored geometry: it has no requirements, is not built
    here and is judged by the post-build check."""
    from ..cad.requirements import parse_requirements
    from . import revisions
    from .design_spec import expand_patterns

    view = expand_patterns(plan.model_dump(mode="json"))
    verdicts = {key: _part_verdict(parse_requirements(reqs)) for key, reqs in view["part_requirements"].items()}
    failed = [owner for owner, verdict in verdicts.items() if verdict.problems]
    problems: list[str] = []
    for owner in failed:
        found = verdicts[owner].problems
        problems += [clip(f"{owner}: {p}", MAX_PROBLEM_CHARS) for p in found[:MAX_PART_PROBLEMS]]
        if len(found) > MAX_PART_PROBLEMS:
            problems.append(f"{owner}: {len(found) - MAX_PART_PROBLEMS} more problems")
    if problems:
        raise AppError(422, "design_geometry_mismatch",
                       f"the frozen requirements of {', '.join(failed)} do not build the geometry they state; correct the "
                       "named requirements (body, envelope, hole or cut values) so they agree",
                       {"problems": problems[:MAX_PREFLIGHT_PROBLEMS]})
    shapes = {key: v.shape for key, v in verdicts.items() if v.shape is not None}
    bboxes = {key: v.bbox for key, v in verdicts.items() if v.shape is not None}
    placed = [leaf for leaf in planned_leaves(view) if leaf.part_key in shapes]
    if len(placed) < 2:
        return
    with revisions.KERNEL_LOCK:
        report = chk.interference(placed, shapes, bboxes, embedded=view.get("overlaps"),
                                  budget_s=PREFLIGHT_INTERFERENCE_BUDGET_S)["interference"]
    if report["status"] == "unknown":
        log.info("design interference preflight left unknown (post-build check decides): errors=%s", report["errors"][:3])
    clashes = sorted(report["interferences"], key=lambda c: -c["volume_mm3"])
    if not clashes:
        return
    names = {d["key"]: d["name"] for d in view["definitions"]}
    spans = {"/".join(leaf.path): _span(*chk.world_bbox(bboxes[leaf.part_key], leaf.world)) for leaf in placed}

    def problem(clash: dict[str, Any]) -> str:
        a, b = ("/".join(clash[side]["path"]) for side in "ab")
        ka, kb = clash["a"]["part_key"], clash["b"]["part_key"]
        overlap = clash.get("overlap_bbox")
        where = f" in {_span(overlap['min'], overlap['max'])}" if overlap else ""
        cap, regions = clash.get("declared"), clash.get("regions_mm3") or []  # declared_max_exceeded / undeclared_region
        keys = ", ".join(str(k) for k in clash.get("declared_keys") or [] if k)
        over = (f" in {len(regions)} separate regions while {len(clash['declared_keys'])} declared overlap(s) {keys} name "
                f"this pair (one per region)" if regions else
                f" (declared {cap.get('key') or 'overlap'} allows {_num(cap['max_volume_mm3'], 3)} mm³)" if cap else "")
        return clip(f"{a} {ka} {names[ka]} overlaps {b} {kb} {names[kb]} by {_num(clash['volume_mm3'], 3)} mm³{over}{where}; "
                    f"{a} spans {spans[a]}, {b} spans {spans[b]}", MAX_PROBLEM_CHARS)

    count = report["interference_count"]
    shown = clashes[:MAX_PREFLIGHT_PROBLEMS - 1] if count > MAX_PREFLIGHT_PROBLEMS else clashes
    problems = [problem(c) for c in shown] + ([f"{count - len(shown)} more overlapping pairs"] if count > len(shown) else [])
    raise AppError(422, "design_interference",
                   f"{count} pair(s) of planned part occurrences overlap in the root assembly frame; move the named instances "
                   "(placement translate/rotate along their parent chain) or change the parts' requirements so the solids at "
                   "most touch (face contact is allowed)",
                   {"problems": problems, "interference_count": count})


def validate_design_geometry(plan: DesignPlanContent, *, report: Callable[[AppError], None] | None = None) -> None:
    """Reject missing body/axis contracts on new designs; actual STEP remains authoritative."""
    def refuse(error: AppError) -> None:
        if report is None:
            raise error
        report(error)

    for owner, requirements in plan.part_requirements.items():
        if not any(requirement.kind in POSITIVE_BODY_KINDS for requirement in requirements):
            refuse(AppError(422, "design_body_missing", "each design part needs an explicit positive body requirement",
                            {"definition": owner, "supported_kinds": sorted(POSITIVE_BODY_KINDS)}))
        interfaces = [interface for interface in plan.interfaces if interface.owner == owner
                      and interface.kind in {"axis", "pattern"}]
        if not interfaces:
            continue
        candidates = list(_requirement_axes(requirements))
        for interface in interfaces:
            datums = interface_datums([interface.model_dump(mode="json")])
            if not datums or any(not any(_same_axis((datum.origin, datum.direction), candidate) for candidate in candidates)
                                 for datum in datums):
                refuse(AppError(422, "design_axis_unsupported", "design axis interface needs a matching cylindrical surface or hole requirement",
                                {"definition": owner, "interface": interface.key}))
