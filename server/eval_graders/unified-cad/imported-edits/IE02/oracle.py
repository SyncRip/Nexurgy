"""Independent oracle, imported-edits IE02: two Ø9 holes added to an imported flange's bolt circle.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Disc R50 about Z, z 0..10, centre bore R15, part frame unchanged. Base holes R4.5 on the bolt circle R38.5 at
15, 75, 135, 195, 255, 315 degrees (numbered 1..6 counter-clockwise from +X, as the request defines). The request asks
for one hole midway between holes 1 and 2 (45 degrees) and one midway between holes 4 and 5 (225 degrees), same
diameter, same circle, through. State ``base``: six holes; state ``out``: eight.

    V(n) = pi * (50^2 - 15^2) * 10 - n * pi * 4.5^2 * 10;  V_base = 22750 pi - 1215 pi,  V_out = 22750 pi - 1620 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "IE02"
VERSION = "nexurgy.uc-case-oracle.IE02/1"
R_OUT, R_BORE, T, PCD_R, RH = 50.0, 15.0, 10.0, 38.5, 4.5
BASE_ANGLES = (15.0, 75.0, 135.0, 195.0, 255.0, 315.0)
ADDED = ((BASE_ANGLES[0] + BASE_ANGLES[1]) / 2, (BASE_ANGLES[3] + BASE_ANGLES[4]) / 2)  # 45, 225
ANGLES = {"base": BASE_ANGLES, "out": tuple(sorted(BASE_ANGLES + ADDED))}
VOLUME = {s: PI * (R_OUT ** 2 - R_BORE ** 2) * T - len(a) * PI * RH * RH * T for s, a in ANGLES.items()}


def at(deg: float, r: float = PCD_R) -> tuple[float, float]:
    return r * math.cos(math.radians(deg)), r * math.sin(math.radians(deg))


def flange(j, state: str) -> None:
    angles = ANGLES[state]
    j.volume(VOLUME[state])
    j.bbox((-R_OUT, -R_OUT, 0), (R_OUT, R_OUT, T))
    pieces = {"outline": [circle((0, 0), R_OUT)], "bore": [circle((0, 0), R_BORE)],
              "holes": [circle(at(a), RH) for a in angles]}
    area = PI * (R_OUT ** 2 - R_BORE ** 2) - len(angles) * PI * RH * RH
    for sid, z, cap in (("z0", 0.0, True), ("z5", 5.0, False), ("z10", T, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: disc R50, bore R15, {len(angles)} holes R4.5",
                  zplane(z), pieces, area, cap)
    vertical_hole(j, "bore", (0.0, 0.0), R_BORE, 0.0, T, (1.0, 5.0, 9.0))
    for a in angles:
        vertical_hole(j, f"hole@{a:g}", at(a), RH, 0.0, T, (1.0, 5.0, 9.0))
    # bolt-circle ring at mid height: material between every pair of neighbouring holes, nowhere else a hole
    gaps = [(a + b) / 2 for a, b in zip(angles, angles[1:] + (angles[0] + 360,))]
    for g in gaps:
        j.probe((*at(g), T / 2), True, f"bolt circle at {g % 360:g} deg, between two holes")
    for a in angles:
        for side in (-1, 1):
            # 0.1 mm outside the hole wall along the circle (chord half-angle of RH + PROBE on R38.5)
            d = math.degrees(2 * math.asin((RH + PROBE) / (2 * PCD_R)))
            j.probe((*at(a + side * d), T / 2), True, f"0.1 outside hole@{a:g} along the bolt circle")
            d = math.degrees(2 * math.asin((RH - PROBE) / (2 * PCD_R)))
            j.probe((*at(a + side * d), T / 2), False, f"0.1 inside hole@{a:g} along the bolt circle")
    for a in (0.0, 90.0, 180.0, 270.0):
        j.column(f"web@{a:g}", f"radial web at {a:g} deg, r=25: material z 0..10", (*at(a, 25.0), 0), Z, -1, T + 1,
                 [(0.0, T)])
    j.section("y0", "y=0 section (u = x, v = z): two 35 x 10 strips beside the bore (no hole on this line)",
              ((0, 0, 0), (0, -1, 0), X), {"left": rect(-R_OUT, 0, -R_BORE, T), "right": rect(R_BORE, 0, R_OUT, T)},
              2 * (R_OUT - R_BORE) * T)
    j.normals("rim", "outer cylinder R50: radial normals",
              [((R_OUT * math.cos(t), R_OUT * math.sin(t), z), (math.cos(t), math.sin(t), 0))
               for t in (0.3, 1.9, 3.5, 5.1) for z in (2.0, 8.0)])


TRUTH = {"base": lambda j: flange(j, "base"), "out": lambda j: flange(j, "out")}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
