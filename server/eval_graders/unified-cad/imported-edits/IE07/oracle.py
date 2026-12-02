"""Independent oracle, imported-edits IE07: the top-face rims of the four Ø8 through holes of an imported plate
chamfered C1 (1 mm x 45 deg); the bottom rims stay sharp.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Plate [0,100] x [0,70] x [0,10], top face z = 10, part frame unchanged, every outer edge sharp; hole centres
(measured on the base, not named in the request) (17.3, 13.6), (82.4, 11.9), (84.1, 57.2), (15.8, 55.7); through
holes R4 along Z. State ``base``: plain holes; state ``out``: each hole also has a 45 deg cone from R5 at z = 10 down
to R4 at z = 9 (radius r(z) = 4 + (z - 9) for z in [9, 10]); below z = 9 the hole is R4.

    chamfer ring per hole = frustum(R5, R4, h 1) - cylinder(R4, h 1) = pi (25 + 20 + 16) / 3 - 16 pi = 13 pi / 3
    V_base = 100 * 70 * 10 - 4 * pi * 4^2 * 10 = 70000 - 640 pi
    V_out  = 70000 - 640 pi - 4 * 13 pi / 3 = 70000 - 640 pi - 52 pi / 3

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, zplane  # noqa: E402

CASE = "IE07"
VERSION = "nexurgy.uc-case-oracle.IE07/1"
L, W, T = 100.0, 70.0, 10.0
HOLES = ((17.3, 13.6), (82.4, 11.9), (84.1, 57.2), (15.8, 55.7))
RH, C = 4.0, 1.0  # hole radius, chamfer leg (45 deg)
ZC = T - C  # where the cone meets the bore, z = 9
VOLUME = {"base": L * W * T - 4 * PI * RH ** 2 * T, "out": L * W * T - 4 * PI * RH ** 2 * T - 4 * 13 * PI / 3}


def holes(r: float) -> list:
    return [circle(h, r) for h in HOLES]


def common(j) -> None:
    j.bbox((0, 0, 0), (L, W, T))
    plain = L * W - 4 * PI * RH ** 2
    j.section("z0", "z=0 bottom face with the four holes R4 (sharp rims)", zplane(0.0),
              {"outline": rect(0, 0, L, W), "holes": holes(RH)}, plain, True)
    j.section("z5", "z=5 section: plate with the four holes R4", zplane(5.0),
              {"outline": rect(0, 0, L, W), "holes": holes(RH)}, plain)
    j.section("z8.5", "z=8.5 section: still the four holes R4 (the chamfer is 1 deep only)", zplane(8.5),
              {"outline": rect(0, 0, L, W), "holes": holes(RH)}, plain)
    for x, y in ((50, 35), (5, 35), (50, 5), (95, 65)):
        j.column(f"plate@{x},{y}", f"({x},{y}): plate material z 0..10", (x, y, 0), Z, -1, T + 1, [(0.0, T)])
    for i, (x, y) in enumerate(HOLES, 1):
        j.bore(f"hole{i}", f"hole{i} R4 at ({x:g},{y:g})", (x, y, 0), Z, RH, (1.0, 5.0, 8.5))
        j.column(f"hole{i}.through", f"hole{i} open z 0..10 on its axis", (x, y, 0), Z, -1, T + 1, [])
        j.probe((x + RH + PROBE, y, PROBE), True, f"hole{i}: 0.1 outside its rim at the bottom face (sharp)")
        j.probe((x - RH - PROBE, y, PROBE), True, f"hole{i}: 0.1 outside its rim at the bottom face, -X side (sharp)")
    for x, y in ((PROBE, PROBE), (L - PROBE, PROBE), (L - PROBE, W - PROBE), (PROBE, W - PROBE)):
        j.probe((x, y, T - PROBE), True, "0.1 inside an outer top corner (sharp)")
        j.probe((x, y, PROBE), True, "0.1 inside an outer bottom corner (sharp)")


def base_state(j) -> None:
    j.volume(VOLUME["base"])
    common(j)
    j.section("z10", "z=10 top face with the four holes R4", zplane(T),
              {"outline": rect(0, 0, L, W), "holes": holes(RH)}, L * W - 4 * PI * RH ** 2, True)
    for i, (x, y) in enumerate(HOLES, 1):
        j.bore(f"hole{i}.upper", f"hole{i} R4 near the top", (x, y, 0), Z, RH, (9.5, 9.9))
        j.probe((x + RH + PROBE, y, T - PROBE), True, f"hole{i}: 0.1 outside its rim at the top (sharp)")


def out_state(j) -> None:
    j.volume(VOLUME["out"])
    common(j)
    j.section("z10", "z=10 top face with the four chamfer mouths R5", zplane(T),
              {"outline": rect(0, 0, L, W), "mouths": holes(RH + C)}, L * W - 4 * PI * (RH + C) ** 2, True)
    j.section("z9.5", "z=9.5 section: the four chamfer cones at R4.5", zplane(9.5),
              {"outline": rect(0, 0, L, W), "cones": holes(RH + 0.5)}, L * W - 4 * PI * (RH + 0.5) ** 2)
    for i, (x, y) in enumerate(HOLES, 1):
        for z in (9.25, 9.5, 9.75):
            j.bore(f"cone{i}_z{z:g}", f"hole{i} chamfer cone at z={z:g}: R{RH + z - ZC:g}", (x, y, z), Z, RH + z - ZC,
                   (0,))
        j.column(f"cone{i}.entry", f"({x + RH + 0.5:g},{y:g}): material z 0..9.5 (cone from the top, 45 deg)",
                 (x + RH + 0.5, y, 0), Z, -1, T + 1, [(0.0, ZC + 0.5)])
        for p, mat, what in (((x + RH + C + PROBE, y, T - PROBE), True, "0.1 outside the chamfer mouth (sharp)"),
                             ((x + RH + C - 2 * PROBE, y, T - PROBE), False, "in the cone just below the mouth"),
                             ((x - RH - 0.5 + PROBE, y, ZC + 0.5 - 2 * PROBE), True, "under the cone, -X side"),
                             ((x, y - RH - 0.5 + 2 * PROBE, ZC + 0.5 + PROBE), False, "in the cone, -Y side"),
                             ((x + RH + PROBE, y, ZC - PROBE), True, "0.1 below the cone, outside R4")):
            j.probe(p, mat, f"hole{i}: {what}")


TRUTH = {"base": base_state, "out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
