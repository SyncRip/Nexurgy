"""A model revision and the requirement contract its parent owes: what the revision carried of that contract
(:func:`notice`) and an advisory recheck of its geometry against it (:func:`recheck`).

The contract a revision owes its descendants (:func:`contract`) is read from the stored data and never stored: the
contract of the revision it was made from, less what its own requirements supersede, plus those requirements, when
its own requirement check passed (an AI revision, a restore). A revision without a passed list of its own (a manual
save, a template append, an AI revision whose check failed or was not evaluated) passes that contract on unchanged.
A restore was made from the revision it restored, not from the head it replaced (in a copied part, whose restore still
names the original part's revision, from the copy of it). A revision that keeps nothing of its parent's model, none of
its ops (op ids are never reused) and not its base, was made from nothing: a template replacement or a model redrawn
from scratch is a new design and owes only what it states itself (its own save-time advisory, if its caller asked for
one, still compares it with the parent). So a manual edit two saves after an AI revision still owes that revision's
requirements, and a modify round that stored only its own changes still owes the rest of the list it changed.

Both are information only, with one exception: an AI change (a modify round) merges its change check with the
recheck into :func:`modify_report`, and that verdict leads the revision's ``check_status`` and verification (RD-S10:
a current requirement that fails is never behind a limited pass). Such a change also has a change contract, frozen
before its first race (:func:`change_contract`, RC-03), to which the report binds each of its rows. Otherwise the stored requirements,
``checks["conformance"]``, ``check_status``, the verification block, gates and the save itself are exactly what they
would be without them: an owed requirement the new geometry no longer meets never blocks or refuses a save, and the
stored reports are never rewritten. Whether such an edit is blocked or kept for review,
whether features follow a moved face, how a deliberate deletion is confirmed and whether a revision stores the
parent's list plus its own changes are product decisions this module does not take.

Requirement ids are local to one list: a modify reply numbers its own list from R1 (the modify examples in
``ai/prompts.py`` reuse R1 for another feature), so an equal id never identifies the same requirement across
revisions. A contract numbers its requirements R1, R2, … in the order they were added and keeps where each came from
(the revision's ``rev_no`` and the id in its list). A requirement that names another of its list (a wall its
``body``) keeps naming the same target whenever requirements are renumbered: through the same id map, and when the
one it names is superseded, the requirement that superseded it. Two requirements state the same thing when their
contents are equal, a named requirement standing for what it states (lists number them differently). An owed
requirement counts as superseded by one of a newer revision's own requirements only when both state the same target
without any judgement: the envelope (one per part), a wall of the same body (one per body), or a hole requirement for
the same entry points and direction, or for every instance of the same hole op (op ids are never reused), the only
owed requirement of the kind of the part's only op of that kind (its one loft, revolve, sweep …) when the revision
changed that op in place and states it again, a solid's bodies and walls when the revision states an open surface
result (zero thickness), or any other requirement with the same content (a restore states its target's
list again; a revision that states an owed slot unchanged checks it itself, so the advisory does not check it twice).
Every other owed requirement is checked; a finding on one says ``may_be_intended`` when the revision, or a revision
since the one it came from, states a
requirement of the same kind that might be a restatement of it (a moved slot: no rule above recognises it, so both the
old and the new statement stay owed). A list is read as a whole (a wall reads its body there); only when that fails is
each requirement read on its own: one stored in a shape this version cannot read, or naming one that cannot be read,
is owed and reported as not evaluated, never a reason to skip the others.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import math
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, NamedTuple

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from ..cad.ops import ModelSpec
from ..models import ModelRevision

log = logging.getLogger("partroute.parent_contract")

SCHEMA = "partroute.parent_contract_check/1"
#: mm: an entry point and a hole instance are the same point (the modify coverage tolerance, ai/modeling_agent.py)
_TOL = 0.01
#: Fields that name, explain or cite a requirement without changing what it states.
_IDENTITY = ("id", "label", "evidence", "derived", "derivation", "assumed")
#: The field by which a requirement names another requirement of its list (a wall's body).
_REF = "body"
#: Kinds a list states once per target, and the fields that are the target: the envelope and the surface result
#: (``surface``: the whole result's faces, openings and boundaries) once per part, a wall once per body. A newer
#: statement of the kind for the same target supersedes the owed one.
_ONE_PER: dict[str, tuple[str, ...]] = {"envelope": (), "surface": (), "wall": (_REF,)}
_MAX_LINES = 20
#: ``Session.info`` key: revision id → what it owes (:func:`_owed`), so a session reads each revision's contract once.
_MEMO = "partroute.parent_contract"
#: The dispositions of an owed requirement that settle it (:func:`modify_report`); ``open`` ones still need review.
SETTLED = ("kept", "superseded", "not_applicable")
#: The change contract a modify request freezes before its first race (:func:`change_contract`, RC-03).
CONTRACT_SCHEMA = "partroute.change_contract/1"
#: What "the rest stays as it was" measures (:func:`_preservation`); the last two (round bores, the material outside
#: what the change states) on a solid parent only.
MEASURES = ("extents", "placement", "material", "features", "outline")
#: rad: two bore axes are parallel (TOL-AX); a kept bore's axis and diameter are within :data:`_TOL` (TOL-P, RC-03 D9)
_AXIS_RAD = 1e-4

_Key = tuple[int, str]


class _Owed(NamedTuple):
    """One owed requirement: the revision that stated it, as stored (ids of that revision's list), the owed requirement
    it names (``rev_no`` and id: a wall's body, after any supersession; None when it names none), and the requirements
    of the same kind revisions since then stated that might restate it."""

    rev_no: int
    req: dict[str, Any]
    ref: _Key | None = None
    related: tuple[_Key, ...] = ()


def _key(i: _Owed) -> _Key:
    return i.rev_no, str(i.req.get("id"))


def _content(req: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in req.items() if k not in _IDENTITY}


def _dumped(req: Any) -> dict[str, Any]:
    return req.model_dump(mode="json") if isinstance(req, BaseModel) else req


def _stated(req: Any, among: Sequence[Any] = ()) -> dict[str, Any]:
    """What ``req`` (as read, or as stored) states: its content, the requirement it names in its list ``among`` (a
    wall's body) standing for that one's content, so the same statement compares equal in lists numbered differently."""
    out = _content(_dumped(req))
    if isinstance(name := out.get(_REF), str):
        out[_REF] = next((_content(d) for d in map(_dumped, among) if d.get("id") == name), name)
    return out


@functools.cache
def _one_requirement() -> Any:
    from pydantic import TypeAdapter

    from ..cad.requirements import Requirement

    return TypeAdapter(Requirement)


def _read(reqs: Sequence[Any]) -> list[Any]:
    """Each requirement of one list as read, None for one this version cannot read (see the module doc): the list is
    read as a whole; only when that fails is each read on its own, and one naming a requirement that cannot be read
    (a wall without its body) cannot be read either."""
    from ..cad.requirements import parse_requirements

    try:
        return list(parse_requirements(list(reqs)))
    except Exception:  # noqa: BLE001 - some requirement of an older shape: the others are read one by one
        pass
    one = []
    for r in reqs:
        try:
            one.append(_one_requirement().validate_python(r))
        except Exception:  # noqa: BLE001 - a requirement of an older shape
            one.append(None)
    ids = {p.id for p in one if p is not None}
    return [p if p is not None and getattr(p, _REF, None) in ids | {None} else None for p in one]


def _renamed(req: Any, ids: dict[str, str], **update: Any) -> Any:
    """``req`` (as read) with the requirement it names renamed through ``ids`` (and ``update`` applied)."""
    name = getattr(req, _REF, None)
    return req.model_copy(update={**update, **({_REF: ids[name]} if name in ids else {})})


def notice(rev: ModelRevision, parent: ModelRevision | None = None) -> dict[str, Any] | None:
    """What ``rev`` carried of the contract its parent owes (:func:`contract`), read from the stored lists and ops only
    (never stored, so a revision made before this existed reads the same way). None when the parent owes nothing, and
    for a restored revision (it carries the restored revision's own list and rechecks it; :func:`restored`). A revision
    of a copied part (``copy_part``) reads its copied parent, so it says what the revision it copies says. ``carried``:
    owed requirements in its list with the same content; ``restated``: the others its list states again for the same
    target (see the module doc; None when the stored lists could not be read). ``status``: ``dropped`` (no list of its
    own: a manual save, a template, an AI change with nothing to state), ``partial`` (some owed requirements are neither
    carried nor restated: an AI modify stores its own round only), ``carried`` (none is missing).
    ``parent_check_status`` is the parent's own verdict on its own list (``passed``: checked on the parent's STEP);
    ``contract_from``: the rev_nos the owed requirements come from; ``inherited``: some come from a revision before the
    parent. An AI change (a ``modify_report`` with ``dispositions``) also says how many owed requirements it settled
    (``dispositioned``: kept, superseded or not applicable), and its status is read from that count."""
    from .revisions import check_status

    if parent is None:
        db = object_session(rev)
        parent = db.get(ModelRevision, rev.parent_id) if db is not None and rev.parent_id else None
    if parent is None or restored(rev):
        return None
    owed = contract(parent)
    if owed is None:
        return None
    preqs = owed["requirements"]
    mine = [r for r in rev.requirements or [] if isinstance(r, dict)]
    own = [_stated(r, mine) for r in mine]
    same = {r["id"] for r in preqs if _stated(r, preqs) in own}
    restated: int | None = None
    if mine:
        try:
            restated = sum(1 for s in _restatements(preqs, parent, rev, mine) if s["id"] not in same)
        except Exception:  # noqa: BLE001 - a stored list of an older shape: counted by content only
            restated = None
    out = {"parent_revision_id": str(parent.id), "parent_rev_no": parent.rev_no, "parent_requirement_count": len(preqs),
           "parent_check_status": check_status(parent, own_list=True), "requirement_count": len(own), "carried": len(same), "restated": restated,
           "status": "dropped" if not own else "carried" if len(same) + (restated or 0) == len(preqs) else "partial",
           "contract_from": owed["from"], "inherited": _inherited(owed, parent)}
    # An AI change rechecked the whole owed list and gave each requirement its disposition (:func:`modify_report`): it
    # carried every one it kept (rechecked and passed), superseded or found not applicable, not only what it restated.
    report = rev.checks.get("modify_report") if isinstance(rev.checks, dict) else None
    if isinstance(report, dict) and isinstance(report.get("dispositions"), list) and report.get("parent_rev_no") == parent.rev_no:
        settled = sum(1 for d in report["dispositions"] if isinstance(d, dict) and d.get("disposition") in SETTLED)
        out.update(dispositioned=settled, status="carried" if settled == len(preqs) else "partial")
    return out


def contract(rev: ModelRevision) -> dict[str, Any] | None:
    """The requirements ``rev``'s descendants still owe (see the module doc), from the stored requirements, ops,
    ``checks.conformance`` / ``checks.mode`` / ``checks.restored_from`` and parent links only; None when nothing is
    owed. ``requirements``: the list, numbered R1, R2, … in the order they were added; ``origin``: where each came from
    (that id → ``rev_no`` and ``id`` in its revision's list); ``related``: for an owed requirement a revision since the
    one it came from may have restated, the requirements of the same kind that revision stated (that id → [``rev_no``
    and ``id``]); ``mode``: how to check it (the complete-list mode of the newest revision that checked a complete
    list, ``create`` / ``reconstruct``, else ``modify``: only stated features); ``from``: the rev_nos it comes from. A
    revision without a session reads as the root."""
    items, mode = _owed(rev)
    if not items:
        return None
    listed = _listed(items)
    ids = [r["id"] for r in listed]
    return {"requirements": listed,
            "origin": {k: {"rev_no": i.rev_no, "id": str(i.req.get("id"))} for k, i in zip(ids, items)},
            "related": {k: [{"rev_no": n, "id": r} for n, r in i.related] for k, i in zip(ids, items) if i.related},
            "mode": mode, "from": sorted({i.rev_no for i in items})}


def _listed(items: list[_Owed]) -> list[dict[str, Any]]:
    """The owed requirements as one list: numbered R1, R2, … in order, each naming (a wall its body) the contract id of
    the owed requirement it names."""
    ids = {_key(i): f"R{n}" for n, i in enumerate(items, 1)}
    return [{**i.req, "id": ids[_key(i)], **({_REF: ids[i.ref]} if i.ref in ids else {})} for i in items]


def _inherited(owed: dict[str, Any], parent: ModelRevision) -> bool:
    return any(o["rev_no"] != parent.rev_no for o in owed["origin"].values())


def _owed(rev: ModelRevision) -> tuple[list[_Owed], str | None]:
    """(items, mode) of :func:`contract`. Walks up to the first revision this session already read, then folds back
    down, so reading every revision of a part is linear in its length. The memo is safe: none of the fields read here
    changes once a revision is saved."""
    db = object_session(rev)
    memo: dict[Any, Any] = db.info.setdefault(_MEMO, {}) if db is not None else {}
    chain: list[tuple[ModelRevision, ModelRevision | None]] = []
    seen: set[Any] = set()
    owed: tuple[list[_Owed], str | None] = ([], None)
    cur: ModelRevision | None = rev
    while cur is not None and cur.id not in seen:
        if cur.id in memo:
            owed = memo[cur.id]
            break
        seen.add(cur.id)
        made_from = _made_from(db, cur)
        chain.append((cur, made_from))
        cur = made_from
    for r, made_from in reversed(chain):
        owed = _fold(owed, r, made_from)
        if r.id is not None:
            memo[r.id] = owed
    return owed


def _made_from(db: Session | None, rev: ModelRevision) -> ModelRevision | None:
    """The revision whose model ``rev`` was made from (see the module doc): a restore's target in ``rev``'s part, else
    the parent unless ``rev`` keeps nothing of it; None at the root, for a new design and for a restore whose target
    can no longer be read."""
    if db is None:
        return None
    if restored(rev):
        return _restore_target(db, rev)
    parent = db.get(ModelRevision, rev.parent_id) if rev.parent_id else None
    if parent is None:
        return None
    kept = {o.get("id") for o in parent.ops or [] if isinstance(o, dict)}
    edits = (parent.base is not None and rev.base == parent.base) or any(
        isinstance(o, dict) and o.get("id") in kept for o in rev.ops or [])
    return parent if edits else None


def _restore_target(db: Session, rev: ModelRevision) -> ModelRevision | None:
    """The revision restore ``rev`` rebuilt, in ``rev``'s part. A copied part keeps ``checks.restored_from`` as it was,
    naming the original part's revision; its copy in this part has the same ``rev_no`` (a copy keeps every rev_no)."""
    try:
        target = db.get(ModelRevision, uuid.UUID(str(rev.checks["restored_from"].get("revision_id"))))
    except ValueError:
        return None
    if target is None or target.part_id == rev.part_id:
        return target
    return db.scalar(select(ModelRevision).where(ModelRevision.part_id == rev.part_id, ModelRevision.rev_no == target.rev_no))


def _fold(owed: tuple[list[_Owed], str | None], r: ModelRevision, made_from: ModelRevision | None) -> tuple[list[_Owed], str | None]:
    """What ``r`` owes, given what the revision it was made from owes: the same unless ``r``'s own requirement check
    passed; then less what ``r``'s requirements supersede (holes compared on ``made_from``'s and ``r``'s ops), plus them.
    An owed requirement left in place also notes ``r``'s requirements of its kind that supersede nothing (the hint
    :func:`_check` gives about the revision's own list)."""
    from .revisions import check_status

    items, mode = owed
    mine = [x for x in r.requirements or [] if isinstance(x, dict)]
    if check_status(r, own_list=True) != "passed" or not mine:
        return owed
    if items:
        read = _read(_listed(items))
        theirs = [p for p in read if p is not None]
        readable = [p for p in _read(mine) if p is not None]
        old, new = _spec_or_none(made_from), _spec_or_none(r)
        before, after = _holes_of(old), _holes_of(new)
        sole = _sole_changed(old, new) if old is not None and new is not None else {}
        kept: list[tuple[_Owed, Any]] = []
        moved: dict[_Key, _Key] = {}  # owed requirement → the requirement of r that supersedes it
        for i, p in zip(items, read):
            by = _superseding(i, p, theirs, mine, readable, before, after, sole)
            if by is None:
                kept.append((i, p))
            else:
                moved[_key(i)] = (r.rev_no, by)
        fresh = [p for p in readable if (r.rev_no, p.id) not in moved.values()]
        items = [i._replace(ref=moved.get(i.ref, i.ref), related=i.related if p is None else (
                 *i.related, *((r.rev_no, q.id) for q in fresh if q.kind == p.kind))) for i, p in kept]
    r_mode = (r.checks or {}).get("mode") or "create"
    return [*items, *(_Owed(r.rev_no, req, (r.rev_no, req[_REF]) if isinstance(req.get(_REF), str) else None) for req in mine)], (
        r_mode if mode is None or r_mode != "modify" else mode)


def _spec_or_none(rev: ModelRevision | None) -> ModelSpec | None:
    """The spec of a stored revision; None without one or for ops of an older shape (no op rule applies then)."""
    from .revisions import spec_of

    if rev is None:
        return None
    try:
        return spec_of(rev)
    except Exception:  # noqa: BLE001 - ops of an older shape
        return None


def _holes_of(spec: ModelSpec | None) -> dict[str, list[tuple[float, float, float]]]:
    """:func:`_hole_instances` of a spec; {} without one or for ops of an older shape (no hole op rule)."""
    if spec is None:
        return {}
    try:
        return _hole_instances(spec)
    except Exception:  # noqa: BLE001 - ops of an older shape
        return {}


def _sole_changed(old: ModelSpec, new: ModelSpec) -> dict[str, str]:
    """Op type → the id of the old spec's only (unsuppressed) op of that type, when the new spec changed that op in
    place (same id, other parameters): what rule ``same_op`` of :func:`_superseded_by` reads."""
    now = {op.id: op.model_dump(mode="json") for op in new.ops}
    by_type: dict[str, list[Any]] = {}
    for op in old.ops:
        if not op.suppressed:
            by_type.setdefault(op.type, []).append(op)
    return {t: ops[0].id for t, ops in by_type.items()
            if len(ops) == 1 and ops[0].id in now and now[ops[0].id] != ops[0].model_dump(mode="json")}


def _superseding(i: _Owed, p: Any, theirs: list[Any], mine: list[dict[str, Any]], own: list[Any],
                 before: dict[str, list[Any]], after: dict[str, list[Any]], sole: dict[str, str]) -> str | None:
    """The id of the requirement in ``mine`` (``own``: those of it that can be read) that supersedes owed ``i`` (``p``:
    as read in the owed list, whose readable requirements are ``theirs``), or None; one that cannot be read is
    superseded only by the same content."""
    if p is None:
        content = _content(i.req)
        return next((str(x.get("id")) for x in mine if _content(x) == content), None)
    s = _superseded_by(p, own, before, after, theirs, sole)
    return s["by"] if s is not None else None


def restored(rev: ModelRevision) -> bool:
    """Whether ``rev`` is a restore (``revisions.restore``), from its stored data: a restore always records
    ``checks.restored_from``, and a copy of a restore keeps it. ``source_revision_id`` alone does not tell: a copied part
    (``api/parts.copy_part``) sets it on every revision it copies."""
    return isinstance(rev.checks, dict) and isinstance(rev.checks.get("restored_from"), dict)


def changed_from(db: Session, rev: ModelRevision | None) -> ModelRevision | None:
    """The revision a modify-mode check of ``rev`` reads as the parent's material (RC04-A02): the parent of the change
    ``rev`` is or, for a restore, reproduces (a restore's own parent is the head it replaced)."""
    while rev is not None and restored(rev):
        rev = _restore_target(db, rev)
    return db.get(ModelRevision, rev.parent_id) if rev is not None and rev.parent_id else None


def copied_checks(checks: Any, parent_id: Any, copied_parent_id: Any) -> Any:
    """``checks`` of a revision copied to another part (``api/parts.copy_part``): the same records, the advisory naming
    the copy of the parent it was made against (``parent_id`` → ``copied_parent_id``), so it agrees with the copy's
    ``parent_id`` and its :func:`notice`. Everything else, the advisory's result included, is kept as it was: the copy
    has the same STEP, the copied parent owes the same contract and the advisory names the revisions it came from by
    ``rev_no``, which a copy keeps."""
    adv = checks.get("parent_contract_check") if isinstance(checks, dict) else None
    if not isinstance(adv, dict) or parent_id is None or copied_parent_id is None or adv.get("parent_revision_id") != str(parent_id):
        return checks
    return {**checks, "parent_contract_check": {**adv, "parent_revision_id": str(copied_parent_id)}}


def _restatements(preqs: list[dict[str, Any]], parent: ModelRevision, rev: ModelRevision,
                  requirements: list[Any]) -> list[dict[str, Any]]:
    from ..cad.requirements import parse_requirements
    from .revisions import spec_of

    return [s for _, s in _supersessions(preqs, spec_of(parent), spec_of(rev), parse_requirements(requirements)) if s is not None]


def _supersessions(reqs: Sequence[Any], old: ModelSpec | None, new: ModelSpec | None, own: list[Any]) -> list[tuple[Any, dict[str, Any] | None]]:
    """Each requirement of the owed list ``reqs`` as read (None: one this version cannot read) with what supersedes it
    among this revision's requirements ``own`` (:func:`_superseded_by`, the hole instances and the ops changed in
    place compared on the parent's spec ``old`` and the new ``new``), or None."""
    read = _read(reqs)
    theirs = [p for p in read if p is not None]
    before, after = _holes_of(old), _holes_of(new)
    sole = _sole_changed(old, new) if old is not None and new is not None else {}
    return [(p, _superseded_by(p, own, before, after, theirs, sole) if p is not None else None) for p in read]


def recheck(parent: ModelRevision | None, spec: ModelSpec, step: bytes | None,
            requirements: list[Any] | None, *, parent_step: bytes | None = None) -> dict[str, Any] | None:
    """The advisory record of a new revision (``checks["parent_contract_check"]``): its exported ``step`` checked
    against the contract its parent owes (:func:`contract`) in the contract's check mode, less the requirements this
    revision's own ``requirements`` supersede. A complete-list mode (create / reconstruct: envelope, unrequested-feature
    scan and material accounting) also takes this revision's own requirements, renumbered after the contract's
    (``renumbered``), as explanations of what it added or restated; modify mode checks the stated features only (with
    those of this revision's requirements a checked one names: the body that superseded an owed wall's).
    ``parent_revision_id`` / ``parent_rev_no`` name the parent, whose ops are compared with the new ones;
    ``contract_from``: the rev_nos the contract comes from (rev_nos, not ids: a part copy keeps them); ``inherited``:
    some of it comes from a revision before the parent; ``parent_requirements_sha256``: the parent's own stored list
    (None for a parent without one), not the contract (the checked list's is ``requirements_sha256``). ``parent_step``:
    the parent's STEP bytes, which a modify-mode contract is checked against (the final solid, RC04-A02).

    ``status``: ``met``, ``violations`` (``violations``: owed requirements that failed, each with its ``source``
    revision and id, the hole ops it sits on and what this revision did to them, and ``may_be_intended`` when this
    revision (``related``: its ids) or one since the source (``related_earlier``: rev_no and id) states a requirement of
    its kind; ``unexplained``: geometry neither list explains; ``other``: any other failed item, ``other_sources``: for
    each, the requirement it checks as numbered in this revision's own list, else None), ``not_evaluated``
    (``reason``; ``not_evaluated`` lists owed requirements not evaluated, those that could not be read included) or
    ``unknown`` (the checker failed: ``error``). ``duration_ms``: how long the recheck took (it runs inside the save,
    under the kernel lock). None when there is nothing trusted to compare against: no parent, no STEP, or a parent that
    owes no requirement. Never raises."""
    t0 = time.perf_counter()
    if parent is None or not step or (owed := contract(parent)) is None:
        return None
    out: dict[str, Any] = {"schema": SCHEMA, "advisory": True, "parent_revision_id": str(parent.id), "parent_rev_no": parent.rev_no,
                           "parent_requirements_sha256": (parent.checks or {}).get("requirements_sha256"),
                           "contract_from": owed["from"], "inherited": _inherited(owed, parent)}
    try:
        out.update(_check(parent, owed, spec, step, requirements, prior=parent_step))
    except Exception as exc:  # noqa: BLE001 - advisory: a checker failure is an unknown result, never a refused save
        log.exception("parent contract check of a revision of part %s failed", parent.part_id)
        out.update(status="unknown", error=f"{type(exc).__name__}: {str(exc)[:300]}")
    out["duration_ms"] = round((time.perf_counter() - t0) * 1000)
    return out


def change_contract(owed: dict[str, Any] | None, old: ModelSpec, new: ModelSpec, requirements: Sequence[Any], *,
                    frame: dict[str, Any], prev: dict[str, Any] | None = None, reason: Any = None) -> dict[str, Any]:
    """The change contract of a modify request (RC-03), frozen before the race that builds ``new`` from the exact base
    revision whose spec is ``old`` and which owes ``owed`` (:func:`contract`; None: nothing). Terms: ``change`` (what
    may change: the ops removed / changed / added, the ops that follow them, this round's geometric ``requirements``
    and the measures its envelope states, the extents also when it states material: :func:`_material`), ``keep`` (the
    owed geometric requirements it does not supersede, the ops it does not touch, the other measures of
    :func:`_preservation`), ``superseded`` (owed requirements this round states
    again: ``by``, ``rule``), ``unknown`` (owed requirements it cannot judge: ``unreadable``, ``not_geometric``) and
    ``verification`` (how each is checked). An owed requirement is the item of its contract id (R1, R2, …), a measure
    the item of its name. ``frame``: the request's identity, fixed when it was made — ``base`` (revision_id, rev_no,
    step_sha256, body_kind), ``expected_head`` (the part's head then) and ``input_sha256`` (what the agent was given).

    ``prev``: the version a later reply's contract follows (a resumed attempt's: the same request with the person's
    answers, whose input differs). The same terms and frame return ``prev`` itself; other ones make
    version n+1 of the same ``contract_id`` with ``prev_sha256``, what changed (``diff``: field, before, after) and
    ``reason`` (the repair that led to that reply); ``prev`` stays as it was. ``sha256``: of everything else."""
    from ..cad.occ.io import VOLUME_SLACK_RULE
    from ..cad.requirements import GEOMETRIC_KINDS, parse_requirements

    dumps = [_dumped(r) for r in requirements]
    own = parse_requirements(dumps)
    ops = _op_changes(old, new)
    direct = {*ops["removed"], *ops["changed"], *ops["added"]}
    try:
        touched, _ = _touched(old, new, ops)
    except Exception:  # noqa: BLE001 - ops of an older shape: only the ops the change itself names
        touched = direct
    env = next((d for d in dumps if d.get("kind") == "envelope"), {})
    declared = [m for m, stated in (("extents", bool(env.get("size") or env.get("max") or _material(own))),
                                    ("placement", env.get("min") is not None)) if stated]
    measures = MEASURES[:3] if frame["base"].get("body_kind") == "surface" else MEASURES
    keep: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    if owed is not None:
        for r, (p, s) in zip(owed["requirements"], _supersessions(owed["requirements"], old, new, own)):
            rid = str(r.get("id"))
            row = {"item": rid, "source": owed["origin"][rid], "kind": r.get("kind"), "label": r.get("label")}
            if s is not None:
                superseded.append({**row, "by": s["by"], "rule": s["rule"]})
            elif p is None or r.get("kind") not in GEOMETRIC_KINDS:
                unknown.append({**row, "reason": "unreadable" if p is None else "not_geometric"})
            else:
                keep.append(row)
    lin = _linear()
    terms: dict[str, Any] = {
        "change": {"ops": ops, "follows": sorted(touched - direct), "measures": declared,
                   "requirements": [str(d.get("id")) for d in dumps if d.get("kind") in GEOMETRIC_KINDS]},
        "keep": {"ops": [op.id for op in old.ops if op.id not in touched], "requirements": keep,
                 "measures": [m for m in measures if m not in declared]},
        "superseded": superseded, "unknown": unknown,
        "verification": {"change": "modify", "keep": owed["mode"] if owed else None,
                         "measures": {"extents": {"tolerance_mm": lin}, "placement": {"tolerance_mm": lin}, "material": "equal",
                                      "features": {"axis_mm": _TOL, "diameter_mm": _TOL, "angle_rad": _AXIS_RAD},
                                      "outline": {"volume": VOLUME_SLACK_RULE, "sliver_mm": lin / 2}}},
    }
    if prev is not None and all(prev.get(k) == v for k, v in {**frame, **terms}.items()):
        return prev
    out = {"schema": CONTRACT_SCHEMA, "contract_id": prev["contract_id"] if prev else str(uuid.uuid4()),
           "version": prev["version"] + 1 if prev else 1, "prev_sha256": prev["sha256"] if prev else None,
           "frozen_at": datetime.now(UTC).isoformat(), **frame, **terms,
           "diff": _terms_diff(prev, {**frame, **terms}) if prev else None, "reason": reason if prev else None}
    out["sha256"] = hashlib.sha256(json.dumps(out, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    return out


def _terms_diff(prev: dict[str, Any], terms: dict[str, Any]) -> list[dict[str, Any]]:
    """The frame and terms of :func:`change_contract` that differ from ``prev``'s, field by field (``keep.requirements``,
    ``input_sha256``, …)."""
    out = []
    for k, v in terms.items():
        a = prev.get(k)
        if isinstance(v, dict) and isinstance(a, dict):
            out += [{"field": f"{k}.{f}", "before": a.get(f), "after": v.get(f)} for f in dict.fromkeys([*a, *v]) if a.get(f) != v.get(f)]
        elif a != v:
            out.append({"field": k, "before": a, "after": v})
    return out


def _linear() -> float:
    """mm: the requirement check's linear tolerance (``cad.conformance.Tolerance.linear``): an extent the change does
    not declare, and where it lies, are kept within it."""
    from ..cad.conformance import Tolerance

    return Tolerance().linear


def _material(own: Sequence[Any]) -> list[Any]:
    """The bodies this round's requirements (as read) state: their ``conformance_w3`` shapes that are no removal. An
    extent the change moves to where such material reaches is one it states (a slab added on top: :func:`_preservation`)."""
    from ..cad import conformance_w3 as w3

    return [s for s in w3.shapes_of(own) if not s.removal]


def modify_report(parent: ModelRevision, spec: ModelSpec, change: dict[str, Any], advisory: dict[str, Any] | None,
                  requirements: list[Any] | None, built: dict[str, Any], frozen: dict[str, Any] | None = None) -> dict[str, Any]:
    """The verdict of a confined edit (``checks["modify_report"]``): its change check (``change``: the conformance report
    of this round's own requirements, modify mode) merged with the full check of every current requirement on the new
    STEP (``advisory``: :func:`recheck`, each kept requirement with ``affected`` when the change touched its feature,
    directly or through the ops that follow it) and what the change kept of the model itself (``built``: the new
    build's ``metrics`` and the part's ``material``; :func:`_preservation`).

    ``requested_changes``: the expected differences — the ops removed / changed / added, this round's requirements with
    their verdict and the current requirements it restated; ``kept``: the current requirements, passed / failed /
    not_evaluated; ``unexplained``: differences no requirement explains (unrequested geometry and other failed items).
    ``contract``: ``frozen``, the change contract frozen before the build (:func:`change_contract`; the engine record's
    latest version), None when there was none.
    ``dispositions``: every owed requirement with its source (``rev_no`` and id in that revision's list) and what became
    of it — ``kept`` (rechecked, passed), ``superseded`` (``by`` this round's requirement, ``rule``), ``not_applicable``
    (nothing geometric to recheck) or ``open`` (failed or not evaluated: ``status``). ``preservation``: the measures
    (``built`` also carries the new and the parent's STEP bytes, ``step`` / ``parent_step``, for ``features`` and
    ``outline``). Each
    disposition and measure row names its ``contract_item`` and the contract's ``contract_sha256``; a row the contract
    does not list, a contract item no row checks, no contract at all, or a saved change whose terms are not the
    contract's (another base, other ops or requirements) is an ``unchecked`` row of item ``contract``, never verified.
    ``differences``: ``expected`` (what the contract changes), ``unexpected`` and ``unchecked`` rows, each requirement
    row with its ``source`` (``rev_no`` None: this change's own list).
    ``status``: ``failed`` when the change check failed or a current requirement no longer holds and nothing in this
    round restates it; ``needs_review`` when one that may be restated fails, one is not evaluated, the recheck could not
    run, something is unexplained, a kept measure changed or could not be measured or a row is not bound to the
    contract (``reasons`` says which); else the change check's own verdict. Never ``passed`` while a current
    requirement fails."""
    from ..cad import conformance_w3 as w3
    from ..cad.bounds import tight_bounds
    from ..cad.requirements import GEOMETRIC_KINDS, parse_requirements
    from .revisions import KERNEL_LOCK, spec_of

    adv = advisory or {}
    old_spec = spec_of(parent)
    ops = _op_changes(old_spec, spec)
    verdicts: dict[str, set[str]] = {}
    for i in change.get("items") or []:
        if isinstance(i, dict) and i.get("requirement_id"):
            verdicts.setdefault(str(i["requirement_id"]), set()).add(str(i.get("status")))
    own = [r for r in requirements or [] if isinstance(r, dict) and r.get("kind") in GEOMETRIC_KINDS]
    requested = [{"requirement_id": str(r.get("id")), "kind": r.get("kind"), "label": r.get("label"),
                  "status": "failed" if "failed" in (v := verdicts.get(str(r.get("id")), set())) else
                  "passed" if v == {"passed"} else "not_evaluated"} for r in own]
    found = {v["requirement_id"]: v for v in adv.get("violations") or []}
    kept = [{**k, **({"problems": found[k["requirement_id"]]["problems"], "may_be_intended": found[k["requirement_id"]]["may_be_intended"]}
                     if k["requirement_id"] in found else {})} for k in adv.get("kept") or []]
    unexplained = [*(adv.get("unexplained") or []), *(adv.get("other") or [])]
    owed = contract(parent)
    dispositions = _dispositions(owed, adv)
    direct = {*ops["removed"], *ops["changed"], *ops["added"]}
    try:
        touched, _ = _touched(old_spec, spec, ops)
    except Exception:  # noqa: BLE001 - ops of an older shape: only the ops the change itself names
        touched = direct
    holes = _holes_of(old_spec)
    entries = [tuple(e) for r in own if r.get("kind") == "hole" for e in r.get("entries") or []]
    named = [*entries, *(p for spec_holes in (holes, _holes_of(spec)) for op_id, pts in spec_holes.items() if op_id in touched for p in pts)]
    try:
        reqs = parse_requirements(requirements or [])
    except Exception:  # noqa: BLE001 - a list this version cannot read states no material and no region
        reqs = None
    try:
        shapes = w3.shapes_of(reqs or [])
        with KERNEL_LOCK:
            reach = [(str(s.req.id), tight_bounds(s.solid(0.0))) for s in shapes if not s.removal]
    except Exception:  # noqa: BLE001 - a body that cannot be built states no material (the outline row says why)
        shapes, reach = [], []
    measures = _preservation(parent, built, next((r for r in own if r.get("kind") == "envelope"), None),
                             named=named, entries=entries, hole_points=[p for pts in holes.values() for p in pts],
                             edited=bool(ops["removed"] or ops["changed"]), reach=reach, shapes=shapes, reqs=reqs)
    unbound = _unbound(frozen, owed, parent, old_spec, spec, requirements or [], dispositions, measures)
    reasons: list[str] = []
    change_status = change.get("status") or "not_evaluated"
    if change_status == "failed":
        reasons.append("the requested change failed its own check")
    for k in kept:
        src = k.get("source") or {}
        where = f"{src.get('id', k['requirement_id'])} of R{src.get('rev_no')} ({k['kind']}{', ' + k['label'] if k.get('label') else ''})"
        if k["status"] == "failed":
            reasons.append(f"{where} no longer holds{' (may be the requested change)' if k.get('may_be_intended') else ''}: "
                           + "; ".join(k.get("problems") or [])[:300])
        elif k["status"] == "not_evaluated":
            reasons.append(f"{where} could not be checked on the new model")
    if unexplained:
        reasons.append(f"{len(unexplained)} difference(s) no requirement explains")
    if advisory is not None and adv.get("status") == "unknown":
        reasons.append(f"the current requirements could not be rechecked: {adv.get('error')}")
    if advisory is None and dispositions:
        reasons.append("the current requirements were not rechecked on the new model")
    reasons += [m["detail"] for m in measures if m["status"] in ("changed", "unchecked")]
    reasons += [u["detail"] for u in unbound]
    hard = change_status == "failed" or any(k["status"] == "failed" and not k.get("may_be_intended") for k in kept)
    differences = _differences(ops, requested, dispositions, adv, measures, recheck_ran=advisory is not None)
    differences["unchecked"] = [*differences["unchecked"], *unbound][:_MAX_LINES]
    return {"schema": "partroute.modify_report/1", "status": "failed" if hard else "needs_review" if reasons else change_status,
            "reasons": reasons[:_MAX_LINES], "parent_rev_no": parent.rev_no,
            "requested_changes": {"status": change_status, "ops": ops, "requirements": requested,
                                  "restated": [{"id": s["id"], "by": s["by"], "source": s["source"]} for s in adv.get("superseded") or []]},
            "kept": kept, "unexplained": unexplained[:_MAX_LINES],
            "recheck": None if advisory is None else {k: adv[k] for k in ("status", "reason", "error") if adv.get(k) is not None},
            "contract": frozen, "dispositions": dispositions, "preservation": measures, "differences": differences}


def _unbound(frozen: dict[str, Any] | None, owed: dict[str, Any] | None, parent: ModelRevision, old: ModelSpec, new: ModelSpec,
             requirements: list[Any], dispositions: list[dict[str, Any]], measures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Binds each disposition and measure row of :func:`modify_report` to its item of the ``frozen`` change contract
    (``contract_item``, ``contract_sha256``) and returns what is not bound, as ``unchecked`` rows of item ``contract``: no
    contract, a contract of another base or other terms than the saved change's (:func:`change_contract` of the same
    inputs), a row the contract does not list, a contract item no row checks."""
    def row(detail: str, item: str | None = None) -> dict[str, Any]:
        return {"item": "contract", "source": None, "id": item, "detail": detail}

    if not isinstance(frozen, dict) or not isinstance(frozen.get("keep"), dict):
        return [row("no change contract was frozen before the build: nothing of this change is checked against one")]
    out = []
    frame = {k: frozen.get(k) for k in ("base", "expected_head", "input_sha256")}
    try:
        same = ((frozen.get("base") or {}).get("revision_id") == str(parent.id)
                and change_contract(owed, old, new, requirements, frame=frame, prev=frozen) is frozen)
    except Exception:  # noqa: BLE001 - a contract or list of an older shape: not the saved change's
        same = False
    if not same:
        out.append(row(f"the saved change is not the one change contract v{frozen.get('version')} was frozen for"))
    items = {r["item"] for k in ("superseded", "unknown") for r in frozen.get(k) or []}
    items |= {r["item"] for r in frozen["keep"].get("requirements") or []}
    items |= {*(frozen["keep"].get("measures") or []), *((frozen.get("change") or {}).get("measures") or [])}
    seen = set()
    for r in [*dispositions, *measures]:
        item = r.get("requirement_id") or r.get("measure")
        seen.add(item)
        if item in items:
            r.update(contract_item=item, contract_sha256=frozen.get("sha256"))
        else:
            out.append(row(f"{item} is not in change contract v{frozen.get('version')}", item))
    out += [row(f"change contract item {i} was not checked", i) for i in sorted(items - seen)]
    return out


def _dispositions(owed: dict[str, Any] | None, adv: dict[str, Any]) -> list[dict[str, Any]]:
    """What became of each requirement the parent owes (``owed``: :func:`contract`) after the change, read from its
    recheck ``adv`` (:func:`recheck`; {} when none ran): see :func:`modify_report`."""
    from ..cad.requirements import GEOMETRIC_KINDS

    if owed is None:
        return []
    superseded = {s["id"]: s for s in adv.get("superseded") or []}
    verdict = {k["requirement_id"]: k["status"] for k in adv.get("kept") or []}
    found = {v["requirement_id"]: v for v in adv.get("violations") or []}
    out = []
    for r in owed["requirements"]:
        rid = str(r.get("id"))
        row: dict[str, Any] = {"requirement_id": rid, "source": owed["origin"][rid], "kind": r.get("kind"), "label": r.get("label")}
        if (s := superseded.get(rid)) is not None:
            row.update(disposition="superseded", by=s["by"], rule=s["rule"],
                       basis=f"stated again by {s['by']} of this change ({s['rule'].replace('_', ' ')})")
        elif r.get("kind") not in GEOMETRIC_KINDS:
            row.update(disposition="not_applicable", basis="states nothing geometric to recheck; it stays owed as stated")
        elif verdict.get(rid) == "passed":
            row.update(disposition="kept", basis="rechecked on the new model: passed")
        elif (v := found.get(rid)) is not None:
            row.update(disposition="open", status="failed", problems=v["problems"], may_be_intended=v["may_be_intended"],
                       basis="no longer holds on the new model")
        else:
            row.update(disposition="open", status="not_evaluated", basis="not rechecked on the new model")
        out.append(row)
    return out


def _preservation(parent: Any, built: dict[str, Any], envelope: dict[str, Any] | None, *, named: Sequence[Any] = (),
                  entries: Sequence[Any] = (), hole_points: Sequence[Any] = (), edited: bool = False,
                  reach: Sequence[tuple[str, tuple[Sequence[float], Sequence[float]]]] = (),
                  shapes: Sequence[Any] = (), reqs: Sequence[Any] | None = ()) -> list[dict[str, Any]]:
    """What "leave the rest as it is" measures, generically, between the parent and the new build (``built``: its
    ``metrics``, the part's ``material`` and the ``step`` / ``parent_step`` bytes): the overall extents per axis (so a
    turned model shows too), each within the linear tolerance (:func:`_linear`) of the parent's; where they lie, each
    axis's box moved by no more than that beyond what its own size change explains (a resize from one end or about the
    centre keeps it, a shift does not); the material; and on a solid parent its round bores (:func:`_features`) and its
    material outside every region this round's requirements ``reqs`` state (:func:`_outline`; None: a list this version
    cannot read).
    ``status``: ``kept``, ``changed``, ``declared`` (a change this round states: the extents of the axes its overall
    size requirement ``envelope`` gives a size or limit, or whose every moved bound is where material it states reaches
    — ``reach``: (requirement id, (min, max)) of each such body, :func:`_material` —; the placement when the envelope fixes
    the lowest corner; ``by`` names the requirements) or ``unchecked``. ``shapes``: this round's stated W3 shapes, which
    may state a new bore, and ``entries`` the entries of its hole requirements (:func:`_features`). The features the
    change does not touch keep their ops by construction (``contract.keep.ops``)."""
    env = envelope or {}
    lin = _linear()

    def box(metrics: Any) -> dict[str, Any]:
        b = metrics.get("bbox") if isinstance(metrics, dict) else None
        return b if isinstance(b, dict) and all(_vec3(b.get(k)) for k in ("min", "max", "size")) else {}

    def judged(measure: str, ok: bool, by: Sequence[str | None], detail: str, **data: Any) -> dict[str, Any]:
        status = "kept" if ok else "declared" if by and all(by) else "changed"
        return {"measure": measure, "status": status, **data,
                **({"by": ", ".join(dict.fromkeys(str(b) for b in by))} if status == "declared" else {}), "detail": detail}

    old, new = box(parent.metrics), box(built.get("metrics"))
    out: list[dict[str, Any]] = []
    if old and new:
        s0, s1 = old["size"], new["size"]
        d = [abs(b - a) for a, b in zip(s0, s1)]
        size, cap = env.get("size") or [], env.get("max") or []

        def stating(i: int) -> str | None:
            """What states the change of axis ``i``'s extent: the envelope, else material reaching each moved bound."""
            if any(i < len(v) and v[i] is not None for v in (size, cap)):
                return str(env.get("id"))
            ends = [(new[k][i], end) for end, k in enumerate(("min", "max")) if abs(new[k][i] - old[k][i]) > lin]
            found = [[rid for rid, bounds in reach if abs(bounds[end][i] - at) <= lin] for at, end in ends]
            return ", ".join(dict.fromkeys(f[0] for f in found)) if found and all(found) else None

        out.append(judged("extents", max(d) <= lin, [stating(i) for i, x in enumerate(d) if x > lin],
                          f"overall size {_mm(s0)} → {_mm(s1)} mm: largest change {max(d):.3f} mm "
                          f"(kept within {lin:g} mm per axis)", before=s0, after=s1, tolerance_mm=lin))
        moved = [max(0.0, max(abs(new["min"][i] - old["min"][i]), abs(new["max"][i] - old["max"][i])) - abs(s1[i] - s0[i]))
                 for i in range(3)]
        out.append(judged("placement", all(m <= lin for m in moved), [str(env.get("id"))] if env.get("min") is not None else [],
                          f"bounding box moved by up to {_mm(moved)} mm beyond its size change (allowed {lin:g} mm)",
                          before={"min": old["min"], "max": old["max"]}, after={"min": new["min"], "max": new["max"]}))
    else:
        out += [{"measure": m, "status": "unchecked", "detail": f"{m} of the model could not be measured: no recorded bounding box"}
                for m in ("extents", "placement")]
    m0, m1 = parent.material or None, built.get("material") or None
    out.append({"measure": "material", "status": "kept" if m0 == m1 else "changed", "before": m0, "after": m1,
                "detail": f"material {m0 or '—'} → {m1 or '—'}"})
    if getattr(parent, "body_kind", None) != "surface":
        features = _features(built.get("parent_step"), built.get("step"), named, hole_points, edited, shapes, entries)
        out += [features, _outline(built.get("parent_step"), built.get("step"), reqs,
                                   [b for b in features.get("bores") or [] if b["status"] == "declared" and not b.get("entry")])]
    return out


def _outline(parent_step: bytes | None, step: bytes | None, reqs: Sequence[Any] | None, bores: Sequence[Any]) -> dict[str, Any]:
    """Measure ``outline`` of :func:`_preservation` (RC03-A03 轮廓): the material the parent's and the new STEP do not
    share outside every region this round's requirements ``reqs`` state and every bore the change names (``bores``: the
    ``declared`` rows of :func:`_features` but a new bore on a hole requirement's entry, which that requirement's own
    region bounds as stated — never its whole axis, which would hide a far wall on it),
    ``conformance.unstated_difference``. ``kept`` within the volume slack (D10), else ``changed`` with that volume and
    where it lies; ``unchecked`` when a STEP is missing, the list cannot be read, it states a change no region bounds (a
    final edge round), a stated region or a boolean cannot be built or the time bound runs out."""
    from ..cad.conformance import unstated_difference
    from .revisions import KERNEL_LOCK

    def unchecked(why: str) -> dict[str, Any]:
        return {"measure": "outline", "status": "unchecked", "detail": f"the outline could not be compared: {why}"}

    if not parent_step or not step:
        return unchecked("the parent's or the new STEP is missing")
    if reqs is None:
        return unchecked("this round's requirements could not be read")
    with KERNEL_LOCK:
        d = unstated_difference(parent_step, step, reqs, [(b["point"], b["direction"], b["diameter"]) for b in bores])
    if "error" in d:
        return unchecked(_clip(d["error"], 200))
    kept = d["volume_mm3"] <= d["slack_mm3"]
    where = "" if kept or not d["bbox"] else " at X {0:.2f}..{3:.2f}, Y {1:.2f}..{4:.2f}, Z {2:.2f}..{5:.2f}".format(*d["bbox"])
    return {"measure": "outline", "status": "kept" if kept else "changed", **d,
            "detail": f"{d['volume_mm3']:.3f} mm³ of material differs from the parent outside what this change states{where} "
                      f"(allowed {d['slack_mm3']:.3g} mm³)"}


def _features(parent_step: bytes | None, step: bytes | None, named: Sequence[Any], hole_points: Sequence[Any],
              edited: bool, shapes: Sequence[Any] = (), entries: Sequence[Any] = ()) -> dict[str, Any]:
    """Measure ``features`` of :func:`_preservation`: the full round bores (``conformance.survey_features``) of the
    parent's and the new STEP. A parent bore is ``kept`` when the new STEP has one on the same axis (parallel within
    :data:`_AXIS_RAD`, apart by at most :data:`_TOL`) of the same diameter (within :data:`_TOL`) — its extent may
    change —, ``declared`` when the change names it (a point of ``named`` on its axis: an entry of this round's hole
    requirements, an instance of a hole op it touched), ``unchecked`` when nothing names it, no parent hole op makes it
    (no point of ``hole_points`` on its axis) and the change ``edited`` (changed or removed) an op that may have made
    it, else ``changed``. A new bore no parent bore matches is an ``added`` row: ``declared`` when the change names it or
    its wall lies on the boundary of a body this round states (``shapes``: a round cut, a sleeve's bore; the rule the
    requirement check explains a bore by), else ``changed``; one on an entry of this round's hole requirements
    (``entries``, also in ``named``) is marked ``entry`` (its region is that requirement's, :func:`_outline`). The
    measure is ``changed`` when a row changed, ``unchecked`` when one is, ``declared`` when the change names every row,
    else ``kept``; ``unchecked`` also when a STEP is missing or cannot be surveyed."""
    from ..cad import conformance_w3 as w3
    from ..cad.conformance import bore_points, survey_features
    from ..cad.sketch import cross3
    from .revisions import KERNEL_LOCK

    tol = {"axis_mm": _TOL, "diameter_mm": _TOL, "angle_rad": _AXIS_RAD}
    if not parent_step or not step:
        return {"measure": "features", "status": "unchecked", "tolerance": tol,
                "detail": "the round bores could not be compared: the parent's or the new STEP is missing"}
    with KERNEL_LOCK:
        before, after = survey_features(parent_step), survey_features(step)
        stated = [c for c in after.holes
                  if w3.explained(bore_points(c.point, c.direction, c.diameter / 2.0, c.t0, c.t1), shapes, _linear())]
    if before.error or after.error:
        return {"measure": "features", "status": "unchecked", "tolerance": tol,
                "detail": f"the round bores could not be surveyed: {_clip(before.error or after.error, 200)}"}

    def on_axis(b: Any, p: Any) -> bool:
        v = [float(x) - y for x, y in zip(p, b.point)]
        return math.hypot(*cross3(v, b.direction)) <= _TOL

    def same(a: Any, b: Any) -> bool:
        return math.hypot(*cross3(a.direction, b.direction)) <= _AXIS_RAD and on_axis(a, b.point) and abs(a.diameter - b.diameter) <= _TOL

    def row(b: Any, status: str, **more: Any) -> dict[str, Any]:
        return {"diameter": b.diameter, "point": b.point, "direction": b.direction, "status": status, **more}

    bores = []
    for b in before.holes:
        status = ("kept" if any(same(b, c) for c in after.holes) else "declared" if any(on_axis(b, p) for p in named)
                  else "unchecked" if edited and not any(on_axis(b, p) for p in hole_points) else "changed")
        bores.append(row(b, status))
    bores += [row(c, "declared" if c in stated or any(on_axis(c, p) for p in named) else "changed", added=True,
                  **({"entry": True} if any(on_axis(c, p) for p in entries) else {}))
              for c in after.holes if not any(same(b, c) for b in before.holes)]
    n = {s: sum(r["status"] == s for r in bores) for s in ("kept", "declared", "changed", "unchecked")}
    status = ("changed" if n["changed"] else "unchecked" if n["unchecked"] else
              "declared" if bores and n["declared"] == len(bores) else "kept")
    odd = "; ".join(f"{'added ' if r.get('added') else ''}Ø{r['diameter']:g} on the axis through ({_mm(r['point'])})"
                    f"{' (not named; an edited op may have made it)' if r['status'] == 'unchecked' else ''}"
                    for r in bores if r["status"] in ("changed", "unchecked"))
    added = sum(1 for r in bores if r.get("added"))
    return {"measure": "features", "status": status, "bores": bores, "tolerance": tol,
            "detail": f"{len(bores) - added} round bore(s) of the parent, {added} new: {n['kept']} kept (axis and Ø within "
                      f"{_TOL:g} mm), {n['declared']} named by the change, {n['changed']} changed, gone or added unnamed, "
                      f"{n['unchecked']} not named" + (f": {odd}" if odd else "")}


def _vec3(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)


def _mm(v: Sequence[float]) -> str:
    return " × ".join(f"{x:.2f}" for x in v)


def _differences(ops: dict[str, list[str]], requested: list[dict[str, Any]], dispositions: list[dict[str, Any]],
                 adv: dict[str, Any], measures: list[dict[str, Any]], *, recheck_ran: bool) -> dict[str, list[dict[str, Any]]]:
    """The differences between parent and change in three groups (see :func:`modify_report`)."""
    def req(src: Any, d: dict[str, Any], **more: Any) -> dict[str, Any]:
        return {"item": "requirement", "source": src, "kind": d.get("kind"), "label": d.get("label"), **more}

    mine = lambda q: {"rev_no": None, "id": q["requirement_id"]}  # noqa: E731 - this change's own list
    expected = [{"item": "op", "id": i, "fate": fate} for fate in ("changed", "added", "removed") for i in ops[fate]]
    expected += [req(mine(q), q, status="passed") for q in requested if q["status"] == "passed"]
    expected += [req(d["source"], d, by=d["by"], rule=d["rule"]) for d in dispositions if d["disposition"] == "superseded"]
    expected += [{"item": "measure", **m} for m in measures if m["status"] == "declared"]
    unexpected = [req(mine(q), q, status="failed") for q in requested if q["status"] == "failed"]
    unexpected += [req(d["source"], d, status="failed", problems=d.get("problems") or [], may_be_intended=bool(d.get("may_be_intended")))
                   for d in dispositions if d.get("status") == "failed"]
    unexpected += [{"item": "geometry", "source": None, "detail": u} for u in adv.get("unexplained") or []]
    others = adv.get("other") or []
    sources = adv.get("other_sources") or [None] * len(others)
    unexpected += [{"item": "requirement" if s else "geometry", "source": s, "detail": o} for o, s in zip(others, sources)]
    unexpected += [{"item": "measure", **m} for m in measures if m["status"] == "changed"]
    unchecked = [req(mine(q), q, status="not_evaluated") for q in requested if q["status"] == "not_evaluated"]
    unchecked += [req(d["source"], d, status="not_evaluated") for d in dispositions if d.get("status") == "not_evaluated"]
    if recheck_ran and adv.get("status") == "unknown":
        unchecked.append({"item": "recheck", "source": None, "detail": str(adv.get("error") or "")})
    unchecked += [{"item": "measure", **m} for m in measures if m["status"] == "unchecked"]
    return {"expected": expected, "unexpected": unexpected[:_MAX_LINES], "unchecked": unchecked[:_MAX_LINES]}


def _check(parent: ModelRevision, owed: dict[str, Any], spec: ModelSpec, step: bytes, requirements: list[Any] | None,
           *, prior: bytes | None = None) -> dict[str, Any]:
    from ..cad.conformance import report_scope
    from ..cad.requirements import GEOMETRIC_KINDS, RequirementList, parse_requirements
    from .revisions import check_step, spec_of

    own = parse_requirements(requirements or [])
    mode = owed["mode"]
    origin = owed["origin"]
    old_spec = spec_of(parent)
    ops = _op_changes(old_spec, spec)
    pairs = _supersessions(owed["requirements"], old_spec, spec, own)
    preqs = [p for p, _ in pairs if p is not None]
    unreadable = [str(r.get("id")) for r, (p, _) in zip(owed["requirements"], pairs) if p is None]
    before = _hole_instances(old_spec)
    superseded = [{**s, "source": origin[p.id]} for p, s in pairs if s is not None]
    gone = {s["id"] for s in superseded}
    # this revision's requirements numbered after the contract's; an owed requirement names its supersessor instead
    ids = {r.id: f"R{i}" for i, r in enumerate(own, len(owed["requirements"]) + 1)}
    kept = [_renamed(p, {s["id"]: ids[s["by"]] for s in superseded}) for p in preqs if p.id not in gone]
    named = {getattr(p, _REF, None) for p in kept}
    # a complete-list mode checks them all; modify mode the stated features only, and what those name
    picked = [r for r in own if mode != "modify" or ids[r.id] in named]
    renumbered = {ids[r.id]: r.id for r in picked}
    listed = [*kept, *(_renamed(r, ids, id=ids[r.id]) for r in picked)]
    out: dict[str, Any] = {"mode": mode, "checked": [p.id for p in kept], "superseded": superseded, "renumbered": renumbered, "ops": ops,
                           "not_evaluated": unreadable}
    if unreadable:  # owed, but stored in a shape this version cannot read: the others are checked all the same
        out["reason"] = f"{len(unreadable)} owed requirement(s) stored in an older shape could not be read"
    if not listed and superseded and not unreadable:
        return {**out, "status": "not_evaluated", "reason": "every parent requirement is restated by this revision"}
    if not any(r.kind in GEOMETRIC_KINDS for r in listed):
        return {**out, "status": "not_evaluated", "reason": "no geometric requirement left to check"}
    # a modify-mode contract is checked on the final solid: the parent's material outside its removals (RC04-A02)
    report = check_step(step, RequirementList.dump_python(listed, mode="json"), mode=mode, prior=prior)
    items = [i for i in report.get("items") or [] if isinstance(i, dict)]
    # a requirement of this revision already matched to another parent requirement restates that one, not this
    restating = {s["by"] for s in superseded}
    same_kind: dict[str, list[str]] = {}
    for r in own:
        if r.id not in restating:
            same_kind.setdefault(r.kind, []).append(r.id)
    violations: list[dict[str, Any]] = []
    not_evaluated: list[str] = list(unreadable)
    for p in kept:
        mine = [i for i in items if i.get("requirement_id") == p.id]
        failed = [i for i in mine if i.get("status") == "failed"]
        if failed:
            related = same_kind.get(p.kind, [])
            earlier = owed["related"].get(p.id, [])  # stated by a revision since p's own, before this one
            violations.append({"requirement_id": p.id, "source": origin[p.id], "kind": p.kind, "label": p.label,
                               "problems": [_clip(i.get("message")) for i in failed][:5], "ops": _linked_ops(p, before, ops),
                               "may_be_intended": bool(related or earlier), "related": related, "related_earlier": earlier})
        elif any(i.get("status") == "not_evaluated" for i in mine):
            not_evaluated.append(p.id)
    # every kept geometric requirement with its verdict on the new STEP, and whether this change affected its feature:
    # it touched the feature's ops (directly or through the ops that follow them), or the verdict is no longer the pass
    # the contract was built from
    touched, kinds = _touched(old_spec, spec, ops)
    results = []
    for p in kept:
        if p.kind not in GEOMETRIC_KINDS:
            continue
        st = [i.get("status") for i in items if i.get("requirement_id") == p.id]
        verdict = "failed" if "failed" in st else "passed" if st and set(st) == {"passed"} else "not_evaluated"
        results.append({"requirement_id": p.id, "source": origin[p.id], "kind": p.kind, "label": p.label, "status": verdict,
                        "affected": verdict != "passed" or p.kind in kinds
                        or any(o["id"] in touched for o in _linked_ops(p, before, ops))})
    kept_ids = {p.id for p in kept}
    others = [i for i in items if i.get("status") == "failed" and i.get("requirement_id") not in kept_ids][:_MAX_LINES]
    other = [_clip(i.get("message")) for i in others]
    # where each came from: this revision's own requirement as numbered in its list (``rev_no`` None: the revision being
    # saved, whose number is not known yet), never the id it was renumbered to here
    other_sources = [{"rev_no": None, "id": renumbered[rid]} if (rid := i.get("requirement_id")) in renumbered else None for i in others]
    unexplained = [_clip(u.get("message")) for u in report.get("unrequested") or [] if isinstance(u, dict)]
    counts: dict[str, int] = {}
    for i in items:
        counts[str(i.get("status"))] = counts.get(str(i.get("status")), 0) + 1
    met = report.get("status") == "passed" and not unreadable
    status = "violations" if violations or unexplained or other else "met" if met else "not_evaluated"
    return {**out, "status": status, "violations": violations, "unexplained": unexplained[:_MAX_LINES], "other": other,
            "other_sources": other_sources,
            "kept": results, "not_evaluated": not_evaluated, "report_status": report.get("status"),
            "summary": {"items": counts, "unrequested": len(unexplained), "accounting": report_scope(report)["accounting"]},
            "validator_version": report.get("validator_version"), "step_sha256": report.get("step_sha256"),
            "requirements_sha256": report.get("requirements_sha256")}


def _clip(text: Any, n: int = 300) -> str:
    s = str(text or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _op_changes(old: ModelSpec, new: ModelSpec) -> dict[str, list[str]]:
    """Op ids the new spec removed, changed (any field) or added against the parent's (both parsed, so an op stored
    before a field existed is not a change)."""
    before = {op.id: op.model_dump(mode="json") for op in old.ops}
    now = {op.id: op.model_dump(mode="json") for op in new.ops}
    return {"removed": sorted(set(before) - set(now)), "changed": sorted(i for i in before if i in now and now[i] != before[i]),
            "added": sorted(set(now) - set(before))}


def _touched(old: ModelSpec, new: ModelSpec, ops: dict[str, list[str]]) -> tuple[set[str], set[str]]:
    """The op ids a change touched — removed, changed, added, and every op that follows one of them (a transform or
    pattern of a touched op), transitively — and the requirement kinds whose features those ops change: what they make
    (the modify coverage rule of ``ai/modeling_agent.coverage_problems``; a fillet / chamfer: ``edge_round``), and every
    kind for a change of the material itself (a body op: every feature is cut into or stands on it)."""
    from ..ai.modeling_agent import _COVER_KINDS
    from ..cad.ops import HoleOp
    from ..cad.requirements import GEOMETRIC_KINDS

    touched = {*ops["removed"], *ops["changed"], *ops["added"]}
    while more := {op.id for op in new.ops if getattr(op, "target", None) in touched} - touched:
        touched |= more
    by_id = {**{op.id: op for op in old.ops}, **{op.id: op for op in new.ops}}
    kinds: set[str] = set()
    for op in (by_id[i] for i in touched):
        body = by_id.get(op.target) if op.type in ("transform", "pattern") else op
        if op.type in ("fillet", "chamfer"):
            kinds.add("edge_round")
            continue
        group = ("hole" if isinstance(body, HoleOp) else "text" if op.type == "text" else
                 "cut" if getattr(body, "mode", None) == "subtract" or getattr(body, "type", None) in ("cut", "shell") else "body")
        if group != "hole":  # a hole requirement follows its own hole ops (:func:`_linked_ops`)
            kinds.update(GEOMETRIC_KINDS if group == "body" else _COVER_KINDS[group])
    return touched, kinds


def _hole_instances(spec: ModelSpec) -> dict[str, list[tuple[float, float, float]]]:
    """Entry point of every instance of each hole op and of each pattern of a hole op (suppressed ops build nothing)."""
    from ..cad.datums import apply, pattern_matrices
    from ..cad.ops import HoleOp, PatternOp, hole_positions

    by_id = {op.id: op for op in spec.ops}
    out: dict[str, list[tuple[float, float, float]]] = {}
    for op in spec.ops:
        if op.suppressed:
            continue
        if isinstance(op, HoleOp):
            out[op.id] = list(hole_positions(op))
        elif isinstance(op, PatternOp) and isinstance(target := by_id.get(op.target), HoleOp) and not target.suppressed:
            out[op.id] = [tuple(apply(m, p)) for m in pattern_matrices(op.layout) for p in hole_positions(target)]  # type: ignore[misc]
    return out


def _near(a: Any, b: Any) -> bool:
    return max(abs(float(x) - float(y)) for x, y in zip(a, b)) <= _TOL


def _same_points(a: Any, b: Any) -> bool:
    a, b = list(a), list(b)
    return bool(a) and len(a) == len(b) and all(any(_near(p, q) for q in b) for p in a) and all(any(_near(q, p) for p in a) for q in b)


def _same_direction(a: Any, b: Any) -> bool:
    na, nb = math.sqrt(sum(float(x) ** 2 for x in a)), math.sqrt(sum(float(x) ** 2 for x in b))
    return na > 0 and nb > 0 and all(abs(float(x) / na - float(y) / nb) <= 1e-6 for x, y in zip(a, b))


def _superseded_by(p: Any, own: list[Any], before: dict[str, list[Any]], after: dict[str, list[Any]],
                   theirs: Sequence[Any] = (), sole: dict[str, str] | None = None) -> dict[str, Any] | None:
    """The requirement of this revision (its list ``own``) that states the same target as owed requirement ``p`` (of
    the owed list ``theirs``) (see the module doc; ``before``: the hole instances of the geometry ``p`` was owed on), or
    None. Rule ``topology_change``: a body or wall of a solid, when this revision states an open surface result (zero
    thickness: no body of the solid is left to check; its envelope and features stay owed). Rule ``envelope`` /
    ``wall``: the kind's one statement for that target (:data:`_ONE_PER`). Rule ``same_op`` (``sole``:
    :func:`_sole_changed`): the part had one op of the requirement's kind (its one loft, revolve, sweep …), this
    revision changed that op in place, ``p`` is the only owed requirement of the kind and cites no other op as
    ``source_geometry``, and this revision states one requirement of that kind for it — the one citing the op as
    ``source_geometry``, else its only one of the kind citing no op."""
    from ..cad.requirements import BODY_KINDS

    if p.kind in (*BODY_KINDS, "wall"):
        r = next((r for r in own if r.kind == "surface" and getattr(r, "result", None) == "open"), None)
        if r is not None:
            return {"id": p.id, "by": r.id, "rule": "topology_change"}
    if p.kind in _ONE_PER:
        target = [_stated(p, theirs).get(f) for f in _ONE_PER[p.kind]]
        r = next((r for r in own if r.kind == p.kind and [_stated(r, own).get(f) for f in _ONE_PER[p.kind]] == target), None)
        return {"id": p.id, "by": r.id, "rule": p.kind} if r is not None else None
    if p.kind != "hole":
        content = _stated(p, theirs)
        r = next((r for r in own if _stated(r, own) == content), None)
        if r is not None:
            return {"id": p.id, "by": r.id, "rule": "same_content"}
        op = (sole or {}).get(p.kind)
        # the op's one owed statement only: a second owed requirement of the kind, or one citing another op (a revolve
        # stating a cylinder op's shaft), may describe geometry the op change never touched
        if op is None or sum(q.kind == p.kind for q in theirs) != 1 or any(
                e.source == "source_geometry" and e.ref != op for e in p.evidence):
            return None
        same = [r for r in own if r.kind == p.kind]
        cites = [r for r in same if any(e.source == "source_geometry" and e.ref == op for e in r.evidence)]
        pick = cites or [r for r in same if not any(e.source == "source_geometry" for e in r.evidence)]
        return {"id": p.id, "by": pick[0].id, "rule": "same_op", "op": op} if len(pick) == 1 else None
    sources = [op_id for op_id, pts in before.items() if _same_points(p.entries, pts)]
    for r in own:
        if r.kind != "hole":
            continue
        if _same_direction(p.direction, r.direction) and _same_points(p.entries, r.entries):
            return {"id": p.id, "by": r.id, "rule": "same_entries"}
        if len(sources) == 1 and sources[0] in after and _same_points(r.entries, after[sources[0]]):
            return {"id": p.id, "by": r.id, "rule": "same_hole_op", "op": sources[0]}
    return None


def _linked_ops(p: Any, before: dict[str, list[Any]], ops: dict[str, list[str]]) -> list[dict[str, str]]:
    """The parent's hole ops with an instance at an entry of hole requirement ``p``, and what the new spec did to each
    (``removed`` / ``changed`` / ``kept``); [] for other kinds (no op identity to follow)."""
    if p.kind != "hole":
        return []
    out = []
    for op_id, pts in before.items():
        if any(_near(e, q) for e in p.entries for q in pts):
            fate = "removed" if op_id in ops["removed"] else "changed" if op_id in ops["changed"] else "kept"
            out.append({"id": op_id, "fate": fate})
    return out
