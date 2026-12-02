"""Independent geometry oracle for the UC-P parameter-completion cases (validation/unified-cad/params/cases.json).

``check(case, state, step_path)`` reads one STEP with OCP 7.9 and judges it item by item against the analytic truth
frozen in cases.json (re-stated below as code from that text), never against a shape the system built. It reuses the
measuring primitives of ``validation/unified-cad/oracle.py`` (Judge: rings of rays, material runs, probes, sections);
neither module imports ``app.*`` or ``cad_engines.*``. States: ``s1`` (first request) / ``s2`` (follow-up).

    cd server && .venv/bin/python ../validation/unified-cad/params/oracle_params.py UC-P04 s1 path/to/model.step
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oracle as O  # noqa: E402  (validation/unified-cad/oracle.py)
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402

VERSION = "nexurgy.uc-params-oracle/1"
PI = math.pi
Z, Y, X = O.Z, O.Y, O.X
D8 = O.DIRS8
D8_45 = [(math.cos(a), math.sin(a), 0.0) for a in np.radians(np.arange(22.5, 360, 45))]


def _xz_dirs(n: int = 8):
    return [(math.cos(a), 0.0, math.sin(a)) for a in np.radians(np.arange(0, 360, 360 / n) + 11.25)]


# ---- truths (cases.json "truth") ------------------------------------------------------------------------------- #

def p01(j, st):
    j.bbox((-40, -30, 0), (40, 30, 10))
    O.through_hole(j, "bore", (0, 0), 6.0, (2, 5, 8), 0, 10)
    j.volume(48000 - 360 * PI)


def p02(j, st):
    for z, r in ((15, 20), (40, 15), (75, 10)):
        j.ring(f"r@z{z}", f"outer radius {r} at z {z}", (0, 0, z), D8, 30, [(0.0, float(r))])
    j.column("axis", "material along the axis (total length 100)", (0, 0, 0), Z, -1, 101, [(0.0, 100.0)])
    j.column("x17", "between R15 and R20: only the first segment (shoulder z 30)", (17.5, 0, 0), Z, -1, 101, [(0.0, 30.0)])
    j.column("x12", "between R10 and R15: first two segments (shoulder z 50)", (12.5, 0, 0), Z, -1, 101, [(0.0, 50.0)])
    j.volume(21500 * PI)


def p03(j, st):
    j.ring("outer", "outer radius 40 between the holes", (0, 0, 5), D8_45, 50, [(0.0, 40.0)])
    for k, (x, y) in enumerate(((20, 0), (0, 20), (-20, 0), (0, -20))):
        O.through_hole(j, f"h{k * 90}", (x, y), 3.0, (2, 5, 8), 0, 10)
    j.volume(16000 * PI - 360 * PI)


def p04(j, st):
    j.ring("wall", "radial wall 17..20 at z 25", (0, 0, 25), D8, 30, [(17.0, 20.0)])
    j.column("axis", "bore open along the axis", (0, 0, 0), Z, -1, 51, [])
    j.column("wall_len", "wall length z 0..50", (18.5, 0, 0), Z, -1, 51, [(0.0, 50.0)])
    j.volume(5550 * PI)


def _cart(j, r: float):
    """Body 200 x 100 x 40 on the wheel centres (z = r .. r + 40); four wheels R r along Y at x = ±70, z = r, spanning
    y 47..57 / -57..-47 (3 mm into the body), resting on z 0."""
    zc = r
    j.column("body", f"body z {zc:g}..{zc + 40:g} on the axis", (0, 0, 0), Z, -1, 100, [(zc, zc + 40)])
    j.column("body_x", "body x -100..100", (0, 0, zc + 20), X, -110, 110, [(-100.0, 100.0)])
    for x in (70, -70):
        for yo in (55, -55):  # outside the body: only the wheel
            j.ring(f"wheel{x:+d}{yo:+d}.r", f"wheel at x {x}, y {yo}: radius {r:g} about Y at z {zc:g}",
                   (x, yo, zc), _xz_dirs(), r + 20, [(0.0, r)])
            j.column(f"wheel{x:+d}{yo:+d}.ground", f"wheel at x {x}, y {yo} spans z 0..{2 * r:g}", (x, yo, 0), Z, -1,
                     2 * r + 1, [(0.0, 2 * r)])
        j.column(f"wheels{x:+d}.y", f"wheels at x {x}: y spans -57..-47 and 47..57 below the body", (x, 0, zc / 2), Y,
                 -70, 70, [(-57.0, -47.0), (47.0, 57.0)])
    j.bbox((-100, -57, 0), (100, 57, zc + 40))
    j.volume(800000 + 4 * (PI * r * r * 10 - 3 * PI * r * r / 2))


def p05(j, st):
    _cart(j, 15.0)


def _cup(j, ri: float):
    j.ring("wall", f"radial wall {ri:g}..20 at z 25", (0, 0, 25), D8, 30, [(ri, 20.0)])
    j.column("floor", "floor 0..5 on the axis, cavity open to z 50", (0, 0, 0), Z, -1, 51, [(0.0, 5.0)])
    j.column("wall_h", "wall height 0..50", ((ri + 20) / 2, 0, 0), Z, -1, 51, [(0.0, 50.0)])
    j.volume(20000 * PI - ri * ri * 45 * PI)


def p06(j, st):
    _cup(j, 17.0)


def p07(j, st):
    def rr(w, h, r):  # rounded rectangle centred at origin, (u, v) = (x, y)
        a, b = w / 2, h / 2
        return {"sides": [O.seg((-a + r, -b), (a - r, -b)), O.seg((a, -b + r), (a, b - r)), O.seg((a - r, b), (-a + r, b)),
                          O.seg((-a, b - r), (-a, -b + r))],
                "corners": [O.arc((a - r, -b + r), r, -90, 0), O.arc((a - r, b - r), r, 0, 90),
                            O.arc((-a + r, b - r), r, 90, 180), O.arc((-a + r, -b + r), r, 180, 270)]}
    j.section("mid", "section z 5: 100x40 rounded rectangle r5", O.zplane(5.0), rr(100, 40, 5), 4000 - (4 - PI) * 25)
    for y, top in ((19.0, 8 + math.sqrt(3.0)), (19.9, 8 + math.sqrt(4 - 1.9 ** 2)), (17.9, 10.0)):
        j.column(f"top@y{y}", f"top round R2 profile at x 0, y {y}", (0, y, 0), Z, -1, 11, [(0.0, top)])
    for x, top in ((49.0, 8 + math.sqrt(3.0)), (49.9, 8 + math.sqrt(4 - 1.9 ** 2))):
        j.column(f"top@x{x}", f"top round R2 profile at y 0, x {x}", (x, 0, 0), Z, -1, 11, [(0.0, top)])
    j.column("bottom_sharp", "bottom edge sharp: material from z 0 at y 19.99", (0, 19.99, 0), Z, -1, 11,
             [(0.0, 8 + math.sqrt(4 - 1.99 ** 2))])
    j.probe((0, 19.9, 0.05), True, "bottom edge not rounded")


def p08(j, st):
    j.bbox((-50, -30, 0), (50, 30, 30))
    j.volume(180000.0)


def p09(j, st):
    j.bbox((-5, -5, 0), (5, 5, 50.8))
    j.volume(5080.0)


def p10(j, st):
    j.bbox((-10, -30, 0), (10, 30, 10))
    O.through_hole(j, "bore", (0, 20), 4.0, (2, 5, 8), 0, 10)
    j.column("no_bore_at_-20", "no hole at (0, -20) (wrong turning sense)", (0, -20, 0), Z, -1, 11, [(0.0, 10.0)])
    j.volume(60 * 20 * 10 - 160 * PI)


def p11(j, st):
    j.ring("wall", "radial wall 17..20 at z 20", (0, 0, 20), D8, 30, [(17.0, 20.0)])
    j.column("axis", "bore open along the axis", (0, 0, 0), Z, -1, 41, [])
    j.volume(4440 * PI)


def p15(j, st):
    j.column("axis", "on the axis: lower plate solid z 0..5, gap, upper plate bored", (0, 0, 0), Z, -1, 26, [(0.0, 5.0)])
    j.bore("upper", "upper plate bore R5", (0, 0, 20), Z, 5.0, (1.0, 2.5, 4.0))
    j.column("x20", "plates at x 20: z 0..5 and 20..25", (20, 0, 0), Z, -1, 26, [(0.0, 5.0), (20.0, 25.0)])
    j.volume(47500 - 125 * PI)


def p18(j, st):  # amended fixture (cases.json UC-P18 amendment): 60x40x40 block, seat at z 20
    j.bbox((-30, -20, 0), (30, 20, 40))
    j.bore("seat", "bearing seat R15 along Y", (0, 0, 20), Y, 15.0, (-15.0, 0.0, 15.0))
    j.column("seat.through", "seat open through y -20..20", (0, 0, 20), Y, -21, 21, [])
    j.volume(96000 - 9000 * PI)  # corrected after attempt 2: pi * 15^2 * 40 = 9000 pi (the frozen amendment said 18000 pi)


def p19(j, st):
    j.bbox((-60, -30, 0), (60, 30, 10))
    for x in (50, -50):
        for y in (20, -20):
            O.through_hole(j, f"h{x:+d}{y:+d}", (x, y), 4.5, (2, 5, 8), 0, 10)
    j.volume(72000 - 810 * PI)


def p21(j, st):
    _cart(j, 15.0 if st == "s1" else 17.5)


def p22(j, st):
    _cup(j, 17.0 if st == "s1" else 18.0)


def p23(j, st):
    s = 1.0 if st == "s1" else 25.4
    L, W, T, r, R = 4 * s, 2 * s, 0.5 * s, 0.25 * s, 0.5 * s
    h = R - r
    j.bbox((-L / 2, -W / 2, 0), (L / 2, W / 2, T))
    # corrected after the first judging: a ring of rays to the rectangular outline has no single outer run, so the
    # bore and the countersink are fitted from their first wall hits instead (same truth values)
    j.bore("bore", f"bore radius {r:g} below the countersink", (0, 0, 0), Z, r, ((T - h) * 0.25, (T - h) * 0.75))
    j.bore("csk_mid", f"countersink 90deg: radius {r + h / 2:g} at mid depth", (0, 0, 0), Z, r + h / 2, (T - h / 2,))
    j.bore("csk_q", f"countersink 90deg: radius {r + h / 4:g} at 3/4 depth", (0, 0, 0), Z, r + h / 4, (T - 3 * h / 4,))
    j.column("axis", "open along the axis", (0, 0, 0), Z, -1, T + 1, [])
    fr = PI * h / 3 * (R * R + R * r + r * r)
    j.volume(L * W * T - (PI * r * r * T + fr - PI * r * r * h))


TRUTH = {"UC-P01": p01, "UC-P02": p02, "UC-P03": p03, "UC-P04": p04, "UC-P05": p05, "UC-P06": p06, "UC-P07": p07,
         "UC-P08": p08, "UC-P09": p09, "UC-P10": p10, "UC-P11": p11, "UC-P15": p15, "UC-P18": p18, "UC-P19": p19,
         "UC-P21": p21, "UC-P22": p22, "UC-P23": p23}


def check(case: str, state: str, step_path, *, units: str = "mm") -> dict:
    items: list[dict] = []
    out = {"ok": False, "case": case, "state": state, "oracle": VERSION, "items": items, "solid": {}}
    try:
        shape, declared = O._read(Path(step_path))
    except Exception as e:
        items.append(O._item("file.read", "one readable STEP", f"{type(e).__name__}: {e}", "readable", None, False))
        return out
    items.append(O._item("file.length_unit", "declared length unit", declared, units, None, declared == units))
    solids = O._subshapes(shape, TopAbs_SOLID)
    items.append(O._item("solid.count", "exactly one solid", len(solids), 1, None, len(solids) == 1))
    if len(solids) != 1:
        return out
    j = O.Judge(TopoDS.Solid_s(solids[0]), items)
    s = j.summary
    j.add("solid.valid", "BRepCheck_Analyzer validity", s["valid"], True, None, s["valid"])
    j.add("solid.shells", "one closed shell", s["shells"], 1, None, s["shells"] == 1)
    TRUTH[case](j, state)
    out["solid"] = {k: O._clean(v) for k, v in s.items()}
    out["ok"] = all(i["ok"] for i in items)
    return out


# ---- P20: plate reconstructed from the drawing (pose free: judged in the solid's own bbox frame) ------------------ #

def check_p20(step_path) -> dict:
    """Legible sizes of the drawing only: overall 100 x 60 x 10 (any axis order), 4 x R4 through holes at (±40, ±20)
    from the plate centre; the bore radius is reported (not judged: the drawing does not state it)."""
    items: list[dict] = []
    out = {"ok": False, "case": "UC-P20", "oracle": VERSION, "items": items}
    shape, declared = O._read(Path(step_path))
    solids = O._subshapes(shape, TopAbs_SOLID)
    items.append(O._item("solid.count", "exactly one solid", len(solids), 1, None, len(solids) == 1))
    if len(solids) != 1:
        return out
    j = O.Judge(TopoDS.Solid_s(solids[0]), items)
    b = np.array(j.summary["bbox"])
    size = b[3:] - b[:3]
    order = np.argsort(-size)  # long, short, thickness
    j.add("size", "sorted overall size", sorted(size.tolist(), reverse=True), [100, 60, 10], O.LIN,
          max(abs(a - c) for a, c in zip(sorted(size, reverse=True), (100, 60, 10))) <= O.LIN)
    c = (b[:3] + b[3:]) / 2
    ax_long, ax_short, ax_thk = (np.eye(3)[i] for i in order)
    for sx in (1, -1):
        for sy in (1, -1):
            p = c + sx * 40 * ax_long + sy * 20 * ax_short
            j.bore(f"h{sx:+d}{sy:+d}", "corner hole R4", p - 5 * ax_thk, ax_thk, 4.0, (2.0, 5.0, 8.0))
    runs = j.along(c, ax_long, 50)
    bore_r = runs[0][0] if runs else None
    out["centre_bore_radius_measured"] = bore_r
    out["ok"] = all(i["ok"] for i in items)
    return out


# ---- P24: face colours of an AP214 export ----------------------------------------------------------------------- #

def face_colours(step_path) -> dict:
    """Every face of the exported part with its surface colour (XCAF) and a geometric class: plane normal / height,
    cylinder radius / axis."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.Quantity import Quantity_Color
    from OCP.TDF import TDF_LabelSequence
    from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

    doc, declared = O._xcaf_read(Path(step_path))
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    ct = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    free = TDF_LabelSequence()
    st.GetFreeShapes(free)
    shape = st.GetShape_s(free.Value(1))

    def colour_of(s):
        for kind in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
            col = Quantity_Color()
            if ct.GetColor(s, kind, col):
                return [round(col.Red(), 4), round(col.Green(), 4), round(col.Blue(), 4)]
        return None

    body = colour_of(shape)
    faces = []
    for f in O._subshapes(shape, TopAbs_FACE):
        f = TopoDS.Face_s(f)
        s = BRepAdaptor_Surface(f)
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, g)
        cm = O._xyz(g.CentreOfMass())
        info = {"centre": [round(float(v), 4) for v in cm], "area": round(float(g.Mass()), 4)}
        if s.GetType() == GeomAbs_Plane:
            n = O._xyz(s.Plane().Axis().Direction())
            if f.Orientation() == 1:  # reversed
                n = -n
            info.update({"type": "plane", "normal": [round(float(v), 4) for v in n]})
        elif s.GetType() == GeomAbs_Cylinder:
            cy = s.Cylinder()
            info.update({"type": "cylinder", "radius": round(float(cy.Radius()), 4),
                         "axis": [round(float(v), 4) for v in O._xyz(cy.Axis().Direction())],
                         "axis_point": [round(float(v), 4) for v in O._xyz(cy.Axis().Location())]})
        else:
            info["type"] = str(s.GetType())
        info["colour"] = colour_of(f)
        faces.append(info)
    return {"declared_unit": declared, "body_colour": body, "faces": faces}


if __name__ == "__main__":
    case, state, path = sys.argv[1:4]
    res = check_p20(path) if case == "UC-P20" else check(case, state, path)
    print(json.dumps({k: v for k, v in res.items() if k != "items"}, indent=1, default=str))
    for i in res.get("items", []):
        print(("PASS " if i["ok"] else "FAIL ") + i["id"], i.get("measured"), i.get("expected"))
