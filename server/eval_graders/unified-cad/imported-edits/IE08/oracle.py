"""Independent oracle, imported-edits IE08: a R4 fillet on the inner concave edge of an imported L-bracket (where the
inner face of the vertical leg meets the top face of the foot), along the full width.

Truth (analytic, from the frozen request ``request.txt`` and the base description in ``base_build.py``; never a built
shape). Part frame unchanged. Foot [0,60] x [0,40] x [0,8] (top face z = 8) with two through holes R3.3 along Z at
(38.6, 12.3) and (38.6, 27.7); vertical leg [0,6] x [0,40] x [0,50] (inner face x = 6) with one through hole R4.25
along X at y = 20, z = 33.5; every other edge sharp. The inner edge is the line x = 6, z = 8 (measured on the base, not
named in the request). State ``base``: sharp inner edge; state ``out``: a concave fillet of radius 4 tangent to both
faces, its axis the line x = 6 + 4 = 10, z = 8 + 4 = 12 along Y, filling x 6..10, z 8..12 outside that circle, for
y 0..40. In the plane y = const the fillet adds 4 * 4 - pi * 4^2 / 4 = 16 - 4 pi.

    V_base = 40 * (60 * 8 + 6 * 50 - 6 * 8) - 2 * pi * 3.3^2 * 8 - pi * 4.25^2 * 6 = 29280 - 174.24 pi - 108.375 pi
    V_out  = V_base + 40 * (16 - 4 pi) = V_base + 640 - 160 pi

Fillet surface: (10 - 4 cos t, y, 12 - 4 sin t), t in [0, 90] deg, outward normal (cos t, 0, sin t); at x = 8 the
fillet top is z = 12 - sqrt(12), at z = 10 its face is x = 10 - sqrt(12).

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Y, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "IE08"
VERSION = "nexurgy.uc-case-oracle.IE08/1"
LH, W, TH, HV, XI = 60.0, 40.0, 8.0, 50.0, 6.0  # foot length, width, foot thickness, height, inner face
HHOLES, RHH = ((38.6, 12.3), (38.6, 27.7)), 3.3
VHOLE, RVH = (20.0, 33.5), 4.25
R = 4.0
CX, CZ = XI + R, TH + R  # fillet axis x 10, z 12
FILL = R * R - PI * R * R / 4  # 16 - 4 pi per mm of width
V_BASE = W * (LH * TH + XI * HV - XI * TH) - 2 * PI * RHH ** 2 * TH - PI * RVH ** 2 * XI
VOLUME = {"base": V_BASE, "out": V_BASE + W * FILL}
S12 = math.sqrt(R * R - 2.0 ** 2)  # sqrt(12): the fillet 2 mm from its axis


def outline(filleted: bool) -> list:
    corner = ([("seg", (LH, TH), (CX, TH)), ("arc", (CX, CZ), R, 180.0, 270.0), ("seg", (XI, CZ), (XI, HV))]
              if filleted else [("seg", (LH, TH), (XI, TH)), ("seg", (XI, TH), (XI, HV))])
    return [("seg", (0, 0), (LH, 0)), ("seg", (LH, 0), (LH, TH)), *corner, ("seg", (XI, HV), (0, HV)),
            ("seg", (0, HV), (0, 0))]


def bracket(j, state: str) -> None:
    f = state == "out"
    j.volume(VOLUME[state])
    j.bbox((0, 0, 0), (LH, W, HV))
    area = LH * TH + XI * HV - XI * TH + (FILL if f else 0.0)
    for y in (5.0, 35.0):  # clear of every hole
        j.section(f"y{y:g}", f"y={y:g} section (u = x, v = z): L outline, inner corner {'R4' if f else 'sharp'}",
                  ((0, y, 0), (0, -1, 0), X), {"outline": outline(f)}, area)
    j.section("z4", "z=4 section: foot 60 x 40 with the two holes R3.3", zplane(4.0),
              {"outline": rect(0, 0, LH, W), "holes": [circle(h, RHH) for h in HHOLES]}, LH * W - 2 * PI * RHH ** 2)
    j.section("z20", "z=20 section: leg x 0..6 x y 0..40", zplane(20.0), {"leg": rect(0, 0, XI, W)}, XI * W)
    xr = CX - S12 if f else XI  # z = 10: leg face, or the fillet face
    j.section("z10", f"z=10 section: leg x 0..{xr:.4f} (fillet face)" if f else "z=10 section: leg x 0..6", zplane(10.0),
              {"leg": rect(0, 0, xr, W)}, xr * W)
    zt = CZ - S12 if f else TH  # x = 8: foot top, or the fillet surface
    j.section("x8", f"x=8 section (u = y, v = z): material z 0..{zt:.4f} across the width", ((8, 0, 0), X, Y),
              {"outline": rect(0, 0, W, zt)}, W * zt)
    j.section("x3", "x=3 section (u = y, v = z): leg 40 x 50 with the hole R4.25 at (20, 33.5)", ((3, 0, 0), X, Y),
              {"outline": rect(0, 0, W, HV), "hole": [circle(VHOLE, RVH)]}, W * HV - PI * RVH ** 2)
    for i, h in enumerate(HHOLES, 1):
        vertical_hole(j, f"base_hole{i}", h, RHH, 0.0, TH, (1.0, 4.0, 7.0))
    j.bore("leg_hole", "leg hole R4.25 along X at y=20, z=33.5", (0, *VHOLE), X, RVH, (1.0, 3.0, 5.0))
    j.column("leg_hole.through", "leg hole open along X from -1 to 61", (0, *VHOLE), X, -1, LH + 1, [])
    j.column("leg@z30", "y=5, z=30 along X: leg material 0..6 only", (0, 5, 30), X, -10, LH + 1, [(0.0, XI)])
    j.column("foot@z4", "y=5, z=4 along X: material 0..60", (0, 5, 4), X, -10, LH + 1, [(0.0, LH)])
    j.column("corner@x8", f"x=8, y=30 along Z: material 0..{zt:.4f}", (8, 30, 0), Z, -1, HV + 1, [(0.0, zt)])
    j.column("corner@z10", f"y=30, z=10 along X: material 0..{xr:.4f}", (0, 30, 10), X, -10, LH + 1, [(0.0, xr)])
    j.column("corner.width", "x=7, z=8.5 along Y: fillet material over the full width" if f else
             "x=7, z=8.5 along Y: void (sharp corner)", (7, 0, 8.5), Y, -1, W + 1, [(0.0, W)] if f else [])
    for p, mat, what in (((PROBE, 30, 45), True, "0.1 inside the outer face of the leg"),
                         ((-PROBE, 30, 45), False, "0.1 outside the outer face of the leg"),
                         ((XI - PROBE, 30, 45), True, "0.1 inside the inner face of the leg"),
                         ((XI + PROBE, 30, 45), False, "0.1 outside the inner face of the leg"),
                         ((PROBE, 30, HV - PROBE), True, "sharp top outer edge of the leg"),
                         ((XI - PROBE, 30, HV - PROBE), True, "sharp top inner edge of the leg"),
                         ((LH - PROBE, 30, TH - PROBE), True, "sharp end of the foot"),
                         ((PROBE, 30, PROBE), True, "sharp outer bottom corner"),
                         ((30, 30, TH + PROBE), False, "0.1 above the foot top, away from the corner")):
        j.probe(p, mat, what)
    if f:
        th = [math.radians(a) for a in (10, 30, 45, 60, 80)]
        j.normals("fillet.surface", "R4 fillet surface: normals toward its axis (10, 12)",
                  [((CX - R * math.cos(t), y, CZ - R * math.sin(t)), (math.cos(t), 0, math.sin(t))) for t in th
                   for y in (2.0, 20.0, 38.0)])
        j.smooth("fillet.tangent", "fillet tangent to the leg face and to the foot top",
                 [(XI, y, CZ) for y in (5.0, 35.0)] + [(CX, y, TH) for y in (5.0, 35.0)])
        d = math.sqrt(0.5)
        for y in (2.0, 20.0, 38.0):
            j.probe((CX - (R + PROBE) * d, y, CZ - (R + PROBE) * d), True, f"y={y:g}: 0.1 behind the fillet surface")
            j.probe((CX - (R - PROBE) * d, y, CZ - (R - PROBE) * d), False, f"y={y:g}: 0.1 in front of the fillet")
        j.probe((XI + PROBE, 30, CZ + PROBE), False, "above the fillet, off the leg face")
        j.probe((CX + PROBE, 30, TH + PROBE), False, "beyond the fillet, above the foot top")
    else:
        j.probe((XI + PROBE, 30, TH + PROBE), False, "sharp inner corner (no fillet)")


TRUTH = {"base": lambda j: bracket(j, "base"), "out": lambda j: bracket(j, "out")}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
