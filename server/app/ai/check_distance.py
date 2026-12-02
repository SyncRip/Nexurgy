"""How far a failed check item is from its requirement, in tolerances (P1 ``design.md`` §5.1).

Pure: no ``app.models``, no ``app.db``, no kernel. One check item (a ``CheckItem`` dump of
``app.cad.conformance``) gives, for each extracted key, ``k = |measured - expected| / tolerance`` with ``tolerance`` the
item's ``linear_mm``; a key within tolerance (``k <= 1``) adds 0 and the item's distance is the sum of the
out-of-tolerance keys' ``k``. The distance is None (unknown) when the item's kind has no extractor, ``linear_mm`` is
missing or not positive, a needed measured value is missing (no bore found) or no extracted key is out of tolerance (the
item failed for a reason the keys do not measure).

=============  =====================================================================================================
Kind           Keys (expected -> measured)
=============  =====================================================================================================
``envelope``   ``size[i]`` -> ``size[i]`` where expected is set; ``min[i]`` -> ``min[i]`` where set; ``max[i]`` (a
               limit) -> ``size[i]``, counted only above the limit
``hole``       ``diameter`` -> ``diameter`` (needed); target 0 -> ``axis_offset``; blind ``depth`` -> ``floor_depth``;
               ``counterbore.diameter`` / ``.depth`` -> ``counterbore_diameter`` / ``counterbore_depth``;
               ``countersink.diameter`` -> ``countersink_diameter``
``pocket``     ``depth`` -> ``entry_z - floor_z`` (each end of the measured ``floor_z`` range, the worse one)
=============  =====================================================================================================

Every other kind: None. A requirement's (a ledger finding's) distance is the sum of its failed items' distances, None
when any of them is None (:func:`requirement_distances`).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

VERSION = "check-distance-1"
#: The kinds with an extractor; a finding of any other kind keeps the failed-set rule.
KINDS = ("envelope", "hole", "pocket")


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _at(seq: Any, i: int) -> float | None:
    return _num(seq[i]) if isinstance(seq, (list, tuple)) and len(seq) > i else None


def _envelope(expected: Mapping[str, Any], measured: Mapping[str, Any]) -> list[float] | None:
    out: list[float] = []
    size, lo = measured.get("size"), measured.get("min")
    for i in range(3):
        want = _at(expected.get("size"), i)
        if want is not None:
            got = _at(size, i)
            if got is None:
                return None
            out.append(abs(got - want))
        start = _at(expected.get("min"), i)
        if start is not None:
            got = _at(lo, i)
            if got is None:
                return None
            out.append(abs(got - start))
        limit = _at(expected.get("max"), i)
        if limit is not None:
            got = _at(size, i)
            if got is None:
                return None
            out.append(max(0.0, got - limit))
    return out


def _hole(expected: Mapping[str, Any], measured: Mapping[str, Any]) -> list[float] | None:
    want, got = _num(expected.get("diameter")), _num(measured.get("diameter"))
    if want is None or got is None:  # no bore found (or nothing to compare): unknown
        return None
    out = [abs(got - want)]
    offset = _num(measured.get("axis_offset"))
    if offset is not None:
        out.append(abs(offset))
    depth = _num(expected.get("depth"))
    if expected.get("through") is False and depth is not None and (floor := _num(measured.get("floor_depth"))) is not None:
        out.append(abs(floor - depth))
    cb = expected.get("counterbore") if isinstance(expected.get("counterbore"), Mapping) else {}
    for key, name in (("diameter", "counterbore_diameter"), ("depth", "counterbore_depth")):
        w, m = _num(cb.get(key)), _num(measured.get(name))
        if w is not None and m is not None:
            out.append(abs(m - w))
    cs = expected.get("countersink") if isinstance(expected.get("countersink"), Mapping) else {}
    w, m = _num(cs.get("diameter")), _num(measured.get("countersink_diameter"))
    if w is not None and m is not None:
        out.append(abs(m - w))
    return out


def _pocket(expected: Mapping[str, Any], measured: Mapping[str, Any]) -> list[float] | None:
    depth, entry = _num(expected.get("depth")), _num(expected.get("entry_z"))
    floors = measured.get("floor_z")
    if depth is None or entry is None or not isinstance(floors, (list, tuple)) or not floors:
        return []
    ends = [f for f in (_num(v) for v in floors) if f is not None]
    if not ends:
        return []
    return [max(abs((entry - f) - depth) for f in ends)]


_EXTRACTORS = {"envelope": _envelope, "hole": _hole, "pocket": _pocket}


def item_distance(item: Mapping[str, Any]) -> float | None:
    """The normalised distance of one check item (module doc), None when it is unknown."""
    extract = _EXTRACTORS.get(str(item.get("kind")))
    tolerance = item.get("tolerance") if isinstance(item.get("tolerance"), Mapping) else {}
    tol = _num(tolerance.get("linear_mm"))
    if extract is None or tol is None or tol <= 0:
        return None
    expected = item.get("expected") if isinstance(item.get("expected"), Mapping) else {}
    measured = item.get("measured") if isinstance(item.get("measured"), Mapping) else {}
    gaps = extract(expected, measured)
    if gaps is None:
        return None
    ks = [g / tol for g in gaps]
    out = [k for k in ks if k > 1.0]
    return round(sum(out), 6) if out else None


def requirement_distances(items: Iterable[Mapping[str, Any]]) -> dict[str, float | None]:
    """``{RQ-<requirement id>: distance}`` of every requirement with a failed or unevaluated item: the sum of its failed
    items' distances, None when any of them (or an unevaluated one) is None."""
    out: dict[str, float | None] = {}
    for item in items:
        if not isinstance(item, Mapping) or item.get("status") not in ("failed", "not_evaluated") or not item.get("requirement_id"):
            continue
        key = f"RQ-{item['requirement_id']}"
        d = item_distance(item) if item.get("status") == "failed" else None
        if key in out and out[key] is None:
            continue
        out[key] = None if d is None else round((out.get(key) or 0.0) + d, 6)
    return out


__all__ = ["KINDS", "VERSION", "item_distance", "requirement_distances"]
