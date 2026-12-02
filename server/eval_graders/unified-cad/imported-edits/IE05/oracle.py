"""Independent oracle, imported-edits IE05: both Ø6.6 through holes of an imported plate counterbored Ø11 x 6.5 from
the top face.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Plate [0,90] x [0,50] x [0,15], top face z = 15, part frame unchanged, every outer edge sharp; hole centres
(measured on the base, not named in the request) (18.6, 24.2) and (71.3, 25.8); through holes R3.3 along Z. State
``base``: plain holes; state ``out``: each hole also has a flat-bottomed counterbore R5.5 from z = 15 down to
z = 15 - 6.5 = 8.5, coaxial.

    V_base = 90 * 50 * 15 - 2 * pi * 3.3^2 * 15 = 67500 - 326.7 pi
    V_out  = 67500 - 2 * pi * (3.3^2 * 8.5 + 5.5^2 * 6.5) = 67500 - 578.38 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, zplane  # noqa: E402

CASE = "IE05"
VERSION = "nexurgy.uc-case-oracle.IE05/1"
L, W, T = 90.0, 50.0, 15.0
HOLES = ((18.6, 24.2), (71.3, 25.8))
RH, RC, DEPTH = 3.3, 5.5, 6.5
ZC = T - DEPTH  # counterbore floor, z = 8.5
VOLUME = {"base": L * W * T - 2 * PI * RH ** 2 * T, "out": L * W * T - 2 * PI * (RH ** 2 * ZC + RC ** 2 * DEPTH)}


def common(j) -> None:
    j.bbox((0, 0, 0), (L, W, T))
    j.section("z0", "z=0 face: bottom with the two holes R3.3", zplane(0.0),
              {"outline": rect(0, 0, L, W), "holes": [circle(h, RH) for h in HOLES]}, L * W - 2 * PI * RH ** 2, True)
    j.section("z4", "z=4 section: plate with the two holes R3.3", zplane(4.0),
              {"outline": rect(0, 0, L, W), "holes": [circle(h, RH) for h in HOLES]}, L * W - 2 * PI * RH ** 2)
    for x, y in ((45, 25), (5, 5), (85, 45)):
        j.column(f"plate@{x},{y}", f"({x},{y}): plate material z 0..15", (x, y, 0), Z, -1, T + 1, [(0.0, T)])
    for i, (x, y) in enumerate(HOLES, 1):
        j.column(f"hole{i}.through", f"hole{i} open z 0..15 on its axis", (x, y, 0), Z, -1, T + 1, [])
        j.bore(f"hole{i}", f"hole{i} R3.3 at ({x:g},{y:g})", (x, y, 0), Z, RH, (1.0, 4.0, 7.5))
        j.probe((x + RH + PROBE, y, PROBE), True, f"hole{i}: sharp rim at the bottom face")
    for x, y in ((PROBE, PROBE), (L - PROBE, W - PROBE)):
        j.probe((x, y, T - PROBE), True, "sharp outer top corner")


def base_state(j) -> None:
    j.volume(VOLUME["base"])
    common(j)
    j.section("z12", "z=12 section: plate with the two holes R3.3", zplane(12.0),
              {"outline": rect(0, 0, L, W), "holes": [circle(h, RH) for h in HOLES]}, L * W - 2 * PI * RH ** 2)
    j.section("z15", "z=15 top face with the two holes R3.3", zplane(T),
              {"outline": rect(0, 0, L, W), "holes": [circle(h, RH) for h in HOLES]}, L * W - 2 * PI * RH ** 2, True)
    for i, (x, y) in enumerate(HOLES, 1):
        j.bore(f"hole{i}.upper", f"hole{i} R3.3 near the top", (x, y, 0), Z, RH, (10.0, 14.0))
        j.column(f"hole{i}.wall", f"({x + 4.4:g},{y:g}): solid z 0..15 beside hole{i}", (x + 4.4, y, 0), Z, -1, T + 1,
                 [(0.0, T)])


def out_state(j) -> None:
    j.volume(VOLUME["out"])
    common(j)
    j.section("z12", "z=12 section: plate with the two counterbores R5.5", zplane(12.0),
              {"outline": rect(0, 0, L, W), "cbores": [circle(h, RC) for h in HOLES]}, L * W - 2 * PI * RC ** 2)
    j.section("z15", "z=15 top face with the two counterbores R5.5", zplane(T),
              {"outline": rect(0, 0, L, W), "cbores": [circle(h, RC) for h in HOLES]}, L * W - 2 * PI * RC ** 2, True)
    j.section("z8.5", "z=8.5 faces: the two flat counterbore floors (annuli R3.3..R5.5)", zplane(ZC),
              {"outer": [circle(h, RC) for h in HOLES], "inner": [circle(h, RH) for h in HOLES]},
              2 * PI * (RC ** 2 - RH ** 2), True)
    j.section("x18.6", "x=18.6 section (u = y, v = z) through hole1's axis: stepped hole",
              ((HOLES[0][0], 0, 0), X, (0, 1, 0)),
              {"left": [("seg", (0, 0), (24.2 - RH, 0)), ("seg", (24.2 - RH, 0), (24.2 - RH, ZC)),
                        ("seg", (24.2 - RH, ZC), (24.2 - RC, ZC)), ("seg", (24.2 - RC, ZC), (24.2 - RC, T)),
                        ("seg", (24.2 - RC, T), (0, T)), ("seg", (0, T), (0, 0))],
               "right": [("seg", (24.2 + RH, 0), (W, 0)), ("seg", (W, 0), (W, T)), ("seg", (W, T), (24.2 + RC, T)),
                         ("seg", (24.2 + RC, T), (24.2 + RC, ZC)), ("seg", (24.2 + RC, ZC), (24.2 + RH, ZC)),
                         ("seg", (24.2 + RH, ZC), (24.2 + RH, 0))]},
              W * T - 2 * RH * ZC - 2 * RC * DEPTH)
    for i, (x, y) in enumerate(HOLES, 1):
        j.bore(f"cbore{i}", f"counterbore{i} R5.5 at ({x:g},{y:g})", (x, y, 0), Z, RC, (9.5, 12.0, 14.5))
        j.column(f"cbore{i}.floor", f"({x + 4.4:g},{y:g}) between R3.3 and R5.5: material z 0..8.5", (x + 4.4, y, 0), Z,
                 -1, T + 1, [(0.0, ZC)])
        for p, mat, what in (((x + 4.4, y, ZC - PROBE), True, "0.1 below the counterbore floor"),
                             ((x + 4.4, y, ZC + PROBE), False, "0.1 above the counterbore floor"),
                             ((x + RC + PROBE, y, T - PROBE), True, "0.1 outside the counterbore rim (sharp)"),
                             ((x + RC - PROBE, y, ZC + PROBE), False, "sharp counterbore floor corner")):
            j.probe(p, mat, f"hole{i}: {what}")


TRUTH = {"base": base_state, "out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
