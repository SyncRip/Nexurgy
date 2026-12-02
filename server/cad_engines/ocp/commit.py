"""CLEAN and COMMIT: the in-process kernel's normalisation after every op, on raw OCP shapes (R1 §1.2, §1.3).

The kernel (``app/cad/kernel.py``: build123d booleans with UnifySameDomain, ``_as_part``, ``_clean``, ``_commit``)
does this after every op that changes the part; ``run.Build`` applies it on every route, so face / edge counts and
the later edge selections match the kernel. Pure OCP + stdlib.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.ShapeFix import ShapeFix_Shape
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS_Compound, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape

from cad_engines import query
from cad_engines.protocol import MIN_VOLUME, PlanError, fail


def volume(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def valid(shape: TopoDS_Shape) -> bool:
    return bool(BRepCheck_Analyzer(shape).IsValid())


def solids(shape: TopoDS_Shape) -> list[TopoDS_Shape]:
    """The solids of ``shape`` in TopExp::MapShapes order, each once."""
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, found)
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


def compound(shapes: list[TopoDS_Shape]) -> TopoDS_Shape:
    """One shape as itself, several as a compound (the kernel's ``Compound(solids)``)."""
    if len(shapes) == 1:
        return shapes[0]
    out, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(out)
    for s in shapes:
        builder.Add(out, s)
    return out


def keep_solids(shape: TopoDS_Shape) -> TopoDS_Shape | None:
    """The kernel's ``_as_part``: the solids above MIN_VOLUME (one: that solid, several: a compound), None if none."""
    kept = [s for s in solids(shape) if volume(s) > MIN_VOLUME]
    return compound(kept) if kept else None


def clean(shape: TopoDS_Shape, history: Any = None) -> tuple[TopoDS_Shape, Any, dict | None]:
    """CLEAN: ``ShapeUpgrade_UnifySameDomain(s, True, True, True)`` + ``AllowInternalEdges(False)`` (OCCT default
    tolerances), its history merged into ``history`` (a BRepTools_History, mutated). On an exception the shape is kept
    and the third value is the ``clean_failed`` warning."""
    usd = ShapeUpgrade_UnifySameDomain(shape, True, True, True)
    usd.AllowInternalEdges(False)
    try:
        usd.Build()
        out = usd.Shape()
    except Exception as exc:  # OCP maps OCCT failures to plain exceptions; cleaning is best effort, as in the kernel
        return shape, history, {"code": "clean_failed", "details": {"message": f"{type(exc).__name__}: {exc}"}}
    if history is not None:
        history.Merge(usd.History())
    return out, history, None


def checked(shape: TopoDS_Shape, code: str, message: str) -> TopoDS_Shape:
    """A first-body tool as the kernel's tool-level check accepts it: one solid above MIN_VOLUME and valid, else
    ``code`` (sweep_failed, loft_failed, coil_failed, ...)."""
    if len(solids(shape)) != 1 or volume(shape) <= MIN_VOLUME or not valid(shape):
        raise fail(code, message)
    return shape


@dataclass
class Committed:
    shape: TopoDS_Shape  # the body after COMMIT
    made: TopoDS_Shape  # after the sliver drop and CLEAN, before ShapeFix: the shape ``history`` describes
    history: Any  # the op's BRepTools_History merged with CLEAN's, or None
    fixed: bool  # ShapeFix repaired an invalid result (warning solid_fixed)
    warnings: list[dict] = field(default_factory=list)  # [{"code", "details"}]


def commit(shape: TopoDS_Shape, history: Any = None, boolean: bool = False, surface: bool = False) -> Committed:
    """COMMIT (kernel ``_as_part`` + ``_clean`` + ``_commit``): for a ``boolean`` result keep the solids above
    MIN_VOLUME (none: ``empty_result``) and CLEAN; volume <= MIN_VOLUME: ``empty_result``; invalid:
    ``ShapeFix_Shape`` (still invalid: ``invalid_solid``, else warning ``solid_fixed``); several solids: warning
    ``multiple_solids`` (the plan goes on, as the kernel's does). A ``surface`` op's result that holds a face outside
    every solid (``query.body_kind``) has no volume rule: invalid -> ShapeFix_Shape (its ShapeFix_Shell /
    ShapeFix_Face), still invalid -> ``invalid_surface``, else warning ``surface_fixed``; any other result (a solid,
    or nothing: ``empty_result``) is COMMITted as above."""
    if surface and query.body_kind(shape) == "surface":
        return _commit_surface(shape, history)
    warnings = []
    if boolean:
        kept = keep_solids(shape)
        if kept is None:
            raise fail("empty_result", "operation leaves no material")
        shape, history, warning = clean(kept, history)
        warnings += [warning] if warning else []
    made = shape
    if volume(shape) <= MIN_VOLUME:
        raise fail("empty_result", "operation leaves no material")
    fixed = not valid(shape)
    if fixed:
        try:
            fixer = ShapeFix_Shape(shape)
            fixer.Perform()
            shape = fixer.Shape()
        except Exception as exc:  # ShapeFix itself can throw on a broken shape: still invalid
            raise fail("invalid_solid", f"operation produced an invalid solid ({type(exc).__name__})") from exc
        if not valid(shape):
            raise fail("invalid_solid", "operation produced an invalid solid")
        warnings.append({"code": "solid_fixed", "details": None})
    n = len(solids(shape))
    if n > 1:
        warnings.append({"code": "multiple_solids", "details": {"solids": n}})
    return Committed(shape, made, history, fixed, warnings)


def _commit_surface(shape: TopoDS_Shape, history: Any) -> Committed:
    made, fixed = shape, not valid(shape)
    if fixed:
        try:
            fixer = ShapeFix_Shape(shape)
            fixer.Perform()
            shape = fixer.Shape()
        except Exception as exc:  # ShapeFix itself can throw on a broken shape: still invalid
            raise fail("invalid_surface", f"operation produced an invalid surface ({type(exc).__name__})") from exc
        if not valid(shape):
            raise fail("invalid_surface", "operation produced an invalid surface")
    return Committed(shape, made, history, fixed, [{"code": "surface_fixed", "details": None}] if fixed else [])


def prepare_base(shape: TopoDS_Shape) -> tuple[TopoDS_Shape, list[dict]]:
    """``input.prepare: "base"`` (kernel ``import_step_solid`` + ``load_base``): several solids are fused (one
    BRepAlgoAPI_Fuse, sliver drop, CLEAN twice as build123d's fuse then ``clean()``); an invalid base is repaired by
    ShapeFix (warning ``base_fixed``) or kept as is (warning ``base_invalid``)."""
    parts = solids(shape)
    if not parts:
        raise PlanError("invalid_request", "the base holds no solid")
    shape = parts[0]
    if len(parts) > 1:
        args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
        args.Append(parts[0])
        for s in parts[1:]:
            tools.Append(s)
        alg = BRepAlgoAPI_Fuse()
        alg.SetArguments(args)
        alg.SetTools(tools)
        alg.SetRunParallel(True)
        alg.Build()
        kept = keep_solids(alg.Shape()) if alg.IsDone() else None
        if kept is None:
            raise PlanError("invalid_request", f"fusing the {len(parts)} base solids failed or left no material")
        shape = clean(clean(kept)[0])[0]
    if valid(shape):
        return shape, []
    try:
        fixer = ShapeFix_Shape(shape)
        fixer.Perform()
        if valid(fixer.Shape()):
            return fixer.Shape(), [{"code": "base_fixed", "details": None}]
    except Exception:  # the unrepaired base is kept, as the kernel keeps it
        pass
    return shape, [{"code": "base_invalid", "details": None}]
