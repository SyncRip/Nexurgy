"""Independent oracle for real-AI family AI05 (eccentric ellipse-to-circle transition duct through three frozen
sections, piecewise ruled, same-z wall 2 mm, both ends open); acceptance runbook section 11, group real_ai_requests.

Truth is the frozen law of request.txt, written here as numbers, never a shape built by the system. Measurement
primitives come from ``validation/unified-cad/oracle.py`` (``Judge``); neither file imports ``app.*`` or
``cad_engines.*``.

Law (frozen): every horizontal section at height z is an ellipse with centre (c(z), 0) and semi-axes a(z) along X,
b(z) along Y, linear between the control sections

    z = 0:  c = 0,  a = 30, b = 18
    z = 30: c = 5,  a = 22, b = 17      (a G0 crease is allowed here)
    z = 70: c = 14, a = 15, b = 15      (circle)

The inner wall at the same z is the concentric ellipse with semi-axes a-2, b-2 (same-z wall, not a normal offset).
Ring area pi*(a*b - (a-2)*(b-2)) = pi*(2a + 2b - 4) is linear in z on each piece, so

    V = pi * (30*(92+74)/2 + 40*(74+56)/2) = 5090*pi.

Checks: one valid solid, volume / bbox (cross-checks), the two end faces as elliptic / circular annuli, sections
every 5 mm (plus 29.5 / 30 / 30.5 around the crease) matched both ways against the analytic ellipses with their
areas, same-z radial rays every 0.5 mm in z in 16 directions (wall r_in(theta)..r_out(theta)), probes 0.1 mm off
the walls, an open centre line. A smooth (non-ruled) loft through the same three sections, a normal-offset wall or a
closed end fails.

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

FAMILY = "AI05"
VERSION = "nexurgy.real-ai-oracle.AI05/1"
PI, PROBE = math.pi, B.PROBE
WALL = 2.0
H = 70.0
VOLUME = 5090 * PI
BBOX = ((-30.0, -18.0, 0.0), (30.0, 18.0, 70.0))
DIRS16 = [(math.cos(t), math.sin(t), 0.0) for t in np.radians(np.arange(0, 360, 22.5))]


def law(z: float) -> tuple[float, float, float]:
    """(centre x, semi-axis a along X, semi-axis b along Y) of the outer section at height z."""
    if z <= 30:
        s = z / 30
        return 5 * s, 30 - 8 * s, 18 - s
    s = (z - 30) / 40
    return 5 + 9 * s, 22 - 7 * s, 17 - 2 * s


def _r(a: float, b: float, d) -> float:
    """Distance from an ellipse's centre to its boundary along the unit direction d (x, y)."""
    return a * b / math.sqrt((b * d[0]) ** 2 + (a * d[1]) ** 2)


def truth(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    stations = [0.0, 5, 10, 15, 20, 25, 29.5, 30, 30.5, 35, 40, 45, 50, 55, 60, 65, 70.0]
    for z in stations:
        c, a, b = law(z)
        cap = z in (0.0, H)
        j.section(f"z{z:g}", f"z={z:g} {'end face' if cap else 'section'}: outer ellipse ({a:g} x {b:g}) / inner "
                  f"({a - WALL:g} x {b - WALL:g}) about ({c:g},0)", B.zplane(z),
                  {"outer": [B.ellipse((c, 0), a, b)], "inner": [B.ellipse((c, 0), a - WALL, b - WALL)]},
                  PI * (2 * a + 2 * b - 4), cap)
    zs = np.arange(PROBE, H, 0.5)
    rays = []
    for z in zs:
        c, a, b = law(float(z))
        for d in DIRS16:
            rays.append(((c, 0.0, float(z)), d, (_r(a - WALL, b - WALL, d), _r(a, b, d))))
    j.radial("radial.dense", "same-z rays every 0.5 mm in z, 16 directions: wall from the inner to the outer ellipse "
             "(piecewise linear law, same-z wall 2)", rays)
    for z in (15.0, 50.0):
        c, a, b = law(z)
        for p, mat, what in (((c + a - PROBE, 0, z), True, "0.1 inside the outer wall on +X"),
                             ((c + a + PROBE, 0, z), False, "0.1 outside the outer wall on +X"),
                             ((c + a - WALL - PROBE, 0, z), False, "0.1 inside the bore on +X"),
                             ((c + a - WALL + PROBE, 0, z), True, "0.1 into the wall from the bore on +X"),
                             ((c - a + PROBE, 0, z), True, "0.1 inside the outer wall on -X"),
                             ((c, b - PROBE, z), True, "0.1 inside the outer wall on +Y"),
                             ((c, b + PROBE, z), False, "0.1 outside the outer wall on +Y"),
                             ((c, b - WALL - PROBE, z), False, "0.1 inside the bore on +Y")):
            j.probe(p, mat, f"z={z:g}: {what}")
    centre = [(law(float(z))[0], 0.0, float(z)) for z in np.arange(PROBE, H, 0.5)] + [(14.0, 0.0, H - PROBE)]
    j.count("bore.open", f"centre line (c(z), 0, z) void at {len(centre)} points (open end to end, not filled)",
            [p for p in centre if j.state(p) != "OUT"])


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
