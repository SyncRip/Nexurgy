"""STEP application protocol of written files (generation reliability M, design §2.7) and the read-back checks of a
written file: protocol, colors and geometry (task 10-27-automatic-coloring design §0, §5).

Every STEP writer (part revisions through :func:`app.cad.occ.io.export_step_bytes`, assemblies and their part files
through :mod:`app.cad.assembly_step`) writes AP203 (``CONFIG_CONTROL_DESIGN``) unless AP214 is asked for. The protocol
of a file is read from its header ``FILE_SCHEMA`` (:mod:`app.cad.step_source`), never from a file name or extension,
and only a list of exactly one schema is a protocol (AP203 that also names ``SHAPE_APPEARANCE_LAYER_MIM`` is none).
A file in another protocol (an AP214 part STEP stored before this change and reused) is re-exported: OCCT reads it
(XCAF: product names, structure, placements and, in AP214, colors kept) and writes it again in the asked protocol; the
header is never edited. The re-export is checked: its FILE_SCHEMA names the protocol and its geometry is the source's
(:func:`geometry_equivalence`).

:func:`verify_colors` compares the color every face of a file shows with the color it should show (the body's or its
own, expected faces named by signature, never by index) within :data:`app.appearance.contract.RGB_TOLERANCE`. Only
same-kernel (OCCT) readback runs here; it is one check, not an external receiver.

Pure: no database, no storage.
"""

from __future__ import annotations

import io
import math
from typing import Any

from OCP.BRep import BRep_Builder
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_ReturnStatus
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS_Compound

from ..appearance.contract import RGB_TOLERANCE, channel_error, srgb_unit
from . import assembly_step as S
from .face_regions import (bounds, distance, face_distance, face_sig, faces_of, interior_points, match_faces, match_sigs,
                           sig_tolerance)
from .step_source import _header, length_units

DEFAULT_PROTOCOL = S.DEFAULT_PROTOCOL
STEP_PROTOCOLS = S.STEP_PROTOCOLS
StepProtocolError = S.StepAssemblyError
#: Sample points per face of the local geometry check.
LOCAL_POINTS = 3


def protocol_of(data: bytes) -> str | None:
    """``AP203`` / ``AP214`` / ``AP242`` / ``AP203e2`` read from the header's FILE_SCHEMA, None when unknown or when it
    names several schemas."""
    head = data[:16384].decode("latin-1", errors="replace")
    return _header(head).get("application_protocol")


def _one_shape(data: bytes) -> Any | None:
    """Every shape OCCT reads from STEP bytes as one (assembly instances placed); None when unreadable."""
    S._quiet()
    reader = STEPControl_Reader()
    try:
        if reader.ReadStream("check.step", io.BytesIO(S.normalize_p21(data)[0])) != IFSelect_ReturnStatus.IFSelect_RetDone:
            return None
    except Exception:  # pragma: no cover - reader raises rarely
        return None
    reader.TransferRoots()
    shape = reader.OneShape()
    return None if shape is None or shape.IsNull() else shape


def _solids(shape: Any | None) -> int:
    n = 0
    exp = TopExp_Explorer(shape, TopAbs_SOLID) if shape is not None else None
    while exp is not None and exp.More():
        n += 1
        exp.Next()
    return n


def solid_count(data: bytes) -> int:
    """Solids OCCT reads from STEP bytes (every instance of an assembly counts); 0 when unreadable."""
    return _solids(_one_shape(data))


def delivery_check(data: bytes, required: str, *, solids: int | None = None,
                   body_kind: str = "solid") -> dict[str, Any]:
    """Whether STEP bytes are a complete file in the ``required`` protocol (task 11-11 AC32): the ISO-10303-21 header
    and the ``END-ISO-10303-21;`` trailer (a truncated file has none), its FILE_SCHEMA naming exactly ``required`` and,
    for a solid body, at least one solid read back (``solids``: a count the caller already read; else read here, OCCT,
    caller holds the kernel lock). A file name or extension is never read. ``{status, protocol, complete, solids,
    problems}``."""
    text = data.strip()
    complete = text[:16].upper().startswith(b"ISO-10303-21") and text[-24:].upper().endswith(b"END-ISO-10303-21;")
    protocol = protocol_of(data)
    solids = 0 if not complete else solid_count(data) if solids is None else solids
    problems = [p for p, bad in (("truncated", not complete), ("protocol_mismatch", protocol != required),
                                 ("no_solid", complete and solids == 0 and body_kind == "solid")) if bad]
    return {"status": "failed" if problems else "passed", "required": required, "protocol": protocol,
            "complete": complete, "solids": solids, "problems": problems}


def read_back(data: bytes) -> dict[str, Any]:
    """The independent read-back facts of a written file: ``{protocol, file_schema, file_schemas, solids}``
    (``file_schemas``: every FILE_SCHEMA name)."""
    head = _header(data[:16384].decode("latin-1", errors="replace"))
    return {"protocol": head.get("application_protocol"), "file_schema": head.get("step_schema"),
            "file_schemas": head.get("file_schemas", []), "solids": solid_count(data)}


# --------------------------------------------------------------------------- #
# Colors
# --------------------------------------------------------------------------- #


def verify_colors(data: bytes, expected: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare the colors of a STEP file with ``expected``: ``[{"part": product name (None: the file's only part),
    "body": "#RRGGBB" | None, "faces": [{"sig": face signature, "srgb": "#RRGGBB"}]}]``. One rule for every face of every
    part: the color it shows as read back (its own, else that of the solid / shell holding it, else the part's) against
    the color it should show (an expected face, matched by signature in the read-back shape, its own; every other face
    of an expected part the body's; a part the list does not name none). Where in the file the body color sits is not
    checked (OCCT reads the body color of a part of several solids back on each solid), only what each face shows.
    Returns ``{status: passed | failed, checked (faces compared), max_channel_error, mismatches}``."""
    leaves = list(S.read_assembly(data).leaves.values())
    mismatches: list[dict[str, Any]] = []
    errors: list[float] = []

    def check(where: dict[str, Any], want: str | None, got: S.Color | None) -> None:
        if want is None and got is None:
            return
        if got is None:
            mismatches.append({**where, "code": "color_missing", "expected": want})
        elif want is None:
            mismatches.append({**where, "code": "color_unexpected", "actual": got.srgb})
        else:
            err = channel_error(want, got.rgb or srgb_unit(got.srgb))
            errors.append(err)
            if err > RGB_TOLERANCE:
                mismatches.append({**where, "code": "color_mismatch", "expected": want, "actual": got.srgb, "channel_error": round(err, 6)})

    named: dict[str, dict[str, Any]] = {}
    for exp in expected:
        name = exp.get("part")
        cands = [leaf for leaf in leaves if name is None or leaf.name == name]
        if len(cands) != 1:
            mismatches.append({"part": name, "code": "part_missing" if not cands else "part_ambiguous"})
            continue
        named[cands[0].key] = exp
    for leaf in leaves:
        exp = named.get(leaf.key, {})
        body = exp.get("body")
        want = [({"part": leaf.name, "target": "body", "face": i}, body) for i in range(len(faces_of(leaf.shape)))]
        faces = exp.get("faces") or []
        for f, i in zip(faces, match_faces(leaf.shape, [f["sig"] for f in faces])):
            where = {"part": leaf.name, "target": "face", "sig": f["sig"]}
            if i is None:
                mismatches.append({**where, "code": "face_unmatched"})
                continue
            want[i] = ({**where, "face": i}, f["srgb"])
        shown = {fc.index: fc.color for fc in leaf.face_colors}
        for i, (where, srgb) in enumerate(want):
            check(where, srgb, shown.get(i, leaf.color))
    return {"status": "failed" if mismatches else "passed", "checked": len(errors),
            "max_channel_error": round(max(errors, default=0.0), 6), "mismatches": mismatches}


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #


def _volume(shape: Any) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def _area(faces: list[Any]) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(_boundary(faces), props)
    return float(props.Mass())


def _boundary(faces: list[Any]) -> Any:
    """Faces as one compound: distances to it are distances to the boundary (a point inside a solid is not at
    distance 0)."""
    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    for f in faces:
        builder.Add(comp, f)
    return comp


def _local(src: tuple[list[Any], list[list[Any]]], dst: tuple[list[Any], list[list[Any]]], tol: float,
           ctol: float) -> tuple[float, int, list[list[Any]]]:
    """Sample points on every face of ``src`` against the boundary of ``dst`` (each given as its faces and their
    signatures): the face of ``dst`` with the same signature first, the whole boundary when there is none or the point
    misses it (a face split or merged in the other copy). Returns (largest distance, points checked, signatures of the
    faces whose points miss)."""
    (src_faces, src_sigs), (dst_faces, dst_sigs) = src, dst
    boundary = None
    worst, checked, missed = 0.0, 0, []
    for face, sig, i in zip(src_faces, src_sigs, match_sigs(dst_sigs, src_sigs, ctol)):
        for p in interior_points(face, LOCAL_POINTS):
            d = face_distance(p, dst_faces[i], tol) if i is not None else math.inf
            if d > tol:
                boundary = boundary if boundary is not None else _boundary(dst_faces)
                d = distance(p, boundary)
            checked += 1
            worst = max(worst, d)
            if d > tol:
                missed.append(sig)
                break
    return worst, checked, missed


def shape_equivalence(a: Any, b: Any, *, tol: float | None = None) -> dict[str, Any]:
    """Whether two shapes (mm) are the same geometry: solid count, volume (``occ.io.volume_slack``, the readback's rule,
    named in ``volume_mm3.rule``), box (``tol``) and the local
    check both ways (points on the faces of each on the boundary of the other within ``tol``, default 1e-7 of the box
    diagonal, at least 1e-5 mm). Faces may be split or merged differently; a hole moved inside the same box and volume
    fails. Surface results (faces outside every solid, :func:`cad_engines.query.free_faces`; task
    11-05-surface-body-lifecycle) need no solid: the volume is that of their solids and the area of their free faces is
    compared too, within max(1e-6 A, ``tol`` × free-edge length)."""
    from cad_engines.query import free_edges, free_faces

    from .occ.io import VOLUME_SLACK_RULE, volume_slack
    from .occ.props import length
    from .occ.topo import compound, solids

    (alo, ahi), (blo, bhi) = bounds(a), bounds(b)
    tol = max(1e-5, 1e-7 * math.dist(alo, ahi)) if tol is None else tol
    free_a, free_b = free_faces(a), free_faces(b)
    surface = bool(free_a or free_b)
    sa, sb = (compound(solids(a)), compound(solids(b))) if surface else (a, b)
    va, vb = _volume(sa), _volume(sb)
    slack = max(volume_slack(sa, va), volume_slack(sb, vb), 1e-12)
    box = max(max(abs(x - y) for x, y in zip(alo, blo)), max(abs(x - y) for x, y in zip(ahi, bhi)))
    fa, fb = faces_of(a), faces_of(b)
    sides = (fa, [face_sig(f) for f in fa]), (fb, [face_sig(f) for f in fb])
    ctol = sig_tolerance(a)
    d_ab, n_ab, miss_ab = _local(sides[0], sides[1], tol, ctol)
    d_ba, n_ba, miss_ba = _local(sides[1], sides[0], tol, ctol)
    checks = {
        "solids": {"a": _solids(a), "b": _solids(b)},
        "volume_mm3": {"a": round(va, 6), "b": round(vb, 6), "slack": round(slack, 9), "rule": VOLUME_SLACK_RULE},
        "bbox": {"max_difference_mm": round(box, 9)},
        "local": {"points": n_ab + n_ba, "max_distance_mm": round(max(d_ab, d_ba), 9), "missed_faces": (miss_ab + miss_ba)[:20]},
    }
    tests = [("solids", checks["solids"]["a"] == checks["solids"]["b"] and (checks["solids"]["a"] > 0 or bool(free_a and free_b))),
             ("volume", abs(va - vb) <= slack),
             ("bbox", box <= tol), ("local", not miss_ab and not miss_ba)]
    if surface:
        aa, ab = _area(free_a), _area(free_b)
        checks["free_area_mm2"] = {"a": round(aa, 6), "b": round(ab, 6)}
        rim = max(length(compound(free_edges(a))), length(compound(free_edges(b))))
        tests.append(("free_area", abs(aa - ab) <= max(1e-6 * max(aa, ab), tol * rim, 1e-12)))
    failed = [k for k, ok in tests if not ok]
    return {"status": "failed" if failed else "passed", "failed": failed, "tolerance_mm": tol, **checks}


StepRead = tuple[Any | None, list[dict[str, Any]]]


def read_step(data: bytes) -> StepRead:
    """The one shape OCCT reads from STEP bytes (None: unreadable) and the length units the file declares."""
    return _one_shape(data), [{"name": n, "mm": mm} for n, mm in length_units(data.decode("latin-1", errors="replace"))]


def read_equivalence(a: StepRead, b: StepRead) -> dict[str, Any]:
    """:func:`shape_equivalence` of two :func:`read_step` reads, after their units: each must declare at most one
    length unit and a known one (OCCT reads both in mm); an unreadable file fails."""
    (sa, ua), (sb, ub) = a, b
    units = {"a": ua, "b": ub}
    if sa is None or sb is None:
        return {"status": "failed", "failed": ["unreadable"], "units": units}
    out = shape_equivalence(sa, sb)
    if not all(len(u) <= 1 and all(x["mm"] is not None for x in u) for u in (ua, ub)):
        out["failed"] = ["units", *out["failed"]]
        out["status"] = "failed"
    return {**out, "units": units}


def geometry_equivalence(a: bytes, b: bytes) -> dict[str, Any]:
    """:func:`read_equivalence` of two STEP files."""
    return read_equivalence(read_step(a), read_step(b))


# --------------------------------------------------------------------------- #
# Re-export
# --------------------------------------------------------------------------- #


def reexport(data: bytes, protocol: str = DEFAULT_PROTOCOL) -> bytes:
    """STEP bytes read by OCCT and written again in ``protocol`` (names, structure, placements and, in AP214, colors
    kept). The written file is checked: its FILE_SCHEMA list is exactly the protocol's (:func:`assembly_step.write_doc`)
    and its geometry is the source's (:func:`geometry_equivalence`). Raises :class:`StepProtocolError`:
    ``step_unreadable`` when OCCT cannot read the source, ``step_protocol_unmet`` when the written file is not in the
    protocol or its geometry is not the source's."""
    norm, _ = S.normalize_p21(data)
    S._quiet()
    doc, _tool = S._new_doc()
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    try:
        status = reader.ReadStream("source.step", io.BytesIO(norm))
    except Exception as exc:  # pragma: no cover - reader raises rarely
        raise StepProtocolError("step_unreadable", f"the STEP reader failed: {exc}") from exc
    if status != IFSelect_ReturnStatus.IFSelect_RetDone or not reader.Transfer(doc):
        raise StepProtocolError("step_unreadable", "OCCT cannot read the source STEP for a re-export")
    name = _header(norm[:16384].decode("latin-1", errors="replace")).get("file_name") or "model"
    out = S.write_doc(doc, name=name, protocol=protocol)
    geometry = geometry_equivalence(data, out)
    if geometry["status"] != "passed":
        raise StepProtocolError("step_protocol_unmet", f"the {protocol} re-export does not hold the source geometry "
                                f"({', '.join(geometry['failed'])})", {"required": protocol, "geometry": geometry})
    return out


__all__ = ["DEFAULT_PROTOCOL", "STEP_PROTOCOLS", "StepProtocolError", "delivery_check", "geometry_equivalence",
           "protocol_of", "read_back",
           "reexport", "shape_equivalence", "solid_count", "verify_colors"]
