"""The identity of the request an AI call belongs to, kept in a context variable and stamped onto each call record.

A request root (an assistant operation, a workflow node attempt, a spec extraction, a recognition page, a collaboration
attempt, ...) enters :func:`scope` before it makes model calls. :class:`~app.ai.trace.Tracer` and the tool agent call
:func:`stamp` once per logical call; the stamp travels with the call record (``AiCallRecord.identity``, never dumped)
and ``services.ai.record_calls`` writes it once into the ``ai_calls`` identity columns.

Pure module: no database, no import of ``app.models``. ``call_scope`` is ``live`` for user work; evaluation work runs
in a non-live scope (the evaluation queue's jobs, ``app/evaluation/executors.py``; the offline benchmark's
``fixed_case`` calls), and such a call is never visible in a user's figures.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from . import roles


@dataclass(frozen=True)
class CallIdentity:
    request_kind: str | None
    root_request_id: uuid.UUID | None
    execution_policy: str | None
    call_scope: str = "live"
    eval_job_id: uuid.UUID | None = None
    #: A role a call site names where purpose, schema and prompt are shared with another role (``roles.HINT_ROLES``).
    role_hint: str | None = None


_IDENTITY: ContextVar[CallIdentity | None] = ContextVar("partroute_call_identity", default=None)

#: The write-once identity columns of ``ai_calls`` (``call_scope`` is written separately: it may leave ``live``).
IDENTITY_COLUMNS = ("role", "is_repair", "slot", "config_version", "execution_policy", "request_kind", "root_request_id",
                    "eval_job_id", "chain_step")


@contextmanager
def scope(identity: CallIdentity | None) -> Iterator[None]:
    """Calls made in this context (and in contexts copied from it, e.g. ``contextvars.copy_context``) belong to
    ``identity``. Restored on exit, also after a failure."""
    token = _IDENTITY.set(identity)
    try:
        yield
    finally:
        _IDENTITY.reset(token)


@contextmanager
def hint(role: str) -> Iterator[None]:
    """The current identity with ``role_hint`` set: a call site tells apart two roles that share purpose and schema."""
    base = _IDENTITY.get() or CallIdentity(request_kind=None, root_request_id=None, execution_policy=None)
    token = _IDENTITY.set(replace(base, role_hint=role))
    try:
        yield
    finally:
        _IDENTITY.reset(token)


def current() -> CallIdentity | None:
    return _IDENTITY.get()


def stamp(provider: Any, *, purpose: str, schema_name: str | None = None, prompt_version: str | None = None,
          harness_role: str | None = None) -> dict[str, Any]:
    """The identity of one logical call: its role (and whether it is a repair) from the role map, the model slot and
    configuration version of the provider that serves it, and the request it belongs to (the current scope; a call made
    outside any scope is a live call of no known request). ``slot`` is null for collaboration roles (they run on an
    agent profile's own model) and for a provider that was not built from a frozen purpose. ``chain_step`` is the routing
    R2 chain step the provider serves (null unless a converted place built it from a version-2 chain)."""
    cur = _IDENTITY.get()
    role, is_repair = roles.resolve(purpose, schema_name=schema_name, prompt_version=prompt_version,
                                    harness_role=harness_role, hint=cur.role_hint if cur else None)
    config = getattr(provider, "config", None)
    has_config = getattr(provider, "config_id", None) is not None
    return {
        "role": role,
        "is_repair": is_repair,
        "slot": None if role in roles.COLLAB_ROLES else getattr(provider, "frozen_slot", None),
        "config_version": getattr(config, "config_version", None) if has_config else None,
        "execution_policy": cur.execution_policy if cur else None,
        "request_kind": cur.request_kind if cur else None,
        "root_request_id": cur.root_request_id if cur else None,
        "call_scope": cur.call_scope if cur else "live",
        "eval_job_id": cur.eval_job_id if cur else None,
        "chain_step": _chain_step(provider),
    }


def _chain_step(provider: Any) -> int | None:
    """The routing R2 chain step the provider serves (``ModelProvider.chain_step``, set by
    ``services.routing_takeover.Unit.provider``): an integer 1-3, else None (a version-1 bundle, the flag off, a reader not
    converted to the chain, or anything that is not a step number)."""
    step = getattr(provider, "chain_step", None)
    return step if isinstance(step, int) and not isinstance(step, bool) and 1 <= step <= 3 else None


def stamp_record(data: dict[str, Any]) -> dict[str, Any]:
    """The identity of a call record that carries no stamp (a writer outside the Tracer, or a record rebuilt from its
    dump): the role from the map using the record's purpose, schema name and prompt version; the slot and the
    configuration version are unknown (null); the request fields come from the context active at write time."""
    request = data.get("request") or {}
    prompt = request.get("system_prompt") if isinstance(request.get("system_prompt"), dict) else {}
    cur = _IDENTITY.get()
    role, is_repair = roles.resolve(str(data.get("purpose") or ""), schema_name=request.get("schema_name"),
                                    prompt_version=prompt.get("version"), hint=cur.role_hint if cur else None)
    return {
        "role": role, "is_repair": is_repair, "slot": None, "config_version": None,
        "execution_policy": cur.execution_policy if cur else None,
        "request_kind": cur.request_kind if cur else None,
        "root_request_id": cur.root_request_id if cur else None,
        "call_scope": cur.call_scope if cur else "live",
        "eval_job_id": cur.eval_job_id if cur else None,
        "chain_step": None,
    }
