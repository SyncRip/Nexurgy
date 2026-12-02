"""The two rules model routing shares between its phases: which provider failures a fallback model would take over
(the trigger table of ``.trellis/tasks/11-18-ai-model-routing/design.md`` §5.1) and the identity of a provider route
(§3.6, with the credential reference of owner decision RT4).

Pure module: standard library only, no ``app.models``, no ``app.db``. Routing phase R0 (the routing-readiness
diagnostic, ``services/routing_readiness.py``) classifies the failures of the call ledger with it; phases R1 / R2 import
the route id and the trigger table from here, so each exists once. ``tests/ai/test_routing_rules.py`` pins the trigger
and excluded sets to ``providers.base.ProviderErrorCode`` and checks that no rule decides by failure class alone.
Routing R1 adds the routed kinds, the slot owners and the kinds' needs
(``.trellis/tasks/archive/2026-11/11-18-routing-lists-and-settings/design.md`` §3) and the route id a list entry stores
(:func:`config_route_id`: host or route class and key reference, §6). Routing R2
(``.trellis/tasks/11-18-routing-frozen-chains-and-takeover/design.md`` §3.1, §4.1, §4.2) adds the runtime trigger
(:func:`takeover_reason`, over the same table as the ledger's :func:`classify_failure`), a person's stop
(:data:`PERSON_STOP_CODES`), the kind of an operation (:func:`kind_of_operation`) and the minimum start time of a step
(:data:`MIN_START_S`).

A route id is the first 16 hex characters of SHA-256 over non-secret parts only: the provider kind, the host of
``base_url`` (never its scheme, port, path or user info) or the route class ``official`` / ``gateway`` of a key-routed
configuration, and optionally the credential reference (an environment variable name, a secret file reference or
``direct:<config id>``). Never a key, a key prefix, a key fingerprint or the gateway URL
(``.trellis/spec/backend/model-provider-routing.md`` §3).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

# --- the takeover trigger table (parent design §5.1) ----------------------------------------------------------------------

#: The answer of :func:`classify_failure` for one final failure: the fallback would take over (``yes``), would not
#: (``no``), cannot be told from the ledger (``depends``), or the row does not say why its retries stopped
#: (``stop_unrecorded``).
Decision = Literal["yes", "no", "depends", "stop_unrecorded"]

#: Why a call's retries stopped (``ai/retry.next_delay``), as the ledger records it in ``error.retry.stopped``.
#: ``first_token_wait`` / ``response_wait``: a call cut at the first-token wait of hang cover (routing R2 part B, design
#: §4.6) on the step a unit started on, after its response opened (the gateway answered) / before; never sent again to
#: the same model.
STOP_REASONS = ("not_transient", "attempts_used", "retry_after_too_long", "deadline", "first_token_wait", "response_wait")


@dataclass(frozen=True)
class TakeoverRule:
    """When a code triggers a takeover. ``stops``: the stop reasons that trigger (None: any recorded or unrecorded stop);
    ``classes``: the failure classes that trigger (None: any); ``depends``: the ledger cannot decide (the reason is
    named), so the group is counted apart."""

    stops: frozenset[str] | None = None
    classes: frozenset[str] | None = None
    depends: str | None = None


_ALWAYS = TakeoverRule()

#: The ``depends`` reason the runtime can decide (:func:`takeover_reason`): the failure carries the provider's HTTP status
#: (a provider 403), which the ledger does not keep; without one (the requester guard) it never triggers.
NO_HTTP_STATUS = "no_http_status"

#: Code -> rule, for every code that can trigger a takeover (parent design §5.1).
TAKEOVER_RULES: dict[str, TakeoverRule] = {
    "network": TakeoverRule(stops=frozenset({"attempts_used"})),
    "rate_limited": TakeoverRule(stops=frozenset({"attempts_used", "retry_after_too_long"})),
    # only when the provider answered 408 / 504 (class server_error); a hang (no_response, stream_broken) never (G6)
    "timeout": TakeoverRule(stops=frozenset({"attempts_used"}), classes=frozenset({"server_error"})),
    "quota_exceeded": _ALWAYS,
    "auth_failed": _ALWAYS,
    "missing_key": _ALWAYS,
    "master_key_missing": _ALWAYS,
    "decrypt_failed": _ALWAYS,
    "gateway_not_configured": _ALWAYS,
    "credential_changed": _ALWAYS,
    "credential_cleared": _ALWAYS,
    "credential_revoked": _ALWAYS,
    "config_disabled": _ALWAYS,
    "model_not_found": _ALWAYS,
    # a provider 403 triggers, the requester guard's (workflow/handlers.py) never; the ledger keeps no HTTP status
    "permission_denied": TakeoverRule(depends=NO_HTTP_STATUS),
}

#: Part B's row (R2 design §4.2, §4.6): a ``timeout`` of class ``no_response`` cut at the first-token wait (stop
#: ``first_token_wait`` or ``response_wait``) triggers; at runtime only when the unit's bundle froze ``routing.hang_cover``.
#: Such a stop exists only on a call hang cover cut, so the ledger (:func:`classify_failure`) reads this row too.
HANG_COVER_RULES: dict[str, TakeoverRule] = {
    "timeout": TakeoverRule(stops=frozenset({"first_token_wait", "response_wait"}), classes=frozenset({"no_response"})),
}

#: Every other provider error code: input or model problems, stops, the server's own machinery, probe and default
#: states. A takeover never happens on them, whatever their class or stop.
EXCLUDED_CODES: frozenset[str] = frozenset({
    "invalid_request", "unsupported_capability", "unknown", "bad_response",
    "simulation_forbidden", "runtime_unavailable",
    "model_default_missing", "model_snapshot_missing", "model_probe_required", "model_probe_pending", "model_probe_failed",
    "budget_exhausted", "context_over_budget", "cancelled", "lease_lost",
    # the server's own call counter (class connection, but a database problem) and its own control state (class local)
    "calls_unverifiable", "control_unavailable",
    "cad_worker_unavailable",
})

#: Trigger codes that are failures of the route itself (G8): after one, a later step on the same route is skipped.
#: After any other trigger code the next step is tried whatever its route.
ROUTE_FAILURE_CODES: frozenset[str] = frozenset({"network", "rate_limited", "timeout", "gateway_not_configured"})

#: Stops that make a route-failure code a failure of the model (owner decision RT7): a first-token cut after the gateway
#: answered (the response opened). The route is alive; the next step serves even on the same route. A cut before any
#: response (``response_wait``) stays a route failure.
MODEL_FAILURE_STOPS: frozenset[str] = frozenset({"first_token_wait"})

#: A person's stop (owner decision RT5): the request was stopped, so its last call ended ``cancelled``. Never a takeover
#: (an excluded code) and never a takeover's failure either: the ledger diagnostic and the administrators' view count it
#: apart, outside the final failures.
PERSON_STOP_CODES: frozenset[str] = frozenset({"cancelled"})

#: The failure class a code has when the ledger row stores none (``providers.base._CLASS_BY_CODE`` for the codes whose
#: rule reads the class). Kept here so the module stays standard library only.
_DEFAULT_CLASS = {"timeout": "no_response"}


def _hang_cover_row(code: str | None, failure_class: str | None, stop: str | None) -> bool:
    """Whether a failure matches part B's row (:data:`HANG_COVER_RULES`): its stop and its class (None: the code's)."""
    rule = HANG_COVER_RULES.get(code or "")
    return (rule is not None and stop in (rule.stops or frozenset())
            and (failure_class or _DEFAULT_CLASS.get(code or "")) in (rule.classes or frozenset()))


def classify_failure(code: str | None, failure_class: str | None, stop: str | None) -> Decision:
    """Whether the fallback would take over a call whose last attempt failed with ``code``.

    ``failure_class`` is the stored class (None: the code's default class); ``stop`` is ``error.retry.stopped`` (None:
    not recorded). An intermediate attempt (one that was retried) is not a final failure and must not be passed. Every
    stop ``deadline`` is ``no`` (no time left for a takeover). No answer is decided by the class alone: a code outside
    :data:`TAKEOVER_RULES` is ``no`` whatever its class. A stop ``first_token_wait`` / ``response_wait`` exists only on a
    call hang cover cut (R2 part B): part B's row (:data:`HANG_COVER_RULES`) answers ``yes``."""
    if _hang_cover_row(code, failure_class, stop):
        return "yes"
    rule = TAKEOVER_RULES.get(code or "")
    if rule is None or stop == "deadline":
        return "no"
    if rule.depends is not None:
        return "depends"
    if rule.classes is not None:
        cls = failure_class or _DEFAULT_CLASS.get(code or "")
        if cls not in rule.classes:
            return "no"
    if rule.stops is None:
        return "yes"
    if stop is None:
        return "stop_unrecorded"
    return "yes" if stop in rule.stops else "no"


def is_route_failure(code: str | None, stop: str | None = None) -> bool:
    """A trigger code that is a failure of the route itself (G8), unless its ``stop`` (why its retries stopped) is one of
    :data:`MODEL_FAILURE_STOPS` (RT7: a first-token cut after the gateway answered is the model's failure)."""
    return code in ROUTE_FAILURE_CODES and stop not in MODEL_FAILURE_STOPS


def is_person_stop(code: str | None) -> bool:
    """A person's stop (RT5): counted apart from the final failures, never a takeover."""
    return code in PERSON_STOP_CODES


def takeover_reason(code: str | None, failure_class: str | None, stop: str | None, http_status: int | None, *,
                    hang_cover: bool = False) -> str | None:
    """The reason code of a takeover when a unit's failure triggers one at runtime (routing R2 design §4.2), else None.

    Reads :data:`TAKEOVER_RULES`, the table the ledger's :func:`classify_failure` reads (one table, AC13); the reason is
    the failure's code. ``failure_class`` is the error's class (None: the code's default class); ``stop`` is why its
    retries stopped (``ProviderError.retry_stop``; None when the failure never went through the retry loop, e.g. a
    selection or credential failure); ``http_status`` is the provider's HTTP status when there was one. Where the ledger
    answers ``depends`` or ``stop_unrecorded``, the runtime decides:

    - every stop ``deadline`` is None (no time left for another model);
    - ``permission_denied`` triggers only with an ``http_status`` (a provider 403), never from the requester guard;
    - a rule that names stops needs one of them: an unknown stop is None (it may hide a deadline);
    - no answer is decided by the class alone: a code outside the table is None whatever its class.

    ``hang_cover`` is the bundle's frozen ``routing.hang_cover`` (part B, design §4.6): with it, part B's row
    (:data:`HANG_COVER_RULES`: a ``timeout`` of class ``no_response`` cut with stop ``first_token_wait`` or
    ``response_wait``) triggers too; without it a hang never takes over (AC14)."""
    if hang_cover and _hang_cover_row(code, failure_class, stop):
        return code
    rule = TAKEOVER_RULES.get(code or "")
    if rule is None or stop == "deadline":
        return None
    if rule.depends is not None and not (rule.depends == NO_HTTP_STATUS and http_status is not None):
        return None
    if rule.classes is not None and (failure_class or _DEFAULT_CLASS.get(code or "")) not in rule.classes:
        return None
    if rule.stops is not None and stop not in rule.stops:
        return None
    return code


# --- provider route identity (parent design §3.6, owner decision RT4) ----------------------------------------------------

#: The provider kind whose route follows the key (``providers/gemini_routing.ROUTED_KIND``).
ROUTED_KIND = "gemini_openai_compatible"
#: The host part of a configuration that sets no ``base_url`` (the vendor's default endpoint).
VENDOR = "vendor"
#: The route-class part of a key-routed configuration without a connection test of its current version.
UNKNOWN_ROUTE = "unknown"


def base_url_host(url: str | None) -> str | None:
    """The host of a base URL, lower case, without scheme, port, path, query or user info; None when unset or not
    parseable. A URL without a scheme is read as ``//<url>``."""
    value = (url or "").strip()
    if not value:
        return None
    try:
        host = urlsplit(value if "://" in value else f"//{value}").hostname
    except ValueError:  # e.g. an unbalanced IPv6 bracket
        return None
    return host or None


def credential_ref(source: str | None, secret_ref: str | None, config_id: str | None) -> str:
    """The non-secret reference of a configuration's key: ``env:<NAME>`` / ``file:<path>`` for a reference held in the
    configuration (``secret_ref``), ``direct:<config id>`` for a key stored in the database (two direct keys are never
    compared: no fingerprint is read), ``none:<config id>`` when there is no reference."""
    if source == "direct":
        return f"direct:{config_id}"
    ref = (secret_ref or "").strip()
    scheme, _, target = ref.partition(":")
    if scheme in ("env", "file") and target:
        return f"{scheme}:{target}"
    return f"none:{config_id}"


def env_name(secret_ref: str | None) -> str | None:
    """The environment variable name of an ``env:NAME`` reference (never its value); None for any other reference."""
    scheme, _, target = (secret_ref or "").strip().partition(":")
    return target if scheme == "env" and target else None


def route_parts(provider: str, base_url: str | None, route_class: str | None, *,
                credential: str | None = None) -> list[str]:
    """The parts a route id hashes. A key-routed configuration: its kind and route class (``official`` / ``gateway`` of
    the last connection test of its current version, else ``unknown``); any other kind: its kind and the ``base_url``
    host (``vendor`` when none). With ``credential`` (:func:`credential_ref`) the reference is appended, so two keys on
    one host are two routes (RT4)."""
    if provider == ROUTED_KIND:
        parts = [provider, route_class if route_class in ("official", "gateway") else UNKNOWN_ROUTE]
    else:
        parts = [provider, base_url_host(base_url) or VENDOR]
    if credential is not None:
        parts.append(credential)
    return parts


def route_id(parts: list[str]) -> str:
    """The opaque route id: the first 16 hex characters of SHA-256 of the compact JSON of ``parts``."""
    blob = json.dumps(list(parts), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def current_route_class(last_test: object, config_version: int | None) -> str | None:
    """The route class (``official`` / ``gateway``) of the connection test of the configuration's current version; None
    when there is no test, the test belongs to another version, or it names no known class (a probe older than the route
    field, R0 U7). The routing-readiness diagnostic and routing R1's route id both read it, so the rule exists once."""
    if not isinstance(last_test, dict) or last_test.get("config_version") != config_version:
        return None
    route = last_test.get("route")
    return route if route in ("official", "gateway") else None


def config_route_id(provider: str, base_url: str | None, last_test: object, config_version: int | None, *,
                    source: str | None, secret_ref: str | None, config_id: str | None) -> str:
    """The route id routing stores and compares (routing R1 design §6, owner decision RT4): the provider kind, the host or
    route class, and the key reference (:func:`credential_ref`), so two keys on one host are two routes. Two stored
    (direct) keys always count as two routes: no key or fingerprint is read."""
    return route_id(route_parts(provider, base_url, current_route_class(last_test, config_version),
                                credential=credential_ref(source, secret_ref, config_id)))


# --- routing R1: routed kinds, slot owners and kind needs (routing R1 design §3) -------------------------------------------

#: The kinds that get an allowed list: the eight with a unit in the parent design §5.2, in the order of
#: ``evaluation.kinds.KINDS``. ``collab_review`` (no slot) and ``other`` (D6) get none. Equal to ``models.ROUTING_KINDS``.
ROUTED_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "main_agent",
                "design_planning", "spec_extraction")

#: slot -> the kind whose list sets that slot's ``default_for`` (D7, parent design §3.2). Each owner is a kind whose only
#: slot is this one.
SLOT_OWNER: dict[str, str] = {"assistant": "main_agent", "modeling": "part_model", "planning": "spec_extraction",
                              "intake": "drawing_reading"}

#: kind -> what a model needs for the kind beyond the readiness of its slots: ``tools`` (the declared capability),
#: ``tool_family`` (a provider kind the tool agent speaks to, ``services/orchestrator.py:orchestrator_runtime``) and
#: ``vision`` (a drawing is an image, ``workflow/handlers.py``). A kind not named needs nothing more.
KIND_NEEDS: dict[str, tuple[str, ...]] = {"main_agent": ("tools", "tool_family"), "drawing_to_model": ("vision",),
                                          "drawing_reading": ("vision",)}

#: A pinned copy of ``ai/harness/tool_agent.TOOL_FAMILIES`` (a test keeps them equal): importing the tool agent loads
#: pydantic-ai into an admin read. Every provider kind is a tool family today.
TOOL_FAMILIES = ("openai", "openai_compatible", "gemini", "gemini_openai_compatible")


def kind_needs_missing(kind: str, provider: str | None, capabilities: object) -> list[str]:
    """The issue codes of the kind's needs a configuration does not meet, in :data:`KIND_NEEDS` order:
    ``kind_needs_tools``, ``kind_needs_tool_family``, ``kind_needs_vision``; empty for a kind with no needs.
    ``capabilities`` is the stored capability dict of the configuration."""
    caps = capabilities if isinstance(capabilities, dict) else {}
    missing = []
    for need in KIND_NEEDS.get(kind, ()):
        ok = provider in TOOL_FAMILIES if need == "tool_family" else bool(caps.get(need))
        if not ok:
            missing.append(f"kind_needs_{need}")
    return missing


# --- routing R2: the kind of an operation, the minimum start of a step (R2 design §3.1, §4.1) ----------------------------

#: The routed kinds whose unit is a CAD modeling loop: those whose slots include ``modeling``
#: (``evaluation.kinds.SLOTS_OF_KIND``; a test keeps them equal). A takeover needs more time left to start their next
#: step (:data:`MIN_START_S`).
MODELING_KINDS: frozenset[str] = frozenset({"part_model", "drawing_to_model", "assembly"})

#: kind -> the seconds a unit must still have, beyond ``ai/retry.MIN_ATTEMPT_S``, for a takeover to start its next step
#: (R2 design §4.1 (c); *proposed*: 60 for the modeling kinds, 5 for the others).
MIN_START_S: dict[str, int] = {kind: 60 if kind in MODELING_KINDS else 5 for kind in ROUTED_KINDS}

#: Routing R2 part B (hang cover, design §4.6; *proposed*, Q9): the longest wait for a request's first output on the step
#: a unit started on, when its bundle froze ``routing.hang_cover`` and a next step could take over
#: (``ModelProvider.first_token_wait_s``). A request cut at it is never sent again; the unit's next step takes over.
FIRST_TOKEN_WAIT_S = 180.0

#: Part B: kind -> the seconds the step a unit started on leaves for its next step (design §4.6; *proposed*, Q9: 300 for
#: the modeling kinds, 60 for the others): the step runs inside ``retry.deadline_scope(its deadline - reserve)``
#: (``services.routing_takeover.Unit.kept_time``); the main agent's step-1 ``max_duration_s`` is shortened by it.
HANG_RESERVE_S: dict[str, int] = {kind: 300 if kind in MODELING_KINDS else 60 for kind in ROUTED_KINDS}

#: The kind of an operation that freezes or reads no chain of its own (R2 design §3.1, D6).
OTHER_KIND = "other"

#: operation kind -> its routed kind, for the operations whose kind does not depend on their sources (R2 design §3.1).
#: Not named, so ``other``: ``task_draft``, ``workflow_edit``, ``workflow_create`` (D6), and ``drawing_generate``, whose
#: entry is the ``modeling`` slot (``services/assistant.OP_PURPOSE``) while its evaluation kind ``drawing_2d`` has only
#: the ``assistant`` slot: no chain of that kind could serve it.
_KIND_OF_OPERATION: dict[str, str] = {
    "ask": "main_agent",
    "drafting_create": "drawing_2d", "drafting_modify": "drawing_2d",
    "assembly_create": "assembly", "assembly_modify": "assembly",
    "spec_extract": "spec_extraction",
    "drawing_intake": "drawing_reading",
    "drawing_reconstruct": "drawing_to_model",
}
#: The model operations: ``drawing_to_model`` when they name a drawing file, else ``part_model``.
_MODEL_OPERATIONS = ("model_create", "model_modify")


def kind_of_operation(op_kind: str | None, target: object, references: object, *, turn: bool = False) -> str:
    """The routed kind whose frozen chain serves an operation (R2 design §3.1), or ``other`` (no chain of its own).

    A main-agent turn (``turn``; today an ``ask`` operation, ``services/orchestrator.is_turn``) and an ``ask`` are
    ``main_agent``. ``model_create`` / ``model_modify`` are ``drawing_to_model`` when their ``target`` or one of their
    ``references`` is a ``file_version`` (the gate of ``workflow/handlers._assistant_drawing``), else ``part_model``.
    ``target`` is the request's target dict (or None), ``references`` its list of reference dicts (or None)."""
    if turn:
        return "main_agent"
    if op_kind in _MODEL_OPERATIONS:
        refs = references if isinstance(references, (list, tuple)) else ()
        named = any(isinstance(r, dict) and r.get("kind") == "file_version" for r in (target, *refs))
        return "drawing_to_model" if named else "part_model"
    return _KIND_OF_OPERATION.get(op_kind or "", OTHER_KIND)
