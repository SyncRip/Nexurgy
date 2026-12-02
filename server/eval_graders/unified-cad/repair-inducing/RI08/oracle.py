"""Independent oracle, repair-inducing case RI08: a cover plate with chamfered top outer edges, holes chamfered at
their top mouths and a centre bore chamfered at both mouths.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: bottom
face centred on the origin, plate x -70..70, y -50..50, z 0..12. The four outer edges of the top face carry a
2 x 45 deg chamfer: at height z in 10..12 the plate is |x| <= 70 - (z - 10), |y| <= 50 - (z - 10); vertical corner
edges and bottom edges sharp. Four R4.5 through holes at (+-55, +-35), each with a 1 x 45 deg cone at its top mouth
(R4.5 at z = 11 to R5.5 at z = 12), bottom mouths sharp. A centre R20 through bore with a 1.5 x 45 deg cone at both
mouths (R20 at z = 10.5 to R21.5 at z = 12; R21.5 at z = 0 to R20 at z = 1.5).

    E(r, c) = pi c ((r + c)^2 + (r + c) r + r^2) / 3 - pi r^2 c          (a mouth cone beyond its bore)
    V = 140*100*12 - (960 - 32/3) - 4 (pi 4.5^2 * 12 + E(4.5, 1)) - pi 20^2 * 12 - 2 E(20, 1.5)
      = 167050.667 - 5883.583 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, seg, zplane  # noqa: E402

CASE = "RI08"
VERSION = "nexurgy.uc-case-oracle.RI08/1"
HX, HY, T, CE = 70.0, 50.0, 12.0, 2.0  # half length, half width, thickness, top edge chamfer
HOLES, RH, CH = [(sx * 55.0, sy * 35.0) for sy in (-1, 1) for sx in (-1, 1)], 4.5, 1.0
RB, CB = 20.0, 1.5  # bore radius and its mouth chamfers


def _extra(r: float, c: float) -> float:
    return PI * c * ((r + c) ** 2 + (r + c) * r + r * r) / 3 - PI * r * r * c


EDGE_CUT = 2 * HX * 2 * HY * CE - (4 * HX * HY * CE - 2 * (HX + HY) * CE ** 2 + 4 * CE ** 3 / 3)
VOLUME = (2 * HX * 2 * HY * T - EDGE_CUT - 4 * (PI * RH ** 2 * T + _extra(RH, CH)) - PI * RB ** 2 * T - 2 * _extra(RB, CB))


def _loop(points) -> list[tuple]:
    return [seg(a, b) for a, b in zip(points, points[1:] + points[:1])]


def _half_x0() -> list[tuple]:
    """The y = 0 section (u = x, v = z) right of the bore: top outer chamfer and both bore mouth chamfers."""
    return [(RB, CB), (RB + CB, 0.0), (HX, 0.0), (HX, T - CE), (HX - CE, T), (RB + CB, T), (RB, T - CB)]


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-HX, -HY, 0.0), (HX, HY, T))
    j.section("z6", "z=6 section: the full outline, four R4.5 holes and the R20 bore", zplane(6.0),
              {"outline": rect(-HX, -HY, HX, HY), "holes": [circle(h, RH) for h in HOLES], "bore": [circle((0, 0), RB)]},
              4 * HX * HY - 4 * PI * RH ** 2 - PI * RB ** 2)
    z, s = 11.5, 1.5  # 1.5 into the top edge chamfer, 0.5 into the hole cones, 1.0 into the bore's top cone
    j.section("z11.5", "z=11.5 section: outline 137 x 97 (top chamfer), hole mouths R5, bore mouth R21", zplane(z),
              {"outline": rect(-HX + s, -HY + s, HX - s, HY - s), "holes": [circle(h, RH + 0.5) for h in HOLES],
               "bore": [circle((0, 0), RB + 1.0)]},
              4 * (HX - s) * (HY - s) - 4 * PI * (RH + 0.5) ** 2 - PI * (RB + 1.0) ** 2)
    j.section("z0.75", "z=0.75 section: sharp bottom outline and hole mouths, bore mouth R20.75", zplane(0.75),
              {"outline": rect(-HX, -HY, HX, HY), "holes": [circle(h, RH) for h in HOLES], "bore": [circle((0, 0), RB + 0.75)]},
              4 * HX * HY - 4 * PI * RH ** 2 - PI * (RB + 0.75) ** 2)
    right = _half_x0()
    piece = (HX - RB) * T - CE ** 2 / 2 - 2 * CB ** 2 / 2
    j.section("y0", "y=0 section (u = x, v = z): two pieces either side of the bore, chamfers at the top edges and at both "
              "bore mouths", ((0, 0, 0), (0, -1, 0), X),
              {"right": _loop(right), "left": _loop([(-u, v) for u, v in reversed(right)])}, 2 * piece)
    j.column("edge.x", "x=69, y=0 along Z: material up to z=11 (the 2 x 45 chamfer on the top edge)", (HX - 1, 0, 0), Z,
             -1, T + 1, [(0.0, T - 1.0)])
    j.column("edge.y", "x=0, y=49 along Z: material up to z=11", (0, HY - 1, 0), Z, -1, T + 1, [(0.0, T - 1.0)])
    j.column("edge.corner", "x=69, y=49 along Z: material up to z=11 at the corner", (HX - 1, HY - 1, 0), Z, -1, T + 1,
             [(0.0, T - 1.0)])
    j.column("bore.mouths", "r=20.75 along Z: material z 0.75..11.25 (the 1.5 x 45 cones at both bore mouths)",
             (RB + 0.75, 0, 0), Z, -1, T + 1, [(0.75, T - 0.75)])
    j.bore("bore", "centre bore R20", (0, 0, 0), Z, RB, (4.0, 8.0))
    j.column("bore.through", "centre bore open", (0, 0, 0), Z, -1, T + 1, [])
    for i, (x, y) in enumerate(HOLES, 1):
        j.bore(f"hole{i}", f"hole {i} R4.5 at ({x:g},{y:g})", (x, y, 0), Z, RH, (3.0, 8.0))
        j.column(f"hole{i}.through", f"hole {i} open", (x, y, 0), Z, -1, T + 1, [])
        j.column(f"hole{i}.mouth", f"4.6 from hole {i}'s axis: material up to z=11.1 (the 1 x 45 cone at the top only)",
                 (x, y + RH + 0.1, 0), Z, -1, T + 1, [(0.0, T - CH + 0.1)])
    for p, mat, what in (((HX - PROBE, 0, PROBE), True, "sharp bottom edge along Y"),
                         ((0, HY - PROBE, PROBE), True, "sharp bottom edge along X"),
                         ((HX - PROBE, HY - PROBE, T / 2), True, "sharp vertical corner edge"),
                         ((HX - PROBE, 0, T - CE - PROBE), True, "below the top chamfer, at the side face"),
                         ((HX - 1 + 0.0707, 0, T - 1 + 0.0707), False, "0.1 outside the 45 deg top edge chamfer face"),
                         ((HX - 1 - 0.0707, 0, T - 1 - 0.0707), True, "0.1 inside the 45 deg top edge chamfer face")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
