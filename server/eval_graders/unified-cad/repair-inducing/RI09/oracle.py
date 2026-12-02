"""Independent oracle, repair-inducing case RI09: a block with a two-level (stepped) pocket whose lower level is
placed from the upper level's floor, two holes from that floor and four blind holes in the top corners.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: origin at
the block's lower left front corner, x 0..120, y 0..80, z 0..40. Pocket levels centred on (60, 40): upper 70 x 50
(x 25..95, y 15..65), 8 deep from the top (floor z = 32), R6 vertical inside corners; lower 40 x 24 (x 40..80,
y 28..52), 12 deeper than the upper floor (floor z = 20), R4 vertical inside corners. Two R2.5 through holes from the
upper floor at (33, 40) and (87, 40), z 0..32. Four R3.4 flat-bottomed blind holes 10 from the adjacent side faces
((10, 10), (110, 10), (10, 70), (110, 70)), 16 deep from the top (floor z = 24). Every other edge sharp.

    rounded rectangle area: a b - (4 - pi) r^2
    V = 120*80*40 - (3500 - 144 + 36 pi) * 8 - (960 - 64 + 16 pi) * 12 - 4 * pi 3.4^2 * 16 - 2 * pi 2.5^2 * 32
      = 346400 - 1619.84 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, Z, arc, check_single, circle, rect, seg, zplane  # noqa: E402

CASE = "RI09"
VERSION = "nexurgy.uc-case-oracle.RI09/1"
L, W, H = 120.0, 80.0, 40.0
UPPER, RU, UF = (25.0, 15.0, 95.0, 65.0), 6.0, 32.0  # outline, corner radius, floor z
LOWER, RL, LF = (40.0, 28.0, 80.0, 52.0), 4.0, 20.0
FLOOR_HOLES, RF = ((33.0, 40.0), (87.0, 40.0)), 2.5
CORNER_HOLES, RC, CF = ((10.0, 10.0), (110.0, 10.0), (10.0, 70.0), (110.0, 70.0)), 3.4, 24.0


def _rr_area(box, r) -> float:
    x0, y0, x1, y1 = box
    return (x1 - x0) * (y1 - y0) - (4 - PI) * r * r


def _rounded(box, r) -> list[tuple]:
    x0, y0, x1, y1 = box
    return [seg((x0 + r, y0), (x1 - r, y0)), arc((x1 - r, y0 + r), r, -90.0, 0.0), seg((x1, y0 + r), (x1, y1 - r)),
            arc((x1 - r, y1 - r), r, 0.0, 90.0), seg((x1 - r, y1), (x0 + r, y1)), arc((x0 + r, y1 - r), r, 90.0, 180.0),
            seg((x0, y1 - r), (x0, y0 + r)), arc((x0 + r, y0 + r), r, 180.0, 270.0)]


VOLUME = (L * W * H - _rr_area(UPPER, RU) * (H - UF) - _rr_area(LOWER, RL) * (UF - LF)
          - 4 * PI * RC ** 2 * (H - CF) - 2 * PI * RF ** 2 * UF)


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((0.0, 0.0, 0.0), (L, W, H))
    outer = rect(0, 0, L, W)
    corners = [circle(c, RC) for c in CORNER_HOLES]
    floor_holes = [circle(c, RF) for c in FLOOR_HOLES]
    j.section("z36", "z=36 section: the upper level (R6 corners) and the four corner holes", zplane(36.0),
              {"outline": outer, "upper": _rounded(UPPER, RU), "corner_holes": corners},
              L * W - _rr_area(UPPER, RU) - 4 * PI * RC ** 2)
    j.section("z26", "z=26 section: the lower level (R4 corners), the two floor holes and the corner holes", zplane(26.0),
              {"outline": outer, "lower": _rounded(LOWER, RL), "floor_holes": floor_holes, "corner_holes": corners},
              L * W - _rr_area(LOWER, RL) - 2 * PI * RF ** 2 - 4 * PI * RC ** 2)
    j.section("z22", "z=22 section: below the corner hole floors", zplane(22.0),
              {"outline": outer, "lower": _rounded(LOWER, RL), "floor_holes": floor_holes},
              L * W - _rr_area(LOWER, RL) - 2 * PI * RF ** 2)
    j.section("z10", "z=10 section: below the pocket, the two floor holes", zplane(10.0),
              {"outline": outer, "floor_holes": floor_holes}, L * W - 2 * PI * RF ** 2)
    j.column("lower.floor", "x=60, y=40 along Z: material up to the lower floor z=20", (60.0, 40.0, 0), Z, -1, H + 1,
             [(0.0, LF)])
    j.column("upper.floor", "x=28, y=40 along Z: material up to the upper floor z=32", (28.0, 40.0, 0), Z, -1, H + 1,
             [(0.0, UF)])
    j.column("upper.floor.y", "x=60, y=20 along Z: the upper floor beside the lower level", (60.0, 20.0, 0), Z, -1, H + 1,
             [(0.0, UF)])
    j.column("block", "x=100, y=40 along Z: solid outside the pocket", (100.0, 40.0, 0), Z, -1, H + 1, [(0.0, H)])
    for name, box, r, z in (("upper", UPPER, RU, 36.0), ("lower", LOWER, RL, 26.0)):
        x0, y0 = box[0], box[1]
        k = r * (1 - 1 / math.sqrt(2))  # the corner arc's midpoint, measured in from the sharp corner
        j.probe((x0 + k - 0.0707, y0 + k - 0.0707, z), True, f"{name} level: 0.1 outside its R{r:g} corner arc")
        j.probe((x0 + k + 0.0707, y0 + k + 0.0707, z), False, f"{name} level: 0.1 inside its R{r:g} corner arc")
    for i, c in enumerate(FLOOR_HOLES, 1):
        j.bore(f"floor{i}", f"floor hole {i} R2.5 at ({c[0]:g},{c[1]:g})", (*c, 0), Z, RF, (10.0, 25.0))
        j.column(f"floor{i}.through", f"floor hole {i} open from the bottom into the upper level", (*c, 0), Z, -1, H + 1, [])
    for i, c in enumerate(CORNER_HOLES, 1):
        j.bore(f"corner{i}", f"corner hole {i} R3.4 at ({c[0]:g},{c[1]:g})", (*c, 0), Z, RC, (28.0, 36.0))
        j.column(f"corner{i}.floor", f"corner hole {i}: material up to its floor z=24", (*c, 0), Z, -1, H + 1, [(0.0, CF)])
    for p, mat, what in (((UPPER[0] + 10, 25.0, UF - PROBE), True, "0.1 below the upper floor"),
                         ((LOWER[0] + PROBE, 40.0, LF + PROBE), False, "sharp foot of the lower level's wall"),
                         ((LOWER[0] - PROBE, 40.0, UF - PROBE), True, "sharp edge where the upper floor meets the lower level"),
                         ((L - PROBE, W - PROBE, H - PROBE), True, "sharp outside corner")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
