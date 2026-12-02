"""An opt-in, section-bounded C1 interpolation, without modifying native lofts.

In one common orthonormal frame the axial coordinate is linear in station, while
every transverse curve point follows the same H(t)=3t²-2t³. Positive, matching
rational weights make this an exact tensor-product B-spline construction. Each
transverse coordinate stays between its corresponding endpoint values; this is
not a promise about the world-axis box or the convex hull of two whole 3D wires.
Zero transverse station derivatives give C1 joins and tangency to a constant
neighbour. Profile corners remain corners. Neither G2 nor absence of global
self-intersection follows from these constraints; the normal solid checks apply.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .sketch import LoftLayout, Seg, dot3

MAX_PATCHES = 1024
MAX_POLES = 16384
FRAME_EPS = 1e-10


@dataclass(frozen=True)
class _Piece:
    poles: tuple[tuple[float, float], ...]
    weights: tuple[float, ...]
    interval: tuple[float, float]


@dataclass(frozen=True)
class BoundedLoft:
    solid: Any
    face_labels: dict[int, str]


def _pieces(seg: Seg) -> tuple[_Piece, ...]:
    if seg.kind == "line":
        return (_Piece((seg.p0, seg.p1), (1.0, 1.0), (0.0, 1.0)),)
    if seg.curve is not None:
        c = seg.curve
        a, b = c.domain
        return tuple(_Piece(tuple(tuple(p) for p in pc.pts), pc.w or (1.0,) * len(pc.pts),  # a rational piece's weights
                            ((pc.u0 - a) / (b - a), (pc.u1 - a) / (b - a))) for pc in c.pieces)
    assert seg.center is not None
    # An arc is exact rational quadratics, split only for positive weights. A
    # circle has four canonical quarters starting at its stated seam.
    n = max(1, math.ceil(abs(seg.sweep) / (math.pi / 2) - 1e-12))
    sweep = seg.sweep / n
    w = math.cos(sweep / 2)
    out = []
    for i in range(n):
        mid = seg.a0 + (i + .5) * sweep
        p0, p1 = seg.point(i / n), seg.point((i + 1) / n)
        if i == 0:
            p0 = seg.p0
        if i == n - 1:
            p1 = seg.p1
        ctrl = (seg.center[0] + seg.radius * math.cos(mid) / w,
                seg.center[1] + seg.radius * math.sin(mid) / w)
        out.append(_Piece((p0, ctrl, p1), (1.0, w, 1.0), (i / n, (i + 1) / n)))
    return tuple(out)


def bounded_sections(layout: LoftLayout) -> tuple[tuple[tuple[_Piece, ...], ...], ...]:
    """Validate the additional contract before any native surface construction."""
    if not layout.ordered:
        raise ValueError("bounded_c1 requires pairing='ordered'")
    secs = layout.sections
    if not 2 <= len(secs) <= 16:
        raise ValueError("bounded_c1 needs two to sixteen sections")
    first = secs[0].frame
    stations = []
    out = []
    for i, sec in enumerate(secs):
        f = sec.frame
        if not all(math.isfinite(v) for v in (*f.origin, *f.x, *f.y, *f.z)):
            raise ValueError("bounded_c1 requires finite frames")
        if any(abs(a - b) > FRAME_EPS for a, b in zip((*f.x, *f.y, *f.z), (*first.x, *first.y, *first.z))):
            raise ValueError("bounded_c1 requires parallel cooriented frames with the same x_dir")
        station = dot3(tuple(f.origin[k] - first.origin[k] for k in range(3)), first.z)
        if not math.isfinite(station):
            raise ValueError("bounded_c1 requires finite station coordinates")
        stations.append(station)
        if not sec.loop or len(sec.loop) > 256:
            raise ValueError("bounded_c1 needs one closed outline with at most 256 segments")
        row = tuple(_pieces(seg) for seg in sec.loop)
        if i and (len(row) != len(out[0]) or [s.kind for s in sec.loop] != [s.kind for s in secs[0].loop]):
            raise ValueError("bounded_c1 corresponding segments must have identical topology")
        for edge, pieces in enumerate(row):
            if i and len(pieces) != len(out[0][edge]):
                raise ValueError("bounded_c1 corresponding curves need the same Bezier span count")
            for j, pc in enumerate(pieces):
                if (not 2 <= len(pc.poles) <= 4 or len(pc.weights) != len(pc.poles)
                        or not all(math.isfinite(v) for p in pc.poles for v in p)
                        or not all(math.isfinite(v) for p in pc.poles for v in f.point(*p))
                        or not all(math.isfinite(w) and w > 0 for w in pc.weights)):
                    raise ValueError("bounded_c1 requires finite degree 1–3 poles and positive weights")
                if i:
                    ref = out[0][edge][j]
                    if len(pc.poles) != len(ref.poles) or pc.interval != ref.interval or pc.weights != ref.weights:
                        raise ValueError("bounded_c1 corresponding curves need matching degree, parameter spans and positive weights")
        out.append(row)
    if any(b - a <= .01 for a, b in zip(stations, stations[1:])):
        raise ValueError("bounded_c1 station coordinates must increase along the common normal by more than 0.01 mm")
    pieces = sum(len(pcs) for pcs in out[0])
    if (len(secs) - 1) * pieces > MAX_PATCHES or (len(secs) - 1) * sum(4 * len(p.poles) for e in out[0] for p in e) > MAX_POLES:
        raise ValueError("bounded_c1 exceeds its finite patch/control-pole resource limit")
    return tuple(out)


def section_data(layout: LoftLayout) -> list[dict]:
    """The validated sections (:func:`bounded_sections`) as the protocol bounded_c1 loft's ``sections``: each frame as
    a PLANE and per section segment its Bezier pieces (poles, weights). Raises ValueError like
    :func:`bounded_sections`."""
    def _l(v):
        return [float(c) + 0.0 for c in v]

    return [{"plane": {"origin": _l(s.frame.origin), "normal": _l(s.frame.z), "xdir": _l(s.frame.x)},
             "pieces": [[{"poles": [_l(p) for p in pc.poles], "weights": [float(w) for w in pc.weights]} for pc in seg]
                        for seg in row]}
            for s, row in zip(layout.sections, bounded_sections(layout))]


def make_bounded_loft(layout: LoftLayout) -> BoundedLoft:
    """Build the declared law; never heal, clip, retry or relax a failed shape. The OCP construction is
    ``cad_engines.ocp.bounded_loft`` (the ``ocp`` worker's builder) on :func:`section_data`; raises ValueError
    (``loft_failed``)."""
    sections = section_data(layout)
    from cad_engines.ocp.bounded_loft import make_bounded_loft as build  # OCP only: imported on use

    solid, labels = build(sections)
    return BoundedLoft(solid, labels)
