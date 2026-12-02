"""Read-only projections of a modeling record (records v3: ``op.result["engine"]`` / ``checks["engine"]``) for facts
its raw entries hold but do not say (task 11-11 WP09). Never re-judged, never written back; a field an older record
does not have is reported as not recorded, never inferred.

- :func:`routing` (AC30): why each tool did or did not build a round — the plan's feature tokens and, per tool left
  out as unsupported, the tokens it lacks — and the counts that must not be mixed: budget rounds (a race is one
  candidate round of the request's ``candidates`` budget) against tool candidates (each geometry a tool worker or a heal
  made) and tool jobs by kind, where a diagnose / inspect job (e.g. a SimpleCADAPI inspection) builds nothing. The OCCT
  each building tool ran on is listed: tools that agree on one OCCT are one implementation family, not independent
  certifications.
- :func:`export_protocol` (AC32): the protocol each STEP really has, by its header — each kept candidate's (a
  candidate, never a formal export) against the requested outputs, and the formal export check.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .engine_pipeline import MADE_BY, _occt

#: Attempt kinds that build geometry (a race member, a last good state); heal / diagnose / inspect do not build a design.
BUILD_KINDS = ("create", "edit")


def routing(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        return None
    ledger = record.get("ledger") or {}
    used, limits = ledger.get("used") or {}, ledger.get("limits") or {}
    attempts = [a for a in record.get("attempts") or [] if isinstance(a, dict)]
    races = []
    for r in record.get("races") or []:
        missing = r.get("unsupported")
        races.append({"n": r.get("n"), "round": r.get("round"), "members": r.get("members") or [],
                      "why": (r.get("why") or {}).get("code"), "needs": r.get("needs"),
                      "not_members": {t: {"code": code, "missing": (missing or {}).get(t) if missing is not None else None}
                                      for t, code in (r.get("not_members") or {}).items()},
                      "unsupported_recorded": missing is not None})
    kernels: dict[str, list[str]] = {}
    for a in attempts:
        rt = a.get("runtime") or {}
        if a.get("kind") in BUILD_KINDS and a.get("status") == "ok" and rt.get("ocp_version"):  # unrecorded: not counted
            tools = kernels.setdefault(_occt(rt), [])
            if a.get("tool") not in tools:
                tools.append(a.get("tool"))
    return {
        "schema": "engine_routing/1",
        "budget_rounds": {"used": used.get("candidates"), "limit": limits.get("candidates"), "races": len(races)},
        "tool_candidates": sum(1 for c in record.get("candidates") or [] if c.get("executor") in MADE_BY),
        "tool_jobs": {"used": used.get("tool_jobs"), "limit": limits.get("tool_jobs"),
                      "by_kind": dict(Counter(str(a.get("kind")) for a in attempts if a.get("pid") is not None))},
        "races": races,
        "diagnostics": [{"tool": a.get("tool"), "kind": a.get("kind"), "status": a.get("status"), "builds_design": False}
                        for a in attempts if a.get("kind") in ("diagnose", "inspect")],
        "occt": kernels,
        "independent_kernels": len(kernels),
        "agreement": "implementation consistency on a shared OCCT, not independent certification"
                     if len(kernels) == 1 and sum(len(t) for t in kernels.values()) > 1 else None,
    }


def export_protocol(record: dict[str, Any] | None, kept: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """``kept``: the request's candidate layer (``result_state.candidates``), each item labelled by its recorded
    header protocol (``unknown`` when not recorded)."""
    if not isinstance(record, dict):
        return None
    requested = [o.split(":", 1)[1] for o in (record.get("request") or {}).get("requested_outputs") or []
                 if str(o).startswith("step:")]
    candidates = [{"g": i.get("g"), "step_sha256": i.get("step_sha256"), "protocol": i.get("protocol") or "unknown",
                   "matches_request": (i["protocol"] in requested) if i.get("protocol") and requested else None,
                   "formal_export": False} for i in (kept or {}).get("items") or []]
    export = ((record.get("acceptance") or {}).get("checks") or {}).get("export") or {"status": "not_run"}
    outputs = {k: {"status": v.get("status"), "protocol": v.get("protocol"), "sha256": v.get("sha256")}
               for k, v in (export.get("outputs") or {}).items()}
    complete = (export.get("status") == "passed" and bool(outputs)
                and all(v["status"] == "passed" and f"step:{v['protocol']}" == k for k, v in outputs.items()))
    return {"schema": "engine_export/2", "requested": requested, "candidates": candidates,
            "formal_export": {"status": export.get("status"), "outputs": outputs}, "delivery_complete": complete}


__all__ = ["export_protocol", "routing"]
