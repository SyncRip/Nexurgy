"""The ten task kinds of evaluation: which AI roles and model slots a kind covers.

Pure module (no ``app.models``, no ``app.db``): ``tests/test_eval_kinds.py`` pins ``KINDS`` to ``models.EVAL_KINDS`` and the
role lists to ``models.AI_ROLES``. The admin kinds view shows these lists; the scoreboard (E3) and capture (E4) read them.
"""

from __future__ import annotations

#: Equal to ``models.EVAL_KINDS``. The order is the order the admin views list them in.
KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "collab_review", "main_agent",
         "design_planning", "spec_extraction", "other")

#: kind -> the roles (``models.AI_ROLES``) whose calls belong to it. Every role but ``peer_reviewer`` is in exactly one.
ROLES_OF_KIND: dict[str, tuple[str, ...]] = {
    "part_model": ("part_modeling", "race_decision"),
    "drawing_to_model": ("drawing_modeling", "drawing_capability_review", "drawing_source_plan", "drawing_source_patch",
                         "drawing_source_review"),
    "drawing_2d": ("drafting", "drafting_edit", "drawing_config"),
    "assembly": ("assembly_placement", "assembly_placement_review", "assembly_edit"),
    "drawing_reading": ("drawing_recognition", "drawing_intake"),
    "collab_review": ("collab_reviewer",),
    "main_agent": ("main_agent", "ask"),
    "design_planning": ("design_planner", "engineering_design"),
    "spec_extraction": ("spec_extract", "spec_skeleton", "spec_resolve", "spec_answer", "spec_structure_review",
                        "spec_alias"),
    "other": ("workflow_edit", "material_reader", "collab_planner", "collab_executor", "prompt_enhancer", "task_draft"),
}

#: kind -> the frozen model slots (``models.MODEL_SLOTS``) a configuration must be usable under for the kind. A
#: collaboration reviewer runs on an agent profile's own model, so ``collab_review`` names no slot.
SLOTS_OF_KIND: dict[str, tuple[str, ...]] = {
    "part_model": ("modeling",),
    "drawing_to_model": ("modeling",),
    "drawing_2d": ("assistant",),
    "assembly": ("modeling", "assistant", "planning"),
    "drawing_reading": ("intake",),
    "collab_review": (),
    "main_agent": ("assistant",),
    "design_planning": ("planning",),
    "spec_extraction": ("planning",),
    "other": ("modeling", "assistant", "planning"),
}

_KIND_OF_ROLE = {role: kind for kind, roles in ROLES_OF_KIND.items() for role in roles}


def kind_of_role(role: str | None) -> str | None:
    """The kind a role belongs to; None for an unmapped role (and for ``peer_reviewer``, which is a reviewer of results)."""
    return _KIND_OF_ROLE.get(role) if role else None
