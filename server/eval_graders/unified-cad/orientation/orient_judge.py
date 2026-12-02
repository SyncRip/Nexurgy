"""Shared judging layer of the orientation cases (OR01-OR04): the one-solid judgement of ``../case_judge.py``
(``check_single``) applied to the solid after it is moved so that its bounding box is centred in X and Y and its bottom
lies on Z = 0.

The orientation requests state sizes and directions of the part (front, back, left, right, top, length, width, height)
but no position, so the placement is not judged. Only a translation is removed, never a rotation or a mirror: every
direction the product's convention fixes (front -Y, up +Z, length +X, left -X as seen from the front; a long object
whose front is at one end of its length keeps front -Y with its length along Y) is judged in the file's own axes.
Imports: OCP, the standard library and ``case_judge`` (by name, from the parent folder; it loads ``../oracle.py``).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from case_judge import MEASUREMENT, LIN, Judge, base  # noqa: E402
from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform  # noqa: E402
from OCP.gp import gp_Trsf, gp_Vec  # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402


def placed(shape):
    """``shape`` moved so its bounding box is centred in X and Y with its lowest point on Z = 0, and the move."""
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    lo, hi = b.CornerMin(), b.CornerMax()
    move = (-(lo.X() + hi.X()) / 2, -(lo.Y() + hi.Y()) / 2, -lo.Z())
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(*move))
    return BRepBuilderAPI_Transform(shape, t, True).Shape(), [round(v, 6) for v in move]


def check_placed(path, truth, *, case: str, version: str, state: str | None = None) -> dict:
    """``case_judge.check_single`` of the placed solid: exactly one valid solid matching ``truth(j)``; ``ok`` only when
    every item passes. Returns ``{ok, case, state, oracle, items, failed, solid, moved_by}``."""
    items: list[dict] = []
    out = {"ok": False, "case": case, "state": state, "oracle": f"{version} (measurement: {MEASUREMENT})",
           "items": items, "failed": [], "solid": {}, "moved_by": None}
    try:
        shape, declared = base._read(Path(path))
    except Exception as e:  # noqa: BLE001 - OCCT raises its own types on corrupt data: an unreadable file is a rejection
        items.append(base._item("file.read", "one readable STEP model", f"{type(e).__name__}: {e}", "readable", None,
                                False))
        out["failed"] = ["file.read"]
        return out
    items.append(base._item("file.length_unit", "length unit the file declares (read as mm by OCCT)", declared, "mm",
                            None, declared == "mm"))
    solids = [TopoDS.Solid_s(s) for s in base._subshapes(shape, TopAbs_SOLID)]
    items.append(base._item("solid.count", "exactly one solid", len(solids), 1, None, len(solids) == 1))
    loose = len(base._subshapes(shape, TopAbs_FACE)) - sum(len(base._subshapes(s, TopAbs_FACE)) for s in solids)
    items.append(base._item("file.loose_geometry", "faces outside the solids", loose, 0, None, loose == 0))
    if len(solids) == 1:
        solid, out["moved_by"] = placed(solids[0])
        j = Judge(TopoDS.Solid_s(solid), items)
        s = j.summary
        j.add("solid.valid", "BRepCheck_Analyzer validity", s["valid"], True, None, s["valid"])
        j.add("solid.shells", "one closed shell (no sealed internal void)", s["shells"], 1, None, s["shells"] == 1)
        j.add("solid.self_interference", "no self-interference (BOP check)", s["self_interference"], False, None,
              s["self_interference"] is False)
        j.add("solid.tolerance", "largest vertex / edge / face tolerance (no healing inflation)", s["max_tolerance"],
              0.0, LIN, s["max_tolerance"] <= LIN)
        truth(j)
        out["solid"] = {k: base._clean(v) for k, v in s.items()}
    out["ok"] = all(i["ok"] for i in items)
    out["failed"] = [i["id"] for i in items if not i["ok"]]
    return out
