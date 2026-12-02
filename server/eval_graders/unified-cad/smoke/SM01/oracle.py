"""Independent oracle, smoke case SM01: a plate with one centre hole (new part).

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame: origin at the centre of the
bottom face, length 100 along X, width 60 along Y, thickness 10 along +Z; one through hole R10 on the Z axis; every
edge sharp.

    V = 100 * 60 * 10 - pi * 10^2 * 10 = 60000 - 1000 pi

``check(step_path, state="out") -> dict`` (``ok``, ``items``, ``failed``, ``oracle``); ``python oracle.py <step>``
prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Z, check_single, circle, rect, vertical_hole, zplane  # noqa: E402

CASE = "SM01"
VERSION = "nexurgy.uc-case-oracle.SM01/1"
L, W, T, R = 100.0, 60.0, 10.0, 10.0
VOLUME = L * W * T - PI * R * R * T
BBOX = ((-L / 2, -W / 2, 0.0), (L / 2, W / 2, T))


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    pieces = {"outline": rect(-L / 2, -W / 2, L / 2, W / 2), "hole": [circle((0, 0), R)]}
    for sid, z, cap in (("z0", 0.0, True), ("z5", 5.0, False), ("z10", T, True)):
        j.section(sid, f"z={z:g} {'face' if cap else 'section'}: 100 x 60 with the centre hole R10", zplane(z), pieces,
                  L * W - PI * R * R, cap)
    j.section("y0", "y=0 section (u = x, v = z): two 40 x 10 strips beside the hole", ((0, 0, 0), (0, -1, 0), X),
              {"left": rect(-L / 2, 0, -R, T), "right": rect(R, 0, L / 2, T)}, 2 * (L / 2 - R) * T)
    vertical_hole(j, "hole", (0.0, 0.0), R, 0.0, T, (1.0, 5.0, 9.0))
    for x, y in ((30, 0), (-40, 20), (0, -25), (45, 25)):
        j.column(f"plate@{x},{y}", f"({x},{y}): plate material z 0..10", (x, y, 0), Z, -1, T + 1, [(0.0, T)])
    for sx in (-1, 1):
        for sy in (-1, 1):
            j.probe((sx * (L / 2 - PROBE), sy * (W / 2 - PROBE), T / 2), True, "0.1 inside a vertical edge (sharp)")
            j.probe((sx * (L / 2 - PROBE), sy * 10, T - PROBE), True, "0.1 inside a top edge (sharp)")
            j.probe((sx * 20, sy * (W / 2 - PROBE), PROBE), True, "0.1 inside a bottom edge (sharp)")
    for p, what in (((L / 2 + PROBE, 0, 5), "outside the +X end"), ((0, W / 2 + PROBE, 5), "outside the +Y side"),
                    ((20, 0, T + PROBE), "above the top face"), ((20, 0, -PROBE), "below the bottom face")):
        j.probe(p, False, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
