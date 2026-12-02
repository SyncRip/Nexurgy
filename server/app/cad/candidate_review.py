"""Review and winner of one worker race (task 11-04-native-ocp-kernel design §6.2-§6.3, decision D5).

Every ``ok`` attempt of a race is a :class:`Candidate`: its exact STEP and BREP bytes. All work here is native OCP in
the API process and pure given the caller's checker and lock (no database, no worker, no in-process build); the caller
passes ``check=rev_svc.check_step`` and ``lock=rev_svc.KERNEL_LOCK`` (OCCT work is serialised per process).

- :func:`review`: readback (the save path's ``step_readback_problems``: the STEP reads back as the BREP, valid, same
  solid / shell counts and volume; plus exactly one solid and volume > 0, or for a design that asks for a surface,
  faces outside every solid and a valid shape; a passed one also carries the BREP's
  BuildResult metrics), then the requirement check on the exact STEP bytes with the request's check mode (``modify``
  for sparse sets), its report read by :func:`requirement_status` (the engine stage's rule, shared with the
  per-operation loop); no geometric requirement -> ``not_applicable`` and no check, as the modeling loop does.
- :func:`agreement`: ``step_protocol`` equivalence (restore's function and tolerance; research R3) for every pair of
  read-back candidates, each STEP read once; groups = connected components of the passed pairs.
- :func:`winner` (D5): eligible = readback passed and requirements passed / not applicable. Standard: the eligible
  candidates of the largest agreement group, tied groups joined, then the preference order (the race's members as
  ``tool_registry.order`` ranked them); never finish time. A winner whose group has one member is ``single_source``.
  Nothing eligible: :func:`best_useful` (readback passed, most requirement items passed, fewest failed, larger group,
  preference) is named for reporting.
  Turbo (``app/ai/race_decision.py``) starts from the standard choice: it gets :func:`decision_inputs` and its outcome
  becomes the race's choice through :func:`adopt`. :attr:`Choice.target` is the candidate the round describes (and
  package 3's healing will start from).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import itertools
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

from . import timings
from .requirements import GEOMETRIC_KINDS

#: Requirement statuses that keep a candidate eligible (the engine stage's ``OK``).
REQUIREMENTS_OK = ("passed", "not_applicable")
RULES = ("standard", "turbo_single", "turbo_ai", "turbo_fallback")
NOLOCK = contextlib.nullcontext()
Check = Callable[..., Mapping[str, Any]]  # check(step_bytes, requirements, mode=...) -> check report dict


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Review:
    """Readback and requirement verdicts of one candidate's exact STEP."""

    step_sha256: str
    readback: dict[str, Any]  # {status: passed | failed, problems, solids, volume_mm3, metrics}
    requirements: dict[str, Any]  # {status: passed | failed | unknown | not_applicable | not_run, mode, ...}

    def record(self) -> dict[str, Any]:
        return {"step_sha256": self.step_sha256, "readback": self.readback, "requirements": self.requirements,
                "eligible": eligible(self)}


@dataclass(frozen=True)
class Candidate:
    """One ``ok`` attempt of a race (``id`` = the attempt id) and, once reviewed, its :class:`Review`."""

    id: str
    tool: str
    step: bytes = field(repr=False)
    brep: bytes | None = field(default=None, repr=False)
    review: Review | None = None

    @cached_property
    def sha256(self) -> str:
        return _sha(self.step)


# --------------------------------------------------------------------------- #
# Review
# --------------------------------------------------------------------------- #


def review(step: bytes, brep: bytes | None, requirements: Sequence[Any], mode: str, *, check: Check,
           lock: Any = NOLOCK, readback_of: dict[str, Any] | None = None, body_kind: str = "solid") -> Review:
    """Readback, then (when it passed) the requirement check of ``step`` with ``mode`` (``create`` / ``modify`` /
    ``reconstruct``, the request's own). ``readback_of``: this same STEP's earlier :func:`readback`, reused;
    ``body_kind``: what the design asks for (:func:`readback`)."""
    sha = _sha(step)
    if readback_of is None:
        with timings.stage("readback"), lock:
            rb = readback(step, brep, body_kind=body_kind)
    else:
        rb = readback_of
    base = {"mode": mode, "report_status": None, "passed": [], "failed": [], "unknown": [], "note": None}
    if rb["status"] != "passed":
        return Review(sha, rb, {**base, "status": "not_run", "note": "readback failed"})
    if not geometric(requirements):
        return Review(sha, rb, {**base, "status": "not_applicable"})
    try:
        report = check(step, list(requirements), mode=mode)
    except Exception as exc:  # noqa: BLE001 - a checker that breaks gives no verdict, never a pass
        return Review(sha, rb, {**base, "status": "unknown", "note": f"{type(exc).__name__}: {exc}"[:300]})
    return Review(sha, rb, {**base, **requirement_status(report, sha)})


def geometric(requirements: Iterable[Any]) -> bool:
    """Whether any requirement is of a geometric kind (something for the requirement check to verify)."""
    return any((r.get("kind") if isinstance(r, Mapping) else getattr(r, "kind", None)) in GEOMETRIC_KINDS
               for r in requirements)


def readback(step: bytes, brep: bytes | None, *, body_kind: str = "solid") -> dict[str, Any]:
    """``{status, problems, solids, volume_mm3, volume_rule, metrics, body_kind, failure_class}`` of a worker's STEP against its own BREP (call
    under the kernel lock); ``metrics``: :func:`app.cad.occ.props.compute_metrics` of the BREP once the readback passed
    (the BuildResult metrics the Turbo decision compares), else None. ``body_kind`` is what the design asks for: a
    ``solid`` is exactly one solid of positive volume; a ``surface`` (task 11-05-surface-body-lifecycle) is a valid
    shape with faces outside every solid (``occ.topo.free_faces``), never judged as a solid."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Shape

    from .bounds import volume
    from .occ.io import VOLUME_SLACK_RULE, step_readback_problems
    from .occ.props import compute_metrics
    from .occ.topo import free_faces, is_valid

    out: dict[str, Any] = {"status": "failed", "problems": [], "solids": None, "volume_mm3": None, "metrics": None,
                           "body_kind": body_kind}
    if brep is None:
        return {**out, "problems": ["no BREP to compare the STEP with"]}
    try:
        shape = TopoDS_Shape()
        BRepTools.Read_s(shape, io.BytesIO(brep), BRep_Builder())
        if shape.IsNull():
            return {**out, "problems": ["the BREP does not read"]}
        exp, solids = TopExp_Explorer(shape, TopAbs_SOLID), 0
        while exp.More():
            solids += 1
            exp.Next()
        vol = float(volume(shape))
        problems = step_readback_problems(shape, step, vol)
        exchange = len(problems)  # the STEP round trip's own differences: the BREP is not judged by them
        if body_kind == "surface":
            if not free_faces(shape):
                problems.append("no face outside a solid: a solid, where the design asks for a surface")
            if not is_valid(shape):
                problems.append("the surface is not valid (BRepCheck)")
        else:
            if solids != 1:
                problems.append(f"{solids} solids, exactly one expected")
            if not vol > 0:
                problems.append(f"volume {vol:.6g} mm³, positive expected")
        metrics = None if problems else compute_metrics(shape).model_dump(mode="json")
        # K10: a BREP that is what the design asks for but whose STEP does not read back as it is an export failure
        # (export_error: the exchange, not the geometry, needs another route); any problem of the BREP itself is geometry.
        failure_class = (None if not problems else "export_error" if len(problems) == exchange and is_valid(shape)
                         else "geometry_error")
    except Exception as exc:  # noqa: BLE001 - a readback that raises has not passed
        return {**out, "problems": [f"readback raised {type(exc).__name__}: {exc}"[:300]]}
    return {"status": "failed" if problems else "passed", "problems": problems, "solids": solids,
            "volume_mm3": round(vol, 6), "volume_rule": VOLUME_SLACK_RULE, "metrics": metrics, "body_kind": body_kind,
            "failure_class": failure_class}


def unread_attempt(att: Any, readback: Mapping[str, Any], what: str) -> Any:
    """``att`` (an ``engine_runner.Attempt``) failed because its STEP did not read back (:func:`readback`):
    ``invalid_result``; when only the STEP round trip differs from a valid BREP (``failure_class`` export_error, K10)
    the ``exchange_infidelity`` code with that class and the measured differences, so a repair changes the construction
    route, never the stated geometry or the volume rule."""
    said = "; ".join(readback["problems"][:2])
    if readback.get("failure_class") == "export_error":
        return att.fail("failed", "invalid_result", f"the {att.tool} result does not round-trip through STEP: {said}"[:500],
                        code="exchange_infidelity", details={"failure_class": "export_error",
                                                             "readback": readback["problems"][:4],
                                                             "volume_rule": readback.get("volume_rule")})
    return att.fail("failed", "invalid_result", f"the {att.tool} result does not read back as {what}: {said}"[:500])


def requirement_status(report: Mapping[str, Any], step_sha256: str, *, requirements_sha256: str | None = None,
                       geometric: bool = True) -> dict[str, Any]:
    """The one reading of a check report (the race review and the per-operation loop's ``_requirements``): ``unknown``
    when it is bound to other STEP bytes, or (``requirements_sha256`` given) to other requirements; ``failed`` when the
    report or any item failed; ``passed`` only when every item passed (an item not evaluated: ``unknown``); otherwise
    ``unknown``, or ``not_applicable`` when nothing ``geometric`` is required. Item keys ``<requirement id>#<instance>``;
    ``requirements_sha256`` in the result is the report's."""
    items = report.get("items") or []
    status, note = report.get("status"), None
    if report.get("step_sha256") not in (None, step_sha256):
        status, note = "unknown", "the report is bound to other STEP bytes"
    elif requirements_sha256 is not None and report.get("requirements_sha256") not in (None, requirements_sha256):
        status, note = "unknown", "the report is bound to other requirements than the frozen ones"
    elif status == "failed" or any(i.get("status") == "failed" for i in items):
        status = "failed"
    elif status == "passed" and any(i.get("status") != "passed" for i in items):
        status, note = "unknown", "an item is not evaluated: the report cannot pass"  # never a passed unknown
    elif status != "passed":
        status = "unknown" if geometric else "not_applicable"

    def key(i: Mapping[str, Any]) -> str:
        return f"{i.get('requirement_id') or i.get('kind')}#{i.get('instance') or 0}"

    return {"status": status, "report_status": report.get("status"), "step_sha256": step_sha256,
            "requirements_sha256": report.get("requirements_sha256"), "note": note,
            "passed": [key(i) for i in items if i.get("status") == "passed"],
            "failed": [key(i) for i in items if i.get("status") == "failed"],
            "unknown": [key(i) for i in items if i.get("status") not in ("passed", "failed")]}


def eligible(rev: Review | None) -> bool:
    """D5: readback passed and the requirement check passed (or has nothing geometric to check)."""
    return rev is not None and rev.readback["status"] == "passed" and rev.requirements["status"] in REQUIREMENTS_OK


# --------------------------------------------------------------------------- #
# Agreement
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Agreement:
    """Agreement groups (candidate ids; largest first, then by tool names) and the pairwise checks behind them."""

    groups: tuple[tuple[str, ...], ...]
    pairs: tuple[dict[str, Any], ...]

    def group_of(self, cid: str) -> tuple[str, ...]:
        return next((g for g in self.groups if cid in g), (cid,))

    def record(self) -> dict[str, Any]:
        tols = [p["tolerance_mm"] for p in self.pairs if p.get("tolerance_mm") is not None]
        return {"groups": [list(g) for g in self.groups], "pairs": list(self.pairs),
                "agreement_tolerance_mm": max(tols, default=None)}


def agreement(cands: Sequence[Candidate], *, lock: Any = NOLOCK) -> Agreement:
    """Pairwise geometric equivalence of the candidates whose readback passed (or that are not reviewed), each STEP
    read once; a candidate whose readback failed is a group of its own."""
    with timings.stage("agreement"):
        return _agreement(cands, lock)


def _agreement(cands: Sequence[Candidate], lock: Any) -> Agreement:
    from . import step_protocol

    ordered = sorted(cands, key=lambda c: (c.tool, c.id))
    root = {c.id: c.id for c in ordered}
    reads: dict[str, step_protocol.StepRead] = {}

    def find(x: str) -> str:
        while root[x] != x:
            x = root[x]
        return x

    def read(c: Candidate) -> step_protocol.StepRead:
        if c.id not in reads:
            with lock:
                reads[c.id] = step_protocol.read_step(c.step)
        return reads[c.id]

    pairs = []
    readable = [c for c in ordered if c.review is None or c.review.readback["status"] == "passed"]
    for a, b in itertools.combinations(readable, 2):
        if a.sha256 == b.sha256:
            pair = {"status": "passed", "failed": [], "same_bytes": True}
        else:
            ra, rb = read(a), read(b)
            with lock:
                eq = step_protocol.read_equivalence(ra, rb)
            pair = {"status": eq["status"], "failed": eq["failed"], "tolerance_mm": eq.get("tolerance_mm"),
                    "local_max_mm": (eq.get("local") or {}).get("max_distance_mm"), "volume_mm3": eq.get("volume_mm3")}
        pairs.append({"a": a.id, "b": b.id, **pair})
        if pair["status"] == "passed":
            root[find(b.id)] = find(a.id)
    tool = {c.id: c.tool for c in ordered}
    comps: dict[str, list[str]] = {}
    for c in ordered:
        comps.setdefault(find(c.id), []).append(c.id)
    groups = sorted((tuple(g) for g in comps.values()), key=lambda g: (-len(g), [tool[i] for i in g]))
    return Agreement(tuple(groups), tuple(pairs))


# --------------------------------------------------------------------------- #
# Winner
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Choice:
    """The race's decision. ``winner`` / ``tool``: the chosen candidate (None: nothing eligible, then
    ``best_useful``). ``decision``: the Turbo AI decision as recorded (``author: ai_turbo``), or why it fell back."""

    winner: str | None
    tool: str | None
    rule: str
    single_source: bool
    eligible: tuple[str, ...]
    best_useful: str | None
    basis: str
    decision: dict[str, Any] | None = None

    @property
    def target(self) -> str | None:
        """The candidate healing (H1 on the winner) or diagnosis / reporting (the best useful one) works on."""
        return self.winner or self.best_useful

    def record(self) -> dict[str, Any]:
        return {"winner": self.winner, "tool": self.tool, "rule": self.rule, "single_source": self.single_source,
                "eligible": list(self.eligible), "best_useful": self.best_useful, "basis": self.basis,
                "decision": self.decision}


def _rank(preference: Sequence[str]) -> Callable[[Candidate], tuple]:
    return lambda c: (preference.index(c.tool) if c.tool in preference else len(preference), c.tool, c.id)


def winner(cands: Sequence[Candidate], groups: Agreement, preference: Sequence[str]) -> Choice:
    """The standard D5 rule over reviewed candidates (module docstring); under Turbo it is the fallback the decision
    starts from (:func:`decision_inputs`, :func:`adopt`)."""
    ok = [c for c in cands if eligible(c.review)]
    ids = tuple(c.id for c in sorted(ok, key=_rank(preference)))
    if not ok:
        best = best_useful(cands, groups, preference)
        tool = next((c.tool for c in cands if c.id == best), None)
        return Choice(None, None, "standard", False, (), best, "no eligible candidate" + (
            f"; best useful: {tool}" if best else "; no candidate read back"))
    size = {c.id: len(groups.group_of(c.id)) for c in ok}
    top = max(size.values())
    pick = min((c for c in ok if size[c.id] == top), key=_rank(preference))
    basis = (f"largest agreement group: {top} of {len(cands)} candidates; preference {', '.join(preference)}"
             if top > 1 else f"no two eligible candidates agree; preference {', '.join(preference)}")
    return Choice(pick.id, pick.tool, "standard", top < 2, ids, None, basis)


def best_useful(cands: Sequence[Candidate], groups: Agreement, preference: Sequence[str]) -> str | None:
    """The candidate to heal or report when none is eligible: readback passed, most requirement items passed, fewest
    failed, larger agreement group, preference. None when no candidate read back."""
    useful = [c for c in cands if c.review is not None and c.review.readback["status"] == "passed"]
    if not useful:
        return None
    rank = _rank(preference)
    req = lambda c: c.review.requirements  # noqa: E731
    return min(useful, key=lambda c: (-len(req(c)["passed"]), len(req(c)["failed"]), -len(groups.group_of(c.id)),
                                      *rank(c))).id


def decision_inputs(cands: Sequence[Candidate], groups: Agreement, preference: Sequence[str]) -> dict[str, Any]:
    """The Turbo decision's inputs (``app/ai/race_decision.decide(**inputs, standard=choice.winner, ...)``): the
    eligible candidates in preference order as ``{id, tool, check, metrics}`` (``check`` = the review's requirement
    block; ``metrics`` = the readback's BuildResult metrics of the BREP) and the race's agreement groups (candidate
    ids)."""
    ok = sorted((c for c in cands if eligible(c.review)), key=_rank(preference))
    return {"candidates": [{"id": c.id, "tool": c.tool, "check": c.review.requirements,
                            "metrics": c.review.readback["metrics"]} for c in ok],
            "groups": [list(g) for g in groups.groups]}


def adopt(choice: Choice, candidate: str, rule: str, decision: Mapping[str, Any] | None, cands: Sequence[Candidate],
          groups: Agreement) -> Choice:
    """The Turbo outcome (``race_decision.decide``: candidate, rule ``turbo_ai | turbo_single | turbo_fallback``, its
    decision record) as the race's choice; the candidate must be one of ``choice.eligible``."""
    if rule not in RULES[1:] or candidate not in choice.eligible:
        raise ValueError(f"cannot adopt {candidate!r} by {rule!r}: not an eligible candidate of this race")
    tool = next(c.tool for c in cands if c.id == candidate)
    basis = str((decision or {}).get("basis") or choice.basis)
    return replace(choice, winner=candidate, tool=tool, rule=rule, single_source=len(groups.group_of(candidate)) < 2,
                   basis=basis, decision=dict(decision) if decision is not None else None)


__all__ = ["Agreement", "Candidate", "Choice", "REQUIREMENTS_OK", "RULES", "Review", "adopt", "agreement",
           "best_useful", "decision_inputs", "eligible", "geometric", "readback",
           "requirement_status", "review", "winner"]
