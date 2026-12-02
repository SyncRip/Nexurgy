"""A bounded feasibility opinion is AI interpretation, never source or CAD acceptance."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .drawing_model_plan import DrawingModelPlan


class FeatureCapability(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    feature_id: str = Field(min_length=1, max_length=60)
    evidence_ids: list[str] = Field(min_length=1, max_length=16)
    status: Literal["representable", "unsupported", "uncertain"]
    required_geometry: str = Field(min_length=1, max_length=1500)
    basis: Literal["explicit_source_requirement", "visible_unmeasured_shape", "unclear"]
    operations: list[str] = Field(max_length=16)
    representation: str = Field(min_length=1, max_length=2000,
        description="Concrete representation, or why active loft/revolve/sweep/fillet alternatives cannot meet the source")
    missing_capability: str = Field(max_length=1000)


class DrawingCapabilityReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    decision: Literal["recover", "unsupported", "uncertain"]
    features: list[FeatureCapability] = Field(min_length=1, max_length=128)
    limitations: list[str] = Field(max_length=16)


def active_capability_table(schema: Mapping[str, Any], *, surface_enabled: bool) -> dict[str, Any]:
    """Read the offered operation contract, not the separate omission-note capability catalog."""
    operations: dict[str, Any] = {}
    curves: set[str] = set()
    final_finishes: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, Mapping):
            properties = node.get("properties")
            if isinstance(properties, Mapping):
                tag = properties.get("type")
                if isinstance(tag, Mapping) and isinstance(tag.get("const"), str):
                    operations[tag["const"]] = {"fields": sorted(properties)}
                    if tag["const"] == "loft":
                        sections = properties.get("sections", {})
                        operations["loft"]["closed_sections"] = {
                            key: sections[key] for key in ("minItems", "maxItems") if key in sections}
                kind = properties.get("kind")
                if isinstance(kind, Mapping) and kind.get("const") in ("line", "arc", "bezier", "bspline"):
                    curves.add(kind["const"])
                if isinstance(kind, Mapping) and kind.get("const") == "edge_round":
                    final_finishes.add("edge_round")
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(schema)
    descriptions = {
        "loft": "Solid through closed sections; smooth or ruled. Section seams/subdivision/pairing define station material.",
        "revolve": "Solid from a closed planar profile rotated about an axis, including curved line/arc profiles.",
        "sweep": "Solid from a section swept along a planar line/arc path.",
        "space_sweep": "Solid sweep along the active spatial path/frame contract.",
        "fillet": "Local constant-radius rounds on selected existing edges; kernel feasibility is not guaranteed.",
        "extrude": "Closed profile extrusion; new/add/subtract/intersect as offered by its mode field.",
        "cut": "Material removal by the offered profile and extent contract.",
        "shell": "Solid hollowing by the offered face/thickness contract; not arbitrary open-surface thickening.",
    }
    for name, description in descriptions.items():
        if name in operations:
            operations[name]["description"] = description
    return {"authority": "server-owned active schema inventory; feasibility still requires all acceptance gates",
        "surface_profile_enabled": surface_enabled, "operations": dict(sorted(operations.items())),
        "sketch_segment_kinds": sorted(curves),
        "final_material_finishes": {name: {
            "description": "Constant-radius round of uniquely witnessed edges after the independently declared complete body union and holes/cuts; includes inner rims and concave roots.",
            "selection_authority": "Independent reference geometry, never actual op or edge indices",
            "requires": "Complete supported material law, unique non-seam/non-tangent reference edges, stated convexity, real native build and all independent/source/save gates",
            "scope": "prism/revolve/sweep/coil/ruled or bounded_c1 loft bodies with holes/cuts; no envelope filler, band/pocket/native-smooth/wall/space-sweep/text combinations",
        } for name in sorted(final_finishes)},
        "limits": {"loft_guide_curves": False,  # the surface-result ops are offered only while surface_bodies is on
                   "arbitrary_surface_patch_sewing": "sew" in operations, "open_surface_thickening": "thicken" in operations,
                   "automatic_exact_g2_junction_blend": False},
        "interpretation": "Casting, forging or moulding is not a missing CAD operation. Visible undimensioned "
                          "transitions may use honestly estimated active solid constructions; exact source geometry "
                          "must not be silently substituted. No table entry asserts a successful build."}


def validate_capability_review(raw: Any, plan: DrawingModelPlan, evidence_ids: set[str],
                               capabilities: Mapping[str, Any]) -> DrawingCapabilityReview:
    review = DrawingCapabilityReview.model_validate(raw)
    expected = {feature.id: feature for feature in plan.features}
    ids = [feature.feature_id for feature in review.features]
    if len(set(ids)) != len(ids) or set(ids) != set(expected):
        raise ValueError("capability review must cover every plan feature exactly once")
    active = set(capabilities["operations"])
    for feature in review.features:
        if not set(feature.evidence_ids).issubset(evidence_ids):
            raise ValueError("capability review cites unavailable original evidence")
        if len(set(feature.operations)) != len(feature.operations) or not set(feature.operations).issubset(active):
            raise ValueError("capability review names inactive or duplicate operations")
        if feature.status == "representable":
            if feature.missing_capability or (expected[feature.feature_id].kind != "note" and not feature.operations):
                raise ValueError("representable geometric features need active operations and no missing capability")
        elif feature.status == "unsupported":
            if feature.basis != "explicit_source_requirement" or not feature.missing_capability.strip():
                raise ValueError("unsupported needs a concrete source-required feature and missing capability")
    statuses = {feature.status for feature in review.features}
    if review.decision == "recover" and statuses != {"representable"}:
        raise ValueError("recovery requires every plan feature to be representable")
    if review.decision == "unsupported" and "unsupported" not in statuses:
        raise ValueError("unsupported decision needs a source-required unsupported feature")
    if review.decision == "uncertain" and ("uncertain" not in statuses or "unsupported" in statuses):
        raise ValueError("uncertain decision must identify uncertainty without hiding an unsupported feature")
    return review
