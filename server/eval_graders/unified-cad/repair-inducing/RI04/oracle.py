"""Independent oracle, repair-inducing case RI04: a stepped shaft with a retaining-ring groove placed from a shoulder,
a cross hole placed from the other shoulder and an axial blind hole.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Axis Z, bottom end face on z = 0.
R20 from z 0 to 30, R15 from 30 to 80, R12 from 80 to 110. Groove in the R15 section: 2 wide, bottom R13.5, its upper
side 8 below the R15 / R12 shoulder at z = 80, so z 70..72. Cross hole R4 along Y through the R15 section, its axis
crossing the shaft axis 20 above the R20 / R15 shoulder at z = 30, so at z = 50. Axial blind hole R5 from the top end
face z = 110, 25 deep (floor z = 85). Every edge sharp.

    V = pi (20^2*30 + 15^2*50 + 12^2*30) - pi (15^2 - 13.5^2) * 2 - pi 5^2 * 25 - X
      = 26859.5 pi - X,   X = 8 * integral_0^4 sqrt(4^2 - t^2) sqrt(15^2 - t^2) dt   (the cross hole: two crossing
    cylinders of radii 4 and 15 at right angles; evaluated with 64-point Gauss-Legendre after t = 4 sin(phi))

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Y, Z, arc, check_single, circle, seg, zplane  # noqa: E402

CASE = "RI04"
VERSION = "nexurgy.uc-case-oracle.RI04/1"
STEPS = ((20.0, 0.0, 30.0), (15.0, 30.0, 80.0), (12.0, 80.0, 110.0))  # (radius, z0, z1)
TOP = 110.0
RG, G0, G1 = 13.5, 70.0, 72.0  # groove bottom radius and z range
RX, ZX = 4.0, 50.0  # cross hole radius and axis height
RA, AF = 5.0, 85.0  # axial hole radius and floor


def _cross_volume(a: float, r: float) -> float:
    """Volume common to two cylinders of radii a <= r whose axes cross at right angles."""
    x, w = np.polynomial.legendre.leggauss(64)
    phi = (x + 1) * PI / 4  # [-1, 1] -> [0, pi / 2]
    f = a * a * np.cos(phi) ** 2 * np.sqrt(r * r - (a * np.sin(phi)) ** 2)
    return float(8 * (PI / 4) * (w * f).sum())


VOLUME = (PI * sum(r * r * (z1 - z0) for r, z0, z1 in STEPS) - PI * (15.0 ** 2 - RG ** 2) * (G1 - G0)
          - PI * RA ** 2 * (TOP - AF) - _cross_volume(RX, 15.0))


def _loop(points) -> list[tuple]:
    return [seg(a, b) for a, b in zip(points, points[1:] + points[:1])]


def _half_profile() -> list[tuple]:
    """The right half (x >= 0, u = x, v = z) of the outline in a plane through the axis, bottom to top."""
    return [(20.0, 0.0), (20.0, 30.0), (15.0, 30.0), (15.0, G0), (RG, G0), (RG, G1), (15.0, G1), (15.0, 80.0),
            (12.0, 80.0), (12.0, TOP), (RA, TOP), (RA, AF)]


def _axial_outline() -> list[tuple]:
    right = _half_profile()
    left = [(-u, v) for u, v in reversed(right)]
    return right + left


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-20.0, -20.0, 0.0), (20.0, 20.0, TOP))
    outline = _axial_outline()
    area = 2 * sum(r * (z1 - z0) for r, z0, z1 in STEPS) - 2 * (15.0 - RG) * (G1 - G0) - 2 * RA * (TOP - AF)
    j.section("y0", "y=0 section (u = x, v = z): the stepped outline, the groove, the axial hole and the cross hole",
              ((0, 0, 0), (0, -1, 0), X), {"outline": _loop(outline), "cross_hole": [circle((0, ZX), RX)]},
              area - PI * RX ** 2)
    below = [(-20.0, 0.0), (20.0, 0.0), (20.0, 30.0), (15.0, 30.0), (15.0, ZX - RX), (-15.0, ZX - RX), (-15.0, 30.0),
             (-20.0, 30.0)]
    above = [p for p in _half_profile() if p[1] >= 30.0 and p != (20.0, 30.0) and p != (15.0, 30.0)]
    above = [(15.0, ZX + RX)] + above + [(-u, v) for u, v in reversed(above)] + [(-15.0, ZX + RX)]
    j.section("x0", "x=0 section (u = y, v = z): the cross hole along Y splits it at z 46..54", ((0, 0, 0), X, Y),
              {"below": _loop(below), "above": _loop(above)}, area - 2 * 15.0 * 2 * RX)
    half = math.degrees(math.acos(RX / 15.0))
    chord = math.sqrt(15.0 ** 2 - RX ** 2)
    strip = 2 * (RX * chord + 15.0 ** 2 * math.asin(RX / 15.0))
    j.section("z50", "z=50 section: the R15 disc less the cross hole's band |x| <= 4", zplane(ZX),
              {"right": [seg((RX, -chord), (RX, chord)), arc((0, 0), 15.0, -half, half)],
               "left": [seg((-RX, chord), (-RX, -chord)), arc((0, 0), 15.0, 180.0 - half, 180.0 + half)]},
              PI * 15.0 ** 2 - strip)
    for z, r, what in ((15.0, 20.0, "R20 step"), (60.0, 15.0, "R15 step"), (71.0, RG, "groove bottom R13.5")):
        j.section(f"z{z:g}", f"z={z:g} section: {what}", zplane(z), {"outline": [circle((0, 0), r)]}, PI * r * r)
    j.section("z100", "z=100 section: R12 step with the axial hole R5", zplane(100.0),
              {"outline": [circle((0, 0), 12.0)], "hole": [circle((0, 0), RA)]}, PI * (12.0 ** 2 - RA ** 2))
    j.column("groove.place", "r=14.25 along Z: material up to the groove at z 70, again from 72 to the shoulder at 80",
             (14.25, 0.0, 0.0), Z, -1, TOP + 1, [(0.0, G0), (G1, 80.0)])
    j.column("axis.runs", "along the axis: material z 0..46 and 54..85 (cross hole, then the axial blind hole)",
             (0.0, 0.0, 0.0), Z, -1, TOP + 1, [(0.0, ZX - RX), (ZX + RX, AF)])
    j.column("cross.through", "cross hole open along Y through the R15 section", (0.0, 0.0, ZX), Y, -16, 16, [])
    j.column("cross.height", "x=0, y=10 along Z: the cross hole at z 46..54 only", (0.0, 10.0, 0.0), Z, -1, TOP + 1,
             [(0.0, ZX - RX), (ZX + RX, TOP)])
    j.bore("cross", "cross hole R4 along Y at z=50", (0.0, 0.0, ZX), Y, RX, (-12.0, -6.0, 6.0, 12.0))
    j.bore("axial", "axial blind hole R5", (0.0, 0.0, 0.0), Z, RA, (90.0, 105.0))
    for p, mat, what in (((20.0 - PROBE, 0, 30.0 - PROBE), True, "sharp edge of the R20 shoulder"),
                         ((15.0 + PROBE, 0, 30.0 + PROBE), False, "above the R20 shoulder, outside R15"),
                         ((15.0 - PROBE, 0, 80.0 - PROBE), True, "sharp edge of the R15 shoulder"),
                         ((12.0 + PROBE, 0, 80.0 + PROBE), False, "above the R15 shoulder, outside R12"),
                         ((12.0 - PROBE, 0, TOP - PROBE), True, "sharp top edge"),
                         ((RA + PROBE, 0, TOP - PROBE), True, "sharp mouth of the axial hole"),
                         ((20.0 - PROBE, 0, PROBE), True, "sharp bottom edge")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
