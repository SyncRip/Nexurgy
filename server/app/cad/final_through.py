"""Final through semantics, independently of the operation list.

Within each original opening footprint, a valid three-dimensional void component
must connect its truly open declared entry to a forward exterior cap. Reference
and actual material are queried separately: matching a reference that has itself
become capped is insufficient.
This proves a through channel, not a full nominal profile or minimum throat size.
No material is healed, offset, sampled, or replaced by a bounding-box filler.
"""
from __future__ import annotations

import itertools
import math
import time
from dataclasses import dataclass, field
from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BOPAlgo import BOPAlgo_BOP, BOPAlgo_Operation
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopTools import TopTools_ListOfShape
from OCP.gp import gp_Vec

from . import conformance_w3 as w3
from .requirements import CircleContour
from .sketch import Frame

SCHEMA = "final-through-connectivity/1"


def _record(value: Any) -> Any:
    """Normalize only this producer's finite floats for JSON/JSONB identity."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("final-through measurement is nonfinite")
        return 0.0 if value == 0.0 else value
    if isinstance(value, dict):
        return {key: _record(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_record(item) for item in value]
    return value


def opening_catalog(req: Any, *, maximum: int = 64) -> dict[str, Any]:
    """Bounded identities also survive reference construction/query failures.

    Entry indices follow CheckItem.instance's zero-based convention. An oversized
    list is explicitly incomplete and cannot support a passed result.
    """
    count = len(req.entries) if req.kind == "hole" else 1 if req.kind == "cut" else 0
    rows = [{"opening_id": f"{req.id}:{index + 1}" if req.kind == "hole" else req.id,
             "entry_instance": index if req.kind == "hole" else None,
             "reference": {"status": "not_evaluated", "reason": "query has not completed"},
             "actual": {"status": "not_evaluated", "reason": "query has not completed"}}
            for index in range(min(count, maximum))]
    return {"declared_instance_count": count, "opening_ids_truncated": count > maximum,
            "opening_ids": [row["opening_id"] for row in rows], "instances": rows}


@dataclass
class ThroughBudget:
    """Server-only cooperative limits shared across one complete check.

    Only active final-through queries consume the shared time allowance; time
    between queries in existing requirement checks is excluded. Native OCCT
    calls cannot be preempted here. Limits are checked before and after them;
    deadline exhaustion is unknown, never an acceptance fallback.
    """

    max_seconds: float = 20.0
    max_boolean_calls: int = 256
    max_openings: int = 64
    max_components: int = 64
    max_faces: int = 1024
    max_edges: int = 4096
    max_extent_mm: float = 1e6
    boolean_calls: int = 0
    openings: int = 0
    elapsed_seconds: float = 0.0
    _started_at: float | None = field(default=None, init=False, repr=False)

    def begin(self) -> None:
        if self._started_at is not None:
            raise ValueError("final-through query budget is already active")
        self._started_at = time.monotonic()
        self.check()

    def end(self) -> None:
        if self._started_at is not None:
            self.elapsed_seconds += max(0.0, time.monotonic() - self._started_at)
            self._started_at = None

    def check(self) -> None:
        active = 0.0 if self._started_at is None else max(0.0, time.monotonic() - self._started_at)
        if self.elapsed_seconds + active >= self.max_seconds:
            raise ValueError("final-through cooperative deadline exceeded")

    def opening(self) -> None:
        self.check()
        self.openings += 1
        if self.openings > self.max_openings:
            raise ValueError("final-through opening limit exceeded")


def _parts(shape: Any, kind: Any, maximum: int) -> list[Any]:
    result: list[Any] = []
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        part = explorer.Current()
        if not any(part.IsSame(old) for old in result):
            result.append(part)
            if len(result) > maximum:
                raise ValueError("final-through topology limit exceeded")
        explorer.Next()
    return result


def _bounded_valid(shape: Any, budget: ThroughBudget) -> None:
    budget.check()
    if shape is None or shape.IsNull():
        raise ValueError("final-through native result is null")
    _parts(shape, TopAbs_FACE, budget.max_faces)
    _parts(shape, TopAbs_EDGE, budget.max_edges)
    if not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError("final-through native result is invalid")
    budget.check()


def _mass(shape: Any, *, surface: bool) -> float:
    properties = GProp_GProps()
    if surface:
        BRepGProp.SurfaceProperties_s(shape, properties)
    else:
        BRepGProp.VolumeProperties_s(shape, properties)
    result = float(properties.Mass())
    if not math.isfinite(result) or result < 0:
        raise ValueError("final-through nonfinite or negative material measure")
    return result


def _boolean(kind: Any, left: Any, right: Any, budget: ThroughBudget) -> Any:
    budget.check()
    budget.boolean_calls += 1
    if budget.boolean_calls > budget.max_boolean_calls:
        raise ValueError("final-through boolean operation limit exceeded")
    operation = BOPAlgo_BOP()
    arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    arguments.Append(left)
    tools.Append(right)
    operation.SetArguments(arguments)
    operation.SetTools(tools)
    operation.SetOperation(kind)
    operation.SetNonDestructive(True)
    operation.SetFuzzyValue(0.0)
    operation.Perform()
    budget.check()
    if operation.HasErrors() or operation.HasWarnings():
        raise ValueError("final-through exact boolean returned errors or warnings")
    result = operation.Shape()
    _bounded_valid(result, budget)
    return result


def _cap(region: Any, frame: Frame, station: float, budget: ThroughBudget) -> Any:
    # Construct each hole strictly. The ordinary convenience profile helper's
    # legacy empty-result fallback must not change this query's footprint.
    to3 = lambda u, v: frame.point(u, v, station)
    face = BRepBuilderAPI_MakeFace(w3._wire(region.outer, to3, frame.z, frame.x), True).Face()
    _bounded_valid(face, budget)
    for hole in region.holes:
        inner = BRepBuilderAPI_MakeFace(w3._wire(hole, to3, frame.z, frame.x), True).Face()
        _bounded_valid(inner, budget)
        face = _boolean(BOPAlgo_Operation.BOPAlgo_CUT, face, inner, budget)
    faces = _parts(face, TopAbs_FACE, 2)
    if len(faces) != 1 or _mass(face, surface=True) <= 0:
        raise ValueError("final-through footprint must be one positive-area face")
    return faces[0]


def _extent(shape: Any, frame: Frame, budget: ThroughBudget) -> tuple[float, float]:
    # AddOptimal without triangulation is a conservative, possibly loose native
    # box. It bounds a finite query domain, never the source's local thickness.
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    if box.IsVoid() or box.IsOpen():
        raise ValueError("final-through material bounds are unavailable")
    lo, hi = box.CornerMin(), box.CornerMax()
    ranges = [(lo.X(), hi.X()), (lo.Y(), hi.Y()), (lo.Z(), hi.Z())]
    if any(not math.isfinite(v) for pair in ranges for v in pair):
        raise ValueError("final-through material bounds are nonfinite")
    if any(b - a > budget.max_extent_mm for a, b in ranges):
        raise ValueError("final-through extent limit exceeded")
    stations = [frame.local(point)[2] for point in itertools.product(*ranges)]
    return min(stations), max(stations)


def _query(material: Any, window: Any, caps: list[Any], budget: ThroughBudget,
           entry_cap_index: int) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "not_evaluated"}
    try:
        # A void's closed boundary can touch a lid on this plane. Only the cap
        # area left after removing material proves a genuinely open entry.
        entry_clear = _boolean(BOPAlgo_Operation.BOPAlgo_CUT, caps[entry_cap_index], material, budget)
        entry_area = _mass(entry_clear, surface=True)
        result["entry_clear_area_mm2"] = entry_area
        effective_caps = list(caps)
        effective_caps[entry_cap_index] = entry_clear
        void = _boolean(BOPAlgo_Operation.BOPAlgo_CUT, window, material, budget)
        components = _parts(void, TopAbs_SOLID, budget.max_components)
        all_faces = _parts(void, TopAbs_FACE, budget.max_faces)
        owned_faces = [face for solid in components for face in _parts(solid, TopAbs_FACE, budget.max_faces)]
        if any(not any(face.IsSame(owned) for owned in owned_faces) for face in all_faces):
            raise ValueError("final-through void has a face outside its solid components")
        rows = []
        spanning = []
        for index, component in enumerate(components):
            _bounded_valid(component, budget)
            volume = _mass(component, surface=False)
            if volume <= 0 or not BRepAlgoAPI_Check(component, False, True).IsValid():
                raise ValueError("final-through void component is degenerate or self-interfering")
            budget.check()
            areas = [0.0 if cap_index == entry_cap_index and entry_area == 0 else
                     _mass(_boolean(BOPAlgo_Operation.BOPAlgo_COMMON, component, cap, budget), surface=True)
                     for cap_index, cap in enumerate(effective_caps)]
            rows.append({"component_index": index + 1, "volume_mm3": volume, "cap_areas_mm2": areas})
            if all(area > 0 for area in areas):
                spanning.append(index + 1)
        budget.check()
        result.update(status="passed" if spanning else "failed", components=rows,
                      component_count=len(components), spanning_component_indices=spanning)
        if not spanning:
            result["reason"] = "No single valid positive-volume void solid connects an open entry to the forward exterior cap"
    except Exception as exc:
        result["reason"] = str(exc)
    return result


def _openings(req: Any) -> list[tuple[str, Frame, Any]]:
    if req.kind == "cut":
        return [(req.id, req.plane.frame(), w3.Region(req.outline))]
    if req.kind == "hole":
        if not req.entries:
            raise ValueError("final-through hole entries are unavailable")
        region = w3.Region(CircleContour(center=(0.0, 0.0), diameter=req.diameter))
        return [(f"{req.id}:{index + 1}", Frame.make(entry, req.direction), region)
                for index, entry in enumerate(req.entries)]
    raise ValueError("final-through supports only explicit cut and hole openings")


def check_final_through(actual: Any, reference: Any, req: Any, *,
                        budget: ThroughBudget | None = None) -> dict[str, Any]:
    """Return bounded measurements; callers must reject every non-passed result.

    Both material operands are exact BReps. One cap is the declared entry plane;
    the other is beyond conservative material bounds only along the removal
    direction (a hole's finite tool extent: just past the tool's end).
    Behind-entry material does not turn a valid through cut blind.
    Mere face/edge contact between different void solids never joins them.
    """
    budget = budget if budget is not None else ThroughBudget()
    result: dict[str, Any] = {"schema": SCHEMA, "requirement_id": req.id, "status": "not_evaluated",
                              "semantics": "a positive-volume void solid connects the material-free declared entry to a removal-forward exterior cap within the original opening footprint",
                              **opening_catalog(req)}
    try:
        budget.begin()
        if not req.through:
            raise ValueError("final-through requires a stated through opening")
        for material in (actual, reference):
            _bounded_valid(material, budget)
            if len(_parts(material, TopAbs_SOLID, 2)) != 1 or _mass(material, surface=False) <= 0:
                raise ValueError("final-through material must be one valid positive-volume solid")
        if req.kind == "hole" and len(req.entries) > budget.max_openings - budget.openings:
            raise ValueError("final-through opening limit exceeded")
        openings = _openings(req)
        if not openings:
            raise ValueError("final-through openings are unavailable")
        if len(openings) > budget.max_openings - budget.openings:
            raise ValueError("final-through opening limit exceeded")
        for index, (identity, frame, region) in enumerate(openings):
            budget.opening()
            if sum(len(loop) for loop in region.loops) > budget.max_edges:
                raise ValueError("final-through footprint complexity limit exceeded")
            a, b = _extent(actual, frame, budget), _extent(reference, frame, budget)
            # Cut frame.z is the outward normal (removal is negative); a hole's
            # frame.z already is its drilling direction. Preserve the profile's
            # original frame and never require cutting material behind entry.
            if req.kind == "cut":
                extent = min(0.0, a[0], b[0])
                guard = max(1.0, abs(extent) * 1e-6)
                low, high, entry_cap_index = extent - guard, 0.0, 1
                removal_direction = [-value for value in frame.z]
            elif req.extent is not None:
                # A finite tool (K11 extent) is the hole's own domain: the cap sits just past the tool's end, in the
                # air or cavity it opens into, never inside a far wall the list keeps beyond it.
                low, high, entry_cap_index = 0.0, req.extent + max(1e-3, req.extent * 1e-6), 0
                removal_direction = list(frame.z)
            else:
                extent = max(0.0, a[1], b[1])
                guard = max(1.0, extent * 1e-6)
                low, high, entry_cap_index = 0.0, extent + guard, 0
                removal_direction = list(frame.z)
            if high - low > budget.max_extent_mm:
                raise ValueError("final-through axial query limit exceeded")
            caps = [_cap(region, frame, station, budget) for station in (low, high)]
            make_window = BRepPrimAPI_MakePrism(caps[0], gp_Vec(*(v * (high - low) for v in frame.z)))
            if not make_window.IsDone():
                raise ValueError("final-through query window could not be built")
            window = make_window.Shape()
            _bounded_valid(window, budget)
            if _mass(window, surface=False) <= 0:
                raise ValueError("final-through query window has no positive volume")
            row = result["instances"][index]
            row.update(origin=list(frame.origin), axis=list(frame.z), window_stations_mm=[low, high],
                       entry_cap_index=entry_cap_index, removal_direction=removal_direction,
                       window_caps_area_mm2=[_mass(cap, surface=True) for cap in caps],
                       bounds_role="entry plane and finite forward computation domain; not a sourced material span")
            row["reference"] = _query(reference, window, caps, budget, entry_cap_index)
            row["actual"] = _query(actual, window, caps, budget, entry_cap_index)
            budget.check()
        statuses = {row[side]["status"] for row in result["instances"] for side in ("reference", "actual")}
        budget.check()
        result["status"] = "failed" if "failed" in statuses else "not_evaluated" if "not_evaluated" in statuses else "passed"
    except Exception as exc:
        result["status"] = "not_evaluated"
        result["reason"] = str(exc)
        result["unavailable_sides"] = ["reference", "actual"]
        for row in result["instances"]:
            for side in ("reference", "actual"):
                if row[side]["status"] != "failed":
                    row[side].update(status="not_evaluated", reason=str(exc))
    finally:
        budget.end()
    if budget.elapsed_seconds >= budget.max_seconds:
        result.update(status="not_evaluated", reason="final-through cooperative deadline exceeded")
        for row in result["instances"]:
            for side in ("reference", "actual"):
                if row[side]["status"] != "failed":
                    row[side].update(status="not_evaluated", reason=result["reason"])
    result["budget"] = {"openings_used": budget.openings, "boolean_calls_used": budget.boolean_calls,
                         "active_query_seconds_used": budget.elapsed_seconds, "time_limit_seconds": budget.max_seconds,
                         "deadline_is_cooperative": True}
    try:
        return _record(result)
    except ValueError as exc:
        # Never leak NaN/signed-zero or lose the failed requirement's identity.
        return {"schema": SCHEMA, "requirement_id": req.id, "status": "not_evaluated",
                "reason": str(exc), **opening_catalog(req)}
