"""Independent oracle, repair-inducing case RI01: a stepped block with blind holes on two levels and two holes
counterbored from the bottom face.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: bottom
face centred on the origin, length along X, width along Y. Lower level x -60..60, y -30..30, z 0..20; upper step
x -60..0, z 20..35. Four R4 flat-bottomed blind holes on y = 0, each 12 deep from the top of its own level: at
x = -45 and -15 from z = 35 (floor z = 23), at x = 15 and 45 from z = 20 (floor z = 8). Two R3.3 through holes at
(30, -18) and (30, 18), counterbored from the bottom face: R5.5 from z = 0 to z = 6.5, R3.3 above. Every edge sharp.

    V = 120*60*20 + 60*60*15 - 4 * pi 4^2 * 12 - 2 * pi (5.5^2 * 6.5 + 3.3^2 * 13.5) = 198000 - 1455.28 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, seg, zplane  # noqa: E402

CASE = "RI01"
VERSION = "nexurgy.uc-case-oracle.RI01/1"
L, W, H1, H2, XS = 120.0, 60.0, 20.0, 35.0, 0.0  # length, width, lower and upper top, the step face x
RB, DEPTH = 4.0, 12.0
BLIND = ((-45.0, H2), (-15.0, H2), (15.0, H1), (45.0, H1))  # (x on y = 0, entry z = the top of its own level)
CB = ((30.0, -18.0), (30.0, 18.0))
RT, RC, CD = 3.3, 5.5, 6.5  # through bore, counterbore radius and depth (from the bottom face)
VOLUME = L * W * H1 + (L / 2) * W * (H2 - H1) - 4 * PI * RB ** 2 * DEPTH - 2 * PI * (RC ** 2 * CD + RT ** 2 * (H1 - CD))


def _loop(points) -> list[tuple]:
    return [seg(a, b) for a, b in zip(points, points[1:] + points[:1])]


def _axial_profile() -> list[tuple]:
    """The y = 0 section (u = x, v = z): the step outline with the four blind holes as notches from their tops."""
    pts = [(-L / 2, 0.0), (L / 2, 0.0), (L / 2, H1)]
    for x, top in sorted(BLIND, reverse=True):  # right to left along the top
        if top == H2 and pts[-1][1] != H2:
            pts += [(XS, H1), (XS, H2)]
        pts += [(x + RB, top), (x + RB, top - DEPTH), (x - RB, top - DEPTH), (x - RB, top)]
    return pts + [(-L / 2, H2)]


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-L / 2, -W / 2, 0.0), (L / 2, W / 2, H2))
    step = _loop([(-L / 2, 0), (L / 2, 0), (L / 2, H1), (XS, H1), (XS, H2), (-L / 2, H2)])
    j.section("y10", "y=10 section (u = x, v = z): the step outline, clear of every hole", ((0, 10, 0), (0, -1, 0), X),
              {"outline": step}, L * H1 + (L / 2) * (H2 - H1))
    j.section("y0", "y=0 section (u = x, v = z): the four blind holes 12 deep from the top of their own level",
              ((0, 0, 0), (0, -1, 0), X), {"outline": _loop(_axial_profile())},
              L * H1 + (L / 2) * (H2 - H1) - 4 * 2 * RB * DEPTH)
    j.section("z28", "z=28 section: the upper step with the two upper holes", zplane(28.0),
              {"outline": rect(-L / 2, -W / 2, XS, W / 2), "holes": [circle((x, 0), RB) for x, t in BLIND if t == H2]},
              (L / 2) * W - 2 * PI * RB ** 2)
    j.section("z14", "z=14 section: the lower level with the two lower holes and the two through bores", zplane(14.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2),
               "holes": [circle((x, 0), RB) for x, t in BLIND if t == H1] + [circle(c, RT) for c in CB]},
              L * W - 2 * PI * RB ** 2 - 2 * PI * RT ** 2)
    j.section("z3", "z=3 section: the two counterbores at the bottom face", zplane(3.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2), "counterbores": [circle(c, RC) for c in CB]},
              L * W - 2 * PI * RC ** 2)
    for i, (x, top) in enumerate(BLIND, 1):
        floor = top - DEPTH
        j.bore(f"hole{i}", f"blind hole {i} R4 at x={x:g}", (x, 0.0, 0.0), Z, RB, (floor + 3, top - 3))
        j.column(f"hole{i}.floor", f"blind hole {i}: material below its floor z={floor:g} only", (x, 0.0, 0.0), Z, -1,
                 H2 + 1, [(0.0, floor)])
    for i, (x, y) in enumerate(CB, 1):
        j.bore(f"cb{i}.wide", f"counterbore {i} R5.5 at ({x:g},{y:g})", (x, y, 0.0), Z, RC, (2.0, 5.0))
        j.bore(f"cb{i}.bore", f"through hole {i} R3.3 at ({x:g},{y:g})", (x, y, 0.0), Z, RT, (10.0, 17.0))
        j.column(f"cb{i}.through", f"through hole {i} open from the bottom face to the lower top", (x, y, 0.0), Z, -1,
                 H1 + 1, [])
        side = 1 if y > 0 else -1
        j.column(f"cb{i}.counterbore", f"4.4 from hole {i}'s axis: void z 0..6.5 (the counterbore at the bottom face)",
                 (x, y + side * 4.4, 0.0), Z, -1, H1 + 1, [(CD, H1)])
    for p, mat, what in (((XS - PROBE, 10, H2 - PROBE), True, "sharp top edge of the step face"),
                         ((XS + PROBE, 10, H1 + PROBE), False, "above the lower level, beside the step face"),
                         ((XS + PROBE, 10, H1 - PROBE), True, "sharp inner corner at the step face"),
                         ((-L / 2 + PROBE, W / 2 - PROBE, H2 - PROBE), True, "sharp corner of the upper step"),
                         ((L / 2 - PROBE, -W / 2 + PROBE, H1 - PROBE), True, "sharp corner of the lower level"),
                         ((L / 2 - PROBE, W / 2 - PROBE, PROBE), True, "sharp bottom corner")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
