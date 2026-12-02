"""Independent oracle, repair-inducing case RI06: a base plate with two bosses joined by a rib whose ends lie inside
the bosses (one solid of overlapping bodies), holes through boss and plate, and four plate holes.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: bottom
face centred on the origin. Plate x -80..80, y -40..40, z 0..10. Bosses R15 on (+-50, 0), z 10..25. Rib |y| <= 4,
x -50..50, z 10..22 (each end inside its boss). R6 through holes on the boss axes, z 0..25. R4.5 through holes in the
plate at (+-70, +-30). Every edge sharp. Where the rib meets a boss: y = +-4 on R15, x = +-(50 - sqrt(209)).

    A = integral_-4^4 sqrt(15^2 - y^2) dy = 4 sqrt(209) + 225 asin(4/15)    (the rib's footprint inside one boss)
    V = 160*80*10 + 2 * pi 15^2 * 15 + (100*8*12 - 2*12*A) - 2 * pi 6^2 * 25 - 4 * pi 4.5^2 * 10
      = 137600 + 4140 pi - 24 A

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Y, Z, arc, check_single, circle, rect, seg, zplane  # noqa: E402

CASE = "RI06"
VERSION = "nexurgy.uc-case-oracle.RI06/1"
L, W, T = 160.0, 80.0, 10.0
BX, RBOSS, BTOP = 50.0, 15.0, 25.0  # boss centres x = +-BX, radius, top
HW, RTOP = 4.0, 22.0  # rib half width and top
RH = 6.0  # boss hole radius
CORNERS, RC = [(sx * 70.0, sy * 30.0) for sy in (-1, 1) for sx in (-1, 1)], 4.5
A_IN = HW * math.sqrt(RBOSS ** 2 - HW ** 2) + RBOSS ** 2 * math.asin(HW / RBOSS)
VOLUME = (L * W * T + 2 * PI * RBOSS ** 2 * (BTOP - T) + (2 * BX * 2 * HW * (RTOP - T) - 2 * (RTOP - T) * A_IN)
          - 2 * PI * RH ** 2 * BTOP - 4 * PI * RC ** 2 * T)


def _rib_level() -> list[tuple]:
    """The outer boundary at a height of the rib (z 10..22): both boss circles joined by the rib's two sides."""
    xj = BX - math.sqrt(RBOSS ** 2 - HW ** 2)  # where a rib side meets a boss
    a = math.degrees(math.asin(HW / RBOSS))
    return [arc((BX, 0), RBOSS, -(180.0 - a), 180.0 - a), arc((-BX, 0), RBOSS, a, 360.0 - a),
            seg((-xj, HW), (xj, HW)), seg((-xj, -HW), (xj, -HW))]


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-L / 2, -W / 2, 0.0), (L / 2, W / 2, BTOP))
    holes = [circle((-BX, 0), RH), circle((BX, 0), RH)]
    j.section("z5", "z=5 section: the plate with the two boss holes and the four plate holes", zplane(5.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2), "boss_holes": holes, "holes": [circle(c, RC) for c in CORNERS]},
              L * W - 2 * PI * RH ** 2 - 4 * PI * RC ** 2)
    j.section("z16", "z=16 section: both bosses joined by the rib (one region), with the two boss holes", zplane(16.0),
              {"outline": _rib_level(), "boss_holes": holes},
              2 * PI * RBOSS ** 2 + 2 * BX * 2 * HW - 2 * A_IN - 2 * PI * RH ** 2)
    j.section("z23.5", "z=23.5 section: the two boss rings above the rib", zplane(23.5),
              {"bosses": [circle((-BX, 0), RBOSS), circle((BX, 0), RBOSS)], "boss_holes": holes},
              2 * PI * (RBOSS ** 2 - RH ** 2))
    j.column("rib.continuous", "y=0, z=16 along X: boss, hole, boss + rib + boss in one run, hole, boss", (0, 0, 16.0), X,
             -L / 2 - 1, L / 2 + 1, [(-BX - RBOSS, -BX - RH), (-BX + RH, BX - RH), (BX + RH, BX + RBOSS)])
    j.column("rib.top", "x=0, y=0 along Z: plate and rib up to z=22", (0, 0, 0), Z, -1, BTOP + 1, [(0.0, RTOP)])
    j.column("rib.width", "x=0, z=16 along Y: the rib y -4..4", (0, 0, 16.0), Y, -W / 2 - 1, W / 2 + 1, [(-HW, HW)])
    j.column("beside.rib", "x=0, y=5 along Z: the plate only", (0, 5.0, 0), Z, -1, BTOP + 1, [(0.0, T)])
    for i, sx in enumerate((-1, 1), 1):
        j.column(f"boss{i}.height", f"boss {i} at r=10 along Z: material z 0..25", (sx * BX, 10.0, 0), Z, -1, BTOP + 1,
                 [(0.0, BTOP)])
        j.bore(f"boss{i}.hole", f"boss {i} hole R6", (sx * BX, 0, 0), Z, RH, (5.0, 16.0, 23.5))
        j.column(f"boss{i}.through", f"boss {i} hole open through boss and plate", (sx * BX, 0, 0), Z, -1, BTOP + 1, [])
    for i, c in enumerate(CORNERS, 1):
        j.bore(f"hole{i}", f"plate hole {i} R4.5 at ({c[0]:g},{c[1]:g})", (*c, 0), Z, RC, (3.0, 7.0))
        j.column(f"hole{i}.through", f"plate hole {i} open", (*c, 0), Z, -1, T + 1, [])
    for p, mat, what in (((0, HW - PROBE, RTOP - PROBE), True, "sharp top edge of the rib"),
                         ((0, HW + PROBE, RTOP - PROBE), False, "beside the rib"),
                         ((0, 0, RTOP + PROBE), False, "above the rib"),
                         ((BX + RBOSS - PROBE, 0, BTOP - PROBE), True, "sharp top edge of a boss"),
                         ((BX + RBOSS + PROBE, 0, T + PROBE), False, "outside a boss, above the plate"),
                         ((L / 2 - PROBE, W / 2 - PROBE, T - PROBE), True, "sharp plate corner")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
