"""Protocol 3 feature ops composed from a route's own primitives (R1 §2.8-2.12), written once for every route:
``hole`` and ``pattern`` on all four, ``shell`` on ``cadquery``, ``build123d`` and ``simplecadapi`` (the ``ocp`` route
has its own ``ocp/shell.py`` with per-face walls). OCP + stdlib only.

The kernel's rules (hole backoffs and pieces, the material-change checks, pattern copies, shell faces and checks,
failure codes) live only here; every piece of geometry and every boolean is built by the route's library, so its trace
names only that library's calls. The checks are measurements on raw OCP shapes (``query`` / ``ocp.commit``, shared
with the planner) and are not traced, as SELECT and ``expect`` are not.

A route that uses this module supplies, on its own body type::

    shape(o, api) -> Body | Made                            # one SHAPE op (hole pieces are cylinder / cone ops);
                                                            # read through ``ocp.made``, never as is
    raw(b) -> TopoDS_Shape
    boolean(a, mode, tools: list, api, checked=False) -> Body | Made   # ONE add / cut / common of ``a`` with all
                                                            # tools (raises on failure; a Made carries the OCCT
                                                            # history, ocp); ``checked``: every tool was checked
    moved(b, m, api) -> Body                                # a rigid 3x4 world matrix (pattern copies)
    hollow(b, faces: list[TopoDS_Face], t, api) -> Body     # inward thick solid without ``faces`` (raw faces of
                                                            # raw(b)); no faces: the closed hollow
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

from cad_engines import query
from cad_engines.ocp import Context, Made, commit, made
from cad_engines.protocol import MIN_VOLUME, PlanError, fail

#: Failure code of a shape op whose library call raised, and the ops whose tool must be one valid solid (kernel
#: tool-level checks; a revolve is only COMMITted).
TOOL_CODES = {"revolve": "revolve_failed", "sweep": "sweep_failed", "loft": "loft_failed"}
CHECKED = ("sweep", "loft")


def tool(o: dict, build: Callable[[], Any], raw: Callable[[Any], Any]) -> Any:
    """``build()`` of the shape op ``o`` with the kernel's failure codes: a raising sweep / loft / revolve call is
    its ``*_failed`` code, a sweep / loft that is not one valid solid above MIN_VOLUME too."""
    code = TOOL_CODES.get(o["op"])
    try:
        out = build()
    except PlanError:
        raise
    except Exception as exc:
        if code is None:
            raise
        raise fail(code, f"{o['op']} failed: {type(exc).__name__}: {exc}") from exc
    if o["op"] in CHECKED:
        commit.checked(raw(out), code, f"the {o['op']} does not give one valid solid")
    return out


def profile_face(build: Callable[[], Any], raw: Callable[[Any], Any]) -> Any:
    """``build()`` of a profile face as the kernel's sketch face accepts it (``_loops_face``): a raising wire / face
    call, an invalid face or one of area <= MIN_VOLUME is ``invalid_profile`` (a self-crossing outline, a hole loop
    touching the outline)."""
    try:
        face = build()
    except PlanError:
        raise
    except Exception as exc:
        raise fail("invalid_profile", f"the profile does not form one valid region ({type(exc).__name__}: {exc})") from exc
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(raw(face), props)
    if not BRepCheck_Analyzer(raw(face)).IsValid() or props.Mass() <= MIN_VOLUME:
        raise fail("invalid_profile", "the profile is not one valid region (self-crossing or touching loops)")
    return face


def _unit(v) -> tuple[float, ...]:
    n = math.sqrt(sum(float(c) * float(c) for c in v))
    return tuple(float(c) / n for c in v)


def backoff(h: dict, body: Any, entry: dict) -> float:
    """How far before ``entry.at`` the tool starts (kernel ``_mouth_backoff``): ``h.backoff``, or for a flush hole also
    the height the entry face rises over the widest radius, r_max * tan(angle between axis and face normal)."""
    if not h["flush"]:
        return float(h["backoff"])
    n, d = _unit(query.entry_normal(body, entry["at"]).Coord()), _unit(entry["dir"])
    c = abs(sum(a * b for a, b in zip(n, d)))
    if c < 0.05:
        raise fail("invalid_hole", "the hole axis is almost parallel to its entry face (more than 87° off the face "
                                   "normal); check 'at' and 'direction'", {"at": entry["at"], "cos": round(c, 6)})
    r_max = max(h["r"], (h.get("counterbore") or {}).get("r", 0.0), (h.get("countersink") or {}).get("r", 0.0))
    return float(h["backoff"]) + r_max * math.sqrt(max(0.0, 1.0 - c * c)) / c


def hole_pieces(h: dict, entry: dict, b: float) -> list[dict]:
    """The SHAPE ops of one hole entry (kernel ``_hole_pieces``): bore, counterbore, countersink cone + mouth."""
    at, d, length = [float(c) for c in entry["at"]], _unit(entry["dir"]), float(entry["length"])
    axis = {"origin": [p - b * q for p, q in zip(at, d)], "dir": list(d)}
    out = [{"op": "cylinder", "axis": axis, "r": h["r"], "length": length + b}]
    if h.get("counterbore"):
        out.append({"op": "cylinder", "axis": axis, "r": h["counterbore"]["r"], "length": h["counterbore"]["depth"] + b})
    if h.get("countersink"):
        cs = h["countersink"]
        out.append({"op": "cone", "axis": {"origin": at, "dir": list(d)}, "r1": cs["r"], "r2": h["r"], "length": cs["h"]})
        if b > 0:
            out.append({"op": "cylinder", "axis": axis, "r": cs["r"], "length": b})
    return out


def _hits(state, entry: dict, pieces_raw: list, body: Any) -> bool:
    """An entry removes material (kernel): one of 8 axis probes inside the body, else the exact common volume."""
    at, d, length = entry["at"], _unit(entry["dir"]), float(entry["length"])
    probes = ([a + c * length * (k + 0.5) / 8.0 for a, c in zip(at, d)] for k in range(8))
    return any(state(p) > 0 for p in probes) or query.removes(body, pieces_raw)


def hole(route, o: dict, body: Any, ctx: Context, api: list[str]) -> Made:
    """``hole``: per entry its backoff and pieces; every entry must remove material from the body before the op, else
    ``hole_missed`` (details as the kernel's: 0-based ``missed_instances``, ``missed_positions``, ``instances``); then
    ONE cut of all pieces (``hole_failed`` when it raises). run.Build CLEANs and COMMITs."""
    shape, entries = route.raw(body), o["entries"]
    backoffs = [backoff(o, shape, e) for e in entries]
    pieces = [[made(route.shape(p, api)).shape for p in hole_pieces(o, e, b)] for e, b in zip(entries, backoffs)]
    state = query.point_state(shape)
    missed = [i for i, (e, ps) in enumerate(zip(entries, pieces)) if not _hits(state, e, [route.raw(p) for p in ps], shape)]
    if missed:
        at = [entries[i]["at"] for i in missed]
        raise fail("hole_missed", f"{len(missed)} of {len(entries)} hole instances remove no material: {at[:8]}; check "
                                  "'at' (entry point on the surface) and 'direction'",
                   {"missed_instances": missed, "missed_positions": at, "instances": len(entries)})
    flat = [p for ps in pieces for p in ps]
    out = _boolean(route, body, "cut", flat, api, "hole_failed")
    kept = commit.keep_solids(route.raw(out.shape))  # none: COMMIT's empty_result
    if kept is not None and commit.volume(kept) >= commit.volume(shape) - 1e-7:
        raise fail("hole_missed", "the hole removes no material; check 'at' and 'direction'")
    return Made(out.shape, out.history, boolean=True, tools=[route.raw(p) for p in flat], extra={"backoffs": backoffs})


def pattern(route, o: dict, body: Any, ctx: Context, api: list[str]) -> Made:
    """``pattern``: the base pieces (shape ops, or a hole's pieces with the backoffs ``backoffs_of`` measured, else
    measured on this body), each copy moved rigidly; every copy must change the body before the op (cut: remove,
    add: add material), else ``pattern_instance_missed`` (1-based copy numbers; instance 0 is the target); then ONE
    fuse / cut of all pieces (``pattern_failed`` when it raises). Its trace entry names the ``instances`` it executed
    (the copies it made + the target): the only record a native pattern ran."""
    shape, base = route.raw(body), o["base"]
    if isinstance(base, dict):
        h, ref = base["hole"], base.get("backoffs_of")
        b = ctx.backoffs.get(ref) if ref is not None else [backoff(h, shape, e) for e in h["entries"]]
        if b is None or len(b) != len(h["entries"]):
            raise PlanError("invalid_request", f"backoffs_of {ref}: no hole op before this one measured "
                                               f"{len(h['entries'])} entries")
        pieces = [made(route.shape(p, api)).shape for e, be in zip(h["entries"], b) for p in hole_pieces(h, e, be)]
    else:
        pieces = [made(route.shape(p, api)).shape for p in base]
    copies = [[route.moved(p, m, api) for p in pieces] for m in o["copies"]]
    check = query.removes if o["mode"] == "cut" else query.adds
    missed = [k for k, cp in enumerate(copies, 1) if not check(shape, [route.raw(p) for p in cp])]
    if missed:
        raise fail("pattern_instance_missed", f"{len(missed)} of {len(copies)} pattern copies change nothing (instances "
                                              f"{missed[:12]}; instance 0 is the target itself): check direction, "
                                              "spacing / axis and count",
                   {"missed_instances": missed, "instances": len(copies) + 1})
    flat = [p for cp in copies for p in cp]
    out = _boolean(route, body, o["mode"], flat, api, "pattern_failed")
    return Made(out.shape, out.history, boolean=True, tools=[route.raw(p) for p in flat],
                extra={"instances": len(copies) + 1})


def shell(route, o: dict, body: Any, ctx: Context, api: list[str]) -> Made:
    """``shell`` (kernel ``shell``): the open faces of each direction (``query.outermost_planar``: none is
    ``no_faces_selected``), the route's inward thick solid; not one valid solid with less volume -> ``shell_failed``.
    Per-face ``walls`` are ``unsupported`` (no library route exposes BRepOffset_MakeOffset.SetOffsetOnFace). A
    closed shell is a boolean (CLEANed), an open one is not."""
    if o.get("walls"):
        raise PlanError("unsupported", "per-face wall thickness (shell walls) is not built by this tool's library")
    shape = route.raw(body)
    n = len(commit.solids(shape))
    if n != 1:
        raise fail("shell_failed", f"a shell needs one solid; the part has {n}")
    faces = [f for i, d in enumerate(o.get("open") or []) for f in query.outermost_planar(shape, d, f"open[{i}]")]
    t, before = float(o["thickness"]), commit.volume(shape)
    try:
        result = route.hollow(body, faces, t, api)
    except PlanError:
        raise
    except Exception as exc:
        raise fail("shell_failed", f"shell of {t:g} mm failed; try a thinner wall, fewer open faces or move fillets "
                                   f"after the shell ({type(exc).__name__}: {exc})") from exc
    out = commit.keep_solids(route.raw(result))
    if out is None or commit.volume(out) >= before - 1e-7 or not commit.valid(out):
        raise fail("shell_failed", f"shell of {t:g} mm gave no valid hollow solid (wall thicker than the part?)")
    return Made(result, boolean=not faces, extra={"opened": len(faces)})


def _boolean(route, body: Any, mode: str, tools: list, api: list[str], code: str) -> Made:
    try:
        out = route.boolean(body, mode, tools, api, checked=True)
    except PlanError:
        raise
    except Exception as exc:
        raise fail(code, f"{mode} of {len(tools)} tool pieces failed: {type(exc).__name__}: {exc}") from exc
    return made(out, boolean=True)


FEATURES = {"hole": hole, "pattern": pattern, "shell": shell}


def feature(route, o: dict, body: Any, ctx: Context, api: list[str]) -> Made:
    """The route contract's ``feature`` for a library route (``route`` = its module)."""
    return FEATURES[o["op"]](route, o, body, ctx, api)
