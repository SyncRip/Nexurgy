"""Independent oracle, orientation case OR03: a block with a rectangular blind pocket in the middle of its left side.

Truth (analytic, from the frozen request ``request.txt`` and the product's orientation convention; never a built shape).
The request names directions but no axis: length 100, width 70, height 50; in the middle of the left side face a
rectangular blind pocket 30 wide and 20 high, 15 deep into the block, flat floor; sharp edges. Convention: the length
runs along X, the width along Y, up is +Z; left is -X as seen from the front (the -Y face). So the block is 100 (X) x
70 (Y) x 50 (Z) and the pocket enters the -X face: x -50..-35, |y| <= 15 (its width, horizontal on that face),
z 15..35 (its height, centred). Placement is not judged (``../orient_judge.py``).

    V = 100 * 70 * 50 - 15 * 30 * 20 = 350000 - 9000 = 341000

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from case_judge import PROBE, X, Y, Z, rect, seg, zplane  # noqa: E402
from orient_judge import check_placed  # noqa: E402

CASE = "OR03"
VERSION = "nexurgy.uc-case-oracle.OR03/1"
L, W, H = 100.0, 70.0, 50.0
PW, PH, PD = 30.0, 20.0, 15.0  # pocket width (along Y), height (along Z), depth (along +X from the left face)
X0, XF = -L / 2, -L / 2 + PD  # left face, pocket floor
Z0, Z1 = (H - PH) / 2, (H + PH) / 2
VOLUME = L * W * H - PD * PW * PH
BBOX = ((-L / 2, -W / 2, 0.0), (L / 2, W / 2, H))


def _loop(points) -> list[tuple]:
    return [seg(a, b) for a, b in zip(points, points[1:] + points[:1])]


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    plan = _loop([(X0, -W / 2), (L / 2, -W / 2), (L / 2, W / 2), (X0, W / 2), (X0, PW / 2), (XF, PW / 2), (XF, -PW / 2),
                  (X0, -PW / 2)])
    j.section("z25", "z=25 section: 100 x 70 with the 15 deep, 30 wide pocket in the left end", zplane(25.0),
              {"outline": plan}, L * W - PD * PW)
    side = _loop([(X0, 0), (L / 2, 0), (L / 2, H), (X0, H), (X0, Z1), (XF, Z1), (XF, Z0), (X0, Z0)])
    j.section("y0", "y=0 section (u = x, v = z): 100 x 50 with the pocket 20 high in the left end", ((0, 0, 0), (0, -1, 0), X),
              {"outline": side}, L * H - PD * PH)
    j.section("z5", "z=5 section: the full 100 x 70 rectangle below the pocket", zplane(5.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2)}, L * W)
    j.column("pocket.depth", "from the left face inward at mid height: open 15, then material to the right face",
             (0.0, 0.0, H / 2), X, -L / 2 - 1, L / 2 + 1, [(XF, L / 2)])
    j.column("pocket.width", "across the width just inside the left face: material, the 30 wide pocket, material",
             (X0 + 5, 0.0, H / 2), Y, -W / 2 - 1, W / 2 + 1, [(-W / 2, -PW / 2), (PW / 2, W / 2)])
    j.column("pocket.height", "up through the pocket just inside the left face: material z 0..15 and 35..50",
             (X0 + 5, 0.0, 0.0), Z, -1, H + 1, [(0.0, Z0), (Z1, H)])
    for p, what in (((L / 2 - 5, 0, H / 2), "the right side is solid"), ((0, -W / 2 + 5, H / 2), "the front is solid"),
                    ((0, W / 2 - 5, H / 2), "the back is solid"), ((0, 0, H - 5), "the top is solid")):
        j.probe(p, True, what)
    for sx in (-1, 1):
        for sy in (-1, 1):
            j.probe((sx * (L / 2 - PROBE), sy * (W / 2 - PROBE), H / 2), True, "0.1 inside a vertical edge (sharp)")
            j.probe((sx * (L / 2 - PROBE), sy * (W / 2 - 1), H - PROBE), True, "0.1 inside a top edge (sharp)")


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_placed(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
