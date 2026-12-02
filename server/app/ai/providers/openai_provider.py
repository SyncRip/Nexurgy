"""OpenAI adapters (official ``openai`` SDK 3.x). Every model request is streamed (S1).

``OpenAIProvider`` — OpenAI itself, **Responses API**::

    client.responses.create(
        model=..., instructions=system, store=False, stream=True,
        input=[{"role": "user", "content": [
            {"type": "input_image", "image_url": "data:image/png;base64,...", "detail": "high"},
            {"type": "input_file", "filename": "x.pdf", "file_data": "data:application/pdf;base64,..."},
            {"type": "input_text", "text": "..."}]}],
        text={"format": {"type": "json_schema", "name": ..., "schema": <openai_strict>, "strict": True}},
    )

``OpenAICompatibleProvider`` — any server speaking **Chat Completions** at a
configured ``base_url`` (AI HUB among them)::

    client.chat.completions.create(
        model=..., messages=[{"role": "system", ...}, ...],
        stream=True, stream_options={"include_usage": True},
        max_completion_tokens=<the model's output budget, ai/limits.py; omitted for an unlisted model>,
        response_format={"type": "json_schema", "json_schema": {"name": ..., "schema": <openai_strict>, "strict": True}},
    )

``OpenAICompatibleProvider`` goes to the deployment's OpenAI gateway (``PARTROUTE_AI_GATEWAY_URL_OPENAI``) instead of
its ``base_url`` when that setting is an http(s) URL (``gemini_routing.compatible_base_url``).

``GeminiOpenAICompatibleProvider`` — the same Chat Completions, at an endpoint chosen from the key: official Google
keys go to Google's OpenAI-compatible endpoint, other keys to the deployment's gateway (``gemini_routing.py``).

Why the explicit output limit: without one a gateway applies its own default. AI HUB's is 8,192 completion tokens
with reasoning included, which a thinking model can spend before its JSON is complete (PROVIDER_NOTES.md).

Why streaming: the gateway in front of AI HUB (CloudFront) cuts a non-streaming
request at about 120 s with a 504, while the same request streamed completes
(docs/archive/agent/validation-p0.zh-CN.md G-7). The streamed text is concatenated and
goes through the same parse / validation as before.

Two time limits per call: an idle timeout (:data:`STREAM_IDLE_TIMEOUT_S` without
a new chunk once the stream has delivered its first chunk) and the caller's
``timeout_s`` as the cap on the whole call (request, wait for the first chunk,
streaming, mode-ladder retries). The stream is read on a daemon thread so both
limits hold even while the socket is silent or a gateway only sends SSE
keep-alive comments. Routing R2 part B (hang cover) adds a third for the step a unit
started on: ``ModelProvider.first_token_wait_s``. A request with no model output that
long after it was sent (a role-only opening chunk, a usage-only chunk or the Responses
API's opening events are not output) is cut: ``timeout``, class ``no_response``,
``ProviderError.first_token_cut``, never sent again (``retry.next_delay``), with
``response_opened`` when the stream had opened (RT7: the gateway answered). Once output
came, the idle timeout applies as before; ``first_token_wait_s`` None changes nothing. RT9: a request whose own
``timeout_s`` is not longer than that wait waits half its ``timeout_s`` (``timeouts.first_token_seconds``).

The OpenAI Responses adapter walks a mode ladder when the server rejects
structured-output parameters: strict json_schema → non-strict json_schema →
json_object. Compatible calls start in json_object mode: this gateway rejects a large
response schema. Operation schemas stay out of the prompt. The design-plan schema is
copied into the instructions, because the model cannot infer that contract. Models
configured without structured output also start in json_object mode. The reached mode
is remembered per provider instance and schema name (AC37: one refused schema never costs the others strict output;
a schema the strict dialect cannot express falls back locally, without a request). The caller validates every reply
with Pydantic.
Errors are mapped by :func:`map_openai_error`. Docs consulted:
see PROVIDER_NOTES.md.
A compatible server that rejects the output-limit parameter retries with max_tokens and then omits it;
that fallback is remembered per provider and preserves the shared model-table output budget.
Under the modeling option ``prompt_cache`` a compatible request also carries ``prompt_cache_key`` (context-local,
:meth:`OpenAICompatibleProvider.prompt_cache_key`); a server that rejects it gets the request again without it, and the
provider stops sending it.
Every request rejected on the way is reported with the result or the final error (``http_attempts``), so the call
ledger keeps one row per HTTP request (RC11-A04).
"""

from __future__ import annotations

import contextvars
import json
import queue
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from .. import limits, retry as call_retry
from .base import (
    LIST_MODELS_MAX,
    ConnectionTest,
    ImagePart,
    ListedModel,
    Message,
    ModelConfig,
    ModelProvider,
    ProviderError,
    StructuredMode,
    StructuredResult,
    check_attachments,
    clip,
    endpoint_secrets,
    map_transport_error,
    parse_json_object,
    redact,
    safe_schema_name,
    compatible_prompt_guidance,
    rejected_attempt,
    schema_prompt_suffix,
)
from .gemini_routing import ROUTED_KIND, Route, compatible_base_url, key_route, routed_base_url
from .schema_dialects import SchemaDialectError, to_dialect, wire_schema_for_compatible
from ..timeouts import first_token_seconds, stream_idle_seconds

ClientFactory = Callable[[str, ModelConfig], Any]

#: A started stream that delivers no new chunk for this long is abandoned with a ``timeout`` error (S1).
#: Before the first chunk only the caller's ``timeout_s`` applies (a model may think a while before answering).
STREAM_IDLE_TIMEOUT_S = 60.0
CONTROL_CHECK_INTERVAL_S = 1.0

#: Names a compatible server may take the output limit under, tried in order: the current OpenAI name (required by
#: OpenAI reasoning models, which reject ``max_tokens``), then the legacy one. Both count reasoning tokens on AI HUB.
_LIMIT_PARAMS = ("max_completion_tokens", "max_tokens")
_QUOTA_HINTS = ("insufficient_quota", "quota", "credit", "billing", "spend", "usage_limit")
_SCHEMA_HINTS = ("schema", "response_format", "text.format", "json_object", "strict")
#: Codes (or error types) of an in-stream ``error`` event that no retry fixes → the code the same failure has over HTTP.
_STREAM_PERMANENT = {"context_length_exceeded": "invalid_request", "invalid_prompt": "invalid_request",
                     "content_policy_violation": "invalid_request", "content_filter": "invalid_request",
                     "invalid_request_error": "invalid_request", "insufficient_quota": "quota_exceeded",
                     "invalid_api_key": "auth_failed", "model_not_found": "model_not_found"}
#: AI HUB (new-api) puts its request id into error messages: "... (request id: 2026101112345678abcd)".
_REQUEST_ID_IN_TEXT = re.compile(r"(?i)\brequest[ _-]?id\b[\"']?\s*[:=：]\s*[\"']?([A-Za-z0-9][A-Za-z0-9._\-]{5,127})")


def _default_client_factory(api_key: str, config: ModelConfig) -> Any:
    from openai import OpenAI

    # No SDK retry (generation reliability J, design §2.1): the bounded retry runs in ``Tracer.model_call``
    # (ai/retry.py), so every real request is one ai_calls row with its attempt number.
    return OpenAI(api_key=api_key, base_url=config.base_url or None, max_retries=0)


def map_openai_error(
    exc: BaseException, *, provider: str = "openai", secrets: tuple[str | None, ...] = ()
) -> ProviderError:
    """Map openai SDK / httpx2 exceptions to a ProviderError with a clear message
    (and the provider request id, when one is known, on ``err.request_id``)."""
    err = _map_openai_error(exc, provider=provider, secrets=secrets)
    if err is not exc and err.request_id is None:
        rid = request_id_from_error(exc)
        if rid and redact(rid, secrets) == rid:
            err.request_id = rid
    return err


def request_id_from_error(exc: BaseException) -> str | None:
    """Provider request id of a failed request: the ``x-request-id`` response header when the server sent one,
    else the id an AI HUB (new-api, error type ``new_api_error``) message carries, e.g. on a 401 without the header."""
    rid = getattr(exc, "request_id", None)
    if isinstance(rid, str) and rid:
        return rid[:200]
    texts: list[str] = []
    message = getattr(exc, "message", None)
    if isinstance(message, str):
        texts.append(message)
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        for key in ("request_id", "requestId"):
            value = body.get(key)
            if isinstance(value, str) and value:
                return value[:200]
        texts.append(json.dumps(body, ensure_ascii=False, default=str))
    elif isinstance(body, str):
        texts.append(body)
    for text in texts:
        m = _REQUEST_ID_IN_TEXT.search(text)
        if m:
            return m.group(1).rstrip(".-")[:200]
    return None


def _map_openai_error(
    exc: BaseException, *, provider: str = "openai", secrets: tuple[str | None, ...] = ()
) -> ProviderError:
    if isinstance(exc, ProviderError):
        return exc
    import openai

    name = "OpenAI" if provider == "openai" else "OpenAI-compatible server"
    if isinstance(exc, openai.APITimeoutError):
        return ProviderError("timeout", f"{name} did not respond in time", provider=provider)
    if isinstance(exc, openai.APIConnectionError):
        return ProviderError("network", f"cannot reach {name}: {clip(redact(exc.message, secrets), 200)}", provider=provider)
    if isinstance(exc, openai.APIStatusError):
        status = exc.status_code
        code = (exc.code or "").lower()
        msg = clip(redact(exc.message, secrets), 400)
        low = f"{code} {msg}".lower()
        rid = f", request id {exc.request_id}" if getattr(exc, "request_id", None) else ""
        label = f"HTTP {status}{' ' + code if code else ''}{rid}"
        if status == 401:
            return ProviderError("auth_failed", f"{name} rejected the API key ({label}): {msg}", provider=provider, http_status=status)
        if status == 403:
            return ProviderError("permission_denied", f"{name} denied access (model, project or region) ({label}): {msg}", provider=provider, http_status=status)
        if status == 404 or code == "model_not_found":
            return ProviderError("model_not_found", f"model or endpoint not found; check model_id and base_url ({label}): {msg}", provider=provider, http_status=status)
        if status == 402:
            # Payment Required: the account's prepaid credit is depleted. Not retried; a takeover trigger (routing R2),
            # mapped like the Gemini adapter's 402 instead of the generic unknown below.
            return ProviderError("quota_exceeded", f"{name} credit is depleted ({label}): {msg}", provider=provider, http_status=status, retryable=False)
        if status == 429:
            retry_after = _retry_after(exc)
            if any(h in low for h in _QUOTA_HINTS):
                return ProviderError("quota_exceeded", f"{name} quota or credit exhausted ({label}): {msg}", provider=provider, http_status=status, retryable=False)
            return ProviderError("rate_limited", f"{name} rate limit reached ({label}): {msg}", provider=provider, http_status=status, retry_after_s=retry_after)
        if status == 408:
            return ProviderError("timeout", f"{name} timed out ({label}): {msg}", provider=provider, http_status=status)
        if status in (400, 422):
            if ("image" in low or "file" in low or "pdf" in low) and ("not supported" in low or "only supported" in low or "does not support" in low):
                return ProviderError("unsupported_capability", f"{name} model cannot take this attachment ({label}): {msg}", provider=provider, http_status=status)
            return ProviderError("invalid_request", f"{name} rejected the request ({label}): {msg}", provider=provider, http_status=status)
        if status >= 500:
            return ProviderError("network", f"{name} service error, try again later ({label}): {msg}", provider=provider, http_status=status, retryable=True)
        return ProviderError("unknown", f"{name} API error ({label}): {msg}", provider=provider, http_status=status)
    if isinstance(exc, openai.APIResponseValidationError):
        return ProviderError("bad_response", f"{name} returned data the SDK could not parse", provider=provider)
    if isinstance(exc, openai.APIError):
        # A status-less API error is an ``error`` event inside an open stream. Without a code ("Upstream HTTP/2 stream
        # failed") it is a broken stream, retried; a request failure no retry fixes keeps its own non-retryable code.
        msg = clip(redact(exc.message, secrets), 300)
        code = str(exc.code or exc.type or "").lower()
        if code in _STREAM_PERMANENT:
            return ProviderError(_STREAM_PERMANENT[code], f"{name} stream failed ({code}): {msg}", provider=provider,
                                 retryable=False)
        return ProviderError("network", f"{name} stream failed: {msg}", provider=provider, retryable=True,
                             failure_class="stream_broken")
    net = map_transport_error(exc, provider)
    if net is not None:
        return net
    if isinstance(exc, openai.OpenAIError):
        return ProviderError("unknown", f"{name} SDK error: {clip(redact(str(exc), secrets), 300)}", provider=provider)
    return ProviderError("unknown", f"unexpected {name} error {type(exc).__name__}: {clip(redact(str(exc), secrets), 300)}", provider=provider)


def _retry_after(exc: Any) -> float | None:
    try:
        value = exc.response.headers.get("retry-after")
        return float(value) if value is not None else None
    except Exception:
        return None


def _is_schema_rejection(err: ProviderError) -> bool:
    return err.code == "invalid_request" and any(h in err.message.lower() for h in _SCHEMA_HINTS)


def _is_temperature_rejection(err: ProviderError) -> bool:
    return err.code == "invalid_request" and "temperature" in err.message.lower()


def _is_stream_options_rejection(err: ProviderError) -> bool:
    return err.code == "invalid_request" and ("stream_options" in err.message.lower() or "include_usage" in err.message.lower())


def _is_cache_key_rejection(err: ProviderError) -> bool:
    return err.code == "invalid_request" and "prompt_cache_key" in err.message.lower()


def is_limit_rejection(err: ProviderError, param: str) -> bool:
    """A 400 about the output limit sent as ``param``: the parameter is unknown or the value too large (vLLM: "This
    model's maximum context length is N tokens. However, you requested M tokens (… in the completion)"). Shared with
    the tool_agent harness, which drops its limit on the same rejection."""
    low = err.message.lower()
    return err.code == "invalid_request" and (param in low or ("maximum context length" in low and "completion" in low))


# --- streaming --------------------------------------------------------------------------------------


class _StreamDeadline(Exception):
    """Raised by :func:`_pump` when the idle timeout, the total cap or the first-output wait passes."""

    def __init__(self, kind: Literal["idle", "total", "first"]) -> None:
        super().__init__(kind)
        self.kind = kind


def _close_quietly(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - best effort; the stream is being abandoned
            pass


def _pump(open_stream: Callable[[], Any], *, idle_s: float, deadline: float,
          check: Callable[[], None] | None = None, first_s: float | None = None,
          is_output: Callable[[Any], bool] | None = None) -> Iterator[Any]:
    """Yield the opened stream, then each of its chunks.

    Opening (the HTTP request) and reading happen on a daemon thread; this
    generator waits on a queue, so it raises :class:`_StreamDeadline` on time
    even when the read is blocked: ``total`` once ``deadline`` (a
    ``time.monotonic()`` instant) passes, ``idle`` when no chunk arrived for
    ``idle_s`` after the first one, ``first`` (only with ``first_s``, routing R2
    part B) when no chunk ``is_output`` (default: any chunk) arrived ``first_s``
    after the request was sent; while that wait ends before ``deadline`` it holds
    until the first output instead of the idle limit (a role-only or usage-only
    chunk does not start the idle limit). Whatever opening or reading raised is
    re-raised here unchanged. On exit the stream is closed (best effort), which
    releases the local response/connection; upstream computation or billing may continue.
    Enclosing call cancellation/lease/deadline checks run independently of new chunks,
    at most once per second, without changing either stream time limit.
    """
    q: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
    stop = threading.Event()
    opened: list[Any] = []
    call_limits = call_retry.current_limits()
    watching = call_limits is not None or check is not None

    def check_interrupted() -> None:
        try:
            if check is not None:
                check()
            if call_limits is not None and (reason := call_limits.interrupt_reason()) is not None:
                raise reason.error()
        except ProviderError as error:
            # The reader may already have the response even when the consumer has not
            # received its queued "open" notification yet. Keep that real request identity.
            if opened and error.request_id is None:
                error.request_id = _stream_request_id(opened[0])
            raise

    def read() -> None:
        try:
            if stop.is_set():  # the caller gave up before the request was sent: nothing is sent
                return
            stream = open_stream()
            opened.append(stream)
            if stop.is_set():  # the caller gave up while the request was being sent
                return
            q.put(("open", stream))
            for chunk in stream:
                if stop.is_set():
                    break
                q.put(("chunk", chunk))
            q.put(("end", None))
        except BaseException as e:  # noqa: BLE001 - handed to the waiting caller
            q.put(("error", e))
        finally:
            if stop.is_set() and opened:
                _close_quietly(opened[0])

    ctx = contextvars.copy_context()
    first_limit = time.monotonic() + first_s if first_s is not None else None  # until the first output only
    threading.Thread(target=ctx.run, args=(read,), name="partroute-model-stream", daemon=True).start()
    last_chunk: float | None = None
    # the caller checked the limits right before this request (D2): the first check here never races the send
    next_control_check = time.monotonic() + CONTROL_CHECK_INTERVAL_S
    try:
        while True:
            now = time.monotonic()
            if watching and now >= next_control_check:
                next_control_check = now + CONTROL_CHECK_INTERVAL_S
                check_interrupted()
            limit, kind = deadline, "total"
            if first_limit is not None and first_limit < limit:
                limit, kind = first_limit, "first"
            # R2 part B (B1): until the first output the first-token wait holds, not the idle limit
            if last_chunk is not None and last_chunk + idle_s < limit and kind != "first":
                limit, kind = last_chunk + idle_s, "idle"
            wait = limit - time.monotonic()
            if wait <= 0:
                raise _StreamDeadline(kind)  # type: ignore[arg-type]
            try:
                tag, item = q.get(timeout=min(wait, max(0.0, next_control_check - time.monotonic()))
                                  if watching else wait)
            except queue.Empty:
                continue
            if tag == "error":
                raise item
            if tag == "end":
                check_interrupted()
                return
            if tag == "chunk":
                last_chunk = time.monotonic()
                if first_limit is not None and (is_output is None or is_output(item)):
                    first_limit = None
            yield item
    finally:
        stop.set()
        if opened:
            _close_quietly(opened[0])


def _stream_request_id(stream: Any) -> str | None:
    """``x-request-id`` of the streamed HTTP response (``openai.Stream.response``)."""
    try:
        rid = stream.response.headers.get("x-request-id")
    except Exception:  # noqa: BLE001 - fakes / servers without the header
        return None
    return rid[:200] if isinstance(rid, str) and rid else None


@dataclass
class _Reply:
    text: str
    finish: str | None
    tokens_in: int | None
    tokens_out: int | None
    request_id: str | None
    model: str | None
    first_token_ms: int | None = None
    notes: list[str] = field(default_factory=list)
    tokens_in_cached: int | None = None  # the part of tokens_in the provider says it read from its prompt cache


def cached_tokens(details: Any) -> int | None:
    """``cached_tokens`` of a usage details object (Chat ``prompt_tokens_details``, Responses ``input_tokens_details``)
    or mapping; None when the provider did not report it. A part of the input count, never added to it."""
    value = details.get("cached_tokens") if isinstance(details, dict) else getattr(details, "cached_tokens", None)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class _Collector:
    """Accumulates one streamed reply; subclasses read the chunk / event shapes."""

    def __init__(self, provider: str, label: str, started: float) -> None:
        self.provider = provider
        self.label = label
        self.started = started
        self.chunks = 0
        self.chars = 0
        self.parts: list[str] = []
        self.refusal: list[str] = []
        self.first_token_at: float | None = None

    def add(self, chunk: Any) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def result(self, request_id: str | None) -> _Reply:  # pragma: no cover - abstract
        raise NotImplementedError

    def is_output(self, chunk: Any) -> bool:
        """Whether a chunk is model output for the first-token wait (routing R2 part B); any chunk unless a subclass
        knows better."""
        return True

    def _text(self, piece: str | None) -> None:
        if piece:
            if self.first_token_at is None:
                self.first_token_at = time.monotonic()
            self.parts.append(piece)
            self.chars += len(piece)

    @property
    def first_token_ms(self) -> int | None:
        return None if self.first_token_at is None else int((self.first_token_at - self.started) * 1000)

    @property
    def progress(self) -> str:
        return f"{self.chunks} chunks, {self.chars} characters received"

    def broken_class(self, before_output: str) -> str:
        """Failure class of a stream that stopped early (design §2.1): ``stream_broken`` once any text arrived (the
        partial reply is dropped, never stitched to the next attempt), else ``before_output``."""
        return "stream_broken" if self.chars > 0 else before_output

    def unfinished(self, notes: list[str]) -> str:
        """Text of a stream that ended without its terminal chunk / event: kept when it is already a complete
        JSON object, otherwise a retryable error (never a parse error on partial JSON)."""
        text = "".join(self.parts)
        if self.chunks == 0:
            raise ProviderError("network", f"{self.label} stream ended without any reply data; retry",
                                provider=self.provider, retryable=True, failure_class="no_response")
        if parse_json_object(text)[0] is None:
            raise ProviderError("network", f"{self.label} stream ended before the reply was complete ({self.progress}); retry",
                                provider=self.provider, retryable=True, failure_class=self.broken_class("overloaded"))
        notes.append("stream ended without a finish reason; the reply was already complete JSON")
        return text


class _ChatCollector(_Collector):
    """Chat Completions chunks: ``choices[0].delta.content`` pieces, ``finish_reason``, ``usage`` on the last chunk."""

    def __init__(self, provider: str, label: str, started: float) -> None:
        super().__init__(provider, label, started)
        self.finish: str | None = None
        self.usage: Any = None
        self.model: str | None = None
        self.chunk_id: str | None = None

    def add(self, chunk: Any) -> None:
        self.chunks += 1
        self.chunk_id = self.chunk_id or getattr(chunk, "id", None)
        self.model = getattr(chunk, "model", None) or self.model
        usage = getattr(chunk, "usage", None)
        if usage is not None:
            self.usage = usage
        for choice in getattr(chunk, "choices", None) or []:
            if (getattr(choice, "index", 0) or 0) != 0:
                continue
            delta = getattr(choice, "delta", None)
            self._text(getattr(delta, "content", None))
            refusal = getattr(delta, "refusal", None)
            if refusal:
                self.refusal.append(refusal)
            finish = getattr(choice, "finish_reason", None)
            if finish:
                self.finish = finish

    def is_output(self, chunk: Any) -> bool:
        """Model output: choice 0 with a finish reason, or a delta with content, a refusal, tool calls or reasoning
        (``reasoning_content`` / ``reasoning``, which gateways add for thinking models); a role-only opening chunk, a
        usage-only chunk without choices and an empty keep-alive chunk are not."""
        for choice in getattr(chunk, "choices", None) or []:
            if (getattr(choice, "index", 0) or 0) != 0:
                continue
            if getattr(choice, "finish_reason", None):
                return True
            delta = getattr(choice, "delta", None)
            if delta is None:
                continue
            if getattr(delta, "content", None) or getattr(delta, "refusal", None) or getattr(delta, "tool_calls", None):
                return True
            extra = getattr(delta, "model_extra", None) or {}
            if any(extra.get(key) for key in ("reasoning_content", "reasoning")):
                return True
        return False

    def result(self, request_id: str | None) -> _Reply:
        if self.refusal:
            raise ProviderError("bad_response", f"model refused: {clip(''.join(self.refusal), 200)}", provider=self.provider)
        if self.finish == "content_filter":
            raise ProviderError("bad_response", "server stopped the response (content_filter)", provider=self.provider)
        notes: list[str] = []
        text = "".join(self.parts) if self.finish else self.unfinished(notes)
        # Reasoning can exhaust the limit before any text. Keep terminal usage and identity
        # for generate_structured's cutoff diagnostic, including a headerless chunk id.
        if not text.strip() and self.finish != "length":
            raise ProviderError("bad_response", f"server returned no text (finish_reason={self.finish})", provider=self.provider)
        return _Reply(
            text=text, finish=self.finish,
            tokens_in=getattr(self.usage, "prompt_tokens", None), tokens_out=getattr(self.usage, "completion_tokens", None),
            request_id=request_id or self.chunk_id, model=self.model, first_token_ms=self.first_token_ms, notes=notes,
            tokens_in_cached=cached_tokens(getattr(self.usage, "prompt_tokens_details", None)),
        )


#: Responses API ``response.failed`` error codes that are transient (design §2.1) → their failure class.
_RESPONSES_TRANSIENT = {"server_error": "server_error", "rate_limit_exceeded": "rate_limited", "vector_store_timeout": "server_error"}


class _ResponsesCollector(_Collector):
    """Responses API events: ``response.output_text.delta`` pieces; the terminal event (completed / incomplete /
    failed) carries the full response with status, output and usage."""

    def __init__(self, provider: str, label: str, started: float, parse: Callable[..., tuple[Any, ...]],
                 secrets: tuple[str | None, ...] = ()) -> None:
        super().__init__(provider, label, started)
        self.parse = parse
        #: F-P1: the key, the prompt cache key and the endpoint's host, redacted from an ``error`` event's text
        self.secrets = secrets
        self.final: Any = None
        self.model: str | None = None
        self.response_id: str | None = None

    #: Events that only open a response; every other event is model output for the first-token wait (routing R2 part B).
    OPENING_EVENTS = frozenset({"response.created", "response.in_progress", "response.queued"})

    def is_output(self, event: Any) -> bool:
        return getattr(event, "type", None) not in self.OPENING_EVENTS

    def add(self, event: Any) -> None:
        self.chunks += 1
        kind = getattr(event, "type", None)
        if kind == "response.output_text.delta":
            self._text(getattr(event, "delta", None))
        elif kind == "response.refusal.delta":
            piece = getattr(event, "delta", None)
            if piece:
                self.refusal.append(piece)
        elif kind in ("response.completed", "response.incomplete", "response.failed"):
            self.final = getattr(event, "response", None)
        elif kind == "response.created":
            resp = getattr(event, "response", None)
            self.model = getattr(resp, "model", None) or self.model
            self.response_id = getattr(resp, "id", None) or self.response_id
        elif kind == "error":
            code = getattr(event, "code", None)
            # zero output so far: an overload / server-side failure before the reply started (design §2.1 overloaded)
            raise ProviderError("network", f"{self.label} reported an error mid-stream ({code or 'no code'}, {self.progress}): "
                                f"{clip(redact(getattr(event, 'message', None) or 'no detail', self.secrets), 300)}",
                                provider=self.provider, retryable=True,
                                failure_class=self.broken_class("overloaded"))

    def result(self, request_id: str | None) -> _Reply:
        if self.final is not None:
            text, finish, tokens_in, tokens_out, rid, model = self.parse(self.final, fallback_text="".join(self.parts))
            return _Reply(text=text, finish=finish, tokens_in=tokens_in, tokens_out=tokens_out, request_id=request_id or rid,
                          model=model or self.model, first_token_ms=self.first_token_ms,
                          tokens_in_cached=cached_tokens(getattr(getattr(self.final, "usage", None),
                                                                 "input_tokens_details", None)))
        if self.refusal:
            raise ProviderError("bad_response", f"model refused: {clip(''.join(self.refusal), 200)}", provider=self.provider)
        notes: list[str] = []
        text = self.unfinished(notes)
        return _Reply(text=text, finish=None, tokens_in=None, tokens_out=None, request_id=request_id or self.response_id,
                      model=self.model, first_token_ms=self.first_token_ms, notes=notes)


class _OpenAIBase(ModelProvider):
    """Mode ladder, retries on rejected parameters, streaming with time limits, and the connection probe."""

    modes: tuple[StructuredMode, ...] = ()
    #: Instance-overridable (tests); see :data:`STREAM_IDLE_TIMEOUT_S`.
    stream_idle_timeout_s: float | None = None

    def __init__(
        self,
        config: ModelConfig,
        *,
        env: Mapping[str, str] | None = None,
        client_factory: ClientFactory | None = None,
    ) -> None:
        super().__init__(config, env=env)
        self._client_factory = client_factory or _default_client_factory
        self._client: Any = None
        self._key: str | None = None
        #: F-P1: the endpoint's host, redacted from a server's error text with the key (``endpoint_secrets``)
        self._endpoint: tuple[str, ...] = ()
        self._mode_index = 0 if config.capabilities.structured else self.modes.index("json_object")
        # AC37 (BHD1-022): the mode a schema fell back to, per schema name. One schema the server (or the strict
        # dialect, locally) refuses never takes strict output from the provider's other schemas.
        self._schema_modes: dict[str, int] = {}
        # Each instance has its own preference; overlapping CAD/ordinary calls must not change one another.
        self._prompt_schema: contextvars.ContextVar[bool] = contextvars.ContextVar("prompt_schema", default=False)
        # Chat Completions: ask for usage on the last chunk until a server rejects stream_options.
        self._stream_usage = True
        # Chat Completions, option prompt_cache: the key of this context's requests (never shared across contexts, never
        # logged) and whether this instance still sends one (False after a server rejected it).
        self._cache_key: contextvars.ContextVar[str | None] = contextvars.ContextVar("prompt_cache_key", default=None)
        self._send_cache_key = True
        # Chat Completions: the model's output budget (reasoning included) and the name it goes under; a server that
        # rejects a name gets the next one (_LIMIT_PARAMS), then no limit. None: an unlisted model, nothing is sent.
        self._output_limit = limits.output_token_limit(config.model_id, config.capabilities)
        self._limit_param: str | None = _LIMIT_PARAMS[0] if self._output_limit else None
        self._limit_lock = threading.Lock()

    @property
    def _label(self) -> str:
        return "OpenAI" if self.provider_name == "openai" else "OpenAI-compatible server"

    def _client_config(self, key: str) -> ModelConfig:
        """The configuration the SDK client is built from (the key-routed kind swaps in the key's endpoint)."""
        return self.config

    def _get_client(self) -> Any:
        if self._client is None:
            key = self.resolve_secret()
            cfg = self._client_config(key)  # may raise ProviderError (gateway_not_configured): no client, no request
            self._endpoint = endpoint_secrets(cfg.base_url)
            try:
                self._client = self._client_factory(key, cfg)
            except Exception as e:  # noqa: BLE001
                raise map_openai_error(e, provider=self.provider_name, secrets=(key, *self._endpoint)) from None
            self._key = key
        return self._client

    def _open(self, client: Any, kwargs: dict[str, Any]) -> Any:  # pragma: no cover - abstract
        """Send the streaming request; returns the SDK stream (iterable of chunks / events)."""
        raise NotImplementedError

    def _collector(self, started: float) -> _Collector:  # pragma: no cover - abstract
        raise NotImplementedError

    def build_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:  # pragma: no cover - abstract
        raise NotImplementedError

    def generate_structured(
        self,
        system: str,
        messages: list[Message],
        json_schema: dict[str, Any],
        *,
        schema_name: str,
        images: list[ImagePart] | None = None,
        temperature: float | None = None,
        timeout_s: float = 60,
    ) -> StructuredResult:
        attempts: list[dict[str, Any]] = []  # RC11-A04: every rejected HTTP request of this call, for the ledger
        try:
            return self._generate(system, messages, json_schema, schema_name=schema_name, images=images,
                                  temperature=temperature, timeout_s=timeout_s, attempts=attempts)
        except ProviderError as e:
            e.http_attempts = attempts
            raise

    def _generate(self, system: str, messages: list[Message], json_schema: dict[str, Any], *, schema_name: str,
                  images: list[ImagePart] | None, temperature: float | None, timeout_s: float,
                  attempts: list[dict[str, Any]]) -> StructuredResult:
        self.check_live()  # disabled config / cleared or revoked credential: stop before the request
        check_attachments(images, self.provider_name, allow_pdf=self.provider_name == "openai")
        client = self._get_client()
        notes: list[str] = []
        started = time.monotonic()
        deadline = started + timeout_s  # the caller's timeout_s caps the whole call, ladder retries included
        prompt_schema = self._prompt_schema.get()
        mode_index = self.modes.index("json_object") if prompt_schema else self._schema_modes.get(schema_name, self._mode_index)
        remember = None if prompt_schema else schema_name  # a fallback is kept for this schema only (AC37)
        failed: tuple[ProviderError, str, float] | None = None  # the last rejected request, kept once its note is written
        # Option prompt_cache: the key is redacted from any server message like a secret (it is never logged). A request
        # refused without naming the key is sent once more without it (``key_suspect``) before its error is raised.
        secrets = (self._key, self._cache_key.get(), *self._endpoint)  # F-P1: the endpoint's host too
        drop_key = key_suspect = False
        while True:
            if failed is not None:
                attempts.append(rejected_attempt(failed[0], mode=failed[1], started=failed[2], then=notes[-1]))
                failed = None
            self.check_live()
            call_limits = call_retry.current_limits()
            if call_limits is not None and (reason := call_limits.interrupt_reason(fresh=True)) is not None:
                raise reason.error()
            mode = self.modes[mode_index]
            try:
                kwargs = self.build_request(
                    system, messages, json_schema, schema_name=schema_name, images=images,
                    temperature=temperature, timeout_s=timeout_s, mode=mode,
                )
            except SchemaDialectError as e:
                mode_index = self._advance(notes, f"schema not expressible in {mode} ({e})", mode_index,
                                           remember=remember)
                continue
            if drop_key:
                kwargs.pop("prompt_cache_key", None)
            request_t0, request_at = time.monotonic(), time.time()
            try:
                reply = self._stream_reply(client, kwargs, deadline=deadline, timeout_s=timeout_s)
                break
            except Exception as e:  # noqa: BLE001
                err = map_openai_error(e, provider=self.provider_name, secrets=secrets)
                if err.request_id and redact(err.request_id, (self._key,)) != err.request_id:
                    err.request_id = None
                failed = (err, mode, request_at)
                if temperature is not None and _is_temperature_rejection(err):
                    temperature = None
                    notes.append("model rejected temperature; retried with the default")
                    continue
                if self._stream_usage and _is_stream_options_rejection(err):
                    self._stream_usage = False
                    notes.append("server rejected stream_options; retried without it (token usage may be unknown)")
                    continue
                if "prompt_cache_key" in kwargs and _is_cache_key_rejection(err):
                    self._send_cache_key = False  # remembered by this instance, like a rejected stream_options
                    drop_key = True
                    notes.append("server rejected prompt_cache_key; retried without it (not sent again)")
                    continue
                rejected = next((param for param in _LIMIT_PARAMS if param in kwargs), None)
                if rejected is not None and is_limit_rejection(err, rejected):
                    with self._limit_lock:
                        # Another in-flight request may already have advanced the shared fallback.
                        if self._limit_param == rejected:
                            following = _LIMIT_PARAMS[_LIMIT_PARAMS.index(rejected) + 1:]
                            self._limit_param = following[0] if following else None
                        next_param = self._limit_param
                    then = f"with {next_param}" if next_param else "without an output limit (the server's default applies)"
                    notes.append(f"server rejected {rejected}; retried {then}")
                    continue
                if self._schema_rejected(err, mode) and mode_index + 1 < len(self.modes):
                    mode_index = self._advance(notes, f"server rejected {mode}: {clip(err.message, 160)}", mode_index,
                                               remember=remember)
                    continue
                if "prompt_cache_key" in kwargs and err.code == "invalid_request":
                    # a refusal that names no parameter (e.g. a bare INVALID_ARGUMENT): the key never fails a request
                    drop_key = key_suspect = True
                    notes.append("server rejected the request; retried once without prompt_cache_key")
                    continue
                if err is e:
                    raise  # an error of our own (e.g. control_unavailable) keeps its cause
                raise err from None
        if key_suspect:  # the same request passed without the key: this instance does not send it again
            self._send_cache_key = False
            notes.append("the request passed without prompt_cache_key; not sent again")
        latency_ms = int((time.monotonic() - request_t0) * 1000)  # this request's own; each rejected one has its row
        notes.extend(reply.notes)
        data, parse_error = parse_json_object(reply.text)
        if data is None and reply.finish in {"length", "max_output_tokens"}:
            used = f"{reply.tokens_out} output tokens" if reply.tokens_out is not None else "output tokens not reported"
            sent = next((f"{p}={kwargs[p]}" for p in _LIMIT_PARAMS if p in kwargs), "no output limit sent, the server's default applied")
            raise self._with_request_id(ProviderError("bad_response", f"model output was cut off at the token limit ({used}; {sent})",
                                                      provider=self.provider_name, tokens_in=reply.tokens_in,
                                                      tokens_out=reply.tokens_out), reply.request_id)
        return StructuredResult(
            data=data, text=reply.text, parse_error=parse_error, provider=self.provider_name,
            model_id=reply.model or self.model_id, request_id=reply.request_id, tokens_in=reply.tokens_in,
            tokens_out=reply.tokens_out, latency_ms=latency_ms, finish_reason=reply.finish,
            structured_mode=mode, notes=notes, first_token_ms=reply.first_token_ms, http_attempts=attempts,
            tokens_in_cached=reply.tokens_in_cached,
        )

    def _stream_reply(self, client: Any, kwargs: dict[str, Any], *, deadline: float, timeout_s: float) -> _Reply:
        """One streamed request. Errors while opening (HTTP status, connection) propagate unchanged so the
        caller's mode ladder sees them; once the stream is open every failure is a ProviderError carrying the
        response's request id."""
        attempt_started = time.monotonic()
        idle_s = stream_idle_seconds(timeout_s, self.stream_idle_timeout_s, short_idle_s=STREAM_IDLE_TIMEOUT_S)
        col = self._collector(attempt_started)
        # routing R2 part B: set on a covered step only; RT9: half this request's own limit when that is not longer
        first_s = first_token_seconds(self.first_token_wait_s, timeout_s)
        events = _pump(lambda: self._open(client, kwargs), idle_s=idle_s, deadline=deadline, check=self.check_live,
                       first_s=first_s, is_output=col.is_output)
        try:
            try:
                stream = next(events)
            except _StreamDeadline as t:
                if t.kind == "first":
                    raise self._first_token_cut(first_s, col, opened=False) from None
                raise ProviderError("timeout", f"{self._label} sent no response within the {timeout_s:g} s time limit",
                                    provider=self.provider_name, failure_class="no_response") from None
            except StopIteration:  # pragma: no cover - _pump always yields the stream first
                raise ProviderError("bad_response", f"{self._label} returned no stream", provider=self.provider_name) from None
            request_id = _stream_request_id(stream)
            try:
                for chunk in events:
                    col.add(chunk)
            except _StreamDeadline as t:
                if t.kind == "first":
                    raise self._with_request_id(self._first_token_cut(first_s, col, opened=True), request_id) from None
                if t.kind == "idle":
                    msg = (f"{self._label} stream stalled: no new data for {idle_s:g} s "
                           f"({col.progress}); retry")
                else:
                    msg = f"{self._label} reply exceeded the {timeout_s:g} s time limit ({col.progress})"
                raise self._with_request_id(ProviderError("timeout", msg, provider=self.provider_name,
                                                          failure_class=col.broken_class("no_response")), request_id) from None
            except ProviderError as e:  # our own (e.g. control_unavailable): keeps its cause
                raise self._with_request_id(e, request_id)
            except Exception as e:  # noqa: BLE001
                raise self._with_request_id(self._broken(e, col), request_id) from None
            # An ordinary JSON/HTML body can look like an empty stream to the SDK. Preserve gateways
            # that deliver valid SSE under a mislabeled header; never expose server-controlled header text.
            headers = getattr(getattr(stream, "response", None), "headers", {})
            content_type = str(headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            if col.chunks == 0 and content_type and content_type != "text/event-stream":
                raise self._with_request_id(ProviderError("unsupported_capability",
                    f"{self._label} returned a non-SSE Content-Type with no stream events for stream=true; "
                    "check the endpoint's streaming support", provider=self.provider_name, failure_class="bad_request"), request_id)
            try:
                return col.result(request_id)
            except ProviderError as e:
                raise self._with_request_id(e, request_id)
        finally:
            events.close()

    def _first_token_cut(self, wait_s: float | None, col: _Collector, *, opened: bool) -> ProviderError:
        """Routing R2 part B: no model output within the first-token wait. Class ``no_response``, marked
        ``first_token_cut``: the tracer does not send it again (``retry.next_delay`` stops with ``first_token_wait`` when
        the stream had ``opened``, RT7: the gateway answered; else ``response_wait``)."""
        err = ProviderError("timeout", f"{self._label} sent no {'output' if opened else 'response'} within its first-token "
                            f"wait of {wait_s or 0:g} s ({col.progress}); not sent again to this model",
                            provider=self.provider_name, failure_class="no_response")
        err.first_token_cut = True
        err.response_opened = opened
        return err

    def _broken(self, exc: Exception, col: _Collector) -> ProviderError:
        """A stream that failed after it opened: a clear, retryable error (never a parse error on partial JSON)."""
        import openai

        if isinstance(exc, ProviderError):
            return exc
        # option prompt_cache: an error event echoing the key is redacted too; F-P1: the endpoint's host as well
        secrets = (self._key, self._cache_key.get(), *self._endpoint)
        net = map_transport_error(exc, self.provider_name)
        # APITimeoutError subclasses APIConnectionError: check it first.
        if isinstance(exc, openai.APITimeoutError) or (net is not None and net.code == "timeout"):
            return ProviderError("timeout", f"{self._label} stream timed out ({col.progress}); retry", provider=self.provider_name,
                                 failure_class=col.broken_class("no_response"))
        if isinstance(exc, openai.APIConnectionError) or net is not None:
            cause = exc.__cause__ or exc
            return ProviderError("network", f"{self._label} stream was interrupted ({type(cause).__name__}, {col.progress}); retry",
                                 provider=self.provider_name, retryable=True, failure_class=col.broken_class("connection"))
        if isinstance(exc, openai.APIError) and not isinstance(exc, openai.APIStatusError):
            # an SSE error event (gateways relay "overloaded" this way): before any output it is an overload
            err = ProviderError("network", f"{self._label} reported an error mid-stream ({col.progress}): "
                                f"{clip(redact(exc.message, secrets), 300)}", provider=self.provider_name, retryable=True,
                                failure_class=col.broken_class("overloaded"))
            err.request_id = request_id_from_error(exc)
            return err
        return map_openai_error(exc, provider=self.provider_name, secrets=secrets)

    @staticmethod
    def _with_request_id(err: ProviderError, request_id: str | None) -> ProviderError:
        if err.request_id is None and request_id:
            err.request_id = request_id
        return err

    def _schema_rejected(self, err: ProviderError, mode: StructuredMode) -> bool:
        """A gateway refused the response schema, as opposed to the prompt or credentials."""
        return _is_schema_rejection(err)

    def _advance(self, notes: list[str], why: str, mode_index: int, *, remember: str | None) -> int:
        """The next mode; ``remember``: the schema whose later calls start there (None: this call only)."""
        if mode_index + 1 >= len(self.modes):
            raise ProviderError("invalid_request", f"no structured-output mode accepted: {why}", provider=self.provider_name)
        mode_index += 1
        if remember is not None:
            self._schema_modes[remember] = max(self._schema_modes.get(remember, self._mode_index), mode_index)
        notes.append(f"{why}; falling back to {self.modes[mode_index]}")
        return mode_index

    def test_connection(self, *, timeout_s: float = 20) -> ConnectionTest:
        """Streams like every other call (the shared probe goes through :meth:`generate_structured`)."""
        try:
            self._get_client()
        except ProviderError as e:
            return ConnectionTest(
                ok=False, provider=self.provider_name, model_id=self.model_id,
                error_code=e.code, error_message=e.message, retryable=e.retryable,
            )
        return self._probe(timeout_s)

    def list_models(self, *, timeout_s: float = 15) -> list[ListedModel]:
        """``GET {base_url}/models``: what this key may call (a gateway lists the models it routes)."""
        client = self._get_client()
        try:
            ids = {str(m.id) for m in client.models.list(timeout=timeout_s) if getattr(m, "id", None)}
        except Exception as e:  # noqa: BLE001
            raise map_openai_error(e, provider=self.provider_name, secrets=(self._key, *self._endpoint)) from None
        return [ListedModel(id=i) for i in sorted(ids)[:LIST_MODELS_MAX]]


class OpenAIProvider(_OpenAIBase):
    """OpenAI Responses API with strict Structured Outputs."""

    provider_name = "openai"
    modes = ("json_schema_strict", "json_schema", "json_object")

    @contextmanager
    def prefer_prompt_schema(self) -> Iterator[None]:
        """Use JSON-object mode for this scope; the full portable schema remains in the instructions.

        CAD union decoding was observed to select sweep even for explicit box requests in strict mode.
        Context-local selection preserves concurrent calls, nested scopes and the remembered fallback mode.
        """
        token = self._prompt_schema.set(True)
        try:
            yield
        finally:
            self._prompt_schema.reset(token)

    def build_request(
        self,
        system: str,
        messages: list[Message],
        json_schema: dict[str, Any],
        *,
        schema_name: str,
        images: list[ImagePart] | None,
        temperature: float | None,
        timeout_s: float,
        mode: StructuredMode,
    ) -> dict[str, Any]:
        """Keyword arguments for ``client.responses.create``."""
        name = safe_schema_name(schema_name)
        if mode == "json_schema_strict":
            fmt: dict[str, Any] = {"type": "json_schema", "name": name, "schema": to_dialect(json_schema, "openai_strict"), "strict": True}
            instructions = system
        elif mode == "json_schema":
            fmt = {"type": "json_schema", "name": name, "schema": to_dialect(json_schema, "portable"), "strict": False}
            instructions = system
        else:
            fmt = {"type": "json_object"}
            instructions = system + schema_prompt_suffix(to_dialect(json_schema, "portable"))
        last_user = max((i for i, m in enumerate(messages) if m.role == "user"), default=-1)
        items: list[dict[str, Any]] = []
        if mode == "json_object":
            # Responses gateways may validate JSON mode against input only,
            # excluding the separate instructions field. Keep user text intact.
            items.append({"role": "developer", "content": "Return only a JSON object matching the schema in the instructions."})
        for i, m in enumerate(messages):
            if i == last_user and images:
                content: Any = [_responses_attachment(img) for img in images]
                content.append({"type": "input_text", "text": m.content})
            else:
                content = m.content
            items.append({"role": m.role, "content": content})
        kwargs: dict[str, Any] = {
            "model": self.model_id,
            "instructions": instructions,
            "input": items,
            "text": {"format": fmt},
            "store": False,
            "stream": True,
            # Per-read HTTP timeout; the total cap and the idle timeout are enforced around the stream.
            "timeout": timeout_s,
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        return kwargs

    def _open(self, client: Any, kwargs: dict[str, Any]) -> Any:
        return client.responses.create(**kwargs)

    def _collector(self, started: float) -> _Collector:
        return _ResponsesCollector(self.provider_name, self._label, started, self._parse,
                                   secrets=(self._key, self._cache_key.get(), *self._endpoint))

    def _parse(self, resp: Any, *, fallback_text: str = "") -> tuple[str, str | None, int | None, int | None, str | None, str | None]:
        """The final ``Response`` (from the stream's terminal event)."""
        status = getattr(resp, "status", None)
        if status == "failed":
            err = getattr(resp, "error", None)
            code = getattr(err, "code", None)
            # F-P1: the server's text without the key or the endpoint's host, redacted before the clip
            detail = redact(getattr(err, "message", None) or "no detail", (self._key, self._cache_key.get(), *self._endpoint))
            message = f"OpenAI response failed ({code or 'no code'}): {clip(detail, 200)}"
            # J (design §2.1): the error inside the failed response says what failed — a server error or a rate limit is
            # transient (retried; after partial output a broken stream); anything else (invalid prompt / image …) stays
            # a content failure (bad_response → unparsable, not retried)
            if code in _RESPONSES_TRANSIENT:
                partial = bool(fallback_text.strip())
                raise ProviderError("rate_limited" if code == "rate_limit_exceeded" else "network", message, provider=self.provider_name,
                                    retryable=True, failure_class="stream_broken" if partial else _RESPONSES_TRANSIENT[code])
            raise ProviderError("bad_response", message, provider=self.provider_name)
        for item in getattr(resp, "output", None) or []:
            if getattr(item, "type", None) == "message":
                for c in getattr(item, "content", None) or []:
                    if getattr(c, "type", None) == "refusal":
                        raise ProviderError("bad_response", f"model refused: {clip(getattr(c, 'refusal', ''), 200)}", provider=self.provider_name)
        finish = status
        incomplete = getattr(resp, "incomplete_details", None)
        if status == "incomplete":
            finish = getattr(incomplete, "reason", None) or "incomplete"
            if finish == "content_filter":
                raise ProviderError("bad_response", "OpenAI stopped the response (content_filter)", provider=self.provider_name)
        text = getattr(resp, "output_text", None) or fallback_text or ""
        if not text.strip():
            raise ProviderError("bad_response", f"OpenAI returned no text (status={status})", provider=self.provider_name)
        usage = getattr(resp, "usage", None)
        return (
            text,
            finish,
            getattr(usage, "input_tokens", None),
            getattr(usage, "output_tokens", None),
            getattr(resp, "_request_id", None) or getattr(resp, "id", None),
            getattr(resp, "model", None),
        )


def _responses_attachment(img: ImagePart) -> dict[str, Any]:
    if img.is_pdf:
        return {"type": "input_file", "filename": img.name or "drawing.pdf", "file_data": img.data_url()}
    return {"type": "input_image", "image_url": img.data_url(), "detail": "high"}


class OpenAICompatibleProvider(_OpenAIBase):
    """Chat Completions with a deployment-selected schema dialect at a configured base_url."""

    provider_name = "openai_compatible"
    modes = ("json_schema_strict", "json_object", "prompt_only")

    def __init__(self, config: ModelConfig, *, env: Mapping[str, str] | None = None,
                 client_factory: ClientFactory | None = None) -> None:
        # Operation schemas stay off the request. The design-plan schema is added in the prompt
        # by build_request; this gateway rejects it as a response_format parameter.
        self.modes = ("json_object", "prompt_only")
        super().__init__(config, env=env, client_factory=client_factory)

    def _client_config(self, key: str) -> ModelConfig:
        """The deployment's OpenAI gateway replaces the stored base_url when configured (read at each client build)."""
        url = compatible_base_url(self.config.base_url)
        return self.config if url == self.config.base_url else self.config.model_copy(update={"base_url": url})

    def _schema_rejected(self, err: ProviderError, mode: StructuredMode) -> bool:
        # Gemini's compatible endpoint often reports an unusable response schema only as INVALID_ARGUMENT.
        low = err.message.lower()
        generic = err.code == "invalid_request" and ("invalid argument" in low or "invalid_argument" in low)
        return _is_schema_rejection(err) or (mode in {"json_schema_strict", "json_schema"} and generic)

    @contextmanager
    def prompt_cache_key(self, key: str | None) -> Iterator[None]:
        """Send ``prompt_cache_key=key`` on this context's requests (option ``prompt_cache``, speed design §9.3).

        Context-local like :meth:`OpenAIProvider.prefer_prompt_schema`: concurrent and nested calls of one instance keep
        their own key. A server that rejects the parameter gets the request again without it, and this instance stops
        sending it (:meth:`_generate`)."""
        token = self._cache_key.set(key)
        try:
            yield
        finally:
            self._cache_key.reset(token)

    def build_request(
        self,
        system: str,
        messages: list[Message],
        json_schema: dict[str, Any],
        *,
        schema_name: str,
        images: list[ImagePart] | None,
        temperature: float | None,
        timeout_s: float,
        mode: StructuredMode,
    ) -> dict[str, Any]:
        """Keyword arguments for ``client.chat.completions.create``."""
        strict = mode == "json_schema_strict"
        # Compatible gateways may collapse every $ref node to {}. Inline defs on the
        # wire (and in the prompt copy) so nested ops / plan content stay expressible.
        schema = wire_schema_for_compatible(json_schema, strict=strict)
        # A json_schema response_format is only used when a caller asks for that mode directly.
        # Normal calls use json_object. The design-plan schema is the one contract copied into the prompt.
        sys_text = system + compatible_prompt_guidance(json_schema, schema_name)
        msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_text}]
        last_user = max((i for i, m in enumerate(messages) if m.role == "user"), default=-1)
        for i, m in enumerate(messages):
            if i == last_user and images:
                content: Any = [{"type": "image_url", "image_url": {"url": img.data_url()}} for img in images]
                content.append({"type": "text", "text": m.content})
            else:
                content = m.content
            msgs.append({"role": m.role, "content": content})
        # timeout: per-read HTTP timeout; the total cap and the idle timeout are enforced around the stream.
        kwargs: dict[str, Any] = {"model": self.model_id, "messages": msgs, "stream": True, "timeout": timeout_s}
        if self._stream_usage:
            kwargs["stream_options"] = {"include_usage": True}
        limit_param = self._limit_param
        if limit_param is not None:
            kwargs[limit_param] = self._output_limit
        if mode in {"json_schema_strict", "json_schema"}:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": safe_schema_name(schema_name), "schema": schema, "strict": strict},
            }
        elif mode == "json_object":
            kwargs["response_format"] = {"type": "json_object"}
        if temperature is not None:
            kwargs["temperature"] = temperature
        cache_key = self._cache_key.get()
        if cache_key is not None and self._send_cache_key:  # option prompt_cache only; absent otherwise (today's kwargs)
            kwargs["prompt_cache_key"] = cache_key
        return kwargs

    def _open(self, client: Any, kwargs: dict[str, Any]) -> Any:
        return client.chat.completions.create(**kwargs)

    def _collector(self, started: float) -> _Collector:
        return _ChatCollector(self.provider_name, self._label, started)


class GeminiOpenAICompatibleProvider(OpenAICompatibleProvider):
    """Chat Completions exactly like :class:`OpenAICompatibleProvider`, at an endpoint chosen from the key
    (``gemini_routing``): an official Google key goes to Google's OpenAI-compatible endpoint, any other key to the
    deployment's Gemini gateway (``PARTROUTE_AI_GATEWAY_URL_GEMINI``). Without a usable gateway a non-Google key fails with
    ``gateway_not_configured`` before any client exists. Only the route class is ever exposed (:attr:`route`)."""

    provider_name = ROUTED_KIND

    def __init__(self, config: ModelConfig, *, env: Mapping[str, str] | None = None,
                 client_factory: ClientFactory | None = None) -> None:
        super().__init__(config, env=env, client_factory=client_factory)
        self._route: Route | None = None

    def _client_config(self, key: str) -> ModelConfig:
        route, url = routed_base_url(key, detailed=self.detailed_errors)  # F-P1: the setting named for an administrator only
        self._route = route
        return self.config.model_copy(update={"base_url": url})

    @property
    def route(self) -> Route | None:
        """The route class of this provider's key (no network); None when the key cannot be resolved."""
        if self._route is not None:
            return self._route
        try:
            return key_route(self.resolve_secret())
        except ProviderError:
            return None

    @property
    def _label(self) -> str:
        route = self.route
        return f"Gemini OpenAI-compatible ({route} route)" if route else "Gemini OpenAI-compatible endpoint"

    def test_connection(self, *, timeout_s: float = 20) -> ConnectionTest:
        """The shared probe; every result, success or failure, carries the route class of the key."""
        return super().test_connection(timeout_s=timeout_s).model_copy(update={"route": self.route})
