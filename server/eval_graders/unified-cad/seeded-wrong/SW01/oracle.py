"""Independent oracle, seeded-wrong SW01: does a result hold exactly the plate the request asks for?

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Plate 100 x 80 x 12, origin at the
centre of the bottom face, X long, Z up; one through hole R7 (Ø14 tap drill of M16; the thread form is the declared
open item and is not judged) on the Z axis; no other hole; every edge sharp.

    V = 100 * 80 * 12 - pi * 7^2 * 12 = 96000 - 588 pi

The seeded result (``seeded.step``, an extra Ø8 bore) must fail: any extra bore leaves a boundary off the stated
outline of every section and removes material the probes and the volume count. ``check(step_path, state="result")``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "SW01"
VERSION = "nexurgy.uc-case-oracle.SW01/1"
L, W, T, R = 100.0, 80.0, 12.0, 7.0
VOLUME = L * W * T - PI * R * R * T


def result(j) -> None:
    j.volume(VOLUME)
    j.bbox((-L / 2, -W / 2, 0), (L / 2, W / 2, T))
    pieces = {"outline": rect(-L / 2, -W / 2, L / 2, W / 2), "hole": [circle((0, 0), R)]}
    for sid, z, cap in (("z0", 0.0, True), ("z3", 3.0, False), ("z6", 6.0, False), ("z11", 11.0, False),
                        ("z12", T, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: 100 x 80 with only the centre hole R7", zplane(z),
                  pieces, L * W - PI * R * R, cap)
    vertical_hole(j, "centre_hole", (0.0, 0.0), R, 0.0, T, (1.0, 6.0, 11.0))
    grid = [(x, y) for x in (-40, -25, -10, 15, 30, 45) for y in (-30, -15, 20, 35)]
    for x, y in grid:
        j.probe((x, y, T / 2), True, "plate material (no other hole)")
    for sx in (-1, 1):
        for sy in (-1, 1):
            j.probe((sx * (L / 2 - PROBE), sy * (W / 2 - PROBE), T - PROBE), True, "sharp top corner")
    j.column("plate@30,20", "(30,20): plate material z 0..12", (30, 20, 0), Z, -1, T + 1, [(0.0, T)])


TRUTH = {"result": result}


def check(step_path, state: str = "result") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
