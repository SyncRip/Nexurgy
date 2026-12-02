"""The API process's own CAD runtime profile: bare native OCP, cadquery-ocp-novtk 7.9.3.1.1 (OCCT 7.9.3).

Every build runs in a tool worker (``app/cad/ocp_build.py``, the race); requirement and surface checks, STEP import /
export, meshing, drawings, assemblies and history run in this process on plain OCP (``app/cad/occ``), so it must load
exactly the target profile and no high-level CAD library (no build123d, no CadQuery), by the same rule the tool
workers are probed with (``cad_engines/probe.profile_problems``, role ``api``): wheel and binding versions as separate
fields and the OCCT libraries actually present. A high-level library merely installed in the API environment is not a
problem; one loaded in the process is. :func:`require` runs before the application imports its routers (``app/main.py``)
and again at startup, and refuses to serve with any other stack (no fallback to another OCP); :func:`api_profile` is
the identity shown in ``GET /cad/tools``. :func:`require_worker` refuses to start the API (outside tests) and the
background worker without a healthy ``ocp`` tool worker.
"""

from __future__ import annotations

import functools
from typing import Any


class RuntimeProfileError(RuntimeError):
    """The process loaded a CAD stack other than the target profile."""


@functools.cache
def api_profile() -> dict[str, Any]:
    """This process's runtime identity (after importing OCP) and its ``problems`` (empty: on profile)."""
    import OCP  # noqa: F401  (the identity is read after the real import)

    from cad_engines import probe

    rt = probe.runtime("api")
    return {"profile": {"ocp_distribution": probe.OCP_DISTRIBUTION,
                        "ocp_binding": probe.OCP_BINDING, "occt": probe.OCCT},
            "runtime": {k: rt[k] for k in ("python", "platform", "ocp_version", "distributions", "ocp_providers",
                                           "occt_libraries", "loaded_modules")},
            "problems": probe.profile_problems("api", rt)}


def require_worker() -> None:
    """Raise :class:`RuntimeProfileError` unless the ``ocp`` tool worker probes healthy (``tool_registry.health``): every
    build, heal and diagnosis job runs on it, so a process without it serves nothing that models (design §9.4). The
    other tools may be missing: the race runs without them."""
    from .tool_registry import health

    ocp = health()["ocp"]
    if not ocp.available:
        raise RuntimeProfileError(f"the ocp CAD worker is not available ({(ocp.reason or {}).get('code')}): "
                                  f"{(ocp.reason or {}).get('detail')}")


def require() -> None:
    """Raise :class:`RuntimeProfileError` unless this process is on the target profile."""
    problems = api_profile()["problems"]
    if problems:
        raise RuntimeProfileError("the API's CAD runtime is not the target profile: " + "; ".join(problems))
