"""Independent oracle, imported-edits IE01: the four Ø8 through holes of an imported plate enlarged to Ø10, centres
unchanged.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Plate [0,120] x [0,80] x [0,12], part frame unchanged, every edge sharp; hole centres (measured on the base,
not named in the request) (14.6, 11.8), (103.7, 12.9), (105.2, 66.4), (16.3, 68.5), all through along Z.
State ``base``: radius 4; state ``out``: radius 5.

    V(r) = 120 * 80 * 12 - 4 * pi * r^2 * 12;  V_base = 115200 - 768 pi,  V_out = 115200 - 1200 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "IE01"
VERSION = "nexurgy.uc-case-oracle.IE01/1"
L, W, T = 120.0, 80.0, 12.0
HOLES = ((14.6, 11.8), (103.7, 12.9), (105.2, 66.4), (16.3, 68.5))
RADIUS = {"base": 4.0, "out": 5.0}
VOLUME = {s: L * W * T - 4 * PI * r * r * T for s, r in RADIUS.items()}


def plate(j, r: float) -> None:
    j.volume(L * W * T - 4 * PI * r * r * T)
    j.bbox((0, 0, 0), (L, W, T))
    pieces = {"outline": rect(0, 0, L, W), "holes": [circle(h, r) for h in HOLES]}
    for sid, z, cap in (("z0", 0.0, True), ("z6", 6.0, False), ("z12", T, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: 120 x 80 with four holes R{r:g}", zplane(z), pieces,
                  L * W - 4 * PI * r * r, cap)
    for i, h in enumerate(HOLES, 1):
        vertical_hole(j, f"hole{i}", h, r, 0.0, T, (1.0, 6.0, 11.0))
        j.probe((h[0], h[1] + r - PROBE, T - PROBE), False, f"hole{i}: 0.1 inside its rim at the top (no chamfer)")
        j.probe((h[0], h[1] + r + PROBE, T - PROBE), True, f"hole{i}: 0.1 outside its rim at the top (sharp)")
    j.section("y40", "y=40 section (u = x, v = z): full 120 x 12 strip between the holes",
              ((0, 40, 0), (0, -1, 0), X), {"strip": rect(0, 0, L, T)}, L * T)
    for x, y in ((60, 40), (10, 40), (60, 5), (60, 75)):
        j.column(f"plate@{x},{y}", f"({x},{y}): plate material z 0..12", (x, y, 0), Z, -1, T + 1, [(0.0, T)])
    for x, y in ((PROBE, PROBE), (L - PROBE, PROBE), (L - PROBE, W - PROBE), (PROBE, W - PROBE)):
        j.probe((x, y, T / 2), True, "0.1 inside a vertical corner edge (sharp)")
        j.probe((x, y, T - PROBE), True, "0.1 inside a top corner (sharp)")


TRUTH = {"base": lambda j: plate(j, RADIUS["base"]), "out": lambda j: plate(j, RADIUS["out"])}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
