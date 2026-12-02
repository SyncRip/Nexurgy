"""Independent oracle for real-AI family AI06 (bottle of revolution with body, arc shoulder and neck: exact outer and
inner r-z generatrices, closed 3 mm bottom, open mouth); acceptance runbook section 11, group real_ai_requests.

Truth is the frozen generatrices of request.txt as numbers, never a shape built by the system. Measurement
primitives come from ``validation/unified-cad/oracle.py`` (``Judge``); neither file imports ``app.*`` or
``cad_engines.*``.

Generatrices (r = distance from the Z axis, u = z - 80):

    outer r_o(z) = 30                      0 <= z <= 80
                 = 10 + sqrt(400 - u^2)    80 <= z <= zj = 80 + sqrt(396)   (arc, centre (10, 80), R20)
                 = 12                      zj <= z <= 120
    inner r_i(z) = 0 (solid bottom)        0 <= z < 3
                 = 28                      3 <= z <= 80
                 = 10 + sqrt(324 - u^2)    80 <= z <= 98                    (arc, centre (10, 80), R18)
                 = 10                      98 <= z <= 120

    V = pi * int (r_o^2 - r_i^2) dz, closed form below (``VOLUME``).

Checks: one valid solid, volume / bbox (cross-checks), the y=0 half-section matched both ways against both
generatrices (both sides of the axis) with its area, horizontal sections / end faces, same-z radial rays every 0.5 mm
in 8 directions, vertical material runs at r = 5 / 11 / 20 / 29, analytic surface normals on both shoulder arcs,
probes 0.1 mm off walls, bottom, mouth and the sharp corners.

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

FAMILY = "AI06"
VERSION = "nexurgy.real-ai-oracle.AI06/1"
PI, PROBE = math.pi, B.PROBE
U2 = math.sqrt(396.0)  # outer shoulder arc meets the neck r=12 at z = 80 + U2
ZJ = 80.0 + U2
PHI2 = math.degrees(math.acos(2.0 / 20.0))  # angle of that point on the outer arc


def r_o(z: float) -> float:
    if z <= 80:
        return 30.0
    if z <= ZJ:
        return 10.0 + math.sqrt(max(400.0 - (z - 80) ** 2, 0.0))
    return 12.0


def r_i(z: float) -> float:
    if z < 3:
        return 0.0
    if z <= 80:
        return 28.0
    if z <= 98:
        return 10.0 + math.sqrt(max(324.0 - (z - 80) ** 2, 0.0))
    return 10.0


def _volume() -> float:
    f_o = 500 * U2 - U2 ** 3 / 3 + 20 * (U2 / 2 * math.sqrt(400 - U2 * U2) + 200 * math.asin(U2 / 20))
    outer = 900 * 80 + f_o + 144 * (40 - U2)
    inner = 784 * 77 + (424 * 18 - 18 ** 3 / 3 + 20 * 81 * PI) + 100 * 22
    return PI * (outer - inner)


def _half_area() -> float:
    a_o = 30 * 80 + 10 * U2 + (U2 / 2 * math.sqrt(400 - U2 * U2) + 200 * math.asin(U2 / 20)) + 12 * (40 - U2)
    a_i = 28 * 77 + 10 * 18 + 81 * PI + 10 * 22
    return a_o - a_i


VOLUME = _volume()
BBOX = ((-30.0, -30.0, 0.0), (30.0, 30.0, 120.0))


def _profile() -> dict:
    """The y=0 section in (u, v) = (x, z): both mirrored half-profiles joined through the bottom."""
    s, a = B.seg, B.arc
    pieces = {"bottom": [s((-30, 0), (30, 0))], "floor": [s((-28, 3), (28, 3))]}
    for side, k in (("+", 1), ("-", -1)):
        pieces.update({
            f"body_outer{side}": [s((k * 30, 0), (k * 30, 80))],
            f"shoulder_outer{side}": [a((k * 10, 80), 20, 0, PHI2) if k > 0 else a((-10, 80), 20, 180 - PHI2, 180)],
            f"neck_outer{side}": [s((k * 12, ZJ), (k * 12, 120))],
            f"mouth{side}": [s((k * 10, 120), (k * 12, 120))],
            f"neck_inner{side}": [s((k * 10, 98), (k * 10, 120))],
            f"shoulder_inner{side}": [a((k * 10, 80), 18, 0, 90) if k > 0 else a((-10, 80), 18, 90, 180)],
            f"body_inner{side}": [s((k * 28, 3), (k * 28, 80))],
        })
    return pieces


def truth(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    j.section("y0", "y=0 half-sections: outer and inner generatrices on both sides of the axis",
              ((0.0, 0.0, 0.0), (0.0, -1.0, 0.0), B.X), _profile(), 2 * _half_area())
    for z, cap in ((0.0, True), (1.5, False), (40.0, False), (90.0, False), (99.0, False), (110.0, False),
                   (120.0, True)):
        ro, ri = r_o(z), r_i(z)
        pieces = {"outer": [B.circle((0, 0), ro)]}
        if ri > 0:
            pieces["inner"] = [B.circle((0, 0), ri)]
        j.section(f"z{z:g}", f"z={z:g} {'face' if cap else 'section'}: outer R{ro:.4f}" +
                  (f" / inner R{ri:.4f}" if ri > 0 else " (solid bottom)"), B.zplane(z), pieces,
                  PI * (ro * ro - ri * ri), cap)
    zs = np.arange(PROBE, 120, 0.5)
    j.radial("radial.dense", "same-z rays from the axis every 0.5 mm in z, 8 directions: material r_i(z)..r_o(z)",
             [((0.0, 0.0, float(z)), d, (r_i(float(z)), r_o(float(z)))) for z in zs for d in B.DIRS8])
    j.column("col.r5", "r=5: bottom 0..3 only, open to the mouth", (5, 0, 0), B.Z, -1, 121, [(0, 3)])
    j.column("col.r11", "r=11: bottom, then the neck wall from the inner shoulder arc to the mouth", (11, 0, 0), B.Z,
             -1, 121, [(0, 3), (80 + math.sqrt(323), 120)])
    j.column("col.r20", "r=20: bottom, then the shoulder wall between the arcs", (20, 0, 0), B.Z, -1, 121,
             [(0, 3), (80 + math.sqrt(224), 80 + math.sqrt(300))])
    j.column("col.r29", "r=29: body wall up to the outer shoulder arc", (0, 29, 0), B.Z, -1, 121,
             [(0, 80 + math.sqrt(39))])
    pts_o, pts_i = [], []
    for alpha in np.radians((0, 90, 180, 270)):
        ca, sa = math.cos(alpha), math.sin(alpha)
        for phi in np.radians((10, 30, 50, 70)):
            r = 10 + 20 * math.cos(phi)
            pts_o.append(((r * ca, r * sa, 80 + 20 * math.sin(phi)), (math.cos(phi) * ca, math.cos(phi) * sa,
                                                                       math.sin(phi))))
        for phi in np.radians((10, 30, 50, 70, 85)):
            r = 10 + 18 * math.cos(phi)
            pts_i.append(((r * ca, r * sa, 80 + 18 * math.sin(phi)), (-math.cos(phi) * ca, -math.cos(phi) * sa,
                                                                       -math.sin(phi))))
    j.normals("shoulder.outer.normal", "outer shoulder: torus about (r=10, z=80) R20", pts_o)
    j.normals("shoulder.inner.normal", "inner shoulder: concentric torus R18 (normal into the cavity)", pts_i)
    for p, mat, what in (((30 - PROBE, 0, 40), True, "body wall, 0.1 inside the outer surface"),
                         ((30 + PROBE, 0, 40), False, "0.1 outside the body"),
                         ((28 - PROBE, 0, 40), False, "cavity, 0.1 inside the body bore"),
                         ((28 + PROBE, 0, 40), True, "body wall, 0.1 off the bore"),
                         ((15, 0, 3 - PROBE), True, "bottom, 0.1 under the inner floor"),
                         ((15, 0, 3 + PROBE), False, "cavity, 0.1 above the inner floor"),
                         ((0, 0, 1.5), True, "closed bottom on the axis"),
                         ((0, 0, 120 - PROBE), False, "open mouth on the axis"),
                         ((0, 10 - PROBE, 110), False, "neck bore, 0.1 inside its wall"),
                         ((0, 10 + PROBE, 110), True, "neck wall, 0.1 off the bore"),
                         ((0, 12 - PROBE, 110), True, "neck wall, 0.1 inside the outer surface"),
                         ((0, 12 + PROBE, 110), False, "0.1 outside the neck"),
                         ((11, 0, 120 - PROBE), True, "neck wall 0.1 under the mouth face"),
                         ((30 - PROBE, 0, PROBE), True, "sharp outer bottom corner"),
                         ((28 - PROBE, 0, 3 + PROBE), False, "sharp inner floor corner"),
                         ((10 + PROBE, 0, 98 + PROBE), True, "sharp corner where the inner arc meets the neck bore"),
                         ((12 + PROBE, 0, ZJ + PROBE), False, "sharp neck root outside (no fillet)"),
                         ((12 - PROBE, 0, ZJ - PROBE), True, "neck root wall, 0.1 inside"),
                         ((10 + PROBE, 0, 120 - PROBE), True, "sharp mouth corner, inner"),
                         ((12 - PROBE, 0, 120 - PROBE), True, "sharp mouth corner, outer")):
        j.probe(p, mat, what)


def _judge(solid, items: list):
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
    re-judges the solid translated so its bbox centre sits on the truth's."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    items: list[dict] = []
    out = {"ok": False, "family": FAMILY, "oracle": VERSION, "truth_volume": VOLUME, "items": items, "solid": {}}
    try:
        shape, declared = B._read(Path(step_path))
    except Exception as e:  # noqa: BLE001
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
