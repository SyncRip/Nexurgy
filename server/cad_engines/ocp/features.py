"""The material-change checks of protocol 3 (R1 §2.9, §2.11), on raw OCP shapes. OCP + stdlib only.

:func:`expect` is the shape ops' ``expect`` check (cut_missed; run.Build calls it before the boolean on every route),
:func:`check_change` the volume rule of a text op (text_missed; the text builder calls it). Holes and patterns are
``cad_engines/compose.py`` (the kernel's pieces, backoffs and miss checks, once for every route).
"""

from __future__ import annotations

from typing import Any

from cad_engines import query
from cad_engines.ocp import commit
from cad_engines.protocol import fail

def expect(body: Any, tool: Any, want: dict) -> None:
    """A shape op's ``expect`` ({"removes": CODE} | {"adds": CODE}) on the raw ``body`` before the boolean and the
    raw ``tool``: unless :func:`query.removes` / :func:`query.adds` holds, ``fail(CODE, ...)`` (target_not_found, e.g.
    cut_missed "the cut removes no material")."""
    (kind, code), = want.items()
    if not (query.removes(body, [tool]) if kind == "removes" else query.adds(body, [tool])):
        raise fail(code, f"the tool {kind} no material {'from' if kind == 'removes' else 'to'} the body; check "
                         "plane, offset and at")


def check_change(before: Any, result: Any, expected: float, raised: bool, code: str) -> None:
    """The kernel's text rule on the raw ``result`` of the op's boolean: raised material that forms new solids, or a
    volume change below 0.99 * ``expected`` - 1e-6, is ``code`` (details {expected_mm3, changed_mm3}). A result with no
    material is left to COMMIT (empty_result)."""
    kept = commit.keep_solids(result)
    if kept is None:
        return
    if raised and len(commit.solids(kept)) > len(commit.solids(before)):
        raise fail(code, "some raised pieces do not touch the part (they would float as separate solids)")
    changed = (commit.volume(kept) - commit.volume(before)) * (1 if raised else -1)
    if changed < 0.99 * expected - 1e-6:
        raise fail(code, f"the op changes {changed:.4g} mm3 of the {expected:.4g} mm3 it needs",
                   {"expected_mm3": round(expected, 6), "changed_mm3": round(changed, 6)})
