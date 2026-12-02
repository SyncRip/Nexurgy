"""Independent oracle, repair-inducing case RI02: a hub flange whose six bolt holes are turned 30 degrees off the X
axis, with two blind holes in the hub top on the X axis.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Axis Z, bottom face on z = 0. Disc R60,
z 0..12; hub R30, z 12..30; centre bore R16 through z 0..30. Six R4.5 through holes in the disc with centres on
R47.5 at 30 + 60k degrees from +X (counter-clockwise seen from +Z): no hole on the X axis. Two R3 flat-bottomed blind
holes from the hub top z = 30, 10 deep (floor z = 20), at (23, 0) and (-23, 0). Every edge sharp.

    V = pi (60^2 * 12 + 30^2 * 18 - 16^2 * 30 - 6 * 4.5^2 * 12 - 2 * 3^2 * 10) = 50082 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, Z, check_single, circle, zplane  # noqa: E402

CASE = "RI02"
VERSION = "nexurgy.uc-case-oracle.RI02/1"
RD, T, RH, HT, RB = 60.0, 12.0, 30.0, 30.0, 16.0  # disc radius and thickness, hub radius and top, centre bore
PCD_R, RBOLT = 47.5, 4.5
BOLT_DEG = (30.0, 90.0, 150.0, 210.0, 270.0, 330.0)
BOLTS = [(PCD_R * math.cos(math.radians(a)), PCD_R * math.sin(math.radians(a))) for a in BOLT_DEG]
HUB_HOLES, RHUB, HDEPTH = ((23.0, 0.0), (-23.0, 0.0)), 3.0, 10.0
VOLUME = PI * (RD ** 2 * T + RH ** 2 * (HT - T) - RB ** 2 * HT - 6 * RBOLT ** 2 * T - 2 * RHUB ** 2 * HDEPTH)


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-RD, -RD, 0.0), (RD, RD, HT))
    j.section("z6", "z=6 section: the disc with the centre bore and the six bolt holes at 30 + 60k deg", zplane(6.0),
              {"outline": [circle((0, 0), RD)], "bore": [circle((0, 0), RB)], "bolt_holes": [circle(c, RBOLT) for c in BOLTS]},
              PI * (RD ** 2 - RB ** 2 - 6 * RBOLT ** 2))
    j.section("z15", "z=15 section: the hub ring below the blind holes", zplane(15.0),
              {"outline": [circle((0, 0), RH)], "bore": [circle((0, 0), RB)]}, PI * (RH ** 2 - RB ** 2))
    j.section("z25", "z=25 section: the hub ring with the two blind holes on the X axis", zplane(25.0),
              {"outline": [circle((0, 0), RH)], "bore": [circle((0, 0), RB)], "holes": [circle(c, RHUB) for c in HUB_HOLES]},
              PI * (RH ** 2 - RB ** 2 - 2 * RHUB ** 2))
    j.bore("bore", "centre bore R16", (0.0, 0.0, 0.0), Z, RB, (6.0, 20.0, 27.0))
    j.column("bore.through", "centre bore open from bottom to top", (0.0, 0.0, 0.0), Z, -1, HT + 1, [])
    for i, (a, c) in enumerate(zip(BOLT_DEG, BOLTS), 1):
        j.bore(f"bolt{i}", f"bolt hole {i} R4.5 at {a:g} deg on R47.5", (*c, 0.0), Z, RBOLT, (3.0, 9.0))
        j.column(f"bolt{i}.through", f"bolt hole {i} open through the disc", (*c, 0.0), Z, -1, T + 1, [])
    for a in (0.0, 60.0, 120.0, 180.0, 240.0, 300.0):  # midway between bolt holes: no hole there
        j.probe((PCD_R * math.cos(math.radians(a)), PCD_R * math.sin(math.radians(a)), T / 2), True,
                f"on the bolt circle at {a:g} deg, between two holes")
    for i, c in enumerate(HUB_HOLES, 1):
        j.bore(f"hub{i}", f"hub blind hole {i} R3 at ({c[0]:g},{c[1]:g})", (*c, 0.0), Z, RHUB, (22.0, 28.0))
        j.column(f"hub{i}.floor", f"hub blind hole {i}: material up to its floor z=20 only", (*c, 0.0), Z, -1, HT + 1,
                 [(0.0, HT - HDEPTH)])
    for p, mat, what in (((0.0, 23.0, 25.0), True, "no hub hole at 90 deg"), ((0.0, -23.0, 25.0), True, "no hub hole at 270 deg"),
                         ((RH - PROBE, 0.0, HT - PROBE), True, "sharp top edge of the hub"),
                         ((RH + PROBE, 0.0, T + PROBE), False, "above the disc, outside the hub"),
                         ((RH + PROBE, 0.0, T - PROBE), True, "sharp inner corner at the hub foot"),
                         ((RD - PROBE, 0.0, T - PROBE), True, "sharp top edge of the disc"),
                         ((RD - PROBE, 0.0, PROBE), True, "sharp bottom edge of the disc")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
