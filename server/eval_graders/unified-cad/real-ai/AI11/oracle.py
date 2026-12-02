"""Independent oracle, real-AI family AI11: imported STEP pillow block, mounting interface modified (fixture.json).

Truth (analytic, from the frozen request and the frozen base description in base_build.py; never a system-built
shape). State ``base``: the frozen input; state ``out``: after the requested edit (both mounting holes R5.5 at
(+-45, 0) become through slots along X, width 11, end arcs R5.5 centred at x = +-39.5 / +-50.5), everything else the
same: plate 120 x 40 x 14, pedestal [-30,30] x [-20,20] x [14,40] + half cylinder R30 about (x 0, z 40) along Y,
bore R20 through along Y, lubrication hole R3 along Z at (0,0) from the top into the bore, underside channel
[-15,15] x z 0..3 across Y, part frame unchanged.
- V_base = 67200 + 62400 + 18000 pi - 16000 pi - 3600 - 847 pi - V_lube = 126000 + 1153 pi - V_lube,
  V_lube = int_{-3}^{3} 2 sqrt(9 - x^2) (sqrt(900 - x^2) - sqrt(400 - x^2)) dx (adaptive quadrature, ~1e-12);
- V_out = V_base - 2 * 121 * 14 (each slot adds an 11 x 11 x 14 block to the old R5.5 hole).

``check(step_path, state="out") -> dict``. ``selftest()`` runs the frozen base (state base), a positive control for
state out built by base_build.py's own OCP construction, and negative controls (base unchanged; holes only enlarged).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
from scipy.integrate import quad

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common_ai07_08_11 import PI, PROBE, X, Y, Z, base, check_single  # noqa: E402

FAMILY = "AI11"
V_LUBE = quad(lambda x: 2 * math.sqrt(9 - x * x) * (math.sqrt(900 - x * x) - math.sqrt(400 - x * x)), -3, 3,
              epsabs=1e-12, epsrel=1e-13, limit=200)[0]
V_BASE = 126000 + 1153 * PI - V_LUBE
V_OUT = V_BASE - 2 * 121 * 14
A_BORE30 = math.sqrt(300.0)  # half width of the bore at z = 30
B_TOP65 = math.sqrt(275.0)  # half width of the half cylinder at z = 65


def rect(x0, y0, x1, y1):
    return base.rect(x0, y0, x1, y1)


def slot(cx: float) -> list[tuple]:
    a, b = cx - 5.5, cx + 5.5
    return [base.seg((a, -5.5), (b, -5.5)), base.arc((b, 0), 5.5, -90, 90), base.seg((b, 5.5), (a, 5.5)),
            base.arc((a, 0), 5.5, 90, 270)]


def common(j) -> None:
    """Everything the edit must leave as it was."""
    j.bbox((-60, -20, 0), (60, 20, 70))
    j.section("z30", "z=30 pedestal walls beside the bore", base.zplane(30.0),
              {"left": rect(-30, -20, -A_BORE30, 20), "right": rect(A_BORE30, -20, 30, 20)}, 2 * (30 - A_BORE30) * 40)
    j.section("z65", "z=65 half-cylinder top with the lubrication hole R3", base.zplane(65.0),
              {"top": rect(-B_TOP65, -20, B_TOP65, 20), "lube": [base.circle((0, 0), 3.0)]}, 80 * B_TOP65 - 9 * PI)
    j.bore("bore", "bearing bore R20 along Y", (0, 0, 40), Y, 20.0, (-15.0, -10.0, 10.0, 15.0))
    j.column("bore.through", "bore open end to end along Y", (0, 0, 40), Y, -21, 21, [])
    j.bore("lube", "lubrication hole R3 along Z", (0, 0, 65), Z, 3.0, (-2.0, 0.0, 2.5))
    j.column("axis_x0", "(0,0): channel void z 0..3, material 3..20, bore 20..60, lube hole 60..70", (0, 0, 0), Z, -1,
             75, [(3.0, 20.0)])
    j.column("x0_y10", "(0,10): channel, plate+pedestal 3..20, bore, crown 60..70", (0, 10, 0), Z, -1, 75,
             [(3.0, 20.0), (60.0, 70.0)])
    j.column("x10", "(10,0): channel, material to the bore, bore, crown", (10, 0, 0), Z, -1, 75,
             [(3.0, 40 - math.sqrt(300.0)), (40 + math.sqrt(300.0), 40 + math.sqrt(800.0))])
    j.column("x25", "(25,0): plate + pedestal up to the R30 top", (25, 0, 0), Z, -1, 75, [(0.0, 40 + math.sqrt(275.0))])
    j.column("x-25", "(-25,5): plate + pedestal up to the R30 top", (-25, 5, 0), Z, -1, 75, [(0.0, 40 + math.sqrt(275.0))])
    j.column("x-55", "(-55,15): plate only z 0..14", (-55, 15, 0), Z, -1, 75, [(0.0, 14.0)])
    th = np.radians([20, 40, 60, 120, 140, 160])
    j.normals("top.cylinder", "R30 crown surface: radial normals",
              [((30 * math.cos(t), y, 40 + 30 * math.sin(t)), (math.cos(t), 0, math.sin(t))) for t in th for y in (-12, 12)])
    tb = np.radians([-150, -90, -30, 0, 45, 135, 180])
    j.normals("bore.surface", "bore R20 surface: normals toward the axis",
              [((20 * math.cos(t), y, 40 + 20 * math.sin(t)), (-math.cos(t), 0, -math.sin(t))) for t in tb for y in (-12, 12)])
    for p, mat, what in (((0, 0, 3 - PROBE), False, "channel, 0.1 under its roof"),
                         ((0, 0, 3 + PROBE), True, "plate, 0.1 above the channel roof"),
                         ((15 - PROBE, 0, 1.5), False, "channel, 0.1 inside its side"),
                         ((15 + PROBE, 0, 1.5), True, "plate, 0.1 outside the channel side"),
                         ((0, 0, 20 - PROBE), True, "pedestal, 0.1 under the bore"),
                         ((0, 19.9, 40), False, "bore near the end face"),
                         ((59.9, 19.9, 13.9), True, "plate corner"),
                         ((30 + PROBE, 0, 20), False, "outside the pedestal side"),
                         ((30 - PROBE, 0, 20), True, "pedestal, 0.1 inside its side")):
        j.probe(p, mat, what)


def base_state(j) -> None:
    j.volume(V_BASE)
    holes = [base.circle((x, 0), 5.5) for x in (-45, 45)]
    j.section("z7", "z=7 plate with the two R5.5 mounting holes", base.zplane(7.0),
              {"outline": rect(-60, -20, 60, 20), "holes": holes}, 4800 - 60.5 * PI)
    j.section("z1.5", "z=1.5 plate beside the channel, mounting holes", base.zplane(1.5),
              {"left": rect(-60, -20, -15, 20), "right": rect(15, -20, 60, 20), "holes": holes}, 3600 - 60.5 * PI)
    for x in (-45, 45):
        j.bore(f"hole{x:+d}", f"mounting hole R5.5 at ({x},0)", (x, 0, 0), Z, 5.5, (2.0, 7.0, 12.0))
    common(j)


def out_state(j) -> None:
    j.volume(V_OUT)
    slots = [c for x in (-45, 45) for c in slot(x)]
    j.section("z7", "z=7 plate with the two slots (width 11, arcs R5.5 at x=+-39.5 / +-50.5)", base.zplane(7.0),
              {"outline": rect(-60, -20, 60, 20), "slots": slots}, 4800 - 2 * (121 + 30.25 * PI))
    j.section("z1.5", "z=1.5 plate beside the channel, slots", base.zplane(1.5),
              {"left": rect(-60, -20, -15, 20), "right": rect(15, -20, 60, 20), "slots": slots},
              3600 - 2 * (121 + 30.25 * PI))
    j.column("plate_x", "y=0, z=7 along X: plate material except the two slots x +-34..+-56", (0, 0, 7), X, -61, 61,
             [(-60.0, -56.0), (-34.0, 34.0), (56.0, 60.0)])
    hw = math.sqrt(5.5 ** 2 - 3.5 ** 2)
    for x in (-45, 45):
        s = 1 if x > 0 else -1
        for xx, w in ((x, 5.5), (x - s * 5.5, 5.5), (x + s * 5.5, 5.5), (x - s * 9.0, hw), (x + s * 9.0, hw)):
            j.column(f"slot{x:+d}.y@{xx:g}", f"z=7 along Y at x={xx:g}: slot half width {w:.4f}", (xx, 0, 7), Y, -21, 21,
                     [(-20.0, -w), (w, 20.0)])
        for xx in (x, x - s * 9.0, x + s * 9.0):
            j.column(f"slot{x:+d}.z@{xx:g}", f"slot through the plate at x={xx:g}", (xx, 0, 0), Z, -1, 75, [])
        for xe, inside in ((x - 11 + PROBE, True), (x - 11 - PROBE, False), (x + 11 - PROBE, True),
                           (x + 11 + PROBE, False)):
            j.probe((xe, 0, 7), not inside, f"slot end, 0.1 {'inside' if inside else 'outside'}")
        for yy, mat in ((5.5 - PROBE, False), (5.5 + PROBE, True), (-5.5 + PROBE, False), (-5.5 - PROBE, True)):
            j.probe((x, yy, 7), mat, "slot side wall")
    common(j)


TRUTH = {"base": base_state, "out": out_state}


def check(step_path, state: str = "out") -> dict:
    r = check_single(step_path, TRUTH[state], family=FAMILY)
    r["state"] = state
    return r


def selftest(out_dir: Path) -> dict:
    import base_build

    from step_write_ai07_08_11 import write_step

    res = {"base(frozen)": check(Path(__file__).with_name("base.step"), "base")}
    p = out_dir / "selftest_out_positive.step"
    write_step(base_build.build(slots=True), p)
    res["out(positive)"] = check(p, "out")
    res["out(base unchanged)"] = check(Path(__file__).with_name("base.step"), "out")
    return {k: {"ok": v["ok"], "n_items": len(v["items"]), "failed": [i["id"] for i in v["items"] if not i["ok"]][:10],
                "volume": v["solid"].get("volume")} for k, v in res.items()}


if __name__ == "__main__":
    if sys.argv[1:2] == ["--selftest"]:
        sys.path.insert(0, str(Path(__file__).parent))
        print(json.dumps(selftest(Path(sys.argv[2])), indent=1))
    else:
        r = check(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "out")
        print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, indent=1))
