"""Independent oracle, repair-inducing case RI10: a U-channel with coaxial holes through both flanges, two obround
slots and a round hole through the web.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: the
channel runs along X (x -75..75), bottom face centred on the origin. Cross-section at every x: outer y -30..30,
z 0..40; web z 0..6; flanges y -30..-25 and 25..30 up to z = 40; open between them above the web. Two R4 holes along
Y through both flanges at x = -50 and 50, 12 below the flange tops (z = 28). Two obround slots through the web, 10
wide, 30 long along X with R5 ends, centred at (-30, 0) and (30, 0) (end centres at x = +-20 and +-40). An R6 hole
through the web at (0, 0). Every edge sharp.

    V = 150 * (60*40 - 50*34) - 2 * 2 * pi 4^2 * 5 - 2 * (20*10 + 25 pi) * 6 - pi 6^2 * 6 = 102600 - 836 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Y, Z, arc, check_single, circle, rect, seg, zplane  # noqa: E402

CASE = "RI10"
VERSION = "nexurgy.uc-case-oracle.RI10/1"
HL, HW, H, WEB, FL = 75.0, 30.0, 40.0, 6.0, 5.0  # half length, half width, height, web, flange thickness
FI = HW - FL  # inner face of a flange, |y| = 25
HOLES_X, RH, HZ = (-50.0, 50.0), 4.0, H - 12.0
SLOTS_X, SR, SH = (-30.0, 30.0), 5.0, 10.0  # slot centres, end radius, half distance between end centres
RC = 6.0
PROFILE = [(-HW, 0.0), (HW, 0.0), (HW, H), (FI, H), (FI, WEB), (-FI, WEB), (-FI, H), (-HW, H)]  # (y, z)
PROFILE_AREA = 2 * HW * H - 2 * FI * (H - WEB)
SLOT_AREA = 2 * SH * 2 * SR + PI * SR ** 2
VOLUME = 2 * HL * PROFILE_AREA - 2 * 2 * PI * RH ** 2 * FL - 2 * SLOT_AREA * WEB - PI * RC ** 2 * WEB


def _loop(points) -> list[tuple]:
    return [seg(a, b) for a, b in zip(points, points[1:] + points[:1])]


def _slot(cx: float) -> list[tuple]:
    return [seg((cx - SH, -SR), (cx + SH, -SR)), arc((cx + SH, 0), SR, -90.0, 90.0), seg((cx + SH, SR), (cx - SH, SR)),
            arc((cx - SH, 0), SR, 90.0, 270.0)]


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-HL, -HW, 0.0), (HL, HW, H))
    j.section("x10", "x=10 section (u = y, v = z): the U profile, clear of every hole and slot", ((10, 0, 0), X, Y),
              {"outline": _loop(PROFILE)}, PROFILE_AREA)
    lower = [(-HW, 0.0), (HW, 0.0), (HW, HZ - RH), (FI, HZ - RH), (FI, WEB), (-FI, WEB), (-FI, HZ - RH), (-HW, HZ - RH)]
    j.section("x50", "x=50 section (u = y, v = z): the flange holes cut both flanges at z 24..32", ((50, 0, 0), X, Y),
              {"lower": _loop(lower), "stubs": rect(-HW, HZ + RH, -FI, H) + rect(FI, HZ + RH, HW, H)},
              PROFILE_AREA - 2 * FL * 2 * RH)
    j.section("z3", "z=3 section: the web with both obround slots and the round hole", zplane(3.0),
              {"outline": rect(-HL, -HW, HL, HW), "slots": _slot(SLOTS_X[0]) + _slot(SLOTS_X[1]),
               "hole": [circle((0, 0), RC)]}, 2 * HL * 2 * HW - 2 * SLOT_AREA - PI * RC ** 2)
    j.section("z20", "z=20 section: the two flanges", zplane(20.0),
              {"flanges": rect(-HL, -HW, HL, -FI) + rect(-HL, FI, HL, HW)}, 2 * 2 * HL * FL)
    pieces = []
    for y0, y1 in ((-HW, -FI), (FI, HW)):
        pieces += rect(-HL, y0, -50 - RH, y1) + rect(-50 + RH, y0, 50 - RH, y1) + rect(50 + RH, y0, HL, y1)
    j.section("z28", "z=28 section: both flanges interrupted by the two holes", zplane(HZ), {"flanges": pieces},
              2 * FL * (2 * HL - 2 * 2 * RH))
    for i, x in enumerate(HOLES_X, 1):
        j.bore(f"flange{i}", f"flange hole {i} R4 along Y at x={x:g}, z=28", (x, 0.0, HZ), Y, RH, (-HW + FL / 2, HW - FL / 2))
        j.column(f"flange{i}.through", f"flange hole {i} open through both flanges", (x, 0.0, HZ), Y, -HW - 1, HW + 1, [])
        j.column(f"flange{i}.height", f"flange hole {i}: the near flange is open at z 24..32 only", (x, -HW + FL / 2, 0), Z,
                 -1, H + 1, [(0.0, HZ - RH), (HZ + RH, H)])
    for i, x in enumerate(SLOTS_X, 1):
        j.column(f"slot{i}.through", f"slot {i} open through the web at its centre", (x, 0.0, 0.0), Z, -1, H + 1, [])
        for p, mat, what in (((x + SH + SR + PROBE, 0, 3), True, f"slot {i}: 0.1 beyond its right end"),
                             ((x + SH + SR - PROBE, 0, 3), False, f"slot {i}: 0.1 inside its right end"),
                             ((x - SH - SR - PROBE, 0, 3), True, f"slot {i}: 0.1 beyond its left end"),
                             ((x, SR + PROBE, 3), True, f"slot {i}: 0.1 outside its side"),
                             ((x - SH - SR + 0.5, SR - 0.5, 3), True, f"slot {i}: a rectangle's corner region is material")):
            j.probe(p, mat, what)
    j.bore("hole", "web hole R6", (0, 0, 0), Z, RC, (1.5, 4.5))
    j.column("web", "x=0, y=10 along Z: the web z 0..6 only", (0, 10.0, 0), Z, -1, H + 1, [(0.0, WEB)])
    j.column("walls", "x=10, z=20 along Y: the two flanges 5 thick", (10.0, 0, 20.0), Y, -HW - 1, HW + 1,
             [(-HW, -FI), (FI, HW)])
    for p, mat, what in (((0, FI + PROBE, H - PROBE), True, "sharp top edge of a flange"),
                         ((0, FI - PROBE, WEB + PROBE), False, "sharp inner corner where flange meets web"),
                         ((HL - PROBE, -HW + PROBE, PROBE), True, "sharp outside corner")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
