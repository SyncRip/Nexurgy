"""Boolean failure diagnostics ``boolean-failure/1`` measured on exact geometry with native OCP.

The API holds only what a worker returned for the failing body boolean (native OCP kernel design §6.5): its
``prefix`` BREP (the part just before the op). :func:`from_prefix` measures that part (the snapshot fields of the
packet schema) and states which operand it does not have. Failure-only
measurements: never a repaired shape, a verdict or a source fact.
"""

from __future__ import annotations

import math
import time
from typing import Any

from OCP.BOPAlgo import BOPAlgo_CheckerSI
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape

from .bounds import volume as precise_volume

SCHEMA = "boolean-failure/1"
AUTHORITY = "server build failure measurements, not source facts or acceptance"
#: The phase of each boolean failure code.
PHASES = {"boolean_failed": "boolean_operation", "empty_result": "boolean_result_normalization"}
#: Why an operand is not measured in the race: the worker returns the part before the op, not the op's tool or the
#: raw boolean result.
NOT_RETURNED = {"status": "not_evaluated", "reason": "not_returned_by_worker"}


def _count(shape: Any, kind: Any) -> int:
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    return m.Extent()


def operand_snapshot(shape: Any, deadline: float) -> dict[str, Any]:
    """One operand's snapshot (plain OCP shape): counts, validity, volume, conservative bounds
    and, for a small shape, the level-5 self-interference check."""
    if shape is None:
        return {"status": "absent"}
    shape = getattr(shape, "wrapped", shape)
    try:
        solids, faces, edges = _count(shape, TopAbs_SOLID), _count(shape, TopAbs_FACE), _count(shape, TopAbs_EDGE)
        out: dict[str, Any] = {"status": "measured", "solids": solids, "faces": faces, "edges": edges}
        if faces > 1024 or edges > 4096 or time.monotonic() >= deadline:
            return {**out, "status": "not_evaluated", "reason": "diagnostic_budget"}
        out["valid"] = bool(BRepCheck_Analyzer(shape).IsValid())
        v = float(precise_volume(shape))
        out["volume_mm3"] = round(v, 8) if math.isfinite(v) else None
        out["bbox"] = None
        if faces:
            box = Bnd_Box()
            BRepBndLib.Add_s(shape, box, False)
            lo, hi = box.CornerMin(), box.CornerMax()
            values = (lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z())
            if all(math.isfinite(x) for x in values):
                out["bbox"] = {"min": [round(x, 8) for x in values[:3]], "max": [round(x, 8) for x in values[3:]],
                               "method": "conservative_BRep_bounds"}
        out["self_interference"] = {"status": "not_evaluated", "reason": "diagnostic_budget"}
        if not faces:
            out["self_interference"] = {"status": "not_evaluated", "reason": "empty_geometry"}
        elif faces <= 96 and edges <= 384 and time.monotonic() < deadline:
            checker = BOPAlgo_CheckerSI()
            checker.AddArgument(shape)
            checker.SetLevelOfCheck(5)
            checker.Perform()
            if checker.HasErrors():
                out["self_interference"] = {"status": "not_evaluated", "reason": "native_checker_error"}
            else:
                pairs = checker.DS().Interferences().Extent()
                out["self_interference"] = {"status": "failed" if pairs else "passed", "pair_count": pairs,
                                            "method": "BOPAlgo_CheckerSI_level5"}
        return out
    except Exception as exc:
        return {"status": "not_evaluated", "reason": "diagnostic_exception", "exception_type": type(exc).__name__[:80]}


def construction(op: Any, frame: Any) -> dict[str, Any] | None:
    """The construction frame of a body op's tool before its rotations / transforms (the kernel's ``frame`` info);
    None for an op without one (box, cylinder)."""
    if frame is None:
        return None
    height = getattr(op, "height", None) if op.type == "extrude" else None
    return {"scope": "before_body_rotations_and_transforms", "origin": list(frame.origin), "x_dir": list(frame.x),
            "normal": list(frame.z), "extrusion_vector": None if height is None else [v * height for v in frame.z]}


def from_prefix(op: Any, code: str, prefix: Any, last_committed_op_id: str | None, frame: Any = None, *,
                seconds: float = 4.0) -> dict[str, Any] | None:
    """``boolean-failure/1`` of a failed body boolean (``code`` boolean_failed / empty_result) from the part before
    the op (``prefix``, raw OCP). The tool and the raw result are not in a worker's failure: they are reported
    ``not_evaluated`` (``not_returned_by_worker``). None for a code the kernel gives no boolean diagnostics."""
    phase = PHASES.get(code)
    if phase is None or getattr(op, "mode", None) not in ("add", "subtract", "intersect"):
        return None
    try:
        return {"schema": SCHEMA, "phase": phase, "op_id": op.id, "op_type": op.type, "mode": op.mode,
                "last_committed_op_id": last_committed_op_id, "construction": construction(op, frame),
                "current": operand_snapshot(prefix, time.monotonic() + seconds), "tool": dict(NOT_RETURNED),
                "raw": dict(NOT_RETURNED), "authority": AUTHORITY}
    except Exception as exc:
        return {"schema": SCHEMA, "phase": phase, "op_id": op.id, "op_type": op.type, "mode": op.mode,
                "diagnostic_status": "not_evaluated", "reason": "diagnostic_exception",
                "exception_type": type(exc).__name__[:80]}


def with_finding(packet: dict[str, Any], findings: list[dict[str, Any]] | None) -> dict[str, Any]:
    """``packet`` (:func:`from_prefix`) with what a diagnose job of the same op measured (``app.cad.diagnosis``: its
    ``boolean_argument`` finding with argument ``both``, the boolean run again on the prefix and the op's tool):
    ``tool`` from that finding's tool snapshot (its self-interference is not in it) and ``raw`` ``absent`` when that
    run failed (``boolean_failed``: no raw result, as the kernel states it). Unchanged without such a finding, or when
    its tool snapshot (the worker's ``measured``, which the protocol does not check) lacks those fields."""
    f = next((f for f in findings or [] if f.get("kind") == "boolean_argument" and f.get("op") == packet.get("op_id")
              and (f.get("measured") or {}).get("argument") == "both"), None)
    s = f["measured"].get("tool") if f is not None else None
    if not isinstance(s, dict) or "tool" not in packet:
        return packet
    volume, box = s.get("volume"), s.get("bbox")
    try:
        tool = {"status": "measured", "solids": s["solids"], "faces": s["faces"], "edges": s["edges"],
                "valid": s["valid"],
                "volume_mm3": round(volume, 8) if isinstance(volume, (int, float)) and math.isfinite(volume) else None,
                "bbox": None if not box else {"min": [round(x, 8) for x in box[:3]],
                                              "max": [round(x, 8) for x in box[3:]],
                                              "method": "conservative_BRep_bounds"},
                "self_interference": dict(NOT_RETURNED)}
    except (KeyError, TypeError):
        return packet
    m = f["measured"]
    return {**packet, "tool": tool, **({"raw": {"status": "absent"}} if m.get("check") == "boolean_failed" else {})}


__all__ = ["AUTHORITY", "NOT_RETURNED", "PHASES", "SCHEMA", "construction", "from_prefix", "operand_snapshot",
           "with_finding"]
