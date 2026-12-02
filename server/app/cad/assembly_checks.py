"""Engineering checks of one resolved assembly revision (W4).

Every business check runs through :func:`app.policy.run_check` with its stable name
(``assembly.interference``, ``assembly.clearance``, ``assembly.mate_residual``, ``assembly.bom``,
``assembly.spec``); all are deterministic and run in every policy, Turbo included (decision 2026-10-23). Structural
validity (definitions exist and built, rigid transforms, no cycles, budget) is NOT a business check: it always runs.

Interference: world bounding boxes prefilter the leaf pairs, then an exact boolean common gives the shared
volume of each candidate pair. A positive volume is an interference (the exact pair, both paths, the
volume and the overlap's world bounding box are reported); zero volume at zero distance is a contact; a positive
distance below the requested minimum clearance is a clearance violation. Running out of the time budget makes the
result ``unknown`` (``budget_exceeded``), never ``passed`` (``failed`` when a clash was found before it ran out). The
counts add up: ``candidate_pairs`` = ``pairs_checked`` + ``error_count`` + ``unchecked_pairs``; the listed findings are
capped (``findings_truncated``), their counts are not.

Declared overlaps (RD-A02, K13): a design may declare an intended embedding of two instances (``relation: embedded``)
with a positive maximum volume, before anything is measured (the spec's ``overlaps``; there is no check-time whitelist).
A declaration names the two occurrences themselves (each by its full instance path or its own spec key — never a
definition or an ancestor) and covers ONE connected overlap region of that pair (the largest region against the largest
maximum): each region within its maximum is reported apart (``declared_overlaps``, one record per region with its
volume, box and declaration) and does not fail the check (the result is then ``passed_limited`` in the result state,
never "no overlap"). More regions than declarations of the pair (another penetration beside the declared one:
``undeclared_region``, with ``regions_mm3`` and ``declared_keys``), a region above its maximum
(``declared_max_exceeded``, that region with its declaration) or a declaration without a valid maximum
(``declared_invalid``) is an interference like any undeclared overlap. Contact (no shared volume) is never an
interference.

Pure: no database (backend directory rule).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import assembly_model as am
from .mates import relation_groups

INTERFERENCE_BUDGET_S = 120.0
VOLUME_TOL_MM3 = 1e-3  # common volume below this is numerical noise of touching faces
CONTACT_TOL_MM = 1e-4
MAX_REPORTED = 200


@dataclass
class CheckLeaf:
    path: tuple[str, ...]
    names: tuple[str, ...]
    part_key: str
    world: am.Matrix4
    keys: tuple[str, ...] = ()  # the design / spec instance keys along the path (matched by declared overlaps)


def _status(items_failed: bool, unknown: bool = False) -> str:
    return "unknown" if unknown else ("failed" if items_failed else "passed")


def world_bbox(bbox: tuple[Any, Any], m: am.Matrix4) -> tuple[np.ndarray, np.ndarray]:
    lo, hi = np.asarray(bbox[0], float), np.asarray(bbox[1], float)
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    r = np.array([row[:3] for row in m[:3]], float)
    t = np.array([m[0][3], m[1][3], m[2][3]], float)
    w = corners @ r.T + t
    return w.min(axis=0), w.max(axis=0)


def _pair_key(a: CheckLeaf, b: CheckLeaf) -> tuple[str, str]:
    pa, pb = "/".join(a.path), "/".join(b.path)
    return (pa, pb) if pa <= pb else (pb, pa)


def _declarations(embedded: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(valid, invalid) declared embeddings: ``{a, b, max_volume_mm3, key?, reason?}`` with ``relation`` embedded (or
    absent) and a positive finite maximum. An invalid one declares nothing: its overlap fails like any other."""
    valid, invalid = [], []
    for d in embedded or []:
        if not isinstance(d, dict):
            continue
        try:
            cap = float(d.get("max_volume_mm3"))
        except (TypeError, ValueError):
            cap = float("nan")
        ok = (d.get("relation", "embedded") == "embedded" and isinstance(d.get("a"), str) and isinstance(d.get("b"), str)
              and np.isfinite(cap) and cap > 0)
        entry = {"key": d.get("key"), "a": d.get("a"), "b": d.get("b"), "relation": "embedded", "max_volume_mm3": cap if ok else d.get("max_volume_mm3"),
                 **({"reason": str(d["reason"])[:300]} if d.get("reason") else {})}
        (valid if ok else invalid).append(entry)
    return valid, invalid


def _own(leaf: CheckLeaf) -> set[str]:
    """What a declaration may name one occurrence by: its full instance path (``a/b``; a root-level instance by its id)
    and its own spec key (``keys`` aligned with the path) — never its definition or an ancestor, so a declaration is one
    pair contract, not a whitelist."""
    return {"/".join(leaf.path), *(leaf.keys[-1:] if len(leaf.keys) == len(leaf.path) else ())}


def _declared(a: CheckLeaf, b: CheckLeaf, declared: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The declared embeddings naming exactly this pair, largest maximum first."""
    ka, kb = _own(a), _own(b)
    return sorted((d for d in declared if (d["a"] in ka and d["b"] in kb) or (d["a"] in kb and d["b"] in ka)),
                  key=lambda d: -float(d["max_volume_mm3"]) if isinstance(d["max_volume_mm3"], (int, float)) else 0.0)


def _regions(common: Any, total: float) -> list[tuple[float, Any]]:
    """The connected overlap regions (the solids of a boolean common) above the noise level as (volume, solid), largest
    first; one region is the common itself with its ``total``."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    out: list[tuple[float, Any]] = []
    explorer = TopExp_Explorer(common, TopAbs_SOLID)
    while explorer.More():
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(explorer.Current(), props)
        if abs(float(props.Mass())) > VOLUME_TOL_MM3:
            out.append((abs(float(props.Mass())), explorer.Current()))
        explorer.Next()
    return sorted(out, key=lambda r: -r[0]) if len(out) > 1 else [(total, common)]


def interference(leaves: list[CheckLeaf], shapes: dict[str, Any], bboxes: dict[str, Any], *, clearance_mm: float | None = None,
                 embedded: list[dict[str, Any]] | None = None, budget_s: float = INTERFERENCE_BUDGET_S) -> dict[str, Any]:
    """Pairwise interference / contact / clearance of placed leaves (see module doc).

    ``shapes`` and ``bboxes`` are keyed by part key (definition frame). ``embedded``: the declared embeddings (module
    doc). Returns the report with separate ``interference`` and ``clearance`` statuses."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    from .assembly_step import located, shape_bbox

    t0 = time.monotonic()
    margin = max(CONTACT_TOL_MM, float(clearance_mm or 0.0))
    keys = {leaf.part_key for leaf in leaves}
    # a definition without a given box is screened by its shape's own box, never silently left out of the pairs
    bboxes = {**bboxes, **{k: shape_bbox(shapes[k]) for k in keys if k in shapes and not bboxes.get(k)}}
    missing = sorted(k for k in keys if k not in shapes or not bboxes.get(k))  # no shape (or an empty one): not checkable
    boxes = [world_bbox(bboxes[leaf.part_key], leaf.world) if bboxes.get(leaf.part_key) else None for leaf in leaves]
    candidates: list[tuple[int, int]] = []
    valid = [i for i, b in enumerate(boxes) if b is not None and leaves[i].part_key in shapes]
    if valid:
        lo = np.array([boxes[i][0] for i in valid])  # type: ignore[index]
        hi = np.array([boxes[i][1] for i in valid])  # type: ignore[index]
        for k, i in enumerate(valid[:-1]):
            sep = np.maximum(lo[k + 1:] - hi[k], lo[k] - hi[k + 1:]).max(axis=1)
            for off in np.nonzero(sep <= margin)[0]:
                candidates.append((i, valid[k + 1 + int(off)]))
    declared, invalid_declared = _declarations(embedded)
    clashes: list[dict[str, Any]] = []
    within: list[dict[str, Any]] = []  # declared embeddings within their maximum
    contacts: list[dict[str, Any]] = []
    tight: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    checked = 0
    budget_exceeded = False
    moved: dict[int, Any] = {}

    def shape(i: int) -> Any:
        if i not in moved:
            moved[i] = located(shapes[leaves[i].part_key], leaves[i].world)
        return moved[i]

    def overlap(volume: float, region: Any) -> dict[str, Any]:
        box = shape_bbox(region)
        return {"volume_mm3": round(volume, 4), "overlap_bbox": {"min": list(box[0]), "max": list(box[1])} if box else None}

    for i, j in candidates:
        if time.monotonic() - t0 > budget_s:
            budget_exceeded = True
            break
        a, b = leaves[i], leaves[j]
        entry = {"a": {"path": list(a.path), "names": list(a.names), "part_key": a.part_key},
                 "b": {"path": list(b.path), "names": list(b.names), "part_key": b.part_key}}
        try:
            common = BRepAlgoAPI_Common(shape(i), shape(j))
            vol = 0.0
            if common.IsDone():
                props = GProp_GProps()
                BRepGProp.VolumeProperties_s(common.Shape(), props)
                vol = abs(float(props.Mass()))
            else:
                raise RuntimeError("boolean common failed")
            if vol > VOLUME_TOL_MM3:
                rec = {**entry, **overlap(vol, common.Shape())}
                decls = _declared(a, b, declared)
                if not decls:  # undeclared, or declared without a valid maximum (named, never let through)
                    bad = _declared(a, b, invalid_declared)
                    clashes.append({**rec, "declared": bad[0], "code": "declared_invalid"} if bad else rec)
                elif len(regions := _regions(common.Shape(), vol)) > len(decls):  # a penetration beside the declared ones
                    clashes.append({**rec, "code": "undeclared_region", "regions_mm3": [round(v, 4) for v, _ in regions],
                                    "declared_keys": [d["key"] for d in decls]})
                else:  # each region against its own declaration, the largest region against the largest maximum
                    paired = [(v, {**entry, **overlap(v, region), "declared": d}) for (v, region), d in zip(regions, decls)]
                    over = next((r for v, r in paired if v > r["declared"]["max_volume_mm3"]), None)
                    if over is not None:
                        clashes.append({**over, "code": "declared_max_exceeded"})
                    else:
                        within.extend(r for _, r in paired)
            else:
                dist = BRepExtrema_DistShapeShape(shape(i), shape(j))
                d = float(dist.Value()) if dist.IsDone() else None
                if d is None:
                    raise RuntimeError("distance computation failed")
                if d <= CONTACT_TOL_MM:
                    contacts.append({**entry, "distance_mm": round(d, 6)})
                elif clearance_mm is not None and d < clearance_mm:
                    tight.append({**entry, "distance_mm": round(d, 6), "required_mm": clearance_mm})
            checked += 1  # a pair whose evaluation fails half way is an error, not also a checked pair
        except Exception as exc:  # an OCCT failure on one pair makes the verdict unknown, never passed
            errors.append({**entry, "error": f"{type(exc).__name__}: {exc}"})
    elapsed = round(time.monotonic() - t0, 3)
    unknown = budget_exceeded or bool(errors) or bool(missing)
    report = {
        "check": "assembly.interference",
        "status": _status(bool(clashes), unknown and not clashes),
        "leaves": len(leaves),
        "total_pairs": len(leaves) * (len(leaves) - 1) // 2,
        "examined_leaves": len(valid),  # with a shape and a box; pairs of the others are not checked (missing_shapes)
        "candidate_pairs": len(candidates),  # = pairs_checked + error_count + unchecked_pairs
        "pairs_checked": checked,
        "unchecked_pairs": len(candidates) - checked - len(errors),  # not reached within the budget
        "interferences": clashes[:MAX_REPORTED],
        "interference_count": len(clashes),
        "declared_overlaps": within[:MAX_REPORTED],
        "declared_count": len(within),
        "declared_volume_mm3": round(sum(r["volume_mm3"] for r in within), 4),
        **({"invalid_declarations": invalid_declared[:MAX_REPORTED]} if invalid_declared else {}),
        "contacts": contacts[:MAX_REPORTED],
        "contact_count": len(contacts),
        "errors": errors[:50],
        "error_count": len(errors),
        "findings_truncated": len(clashes) > MAX_REPORTED or len(contacts) > MAX_REPORTED
                              or len(within) > MAX_REPORTED or len(errors) > 50,
        "missing_shapes": missing,
        "budget_s": budget_s,
        "elapsed_s": elapsed,
        "budget_exceeded": budget_exceeded,
        "tolerances": {"volume_mm3": VOLUME_TOL_MM3, "contact_mm": CONTACT_TOL_MM},
    }
    if clashes and unknown:
        report["status"] = "failed"  # a found clash is a real failure even when other pairs are unknown
    clearance = None
    if clearance_mm is not None:
        clearance = {
            "check": "assembly.clearance",
            "status": _status(bool(tight), unknown and not tight),
            "required_mm": clearance_mm,
            "violations": tight[:MAX_REPORTED],
            "violation_count": len(tight),
            "budget_exceeded": budget_exceeded,
        }
    return {"interference": report, "clearance": clearance}


#: How far a solve positions each non-suppressed instance in its assembly frame (:func:`mate_check`).
POSITIONING = ("fully_positioned", "locally_constrained", "under_constrained", "auto_placed", "unplaced", "unknown")
MESSAGE_ITEMS = 5  # instances / motions a warning's message names; its lists hold up to MAX_REPORTED


def _positioning(info: dict[str, Any]) -> str:
    """The :data:`POSITIONING` bucket of one solved instance. Its local DOF holds every other instance; ``grounded`` is
    the solver's own report that it is positioned in the frame (:func:`app.cad.mates.grounded`, a free turn held);
    ``joint_dof`` counts its motions with every free instance moving together. A ``constrained`` instance that is not
    grounded moves with its group (locally constrained); a grounded one whose group can still turn is under-constrained,
    as a single instance with a free turn is. One in a stored solve without the flag — or, grounded, without
    ``joint_dof`` (solved before it was recorded) — is ``unknown``."""
    status, grounded, joint = info.get("status"), info.get("grounded"), info.get("joint_dof")
    if status in ("auto_placed", "unplaced"):
        return str(status)
    if status in ("under_constrained", "floating"):
        return "under_constrained"
    if status == "fixed":
        return "fully_positioned"
    if status == "constrained" and grounded is False:
        return "locally_constrained"
    if status == "constrained" and grounded is True and isinstance(joint, int):
        return "fully_positioned" if joint == 0 else "under_constrained"
    return "unknown"


def _loose_groups(loose: set[str], mates: dict[str, Any], ends: dict[str, tuple[str | None, str | None]] | None) -> list[list[str]]:
    """``loose`` instances joined by the applied mates between them (one group when the mate ends are not given)."""
    if ends is None:
        return [sorted(loose)] if loose else []
    edges = [(a, b) for mid, (a, b) in ends.items()
             if a in loose and b in loose and (mates.get(mid) or {}).get("status") in ("solved", "redundant")]
    groups = [sorted(g) for g in relation_groups(edges)]
    grouped = {k for g in groups for k in g}
    return sorted(groups + [[k] for k in loose - grouped])


def _named(ids: list[str]) -> str:
    more = len(ids) - MESSAGE_ITEMS
    return ", ".join(ids[:MESSAGE_ITEMS]) + (f" and {more} more" if more > 0 else "")


def _moves(free: list[dict[str, Any]]) -> str:
    more = len(free) - MESSAGE_ITEMS
    return "; ".join(f"{f['instance']} {f.get('motion')} {'about' if f.get('motion') == 'rotate' else 'along'} {f.get('axis')}"
                     for f in free[:MESSAGE_ITEMS]) + (f"; {more} more" if more > 0 else "")


def _group_warning(code: str, group: list[str], instances: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], bool]:
    """A ``not_positioned`` / ``turns_with_group`` warning of one group and whether its lists were capped: ``free`` the
    local free motions (every other instance held), ``joint_free`` the motions with the group (absent from solves stored
    before they were recorded); at most MAX_REPORTED of each, ``instance_count``, ``free_count`` and ``joint_free_count``
    count them all."""
    free = [{"instance": k, **f} for k in group for f in instances[k].get("free") or []]
    joint = [{"instance": k, **f} for k in group for f in instances[k].get("joint_free") or []]
    together = f"; with the group: {_moves(joint)}" if joint else ""
    if code == "not_positioned":
        message = (f"{_named(group)}: mated but not positioned in the assembly frame; {'the group' if len(group) > 1 else 'it'} can "
                   f"still move as a whole (local free motions: {_moves(free) or 'none, each is held by the others'}{together})")
    else:
        turns = "the group can still turn as a whole" if len(group) > 1 else "it can still turn with the instances mated to it"
        message = f"{_named(group)}: positioned, but {turns} (local free motions: {_moves(free) or 'none, each is held by the others'}{together})"
    capped = max(len(group), len(free), len(joint)) > MAX_REPORTED
    return {"code": code, "instances": group[:MAX_REPORTED], "instance_count": len(group), "free": free[:MAX_REPORTED],
            "free_count": len(free), "joint_free": joint[:MAX_REPORTED], "joint_free_count": len(joint), "message": message}, capped


def mate_check(solve: dict[str, Any], ends: dict[str, tuple[str | None, str | None]] | None = None) -> dict[str, Any]:
    """Mate residual / solve check from a stored solve result.

    The status is about the mates: a conflicting / broken / invalid / dropped mate, an unplaced instance or no
    convergence fails it. ``positioning`` says how far the solve positions the instances in the assembly frame
    (:data:`POSITIONING`; ``complete`` only when every one is fully positioned, None when an unknown one leaves it
    open): no local freedom with the others held does not position an instance whose group can still move, slide or
    turn. What keeps it incomplete is reported as ``warnings``, not as a failure: per group of mated instances (joined by
    the applied mates among them, ``ends``: mate id → its two instances; one group when not given) ``not_positioned``
    (the mates do not position them) and ``turns_with_group`` (positioned, no local freedom, but the group still turns),
    with their local and group motions; ``auto_placed`` (a Turbo display arrangement, no installed position) and
    ``positioning_unknown``; the under-constrained instances are listed as before. As in :func:`interference`, the
    warnings are capped at MAX_REPORTED (``warning_count`` and each warning's ``instance_count`` / ``free_count`` /
    ``joint_free_count`` are not; ``findings_truncated``). The ids of each positioning bucket are listed whole (AC19: a
    person approves the freedoms one by one, so a capped list could never be closed)."""
    mates = solve.get("mates") or {}
    bad = {k: v for k, v in mates.items() if v.get("status") in ("conflict", "broken", "invalid", "dropped")}
    under = {k: v for k, v in (solve.get("instances") or {}).items() if v.get("status") in ("under_constrained", "floating")}
    unplaced = {k: v for k, v in (solve.get("instances") or {}).items() if v.get("status") == "unplaced"}
    failed = bool(bad) or bool(unplaced) or solve.get("converged") is False
    instances = {k: v for k, v in (solve.get("instances") or {}).items() if v.get("status") != "suppressed"}
    buckets: dict[str, list[str]] = {k: [] for k in POSITIONING}
    for iid in sorted(instances):
        buckets[_positioning(instances[iid])].append(iid)
    loose = {k for k, v in instances.items() if v.get("status") in ("constrained", "under_constrained") and v.get("grounded") is False}
    turning = {k for k in buckets["under_constrained"] if instances[k].get("status") == "constrained"}  # held locally, turns with its group
    grouped = [_group_warning("not_positioned", g, instances) for g in _loose_groups(loose, mates, ends)]
    grouped += [_group_warning("turns_with_group", g, instances) for g in _loose_groups(turning, mates, ends)]
    warnings = [w for w, _ in grouped]
    for code, bucket, message in (
            ("auto_placed", "auto_placed", "arranged for display by rule (Turbo): a layout preview, not an installed position"),
            ("positioning_unknown", "unknown", "the stored solve does not record whether these are fully positioned in the assembly frame "
                                               "(solved before it was recorded)")):
        if buckets[bucket]:
            warnings.append({"code": code, "instances": buckets[bucket][:MAX_REPORTED], "instance_count": len(buckets[bucket]),
                             "message": message})
    incomplete = any(buckets[k] for k in POSITIONING if k not in ("fully_positioned", "unknown"))
    return {
        "check": "assembly.mate_residual",
        "status": "failed" if failed else "passed",
        "mates": len(mates),
        "problems": [{"mate_id": k, **v} for k, v in bad.items()],
        "unplaced": sorted(unplaced),
        "under_constrained": [{"instance": k, "dof": v.get("dof"), "status": v.get("status"), "free": v.get("free", []),
                               "grounded": v.get("grounded")} for k, v in under.items()],
        "positioning": {"complete": False if incomplete else (None if buckets["unknown"] else True),
                        "counts": {k: len(v) for k, v in buckets.items()}, **buckets},
        "warnings": warnings[:MAX_REPORTED],
        "warning_count": len(warnings),
        "findings_truncated": len(warnings) > MAX_REPORTED or any(capped for _, capped in grouped),
        "max_residual": solve.get("max_residual") or {},
        "tolerances": {"position_mm": 1e-5, "angle_rad": 1e-6},
    }


def bom_check(bom: dict[str, Any], leaf_paths: list[tuple[str, ...]]) -> dict[str, Any]:
    """BOM / item consistency against the expanded instance tree."""
    problems: list[dict[str, Any]] = []
    flat = bom.get("flattened") or []
    hier = bom.get("hierarchical") or []
    total = sum(int(line["total_quantity"]) for line in flat)
    if total != len(leaf_paths):
        problems.append({"code": "leaf_count_mismatch", "message": f"flattened BOM totals {total}, the tree has {len(leaf_paths)} leaves"})
    covered = Counter(tuple(p) for line in flat for p in line.get("instance_paths") or [])
    if covered != Counter(leaf_paths):
        problems.append({"code": "instance_coverage", "message": "flattened BOM lines do not cover every placed leaf exactly once"})
    for line in flat:
        if int(line["quantity"]) != len(line.get("instance_paths") or []):
            problems.append({"code": "quantity_mismatch", "item": line["item"], "message": "quantity differs from its instance paths"})
    items = [line["item"] for line in flat]
    if len(set(items)) != len(items):
        problems.append({"code": "duplicate_item", "message": "flattened item numbers repeat"})
    if bom.get("item_basis") == "spec_target":  # a partial spec build keeps the target's numbers (gaps = missing items)
        if not all(i.isdigit() for i in items) or [int(i) for i in items] != sorted({int(i) for i in items}):
            problems.append({"code": "item_sequence", "message": "flattened item numbers are not increasing target numbers"})
    elif items != [str(i + 1) for i in range(len(items))]:
        problems.append({"code": "item_sequence", "message": "flattened item numbers are not 1..n"})
    hitems = [line["item"] for line in hier]
    if len(set(hitems)) != len(hitems):
        problems.append({"code": "duplicate_item", "message": "hierarchical item numbers repeat"})
    keys = [line["def_key"] for line in flat]
    if len(set(keys)) != len(keys):
        problems.append({"code": "duplicate_definition", "message": "a part definition has more than one flattened line"})
    return {"check": "assembly.bom", "status": "failed" if problems else "passed", "problems": problems,
            "flattened_lines": len(flat), "hierarchical_lines": len(hier), "leaf_instances": len(leaf_paths)}


def spec_check(spec: dict[str, Any], actual: dict[str, Any]) -> dict[str, Any]:
    """Missing / extra / quantity against an engineering spec (W0 §5 content).

    ``actual`` = {"instances": [{"instance_id", "spec_key", "definition_spec_key", "parent_spec_key"}],
    "definitions": {spec definition key: definition key}}. Instances are matched by their spec key;
    quantities per (parent, definition) are compared as well."""
    problems: list[dict[str, Any]] = []
    want = {i["key"]: i for i in spec.get("instances") or [] if i.get("key")}
    have = {i["spec_key"]: i for i in actual.get("instances") or [] if i.get("spec_key")}
    for key, inst in want.items():
        if key not in have:
            problems.append({"code": "missing_instance", "subject": key, "definition": inst.get("definition"),
                             "message": f"spec instance {key} ({inst.get('definition')}) is not in the assembly"})
    extra = [i for i in actual.get("instances") or [] if not i.get("spec_key") or i["spec_key"] not in want]
    for inst in extra:
        problems.append({"code": "extra_instance", "subject": inst.get("instance_id"),
                         "message": f"instance {inst.get('instance_id')} is not in the spec"})
    for key, inst in want.items():
        got = have.get(key)
        if got is not None and inst.get("definition") and got.get("definition_spec_key") not in (None, inst.get("definition")):
            problems.append({"code": "wrong_definition", "subject": key,
                             "message": f"{key} uses {got.get('definition_spec_key')}, the spec says {inst.get('definition')}"})
    want_q = Counter((i.get("parent") or spec.get("root"), i.get("definition")) for i in want.values())  # null parent = root
    have_q = Counter((i.get("parent_spec_key"), i.get("definition_spec_key")) for i in have.values() if i.get("spec_key") in want)
    for (parent, definition), n in want_q.items():
        if have_q.get((parent, definition), 0) != n:
            problems.append({"code": "quantity_mismatch", "subject": f"{parent}/{definition}", "expected": n,
                             "actual": have_q.get((parent, definition), 0),
                             "message": f"{definition} under {parent}: expected {n}, found {have_q.get((parent, definition), 0)}"})
    defs = {d["key"] for d in spec.get("definitions") or [] if d.get("key")}
    unbound = sorted(defs - set((actual.get("definitions") or {}).keys()) - {spec.get("root")})
    for key in unbound:
        problems.append({"code": "unbound_definition", "subject": key, "message": f"spec definition {key} has no built definition"})
    return {"check": "assembly.spec", "status": "failed" if problems else "passed", "problems": problems,
            "expected_instances": len(want), "matched_instances": len(set(want) & set(have))}


def aggregate(records: dict[str, dict[str, Any] | None], required: list[str]) -> str:
    """One check_status over the required business checks: failed > unknown > pending > passed (``skipped_turbo``
    only when every record is a skip a Turbo revision made before 2026-10-23)."""
    statuses = []
    for name in required:
        rec = records.get(name)
        statuses.append(rec.get("status") if rec else "pending")
    if not statuses:
        return "not_requested"
    if all(s == "skipped_turbo" for s in statuses):
        return "skipped_turbo"
    if "failed" in statuses:
        return "failed"
    if "unknown" in statuses or "incomplete" in statuses:  # incomplete: a measurement cut short (no verdict)
        return "unknown"
    if any(s not in ("passed",) for s in statuses):
        return "pending"
    return "passed"
