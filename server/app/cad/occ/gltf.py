"""Binary glTF (GLB) of one shape with OCCT's ``RWGltf_CafWriter``, as build123d's ``export_gltf`` wrote it.

The shape is turned from OCCT's +Z up to glTF's +Y up (a -90° rotation about world X on a new handle; the caller's
shape is not moved; build123d composed it inside the shape's own placement, the same for the unplaced shapes of a
build), meshed unless its faces already carry a triangulation at least as fine as ``tolerance`` (so a GLB written
after :func:`app.cad.meshing.shape_mesh_json` reuses that mesh), put alone into an XCAF document (length unit mm, no
names) and written by the parallel writer with forced UV export. The triangulation is removed
from the shape afterwards (``BRepTools::Clean``), as build123d did. OCCT's console messages below failures are muted.

A surface result (faces outside every solid, :func:`cad_engines.query.body_kind`; task 11-05-surface-body-lifecycle)
has no inside: :func:`surface_layers` makes every face material ``doubleSided`` and adds its free edges as a LINES node
``free_edges`` (``asset.extras.body_kind`` = ``surface``). A solid's GLB is unchanged.
"""

from __future__ import annotations

import copy
import json
import math
import os
import struct
import tempfile
from typing import Any

import numpy as np

from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf
from OCP.Message import Message, Message_Gravity, Message_ProgressRange
from OCP.RWGltf import RWGltf_CafWriter
from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
from OCP.TColStd import TColStd_IndexedDataMapOfStringString
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_DocumentTool

from cad_engines.query import body_kind

from . import topo

#: The face material of a surface result where OCCT wrote none (both sides render) and its free-edge layer.
SURFACE_MATERIAL = {"name": "surface", "doubleSided": True,
                    "pbrMetallicRoughness": {"baseColorFactor": [0.8, 0.82, 0.85, 1.0], "metallicFactor": 0.0, "roughnessFactor": 0.62}}
FREE_EDGE_MATERIAL = {"name": "free_edges", "emissiveFactor": [0.96, 0.62, 0.04],
                      "pbrMetallicRoughness": {"baseColorFactor": [0.96, 0.62, 0.04, 1.0], "metallicFactor": 0.0, "roughnessFactor": 1.0}}
#: The node rotation of :func:`_y_up` (-90 degrees about X) as a glTF quaternion.
_Y_UP_QUAT = [-math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)]


def _y_up() -> TopLoc_Location:
    trsf = gp_Trsf()
    trsf.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), math.radians(-90))
    return TopLoc_Location(trsf)


def export_glb_bytes(shape: Any, tolerance: float, angular_tolerance: float) -> bytes:
    """GLB bytes of ``shape`` (linear deflection ``tolerance`` mm, angular ``angular_tolerance`` rad)."""
    s = topo.shape_of(shape)
    placed = s.Moved(_y_up())
    if not BRepTools.Triangulation_s(placed, tolerance):
        BRepMesh_IncrementalMesh(placed, tolerance, True, angular_tolerance, True)
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    app = XCAFApp_Application.GetApplication_s()
    app.NewDocument(TCollection_ExtendedString("MDTV-XCAF"), doc)
    app.InitDocument(doc)
    XCAFDoc_DocumentTool.SetLengthUnit_s(doc, 0.001)
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    tool.SetAutoNaming_s(False)
    tool.AddShape(placed, False)
    tool.UpdateAssemblies()
    for printer in Message.DefaultMessenger_s().Printers():
        printer.SetTraceLevel(Message_Gravity.Message_Fail)
    with tempfile.TemporaryDirectory(prefix="partroute-glb-") as tmp:
        path = os.path.join(tmp, "model.glb")
        writer = RWGltf_CafWriter(TCollection_AsciiString(path), True)
        writer.SetParallel(True)
        writer.SetForcedUVExport(True)
        ok = writer.Perform(doc, TColStd_IndexedDataMapOfStringString(), Message_ProgressRange())
        BRepTools.Clean_s(placed)
        if not ok:
            raise RuntimeError("glTF writer failed")
        with open(path, "rb") as fh:
            glb = fh.read()
    return surface_layers(glb, s, tolerance, angular_tolerance) if body_kind(s) == "surface" else glb


def surface_layers(glb: bytes, shape: Any, tolerance: float, angular_tolerance: float) -> bytes:
    """``glb`` (OCCT's GLB of ``shape``) with both sides of its faces rendered (every material ``doubleSided``, and
    :data:`SURFACE_MATERIAL` on a primitive without one) and the free edges of ``shape`` (:func:`cad_engines.query.free_edges`,
    polylines of :func:`app.cad.meshing.edge_polyline` at the same deflections) as a LINES node ``free_edges`` placed
    like the faces (metres, the :func:`_y_up` rotation)."""
    from cad_engines.query import free_edges

    from ..meshing import edge_polyline

    js_len = struct.unpack_from("<I", glb, 12)[0]
    doc = json.loads(glb[20:20 + js_len])
    bin_at = 20 + js_len
    blob = bytearray(glb[bin_at + 8:bin_at + 8 + struct.unpack_from("<I", glb, bin_at)[0]]) if len(glb) > bin_at else bytearray()
    mats = doc.setdefault("materials", [])
    for m in mats:
        m["doubleSided"] = True
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            if "material" not in prim:
                if not mats or mats[-1].get("name") != SURFACE_MATERIAL["name"]:
                    mats.append(copy.deepcopy(SURFACE_MATERIAL))
                prim["material"] = len(mats) - 1
    segs: list[list[float]] = []
    for edge in free_edges(topo.shape_of(shape)):
        pts = edge_polyline(edge, tolerance, angular_tolerance)
        for a, b in zip(pts, pts[1:]):
            segs += [a, b]
    if segs:
        pos = np.asarray(segs, np.float32) * np.float32(0.001)
        blob.extend(b"\0" * (-len(blob) % 4))
        views, accessors = doc.setdefault("bufferViews", []), doc.setdefault("accessors", [])
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": pos.nbytes, "target": 34962})
        blob.extend(pos.tobytes())
        accessors.append({"bufferView": len(views) - 1, "componentType": 5126, "count": len(pos), "type": "VEC3",
                          "min": pos.min(axis=0).tolist(), "max": pos.max(axis=0).tolist()})
        mats.append(copy.deepcopy(FREE_EDGE_MATERIAL))
        meshes = doc.setdefault("meshes", [])
        meshes.append({"name": "free_edges", "primitives": [{"attributes": {"POSITION": len(accessors) - 1}, "mode": 1,
                                                             "material": len(mats) - 1}]})
        nodes = doc.setdefault("nodes", [])
        nodes.append({"name": "free_edges", "mesh": len(meshes) - 1, "rotation": _Y_UP_QUAT})
        doc["scenes"][doc.get("scene", 0)]["nodes"].append(len(nodes) - 1)
    blob.extend(b"\0" * (-len(blob) % 4))
    doc["buffers"] = [{**(doc.get("buffers") or [{}])[0], "byteLength": len(blob)}]
    doc["asset"].setdefault("extras", {}).update(body_kind="surface", free_edge_segments=len(segs) // 2)
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    return (struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(blob)) + struct.pack("<II", len(js), 0x4E4F534A)
            + js + struct.pack("<II", len(blob), 0x004E4942) + bytes(blob))
