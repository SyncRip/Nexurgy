"""Runtime identity and health of a CAD environment, read from inside that environment.

    python -I cad_engines/probe.py <tool>       # prints one JSON object; exit 0 only when healthy

Identity is what the process actually loaded (module files, distributions, OCCT shared libraries and their SHA-256),
not what a lock file promises. :func:`profile_problems` is the one target-profile rule, for the tool workers and for
the API process itself (``role`` ``api``, called by ``app/cad/runtime_profile.py``): exactly one distribution ships
the ``OCP`` namespace and it is the role's (``cadquery-ocp`` for CadQuery, ``cadquery-ocp-novtk`` otherwise) at
:data:`OCP_DISTRIBUTION`; the binding reports :data:`OCP_BINDING` (``OCP.__version__``, a different field from the
wheel version); every loaded OCCT library is :data:`OCCT`; the high-level library is the exact version, the bare
OCP worker environment has none installed, and the API process loads none (one installed in the API environment is
allowed as long as the process never imports it: the API is judged on ``loaded_modules``). SimpleCADAPI links its own OCCT statically into ``simplecadapi._cpp._native``, which the
shared-library check cannot see: ``simplecadapi_occt`` reports that engine's version (``simplecadapi._cpp.occt``)
and the SHA-256 of the loaded native module, and the version must be :data:`OCCT` too. Health adds a smoke test
(a box built by the route itself -> BREP -> read back by OCP) and the route module's ``CAPABILITIES`` (reported as
``capabilities``; ``app/cad/tool_registry.py`` schedules on it).
"""

from __future__ import annotations

import hashlib
import importlib.metadata as md
import importlib.util
import json
import os
import platform
import sys
from pathlib import Path

#: The target profile. Wheel and binding versions are separate fields: the wheel 7.9.3.1.1 reports 7.9.3.1.
OCP_DISTRIBUTION = "7.9.3.1.1"
OCP_BINDING = "7.9.3.1"
OCCT = "7.9.3"
#: role -> (high-level library, its exact version, the OCP distribution of that environment)
EXPECTED = {"build123d": ("build123d", "0.12.0", "cadquery-ocp-novtk"), "cadquery": ("cadquery", "2.8.0", "cadquery-ocp"),
            "ocp": (None, None, "cadquery-ocp-novtk"),
            "simplecadapi": ("simplecadapi", "2.2.7", "cadquery-ocp-novtk"),
            "api": (None, None, "cadquery-ocp-novtk")}  # the API process is bare OCP (package 4): loads no high-level library
HIGH_LEVEL = ("build123d", "cadquery", "simplecadapi")


def _ocp_providers() -> list[str]:
    found = []
    for dist in md.distributions():
        top = (dist.read_text("top_level.txt") or "").split()
        files = dist.files or []
        if "OCP" in top or any(str(f).startswith("OCP/") for f in files[:4000]):
            found.append(f"{dist.metadata['Name']}=={dist.version}")
    return sorted(set(found))


def _occt_libs() -> dict[str, str]:
    spec = importlib.util.find_spec("OCP")
    if not spec or not spec.origin:
        return {}
    root = Path(spec.origin).parent
    dirs = [root / ".dylibs", *root.parent.glob("cadquery_ocp*.libs"), root.parent / "OCP.libs"]
    libs = {}
    for d in dirs:
        for p in sorted(d.glob("libTKernel*")) + sorted(d.glob("libTKBO*")) + sorted(d.glob("libTKFillet*")):
            if p.is_file() and not p.is_symlink():
                libs[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return libs


def runtime(route: str) -> dict:
    """Identity of this process after the tool's modules were imported."""
    loaded = {m: getattr(sys.modules[m], "__file__", None) for m in ("OCP", *HIGH_LEVEL) if m in sys.modules}
    versions = {}
    for name in ("build123d", "cadquery", "simplecadapi", "cadquery-ocp", "cadquery-ocp-novtk", "cadquery-ocp-proxy",
                 "vtk"):
        try:
            versions[name] = md.version(name)
        except md.PackageNotFoundError:
            pass
    ocp = sys.modules.get("OCP")
    return {
        "tool": route, "pid": os.getpid(), "python": platform.python_version(), "executable": sys.executable,
        "platform": f"{sys.platform}-{platform.machine()}", "prefix": sys.prefix,
        "ocp_version": getattr(ocp, "__version__", None), "loaded_modules": loaded, "distributions": versions,
        "ocp_providers": _ocp_providers(), "occt_libraries": _occt_libs(),
        "installed_high_level": [m for m in HIGH_LEVEL if importlib.util.find_spec(m) is not None],
        "simplecadapi_occt": _simplecadapi_occt(),
    }


def _simplecadapi_occt() -> dict | None:
    """The OCCT inside SimpleCADAPI's loaded native engine (statically linked), or None when it is not loaded."""
    native = sys.modules.get("simplecadapi._cpp._native")
    if native is None:
        return None
    from simplecadapi._cpp import occt

    path = Path(native.__file__)
    return {"version": occt.__version__, "native": {path.name: hashlib.sha256(path.read_bytes()).hexdigest()}}


def profile_problems(role: str, rt: dict) -> list[str]:
    """Why the runtime ``rt`` (:func:`runtime`, after ``OCP`` and the role's library were imported) is not the target
    profile of ``role``; empty when it is. A worker role is judged on the high-level libraries installed in its
    environment, the API on those loaded in the process."""
    lib, want, dist = EXPECTED[role]
    problems = []
    if rt["ocp_providers"] != [f"{dist}=={OCP_DISTRIBUTION}"]:
        problems.append(f"OCP must come from exactly {dist}=={OCP_DISTRIBUTION}, found {rt['ocp_providers']}")
    if rt["ocp_version"] != OCP_BINDING:
        problems.append(f"OCP binding {rt['ocp_version']} loaded, the profile is {OCP_BINDING}")
    wrong = sorted(n for n in rt["occt_libraries"] if f".{OCCT}" not in n)
    if wrong or not rt["occt_libraries"]:
        problems.append(f"OCCT libraries must be {OCCT}, found {wrong or 'none'}")
    if lib and rt["distributions"].get(lib) != want:
        problems.append(f"{lib} {rt['distributions'].get(lib)} installed, {role} requires {want}")
    if lib == "simplecadapi" and (rt.get("simplecadapi_occt") or {}).get("version") != OCCT:
        problems.append(f"SimpleCADAPI's own OCCT must be {OCCT}, found {rt.get('simplecadapi_occt')}")
    if role == "api":  # the API process: what it loaded, not what its environment happens to contain
        loaded = [m for m in HIGH_LEVEL if m in rt["loaded_modules"]]
        if loaded:
            problems.append(f"the api process must not load {loaded}")
    else:
        extra = [m for m in rt["installed_high_level"] if m != lib]
        if extra:
            problems.append(f"the {role} environment must not contain {extra}")
    return problems


def health(route: str) -> dict:
    problems, caps = [], None
    if route not in EXPECTED or route == "api":
        return {"route": route, "healthy": False, "problems": [f"unknown tool {route!r}"]}
    lib = EXPECTED[route][0]
    try:
        if lib:
            __import__(lib)
        import OCP  # noqa: F401

        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from cad_engines import occ_io

        mod = importlib.import_module(f"cad_engines.route_{route}")
        box = mod.raw(mod.shape({"id": "smoke", "op": "box", "size": [1.0, 2.0, 3.0], "origin": [0.0, 0.0, 0.0]}, []))
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            arts = occ_io.write(box, Path(tmp), ["brep"])
            back = occ_io.measure(occ_io.read_brep(Path(tmp) / arts[0]["path"]))
        if abs(back["volume"] - 6.0) > 1e-9 or back["solids"] != 1:
            problems.append(f"smoke box read back as {back}")
        caps = mod.CAPABILITIES
        if not (isinstance(caps, dict) and all(isinstance(caps.get(k), list) for k in ("ops", "loops", "segments"))):
            problems.append(f"route_{route}.CAPABILITIES must list ops, loops and segments")
    except Exception as e:  # an import or smoke failure makes the route unavailable, with the reason
        problems.append(f"{type(e).__name__}: {e}")
    rt = runtime(route)
    problems += profile_problems(route, rt)
    return {"route": route, "healthy": not problems, "problems": problems, "runtime": rt, "capabilities": caps}


if __name__ == "__main__":
    report = health(sys.argv[1] if len(sys.argv) > 1 else "")
    print(json.dumps(report, sort_keys=True))
    sys.exit(0 if report["healthy"] else 1)
