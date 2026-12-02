"""Step and model-call records shared by the agents.

``AgentStep`` rows go into ``node_runs.steps`` (design.md §8); ``AiCallRecord``
rows map 1:1 onto the ``ai_calls`` table (§4). Both are JSON-safe via
``model_dump(mode="json")`` and never contain keys or attachment bytes.

Generation reliability J (.trellis/tasks/archive/2026-10/10-13-generation-reliability/design.md §2.1): :meth:`Tracer.model_call` is one
logical call that makes up to ``retry.MAX_ATTEMPTS`` real requests — transient failure classes only, with backoff /
Retry-After, every attempt checked against the call limits first (ai/retry.py). Each request is its own record with
``request.unit`` and ``request.attempt``; a failed attempt's partial output is never part of the next request.

Each record also goes, as soon as its request finished, to the sink of the current :func:`record_scope` (the workflow
engine writes it durably for its node attempt, X15). Its ``id`` is its ai_calls row: recording it again is that row.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from . import call_identity, retry
from .team_prompt import check_prompt_budget, compose_role_prompt, current_team_snapshot, role_for_schema
from .providers.base import ImagePart, Message, ModelProvider, ProviderError, StructuredResult, clip

StepKind = Literal["prompt", "model_call", "validation", "build", "check", "repair", "compile", "draft_recovery"]

MAX_MESSAGE_CHARS = 20_000
MAX_RESPONSE_CHARS = 60_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AgentStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: StepKind
    ok: bool
    detail: dict[str, Any] = Field(default_factory=dict)
    started_at: str
    duration_ms: int = 0


class AiCallRecord(BaseModel):
    """One provider call, shaped for the ``ai_calls`` table.

    ``error`` is a short "code: message" string; ``error_code`` repeats the
    code for filtering. ``request`` holds a prompt summary (system prompt by
    version + hash, user/assistant turns clipped, attachment metadata) and, since J, the logical work unit
    (``unit``) and the attempt number (``attempt``, from 1). ``failure_class`` / ``retry`` (J): the class of a failed
    request and what came next (``{"in_s": wait before the next attempt}`` or ``{"stopped": why it was not retried}``).
    """

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))  # its ai_calls row (services.ai.record_calls)
    model_config_id: str | None
    provider: str
    model_id: str
    purpose: str
    request: dict[str, Any]
    response: dict[str, Any] | None = None
    status: Literal["ok", "error"]
    error: str | None = None
    error_code: str | None = None
    latency_ms: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    simulated: bool = False
    created_at: str
    # Provider request id of a FAILED call when the provider reported one (successful calls keep it in
    # ``response["request_id"]``); stored with the error so the run ledger can show it.
    request_id: str | None = None
    failure_class: str | None = None
    retry: dict[str, Any] | None = None
    # BHD1 C33: the whole content of each message the audit cut (its ``sha256`` → text), never in the dump; the writer of
    # the row stores it as a blob and names it ``full_blob`` (services.ai.record_calls)
    full_messages: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    # The identity of the request this call belongs to (role, slot, policy, request kind, ...: ``call_identity.stamp``),
    # stamped once per logical call. Never in a dump or a payload; ``services.ai.record_calls`` writes it once into the
    # ``ai_calls`` identity columns.
    identity: dict[str, Any] = Field(default_factory=dict, exclude=True, repr=False)


#: Where each finished request's record also goes at once (:func:`record_scope`).
_SINK: ContextVar[Callable[[AiCallRecord], None] | None] = ContextVar("partroute_call_sink", default=None)


@contextmanager
def record_scope(sink: Callable[[AiCallRecord], None] | None) -> Iterator[None]:
    """Every request a tracer makes in this context (its worker threads included, ``contextvars.copy_context``) is
    also handed to ``sink`` as soon as it finished."""
    token = _SINK.set(sink)
    try:
        yield
    finally:
        _SINK.reset(token)


class _StepHandle:
    def __init__(self) -> None:
        self.ok = True
        self.detail: dict[str, Any] = {}


class _Retry(Exception):
    """Internal: the attempt failed transiently; another one follows after ``delay`` seconds."""

    def __init__(self, delay: float) -> None:
        super().__init__(delay)
        self.delay = delay


class Tracer:
    """Collects steps and call records for one agent run.

    ``limits`` / ``unit``: the call limits and the logical work unit of every call of this tracer. When not given, the
    ones of the current scope (``retry.limits_scope``, set by the workflow engine; ``retry.unit_scope``, set by a
    caller that runs work units), else no limits and the call's purpose as its unit."""

    def __init__(self, *, limits: retry.CallLimits | None = None, unit: str | None = None) -> None:
        self.steps: list[AgentStep] = []
        self.calls: list[AiCallRecord] = []
        self.limits = limits
        self.unit = unit
        self._full: dict[str, dict[str, str]] = {}  # call_id -> the cut messages' whole content (C33)
        self._identity: dict[str, dict[str, Any]] = {}  # call_id -> the call's identity stamp (call_identity.stamp)

    @contextmanager
    def step(self, kind: StepKind) -> Iterator[_StepHandle]:
        handle = _StepHandle()
        started_at, t0 = _now(), time.monotonic()
        try:
            yield handle
        except BaseException:
            handle.ok = False
            raise
        finally:
            self.steps.append(
                AgentStep(kind=kind, ok=handle.ok, detail=handle.detail, started_at=started_at,
                          duration_ms=int((time.monotonic() - t0) * 1000))
            )

    def model_call(
        self,
        provider: ModelProvider,
        *,
        purpose: str,
        system: str,
        system_version: str,
        messages: list[Message],
        json_schema: dict[str, Any],
        schema_name: str,
        images: list[ImagePart] | None = None,
        temperature: float | None = None,
        timeout_s: float = 60,
        unit: str | None = None,
    ) -> StructuredResult:
        """One logical call: up to ``retry.MAX_ATTEMPTS`` requests, each recorded as a ``model_call`` step and an ai_calls
        row (``request.unit``, ``request.attempt``). Only transient failure classes are retried. Before every attempt
        the limits are checked; a stop raises ProviderError ``cancelled`` / ``lease_lost`` / ``budget_exhausted``
        without a request (a step records it, no ai_calls row). ProviderError propagates after the records are
        written, with ``attempts`` set.

        RC11-A04: every row of the call carries its ``request.call_id`` and ``request.http_attempt`` (from 1, over the
        whole call): a request the provider adapter recovered from (a rejected parameter or schema mode,
        ``http_attempts``) is its own failed row, with ``retry.fallback`` saying what was sent instead."""
        system, team = compose_role_prompt(system, snapshot=current_team_snapshot(), role=role_for_schema(schema_name))
        budget = None
        if team:
            budget = check_prompt_budget(getattr(provider, "config", None), system, "\n".join(m.content for m in messages),
                                         json_schema, images=len(images or []))
        limits = self.limits or retry.current_limits()
        unit = unit or self.unit or retry.current_unit() or purpose
        base_request = {
            "call_id": str(uuid.uuid4()),
            "schema_name": schema_name,
            "schema_sha256": _sha(json.dumps(json_schema, sort_keys=True)),
            "system_prompt": {"version": system_version, "sha256": _sha(system), "chars": len(system)},
            "messages": [audit_message(m) for m in messages],
            "attachments": [i.summary() for i in images or []],
            "temperature": temperature,
        }
        self._full[base_request["call_id"]] = {a["sha256"]: m.content for m, a in zip(messages, base_request["messages"])
                                              if a.get("truncated")}
        self._identity[base_request["call_id"]] = call_identity.stamp(
            provider, purpose=purpose, schema_name=schema_name, prompt_version=system_version)
        if team:
            base_request["engineering_team"] = team
            base_request["context_budget"] = budget
        route = getattr(provider, "route", None)
        if route in ("official", "gateway"):  # key-routed providers: the route class only, never the endpoint or key
            base_request["route"] = route
        attempt = 0
        cut: ProviderError | None = None  # a limit reached before / during the wait for the next attempt
        while True:
            attempt += 1
            stop = cut or (limits.take(unit) if limits is not None else None)
            if stop is not None:
                with self.step("model_call") as st:
                    st.ok = False
                    st.detail = {"purpose": purpose, "unit": unit, "attempt": attempt, "stopped": True,
                                 "error": {"code": stop.code, "message": clip(stop.message, 300), "failure_class": stop.failure_class}}
                stop.attempts = attempt - 1
                raise stop
            call_timeout = limits.cap_timeout(timeout_s) if limits is not None else timeout_s
            request = {**base_request, "timeout_s": call_timeout, "unit": unit, "attempt": attempt}
            try:
                return self._attempt(provider, purpose=purpose, system=system, messages=messages, json_schema=json_schema,
                                     schema_name=schema_name, images=images, temperature=temperature, timeout_s=call_timeout,
                                     request=request, limits=limits)
            except _Retry as r:
                guard = provider.check_live if getattr(provider, "_guard", None) is not None else None
                halt = retry.wait(r.delay, limits, check=guard)
                cut = halt.error() if halt is not None else None

    def _attempt(self, provider: ModelProvider, *, purpose: str, system: str, messages: list[Message], json_schema: dict[str, Any],
                 schema_name: str, images: list[ImagePart] | None, temperature: float | None, timeout_s: float,
                 request: dict[str, Any], limits: retry.CallLimits | None) -> StructuredResult:
        """One real request — always the same messages: nothing of a failed attempt is carried into the next one."""
        created_at = _now()
        # The row's own created_at is the time its transaction began (several calls of a stage share it); progress
        # timelines order calls by when they really started.
        request = {**request, "started_at": created_at}
        t0 = time.monotonic()
        attempt = int(request["attempt"])
        with self.step("model_call") as st:
            st.detail = {"purpose": purpose, "provider": provider.provider_name, "model_id": provider.model_id,
                         "turns": len(messages), "attachments": len(images or []), "unit": request["unit"], "attempt": attempt}
            try:
                # The provider's in-flight watcher must see this exact caller's limits, including
                # explicit Tracer.limits. Scope restoration preserves an enclosing caller's context.
                with retry.limits_scope(limits), retry.activity_request(purpose):  # RC10-A03: in flight on the request
                    res = provider.generate_structured(
                        system, messages, json_schema, schema_name=schema_name, images=images,
                        temperature=temperature, timeout_s=timeout_s,
                    )
            except ProviderError as e:
                request = self._rejected(provider, purpose, request, e.http_attempts, created_at)
                st.ok = False
                delay, why = retry.next_delay(e, attempt, limits)
                after: dict[str, Any] = {"in_s": delay} if delay is not None else {"stopped": why}
                st.detail["error"] = {"code": e.code, "message": clip(e.message, 300), "retryable": e.retryable,
                                      "failure_class": e.failure_class, "retry": after}
                self._record(AiCallRecord(
                    model_config_id=provider.config_id, provider=provider.provider_name,
                    model_id=provider.model_id, purpose=purpose, request=request, response=None,
                    status="error", error=f"{e.code}: {clip(e.message, 500)}", error_code=e.code,
                    simulated=provider.simulated, created_at=created_at, request_id=getattr(e, "request_id", None),
                    # also for failures (a timeout shows how long it ran); the rejected requests have their own rows
                    latency_ms=max(0, int((time.monotonic() - t0) * 1000) - sum(a["latency_ms"] for a in e.http_attempts)),
                    tokens_in=e.tokens_in, tokens_out=e.tokens_out,
                    failure_class=e.failure_class, retry=after,
                ))
                if delay is not None:
                    raise _Retry(delay) from None
                e.attempts = attempt
                e.retry_stop = why  # routing R2: why it was not retried (the takeover rule reads it)
                raise
            request = self._rejected(provider, purpose, request, res.http_attempts, created_at)
            st.ok = res.data is not None
            st.detail.update({
                "latency_ms": res.latency_ms, "tokens_in": res.tokens_in, "tokens_out": res.tokens_out,
                "structured_mode": res.structured_mode, "simulated": res.simulated,
            })
            if res.parse_error:
                st.detail["parse_error"] = clip(res.parse_error, 200)
            if res.notes:
                st.detail["notes"] = [clip(n, 200) for n in res.notes]
            self._record(AiCallRecord(
                model_config_id=provider.config_id, provider=provider.provider_name,
                model_id=res.model_id, purpose=purpose, request=request,
                response=response_summary(res), status="ok", latency_ms=res.latency_ms,
                tokens_in=res.tokens_in, tokens_out=res.tokens_out, simulated=res.simulated,
                created_at=created_at,
            ))
            return res

    def _rejected(self, provider: ModelProvider, purpose: str, request: dict[str, Any], attempts: list[dict[str, Any]],
                  created_at: str) -> dict[str, Any]:
        """Record the requests a provider adapter recovered from (each a failed row of this call; no usage is known) and
        return the request summary of the call's next HTTP request (its ``http_attempt``)."""
        number = 1 + sum(1 for c in self.calls if c.request.get("call_id") == request["call_id"])
        for a in attempts:
            self._record(AiCallRecord(
                model_config_id=provider.config_id, provider=provider.provider_name, model_id=provider.model_id,
                purpose=purpose, request={**request, "http_attempt": number, "mode": a["mode"], "started_at": a["started_at"]},
                status="error", error=a["error"], error_code=a["error_code"], latency_ms=a["latency_ms"],
                request_id=a["request_id"], failure_class=a["failure_class"], retry={"fallback": a["then"]},
                simulated=provider.simulated, created_at=created_at))
            number += 1
        if attempts:  # the next request was sent when the last rejection came back
            last = attempts[-1]
            sent = datetime.fromisoformat(last["started_at"]) + timedelta(milliseconds=last["latency_ms"])
            request = {**request, "started_at": sent.isoformat(timespec="milliseconds")}
        return {**request, "http_attempt": number}

    def _record(self, call: AiCallRecord) -> None:
        call.full_messages = self._full.get(call.request.get("call_id"), {})
        call.identity = self._identity.get(call.request.get("call_id"), {})
        self.calls.append(call)
        if (sink := _SINK.get()) is not None:
            sink(call)


def response_summary(res: StructuredResult) -> dict[str, Any]:
    out: dict[str, Any] = {
        "structured_mode": res.structured_mode,
        "finish_reason": res.finish_reason,
        "request_id": res.request_id,
        "notes": res.notes,
    }
    if res.first_token_ms is not None:  # streamed calls: time to the first text piece (S1)
        out["first_token_ms"] = res.first_token_ms
    if res.tokens_in_cached is not None:  # the cached part of tokens_in, when the provider reported it
        out["tokens_in_cached"] = res.tokens_in_cached
    raw = json.dumps(res.data, ensure_ascii=False) if res.data is not None else None
    if raw is not None and len(raw) <= MAX_RESPONSE_CHARS:
        out["data"] = res.data
    else:
        out["text"] = clip(res.text, MAX_RESPONSE_CHARS)
    if res.parse_error:
        out["parse_error"] = res.parse_error
    return out


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def audit_message(m: Message) -> dict[str, Any]:
    """AC40: one request message as the call audit keeps it. Up to :data:`MAX_MESSAGE_CHARS` it is the content; a longer
    one is cut for the audit only (the provider was sent it whole) and says so: ``truncated``, ``original_length`` and
    the ``sha256`` of the original, so a copy rebuilt elsewhere can be proved to be what was sent. ``reconstruction`` is
    ``unknown`` (never "the provider got less") until the row's writer stores the whole user turn as a blob (BHD1 C33:
    ``full_blob``, :func:`app.services.ai.record_calls`; the record carries it in ``AiCallRecord.full_messages``)."""
    content = m.content or ""
    if len(content) <= MAX_MESSAGE_CHARS:
        return {"role": m.role, "content": content}
    return {"role": m.role, "content": clip(content, MAX_MESSAGE_CHARS), "truncated": True, "original_length": len(content),
            "sha256": _sha(content), "reconstruction": "unknown"}


# --- usage of a set of requests (RC11-A05) ---------------------------------------------------------------------------

UsageKind = Literal["known", "unknown", "estimated"]


def usage_kind(tokens_in: int | None, tokens_out: int | None, *, estimated: bool = False) -> UsageKind:
    """``estimated``: an interrupted request counted at its worst case (``response.worst_case``); ``known``: the provider
    reported both counts; else ``unknown`` (a missing count is never 0)."""
    if estimated:
        return "estimated"
    return "known" if tokens_in is not None and tokens_out is not None else "unknown"


def is_estimate(response: Any) -> bool:
    """A row's tokens are a worst-case estimate (harness/tool_agent ``_interrupted``), not provider-reported usage."""
    return isinstance(response, dict) and bool(response.get("worst_case"))


@dataclass
class Usage:
    """Model usage of a set of requests: provider-reported counts summed per dimension (``known_in`` / ``known_out``),
    ``unknown_calls`` requests missing a count, ``estimated_calls`` requests counted at their worst case (budgets may use
    the estimate; it is never known usage). ``tokens_in`` / ``tokens_out`` are totals only while every request reported
    that count, else None (unknown, never a partial sum). Simulated requests are no usage: callers leave them out."""

    known_in: int = 0
    known_out: int = 0
    unknown_calls: int = 0
    estimated_calls: int = 0
    complete_in: bool = True
    complete_out: bool = True

    def add(self, tokens_in: int | None, tokens_out: int | None, *, estimated: bool = False) -> UsageKind:
        kind = usage_kind(tokens_in, tokens_out, estimated=estimated)
        if kind == "estimated":
            self.estimated_calls += 1
            self.complete_in = self.complete_out = False
            return kind
        self.known_in += tokens_in or 0
        self.known_out += tokens_out or 0
        self.complete_in &= tokens_in is not None
        self.complete_out &= tokens_out is not None
        self.unknown_calls += kind == "unknown"
        return kind

    def merge(self, other: Usage) -> None:
        self.known_in += other.known_in
        self.known_out += other.known_out
        self.unknown_calls += other.unknown_calls
        self.estimated_calls += other.estimated_calls
        self.complete_in &= other.complete_in
        self.complete_out &= other.complete_out

    @property
    def tokens_in(self) -> int | None:
        return self.known_in if self.complete_in else None

    @property
    def tokens_out(self) -> int | None:
        return self.known_out if self.complete_out else None

    def out(self) -> dict[str, int]:
        return {"known_in": self.known_in, "known_out": self.known_out, "unknown_calls": self.unknown_calls,
                "estimated_calls": self.estimated_calls}

    @classmethod
    def of(cls, calls: Iterable[Any]) -> Usage:
        """The usage of call records (:class:`AiCallRecord` or their dicts), simulated ones left out."""
        usage = cls()
        for c in calls:
            data = c.model_dump() if hasattr(c, "model_dump") else dict(c)
            if not data.get("simulated"):
                usage.add(data.get("tokens_in"), data.get("tokens_out"), estimated=is_estimate(data.get("response")))
        return usage
