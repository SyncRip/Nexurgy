"""STEP and BREP read / write of plain OCP shapes, the single-part STEP import and the export artifacts of a build.

- File helpers are :mod:`cad_engines.occ_io`'s (the workers' own, one implementation): :func:`read_step` /
  :func:`read_brep` read a path; :func:`read_brep_bytes` / :func:`brep_bytes` are the in-memory BREP form;
  :func:`read_step_bytes` is :func:`app.cad.assembly_step.read_shape` (one shape, a multi-solid file kept a compound).
- :func:`import_step_solid` reads STEP bytes into one solid the way the kernel imports a base: several solids are
  fused (one ``BRepAlgoAPI_Fuse``, solids under 1e-9 mm³ dropped, then two ``ShapeUpgrade_UnifySameDomain`` passes as
  build123d's fuse and ``clean()``; :mod:`cad_engines.ocp.commit`); returns ``(shape, solid_count)``. Failures raise
  :class:`StepImportError` (``code`` ``base_import_failed``, ``message``).
- :func:`export_step_bytes` writes one shape through the shared XCAF writer of :mod:`app.cad.assembly_step`
  (:data:`STEP_TIMESTAMP`, product named after the shape type: ``SOLID`` / ``COMPOUND``), after :func:`step_writable`.
  Identical geometry gives identical bytes.
- :func:`step_writable` / :func:`writable_copy`: the shape as STEP can carry it (faces on an offset of a periodic
  B-spline rewritten on the B-spline approximation; :func:`cad_engines.occ_io.writable_copy`).
- :func:`step_readback_problems` lists what differs between a shape and the shape its STEP bytes read back as.
- :func:`volume_slack` is the one volume tolerance between two realizations of one B-rep (:data:`VOLUME_SLACK_RULE`),
  for that readback and for ``step_protocol.shape_equivalence``.
- :func:`export_artifacts` is the STEP, GLB and ``mesh_json`` of one shape (``mesh_json`` first, so the GLB reuses its
  triangulation).
"""

from __future__ import annotations

import io
from typing import Any

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepTools import BRepTools
from OCP.IFSelect import IFSelect_ReturnStatus
from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
from OCP.STEPControl import STEPControl_Reader
from OCP.TopoDS import TopoDS_Shape

from cad_engines.occ_io import read_brep, read_step, writable_copy  # noqa: F401  (re-exported: the one implementation)

from ..assembly_step import STEP_TIMESTAMP  # noqa: F401  (re-exported: the writer's fixed header timestamp)
from ..results import BuildArtifacts
from . import topo

__all__ = ["STEP_TIMESTAMP", "StepImportError", "brep_bytes", "export_artifacts", "export_step_bytes",
           "import_step_solid", "read_brep", "read_brep_bytes", "read_step", "read_step_bytes",
           "step_readback_problems", "step_writable", "VOLUME_SLACK_RULE", "volume_slack", "writable_copy"]

#: The frozen volume rule (RQ-04 / D10), named in the reports that apply it: two realizations of one B-rep within its
#: tolerance differ in volume by at most max(1e-6 |V|, its largest B-rep tolerance × its surface area).
VOLUME_SLACK_RULE = "volume-slack/1: max(1e-6*V, max_brep_tolerance*area)"


def volume_slack(shape: Any, volume: float) -> float:
    """The allowed volume difference (mm³) of ``shape`` (of volume ``volume``) and another realization of it
    (:data:`VOLUME_SLACK_RULE`)."""
    from cad_engines.history import face_props

    return max(1e-6 * abs(volume), ShapeAnalysis_ShapeTolerance().Tolerance(shape, 1) * face_props(shape)[3])


class StepImportError(Exception):
    """A STEP base that cannot be imported as a solid (``code`` = ``base_import_failed``)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.code = "base_import_failed"
        self.message = message


def read_brep_bytes(data: bytes) -> TopoDS_Shape:
    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, io.BytesIO(data), BRep_Builder())
    if shape.IsNull():
        raise ValueError("the BREP does not read")
    return topo.downcast(shape)


def brep_bytes(shape: Any) -> bytes:
    buf = io.BytesIO()
    BRepTools.Write_s(topo.shape_of(shape), buf)
    return buf.getvalue()


def read_step_bytes(data: bytes) -> TopoDS_Shape:
    from ..assembly_step import read_shape

    return topo.downcast(read_shape(data))


def import_step_solid(data: bytes) -> tuple[TopoDS_Shape, int]:
    """Read STEP bytes into one solid (several solids are fused); returns ``(shape, solid_count)``. Raises
    :class:`StepImportError` when no solid can be read."""
    from cad_engines.ocp.commit import clean, keep_solids

    if not data.lstrip()[:16].upper().startswith(b"ISO-10303-21"):
        raise StepImportError("not a STEP file (missing ISO-10303-21 header)")
    reader = STEPControl_Reader()
    try:
        status = reader.ReadStream("base.step", io.BytesIO(data))
    except Exception as exc:
        raise StepImportError(f"cannot read STEP: {exc}") from exc
    if status != IFSelect_ReturnStatus.IFSelect_RetDone:
        raise StepImportError(f"cannot read STEP (status {status.name})")
    reader.TransferRoots()
    raw = reader.OneShape()
    if raw is None or raw.IsNull():
        raise StepImportError("STEP file contains no shapes")
    solids = topo.solids(raw)
    if not solids:
        raise StepImportError("STEP file contains no solid bodies (surfaces/meshes cannot be a base)")
    if len(solids) == 1:
        return solids[0], 1
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.TopTools import TopTools_ListOfShape

    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(solids[0])
    for s in solids[1:]:
        tools.Append(s)
    fuse = BRepAlgoAPI_Fuse()
    fuse.SetArguments(args)
    fuse.SetTools(tools)
    fuse.SetRunParallel(True)
    fuse.Build()
    kept = keep_solids(fuse.Shape()) if fuse.IsDone() else None
    if kept is None:
        raise StepImportError("fusing the STEP solids gave an empty result")
    return topo.downcast(clean(clean(kept)[0])[0]), len(solids)


def step_writable(shape: Any) -> TopoDS_Shape:
    """``shape`` as STEP can carry it: the converted copy when a face lies on an offset of a periodic B-spline (see
    :func:`cad_engines.occ_io.writable_copy`), else the shape itself. The build applies it to the final solid, so the
    metrics, face map and mesh describe the B-rep the STEP holds."""
    return writable_copy(topo.shape_of(shape))[0]


def export_step_bytes(shape: Any, protocol: str = "AP203") -> bytes:
    """STEP bytes of one shape in ``protocol`` (AP203 by default, AP214 on request): the shared XCAF writer of
    :mod:`app.cad.assembly_step`, product named after the shape type (``SOLID``, ``COMPOUND``)."""
    from ..assembly_step import write_part

    s = topo.shape_of(shape)
    return write_part(step_writable(s), s.ShapeType().name.removeprefix("TopAbs_"), protocol=protocol)


def step_readback_problems(shape: Any, data: bytes, volume: float | None = None) -> list[str]:
    """What differs between a solid and the solid its STEP bytes read back as (the stored file must be the checked
    geometry): validity (the first invalid face located), the solid and shell counts, and the volume beyond
    :func:`volume_slack` (``VOLUME_SLACK_RULE``): two realizations of one B-rep within its tolerance differ by at most that.
    ``volume``: the solid's own when already measured (:func:`app.cad.occ.props.compute_metrics`). Both volumes are the
    same rule (:func:`app.cad.bounds.volume`, 1e-9 relative, far below the slack). Empty when they agree.

    A surface result (faces outside every solid, :func:`cad_engines.query.free_faces`; none on a solid, at once) is
    written as a shell-based surface model, where a lone face reads back inside a shell of its own: its face count and
    the area of its free faces are compared instead of the shell count, beyond max(1e-6 A, tolerance × free-edge
    length) as the volume, which is that of its solids only."""
    from cad_engines.history import face_props
    from cad_engines.query import free_edges, free_faces

    from ..assembly_step import read_shape
    from ..bounds import volume as precise_volume
    from .props import length

    mem = topo.shape_of(shape)
    try:
        back = topo.downcast(read_shape(data))
    except Exception as exc:
        return [f"the STEP does not read back ({exc})"]
    out: list[str] = []
    free = free_faces(mem)
    if not BRepCheck_Analyzer(back).IsValid():
        bad = next(((i, f) for i, f in enumerate(topo.faces(back), 1) if not BRepCheck_Analyzer(f).IsValid()), None)
        where = ""
        if bad is not None:
            cx, cy, cz, _ = face_props(bad[1])
            kind = BRep_Tool.Surface_s(bad[1]).DynamicType().Name().removeprefix("Geom_")
            where = f" at face #{bad[0]} ({kind}, centre ({cx:.3f}, {cy:.3f}, {cz:.3f}))"
        out.append(f"the STEP reads back as an invalid {'surface' if free else 'solid'}{where}")
    for what, built, read in (("solid", topo.solids(mem), topo.solids(back)),
                              ("face", topo.faces(mem), topo.faces(back)) if free else
                              ("shell", topo.shells(mem), topo.shells(back))):
        if len(built) != len(read):
            out.append(f"{len(read)} {what}(s) read back, {len(built)} built")
    if free:
        a_mem = sum(face_props(f)[3] for f in free)
        a_back = sum(face_props(f)[3] for f in free_faces(back))
        rim = length(topo.compound(free_edges(mem)))
        slack = max(1e-6 * a_mem, ShapeAnalysis_ShapeTolerance().Tolerance(mem, 1) * rim)
        if abs(a_back - a_mem) > slack:
            out.append(f"free-face area {a_back:.3f} mm² read back, {a_mem:.3f} mm² built (allowed ±{slack:.3g})")
        mem, back, volume = topo.compound(topo.solids(mem)), topo.compound(topo.solids(back)), None
    v_mem, v_back = precise_volume(mem) if volume is None else volume, precise_volume(back)
    slack = volume_slack(mem, v_mem)
    if abs(v_back - v_mem) > slack:
        out.append(f"volume {v_back:.3f} mm³ read back, {v_mem:.3f} mm³ built (allowed ±{slack:.3g}, "
                   f"{VOLUME_SLACK_RULE.split(':')[0]})")
    return out


def export_artifacts(shape: Any, tolerance: float = 0.05, angular_tolerance: float = 0.2,
                     face_props: list[tuple[float, float, float, float]] | None = None) -> BuildArtifacts:
    """STEP, GLB and mesh_json of one shape (mesh_json first, so the GLB reuses its triangulation; ``face_props`` as
    :func:`app.cad.meshing.shape_mesh_json` takes them). The shape goes to :mod:`app.cad.meshing` as given. Each export
    is timed as its request timing stage (``export_mesh``, ``export_glb``, ``export_step``; no-op without a scope)."""
    from .. import timings
    from ..meshing import shape_mesh_json
    from .gltf import export_glb_bytes

    with timings.stage("export_mesh"):
        mesh = shape_mesh_json(shape, tolerance, angular_tolerance, face_props)
    with timings.stage("export_glb"):
        glb = export_glb_bytes(shape, tolerance, angular_tolerance)
    with timings.stage("export_step"):
        step = export_step_bytes(shape)
    return BuildArtifacts(step=step, glb=glb, mesh_json=mesh)
