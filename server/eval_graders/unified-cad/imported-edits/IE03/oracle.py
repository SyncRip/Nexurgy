"""Independent oracle, imported-edits IE03: the centred blind pocket of an imported block deepened so that its floor
lies 10 mm above the bottom face.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Block [0,80] x [0,60] x [0,40], part frame unchanged, outer edges sharp; pocket opening x [20,60] x y [15,45]
(40 x 30, centred, measured on the base), straight walls, sharp corners, flat floor. State ``base``: floor z = 28
(depth 12); state ``out``: floor z = 10 (the request: 10 mm above the bottom face z = 0; depth 30).

    V(f) = 80 * 60 * 40 - 40 * 30 * (40 - f);  V_base = 177600,  V_out = 156000

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PROBE, X, Y, Z, check_single, rect, zplane  # noqa: E402

CASE = "IE03"
VERSION = "nexurgy.uc-case-oracle.IE03/1"
L, W, H = 80.0, 60.0, 40.0
PX0, PY0, PX1, PY1 = 20.0, 15.0, 60.0, 45.0
FLOOR = {"base": 28.0, "out": 10.0}
VOLUME = {s: L * W * H - (PX1 - PX0) * (PY1 - PY0) * (H - f) for s, f in FLOOR.items()}


def block(j, state: str) -> None:
    f = FLOOR[state]
    pocket_area = (PX1 - PX0) * (PY1 - PY0)
    j.volume(VOLUME[state])
    j.bbox((0, 0, 0), (L, W, H))
    j.section("z0", "z=0 face: full 80 x 60 bottom", zplane(0.0), {"outline": rect(0, 0, L, W)}, L * W, True)
    j.section("zfloor", f"z={f:g} face: the pocket floor 40 x 30", zplane(f), {"floor": rect(PX0, PY0, PX1, PY1)},
              pocket_area, True)
    for z in sorted({(f + H) / 2, 39.0}):
        j.section(f"z{z:g}", f"z={z:g} section: 80 x 60 ring around the 40 x 30 pocket", zplane(z),
                  {"outline": rect(0, 0, L, W), "pocket": rect(PX0, PY0, PX1, PY1)}, L * W - pocket_area)
    j.section(f"z{f / 2:g}", f"z={f / 2:g} section: solid 80 x 60 below the floor", zplane(f / 2),
              {"outline": rect(0, 0, L, W)}, L * W)
    j.section("y30", "y=30 section (u = x, v = z): U shape of the pocket",
              ((0, 30, 0), (0, -1, 0), X),
              {"outline": [("seg", (0, 0), (L, 0)), ("seg", (L, 0), (L, H)), ("seg", (L, H), (PX1, H)),
                           ("seg", (PX1, H), (PX1, f)), ("seg", (PX1, f), (PX0, f)), ("seg", (PX0, f), (PX0, H)),
                           ("seg", (PX0, H), (0, H)), ("seg", (0, H), (0, 0))]},
              L * H - (PX1 - PX0) * (H - f))
    for x, y in ((40, 30), (22, 17), (58, 43)):
        j.column(f"pocket@{x},{y}", f"({x},{y}) in the pocket: material z 0..{f:g}, then open", (x, y, 0), Z, -1,
                 H + 1, [(0.0, f)])
    for x, y in ((10, 30), (40, 7), (70, 52)):
        j.column(f"wall@{x},{y}", f"({x},{y}) beside the pocket: material z 0..40", (x, y, 0), Z, -1, H + 1,
                 [(0.0, H)])
    j.column("along_x", f"y=30, z={(f + H) / 2:g} along X: walls 0..20 and 60..80", (0, 30, (f + H) / 2), X, -1,
             L + 1, [(0.0, PX0), (PX1, L)])
    j.column("along_y", f"x=40, z={(f + H) / 2:g} along Y: walls 0..15 and 45..60", (40, 0, (f + H) / 2), Y, -1,
             W + 1, [(0.0, PY0), (PY1, W)])
    zm = (f + H) / 2
    for p, mat, what in (((40, 30, f - PROBE), True, "0.1 below the pocket floor"),
                         ((40, 30, f + PROBE), False, "0.1 above the pocket floor"),
                         ((PX0 + PROBE, PY0 + PROBE, f + PROBE), False, "sharp pocket floor corner (no fillet)"),
                         ((PX0 - PROBE, 30, zm), True, "0.1 outside the -X pocket wall"),
                         ((PX0 + PROBE, 30, zm), False, "0.1 inside the -X pocket wall"),
                         ((PX1 + PROBE, 30, zm), True, "0.1 outside the +X pocket wall"),
                         ((40, PY1 + PROBE, zm), True, "0.1 outside the +Y pocket wall"),
                         ((40, PY1 - PROBE, zm), False, "0.1 inside the +Y pocket wall"),
                         ((PX0 - PROBE, PY0 - PROBE, H - PROBE), True, "sharp pocket rim (no chamfer)"),
                         ((PROBE, PROBE, H - PROBE), True, "sharp outer corner")):
        j.probe(p, mat, what)


TRUTH = {"base": lambda j: block(j, "base"), "out": lambda j: block(j, "out")}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
