"""The surface capability profile ``sf-s1/1`` (task 10-27-surface-modeling design §0): what curves, lofts, space sweeps,
shells and surface checks this build supports, with their limits.

The limits are the code's own constants (curves / sketch / this module), so the profile the API serves, the AI guidance
and the web editor's ranges can never drift from what the validators accept. Space-sweep and check limits live here;
curve and loft limits stay with their code.

The ``SURFACE_*`` tables name the S1 constructs themselves (design §1): what the ``surface`` deployment flag guards on
every save (:func:`surface_constructs`) and what the AI schemas leave out while it is off (:func:`hide_constructs`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .curves import BEZIER_DEGREES, BSPLINE_DEGREES, BSPLINE_MAX_POLES, BSPLINE_MIN_POLES
from .sketch import CLOSE_SNAP, LOFT_MAX_SECTIONS, LOFT_MIN_SECTIONS, TANGENT_TOL_DEG

PROFILE_VERSION = "sf-s1/1"

#: Space sweep: path segments, frame laws, and how close the fixed direction may come to the path tangent.
SPACE_PATH_MAX_SEGMENTS = 16
SPACE_FRAMES = ("parallel", "fixed")
FIXED_MIN_ANGLE_DEG = 5.0
SPACE_TWIST_MAX_DEG = 3600.0
#: Surface checks: default continuity tolerances, thin-patch detection scale, station tolerance, and the budget after
#: which a check reports unknown (never a pass).
G0_GAP_MM = 0.02
G1_ANGLE_DEG = 1.0
DETECT_MM = 2.0
STATION_TOL_MM = 0.05
CHECK_BUDGET_S = 60.0
CHECK_MAX_SAMPLES = 400_000

#: The S1 constructs: curve segment kinds (anywhere in a spec or requirement), whole op types / requirement kinds, and
#: the fields S1 added to older ones (a field counts while it holds a value: omitted, null or empty is the old behavior).
SURFACE_SEGMENT_KINDS = ("bezier", "bspline")
SURFACE_OP_TYPES = ("space_sweep",)
SURFACE_REQUIREMENT_KINDS = ("space_sweep", "wall")
SURFACE_OP_FIELDS: dict[str, tuple[str, ...]] = {"loft": ("pairing",), "shell": ("face_thickness",)}
SURFACE_REQUIREMENT_FIELDS: dict[str, tuple[str, ...]] = {"loft": ("pairing", "stations", "continuity"), "envelope": ("max",)}


def profile(enabled: bool = True) -> dict[str, Any]:
    """The profile document (``GET /api/v1/capabilities/surface``); ``enabled``: the ``surface`` deployment flag."""
    return {
        "version": PROFILE_VERSION,
        "enabled": enabled,
        "curves": {
            "bezier": {"degrees": list(BEZIER_DEGREES), "points": "degree + 1"},
            "bspline": {"degrees": list(BSPLINE_DEGREES), "points": [BSPLINE_MIN_POLES, BSPLINE_MAX_POLES],
                        "knots": "explicit, clamped, non-decreasing, interior multiplicity at most the degree"},
            "rational": False, "periodic": False, "interpolated": False, "closure_mm": CLOSE_SNAP,
        },
        "loft": {"sections": [LOFT_MIN_SECTIONS, LOFT_MAX_SECTIONS], "pairing": ["auto", "ordered"], "guides": False,
                 "stations": True, "continuity": ["G0", "G1"], "interpolation": ["native", "bounded_c1"],
                 "bounded_c1": {"ordinary_solids": True, "ordered_correspondence": "intrinsic",
                                "parallel_cooriented_frames": True, "same_x_dir": True, "ruled": False,
                                "matching_topology_degrees_spans_weights": True, "transverse_law": "3*t^2-2*t^3",
                                "bounds_frame": "common loft frame; measure world-axis envelope independently",
                                "g2": False, "self_intersection_guaranteed_absent": False}},
        "space_sweep": {"segments": [1, SPACE_PATH_MAX_SEGMENTS], "segment_kinds": ["line", "bezier", "bspline"],
                        "frames": list(SPACE_FRAMES), "twist": True, "twist_max_deg": SPACE_TWIST_MAX_DEG,
                        "tangent_tol_deg": TANGENT_TOL_DEG,
                        "fixed_min_angle_deg": FIXED_MIN_ANGLE_DEG},
        "shell": {"face_thickness": True},
        "checks": {"g0_mm": G0_GAP_MM, "g1_deg": G1_ANGLE_DEG, "detect_mm": DETECT_MM, "station_tol_mm": STATION_TOL_MM,
                   "budget_s": CHECK_BUDGET_S, "max_samples": CHECK_MAX_SAMPLES},
        "export": {"protocols": ["AP203", "AP214"], "exact": True},
        "s2_patches": False,
    }


def surface_constructs(spec: Mapping[str, Any] | None, requirements: Any = None) -> list[str]:
    """The S1 constructs a spec (``{"base", "ops"}``) and a requirement list use, read from their JSON data (stored,
    posted or dumped), sorted: ``bezier`` / ``bspline`` (a curve segment anywhere), ``space_sweep`` / ``wall`` (an op
    type or requirement kind) and ``<type or kind>.<field>`` for an S1 field with a value (``loft.pairing``,
    ``loft.stations``, ``loft.continuity``, ``shell.face_thickness``). A plain walk, independent of whether the data
    validates or which op models this build has."""
    found: set[str] = set()

    def item(data: Any, tag: str, names: tuple[str, ...], fields: dict[str, tuple[str, ...]]) -> None:
        name = data.get(tag) if isinstance(data, Mapping) else None
        if not isinstance(name, str):
            return
        if name in names:
            found.add(name)
        found.update(f"{name}.{field}" for field in fields.get(name, ()) if data.get(field)
                     and not (name == "loft" and field == "pairing" and data.get("interpolation") == "bounded_c1"))

    def curves(node: Any) -> None:
        if isinstance(node, Mapping):
            if node.get("kind") in SURFACE_SEGMENT_KINDS:
                found.add(node["kind"])
            for value in node.values():
                curves(value)
        elif isinstance(node, list):
            for value in node:
                curves(value)

    ops = spec.get("ops") if isinstance(spec, Mapping) else None
    ops, reqs = (ops if isinstance(ops, list) else []), (requirements if isinstance(requirements, list) else [])
    for op in ops:
        item(op, "type", SURFACE_OP_TYPES, SURFACE_OP_FIELDS)
    for req in reqs:
        item(req, "kind", SURFACE_REQUIREMENT_KINDS, SURFACE_REQUIREMENT_FIELDS)
    curves([ops, reqs])
    return sorted(found)


def _refs(node: Any) -> set[str]:
    if isinstance(node, Mapping):
        ref = node.get("$ref")
        own = {ref.removeprefix("#/$defs/")} if isinstance(ref, str) and ref.startswith("#/$defs/") else set()
        return own.union(*(_refs(value) for value in node.values()))
    if isinstance(node, list):
        return set().union(*(_refs(value) for value in node))
    return set()


def hide_constructs(schema: dict[str, Any]) -> dict[str, Any]:
    """``schema`` (a JSON schema with ``$defs``, as pydantic writes it) without the S1 constructs: what an AI reply schema
    offers while the ``surface`` flag is off. The curve kinds, op types and requirement kinds leave their tagged unions,
    the S1 fields leave the loft / shell models, every description paragraph naming one of them goes (the S1 notes of
    the older models' docstrings), and definitions nothing refers to any more are dropped. In place."""
    hidden = {"type": SURFACE_OP_TYPES, "kind": SURFACE_SEGMENT_KINDS + SURFACE_REQUIREMENT_KINDS}
    fields = {"type": SURFACE_OP_FIELDS, "kind": SURFACE_REQUIREMENT_FIELDS}
    names = {*SURFACE_OP_TYPES, *SURFACE_SEGMENT_KINDS, *SURFACE_REQUIREMENT_KINDS,
             *(name for table in fields.values() for row in table.values() for name in row)}
    named = re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, sorted(names))) + r")(?![\w-])")

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(text := node.get("description"), str):
                kept = [para for para in text.split("\n\n") if not named.search(para)]
                if kept:
                    node["description"] = "\n\n".join(kept)
                else:
                    node.pop("description")
            tag = node.get("discriminator")
            if isinstance(tag, dict) and isinstance(tag.get("mapping"), dict):
                drop = {ref for key, ref in tag["mapping"].items() if key in hidden.get(tag.get("propertyName"), ())}
                tag["mapping"] = {key: ref for key, ref in tag["mapping"].items() if ref not in drop}
                for union in ("oneOf", "anyOf"):
                    if isinstance(node.get(union), list):
                        node[union] = [b for b in node[union] if not (isinstance(b, dict) and b.get("$ref") in drop)]
            props = node.get("properties")
            for prop, table in fields.items() if isinstance(props, dict) else ():
                const = props[prop].get("const") if isinstance(props.get(prop), dict) else None
                for name in table.get(const, ()) if isinstance(const, str) else ():
                    props.pop(name, None)
                    if name in node.get("required", ()):
                        node["required"].remove(name)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    defs = schema.get("$defs")
    if isinstance(defs, dict):
        keep: set[str] = set()
        pending = _refs({key: value for key, value in schema.items() if key != "$defs"})
        while pending:
            name = pending.pop()
            if name not in keep and name in defs:
                keep.add(name)
                pending |= _refs(defs[name])
        schema["$defs"] = {name: body for name, body in defs.items() if name in keep}
    return schema
