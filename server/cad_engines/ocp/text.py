"""Text of the ``ocp`` route (R1 §2.11, kernel ``text`` + ``text_geometry.text_faces``): glyphs from ``OCP.StdPrs``
(``Font_BRepFont`` / ``Font_BRepTextBuilder`` are not exposed in OCP 7.9.3.1), one prism per glyph face, one boolean.
OCP + stdlib only.
"""

from __future__ import annotations

from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Ax3, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.Graphic3d import Graphic3d_HorizontalTextAlignment, Graphic3d_VerticalTextAlignment
from OCP.NCollection import NCollection_Utf8String
from OCP.StdPrs import StdPrs_BRepFont, StdPrs_BRepTextBuilder
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopTools import TopTools_IndexedMapOfShape

from cad_engines.ocp import Context, Made, boolean, direction, name, point
from cad_engines.ocp.commit import compound
from cad_engines.ocp.features import check_change
from cad_engines.protocol import fail


def _area(face) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return props.Mass()


def glyph_faces(path: str, index: int, string: str, size: float, api: list[str]) -> list:
    """The glyph faces of one line of ``string`` in the XY plane, em height ``size``, the outline's optimal box
    centred on the origin (``text_geometry.text_faces``); TopExp order, each face once. Raises text_failed."""
    font = StdPrs_BRepFont()
    if not font.Init(NCollection_Utf8String(path), float(size), int(index)):
        raise fail("text_failed", "the font file cannot be loaded")
    shape = StdPrs_BRepTextBuilder().Perform(font, NCollection_Utf8String(string), gp_Ax3(),
                                             Graphic3d_HorizontalTextAlignment.Graphic3d_HTA_LEFT,
                                             Graphic3d_VerticalTextAlignment.Graphic3d_VTA_BOTTOM)
    if shape is None or shape.IsNull():
        raise fail("text_failed", "the font gave no outline for the text")
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    if box.IsVoid():
        raise fail("text_failed", "the font gave no outline for the text")
    api += [name(StdPrs_BRepFont), name(StdPrs_BRepTextBuilder)]
    lo, hi = box.CornerMin(), box.CornerMax()
    shift = gp_Trsf()
    shift.SetTranslation(gp_Vec(-(lo.X() + hi.X()) / 2.0, -(lo.Y() + hi.Y()) / 2.0, 0.0))
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape.Moved(TopLoc_Location(shift)), TopAbs_FACE, found)
    if not found.Extent():
        raise fail("text_failed", "the font gave no outline for the text")
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


def text(o: dict, body: Any, ctx: Context, api: list[str]) -> Made:
    """``text`` {"plane", "string", "font": {"path", "sha256", "index"}, "size", "depth", "backoff"} on the raw
    ``body`` (kernel ``text``). ``ctx.font(o)`` is the job folder's font file, checked against its SHA-256 by run.Build
    (invalid_request font_hash_mismatch). Glyph faces (:func:`glyph_faces`) placed by the plane frame (engraved: moved
    ``backoff`` along +normal), each extruded depth*normal (raised) or -(|depth| + backoff)*normal (engraved), ONE
    Fuse / Cut, then ``features.check_change`` (raised letters that form new solids, or a volume change below
    0.99*area*|depth| - 1e-6 -> text_missed, details expected_mm3 / changed_mm3; no material left: COMMIT's
    empty_result). Trace extras: glyphs, block [dx, dy] (the glyphs' box, as the kernel's detail), glyph_area."""
    pl, depth = o["plane"], float(o["depth"])
    glyphs = glyph_faces(str(ctx.font(o)), o["font"]["index"], o["string"], o["size"], api)
    area = sum(_area(g) for g in glyphs)
    n = gp_Vec(direction(pl["normal"]))
    origin = point(pl["origin"])
    length = abs(depth) + (float(o["backoff"]) if depth < 0 else 0.0)
    if depth < 0:
        origin = origin.Translated(n.Multiplied(float(o["backoff"])))
    place = gp_Trsf()
    place.SetTransformation(gp_Ax3(origin, direction(pl["normal"]), direction(pl["xdir"])))
    place.Invert()
    loc, vec = TopLoc_Location(place), n.Multiplied(length if depth > 0 else -length)
    try:
        tools = [BRepPrimAPI_MakePrism(g.Moved(loc), vec).Shape() for g in glyphs]
    except Exception as exc:
        raise fail("text_failed", f"the text could not be extruded: {type(exc).__name__}: {exc}") from exc
    api.append(name(BRepPrimAPI_MakePrism))
    alg = boolean(BRepAlgoAPI_Fuse if depth > 0 else BRepAlgoAPI_Cut, body, tools, "text_failed", api)
    check_change(body, alg.Shape(), area * abs(depth), depth > 0, "text_missed")
    block = compound(glyphs)
    BRepTools.Clean_s(block)
    bb = Bnd_Box()
    BRepBndLib.Add_s(block, bb, True)  # the kernel's build123d bounding_box(optimal=False)
    x0, y0, _, x1, y1, _ = bb.Get()
    return Made(alg.Shape(), alg.History(), boolean=True, tools=tools,
                extra={"glyphs": len(glyphs), "block": [round(x1 - x0, 6), round(y1 - y0, 6)],
                       "glyph_area": round(area, 6)})
