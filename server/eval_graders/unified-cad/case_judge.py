"""Shared judging layer of the imported-edits, seeded-wrong and smoke cases (one STEP, one solid, analytic truth).

It reuses only the measurement primitives of ``validation/unified-cad/oracle.py`` (STEP reading and the ``Judge``
probes: sections, rays, bores, normals), loaded by path as the real-AI oracles load it. The truth of every case lives
in that case's own ``oracle.py`` as numbers written from its request and its base description; no shape built by the
system under test, and no shape built by a case builder, is ever used as truth. Imports: OCP, numpy and scipy (through
``oracle.py``) and the standard library; never ``app``, ``cad_engines``, build123d or cadquery.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_BASE_PATH = Path(__file__).resolve().parent / "oracle.py"


def _load_base():
    if "uc_oracle_base" in sys.modules:
        return sys.modules["uc_oracle_base"]
    spec = importlib.util.spec_from_file_location("uc_oracle_base", _BASE_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["uc_oracle_base"] = mod
    spec.loader.exec_module(mod)
    return mod


base = _load_base()
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402

Judge, PI, PROBE, LIN, X, Y, Z = base.Judge, base.PI, base.PROBE, base.LIN, base.X, base.Y, base.Z
seg, arc, circle, rect, zplane = base.seg, base.arc, base.circle, base.rect, base.zplane
MEASUREMENT = base.VERSION


def check_single(path, truth, *, case: str, version: str, state: str | None = None) -> dict:
    """Judge one STEP file that must hold exactly one valid solid matching ``truth(j)``; ``ok`` only when every item
    passes. Returns ``{ok, case, state, oracle, items: [{id, what, measured, expected, tol, ok}], failed, solid}``."""
    items: list[dict] = []
    out = {"ok": False, "case": case, "state": state, "oracle": f"{version} (measurement: {MEASUREMENT})",
           "items": items, "failed": [], "solid": {}}
    try:
        shape, declared = base._read(Path(path))
    except Exception as e:  # noqa: BLE001 - OCCT raises its own types on corrupt data: an unreadable file is a rejection
        items.append(base._item("file.read", "one readable STEP model", f"{type(e).__name__}: {e}", "readable", None,
                                False))
        out["failed"] = ["file.read"]
        return out
    items.append(base._item("file.length_unit", "length unit the file declares (read as mm by OCCT)", declared, "mm",
                            None, declared == "mm"))
    solids = [TopoDS.Solid_s(s) for s in base._subshapes(shape, TopAbs_SOLID)]
    items.append(base._item("solid.count", "exactly one solid", len(solids), 1, None, len(solids) == 1))
    loose = len(base._subshapes(shape, TopAbs_FACE)) - sum(len(base._subshapes(s, TopAbs_FACE)) for s in solids)
    items.append(base._item("file.loose_geometry", "faces outside the solids", loose, 0, None, loose == 0))
    if len(solids) == 1:
        j = Judge(solids[0], items)
        s = j.summary
        j.add("solid.valid", "BRepCheck_Analyzer validity", s["valid"], True, None, s["valid"])
        j.add("solid.shells", "one closed shell (no sealed internal void)", s["shells"], 1, None, s["shells"] == 1)
        j.add("solid.self_interference", "no self-interference (BOP check)", s["self_interference"], False, None,
              s["self_interference"] is False)
        j.add("solid.tolerance", "largest vertex / edge / face tolerance (no healing inflation)", s["max_tolerance"],
              0.0, LIN, s["max_tolerance"] <= LIN)
        truth(j)
        out["solid"] = {k: base._clean(v) for k, v in s.items()}
    out["ok"] = all(i["ok"] for i in items)
    out["failed"] = [i["id"] for i in items if not i["ok"]]
    return out


def vertical_hole(j, hid: str, xy, r: float, z0: float, z1: float, zs) -> None:
    """A round through hole along Z from z0 to z1: bore fit at the stations, open column, rim probes at mid height."""
    base.through_hole(j, hid, xy, r, zs, z0, z1)
    base.rim_probes(j, hid, xy[0], xy[1], r, (z0 + z1) / 2)
