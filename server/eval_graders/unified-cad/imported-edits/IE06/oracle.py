"""Oracle, imported-edits IE06: AI11's mounting-interface edit asked without coordinates. The two Ø11 through mounting
holes of the imported pillow block become through slots along X, width 11, end arcs R5.5, total length 22, each
centred on its old hole.

The base is a byte copy of ``real-ai/AI11/base.step`` and the requested result is AI11's: the truth is AI11's oracle
(``real-ai/AI11/oracle.py``, vendored), loaded by path and called unchanged, so both cases judge the same items by
construction. From the base (measured, not named in the request): mounting holes R5.5 at (+-45, 0), plate
[-60,60] x [-20,20] x [0,14]; from the request: slot width 11 = 2 * 5.5, total length 22, so the arc centres lie
(22 - 11) / 2 = 5.5 either side of the old centre, at x = +-39.5 and +-50.5. State ``base``: the frozen base; state
``out``: the slots (AI11 ``V_out = V_base - 2 * 121 * 14``).

``check(step_path, state="out") -> dict``; ``python oracle.py <step> [base|out]`` prints the verdict.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

CASE = "IE06"
VERSION = "nexurgy.uc-case-oracle.IE06/1"
TRUTH_ORACLE = Path(__file__).resolve().parents[2] / "real-ai/AI11/oracle.py"


def _ai11():
    name = "ie06_truth_ai11_oracle"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, TRUTH_ORACLE)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def check(step_path, state: str = "out") -> dict:
    r = _ai11().check(step_path, state)
    return {**r, "case": CASE, "state": state, "oracle": f"{VERSION} (truth: real-ai/AI11/oracle.py; {r.get('oracle')})",
            "failed": [i["id"] for i in r["items"] if not i["ok"]]}


if __name__ == "__main__":
    r = check(sys.argv[1], *sys.argv[2:3])
    print(json.dumps({"ok": r["ok"], "failed": [i for i in r["items"] if not i["ok"]]}, ensure_ascii=False, indent=1))
