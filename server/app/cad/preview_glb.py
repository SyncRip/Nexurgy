"""Bounded preview GLB of one exact part file for the model stage (task 11-05-model-stage-layout, parent design §6).

The file's faces and edges are meshed with the helpers of :mod:`app.cad.meshing` (``face_triangles``,
``edge_polyline``) at a deflection proportional to the part's size, coarser than the saved revision's GLB, and packed
into one binary glTF 2.0 mesh with two primitives:

- TRIANGLES: ``POSITION`` and ``_FACE_ID`` (float32): the 1-based ``TopExp::MapShapes(TopAbs_FACE)`` index of the face
  each vertex belongs to; every face has its own vertices, in face order.
- LINES (when the part has edges): ``POSITION`` and ``_EDGE_ID``: the 1-based ``TopExp::MapShapes(TopAbs_EDGE)`` index;
  a degenerated edge has no segment but keeps its number.

These are the numbers diagnosis findings name for the same file (``cad_engines.protocol`` ENTITIES), so a finding's
faces / edges are highlighted by id. A BREP and its STEP export share the face order, not the edge order: the caller
records which file was meshed. Positions are mm with +Z up (the ``partroute-mesh/1`` frame); the root node scales by
0.001 and turns +Z up into glTF's +Y up, so any glTF viewer shows the part the right way. ``asset.extras`` carries
``{format, faces, edges, deflection_mm, source, face_origins}``: ``source`` the format meshed, ``face_origins`` the op
each face descends from (by face number - 1; None when unknown). A GLB over ``max_bytes`` is meshed again at the next
of the ``levels`` asked for (:data:`LOD`, finest first); past the last one :class:`TooLarge` is raised. Call while
holding ``KERNEL_LOCK`` (in-process OCP).
"""

from __future__ import annotations

import json
import struct
from typing import Any

import numpy as np

PREVIEW_FORMAT = "partroute-preview/1"
#: The frozen size bound of one preview (MS-A06).
MAX_BYTES = 2_000_000
#: (linear deflection as a fraction of the bounding-box diagonal, angular deflection rad), finest first.
LOD = ((0.002, 0.35), (0.008, 0.6), (0.03, 1.0))
#: glTF node matrix (column-major): mm -> m and +Z up -> +Y up.
_ROOT = [0.001, 0, 0, 0, 0, 0, -0.001, 0, 0, 0.001, 0, 0, 0, 0, 0, 1]
_FLOAT, _UINT = 5126, 5125


class TooLarge(ValueError):
    """Even the coarsest level of detail is over the bound."""


def mesh(data: bytes, fmt: str, *, levels: tuple[tuple[float, float], ...] = LOD, max_bytes: int = MAX_BYTES,
         face_origins: list[str | None] | None = None) -> tuple[bytes, dict[str, Any]]:
    """The preview GLB of the exact ``fmt`` (``brep`` | ``step``) bytes at the first of ``levels`` within
    ``max_bytes``, and ``{faces, edges, deflection_mm}``. ``face_origins`` go into the GLB when one per face."""
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from .meshing import edge_polyline, face_triangles, mesh_shape
    from .occ import io, props

    shape = io.read_brep_bytes(data) if fmt == "brep" else io.read_step_bytes(data)
    maps = {}
    for kind in (TopAbs_FACE, TopAbs_EDGE):
        maps[kind] = m = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, kind, m)
    faces = [maps[TopAbs_FACE].FindKey(i) for i in range(1, maps[TopAbs_FACE].Extent() + 1)]
    edges = [maps[TopAbs_EDGE].FindKey(i) for i in range(1, maps[TopAbs_EDGE].Extent() + 1)]
    diag = max(props.diagonal(shape), 1.0)
    origins = face_origins if face_origins and len(face_origins) == len(faces) else None
    for frac, ang in levels:
        tol = diag * frac
        BRepTools.Clean_s(shape)  # a stored (finer) triangulation would be kept by the mesher
        mesh_shape(shape, tol, ang)
        glb = pack([face_triangles(f) for f in faces], [edge_polyline(e, tol, ang) for e in edges],
                   extras={"deflection_mm": round(tol, 4), "source": fmt, "face_origins": origins})
        if len(glb) <= max_bytes:
            return glb, {"faces": len(faces), "edges": len(edges), "deflection_mm": round(tol, 4)}
    raise TooLarge(f"the preview is over {max_bytes} bytes at the coarsest level of detail")


def extras(glb: bytes) -> dict[str, Any]:
    """The ``asset.extras`` of a preview GLB (its JSON chunk only)."""
    (length,) = struct.unpack_from("<I", glb, 12)
    return json.loads(glb[20:20 + length])["asset"]["extras"]


def pack(faces: list[tuple[np.ndarray, np.ndarray]], edges: list[list[list[float]]], *,
         extras: dict[str, Any] | None = None) -> bytes:
    """GLB of per-face ``(positions (N,3), triangles (M,3))`` and per-edge polylines, numbered from 1 in list order,
    with ``extras`` added to ``asset.extras`` (module doc). Raises ValueError when no face has a triangle."""
    fp, fi, ft, base = [], [], [], 0
    for k, (pts, tris) in enumerate(faces, 1):
        if len(pts) and len(tris):
            fp.append(np.asarray(pts, np.float32))
            fi.append(np.full(len(pts), k, np.float32))
            ft.append(np.asarray(tris, np.uint32) + base)
            base += len(pts)
    if not fp:
        raise ValueError("no face has a triangulation")
    ep, ei, es, base = [], [], [], 0
    for k, pts in enumerate(edges, 1):
        if len(pts) >= 2:
            n = len(pts)
            ep.append(np.asarray(pts, np.float32))
            ei.append(np.full(n, k, np.float32))
            es.append(np.stack([np.arange(n - 1), np.arange(1, n)], axis=1).astype(np.uint32) + base)
            base += n
    blob, views, accessors = bytearray(), [], []

    def add(arr: np.ndarray, component: int, kind: str, target: int, minmax: bool = False) -> int:
        while len(blob) % 4:
            blob.append(0)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": arr.nbytes, "target": target})
        blob.extend(arr.tobytes())
        acc: dict[str, Any] = {"bufferView": len(views) - 1, "componentType": component, "count": int(arr.shape[0]),
                               "type": kind}
        if minmax:
            acc["min"], acc["max"] = arr.min(axis=0).tolist(), arr.max(axis=0).tolist()
        accessors.append(acc)
        return len(accessors) - 1

    def primitive(pos: list, ids: list, idx: list, name: str, mode: int) -> dict[str, Any]:
        p = add(np.concatenate(pos), _FLOAT, "VEC3", 34962, minmax=True)
        i = add(np.concatenate(ids), _FLOAT, "SCALAR", 34962)
        return {"attributes": {"POSITION": p, name: i}, "indices": add(np.concatenate(idx).reshape(-1), _UINT,
                                                                         "SCALAR", 34963), "mode": mode}

    prims = [primitive(fp, fi, ft, "_FACE_ID", 4)]
    if ep:
        prims.append(primitive(ep, ei, es, "_EDGE_ID", 1))
    while len(blob) % 4:
        blob.append(0)
    doc = {"asset": {"version": "2.0", "generator": "Nexurgy model stage",
                     "extras": {"format": PREVIEW_FORMAT, "faces": len(faces), "edges": len(edges), **(extras or {})}},
           "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "matrix": _ROOT}],
           "meshes": [{"primitives": prims}], "buffers": [{"byteLength": len(blob)}], "bufferViews": views,
           "accessors": accessors}
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    total = 12 + 8 + len(js) + 8 + len(blob)
    return (struct.pack("<III", 0x46546C67, 2, total) + struct.pack("<II", len(js), 0x4E4F534A) + js
            + struct.pack("<II", len(blob), 0x004E4942) + bytes(blob))


__all__ = ["LOD", "MAX_BYTES", "PREVIEW_FORMAT", "TooLarge", "extras", "mesh", "pack"]
