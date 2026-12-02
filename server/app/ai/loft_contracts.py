"""Explain duplicate loft descriptions without changing geometry or accepting a candidate.

Boundary signatures normalize analytic edge subdivisions only for diagnosis. The original
wire signature retains seam, direction and subdivision because these affect loft side pairing.
Neither signature replaces independent STEP conformance or the original drawing evidence.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from typing import Any

from ..cad.ops import ModelSpec
from ..cad.sketch import Seg

PRECISION_MM = 1e-9


def _rounded(value: Any) -> Any:
    if isinstance(value, float):
        result = round(value, 9)
        return 0.0 if result == 0 else result
    if isinstance(value, (tuple, list)):
        return [_rounded(v) for v in value]
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    return value


def _encoded(value: Any) -> str:
    return json.dumps(_rounded(value), sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value: Any) -> str:
    return hashlib.sha256(_encoded(value).encode()).hexdigest()


def _segment(seg: Seg) -> dict[str, Any]:
    return {"start": seg.p0, **seg.as_dict()}


def _join(a: Seg, b: Seg) -> Seg | None:
    if a.kind != b.kind or math.dist(a.p1, b.p0) > PRECISION_MM:
        return None
    if a.kind == "line":
        x = (a.p1[0] - a.p0[0], a.p1[1] - a.p0[1])
        y = (b.p1[0] - b.p0[0], b.p1[1] - b.p0[1])
        length = math.hypot(*x) + math.hypot(*y)
        if abs(x[0] * y[1] - x[1] * y[0]) <= PRECISION_MM * length and sum(x[i] * y[i] for i in (0, 1)) > 0:
            return Seg("line", a.p0, b.p1)
    if (a.kind == "arc" and a.center is not None and b.center is not None
            and math.dist(a.center, b.center) <= PRECISION_MM and abs(a.radius - b.radius) <= PRECISION_MM
            and a.sweep * b.sweep > 0 and abs(a.sweep + b.sweep) <= 2 * math.pi + PRECISION_MM):
        return Seg("arc", a.p0, b.p1, a.center, a.radius, a.a0, a.sweep + b.sweep)
    return None


def _boundary_signature(loop: Sequence[Seg]) -> str:
    edges = list(loop)
    while len(edges) > 1:
        for i in range(len(edges)):
            joined = _join(edges[i], edges[(i + 1) % len(edges)])
            if joined is not None:
                edges = ([joined, *edges[1:-1]] if i == len(edges) - 1
                         else [*edges[:i], joined, *edges[i + 2:]])
                break
        else:
            break
    if len(edges) == 1 and edges[0].kind == "arc" and abs(abs(edges[0].sweep) - 2 * math.pi) <= PRECISION_MM:
        return _hash({"circle": edges[0].center, "radius": edges[0].radius})
    best = None
    for direction in (edges, [s.reversed() for s in reversed(edges)]):
        parts = [_segment(s) for s in direction]
        for i in range(len(parts)):
            candidate = _encoded(parts[i:] + parts[:i])
            if best is None or candidate < best:
                best = candidate
    assert best is not None
    return hashlib.sha256(best.encode()).hexdigest()


def _sections(layout: Any) -> list[dict[str, Any]]:
    return [{"frame": {"origin": s.frame.origin, "x": s.frame.x, "y": s.frame.y, "normal": s.frame.z},
             "edge_count": len(s.loop), "edge_kinds": [e.kind for e in s.loop], "start": s.loop[0].p0,
             "wire_sha256": _hash([_segment(e) for e in s.loop]), "boundary_sha256": _boundary_signature(s.loop)}
            for s in layout.sections]


def loft_contract_diagnostics(spec: ModelSpec, reqs: Sequence[Any], bindings: Sequence[Any]) -> list[dict[str, Any]]:
    """Describe candidate associations and exact representation differences; never infer acceptance."""
    loft_reqs = [r for r in reqs if r.kind == "loft"]
    stated_sections = {r.id: _sections(r.layout()) for r in loft_reqs}
    records: list[dict[str, Any]] = []
    for op in spec.ops:
        if op.type != "loft" or op.suppressed:
            continue
        associated = {i for b in bindings if op.id in b.op_ids for i in b.requirement_ids}
        candidates = [r for r in loft_reqs if r.id in associated]
        if not candidates:
            continue
        actual = _sections(op.layout())
        pairs = [(req, stated_sections[req.id]) for req in candidates]
        exact_frames = [(req, stated) for req, stated in pairs
                        if [_encoded(s["frame"]) for s in actual] == [_encoded(s["frame"]) for s in stated]]
        for req, stated in exact_frames or pairs:
            frames_equal = [_encoded(s["frame"]) for s in actual] == [_encoded(s["frame"]) for s in stated]
            boundaries_equal = (frames_equal and [s["boundary_sha256"] for s in actual] == [s["boundary_sha256"] for s in stated])
            wires_equal = frames_equal and [s["wire_sha256"] for s in actual] == [s["wire_sha256"] for s in stated]
            pairing = "ordered" if op.interpolation == "bounded_c1" else op.pairing or "automatic"
            req_pairing = "ordered" if req.interpolation == "bounded_c1" else req.pairing or "automatic"
            warnings = []
            if not frames_equal:
                warnings.append("Different section frames; shared feature binding does not prove these describe the same loft.")
            if boundaries_equal and not wires_equal:
                warnings.append("Equal section boundaries with different seams/edge subdivisions do not imply equal material between stations.")
            if not wires_equal or pairing != req_pairing or op.ruled != req.ruled or op.interpolation != req.interpolation:
                warnings.append("Operation and reference loft construction contracts differ; the whole requirement union remains the independent check.")
            records.append({"operation_id": op.id, "requirement_id": req.id, "association": "shared source_feature_map",
                "section_frames_equal": frames_equal, "section_boundaries_equal_at_precision": boundaries_equal,
                "boundary_comparison_precision_mm": PRECISION_MM, "unproved_boundary_equality_is_not_inequality": True,
                "wire_contracts_equal": wires_equal,
                "interpolation_contracts_equal": op.interpolation == req.interpolation,
                "operation": {"ruled": op.ruled, "pairing": pairing, "stated_pairing": op.pairing,
                              "interpolation": op.interpolation, "sections": actual},
                "requirement": {"ruled": req.ruled, "pairing": req_pairing, "stated_pairing": req.pairing,
                                "interpolation": req.interpolation, "sections": stated,
                                "assumed": req.assumed, "derived": req.derived}, "warnings": warnings})
    return records
