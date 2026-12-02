"""Independent oracle, orientation case OR01: a block with one hole drilled into the middle of its front face.

Truth (analytic, from the frozen request ``request.txt`` and the product's orientation convention; never a built shape).
The request names directions but no axis: length 120, width 80, height 30, a Ø12 hole from the middle of the front face
through to the back face, sharp edges. Convention: the length runs along X, the width along Y, the height along +Z;
the front is the -Y face. So the block is 120 (X) x 80 (Y) x 30 (Z) and the hole is a through bore R6 along Y at the
middle of the front face (x = 0 of the length, mid height). Placement is not judged: ``../orient_judge.py`` moves the
solid so its bounding box is centred in X and Y with its bottom on Z = 0, then the truth below is in that frame.

    V = 120 * 80 * 30 - pi * 6^2 * 80 = 288000 - 2880 pi

``check(step_path, state="out") -> dict`` (``ok``, ``items``, ``failed``, ``oracle``); ``python oracle.py <step>``
prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from case_judge import PI, PROBE, X, Y, Z, circle, rect, zplane  # noqa: E402
from orient_judge import check_placed  # noqa: E402

CASE = "OR01"
VERSION = "nexurgy.uc-case-oracle.OR01/1"
L, W, H, R = 120.0, 80.0, 30.0, 6.0
ZC = H / 2  # the hole's height: the middle of the front face
VOLUME = L * W * H - PI * R * R * W
BBOX = ((-L / 2, -W / 2, 0.0), (L / 2, W / 2, H))


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    # the hole runs along Y (front -Y to back +Y): the section across it, normal Y, u = x, v = z
    for sid, y in (("y0", 0.0), ("y-30", -30.0), ("y30", 30.0)):
        j.section(sid, f"y={y:g} section (u = x, v = z): 120 x 30 minus the bore R6 at mid length, mid height",
                  ((0, y, 0), (0, -1, 0), X), {"outline": rect(-L / 2, 0, L / 2, H), "hole": [circle((0, ZC), R)]},
                  L * H - PI * R * R)
    j.section("z5", "z=5 section: the full 120 x 80 rectangle below the bore", zplane(5.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2)}, L * W)
    j.bore("hole", "Ø12 bore from the front face to the back face", (0.0, 0.0, ZC), Y, R, (-30.0, 0.0, 30.0))
    j.column("hole.through", "the bore's axis line is open from the front face to the back face", (0.0, 0.0, ZC), Y,
             -W / 2 - 1, W / 2 + 1, [])
    for p, what in (((0, -W / 2 + PROBE, ZC), "in the bore's mouth on the front face"),
                    ((0, W / 2 - PROBE, ZC), "in the bore's mouth on the back face")):
        j.probe(p, False, what)
    for p, what in (((-L / 2 + 5, 0, ZC), "left end at the bore's height: no hole from the side"),
                    ((L / 2 - 5, 0, ZC), "right end at the bore's height: no hole from the side"),
                    ((0, 0, H - 3), "above the bore: no hole from the top"),
                    ((0, 0, 3), "below the bore: no hole from the bottom")):
        j.probe(p, True, what)
    for sx in (-1, 1):
        for sy in (-1, 1):
            j.probe((sx * (L / 2 - PROBE), sy * (W / 2 - PROBE), H / 2), True, "0.1 inside a vertical edge (sharp)")
            j.probe((sx * (L / 2 - PROBE), sy * 20, H - PROBE), True, "0.1 inside a top edge (sharp)")
    for p, what in (((L / 2 + PROBE, 0, 5), "outside the right end"), ((0, W / 2 + PROBE, 5), "outside the back face"),
                    ((20, 0, H + PROBE), "above the top face")):
        j.probe(p, False, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_placed(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
