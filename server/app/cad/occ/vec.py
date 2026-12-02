"""Points, directions and frames for the API's geometry code.

A point or direction is a numpy float array of shape (3,): ``+``, ``-`` and ``* scalar`` work on it directly, and
``p[0]`` / ``p[1]`` / ``p[2]`` are the X / Y / Z coordinates. :func:`vec` makes one from any 3-sequence, an OCP
``gp_Pnt`` / ``gp_Vec`` / ``gp_Dir`` / ``gp_XYZ`` or an object with ``X`` / ``Y`` / ``Z`` attributes (a build123d
``Vector`` during the transition). Dot products, lengths and unit vectors are evaluated in the same order as OCP's
``gp_Vec`` (no BLAS summation), so results match the build123d code they replace to the last bit or close to it.

Frames follow build123d's ``Plane``: :func:`ax3` makes ``gp_Ax3(origin, z_dir, x_dir)`` (the X direction made
perpendicular to Z by OCCT; without ``x_dir`` OCCT's default for that normal), :func:`frame_trsf` is the frame's
placement (local coordinates to world, build123d ``Plane.location``: ``apply(frame_trsf(...), p)`` is a local point in
world coordinates) and :func:`to_local` maps a world point into the frame. Placements are ``gp_Trsf``:
:func:`translation`, :func:`rotation`, :func:`xyz_rotation` (about world-parallel axes, X then Y then Z) and
:func:`matrix_trsf` (a 3×4 / 4×4 row-major matrix); :func:`apply` moves a point.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
from OCP.gp import gp_Ax1, gp_Ax3, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec, gp_XYZ

#: A point or direction (numpy float64, shape (3,)).
P3 = np.ndarray


def vec(x: Any, y: float | None = None, z: float | None = None) -> P3:
    """A point / direction from three numbers, a 3-sequence, a ``gp_Pnt`` / ``gp_Vec`` / ``gp_Dir`` / ``gp_XYZ`` or an
    object with ``X`` / ``Y`` / ``Z`` attributes."""
    if y is not None:
        return np.array((float(x), float(y), float(z)))
    if isinstance(x, (gp_Pnt, gp_Vec, gp_Dir, gp_XYZ)):
        return np.array((x.X(), x.Y(), x.Z()))
    if hasattr(x, "X") and not callable(x.X):
        return np.array((float(x.X), float(x.Y), float(x.Z)))
    a, b, c = x
    return np.array((float(a), float(b), float(c)))


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return float(a[0] * b[0] + a[1] * b[1] + a[2] * b[2])


def cross(a: Sequence[float], b: Sequence[float]) -> P3:
    return np.array((a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]), dtype=float)


def length(a: Sequence[float]) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Sequence[float]) -> P3:
    """``a`` scaled to length 1; raises ``ValueError`` on a zero vector (as build123d ``normalized``)."""
    n = length(a)
    if n <= 0.0:
        raise ValueError("cannot normalise a zero vector")
    return np.array((a[0] / n, a[1] / n, a[2] / n), dtype=float)


def dist(a: Sequence[float], b: Sequence[float]) -> float:
    return length((a[0] - b[0], a[1] - b[1], a[2] - b[2]))


def same(a: Sequence[float], b: Sequence[float], tol: float = 1e-5) -> bool:
    """build123d ``Vector ==``: ``gp_Vec.IsEqual`` with linear and angular tolerance ``tol``."""
    return bool(gp_Vec(*map(float, a)).IsEqual(gp_Vec(*map(float, b)), tol, tol))


def pnt(p: Sequence[float]) -> gp_Pnt:
    return gp_Pnt(float(p[0]), float(p[1]), float(p[2]))


def gdir(d: Sequence[float]) -> gp_Dir:
    return gp_Dir(float(d[0]), float(d[1]), float(d[2]))


def gvec(v: Sequence[float]) -> gp_Vec:
    return gp_Vec(float(v[0]), float(v[1]), float(v[2]))


# --------------------------------------------------------------------------- #
# Frames and placements
# --------------------------------------------------------------------------- #


def ax3(origin: Sequence[float], z_dir: Sequence[float], x_dir: Sequence[float] | None = None) -> gp_Ax3:
    """The right-handed frame of build123d ``Plane(origin, x_dir, z_dir)``: Z = ``z_dir``, X = ``x_dir`` made
    perpendicular to Z (OCCT's default X for that normal when omitted)."""
    z = gdir(unit(z_dir))
    return gp_Ax3(pnt(origin), z) if x_dir is None else gp_Ax3(pnt(origin), z, gdir(unit(x_dir)))


def axes(frame: gp_Ax3) -> tuple[P3, P3, P3, P3]:
    """``(origin, x, y, z)`` of a frame."""
    return vec(frame.Location()), vec(frame.XDirection()), vec(frame.YDirection()), vec(frame.Direction())


def frame_trsf(origin: Sequence[float], z_dir: Sequence[float], x_dir: Sequence[float] | None = None) -> gp_Trsf:
    """The placement of the frame :func:`ax3` (local coordinates to world; build123d ``Plane(...).location``)."""
    trsf = gp_Trsf()
    trsf.SetTransformation(ax3(origin, z_dir, x_dir))
    trsf.Invert()
    return trsf


def to_local(trsf: gp_Trsf, p: Sequence[float]) -> P3:
    """A world point in the coordinates of the frame placed by ``trsf`` (:func:`frame_trsf`)."""
    return apply(trsf.Inverted(), p)


def apply(trsf: gp_Trsf, p: Sequence[float]) -> P3:
    return vec(pnt(p).Transformed(trsf))


def translation(offset: Iterable[float]) -> gp_Trsf:
    trsf = gp_Trsf()
    trsf.SetTranslation(gp_Vec(*(float(c) for c in offset)))
    return trsf


def rotation(axis_origin: Sequence[float], axis_dir: Sequence[float], degrees: float) -> gp_Trsf:
    """Rotation by ``degrees`` (counter-clockwise seen from the axis tip) about the axis through ``axis_origin``."""
    trsf = gp_Trsf()
    trsf.SetRotation(gp_Ax1(pnt(axis_origin), gdir(axis_dir)), math.radians(degrees))
    return trsf


def xyz_rotation(rotate: Sequence[float], anchor: Sequence[float]) -> gp_Trsf:
    """Rotation about world X, then Y, then Z axes through ``anchor`` (degrees; ModelSpec body ``rotate``)."""
    trsf = gp_Trsf()
    for axis_dir, angle in zip(((1, 0, 0), (0, 1, 0), (0, 0, 1)), rotate):
        if abs(angle) > 1e-12:
            trsf = rotation(anchor, axis_dir, angle).Multiplied(trsf)  # previous first, then this step
    return trsf


def matrix_trsf(m: Sequence[Sequence[float]]) -> gp_Trsf:
    """A rigid transform from a row-major 3×4 or 4×4 matrix (the last row of a 4×4 is ignored)."""
    trsf = gp_Trsf()
    trsf.SetValues(*(float(m[r][c]) for r in range(3) for c in range(4)))
    return trsf
