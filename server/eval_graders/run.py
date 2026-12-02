"""Run one benchmark oracle on one STEP file and print one JSON line (E3 design §5.3).

Started by ``app/evaluation/graders.py`` as ``python -I -B run.py '<json>'``: under ``-I`` neither the working directory
nor this script's directory is on ``sys.path``, so the ``app`` package can never be imported; this file imports the
standard library only. The JSON argument is ``{"oracle": <path under root>, "func": <name>, "args": [...],
"kwargs": {...}, "step": <path>, "root": <dir, optional>}``; the string ``"$STEP"`` in ``args`` or ``kwargs`` is replaced
by ``step``. The oracle module is loaded by file path (it inserts its own parent folders, as in its source tree).

Output on stdout, one line: ``{"ok": true | false | null, "items_total": n, "items_failed": [ids], "version": str}``,
exit 0. Anything else (a refused import, a path outside the root, a crash of the oracle, a result without ``ok``) prints
``{"error": ...}`` and exits 2: no grade. Whatever the oracle prints itself goes to stderr.
"""

from __future__ import annotations

import contextlib
import importlib.abc
import importlib.util
import json
import sys
from pathlib import Path

REFUSED = frozenset({"app", "cad_engines", "build123d", "cadquery"})
ROOT = Path(__file__).resolve().parent


class _Refuse(importlib.abc.MetaPathFinder):
    """No grader may import the product or a CAD modelling library: the truth is analytic, never a product build."""

    def find_spec(self, fullname, path=None, target=None):  # noqa: ANN001 - importlib protocol
        if fullname.split(".")[0] in REFUSED:
            raise ImportError(f"a grader may not import {fullname!r}")
        return None


def _fail(message: str) -> None:
    print(json.dumps({"error": message[:2000]}), flush=True)
    sys.exit(2)


def _subst(value, step: str):  # noqa: ANN001, ANN202 - JSON values
    if value == "$STEP":
        return step
    if isinstance(value, list):
        return [_subst(v, step) for v in value]
    if isinstance(value, dict):
        return {k: _subst(v, step) for k, v in value.items()}
    return value


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        _fail("usage: run.py '<json>'")
    try:
        call = json.loads(argv[1])
        root = Path(call.get("root") or ROOT).resolve()
        oracle = (root / call["oracle"]).resolve()
        func, step = call.get("func", "check"), str(Path(call["step"]).resolve())
    except (ValueError, KeyError, TypeError) as exc:
        _fail(f"bad call: {type(exc).__name__}: {exc}")
    if root not in oracle.parents or oracle.suffix != ".py" or not oracle.is_file():
        _fail(f"the oracle must be a .py file under {root}")
    sys.meta_path.insert(0, _Refuse())
    real_stdout = sys.stdout
    try:
        with contextlib.redirect_stdout(sys.stderr):
            spec = importlib.util.spec_from_file_location(f"eval_oracle_{oracle.parent.name}", oracle)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module  # dataclasses and pickling look the module up by name
            spec.loader.exec_module(module)
            result = getattr(module, func)(*_subst(call.get("args") or ["$STEP"], step),
                                           **_subst(call.get("kwargs") or {}, step))
    except BaseException as exc:  # noqa: BLE001 - any failure of the oracle is "no grade", never a verdict
        _fail(f"{type(exc).__name__}: {exc}")
    if not isinstance(result, dict) or "ok" not in result or result["ok"] not in (True, False, None):
        _fail("the oracle returned no ok")
    items = [i for i in result.get("items") or [] if isinstance(i, dict)]
    version = result.get("oracle") or getattr(module, "VERSION", None) or oracle.relative_to(root).as_posix()
    real_stdout.write(json.dumps({"ok": result["ok"], "items_total": len(items),
                                  "items_failed": [str(i.get("id")) for i in items if i.get("ok") is False][:50],
                                  "version": str(version)}) + "\n")
    real_stdout.flush()


if __name__ == "__main__":
    main(sys.argv)
