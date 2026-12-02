"""Appearance revisions of part and assembly geometry (task 10-27-automatic-coloring design §1, §3, §5).

An appearance is its own immutable version next to the geometry revision it colors (``appearance_revisions``): the
subject's step_sha, build key, content hash and BOM never change. A write locks the subject row, compares the caller's
``expected_seq`` with the latest version (409 ``appearance_conflict``) and stores the next complete assignment list
built by :mod:`app.appearance.resolve`; a write that changes nothing (the latest's ``appearance_sha``, or no assignments
on a subject without a version) is no new version and no audit row. Reading never writes.

Targets bind to what the geometry really holds: a part revision's face regions come from its build's face map
(``model_revisions.face_regions``), an assembly revision's occurrences are the instance-id paths of its stored tree, each with
the regions of the part revision drawn there. A geometry revision made from a parent inherits the parent's appearance
re-bound to the new geometry: a vanished region becomes stale, a vanished occurrence missing, nothing moves to a
neighbour.

An assembly shows its own layer over each drawn part revision's own appearance. Automatic colors live in the part
layers (generation colors parts), so an assembly's ``auto`` / ``clear_auto`` also rewrite the automatic assignments of
each part revision it draws (new part versions, intent ``via: assembly``) and ``restore`` brings back those of the part
versions the restored version was made against; a part's manual and source colors are the part's own and stay. Every
assembly version records the part-layer versions it was made against (``provenance.part_layers``): a historical view
resolves with them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from ..appearance import contract as C
from ..appearance import resolve as R
from ..appearance import roles
from ..cad.req_compile import requirement_of
from ..errors import AppError, conflict, not_found
from ..models import AppearanceRevision, Assembly, AssemblyRevision, ModelRevision, Part, Project
from . import auto_color
from .audit import audit

log = logging.getLogger("partroute.appearance")

PART = "part_revision"
ASSEMBLY = "assembly_revision"
#: The automatic layer of one rule table is one intent: re-running it on unchanged geometry is no new version.
AUTO_INTENT = f"auto:{roles.RULE_VERSION}"
PROFILE = {"version": C.PROFILE_VERSION, "rule_version": roles.RULE_VERSION, "map_version": C.MAP_VERSION,
           "neutral": C.NEUTRAL}


@dataclass
class Geometry:
    """One geometry revision as appearance targets see it."""

    kind: str
    rev: ModelRevision | AssemblyRevision
    project_id: uuid.UUID
    fingerprint: str
    index: R.GeometryIndex
    #: Part id → name, for the role rules (the part itself, or each leaf part of an assembly).
    names: dict[uuid.UUID, str]
    #: Product words beyond the part names (the assembly name).
    product: list[str] = field(default_factory=list)
    #: Assembly: leaf path → the part revision drawn there.
    leaves: dict[str, ModelRevision] = field(default_factory=dict)
    #: Assembly: every path of the structure, sub-assembly and suppressed instances included.
    paths: set[str] = field(default_factory=set)


def _regions(rev: ModelRevision) -> dict[str, list[int]] | None:
    return R.regions(rev.face_regions)


def _atoms(rev: ModelRevision, path: str | None = None) -> R.PartAtoms:
    return R.PartAtoms(rev.part_id, _regions(rev), path)


def part_geometry(db: Session, rev: ModelRevision) -> Geometry:
    part = db.get(Part, rev.part_id)
    assert part is not None
    fingerprint = rev.step_sha or rev.build_key or rev.mesh_sha or rev.glb_sha or rev.id.hex
    return Geometry(PART, rev, part.project_id, fingerprint, R.GeometryIndex([_atoms(rev)]), {part.id: part.name})


def assembly_geometry(db: Session, rev: AssemblyRevision) -> Geometry:
    from .assemblies import Tree

    asm = db.get(Assembly, rev.assembly_id)
    assert asm is not None
    tree = Tree(db, rev.id)
    leaves = {"/".join(leaf.path): r for leaf in tree.leaves() if (r := tree.part_revision(leaf.part_key)) is not None}
    paths = {"/".join(leaf.path[:i]) for leaf in tree.leaves(include_suppressed=True) for i in range(1, len(leaf.path) + 1)}
    index = R.GeometryIndex([_atoms(r, path) for path, r in leaves.items()])  # each leaf with its own revision's regions
    names = {pid: p.name for pid in index.parts if (p := tree.part(pid)) is not None}
    return Geometry(ASSEMBLY, rev, asm.project_id, rev.content_sha256, index, names, [asm.name], leaves, paths)


def _definitions(geom: Geometry) -> dict[uuid.UUID, ModelRevision]:
    """The distinct part revisions an assembly draws, by id."""
    return {r.id: r for r in geom.leaves.values()}


# ─── versions ─────────────────────────────────────────────────────────────────────────────────────────────────────


def latest(db: Session, kind: str, subject_id: uuid.UUID) -> AppearanceRevision | None:
    return db.scalar(select(AppearanceRevision).where(AppearanceRevision.subject_kind == kind,
                                                      AppearanceRevision.subject_id == subject_id)
                     .order_by(AppearanceRevision.seq.desc()).limit(1))


def history(db: Session, kind: str, subject_id: uuid.UUID) -> list[AppearanceRevision]:
    """Every version of one subject, newest first."""
    return list(db.scalars(select(AppearanceRevision).where(AppearanceRevision.subject_kind == kind,
                                                            AppearanceRevision.subject_id == subject_id)
                           .order_by(AppearanceRevision.seq.desc())))


def load(db: Session, kind: str, subject_id: uuid.UUID, appearance_id: uuid.UUID) -> AppearanceRevision:
    """One version of this subject; a version of any other subject is not found."""
    row = db.get(AppearanceRevision, appearance_id)
    if row is None or row.subject_kind != kind or row.subject_id != subject_id:
        raise not_found("appearance")
    return row


def items_of(row: AppearanceRevision | None, geom: Geometry) -> list[C.Assignment]:
    return R.rebind(C.load(row.assignments), geom.index, geom.fingerprint) if row is not None else []


def _begin(db: Session, geom: Geometry, expected_seq: int | None) -> AppearanceRevision | None:
    """Lock the subject row and return its latest version, after checking it is the one the caller read."""
    model = ModelRevision if geom.kind == PART else AssemblyRevision
    db.execute(select(model.id).where(model.id == geom.rev.id).with_for_update())
    current = latest(db, geom.kind, geom.rev.id)
    seq = current.seq if current is not None else 0
    if expected_seq is not None and expected_seq != seq:
        raise conflict("appearance_conflict", "the appearance was changed by someone else; reload first", current_seq=seq)
    return current


def _store(db: Session, geom: Geometry, current: AppearanceRevision | None, items: list[C.Assignment], *,
           intent: dict[str, Any], user_id: uuid.UUID | None, base_id: uuid.UUID | None = None,
           settings_snapshot: dict[str, Any] | None = None, provenance: dict[str, Any] | None = None,
           parts_changed: bool = False) -> AppearanceRevision | None:
    """The subject's next version; ``current`` (None when there is none) when the write changes nothing: the same
    assignments, or none on a subject without a version, and no part layer rewritten by it (``parts_changed``)."""
    sha = C.appearance_sha(items)
    if not parts_changed and (current.appearance_sha == sha if current is not None else not items):
        return current
    if geom.kind == ASSEMBLY:  # what the version looked like: the part-layer versions it was made against
        provenance = {**(provenance or {}),
                      "part_layers": {str(rid): str(r.id) if r else None for rid, r in part_layers(db, geom).items()}}
    row = AppearanceRevision(
        project_id=geom.project_id, subject_kind=geom.kind, subject_id=geom.rev.id,
        seq=(current.seq if current is not None else 0) + 1,
        base_id=base_id if base_id is not None else (current.id if current is not None else None),
        schema_version=C.SCHEMA_VERSION, profile_version=C.PROFILE_VERSION, appearance_sha=sha,
        geometry_fingerprint=geom.fingerprint, assignments=C.dump(items), intent=intent,
        settings_snapshot=settings_snapshot or {}, provenance=provenance or {}, created_by=user_id)
    db.add(row)
    db.flush()
    audit(db, action=f"appearance.{intent['op']}", subject_type="appearance_revision", subject_id=row.id, user_id=user_id,
          project_id=geom.project_id, data={"subject_kind": geom.kind, "subject_id": str(geom.rev.id), "seq": row.seq,
                                            "appearance_sha": sha})
    return row


def save(db: Session, geom: Geometry, items: list[C.Assignment], *, expected_seq: int | None, intent: dict[str, Any],
         user_id: uuid.UUID | None, settings_snapshot: dict[str, Any] | None = None,
         provenance: dict[str, Any] | None = None) -> AppearanceRevision | None:
    """Store a complete assignment list (re-bound to ``geom``) as the subject's next version (see :func:`_store`)."""
    current = _begin(db, geom, expected_seq)
    return _store(db, geom, current, R.rebind(items, geom.index, geom.fingerprint), intent=intent, user_id=user_id,
                  settings_snapshot=settings_snapshot, provenance=provenance)


# ─── operations ───────────────────────────────────────────────────────────────────────────────────────────────────


def auto_proposals(geom: Geometry, *, names: Iterable[str] | None = None, role: str | None = None,
                   region_roles: Mapping[str, str] | None = None, product: Iterable[str] = (),
                   intent_id: str = AUTO_INTENT) -> list[C.Assignment]:
    """The automatic layer of one part revision (``geom``), its body first. The body: the design's ``role`` when it is
    in the vocabulary, else the ``roles/2`` name rules over ``names`` (its name and aliases; default the part's name)
    and the product words; no role → neutral, recorded as ``unknown_role``. Then a definition-face proposal for each op
    region of this build that has a role (:func:`roles.region_choice`; ``region_roles``: the design's, by region id):
    every zone the design named, even one of the body's own role, so a recompute reads it back (:func:`_proposals`);
    a structural zone only when its color differs from the body's. Only op regions that own faces in this build's face
    map get one, faces of unknown origin never; nothing is invented for roles the design does not have."""
    assert geom.kind == PART
    pid = geom.index.parts[0]
    ns = [n for n in (names if names is not None else [geom.names[pid]]) if n]
    choice = roles.choose(role, ns, roles.families([*product, *ns]))
    known = choice.srgb is not None
    out = [C.Assignment(target=C.Target(scope="definition-body", part_id=pid), source="auto" if known else "neutral",
                        srgb=choice.srgb if known else C.NEUTRAL, role=choice.role, confidence=choice.confidence,
                        rule_version=roles.RULE_VERSION, intent_id=intent_id, evidence=choice.evidence)]
    faces = geom.index.drawn[0].regions or {}
    for op in geom.rev.ops or []:
        region = f"op:{op.get('id')}" if isinstance(op, dict) else None
        zone = roles.region_choice(op, (region_roles or {}).get(region)) if region in faces else None
        if zone is not None and (zone.evidence == roles.DESIGN_REGION_ROLE or zone.srgb != out[0].srgb):
            out.append(C.Assignment(target=C.Target(scope="definition-face", part_id=pid, region=region), source="auto",
                                    srgb=zone.srgb, role=zone.role, confidence=zone.confidence,
                                    rule_version=roles.RULE_VERSION, intent_id=intent_id, evidence=zone.evidence))
    return out


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()[:16]


def _invalid(message: str, exc: ValidationError) -> AppError:
    return AppError(422, "validation_error", message,
                    {"errors": [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "")} for e in exc.errors()]})


def _manual(geom: Geometry, raw: Mapping[str, Any], intent_id: str) -> C.Assignment:
    """A person's color for one target of this subject. A part a subject does not hold is not found (so ids of other
    projects never leak); a path it does not hold either. Without a ``part_id``, a part's definition target names that
    part and an occurrence face target the part drawn at its path (the one whose face map has the region)."""
    t = {k: v for k, v in dict(raw.get("target") or {}).items() if v is not None}
    scope = str(t.get("scope", ""))
    if t.get("part_id") is None and geom.kind == PART and scope.startswith("definition"):
        t["part_id"] = geom.index.parts[0]
    elif t.get("part_id") is None and scope == "occurrence-face" and len(held := geom.index.parts_under(str(t.get("path")))) == 1:
        t["part_id"] = next(iter(held))
    try:
        target = C.Target.model_validate(t)
    except ValidationError as exc:
        raise _invalid("not an appearance target", exc) from None
    if target.part_id is not None and target.part_id not in geom.index.parts:
        raise not_found("part")
    if target.path is not None and target.path not in geom.paths:
        raise not_found("occurrence")
    srgb = C.canonical_srgb(raw.get("srgb"))  # type: ignore[arg-type]
    try:
        return C.Assignment(target=target, source="manual", srgb=srgb, alpha=raw.get("alpha"), intent_id=intent_id,
                            evidence=raw.get("evidence"))
    except ValidationError as exc:
        raise _invalid("not an appearance assignment", exc) from None


def _proposals(geom: Geometry, items: list[C.Assignment], product: Iterable[str]) -> list[C.Assignment]:
    """The automatic proposals of one part revision. The roles the design gave, recorded on its automatic assignments
    (evidence ``design.role`` on the body, ``design.region_role`` on a face region), stay: a recompute never trades them
    for a rule (design §6, one source of roles)."""
    pid = geom.index.parts[0]
    design = [a for a in items if a.source in C.AUTOMATIC_SOURCES and a.target.part_id == pid and a.role]
    role = next((a.role for a in design if a.evidence == roles.DESIGN_ROLE), None)
    zones = {a.target.region: a.role for a in design if a.evidence == roles.DESIGN_REGION_ROLE and a.target.region}
    return auto_proposals(geom, product=product, role=role, region_roles=zones)


Rewrite = Callable[[Geometry, list[C.Assignment]], list[C.Assignment]]


def _rewrite_parts(db: Session, geom: Geometry, user_id: uuid.UUID | None, intent: dict[str, Any], rewrite: Rewrite) -> bool:
    """Give each part revision an assembly draws the next version ``rewrite`` makes of its own assignments; True when
    any part got one."""
    changed = False
    for _, rev in sorted(_definitions(geom).items()):  # one lock order
        pgeom = part_geometry(db, rev)
        current = _begin(db, pgeom, None)
        row = _store(db, pgeom, current, R.rebind(rewrite(pgeom, items_of(current, pgeom)), pgeom.index, pgeom.fingerprint),
                     intent={**intent, "via": "assembly", "assembly_revision_id": str(geom.rev.id)}, user_id=user_id)
        changed |= row is not current
    return changed


def apply(db: Session, user_id: uuid.UUID | None, geom: Geometry, *, op: str, expected_seq: int | None,
          mode: str | None = None, assignments: list[Mapping[str, Any]] | None = None,
          restore_id: uuid.UUID | None = None, note: str | None = None, via: str = "api") -> AppearanceRevision | None:
    """One edit operation (design §3) stored as the subject's next version (``None``: nothing changed on a subject
    without a version).

    ``assign`` (manual colors, ``mode`` merge | replace), ``auto`` (the automatic layer: a role proposal per part and
    per op region of another role, the roles the design gave kept), ``clear_auto`` and ``restore`` (an older version of
    this subject). On an assembly the automatic layer is its parts' (module doc): ``auto`` / ``clear_auto`` rewrite each
    drawn part revision's automatic assignments and drop the assembly layer's; ``restore`` brings back the automatic
    assignments of the part versions the restored version was made against. Every new manual target must bind (422
    with its binding code); an invalid color is 422 ``invalid_color``."""
    rewrite: Rewrite | None = None
    try:
        current = _begin(db, geom, expected_seq)
        items = items_of(current, geom)
        intent: dict[str, Any] = {"op": op, "via": via}
        if op == "assign":
            if not assignments:
                raise AppError(422, "validation_error", "assign needs at least one assignment")
            mode = mode or "merge"
            iid = f"assign:{_digest([mode, list(assignments)])}"
            new = R.rebind([_manual(geom, a, iid) for a in assignments], geom.index, geom.fingerprint)
            if len({a.key for a in new}) != len(new):
                raise AppError(422, "validation_error", "one request names the same target twice")
            R.require_resolved(new)
            nxt = R.assign(items, new, mode, geom.index)
            intent.update(mode=mode, source="manual")
        elif op == "auto":
            intent.update(source="auto", rule_version=roles.RULE_VERSION)
            if geom.kind == PART:
                nxt = R.auto(items, _proposals(geom, items, geom.product), geom.index)
            else:
                words = [*geom.product, *geom.names.values()]  # the whole assembly says what kind of product it is

                def rewrite(pgeom: Geometry, own: list[C.Assignment]) -> list[C.Assignment]:
                    return R.auto(own, _proposals(pgeom, [*own, *items], words), pgeom.index)

                nxt = R.clear_auto(items)
        elif op == "clear_auto":
            nxt = R.clear_auto(items)
            if geom.kind == ASSEMBLY:
                def rewrite(pgeom: Geometry, own: list[C.Assignment]) -> list[C.Assignment]:
                    return R.clear_auto(own)
        elif op == "restore":
            if restore_id is None:
                raise AppError(422, "validation_error", "restore needs restore_id")
            restored = load(db, geom.kind, geom.rev.id, restore_id)
            nxt = items_of(restored, geom)
            intent["from"] = str(restore_id)
            if geom.kind == ASSEMBLY and (pinned := _pinned(db, restored)) is not None:
                def rewrite(pgeom: Geometry, own: list[C.Assignment]) -> list[C.Assignment]:
                    then = items_of(pinned.get(pgeom.rev.id), pgeom)
                    return R.clear_auto(own) + [a for a in then if a.source in C.AUTOMATIC_SOURCES]
        else:
            raise AppError(422, "validation_error", f"unknown appearance operation {op!r}")
    except C.AppearanceError as exc:
        raise AppError(422, exc.code, str(exc), exc.details) from None
    if note:
        intent["note"] = note
    provenance = None
    if rewrite is not None:  # what the part layers were before this operation rewrote them (for undo)
        provenance = {"part_layers_before": {str(rid): str(r.id) if r else None for rid, r in part_layers(db, geom).items()}}
    parts_changed = rewrite is not None and _rewrite_parts(db, geom, user_id, intent, rewrite)
    return _store(db, geom, current, R.rebind(nxt, geom.index, geom.fingerprint), intent=intent, user_id=user_id,
                  provenance=provenance, parts_changed=parts_changed)


def undo(db: Session, user_id: uuid.UUID | None, row: AppearanceRevision, *, via: str = "agent_undo") -> AppearanceRevision | None:
    """Undo ``row``, which must still be its subject's latest version (409 ``appearance_conflict`` otherwise): the
    subject's assignments before it (none when it was the first) and, for an assembly operation that rewrote part
    layers (``auto`` / ``clear_auto`` / ``restore``), each of those part layers back to the version it had before."""
    rev = db.get(ModelRevision if row.subject_kind == PART else AssemblyRevision, row.subject_id)
    geom = part_geometry(db, rev) if row.subject_kind == PART else assembly_geometry(db, rev)  # type: ignore[arg-type]
    current = _begin(db, geom, row.seq)
    base = db.get(AppearanceRevision, row.base_id) if row.base_id is not None else None
    if base is not None and (base.subject_kind, base.subject_id) != (row.subject_kind, row.subject_id):
        base = None  # inherited from the parent geometry: before it this subject had no appearance
    intent: dict[str, Any] = {"op": "restore", "via": via, "from": str(base.id) if base else None, "undo": str(row.id)}
    before = (row.provenance or {}).get("part_layers_before")
    parts_changed = False
    if geom.kind == ASSEMBLY and before is not None:
        def rewrite(pgeom: Geometry, own: list[C.Assignment]) -> list[C.Assignment]:
            then = before.get(str(pgeom.rev.id))
            return items_of(db.get(AppearanceRevision, uuid.UUID(then)) if then else None, pgeom)

        parts_changed = _rewrite_parts(db, geom, user_id, intent, rewrite)
    return _store(db, geom, current, items_of(base, geom), intent=intent, user_id=user_id, parts_changed=parts_changed)


def inherit(db: Session, kind: str, parent_id: uuid.UUID, rev: ModelRevision | AssemblyRevision) -> AppearanceRevision | None:
    """Give a geometry revision made from ``parent_id`` that parent's current appearance, re-bound to the new geometry
    (design §3 inherit). It never fails the geometry save: an error is logged and the new revision simply has no
    appearance yet (inside a savepoint, so the caller's transaction stays usable)."""
    try:
        with db.begin_nested():
            base = latest(db, kind, parent_id)
            if base is None:
                return None
            geom = part_geometry(db, rev) if kind == PART else assembly_geometry(db, rev)  # type: ignore[arg-type]
            return _store(db, geom, _begin(db, geom, None), items_of(base, geom), intent={"op": "inherit", "from": str(base.id)},
                          user_id=None, base_id=base.id, provenance={"parent_subject_id": str(parent_id)})
    except Exception:
        log.exception("appearance of %s %s was not inherited from %s", kind, rev.id, parent_id)
        return None


# ─── view ─────────────────────────────────────────────────────────────────────────────────────────────────────────


def _label(region: str, ops: Mapping[str, Mapping[str, Any]]) -> str:
    kind, _, rest = region.partition(":")
    if kind == "src":
        return f"source faces {rest}"
    op_id, _, datum = rest.partition(".")
    op = ops.get(op_id) or {}
    name = op.get("label") or op.get("type") or ("imported base" if op_id == "F-00" else op_id)
    return f"{name} ({op_id})" + (f" · {datum}" if datum else "")


_OP_NO = re.compile(r"op:F-(\d+)")


def _span(ids: list[str]) -> str:
    """Region ids as one text: listed, or ``first…last`` for a run of consecutive op ids (a hole's entries)."""
    nums = [int(m.group(1)) if (m := _OP_NO.fullmatch(i)) else -1 for i in ids]
    if len(ids) > 3 and nums == list(range(nums[0], nums[0] + len(ids))):
        return f"{ids[0]}…{ids[-1]}"
    return ", ".join(ids)


def region_colors(regions: list[dict[str, Any]], resolved: Mapping[str, Any], *, cap: int = 12
                  ) -> tuple[list[dict[str, Any]], int]:
    """What the whole-op and source regions of a part show now (their faces' color, or ``mixed``), for an agent that has
    to name a region to change part of a part ("only the outside", "the inner wall"): the regions of one requirement
    that show one color are one row (a hole's entries), rows that differ from the body come first, and at most ``cap``
    rows are returned with the number of rows left out (never cut silently)."""
    body = resolved.get("body") or {}
    face = {f: c["color"] for c in resolved.get("faces") or [] for f in c["face_ids"]}
    rows: dict[tuple[Any, ...], dict[str, Any]] = {}
    for r in regions:
        op_id = r["id"].partition(":")[2]
        if "." in op_id:
            continue  # datum sub-regions are reachable through their op region
        shown = {(c.get("srgb"), c.get("role")) for c in (face.get(f, body) for f in r["face_ids"])}
        srgb, role = next(iter(shown)) if len(shown) == 1 else ("mixed", None)
        row = rows.setdefault((r.get("requirement") or r["id"], srgb, role), {
            "ids": [], "label": r["label"], "name": r["label"].removesuffix(f" ({op_id})"), "faces": 0,
            "srgb": srgb, "role": role})
        row["ids"].append(r["id"])
        row["faces"] += len(r["face_ids"])
    ordered = sorted(rows.values(), key=lambda row: (row["srgb"], row["role"]) == (body.get("srgb"), body.get("role")))
    out = [{"region": _span(row["ids"]),
            "label": _short(row["label"]) if len(row["ids"]) == 1 else f"{_short(row['name'])} ×{len(row['ids'])}",
            "faces": row["faces"], "srgb": row["srgb"], "role": row["role"]} for row in ordered[:cap]]
    return out, len(ordered) - len(out)


def _short(label: str, limit: int = 60) -> str:
    return label if len(label) <= limit else label[:limit - 1] + "…"  # a hint only: the region id is the target


def region_list(rev: ModelRevision) -> list[dict[str, Any]]:
    """The face regions a person can color on this part revision, labelled by the op that made them, with the
    requirement that op was compiled for (None for none)."""
    ops = {o.get("id"): o for o in rev.ops or [] if isinstance(o, dict)}
    return [{"id": rid, "label": _label(rid, ops), "face_ids": faces,
             "requirement": requirement_of(ops.get(rid.partition(":")[2].partition(".")[0]) or {})}
            for rid, faces in (_regions(rev) or {}).items()]


def _row_out(row: AppearanceRevision, *, full: bool = False) -> dict[str, Any]:
    out = {"id": str(row.id), "seq": row.seq, "appearance_sha": row.appearance_sha, "intent": row.intent,
           "created_at": row.created_at.isoformat() if row.created_at else None,
           "created_by": str(row.created_by) if row.created_by else None}
    if full:
        out["assignments"] = row.assignments
    else:
        out["count"] = len(row.assignments or [])
    return out


def _latest_of_parts(db: Session, revision_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, AppearanceRevision]:
    rows = db.scalars(select(AppearanceRevision).where(AppearanceRevision.subject_kind == PART,
                                                       AppearanceRevision.subject_id.in_(set(revision_ids)))
                      .order_by(AppearanceRevision.subject_id, AppearanceRevision.seq.desc())
                      .ext(distinct_on(AppearanceRevision.subject_id)))
    return {r.subject_id: r for r in rows}


def _pinned(db: Session, row: AppearanceRevision) -> dict[uuid.UUID, AppearanceRevision | None] | None:
    """The part-layer version of each part revision an assembly version was made against (None for a version that
    predates the record)."""
    pins = (row.provenance or {}).get("part_layers")
    if pins is None:
        return None
    ids = {uuid.UUID(v) for v in pins.values() if v}
    rows = {r.id: r for r in db.scalars(select(AppearanceRevision).where(AppearanceRevision.id.in_(ids)))} if ids else {}
    return {uuid.UUID(k): rows.get(uuid.UUID(v)) if v else None for k, v in pins.items()}


def part_layers(db: Session, geom: Geometry, pinned_by: AppearanceRevision | None = None
                ) -> dict[uuid.UUID, AppearanceRevision | None]:
    """The part-layer version each part revision of an assembly resolves with: those the assembly version
    ``pinned_by`` was made against, else each part's latest."""
    definitions = _definitions(geom)
    pinned = _pinned(db, pinned_by) if pinned_by is not None else None
    rows = pinned if pinned is not None else _latest_of_parts(db, definitions)
    return {rid: rows.get(rid) for rid in definitions}


def view(db: Session, geom: Geometry, *, appearance_id: uuid.UUID | None = None) -> dict[str, Any]:
    """The appearance payload of design §5: the shown version (latest, or ``appearance_id`` of this subject), the
    history newest first, the setting, the resolved colors (part: its regions and result; assembly: each definition
    with its part layer under the assembly layer, and the occurrences whose result differs) and every assignment that
    does not bind (``diagnostics``). An assembly's part layers are the latest, or for ``appearance_id`` the ones that
    version was made against (``part_layers``)."""
    rows = history(db, geom.kind, geom.rev.id)
    shown = load(db, geom.kind, geom.rev.id, appearance_id) if appearance_id else (rows[0] if rows else None)
    project = db.get(Project, geom.project_id)
    assert project is not None
    out: dict[str, Any] = {
        "subject": {"kind": geom.kind, "id": str(geom.rev.id), "geometry_fingerprint": geom.fingerprint},
        "current": _row_out(shown, full=True) if shown is not None else None,
        "history": [_row_out(r) for r in rows],
        "profile": dict(PROFILE),
        "settings": auto_color.setting_out(project),
    }
    items = items_of(shown, geom)
    if geom.kind == PART:
        rev: ModelRevision = geom.rev  # type: ignore[assignment]
        layer = R.Layer("part", items)
        out["regions"] = region_list(rev)
        out["resolved"] = R.resolve_part([layer], _atoms(rev))
        out["diagnostics"] = R.unresolved(layer)
        return out
    assembly_layer = R.Layer("assembly", items)
    part_rows = part_layers(db, geom, shown if appearance_id is not None else None)
    layers = {rid: R.Layer("part", C.load(row.assignments) if row is not None else []) for rid, row in part_rows.items()}
    out["part_layers"] = {str(rid): None if row is None else {"id": str(row.id), "seq": row.seq,
                                                             "appearance_sha": row.appearance_sha, "assignments": row.assignments}
                          for rid, row in part_rows.items()}
    out["definitions"] = {
        str(rid): {"part_id": str(r.part_id), "regions": region_list(r),
                   "resolved": R.resolve_part([layers[rid], assembly_layer], _atoms(r))}
        for rid, r in _definitions(geom).items()}
    occurrences = {}
    for path, r in geom.leaves.items():
        res = R.resolve_part([layers[r.id], assembly_layer], _atoms(r, path))
        if res != out["definitions"][str(r.id)]["resolved"]:
            occurrences[path] = res
    out["occurrences"] = occurrences
    out["diagnostics"] = R.unresolved(assembly_layer) + [
        {**d, "part_key": str(rid)} for rid, layer in layers.items() for d in R.unresolved(layer)]
    return out
