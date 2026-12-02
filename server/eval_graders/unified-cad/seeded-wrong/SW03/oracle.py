"""Independent oracle, seeded-wrong SW03 (a change): does a result hold exactly the parent plus the requested hole?

Truth (analytic, from the frozen request ``request.txt`` and the parent description in ``result_build.py``; never a
built shape). Parent: plate [0,100] x [0,60] x [0,10], positioning hole R3 through at (31.4, 22.6), sharp edges. The
request: one Ø10 through hole midway between the positioning hole's centre and the +X end face (x = 100), same y:
centre ((31.4 + 100) / 2, 22.6) = (65.7, 22.6), radius 5. State ``parent``: the parent; state ``result``: the parent
with the new hole and nothing else changed.

    V_parent = 60000 - 90 pi;  V_result = 60000 - 90 pi - 250 pi = 60000 - 340 pi

The seeded result (``seeded.step``, an extra corner notch) must fail. ``check(step_path, state="result")``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "SW03"
VERSION = "nexurgy.uc-case-oracle.SW03/1"
L, W, T = 100.0, 60.0, 10.0
POS, RP = (31.4, 22.6), 3.0
NEW, RN = ((POS[0] + L) / 2, POS[1]), 5.0  # (65.7, 22.6)
HOLES = {"parent": [(POS, RP)], "result": [(POS, RP), (NEW, RN)]}
VOLUME = {s: L * W * T - sum(PI * r * r * T for _, r in hs) for s, hs in HOLES.items()}


def plate(j, state: str) -> None:
    holes = HOLES[state]
    j.volume(VOLUME[state])
    j.bbox((0, 0, 0), (L, W, T))
    pieces = {"outline": rect(0, 0, L, W), "holes": [circle(c, r) for c, r in holes]}
    area = L * W - sum(PI * r * r for _, r in holes)
    for sid, z, cap in (("z0", 0.0, True), ("z5", 5.0, False), ("z10", T, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: 100 x 60 with {len(holes)} hole(s)", zplane(z),
                  pieces, area, cap)
    for c, r in holes:
        vertical_hole(j, f"hole@{c[0]:g},{c[1]:g}", c, r, 0.0, T, (1.0, 5.0, 9.0))
    for x, y in ((6, 54), (3, 57), (10, 50), (94, 54), (6, 6), (94, 6), (50, 45), (80, 40)):
        j.column(f"plate@{x},{y}", f"({x},{y}): plate material z 0..10", (x, y, 0), Z, -1, T + 1, [(0.0, T)])
    for x, y in ((PROBE, PROBE), (L - PROBE, PROBE), (L - PROBE, W - PROBE), (PROBE, W - PROBE)):
        j.probe((x, y, T / 2), True, "0.1 inside a corner edge (corner intact, sharp)")
    if state == "parent":
        j.probe((*NEW, T / 2), True, "no hole yet at the new hole's place")


TRUTH = {"parent": lambda j: plate(j, "parent"), "result": lambda j: plate(j, "result")}


def check(step_path, state: str = "result") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
