"""Scope contracts of parts (``app/cad/scope_contract.py``; task 11-11 WP06 AC21).

A part's contract lives on the part (``Part.scope_contract``: ``{"versions": [sealed, ...]}``, append-only; the last
is the head). Only a person who may change the project's models changes it, under the part lock and only while its
head is the one the person saw (``expected_sha256``; else 409 ``scope_contract_stale`` naming the current head), so an
authorization is never granted against a version nobody read. The save of a model checks under the same lock that the
contract its run was made under is still the head (:func:`require_current`): a result of an older contract — e.g. one
whose authorization was revoked while its source review ran — stays a candidate, never the current revision. A contract
names the drawing it was made from (``source``, :func:`source_of`): its evidence ids are positional, so a run of
another drawing is refused before it starts (:func:`source_mismatch`) instead of reading another drawing's items.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from ..cad import scope_contract as S
from ..errors import AppError, conflict, not_found
from ..models import AiOperation, Part, User
from .audit import audit


def head(part: Part | None) -> dict[str, Any] | None:
    """The part's contract in effect (its head version, sealed), None without one."""
    store = part.scope_contract if part is not None and isinstance(part.scope_contract, dict) else None
    versions = (store or {}).get("versions") or []
    return versions[-1] if versions else None


def _writer(db: Session, user: User, part: Part) -> None:
    from ..security import project_access

    project_access(db, user, part.project_id, "design")


def _commit(db: Session, user: User, part_id: uuid.UUID, make: Any, expected_sha256: str | None) -> dict[str, Any]:
    from . import revisions as rev_svc

    part = db.get(Part, part_id)
    if part is None:
        raise not_found("part")
    _writer(db, user, part)
    part = rev_svc.lock_part(db, part_id)
    cur = head(part)
    if (cur or {}).get("sha256") != expected_sha256:
        raise conflict("scope_contract_stale", "the part's scope contract changed meanwhile; reload it first",
                       current=S.binding(cur))
    try:
        sealed = make(cur)
    except S.ContractError as exc:
        raise AppError(422, exc.code, exc.message, exc.details) from None
    except ValueError as exc:  # pydantic: a malformed item / authorization
        raise AppError(422, "scope_contract_invalid", str(exc)[:500]) from None
    found = S.problems(sealed)
    if found:
        raise AppError(422, "scope_contract_invalid", "items read more than their source text states",
                       {"problems": found[:20]})
    part.scope_contract = {"versions": [*((part.scope_contract or {}).get("versions") or []), sealed]}
    audit(db, action="part.scope_contract", subject_type="part", subject_id=part.id, user_id=user.id,
          project_id=part.project_id, data={**S.binding(sealed), "waivers": S.waivers(sealed)})
    db.flush()
    return sealed


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def save_items(db: Session, user: User, part_id: uuid.UUID, *, expected_sha256: str | None,
               items: Sequence[Mapping[str, Any]], source: Mapping[str, Any] | None = None, label: str | None = None,
               general_tolerance: Mapping[str, str] | None = None) -> dict[str, Any]:
    """A new contract (no head yet: ``expected_sha256`` None) or the head's next version with these items. Items may
    request estimate / omit; nothing takes effect before :func:`authorize`."""
    def make(cur: dict[str, Any] | None) -> dict[str, Any]:
        if cur is None:
            return S.new(items=items, source=source or {}, label=label or "", general_tolerance=general_tolerance)
        return S.revise(cur, items=items, label=label, source=source, general_tolerance=general_tolerance)

    return _commit(db, user, part_id, make, expected_sha256)


def table_of_operation(db: Session, user: User, operation_id: uuid.UUID, part_id: uuid.UUID) -> dict[str, Any]:
    """The requirement table a modeling request of ``part_id`` recorded (its record's ``scope_contract.table``, with
    the ``source`` it was read from), read with the operation's own access check; 404 when it has none, 422
    ``scope_table_other_part`` for a request that modelled another part."""
    from .assistant import load_operation

    op: AiOperation = load_operation(db, user, operation_id)[0]
    if op.part_id != part_id:
        raise AppError(422, "scope_table_other_part", "that modeling request is of another part: its requirement "
                       "table cannot be this part's scope contract")
    table = (((op.result or {}).get("engine") or {}).get("scope_contract") or {}).get("table")
    if not isinstance(table, dict):
        raise not_found("requirement table")
    return table


def authorize(db: Session, user: User, part_id: uuid.UUID, *, expected_sha256: str, statement: str,
              dispositions: Mapping[str, str]) -> dict[str, Any]:
    """The person ``user`` grants exactly these item dispositions (one event naming them) on the head they saw."""
    return _commit(db, user, part_id, lambda cur: S.authorize(_need(cur), actor_id=str(user.id), at=_now(),
                                                              statement=statement, dispositions=dict(dispositions)),
                   expected_sha256)


def revoke(db: Session, user: User, part_id: uuid.UUID, *, expected_sha256: str, statement: str,
           item_ids: Sequence[str]) -> dict[str, Any]:
    """The person ``user`` revokes these items' waivers on the head they saw: checks made under it become stale."""
    return _commit(db, user, part_id, lambda cur: S.revoke(_need(cur), actor_id=str(user.id), at=_now(),
                                                           statement=statement, item_ids=item_ids),
                   expected_sha256)


def _need(cur: dict[str, Any] | None) -> dict[str, Any]:
    if cur is None:
        raise S.ContractError("scope_contract_missing", "the part has no scope contract to authorize")
    return cur


def source_of(drawing: Any, file_version_id: Any = None) -> dict[str, Any]:
    """The identity of the drawing a run reads, as a contract made from it records it (``source``): the file versions
    of its documents in evidence order (``detail["source_documents"]``: S1, S2, …), else the one ``file_version_id``."""
    docs = drawing.detail.get("source_documents") or ([{"id": file_version_id}] if file_version_id else [])
    return {"file_version_ids": [str(d["id"]) for d in docs]}


def source_mismatch(contract: Mapping[str, Any] | None, source: Mapping[str, Any]) -> AppError | None:
    """409 ``scope_contract_source_mismatch`` when the part's contract was made from another drawing than ``source``
    (:func:`source_of`): its evidence ids would name other annotations. None without a contract or when it matches."""
    if contract is None or (contract.get("source") or {}).get("file_version_ids") == source["file_version_ids"]:
        return None
    return conflict("scope_contract_source_mismatch", "the part's scope contract was made from another drawing; save a "
                    "contract for this drawing first", contract=S.binding(contract),
                    contract_source=contract.get("source"), source=dict(source))


def require_current(db: Session, part_id: uuid.UUID, used: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """In the caller's save transaction, under the part lock: the head contract, which must be the one the result was
    made under (``used``: its binding; None: made without one). 409 ``scope_contract_stale`` otherwise — nothing is
    saved and the result stays a candidate."""
    from . import revisions as rev_svc

    cur = head(rev_svc.lock_part(db, part_id))
    if (cur or {}).get("sha256") != (used or {}).get("sha256"):
        raise AppError(409, "scope_contract_stale", "the scope contract changed while this model was made; it is kept "
                       "as a candidate and not formally saved", {"used": dict(used) if used else None,
                                                                 "current": S.binding(cur), "formally_saved": False})
    return cur


__all__ = ["authorize", "head", "require_current", "revoke", "save_items", "source_mismatch", "source_of",
           "table_of_operation"]
