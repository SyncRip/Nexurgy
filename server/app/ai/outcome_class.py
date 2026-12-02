"""How a request ended, in the three kinds of fact a score must keep apart (scoring E1, design §10): its status, the class of
its outcome (the model, the provider or the system), and the state of its checks.

Pure module: no database, no ``app.models`` import. ``services/outcomes.py`` extracts the inputs from each request root and
calls these tables. A rate limit, a stop by a person, a spent budget or a failure of the server's own machinery is never a
model failure (R3, AC7); a code this table does not know is a system failure carrying that code, never a model failure,
so that no figure about a model can contain an unclassified failure (E3 extends :data:`MODEL_CODES` from the codes that
``summary.unclassified_code`` collects).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, get_args

from . import retry
from .diagnostics import RESOLVE_CODES
from .providers.base import ProviderErrorCode

# --- code sets (design §10.2) -----------------------------------------------------------------------------------------------

#: A request that stopped to ask a person (or that a person must change before it can go on): never a model failure.
NEEDS_INPUT_CODES = frozenset({"needs_input", "needs_clarification", "part_change_required", "drafting_needs_input"})
#: A spent budget (the person's or the run's), not a model failure.
BUDGET_CODES = frozenset({"budget_exhausted", "budget_exceeded", "cost_cap_exceeded"})
#: The request never reached a model: the context did not fit, or the main agent was switched off.
NOT_RUN_CODES = frozenset({"context_over_budget", "orchestrator_disabled"})
#: The server could not answer its own question (a call counter or a control read), crashed (``internal_error``: an
#: unexpected exception, ``workflow.engine._internal_error``) or had no CAD worker to give a verdict
#: (``cad_worker_unavailable``: ``services.revisions.build``, and with the P1 option ``repair_feedback`` a modeling race
#: round no worker could judge, raised by ``RaceBuilder`` with class ``local``): the system, never the model, whatever work step failed
#: before it. Decided before the step inference of rule 9, which would read an earlier failed build as a model failure
#: and hide the code from ``summary.unclassified_code``.
SYSTEM_CODES = frozenset({"calls_unverifiable", "control_unavailable", "internal_error", "cad_worker_unavailable",
                          # E3: the change contract could not be recorded before the build (nothing was built), and a
                          # benchmark grader that gave no verdict (its own crash, timeout or a report it could not trust)
                          "contract_not_frozen", "grader_error",
                          # E3: the benchmark runner's own ends (``evaluation/fixed_runs``, ``evaluation/benchmark``): a case
                          # whose inputs are not what its manifest lists, a child killed at the hard cap, a child that died
                          "case_input_mismatch", "case_timeout", "case_crashed"})
#: Request-level codes that are the model's own mistake (a reply that never validated, a design that does not hold).
MODEL_CODES = frozenset({
    "bad_response", "ai_bad_response", "invalid_plan", "plan_invalid", "no_convergence", "requirements_not_met",
    "invalid_design_plan", "drawing_check_failed", "drawing_patch_invalid", "drawing_patch_blocked",
    "drawing_patch_geometry_invalid", "agent_stopped",
    # a text drawing whose reply never validated after its repairs (``drafting_agent.run_drafting``); raised nowhere else
    "invalid_drawing",
    # E3 (the codes ``design()`` ends with): Turbo asked again after it was told to decide (``policy.py``), the repairs
    # stopped without progress (``ai/modeling_agent.py``; a checker error on the last check step stays the system's, the
    # step rule decides first), and the design's own geometry contradicts itself (``ai/modeling_engines.py``)
    "turbo_clarification_refused", "repair_no_progress", "design_geometry_inconsistent"})

#: The CAD tools did not complete a model (``services/ai_modeling._race_closed``): the class the engine record names wins
#: (a geometry failure is the model's); without one it is the system's, decided after the failure class and the work
#: steps, so it is listed and never left unclassified (E3, design §6.6).
SYSTEM_UNLESS_CLASSED_CODES = frozenset({"cad_tools_failed"})

#: Failure classes (``providers.base.FAILURE_CLASSES``) by who failed.
PROVIDER_CLASSES = frozenset({"connection", "rate_limited", "server_error", "overloaded", "stream_broken", "no_response",
                              "auth", "permission", "quota", "bad_request"})
MODEL_CLASSES = frozenset({"unparsable", "geometry_error", "unsupported"})
SYSTEM_CLASSES = frozenset({"checker_error", "export_error", "lease_lost", "local"})

#: Provider error codes (the only request-level codes on which ``providers.base.classify`` may be asked: it turns any other
#: code into ``bad_request``, which would file an unknown code under the provider).
PROVIDER_CODES = frozenset(get_args(ProviderErrorCode))

OUTCOME_OK, OUTCOME_MODEL, OUTCOME_PROVIDER, OUTCOME_SYSTEM = "ok", "model_failure", "provider_failure", "system_failure"
OUTCOME_STOPPED, OUTCOME_BUDGET, OUTCOME_NEEDS, OUTCOME_NOT_RUN = "stopped_by_user", "budget_stop", "needs_clarification", "not_run"

#: ``summary.unclassified_code`` of an end that carried no code at all (still countable).
NO_CODE = "no_code"


def _class_of(failure_class: str) -> str | None:
    """Rule 10: the outcome class of a failure class; None for a class this table does not know."""
    if failure_class in PROVIDER_CLASSES:
        return OUTCOME_PROVIDER
    if failure_class in MODEL_CLASSES:
        return OUTCOME_MODEL
    if failure_class in SYSTEM_CLASSES:
        return OUTCOME_SYSTEM
    if failure_class == "cancelled":
        return OUTCOME_STOPPED
    if failure_class == "budget":
        return OUTCOME_BUDGET
    return None


def classify(status: str, code: str | None, failure_class: str | None = None,
             steps: Iterable[dict[str, Any]] | None = None) -> tuple[str, str | None]:
    """``(outcome_class, unclassified_code)`` of one request end; the first matching row of design §10.2 wins.

    ``status`` is the outcome status (:data:`STATUSES`), ``code`` the request's error code (see :func:`error_code`),
    ``failure_class`` the class the error itself carries, ``steps`` the work steps of the failing unit (they let
    ``retry.outcome_class`` tell a geometry failure from a reply that never validated). The second value is the code that
    no row knew, only for the last row."""
    if status in ("succeeded", "partial"):
        return OUTCOME_OK, None
    if status == "needs_input" or code in NEEDS_INPUT_CODES:
        return OUTCOME_NEEDS, None
    if status == "cancelled" or code == "cancelled":
        return OUTCOME_STOPPED, None
    if status == "interrupted":
        return OUTCOME_SYSTEM, None
    if code in SYSTEM_CODES:
        return OUTCOME_SYSTEM, None
    if code in BUDGET_CODES:
        return OUTCOME_BUDGET, None
    if code in NOT_RUN_CODES:
        return OUTCOME_NOT_RUN, None
    if code in RESOLVE_CODES:  # the configured model was not usable (availability), whatever it was asked
        return OUTCOME_PROVIDER, None
    klass = failure_class
    if not klass and code:
        klass = retry.outcome_class(code, steps)
        if not klass and code in PROVIDER_CODES:
            from .providers.base import classify as provider_class

            klass = provider_class(code)
    outcome = _class_of(klass) if klass else None
    if outcome is not None:
        return outcome, None
    if code in MODEL_CODES:
        return OUTCOME_MODEL, None
    if code in SYSTEM_UNLESS_CLASSED_CODES:
        return OUTCOME_SYSTEM, None
    return OUTCOME_SYSTEM, code or NO_CODE


# --- inputs read from an error record -------------------------------------------------------------------------------------

def error_code(error: dict | None) -> str | None:
    """The code of a stored error, with ``ai_unavailable`` replaced by the provider's reason (``details.reason``), as the
    operation diagnostic does (``services/assistant._diagnostic``)."""
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    reason = details.get("reason")
    if code == "ai_unavailable" and isinstance(reason, str) and reason:
        return reason
    return code if isinstance(code, str) and code else None


def error_failure_class(error: dict | None) -> str | None:
    """The failure class the error itself carries (top level, else in ``details``)."""
    if not isinstance(error, dict):
        return None
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    value = error.get("failure_class") or details.get("failure_class")
    return value if isinstance(value, str) and value else None


# --- status per root (design §10.1) ---------------------------------------------------------------------------------------

STATUSES = ("succeeded", "failed", "cancelled", "partial", "needs_input", "interrupted")
_TERMINAL_OPERATION = {"succeeded": "succeeded", "cancelled": "cancelled"}


def operation_status(status: str, code: str | None) -> str | None:
    """An assistant operation: None while it is not terminal (an outcome is written at the end only)."""
    if status in _TERMINAL_OPERATION:
        return _TERMINAL_OPERATION[status]
    if status != "failed":
        return None
    if code in NEEDS_INPUT_CODES:
        return "needs_input"
    if code == "interrupted":
        return "interrupted"
    return "failed"


def run_status(status: str) -> str | None:
    """A workflow run: the terminal statuses as named; None while it runs."""
    return status if status in ("succeeded", "partial", "failed", "cancelled") else None


def spec_version_status(status: str, code: str | None) -> str | None:
    if status == "ready":
        return "succeeded"
    if status == "needs_answers":
        return "needs_input"
    if status == "failed":
        return "interrupted" if code == "extraction_interrupted" else "failed"
    return None


def recognition_status(status: str) -> str | None:
    """A recognition run: ``needs_review`` is a finished read that a person checks."""
    return {"succeeded": "succeeded", "needs_review": "succeeded", "partial": "partial", "failed": "failed",
            "canceled": "cancelled"}.get(status)


def execution_status(status: str) -> str | None:
    """A collaboration execution attempt."""
    return {"delivered": "succeeded", "blocked": "needs_input", "failed": "failed", "superseded": "interrupted",
            "cancelled": "cancelled"}.get(status)


def api_status(ok: bool, code: str | None = None) -> str:
    """A request that ends in an API answer (document drafting, enhancement, task draft, collaboration planning)."""
    if ok:
        return "succeeded"
    return "needs_input" if code in NEEDS_INPUT_CODES else "failed"


# --- check state (design §10.3) -------------------------------------------------------------------------------------------

_CHECKS = {"passed": "passed", "failed": "failed", "unknown": "unknown", "skipped_turbo": "skipped_turbo", "pending": "unknown",
           "not_requested": "not_applicable"}


def check_status_of(value: Any) -> str:
    """The outcome's check status from a result's: ``not_applicable`` for none, ``unknown`` for any value this table does
    not know. E1 never writes ``passed_limited`` (E3/E4 decide when a pass is limited)."""
    if value is None or value == "":
        return "not_applicable"
    return _CHECKS.get(value, "unknown") if isinstance(value, str) else "unknown"


# --- summary (design §10.4) -----------------------------------------------------------------------------------------------

#: The only keys an outcome summary may carry: codes and counts, never text, names or ids of people.
SUMMARY_KEYS = frozenset({"error_code", "failure_class", "unclassified_code", "stage", "node_id", "spec_status",
                          "recognition_status", "page_counts", "execution_role", "source_kind"})


def clean_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """The listed keys with string, integer, boolean or null values (``page_counts``: an object of integers); the rest is
    dropped. Strings are cut to 80 characters (codes, never prose)."""
    out: dict[str, Any] = {}
    for key, value in summary.items():
        if key not in SUMMARY_KEYS:
            continue
        if key == "page_counts":
            if isinstance(value, dict):
                out[key] = {str(k)[:40]: v for k, v in value.items() if isinstance(v, int) and not isinstance(v, bool)}
        elif value is None or isinstance(value, (bool, int)):
            out[key] = value
        elif isinstance(value, str):
            out[key] = value[:80]
    return out
