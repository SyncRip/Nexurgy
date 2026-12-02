"""Exact handed copies of a part's frozen requirements across a principal plane of its own frame.

A mirror ``M`` negates one local coordinate: ``YZ`` → X, ``ZX`` → Y, ``XY`` → Z (the plane passes through the
definition origin). It is not a rigid transform, so a handed part is its own definition; this module derives that
definition's requirements from the source's by sign changes (one sum for an envelope corner), never rotations:

- points and directions (envelope corner, hole entries / direction, workplane origin / normal / x_dir, axes) map by ``M``;
- an envelope keeps its size and gets ``min = -(min + size)`` on the mirrored axis;
- a workplane frame ``(x, y = z × x, z)`` maps to ``(Mx, −My, Mz)`` because ``M`` reverses handedness, so its plane
  coordinates map ``(u, v) → (u, −v)``. A plane without ``x_dir`` keeps the dominant-axis default; when that default is
  ``−Mx`` the frame is ``(−Mx, My, Mz)`` and ``(u, v) → (−u, v)`` instead, so ``x_dir`` stays unset;
- reflected outlines keep their vertex order and every arc flips ``ccw``. Loop orientation carries no meaning in the
  kernel or checker (faces are built orientation-free). Mirroring twice gives back the same JSON, except that an
  XY pocket comes back as its cut and a partial revolve's implicit start may come back explicit (same geometry);
- band / pocket contours are world XY: reflected for ``YZ`` / ``ZX``; ``XY`` reverses a band's Z range. A pocket only
  opens downward, so under ``XY`` it becomes the identical ``cut`` (entry plane ``z = −entry_z``, normal −Z);
- a sweep's section ``u`` (left of travel) flips, its ``v`` (path-plane normal) follows the mirrored normal;
- a loft mirrors every section's (and station's) plane and outline like a prism's (same order, same ``ruled`` and
  ``pairing``: every section flips its sense alike); curve control points map like vertices;
- a revolve turns about ``−M·axis`` with section ``(u, v) → (−u, v)`` and ``ref_dir → M·ref_dir``: the angle keeps its
  sense and ``v`` stays radial; a partial revolve gets an explicit ``ref_dir`` when the mirrored default would differ;
- a space sweep (surface S1) maps its path points and control points by ``M`` (knots unchanged) and ``x_dir → M·x_dir``:
  both frame laws commute with ``M`` (parallel transport and the projection use dot products only), so the u axis is
  ``M·x``; the section frame ``(x, y = z × x, z)`` becomes ``(Mx, −My, Mz)``, so the section maps ``(u, v) → (u, −v)``,
  and a turn by ``a`` about ``z`` (``x cos a + (z × x) sin a``) becomes one by ``−a``: ``twist → −twist``;
- a wall maps its ``open`` and ``faces`` planes like workplanes; its ``body`` keeps its id (the body maps in place);
- lettering would read backwards: ``text`` is refused, never approximated; a coil (not offered to authors) has no
  mirror here.

Pure: no database, no kernel.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from .requirements import RequirementList, parse_requirements
from .sketch import Frame, dot3

MirrorPlane = Literal["YZ", "ZX", "XY"]
MIRROR_AXIS: dict[str, int] = {"YZ": 0, "ZX": 1, "XY": 2}


class MirrorUnsupported(ValueError):
    """A requirement no exact mirrored requirement can express."""

    def __init__(self, requirement: str, kind: str, reason: str):
        super().__init__(f"{requirement} ({kind}): {reason}")
        self.requirement, self.kind, self.reason = requirement, kind, reason


def _neg(value: float) -> float:
    return -value if value else 0.0  # never writes -0.0 into canonical JSON


def mirror_vector(value: Sequence[float], plane: str) -> list[float]:
    """A point or direction mirrored by ``M`` (the same map for both)."""
    axis = MIRROR_AXIS[plane]
    return [_neg(float(c)) if i == axis else float(c) for i, c in enumerate(value)]


def _flip2(point: Sequence[float], axis: int) -> list[float]:
    return [_neg(float(c)) if i == axis else float(c) for i, c in enumerate(point)]


def _segments(segments: Sequence[dict[str, Any]], axis: int) -> list[dict[str, Any]]:
    out = []
    for segment in segments:
        flipped = {**segment, "to": _flip2(segment["to"], axis)}
        if segment["kind"] == "arc":
            flipped.update(center=_flip2(segment["center"], axis), ccw=not segment.get("ccw", True))
        elif segment["kind"] in ("bezier", "bspline"):  # a curve maps through its control points (knots unchanged)
            flipped["ctrl"] = [_flip2(p, axis) for p in segment["ctrl"]]
        out.append(flipped)
    return out


def _loop(loop: dict[str, Any], axis: int) -> dict[str, Any]:
    """A sketch loop or sweep path: start + line / arc segments."""
    return {**loop, "start": _flip2(loop["start"], axis), "segments": _segments(loop["segments"], axis)}


def _space_path(path: dict[str, Any], mirror: str) -> dict[str, Any]:
    """A 3D path: every point and control point by ``M`` (2D sketch curves map the same way, :func:`_segments`)."""
    return {**path, "start": mirror_vector(path["start"], mirror), "segments": [
        {**s, "to": mirror_vector(s["to"], mirror), **({"ctrl": [mirror_vector(p, mirror) for p in s["ctrl"]]} if "ctrl" in s else {})}
        for s in path["segments"]]}


def _contour(contour: dict[str, Any], axis: int) -> dict[str, Any]:
    kind = contour["kind"]
    if kind in ("rect", "circle"):
        return {**contour, "center": _flip2(contour["center"], axis)}
    if kind == "polygon":
        return {**contour, "points": [_flip2(p, axis) for p in contour["points"]]}
    return {**_loop(contour, axis), "holes": [_loop(h, axis) for h in contour.get("holes") or []]}


def _plane(plane: dict[str, Any], mirror: str) -> tuple[dict[str, Any], int]:
    """The mirrored workplane and the plane coordinate (0 = u, 1 = v) the mirror negates."""
    out = {**plane, "origin": mirror_vector(plane["origin"], mirror), "normal": mirror_vector(plane["normal"], mirror)}
    if plane.get("x_dir") is not None:
        return {**out, "x_dir": mirror_vector(plane["x_dir"], mirror)}, 1
    # The dominant-axis default only sees |normal|: the mirrored default is exactly +M·x or −M·x.
    mx = mirror_vector(Frame.make(plane["origin"], plane["normal"]).x, mirror)
    return out, 1 if dot3(Frame.make(out["origin"], out["normal"]).x, mx) > 0 else 0


def _pocket_as_cut(req: dict[str, Any]) -> dict[str, Any]:
    """The Z-mirrored pocket opens upward: the identical cut entering at z = −entry_z against normal −Z.

    That plane's default frame is (X, −Y, −Z), so the world contour maps (x, y) → (u, v) = (x, −y).
    """
    names = {"contour": "outline", "entry_z": "plane"}
    common = {k: req[k] for k in ("id", "label", "evidence", "derivation", "assumed") if k in req}
    return {**common, "derived": [names.get(n, n) for n in req.get("derived") or []], "kind": "cut",
            "plane": {"origin": [0.0, 0.0, _neg(float(req["entry_z"]))], "normal": [0.0, 0.0, -1.0], "x_dir": None},
            "outline": _contour(req["contour"], 1), "through": req["through"], "depth": req.get("depth")}


def _mirror_one(req: dict[str, Any], mirror: str) -> dict[str, Any]:
    axis, kind = MIRROR_AXIS[mirror], req["kind"]
    if kind == "envelope":
        low, size = req.get("min"), req["size"]
        if low is None:
            return dict(req)
        if size[axis] is None:
            raise MirrorUnsupported(str(req["id"]), kind, "a pinned envelope needs its size on the mirrored axis")
        moved = [_neg(float(low[i]) + float(size[i])) if i == axis else float(low[i]) for i in range(3)]
        return {**req, "min": moved}
    if kind == "hole":
        return {**req, "entries": [mirror_vector(p, mirror) for p in req["entries"]],
                "direction": mirror_vector(req["direction"], mirror)}
    if kind == "band":
        if axis == 2:
            return {**req, "z0": _neg(float(req["z1"])), "z1": _neg(float(req["z0"]))}
        return {**req, "outer": _contour(req["outer"], axis), "voids": [_contour(v, axis) for v in req.get("voids") or []]}
    if kind == "pocket":
        return _pocket_as_cut(req) if axis == 2 else {**req, "contour": _contour(req["contour"], axis)}
    if kind in ("prism", "cut"):
        plane, flip = _plane(req["plane"], mirror)
        out = {**req, "plane": plane, "outline": _contour(req["outline"], flip)}
        if kind == "prism":
            out["voids"] = [_contour(v, flip) for v in req.get("voids") or []]
        return out
    if kind == "loft":
        out = dict(req)
        for key in ("sections", "stations"):  # stations (surface sf-s1) map like sections
            if key in req:
                rows = []
                for section in req[key]:
                    plane, flip = _plane(section["plane"], mirror)
                    rows.append({**section, "plane": plane, "outline": _contour(section["outline"], flip)})
                out[key] = rows
        return out
    if kind == "sweep":
        plane, flip = _plane(req["plane"], mirror)
        # Left of travel is normal × tangent: it maps to −M·left whichever path coordinate flips.
        return {**req, "plane": plane, "path": _loop(req["path"], flip), "section": _contour(req["section"], 0)}
    if kind == "space_sweep":
        return {**req, "path": _space_path(req["path"], mirror), "x_dir": mirror_vector(req["x_dir"], mirror),
                "twist": _neg(float(req["twist"])), "section": _contour(req["section"], 1)}
    if kind == "wall":
        return {**req, "open": [_plane(p, mirror)[0] for p in req["open"]],
                "faces": [{**f, "plane": _plane(f["plane"], mirror)[0]} for f in req["faces"]]}
    if kind == "revolve":
        axis_dir = [_neg(c) for c in mirror_vector(req["axis"], mirror)]
        out = {**req, "axis_origin": mirror_vector(req["axis_origin"], mirror), "axis": axis_dir,
               "section": _contour(req["section"], 0)}
        if req.get("ref_dir") is not None:
            out["ref_dir"] = mirror_vector(req["ref_dir"], mirror)
        elif float(req.get("angle", 360.0)) < 360.0:
            # A partial revolve's start direction is M·default; keep it unset only when that is the new default.
            ref = mirror_vector(Frame.make(req["axis_origin"], req["axis"]).x, mirror)
            if dot3(Frame.make(out["axis_origin"], axis_dir).x, ref) < 1 - 1e-12:
                out["ref_dir"] = ref
        return out
    if kind == "note":
        return dict(req)
    raise MirrorUnsupported(str(req.get("id")), kind, "mirrored lettering would read backwards; model a separate "
                            "definition with its own text instead of mirror_of" if kind == "text" else "no exact mirror")


def mirror_requirements(requirements: Sequence[Any], plane: str, *, evidence_owner: str | None = None) -> list[Any]:
    """Validated requirements of the handed copy; ``evidence_owner`` re-points design-plan citations to it."""
    if plane not in MIRROR_AXIS:
        raise ValueError(f"unknown mirror plane {plane!r}; use YZ, ZX or XY")
    dumped = RequirementList.dump_python(parse_requirements(requirements), mode="json")
    out = []
    for req in dumped:
        mirrored = _mirror_one(req, plane)
        if evidence_owner is not None:
            mirrored["evidence"] = [{**e, "ref": f"{evidence_owner}/{req['id']}"} if e.get("source") == "design_plan" else e
                                    for e in mirrored.get("evidence") or []]
        out.append(mirrored)
    return parse_requirements(out)


MIRROR_HOW = "mirror of if."


def mirror_interface(interface: dict[str, Any], plane: str, *, owner: str, key: str) -> dict[str, Any]:
    """The source interface (``at``, ``dir``, ``points`` in its owner's frame) on the handed copy ``owner``.

    The kind is unchanged; ``status``/``how`` mark it as derived so a later normalization re-derives it.
    """
    out = {**interface, "key": key, "owner": owner, "status": "derived",
           "how": f"{MIRROR_HOW}{interface['key']} across {plane}"}
    for name in ("at", "dir"):
        if interface.get(name) is not None:
            out[name] = mirror_vector(interface[name], plane)
    out["points"] = [mirror_vector(p, plane) for p in interface.get("points") or []]
    return out


def is_mirror_interface(interface: dict[str, Any], definitions: Sequence[dict[str, Any]]) -> bool:
    """Whether an interface was derived by :func:`mirror_interface` for a definition that still mirrors."""
    mirrored = {d["key"] for d in definitions if d.get("mirror_of")}
    return (interface.get("owner") in mirrored and interface.get("status") == "derived"
            and str(interface.get("how") or "").startswith(MIRROR_HOW))
