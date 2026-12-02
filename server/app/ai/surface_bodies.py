"""Surface results in the modeling AI's contract (task 11-05-surface-body-lifecycle, parent design §4).

The eight surface-body operations, the ``surface`` requirement kind, the exact ``ellipse`` outline and the loft
``overshoot_mm`` bound, and exact ellipse loft sections are offered to the modeling AI only while the
``surface_bodies`` deployment flag is on: :func:`hide_surface_bodies` takes them out of a reply schema (flag off: the
schema is what it was before them) and :func:`surface_body_rules` is the prompt section sent with them. Validation
still accepts them (stored data never depends on a flag); while the flag is off the scope check refuses surface
requests, the save refuses them (``feature_flags.guard_surface``) and :func:`surface_bodies_off_problem` asks the AI
to repair a reply that uses them. While it is on, :func:`surface_requirement_problem` asks for the repair of a reply
whose ops leave faces but whose list states no ``surface`` requirement.
"""

from __future__ import annotations

import re
from typing import Any

from cad_engines.protocol import SURFACE_OPS

from ..cad.surface_profile import _refs

VERSION = "sb-3"
#: The op types (``ops.Operation`` ``type``) of surface results: the protocol's list (one source with
#: ``app.cad.ops.SURFACE_BODY_OPS`` and ``services.scope.SURFACE_OPS``).
SURFACE_OP_TYPES = SURFACE_OPS
#: Requirement-side models that exist for surface results and exact ellipses (pydantic ``$defs`` names).
SURFACE_DEFS = ("EllipseContour", "SurfaceReq")
#: Fields added to older requirement kinds (requirement ``kind`` -> fields).
SURFACE_FIELDS = {"loft": ("overshoot_mm",)}
#: Union members added to older models: (``$defs`` name, property) -> discriminator keys (exact ellipse loft sections).
SURFACE_UNION_KEYS = {("LoftOpSection", "profile"): ("ellipse",)}
#: Words that only text about these constructs uses (a description paragraph naming one goes with them).
_NAMED = re.compile(r"(?<![\w-])(?:surface_extrude|surface_revolve|surface_loft|remove_faces|solidify|overshoot_mm)(?![\w-])")


def surface_bodies_on() -> bool:
    """The ``surface_bodies`` deployment flag (services/feature_flags.py), read when a prompt or schema is made."""
    from app.services.feature_flags import enabled

    return enabled("surface_bodies")


def surface_bodies_off_problem(spec: Any, requirements: Any) -> str | None:
    """The repair problem of a reply (spec and requirements as JSON) that uses a surface-result construct while the
    flag is off (the save would refuse it: ``feature_flags.surface_body_constructs``), else None."""
    from app.services.feature_flags import surface_body_constructs

    used = surface_body_constructs(spec, requirements)
    if not used:
        return None
    hint = (" (bounded_c1 takes non-rational sections: a weighted bezier needs interpolation 'native')"
            if "loft.rational_bounded_c1" in used else "")
    return (f"surface results are switched off in this deployment ({', '.join(used)}){hint}: model the part as a solid "
            "with the other operations and requirements, or reply unsupported")


def surface_requirement_problem(spec: Any, requirements: Any) -> str | None:
    """The repair problem of a reply (a ``ModelSpec`` and parsed requirements, create or modify) whose ops leave faces
    (``surface_body_check.spec_body_kind``) while its list states no ``surface`` requirement, else None: the requirement
    check routes on the list alone, so such a result would be checked as one solid instead of its faces and openings."""
    from ..cad.surface_body_check import spec_body_kind

    if spec_body_kind(spec) != "surface" or any(getattr(r, "kind", None) == "surface" for r in requirements or ()):
        return None
    return ('the ops leave faces (a surface result) but the requirements state no "surface" requirement: state one '
            '"surface" requirement plus an envelope for the result as built (a change restates both at their new place), '
            "or build a solid if a solid was asked for")


def hide_surface_bodies(schema: dict[str, Any]) -> dict[str, Any]:
    """``schema`` (a JSON schema with ``$defs``) without the surface-result constructs: the op types leave the ``type``
    unions, the requirement models leave every union that refers to them, their fields leave the older requirement
    models, description paragraphs naming them go, and definitions nothing refers to any more are dropped. In place."""
    drop = {f"#/$defs/{name}" for name in SURFACE_DEFS}
    for (name, prop), keys in SURFACE_UNION_KEYS.items():
        union = ((schema.get("$defs") or {}).get(name) or {}).get("properties", {}).get(prop)
        tag = union.get("discriminator") if isinstance(union, dict) else None
        if isinstance(tag, dict) and isinstance(tag.get("mapping"), dict):
            refs = {tag["mapping"][k] for k in keys if k in tag["mapping"]}
            tag["mapping"] = {k: ref for k, ref in tag["mapping"].items() if ref not in refs}
            for key in ("oneOf", "anyOf"):
                if isinstance(union.get(key), list):
                    union[key] = [b for b in union[key] if not (isinstance(b, dict) and b.get("$ref") in refs)]

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(text := node.get("description"), str) and _NAMED.search(text):
                kept = [para for para in text.split("\n\n") if not _NAMED.search(para)]
                if kept:
                    node["description"] = "\n\n".join(kept)
                else:
                    node.pop("description")
            tag = node.get("discriminator")
            gone = set(drop)
            if isinstance(tag, dict) and isinstance(tag.get("mapping"), dict):
                if tag.get("propertyName") == "type":
                    gone |= {ref for key, ref in tag["mapping"].items() if key in SURFACE_OP_TYPES}
                tag["mapping"] = {key: ref for key, ref in tag["mapping"].items() if ref not in gone}
            for union in ("oneOf", "anyOf"):
                if isinstance(node.get(union), list):
                    node[union] = [b for b in node[union] if not (isinstance(b, dict) and b.get("$ref") in gone)]
            props = node.get("properties")
            const = props.get("kind", {}).get("const") if isinstance(props, dict) and isinstance(props.get("kind"), dict) else None
            for name in SURFACE_FIELDS.get(const, ()) if isinstance(const, str) else ():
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


def surface_body_rules() -> str:
    """The prompt section sent with the surface-result constructs (flag on)."""
    return """# Surface results (open faces and shells)
A request for an open / zero-thickness result (a single face, the open side of a cylinder, an open loft, a patch bounded by curves, "零厚度", "开放曲面", "不封口") is a surface result. Build it with the surface operations; never substitute a thin solid, a capped body or a thickness nobody stated. Operation parameters are those of the reply schema:
- The part's first face or surface has "mode": "new"; later ones "add" (more faces, no boolean).
- face: one face bounded by a closed outline (planar, or on an analytic surface).
- surface_extrude / surface_revolve / surface_loft: the open side surface of an extrude / revolve / loft, no caps (surface_loft keeps ruled / native / bounded_c1). An open wire is {"kind":"curve","start":[u,v],"segments":[...]} (a sketch with "closed": false is read as one).
- fill: a patch through a closed chain of boundary curves: "start" and "boundary" items {"curve":{"kind":"line","to":[x,y,z]},"continuity":"G0"} (or the bare segment, G0); G1 is tangent to support faces.
- sew: every loose face of the part sewn into a shell within its tolerance (it selects nothing: "targets", if given, lists every earlier face op); "solidify": true turns a closed shell into a solid (six faces sewn into a box).
- remove_faces: an edit of the existing model that removes the selected faces and keeps the rest as an open shell ("remove both caps, keep the side face"): append it to the current model's ops, keep everything else; never rebuild the part as a new surface.
- thicken: a surface made into a solid of a stated thickness (one side or both), only when the person states a thickness.
Sew (with solidify) and thicken are the only ways a surface becomes a solid. An edit that cannot be made keeps the existing revision: reply unsupported, never a substitute.
Requirements of a surface result: one "surface" requirement plus an envelope (no prism / revolve / loft / sweep body requirement: those describe solids). A flat result's envelope may state 0 along its normal (a face at Z = 0: size or max z 0).
- result "open": faces, face_type (plane / cylinder / cone / sphere / torus / freeform), openings = free-edge loops (1 for a patch, 2 for an open tube, 0 for faces sewn into a closed shell without solidify), boundaries = curves that must lie on free edges ({"kind":"outline","plane","outline"} for a closed planar curve, {"kind":"path","path":{"start","segments"}} for a space curve, open or closed back to its start, corners allowed), area (mm²), target = the analytic surface the faces lie on ({"kind":"plane|cylinder|cone|sphere","origin","axis","radius","half_angle"}), continuity across edges shared by two faces.
- result "solid" (faces sewn or thickened into one solid): faces, gap_mm (largest sewing gap, default 0.01), volume (mm³).
Exact ellipses: the outline {"kind":"ellipse","center":[u,v],"semi_axes":[a,b],"rotation":deg} is the exact conic (checked as the conic); a and b are half the stated axis lengths (derive them). "approximation":{"max_error_mm":e} only when the person chose an approximation and its bound. A smooth loft requirement through parallel sections may state "overshoot_mm": the largest bulge allowed beyond the larger of two neighbouring sections / stations (checked on sections between them, ≤ 0.5 mm apart around the largest bulge)."""


__all__ = ["SURFACE_DEFS", "SURFACE_FIELDS", "SURFACE_OP_TYPES", "SURFACE_UNION_KEYS", "VERSION", "hide_surface_bodies",
           "surface_bodies_off_problem", "surface_bodies_on", "surface_body_rules", "surface_requirement_problem"]
