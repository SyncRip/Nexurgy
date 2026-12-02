"""Independent oracle, imported-edits IE09: one Ø6 through hole added to an imported plate, midway between its two
Ø8 through holes.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Plate [0,100] x [0,60] x [0,12], part frame unchanged, every edge sharp; hole centres (measured on the base, not
named in the request) (18.7, 14.2) and (71.5, 39.6), through holes R4 along Z. State ``base``: those two holes; state
``out``: also a through hole R3 along Z at their midpoint ((18.7 + 71.5) / 2, (14.2 + 39.6) / 2) = (45.1, 26.9).

    V_base = 100 * 60 * 12 - 2 * pi * 4^2 * 12 = 72000 - 384 pi
    V_out  = V_base - pi * 3^2 * 12 = 72000 - 492 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "IE09"
VERSION = "nexurgy.uc-case-oracle.IE09/1"
L, W, T = 100.0, 60.0, 12.0
HOLES, RH = ((18.7, 14.2), (71.5, 39.6)), 4.0
MID, RN = ((18.7 + 71.5) / 2, (14.2 + 39.6) / 2), 3.0  # (45.1, 26.9)
VOLUME = {"base": L * W * T - 2 * PI * RH ** 2 * T, "out": L * W * T - 2 * PI * RH ** 2 * T - PI * RN ** 2 * T}


def plate(j, state: str) -> None:
    new = state == "out"
    j.volume(VOLUME[state])
    j.bbox((0, 0, 0), (L, W, T))
    pieces = {"outline": rect(0, 0, L, W), "holes": [circle(h, RH) for h in HOLES]}
    area = L * W - 2 * PI * RH ** 2
    if new:
        pieces["new_hole"] = [circle(MID, RN)]
        area -= PI * RN ** 2
    for sid, z, cap in (("z0", 0.0, True), ("z6", 6.0, False), ("z12", T, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: plate with the two holes R4"
                  + (" and the new hole R3 at their midpoint" if new else ""), zplane(z), pieces, area, cap)
    for i, h in enumerate(HOLES, 1):
        vertical_hole(j, f"hole{i}", h, RH, 0.0, T, (1.0, 6.0, 11.0))
    if new:
        vertical_hole(j, "new_hole", MID, RN, 0.0, T, (1.0, 6.0, 11.0))
        for z in (PROBE, T - PROBE):
            j.probe((MID[0] + RN + PROBE, MID[1], z), True, "0.1 outside the new hole's rim (sharp)")
    else:
        j.column("midpoint", "the midpoint of the two holes: plate material z 0..12", (*MID, 0), Z, -1, T + 1,
                 [(0.0, T)])
    j.section("y5", "y=5 section (u = x, v = z): full 100 x 12 strip", ((0, 5, 0), (0, -1, 0), X), {"strip": rect(0, 0, L, T)},
              L * T)
    for x, y in ((50, 50), (5, 30), (95, 30), (30, 45)):
        j.column(f"plate@{x},{y}", f"({x},{y}): plate material z 0..12", (x, y, 0), Z, -1, T + 1, [(0.0, T)])
    for x, y in ((PROBE, PROBE), (L - PROBE, PROBE), (L - PROBE, W - PROBE), (PROBE, W - PROBE)):
        j.probe((x, y, T - PROBE), True, "0.1 inside a top corner (sharp)")


TRUTH = {"base": lambda j: plate(j, "base"), "out": lambda j: plate(j, "out")}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
