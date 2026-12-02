"""One ordered result state for every saved CAD result (DF-R02 / RD-S09; IS-R08 / RD-A02; DF-R05 / RD-A06; DF-R06 / RD-A08).

A projection of what is recorded, never a new verdict: record created → geometry built → saved → checked (passed /
passed limited / failed / skipped, always with its scope) → verified (only after a full pass with nothing unconfirmed)
→ accepted. Each stage is ``done``, ``failed``, ``skipped`` (checked only), ``open`` (can still happen) or
``not_reached`` (an earlier stage did not complete). It is the one source of these words (CAP-08): an object state
(``policy.object_state``) and a delivery's verification derive "verified" from it (:func:`is_verified`).

``status`` is the one headline: ``generated_with_failures`` when a saved result has a failed check, a failed scope
check or another recorded failure (``failures``; a failed check is never behind a "generated" or "passed" headline),
``failed`` when a stage before saving failed, else the last stage reached in order (``accepted`` only once verified:
a person's approval never hides a limited, skipped or open check, D12). ``skipped`` names the checks the
record shows skipped by Turbo (still open). ``summary`` is generated from the same records (the modeling record of a
part, the aggregated tool ledger of an assembly): tools per stage, candidates, repairs and counts; its first line
states a failure first. Agents and cards read this summary; nothing about tools or counts is free text.

K16 (CAP-BHD-11, P09, AC-22): every state also reads its result in separate ``dimensions`` — execution, formal
artifact, coverage, geometry, process, scope, physical assembly, assets, UI, human acceptance, publication — each
pass / fail / unknown / not_assessed / not_applicable / pending with its reason, and ``complete`` only when every
required one passes or does not apply (:func:`dimensions`): a formal revision whose scope check failed is not complete.

RC08-A07: every failure and every ``input_not_covered`` scope reason carries its ``code`` and ``params`` (what the
cards translate) next to the English ``message`` / ``detail`` agents read; a stored state written before them (no
``params``) is shown with its own words, labelled as such, never re-worded as a fact of the current version. RC08-A04: the accepted stage is a person's design-stage decision on exactly
this model revision (:func:`app.services.approvals.design_acceptance`, with who and when); it is never derived from a
check or "verified".

:func:`record` stores the state of an operation's results on ``op.result`` when it reaches a terminal state, and again
when what it reads changes (its request's part-path scope check; a person's recheck or decision on its revision,
:func:`refresh`). A conversation poll reads the stored value and computes nothing.

:func:`reconcile_questions` closes open questions an assembly step answered by evidence (a solved relation, a
positioned instance) and keeps every other one with the reason.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, object_session

from ..models import AiOperation, AssemblyRevision, ModelRevision, Part

STAGES = ("record_created", "geometry_built", "saved", "checked", "verified", "accepted")
CHECK_RESULTS = ("passed", "passed_limited", "failed", "needs_review", "skipped", "pending", "unknown", "not_evaluated", "none")
MODEL_KINDS = ("model_create", "model_modify", "drawing_reconstruct")
#: Mate / instance solve statuses that mean the relation was applied / the instance is placed in its frame.
_SOLVED = ("solved", "redundant")
_POSITIONED = ("fixed", "constrained")

log = logging.getLogger("partroute.result_state")


def _uuid(v: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(v))
    except (TypeError, ValueError):
        return None


def _checked(status: str | None, scope: dict[str, Any] | None) -> tuple[str, str]:
    """(stage state, check result) of a recorded check status."""
    if status == "passed":
        return "done", "passed" if (scope or {}).get("scope") == "full" else "passed_limited"
    if status == "failed":
        return "failed", "failed"
    if status == "skipped_turbo":
        return "skipped", "skipped"
    if status in ("not_requested", "not_evaluated"):
        return "skipped", "not_evaluated"
    if status is None:
        return "skipped", "none"
    if status == "needs_review":  # a modify check with unexplained differences (RD-S10): not a pass, not a failure
        return "open", "needs_review"
    return "open", "pending" if status == "pending" else "unknown"


def project(*, subject: dict[str, Any], policy: str | None, created: bool, built: bool | None, saved: bool,
            check_status: str | None, check_scope: dict[str, Any] | None, verification: dict[str, Any] | None,
            failures: list[dict[str, Any]] | tuple = (), ledger: dict[str, Any] | None = None,
            acceptance: dict[str, Any] | None = None, facts: dict[str, Any] | None = None,
            candidates: dict[str, Any] | None = None, history: dict[str, Any] | None = None) -> dict[str, Any]:
    """The ordered state (module doc). ``built`` None: not known yet (open). ``check_scope``: ``scope`` (full / limited
    / unknown, set for a pass), ``scope_reasons`` and ``mode`` as :func:`app.cad.conformance.report_scope` gives them.
    ``acceptance``: a person's decision on the subject (``status`` accepted / rejected, ``by``, ``at``); else the
    verification's own ``acceptance_status``. ``facts``: what the caller knows beyond the subject for its status
    dimensions (:func:`dimensions`). ``candidates``: the operation's candidate layer (:func:`candidates`)."""
    v = verification or {}
    stages: list[dict[str, Any]] = []
    reached = True
    for stage, ok in (("record_created", created), ("geometry_built", built), ("saved", saved)):
        if not reached:
            stages.append({"stage": stage, "state": "not_reached"})
            continue
        stages.append({"stage": stage, "state": "done" if ok else "failed" if ok is False else "open"})
        reached = bool(ok)
    sc = check_scope or {}
    state, result = _checked(check_status, sc)
    scope = {"scope": (sc.get("scope") or "unknown") if result in ("passed", "passed_limited") else None,
             "reasons": list(sc.get("scope_reasons") or []), "mode": sc.get("mode"),
             **({"checks": sc["checks"]} if isinstance(sc.get("checks"), dict) else {})}
    stages.append({"stage": "checked", "state": state if reached else "not_reached", "result": result, "scope": scope})
    fails = [dict(f) for f in failures]
    if reached and state == "failed" and not any(f.get("code") == "check_failed" for f in fails):
        fails.insert(0, {"code": "check_failed", "message": f"{subject.get('label') or 'the result'}: check failed",
                         "params": {"subject": subject.get("label")}})
    # CAP-08: verified only after a full pass (a limited one says what it did not cover) with nothing unconfirmed and no
    # recorded failure (a failed relation, scope item or missing required item is never behind "verified")
    verified = reached and result == "passed" and not v.get("unverified", True) and not fails
    stages.append({"stage": "verified", "state": "done" if verified else "not_reached" if not reached or state == "failed" else "open",
                   "check_limited": result == "passed_limited", "pending_checks": list(v.get("pending_checks") or []),
                   "unconfirmed": len(v.get("unconfirmed_assumptions") or []), "corrected": len(v.get("corrected_assumptions") or []),
                   "upstream_unverified": bool(v.get("upstream_unverified"))})
    decided = acceptance or {}
    accepted = decided.get("status") or v.get("acceptance_status") or "not_requested"
    stages.append({"stage": "accepted", "acceptance_status": accepted,
                   "state": "not_reached" if not saved else "done" if accepted == "accepted" else "failed" if accepted == "rejected" else "open",
                   **({"by": decided.get("by"), "at": decided.get("at")} if decided else {})})
    if saved and fails:
        status = "generated_with_failures"
    elif any(s["state"] == "failed" for s in stages[:3]):
        status = "failed"
    else:
        status = next((s["stage"] for s in reversed(stages) if s["state"] == "done" and (s["stage"] != "accepted" or verified)),
                      "not_started")
    satisfied = set((v.get("satisfied_checks") or {}).keys())
    skipped = sorted(k for k, st in (v.get("checks") or {}).items() if st == "skipped_turbo" and k not in satisfied)
    out = {"v": 1, "subject": subject, "policy": policy or v.get("execution_policy"), "status": status,
           "stages": stages, "skipped": skipped, "failures": fails}
    if candidates is not None:
        out["candidates"] = candidates
    if history is not None:  # WP01 C04: an earlier generation's delivery, apart from the current failures
        out["history"] = history
    out["summary"] = summary(out, ledger)
    out.update(dimensions(stages, result=result if reached else None, assembly=subject.get("type") == "assembly_revision",
                          facts={"formal": bool(built) and saved, **(facts or {})}))
    return out


# --- K16: the status dimensions of a result (CAP-BHD-11, P09, AC-22) ------------------------------------------------

#: The separate dimensions every result is read in, each projected from what is recorded (never a new verdict).
DIMENSIONS = ("execution", "formal_artifact", "coverage", "geometry", "process", "scope", "physical_assembly", "assets", "ui",
              "human_acceptance", "publication")
DIMENSION_STATES = ("pass", "fail", "unknown", "not_assessed", "not_applicable", "pending")
#: K17: what "complete" needs at the AI target level L1 (a complete geometry draft): every one passes or does not apply.
#: The UI (never observed by the server), a person's acceptance and publication are shown but never required.
REQUIRED = ("execution", "formal_artifact", "coverage", "geometry", "process", "scope", "physical_assembly", "assets")
_CHECK_DIMENSION = {"passed": "pass", "passed_limited": "pass", "failed": "fail", "needs_review": "pending", "pending": "pending",
                    "unknown": "unknown", "skipped": "not_assessed", "not_evaluated": "not_assessed", "none": "not_assessed"}
_ORDER = ("fail", "pending", "unknown", "not_assessed", "pass")  # the worst of several results first


def _dim(state: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"state": state, **({"reason": reason} if reason else {}), **extra}


def _check_dim(result: str | None) -> dict[str, Any]:
    """A check result (CHECK_RESULTS) as a dimension: a limited pass passes what it checked and says ``limited``."""
    state = _CHECK_DIMENSION.get(str(result), "not_assessed")
    return _dim(state, "limited" if result == "passed_limited" else None if state in ("pass", "fail") else str(result or "none"))


def dimensions(stages: list[dict[str, Any]], *, result: str | None, assembly: bool, facts: dict[str, Any]) -> dict[str, Any]:
    """K16: ``{dimensions: {name: {state, reason?, …}}, complete, blocking}`` of a result — one projection over its
    stages and the ``facts`` its caller holds: ``execution`` ({status, code} of the operation), ``formal`` (a saved
    revision with its stored geometry) and ``grade`` (AC22, a model revision's delivery grade,
    ``scope_contract.grade_of``: only ``formal`` — or ``unknown``, saved before grades — is a formal artifact; a
    ``reference`` or ``candidate`` one is saved under its own grade, which the dimension names),
    ``scope_check`` (the request's report; ``{"status": "pending"}`` while the
    request runs; None: no scope applies), ``delivery`` (an assembly request's delivery value: its scope check and the
    ``dimensions`` its truth table states for coverage and assets), ``coverage`` (the assembly's coverage status),
    ``physical`` (its physical checks read live, :func:`app.services.verification.physical_dimension`), ``upstream``
    (the part revisions it is made of whose own check did not pass in full) and ``publication`` (the asset version's
    publish state, where the caller reads it). ``complete``: every :data:`REQUIRED` dimension passes or does not apply;
    ``blocking`` names the others; an AI assembly delivery also gets ``level`` / ``target_level`` (K17)."""
    by = {s["stage"]: s for s in stages}
    failed = any(by[k]["state"] == "failed" for k in ("record_created", "geometry_built", "saved") if k in by)
    run = facts.get("execution") or {}
    status = run.get("status")
    if status is not None:
        execution = (_dim("pass") if status == "succeeded" else _dim("fail", run.get("code") or (status if status == "cancelled" else None))
                     if status in ("failed", "cancelled") else _dim("pending", str(status)))
    else:
        execution = _dim("pass") if by.get("saved", {}).get("state") == "done" else _dim("fail") if failed else _dim("pending")
    grade = facts.get("grade")
    formal = (_dim("pass") if facts.get("formal") and grade in (None, "formal", "unknown")
              else _dim("fail", str(grade)) if facts.get("formal")  # saved as a reference / candidate: not formal
              else _dim("fail", "not_saved") if failed or status in ("failed", "cancelled") else _dim("pending", "not_saved"))
    delivery = facts.get("delivery") if isinstance(facts.get("delivery"), dict) else None
    sc = facts.get("scope_check")
    sc = (delivery or {}).get("scope_check") if sc is None and delivery else sc
    if not isinstance(sc, dict):
        scope = _dim("not_applicable", "no_scope")
    elif sc.get("status") in ("passed", "failed"):
        scope = _dim("pass") if sc["status"] == "passed" else _dim("fail", "scope_check_failed", items=list(dict.fromkeys(
            str(f.get("item") or f["code"]) for f in map(_scope_item, scope_failures(sc)))))
    elif sc.get("status") == "pending":
        scope = _dim("pending", "request_running")
    else:
        scope = _dim("not_applicable" if sc.get("reason") == "no_scope" else "not_assessed", str(sc.get("reason") or "not_covered"))
    # assets: every deliverable the request owes (the scope check's required / default items) is there; without a
    # scope check a result owes its own formal model
    owed = [i for i in (sc or {}).get("items") or [] if isinstance(i, dict) and i.get("check") == "deliverable"
            and i.get("requirement") in ("required", "default") and isinstance(i.get("expected"), dict)]
    missing = list(dict.fromkeys(next(iter(i["expected"])) for i in owed if not i.get("actual")))
    # WP01 C03: a request whose scope owes a delivery and has none bound to this revision cannot pass on its formal
    # model (whether its STEP file is written is the asset ledger's ``step``: an assembly STEP is exported on demand)
    assets = (_dim("fail", "missing", items=missing) if missing else _dim("pass") if owed
              else _dim("not_assessed", "no_delivery_for_revision") if (sc or {}).get("reason") == "no_delivery"
              else {**formal, "reason": "formal_model_only"} if formal["state"] == "pass" else formal)
    accepted = by.get("accepted", {}).get("acceptance_status") or "not_requested"
    publication = facts.get("publication")
    dims: dict[str, dict[str, Any]] = {
        "execution": execution, "formal_artifact": formal, "coverage": _dim("not_applicable", "single_part"),
        "geometry": _check_dim(result), "process": _dim("not_applicable", "no_process_contract"), "scope": scope,
        "physical_assembly": _dim("not_applicable", "single_part"), "assets": assets, "ui": _dim("unknown", "not_observed"),
        "human_acceptance": _dim("pass") if accepted == "accepted" else _dim("fail", "rejected") if accepted == "rejected"
        else _dim("not_assessed", "not_requested") if accepted == "not_requested" else _dim("pending", str(accepted)),
        "publication": _dim("pass") if publication == "published" else _dim("fail", "deprecated") if publication == "deprecated"
        else _dim("pending", str(publication)) if publication else _dim("not_assessed", "no_asset"),
    }
    if assembly:
        coverage = facts.get("coverage")
        dims["coverage"] = (_dim("pass") if coverage == "complete" else _dim("fail", "target_incomplete") if coverage
                            else _dim("not_applicable", "no_target"))
        dims["physical_assembly"] = dict(facts.get("physical") or _dim("not_assessed", "no_checks"))
        # its own required checks and the part revisions it is made of whose own check did not pass in full: the worst
        dims["geometry"] = min([_check_dim(result), *(
            _check_dim(_checked(i.get("check_status"), {"scope": "limited" if i.get("check_limited") else "full"})[1])
            for i in facts.get("upstream") or [] if i.get("type") == "model_revision")], key=lambda d: _ORDER.index(d["state"]))
        if delivery is not None:  # the delivery truth table states its coverage and files (an older delivery: none)
            told = delivery.get("dimensions") if isinstance(delivery.get("dimensions"), dict) else {}
            for name in ("coverage", "assets"):
                d = told.get(name)
                dims[name] = dict(d) if isinstance(d, dict) and d.get("state") in DIMENSION_STATES else _dim("not_assessed", "no_dimensions")
    for name in REQUIRED:
        dims[name]["required"] = True
    blocking = [n for n in REQUIRED if dims[n]["state"] not in ("pass", "not_applicable")]
    out = {"dimensions": dims, "complete": not blocking, "blocking": blocking}
    if assembly and delivery is not None:  # K17: an AI assembly delivery targets L1; short of complete it is L0 (never L2/L3)
        out.update(level="L0" if blocking else "L1", target_level="L1")
    return out


def is_verified(state: dict[str, Any] | None) -> bool:
    """The one test of "verified" (CAP-08) every other carrier derives from (``policy.object_state``, a delivery's
    verification): the state's verified stage is done."""
    return any(s.get("stage") == "verified" and s.get("state") == "done" for s in (state or {}).get("stages") or [])


def delivered_states(db: Session, rev: AssemblyRevision | None, part_revs: list[ModelRevision] | tuple = ()) -> list[dict[str, Any]]:
    """The result state of every revision a delivery holds: its assembly revision (whose verification covers every part
    of its tree) and each unique part revision in ``part_revs`` — the caller passes only the parts the assembly does not
    cover (delivered outside it, or every part when there is no assembly)."""
    return ([of_assembly_revision(db, rev)] if rev is not None else []) + [of_revision(p) for p in {p.id: p for p in part_revs}.values()]


def delivered_verified(states: list[dict[str, Any]], source_checks: list[dict[str, Any]] | tuple = ()) -> bool:
    """Whether everything a delivery holds is verified: every delivered revision by its own state (:func:`is_verified`,
    :func:`delivered_states`; an assembly revision is verified only with every part it is made of, so the request and
    the revision read one verdict) and every delivered drawing package whose check passed (``source_checks``)."""
    packages = [s for s in source_checks if isinstance(s, dict) and s.get("type") == "drawing_package"]
    return bool(states) and all(is_verified(s) for s in states) and all(s.get("check_status") == "passed" for s in packages)


#: How a result whose own check did not pass in full is named (CHECK_RESULTS): in a delivery's check line and in an
#: assembly pass's ``input_not_covered`` reasons.
_NOT_COVERED = {"none": "not run (no requirement list)", "not_evaluated": "not evaluated", "skipped": "skipped by Turbo",
                "pending": "pending", "unknown": "unknown", "needs_review": "needs review", "passed_limited": "limited pass",
                "failed": "failed"}


def check_line(check_status: str | None, states: list[dict[str, Any]] | tuple = (),
               source_checks: list[dict[str, Any]] | tuple = ()) -> str:
    """The delivery's check in one line, never a bare pass (CAP-08): a pass is ``full`` only when every delivered result's
    check (:func:`delivered_states`: the assembly revision's, which covers every part it is made of, and each part
    delivered outside it) and every delivered drawing package passed in full, else ``limited`` with what it does not
    cover — a limited pass with its reasons, a result or package whose check did not pass."""
    if check_status != "passed":
        return f"Check: {check_status}."
    labels = {str(s.get("id")): s.get("label") for s in source_checks if isinstance(s, dict)}
    gaps: list[str] = []
    for st in states:
        subject = st.get("subject") or {}
        label = labels.get(str(subject.get("id"))) or subject.get("label")
        checked = next((s for s in st.get("stages") or [] if s.get("stage") == "checked"), {})
        result, scope = checked.get("result"), checked.get("scope") or {}
        if result == "passed_limited":
            reasons = [str(r.get("detail") or r.get("code")) for r in scope.get("reasons") or []]
            gaps.append(f"{label} limited: " + (", ".join(reasons) or f"scope {scope.get('scope')}"))
        elif result != "passed":
            gaps.append(f"{label} check {_NOT_COVERED.get(str(result), str(result))}")
    gaps += [f"{s.get('label')} check {s.get('check_status')}" for s in source_checks
             if isinstance(s, dict) and s.get("type") == "drawing_package" and s.get("check_status") != "passed"]
    return "Check: passed (scope " + (f"limited; not covered: {'; '.join(gaps)}" if gaps else "full") + ")."


def _ledger_of_record(rec: dict[str, Any] | None) -> dict[str, Any] | None:
    """The single-part form of the assembly tool ledger, from one modeling record (the ledger's own per-record
    extraction, :func:`app.services.assemblies.record_tally`)."""
    from .assemblies import LEDGER_COUNTS, record_tally

    t = record_tally(rec)
    if t is None:
        return None
    return {"v": 1, "parts": 1, "with_record": 1, "without_record": 0,
            "stages": {"modeling": list(dict.fromkeys(t["tools"])), "repair": t["repair_tools"]},
            "tools": list(dict.fromkeys(t["tools"] + t["repair_tools"])), **{k: t[k] for k in LEDGER_COUNTS},
            "statuses": {str(t["status"]): 1}}


def lead_line(status: str | None, failures: list[dict[str, Any]] | tuple) -> str:
    """The first line of a summary (IS-R08): the headline, with the recorded failures named first when there are any."""
    named = "; ".join(str(f.get("message") or f.get("code")) for f in list(failures)[:5])
    if status == "generated_with_failures":
        return f"Generated with failures: {named}."
    return f"Status: {str(status).replace('_', ' ')}" + (f"; failed: {named}." if failures else ".")


def history_lines(history: dict[str, Any] | None) -> list[str]:
    """WP01 C04: what an earlier generation's delivery recorded, never as a current cause — first what the current
    revision now holds of it (``Recovered in A2: …``), then its failures labelled with the revision it is bound to and its
    attempt (``History (DL-7, bound to A1, attempt 1; not A2): …``)."""
    if not isinstance(history, dict):
        return []
    out = []
    now = history.get("current_label") or "this revision"
    if history.get("recovered"):
        out.append(f"Recovered in {now}: " + "; ".join(
            f"{r['key']} {r.get('name') or ''}".strip() + (f" (BOM item {r['bom_item']} ×{r['quantity']})" if r.get("bom_item") else
                                                          f" (×{r['quantity']})" if r.get("quantity") else "")
            for r in history["recovered"]) + ".")
    if history.get("failures"):
        attempt = history.get("attempt")
        out.append(f"History ({history.get('label') or 'delivery'}, bound to {history.get('revision_label') or 'another revision'}, "
                   + (f"attempt {attempt}" if attempt is not None else "attempt unknown") + f"; not {now}): "
                   + "; ".join(str(f.get("message") or f.get("code")) for f in history["failures"][:6]) + ".")
    return out


def summary(state: dict[str, Any], ledger: dict[str, Any] | None) -> dict[str, Any]:
    """The delivery summary generated from the records (DF-R06): structured ``facts`` for the cards and ``lines`` (plain
    English) for agents. The first line states the headline; with failures it names them (:func:`lead_line`)."""
    from .assemblies import LEDGER_COUNTS

    lines = [lead_line(state.get("status"), state.get("failures") or [])]
    checked = next((s for s in state.get("stages") or [] if s["stage"] == "checked"), None)
    if checked is not None and checked["state"] != "not_reached":
        sc = (checked.get("scope") or {}).get("scope")
        lines.append(f"Check: {checked['result'].replace('_', ' ')}" + (f" (scope {sc})" if sc else "") + ".")
    if state.get("skipped"):
        lines.append("Skipped by Turbo (open): " + ", ".join(state["skipped"]) + ".")
    if (line := candidate_line(state.get("candidates"))) is not None:
        lines.append(line)
    lines += history_lines(state.get("history"))
    facts: dict[str, Any] | None = None
    if ledger:
        st = ledger.get("stages") or {}
        facts = {k: ledger.get(k) for k in ("parts", "built", "reused", "with_record", "without_record", "tools", *LEDGER_COUNTS)
                 if k in ledger}
        facts["stages"] = {"modeling": list(st.get("modeling") or []), "repair": list(st.get("repair") or [])}
        if ledger.get("with_record"):
            lines.append("Tools used: modeling " + (", ".join(facts["stages"]["modeling"]) or "none recorded")
                         + ("; repair " + ", ".join(facts["stages"]["repair"]) if facts["stages"]["repair"] else "") + ".")
            # RC08-A03: only a feature repair (H2) of a failed operation is a repair; routine shape heals (H1) and
            # modify edits (H3) are counted apart
            lines.append(f"Candidates {ledger.get('candidates', 0)} · tool jobs {ledger.get('tool_jobs', 0)} · repairs accepted "
                         f"{ledger.get('repairs_accepted', 0)} of {ledger.get('repairs_tried', 0)}"
                         + (f" · routine heals {ledger['routine_heals']}" if ledger.get("routine_heals") else "")
                         + (f" · edits {ledger['edits']}" if ledger.get("edits") else "") + ".")
        if ledger.get("parts", 1) > 1 or ledger.get("built") is not None:
            counts = [f"{ledger.get('parts', 0)} part revision(s)"]
            if ledger.get("built") is not None and ledger.get("reused") is not None:
                counts.append(f"{ledger['built']} built in this run, {ledger['reused']} reused")
            if ledger.get("without_record"):
                counts.append(f"{ledger['without_record']} without a modeling record")
            lines.append("Parts: " + ", ".join(counts) + ".")
    return {"lines": lines, "facts": facts}


def of_revision(rev: ModelRevision, *, verification: dict[str, Any] | None = None,
                failures: list[dict[str, Any]] | tuple = (), facts: dict[str, Any] | None = None,
                candidates: dict[str, Any] | None = None) -> dict[str, Any]:
    """The state of a saved model revision (its own record, check, verification; summary from its modeling record).
    The checked stage reads the newest verdict: when the live verification's combined status is a verdict (passed /
    failed, a person's later standard recheck included), it and the scope of the newest conformance record replace the
    creation report's, so the revision, its drawings, assemblies and labels read one verdict (CAP-08). The accepted
    stage is a person's design-stage decision on exactly this revision (RC08-A04). Its formal artifact reads the delivery
    grade stored at its save (AC22, :func:`dimensions`)."""
    from ..cad.scope_contract import grade_of
    from .approvals import design_acceptance
    from .revisions import check_scope, check_status, source_review_scope
    from .verification import revision_verification

    v = verification if verification is not None else revision_verification(rev)
    checks = rev.checks if isinstance(rev.checks, dict) else {}
    status, scope = check_status(rev), check_scope(rev)
    if v.get("check_status") in ("passed", "failed"):
        status = v["check_status"]
        scope = source_review_scope(dict((v.get("check_scopes") or {}).get("model.conformance") or {}), checks.get("source_review"))
    return project(subject={"type": "model_revision", "id": str(rev.id), "label": f"R{rev.rev_no}"},
                   policy=checks.get("execution_policy"), created=True, built=bool(rev.step_sha or rev.mesh_sha), saved=True,
                   check_status=status, check_scope=scope, verification=v, failures=failures,
                   ledger=_ledger_of_record(checks.get("engine")),
                   acceptance=design_acceptance(object_session(rev), rev),
                   facts={"formal": rev.status == "ready" and bool(rev.step_sha), "grade": grade_of(checks), **(facts or {})},
                   candidates=candidates)


def _published(db: Session, asset_type: str, row_id: Any) -> str | None:
    """The publish state of the asset version of a saved revision (None: not registered as an asset)."""
    from .assets import version_for

    v = version_for(db, asset_type, row_id)
    return v.publish_state if v is not None else None


def _end(e: dict[str, Any] | None) -> str:
    e = e or {}
    return "/".join(e.get("names") or e.get("path") or []) or str(e.get("part_key"))


def _pair_label(rec: dict[str, Any]) -> str:
    return f"{_end(rec.get('a'))} ↔ {_end(rec.get('b'))}"


#: How an overlap of a failed interference check is qualified (its record's ``code``).
_OVERLAP_NOTES = {"declared_max_exceeded": " (over its declared maximum)", "declared_invalid": " (declaration without a valid maximum)",
                  "undeclared_region": " (a second region its declaration does not cover)"}


def _failed_findings(name: str, rec: dict[str, Any]) -> list[dict[str, Any]]:
    """What failed in one check record, each with its ``code`` and params (RC08-A07): each overlap of an interference
    (``declared``: a declared one over its maximum or without a valid one), each failed relation of the mate check
    (``mate``, its id and status) and each unplaced instance — so a failed relation is named as a relation, never as a
    missing part (CAP-08)."""
    if name == "assembly.interference":
        return [{"code": "overlap", "a": _end(c.get("a")), "b": _end(c.get("b")), "volume_mm3": c.get("volume_mm3"),
                 "declared": c.get("code") if c.get("code") in _OVERLAP_NOTES else None} for c in rec.get("interferences") or []]
    if name == "assembly.mate_residual":
        return ([{"code": "mate", "mate_id": p.get("mate_id"), "status": p.get("status")} for p in rec.get("problems") or []
                 if isinstance(p, dict)] + [{"code": "unplaced", "instance": i} for i in rec.get("unplaced") or []])
    return []


def _finding_text(f: dict[str, Any]) -> str:
    """One finding in the English agents read."""
    if f["code"] == "overlap":
        return f"{f['a']} ↔ {f['b']} {f['volume_mm3']} mm³" + _OVERLAP_NOTES.get(str(f.get("declared")), "")
    return f"mate {f['mate_id']} {f['status']}" if f["code"] == "mate" else f"instance {f['instance']} unplaced"


def assembly_failures(rev: AssemblyRevision, per: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Every failed engineering check of an assembly revision (latest records; ``per``: name → status when already
    read) with what failed in it (:func:`_failed_findings`, the first three)."""
    checks = rev.checks if isinstance(rev.checks, dict) else {}
    per = per if per is not None else {k: str(((v or {}).get("latest") or {}).get("status")) for k, v in checks.items()}
    out = []
    for name, st in per.items():
        if st == "failed":
            found = _failed_findings(name, (checks.get(name) or {}).get("latest") or {})[:3]
            out.append({"code": "check_failed", "check": name, "message": f"A{rev.rev_no} {name} failed"
                        + (": " + "; ".join(_finding_text(f) for f in found) if found else ""),
                        "params": {"subject": f"A{rev.rev_no}", "check": name, "findings": found}})
    return out


def physical_line(physical: dict[str, Any] | None) -> str | None:
    """AC17: the saved revision's physical checks in one line — whether they ran to the end on its current fingerprint,
    then the engineering verdict apart, with what keeps it open (``verification.physical_dimension``)."""
    run, eng = (physical or {}).get("check_run"), (physical or {}).get("engineering")
    if not isinstance(run, dict) or not isinstance(eng, dict):
        return None
    return (f"Physical checks: run {run.get('status')}" + (f" ({run.get('pairs_checked')} of {run.get('candidate_pairs')} candidate "
            f"pairs)" if run.get("candidate_pairs") is not None else "") + f"; engineering {eng.get('verdict')}"
            + (f" ({', '.join(eng.get('open') or [])})" if eng.get("open") else "") + ".")


def delivery_summary(*, state: str, check_status: str | None, source_checks: list[dict[str, Any]], scope_report: dict[str, Any],
                     ledger: dict[str, Any] | None, rev: AssemblyRevision | None, missing: list[dict[str, Any]] | tuple = (),
                     states: list[dict[str, Any]] | tuple = (), physical: dict[str, Any] | None = None) -> dict[str, Any]:
    """The summary a delivery records (``manifest.summary``): its state first (with every failure when it was generated
    with failures), the check status with its scope (:func:`check_line` over the delivered ``states``), the physical
    check run apart from the engineering verdict (:func:`physical_line`), the scope check and the tool ledger of its
    parts."""
    fails = (assembly_failures(rev) if rev is not None else []) + delivery_failures(
        {"scope_check": scope_report, "verification": {"source_checks": source_checks}, "missing": list(missing)})
    out = summary({"status": state, "failures": fails, "stages": [], "skipped": []}, ledger)
    out["lines"][1:1] = [check_line(check_status, states, source_checks), *filter(None, [physical_line(physical)]),
                         f"Scope check: {scope_report.get('status')}."]
    out["failures"] = fails
    return out


def declared_overlap_reasons(inter: dict[str, Any]) -> list[dict[str, Any]]:
    """The scope reasons a pass with declared embeddings carries (``passed_limited``, CAP-08 / ISS-09 / A08-09): each
    embedding with its two ends (``a`` / ``b`` as the check record names them), its measured volume and its declared
    maximum — the detail "a ↔ b: measured X mm³ ≤ limit Y mm³", the words every carrier shows — never "no overlap"."""
    out = []
    for c in inter.get("declared_overlaps") or []:
        cap, key = (c.get("declared") or {}).get("max_volume_mm3"), (c.get("declared") or {}).get("key")
        out.append({"code": "declared_overlap", "a": c.get("a"), "b": c.get("b"), "volume_mm3": c.get("volume_mm3"), "max_volume_mm3": cap,
                    "key": key, "detail": f"{_pair_label(c)}: measured {c.get('volume_mm3')} mm³ ≤ limit {cap} mm³ (declared {key})"})
    return out


def input_scope_reasons(v: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What an assembly pass does not cover in what it is made of (CAP-08), from its verification's
    ``upstream_unverified`` items: each part revision whose own check did not pass in full (no checks, a limited pass,
    an open check) and each child assembly with open checks of its own — a pass over unchecked parts is never full."""
    out = []
    for i in ((v or {}).get("upstream_unverified") or {}).get("items") or []:
        st = i.get("check_status")
        result = _checked(st, {"scope": "limited" if i.get("check_limited") else "full"})[1] if st is not None else "passed"
        if i.get("type") == "model_revision" and result != "passed":
            what, how = f"{i.get('part_number') or 'part'} R{i.get('rev_no')}", "check " + _NOT_COVERED.get(result, result)
            params = {"subject": what, "result": result}
        elif i.get("type") == "assembly_revision" and i.get("pending_checks"):
            what, how = f"A{i.get('rev_no')}", "open checks " + ", ".join(i["pending_checks"])
            params = {"subject": what, "checks": list(i["pending_checks"])}
        else:
            continue
        out.append({"code": "input_not_covered", "detail": f"{what} {how}", "params": params, "revision_id": i.get("id")})
    return out


def of_assembly_revision(db: Session, rev: AssemblyRevision, *, verification: dict[str, Any] | None = None,
                         ledger: dict[str, Any] | None = None, failures: list[dict[str, Any]] | tuple = (),
                         facts: dict[str, Any] | None = None, history: dict[str, Any] | None = None) -> dict[str, Any]:
    """The state of a saved assembly revision: its required engineering checks (each failed one is a failure, an
    interference names its overlaps; declared embedded overlaps make a pass ``limited`` with their volumes, and so does
    a part or child assembly whose own check did not pass in full, :func:`input_scope_reasons`) and, when the caller has
    it, the tool ledger aggregated over its parts (never rebuilt here: no ledger, no ledger facts). K16: its frozen
    coverage and its physical checks read live (a later ``run_checks`` shows at once)."""
    from .verification import assembly_verification, physical_dimension

    v = verification if verification is not None else assembly_verification(db, rev)
    per = v.get("checks") or {}
    inter = ((rev.checks or {}).get("assembly.interference") or {}).get("latest") or {}
    fails = assembly_failures(rev, per) + list(failures)
    reasons = declared_overlap_reasons(inter) + input_scope_reasons(v)
    scope = {"scope": "limited" if reasons else "full", "scope_reasons": reasons, "checks": per}
    coverage = ((rev.spec_ref or {}).get("coverage") or {}).get("status")
    return project(subject={"type": "assembly_revision", "id": str(rev.id), "label": f"A{rev.rev_no}"},
                   policy=rev.execution_policy, created=True, built=rev.status == "ready", saved=True,
                   check_status=rev.check_status, check_scope=scope, verification=v, failures=fails, ledger=ledger,
                   facts={"coverage": coverage, "upstream": ((v.get("upstream_unverified") or {}).get("items") or []),
                          "physical": physical_dimension(db, rev, target_complete=None if coverage is None else coverage == "complete"),
                          **(facts or {})}, history=history)


def _stored(db: Session, sha: str | None) -> str:
    """Whether a registered blob's bytes are in the store now (C03: "downloadable" needs the file, not only its sha):
    ``available`` / ``gone``, ``unknown`` when the store does not answer. One check per asset of a completion."""
    from .. import storage
    from ..models import Blob

    row = db.get(Blob, sha) if sha else None
    if row is None:
        return "gone"
    try:
        return "available" if storage.blob_store().exists(row.storage_key) else "gone"
    except Exception:  # noqa: BLE001 - an unreachable store is no answer, never "available"
        log.exception("blob store did not answer for %s", sha)
        return "unknown"


def _rev_label(db: Session, rid: Any) -> str | None:
    rev = db.get(AssemblyRevision, _uuid(rid)) if _uuid(rid) else None
    return f"A{rev.rev_no}" if rev is not None else None


def _package_label(p: Any, rev: AssemblyRevision) -> str:
    """A package as a person names it (``AD1v1``); a sub-assembly's with the assembly and revision it is drawn from."""
    src = ((p.manifest or {}).get("source") or {}) if p.assembly_revision_id != rev.id else {}
    return " ".join(filter(None, (f"AD{p.number}v{p.version}", src.get("assembly_number"), src.get("revision_label"))))


def asset_ledger(db: Session, rev: AssemblyRevision, delivery: dict[str, Any] | None, steps: list[dict[str, Any]],
                 items: list[Any]) -> dict[str, Any]:
    """WP01 C05 (AC02 / AC03): the deterministic ledger of what the operation's current assembly revision really has —
    the one source a completion, its receipt and the coverage table state assets from (the model's text never is):

    ``revision`` (id, label, coverage counts: target / installed / arranged only / without geometry, the latest status of
    each engineering check, the interference count); ``structure`` ``saved``; ``step`` — the canonical STEP: ``exported``
    (``step_sha`` and its bytes in the store), ``gone`` (sha kept, file not in the store), ``missing`` (no sha) or
    ``unknown`` (the store did not answer), with its protocol when a registered export of the same file states it;
    ``derived`` — the other registered STEP exports (protocol, sha, availability); ``drawings`` — the current drawing
    packages (the revision's that no newer layout version or continuation replaced, and the sub-assembly packages of the
    current drawings value) with their own check and verification flags; ``delivery`` — the delivery bound to it
    (``delivery``: the operation's own, already checked for binding) or ``{state: none}``; ``history`` — the result
    ``items`` that are not current (``assistant._result``: every earlier attempt's product and one bound to another
    revision, the request's one history), each with its row, label, attempt and bound revision."""
    from ..models import AssemblyDrawing, DerivedExport

    cov = ((rev.spec_ref or {}).get("coverage") or {}) if isinstance(rev.spec_ref, dict) else {}
    target = int((cov.get("target") or {}).get("instances") or 0)
    installed = int((cov.get("placed") or {}).get("instances") or 0)
    arranged = int((cov.get("arranged") or {}).get("instances") or 0)
    checks = rev.checks if isinstance(rev.checks, dict) else {}
    latest = {k: (v or {}).get("latest") or {} for k, v in checks.items() if isinstance(v, dict)}
    exports = list(db.scalars(select(DerivedExport).where(DerivedExport.subject_kind == "assembly_revision", DerivedExport.subject_id == rev.id,
                                                          DerivedExport.kind == "step").order_by(DerivedExport.created_at)))
    same = next((e.protocol for e in exports if e.blob_sha == rev.step_sha), None)
    stored = _stored(db, rev.step_sha) if rev.step_sha else None
    step = ({"state": "missing"} if stored is None else
            {"state": "exported" if stored == "available" else stored, "sha256": rev.step_sha, "protocol": same, "role": "canonical"})
    # the current package set: the revision's packages no other one replaced (a newer layout version: ``parent_id``; a
    # continuation of a partial one: ``resumed_from_id``) and the sub-assembly packages of the current drawings value
    drawn = next((s.get("value") for s in steps if s.get("node_id") == "drawings" and isinstance(s.get("value"), dict)
                  and str(s.get("assembly_revision_id")) == str(rev.id)), None) or {}
    subs = [u for x in drawn.get("subassembly_packages") or [] if isinstance(x, dict) and (u := _uuid(x.get("package_id")))]
    rows = list(db.scalars(select(AssemblyDrawing).where(or_(AssemblyDrawing.assembly_revision_id == rev.id, AssemblyDrawing.id.in_(subs)))
                           .order_by(AssemblyDrawing.number, AssemblyDrawing.version)))
    replaced = {p.parent_id for p in rows} | {p.resumed_from_id for p in rows}
    packages = [p for p in rows if p.id not in replaced]
    history = [{"kind": i.get("asset_type"), "id": i.get("row_id"), "node_id": i.get("node_id"), "attempt": i.get("attempt"),
                "label": i.get("label"), "bound_revision_id": i.get("bound_revision_id"), "bound_label": i.get("bound_revision_label")}
               for i in items if isinstance(i, dict) and i.get("current") is False]
    return {
        "v": 1,
        "revision": {"id": str(rev.id), "label": f"A{rev.rev_no}",
                     "coverage": {"status": cov.get("status"), "target": target, "installed": installed, "arranged_only": arranged,
                                  "without_geometry": max(target - installed - arranged, 0)} if cov else None,
                     "checks": {k: v.get("status") for k, v in latest.items()},
                     "interference_count": (latest.get("assembly.interference") or {}).get("interference_count")},
        "structure": "saved" if rev.status == "ready" else str(rev.status),
        "step": step,
        "derived": [{"protocol": e.protocol, "sha256": e.blob_sha, "state": _stored(db, e.blob_sha)} for e in exports if e.blob_sha != rev.step_sha],
        "drawings": [{"package_id": str(p.id), "label": _package_label(p, rev), "completeness": p.completeness, "check_status": p.check_status,
                      "unverified": bool((p.verification or {}).get("unverified", True)),
                      "upstream_unverified": bool((p.verification or {}).get("upstream_unverified")),
                      "warnings": len(p.warnings or [])} for p in packages],
        "delivery": ({"state": delivery.get("completeness") or delivery.get("state"), "id": delivery.get("delivery_id"),
                      "label": delivery.get("number"), "bound_revision_id": str(rev.id)} if isinstance(delivery, dict) else {"state": "none"}),
        "history": history,
    }


def _history(db: Session, rev: AssemblyRevision, old: dict[str, Any] | None, attempt: Any, assembly: dict[str, Any] | None,
             current: list[dict[str, Any]]) -> dict[str, Any] | None:
    """WP01 C04: a delivery of another revision or of an earlier attempt (``old``) as history: its failures with the
    revision it is bound to and the attempt that made it, and each definition it lacked that the current revision now
    holds (``recovered``: built in the current assembly step, no current failure names it, with its BOM item and total
    quantity). None without one."""
    if not isinstance(old, dict):
        return None
    fails = delivery_failures(old)
    now = {f.get("key") for f in current if f.get("key")}
    defs = {d.get("key"): d for d in (assembly or {}).get("definitions") or [] if isinstance(d, dict)}
    bom = {str(r.get("def_key")): r for r in ((rev.bom or {}).get("flattened") or []) if isinstance(r, dict)}
    recovered = []
    for f in fails:
        d = defs.get(f.get("key"))
        if not f.get("key") or f["key"] in now or not d or d.get("status") != "built":
            continue
        row = bom.get(str(d.get("revision_id"))) or {}
        recovered.append({"key": f["key"], "name": d.get("name"), "revision_id": d.get("revision_id"), "bom_item": row.get("item"),
                          "quantity": row.get("total_quantity") or row.get("quantity") or d.get("quantity")})
    bound = old.get("assembly_revision_id")
    return {"kind": "delivery", "id": old.get("delivery_id"), "label": old.get("number"), "revision_id": str(bound) if bound else None,
            "revision_label": _rev_label(db, bound), "attempt": attempt, "current_label": f"A{rev.rev_no}", "failures": fails,
            "recovered": recovered}


def _chain_value(result: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    for s in ((result.get("chain") or {}).get("steps") or []):
        if isinstance(s, dict) and s.get("node_id") == node_id and isinstance(s.get("value"), dict):
            return s["value"]
    return None


def scope_failures(check: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The failed items of a scope check (``orchestration.scope_check``) that are differences from the scope: a delivered
    item whose status is its check result (``check_result``) is in scope — its check names its own failure."""
    return [i for i in (check or {}).get("items") or [] if isinstance(i, dict) and i.get("status") == "failed" and not i.get("check_result")]


def _scope_item(i: dict[str, Any]) -> dict[str, Any]:
    """One failed scope check item as code + params (RC08-A07): what the scope asked and what the result holds (a name
    item keeps its ``subject``: ``instance`` for a requested instance name; a group component its own code)."""
    e, a, check = i.get("expected"), i.get("actual"), str(i.get("check"))
    if check == "deliverable" and isinstance(e, dict) and e:
        item, state = next(iter(e.items()))
        return {"code": check, "item": item, "requirement": state, "delivered": bool(a)}
    if check == "component" and isinstance(e, dict) and i.get("code") in ("component_group", "scope_resolution_failed"):
        # AC19: a group reference by the IDs of its spec version, or why it could not be compared (never "found 0")
        return {"code": i["code"], "name": e.get("name"), "group": e.get("group"),
                **({"definitions": e.get("definitions"), "instances": e.get("instances"), "actual": a} if isinstance(a, dict) else {})}
    if check == "component" and isinstance(e, dict):
        return {"code": check, "name": e.get("name"), "count": e.get("count"), "found": a.get("count") if isinstance(a, dict) else None}
    if check == "reuse" and isinstance(e, dict) and isinstance(a, dict):
        return {"code": check, "count": e.get("reused"), "found": a.get("reused"), "built": a.get("built")}
    # structure / topology / name: the two values
    return {"code": check, "expected": e, "actual": a, **({"subject": i["subject"]} if i.get("subject") else {})}


def delivery_failures(value: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The failures a delivery (its port value / brief) records beyond its assembly's own checks: a failed scope check
    and every other delivered source whose check failed."""
    if not isinstance(value, dict):
        return []
    out: list[dict[str, Any]] = []
    sc = value.get("scope_check") or {}
    failed = scope_failures(sc)
    if sc.get("status") == "failed":
        out.append({"code": "scope_check_failed", "message": "result differs from the request scope: "
                    + "; ".join(str(i.get("message")) for i in failed), "params": {"items": [_scope_item(i) for i in failed]}})
    for s in (value.get("verification") or {}).get("source_checks") or []:
        if isinstance(s, dict) and s.get("check_status") == "failed" and s.get("type") != "assembly_revision":
            out.append({"code": "check_failed", "check": s.get("type"), "message": f"{s.get('label')}: check failed",
                        "params": {"subject": s.get("label")}})
    # CAP-08: what the delivery lists as missing (only required items: a not_required one is never listed) is a failed
    # item of the result — a required relation that was not applied or did not solve as the relation by its key
    # ("relation M-01 failed", A08-07), never as a missing part and never hidden behind complete instances or files; a
    # deliverable the failed scope check already names is not repeated
    named = {str(k) for i in failed if i.get("check") == "deliverable" for k in (i.get("expected") or {})}
    for m in value.get("missing") or []:
        if not isinstance(m, dict) or str(m.get("item")) in named:
            continue
        why = m.get("message") or m.get("code")
        if m.get("kind") == "relation" and m.get("key"):
            out.append({"code": "relation_failed", "item": m.get("item"), "key": m["key"], "message": f"relation {m['key']} failed: {why}",
                        "params": {"key": m["key"], "reason": m.get("code")}})
        else:  # a missing definition is named by its spec key (WP01 C04: the narrative names D-27, not the item kind)
            out.append({"code": "missing", "item": m.get("item"), **({"key": m["key"]} if m.get("key") else {}),
                        "message": f"{m.get('key') or m.get('item')} missing: {why}",
                        "params": {"item": m.get("item"), "reason": m.get("code"), **({"key": m["key"]} if m.get("key") else {})}})
    return out


def coverage_missing(cov: dict[str, Any] | None, *, arranged: bool = True) -> list[dict[str, Any]]:
    """What an assembly revision's frozen coverage (``spec_ref.coverage``) lacks, as delivery ``missing`` items (the one
    shape the delivery manifest and the result state's current narrative both read, :func:`delivery_failures`): every
    missing definition with its cause and recovery, the instances only arranged for display (``arranged``), or the partial
    target itself. Empty for a complete coverage or none."""
    if not isinstance(cov, dict) or cov.get("status") == "complete":
        return []
    out = [{"item": "assembly_coverage", "code": str(m.get("code") or "missing"), "message": f"{m.get('name') or m.get('key')}: {m.get('reason') or ''}".strip(),
            "stage": m.get("stage"), "key": m.get("key"), "kind": m.get("kind"), "quantity": m.get("quantity"), "recovery": m.get("recovery")}
           for m in cov.get("missing") or [] if isinstance(m, dict)]
    shown = int((cov.get("arranged") or {}).get("instances") or 0) if arranged else 0
    if shown:
        out.append({"item": "assembly_coverage", "code": "arranged_only", "message": f"{shown} part instance(s) are only arranged for display "
                    "(a recorded rule decision), not installed", "quantity": shown})
    if cov.get("status") == "partial" and not cov.get("missing") and not shown:
        out.append({"item": "assembly_coverage", "code": "assembly_partial", "message": "the assembly does not hold its whole target"})
    return out


def _with_delivery(db: Session, rev: AssemblyRevision, delivery: dict[str, Any] | None) -> dict[str, Any] | None:
    """The assembly revision's live verification (the one the assembly page reads: its parts' and spec's decisions read
    now, so a later decision clears the request too) with only what its delivery knows beyond it (CAP-08): its drawing
    packages — one whose check did not pass keeps it unverified — and their unconfirmed decisions. A missing item or a
    failed scope check reaches the state as a failure (:func:`delivery_failures`). None without a delivery block: read
    live by the caller."""
    dv = (delivery or {}).get("verification")
    if not isinstance(dv, dict) or not dv:
        return None
    from .verification import assembly_verification

    v = assembly_verification(db, rev)
    drawing = [a for a in dv.get("unconfirmed_assumptions") or []
               if isinstance(a, dict) and (a.get("owner") or {}).get("type") == "assembly_drawing"]
    open_package = any(isinstance(s, dict) and s.get("type") == "drawing_package" and s.get("check_status") != "passed"
                       for s in dv.get("source_checks") or [])
    return {**v, "unverified": bool(v.get("unverified", True) or open_package or drawing),
            "unconfirmed_assumptions": [*(v.get("unconfirmed_assumptions") or []), *drawing]}


def _request_goes_on(db: Session, op: AiOperation, root: AiOperation) -> bool:
    """Whether the request ``op`` works for (``root``: its root turn) goes on, so its part-path scope check is still to
    come (recorded when the request ends, :func:`app.services.orchestration.record_part_scope_check`): an operation of it
    unfinished (``scope.request_ops``), a completion of it not delivered yet (it wakes the main agent:
    ``run_progress.wake_states``; one assigned woke a turn of the request, finished once all its operations are), or
    ``op``'s own completion while it is a sub-agent whose completion is not emitted yet (its state is stored, and frozen
    into that completion, just before: ``assistant._on_terminal``). A stopped task goes on no more: its completions wake
    no one. Never the root turn's status: it ends once it started a sub-agent, long before the request does."""
    from .assistant import ACTIVE
    from .run_progress import wake_states
    from .scope import request_ops

    if (root.result or {}).get("task_stop"):
        return False
    got = request_ops(db, op)
    if got is None or op.status in ACTIVE:
        return True
    wake = wake_states(db, got[1])
    return "pending" in wake.values() or (bool((op.request or {}).get("parent_op_id")) and op.id not in wake)


# --- AC01 / AC39: the candidate layer of a modeling operation --------------------------------------------------------

#: How a kept candidate can be had, as the blob registry says (a poll never asks the store: one that does not answer
#: is found by the download, 503 ``storage_unavailable``, :func:`app.services.assistant.read_candidate`): its bytes are
#: registered (``available``), were and are not any more (``gone``: the fact it existed stays) or were never stored
#: (``not_persisted``: a checkpoint of a run that ended before its record was finished).
CANDIDATE_STATES = ("available", "gone", "not_persisted")


def _candidate_check(record: dict[str, Any] | None, g: Any) -> dict[str, Any] | None:
    """The internal checks of candidate ``g`` as the modeling record that made it holds them: the read-back and the
    generated-requirement check with its item counts. None (unknown) when that record is not this one (an earlier
    attempt's candidate) or holds no review of it; never a pass."""
    package = next((c for c in (record or {}).get("candidates") or [] if isinstance(c, dict) and c.get("g") == g), None)
    review = (package or {}).get("review")
    if not isinstance(review, dict):
        return None
    req = review.get("requirements") if isinstance(review.get("requirements"), dict) else {}
    return {"readback": (review.get("readback") or {}).get("status"), "requirements": req.get("status"),
            **{k: len(req.get(k) or []) for k in ("passed", "failed", "unknown")}}


def candidates(db: Session, result: Any) -> dict[str, Any] | None:
    """AC01: the candidate layer of a modeling operation, from its modeling record (``result["engine"]``, stored in a
    transaction of its own: a failed node, a failed summary or a stopped turn never removes it) — one projection the
    API, the cards, the coverage table, the main agent's completion, the terminal receipt, the download and the export
    facts all read (a recheck names one of the same ``engine_pipeline.kept`` entries, ``candidate_checkpoints``).

    ``items``: every useful model its attempts kept (:func:`app.services.engine_pipeline.kept`), oldest first, one per
    STEP (a recovery that made the same bytes again is the same candidate, named by the attempt that made it first),
    never the best a fully conformant attempt saved as the formal revision: ``g``, ``step_sha256``,
    ``checked_step_sha256`` (the STEP its checks saw), ``blob_sha256`` (None: never stored), ``size``, ``available``
    (:data:`CANDIDATE_STATES`; the operation's own access check guards every reader and the download), ``tool`` /
    ``executor``, ``protocol`` (AC32: what its STEP header states; None: not recorded), ``attempt`` (the ``{root, n}``
    attempt that made it: a later attempt that failed never relabels it; None when the record does not say), ``at_s``
    (when: seconds from the request's t0), ``check`` (its internal checks, :func:`_candidate_check`) and ``findings``
    (AC31: its own open findings in its own words, ``finding_ledger.of_candidate``) — both None (unknown) for an earlier
    attempt's candidate, whose record is not this one. ``formal_revisions``: the model revisions the operation saved
    with a formal grade (AC22; one saved before grades counts as before; a candidate is never one); ``formal_checks``:
    the record's formal acceptance checks as they stand (``not_run`` stays ``not_run``). None for an operation without
    a modeling record."""
    from ..ai.finding_ledger import of_candidate
    from ..cad.scope_contract import grade_of
    from .engine_pipeline import kept

    res = result if isinstance(result, dict) else {}
    record = res.get("engine") if isinstance(res.get("engine"), dict) else None
    if record is None:
        return None
    own, ledger = record.get("attempt"), record.get("findings") if isinstance(record.get("findings"), dict) else None
    items = [{"g": b.get("g"), "step_sha256": b["step_sha256"], "checked_step_sha256": b.get("checked_step_sha256"),
              "blob_sha256": b.get("blob_sha256"), "size": None, "available": "not_persisted", "tool": b.get("tool"),
              "executor": b.get("executor"), "protocol": b.get("protocol"), "attempt": b.get("attempt"),
              "at_s": b.get("at_s"),  # when it was made: seconds from the request's t0 (``facts.t0_at``)
              # its checks and findings are on the record of the attempt that made it: this one's only
              "check": _candidate_check(record, b.get("g")) if b.get("attempt") == own else None,
              "findings": of_candidate(ledger, b.get("checked_step_sha256") or b["step_sha256"])
              if ledger is not None and b.get("attempt") == own else None}
             # a fully conformant attempt published its best as the formal revision: that one is no kept candidate
             for b in kept(record) if not (record.get("status") == "fully_conformant" and b.get("attempt") == own)]
    saved = {u for i in res.get("items") or [] if isinstance(i, dict) and i.get("asset_type") == "part_model"
             and (i.get("ref") or {}).get("kind") == "part_revision" and (u := _uuid((i.get("ref") or {}).get("object_id")))}
    grades = [grade_of({"delivery": d}) for d in db.scalars(
        select(ModelRevision.checks["delivery"]).where(ModelRevision.id.in_(saved)))] if saved else []
    checks = (record.get("acceptance") or {}).get("checks") if isinstance(record.get("acceptance"), dict) else None
    layer = {"v": 1, "items": items, "formal_revisions": sum(g in ("formal", "unknown") for g in grades),
             "formal_checks": {k: (v or {}).get("status") for k, v in (checks or {}).items() if isinstance(v, dict)}}
    return available_now(db, layer)


def available_now(db: Session, layer: dict[str, Any] | None) -> dict[str, Any] | None:
    """``layer`` (:func:`candidates`) with each stored candidate's availability and size as the blob registry says now
    (one query, never the store: a poll or a receipt written under a row lock never waits on storage) and
    ``downloadable`` counted from them; a candidate whose bytes went keeps its identity (it existed), marked ``gone``."""
    from ..models import Blob

    if not isinstance(layer, dict):
        return layer
    shas = [i["blob_sha256"] for i in layer.get("items") or [] if i.get("blob_sha256")]
    sizes = dict(db.execute(select(Blob.sha256, Blob.size).where(Blob.sha256.in_(shas))).all()) if shas else {}
    items = [{**i, "available": "available" if i["blob_sha256"] in sizes else "gone", "size": sizes.get(i["blob_sha256"])}
             if i.get("blob_sha256") else i for i in layer.get("items") or []]
    return {**layer, "items": items, "downloadable": sum(i["available"] == "available" for i in items)}


def candidate_line(layer: dict[str, Any] | None) -> str | None:
    """The candidate layer in one line for agents (identities and counts only; availability is read with the layer):
    kept candidates are named apart from formal revisions, so "no formal revision" never reads as "no STEP"."""
    if not isinstance(layer, dict) or not layer.get("items"):
        return None
    named = [f"{i.get('g') or 'candidate'} (STEP {str(i['step_sha256'])[:12]}"
             + (f", attempt {i['attempt']['n']}" if (i.get("attempt") or {}).get("n") is not None else "") + ")" for i in layer["items"]]
    return (f"Candidate models kept (not formal revisions): {', '.join(named)}; formal revisions: "
            f"{layer.get('formal_revisions', 0)}.")


def of_operation(db: Session, op: AiOperation, result: Any) -> dict[str, Any] | None:
    """The state of an operation's principal saved result (its ``cad_result``; for an assembly request with the
    failures its delivery records, the delivery's own verification (:func:`_with_delivery`) and its tool ledger, for a
    part with the failures of its request's part-path scope check — ``orchestration.record_part_scope_check``, on the
    request's root turn), or, for a model
    request that saved nothing, the record it left: geometry built only when a candidate was kept (:func:`candidates`,
    on the state of every modeling operation), never saved. None when the operation has no CAD result."""
    from .assistant import ACTIVE
    from .scope import root_of

    res = result if isinstance(result, dict) else {}
    card = res.get("cad_result") if isinstance(res.get("cad_result"), dict) else {}
    delivery = _chain_value(res, "delivery")
    vid = _uuid(card.get("version_id"))
    # K16: the operation's own execution, its request's scope check (pending while the request runs) and the
    # publication of what it saved
    root = root_of(db, op)
    scoped = isinstance((root.request or {}).get("scope"), dict)
    facts: dict[str, Any] = {"execution": {"status": op.status, "code": (op.error or {}).get("code") if isinstance(op.error, dict) else None}}
    layer = candidates(db, res) if op.kind in MODEL_KINDS else None
    if card.get("object_type") == "part_model" and vid is not None:
        rev = db.get(ModelRevision, vid)
        check = (root.result or {}).get("scope_check")
        failures = delivery_failures(delivery) + delivery_failures({"scope_check": check})
        if not isinstance(check, dict) and scoped:
            check = {"status": "pending"} if _request_goes_on(db, op, root) else {"status": "not_covered", "reason": "not_checked"}
        facts.update(publication=_published(db, "part_model", vid), scope_check=check if isinstance(check, dict) else None)
        return of_revision(rev, failures=failures, facts=facts, candidates=layer) if rev is not None else None
    if card.get("object_type") == "assembly" and vid is not None:
        arev = db.get(AssemblyRevision, vid)
        if arev is None:
            return None
        # WP01 C03 / C04: a delivery is this request's only when bound to this revision — checked before any of its facts
        # is used; without one, the current failures are the revision's own coverage gaps, and a delivery of another
        # revision (or of an earlier attempt) is history with its revision label, never a current failure or asset
        steps = [s for s in (res.get("chain") or {}).get("steps") or [] if isinstance(s, dict)]
        own = delivery if str((delivery or {}).get("assembly_revision_id")) == str(arev.id) else None
        failures = (delivery_failures(own) if own is not None
                    else delivery_failures({"missing": coverage_missing((arev.spec_ref or {}).get("coverage") if isinstance(arev.spec_ref, dict) else None)}))
        dstep = next((s for s in steps if s.get("node_id") == "delivery"), {})
        sup = dstep.get("superseded") or {}
        old, attempt = (delivery, dstep.get("outputs_attempt")) if own is None and delivery is not None else (sup.get("value"), sup.get("attempt"))
        history = _history(db, arev, old, attempt, _chain_value(res, "assembly"), failures)
        ledger = asset_ledger(db, arev, own, steps, res.get("items") or [])
        facts.update(delivery=own, publication=_published(db, "assembly_model", vid),
                     scope_check=None if own is not None or not scoped else {"status": "pending"} if op.status in ACTIVE
                     else {"status": "not_covered", "reason": "no_delivery"})
        state = of_assembly_revision(db, arev, failures=failures, verification=_with_delivery(db, arev, own),
                                     ledger=(own or {}).get("tool_ledger"), facts=facts, history=history)
        return {**state, "asset_ledger": ledger}
    if op.kind in MODEL_KINDS and op.status in ("failed", "cancelled") and op.part_id is not None and not res.get("items"):
        part = db.get(Part, op.part_id)
        engine = res.get("engine") if isinstance(res.get("engine"), dict) else None
        facts["scope_check"] = {"status": "not_covered", "reason": "nothing_saved"} if scoped else None
        # AC01: a kept candidate is built geometry; nothing formal was saved, so the state still fails at "saved"
        return project(subject={"type": "part", "id": str(op.part_id), "label": part.number if part else None},
                       policy=op.execution_policy, created=part is not None, built=bool((layer or {}).get("items")), saved=False,
                       check_status=None, check_scope=None, verification=None, ledger=_ledger_of_record(engine), facts=facts,
                       candidates=layer)
    return None


def item_states(db: Session, result: Any, *, known: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """The state of every model revision a result lists (keyed by revision id), for the result cards; a state already
    in ``known`` (the principal's, with its request's failures) is reused, never computed twice."""
    items = (result or {}).get("items") if isinstance(result, dict) else None
    ids = {str(_uuid((i.get("ref") or {}).get("object_id"))) for i in items or []
           if isinstance(i, dict) and i.get("asset_type") == "part_model" and (i.get("ref") or {}).get("kind") == "part_revision"} - {"None"}
    out = {k: v for k, v in (known or {}).items() if k in ids}
    rest = [uuid.UUID(i) for i in ids - set(out)]
    if rest:
        out.update({str(r.id): of_revision(r) for r in db.scalars(select(ModelRevision).where(ModelRevision.id.in_(rest))).all()})
    return out


_STORED = ("result_state", "item_states")


def record(db: Session, op: AiOperation) -> None:
    """Store the state of a finished operation's results on ``op.result``: ``result_state`` (:func:`of_operation`) and
    ``item_states`` (:func:`item_states`, the principal's state reused), or neither when it has none. Called when the
    operation reaches a terminal state and when what the state reads changes; the caller holds the operation's lock.
    A problem is logged and stores nothing: it never changes the operation's own outcome."""
    from .assistant import TERMINAL

    if op.status not in TERMINAL:
        return
    res = op.result if isinstance(op.result, dict) else {}
    try:
        with db.begin_nested():
            state = of_operation(db, op, res)
            known = {state["subject"]["id"]: state} if state and state["subject"]["type"] == "model_revision" else None
            values = {"result_state": state, "item_states": item_states(db, res, known=known)}
            if any(values.values()) or any(k in res for k in _STORED):
                op.result = {**{k: v for k, v in res.items() if k not in _STORED}, **{k: v for k, v in values.items() if v}}
    except Exception:  # noqa: BLE001 - bookkeeping: the operation's outcome stands
        log.exception("result state of operation %s was not stored", op.id)


def refresh(db: Session, project_id: uuid.UUID | None, revision_id: uuid.UUID | str) -> None:
    """A verification change of a saved revision (a person's recheck or decision on a model revision, a refreshed
    assembly verification): :func:`record` again every finished operation of the project whose stored states show it.
    An operation another writer holds right now (an undo, a retry) is skipped; its own change stores its state."""
    from .assistant import TERMINAL

    rid = str(revision_id)
    q = select(AiOperation).where(AiOperation.status.in_(TERMINAL), or_(
        AiOperation.result["item_states"].has_key(rid), AiOperation.result["result_state"]["subject"]["id"].astext == rid))
    if project_id is not None:
        q = q.where(AiOperation.project_id == project_id)
    for op in db.scalars(q.order_by(AiOperation.id).with_for_update(skip_locked=True).execution_options(populate_existing=True)).all():
        record(db, op)


# --- open questions (DF-R05 / RD-A06) -------------------------------------------------------------------------------


def _named(q: dict[str, Any]) -> list[str]:
    """The spec keys a question names: its subject (``<key>`` or ``<key>.<field>``) and what it affects."""
    subject = str(q.get("subject") or "").strip()
    keys = [subject.split(".", 1)[0]] if subject else []
    return list(dict.fromkeys(k for k in keys + [str(a) for a in q.get("affects") or []] if k))


def resolve_questions(questions: list[dict[str, Any]], *, relations: dict[str, str | None], instances: dict[str, dict[str, Any]],
                      definitions: set[str], label: str) -> list[dict[str, Any]]:
    """Each question with its ``resolution`` against one assembly step's facts (pure): ``relations`` spec relation key →
    its mate's solve status, ``instances`` spec instance key → its solve record, ``definitions`` the part definition
    keys. Resolved, with the evidence, when every relation / instance it names (subject or affects) was solved /
    positioned; a question about a value (``<key>.<field>`` other than an instance's ``placement``, or a definition)
    stays open (a build does not answer it: an adopted value stays an AI decision to confirm), as does one no fact
    names. Order kept, none dropped."""
    out = []
    for q in questions:
        names = _named(q)
        subject, _, field = str(q.get("subject") or "").strip().partition(".")
        placed = [k for k in names if k in relations or k in instances]
        value = (field and subject not in relations and field != "placement") or (
            subject in definitions and subject not in relations and subject not in instances)
        if value:
            out.append({**q, "resolution": {"state": "open", "reason": f"{q.get('subject')} is a value, not a placement: a build "
                                            "does not answer it (an adopted value stays an AI decision to confirm)"}})
            continue
        if not placed:
            out.append({**q, "resolution": {"state": "open", "reason": "no completed step answers it"}})
            continue
        evidence, missing = [], []
        for k in placed:
            if k in relations:
                ok = relations[k] in _SOLVED
                (evidence if ok else missing).append(f"relation {k} {relations[k] or 'not solved'}")
            else:
                info = instances[k]
                ok = info.get("status") in _POSITIONED and info.get("grounded") is not False
                (evidence if ok else missing).append(f"instance {k} {'positioned' if ok else info.get('status') or 'not positioned'}")
        out.append({**q, "resolution": {"state": "open", "reason": "; ".join(missing)} if missing else
                    {"state": "resolved", "evidence": evidence, "revision": label}})
    return out


def reconcile_questions(db: Session, questions: list[dict[str, Any]], assembly_value: dict[str, Any] | None) -> list[dict[str, Any]]:
    """:func:`resolve_questions` against the assembly revision an assembly step saved (its root mates, every instance of
    its tree with its level's solve record); all open while no revision exists."""
    rev_id = _uuid((assembly_value or {}).get("assembly_revision_id"))
    rev = db.get(AssemblyRevision, rev_id) if rev_id is not None else None
    if rev is None:
        return [{**q, "resolution": {"state": "open", "reason": "no assembly was built yet"}} for q in questions]
    from .assemblies import Tree, revision_state

    solve = rev.solve or {}
    _, mates = revision_state(db, rev)
    relations = {str(m.meta["spec_key"]): (solve.get("mates") or {}).get(m.mate_id, {}).get("status") or m.status
                 for m in mates if m.meta.get("spec_key")}
    tree = Tree(db, rev.id)
    instances: dict[str, dict[str, Any]] = {}

    def walk(rid: str, depth: int) -> None:  # every placed instance of the tree with its level's solve record
        row = tree.revision(rid)
        inst = ((row.solve if row is not None else None) or {}).get("instances") or {}
        for c in tree.children(rid):
            if c.meta.get("spec_key"):
                instances[str(c.meta["spec_key"])] = inst.get(c.instance_id) or {"status": "fixed" if c.fixed else "unknown"}
            if c.kind == "assembly" and c.child_revision_id and depth < 10:
                walk(str(c.child_revision_id), depth + 1)

    walk(str(rev.id), 0)
    definitions = {str(d.get("key")) for d in ((rev.spec_ref or {}).get("structure") or {}).get("definitions") or [] if isinstance(d, dict)}
    return resolve_questions(questions, relations=relations, instances=instances, definitions=definitions, label=f"A{rev.rev_no}")
