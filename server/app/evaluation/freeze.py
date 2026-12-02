"""The evaluation block frozen into a root request (scoring E2, design section 9).

A root request sent with the ``evaluation`` flag on stores one block in its request snapshot: the settings version, the
mode, the number of reviewers per result and the models that take part per kind. Its children, retries, continuations,
reopened generations and woken turns read the **root's** block through ``root_op_id`` (:func:`evaluation_block`), never the
current settings, so one request is judged under one set of rules. No user-facing response carries the block: the requester
must not learn which other models take part (``assistant.operations_out`` removes it).

:func:`freeze_block` never fails a request: it runs in a savepoint and returns None when anything goes wrong (logged on
``partroute.evaluation``); the request then carries no block and is simply not ranked. ``routing_settings_version`` is the
newest model-routing settings version (``routing_settings``, 0 when none) while the flag ``routing`` is on and null while it
is off (routing R1, ``.trellis/tasks/11-18-routing-lists-and-settings/design.md`` §4.5); it is read inside the same savepoint.
The per-kind list versions are not in the block: routing R2's model bundle holds them.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import AiOperation, EvalKindModel, ModelConfigRow, RoutingSettings
from ..services import feature_flags as features
from . import kinds as kind_table
from . import settings as eval_settings

log = logging.getLogger("partroute.evaluation")

#: The key of the block in an operation's ``request``.
KEY = "evaluation"
#: Shape version of the block.
BLOCK_VERSION = 1


def _models_by_kind(db: Session) -> dict[str, list[dict[str, Any]]]:
    """Per kind, the enabled configurations that take part, in routing order (``priority_position`` first, unset last) and
    then by id; a kind with none is left out. ``config_version`` is informational: a job freezes its model at claim."""
    rows = db.execute(
        select(EvalKindModel.kind, EvalKindModel.model_config_id, EvalKindModel.priority_position, ModelConfigRow.config_version)
        .join(ModelConfigRow, ModelConfigRow.id == EvalKindModel.model_config_id)
        .where(EvalKindModel.takes_part.is_(True), ModelConfigRow.enabled.is_(True))).all()
    grouped: dict[str, list[tuple[Any, ...]]] = {}
    for kind, config_id, position, version in rows:
        grouped.setdefault(kind, []).append((position is None, position or 0, str(config_id), version))
    return {kind: [{"config_id": cid, "config_version": version} for _, _, cid, version in sorted(grouped[kind])]
            for kind in kind_table.KINDS if kind in grouped}


def _routing_settings_version(db: Session) -> int | None:
    """The newest routing settings version (0 when none) while the flag ``routing`` is on; null while it is off."""
    if not features.enabled("routing"):
        return None
    return db.scalar(select(func.max(RoutingSettings.version))) or 0


def freeze_block(db: Session) -> dict[str, Any] | None:
    """The block a new root request stores, or None: the flag is off, or reading the settings failed (logged; never raised).
    Reads only; the caller stores the dict in the request snapshot and commits with it."""
    if not features.enabled("evaluation"):
        return None
    db.flush()  # the caller's own pending writes fail as they would anyway: outside the guarded block
    try:
        with db.begin_nested():
            current = eval_settings.current(db)
            return {
                "v": BLOCK_VERSION, "settings_version": current.version,
                "routing_settings_version": _routing_settings_version(db),
                "mode": current.mode, "reviewers_per_result": current.reviewers_per_result,
                "models_by_kind": _models_by_kind(db), "frozen_at": datetime.now(UTC).isoformat(),
            }
    except Exception:  # noqa: BLE001 - bookkeeping: never a reason to fail the request it belongs to
        log.exception("the evaluation block was not frozen")
        return None


def _root_id(op: AiOperation) -> uuid.UUID:
    from ..services import orchestrator

    return orchestrator.root_of(op)


def evaluation_block(db: Session, op: AiOperation) -> dict[str, Any] | None:
    """The block of the request ``op`` belongs to: its root's, found through ``request.root_op_id`` (a child, a person's retry
    of a child, a continuation, a reopened generation and a woken turn all name their root; a retried root turn and a direct
    operation are their own root and carry their own copy). None when the root stored none. Read-only."""
    root_id = _root_id(op)
    root = op if root_id == op.id else db.get(AiOperation, root_id)
    if root is None:
        return None
    block = (root.request or {}).get(KEY)
    return block if isinstance(block, dict) else None


def public_request(request: dict | None) -> dict | None:
    """An operation's request as a user may see it: the evaluation block removed (it names the models that take part), a
    version-2 model bundle without its ``routing``, ``snapshots`` and ``chains`` (routing R2: they name every step's model;
    ``entries`` stay as today), and every frozen snapshot without its ``base_url`` and route id, every text without a key
    reference, server setting or endpoint host (F-P1: ``ai.public_snapshots``)."""
    if not isinstance(request, dict):
        return request
    from ..services import ai as ai_svc
    from ..services import routing_chains

    bundle = request.get("model_snapshots")
    public = routing_chains.public_bundle(bundle)
    if KEY not in request and public is bundle:
        return ai_svc.public_snapshots(request)
    out = {k: v for k, v in request.items() if k != KEY}
    if public is not bundle:
        out["model_snapshots"] = public
    return ai_svc.public_snapshots(out)
