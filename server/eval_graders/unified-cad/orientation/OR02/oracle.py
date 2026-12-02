"""Independent oracle, orientation case OR02: a block with a slot along its length on top.

Truth (analytic, from the frozen request ``request.txt`` and the product's orientation convention; never a built shape).
The request names directions but no axis: length 150, width 60, height 40; on the top face a straight slot 12 wide and
8 deep along the full length, centred across the width; sharp edges. Convention: the length runs along X, the width
along Y, up is +Z. So the block is 150 (X) x 60 (Y) x 40 (Z) and the slot is open at both ends, |y| <= 6, z 32..40,
for every x. Placement is not judged (``../orient_judge.py`` centres the bounding box in X and Y, bottom on Z = 0).

    V = 150 * 60 * 40 - 150 * 12 * 8 = 360000 - 14400 = 345600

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

CASE = "OR02"
VERSION = "nexurgy.uc-case-oracle.OR02/1"
L, W, H, SW, SD = 150.0, 60.0, 40.0, 12.0, 8.0
FLOOR = H - SD
VOLUME = L * W * H - L * SW * SD
BBOX = ((-L / 2, -W / 2, 0.0), (L / 2, W / 2, H))


def _loop(points) -> list[tuple]:
    return [seg(a, b) for a, b in zip(points, points[1:] + points[:1])]


#: the cross-section across the length (u = y, v = z): the 60 x 40 rectangle with the 12 x 8 notch on top
SECTION = _loop([(-W / 2, 0), (W / 2, 0), (W / 2, H), (SW / 2, H), (SW / 2, FLOOR), (-SW / 2, FLOOR), (-SW / 2, H),
                 (-W / 2, H)])


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    for sid, x in (("x0", 0.0), ("x-70", -70.0), ("x70", 70.0)):
        j.section(sid, f"x={x:g} section (u = y, v = z): 60 x 40 with the 12 wide, 8 deep slot on top, centred",
                  ((x, 0, 0), (1, 0, 0), Y), {"outline": SECTION}, W * H - SW * SD)
    j.section("z36", "z=36 section: two 150 x 24 strips beside the slot", zplane(36.0),
              {"left": rect(-L / 2, -W / 2, L / 2, -SW / 2), "right": rect(-L / 2, SW / 2, L / 2, W / 2)},
              L * (W - SW))
    j.section("z20", "z=20 section: the full 150 x 60 rectangle below the slot", zplane(20.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2)}, L * W)
    j.column("slot.length", "the slot runs the full length on the centre line (open at both ends)", (0.0, 0.0, H - 4),
             X, -L / 2 - 1, L / 2 + 1, [])
    j.column("slot.floor", "material under the slot on the centre line: z 0..32", (0.0, 0.0, 0.0), Z, -1, H + 1,
             [(0.0, FLOOR)])
    j.column("across", "across the width at z 36: material, the slot, material", (0.0, 0.0, H - 4), Y, -W / 2 - 1,
             W / 2 + 1, [(-W / 2, -SW / 2), (SW / 2, W / 2)])
    for p, what in (((L / 2 - PROBE, 0, H - PROBE), "slot open at the right end"),
                    ((-L / 2 + PROBE, 0, H - PROBE), "slot open at the left end")):
        j.probe(p, False, what)
    for p, what in (((0, 0, 4), "no slot under the bottom"), ((0, W / 2 - 3, H - 4), "beside the slot, back side"),
                    ((0, -W / 2 + 3, H - 4), "beside the slot, front side")):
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
