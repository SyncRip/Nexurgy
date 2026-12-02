"""Independent oracle, seeded-wrong SW02: does a result hold exactly the shaft the request asks for?

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Shaft R20 (Ø40) about the Z axis from
z = 0 to z = 60 (origin at the centre of one end face); flat ends, sharp edges. The knurl is the declared open item and
is not judged (a plain cylinder is the modelled form the request allows).

    V = pi * 20^2 * 60 = 24000 pi

The seeded result (``seeded.step``, 55 long) must fail. ``check(step_path, state="result")``.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, Z, check_single, circle, rect, zplane  # noqa: E402

CASE = "SW02"
VERSION = "nexurgy.uc-case-oracle.SW02/1"
R, H = 20.0, 60.0
VOLUME = PI * R * R * H


def result(j) -> None:
    j.volume(VOLUME)
    j.bbox((-R, -R, 0), (R, R, H))
    for sid, z, cap in (("z0", 0.0, True), ("z30", 30.0, False), ("z57.5", 57.5, False), ("z60", H, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: circle R20", zplane(z), {"outline": [circle((0, 0), R)]},
                  PI * R * R, cap)
    j.section("y0", "y=0 section (u = x, v = z): 40 x 60 rectangle", ((0, 0, 0), (0, -1, 0), (1, 0, 0)),
              {"outline": rect(-R, 0, R, H)}, 2 * R * H)
    for x, y in ((0, 0), (15, 0), (-10, 12)):
        j.column(f"axis@{x},{y}", f"({x},{y}): material z 0..60", (x, y, 0), Z, -1, H + 1, [(0.0, H)])
    j.normals("cylinder", "outer cylinder R20: radial normals",
              [((R * math.cos(t), R * math.sin(t), z), (math.cos(t), math.sin(t), 0))
               for t in (0.2, 1.4, 2.6, 3.8, 5.0) for z in (5.0, 30.0, 57.0)])
    for p, mat, what in (((0, 0, H - PROBE), True, "0.1 below the far end face"),
                         ((0, 0, H + PROBE), False, "0.1 beyond the far end face"),
                         ((R - PROBE, 0, H - PROBE), True, "sharp far end edge (no chamfer)"),
                         ((R - PROBE, 0, PROBE), True, "sharp near end edge (no chamfer)"),
                         ((0, 0, -PROBE), False, "0.1 beyond the near end face")):
        j.probe(p, mat, what)


TRUTH = {"result": result}


def check(step_path, state: str = "result") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
