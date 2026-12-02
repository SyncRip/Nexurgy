"""Build the frozen AI11 input: an independent pillow-block (bearing housing) STEP base, with bare OCP primitives
(no app.* / cad_engines.* code). ``python base_build.py <out.step> [slots]``; ``slots`` builds the oracle's positive
control for the modified state (never the truth, never sent to the system).

Base (mm, part frame): plate 120 x 40 x 14 ([-60,60] x [-20,20] x [0,14]); pedestal block [-30,30] x [-20,20] x
[14,40] topped by a half cylinder R30 about the Y axis line (x 0, z 40); bearing bore R20 through along Y about the
same line; lubrication hole R3 along Z at (0, 0) from the top into the bore; underside channel [-15,15] x full Y x
z 0..3; two mounting holes R5.5 through the plate at (+-45, 0).
"""

from __future__ import annotations

import sys
from pathlib import Path

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from step_write_ai07_08_11 import write_step  # noqa: E402


def build(slots: bool = False):
    s = BRepPrimAPI_MakeBox(gp_Pnt(-60, -20, 0), 120, 40, 14).Shape()
    s = BRepAlgoAPI_Fuse(s, BRepPrimAPI_MakeBox(gp_Pnt(-30, -20, 14), 60, 40, 26).Shape()).Shape()
    s = BRepAlgoAPI_Fuse(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, -20, 40), gp_Dir(0, 1, 0)), 30, 40).Shape()).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, -25, 40), gp_Dir(0, 1, 0)), 20, 50).Shape()).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 50), gp_Dir(0, 0, 1)), 3, 30).Shape()).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeBox(gp_Pnt(-15, -25, -1), 30, 50, 4).Shape()).Shape()
    for x in (-45, 45):
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 0, -1), gp_Dir(0, 0, 1)), 5.5, 16).Shape()).Shape()
        if slots:  # stadium: box between the arc centres plus the two end cylinders
            for cx in (x - 5.5, x + 5.5):
                s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(cx, 0, -1), gp_Dir(0, 0, 1)), 5.5, 16).Shape()).Shape()
            s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeBox(gp_Pnt(x - 5.5, -5.5, -1), 11, 11, 16).Shape()).Shape()
    u = ShapeUpgrade_UnifySameDomain(s, True, True, True)
    u.Build()
    return u.Shape()


if __name__ == "__main__":
    write_step(build(slots=sys.argv[2:3] == ["slots"]), Path(sys.argv[1]))
