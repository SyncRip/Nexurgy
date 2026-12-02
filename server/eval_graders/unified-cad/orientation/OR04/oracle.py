"""Independent oracle, orientation case OR04: a toy-car body, a long object whose front is at one end of its length.

Truth (analytic, from the frozen request ``request.txt`` and the product's orientation convention; never a built shape).
The request names directions but no axis: one plain block 200 long, 80 wide, 50 high, sharp edges, and two Ø10 through
holes for the wheel axles across the full width, both 12 above the bottom, the front one 40 from the front end, the rear
one 60 from the rear end. Convention: front is -Y and up +Z; an object whose front is at one end of its length keeps its
front at -Y and has its length along Y (owner decision 2026-11-20). So the block is 80 (X, width) x 200 (Y, length) x
50 (Z), the front end is y = -100 and the holes are bores R5 along X at (y -60, z 12) and (y 40, z 12). Placement is
not judged (``../orient_judge.py``).

    V = 80 * 200 * 50 - 2 * pi * 5^2 * 80 = 800000 - 4000 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from case_judge import PI, PROBE, X, Y, Z, circle, rect  # noqa: E402
from orient_judge import check_placed  # noqa: E402

CASE = "OR04"
VERSION = "nexurgy.uc-case-oracle.OR04/1"
W, L, H, R, ZH = 80.0, 200.0, 50.0, 5.0, 12.0  # width (X), length (Y), height (Z), hole radius, hole height
Y_FRONT, Y_REAR = -L / 2 + 40.0, L / 2 - 60.0  # -60 and 40
VOLUME = W * L * H - 2 * PI * R * R * W
BBOX = ((-W / 2, -L / 2, 0.0), (W / 2, L / 2, H))


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    for sid, x in (("x0", 0.0), ("x-30", -30.0), ("x30", 30.0)):
        j.section(sid, f"x={x:g} section (u = y, v = z): 200 x 50 minus the two bores, front -60 and rear 40",
                  ((x, 0, 0), (1, 0, 0), Y),
                  {"outline": rect(-L / 2, 0, L / 2, H), "front": [circle((Y_FRONT, ZH), R)],
                   "rear": [circle((Y_REAR, ZH), R)]}, L * H - 2 * PI * R * R)
    for hid, y in (("front_hole", Y_FRONT), ("rear_hole", Y_REAR)):
        j.bore(hid, f"Ø10 bore across the width at y {y:g}, z 12", (0.0, y, ZH), X, R, (-30.0, 0.0, 30.0))
        j.column(f"{hid}.through", "the bore's axis line is open across the full width", (0.0, y, ZH), X, -W / 2 - 1,
                 W / 2 + 1, [])
    j.column("length", "along the length at z 12 off the bores' lines: material from the front end to the rear end",
             (0.0, 0.0, H - 5), Y, -L / 2 - 1, L / 2 + 1, [(-L / 2, L / 2)])
    j.column("hole_line", "along the length at the bores' height: material, front bore, material, rear bore, material",
             (0.0, 0.0, ZH), Y, -L / 2 - 1, L / 2 + 1,
             [(-L / 2, Y_FRONT - R), (Y_FRONT + R, Y_REAR - R), (Y_REAR + R, L / 2)])
    for p, what in (((0, -Y_FRONT, ZH), "where a mirrored front bore would be (front at +Y)"),
                    ((0, -Y_REAR, ZH), "where a mirrored rear bore would be")):
        j.probe(p, True, what)
    for sx in (-1, 1):
        for sy in (-1, 1):
            j.probe((sx * (W / 2 - PROBE), sy * (L / 2 - PROBE), H / 2), True, "0.1 inside a vertical edge (sharp)")
            j.probe((sx * (W / 2 - 1), sy * (L / 2 - PROBE), H - PROBE), True, "0.1 inside a top edge (sharp)")


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_placed(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
