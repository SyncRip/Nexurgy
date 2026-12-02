"""Independent, fail-closed point classification for disputed STEP probes.

Only unambiguous, consistently oriented crossings on three fixed lines constitute a verdict.
This module has no expected occupancy input and never substitutes an expected result for measurement.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.IntCurveSurface import IntCurveSurface_In, IntCurveSurface_Out
from OCP.TopAbs import TopAbs_IN


class CertifiedRayInside:
    """Return IN/OUT only when all three full-line crossing sequences agree; otherwise None."""

    DIRECTIONS = ((1.0, 1.0, 1.0), (-1.0, 2.0, 3.0), (2.0, -1.0, 1.0))
    EPS = 1e-7

    def __init__(self, shape: Any):
        # A conservative outer box, never the checker's sampled/tightened measured bounds.
        box = Bnd_Box()
        BRepBndLib.Add_s(shape, box, False)
        self.bounds: tuple[tuple[float, ...], tuple[float, ...]] | None = None
        if not box.IsVoid() and not box.IsWhole():
            a, b = box.CornerMin(), box.CornerMax()
            self.bounds = ((a.X(), a.Y(), a.Z()), (b.X(), b.Y(), b.Z()))
        self.intersector = IntCurvesFace_ShapeIntersector()
        self.intersector.Load(shape, self.EPS)

    def __call__(self, point: Sequence[float]) -> bool | None:
        p = tuple(float(v) for v in point)
        if len(p) != 3 or not all(math.isfinite(v) for v in p) or self.bounds is None:
            return None
        lo, hi = self.bounds
        # A full line extends beyond the whole solid in either direction.
        reach = math.sqrt(sum(max(abs(lo[k] - p[k]), abs(hi[k] - p[k])) ** 2 for k in range(3))) + 1.0
        verdicts: list[bool] = []
        for direction in self.DIRECTIONS:
            try:
                self.intersector.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*direction)), -reach, reach)
                if not self.intersector.IsDone():
                    return None
                hits = sorted((float(self.intersector.WParameter(i)), self.intersector.State(i),
                               self.intersector.Transition(i)) for i in range(1, self.intersector.NbPnt() + 1))
            except Exception:  # an independent measurement that failed cannot authorize a pass
                return None
            if len(hits) % 2:
                return None
            previous: float | None = None
            for i, (t, state, transition) in enumerate(hits):
                if (not math.isfinite(t) or abs(t) <= self.EPS or state != TopAbs_IN
                        or (previous is not None and t - previous <= self.EPS)
                        or transition != (IntCurveSurface_In if i % 2 == 0 else IntCurveSurface_Out)):
                    # Boundary/edge hits, coincident intersections and tangencies are ambiguous.
                    return None
                previous = t
            verdicts.append(bool(sum(t > 0 for t, _, _ in hits) % 2))
        return verdicts[0] if len(set(verdicts)) == 1 else None
