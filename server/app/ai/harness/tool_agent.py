"""tool_agent executor: Pydantic AI in process (docs/agent/README.zh-CN.md §4.4; execution-layer design §6.1).

Every framework import lives in this file. The rules it keeps:

- Model: native ``GoogleModel`` or ``OpenAIChatModel`` built from the adapter the server resolved from
  the role's frozen snapshot: the address, model id and key come from there (never from OPENAI_* variables), and
  ``provider.check_live()`` (W1 live restrictions) runs before every model request.
- ``strict=False`` on every tool and output tool (AI HUB's strict mode scrambles unions); flat argument models from the
  registry; the arguments are checked by ``run_tool`` (P2), a bad call comes back to the model as an ``ok=false`` /
  ``invalid_args`` result.
- ``agent.iter()`` node by node; every model request is streamed (``node.stream``; AI HUB cuts non-streamed answers at
  ~120 s) with the S1 limits (60 s idle after the first chunk, the attempt deadline overall); routing R2 part B: on a
  provider with ``first_token_wait_s`` (a unit's covered step) a request waits at most that long for its first output
  until the attempt received any, and a cut is ``timeout`` / ``no_response`` with stop ``first_token_wait`` (RT7: the
  try's HTTP response came, ``_Http.answered``; else ``response_wait``), never sent again (``AttemptResult.failure``, so
  the turn's unit can take over). Before every node:
  ``ctl.alive()``, also checked independently of stream arrivals once per second. After every response:
  ``ctl.record_model_call`` (an ai_calls row at once) and the timeline events.
- Limits: ``request_limit`` = max_steps, ``tool_calls_limit`` from the profile options; ``max_total_tokens`` is checked
  here after each response was recorded (the framework's ``total_tokens_limit`` would raise at the end of the stream
  and drop the response that crossed it, already billed); the cost cap is the profile pricing's (checked by
  ``alive()``), never the framework's price table.
- ``deliver`` / ``report_blocked`` are output tools; a delivery is checked with the same ``deliverable_problems`` as the
  native loop and a problem goes back to the model (``ModelRetry``) instead of costing a repair.
- Writing tools run one after another (``sequential``); read-only tools may overlap.
- P4 roles: a review / pre-review attempt finishes with ``submit_review`` (the ReviewReply, checked with the native
  path's ``review_problems``), the AI workspace ask agent with ``final_answer`` (the AskReply), the AI-native main agent
  (``orchestrator``) with ``reply`` (the OrchestratorReply); they come back as ``AttemptResult.output`` and their callers
  validate, record and show them. ``spec.instructions`` / ``spec.user_message`` carry those roles' prompts; model calls
  are recorded under the role's purpose.
- Errors: the native exception behind framework wrappers uses the provider's redacted error mapper.
  A turn cut off without usage counts at its worst case. A request whose stream failed before its response completed
  (no tool of it ran) is sent again under ``ai/retry.py`` (``_Resend``): transient classes only, bounded tries with
  backoff inside the request's deadline, ``alive()`` and ``check_live()`` before the next try; every try is an
  ai_calls row (``request.attempt``, ``failure_class``, ``retry``) and a resend is a ``retry`` system event.
- Output limit: the Chat Completions gateway kinds get the model's known output budget (``limits.output_token_limit``)
  in every request, because a gateway's own default (8,192 tokens on AI HUB, reasoning included) cuts off a turn's
  tool call (PROVIDER_NOTES "Output limit"). A server that refuses the parameter gets the request once more at once
  without it, and the rest of the attempt sends none. Native Gemini and official OpenAI send no limit.
- One ``asyncio.run`` per attempt on the worker thread; ``model_factory`` is the seam tests use (``FunctionModel``).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, ExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import httpx2
import pydantic_ai
from google.genai import errors as google_errors
from google.genai.types import HttpRetryOptions
from openai import APIError as OpenAIError, AsyncOpenAI
from pydantic import BaseModel, ValidationError
from pydantic_ai import (
    Agent,
    BinaryContent,
    ModelAPIError,
    ModelHTTPError,
    ModelRequestNode,
    ModelRetry,
    RunContext,
    Tool,
    ToolOutput,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UsageLimits,
)
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
    ModelResponseStreamEvent,
    PartStartEvent,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIStreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage
from pydantic_graph import End

from .. import retry as call_retry
from ..assistant_agent import MAX_ANSWER_CHARS, AskReply, SuggestedOperation
from ..collaboration_agent import (
    MAX_TOOL_RESULT_CHARS,
    TOOL_AGENT_PROMPT_VERSION,
    TOOL_AGENT_SYSTEM_PROMPT,
    CriterionDecision,
    Deliverable,
    ReviewReply,
    deliverable_problems,
    execute_user_message,
    review_problems,
)
from ..orchestrator_agent import MAX_MESSAGE_CHARS, OrchestratorReply
from ..limits import output_token_limit
from ..providers.base import ProviderError, check_attachments, clip, endpoint_secrets, map_transport_error, redact
from ..providers.gemini import map_gemini_error
from ..providers.gemini_routing import CHAT_COMPLETIONS_KINDS, effective_base_url
from ..providers.openai_provider import STREAM_IDLE_TIMEOUT_S, is_limit_rejection, map_openai_error
from ..timeouts import CAD_MODEL_CALL_S, first_token_seconds, stream_idle_seconds
from .. import call_identity
from ..trace import AgentStep, AiCallRecord
from ..team_prompt import check_prompt_budget, compose_role_prompt, current_team_snapshot
from .base import (
    AttemptControl,
    AttemptResult,
    AttemptSpec,
    AttemptStopped,
    HarnessEvent,
    ToolSpec,
    blocked_questions,
    error_event,
    message_event,
    model_call_payload,
    now_iso,
    safe_args,
    stopped,
    system_event,
    tool_call_record,
    tool_result_payload,
)

pydantic_ai.BANNER_ENABLED = False  # no console banner from the worker
log = logging.getLogger("partroute.tool_agent")
RUNTIME_IMPL = f"pydantic-ai {pydantic_ai.__version__}"
#: Output tokens counted for a turn that was cut off before the server reported usage (and no token cap is set).
WORST_CASE_OUTPUT_TOKENS = 32_768
CONTROL_CHECK_INTERVAL_S = 1.0
OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
TOOL_FAMILIES = ("openai", "openai_compatible", "gemini", "gemini_openai_compatible")
#: The Pydantic AI setting of the output limit; on Chat Completions it goes out as ``max_completion_tokens``.
LIMIT_SETTING = "max_tokens"
#: The wire names a server may name when it refuses the output limit.
LIMIT_WIRE_PARAMS = ("max_completion_tokens", "max_tokens")

#: Generic contract test seam. Native transport tests leave it unset and intercept HTTP only.
model_factory: Callable[[AttemptSpec], Model] | None = None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: The ``ai_calls.purpose`` of each role's model requests.
PURPOSE_OF_ROLE = {"execute": "agent_execute", "review": "agent_review", "pre_review": "agent_review", "assistant": "assistant",
                   "orchestrator": "assistant"}
#: The output tool each role finishes with (named in the error of a run that ended without it).
END_OF_ROLE = {"review": "submit_review", "pre_review": "submit_review", "assistant": "final_answer", "orchestrator": "reply"}


@dataclass
class _Final:
    kind: str  # deliver | blocked | review | answer | reply
    deliverables: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""
    blocked: dict[str, Any] | None = None
    output: dict[str, Any] | None = None  # review: ReviewReply, answer: AskReply (P4), reply: OrchestratorReply


class _Http:
    """The HTTP side of one attempt's client: the provider request id of the latest response (``x-request-id``), and
    whether the current try's response opened (``answered``: its status and headers came; RT7, reset per try)."""

    def __init__(self) -> None:
        self.request_ids: list[str] = []
        self.answered = False

    async def on_response(self, response: httpx2.Response) -> None:
        self.answered = True
        rid = response.headers.get("x-request-id")
        if rid:
            self.request_ids.append(rid[:200])

    def take(self, secret: str | None = None) -> str | None:
        rid = self.request_ids[-1] if self.request_ids else None
        self.request_ids.clear()
        return _safe_request_id(rid, secret)


def _safe_request_id(value: str | None, secret: str | None) -> str | None:
    if value and value.isascii() and value.isprintable() and redact(value, (secret,)) == value:
        return value[:200]
    return None


def check_model(provider: Any) -> None:
    """Only the native provider families with an implemented tool transport are accepted."""
    kind = getattr(getattr(provider, "config", None), "provider", None)
    if kind not in TOOL_FAMILIES:
        raise ProviderError("unsupported_capability", f"tool_agent needs an OpenAI, OpenAI-compatible or Gemini model configuration (got {kind})",
                            retryable=False)


def request_output_limit(provider: Any) -> int | None:
    """The output budget a tool_agent request asks for, reasoning included: the model's known budget for the Chat
    Completions gateway kinds (a gateway's own default is far lower); None, nothing sent, for native Gemini, official
    OpenAI (both default to the model maximum) and a model id the limit table does not list."""
    cfg = getattr(provider, "config", None)
    if getattr(cfg, "provider", None) not in CHAT_COMPLETIONS_KINDS:
        return None
    return output_token_limit(cfg.model_id, cfg.capabilities)


def _limit_refused(err: ProviderError) -> bool:
    return any(is_limit_rejection(err, param) for param in LIMIT_WIRE_PARAMS)


@dataclass
class _ModelSession:
    model: Model
    secret: str = field(repr=False)


async def _close_resource(close: Callable[[], Any]) -> None:
    """Close each owned resource even if another close fails; preserve the operation's outcome."""
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except (Exception, asyncio.CancelledError) as exc:
        # SDK exceptions may contain credentials or customer content. Never log their text or traceback here.
        log.warning("model client cleanup failed (%s)", type(exc).__name__)


_THOUGHT_SIGNATURE = "google_thought_signature"


def _google_thought_signature(obj: Any) -> str | None:
    """Gemini's OpenAI-compatible tool calls carry this beside the function, not inside it."""
    extra = getattr(obj, "extra_content", None)
    if extra is None:
        extra = (getattr(obj, "model_extra", None) or {}).get("extra_content")
    if hasattr(extra, "model_dump"):
        extra = extra.model_dump()
    if not isinstance(extra, dict):
        return None
    google = extra.get("google")
    if hasattr(google, "model_dump"):
        google = google.model_dump()
    if not isinstance(google, dict):
        return None
    signature = google.get("thought_signature")
    return signature if isinstance(signature, str) and signature else None


class _SignatureChatModel(OpenAIChatModel):
    """Echo Gemini thought signatures on the tool call that carried them.

    Parallel calls often include the signature only on the first call. Dropping it makes the
    next turn fail with a missing thought_signature, so tool use is reported unsupported.
    """

    def _process_response(self, response: Any) -> Any:
        result = super()._process_response(response)
        choices = getattr(response, "choices", None) or []
        message = choices[0].message if choices else None
        calls = getattr(message, "tool_calls", None) or []
        by_id = {call.id: signature for call in calls
                 if (signature := _google_thought_signature(call)) and getattr(call, "id", None)}
        if not by_id:
            return result
        parts = []
        for part in result.parts:
            if isinstance(part, ToolCallPart) and part.tool_call_id in by_id:
                details = {**(part.provider_details or {}), _THOUGHT_SIGNATURE: by_id[part.tool_call_id]}
                part = replace(part, provider_details=details)
            parts.append(part)
        return replace(result, parts=parts)

    @staticmethod
    def _map_tool_call(t: ToolCallPart) -> Any:
        mapped = dict(OpenAIChatModel._map_tool_call(t))
        signature = (t.provider_details or {}).get(_THOUGHT_SIGNATURE)
        if isinstance(signature, str) and signature:
            mapped["extra_content"] = {"google": {"thought_signature": signature}}
        return mapped

    @property
    def _streamed_response_cls(self) -> type[OpenAIStreamedResponse]:
        return _SignatureStreamedResponse


class _SignatureStreamedResponse(OpenAIStreamedResponse):
    def _map_tool_call_delta(self, choice: Any) -> Any:
        for delta in choice.delta.tool_calls or []:
            signature = _google_thought_signature(delta)
            function = delta.function
            event = self._parts_manager.handle_tool_call_delta(
                vendor_part_id=delta.index,
                tool_name=function.name if function is not None else None,
                args=function.arguments if function is not None else None,
                tool_call_id=delta.id,
                provider_details={_THOUGHT_SIGNATURE: signature} if signature else None,
            )
            if event is not None:
                if isinstance(event, PartStartEvent):
                    self._advance_part_boundary("tool")
                yield event


class _InlinedDefsTransformer(OpenAIJsonSchemaTransformer):
    """OpenAI's tool-schema transformation with every ``$defs`` reference inlined (pydantic-ai keeps ``$defs`` only for a
    genuinely recursive definition).

    Chat Completions gateways that serve Gemini do not resolve ``$ref`` in function declarations: the model sees untyped
    items, sends nested objects as JSON strings and guesses field names (live run 2026-11-16, PROVIDER_NOTES "Agent
    executor tool_agent"). The structured-output path inlines for the same reason (``wire_schema_for_compatible``)."""

    def __init__(self, schema: dict[str, Any], *, strict: bool | None = None) -> None:
        super().__init__(schema, strict=strict)
        self.prefer_inlined_defs = True


def _chat_profile(kind: str) -> dict[str, Any] | None:
    """The pydantic-ai profile override of a Chat Completions configuration: inlined tool schemas for the compatible kinds
    (gateways), none for ``openai`` (its schemas are unchanged)."""
    return {"json_schema_transformer": _InlinedDefsTransformer} if kind in CHAT_COMPLETIONS_KINDS else None


@asynccontextmanager
async def _provider_model(provider: Any, http: _Http, timeout_s: float,
                          on_request: Callable[[httpx2.Request], Awaitable[None]] | None = None) -> AsyncIterator[_ModelSession]:
    """One explicit frozen configuration and one ownership scope for both attempts and diagnosis."""
    check_model(provider)
    key = provider.resolve_secret()
    cfg = provider.config
    # The one routing decision (providers/gemini_routing.py), before any resource is opened: a key-routed config
    # without a usable gateway raises gateway_not_configured here and no request is made.
    base_url = effective_base_url(cfg, key, detailed=bool(getattr(provider, "detailed_errors", False)))  # F-P1
    async with AsyncExitStack() as resources:
        try:
            async def before_request(request: httpx2.Request) -> None:
                # Google flattens the client's Timeout into one number. Preserve the existing connect
                # ceiling at the actual HTTP boundary while allowing the longer response/read budget.
                timeout = request.extensions.get("timeout")
                if isinstance(timeout, dict) and timeout.get("connect") is not None:
                    request.extensions["timeout"] = {**timeout, "connect": min(timeout["connect"], timeout_s, 600.0)}
                if on_request is not None:
                    await on_request(request)

            hooks = {"response": [http.on_response], "request": [before_request]}
            # Raise the long response allowance without extending the existing connection ceiling.
            transport_timeout = httpx2.Timeout(timeout_s, connect=min(timeout_s, 600.0))
            client = httpx2.AsyncClient(timeout=transport_timeout, event_hooks=hooks)
            resources.push_async_callback(_close_resource, client.aclose)
            if cfg.provider == "gemini":
                google = GoogleProvider(api_key=key, base_url=cfg.base_url or None, http_client=client,
                                        retry_options=HttpRetryOptions(attempts=1))
                resources.push_async_callback(_close_resource, google.client.close)
                resources.push_async_callback(_close_resource, google.client.aio.aclose)
                model = GoogleModel(cfg.model_id, provider=google)
            else:
                openai = AsyncOpenAI(api_key=key, base_url=base_url or OPENAI_DEFAULT_BASE_URL,
                                     max_retries=0, timeout=transport_timeout, http_client=client)
                resources.push_async_callback(_close_resource, openai.close)
                model = _SignatureChatModel(cfg.model_id, provider=OpenAIProvider(openai_client=openai),
                                            profile=_chat_profile(cfg.provider))
        except Exception as exc:
            raise _map_error(exc, provider, key) from None
        yield _ModelSession(model, key)


def _endpoint_of(provider: Any, secret: str | None) -> tuple[str, ...]:
    """F-P1: the host a session of ``provider`` calls (:func:`effective_base_url`, no network), which a server's error
    text may name and :func:`redact` removes with the key; empty when it cannot be told."""
    cfg = getattr(provider, "config", None)
    if cfg is None or not secret:
        return ()
    try:
        return endpoint_secrets(effective_base_url(cfg, secret))
    except ProviderError:
        return ()


def _map_error(exc: BaseException, provider: Any, secret: str | None) -> ProviderError:
    """Recover native errors through bounded wrapper chains without losing provider semantics."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and len(chain) < 12 and all(current is not item for item in chain):
        chain.append(current)
        current = current.__cause__ or current.__context__
    name = getattr(provider, "provider_name", "openai_compatible")
    for cause in chain:
        if isinstance(cause, ProviderError):
            return cause
    secrets = (secret, *_endpoint_of(provider, secret))  # F-P1: the key and the endpoint's host
    if any(isinstance(cause, (UnexpectedModelBehavior, json.JSONDecodeError, ValidationError,
                             google_errors.UnknownApiResponseError)) for cause in chain):
        return ProviderError("bad_response", "the model returned an invalid response", provider=name)
    for cause in chain:
        if name == "gemini" and isinstance(cause, google_errors.APIError):
            return map_gemini_error(cause, secrets=secrets)
        if name != "gemini" and isinstance(cause, OpenAIError):
            return map_openai_error(cause, provider=name, secrets=secrets)
    for cause in chain:
        err = map_transport_error(cause, name)
        if err is not None:
            return err
    for cause in chain:
        if isinstance(cause, ModelHTTPError) and name == "gemini":
            body = cause.body if isinstance(cause.body, dict) else {"error": {"message": "model request failed"}}
            err = map_gemini_error(google_errors.APIError(cause.status_code, body), secrets=secrets)
            err.request_id = _safe_request_id((cause.headers or {}).get("x-request-id"), secret)
            return err
    for cause in chain:
        if isinstance(cause, ValueError):
            return (map_gemini_error(cause, secrets=secrets) if name == "gemini"
                    else map_openai_error(cause, provider=name, secrets=secrets))
    if any(isinstance(cause, ModelAPIError) for cause in chain):
        return ProviderError("network", "model request failed", provider=name, retryable=True)
    return ProviderError("unknown", f"unexpected model error ({type(exc).__name__})", provider=name)


def _response_error(response: Any) -> ProviderError | None:
    if response.finish_reason in ("content_filter", "length", "error"):
        return ProviderError("bad_response", f"model response cannot execute tools (finish_reason={response.finish_reason})",
                             retryable=False)
    return None


class _Resend(WrapperModel):
    """Generation reliability J inside an attempt: a model request whose stream failed before its response completed
    is sent again, under the bounded policy every other model call follows (``ai/retry.py``). Pydantic AI runs tools
    only on a complete response, so no tool of the failed try ran (side effects stay single), and nothing of it is
    carried over: every try sends the same messages. ``resend(failure)`` records the failed try, waits and returns
    True for another one; False re-raises the failure to the harness. ``try_settings`` gives each try's model settings
    (the output limit is left out once a server refused it)."""

    def __init__(self, wrapped: Model, resend: Callable[[Exception], Awaitable[bool]],
                 try_settings: Callable[[ModelSettings | None], ModelSettings | None] = lambda s: s) -> None:
        super().__init__(wrapped)
        self.resend = resend
        self.try_settings = try_settings  # not ``settings``: that is the Model's own read-only property

    @asynccontextmanager
    async def request_stream(self, messages: list[ModelMessage], model_settings: ModelSettings | None,
                             model_request_parameters: ModelRequestParameters,
                             run_context: RunContext[Any] | None = None) -> AsyncIterator[StreamedResponse]:
        stream = _ResendStream(model_request_parameters=model_request_parameters, model=self.wrapped, resend=self.resend,
                               open_attempt=lambda: self.wrapped.request_stream(messages, self.try_settings(model_settings),
                                                                                model_request_parameters, run_context))
        try:
            yield stream
        finally:
            await stream.aclose()  # the attempt still open when the consumer stopped


@dataclass
class _ResendStream(StreamedResponse):
    """One request over its tries: each try's own stream (with its part-end and final-result events) passes through;
    ``get()`` / ``usage`` are those of the current try."""

    model: Model
    open_attempt: Callable[[], AbstractAsyncContextManager[StreamedResponse]]
    resend: Callable[[Exception], Awaitable[bool]]
    _attempt: StreamedResponse | None = field(default=None, init=False)
    _opened_at: datetime = field(default_factory=lambda: datetime.now(UTC), init=False)

    def __aiter__(self) -> AsyncIterator[ModelResponseStreamEvent]:
        if self._event_iterator is None:
            self._event_iterator = self._get_event_iterator()
        return self._event_iterator

    async def _get_event_iterator(self) -> AsyncGenerator[ModelResponseStreamEvent, None]:
        while True:
            self._attempt = None
            try:
                async with self.open_attempt() as attempt:
                    self._attempt = attempt
                    async for event in attempt:
                        yield event
                return
            except Exception as exc:  # the attempt's connection is closed by now
                if self._cancelled or not await self.resend(exc):
                    raise

    async def aclose(self) -> None:
        if self._event_iterator is not None:
            await self._event_iterator.aclose()  # type: ignore[attr-defined]

    def get(self) -> ModelResponse:
        if self._attempt is None:
            return ModelResponse(parts=[], model_name=self.model_name, timestamp=self.timestamp, state="incomplete")
        return self._attempt.get()

    @property
    def usage(self) -> RequestUsage:
        return self._attempt.usage if self._attempt is not None else self._usage

    @property
    def model_name(self) -> str:
        return self._attempt.model_name if self._attempt is not None else self.model.model_name

    @property
    def provider_name(self) -> str | None:
        return self._attempt.provider_name if self._attempt is not None else self.model.system

    @property
    def provider_url(self) -> str | None:
        return self._attempt.provider_url if self._attempt is not None else self.model.base_url

    @property
    def timestamp(self) -> datetime:
        return self._attempt.timestamp if self._attempt is not None else self._opened_at

    async def close_stream(self) -> None:
        if self._attempt is not None:
            await self._attempt.cancel()


class _Ended(Exception):
    """Internal: the attempt ended between two tries of a model request (stopped during the wait, or the live check
    refused the next try); the failed try is already recorded."""

    def __init__(self, result: AttemptResult) -> None:
        super().__init__(result.status)
        self.result = result


async def _no_resend(failure: Exception) -> bool:
    return False


class ToolAgentHarness:
    name = "tool_agent"
    impl = RUNTIME_IMPL

    def run(self, spec: AttemptSpec, ctl: AttemptControl) -> AttemptResult:
        return asyncio.run(_Attempt(spec, ctl).run())


class _Attempt:
    def __init__(self, spec: AttemptSpec, ctl: AttemptControl) -> None:
        self.spec = spec
        self.ctl = ctl
        self.provider = spec.provider
        self.t0 = time.monotonic()
        self.max_steps = int(spec.limits["max_steps"])
        self.deadline = self.t0 + float(spec.limits["max_duration_s"])
        self.deadline = min(self.deadline, getattr(ctl, "deadline", self.deadline))
        self.state = spec.state
        role = f"\n\nYour role: {clip(spec.role_prompt, 4000)}" if spec.role_prompt else ""
        self.system = (spec.instructions + role) if spec.instructions else TOOL_AGENT_SYSTEM_PROMPT + role
        self.system, self.team = compose_role_prompt(
            self.system, snapshot=current_team_snapshot(), role="manager" if spec.role in ("assistant", "orchestrator") else None)
        self.prompt_version = spec.prompt_version or TOOL_AGENT_PROMPT_VERSION
        self.purpose = PURPOSE_OF_ROLE.get(spec.role, "agent_execute")
        # One identity for every request of this attempt (a resend is the same logical call): its role is the harness role's.
        self.identity = call_identity.stamp(self.provider, purpose=self.purpose, prompt_version=self.prompt_version,
                                            harness_role=spec.role)
        self.produced: dict[str, dict[str, Any]] = {}
        self.tool_calls: list[dict[str, Any]] = []
        self.tool_ai_calls: list[Any] = []
        self.calls: list[AiCallRecord] = []
        self.steps: list[AgentStep] = []
        self.lock = threading.Lock()
        self.secret: str | None = None
        self._image_prefixes = tuple(base64.b64encode(image.data[:24]).decode("ascii") for image in spec.user_images)
        self.http = _Http()
        self.run_ref: str | None = None
        # Routing R2 (design §4.4): the model requests made and completed, and the provider failure that ended the attempt
        self.requests_made = 0
        self.requests_completed = 0
        self.failure: dict[str, Any] | None = None
        # Routing R2 part B: whether any model output (a stream event) came in this attempt; until then a provider with
        # ``first_token_wait_s`` (the step a unit started on, hang cover frozen on) waits at most that long per request.
        self.output_seen = False
        self.tokens_used = 0
        self.resend: Callable[[Exception], Awaitable[bool]] = _no_resend  # the current model request's (``_model_request``)
        # The output limit every request of this attempt sends; None once a server refused it (or none is known).
        self.output_limit = request_output_limit(self.provider)

    def _settings(self, settings: ModelSettings | None) -> ModelSettings | None:
        """A try's model settings: the agent's, without the output limit after a server refused it."""
        if self.output_limit is not None or not settings or LIMIT_SETTING not in settings:
            return settings
        return {key: value for key, value in settings.items() if key != LIMIT_SETTING}  # type: ignore[return-value]

    # --- result -----------------------------------------------------------------------------------------------

    def _without_attachment_bytes(self, value: Any) -> Any:
        """Provider errors and model echoes must not turn transient pixels into persisted text."""
        if not self._image_prefixes:
            return value
        if isinstance(value, str):
            text = re.sub(r"data:(?:image/[^;,\s]+|application/pdf);base64,[A-Za-z0-9+/=_-]*",
                          "[attachment bytes omitted]", value, flags=re.IGNORECASE)
            for prefix in self._image_prefixes:
                text = re.sub(re.escape(prefix) + r"[A-Za-z0-9+/=]*", "[attachment bytes omitted]", text)
            return text
        if isinstance(value, dict):
            return {key: self._without_attachment_bytes(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._without_attachment_bytes(item) for item in value]
        return value

    def finish(self, status: str, **kw: Any) -> AttemptResult:
        res = AttemptResult(**self._without_attachment_bytes(dict(status=status, steps=[s.model_dump(mode="json") for s in self.steps], tool_calls=list(self.tool_calls),
                            calls=list(self.calls), tool_ai_calls=list(self.tool_ai_calls), produced=list(self.produced.values()),
                            duration_ms=int((time.monotonic() - self.t0) * 1000), simulated=False, runtime_impl=RUNTIME_IMPL,
                            runtime_ref=self.run_ref, requests_made=self.requests_made,
                            requests_completed=self.requests_completed,
                            failure=self.failure if status == "failed" else None, **kw)))
        event = error_event(res.error) if res.error else None
        if event is not None:
            self.ctl.emit(event)
        return res

    def stop(self) -> AttemptResult:
        status, error = stopped(self.ctl)
        if self.ctl.stop_reason == "paused":
            self.ctl.emit(system_event("paused", "the run was paused; the attempt stops before its next step"))
        return self.finish(status, error=error)

    def fail(self, err: ProviderError, *, stop: str | None = None) -> AttemptResult:
        """End the attempt on a provider failure. ``stop``: why its retries stopped (``retry.next_delay``), else the
        error's own ``retry_stop``; kept in ``AttemptResult.failure`` with the class and HTTP status (routing R2)."""
        self.failure = {"code": err.code, "failure_class": err.failure_class, "http_status": err.http_status,
                        "retry_stop": stop if stop is not None else getattr(err, "retry_stop", None)}
        return self.finish("failed", error={"code": err.code, "message": err.message, "retryable": err.retryable})

    # --- tools ------------------------------------------------------------------------------------------------

    def _tool(self, ts: ToolSpec) -> Tool:
        def call(ctx: RunContext[Any], **kwargs: Any) -> str:
            return self.call_tool(ts, kwargs)

        tool = Tool.from_schema(call, name=ts.name, description=ts.description, json_schema=ts.json_schema(), takes_ctx=True,
                                sequential=not ts.read_only)
        tool.strict = False
        return tool

    def call_tool(self, ts: ToolSpec, raw: dict[str, Any]) -> str:
        """The server tool through the control (lease first, then ``run_tool``: permissions, then the arguments against
        the registry's model — a mismatch comes back as an ``ok=false`` / ``invalid_args`` result the model corrects)."""
        with self.lock:
            index = len(self.tool_calls)
            self.tool_calls.append({})  # reserve the slot (overlapping read-only calls keep their order)
        args = self._without_attachment_bytes(dict(raw or {}))
        self.ctl.emit(HarnessEvent(type="tool_call", payload={"call_index": index, "name": ts.name, "args": safe_args(args)}))
        started = time.monotonic()
        res = self.ctl.call_tool(ts.name, args)  # AttemptStopped ends the run (raised through the framework)
        with self.lock:
            self.tool_ai_calls.extend(res.calls)
            self.tool_calls[index] = tool_call_record(ts.name, args, res)
            for p in res.produced:
                self.produced[str(p["asset_version_id"])] = p
            self.state["produced"] = list(self.produced.values())
        self.ctl.emit(HarnessEvent(type="tool_result", payload=self._without_attachment_bytes(tool_result_payload(index, ts.name, res, int((time.monotonic() - started) * 1000)))))
        return clip(json.dumps(res.to_dict(), ensure_ascii=False, default=str), MAX_TOOL_RESULT_CHARS)

    def _outputs(self) -> list[ToolOutput]:
        attempt = self
        if self.spec.role in ("review", "pre_review"):
            return [self._review_output()]
        if self.spec.role == "assistant":
            return [self._answer_output()]
        if self.spec.role == "orchestrator":
            return [self._reply_output()]

        def deliver(ctx: RunContext[Any], deliverables: list[Deliverable], note: str = "") -> _Final:
            """Deliver the outputs: one entry per output slot, each a version this attempt produced, a candidate or a bound input."""
            problems = deliverable_problems(deliverables, attempt.state)
            if problems:
                attempt.ctl.emit(system_event("retry", "the delivery was rejected; the model corrects it", problems=problems[:10]))
                attempt.steps.append(AgentStep(kind="repair", ok=False, detail={"problems": [clip(p, 300) for p in problems[:10]]},
                                               started_at=now_iso()))
                raise ModelRetry("The delivery was rejected by the system:\n- " + "\n- ".join(clip(p, 300) for p in problems[:20]))
            items = [{"asset_version_id": str(d.asset_version_id), "slot_key": d.slot_key, "criterion_ids": [str(c) for c in d.criterion_ids],
                      "note": d.note} for d in deliverables]
            return _Final(kind="deliver", deliverables=items, note=clip(note, 4000))

        def report_blocked(ctx: RunContext[Any], reason: str, missing: list[str] | None = None) -> _Final:
            """Report that the task cannot go on: why, and the facts or inputs that are missing (questions for a person)."""
            if not reason.strip():
                raise ModelRetry("give the reason why the task is blocked")
            return _Final(kind="blocked", blocked={"reason": clip(reason, 4000), "missing": [clip(str(m), 2000) for m in (missing or [])][:50]})

        return [ToolOutput(deliver, name="deliver", strict=False), ToolOutput(report_blocked, name="report_blocked", strict=False)]

    def _review_output(self) -> ToolOutput:
        """P4: the verdict of a review / pre-review, checked like the native reply (``review_problems``); a problem goes
        back to the model (``ModelRetry``)."""
        attempt = self

        def submit_review(ctx: RunContext[Any], criteria: list[CriterionDecision], summary: str = "") -> _Final:
            """Give the decision of every criterion (pass, fail or unknown, with the reason and the evidence versions) and a short summary."""
            reply = ReviewReply(criteria=criteria, summary=clip(summary, 8000))
            problems = review_problems(reply, attempt.state)
            if problems:
                attempt.ctl.emit(system_event("retry", "the verdict was rejected; the model corrects it", problems=problems[:10]))
                attempt.steps.append(AgentStep(kind="repair", ok=False, detail={"problems": [clip(p, 300) for p in problems[:10]]},
                                               started_at=now_iso()))
                raise ModelRetry("The verdict was rejected by the system:\n- " + "\n- ".join(clip(p, 300) for p in problems[:20]))
            return _Final(kind="review", output=reply.model_dump(mode="json"))

        return ToolOutput(submit_review, name="submit_review", strict=False)

    def _answer_output(self) -> ToolOutput:
        """P4: the AI workspace answer (AskReply). The agent only explains; a change becomes suggested_operation."""

        def final_answer(ctx: RunContext[Any], answer: str, cited_refs: list[str] | None = None, suggested_operation: SuggestedOperation = "",
                         follow_ups: list[str] | None = None) -> _Final:
            """Give the answer, the keys of the references used, an operation that would make a requested change (or "") and up to 3 follow-up questions."""
            if not answer.strip():
                raise ModelRetry("answer is empty")
            reply = AskReply(answer=clip(answer, MAX_ANSWER_CHARS), cited_refs=[str(k) for k in cited_refs or []][:50],
                             suggested_operation=suggested_operation, follow_ups=[str(f) for f in follow_ups or []][:3])
            return _Final(kind="answer", output=reply.model_dump(mode="json"))

        return ToolOutput(final_answer, name="final_answer", strict=False)

    def _reply_output(self) -> ToolOutput:
        """AI native: the main agent's reply at the end of a turn (what it did, what happens next)."""

        def reply(ctx: RunContext[Any], message: str, suggested_operation: str = "", follow_ups: list[str] | None = None) -> _Final:
            """Tell the person what you did and what happens next, an operation they could start themselves (or "") and up to 3 follow-up requests."""
            if not message.strip():
                raise ModelRetry("message is empty")
            out = OrchestratorReply(message=clip(message, MAX_MESSAGE_CHARS), suggested_operation=str(suggested_operation or ""),
                                    follow_ups=[str(f) for f in follow_ups or []]).cleaned()
            return _Final(kind="reply", output=out.model_dump(mode="json"))

        return ToolOutput(reply, name="reply", strict=False)

    # --- model calls ------------------------------------------------------------------------------------------

    def _request_summary(self, request_no: int, run: Any) -> dict[str, Any]:
        # RC11-A04: one logical call per model request; each try is one HTTP request of it
        summary = {"runtime": "tool_agent", "request_no": request_no, "call_id": str(uuid.uuid4()), "attempt": 1, "http_attempt": 1,
                   "messages": len(run.all_messages()),
                   "system_prompt": {"version": self.prompt_version, "sha256": _sha(self.system), "chars": len(self.system)},
                   "tools": [t.name for t in self.spec.tools]}
        if self.team:
            summary["engineering_team"] = self.team
        if getattr(self.provider.config, "provider", None) != "gemini":
            summary["parallel_tool_calls"] = bool(self.spec.runtime_options.get("parallel_tool_calls", True))
        if getattr(self.provider.config, "provider", None) in CHAT_COMPLETIONS_KINDS:
            summary["output_limit"] = self.output_limit  # None: no limit sent, the server's default applies
        route = getattr(self.provider, "route", None)
        if route in ("official", "gateway"):  # key-routed providers: the route class only, never the endpoint or key
            summary["route"] = route
        if self.spec.user_images:
            summary["attachments"] = [image.summary() for image in self.spec.user_images]
        return summary

    def _message_estimate(self, messages: list[Any]) -> tuple[str, int]:
        """Estimate text separately from actual binary parts; never base64-encode pixels to count text."""
        images = 0

        def safe(value: Any) -> Any:
            nonlocal images
            if isinstance(value, dict):
                if value.get("kind") == "binary" and isinstance(value.get("data"), bytes):
                    images += 1
                    return {"kind": "binary", "media_type": value.get("media_type"), "bytes": len(value["data"])}
                return {key: safe(item) for key, item in value.items() if key != "instructions"}
            if isinstance(value, (list, tuple)):
                return [safe(item) for item in value]
            if isinstance(value, bytes):
                return {"binary_bytes": len(value)}
            return value

        payload = ModelMessagesTypeAdapter.dump_python(messages, mode="python")
        return json.dumps(safe(payload), ensure_ascii=False, default=str), images

    def _record(self, call: AiCallRecord) -> str | None:
        if self._image_prefixes:
            request_id = call.request_id if self._without_attachment_bytes(call.request_id) == call.request_id else None
            call = call.model_copy(update={"error": self._without_attachment_bytes(call.error),
                                           "response": self._without_attachment_bytes(call.response), "request_id": request_id})
        call.identity = self.identity
        self.calls.append(call)
        call_id = self.ctl.record_model_call(call)
        payload = model_call_payload(call, call_id)
        self.ctl.emit(HarnessEvent(type="model_call", payload=payload))
        self.steps.append(AgentStep(kind="model_call", ok=call.status == "ok", started_at=call.created_at, duration_ms=call.latency_ms or 0,
                                    detail={"purpose": call.purpose, "provider": call.provider, "model_id": call.model_id,
                                            "tokens_in": call.tokens_in, "tokens_out": call.tokens_out, "usage": payload["usage"],
                                            "error": call.error_code}))
        return call_id

    def _base_call(self, request: dict[str, Any], created_at: str) -> dict[str, Any]:
        p = self.provider
        return {"model_config_id": getattr(p, "config_id", None), "provider": getattr(p, "provider_name", "openai_compatible"),
                "purpose": self.purpose, "request": request, "created_at": created_at, "simulated": False}

    def _worst_case(self, run: Any) -> tuple[int, int]:
        try:
            text, images = self._message_estimate(list(run.all_messages()))
            tokens_in = len(text.encode("utf-8")) // 4 + len(self.system) // 4 + 4096 * max(images, len(self.spec.user_images))
        except Exception:  # noqa: BLE001 - an estimate only
            tokens_in = len(self.system) // 4 + 4096 * len(self.spec.user_images)
        cap = self.spec.limits.get("max_total_tokens")
        tokens_out = max(int(cap) - self.tokens_used - tokens_in, 0) if cap else WORST_CASE_OUTPUT_TOKENS
        return tokens_in, tokens_out or WORST_CASE_OUTPUT_TOKENS

    async def _model_request(self, node: ModelRequestNode, run: Any, request_no: int) -> AttemptResult | None:
        """Stream one model request; record it. Returns a final result when the attempt ends here."""
        budget = None
        if self.team or self.spec.user_images:
            # Include the current request as well as completed history. The current node's
            # request is not appended to history until the request actually starts.
            messages = list(run.all_messages())
            if not messages or messages[-1] != node.request:
                messages.append(node.request)
            # Pydantic AI also stores the instructions on ModelRequest; the wire
            # sends our system once, so exclude that bookkeeping copy here.
            content, images = self._message_estimate(messages)
            schema = {"tools": [{"name": t.name, "description": t.description, "parameters": t.json_schema()}
                                for t in self.spec.tools],
                      "output": (AskReply if self.spec.role == "assistant" else OrchestratorReply).model_json_schema()}
            try:
                budget = check_prompt_budget(self.provider.config, self.system, content, schema, images=images)
                if images:
                    budget.update({"images": images, "visual_tokens_est": 4096 * images, "actual_visual_tokens": "unknown"})
            except ProviderError as exc:
                return self.fail(exc)  # no request, usage row or model-call budget consumed
        request = self._request_summary(request_no, run)
        if budget is not None:
            request["context_budget"] = budget
        created_at = now_iso()
        started = time.monotonic()
        loop = asyncio.get_running_loop()
        call_timeout = max(0.0, min(CAD_MODEL_CALL_S, self.deadline - time.monotonic()))
        enclosing_limits = call_retry.current_limits()
        if enclosing_limits is not None and (left := enclosing_limits.remaining_s()) is not None:
            call_timeout = min(call_timeout, max(0.0, left))
        abs_deadline = loop.time() + call_timeout
        idle_s = stream_idle_seconds(call_timeout, getattr(self.provider, "stream_idle_timeout_s", None),
                                     short_idle_s=STREAM_IDLE_TIMEOUT_S)
        # Routing R2 part B: the first-token wait holds until the attempt's first output only (None: as before); RT9:
        # half the request's own limit when that is not longer than the wait
        first_wait = None if self.output_seen else first_token_seconds(
            getattr(self.provider, "first_token_wait_s", None), call_timeout)

        def first_until() -> float:
            """When a try's first output is due: the first-token wait while no output came, else the request's deadline."""
            if first_wait is None or self.output_seen:
                return abs_deadline
            return min(abs_deadline, loop.time() + float(first_wait))

        first_ms: int | None = None
        opened = False
        in_flight = True
        tm: asyncio.Timeout
        self.http.take()  # a failed prior request must not leak its id into this one
        self.http.answered = False
        # J: at most retry.MAX_ATTEMPTS tries of this request, within its deadline, while the attempt is alive
        limits = call_retry.CallLimits(deadline=time.monotonic() + call_timeout, deadline_kind="tool",
                                       cancelled=lambda: not self.ctl.alive())
        stopped_why: str | None = None
        flight = ExitStack()  # RC10-A03: the request's activity marker while a try is in flight; a backoff wait marks its own

        async def resend(failure: Exception) -> bool:
            """The stream failed before its response completed. A transient class with tries and time left is recorded
            with its wait (``retry.in_s``) and sent again after the backoff and the live checks; a refused output limit
            is recorded and sent again at once without the limit (once per attempt); else False."""
            nonlocal request, created_at, started, first_ms, stopped_why, in_flight
            if not self.ctl.alive():
                raise AttemptStopped()
            err = _map_error(failure, self.provider, self.secret)
            attempt = int(request["attempt"])
            drop_limit = self.output_limit is not None and _limit_refused(err)
            delay, stopped_why = (0.0, None) if drop_limit else call_retry.next_delay(err, attempt, limits)
            if delay is None:
                return False
            retry = {"in_s": delay, "without": "output_limit"} if drop_limit else {"in_s": delay}
            self._failed(run, request, created_at, started, err, cut=first_ms is not None, retry=retry)
            in_flight = False  # already recorded; stopping during backoff must not charge this try twice
            flight.close()
            if drop_limit:
                self.output_limit = None  # this and every later request of the attempt: the server's default applies
                self.ctl.emit(system_event("retry", "the server refused the output limit; the request is sent again without it",
                                           error_code=err.code, failure_class=err.failure_class, attempt=attempt + 1, in_s=delay))
            else:
                self.ctl.emit(system_event("retry", "the model request failed; it is sent again", error_code=err.code,
                                           failure_class=err.failure_class, attempt=attempt + 1, in_s=delay))
            tm.reschedule(abs_deadline)  # the next try waits for its first chunk up to the request's deadline
            halt = await asyncio.to_thread(call_retry.wait, delay, limits, check=self.provider.check_live)
            if halt is not None:
                raise _Ended(self.stop() if halt.kind == "cancelled" else self.fail(halt.error()))
            try:
                self.provider.check_live()  # W1, as before every model request
            except ProviderError as exc:
                raise _Ended(self.fail(exc)) from None
            if first_wait is not None:
                tm.reschedule(first_until())  # part B: the next try's first-token wait starts when it is sent
            self.http.answered = False
            request, created_at, started, first_ms = ({**request, "attempt": attempt + 1, "http_attempt": attempt + 1,
                                                       **({"output_limit": None} if drop_limit else {})},
                                                      now_iso(), time.monotonic(), None)
            in_flight = True
            flight.enter_context(call_retry.activity_request(self.purpose))
            return True

        self.resend = resend

        async def receive() -> ModelResponse:
            nonlocal first_ms, opened, tm
            async with asyncio.timeout(first_until() - loop.time()) as tm:
                async with node.stream(run.ctx) as stream:
                    opened = True
                    async for _event in stream:
                        self.output_seen = True
                        if first_ms is None:
                            first_ms = int((time.monotonic() - started) * 1000)
                        tm.reschedule(min(loop.time() + idle_s, abs_deadline))
                    return stream.response

        try:
            flight.enter_context(call_retry.activity_request(self.purpose))
            receiver = asyncio.create_task(receive())
            try:
                while True:
                    done, _ = await asyncio.wait({receiver}, timeout=CONTROL_CHECK_INTERVAL_S)
                    if not self.ctl.alive():
                        raise AttemptStopped()
                    if enclosing_limits is not None and (reason := enclosing_limits.interrupt_reason()) is not None:
                        raise reason.error()
                    if done:
                        resp = receiver.result()
                        break
            finally:
                if not receiver.done():
                    receiver.cancel()
                # Await connection/context-manager finalizers before reporting the stop. CancelledError
                # never enters _Resend's Exception handler, so abandoned output cannot trigger another try.
                await asyncio.gather(receiver, return_exceptions=True)
        except UsageLimitExceeded as exc:
            return self._limit(exc)
        except _Ended as end:
            return end.result
        except TimeoutError:
            total = loop.time() >= abs_deadline - 0.05
            if first_wait is not None and not self.output_seen and not total:
                return self._first_token_cut(run, request, created_at, started, float(first_wait), limits, in_flight=in_flight,
                                             opened=self.http.answered)
            message = f"the model request exceeded its {call_timeout:g} s time limit" if total else f"the model stream stalled for {idle_s:g} s"
            if in_flight:
                self._interrupted(run, request, created_at, started, "timeout", message, worst=True)  # the request was sent
            return self.finish("failed", error={"code": "timeout", "message": message, "retryable": True})
        except (UnexpectedModelBehavior, json.JSONDecodeError, ValidationError, google_errors.UnknownApiResponseError):
            message = "the model returned an invalid or incomplete response"
            self._interrupted(run, request, created_at, started, "bad_response", message, worst=True)
            return self.finish("failed", error={"code": "protocol_error", "message": message})
        except AttemptStopped:
            if in_flight:
                self._interrupted(run, request, created_at, started, "cancelled", "the request was stopped", worst=True)
            return self.stop()
        except asyncio.CancelledError:
            if in_flight:
                self._interrupted(run, request, created_at, started, "cancelled", "the request was cancelled", worst=True)
            raise
        except Exception as exc:
            err = _map_error(exc, self.provider, self.secret)
            if in_flight:
                self._failed(run, request, created_at, started, err, cut=opened and first_ms is not None,
                             retry={"stopped": stopped_why} if stopped_why else None)
            return self.fail(err, stop=stopped_why)
        finally:
            flight.close()
        usage = resp.usage
        tokens_in = int(usage.input_tokens or 0)
        tokens_out = int(usage.output_tokens or 0)
        known = tokens_in > 0 or tokens_out > 0  # no usage reported: unknown, never 0
        self.tokens_used += tokens_in + tokens_out
        text = "".join(p.content for p in resp.parts if isinstance(p, TextPart))
        tool_parts = [p for p in resp.parts if isinstance(p, ToolCallPart)]
        response = {"finish_reason": resp.finish_reason,
                    "request_id": self.http.take(self.secret) or _safe_request_id(resp.provider_response_id, self.secret),
                    "first_token_ms": first_ms, "text": clip(text, 4000),
                    "tool_calls": [{"name": p.tool_name, "args": clip(p.args_as_json_str(), 2000)} for p in tool_parts]}
        rejected = _response_error(resp)
        call = AiCallRecord(**self._base_call(request, created_at), model_id=resp.model_name or getattr(self.provider, "model_id", "unknown"),
                            response=response, status="error" if rejected else "ok",
                            error=f"{rejected.code}: {rejected.message}" if rejected else None,
                            error_code=rejected.code if rejected else None, latency_ms=int((time.monotonic() - started) * 1000),
                            tokens_in=tokens_in if known else None, tokens_out=tokens_out if known else None)
        call_id = self._record(call)
        if rejected is not None:
            return self.fail(rejected)
        self.requests_completed += 1  # routing R2: a response came back whole
        event = message_event(self._without_attachment_bytes(text), call_id)
        if event is not None:
            self.ctl.emit(event)
        cap = self.spec.limits.get("max_total_tokens")
        if cap and self.tokens_used > int(cap):  # after the record: the response that crossed the cap is counted
            return self.finish("failed", error={"code": "max_tokens_exhausted", "retryable": True,
                                                "message": f"the attempt used {self.tokens_used} tokens (max_total_tokens {int(cap)})"})
        return None

    def _first_token_cut(self, run: Any, request: dict[str, Any], created_at: str, started: float, wait_s: float,
                         limits: call_retry.CallLimits, *, in_flight: bool, opened: bool) -> AttemptResult:
        """Routing R2 part B: no output within the first-token wait. ``timeout`` of class ``no_response`` marked
        ``first_token_cut``, which ``retry.next_delay`` never sends again (stop ``first_token_wait`` when the try's response
        had ``opened``, RT7: the gateway answered; else ``response_wait``); recorded like today's timeout (sent, no usage:
        its worst case) and kept in ``AttemptResult.failure`` for the unit's takeover."""
        err = ProviderError("timeout", f"the model sent no {'output' if opened else 'response'} within its first-token wait "
                            f"of {wait_s:g} s; not sent again to this model",
                            provider=getattr(self.provider, "provider_name", None), failure_class="no_response")
        err.first_token_cut = True
        err.response_opened = opened
        _, stop = call_retry.next_delay(err, int(request["attempt"]), limits)
        if in_flight:
            self._interrupted(run, request, created_at, started, "timeout", err.message, worst=True,
                              failure_class=err.failure_class, retry={"stopped": stop})
        return self.fail(err, stop=stop)

    def _interrupted(self, run: Any, request: dict[str, Any], created_at: str, started: float, code: str, message: str, *, worst: bool,
                     request_id: str | None = None, failure_class: str | None = None, retry: dict[str, Any] | None = None) -> None:
        """A turn cut off after its request was sent, before the server reported usage: counted at its worst case
        (handoff §6 rule 4); ``worst=False`` (nothing was generated) leaves the tokens unknown, never 0."""
        tokens_in, tokens_out = self._worst_case(run) if worst else (None, None)
        self._record(AiCallRecord(**self._base_call(request, created_at), model_id=getattr(self.provider, "model_id", "unknown"),
                                  response={"interrupted": True, "worst_case": worst}, status="error", error=f"{code}: {clip(message, 500)}",
                                  error_code=code, latency_ms=int((time.monotonic() - started) * 1000), tokens_in=tokens_in,
                                  tokens_out=tokens_out, request_id=request_id or self.http.take(self.secret),
                                  failure_class=failure_class, retry=retry))

    def _failed(self, run: Any, request: dict[str, Any], created_at: str, started: float, err: ProviderError, *, cut: bool,
                retry: dict[str, Any] | None) -> None:
        """A failed request in the ledger with its failure class and what came next (``retry``: the wait before the next
        try, or why there is none). Cut off mid-stream it counts at its worst case (no usage came back)."""
        rid = self.http.take(self.secret) or _safe_request_id(err.request_id, self.secret)
        if cut:
            self._interrupted(run, request, created_at, started, err.code, err.message, worst=True, request_id=rid,
                              failure_class=err.failure_class, retry=retry)
            return
        self._record(AiCallRecord(**self._base_call(request, created_at), model_id=getattr(self.provider, "model_id", "unknown"),
                                  response=None, status="error", error=f"{err.code}: {clip(err.message, 500)}", error_code=err.code,
                                  latency_ms=int((time.monotonic() - started) * 1000), request_id=rid, failure_class=err.failure_class,
                                  retry=retry))

    def _limit(self, exc: UsageLimitExceeded) -> AttemptResult:
        text = str(exc)
        if "request_limit" in text:
            return self.finish("failed", error={"code": "max_steps_exhausted", "message": f"no delivery after {self.max_steps} steps", "retryable": True})
        if "tool_calls_limit" in text:
            return self.finish("failed", error={"code": "max_tool_calls_exhausted", "message": clip(text, 300), "retryable": True})
        return self.finish("failed", error={"code": "max_tokens_exhausted", "message": clip(text, 300), "retryable": True})

    # --- the run ----------------------------------------------------------------------------------------------

    async def run(self) -> AttemptResult:
        spec, ctl = self.spec, self.ctl
        opts = spec.runtime_options
        try:
            async with AsyncExitStack() as resources:
                try:
                    if model_factory is not None:
                        model = model_factory(spec)
                    else:
                        timeout_s = max(0.1, min(float(spec.limits["max_duration_s"]), CAD_MODEL_CALL_S))
                        session = await resources.enter_async_context(_provider_model(self.provider, self.http, timeout_s))
                        model, self.secret = session.model, session.secret
                    model = _Resend(model, lambda failure: self.resend(failure), try_settings=self._settings)
                    model_settings: ModelSettings = ({} if getattr(self.provider.config, "provider", None) == "gemini" else
                                                     {"parallel_tool_calls": bool(opts.get("parallel_tool_calls", True))})
                    if self.output_limit is not None:
                        model_settings[LIMIT_SETTING] = self.output_limit
                    agent = Agent(model, instructions=self.system, tools=[self._tool(t) for t in spec.tools], output_type=self._outputs(),
                                  retries={"tools": self.max_steps, "output": self.max_steps}, model_settings=model_settings)
                    agent.instrument = False
                except Exception as exc:
                    return self.fail(_map_error(exc, self.provider, self.secret))
                limits = UsageLimits(request_limit=self.max_steps, tool_calls_limit=opts.get("max_tool_calls") or None)
                ctl.emit(system_event("started", "the attempt started", runtime="tool_agent", impl=RUNTIME_IMPL, max_steps=self.max_steps,
                                      **({"role": spec.role} if spec.role != "execute" else {})))
                request_no = 0
                first_message = spec.user_message if spec.user_message is not None else execute_user_message(spec.context, self.state)
                if spec.user_images:
                    check_attachments(spec.user_images, self.provider.provider_name, allow_pdf=False)
                    if not self.provider.config.capabilities.vision:
                        return self.fail(ProviderError("unsupported_capability", "The selected model is not configured for visual input; choose a vision-capable model.", retryable=False))
                    first_message = [first_message, *[BinaryContent(data=image.data, media_type=image.mime_type) for image in spec.user_images]]
                async with agent.iter(first_message, usage_limits=limits) as run:
                    self.run_ref = str(run.run_id)[:200]
                    node = run.next_node
                    while not isinstance(node, End):
                        # The main agent may have durably handed work to an asynchronous child. Its control verifies
                        # live ownership/state before ending; no summarization request (or fresh budget) is needed.
                        handoff = getattr(ctl, "handoff_reply", None) if spec.role == "orchestrator" else None
                        if isinstance(node, ModelRequestNode) and handoff is not None:
                            output = handoff()
                            if output is not None:
                                return self.finish("delivered", output=output)
                        if not ctl.alive():
                            return self.stop()
                        if isinstance(node, ModelRequestNode):
                            self.provider.check_live()  # W1: a disabled config / cleared or revoked key stops here
                            request_no += 1
                            self.requests_made = request_no
                            done = await self._model_request(node, run, request_no)
                            if done is not None:
                                return done
                        node = await run.next(node)
                    final = run.result.output if run.result is not None else None
        except AttemptStopped:
            return self.stop()
        except UsageLimitExceeded as exc:
            return self._limit(exc)
        except UnexpectedModelBehavior:
            return self.finish("failed", error={"code": "protocol_error", "message": "the model returned an invalid tool response"})
        except Exception as exc:
            return self.fail(_map_error(exc, self.provider, self.secret))
        if not isinstance(final, _Final):
            ends = END_OF_ROLE.get(spec.role, "deliver or report_blocked")
            return self.finish("failed", error={"code": "protocol_error", "message": f"the run ended without {ends}"})
        if final.kind in ("review", "answer", "reply"):  # the caller validates, records and emits the result (verdict / answer / reply)
            return self.finish("delivered", output=final.output)
        if final.kind == "blocked":
            ctl.emit(HarnessEvent(type="blocked", payload=final.blocked or {}))
            questions = blocked_questions(self.tool_calls, final.blocked)
            if questions:
                ctl.emit(HarnessEvent(type="question", payload={"questions": questions}))
            return self.finish("blocked", blocked=final.blocked, note="")
        ctl.emit(HarnessEvent(type="deliver", payload={"deliverables": final.deliverables, "note": final.note}))
        return self.finish("delivered", deliverables=final.deliverables, note=final.note)


# --- capability diagnosis (POST /ai/model-configs/{id}/diagnose) -------------------------------------------------


class _ProbeArgs(BaseModel):
    city: str


def diagnose(provider: Any, *, timeout_s: float = 60.0) -> dict[str, Any]:
    """Live capability checks through the production native factory (2–3 requests): tool calling,
    parallel tool calls, no ``strict`` in the request, usage fields, streaming. Returns ``{ok, checks, requests}``;
    ``ok`` is the tool-calling check (it decides ``capabilities.tools``)."""
    return asyncio.run(_diagnose(provider, timeout_s))


async def _diagnose(provider: Any, timeout_s: float) -> dict[str, Any]:
    checks: dict[str, dict[str, Any]] = {k: {"ok": False} for k in ("tool_calling", "parallel_tool_calls", "no_strict", "usage", "streaming")}
    bodies: list[dict[str, Any]] = []
    responses: list[Any] = []
    streaming_requests: list[bool] = []
    deltas = 0
    tool_runs: list[str] = []
    final_called = False
    key: str | None = None
    google = getattr(provider.config, "provider", None) == "gemini"

    async def on_request(request: httpx2.Request) -> None:
        try:
            body = json.loads(request.content or b"{}")
            bodies.append(body)
            streaming_requests.append((request.url.path.endswith(":streamGenerateContent") and request.url.params.get("alt") == "sse")
                                      if google else body.get("stream") is True)
        except ValueError:
            pass

    def weather(ctx: RunContext[Any], **kw: Any) -> str:
        tool_runs.append(str(kw.get("city")))
        return json.dumps({"city": kw.get("city"), "temperature_c": 21})

    def answer(ctx: RunContext[Any], summary: str) -> str:
        """Final answer."""
        nonlocal final_called
        final_called = True
        return summary

    tool = Tool.from_schema(weather, name="get_weather", description="Current weather of one city", json_schema=_ProbeArgs.model_json_schema(),
                            takes_ctx=True)
    tool.strict = False
    error: dict[str, Any] | None = None
    try:
        async with _provider_model(provider, _Http(), timeout_s, on_request) as session:
            key = session.secret
            agent = Agent(session.model, tools=[tool], output_type=[ToolOutput(answer, name="final_answer", strict=False)],
                          model_settings={} if google else {"parallel_tool_calls": True},
                          instructions="You are a capability probe. Call get_weather for Paris and for Tokyo in ONE turn (two tool calls), "
                                       "then call final_answer with one sentence.")
            agent.instrument = False
            async with asyncio.timeout(timeout_s * 3):
                async with agent.iter("Weather in Paris and Tokyo?", usage_limits=UsageLimits(request_limit=3)) as run:
                    node = run.next_node
                    while not isinstance(node, End):
                        if isinstance(node, ModelRequestNode):
                            provider.check_live()
                            async with node.stream(run.ctx) as stream:
                                async for _ in stream:
                                    deltas += 1
                                responses.append(stream.response)
                                rejected = _response_error(stream.response)
                                if rejected is not None:
                                    raise rejected
                        node = await run.next(node)
    except (UsageLimitExceeded, UnexpectedModelBehavior, json.JSONDecodeError, ValidationError, google_errors.UnknownApiResponseError):
        error = {"code": "bad_response", "message": "the model returned an invalid or incomplete probe response"}
    except Exception as exc:
        error = _map_error(exc, provider, key).to_dict()
    tool_bodies = [b for b in bodies if b.get("tools")]
    per_response = [sum(1 for p in r.parts if isinstance(p, ToolCallPart)) for r in responses]
    replayed = not google or any("functionResponse" in part for body in bodies for content in body.get("contents", [])
                                 for part in content.get("parts", []))
    checks["tool_calling"] = {"ok": bool(tool_runs) and final_called and replayed and error is None, "tool_runs": len(tool_runs)}
    checks["parallel_tool_calls"] = {"ok": any(n >= 2 for n in per_response), "max_calls_per_response": max(per_response, default=0)}
    if google:
        declarations = [d for b in tool_bodies for t in b["tools"] for d in t.get("functionDeclarations", [])]
        checks["no_strict"] = {"ok": bool(declarations) and not any(d.get("strict") for d in declarations)
                               and not any(b.get("toolConfig", {}).get("functionCallingConfig", {}).get("mode") == "VALIDATED"
                                           for b in tool_bodies)}
    else:
        checks["no_strict"] = {"ok": bool(tool_bodies) and not any(t.get("function", {}).get("strict") for b in tool_bodies for t in b["tools"])}
    checks["usage"] = {"ok": bool(responses) and all((r.usage.input_tokens or 0) > 0 and (r.usage.output_tokens or 0) > 0 for r in responses)}
    checks["streaming"] = {"ok": bool(streaming_requests) and all(streaming_requests) and deltas > 0}
    out: dict[str, Any] = {"ok": checks["tool_calling"]["ok"], "checks": checks, "requests": len(bodies),
                           "model_reported": responses[-1].model_name if responses else None}
    if error:
        out["error"] = error
    return out
