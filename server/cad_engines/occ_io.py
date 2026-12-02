"""OCP-level file I/O and self-measurement shared by the Python workers (no build123d/CadQuery imports)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools
from OCP.Geom import Geom_BSplineSurface, Geom_OffsetSurface, Geom_RectangularTrimmedSurface
from OCP.GeomConvert import GeomConvert
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID,
                        TopAbs_VERTEX, TopAbs_WIRE)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedMapOfShape

from cad_engines import query


#: protocol ENTITY_KINDS -> the TopAbs type their 1-based TopExp::MapShapes indices count (diagnose, inspect)
KINDS = {"vertex": TopAbs_VERTEX, "edge": TopAbs_EDGE, "wire": TopAbs_WIRE, "face": TopAbs_FACE,
         "shell": TopAbs_SHELL, "solid": TopAbs_SOLID}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_brep(path: Path) -> TopoDS_Shape:
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(path), BRep_Builder()) or shape.IsNull():
        raise ValueError(f"cannot read BREP {path.name}")
    return shape


def read_step(path: Path) -> TopoDS_Shape:
    """The shape of a STEP file (the API's stored revisions, another tool's output, an imported base)."""
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or reader.TransferRoots() < 1:
        raise ValueError(f"cannot read STEP {path.name}")
    shape = reader.OneShape()
    if shape.IsNull():
        raise ValueError(f"STEP {path.name} holds no shape")
    return shape


def measure(shape: TopoDS_Shape) -> dict:
    """The worker's self-report: solids, validity, the volume of its solids (a face has none), faces and the shape's
    own body kind (``query.body_kind``)."""
    solids, volume, ex = 0, 0.0, TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(ex.Current(), props)
        solids, volume = solids + 1, volume + props.Mass()
        ex.Next()
    return {"solids": solids, "valid": bool(BRepCheck_Analyzer(shape).IsValid()), "volume": volume,
            "faces": len(_faces(shape)), "body_kind": query.body_kind(shape)}


def write(shape: TopoDS_Shape, job_dir: Path, formats: list[str], stem: str = "model") -> list[dict]:
    out = []
    for fmt in formats:
        path = job_dir / f"{stem}.{fmt}"
        if fmt == "brep":
            ok = BRepTools.Write_s(shape, str(path))
        else:
            Interface_Static.SetCVal_s("write.step.schema", "AP214IS")
            Interface_Static.SetCVal_s("write.step.unit", "MM")
            w = STEPControl_Writer()
            ok = w.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone and w.Write(str(path)) == IFSelect_RetDone
        if not ok or not path.exists():
            raise RuntimeError(f"writing {fmt} failed")
        out.append({"format": fmt, "path": path.name, "sha256": sha256(path), "bytes": path.stat().st_size})
    return out


def _faces(shape: TopoDS_Shape) -> list:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, found)
    return [TopoDS.Face_s(found.FindKey(i)) for i in range(1, found.Extent() + 1)]


def _periodic_offset(f) -> bool:
    s = BRep_Tool.Surface_s(f)
    b = s.BasisSurface() if isinstance(s, Geom_OffsetSurface) else None
    return isinstance(b, Geom_BSplineSurface) and (b.IsUPeriodic() or b.IsVPeriodic())


def writable_copy(shape: TopoDS_Shape) -> tuple[TopoDS_Shape, BRepBuilderAPI_Copy | None]:
    """``shape`` as STEP can carry it (kernel ``step_writable`` / ``_writable_copy``): STEP has no periodic B-spline
    surface, so a face on an *offset* of a periodic B-spline (the inner wall of a shelled circle sweep) reads back with
    a broken seam. Such a face is rewritten on the B-spline approximation of its surface over its own parameter range
    (GeomConvert), its edges keeping their parameter curves. Returns ``(shape, None)`` when no face needs it, else
    ``(copy, copier)``: ``copier.ModifiedShape(sub)`` is each sub-shape's copy (face labels follow it)."""
    if not any(_periodic_offset(f) for f in _faces(shape)):
        return shape, None
    copier = BRepBuilderAPI_Copy(shape, True, False)
    builder = BRep_Builder()
    for f in _faces(copier.Shape()):
        if not _periodic_offset(f):
            continue
        fwd = TopoDS.Face_s(f.Oriented(TopAbs_FORWARD))
        loc = fwd.Location()
        u0, u1, v0, v1 = BRepTools.UVBounds_s(fwd)
        surface = GeomConvert.SurfaceToBSplineSurface_s(
            Geom_RectangularTrimmedSurface(BRep_Tool.Surface_s(fwd), u0, u1, v0, v1))
        ex = TopExp_Explorer(fwd, TopAbs_EDGE)
        while ex.More():
            e = TopoDS.Edge_s(ex.Current())
            tol = BRep_Tool.Tolerance_s(e)
            if BRep_Tool.IsClosed_s(e, fwd):  # a seam: both parameter curves, in edge orientation order
                c1 = BRep_Tool.CurveOnSurface_s(TopoDS.Edge_s(e.Oriented(TopAbs_FORWARD)), fwd, 0.0, 0.0)
                c2 = BRep_Tool.CurveOnSurface_s(TopoDS.Edge_s(e.Oriented(TopAbs_REVERSED)), fwd, 0.0, 0.0)
                builder.UpdateEdge(e, c1, c2, surface, loc, tol)
            else:
                builder.UpdateEdge(e, BRep_Tool.CurveOnSurface_s(e, fwd, 0.0, 0.0), surface, loc, tol)
            ex.Next()
        builder.UpdateFace(fwd, surface, loc, BRep_Tool.Tolerance_s(fwd))
        BRepLib.SameParameter_s(fwd, 1e-7, True)
        BRepLib.UpdateTolerances_s(fwd, False)
    return copier.Shape(), copier
