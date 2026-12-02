"""Independent oracle, repair-inducing case RI07: an open-top box whose side walls (3) and floor (4) differ, with a
partition across its length and four holes through the floor.

Truth (analytic, from the frozen request ``request.txt``; never a built shape). Frame stated by the request: bottom
face centred on the origin, outside x -60..60, y -40..40, z 0..40, open at the top. Side walls 3 thick, floor 4
thick: the inside is x -57..57, y -37..37, z 4..40. A partition 3 thick centred on x = 0 (x -1.5..1.5) across the
whole inside width, from the inside floor to the top, so two cells x -57..-1.5 and 1.5..57. Four R2.5 through holes in
the floor at (+-40, +-25), z 0..4. Every edge sharp.

    V = 120*80*40 - 2 * 55.5*74*36 - 4 * pi 2.5^2 * 4 = 88296 - 100 pi

``check(step_path, state="out") -> dict``; ``python oracle.py <step>`` prints the verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from case_judge import PI, PROBE, X, Y, Z, check_single, circle, rect, zplane  # noqa: E402

CASE = "RI07"
VERSION = "nexurgy.uc-case-oracle.RI07/1"
L, W, H, WALL, FLOOR, PART = 120.0, 80.0, 40.0, 3.0, 4.0, 3.0
XI, YI = L / 2 - WALL, W / 2 - WALL  # inside half sizes 57, 37
CELLS = (rect(-XI, -YI, -PART / 2, YI), rect(PART / 2, -YI, XI, YI))
HOLES, RH = [(sx * 40.0, sy * 25.0) for sy in (-1, 1) for sx in (-1, 1)], 2.5
CELL_AREA = (XI - PART / 2) * 2 * YI
VOLUME = L * W * H - 2 * CELL_AREA * (H - FLOOR) - 4 * PI * RH ** 2 * FLOOR


def out_state(j) -> None:
    j.volume(VOLUME)
    j.bbox((-L / 2, -W / 2, 0.0), (L / 2, W / 2, H))
    j.section("z2", "z=2 section: the floor with its four holes", zplane(2.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2), "holes": [circle(c, RH) for c in HOLES]},
              L * W - 4 * PI * RH ** 2)
    j.section("z20", "z=20 section: walls 3 thick and the partition 3 thick around two cells", zplane(20.0),
              {"outline": rect(-L / 2, -W / 2, L / 2, W / 2), "left_cell": CELLS[0], "right_cell": CELLS[1]},
              L * W - 2 * CELL_AREA)
    j.column("floor", "x=30, y=0 along Z: the floor z 0..4 only", (30.0, 0, 0), Z, -1, H + 1, [(0.0, FLOOR)])
    j.column("partition", "x=0, y=0 along Z: the partition stands on the floor up to the top", (0, 0, 0), Z, -1, H + 1,
             [(0.0, H)])
    j.column("wall", "x=58.5, y=0 along Z: the end wall from bottom to top", (L / 2 - WALL / 2, 0, 0), Z, -1, H + 1,
             [(0.0, H)])
    j.column("walls.x", "y=0, z=20 along X: end wall, partition, end wall", (0, 0, 20.0), X, -L / 2 - 1, L / 2 + 1,
             [(-L / 2, -XI), (-PART / 2, PART / 2), (XI, L / 2)])
    j.column("walls.y", "x=30, z=20 along Y: front and back walls", (30.0, 0, 20.0), Y, -W / 2 - 1, W / 2 + 1,
             [(-W / 2, -YI), (YI, W / 2)])
    j.column("partition.width", "x=0, z=20 along Y: the partition reaches both side walls", (0, 0, 20.0), Y, -W / 2 - 1,
             W / 2 + 1, [(-W / 2, W / 2)])
    for i, c in enumerate(HOLES, 1):
        j.bore(f"hole{i}", f"floor hole {i} R2.5 at ({c[0]:g},{c[1]:g})", (*c, 0), Z, RH, (1.0, 3.0))
        j.column(f"hole{i}.through", f"floor hole {i} open through the floor into its cell", (*c, 0), Z, -1, H + 1, [])
    for p, mat, what in (((30.0, 10.0, FLOOR - PROBE), True, "0.1 below the inside floor"),
                         ((30.0, 10.0, FLOOR + PROBE), False, "0.1 above the inside floor"),
                         ((XI - PROBE, YI - PROBE, FLOOR + PROBE), False, "sharp inside corner at the floor"),
                         ((XI + PROBE, YI + PROBE, H - PROBE), True, "sharp inside corner at the top"),
                         ((PART / 2 + PROBE, 0, FLOOR + PROBE), False, "sharp foot of the partition"),
                         ((0, 0, H - PROBE), True, "partition top at z=40"),
                         ((L / 2 - PROBE, W / 2 - PROBE, H - PROBE), True, "sharp outside corner")):
        j.probe(p, mat, what)


TRUTH = {"out": out_state}


def check(step_path, state: str = "out") -> dict:
    return check_single(step_path, TRUTH[state], case=CASE, version=VERSION, state=state)


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
