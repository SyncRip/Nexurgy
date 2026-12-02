"""UC-AI03 independent oracle: mounting seat on two legs with four blind M8 tap-drill holes (fixture.json).

Frame (stated in the request): origin at the front-left-bottom corner, X along 80, Y along 60, Z up.
- two legs 12 x 60 x 20: x 0..12 and x 68..80, z 0..20 (open gap x 12..68 under the base);
- base plate 80 x 60 x 8 on the legs: z 20..28;
- 4 flat-bottom blind holes R3.4 (M8 tap drill 6.8) from the top face z=28 down to z=16 (depth 12), at (6,15),
  (6,45), (74,15), (74,45), i.e. over the legs, so 16 mm of material stays under each floor (local stop-hole
  protection: a hole over the gap would break through the 8 mm base);
- all edges sharp, no thread geometry.
Volume = 80*60*8 + 2*12*60*20 - 4*pi*3.4^2*12 = 67200 - 554.88*pi.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai01_03_oracle_base import base, judge  # noqa: E402

PI, X, Y, Z = base.PI, base.X, base.Y, base.Z
rect, circle, zplane = base.rect, base.circle, base.zplane
VOLUME = 67200 - 554.88 * PI
LO, HI = (0.0, 0.0, 0.0), (80.0, 60.0, 28.0)
HOLES = ((6.0, 15.0), (6.0, 45.0), (74.0, 15.0), (74.0, 45.0))
R = 3.4
DISC = R * R * PI


def _holes() -> dict:
    return {f"hole_{int(x)}_{int(y)}": [circle((x, y), R)] for x, y in HOLES}


def truth(j) -> None:
    j.volume(VOLUME)
    j.bbox(LO, HI)
    legs = {"leg_l": rect(0, 0, 12, 60), "leg_r": rect(68, 0, 80, 60)}
    j.section("z10", "z=10 section: the two legs only", zplane(10), legs, 1440)
    j.section("z18", "z=18 section: legs with the hole bottoms (z 16..28)", zplane(18), {**legs, **_holes()},
              1440 - 4 * DISC)
    j.section("z24", "z=24 section: base 80x60 with the 4 holes", zplane(24),
              {"outline": rect(0, 0, 80, 60), **_holes()}, 4800 - 4 * DISC)
    j.section("z28", "z=28 top face with the 4 hole mouths", zplane(28),
              {"outline": rect(0, 0, 80, 60), **_holes()}, 4800 - 4 * DISC, cap=True)
    j.section("z20", "z=20 underside of the base between the legs", zplane(20), {"gap": rect(12, 0, 68, 60)}, 3360,
              cap=True)
    j.section("z16", "z=16: the 4 flat hole floors", zplane(16), _holes(), 4 * DISC, cap=True)
    j.section("z0", "z=0: the two leg feet", zplane(0), legs, 1440, cap=True)
    for x, y in HOLES:
        n = f"hole_{int(x)}_{int(y)}"
        j.bore(n, f"{n} R{R:g}", (x, y, 0.0), Z, R, (17, 22, 27))
        j.column(f"{n}.blind", f"{n} axis: material z 0..16, open above (floor z=16, depth 12)", (x, y, 0), Z, -1, 29,
                 [(0, 16)])
        j.column(f"{n}.flat", f"{n} at r=3.0: floor also at z=16 (flat bottom, no drill point)", (x + 3.0, y, 0), Z,
                 -1, 29, [(0, 16)])
        j.probe((x, y, 15.9), True, f"{n}: 0.1 under the floor")
        j.probe((x, y, 16.1), False, f"{n}: 0.1 above the floor")
        j.probe((x, y + R + 0.1, 22), True, f"{n}: 0.1 outside its wall")
        j.probe((x, y + R - 0.1, 22), False, f"{n}: 0.1 inside its wall")
    j.column("gap", "(40,30): base only, z 20..28 (open gap under it)", (40, 30, 0), Z, -1, 29, [(20, 28)])
    j.column("leg", "(3,30): leg plus base, z 0..28", (3, 30, 0), Z, -1, 29, [(0, 28)])
    j.column("legs.x", "y=30, z=10 along X: legs x 0..12 and 68..80", (0, 30, 10), X, -1, 81, [(0, 12), (68, 80)])
    j.column("legs.y", "x=6, z=10 along Y: leg over the full depth 0..60", (6, 0, 10), Y, -1, 61, [(0, 60)])
    for p, mat, what in (((12.1, 30, 10), False, "0.1 inside the gap (left leg face)"),
                         ((11.9, 30, 10), True, "left leg, 0.1 inside its face"),
                         ((67.9, 30, 10), False, "0.1 inside the gap (right leg face)"),
                         ((68.1, 30, 10), True, "right leg, 0.1 inside its face"),
                         ((40, 30, 19.9), False, "gap, 0.1 below the base"),
                         ((40, 30, 20.1), True, "base, 0.1 above its underside"),
                         ((40, 30, 27.9), True, "base, 0.1 below the top face"),
                         ((40, 30, 28.1), False, "0.1 above the top face")):
        j.probe(p, mat, what)


def check(step_path, units: str = "mm") -> dict:
    return judge("UC-AI03", truth, step_path, lo=LO, hi=HI, units=units)


if __name__ == "__main__":
    import json

    r = check(sys.argv[1])
    print(json.dumps({k: r[k] for k in ("ok", "n_items", "failed_items")} | {"diag": r.get("placement_diagnostic")}))
