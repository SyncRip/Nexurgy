"""Independent oracle, seeded-wrong SW04 (a change): does a result hold exactly the parent with its four vertical
edges rounded R5?

Truth (analytic, from the frozen request ``request.txt`` and the parent description in ``result_build.py``; never a
built shape). Parent: block [0,80] x [0,50] x [0,30], centre through hole R6 along Z at (40, 25), sharp edges. The
request: the four edges parallel to Z rounded R5 (arc centres (5,5), (75,5), (75,45), (5,45)); top and bottom edges
stay sharp; nothing else changes. State ``parent``: the parent; state ``result``: the rounded block.

    A_parent = 80 * 50 - 36 pi;  A_result = A_parent - 4 * (5^2 - pi 5^2 / 4) = 3900 - 11 pi;  V = 30 * A

The seeded result (``seeded.step``, an extra Ø8 bore) must fail. ``check(step_path, state="result")``.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, Z, arc, check_single, circle, rect, seg, vertical_hole, zplane  # noqa: E402

CASE = "SW04"
VERSION = "nexurgy.uc-case-oracle.SW04/1"
L, W, H, RF = 80.0, 50.0, 30.0, 5.0
HOLE, RH = (40.0, 25.0), 6.0
CORNERS = ((L - RF, RF, -90.0), (L - RF, W - RF, 0.0), (RF, W - RF, 90.0), (RF, RF, 180.0))  # centre, start angle
AREA = {"parent": L * W - PI * RH * RH, "result": L * W - PI * RH * RH - 4 * (RF * RF - PI * RF * RF / 4)}
VOLUME = {s: a * H for s, a in AREA.items()}


def outline(state: str) -> list:
    if state == "parent":
        return rect(0, 0, L, W)
    return [seg((RF, 0), (L - RF, 0)), arc((L - RF, RF), RF, -90, 0), seg((L, RF), (L, W - RF)),
            arc((L - RF, W - RF), RF, 0, 90), seg((L - RF, W), (RF, W)), arc((RF, W - RF), RF, 90, 180),
            seg((0, W - RF), (0, RF)), arc((RF, RF), RF, 180, 270)]


def block(j, state: str) -> None:
    j.volume(VOLUME[state])
    j.bbox((0, 0, 0), (L, W, H))
    pieces = {"outline": outline(state), "hole": [circle(HOLE, RH)]}
    for sid, z, cap in (("z0", 0.0, True), ("z15", 15.0, False), ("z30", H, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: block outline with the centre hole R6", zplane(z),
                  pieces, AREA[state], cap)
    vertical_hole(j, "centre_hole", HOLE, RH, 0.0, H, (1.0, 15.0, 29.0))
    for x, y in ((15, 25), (65, 25), (40, 8), (40, 42), (20, 10), (60, 40)):
        j.column(f"block@{x},{y}", f"({x},{y}): material z 0..30", (x, y, 0), Z, -1, H + 1, [(0.0, H)])
    for x, y in ((RF, PROBE), (L - PROBE, RF), (L / 2, W - PROBE)):
        j.probe((x, y, H - PROBE), True, "sharp top edge (no round)")
        j.probe((x, y, PROBE), True, "sharp bottom edge (no round)")
    d = RF * (1 - 1 / math.sqrt(2))  # the round's depth on the corner diagonal
    for cx, cy, a0 in CORNERS:
        ux, uy = math.cos(math.radians(a0 + 45)), math.sin(math.radians(a0 + 45))
        corner = (cx + RF * math.sqrt(2) * ux, cy + RF * math.sqrt(2) * uy)
        if state == "parent":
            j.probe((corner[0] - ux * PROBE, corner[1] - uy * PROBE, H / 2), True, "sharp vertical corner")
        else:
            on = (cx + RF * ux, cy + RF * uy)
            j.probe((on[0] - ux * PROBE, on[1] - uy * PROBE, H / 2), True, "0.1 inside the round")
            j.probe((on[0] + ux * PROBE, on[1] + uy * PROBE, H / 2), False, "0.1 outside the round")
            j.probe((corner[0] - ux * (d - 2 * PROBE), corner[1] - uy * (d - 2 * PROBE), H / 2), False,
                    "the old sharp corner is gone")
            j.normals(f"round@{cx:g},{cy:g}", f"R5 round about ({cx:g},{cy:g}): radial normals",
                      [((cx + RF * math.cos(math.radians(a)), cy + RF * math.sin(math.radians(a)), z),
                        (math.cos(math.radians(a)), math.sin(math.radians(a)), 0))
                       for a in (a0 + 15, a0 + 45, a0 + 75) for z in (3.0, 15.0, 27.0)])


TRUTH = {"parent": lambda j: block(j, "parent"), "result": lambda j: block(j, "result")}


def check(step_path, state: str = "result") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
