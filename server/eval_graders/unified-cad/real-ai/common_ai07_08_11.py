"""Shared measuring layer for the independent oracles of real-AI families AI07 / AI08 / AI11 (runbook section 11).

It reuses only the *measurement* primitives of ``validation/unified-cad/oracle.py`` (STEP reading, the ``Judge``
probes: sections, rays, bores, normals) on OCP 7.9; the truth of every family lives in that family's ``oracle.py``
as analytic numbers written from its frozen request. Nothing here imports ``app.*`` or ``cad_engines.*`` and no
shape built by the system under test is ever used as truth.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

_BASE_PATH = Path(__file__).resolve().parents[1] / "oracle.py"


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
VERSION = "nexurgy.uc-real-ai-oracle/1 (measurement: " + base.VERSION + ")"


def read_solids(path) -> tuple[list, str, list[dict]]:
    """All solids of one STEP file, its declared length unit and the read items (a file that cannot be read fails)."""
    items: list[dict] = []
    try:
        shape, declared = base._read(Path(path))
    except Exception as e:  # OCCT raises its own exception types on corrupt data
        items.append(base._item("file.read", "one readable STEP model", f"{type(e).__name__}: {e}", "readable", None,
                                False))
        return [], "", items
    solids = [TopoDS.Solid_s(s) for s in base._subshapes(shape, TopAbs_SOLID)]
    loose = len(base._subshapes(shape, TopAbs_FACE)) - sum(len(base._subshapes(s, TopAbs_FACE)) for s in solids)
    items.append(base._item("file.loose_geometry", "faces outside the solids", loose, 0, None, loose == 0))
    return solids, declared, items


def judge_solid(solid, truth, items: list[dict]) -> dict:
    """Generic solid items (runbook section 1) then the family's analytic truth; returns the summary."""
    j = Judge(solid, items)
    s = j.summary
    j.add("solid.valid", "BRepCheck_Analyzer validity", s["valid"], True, None, s["valid"])
    j.add("solid.shells", "one closed shell (no sealed internal void)", s["shells"], 1, None, s["shells"] == 1)
    j.add("solid.self_interference", "no self-interference (BOP check)", s["self_interference"], False, None,
          s["self_interference"] is False)
    j.add("solid.tolerance", "largest vertex / edge / face tolerance (no healing inflation)", s["max_tolerance"], 0.0,
          LIN, s["max_tolerance"] <= LIN)
    truth(j)
    return {k: base._clean(v) for k, v in s.items()}


def check_single(path, truth, *, family: str, units: str = "mm") -> dict:
    """One STEP that must hold exactly one solid judged by ``truth``; ``ok`` only when every item passes."""
    solids, declared, items = read_solids(path)
    out = {"ok": False, "family": family, "oracle": VERSION, "units": units, "items": items, "solid": {}}
    if not declared and not solids:
        return out
    items.append(base._item("file.length_unit", "length unit the file declares (read as mm by OCCT)", declared, units,
                            None, declared == units))
    items.append(base._item("solid.count", "exactly one solid", len(solids), 1, None, len(solids) == 1))
    if len(solids) == 1:
        out["solid"] = judge_solid(solids[0], truth, items)
    out["ok"] = all(i["ok"] for i in items)
    return out


def failed_items(result: dict) -> list[dict]:
    return [i for i in result.get("items", []) if not i["ok"]]


def circle_pts(c, r: float, n: int = 8, z: float = 0.0, start: float = 0.0):
    return [(c[0] + r * math.cos(start + 2 * PI * k / n), c[1] + r * math.sin(start + 2 * PI * k / n), z)
            for k in range(n)]
