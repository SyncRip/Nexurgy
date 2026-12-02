"""Shell of the ``ocp`` route (R1 §2.12, kernel ``shell`` / ``_thick_solid``; the faces of a direction are the shared
``query.outermost_planar``). OCP + stdlib only.
"""

from __future__ import annotations

from typing import Any

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeThickSolid
from OCP.GeomAbs import GeomAbs_Intersection
from OCP.TopTools import TopTools_ListOfShape

from cad_engines import history, query
from cad_engines.ocp import Context, Made, boolean, name
from cad_engines.ocp.commit import clean, keep_solids, solids, valid, volume
from cad_engines.protocol import fail

OFFSET_TOL = 1e-4  # BRepOffset tolerance (build123d offset_3d default)


def _faces(faces: list) -> TopTools_ListOfShape:
    out = TopTools_ListOfShape()
    for f in faces:
        out.Append(f)
    return out


def _thick(solid: Any, openings: list, t: float, walls: list[tuple[list, float]], api: list[str]):
    """OCCT thick solid: walls given -> BRepOffset_MakeOffset with SetOffsetOnFace (kernel ``_thick_solid``), else
    BRepOffsetAPI_MakeThickSolid.MakeThickSolidByJoin (build123d ``offset_3d``, Kind.INTERSECTION); skin mode,
    intersection, intersection joins, internal edges removed; a negative-volume result reversed."""
    if walls:
        mk = BRepOffset_MakeOffset()
        mk.Initialize(solid, -t, OFFSET_TOL, BRepOffset_Skin, True, False, GeomAbs_Intersection, False, True)
        for f in openings:
            mk.AddFace(f)
        for faces, ti in walls:
            for f in faces:
                mk.SetOffsetOnFace(f, -ti)
        mk.MakeThickSolid()
        if not mk.IsDone():
            raise RuntimeError(f"offset error {getattr(mk.Error(), 'name', mk.Error())}")
    else:
        mk = BRepOffsetAPI_MakeThickSolid()
        mk.MakeThickSolidByJoin(solid, _faces(openings), -t, OFFSET_TOL, BRepOffset_Skin, True, False,
                                GeomAbs_Intersection, True)
        mk.Build()
    api.append(name(type(mk)))
    out = mk.Shape()
    if volume(out) < 0:
        out.Reverse()
    return out


def shell(o: dict, body: Any, ctx: Context, api: list[str]) -> Made:
    """``shell`` {"thickness", "open": [D, ...], "walls": [{"normal", "thickness"}, ...]} on the raw ``body`` (one
    solid; kernel ``shell``). Open faces and per-face walls by ``query.outermost_planar``; :func:`_thick`; no open face:
    the body minus that offset (ONE cut + CLEAN). The result must be valid with volume < before - 1e-7, else
    shell_failed. Face history: ``history.offset_record`` (geometric, as the kernel). No CLEAN for an open shell."""
    parts = solids(body)
    if len(parts) != 1:
        raise fail("shell_failed", f"a shell needs one solid; the part has {len(parts)}")
    solid, t = parts[0], float(o["thickness"])
    openings = [f for i, d in enumerate(o.get("open") or []) for f in query.outermost_planar(solid, d, f"open[{i}]")]
    walls = [(query.outermost_planar(solid, w["normal"], f"walls[{i}]"), float(w["thickness"]))
             for i, w in enumerate(o.get("walls") or [])]
    before = volume(solid)
    try:
        raw = _thick(solid, openings, t, walls, api)
        if not openings:  # nothing removed: the thick solid is only the inner offset; the hollow is the rest
            raw = clean(boolean(BRepAlgoAPI_Cut, solid, [raw], "shell_failed", api).Shape())[0]
    except Exception as exc:
        raise fail("shell_failed", f"shell of {t:g} mm failed; try a thinner wall, fewer open faces or move fillets "
                                   f"after the shell ({type(exc).__name__}: {exc})") from exc
    result = keep_solids(raw)
    if result is None or volume(result) >= before - 1e-7 or not valid(result):
        raise fail("shell_failed", f"shell of {t:g} mm gave no valid hollow solid (wall thicker than the part?)")
    try:  # OCCT keeps no usable face record for a thick solid; it is read from the geometry
        record = history.offset_record(solid, result)
    except Exception:  # the faces then follow by signature, as in the kernel
        record = None
    return Made(result, record, extra={"opened": len(openings)})
