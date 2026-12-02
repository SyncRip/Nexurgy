"""UC-AI01 independent oracle: L bracket with countersunk holes, a wall hole and two corner ribs (fixture.json).

Frame (stated in the request): origin at the base plate's front-left-bottom corner, X along 80, Y along 50, Z up.
- base plate x 0..80, y 0..50, z 0..6;
- wall on the back edge: x 0..80, y 44..50, up to z 40;
- 2 countersunk through holes in the base: through R3.3 at (20,20) and (60,20), 90 deg countersink R6 at the top face
  z=6, so the cone radius is r(z) = z for z 3.3..6 and the cone meets the hole at z = 3.3;
- 1 through hole R4 in the wall along Y at x=40, z=28;
- 2 ribs, 5 thick, at x 0..5 and x 75..80: right triangle (y,z) = (24,6), (44,6), (44,26), hypotenuse z = y - 18;
- all edges sharp.
Volume = 80*50*6 + 80*6*34 + 2*(20*20/2)*5 - 2*pi*(3.3^2*3.3 + 2.7/3*(6^2+6*3.3+3.3^2)) - pi*4^2*6
       = 42320 - 287.916*pi.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai01_03_oracle_base import base, judge  # noqa: E402

PI, X, Y, Z = base.PI, base.X, base.Y, base.Z
rect, circle, seg, zplane = base.rect, base.circle, base.seg, base.zplane
VOLUME = 42320 - 287.916 * PI
LO, HI = (0.0, 0.0, 0.0), (80.0, 50.0, 40.0)
CSK = ((20.0, 20.0), (60.0, 20.0))
H = math.sqrt(0.5) * 0.1  # 0.1 mm off the rib hypotenuse, per axis


def poly(*pts) -> list[tuple]:
    return [seg(a, b) for a, b in zip(pts, pts[1:] + pts[:1])]


def truth(j) -> None:
    j.volume(VOLUME)
    j.bbox(LO, HI)
    # horizontal stations
    j.section("z3", "z=3 section: base 80x50 with the two R3.3 through holes", zplane(3),
              {"outline": rect(0, 0, 80, 50), "hole_l": [circle(CSK[0], 3.3)], "hole_r": [circle(CSK[1], 3.3)]},
              4000 - 2 * 10.89 * PI)
    j.section("z4.5", "z=4.5 section: countersink cones R4.5", zplane(4.5),
              {"outline": rect(0, 0, 80, 50), "cone_l": [circle(CSK[0], 4.5)], "cone_r": [circle(CSK[1], 4.5)]},
              4000 - 2 * 20.25 * PI)
    j.section("z6", "z=6 base top face: rib footprints cut out, countersink mouths R6", zplane(6),
              {"outline": poly((0, 0), (80, 0), (80, 24), (75, 24), (75, 44), (5, 44), (5, 24), (0, 24)),
               "mouth_l": [circle(CSK[0], 6)], "mouth_r": [circle(CSK[1], 6)]}, 3320 - 72 * PI, cap=True)
    j.section("z20", "z=20 section: wall y 44..50 with ribs reaching y=38", zplane(20),
              {"outline": poly((0, 38), (5, 38), (5, 44), (75, 44), (75, 38), (80, 38), (80, 50), (0, 50))}, 540)
    j.section("z28", "z=28 section: wall cut by the R4 hole (x 36..44)", zplane(28),
              {"left": rect(0, 44, 36, 50), "right": rect(44, 44, 80, 50)}, 432)
    # vertical stations: (u, v) = (y, z) on x planes, (x, z) on the y=20 plane
    yz = lambda x: ((x, 0.0, 0.0), X, Y)  # noqa: E731
    j.section("x2.5", "x=2.5 section through the left rib: L profile plus the 20x20 triangle", yz(2.5),
              {"outline": poly((0, 0), (50, 0), (50, 40), (44, 40), (44, 26), (24, 6), (0, 6))}, 704)
    j.section("x77.5", "x=77.5 section through the right rib", yz(77.5),
              {"outline": poly((0, 0), (50, 0), (50, 40), (44, 40), (44, 26), (24, 6), (0, 6))}, 704)
    j.section("x40", "x=40 section: L profile, wall hole z 24..32 splits the wall", yz(40),
              {"lower": poly((0, 0), (50, 0), (50, 24), (44, 24), (44, 6), (0, 6)), "upper": rect(44, 32, 50, 40)},
              456)
    j.section("y20", "y=20 section through both countersinks (cone from the top face)", ((0.0, 20.0, 0.0), (0, -1, 0), X),
              {"left": poly((0, 0), (16.7, 0), (16.7, 3.3), (14, 6), (0, 6)),
               "middle": poly((23.3, 0), (56.7, 0), (56.7, 3.3), (54, 6), (26, 6), (23.3, 3.3)),
               "right": poly((63.3, 0), (80, 0), (80, 6), (66, 6), (63.3, 3.3))}, 480 - 2 * 46.89)
    # countersunk holes
    for name, (cx, cy) in zip(("csk_l", "csk_r"), CSK):
        j.bore(name, f"{name} through R3.3 at ({cx:g},{cy:g})", (cx, cy, 0.0), Z, 3.3, (0.5, 1.5, 2.8))
        for z in (4.0, 5.0, 5.5):
            j.bore(f"{name}.cone_z{z:g}", f"{name} 90 deg countersink at z={z:g}: R{z:g}", (cx, cy, z), Z, z, (0,))
        j.column(f"{name}.through", f"{name} axis: no material z -1..7", (cx, cy, 0), Z, -1, 7, [])
        for dx in (-4.5, 4.5):
            j.column(f"{name}.entry{dx:+g}", f"{name}: at r=4.5 material z 0..4.5 (cone opens to the top)",
                     (cx + dx, cy, 0), Z, -1, 7, [(0, 4.5)])
        j.probe((cx, cy + 3.3 + 0.1, 1.0), True, f"{name}, 0.1 outside the R3.3 bore")
        j.probe((cx, cy + 3.3 - 0.1, 1.0), False, f"{name}, 0.1 inside the R3.3 bore")
    # wall hole along Y
    j.bore("wall_hole", "wall hole R4 along Y at x=40, z=28", (40.0, 44.0, 28.0), Y, 4.0, (0.5, 3.0, 5.5))
    j.column("wall_hole.through", "wall hole axis y -1..51: no material", (40, 0, 28), Y, -1, 51, [])
    j.column("wall.x40", "x=40, y=47: material z 0..24 and 32..40", (40, 47, 0), Z, -1, 41, [(0, 24), (32, 40)])
    j.column("wall.x10", "x=10, y=47: material z 0..40", (10, 47, 0), Z, -1, 41, [(0, 40)])
    j.column("base.front", "x=40, y=5: base only, z 0..6", (40, 5, 0), Z, -1, 41, [(0, 6)])
    j.column("wall.thickness", "x=10, z=30 along Y: wall y 44..50 only", (10, 0, 30), Y, -1, 51, [(44, 50)])
    # ribs
    for name, xm, (xin, xout) in (("rib_l", 2.5, (4.9, 5.1)), ("rib_r", 77.5, (75.1, 74.9))):
        j.probe((xm, 40.0, 10.0), True, f"{name} body")
        j.probe((xm, 34.0 - H, 16.0 + H), False, f"{name}: 0.1 outside the hypotenuse")
        j.probe((xm, 34.0 + H, 16.0 - H), True, f"{name}: 0.1 inside the hypotenuse")
        j.probe((xin, 40.0, 10.0), True, f"{name}: 0.1 inside its inner face")
        j.probe((xout, 40.0, 10.0), False, f"{name}: 0.1 outside its inner face (5 thick)")
        j.column(f"{name}.foot", f"{name}: x={xm:g}, y=30: material z 0..12 (hypotenuse z=y-18)", (xm, 30, 0), Z, -1,
                 41, [(0, 12)])
    j.probe((40.0, 40.0, 10.0), False, "no rib in the middle of the corner")


def check(step_path, units: str = "mm") -> dict:
    return judge("UC-AI01", truth, step_path, lo=LO, hi=HI, units=units)


if __name__ == "__main__":
    import json

    r = check(sys.argv[1])
    print(json.dumps({k: r[k] for k in ("ok", "n_items", "failed_items")} | {"diag": r.get("placement_diagnostic")}))
