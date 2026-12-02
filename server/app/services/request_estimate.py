"""How long a live main-agent request usually takes on this deployment (11-27-ux-first-minutes A, AC2; design §3.2).

The server's estimate of the whole request, from this deployment's own finished requests and kept apart from the
request clock: :func:`app.services.run_progress.request_timings` adds it as ``timing.estimate`` while the request is
live. It is labelled an estimate wherever shown and never moves the clock or a percentage
(``.trellis/spec/backend/run-progress-contract.md``).

Rows: the last :data:`ROWS` terminal main-agent requests (``ai_operations`` roots), each with its duration (the
latest end of its operations, the request clock's terminal, minus the root's creation) and its keys:

- ``policy``: the root's execution policy;
- ``input``: ``edit`` (the target is a part, a revision, a selection or an assembly / drawing document version),
  ``drawing`` (a PDF / image / DXF / DWG reference or material), ``step`` (a STEP reference) or ``text``;
- ``structure``: the declared scope's ``structure``, once the scope exists;
- ``components``: the scope's component count (the sum of ``count``), bucketed 1, 2-4, 5-9, 10+;
- ``definitions``: the adopted design's part definitions (the design state's current ref), the same buckets.

Excluded: a cancelled request, a simulated one (its root, or any ``ai_request_outcomes`` row of it), and one that has
not ended (an operation still open, or a completion that still has to wake its turn: the clock's wake rule).

Selection: the groups of :data:`GROUPS`, narrow to wide; the narrowest whose keys the root already has and that holds
at least :data:`MIN_N` rows gives ``{low_s, high_s, n, basis}``: p25 and p80 (nearest rank) rounded to 5 s, ``basis``
naming only the keys used. None below that. The keys appear as the request goes on (input at the send, the scope once
declared, the design once adopted), so the basis narrows; that is never shown as progress.

The row table is cached per process for :data:`TTL_S` seconds under a lock and reloaded lazily by the first call after
that (three bounded statements); a call with a warm cache runs none. :func:`clear_cache` empties it (tests).
"""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from sqlalchemy import String, cast, exists, or_, select
from sqlalchemy.orm import Session

from ..models import AiOperation, AiRequestOutcome
from . import assistant_refs as refs
from . import run_progress

#: At most this many of the latest terminal main-agent requests make the rows.
ROWS = 200
#: A group gives an estimate from this many requests on.
MIN_N = 5
#: Seconds the row table stays cached in this process.
TTL_S = 300.0
#: The range's lower and upper quantiles (nearest rank) and their rounding step in seconds.
LOW_Q, HIGH_Q, STEP_S = 25, 80, 5
#: Candidate groups from narrow to wide.
GROUPS: tuple[tuple[str, ...], ...] = (("policy", "input", "structure", "definitions"),
                                       ("policy", "input", "structure", "components"),
                                       ("policy", "input", "structure"), ("policy", "input"), ("policy",))
#: Target kinds whose request changes what exists (``input = edit``).
EDIT_TARGETS = frozenset({"part", "part_revision", "cad_selection", "assembly_revision", "drawing_document_version"})
_DRAWING_NAMES = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", *refs.CAD_DRAWING_EXTS)


@dataclass(frozen=True)
class _Row:
    keys: dict[str, str | None]
    seconds: float


_lock = threading.Lock()
_cache: tuple[float, list[_Row]] | None = None
_clock = time.monotonic  # tests move it


def clear_cache() -> None:
    global _cache
    with _lock:
        _cache = None


def estimate(db: Session, root: AiOperation) -> dict[str, Any] | None:
    """The estimate of a main-agent request from its root (None for any other request, or below :data:`MIN_N`)."""
    from .orchestrator import is_turn, root_of

    if not is_turn(root) or root_of(root) != root.id or (root.request or {}).get("parent_op_id"):
        return None
    keys = keys_of(root.execution_policy, root.request, root.result)
    if keys["policy"] is None:
        return None
    rows = _rows(db)
    for group in GROUPS:
        if any(keys[k] is None for k in group):
            continue
        seconds = sorted(r.seconds for r in rows if all(r.keys[k] == keys[k] for k in group))
        if len(seconds) >= MIN_N:
            return {"low_s": _step(_rank(seconds, LOW_Q)), "high_s": _step(_rank(seconds, HIGH_Q)), "n": len(seconds),
                    "basis": {k: keys[k] for k in group}}
    return None


def keys_of(policy: Any, request: Any, result: Any) -> dict[str, str | None]:
    """A request's keys from its root's execution policy, request and result (None: not known yet)."""
    request = request if isinstance(request, dict) else {}
    scope = request.get("scope") if isinstance(request.get("scope"), dict) else {}
    structure = scope.get("structure")
    return {"policy": policy if isinstance(policy, str) and policy else None, "input": input_kind(request),
            "structure": structure if isinstance(structure, str) and structure else None,
            "components": bucket(_components(scope)), "definitions": bucket(_part_definitions(result))}


def input_kind(request: dict[str, Any]) -> str:
    target = request.get("target")
    if isinstance(target, dict) and target.get("kind") in EDIT_TARGETS:
        return "edit"
    items = [r for r in (target, *(request.get("references") or [])) if isinstance(r, dict)]
    materials = [m for m in request.get("materials") or [] if isinstance(m, dict)]
    if any(_drawing(r) for r in items) or any(str(m.get("name") or "").lower().endswith(_DRAWING_NAMES) for m in materials):
        return "drawing"
    return "step" if any(refs.is_step_file(r) for r in items) else "text"


def bucket(n: int | None) -> str | None:
    if n is None or n < 1:
        return None
    return "1" if n == 1 else "2-4" if n <= 4 else "5-9" if n <= 9 else "10+"


def _drawing(ref: dict[str, Any]) -> bool:
    if ref.get("file_kind") in refs.DRAWING_FILE_KINDS or refs.cad_drawing_format(ref) or refs.is_drawing_asset(ref):
        return True
    return ref.get("kind") == "file_version" and refs.file_name_of(ref).lower().endswith(_DRAWING_NAMES)


def _components(scope: dict[str, Any]) -> int | None:
    counts = []
    for c in scope.get("components") or []:
        if isinstance(c, dict):
            try:
                counts.append(max(1, int(c.get("count") or 1)))
            except (TypeError, ValueError):
                counts.append(1)
    return sum(counts) if counts else None


def _part_definitions(result: Any) -> int | None:
    """The part definitions of the design the request adopted: its root's design projection, when that is the design
    state's current ref and adopted (not waiting for the person)."""
    from .design_plans import STATE

    if not isinstance(result, dict):
        return None
    plan, state = result.get("design_plan"), result.get(STATE)
    current = ((state.get("current_ref") if isinstance(state, dict) else None) or {}).get("version_id")
    if not isinstance(plan, dict) or not current or plan.get("status") != "adopted" or (plan.get("ref") or {}).get("version_id") != current:
        return None
    n = (plan.get("structure") or {}).get("part_definitions")
    return n if isinstance(n, int) else None


def _rank(seconds: list[float], q: int) -> float:
    """The nearest-rank ``q``-th percentile of sorted values."""
    return seconds[max(1, -(-q * len(seconds) // 100)) - 1]


def _step(seconds: float) -> int:
    return int(STEP_S * math.floor(seconds / STEP_S + 0.5))


def _rows(db: Session) -> list[_Row]:
    global _cache
    with _lock:
        now = _clock()
        if _cache is None or now - _cache[0] >= TTL_S:
            _cache = (now, _load(db))
        return _cache[1]


def _load(db: Session) -> list[_Row]:
    """The row table: the latest :data:`ROWS` main-agent roots, their operations (grouped by the request clock's own
    rule, ``run_progress._request_id``) and the wake states of the ended ones; only the JSON keys used are read."""
    from .assistant import TERMINAL
    from .design_plans import STATE
    from .orchestrator import RUNTIME

    op, req, res = AiOperation, AiOperation.request, AiOperation.result
    simulated = exists().where(AiRequestOutcome.root_request_id == op.id, AiRequestOutcome.simulated.is_(True))
    roots = db.execute(
        select(op.id, op.conversation_id, op.created_at, op.execution_policy, req["target"], req["references"], req["materials"],
               req["scope"], res["design_plan"], res[STATE])
        .where(op.kind == "ask", req["runtime"].astext == RUNTIME,
               or_(req["root_op_id"].astext.is_(None), req["root_op_id"].astext == cast(op.id, String)),
               req["parent_op_id"].astext.is_(None), op.status.in_([s for s in TERMINAL if s != "cancelled"]),
               op.simulated.is_(False), ~simulated)
        .order_by(op.created_at.desc(), op.id.desc()).limit(ROWS)).all()
    if not roots:
        return []
    ids = [r[0] for r in roots]
    members = {m.id: m for m in (
        SimpleNamespace(id=i, status=status, generation=generation, end=finished or updated, retry_of=retry_of, message_id=message_id,
                        request={"root_op_id": root_op, "parent_op_id": parent, "trigger": {"operation_id": trigger}})
        for i, status, generation, finished, updated, retry_of, message_id, root_op, parent, trigger in db.execute(
            select(op.id, op.status, op.generation, op.finished_at, op.updated_at, op.retry_of, op.message_id,
                   req["root_op_id"].astext, req["parent_op_id"].astext, req["trigger"]["operation_id"].astext)
            .where(op.conversation_id.in_({r[1] for r in roots}),
                   or_(op.id.in_(ids), req["root_op_id"].astext.in_([str(i) for i in ids])))).all())}
    groups: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for m in members.values():
        groups[run_progress._request_id(m, members.get)].append(m)
    ended = {i: groups[i] for i in ids if groups.get(i) and all(m.status in TERMINAL for m in groups[i])}
    # The clock's wake rule (reads id and generation only): a completion still to wake its turn has not ended.
    wake = run_progress.wake_states(db, [m for group in ended.values() for m in group])  # type: ignore[misc]
    out = []
    for i, _conv, created, policy, target, references, materials, scope, plan, state in roots:
        group = ended.get(i)
        if not group or any(wake.get(m.id) in run_progress.WAKING for m in group):
            continue
        keys = keys_of(policy, {"target": target, "references": references, "materials": materials, "scope": scope},
                       {"design_plan": plan, STATE: state})
        out.append(_Row(keys, max(0.0, (max(m.end for m in group) - created).total_seconds())))
    return out
