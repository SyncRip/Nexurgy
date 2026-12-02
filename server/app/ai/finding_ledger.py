"""Version-bound findings of built candidates (AC31) and the repair progress measured over them (AC25).

Identity. A finding's id never follows its wording. A drawing-review finding that continues earlier ones
(``prior_finding_ids``: the server's ``FND-`` ids of the earlier reviews, which the review validation makes the reviewer
give for every finding it still sees) keeps their ids, all of them; one that continues none is a new finding. Its
source location (cited evidence ids) and plan features are recorded with it. A feature the review marks mismatch
without a finding is a coverage finding of that feature; a requirement-check finding is its requirement id. So a
reworded finding is the same finding when linked and a new one otherwise — never a resolution. Severity is per
candidate: a geometry or coverage finding and a failed or unevaluable requirement are major, a semantic note minor.

Evidence. Only a BUILT candidate with a verdict enters the ledger: its exact checked STEP (``step_sha256``), its
requirement check (the report hash; the requirement ids that passed on it are its measured geometry) and the drawing
review when one ran on it. A finding is ``resolved`` only by a later built candidate's own verdicts on it: a
drawing-review finding by a later review that assesses it — the review passed, assessed one of its server ids
``resolved`` (``prior_finding_review``) or, for a coverage finding, matched its feature —, of other geometry (STEP bytes
and the ops that made them) for a major one (the same geometry reviewed again keeps it open) and of any for a semantic
note (requirement edits fix it); a review that merely no longer reports it resolves nothing (a reworded finding the
review did not link leaves the earlier one open). A requirement finding is resolved by the requirement measured passing;
a patch that was never built resolves nothing (``pending_patch``). Every candidate keeps its own open findings and the
wording its own verdicts used, so an older candidate is described by its own SHA's findings.

Progress. A candidate improves on the best one so far only when it has no finding the best did not have and none more
severe (drawing-review findings compare only when both were reviewed), resolves or lowers at least one, and every
requirement that passed on the best still passes (a lost hole is a regression whatever the counts say). Anything else
is a round without progress; :data:`NO_PROGRESS_LIMIT` consecutive ones stop the repair strategy
(``repair_no_progress``). A candidate no worse than the best becomes the best (the latest of equals); the best is what a
stopped request keeps. (With the measured ledger below, a candidate with the same open findings that is farther from its
requirements in total does not replace the best.)

Measured progress (P1 ``design.md`` §5.2, option ``repair_feedback``). A ledger made with ``new(measured=True)`` also
records, per candidate, each requirement finding's normalised distance (``distances``, :mod:`app.ai.check_distance`) and
the hash of its items' expected values and tolerances (``targets``). A finding open on both the best and the candidate,
with equal targets and known distances, is ``narrowed`` when the candidate's distance is at least
:data:`DISTANCE_MARGIN` tolerances smaller; narrowing counts as progress like resolving or lowering (still never with a
new or raised finding or a lost passed requirement). A requirement whose target or tolerance changed never narrows:
moving the target to the measurement is no progress. ``new()`` (``measured=False``) is the ledger without any of it,
byte for byte."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from typing import Any

from . import check_distance
from .drawing_model_plan import identified_findings

SCHEMA = "finding-ledger/1"
NO_PROGRESS_LIMIT = 2
#: a requirement the checker could not evaluate is no better than one it failed (an unknown verdict is no progress)
_SEVERITY = {"geometry": "major", "coverage": "major", "semantic_note": "minor", "failed": "major",
             "not_evaluated": "major"}
_RANK = {"minor": 1, "major": 2}
#: Measured ledger: a finding narrows when its distance drops by at least this many tolerances (a quarter of one).
DISTANCE_MARGIN = 0.25


def new(measured: bool = False) -> dict[str, Any]:
    """An empty ledger; ``measured`` (option ``repair_feedback``) adds the distance rule (module doc)."""
    ledger = {"schema": SCHEMA, "candidates": [], "findings": {}, "aliases": {}, "best": None, "no_progress_rounds": 0,
              "pending_patch": None}
    if measured:
        ledger["measured"] = True
    return ledger


def _targets(check: Mapping[str, Any]) -> dict[str, str]:
    """``{RQ-id: sha256 of the requirement's items' expected values and tolerances}`` (instance order)."""
    rows: dict[str, list[Any]] = {}
    for item in check.get("items") or []:
        if isinstance(item, dict) and item.get("requirement_id"):
            rows.setdefault(f"RQ-{item['requirement_id']}", []).append(
                [item.get("instance"), item.get("expected"), item.get("tolerance")])
    return {k: _sha(sorted(v, key=lambda r: (r[0] is None, r[0] if isinstance(r[0], int) else 0)))
            for k, v in sorted(rows.items())}


def _sha(value: Any) -> str:
    """The canonical JSON hash (``drawing_model_plan.check_report_sha256`` of a finite report); a report with a
    non-finite measurement still has one."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     default=str).encode("utf-8")).hexdigest()


def _review_findings(review: Mapping[str, Any], aliases: Mapping[str, list[str]]) -> list[tuple[str, dict[str, Any], str]]:
    """``(id, location row, wording)`` of a failed review's findings and finding-less mismatch coverage."""
    out: list[tuple[str, dict[str, Any], str]] = []
    findings = [f for f in review.get("findings") or [] if isinstance(f, dict)]
    named: set[str] = set()
    for server, raw in zip(identified_findings(findings), findings):
        kind = str(raw.get("correction_kind") or "geometry")
        location = {"evidence_ids": sorted(set(raw.get("evidence_ids") or [])),
                    "feature_ids": sorted(set(raw.get("feature_ids") or []))}
        # continuing earlier findings keeps every one of them open (a merge never resolves one); a finding that
        # continues none is new (its id: the server's content hash without the review position)
        linked = sorted({j for i in raw.get("prior_finding_ids") or [] for j in aliases.get(i, ())})
        named.update(location["feature_ids"])
        for identity in linked or ["SF-" + server["finding_id"].rsplit("-", 1)[-1]]:
            out.append((identity, {"kind": "drawing_review", "category": kind, "location": location,
                                   "server_finding_id": server["finding_id"]}, str(raw.get("message") or "")))
    for row in review.get("feature_coverage") or []:
        if isinstance(row, dict) and row.get("status") == "mismatch" and row.get("feature_id") not in named:
            location = {"evidence_ids": [], "feature_ids": [str(row["feature_id"])]}
            out.append(("SF-" + _sha(location)[:16],
                        {"kind": "drawing_review", "category": "coverage", "location": location},
                        f"feature {row['feature_id']} marked mismatch by the drawing review"))
    return out


def _check_findings(check: Mapping[str, Any]) -> list[tuple[str, dict[str, Any], str]]:
    out = []
    for item in check.get("items") or []:
        status = item.get("status") if isinstance(item, dict) else None
        if status in ("failed", "not_evaluated") and item.get("requirement_id"):
            rid = str(item["requirement_id"])
            out.append((f"RQ-{rid}", {"kind": "requirement_check", "category": status,
                                      "location": {"requirement_id": rid}}, str(item.get("message") or "")))
    return out


def _scope(entry: Mapping[str, Any], reviewed: bool) -> set[str]:
    return {i for i in entry["open"] if i.startswith("RQ-") or reviewed}


def compare(cur: Mapping[str, Any], best: Mapping[str, Any]) -> dict[str, Any]:
    """What ``cur`` changed against ``best`` in their comparable scope: findings resolved / new, findings whose
    severity went down (``lowered``) or up (``raised``), and the requirements that passed on ``best`` and no longer
    pass (``lost_requirements``)."""
    reviewed = bool(cur["reviewed"] and best["reviewed"])
    now, then = _scope(cur, reviewed), _scope(best, reviewed)
    both = now & then

    def rank(entry: Mapping[str, Any], identity: str) -> int:
        return _RANK[entry["severity"][identity]]

    out = {"resolved": sorted(then - now), "new": sorted(now - then),
           "lowered": sorted(i for i in both if rank(cur, i) < rank(best, i)),
           "raised": sorted(i for i in both if rank(cur, i) > rank(best, i)),
           "lost_requirements": sorted(set(best["passed"]) - set(cur["passed"]))}
    if "distances" in cur and "distances" in best:  # measured ledger only (today's dict has no such key)
        out["narrowed"] = sorted(i for i in both if _narrowed(cur, best, i))
    return out


def _narrowed(cur: Mapping[str, Any], best: Mapping[str, Any], identity: str) -> bool:
    now, then = cur["distances"].get(identity), best["distances"].get(identity)
    return (now is not None and then is not None and cur["targets"].get(identity) is not None
            and cur["targets"].get(identity) == best["targets"].get(identity) and now <= then - DISTANCE_MARGIN)


def _farther(cur: Mapping[str, Any], best: Mapping[str, Any] | None) -> bool:
    """Measured ledger only: the same open findings as the best, and over those whose target is unchanged and whose
    distances are both known the candidate is farther from its requirements in total: it does not replace the best."""
    if best is None or "distances" not in best or cur["open"] != best["open"]:
        return False
    shared = [i for i in cur["distances"] if cur["distances"][i] is not None and best["distances"].get(i) is not None
              and cur["targets"].get(i) is not None and cur["targets"].get(i) == best["targets"].get(i)]
    return sum(cur["distances"][i] for i in shared) > sum(best["distances"][i] for i in shared)


def _worse(diff: Mapping[str, Any]) -> bool:
    return bool(diff["new"] or diff["raised"] or diff["lost_requirements"])


def not_worse(cur: Mapping[str, Any], best: Mapping[str, Any] | None) -> bool:
    """``cur`` has no new or more severe finding and loses no passed requirement against ``best`` (None: anything
    is)."""
    return best is None or not _worse(compare(cur, best))


def observe(ledger: dict[str, Any], *, step_sha256: str, spec_sha256: str, check: Mapping[str, Any],
            review: Mapping[str, Any] | None = None, candidate_sha256: str | None = None) -> dict[str, Any]:
    """Enter one built candidate with its verdicts (``check``: its requirement check report; ``review``: the drawing
    review of exactly this candidate, when one ran) and return its entry: ``progress`` baseline / improved /
    no_progress against the best so far and ``no_progress_rounds`` (consecutive)."""
    reviewed = review is not None
    rows = _check_findings(check) + (_review_findings(review, ledger["aliases"]) if reviewed else [])
    descriptions: dict[str, list[str]] = {}
    severity: dict[str, str] = {}
    for identity, row, wording in rows:
        descriptions.setdefault(identity, [])
        if wording and wording not in descriptions[identity]:
            descriptions[identity].append(wording)
        level = _SEVERITY.get(row["category"], "major")
        severity[identity] = max(severity.get(identity, level), level, key=_RANK.__getitem__)
        if row.get("server_finding_id"):  # the server's FND id of this wording -> the stable ids it carries
            known = ledger["aliases"].setdefault(row["server_finding_id"], [])
            if identity not in known:
                known.append(identity)
    geometry = f"{step_sha256}/{spec_sha256}"  # the built geometry: its STEP bytes and the ops that made them
    same = next((c for c in reversed(ledger["candidates"]) if c["geometry"] == geometry), None)
    for identity in same["open"] if same is not None else ():  # the same geometry judged again: a major review
        if (ledger["findings"][identity]["kind"] == "drawing_review" and same["severity"][identity] == "major"
                and identity not in descriptions):  # finding stays open until new geometry is reviewed
            descriptions[identity] = list(same["descriptions"][identity])
            severity[identity] = same["severity"][identity]
    items = [i for i in check.get("items") or [] if isinstance(i, dict)]
    entry: dict[str, Any] = {
        "n": len(ledger["candidates"]) + 1, "step_sha256": step_sha256, "spec_sha256": spec_sha256, "geometry": geometry,
        "candidate_sha256": candidate_sha256, "check_status": check.get("status"),
        "check_report_sha256": _sha(dict(check)), "reviewed": reviewed,
        "review_status": review.get("status") if reviewed else None,
        "review_geometry_sha256": (_sha(review["candidate_geometry_evidence"])
                                   if reviewed and review.get("candidate_geometry_evidence") else None),
        "passed": sorted({str(i["requirement_id"]) for i in items if i.get("status") == "passed" and i.get("requirement_id")}),
        "open": sorted(descriptions), "descriptions": descriptions, "severity": severity,
    }
    if ledger.get("measured"):
        distances = check_distance.requirement_distances(items)
        targets = _targets(check)
        entry["distances"] = {i: distances.get(i) for i in entry["open"] if i.startswith("RQ-")}
        entry["targets"] = {i: targets.get(i) for i in entry["open"] if i.startswith("RQ-")}
    best = next((c for c in ledger["candidates"] if c["n"] == ledger["best"]), None)
    if best is None:
        entry.update(progress="baseline", resolved=[], new=[], lowered=[], raised=[], lost_requirements=[])
        if ledger.get("measured"):
            entry["narrowed"] = []
        ledger["no_progress_rounds"] = 0
    else:
        diff = compare(entry, best)
        improved = bool(diff["resolved"] or diff["lowered"] or diff.get("narrowed")) and not _worse(diff)
        ledger["no_progress_rounds"] = 0 if improved else ledger["no_progress_rounds"] + 1
        entry.update(progress="improved" if improved else "no_progress", **diff)
    entry["no_progress_rounds"] = ledger["no_progress_rounds"]
    if not_worse(entry, best) and not (ledger.get("measured") and _farther(entry, best)):
        ledger["best"] = entry["n"]
    _lifecycle(ledger, entry, {identity: row for identity, row, _ in rows}, review)
    ledger["candidates"].append(entry)
    ledger["pending_patch"] = None  # whatever was proposed is now built and judged
    return entry


def _assessed_resolved(identity: str, known: Mapping[str, Any], review: Mapping[str, Any],
                       aliases: Mapping[str, list[str]]) -> bool:
    """A review's explicit verdict that an earlier drawing-review finding is gone: it passed, it assessed one of the
    finding's server ids ``resolved``, or it matched a coverage finding's feature."""
    if review.get("status") == "passed":
        return True
    if known["category"] == "coverage":
        return any(isinstance(row, dict) and row.get("status") == "matched"
                   and [row.get("feature_id")] == known["location"]["feature_ids"]
                   for row in review.get("feature_coverage") or [])
    return any(isinstance(row, dict) and row.get("status") == "resolved" and identity in aliases.get(row.get("finding_id"), ())
               for row in review.get("prior_finding_review") or [])


def _lifecycle(ledger: dict[str, Any], entry: dict[str, Any], rows: Mapping[str, dict[str, Any]],
               review: Mapping[str, Any] | None) -> None:
    evidence = {"step_sha256": entry["step_sha256"], "check_report_sha256": entry["check_report_sha256"],
                "review_geometry_sha256": entry["review_geometry_sha256"]}
    for identity, row in rows.items():
        known = ledger["findings"].get(identity)
        last = {"status": "open", "last_open_in": entry["step_sha256"], "last_open_geometry": entry["geometry"],
                "last_severity": entry["severity"][identity], "resolved_in": None, "verified_by": None}
        if known is None:
            ledger["findings"][identity] = {
                "id": identity, **{k: copy.deepcopy(v) for k, v in row.items() if k != "server_finding_id"},
                "severity": entry["severity"][identity], "introduced_in": entry["step_sha256"], **last}
        else:
            known.update(last)
    for identity, known in ledger["findings"].items():
        if known["status"] != "open" or identity in entry["open"]:
            continue
        if known["kind"] == "drawing_review":  # a later review assessed it gone: of new geometry for a major one
            verified = (review is not None and _assessed_resolved(identity, known, review, ledger["aliases"])
                        and (known["last_severity"] == "minor" or known["last_open_geometry"] != entry["geometry"]))
        else:  # the requirement is measured passing (a corrected requirement may pass on the same STEP)
            verified = known["location"]["requirement_id"] in entry["passed"]
        if verified:
            known.update(status="resolved", resolved_in=entry["step_sha256"], verified_by=evidence)


def stalled(ledger: Mapping[str, Any]) -> bool:
    return ledger["no_progress_rounds"] >= NO_PROGRESS_LIMIT


def pending(ledger: dict[str, Any], attempt: Mapping[str, Any]) -> None:
    """A patch (an applied candidate attempt) that was produced but never built: its targets stay open, the patch
    ``not_built``."""
    targets = [i for f in attempt.get("active_findings") or [] if isinstance(f, dict) and f.get("finding_id")
               for i in ledger["aliases"].get(f["finding_id"], [f["finding_id"]])]
    ledger["pending_patch"] = {"status": "not_built", "attempt_id": attempt.get("attempt_id"),
                               "base_candidate_sha256": attempt.get("base_candidate_sha256"),
                               "candidate_sha256": attempt.get("candidate_sha256"),
                               "finding_ids": sorted(dict.fromkeys(targets))}


def of_candidate(ledger: Mapping[str, Any], step_sha256: str) -> list[dict[str, Any]] | None:
    """The findings a built candidate had, each with that candidate's own wording; None: no such built candidate."""
    entry = next((c for c in reversed(ledger["candidates"]) if c["step_sha256"] == step_sha256), None)
    if entry is None:
        return None
    return [{**{k: v for k, v in ledger["findings"][i].items() if k in ("id", "kind", "category", "location", "introduced_in")},
             "severity": entry["severity"][i], "descriptions": list(entry["descriptions"][i])} for i in entry["open"]]


def best(ledger: Mapping[str, Any]) -> dict[str, Any] | None:
    return next((c for c in ledger["candidates"] if c["n"] == ledger["best"]), None)
