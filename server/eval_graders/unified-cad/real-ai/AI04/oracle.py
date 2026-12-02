"""Independent oracle for real-AI family AI04 (rail slider block with a bottom T-slot, 4 through holes and the
approved-default C1 chamfer on the four top outer edges); acceptance runbook section 11, matrix group real_ai_requests.

Truth is written here from the frozen request (request.txt) as analytic numbers and outlines, never from a shape
built by the system. Measurement primitives (sections matched both ways, rays, probes 0.1 mm off true boundaries,
plane checks) come from ``validation/unified-cad/oracle.py`` (``Judge``), which imports neither ``app.*`` nor
``cad_engines.*``; nor does this file.

Frame (frozen): origin at the centre of the bottom face, length 60 along X, width 40 along Y, height 20 along +Z.
Approved default: the four top outer edges carry the general-note chamfer C1 (1 mm x 45 deg); every other edge is sharp.

    V = 60*40*20 - 60*(8*5 + 16*5) - 4*pi*2.75^2*20 - (100*d^2 - 4/3*d^3),  d = 1
      = 40701.3333... - 605*pi

(the four top-edge chamfer prisms d^2/2 * perimeter 200, minus the four mitred corner overlaps d^3/3).

``python oracle.py <step>`` prints the verdict as JSON.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np

_BASE_PATH = Path(__file__).resolve().parents[2] / "oracle.py"
_spec = importlib.util.spec_from_file_location("uc_base_oracle", _BASE_PATH)
B = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("uc_base_oracle", B)
_spec.loader.exec_module(B)

FAMILY = "AI04"
VERSION = "nexurgy.real-ai-oracle.AI04/1"
PI, PROBE = math.pi, B.PROBE
D = 1.0  # approved default chamfer leg (general note C1)
HOLES = ((20.0, 13.0), (-20.0, 13.0), (-20.0, -13.0), (20.0, -13.0))
RH = 2.75
VOLUME = 60 * 40 * 20 - 60 * (8 * 5 + 16 * 5) - 4 * PI * RH * RH * 20 - (100 * D * D - 4 / 3 * D ** 3)
BBOX = ((-30.0, -20.0, 0.0), (30.0, 20.0, 20.0))
HOLE_AREA = 4 * PI * RH * RH


def _holes() -> list:
    return [B.circle(h, RH) for h in HOLES]


def _yz_outline() -> dict:
    """The x = const section (u = y, v = z) away from the holes: block with the bottom T-slot and the top chamfers."""
    s = B.seg
    return {
        "bottom_left": [s((-20, 0), (-4, 0))], "neck_left": [s((-4, 0), (-4, 5))], "step_left": [s((-4, 5), (-8, 5))],
        "head_left": [s((-8, 5), (-8, 10))], "slot_roof": [s((-8, 10), (8, 10))], "head_right": [s((8, 10), (8, 5))],
        "step_right": [s((8, 5), (4, 5))], "neck_right": [s((4, 5), (4, 0))], "bottom_right": [s((4, 0), (20, 0))],
        "side_right": [s((20, 0), (20, 20 - D))], "chamfer_right": [s((20, 20 - D), (20 - D, 20))],
        "top": [s((20 - D, 20), (-20 + D, 20))], "chamfer_left": [s((-20 + D, 20), (-20, 20 - D))],
        "side_left": [s((-20, 20 - D), (-20, 0))],
    }


def truth(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    yz_area = 40 * 20 - (8 * 5 + 16 * 5) - D * D  # two chamfer triangles d^2/2 each
    for x in (-27.0, 0.0, 27.0):
        j.section(f"x{x:g}", f"x={x:g} section: 40x20 with the bottom T-slot (neck 8x5, head 16x5) and C1 top chamfers",
                  ((x, 0.0, 0.0), B.X, B.Y), _yz_outline(), yz_area)
    for sid, z, cap, rects, area in (
            ("z0", 0.0, True, [(-30, -20, 30, -4), (-30, 4, 30, 20)], 2 * 60 * 16),
            ("z2.5", 2.5, False, [(-30, -20, 30, -4), (-30, 4, 30, 20)], 2 * 60 * 16),
            ("z7.5", 7.5, False, [(-30, -20, 30, -8), (-30, 8, 30, 20)], 2 * 60 * 12),
            ("z15", 15.0, False, [(-30, -20, 30, 20)], 60 * 40),
            ("z19.5", 19.5, False, [(-29.5, -19.5, 29.5, 19.5)], 59 * 39),
            ("z20", 20.0, True, [(-29, -19, 29, 19)], 58 * 38)):
        pieces = {f"outline{i}": B.rect(*r) for i, r in enumerate(rects)}
        pieces["holes"] = _holes()
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: outline with the 4 holes R{RH:g}", B.zplane(z), pieces,
                  area - HOLE_AREA, cap)
    for i, (hx, hy) in enumerate(HOLES):
        hid = f"hole{i + 1}"
        j.bore(hid, f"{hid} R{RH:g} at ({hx:g},{hy:g})", (hx, hy, 0.0), B.Z, RH, (2.0, 10.0, 18.0))
        j.column(f"{hid}.through", f"{hid} through z 0..20", (hx, hy, 0.0), B.Z, -1, 21, [])
        for z in (PROBE, 20 - PROBE):  # sharp rims, top and bottom
            B.rim_probes(j, hid, hx, hy, RH, z)
    # T-slot: vertical material runs and the slot running through along X
    j.column("slot.centre", "(0,0): slot void z 0..10, roof at z=10", (0, 0, 0), B.Z, -1, 21, [(10, 20)])
    for y in (-6.0, 6.0):
        j.column(f"slot.head_y{y:g}", f"(0,{y:g}): neck wall z 0..5, head void z 5..10", (0, y, 0), B.Z, -1, 21,
                 [(0, 5), (10, 20)])
    for y in (-10.0, 10.0):
        j.column(f"slot.outside_y{y:g}", f"(0,{y:g}): full height outside the slot", (0, y, 0), B.Z, -1, 21, [(0, 20)])
    for y, z, runs in ((0.0, 2.5, []), (0.0, 7.5, []), (6.0, 7.5, []), (6.0, 2.5, [(-30, 30)]), (0.0, 15.0, [(-30, 30)])):
        j.column(f"slot.along_y{y:g}_z{z:g}", f"line along X at y={y:g}, z={z:g} (slot open at both ends)",
                 (0, y, z), B.X, -31, 31, runs)
    for s in (-1, 1):
        for p, mat, what in (((0, s * (4 - PROBE), 2.5), False, "neck, 0.1 inside its wall"),
                             ((0, s * (4 + PROBE), 2.5), True, "0.1 outside the neck wall"),
                             ((0, s * (8 - PROBE), 7.5), False, "head, 0.1 inside its wall"),
                             ((0, s * (8 + PROBE), 7.5), True, "0.1 outside the head wall"),
                             ((0, s * 6, 5 - PROBE), True, "0.1 below the head floor (neck step)"),
                             ((0, s * 6, 5 + PROBE), False, "0.1 above the head floor"),
                             ((0, s * (4 + PROBE), PROBE), True, "sharp neck mouth edge"),
                             ((0, s * (8 - PROBE), 10 - PROBE), False, "sharp head roof corner")):
            j.probe(p, mat, what)
    j.probe((0, 0, 10 - PROBE), False, "slot, 0.1 below the roof")
    j.probe((0, 0, 10 + PROBE), True, "0.1 above the slot roof")
    # sharp vertical and bottom edges (no extra fillet / chamfer)
    for x, y in ((30, 20), (-30, 20), (-30, -20), (30, -20)):
        sx, sy = math.copysign(30 - PROBE, x), math.copysign(20 - PROBE, y)
        j.probe((sx, sy, 10), True, "0.1 inside a vertical edge (sharp)")
        j.probe((sx, sy, PROBE), True, "0.1 inside a bottom corner (sharp)")
    for p in ((0, 20 - PROBE, PROBE), (0, -20 + PROBE, PROBE), (30 - PROBE, 12, PROBE), (-30 + PROBE, -12, PROBE)):
        j.probe(p, True, "0.1 inside a bottom edge (sharp)")
    # the C1 chamfers are flat 45 deg planes on all four top outer edges
    ws, sx, sy = (0.2, 0.5, 0.8), (-25, -10, 0, 10, 25), (-15, -5, 0, 5, 15)
    for side, n, pts in (
            ("y+", (0, 1, 1), [(s, 20 - w, 20 - D + w) for s in sx for w in ws]),
            ("y-", (0, -1, 1), [(s, -20 + w, 20 - D + w) for s in sx for w in ws]),
            ("x+", (1, 0, 1), [(30 - w, s, 20 - D + w) for s in sy for w in ws]),
            ("x-", (-1, 0, 1), [(-30 + w, s, 20 - D + w) for s in sy for w in ws])):
        j.planar(f"chamfer_{side}", f"top outer edge {side}: flat C1 (1 x 45 deg) chamfer plane", n, pts)
    for x, y in ((0, 20), (0, -20), (30, 0), (-30, 0)):
        inward = np.array([-np.sign(x), -np.sign(y), 0.0])
        p = np.array([x, y, 20.0]) + inward * (D + PROBE) + np.array([0, 0, -PROBE])
        j.probe(tuple(p), True, "0.1 inside the chamfer's inner edge on the top face")


def _read(path: Path):
    return B._read(path)


def _judge(solid, items: list) -> "B.Judge":
    j = B.Judge(solid, items)
    s = j.summary
    j.add("solid.valid", "BRepCheck_Analyzer validity", s["valid"], True, None, s["valid"])
    j.add("solid.shells", "one closed shell (no sealed internal void)", s["shells"], 1, None, s["shells"] == 1)
    j.add("solid.self_interference", "no self-interference (BOP check)", s["self_interference"], False, None,
          s["self_interference"] is False)
    j.add("solid.tolerance", "largest vertex / edge / face tolerance (no healing inflation)", s["max_tolerance"], 0.0,
          B.LIN, s["max_tolerance"] <= B.LIN)
    truth(j)
    return j


def check(step_path, *, frame_free: bool = True) -> dict:
    """Judge one STEP file; ``ok`` only when every item passes. ``diagnostic_frame_free`` (never part of ``ok``)
    re-judges the solid moved by the translation that puts its bbox centre on the truth's, to tell a misplaced
    correct shape from a wrong one."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    items: list[dict] = []
    out = {"ok": False, "family": FAMILY, "oracle": VERSION, "truth_volume": VOLUME, "items": items, "solid": {}}
    try:
        shape, declared = _read(Path(step_path))
    except Exception as e:  # noqa: BLE001 - an unreadable file is a rejection
        items.append(B._item("file.read", "one readable STEP model", f"{type(e).__name__}: {e}", "readable", None, False))
        return out
    items.append(B._item("file.length_unit", "length unit the file declares", declared, "mm", None, declared == "mm"))
    solids = B._subshapes(shape, TopAbs_SOLID)
    items.append(B._item("solid.count", "exactly one solid", len(solids), 1, None, len(solids) == 1))
    out["solid"]["count"] = len(solids)
    if len(solids) != 1:
        return out
    loose = len(B._subshapes(shape, TopAbs_FACE)) - len(B._subshapes(solids[0], TopAbs_FACE))
    items.append(B._item("file.loose_geometry", "faces outside the solid", loose, 0, None, loose == 0))
    solid = TopoDS.Solid_s(solids[0])
    j = _judge(solid, items)
    out["solid"].update({k: B._clean(v) for k, v in j.summary.items()})
    out["ok"] = all(i["ok"] for i in items)
    out["failed"] = [i["id"] for i in items if not i["ok"]]
    if frame_free and not out["ok"]:
        bb = j.summary["bbox"]
        want = [(a + b) / 2 for a, b in zip(BBOX[0], BBOX[1])]
        got = [(bb[k] + bb[k + 3]) / 2 for k in range(3)]
        shift = [w - g for w, g in zip(want, got)]
        if max(abs(v) for v in shift) > B.LIN:
            t = gp_Trsf()
            t.SetTranslation(gp_Vec(*shift))
            moved = TopoDS.Solid_s(BRepBuilderAPI_Transform(solid, t, True).Shape())
            items2: list[dict] = []
            _judge(moved, items2)
            out["diagnostic_frame_free"] = {"translation": B._clean(shift), "ok": all(i["ok"] for i in items2),
                                            "failed": [i["id"] for i in items2 if not i["ok"]]}
    return out


if __name__ == "__main__":
    print(json.dumps(check(sys.argv[1]), ensure_ascii=False, indent=1))
