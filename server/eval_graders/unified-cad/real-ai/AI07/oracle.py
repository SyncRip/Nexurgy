"""Independent oracle, real-AI family AI07: arched pull handle with two mounting interfaces (frozen in fixture.json).

Truth (analytic, written from the frozen request, never from a system-built shape):
- centre line in the XZ plane (y = 0): line (-60,0,0)->(-60,0,15); half circle R60 about (0,0,15) through (0,0,75)
  to (60,0,15); line (60,0,15)->(60,0,0); tangent (G1) joins.
- section: solid circle R8 normal to the centre line everywhere (constant-radius tube surface, a torus on the arch).
- interfaces: pads R12 x 5 (z 0..5) coaxial with the legs at (+-60, 0), bottom face z = 0 the mounting plane;
  M6 tap-drill holes R2.5 flat-bottomed blind, z 0..12, coaxial with the legs; pitch 120.
- volume = 64 pi (30 + 60 pi) + 2 * 80 pi * 5 - 2 * 6.25 pi * 12 = 2570 pi + 3840 pi^2 (cross-check only).
- bbox (-72,-12,0)..(72,12,83).

``check(step_path) -> dict``; ``python oracle.py <step>`` prints the verdict. ``selftest()`` builds a positive control
with its own OCP construction (pipe of a circle along line-arc-line, cylinders) and two negative controls, used only
to show the oracle accepts a correct part and rejects wrong ones; none of them is the truth.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
from scipy.integrate import quad

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common_ai07_08_11 import PI, PROBE, Z, base, check_single  # noqa: E402

FAMILY = "AI07"
PITCH_X, LEG, RA, RT = 60.0, 15.0, 60.0, 8.0  # leg x, leg height, arch radius, tube radius
PAD_R, PAD_H, HOLE_R, HOLE_D = 12.0, 5.0, 2.5, 12.0
C_ARCH = np.array([0.0, 0.0, LEG])
VOLUME = 2570 * PI + 3840 * PI * PI
BBOX = ((-72.0, -12.0, 0.0), (72.0, 12.0, 83.0))


def _torus_slice(z: float):
    """The arch tube cut by the plane z (z > 15): F(x, y) = (sqrt(x^2 + (z-15)^2) - 60)^2 + y^2 - 64 <= 0."""
    h = z - LEG

    def dist(uv):
        x, y = uv[:, 0], uv[:, 1]
        rho = np.sqrt(x * x + h * h)
        f = (rho - RA) ** 2 + y * y - RT * RT
        g = np.hypot(2 * (rho - RA) * x / rho, 2 * y)
        return f / g

    def area() -> float:
        lo = math.sqrt(max((RA - RT) ** 2 - h * h, 0.0))
        hi = math.sqrt((RA + RT) ** 2 - h * h)
        f = lambda x: 2 * math.sqrt(max(RT * RT - (math.hypot(x, h) - RA) ** 2, 0.0))  # noqa: E731
        one = quad(f, lo, hi, epsabs=1e-11, epsrel=1e-12, limit=400)[0]
        return 2 * one if lo > 0 else 2 * one  # two lobes (x<0, x>0) or one lobe spanning [-hi, hi]

    return dist, area()


def _path_stations(step: float = 0.5):
    """(point, tangent, normal-plane basis u, v) along the arch, at most ``step`` mm apart, ends included."""
    n = int(PI * RA / step) + 2
    out = []
    for th in np.linspace(0.0, PI, n):
        r = np.array([math.cos(th), 0.0, math.sin(th)])
        out.append((C_ARCH + RA * r, np.array([-math.sin(th), 0.0, math.cos(th)]), r, np.array([0.0, 1.0, 0.0])))
    return out


def truth(j) -> None:
    j.volume(VOLUME)
    j.bbox(*BBOX)
    pads = [(-PITCH_X, 0.0), (PITCH_X, 0.0)]
    # sections through the interfaces (both legs; the arch lies wholly above z = 15)
    j.section("z0", "z=0 mounting faces: pad R12 annuli around the R2.5 holes", base.zplane(0.0),
              {"pads": [base.circle(p, PAD_R) for p in pads], "holes": [base.circle(p, HOLE_R) for p in pads]},
              2 * PI * (PAD_R ** 2 - HOLE_R ** 2), cap=True)
    j.section("z2.5", "z=2.5 pads R12 with holes R2.5", base.zplane(2.5),
              {"pads": [base.circle(p, PAD_R) for p in pads], "holes": [base.circle(p, HOLE_R) for p in pads]},
              2 * PI * (PAD_R ** 2 - HOLE_R ** 2))
    j.section("z8", "z=8 legs R8 with holes R2.5", base.zplane(8.0),
              {"legs": [base.circle(p, RT) for p in pads], "holes": [base.circle(p, HOLE_R) for p in pads]},
              2 * PI * (RT ** 2 - HOLE_R ** 2))
    j.section("z13.5", "z=13.5 solid legs R8 (above the hole floors)", base.zplane(13.5),
              {"legs": [base.circle(p, RT) for p in pads]}, 2 * PI * RT ** 2)
    for z in (40.0, 60.0):
        dist, area = _torus_slice(z)
        uv, got = j.section_uv(base.zplane(z))
        j.add(f"z{z:g}.area", f"z={z:g} section of the arch tube: area (torus slice, quadrature)", got, area,
              base.LIN * 4 * 2 * PI * RT)
        j.on_curve(f"z{z:g}.torus", f"z={z:g} section boundary on the tube surface (sqrt(x^2+(z-15)^2)-60)^2+y^2=64",
                   base.zplane(z), dist, lambda uv: np.ones(len(uv), bool))
    # interfaces: holes, pads, mounting plane, pitch
    for side, (px, py) in zip(("left", "right"), pads):
        j.bore(f"{side}.hole", f"{side} M6 tap-drill hole R2.5", (px, py, 0.0), Z, HOLE_R, (1.0, 6.0, 11.0))
        j.ring(f"{side}.pad", f"{side} pad: from the hole axis at z=2.5 the wall runs R2.5..R12", (px, py, 2.5),
               base.DIRS8, 20.0, [(HOLE_R, PAD_R)])
        s = 1 if px > 0 else -1
        for off in (0.0, 1.5, 2.0):
            x = px + s * off
            top = LEG + math.sqrt((RA + RT) ** 2 - abs(x) ** 2)
            j.column(f"{side}.floor{off:g}", f"{side} hole: void z 0..12 (flat floor at 12), material to the arch "
                     f"surface at x={x:g}", (x, 0.0, 0.0), Z, -1.0, 90.0, [(HOLE_D, top)])
        j.planar(f"{side}.mount", f"{side} mounting face z=0 (annulus R2.5..R12)", (0, 0, -1),
                 [(px + r * math.cos(a), r * math.sin(a), 0.0) for r in (4.0, 10.0) for a in np.radians(range(0, 360, 45))])
        j.planar(f"{side}.pad_top", f"{side} pad top face z=5 (ring R8..R12)", (0, 0, 1),
                 [(px + 10.0 * math.cos(a), 10.0 * math.sin(a), PAD_H) for a in np.radians(range(0, 360, 45))])
        for z in (6.0, 11.0):
            for d in (-1, 1):
                j.probe((px + d * (HOLE_R - PROBE), 0.0, z), False, f"{side} hole, 0.1 inside its wall")
                j.probe((px + d * (HOLE_R + PROBE), 0.0, z), True, f"{side} hole, 0.1 outside its wall")
        j.probe((px, 0.0, HOLE_D - PROBE), False, f"{side} hole, 0.1 under its floor")
        j.probe((px, 0.0, HOLE_D + PROBE), True, f"{side} hole, 0.1 above its floor")
        # legs: constant tube about the vertical centre line (holes inside z < 12)
        legs = [((px, 0.0, z), d, (HOLE_R if z < HOLE_D else 0.0, RT))
                for z in np.arange(PAD_H + 0.2, LEG + 1e-9, 0.5) for d in base.DIRS8 if abs(z - HOLE_D) > 0.15]
        j.radial(f"{side}.leg_tube", f"{side} leg z 5.2..15: material only out to the R8 tube", legs)
    # the arch: dense normal-plane rays (constant R8 section, no flattening / twist), analytic normals, crown
    st = _path_stations()
    phis = np.radians(np.arange(0, 360, 45))
    rays = [(p, math.cos(f) * u + math.sin(f) * v, (0.0, RT)) for p, _, u, v in st for f in phis]
    j.radial("arch.tube", "arch normal planes every <=0.5 mm of centre line: material only out to R8", rays)
    pts = [(p + RT * (math.cos(f) * u + math.sin(f) * v), math.cos(f) * u + math.sin(f) * v)
           for p, _, u, v in st[::12] for f in phis]
    j.normals("arch.normal", "tube surface on the arch (torus): analytic outward normals", pts)
    joins = [(np.array([s * PITCH_X, 0.0, LEG]) + RT * np.array([math.cos(f), math.sin(f), 0.0]),
              np.array([math.cos(f), math.sin(f), 0.0])) for s in (-1, 1) for f in phis]
    j.normals("join.g1", "leg-arch joins at z=15: horizontal radial normals (tangent-continuous tube)", joins)
    j.column("crown", "x=0,y=0: only the arch crown, material z 67..83", (0.0, 0.0, 0.0), Z, -1.0, 90.0,
             [(LEG + RA - RT, LEG + RA + RT)])
    for p, mat, what in (((0, 0, 0.5), False, "no web between the feet on the mounting plane"),
                         ((0, 0, 30), False, "open grip space under the arch"),
                         ((0, 0, 75), True, "crown centre line"),
                         ((0, RT - PROBE, 75), True, "crown, 0.1 inside the tube surface"),
                         ((0, RT + PROBE, 75), False, "crown, 0.1 outside the tube surface")):
        j.probe(p, mat, what)


def check(step_path) -> dict:
    return check_single(step_path, truth, family=FAMILY)


# --------------------------------------------------------------------------- #
# Self-test controls (own OCP construction; never the truth)
# --------------------------------------------------------------------------- #


def _reference(mutation: str | None = None):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipe
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.GC import GC_MakeArcOfCircle
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt

    rt = RT if mutation != "thin_tube" else RT - 0.5
    w = BRepBuilderAPI_MakeWire()
    w.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(-60, 0, 0), gp_Pnt(-60, 0, 15)).Edge())
    top = 75.0 if mutation != "low_arch" else 70.0
    arc = GC_MakeArcOfCircle(gp_Pnt(-60, 0, 15), gp_Pnt(0, 0, top), gp_Pnt(60, 0, 15)).Value()
    w.Add(BRepBuilderAPI_MakeEdge(arc).Edge())
    w.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(60, 0, 15), gp_Pnt(60, 0, 0)).Edge())
    prof = BRepBuilderAPI_MakeFace(BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(
        gp_Circ(gp_Ax2(gp_Pnt(-60, 0, 0), gp_Dir(0, 0, 1)), rt)).Edge()).Wire()).Face()
    body = BRepOffsetAPI_MakePipe(w.Wire(), prof).Shape()
    for x in (-60, 60):
        body = BRepAlgoAPI_Fuse(body, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 0, 0), gp_Dir(0, 0, 1)), PAD_R, PAD_H).Shape()).Shape()
    for x in (-60, 60):
        body = BRepAlgoAPI_Cut(body, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 0, -1), gp_Dir(0, 0, 1)), HOLE_R, HOLE_D + 1).Shape()).Shape()
    return body


def selftest(out_dir: Path) -> dict:
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

    from step_write_ai07_08_11 import write_step

    res = {}
    for name in (None, "thin_tube", "low_arch"):
        s = _reference(name)
        u = ShapeUpgrade_UnifySameDomain(s, True, True, True)
        u.Build()
        p = out_dir / f"selftest_{name or 'positive'}.step"
        write_step(u.Shape(), p)
        r = check(p)
        res[name or "positive"] = {"ok": r["ok"], "failed": [i["id"] for i in r["items"] if not i["ok"]][:12],
                                   "n_items": len(r["items"]), "volume": r["solid"].get("volume")}
    return res


if __name__ == "__main__":
    if sys.argv[1:2] == ["--selftest"]:
        print(json.dumps(selftest(Path(sys.argv[2])), indent=1))
    else:
        r = check(sys.argv[1])
        print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, indent=1))
