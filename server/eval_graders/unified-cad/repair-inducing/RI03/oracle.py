"""Independent oracle, repair-inducing case RI03: a mounting plate with a 3 x 2 grid of holes whose top mouths are
chamfered C1, and an obround through slot.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: origin at
the plate's lower left front corner, plate x 0..150, y 0..90, z 0..10. Six R3.3 through holes at x = 17.5, 75,
132.5 (17.5 from the left end face, pitch 57.5) and y = 12.5, 77.5 (12.5 from the front face, pitch 65). Each top
mouth carries an equal-leg 1 x 45 deg chamfer: a cone from R3.3 at z = 9 to R4.3 at z = 10; the bottom mouths are
sharp. An obround through slot centred at (75, 45): 12 wide, 40 long along X, R6 ends centred at x = 61 and 89. Every
other edge sharp.

    V = 150*90*10 - 6 * pi 3.3^2 * 10 - 6 * pi ((4.3^2 + 4.3*3.3 + 3.3^2) / 3 - 3.3^2) * 1 - (28*12 + 36 pi) * 10
      = 131640 - 1035.2 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, Z, arc, check_single, circle, rect, seg, zplane  # noqa: E402

CASE = "RI03"
VERSION = "nexurgy.uc-case-oracle.RI03/1"
L, W, T = 150.0, 90.0, 10.0
R, C = 3.3, 1.0  # hole radius, top mouth chamfer
HOLES = [(x, y) for y in (12.5, 77.5) for x in (17.5, 75.0, 132.5)]
SC, SL, SW = (75.0, 45.0), 40.0, 12.0  # slot centre, overall length along X, width
SR, SH = SW / 2, SL / 2 - SW / 2  # end radius, half distance between the end centres
CONE_EXTRA = PI * C * ((R + C) ** 2 + (R + C) * R + R ** 2) / 3 - PI * R ** 2 * C
SLOT_AREA = 2 * SH * SW + PI * SR ** 2
VOLUME = L * W * T - 6 * PI * R ** 2 * T - 6 * CONE_EXTRA - SLOT_AREA * T


def _slot() -> list[tuple]:
    (cx, cy), r, h = SC, SR, SH
    return [seg((cx - h, cy - r), (cx + h, cy - r)), arc((cx + h, cy), r, -90.0, 90.0),
            seg((cx + h, cy + r), (cx - h, cy + r)), arc((cx - h, cy), r, 90.0, 270.0)]


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((0.0, 0.0, 0.0), (L, W, T))
    j.section("z5", "z=5 section: the plate with six R3.3 holes and the obround slot", zplane(5.0),
              {"outline": rect(0, 0, L, W), "holes": [circle(h, R) for h in HOLES], "slot": _slot()},
              L * W - 6 * PI * R ** 2 - SLOT_AREA)
    j.section("z9.5", "z=9.5 section: the six top mouth chamfers at R3.8 and the slot", zplane(9.5),
              {"outline": rect(0, 0, L, W), "mouths": [circle(h, R + 0.5) for h in HOLES], "slot": _slot()},
              L * W - 6 * PI * (R + 0.5) ** 2 - SLOT_AREA)
    for i, (x, y) in enumerate(HOLES, 1):
        j.bore(f"hole{i}", f"hole {i} R3.3 at ({x:g},{y:g})", (x, y, 0.0), Z, R, (2.0, 6.0, 8.5))
        j.column(f"hole{i}.through", f"hole {i} open from bottom to top", (x, y, 0.0), Z, -1, T + 1, [])
        j.column(f"hole{i}.mouth", f"3.8 from hole {i}'s axis: material up to z 9.5 (the C1 cone at the top mouth only)",
                 (x + R + 0.5, y, 0.0), Z, -1, T + 1, [(0.0, 9.5)])
        j.probe((x - R - PROBE, y, PROBE), True, f"hole {i}: sharp bottom mouth")
    j.column("slot.through", "slot open from bottom to top at its centre", (*SC, 0.0), Z, -1, T + 1, [])
    (cx, cy) = SC
    for p, mat, what in (((cx - SL / 2 - PROBE, cy, 5), True, "0.1 beyond the slot's left end"),
                         ((cx - SL / 2 + PROBE, cy, 5), False, "0.1 inside the slot's left end"),
                         ((cx + SL / 2 + PROBE, cy, 5), True, "0.1 beyond the slot's right end"),
                         ((cx + SL / 2 - PROBE, cy, 5), False, "0.1 inside the slot's right end"),
                         ((cx, cy - SR - PROBE, 5), True, "0.1 outside the slot's front side"),
                         ((cx, cy + SR - PROBE, 5), False, "0.1 inside the slot's back side"),
                         ((cx - SL / 2 + 0.5, cy - SR + 0.5, 5), True, "a rectangle's corner region: material (round ends)"),
                         ((cx + SH, cy + SR + PROBE, T - PROBE), True, "sharp slot rim (no chamfer)"),
                         ((L - PROBE, W - PROBE, T - PROBE), True, "sharp plate corner"),
                         ((PROBE, PROBE, PROBE), True, "sharp plate corner at the origin")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
