"""CAP-01 (A01-10): the intent-coverage table of a request — every product, component and constraint the person named
(``scope/1`` ``named``: the AI's record of their own words and where each went) with its status at the end of the
request, decided only by evidence the system already has. Nothing here reads the person's words.

- A row that went to a component is decided by the delivery's scope check item of that component
  (``orchestration.scope_check``: a separate part of the result with its count); a row that went to a scope field by
  that field's items (structure, topology, names, reuse, deliverables.<item>).
- A product the scope check does not compare (a single part, an edit: no structure or component item) is decided by
  the request's saved results and their result state: satisfied only without a failure and with a full check pass
  (a limited or skipped check: ``not_checked``; a failure: ``not_satisfied``).
- A delivered deliverable whose row carries its check result (``check_result``) is in scope (as the scope check reads
  it): ``satisfied``, its check conclusion in the evidence.
- A constraint on a component or on the result as a whole (``structure``) is ``not_satisfied`` when that item failed,
  else ``not_checked``: the item shows the part or the structure, not that the constraint holds. Scale and fidelity and
  a component fused into one part have no machine check: ``not_checked``, never satisfied.
- ``omitted`` with the AI's reason is ``waived``; without one ``not_satisfied``. A request that delivered nothing (no
  scope check, no saved result) leaves every other row ``not_satisfied`` — with basis ``candidate_only`` and the kept
  candidates as evidence when the request kept useful models without saving one (AC01).

Each row: ``{kind, quote, to, status, basis, reason, evidence: [{check, status, message, params}]}`` with ``status`` one of
:data:`STATUSES` and ``basis`` what decided it (``check`` | ``result`` | ``omitted`` | ``nothing_delivered`` |
``candidate_only`` | ``no_check``). :func:`record` stores the rows on the request's root turn as
``result["intent_coverage"]`` (next to its ``scope_check``) when the turn that ends the request finishes
(``orchestrator._finish``); the conversation renders them under the final reply.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from ..models import AiOperation

STATUSES = ("satisfied", "not_satisfied", "waived", "not_checked")
#: The scope check's item kind (``check``) comparing each scope field a named item may go to (scale and fidelity: none).
_FIELD_CHECKS = {"structure": "structure", "topology": "topology", "names": "name", "reuse": "reuse"}
#: Result-state statuses of a saved result (``result_state.project``).
_SAVED = ("saved", "checked", "verified", "accepted", "generated_with_failures")


def _items(to: str, quote: str, components: set[str], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The scope check items that decide a row going to ``to``."""
    if to in components:
        return [i for i in items if i.get("check") == "component" and (i.get("expected") or {}).get("name") == to]
    if to.startswith("deliverables."):
        return [i for i in items if i.get("check") == "deliverable" and to.split(".", 1)[1] in (i.get("expected") or {})]
    found = [i for i in items if i.get("check") == _FIELD_CHECKS.get(to)]
    if to == "names":  # the requested name the quote holds, else every name item
        return [i for i in found if str(i.get("expected") or "") in quote] or found
    return found


def _check(result: Mapping[str, Any]) -> str | None:
    """The check result of a result state's checked stage (``result_state.CHECK_RESULTS``)."""
    return next((s.get("result") for s in result.get("stages") or [] if isinstance(s, dict) and s.get("stage") == "checked"), None)


def _product(saved: list[Mapping[str, Any]]) -> str:
    """RC08-A06: a product decided by its saved results — ``satisfied`` only when every one has no failure and its
    check passed in full; a failure (``generated_with_failures``) is ``not_satisfied``; a limited, skipped or open check
    is ``not_checked`` (nothing machine-checked says the product is what was asked); nothing saved: ``not_satisfied``."""
    if not saved or any(r.get("status") == "generated_with_failures" or r.get("failures") for r in saved):
        return "not_satisfied"
    return "satisfied" if all(_check(r) == "passed" for r in saved) else "not_checked"


def _result_evidence(r: Mapping[str, Any]) -> dict[str, Any]:
    """A saved result as evidence: its subject, state and check result, also as code + params (RC08-A07)."""
    label, check = (r.get("subject") or {}).get("label") or "result", _check(r)
    return {"check": "result", "status": r.get("status"), "message": f"{label}: {r.get('status')}" + (f", check {check}" if check else ""),
            "params": {"code": "result", "subject": label, "status": r.get("status"), "result": check}}


#: C07: worst first — a row is its worst sub-condition.
_WORST = ("not_satisfied", "not_checked", "satisfied")


def _truth(result: str | None) -> str:
    """C07 truth table of one check result (``result_state.CHECK_RESULTS``, a scope item status): passed → satisfied,
    failed → not satisfied, anything else (unknown, a limited pass, skipped, not evaluated, pending) → not checked."""
    return "satisfied" if result == "passed" else "not_satisfied" if result == "failed" else "not_checked"


def _fact(target: str, ledger: Mapping[str, Any], dims: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """C07: a result target (``scope.RESULT_TARGETS``, ``deliverables.drawings``) decided on the request's current
    revision (``result_state.asset_ledger`` of its assembly result): (status, evidence), None for one it does not hold."""
    rev = ledger.get("revision") or {}
    label, cov, checks = rev.get("label"), rev.get("coverage") or {}, rev.get("checks") or {}

    def ev(code: str, message: str, **params: Any) -> dict[str, Any]:
        return {"check": "revision", "status": code, "message": f"{label}: {message}", "params": {"code": code, "subject": label, **params}}

    counts = (f"{cov.get('installed')}/{cov.get('target')} installed, {cov.get('arranged_only')} arranged only, "
              f"{cov.get('without_geometry')} without geometry")
    if target == "coverage" and cov:
        return ("satisfied" if cov.get("status") == "complete" else "not_satisfied"), ev("coverage", counts, **cov)
    if target == "placement" and cov:
        done = cov.get("status") == "complete" and not cov.get("arranged_only")
        return ("satisfied" if done else "not_satisfied"), ev("placement", counts, **cov)
    if target.startswith("checks."):
        if target == "checks.dof":
            dof = (((dims.get("physical_assembly") or {}).get("engineering") or {}).get("dof")) or {}
            free, approved = dof.get("free"), dof.get("approved") or 0
            status = "satisfied" if free is not None and approved >= free else "not_checked"  # awaiting approval: open, not failed
            return status, ev("dof", f"motion objects awaiting approval {max((free or 0) - approved, 0)} of {free}", free=free, approved=approved)
        name = {"checks.interference": "assembly.interference", "checks.placement_geometry": "assembly.placement_geometry"}[target]
        result = checks.get(name)
        extra = f" ({rev.get('interference_count')} interference(s))" if name == "assembly.interference" and rev.get("interference_count") else ""
        return _truth(result), ev("check", f"{name} {result or 'not run'}{extra}", check=name, result=result)
    if target == "deliverables.assembly_step":
        step = ledger.get("step") or {}
        status = {"exported": "satisfied", "missing": "not_satisfied", "gone": "not_satisfied"}.get(str(step.get("state")), "not_checked")
        return status, ev("step", f"STEP {step.get('state')}", state=step.get("state"), sha256=step.get("sha256"))
    if target == "deliverables.delivery":
        d = ledger.get("delivery") or {}
        if d.get("state") == "none":
            return "not_satisfied", ev("no_delivery_for_revision", "no delivery bound to this revision")
        return ("satisfied" if d.get("state") == "complete" else "not_satisfied"), ev("delivery", f"{d.get('label')} {d.get('state')}",
                                                                                        state=d.get("state"), label=d.get("label"))
    if target == "deliverables.drawings":
        packages = ledger.get("drawings") or []
        if not packages:
            return "not_satisfied", ev("no_drawings_for_revision", "no drawing package bound to this revision")
        failed = any(p.get("check_status") == "failed" or p.get("completeness") != "complete" for p in packages)
        verified = all(p.get("check_status") == "passed" and not p.get("unverified") and not p.get("upstream_unverified") for p in packages)
        status = "not_satisfied" if failed else "satisfied" if verified else "not_checked"
        return status, ev("drawings", "; ".join(
            f"{p.get('label')} own check {p.get('check_status')}" + (", upstream unverified" if p.get("upstream_unverified") else "")
            + (", not verified" if p.get("unverified") else "") + (f", {p['warnings']} warning(s)" if p.get("warnings") else "") for p in packages),
            packages=[{k: p.get(k) for k in ("label", "completeness", "check_status", "unverified", "upstream_unverified", "warnings")}
                      for p in packages])
    return None


def _decide(target: str, n: Mapping[str, Any], components: set[str], items: list[dict[str, Any]], saved: list[Mapping[str, Any]],
            results: list[Mapping[str, Any]], current: Mapping[str, Any] | None) -> tuple[str, str, list[dict[str, Any]]]:
    """One sub-condition of a named item: (status, basis, evidence) — module doc, C07 truth table."""
    from .result_state import _scope_item

    kind, quote = n.get("kind"), str(n.get("quote") or "")
    # an excluded item asks for absence: the revision's facts (what it has) never decide it, the scope check's exclusion
    # item does (excluded as requested / excluded but delivered)
    excluded = n.get("state") == "excluded"
    ledger = (current or {}).get("asset_ledger") if isinstance((current or {}).get("asset_ledger"), dict) else None
    if ledger is not None and not excluded and (fact := _fact(target, ledger, (current or {}).get("dimensions") or {})) is not None:
        return fact[0], "check", [fact[1]]
    hit = _items(target, quote, components, items)
    statuses = {_truth(i.get("check_result") or i.get("status")) for i in hit}  # a delivered item: its own check result
    evidence = [{"check": i.get("check"), "status": i.get("status"), "message": i.get("message"),
                 "params": {**_scope_item(i), "result": i.get("check_result")}} for i in hit]
    if kind == "constraint" and (target in components or target == "structure"):
        return ("not_satisfied", "check", evidence) if "not_satisfied" in statuses else ("not_checked", "no_check", evidence)
    if kind == "product":  # C07: a product also needs its saved results without failure (a complete target among them)
        product = _product(saved)
        status = min([*statuses, product], key=_WORST.index)
        return status, "check" if hit and status in statuses else "result", evidence + [_result_evidence(r) for r in results]
    if hit:
        return min(statuses, key=_WORST.index), "check", evidence
    if target in ("deliverables.assembly_step", "deliverables.part_step", "deliverables.subassembly_step", "deliverables.bom",
                  "deliverables.delivery") and saved and not excluded:  # owed with the delivery, and none was made for this result
        return "not_satisfied", "check", [{"check": "deliverable", "status": "missing", "message": f"{target}: no delivery of this result",
                                           "params": {"code": "no_delivery_for_revision", "item": target}}]
    return "not_checked", "no_check", []


def rows(scope: Mapping[str, Any], report: Mapping[str, Any] | None, results: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The coverage rows of ``scope["named"]`` (module doc). ``report``: the request's scope check (None: none was
    made); ``results``: the result states of the request's results (``{subject, status}``).

    BHD1 WP02 (C06 / C07): each named item has one ``conditions`` entry per target (``to`` a list for a compound
    requirement) — ``{target, status, basis, evidence}`` decided by :func:`_decide` — and the row is its worst one."""
    from .scope import named_reaches, named_targets

    components = {str(c.get("name")) for c in scope.get("components") or [] if isinstance(c, dict)}
    items = [i for i in (report or {}).get("items") or [] if isinstance(i, dict)]
    saved = [r for r in results if r.get("status") in _SAVED]
    current = next((r for r in reversed(results) if isinstance(r.get("asset_ledger"), dict)), None)
    delivered = bool(report) or bool(saved)
    # AC01: kept candidates (result_state.candidates) are not a delivery, but "nothing delivered" never hides them; by
    # identity only: whether one can be had is read live with its operation, never frozen into this table
    kept = [{"check": "candidate", "status": "kept", "message": f"candidate {i.get('g')} STEP {str(i.get('step_sha256'))[:12]}",
             "params": {"code": "candidate", "g": i.get("g"), "step_sha256": i.get("step_sha256")}}
            for r in results for i in (r.get("candidates") or {}).get("items") or [] if isinstance(i, dict)]
    out: list[dict[str, Any]] = []
    for n in scope.get("named") or []:
        if not isinstance(n, dict):
            continue
        kind, quote, reason, targets = n.get("kind"), str(n.get("quote") or ""), str(n.get("reason") or ""), named_targets(n)
        conditions: list[dict[str, Any]] = []
        if targets == ["omitted"]:
            status, basis, evidence = ("waived" if reason else "not_satisfied"), "omitted", []
        elif not delivered:
            status, basis, evidence = "not_satisfied", "candidate_only" if kept else "nothing_delivered", kept
        elif not named_reaches(n, components):  # where the item may go (scope.named_review): elsewhere no check reads it
            status, basis, evidence = "not_checked", "no_check", []
        else:
            conditions = [dict(zip(("status", "basis", "evidence"), _decide(t, n, components, items, saved, results, current)), target=t)
                          for t in targets]
            worst = min(conditions, key=lambda c: _WORST.index(c["status"]))
            status, basis = worst["status"], worst["basis"]
            evidence = [e for c in conditions for e in c["evidence"]]
        out.append({"kind": kind, "quote": quote, "to": targets[0], "status": status, "basis": basis, "reason": reason, "evidence": evidence,
                    "conditions": conditions, **({"needs_split": n["needs_split"]} if n.get("needs_split") else {})})
    return out


def record(db: Session, turn: AiOperation) -> list[dict[str, Any]] | None:
    """Store the request's coverage rows on its root turn (``result["intent_coverage"]``) when ``turn`` ends the request:
    nothing else of the request is pending, running or waiting. The scope check is the request's delivery's (the latest
    assembly request of it that delivered), else the part path's on the root turn. None and nothing stored: no named
    items, or the request goes on. Locks the root turn: call it holding no conversation lock."""
    from .assistant import _lock_op
    from .result_state import _chain_value
    from .scope import request_ops

    if (got := request_ops(db, turn)) is None:
        return None
    root, ops = got
    scope = (root.request or {}).get("scope")
    if not isinstance(scope, dict) or not scope.get("named"):
        return None
    # WP01 C02 / AC01-P8: only a delivery its operation's current attempt made (the chain's current value) and bound to
    # the revision the operation holds now (its result card) is the request's report; an earlier one is no evidence
    deliveries = [d for o in ops if o.kind == "assembly_create" and (d := _chain_value(o.result or {}, "delivery"))
                  and str(d.get("assembly_revision_id")) == str(((o.result or {}).get("cad_result") or {}).get("version_id"))]
    report = (deliveries[-1].get("scope_check") if deliveries else None) or (root.result or {}).get("scope_check")
    results = [o.result["result_state"] for o in ops if isinstance((o.result or {}).get("result_state"), dict)
               and not (((o.result.get("cad_result") or {}).get("undo") or {}).get("restored"))]  # an undone one is gone
    out = rows(scope, report if isinstance(report, dict) else None, results)
    root = _lock_op(db, root.id)
    root.result = {**(root.result or {}), "intent_coverage": out}
    return out
