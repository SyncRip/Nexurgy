"""Independent oracle, imported-edits IE10: the raised pad of an imported base plate made 5 mm higher, same outline.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Part frame unchanged, every edge sharp. Plate [0,100] x [0,70] x [0,8] (top face z = 8) with two through holes
R3.3 along Z at (9.2, 60.4) and (90.6, 9.7); a pad with vertical walls standing on the plate's top face, its outline
the pentagon (22.5, 16.5), (71.5, 16.5), (71.5, 39.5), (61.5, 49.5), (22.5, 49.5) (the rectangle [22.5,71.5] x
[16.5,49.5] with its (71.5, 49.5) corner chamfered 10 x 10; the chamfer wall lies on x + y = 111). Outline and top
face are measured on the base, not named in the request. State ``base``: pad top z = 14 (height 6); state ``out``: pad
top z = 14 + 5 = 19 (height 11).

    A_pad = 49 * 33 - 10 * 10 / 2 = 1567
    V(h)  = 100 * 70 * 8 - 2 * pi * 3.3^2 * 8 + 1567 h;  V_base = V(6) = 65402 - 174.24 pi,  V_out = V(11) = 73237 - 174.24 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, seg, vertical_hole, zplane  # noqa: E402

CASE = "IE10"
VERSION = "nexurgy.uc-case-oracle.IE10/1"
L, W, T = 100.0, 70.0, 8.0
HOLES, RH = ((9.2, 60.4), (90.6, 9.7)), 3.3
PAD = ((22.5, 16.5), (71.5, 16.5), (71.5, 39.5), (61.5, 49.5), (22.5, 49.5))
A_PAD = 49 * 33 - 10 * 10 / 2
TOP = {"base": 14.0, "out": 19.0}
VOLUME = {s: L * W * T - 2 * PI * RH ** 2 * T + A_PAD * (z - T) for s, z in TOP.items()}


def pad_outline() -> list:
    return [seg(a, b) for a, b in zip(PAD, PAD[1:] + PAD[:1])]


def base_plate(j, state: str) -> None:
    top = TOP[state]
    j.volume(VOLUME[state])
    j.bbox((0, 0, 0), (L, W, top))
    holes = [circle(h, RH) for h in HOLES]
    j.section("z4", "z=4 section: plate 100 x 70 with the two holes R3.3", zplane(4.0),
              {"outline": rect(0, 0, L, W), "holes": holes}, L * W - 2 * PI * RH ** 2)
    j.section("z8", "z=8 plate top face around the pad, with the two holes", zplane(T),
              {"outline": rect(0, 0, L, W), "pad": pad_outline(), "holes": holes},
              L * W - A_PAD - 2 * PI * RH ** 2, True)
    for z in sorted({11.0, (T + top) / 2, top - 1.0}):
        j.section(f"z{z:g}", f"z={z:g} section: the pad outline (chamfered corner)", zplane(z), {"pad": pad_outline()},
                  A_PAD)
    j.section(f"z{top:g}", f"z={top:g} the pad's top face", zplane(top), {"pad": pad_outline()}, A_PAD, True)
    for i, h in enumerate(HOLES, 1):
        vertical_hole(j, f"hole{i}", h, RH, 0.0, T, (1.0, 4.0, 7.0))
    for x, y in ((47, 33), (25, 19), (69, 19), (25, 47), (64, 44)):
        j.column(f"pad@{x},{y}", f"({x},{y}) inside the pad: material z 0..{top:g}", (x, y, 0), Z, -1, 25, [(0.0, top)])
    for x, y in ((68, 45), (20, 33), (47, 52), (47, 14), (74, 30), (5, 5)):
        j.column(f"plate@{x},{y}", f"({x},{y}) outside the pad: plate material z 0..8", (x, y, 0), Z, -1, 25,
                 [(0.0, T)])
    d = math.sqrt(0.5)
    for z in (T + 0.5, top - 0.5):
        for p, mat, what in (((66.5 - PROBE * d, 44.5 - PROBE * d, z), True, "0.1 inside the chamfer wall"),
                             ((66.5 + PROBE * d, 44.5 + PROBE * d, z), False, "0.1 outside the chamfer wall"),
                             ((22.5 + PROBE, 33, z), True, "0.1 inside the -X wall"),
                             ((22.5 - PROBE, 33, z), False, "0.1 outside the -X wall"),
                             ((71.5 - PROBE, 30, z), True, "0.1 inside the +X wall"),
                             ((47, 49.5 + PROBE, z), False, "0.1 outside the +Y wall")):
            j.probe(p, mat, f"z={z:g}: {what}")
    for p, mat, what in (((47, 33, top - PROBE), True, "0.1 under the pad top"),
                         ((47, 33, top + PROBE), False, "0.1 above the pad top"),
                         ((22.5 + PROBE, 16.5 + PROBE, top - PROBE), True, "sharp pad top corner"),
                         ((22.5 - PROBE, 33, T + PROBE), False, "sharp pad foot (no fillet)"),
                         ((PROBE, PROBE, T - PROBE), True, "sharp plate top corner"),
                         ((L - PROBE, W - PROBE, PROBE), True, "sharp plate bottom corner")):
        j.probe(p, mat, what)


TRUTH = {"base": lambda j: base_plate(j, "base"), "out": lambda j: base_plate(j, "out")}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
