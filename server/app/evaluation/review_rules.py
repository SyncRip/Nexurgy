"""Peer review rules (scoring E5 step 1; the task's ``design.md`` §5, §6, §8, §9.3; AC24 review rows, AC25 / AC26
pure parts).

Pure and standard library only, beside ``benchmark_metrics`` (whose ``wilson`` it reuses): no database, no
``app.models``, no clock. The review executor, the selection, the counting loader and the reviewer-test closer call
these functions, so a rule has one home.

* :func:`normalize_model_id` / :func:`same_model` - a model id in lower case with a leading ``models/`` and one
  ``<vendor>/`` segment removed (versions kept: ``gpt-6.1-sol`` is not ``gpt-6.2-sol``); two id sets name the same model
  when they share a normalized value.
* :func:`validate` - a reviewer's reply against the verdict schema and its rules: ``fail`` needs a ``problem`` finding,
  ``unknown`` a limitation, ``pass`` has no ``problem`` finding, every evidence id is an id of the packet.
* :func:`choose` - the reviewers of one result (design §6): never the producer's configuration or model (configured or
  reported id), a disabled or simulated configuration, a failed qualification, or one without image input for an image
  packet; qualified before untested, each group in ``sha256("<result id>:<config id>")`` order; the first ``n``.
* :func:`score_test` - one reviewer test by the P17 rule (``p17/1``): over the counted wrong items (at least 20) the
  Wilson 95 % lower bound of the catches is at least 0.70, and at most 20 % of the right items got ``fail``.
* :func:`counted` - whether one review event counts (design §8): another model, and the newest closed test of its
  identity (kind, configuration, version, prompt version, packet mode ``image``) passed.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .benchmark_metrics import wilson

__all__ = ["COUNTED_CLASSES", "COUNTED_PACKET_MODES", "FINDING_STATUSES", "ITEM_CLASSES", "MAX_REVIEWERS",
           "RULE_VERSION", "VERDICTS", "Candidate", "Producer", "Reply", "ReviewerScore", "choose", "counted",
           "normalize_model_id", "same_model", "score_test", "validate"]

#: A reviewer's verdict as the reply states it (``invalid`` is the server's, after a failed repair).
VERDICTS = ("pass", "fail", "unknown")
FINDING_STATUSES = ("ok", "problem", "unclear")
MAX_FINDINGS, MAX_LIMITATIONS = 16, 8
MAX_ASPECT, MAX_TEXT = 80, 300
#: ``eval_settings.reviewers_per_result`` is 0-3; a larger cap is cut to it.
MAX_REVIEWERS = 3
#: The packet modes whose tests qualify a reviewer (``text`` tests are experiments, never read here; design §9.4).
COUNTED_PACKET_MODES = ("image",)

#: Reviewer item classes (design §9.1): ``right`` items, ``check`` items (their product check fails; reported apart) and
#: the wrong items whose product check passes, which alone the pass rule counts.
ITEM_CLASSES = ("right", "check", "request", "geometry", "natural")
COUNTED_CLASSES = ("request", "geometry", "natural")
RULE_VERSION = "p17/1"
#: At least this many counted wrong items, a lower bound at least this, at most this share of right items failed.
MIN_WRONG, MIN_LOWER_BOUND, MAX_RIGHT_FAILED_PERCENT = 20, 0.70, 20
#: The closed statuses a qualification can have (``incomplete`` and ``cancelled`` qualify nothing).
PASSED_TEST, FAILED_TEST, INCOMPLETE_TEST = "passed", "failed", "incomplete"


# --- model ids --------------------------------------------------------------------------------------------------------

def normalize_model_id(value: Any) -> str | None:
    """``value`` in lower case without a leading ``models/`` and one ``<vendor>/`` segment; None for an empty value."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text.startswith("models/"):
        text = text[len("models/"):]
    if "/" in text:
        text = text.split("/", 1)[1]
    return text.strip() or None


def _normalized(ids: Any) -> set[str]:
    values = [ids] if isinstance(ids, str) or ids is None else list(ids)
    return {n for n in (normalize_model_id(v) for v in values) if n is not None}


def same_model(a: Any, b: Any) -> bool:
    """Whether two model ids, or two collections of them (configured and reported), share a normalized value."""
    return bool(_normalized(a) & _normalized(b))


# --- the verdict ------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Reply:
    """A validated reply (``error`` None) or the first rule it broke: a code and a sentence for the one repair."""

    verdict: str | None = None
    findings: tuple[dict[str, str], ...] = ()
    limitations: tuple[str, ...] = ()
    error: str | None = None
    message: str | None = None

    @property
    def valid(self) -> bool:
        return self.error is None


def _bad(code: str, message: str) -> Reply:
    return Reply(error=code, message=message)


def _text(value: Any, limit: int) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= limit


def validate(reply: Any, packet_ids: Iterable[str]) -> Reply:
    """``reply`` (the parsed JSON) checked against the verdict schema and rules (design §5). Keys other than
    ``verdict``, ``findings`` and ``limitations`` are dropped; a valid reply keeps only the validated fields."""
    ids = frozenset(packet_ids)
    if not isinstance(reply, dict):
        return _bad("not_an_object", "The reply must be one JSON object.")
    verdict = reply.get("verdict")
    if verdict not in VERDICTS:
        return _bad("verdict", 'verdict must be one of "pass", "fail", "unknown".')
    findings, limitations = reply.get("findings"), reply.get("limitations")
    if not isinstance(findings, list) or len(findings) > MAX_FINDINGS:
        return _bad("findings", f"findings must be a list of at most {MAX_FINDINGS} objects.")
    if not isinstance(limitations, list) or len(limitations) > MAX_LIMITATIONS:
        return _bad("limitations", f"limitations must be a list of at most {MAX_LIMITATIONS} strings.")
    kept: list[dict[str, str]] = []
    for n, f in enumerate(findings):
        if not isinstance(f, dict):
            return _bad("finding", f"findings[{n}] must be an object.")
        if not _text(f.get("aspect"), MAX_ASPECT):
            return _bad("aspect", f"findings[{n}].aspect must be a string of 1 to {MAX_ASPECT} characters.")
        if f.get("status") not in FINDING_STATUSES:
            return _bad("status", f'findings[{n}].status must be one of "ok", "problem", "unclear".')
        if not isinstance(f.get("evidence"), str) or f["evidence"] not in ids:
            return _bad("evidence", f"findings[{n}].evidence must be an id that appears in the packet.")
        if not _text(f.get("reason"), MAX_TEXT):
            return _bad("reason", f"findings[{n}].reason must be a string of 1 to {MAX_TEXT} characters.")
        kept.append({"aspect": f["aspect"], "status": f["status"], "evidence": f["evidence"], "reason": f["reason"]})
    for n, text in enumerate(limitations):
        if not _text(text, MAX_TEXT):
            return _bad("limitation", f"limitations[{n}] must be a string of 1 to {MAX_TEXT} characters.")
    problems = sum(1 for f in kept if f["status"] == "problem")
    if verdict == "fail" and not problems:
        return _bad("fail_without_problem", '"fail" needs at least one finding with status "problem".')
    if verdict == "unknown" and not limitations:
        return _bad("unknown_without_limitation", '"unknown" needs at least one limitation.')
    if verdict == "pass" and problems:
        return _bad("pass_with_problem", '"pass" cannot have a finding with status "problem".')
    return Reply(verdict=verdict, findings=tuple(kept), limitations=tuple(limitations))


# --- selection --------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Producer:
    """The model that produced a result: its configuration and its configured and reported model ids."""

    config_id: str | None
    model_id: str | None = None
    model_id_reported: str | None = None


@dataclass(frozen=True)
class Candidate:
    """A configuration on the kind's evaluation list (frozen ∩ taking part now). ``qualification``: the status of the
    newest ``passed`` / ``failed`` test of its identity for the packet mode (None: untested)."""

    config_id: str
    model_id: str | None
    enabled: bool = True
    simulated: bool = False
    vision: bool = False
    qualification: str | None = None


def eligible(c: Candidate, producer: Producer, packet_mode: str) -> bool:
    """Whether ``c`` may review a result of ``producer`` (design §6): never the producer's configuration or its model
    (configured or the one reported id, normalized), a disabled or simulated configuration, a failed qualification, or
    one without vision for an image packet. :func:`choose` keeps the candidates it accepts; routing R4's S5 walks the
    frozen chain's order with it (``reviewers.plan``)."""
    if not c.enabled or c.simulated or c.qualification == FAILED_TEST:
        return False
    if packet_mode == "image" and not c.vision:
        return False
    if producer.config_id is not None and str(c.config_id) == str(producer.config_id):
        return False
    return not same_model(c.model_id, (producer.model_id, producer.model_id_reported))


def choose(candidates: Iterable[Candidate], *, producer: Producer, result_id: Any, n: int,
           packet_mode: str = "image") -> list[Candidate]:
    """The reviewers of result ``result_id`` (design §6): the eligible candidates, qualified first, then untested, each
    group in ``sha256("<result id>:<config id>")`` order; the first ``n`` (cut to 0-3). Same inputs, same choice."""
    cap = max(0, min(int(n), MAX_REVIEWERS))
    if cap == 0:
        return []
    seen: dict[str, Candidate] = {}
    for c in candidates:
        seen.setdefault(str(c.config_id), c)
    accepted = [c for c in seen.values() if eligible(c, producer, packet_mode)]

    def order(c: Candidate) -> tuple[int, str, str]:
        digest = hashlib.sha256(f"{result_id}:{c.config_id}".encode()).hexdigest()
        return (0 if c.qualification == PASSED_TEST else 1, digest, str(c.config_id))

    return sorted(accepted, key=order)[:cap]


# --- the reviewer test (P17) ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ReviewerScore:
    """A closed test's numbers (the ``eval_reviewer_tests`` columns). ``lower_bound`` is the Wilson 95 % lower bound of
    ``wrong_caught / wrong_items`` (None: no counted wrong item); an ``incomplete`` test qualifies nothing."""

    status: str
    wrong_items: int = 0
    wrong_caught: int = 0
    right_items: int = 0
    right_failed: int = 0
    unknown: int = 0
    invalid: int = 0
    check_items: int = 0
    check_caught: int = 0
    lower_bound: float | None = None
    by_class: dict[str, dict[str, int]] = field(default_factory=dict)
    rule_version: str = RULE_VERSION


def score_test(items: Iterable[Mapping[str, Any]]) -> ReviewerScore:
    """One test from its items ``{class, verdict}`` (verdict ``pass`` / ``fail`` / ``unknown`` / ``invalid``; None:
    not judged, so the test is ``incomplete``: its numbers are the judged items' and it qualifies nothing). Caught =
    ``fail``; ``unknown`` and ``invalid`` are not caught. ``check`` items, per-class numbers, ``unknown`` and
    ``invalid`` are recorded, never part of the rule. A test without a right item cannot show that its reviewer does
    not fail everything: it fails."""
    rows = list(items)
    missing = False
    by_class: dict[str, dict[str, int]] = {}
    for row in rows:
        klass, verdict = row.get("class"), row.get("verdict")
        if klass not in ITEM_CLASSES:
            raise ValueError(f"unknown item class {klass!r}")
        if verdict is None:
            missing = True
            continue
        if verdict not in (*VERDICTS, "invalid"):
            raise ValueError(f"unknown verdict {verdict!r}")
        counts = by_class.setdefault(klass, {"items": 0, "pass": 0, "fail": 0, "unknown": 0, "invalid": 0})
        counts["items"] += 1
        counts[verdict] += 1
    wrong = [by_class[k] for k in COUNTED_CLASSES if k in by_class]
    wrong_items, wrong_caught = sum(c["items"] for c in wrong), sum(c["fail"] for c in wrong)
    right = by_class.get("right", {})
    check = by_class.get("check", {})
    right_items, right_failed = right.get("items", 0), right.get("fail", 0)
    bounds = wilson(wrong_caught, wrong_items)
    lower = bounds[0] if bounds is not None else None
    passed = (not missing and wrong_items >= MIN_WRONG and lower is not None and lower >= MIN_LOWER_BOUND
              and right_items > 0 and right_failed * 100 <= MAX_RIGHT_FAILED_PERCENT * right_items)
    return ReviewerScore(
        status=INCOMPLETE_TEST if missing else PASSED_TEST if passed else FAILED_TEST, wrong_items=wrong_items,
        wrong_caught=wrong_caught, right_items=right_items, right_failed=right_failed,
        unknown=sum(c["unknown"] for c in by_class.values()), invalid=sum(c["invalid"] for c in by_class.values()),
        check_items=check.get("items", 0), check_caught=check.get("fail", 0), lower_bound=lower,
        by_class={k: dict(by_class[k]) for k in ITEM_CLASSES if k in by_class})


# --- counting ---------------------------------------------------------------------------------------------------------

def _same_identity(event: Mapping[str, Any], test: Mapping[str, Any]) -> bool:
    pairs = (("kind", "kind"), ("reviewer_config_id", "config_id"), ("reviewer_config_version", "config_version"),
             ("reviewer_prompt_version", "reviewer_prompt_version"), ("packet_mode", "packet_mode"))
    return all(event.get(e) is not None and str(event.get(e)) == str(test.get(t)) for e, t in pairs)


def counted(event: Mapping[str, Any], newest: Mapping[str, Any] | None) -> bool:
    """Whether review ``event`` counts (design §8, read when scores are read): its reviewer's configured and reported
    ids share no normalized value with the producer's configured id and every id it reported (``model_id_reported``
    and the list ``model_ids_reported``, B24; and it is not the producer's configuration), and ``newest`` - the
    newest ``passed`` / ``failed`` test of the event's identity (kind, reviewer configuration, version, prompt version,
    packet mode ``image``) - is that identity's and ``passed``. Any other event: False."""
    if event.get("event_type", "review") != "review":
        return False
    if event.get("packet_mode") not in COUNTED_PACKET_MODES:
        return False
    producer_config, reviewer_config = event.get("model_config_id"), event.get("reviewer_config_id")
    if producer_config is not None and reviewer_config is not None and str(producer_config) == str(reviewer_config):
        return False
    several = event.get("model_ids_reported")
    several = [several] if isinstance(several, str) else list(several or ())
    if same_model((event.get("reviewer_model_id"), event.get("reviewer_model_id_reported")),
                  (event.get("model_id"), event.get("model_id_reported"), *several)):
        return False
    if newest is None or newest.get("status") != PASSED_TEST:
        return False
    return _same_identity(event, newest)
