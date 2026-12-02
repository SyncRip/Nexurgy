"""Recheck a kept candidate (task 11-11 WP09 AC23; design "CandidateCheckpoint").

A request keeps its useful candidates: each attempt's best, with its STEP blob and SHA and the spec and requirement
hashes its review saw (``engine_pipeline.kept``, the list ``result_state.candidates`` projects; an earlier attempt's
travel with the record). :func:`checkpoint` is the identity of one of them named by its exact STEP SHA, with the scope
contract its request was made under — read from the record only, never from chat text. :func:`admit` refuses bytes the
record does not keep (404 ``checkpoint_missing``) and a spec or contract that is not the candidate's (409
``checkpoint_mismatch``; a key the caller leaves out is not compared).

:func:`recheck` checks the stored bytes again — readback and the requirement check of a list that must hash to the
candidate's — with no CAD generation and no model call. The bytes are read through the one verified read of candidate
bytes (``assistant.read_candidate``: 410 gone, 503 storage unavailable, 500 integrity) and never rewritten; no row lock
or transaction is held while the check runs; each run is appended to ``op.result["candidate_checks"]``.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from ..errors import AppError
from ..models import User


def checkpoint(record: dict[str, Any] | None, step_sha256: str | None) -> dict[str, Any] | None:
    """The identity of the stored kept candidate ``step_sha256`` (any attempt's); None when the record keeps none."""
    from .engine_pipeline import kept

    b = next((b for b in kept(record) if b["step_sha256"] == step_sha256 and b.get("blob_sha256")), None)
    if b is None:
        return None
    return {"g": b.get("g"), "attempt": b.get("attempt"), "step_sha256": b["step_sha256"], "blob_sha256": b["blob_sha256"],
            "tool": b.get("tool"), "spec_sha256": b.get("spec_sha256"), "requirements_sha256": b.get("requirements_sha256"),
            "scope_contract": (((record or {}).get("scope_contract") or {}).get("binding") or {}).get("sha256")}


def admit(record: dict[str, Any] | None, expected: Mapping[str, str | None]) -> dict[str, Any]:
    """The checkpoint the caller names: ``expected`` ``step_sha256`` (the exact bytes) and, when given (not None),
    ``spec_sha256`` / ``scope_contract``. 404 ``checkpoint_missing`` when the record keeps no stored candidate of those
    bytes, 409 ``checkpoint_mismatch`` when its spec or contract is not the one named."""
    ckpt = checkpoint(record, expected.get("step_sha256"))
    if ckpt is None:
        raise AppError(404, "checkpoint_missing", "this request kept no stored candidate with this STEP SHA-256")
    mismatched = [k for k in ("spec_sha256", "scope_contract") if expected.get(k) is not None and expected[k] != ckpt[k]]
    if mismatched:
        raise AppError(409, "checkpoint_mismatch", f"the candidate is not the one named ({', '.join(mismatched)})",
                       {"mismatched": mismatched, "checkpoint": ckpt})
    return ckpt


def recheck(db: Session, user: User, operation_id: uuid.UUID, *, expected: Mapping[str, str | None]) -> dict[str, Any]:
    """Check the stored candidate ``expected`` names again (module doc) against the request's last requirement list
    kept with its record (``record["requirements"]``): the check run, appended to ``op.result["candidate_checks"]`` in
    the caller's transaction. Access (404) and write permission (403) first; the record is read and the bytes verified,
    then the read transaction ends before the check (design: no transaction across native waits); the run is appended
    under the operation's row lock only while the record still keeps that candidate."""
    from .. import policy as exec_policy
    from ..cad.requirements import requirements_sha256
    from . import revisions as rev_svc
    from .ai_modeling import require_writer
    from .assistant import _lock_op, load_operation, read_candidate

    op = load_operation(db, user, operation_id)[0]
    require_writer(db, user, op.project_id)
    record = (op.result or {}).get("engine")
    ckpt = admit(record, expected)
    reqs = (record or {}).get("requirements") or {}
    requirements, mode = list(reqs.get("list") or []), reqs.get("mode") or "create"
    if not requirements or requirements_sha256(requirements) != ckpt["requirements_sha256"]:
        raise AppError(409, "checkpoint_mismatch", "these requirements are not the ones the candidate was "
                              "reviewed with", {"mismatched": ["requirements_sha256"], "checkpoint": ckpt})
    data = read_candidate(db, ckpt["blob_sha256"])
    op_id, by = op.id, str(user.id)
    db.commit()  # end the read transaction: no connection or row is held while the check runs
    try:
        report = exec_policy.run_check("model.conformance", "standard",
                                       lambda: rev_svc.check_step(data, requirements, mode=mode))
    except Exception as exc:  # noqa: BLE001 - a checker crash is an unknown result, never a pass
        report = {"status": "not_evaluated", "error": f"{type(exc).__name__}: {str(exc)[:300]}", "items": []}
    op = _lock_op(db, op_id)
    if checkpoint((op.result or {}).get("engine"), ckpt["step_sha256"]) != ckpt:
        raise AppError(409, "checkpoint_mismatch", "the request's record changed while the candidate was checked",
                       {"mismatched": ["record"], "checkpoint": ckpt})
    run = {"kind": "recheck", "at": datetime.now(UTC).isoformat(timespec="milliseconds"), "by": by,
           "step_sha256": ckpt["step_sha256"], "requirements_sha256": ckpt["requirements_sha256"],
           "scope_contract": ckpt["scope_contract"], "cad_generation_calls": 0, "model_calls": 0,
           "status": report.get("status") if report.get("status") in ("passed", "failed") else "unknown",
           "report": report}
    op.result = {**(op.result or {}), "candidate_checks": [*((op.result or {}).get("candidate_checks") or []), run]}
    return run


# --- assembly definitions (BHD1 C29 / C30) -----------------------------------------------------------------------------
#
# A definition of an assembly build that fails keeps its useful candidate on its build step (``outcome.candidate``):
# the STEP bytes by SHA-256 and a JSON record (``report_ref``) of the requirement list and check report it was judged
# under. A recheck checks those bytes again against that list — no CAD modeling, no model call, its time on the check
# record (``check_s``), never on the definition's own CAD window — and appends the run to ``candidate.checks``. When
# the latest run passed, :func:`promote_definition` saves those bytes as the definition's part revision.

DEFINITION_CANDIDATE_SCHEMA = "definition_candidate/1"


def keep_definition_candidate(db: Session, record: dict[str, Any] | None, step: bytes | None,
                              report: Mapping[str, Any] | None, part: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """C29: store a failed definition's best useful candidate (``record``: its CAD modeling record, ``step``: the bytes
    ``record["best"]`` names) with the requirement list it was checked under and its check report when that report is
    of these bytes; the build step's ``candidate`` fields (``created_attempt`` is set when the step row is written;
    ``part``: the number, name and material its part would have had, what a promotion creates). None when the
    definition kept no candidate or no requirement list."""
    import json

    from ..storage import save_blob

    best, reqs = (record or {}).get("best") or {}, (record or {}).get("requirements") or {}
    if not step or not best or not reqs.get("list"):
        return None
    bound = dict(report) if isinstance(report, Mapping) and report.get("step_sha256") == best.get("checked_step_sha256") else None
    sha = save_blob(db, step, "model/step")
    body = {"schema": DEFINITION_CANDIDATE_SCHEMA, "step_sha256": sha, "checked_step_sha256": best.get("checked_step_sha256"),
            "spec_sha256": best.get("spec_sha256"), "tool": best.get("tool"), "requirements": reqs, "report": bound}
    ref = save_blob(db, json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8"), "application/json")
    return {"candidate_sha256": sha, "requirements_sha256": reqs.get("sha256"), "report_ref": ref,
            "checker_version": (bound or {}).get("validator_version"), "check_status": (bound or {}).get("status"),
            "checks": [], **({"part": dict(part)} if part else {})}


def _definition_step(db: Session, user: User, build_id: uuid.UUID, key: str) -> Any:
    """The build step of definition ``key`` in the assembly build of node run ``build_id`` (the newest of its spec
    versions); 404 for anyone who is not a member of its project."""
    from sqlalchemy import select

    from ..errors import not_found
    from ..models import AssemblyBuildStep
    from ..security import project_access

    row = db.scalar(select(AssemblyBuildStep).where(AssemblyBuildStep.scope == f"node_run:{build_id}",
                                                    AssemblyBuildStep.definition_key == key)
                    .order_by(AssemblyBuildStep.updated_at.desc()).limit(1))
    if row is None:
        raise not_found("definition build")
    project_access(db, user, row.project_id, "view")
    return row


def definition_candidate(db: Session, user: User, build_id: uuid.UUID, key: str) -> tuple[bytes, str]:
    """The kept candidate STEP of a definition (:func:`assistant.read_candidate`: 410 gone, 503, 500 integrity)."""
    from ..errors import not_found
    from .assistant import read_candidate

    cand = (_definition_step(db, user, build_id, key).outcome or {}).get("candidate")
    if not cand:
        raise not_found("kept candidate")
    return read_candidate(db, cand["candidate_sha256"]), cand["candidate_sha256"]


def recheck_definition(db: Session, user: User, build_id: uuid.UUID, key: str, *, expected_sha256: str) -> dict[str, Any]:
    """C30: check the definition's kept candidate (named by its exact SHA-256) again against the requirement list it was
    judged under: 0 CAD modeling and 0 model calls; the run is appended to ``candidate.checks`` (earlier runs kept).
    ``promotable`` when every requirement passed; the run never saves a revision itself (``saved`` false). The read
    transaction ends before the check; the run is appended under the row lock only while the step keeps that candidate.
    404 ``checkpoint_missing`` / 409 ``checkpoint_mismatch`` / 410 ``candidate_gone`` as :func:`recheck`."""
    import json
    import time

    from sqlalchemy import select

    from .. import policy as exec_policy
    from ..cad.requirements import requirements_sha256
    from ..models import AssemblyBuildStep
    from ..storage import read_blob, save_blob
    from . import revisions as rev_svc
    from .ai_modeling import require_writer
    from .assistant import read_candidate

    row = _definition_step(db, user, build_id, key)
    require_writer(db, user, row.project_id)
    cand = (row.outcome or {}).get("candidate") or {}
    if cand.get("candidate_sha256") != expected_sha256:
        raise AppError(404, "checkpoint_missing", "this definition kept no stored candidate with this STEP SHA-256")
    try:
        reqs = json.loads(read_blob(db, cand["report_ref"])[0])["requirements"]
    except FileNotFoundError:
        raise AppError(410, "candidate_gone", "the kept model's check record is no longer stored",
                       {"sha256": cand["report_ref"]}) from None
    if requirements_sha256(reqs.get("list") or []) != cand.get("requirements_sha256"):
        raise AppError(409, "checkpoint_mismatch", "these requirements are not the ones the candidate was reviewed with",
                       {"mismatched": ["requirements_sha256"]})
    data = read_candidate(db, expected_sha256)
    row_id, by = row.id, str(user.id)
    db.commit()  # end the read transaction: no connection or row is held while the check runs
    t0 = time.monotonic()
    try:
        report = exec_policy.run_check("model.conformance", "standard",
                                       lambda: rev_svc.check_step(data, reqs["list"], mode=reqs.get("mode") or "create"))
    except Exception as exc:  # noqa: BLE001 - a checker crash is an unknown result, never a pass
        report = {"status": "not_evaluated", "error": f"{type(exc).__name__}: {str(exc)[:300]}", "items": []}
    check_s = round(time.monotonic() - t0, 3)
    ref = save_blob(db, json.dumps(report, sort_keys=True, ensure_ascii=False).encode("utf-8"), "application/json")
    row = db.scalar(select(AssemblyBuildStep).where(AssemblyBuildStep.id == row_id).with_for_update())
    now = dict((row.outcome or {}).get("candidate") or {}) if row is not None else {}
    if now.get("candidate_sha256") != expected_sha256:
        raise AppError(409, "checkpoint_mismatch", "the definition's kept candidate changed while it was checked",
                       {"mismatched": ["candidate"]})
    status = report.get("status") if report.get("status") in ("passed", "failed") else "unknown"
    run = {"kind": "recheck", "at": datetime.now(UTC).isoformat(timespec="milliseconds"), "by": by,
           "candidate_sha256": expected_sha256, "requirements_sha256": cand.get("requirements_sha256"),
           "checker_version": report.get("validator_version"), "report_ref": ref, "status": status, "check_s": check_s,
           "cad_modeling_calls": 0, "model_calls": 0, "promotable": status == "passed", "saved": False}
    row.outcome = {**row.outcome, "candidate": {**now, "checks": [*(now.get("checks") or []), run]}}
    return {**run, "report": report}


def _promotable(row: Any, sha: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(candidate, its latest check) of a definition whose kept candidate ``sha`` may be saved: 404
    ``checkpoint_missing`` (no such candidate), 409 ``candidate_saved`` (saved already) or ``recheck_not_passed`` (its
    latest check is not a pass of these bytes against the list the candidate was judged under)."""
    cand = dict(((row.outcome if row is not None else None) or {}).get("candidate") or {})
    if cand.get("candidate_sha256") != sha:
        raise AppError(404, "checkpoint_missing", "this definition kept no stored candidate with this STEP SHA-256")
    if cand.get("saved"):
        raise AppError(409, "candidate_saved", "this candidate is saved already", {"saved": cand["saved"]})
    last = ((cand.get("checks") or [None])[-1]) or {}
    if (last.get("status") != "passed" or last.get("candidate_sha256") != sha
            or last.get("requirements_sha256") != cand.get("requirements_sha256")):
        raise AppError(409, "recheck_not_passed", "a candidate is saved only when its latest recheck passed every requirement",
                       {"last_check": last.get("status")})
    return cand, last


def promote_definition(db: Session, user: User, build_id: uuid.UUID, key: str, *, expected_sha256: str) -> dict[str, Any]:
    """C30 (AC27-P3): save the definition's kept candidate (its exact STEP SHA-256) as a new part revision once its latest
    recheck passed — the stored bytes through the STEP import path (a spec of that base and no op: read back and
    tessellated, nothing modeled, no model call) and ``revisions.create_revision`` (source ``recheck``; its STEP the
    stored bytes, ``checks.conformance`` the passing report, ``checks.recheck`` naming the candidate). The build step
    becomes ``built`` with that part and revision (a later build of the spec reuses it) and the candidate records
    ``saved``. 404 / 409 as :func:`_promotable` (checked again under the step's row lock), 410 ``candidate_gone``."""
    import json

    from sqlalchemy import select

    from ..cad.ops import ModelSpec, StepBase
    from ..models import AssemblyBuildStep, Part
    from ..storage import read_blob
    from . import revisions as rev_svc
    from .ai_modeling import check_summary, require_writer
    from .assemblies import _free_part_number
    from .assistant import read_candidate

    row = _definition_step(db, user, build_id, key)
    require_writer(db, user, row.project_id)
    cand, last = _promotable(row, expected_sha256)
    try:
        reqs = json.loads(read_blob(db, cand["report_ref"])[0])["requirements"]
        report = json.loads(read_blob(db, last["report_ref"])[0])
    except FileNotFoundError:
        raise AppError(410, "candidate_gone", "the kept model's check record is no longer stored",
                       {"sha256": cand["report_ref"]}) from None
    data = read_candidate(db, expected_sha256)
    row_id = row.id
    db.commit()  # end the read transaction: nothing is held while the stored bytes are read back
    spec = ModelSpec(base=StepBase(blob_sha256=expected_sha256), ops=[])
    result = rev_svc.build(spec, data)  # the STEP import path: no op, so no CAD tool job
    if not result.ok:
        raise AppError(422, "import_failed", "the kept candidate could not be read back", {"errors": [e.model_dump() for e in result.errors]})
    # the revision keeps the exact bytes that were checked (checks.conformance.step_sha256 == step_sha), not a re-export
    result.artifacts = result.artifacts.model_copy(update={"step": data})
    row = db.scalar(select(AssemblyBuildStep).where(AssemblyBuildStep.id == row_id).with_for_update())
    cand, last = _promotable(row, expected_sha256)
    brief = cand.get("part") or {}
    part = Part(project_id=row.project_id, number=_free_part_number(db, row.project_id, str(brief.get("number") or key)),
                name=str(brief.get("name") or key)[:200], material=brief.get("material"), owner_id=user.id,
                description=f"definition {key}: its kept candidate, saved after a passing recheck")
    db.add(part)
    db.flush()
    rev = rev_svc.create_revision(
        db, part_id=part.id, user=user, spec=spec, source="recheck", node_run_id=row.node_run_id, result=result,
        note=f"definition {key}: candidate {expected_sha256[:12]} saved after a passing recheck",
        requirements=reqs["list"], checks={"conformance": report, "requirements_sha256": cand["requirements_sha256"],
                                           "mode": reqs.get("mode") or "create",
                                           "recheck": {"candidate_sha256": expected_sha256, "report_ref": last["report_ref"],
                                                       "at": last["at"], "build": str(build_id), "definition": key}})
    saved = {"part_id": str(part.id), "revision_id": str(rev.id), "rev_no": rev.rev_no, "by": str(user.id),
             "at": datetime.now(UTC).isoformat(timespec="milliseconds")}
    row.status, row.part_id, row.revision_id, row.error = "built", part.id, rev.id, None
    row.outcome = {**row.outcome, "check": check_summary(reqs["list"], report), "candidate": {**cand, "saved": saved}}
    return {**saved, "part_number": part.number, "source": "recheck", "candidate_sha256": expected_sha256,
            "cad_modeling_calls": 0, "model_calls": 0}


__all__ = ["admit", "checkpoint", "definition_candidate", "keep_definition_candidate", "promote_definition", "recheck",
           "recheck_definition"]
