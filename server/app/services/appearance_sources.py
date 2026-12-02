"""Source colors of imported STEP files (task 10-27-automatic-coloring LIFE-06, ST22–24; development brief §4 "导入带色STEP").

The colors an imported file carries are the person's source data. They become the imported geometry's first appearance
version (intent ``import``) as ``source`` assignments: a part's body color as ``definition-body``, each colored source
face group as ``definition-face`` on its region ``src:<k>`` of the build's face map, and a color an assembly file sets
on a component as ``occurrence-body`` of that instance in the assembly layer. The automatic setting never removes them:
with automatic coloring off they are all there is (a file without colors gets no appearance); with it on, the automatic
layer fills what they leave uncovered (a part body without a source color — every part of a file without colors), in
the same version: the setting decides, not whether the file happens to carry a color. A manual import is a new root
and reads the project's setting now (DEC11); an import inside a run follows the run's frozen snapshot (DEC02: a legacy
run never colors automatically). While the appearance capability is rolled back (feature ``appearance`` off) an import
stores no appearance at all: the source file, its colors included, stays the import's original.
What the file colors in a way this profile cannot hold — a face group that matches no face of the build, faces whose
group was lost, a build without a face map, an alpha that two groups of one color disagree on — is listed as a
diagnostic in the version's provenance and the import summary, never dropped silently.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy.orm import Session

from ..appearance import contract as C
from ..appearance import resolve as R
from ..models import AppearanceRevision, AssemblyRevision, ModelRevision, NodeRun, WorkflowRun
from . import appearance as A
from . import auto_color
from . import feature_flags as features


def auto_allowed(db: Session, project_id: uuid.UUID, node_run_id: uuid.UUID | None) -> tuple[bool, dict[str, Any] | None]:
    """Whether an import may add automatic colors, and the snapshot that decides it: a run's frozen snapshot when the
    import runs inside one (none: legacy, never), else the project's setting now (a manual import is a new root)."""
    if node_run_id is not None:
        node = db.get(NodeRun, node_run_id)
        snapshot = auto_color.run_snapshot(db.get(WorkflowRun, node.run_id) if node is not None else None)
    else:
        snapshot = auto_color.freeze_snapshot(db, project_id)
    return auto_color.snapshot_allows_auto(snapshot), snapshot


def _source(target: C.Target, color: Mapping[str, Any], intent_id: str, evidence: str) -> C.Assignment:
    return C.Assignment(target=target, source="source", srgb=color["srgb"], alpha=color.get("alpha"), intent_id=intent_id,
                        evidence=evidence)


def part_sources(rev: ModelRevision, colors: Mapping[str, Any] | None, *, evidence: str
                 ) -> tuple[list[C.Assignment], list[dict[str, Any]]]:
    """The source assignments of a part revision built from an imported STEP (``colors``: the build's
    ``source_colors``) and the diagnostics of what they cannot hold."""
    if not colors:
        return [], []
    intent_id = f"import:{evidence[:16]}"
    items: list[C.Assignment] = []
    diagnostics: list[dict[str, Any]] = []
    if colors.get("body"):
        items.append(_source(C.Target(scope="definition-body", part_id=rev.part_id), colors["body"], intent_id, evidence))
    regions = R.regions(rev.face_regions)
    for group in colors.get("groups") or []:
        region = f"src:{group['index']}"
        if regions is None or region not in regions:
            diagnostics.append({"code": "source_group_unbound", "region": region, "srgb": group["srgb"], "faces": group.get("faces"),
                                "detail": "the build has no face map" if regions is None else "no face of the build matches this group"})
            continue
        items.append(_source(C.Target(scope="definition-face", part_id=rev.part_id, region=region), group, intent_id, evidence))
    if colors.get("unmatched_faces"):
        diagnostics.append({"code": "source_faces_unmatched", "faces": colors["unmatched_faces"],
                            "detail": "colored source faces that match no face of the imported solid keep no color"})
    diagnostics += list(colors.get("diagnostics") or [])
    return items, diagnostics


def with_source_alpha(colors: Mapping[str, Any] | None, body: Any, faces: Iterable[Any]) -> dict[str, Any] | None:
    """A build's ``source_colors`` read from a file written without alpha (an assembly leaf rewritten for the kernel:
    STEP colors are written as RGB only) with the alpha of the original file: the body's (``body``: its Color), and each
    group's when every original colored face of that color (``faces``: FaceColors) has one alpha; else a diagnostic."""
    if not colors:
        return None
    out: dict[str, Any] = {**colors, "groups": [dict(g) for g in colors.get("groups") or []],
                           "diagnostics": list(colors.get("diagnostics") or [])}
    if out.get("body") and body is not None:
        out["body"] = {**out["body"], "alpha": body.alpha}
    alphas: dict[str, set[float | None]] = {}
    for fc in faces:
        alphas.setdefault(fc.color.srgb, set()).add(fc.color.alpha)
    for g in out["groups"]:
        seen = alphas.get(g["srgb"], {None})
        if len(seen) == 1:
            g["alpha"] = next(iter(seen))
        else:
            out["diagnostics"].append({"code": "source_alpha_ambiguous", "srgb": g["srgb"],
                                       "detail": "faces of this color have different opacities in the file; none is kept"})
    return out


def _save(db: Session, geom: A.Geometry, items: list[C.Assignment], *, user_id: uuid.UUID | None, evidence: str,
          auto_on: bool, snapshot: dict[str, Any] | None, diagnostics: list[dict[str, Any]]) -> AppearanceRevision | None:
    if not features.enabled("appearance"):  # rolled back: the file keeps its colors, the import stores no appearance
        return None
    intent = {"op": "import", "source": "source", "auto": auto_on}
    return A.save(db, geom, items, expected_seq=0, intent=intent, user_id=user_id, settings_snapshot=snapshot,
                  provenance={"source_sha256": evidence, "diagnostics": diagnostics})


def save_part(db: Session, rev: ModelRevision, colors: Mapping[str, Any] | None, *, user_id: uuid.UUID | None, evidence: str,
              auto_on: bool, snapshot: dict[str, Any] | None) -> tuple[AppearanceRevision | None, list[dict[str, Any]]]:
    """A part import's first appearance: its source colors and, when automatic coloring is on, the automatic layer
    wherever no source color covers it (the automatic layer lives on parts, also inside an assembly). Returns
    the version (None for a file without colors while it is off) and the colors that could not be bound; those are
    also recorded on the revision (``checks.appearance_import``), so they are reported even when nothing was stored."""
    items, diagnostics = part_sources(rev, colors, evidence=evidence)
    geom = A.part_geometry(db, rev)
    if auto_on:
        items = R.auto(items, A.auto_proposals(geom), geom.index)
    if diagnostics:
        rev.checks = {**(rev.checks or {}), "appearance_import": {"source_sha256": evidence, "diagnostics": diagnostics}}
    row = _save(db, geom, items, user_id=user_id, evidence=evidence, auto_on=auto_on, snapshot=snapshot,
                diagnostics=diagnostics)
    return row, diagnostics


def save_assembly(db: Session, rev: AssemblyRevision, occurrences: Mapping[str, Any], *, user_id: uuid.UUID | None,
                  evidence: str, snapshot: dict[str, Any] | None) -> AppearanceRevision | None:
    """An imported assembly revision's first appearance: each component color of the file (``occurrences``: path →
    ``{srgb, alpha}``) as an occurrence-body source assignment. The automatic layer is on the leaf parts (save_part)."""
    geom = A.assembly_geometry(db, rev)
    intent_id = f"import:{evidence[:16]}"
    items = [_source(C.Target(scope="occurrence-body", path=p), c, intent_id, evidence) for p, c in sorted(occurrences.items())]
    return _save(db, geom, items, user_id=user_id, evidence=evidence, auto_on=False, snapshot=snapshot, diagnostics=[])
