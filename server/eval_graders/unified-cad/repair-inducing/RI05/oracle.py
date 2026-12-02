"""Independent oracle, repair-inducing case RI05: a block with a 2 x 2 pattern of blind holes drilled into its front
face, a top pocket placed from the back face and a through hole along the length.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: bottom
face centred on the origin, x -50..50, y -25..25, z 0..60; the front face is y = -25, the back face y = 25, the left
end face x = -50. Four R4.25 flat-bottomed blind holes drilled into the front face along +Y, 20 deep (floor y = -5),
at x = -35 and 35, z = 15 and 45. A flat-bottomed pocket from the top: 60 along X, 20 along Y, 15 deep, centred in X,
its back wall 7 from the back face (x -30..30, y -2..18, z 45..60). An R5 through hole along X at y = 10, z = 25.
Every edge sharp.

    V = 100*50*60 - 4 * pi 4.25^2 * 20 - 60*20*15 - pi 5^2 * 100 = 282000 - 3945 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Y, Z, check_single, circle, rect, seg, zplane  # noqa: E402

CASE = "RI05"
VERSION = "nexurgy.uc-case-oracle.RI05/1"
L, W, H = 100.0, 50.0, 60.0
YF, YB = -W / 2, W / 2  # front and back faces
RF, DF = 4.25, 20.0  # front holes: radius, depth from the front face
FRONT = [(x, z) for z in (15.0, 45.0) for x in (-35.0, 35.0)]
POCKET = (-30.0, -2.0, 30.0, 18.0)  # x0, y0, x1, y1
PZ = H - 15.0  # pocket floor
RS, SY, SZ = 5.0, 10.0, 25.0  # side hole along X
VOLUME = L * W * H - 4 * PI * RF ** 2 * DF - 60.0 * 20.0 * 15.0 - PI * RS ** 2 * L


def _loop(points) -> list[tuple]:
    return [seg(a, b) for a, b in zip(points, points[1:] + points[:1])]


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-L / 2, YF, 0.0), (L / 2, YB, H))
    floor = YF + DF
    notched = [(-L / 2, YF)]
    for x in (-35.0, 35.0):
        notched += [(x - RF, YF), (x - RF, floor), (x + RF, floor), (x + RF, YF)]
    notched += [(L / 2, YF), (L / 2, YB), (-L / 2, YB)]
    j.section("z15", "z=15 section: the two lower front holes as notches 20 deep from the front face", zplane(15.0),
              {"outline": _loop(notched)}, L * W - 2 * 2 * RF * DF)
    j.section("z25", "z=25 section: the side hole along X splits it at y 5..15", zplane(SZ),
              {"front": rect(-L / 2, YF, L / 2, SY - RS), "back": rect(-L / 2, SY + RS, L / 2, YB)}, L * (W - 2 * RS))
    j.section("z52", "z=52 section: the pocket x -30..30, y -2..18", zplane(52.0),
              {"outline": rect(-L / 2, YF, L / 2, YB), "pocket": rect(*POCKET)}, L * W - 60.0 * 20.0)
    j.section("y-15", "y=-15 section (u = x, v = z): the four front holes", ((0, -15, 0), (0, -1, 0), X),
              {"outline": rect(-L / 2, 0, L / 2, H), "holes": [circle(c, RF) for c in FRONT]}, L * H - 4 * PI * RF ** 2)
    j.section("y-3", "y=-3 section (u = x, v = z): solid, beyond the hole floors and before the pocket",
              ((0, -3, 0), (0, -1, 0), X), {"outline": rect(-L / 2, 0, L / 2, H)}, L * H)
    for i, (x, z) in enumerate(FRONT, 1):
        j.bore(f"front{i}", f"front hole {i} R4.25 along +Y at x={x:g}, z={z:g}", (x, 0.0, z), Y, RF, (-22.0, -10.0))
        j.column(f"front{i}.floor", f"front hole {i}: material from its floor y=-5 to the back face", (x, 0.0, z), Y,
                 YF - 1, YB + 1, [(floor, YB)])
    j.bore("side", "side hole R5 along X at y=10, z=25", (0.0, SY, SZ), X, RS, (-40.0, 0.0, 40.0))
    j.column("side.through", "side hole open from the left end face to the right", (0.0, SY, SZ), X, -L / 2 - 1, L / 2 + 1, [])
    j.column("pocket.depth", "x=0, y=0 along Z: material up to the pocket floor z=45", (0.0, 0.0, 0.0), Z, -1, H + 1,
             [(0.0, PZ)])
    j.column("pocket.y", "x=0, z=52 along Y: the pocket y -2..18 (back wall 7 from the back face)", (0.0, 0.0, 52.0), Y,
             YF - 1, YB + 1, [(YF, POCKET[1]), (POCKET[3], YB)])
    j.column("pocket.x", "y=8, z=52 along X: the pocket x -30..30", (0.0, 8.0, 52.0), X, -L / 2 - 1, L / 2 + 1,
             [(-L / 2, POCKET[0]), (POCKET[2], L / 2)])
    for p, mat, what in (((POCKET[0] + PROBE, POCKET[1] + PROBE, PZ + PROBE), False, "sharp inner corner of the pocket"),
                         ((POCKET[0] - PROBE, POCKET[1] - PROBE, H - PROBE), True, "sharp pocket rim"),
                         ((L / 2 - PROBE, YF + PROBE, H - PROBE), True, "sharp block corner"),
                         ((-L / 2 + PROBE, YB - PROBE, PROBE), True, "sharp block corner at the bottom")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
