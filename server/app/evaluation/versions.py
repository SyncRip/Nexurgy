"""What a benchmark run measures: the code tree, the prompt versions and the CAD versions (E3 design §6.1).

``code_tree_sha256`` reads files only (standard library); the prompt and CAD versions import the product, so they are
read where the run executes (the API image or a checkout with its venv).
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..config import SERVER_DIR

#: The trees whose Python files make the measured code (``SERVER_DIR``-relative).
CODE_TREES = ("app", "eval_graders", "cad_engines")
#: Non-Python files the measured code sends to the model.
GUIDANCE = "app/modeling_guidance/content"


def tree_sha256(root: Path, trees: tuple[str, ...] = CODE_TREES) -> str:
    """sha256 over the sorted relative paths and bytes of ``<tree>/**/*.py`` under ``root``, and of the modeling guidance
    (``app/modeling_guidance/content``: text the modeling prompt carries, so a change of it is a change of the code
    measured)."""
    h = hashlib.sha256()
    files = sorted({p for t in trees for p in (root / t).rglob("*.py") if p.is_file() and "__pycache__" not in p.parts}
                   | {p for p in (root / GUIDANCE).rglob("*") if p.is_file()})
    for path in files:
        rel = path.relative_to(root).as_posix().encode("utf-8")
        data = path.read_bytes()
        h.update(len(rel).to_bytes(4, "big") + rel + len(data).to_bytes(8, "big") + data)
    return h.hexdigest()


@lru_cache(maxsize=1)
def code_tree_sha256() -> str:
    """The measured code's hash, once per process."""
    return tree_sha256(SERVER_DIR)


def prompt_versions() -> dict[str, str]:
    from ..ai import race_decision, repair_feedback
    from ..ai.prompts import MODELING_PROMPT_VERSION, ORIENTATION_VERSION, PROMPT_CLEANUP_VERSION
    from ..cad import base_facts

    # base_facts: the renderer of the C1a block; repair_feedback: the P1 block and its distance rule; prompt_cleanup and
    # orientation: the P1 prompt texts (each sent only with its option; a run's variant says whether it was on)
    return {"modeling": MODELING_PROMPT_VERSION, "race_decision": race_decision.PROMPT_VERSION,
            "base_facts": base_facts.VERSION, "repair_feedback": repair_feedback.PROMPT_VERSION,
            "prompt_cleanup": PROMPT_CLEANUP_VERSION, "orientation": ORIENTATION_VERSION}


def cad_versions() -> dict[str, Any]:
    from ..cad import conformance, race_build
    from ..services.ai_modeling import engine_request

    policy = engine_request({}).policy
    locks = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted((SERVER_DIR / "cad_engines" / "envs").glob("*.lock"))}
    return {"kernel": race_build.KERNEL_VERSION, "validator": conformance.VALIDATOR_VERSION,
            "tool_policy": {"preferred_tool": policy.preferred_tool, "allowed_tools": list(policy.allowed_tools)},
            "engine_locks": locks}
