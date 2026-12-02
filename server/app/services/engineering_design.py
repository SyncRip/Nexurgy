"""Authorized design choices become an immutable derived spec, never extracted human evidence."""
from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json
import math
from typing import Any
import uuid

from ..ai.design_grant import (GRANT_EXAMPLES, explicit_authorization, granted, human_grant,  # noqa: F401 (re-exported)
                               human_withheld, withheld, without_grants)
from ..errors import AppError
from ..models import AiMessage, AiOperation, EngineeringSpecVersion, NodeRun, WorkflowRun
from .. import policy as pol

CONCEPT_MESSAGE = ("This request has no file, spec version, material or continued source: it is a new concept. "
                   "Author it with plan_design(design=…).")
#: Appended when the person's last word withholds the missing parameters (``human_withheld``: 缺尺寸先问我, 不要自行设计,
#: 其余参数不由你决定; a later grant clears it).
CONCEPT_WITHHELD = (" The person withholds the missing parameters (they revoke or ask first): call "
                    "plan_design(design=…, wait_for_user=true) and ask for them; never choose them yourself.")
GRANT_MESSAGE = ("The person's request does not explicitly let you design the missing parameters. Ask them to send, "
                 f"as a message of its own, \"{GRANT_EXAMPLES['zh']}\" or \"{GRANT_EXAMPLES['en']}\" (a grant next to a "
                 "refusal, question, condition or quotation is none); never write the grant yourself. When they answer, "
                 "call create_assembly again with source_message_seq set to this request's #n, so its words and files "
                 "stay pinned.")


def operation_authorization(db, op: AiOperation) -> dict[str, Any] | None:
    req = op.request or {}
    if not (req.get("tool_input") or {}).get("design_from_requirements"):
        return None
    source = req.get("human_source") or {}
    segments = [{k: source.get(k) for k in ("operation_id", "message_id", "text")}, *(source.get("amendments") or [])]
    pinned, suggested = [], []
    for segment in segments:
        try:
            root = db.get(AiOperation, uuid.UUID(str(segment.get("operation_id"))))
            message = db.get(AiMessage, uuid.UUID(str(segment.get("message_id"))))
        except (ValueError, TypeError):
            raise AppError(422, "design_authorization_missing", "Design requires an exact original human request")
        if (root is None or message is None or root.user_id != op.user_id or root.project_id != op.project_id
                or root.conversation_id != op.conversation_id or message.conversation_id != op.conversation_id
                or root.message_id != message.id or message.role != "user"
                or str((root.request or {}).get("text") or "") != str(segment.get("text") or "")):
            raise AppError(422, "design_authorization_missing", "Design source is not the original human request")
        pinned.append({"operation_id": str(root.id), "message_id": str(message.id), "text": message.text or str(segment.get("text") or "")})
        suggested.append(list((root.request or {}).get("suggested") or []))
    text = "\n\n".join(s["text"] for s in pinned)
    # The prompt enhancer's sentences the person sent unchanged are the model's words: they never grant (they may revoke).
    if not human_grant([(s["text"], words) for s, words in zip(pinned, suggested)]):
        raise AppError(422, "design_authorization_missing", "The human request does not explicitly delegate engineering design")
    return {"authorized": True, "operation_id": str(op.id), "sources": pinned, "text": text,
            "sha256": hashlib.sha256(text.encode()).hexdigest()}


def workflow_authorization(db, *, run_id: uuid.UUID | None, node_run_id: uuid.UUID) -> dict[str, Any] | None:
    """Authorize only frozen human-controlled parameters of this canvas spec step.

    Resolved node inputs, document text and AI output are evidence, never authority. Reading the frozen graph also
    prevents a caller's mutable NodeContext or a subsequently edited workflow from granting permission retroactively.
    """
    run, node = db.get(WorkflowRun, run_id) if run_id is not None else None, db.get(NodeRun, node_run_id)
    if run is None or node is None or run.origin != "workflow" or node.run_id != run.id or node.node_type != "engineering_spec":
        raise AppError(422, "design_authorization_missing", "Design requires the original frozen workflow spec step")
    graph = run.graph_snapshot or {}
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    target = nodes.get(node.node_id) or {}
    if target.get("type") != "engineering_spec":
        raise AppError(422, "design_authorization_missing", "The design step does not match the frozen workflow")
    params = target.get("params") or {}
    if params.get("design_from_requirements") is not True:
        return None
    sources = []
    # Match the handler's order: direct text input first, then this step's additional human text (including revocations).
    for edge in graph.get("edges", []):
        source = nodes.get(edge.get("source")) or {}
        if (edge.get("target") == node.node_id and edge.get("target_port") == "text"
                and edge.get("source_port") == "text" and source.get("type") == "text_input"):
            text = (source.get("params") or {}).get("text")
            if isinstance(text, str) and text.strip():
                sources.append({"kind": "text_input", "node_id": source["id"], "parameter": "text", "text": text})
    text = params.get("text")
    if isinstance(text, str) and text.strip():
        sources.append({"kind": "engineering_spec", "node_id": node.node_id, "parameter": "text", "text": text})
    text = "\n\n".join(s["text"] for s in sources)
    # Each human text is read as a message of its own, in order: a later revocation still ends the grant (design-grant.md).
    if not granted(s["text"] for s in sources):
        raise AppError(422, "design_authorization_missing", "The original workflow human input does not explicitly delegate engineering design")
    return {"authorized": True, "origin": "workflow", "workflow_run_id": str(run.id), "node_run_id": str(node.id),
            "node_id": node.node_id, "sources": sources, "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}


def promoted_root(original: dict[str, Any], design: dict[str, Any]) -> str | None:
    """The extracted root key whose kind a design may change (AC23, design §4.5): a lone root of the extraction's
    default kind ``part`` (``SpecDefinition.kind``) with no instances, which the design makes an ``assembly`` and fills
    with instances. Only that one field of the extracted record may change; None for any other root."""
    root = original.get("root")
    old = next((d for d in original.get("definitions") or [] if d.get("key") == root), None)
    new = next((d for d in design.get("definitions") or [] if d.get("key") == root), None)
    if (old is None or new is None or old.get("kind", "part") != "part" or original.get("instances")
            or new.get("kind") != "assembly" or not any(i.get("parent") == root for i in design.get("instances") or [])):
        return None
    return root


def compose_design(original: dict[str, Any], proposal: dict[str, Any]) -> dict[str, Any]:
    """Validate new structure and retain extracted data byte-for-byte. All added values are AI choices."""
    from ..ai.engineering_design_agent import DesignReply
    from .engineering_spec import structure_problems

    try:
        json.dumps(proposal, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AppError(422, "design_invalid", "Design values must be finite JSON values") from exc
    reply = DesignReply.model_validate(proposal)
    design = reply.spec.model_dump(mode="json")
    problems: list[str] = []
    promoted = promoted_root(original, design)

    def stated(field: str, value: Any) -> bool:
        # Empty extraction placeholders are missing inputs, not facts that prevent authorized design.
        return value not in (None, "", [], {}) and not (field == "procurement" and value == "unknown")

    def kept(collection: str, key: str, field: str, value: Any) -> bool:
        # An extracted value the design keeps; the promoted lone root's kind is the one exception (AC23).
        return stated(field, value) and not (collection == "definitions" and key == promoted and field == "kind")

    for field in ("skeleton", "unbound"):
        if design[field] and design[field] != (original.get(field) or []):
            problems.append(f"{field}: only original source extraction records are allowed")
    if design["conflicts"]:
        problems.append("Do not invent source conflict readings; describe new design inconsistencies as questions")
    if original.get("root") and design["root"] != original["root"]:
        problems.append("Keep the extracted root key")
    defs = {d["key"]: d for d in design["definitions"]}
    if not design["root"] or not design["instances"] or not any(d["kind"] != "assembly" for d in defs.values()):
        problems.append("A design needs a root assembly and actual part instances")
    used = {i["definition"] for i in design["instances"]}
    if any(k != design["root"] and k not in used for k in defs):
        problems.append("Every non-root definition must have an instance")
    for instance in design["instances"]:
        pl = instance.get("placement")
        if not pl or not all(math.isfinite(n) for n in [*pl["translate"], *pl["rotate"]]):
            problems.append(f"{instance['key']}: an explicit finite local placement is required")
    for a in design["assumptions"]:
        if not a["basis"].strip() or a["adopted"] is None:
            problems.append(f"{a['id']}: design assumptions require an adopted value and a concrete basis")
    for d in design["definitions"]:
        if d.get("template"):
            from ..cad import templates

            try:
                templates.instantiate(d["template"]["id"], d["template"]["params"])
            except (ValueError, AppError) as exc:
                problems.append(f"{d['key']}: invalid template parameters: {exc}")
    old_facts = {f["id"] for f in original.get("facts") or []}
    old_subjects = {f["subject"] for f in original.get("facts") or [] if f.get("status") in ("asserted", "derived")}
    objects = set(defs) | {i["key"] for i in design["instances"]} | {r["key"] for r in design["relations"]}
    for a in design["assumptions"]:
        if a["subject"] in old_subjects:
            problems.append(f"{a['id']}: do not replace an extracted fact with an assumption")
        if a["subject"].split(".", 1)[0] not in objects or any(k not in objects for k in a["affected"]):
            problems.append(f"{a['id']}: assumption must refer to known design objects")
        if a["sources"]:
            problems.append(f"{a['id']}: do not invent source citations for design assumptions")
    for n in design["manufacturing_notes"]:
        if n["evidence"]:
            problems.append(f"{n['id']}: AI design notes cannot cite invented source evidence")
    for i in design["interfaces"]:
        if i["sources"]:
            problems.append(f"{i['key']}: AI design interfaces cannot cite invented source evidence")
    for f in design["facts"]:
        if f["id"] in old_facts or f["subject"] in old_subjects:
            problems.append(f"{f['id']}: do not overwrite or restate an extracted fact")
        if f["evidence"]:
            problems.append(f"{f['id']}: AI design choices cannot cite invented source evidence")
    for collection in ("definitions", "instances", "relations"):
        supplied = {x["key"]: x for x in design[collection]}
        for old in original.get(collection) or []:
            if old["key"] not in supplied:
                problems.append(f"Keep original {collection} key {old['key']}")
            elif any(supplied[old["key"]].get(k) != v for k, v in old.items()
                     if kept(collection, old["key"], k, v) and k in supplied[old["key"]]):
                problems.append(f"Do not change extracted {collection} {old['key']}")
    if problems:
        raise AppError(422, "design_invalid", "Design is incomplete or contradicts its source", {"problems": problems[:40]})
    content = deepcopy(design)
    for collection in ("definitions", "instances", "relations"):
        old = {x["key"]: x for x in original.get(collection) or []}
        content[collection] = [{**item, **deepcopy({k: v for k, v in old[item["key"]].items() if kept(collection, item["key"], k, v)})}
                               if item["key"] in old else item for item in content[collection]]
    now = datetime.now(UTC).isoformat()
    assumptions = []
    occupied = {a["id"] for a in original.get("assumptions") or []}
    for a in content["assumptions"]:
        if a["id"] in occupied:
            raise AppError(422, "design_invalid", "A design reused an existing assumption id")
        occupied.add(a["id"])
        assumptions.append(pol.Assumption(**a, author="ai_design", at=now).model_dump(mode="json"))

    def decision(subject: str, value: Any, basis: str, unit: str | None = None) -> str:
        i = 1000
        while f"A-{i}" in occupied:
            i += 1
        aid = f"A-{i}"
        occupied.add(aid)
        assumptions.append(pol.Assumption(id=aid, subject=subject, field=subject.split(".", 1)[-1], adopted=value, unit=unit,
                                         basis=basis, affected=[subject.split(".", 1)[0]], author="ai_design", at=now,
                                         trigger="missing").model_dump(mode="json"))
        return aid

    for f in content["facts"]:
        f["status"], f["evidence"] = "assumed", []
        matching = next((a for a in assumptions if a["subject"] == f["subject"] and a["adopted"] == f["value"]), None)
        f["derivation"] = matching["id"] if matching else decision(f["subject"], f["value"], f.get("derivation") or reply.rationale, f.get("unit"))
    original_defs = {d["key"]: d for d in original.get("definitions") or []}
    for d in content["definitions"]:
        previous = original_defs.get(d["key"], {})
        choices = {k: v for k, v in d.items() if k != "key" and stated(k, v) and previous.get(k) != v}
        if choices:
            decision(d["key"] + ".design", choices, reply.rationale)
    original_instances = {i["key"]: i for i in original.get("instances") or []}
    for i in content["instances"]:
        previous = original_instances.get(i["key"], {})
        if i["placement"] != previous.get("placement"):
            decision(i["key"] + ".placement", i["placement"], "AI-selected assembly placement in the explicitly documented local datum frames")
        if previous and i["parent"] != previous.get("parent"):
            decision(i["key"] + ".parent", i["parent"], "AI-selected parent for the previously unplaced instance")
    original_relations = {r["key"]: r for r in original.get("relations") or []}
    for r in content["relations"]:
        previous = original_relations.get(r["key"], {})
        if any(stated(k, v) and previous.get(k) != v for k, v in r.items() if k != "key"):
            decision(r["key"] + ".relation", r, "AI-selected assembly relationship between the documented datum frames")
    for n in content["manufacturing_notes"]:
        decision((n["subject"] or content["root"]) + ".note_" + n["id"], n["text"], reply.rationale)
    interface_keys = {i["key"] for i in original.get("interfaces") or []}
    for i in content["interfaces"]:
        if i["key"] in interface_keys:
            raise AppError(422, "design_invalid", "Do not restate original interfaces")
        i["status"], i["how"] = "derived", "AI engineering design choice; unconfirmed"
        decision(i["owner"] + ".interface_" + i["key"], i, "AI-selected local assembly datum")
    content["interfaces"] = deepcopy(original.get("interfaces") or []) + content["interfaces"]
    content["facts"] = deepcopy(original.get("facts") or []) + content["facts"]
    content["assumptions"] = deepcopy(original.get("assumptions") or []) + assumptions
    for coll in ("questions", "conflicts", "manufacturing_notes"):
        ids = {x["id"] for x in original.get(coll) or []}
        if any(x["id"] in ids for x in content[coll]):
            raise AppError(422, "design_invalid", f"Do not reuse original {coll} ids")
        content[coll] = deepcopy(original.get(coll) or []) + content[coll]
    content["sources"] = deepcopy(original.get("sources") or [])
    for field in ("skeleton", "unbound"):
        content[field] = deepcopy(original.get(field) or [])
    deliverables = {d["kind"]: d for d in content["deliverables"]}
    for d in original.get("deliverables") or []:
        if d.get("required", True) or d["kind"] not in deliverables:
            deliverables[d["kind"]] = deepcopy(d)
    content["deliverables"] = list(deliverables.values())
    # Original facts/interfaces are omitted from the model's additions by contract. Validate references only
    # after restoring them, including the exact known object fields the server retained above.
    if problems := structure_problems(content):
        raise AppError(422, "design_invalid", "Design is incomplete or contradicts its source", {"problems": problems[:40]})
    return content


def previous_problems(db, op: AiOperation) -> list[str]:
    """Task 11-26-ai-assembly-p0 (design §5.5): what the previous attempt of this request failed, for the design's first
    message: the items of the operation's own retry record (``request.recovery.feedback``, the newest failure), else of
    the feedback ``orchestrator.spawn_child`` copied from its root (``recovery_feedback``), else of its root's
    ``recovery.feedback``; [] without any."""
    from .design_validation import recovery_feedback
    from .orchestrator import root_of

    req = op.request or {}
    root = db.get(AiOperation, root_of(op)) if root_of(op) != op.id else None
    for feedback in (recovery_feedback(req), req.get("recovery_feedback"), recovery_feedback(root.request if root else None)):
        if isinstance(feedback, dict) and feedback.get("items"):
            return [str(item) for item in feedback["items"]]
    return []


def synthesize(db, parent: EngineeringSpecVersion, *, model_ref: Any, node_run_id: uuid.UUID,
               op: AiOperation | None = None, workflow_run_id: uuid.UUID | None = None,
               unit: Any = None) -> EngineeringSpecVersion:
    from ..ai import engineering_design_agent, retry
    from ..ai.providers.base import ProviderError
    from . import ai as ai_svc, engineering_spec as specs, orchestration
    from ..security import project_access
    from ..models import Project, ProjectMember, User

    # Workspace requests keep their exact original-message check and never fall back to workflow authority.
    authorization = operation_authorization(db, op) if op is not None else workflow_authorization(
        db, run_id=workflow_run_id, node_run_id=node_run_id)
    if authorization is None:
        if op is not None:
            return parent
        raise AppError(422, "design_authorization_missing", "Design requires an explicit opt-in on the frozen workflow spec step")
    run_id = op.run_id if op is not None else workflow_run_id
    run, node = db.get(WorkflowRun, run_id), db.get(NodeRun, node_run_id)
    if (run is None or node is None or node.run_id != run.id or node.node_type != "engineering_spec"
            or parent.project_id != run.project_id or (op is not None and op.project_id != run.project_id)):
        raise AppError(422, "design_authorization_missing", "Design source and spec step must belong to the same project and run")
    actor_id = op.user_id if op is not None else run.created_by
    project_id = run.project_id

    def checkpoint(ids: list[str]) -> None:
        active_limits = retry.current_limits()
        if active_limits and (stop := active_limits.stop_reason(calls=False)):
            raise AppError(409, stop.code, stop.message, {"call_ids": ids})
        # Sessions do not expire on commit. Refresh live access/cancellation facts after external I/O.
        db.refresh(run, attribute_names=["cancel_requested", "status"])
        if run.cancel_requested or run.status == "cancelled":
            raise AppError(409, "cancelled", "The design run was cancelled", {"call_ids": ids})
        if op is not None:
            db.refresh(op, attribute_names=["status"])
            if op.status == "cancelled":
                raise AppError(409, "cancelled", "The design request was cancelled", {"call_ids": ids})
        user = db.get(User, actor_id, populate_existing=True)
        if user is None:
            raise AppError(401, "unauthorized", "The design user no longer exists", {"call_ids": ids})
        project = db.get(Project, project_id, populate_existing=True)
        member = db.get(ProjectMember, {"project_id": project_id, "user_id": actor_id}, populate_existing=True)
        if project is None or member is None:
            # A missing refresh result must not fall through to an older, strongly referenced identity-map row.
            raise AppError(404, "not_found", "project not found", {"call_ids": ids})
        try:
            project_access(db, user, project_id, "design")
        except AppError as exc:
            raise AppError(exc.status, exc.code, exc.message, {**(exc.details or {}), "call_ids": ids}) from exc

    checkpoint([])
    from . import routing_takeover as takeover
    from .assistant_context import _budget

    # Routing R2 (design §4.3): with a ``unit`` (the engineering_spec node's, over the run's frozen (``design_planning``,
    # ``planning``) chain) a provider failure the trigger table names moves the design to the unit's next step; each
    # step's calls are recorded and attached before the next starts. Without one: today's single model (``model_ref``).
    ids: list[str] = []
    previous = previous_problems(db, op) if op is not None else []
    while True:
        try:
            provider, cfg = unit.provider(db) if unit is not None else ai_svc.provider_for(db, "planning", model_ref)
        except ProviderError as exc:
            if unit is not None and unit.take_over(takeover.Failure.of_error(exc)) is not None:
                continue
            raise AppError(422, exc.code, exc.message, {"call_ids": ids} if ids else None) from exc
        _, _, _, available, _ = _budget(cfg)
        original = deepcopy(parent.content or {})
        db.commit()  # input/source version durable before provider I/O
        outcome = engineering_design_agent.run_design(provider, authorization["text"], original, available_tokens=available,
                                                      previous_problems=previous)
        step_ids = specs._record_calls(db, outcome.calls, ai_operation_id=op.id if op is not None else None)
        orchestration.attach_spec_calls(db, parent, node_run_id=node_run_id, ids=step_ids)
        ids = ids + step_ids
        checkpoint(ids)
        if not (outcome.error and unit is not None and outcome.raised is not None
                and unit.take_over(takeover.Failure.of_error(outcome.raised)) is not None):
            break
    if outcome.error:
        retryable = bool(outcome.error.get("retryable"))
        raise AppError(422, outcome.error["code"], outcome.error["message"],
                       {**(outcome.error.get("details") or {}), "call_ids": ids, "retryable": retryable,
                        **({"recovery": "retry_design"} if retryable else {})})
    report = {**authorization, **outcome.report, "prompt_version": engineering_design_agent.PROMPT_VERSION,
              "model": {"provider": provider.provider_name, "model_id": provider.model_id}, "ai_call_ids": ids,
              "assumption_ids": [a["id"] for a in outcome.content["assumptions"] if a.get("author") == "ai_design"],
              "status": "unconfirmed", "simulated": provider.simulated}
    return specs.derive_rule_version(db, parent, content=outcome.content, created_by=actor_id,
                                     note={"rule": "authorized_engineering_design", "authorization_sha256": authorization["sha256"]},
                                     ai_call_ids=ids, simulated=provider.simulated, planning_extra={"design": report})


def report_files(report: dict[str, Any]) -> dict[str, bytes]:
    lines = ["# AI engineering design basis — unconfirmed", report.get("rationale", ""), "", "## Motion", report.get("motion", ""),
             "", "## Calculations (analytical estimates, not independent validation)"]
    for c in report.get("calculations") or []:
        lines += [f"### {c['name']}", f"Formula: {c['formula']}", f"Substitution: {c['substitution']}", f"Result: {c['result']}", f"Limits: {c['limitations']}"]
    lines += ["", "## Not yet verified", *["- " + x for x in report.get("unverified") or []], "", "## Original human requirements", report.get("text", "")]
    return {"report/design_basis.json": json.dumps(report, ensure_ascii=False, indent=2).encode(),
            "report/design_basis.md": "\n".join(lines).encode()}
