"""Which role made an AI call: the map from what a call site writes (purpose, schema name, prompt version, harness role)
to a value of ``models.AI_ROLES``.

Pure module: no database, no import of ``app.models`` (directory rule: ``ai/`` never imports ``models`` / ``db``). The
role list below must equal ``models.AI_ROLES`` and every purpose a call site writes must resolve; both are enforced by
``tests/test_ai_roles.py``, so a new ``model_call(purpose=...)`` needs an entry here.

``is_repair`` is true for a call the role's own loop made after a failed one, false for a first call or a role that
makes one call per unit, and ``None`` where the role repairs without marking it (the purpose never says): a repair count
over such a role is unknown, never 0.
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger("partroute.ai.roles")

#: Equal to ``models.AI_ROLES`` (tests/test_ai_roles.py). ``peer_reviewer``: the review call of ``ai/peer_review.py``.
ROLES = ("main_agent", "ask", "part_modeling", "drawing_modeling", "race_decision", "drawing_capability_review",
         "drawing_source_plan", "drawing_source_patch", "drawing_source_review", "assembly_placement",
         "assembly_placement_review", "assembly_edit", "drafting", "drafting_edit", "drawing_config", "drawing_intake",
         "drawing_recognition", "design_planner", "engineering_design", "spec_extract", "spec_skeleton",
         "spec_resolve", "spec_answer", "spec_structure_review", "spec_alias", "workflow_edit", "material_reader",
         "collab_planner", "collab_executor", "collab_reviewer", "prompt_enhancer", "task_draft", "peer_reviewer")
#: Roles no call site writes yet.
UNUSED_ROLES: frozenset[str] = frozenset()

#: Collaboration roles run on an agent profile's own model: their calls carry no model slot.
COLLAB_ROLES = frozenset({"collab_planner", "collab_executor", "collab_reviewer"})

#: ``ai.harness.base.AttemptSpec.role`` of the tool agent -> role.
HARNESS_ROLES = {"orchestrator": "main_agent", "assistant": "ask", "execute": "collab_executor",
                 "review": "collab_reviewer", "pre_review": "collab_reviewer"}

#: Roles a call site names with ``call_identity.hint`` where purpose, schema and prompt are shared with another role,
#: and the purpose whose calls the hint may re-label (a hint never re-labels another purpose's call).
HINT_ROLES = {"assembly_placement_review": "assembly_placement"}

#: Purposes that name one role whatever the schema: purpose -> (role, is_repair).
_BY_PURPOSE: dict[str, tuple[str, bool | None]] = {
    "modeling": ("part_modeling", False),
    "modeling_repair": ("part_modeling", True),
    "reconstruct": ("drawing_modeling", False),
    "reconstruct_repair": ("drawing_modeling", True),
    # Called again with the previous refusal; nothing in the purpose says whether this call is such a retry.
    "drawing_capability_review": ("drawing_capability_review", None),
    "drawing_source_plan": ("drawing_source_plan", False),
    "drawing_source_plan_repair": ("drawing_source_plan", True),
    "drawing_source_patch": ("drawing_source_patch", False),
    "drawing_source_patch_repair": ("drawing_source_patch", True),
    "drawing_source_review": ("drawing_source_review", False),
    "drawing_source_review_format_repair": ("drawing_source_review", True),
    "race_decision": ("race_decision", False),  # one call per decision (ai/race_decision.py)
    "assembly_placement": ("assembly_placement", None),
    "drawing_intake": ("drawing_intake", False),
    "drawing_intake_repair": ("drawing_intake", True),
    "intake": ("drawing_recognition", False),  # one call per crop (the recognition reader)
    "spec_extract": ("spec_extract", None),
    "spec_skeleton": ("spec_skeleton", None),
    "spec_resolve": ("spec_resolve", None),
    "spec_answer": ("spec_answer", None),
    "spec_structure_review": ("spec_structure_review", None),
    "spec_alias": ("spec_alias", None),
    "engineering_design": ("engineering_design", None),
    "planning_repair": ("collab_planner", True),
    "agent_execute": ("collab_executor", None),
    "agent_review": ("collab_reviewer", None),
    "prompt_enhance": ("prompt_enhancer", None),
    "task_draft": ("task_draft", False),  # one call per draft; its transient retries are the Tracer's, not a repair
    "peer_review": ("peer_reviewer", False),  # ai/peer_review.py: one review, then at most one marked repair
    "peer_review_repair": ("peer_reviewer", True),
}

#: Purposes shared by several roles: (purpose, schema name) -> (role, is_repair).
_BY_SCHEMA: dict[tuple[str, str], tuple[str, bool | None]] = {
    ("assistant", "partroute_assistant_answer"): ("ask", None),
    ("assistant", "partroute_workflow_edit"): ("workflow_edit", None),
    ("assistant", "partroute_drafting"): ("drafting", None),
    ("assistant", "partroute_drafting_edit"): ("drafting_edit", None),
    ("assistant", "partroute_drawing_config"): ("drawing_config", None),
    ("assistant", "partroute_assembly_edit"): ("assembly_edit", None),
    ("assistant", "partroute_material_chunk_notes"): ("material_reader", False),  # one call per chunk
    ("planning", "partroute_design_plan"): ("design_planner", None),
    ("planning", "partroute_collaboration_plan"): ("collab_planner", False),  # its repair is purpose planning_repair
}

#: A tool-agent row has no schema name; its prompt version names the entry (purpose ``assistant``).
_BY_PROMPT_PREFIX = (("assistant-orchestrator-", "main_agent"), ("assistant-ask-tools-", "ask"))

_unknown_logged: set[str] = set()
_lock = threading.Lock()


def resolve(purpose: str, *, schema_name: str | None = None, prompt_version: str | None = None,
            harness_role: str | None = None, hint: str | None = None) -> tuple[str | None, bool | None]:
    """``(role, is_repair)`` of one call; ``(None, None)`` for a call the map does not know (logged once per purpose; the
    test of ``tests/test_ai_roles.py`` keeps that from happening for code in the repository).

    Order: a ``hint`` naming a role of this purpose, the tool agent's ``harness_role``, the purpose (with its schema where
    the purpose is shared), then the prompt version of a tool-agent row."""
    if hint is not None and HINT_ROLES.get(hint) == purpose:
        return hint, None
    if harness_role is not None and harness_role in HARNESS_ROLES:
        return HARNESS_ROLES[harness_role], None
    entry = _BY_SCHEMA.get((purpose, schema_name or "")) or _BY_PURPOSE.get(purpose)
    if entry is not None:
        return entry
    if purpose == "assistant" and prompt_version:
        for prefix, role in _BY_PROMPT_PREFIX:
            if prompt_version.startswith(prefix):
                return role, None
    with _lock:
        first = purpose not in _unknown_logged
        _unknown_logged.add(purpose)
    if first:
        log.warning("no role for purpose %r (schema %r); its calls carry a null role", purpose, schema_name)
    return None, None


_PRIMARY = {
    "main_agent_turn": "main_agent", "ask": "ask", "drawing_reconstruct": "drawing_modeling",
    "drawing_generate": "drawing_config", "drawing_intake": "drawing_intake", "workflow_edit": "workflow_edit",
    "workflow_create": "workflow_edit", "assembly_create": "assembly_placement", "assembly_modify": "assembly_edit",
    "spec_extract": "spec_extract", "spec_version": "spec_extract", "drafting_create": "drafting",
    "drafting_document": "drafting", "drafting_modify": "drafting_edit", "task_draft": "task_draft",
    "recognition_run": "drawing_recognition", "collaboration_planning": "collab_planner",
    "prompt_enhancement": "prompt_enhancer",
}
_EXECUTION_ROLES = {"execute": "collab_executor", "review": "collab_reviewer", "pre_review": "collab_reviewer",
                    "planner": "collab_planner"}


def primary_role(request_kind: str, *, roles_seen: frozenset[str] | set[str] = frozenset(),
                 execution_role: str | None = None) -> str | None:
    """The role that stands for a whole request in its outcome record (``workflow_run`` has none).

    A part model request is ``drawing_modeling`` when one of its counted calls had that role, else ``part_modeling``; a
    collaboration execution follows the execution's own role."""
    if request_kind in ("model_create", "model_modify"):
        return "drawing_modeling" if "drawing_modeling" in roles_seen else "part_modeling"
    if request_kind == "collaboration_execution":
        return _EXECUTION_ROLES.get(execution_role or "execute")
    return _PRIMARY.get(request_kind)
