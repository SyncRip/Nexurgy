"""UC-AI02 independent oracle: flanged bushing with a hub keyway in the bore (fixture.json).

Frame (stated in the request): axis = Z, flange bottom face at z=0.
- flange R26, z 0..6; body R18, z 6..35 (total length 35);
- through bore R8 along the full length;
- keyway in the bore toward +Y, through z 0..35: side faces x = +-1.5 (width 3), flat floor y = 10 (2 deep from the
  bore's top line y = 8);
- all edges sharp.
Keyway area A = 30 - (1.5*sqrt(61.75) + 64*asin(1.5/8)) (strip |x|<=1.5 between the bore circle and y=10).
Volume = pi*(26^2*6 + 18^2*29 - 8^2*35) - 35*A = 11212*pi - 35*A.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai01_03_oracle_base import base, judge  # noqa: E402

PI, X, Y, Z = base.PI, base.X, base.Y, base.Z
arc, circle, seg, zplane = base.arc, base.circle, base.seg, base.zplane
YK = math.sqrt(64 - 1.5 ** 2)  # where the keyway sides meet the bore
A_KEY = 30 - (1.5 * YK + 64 * math.asin(1.5 / 8))
VOLUME = 11212 * PI - 35 * A_KEY
LO, HI = (-26.0, -26.0, 0.0), (26.0, 26.0, 35.0)
ANG = math.degrees(math.atan2(YK, 1.5))  # 79.193 deg
KEYED_BORE = [arc((0, 0), 8, 180 - ANG, 360 + ANG), seg((1.5, YK), (1.5, 10)), seg((1.5, 10), (-1.5, 10)),
              seg((-1.5, 10), (-1.5, YK))]


def truth(j) -> None:
    j.volume(VOLUME)
    j.bbox(LO, HI)
    bore_area = 64 * PI + A_KEY
    j.section("z3", "z=3 section: flange R26 with the keyed bore", zplane(3),
              {"flange": [circle((0, 0), 26)], "keyed_bore": KEYED_BORE}, 676 * PI - bore_area)
    j.section("z20", "z=20 section: body R18 with the keyed bore", zplane(20),
              {"body": [circle((0, 0), 18)], "keyed_bore": KEYED_BORE}, 324 * PI - bore_area)
    j.section("z0", "z=0 bottom face: flange R26 with the keyed bore", zplane(0),
              {"flange": [circle((0, 0), 26)], "keyed_bore": KEYED_BORE}, 676 * PI - bore_area, cap=True)
    j.section("z6", "z=6 flange shoulder: annulus R18..R26", zplane(6),
              {"flange_rim": [circle((0, 0), 26)], "body": [circle((0, 0), 18)]}, 352 * PI, cap=True)
    j.section("z35", "z=35 top face: R18 with the keyed bore", zplane(35),
              {"body": [circle((0, 0), 18)], "keyed_bore": KEYED_BORE}, 324 * PI - bore_area, cap=True)
    j.bore("bore", "bore R8 (rays 110..430 deg, clear of the keyway)", (0.0, 0.0, 0.0), Z, 8.0, (1, 3, 10, 20, 34),
           sweep=(110.0, 430.0))
    # keyway: floor, sides, through length
    j.column("key.floor_z20", "x=0, z=20 along +Y: keyway void to y=10, then wall 10..18", (0, 0, 20), Y, 0, 30,
             [(10, 18)])
    j.column("key.floor_z3", "x=0, z=3 along +Y: keyway void to y=10, then flange 10..26", (0, 0, 3), Y, 0, 30,
             [(10, 26)])
    j.column("key.opposite", "x=0, z=20 along -Y: plain bore, wall at r 8..18", (0, 0, 20), (0, -1, 0), 0, 30,
             [(8, 18)])
    r20, r3 = math.sqrt(18 ** 2 - 81), math.sqrt(26 ** 2 - 81)
    j.column("key.sides_z20", "y=9, z=20 along X: keyway |x|<=1.5 is the only void", (0, 9, 20), X, -20, 20,
             [(-r20, -1.5), (1.5, r20)])
    j.column("key.sides_z3", "y=9, z=3 along X: keyway |x|<=1.5 through the flange", (0, 9, 3), X, -30, 30,
             [(-r3, -1.5), (1.5, r3)])
    j.column("key.through", "x=0, y=9: keyway open over the full length z -1..36", (0, 9, 0), Z, -1, 36, [])
    for z in (0.5, 17.5, 34.5):
        j.probe((0.0, 10.1, z), True, f"keyway floor, 0.1 above y=10 (z={z:g})")
        j.probe((0.0, 9.9, z), False, f"keyway, 0.1 below its floor (z={z:g})")
    for x in (1.6, -1.6):
        j.probe((x, 9.0, 20.0), True, "0.1 outside a keyway side")
        j.probe((x - math.copysign(0.2, x), 9.0, 20.0), False, "0.1 inside a keyway side")
    # flange / body extents
    j.column("flange.thickness", "r=22: flange z 0..6 only", (22, 0, 0), Z, -1, 36, [(0, 6)])
    j.column("body.length", "r=13: material z 0..35", (-13, 0, 0), Z, -1, 36, [(0, 35)])
    j.column("body.length_y", "(0,-12): material z 0..35", (0, -12, 0), Z, -1, 36, [(0, 35)])
    for p, mat, what in (((17.9, 0, 20), True, "body, 0.1 inside R18"), ((18.1, 0, 20), False, "0.1 outside R18"),
                         ((25.9, 0, 3), True, "flange, 0.1 inside R26"), ((26.1, 0, 3), False, "0.1 outside R26"),
                         ((20, 0, 5.9), True, "flange, 0.1 below its top"), ((20, 0, 6.1), False, "0.1 above the flange"),
                         ((0, -7.9, 20), False, "bore, 0.1 inside R8"), ((0, -8.1, 20), True, "wall, 0.1 outside R8"),
                         ((13, 0, 34.9), True, "0.1 below the top face"), ((13, 0, 35.1), False, "0.1 above the top"),
                         ((13, 0, 0.1), True, "0.1 above the bottom face"), ((13, 0, -0.1), False, "0.1 below")):
        j.probe(p, mat, what)


def check(step_path, units: str = "mm") -> dict:
    return judge("UC-AI02", truth, step_path, lo=LO, hi=HI, units=units)


if __name__ == "__main__":
    import json

    r = check(sys.argv[1])
    print(json.dumps({k: r[k] for k in ("ok", "n_items", "failed_items")} | {"diag": r.get("placement_diagnostic")}))
