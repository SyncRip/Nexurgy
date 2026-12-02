"""Shared judging entry for the real-AI families AI01 / AI02 / AI03 (acceptance runbook section 11).

Each family's ``<family>/oracle.py`` writes its analytic truth as a ``Judge`` callback (sections, bores, material
columns, probes 0.1 mm off true boundaries, volume and bbox as cross-checks) and calls :func:`judge`. The measurement
primitives and the solid checks (one valid solid, one shell, no self-interference, no tolerance inflation, declared
unit) come from the round's independent oracle ``validation/unified-cad/oracle.py``, loaded by path. Neither file
imports ``app.*`` or ``cad_engines.*``; the truth is numbers written from the frozen request, never a built shape.

:func:`judge` grades the file in the frame the request states. Only when that fails, a diagnostic tries the 24
axis-aligned rotations with the bounding box moved onto the truth's: if one of them passes every item, the part is
right up to placement. That diagnostic never turns a failure into a pass (the request states the frame).
"""

from __future__ import annotations

import importlib.util
import itertools
from pathlib import Path

import numpy as np

_BASE_PATH = Path(__file__).resolve().parents[1] / "oracle.py"
_spec = importlib.util.spec_from_file_location("uc_base_oracle", _BASE_PATH)
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)

from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform  # noqa: E402
from OCP.gp import gp_Trsf  # noqa: E402
from OCP.TopAbs import TopAbs_SOLID  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402

VERSION = "nexurgy.uc-real-ai-oracle/ai01-03/1"


def _rotations() -> list[np.ndarray]:
    """The 24 proper axis-aligned rotations."""
    out = []
    for perm in itertools.permutations(range(3)):
        for signs in itertools.product((1, -1), repeat=3):
            m = np.zeros((3, 3))
            for row, (col, s) in enumerate(zip(perm, signs)):
                m[row, col] = s
            if round(np.linalg.det(m)) == 1:
                out.append(m)
    return out


def _bbox(shape) -> np.ndarray:
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    return np.array([*base._xyz(b.CornerMin()), *base._xyz(b.CornerMax())])


def _moved(solid, m: np.ndarray, t) -> object:
    tr = gp_Trsf()
    tr.SetValues(*m[0], t[0], *m[1], t[1], *m[2], t[2])
    return TopoDS.Solid_s(BRepBuilderAPI_Transform(solid, tr, True).Shape())


def placement_diagnostic(step_path, truth, lo, hi) -> dict | None:
    """Axis-aligned re-placement whose bbox equals the truth's and that passes every item, else the closest one."""
    try:
        shape, _ = base._read(Path(step_path))
    except Exception as e:  # noqa: BLE001 - an unreadable file has no placement to find
        return {"error": f"{type(e).__name__}: {e}"}
    solids = base._subshapes(shape, TopAbs_SOLID)
    if len(solids) != 1:
        return None
    solid, want = solids[0], np.array([*lo, *hi])
    best = None
    for m in _rotations():
        turned = _moved(solid, m, (0.0, 0.0, 0.0))
        bb = _bbox(turned)
        if np.abs((bb[3:] - bb[:3]) - (want[3:] - want[:3])).max() > base.LIN:
            continue
        t = want[:3] - bb[:3]
        placed = _moved(solid, m, t)
        items: list[dict] = []
        truth(base.Judge(placed, items))
        failed = [i["id"] for i in items if not i["ok"]]
        cand = {"rotation": m.astype(int).tolist(), "translate": [round(float(v), 6) for v in t],
                "items": len(items), "failed": failed, "ok_up_to_placement": not failed}
        if best is None or len(failed) < len(best["failed"]):
            best = cand
        if not failed:
            break
    return best or {"ok_up_to_placement": False, "note": "no axis-aligned rotation matches the bbox extents"}


def judge(fixture_id: str, truth, step_path, *, lo, hi, units: str = "mm") -> dict:
    """Grade one STEP file against ``truth`` in the request's frame (``ok`` only when every item passes)."""
    base.TRUTH.setdefault(fixture_id, {})["G0"] = truth
    out = base.check(fixture_id, "G0", step_path, units=units)
    out["oracle"] = VERSION
    out["base_oracle"] = base.VERSION
    out["failed_items"] = [i["id"] for i in out["items"] if not i["ok"]]
    out["n_items"] = len(out["items"])
    if not out["ok"]:
        out["placement_diagnostic"] = placement_diagnostic(step_path, truth, lo, hi)
    return out
