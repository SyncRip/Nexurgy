"""Independent oracle, imported-edits IE04: the vertical leg of an imported L-bracket thickened from 6 to 10 mm, inner
face fixed, growing outward.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Part frame unchanged. Horizontal leg [0,60] x [0,40] x [0,8] with two through holes R3.3 along Z at
(38.6, 12.3) and (38.6, 27.7); vertical leg x [x0, 6] x [0,40] x [0,50], inner face x = 6 (it faces the horizontal
leg), with one hole R4.25 along X at y = 20, z = 33.5 through the whole leg; every edge sharp. State ``base``: x0 = 0
(thickness 6); state ``out``: x0 = -4 (thickness 10, the outer face moved outward by 4).

    V(x0) = 40 * (60 * 8 + (6 - x0) * 50 - 6 * 8) - 2 * pi * 3.3^2 * 8 - pi * 4.25^2 * (6 - x0)
    V_base = 29280 - 174.24 pi - 108.375 pi,  V_out = 37280 - 174.24 pi - 180.625 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Y, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "IE04"
VERSION = "nexurgy.uc-case-oracle.IE04/1"
LH, W, TH, HV, XI = 60.0, 40.0, 8.0, 50.0, 6.0  # horizontal length, width, horizontal thickness, height, inner face
HHOLES, RHH = ((38.6, 12.3), (38.6, 27.7)), 3.3
VHOLE, RVH = (20.0, 33.5), 4.25
X0 = {"base": 0.0, "out": -4.0}
VOLUME = {s: W * (LH * TH + (XI - x0) * HV - XI * TH) - 2 * PI * RHH ** 2 * TH - PI * RVH ** 2 * (XI - x0)
          for s, x0 in X0.items()}


def bracket(j, state: str) -> None:
    x0 = X0[state]
    t = XI - x0
    j.volume(VOLUME[state])
    j.bbox((x0, 0, 0), (LH, W, HV))
    xz = ((0, 5, 0), (0, -1, 0), X)  # y = 5: u = x, v = z; clear of every hole
    j.section("y5", f"y=5 section (u = x, v = z): L outline, vertical leg x {x0:g}..6", xz,
              {"outline": [("seg", (x0, 0), (LH, 0)), ("seg", (LH, 0), (LH, TH)), ("seg", (LH, TH), (XI, TH)),
                           ("seg", (XI, TH), (XI, HV)), ("seg", (XI, HV), (x0, HV)), ("seg", (x0, HV), (x0, 0))]},
              LH * TH + t * HV - XI * TH)
    j.section("z4", f"z=4 section: {LH - x0:g} x 40 with the two holes R3.3", zplane(4.0),
              {"outline": rect(x0, 0, LH, W), "holes": [circle(h, RHH) for h in HHOLES]},
              (LH - x0) * W - 2 * PI * RHH ** 2)
    j.section("z20", f"z=20 section: vertical leg x {x0:g}..6 x y 0..40", zplane(20.0), {"leg": rect(x0, 0, XI, W)},
              t * W)
    for x in sorted({x0 + 1.0, 3.0}):
        j.section(f"x{x:g}", f"x={x:g} section (u = y, v = z): leg 40 x 50 with the hole R4.25 at (20, 33.5)",
                  ((x, 0, 0), X, Y), {"outline": rect(0, 0, W, HV), "hole": [circle(VHOLE, RVH)]},
                  W * HV - PI * RVH ** 2)
    for i, h in enumerate(HHOLES, 1):
        vertical_hole(j, f"base_hole{i}", h, RHH, 0.0, TH, (1.0, 4.0, 7.0))
    j.bore("leg_hole", "leg hole R4.25 along X at y=20, z=33.5", (0, *VHOLE), X, RVH, (x0 + 1.0, (x0 + XI) / 2, 5.0))
    j.column("leg_hole.through", f"leg hole open along X from {x0 - 1:g} to 61", (0, *VHOLE), X, x0 - 1, LH + 1, [])
    j.column("leg@z30", f"y=5, z=30 along X: leg material {x0:g}..6 only", (0, 5, 30), X, -10, LH + 1, [(x0, XI)])
    j.column("foot@z4", f"y=5, z=4 along X: material {x0:g}..60", (0, 5, 4), X, -10, LH + 1, [(x0, LH)])
    j.column("leg@y35", f"x={(x0 + XI) / 2:g}, y=35 along Z: leg material 0..50", ((x0 + XI) / 2, 35, 0), Z, -1,
             HV + 1, [(0.0, HV)])
    for p, mat, what in (((x0 + PROBE, 30, 45), True, "0.1 inside the outer face of the leg"),
                         ((x0 - PROBE, 30, 45), False, "0.1 outside the outer face of the leg"),
                         ((x0 - PROBE, 30, 4), False, "0.1 outside the outer face, at the foot"),
                         ((XI - PROBE, 30, 45), True, "0.1 inside the inner face of the leg"),
                         ((XI + PROBE, 30, 45), False, "0.1 outside the inner face of the leg"),
                         ((XI + PROBE, 30, TH + PROBE), False, "sharp inner corner (no fillet)"),
                         ((x0 + PROBE, 30, HV - PROBE), True, "sharp top outer edge of the leg"),
                         ((XI - PROBE, 30, HV + PROBE), False, "above the leg top"),
                         ((LH - PROBE, 30, TH - PROBE), True, "sharp end of the foot")):
        j.probe(p, mat, what)


TRUTH = {"base": lambda j: bracket(j, "base"), "out": lambda j: bracket(j, "out")}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
