"""Appearance resolution and edit operations (design §3), pure Python.

Resolution answers "which color does this body / face of this part or occurrence show" from one or two layers of
assignments: the part revision's own appearance (layer ``part``) and, inside an assembly, the assembly revision's
appearance (layer ``assembly``). Among the resolved assignments covering an atom the winner maximizes
``(source rank, scope rank, specificity, layer)``; an assembly-layer ``replace`` masks the part layer on what it covers.
Unresolved assignments (stale, missing, ambiguous, unsupported) never paint and are reported as diagnostics.

Targets bind to what a geometry draws (:class:`GeometryIndex`): a part revision itself, or each leaf occurrence of an
assembly with the face regions of the revision drawn there. A face region binds where its part's revisions have it and
paints on each drawn revision that has it, so two revisions of one part never hide each other's regions.

Edit operations return the next complete assignment list; binding states are recomputed against the geometry the new
revision belongs to (:func:`rebind`) and new targets must resolve (:func:`require_resolved`).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from .contract import (
    AUTOMATIC_SOURCES,
    MAP_VERSION,
    SCOPE_RANK,
    SOURCE_RANK,
    AppearanceError,
    Assignment,
    Binding,
    Target,
)

LAYER_RANK = {"part": 1, "assembly": 2}
Regions = dict[str, list[int]]


def regions(face_map: dict[str, Any] | None) -> Regions | None:
    """Region id → face ids of one build's face map (``model_revisions.face_regions``); None when the build has no map."""
    if not face_map or face_map.get("map") != MAP_VERSION:
        return None
    out: dict[str, list[int]] = defaultdict(list)
    for i, f in enumerate(face_map.get("faces") or []):
        if origin := f.get("origin"):
            out[f"op:{origin}"].append(i)
            if datum := f.get("datum"):
                out[f"op:{origin}.{datum}"].append(i)
        if f.get("source") is not None:
            out[f"src:{f['source']}"].append(i)
    return dict(out)


@dataclass(frozen=True)
class PartAtoms:
    """One thing that is drawn: a part revision (``path`` None) or one assembly leaf occurrence of it, with the face
    regions of that revision (None: a build without a face map)."""

    part_id: uuid.UUID
    regions: Regions | None
    path: str | None = None


def _within(path: str | None, outer: str) -> bool:
    return path is not None and (path == outer or path.startswith(f"{outer}/"))


def touches(t: Target, atoms: PartAtoms) -> bool:
    """Whether ``t`` is aimed at this drawn thing: its part (when it names one) and, for an occurrence target, a leaf at
    or under its path. Which faces it then covers is the region's business."""
    return (t.part_id is None or t.part_id == atoms.part_id) and (t.path is None or _within(atoms.path, t.path))


@dataclass
class GeometryIndex:
    """What a revision's targets can bind to: everything it draws (a part revision: itself; an assembly: its leaf
    occurrences, each with the face regions of the revision drawn there)."""

    drawn: list[PartAtoms]

    @cached_property
    def parts(self) -> tuple[uuid.UUID, ...]:
        return tuple(dict.fromkeys(d.part_id for d in self.drawn))

    def parts_under(self, path: str) -> set[uuid.UUID]:
        return {d.part_id for d in self.drawn if _within(d.path, path)}


def binding_of(t: Target, index: GeometryIndex) -> tuple[str, str | None]:
    if t.scope == "product-default":
        return "resolved", None
    hits = [d for d in index.drawn if touches(t, d)]
    if not hits:
        if t.path is not None and (held := index.parts_under(t.path)):  # an occurrence face whose path shows another part
            return "stale", f"occurrence {t.path} now holds part {', '.join(sorted(map(str, held)))}, not {t.part_id}"
        return "missing", f"occurrence {t.path} is not in this geometry" if t.path else f"part {t.part_id} is not in this geometry"
    if t.region is None:
        return "resolved", None
    maps = [d.regions for d in hits if d.regions is not None]
    if not maps:
        return "unsupported", "this geometry has no face region map"
    if not any(t.region in m for m in maps):
        return "stale", f"region {t.region} is not in this geometry"
    return "resolved", None


def rebind(items: Iterable[Assignment], index: GeometryIndex, fingerprint: str) -> list[Assignment]:
    """Recompute every binding state against ``index``; never moves a target to another part, path or region."""
    out = []
    for a in items:
        state, detail = binding_of(a.target, index)
        out.append(a.model_copy(update={"binding": Binding(state=state, geometry=fingerprint, detail=detail)}))
    return out


_STATE_ERROR = {"missing": "appearance_target_missing", "stale": "appearance_target_stale",
                "ambiguous": "appearance_target_ambiguous", "unsupported": "color_scope_not_supported"}


def require_resolved(items: Iterable[Assignment]) -> None:
    for a in items:
        if a.binding.state != "resolved":
            raise AppearanceError(_STATE_ERROR[a.binding.state], a.binding.detail or a.binding.state,
                                  target=a.target.model_dump(mode="json", exclude_none=True))


# ─── edit operations ──────────────────────────────────────────────────────────────────────────────────────────────


def covered_by(inner: Target, outer: Target, index: GeometryIndex) -> bool:
    """Whether everything ``inner`` names lies inside ``outer`` (used by ``replace`` to clear finer manual colors): on
    every drawn thing ``inner`` paints, ``outer`` covers the body or faces holding ``inner``'s faces (face sets of the
    face map, so a ``src:`` group inside an op's faces is covered by that op). A target that paints nothing here (stale,
    missing, no face map) is judged by its names alone."""
    if outer.scope == "product-default":
        return True
    if outer.path is not None and inner.path is None:  # a definition color also names the part itself
        return False
    painted = [d for d in index.drawn if touches(inner, d) and (inner.region is None or inner.region in (d.regions or {}))]
    if not painted:
        named = outer.region is None or (inner.region is not None and (inner.region == outer.region
                                                                       or inner.region.startswith(f"{outer.region}.")))
        return named and outer.part_id in (None, inner.part_id) and (outer.path is None or _within(inner.path, outer.path))

    def inside(d: PartAtoms) -> bool:
        if not touches(outer, d):
            return False
        if outer.region is None:
            return True
        regs = d.regions or {}
        return inner.region is not None and set(regs[inner.region]) <= set(regs.get(outer.region, ()))

    return all(inside(d) for d in painted)


def assign(current: list[Assignment], new: list[Assignment], mode: str, index: GeometryIndex) -> list[Assignment]:
    """Apply explicit (manual) assignments. ``merge`` keeps finer manual colors; ``replace`` clears the manual colors it
    covers, so "everything red, details included" really leaves every target red. The mask of a replaced target belongs
    to the target: assigning it again in merge mode keeps ``merge_mode`` replace, so the details it cleared stay away."""
    keys = {a.key for a in new}
    masked = {a.target.key for a in current if a.source == "manual" and a.merge_mode == "replace"}
    kept = [a for a in current if a.key not in keys and not (
        mode == "replace" and a.source == "manual" and any(covered_by(a.target, n.target, index) for n in new))]
    return kept + [a.model_copy(update={"merge_mode": "replace" if mode == "replace" or a.target.key in masked else "merge"})
                   for a in new]


def colored_by_person(current: list[Assignment], target: Target, index: GeometryIndex) -> bool:
    """A resolved source or manual color already covers ``target`` (a body; a face region inside a person's body or
    face color), so the automatic layer must not add one under it."""
    return any(a.source in ("manual", "source") and a.binding.state == "resolved" and covered_by(target, a.target, index)
               for a in current)


def auto(current: list[Assignment], proposals: list[Assignment], index: GeometryIndex) -> list[Assignment]:
    """Replace the automatic layer; proposals only fill targets no source/manual color covers yet."""
    kept = [a for a in current if a.source not in AUTOMATIC_SOURCES]
    return kept + [p for p in proposals if not colored_by_person(kept, p.target, index)]


def clear_auto(current: list[Assignment]) -> list[Assignment]:
    return [a for a in current if a.source not in AUTOMATIC_SOURCES]


# ─── resolution ───────────────────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Layer:
    name: str
    assignments: list[Assignment]


def _color(a: Assignment, layer: str, index: int) -> dict[str, Any]:
    return {"srgb": a.srgb, "alpha": a.alpha, "source": a.source, "scope": a.target.scope, "role": a.role,
            "layer": layer, "index": index}


def resolve_part(layers: list[Layer], atoms: PartAtoms) -> dict[str, Any]:
    """``{body, faces: [{face_ids, color}], diagnostics}`` for one drawn part; faces list only overrides of the body.
    ``diagnostics`` are the assignments aimed at this part that do not paint it: unresolved ones, and face colors whose
    region the revision drawn here does not have."""
    body: list[tuple[tuple, dict]] = []
    per_face: dict[int, list[tuple[tuple, dict]]] = defaultdict(list)
    masks_body = False
    masked_faces: set[int] = set()
    diagnostics: list[dict[str, Any]] = []
    for layer in layers:
        for i, a in enumerate(layer.assignments):
            region = a.target.region
            if not touches(a.target, atoms):
                continue
            if a.binding.state != "resolved":
                diagnostics.append(_diag(a, layer.name, i))
                continue
            if region is not None and region not in (atoms.regions or {}):
                absent = ("stale", f"region {region} is not in this revision") if atoms.regions is not None else \
                    ("unsupported", "this revision has no face region map")
                diagnostics.append(_diag(a, layer.name, i, *absent))
                continue
            rank = (SOURCE_RANK[a.source], SCOPE_RANK[a.target.scope], a.target.specificity, LAYER_RANK[layer.name],
                    a.target.key)
            entry = (rank, _color(a, layer.name, i))
            masking = layer.name == "assembly" and a.merge_mode == "replace" and a.source == "manual"
            if region is None:
                body.append(entry)
                masks_body |= masking
            else:
                for f in atoms.regions[region]:  # type: ignore[index]
                    per_face[f].append(entry)
                    if masking:
                        masked_faces.add(f)

    def keep(entries: list[tuple[tuple, dict]], masked: bool) -> list[tuple[tuple, dict]]:
        return [e for e in entries if not (masked and e[1]["layer"] == "part")]

    body_live = keep(body, masks_body)
    body_win = max(body_live, key=lambda e: e[0]) if body_live else None
    groups: dict[tuple, tuple[dict, list[int]]] = {}
    for f in sorted(per_face):
        live = keep(body, masks_body or f in masked_faces) + keep(per_face[f], masks_body or f in masked_faces)
        win = max(live, key=lambda e: e[0])
        if body_win is not None and win[1] == body_win[1]:
            continue
        ident = (win[1]["layer"], win[1]["index"])
        groups.setdefault(ident, (win[1], []))[1].append(f)
    faces = [{"face_ids": ids, "color": color} for color, ids in groups.values()]
    return {"body": body_win[1] if body_win else None, "faces": faces, "diagnostics": diagnostics}


def unresolved(layer: Layer) -> list[dict[str, Any]]:
    """Every assignment of ``layer`` that does not bind, wherever it was aimed (design §3: reported, never painted)."""
    return [_diag(a, layer.name, i) for i, a in enumerate(layer.assignments) if a.binding.state != "resolved"]


def _diag(a: Assignment, layer: str, index: int, state: str | None = None, detail: str | None = None) -> dict[str, Any]:
    state = state or a.binding.state
    return {"code": _STATE_ERROR[state], "state": state, "target": a.target.model_dump(mode="json", exclude_none=True),
            "detail": detail or a.binding.detail, "layer": layer, "index": index}
