"""ParameterLedger: where every value of a request's frozen requirements comes from (unified CAD modeling, D04).

The requirement list already carries the provenance (``app/cad/requirements.py``): ``evidence`` cites the request,
an answer, a drawing entity, the source model or a template; ``derived`` names the fields computed from cited numbers
with the ``derivation``; ``assumed`` names the fields no source states. :func:`ledger` reads that, never re-guesses it:

- ``explicit``: stated by the request, an answer, the drawing, the source model or the design plan;
- ``derived``: computed from cited numbers (``basis`` = the derivation);
- ``default``: taken from a template the reply uses (its table sizes), no other evidence;
- ``suggested_accepted``: accepted from the prompt enhancer, not stated by the person (task 11-05-prompt-enhancer;
  :class:`Accepted`). Decided per field from the citations that give its value (those sharing a number with it; all of
  the requirement's when none does): each quotes the request — a design plan citation through the request quote the
  plan grounds that field in — inside a sentence the enhancer suggested and the person sent unchanged, and no quote is
  in the person's own words (their text without those sentences). A sentence they edited is theirs, and so is a value
  they wrote that the enhancer repeats (``explicit``);
- ``assumed``: chosen without a source (``basis`` = the request's matching assumption lines when any).

A field that is assumed and also cited stays ``assumed`` (the gate's rule: a cited number does not make a choice a
fact). The ledger is part of the modeling record; a later explicit value is a new frozen requirement list and so a
new ledger, the earlier one stays with its revision. After the final check (:func:`with_measured`, RC04-A07) each
adopted value is joined with what the check measured on the saved STEP: ``unit``, ``measured`` and ``measure``
(``consistent`` / ``mismatch`` / ``not_measured``).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: Requirement fields that are identity or provenance, not parameters.
META = frozenset({"id", "kind", "label", "evidence", "derived", "derivation", "assumed"})
EXPLICIT_SOURCES = frozenset({"request", "clarification", "drawing_dimension", "drawing_text", "source_geometry",
                              "design_plan"})


@dataclass(frozen=True)
class Accepted:
    """The prompt enhancer's suggestions a request carries: ``sentences`` the person sent unchanged, ``own`` their own
    words without them, both squashed, and ``plan``: the request quotes a design plan grounds its requirement fields in
    (``{"D-01/R1": {"size": [quote, …]}}``, from its hard constraints)."""

    sentences: tuple[str, ...]
    own: str
    plan: Mapping[str, Mapping[str, Sequence[str]]] = field(default_factory=dict)


def accepted(sentences: Iterable[str], texts: Iterable[str], plan: Mapping[str, Any] | None = None) -> Accepted | None:
    """The :class:`Accepted` of a request: its frozen ``suggested`` sentences, the person's ``texts`` (they hold those
    sentences) and the content of the design plan it runs (or None). None when nothing was accepted."""
    said = tuple(dict.fromkeys(s for s in map(_squash, sentences) if s))
    if not said:
        return None
    own = "\n".join(_squash(t) for t in texts)
    for s in said:
        own = own.replace(s, "\n")
    return Accepted(said, own, plan_quotes(plan or {}))


def plan_quotes(plan: Mapping[str, Any]) -> dict[str, dict[str, list[str]]]:
    """``{"<definition>/<requirement id>": {field: [request quote, …]}}`` of a design plan's hard constraints
    (``field_path`` = ``["part_requirements", definition, index, field, …]``, ``source_quote``)."""
    out: dict[str, dict[str, list[str]]] = {}
    reqs = plan.get("part_requirements") or {}
    for c in plan.get("hard_constraints") or []:
        path, quote = list(c.get("field_path") or []), c.get("source_quote")
        if len(path) < 4 or path[0] != "part_requirements" or not isinstance(path[2], int) or not quote:
            continue
        rows = reqs.get(path[1]) or []
        rid = rows[path[2]].get("id") if 0 <= path[2] < len(rows) and isinstance(rows[path[2]], Mapping) else None
        if rid:
            out.setdefault(f"{path[1]}/{rid}", {}).setdefault(str(path[3]), []).append(str(quote))
    return out


def ledger(requirements: Sequence[Any], assumptions: Sequence[str] = (), suggested: Accepted | None = None) -> dict[str, Any]:
    """``{"v": 1, "entries": [{requirement, field, value, status, sources, basis}], "counts": {status: n}}`` of the
    frozen ``requirements`` (models or dicts); ``assumptions`` are the reply's assumption lines (matched to assumed
    fields by requirement id or field name); ``suggested`` what the person accepted from the prompt enhancer."""
    from .requirements import canonical_field, parse_requirements

    reqs = parse_requirements([r if isinstance(r, dict) else r.model_dump(mode="json") for r in requirements])
    entries = []
    for r in reqs:
        data = r.model_dump(mode="json")
        sources = [{"source": e.source, "ref": e.ref, "value": e.value} for e in r.evidence]
        cited = any(e.source in EXPLICIT_SOURCES for e in r.evidence)
        template = bool(r.evidence) and all(e.source == "template" for e in r.evidence)
        for name, value in data.items():
            if name in META or value is None or value == [] or value == {}:
                continue
            f = canonical_field(r.kind, name)
            if f in r.assumed or name in r.assumed:
                status = "assumed"
                basis = "; ".join(a for a in assumptions if r.id in a or name in a)[:500] or None
            elif f in r.derived or name in r.derived:
                status, basis = "derived", r.derivation
            elif template and not cited:
                status, basis = "default", None
            elif sources:
                status = "suggested_accepted" if suggested and _suggested_only(r.evidence, name, value, suggested) else "explicit"
                basis = None
            else:
                status, basis = "assumed", None
            entries.append({"requirement": r.id, "kind": r.kind, "field": name, "value": value, "status": status,
                            "sources": sources if status in ("explicit", "suggested_accepted", "default", "derived") else [],
                            "basis": basis})
    return {"v": 1, "entries": entries, "counts": dict(Counter(e["status"] for e in entries))}


#: The checker's measured key of a requirement field, where it measures the value itself (conformance items).
MEASURED_AS: dict[tuple[str, str], str] = {("envelope", "size"): "size", ("envelope", "min"): "min",
                                           ("hole", "diameter"): "diameter", ("hole", "through"): "through",
                                           ("hole", "depth"): "floor_depth"}
_UNITLESS = frozenset({"direction", "axis", "ref_dir", "x_dir", "turns"})


def unit(name: str, value: Any) -> str | None:
    """The unit of a requirement field's value (the requirement schema's: lengths mm, angles degrees); None for flags,
    text, directions and counts."""
    if not _numeric(value) or name in _UNITLESS:
        return None
    if "angle" in name or name in ("twist", "rotation"):
        return "deg"
    return {"area": "mm²", "volume": "mm³"}.get(name, "mm")


def with_measured(ledger_: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, Any]:
    """The ledger with every entry joined to the final check ``report`` (a conformance ``CheckReport`` dump of the
    saved STEP): ``unit``, ``measured`` (the value of each checked instance, one per hole entry) and ``measure``:
    ``consistent`` when every measured instance agrees within the report's tolerance (linear, or angular for degrees),
    ``mismatch`` when one does not, ``not_measured`` when the check measures no value of that field (it may still have
    judged it by probes). The check's verdict stays its own; ``measure_counts`` counts the three."""
    tol = report.get("tolerance") or {}
    items = [i for i in report.get("items") or [] if isinstance(i, Mapping)]
    entries = []
    for e in ledger_.get("entries") or []:
        key = MEASURED_AS.get((str(e.get("kind")), str(e.get("field"))))
        got = [] if key is None else [i["measured"][key] for i in items if i.get("requirement_id") == e.get("requirement")
                                      and (i.get("measured") or {}).get(key) is not None]
        u = unit(str(e.get("field")), e.get("value"))
        within = float(tol.get("angular_deg", 0.5) if u == "deg" else tol.get("linear", 0.05))
        measure = ("not_measured" if not got else
                   "consistent" if all(_agrees(e.get("value"), m, within) for m in got) else "mismatch")
        entries.append({**e, "unit": u, "measured": (got[0] if len(got) == 1 else got) if got else None, "measure": measure})
    return {**ledger_, "entries": entries, "measured_report_sha256": report.get("step_sha256"),
            "measure_counts": dict(Counter(e["measure"] for e in entries))}


def _numeric(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    return isinstance(v, (list, tuple)) and bool(v) and all(x is None or _numeric(x) for x in v) and any(x is not None for x in v)


def _agrees(want: Any, got: Any, tol: float) -> bool:
    """A stated value against a measured one: numbers within ``tol``; lists element-wise (a null stated element is
    free); anything else equal."""
    if isinstance(want, bool) or isinstance(got, bool):
        return want == got
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return abs(float(want) - float(got)) <= tol + 1e-9
    if isinstance(want, (list, tuple)) and isinstance(got, (list, tuple)):
        return len(want) == len(got) and all(w is None or _agrees(w, g, tol) for w, g in zip(want, got))
    return want == got


def _suggested_only(evidence: Sequence[Any], name: str, value: Any, acc: Accepted) -> bool:
    """The field's value is quoted only from accepted suggestions (see the module doc)."""
    def quotes(e: Any) -> list[str]:
        if e.source == "request":
            return [e.ref]
        return list(acc.plan.get(e.ref, {}).get(name, ())) if e.source == "design_plan" else []

    cites = [(e, quotes(e)) for e in evidence]
    numbers = _numbers(value)
    giving = [c for c in cites if numbers & _numbers(" ".join([c[0].value or "", *c[1]]))] or cites
    return all(qs and all((q := _squash(x)) and q not in acc.own and any(q in s for s in acc.sentences) for x in qs)
               for _e, qs in giving)


def _numbers(value: Any) -> set[str]:
    """The numbers in a field value or a quote, written alike (``120.0`` and "120" are ``"120"``)."""
    if isinstance(value, bool):
        return set()
    if isinstance(value, (int, float)):
        return {f"{float(value):g}"}
    if isinstance(value, str):
        return {f"{float(n):g}" for n in re.findall(r"\d+(?:\.\d+)?", value)}
    items = value.values() if isinstance(value, Mapping) else value if isinstance(value, (list, tuple)) else ()
    return set().union(*map(_numbers, items))


def _squash(text: str) -> str:
    return "".join(str(text).split()).casefold()


__all__ = ["Accepted", "accepted", "ledger", "plan_quotes", "with_measured"]
