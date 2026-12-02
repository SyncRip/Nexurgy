"""Provider-neutral types for model adapters.

Every adapter (Gemini, OpenAI, OpenAI-compatible, fake) implements
:class:`ModelProvider`. Adapters only promise "a JSON object came back";
callers (the agents) always validate the object with Pydantic. See
``app/ai/PROVIDER_NOTES.md`` for the per-provider protocol choices.

Secrets: a :class:`ModelConfig` never holds a key. An environment reference
(``secret_ref`` such as ``env:GEMINI_API_KEY``) is resolved at call time by
:func:`resolve_secret`; a direct key (stored encrypted, see ``ai/credentials.py``)
is decrypted by the server's resolver (``services/ai.py``) and bound to the
adapter with :meth:`ModelProvider.bind_secret`. Either way the key lives on the
adapter instance only and is redacted from any provider message that might
echo it. Nothing in this package logs keys.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import logging
import os
import re
import struct
import time
import zlib
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_log = logging.getLogger("partroute.control")

ProviderKind = Literal["gemini", "openai", "openai_compatible", "gemini_openai_compatible"]
CapabilityName = Literal["text", "vision", "tools", "structured"]
CAPABILITY_NAMES: tuple[str, ...] = ("text", "vision", "tools", "structured")

ProviderErrorCode = Literal[
    "missing_key",
    "auth_failed",
    "model_not_found",
    "permission_denied",
    "quota_exceeded",
    "rate_limited",
    "invalid_request",
    "unsupported_capability",
    "simulation_forbidden",
    "network",
    "timeout",
    "bad_response",
    "unknown",
    # Credential resolution (W1): stable codes the resolver raises before any provider request.
    "master_key_missing",
    "decrypt_failed",
    "credential_changed",
    "config_disabled",
    "credential_cleared",
    "credential_revoked",
    "model_default_missing",
    "model_snapshot_missing",
    "model_probe_required",
    "model_probe_pending",
    "model_probe_failed",
    "runtime_unavailable",
    # Generation reliability J (design §2.1): a model request was not started because the run / step stopped first.
    "budget_exhausted",
    "context_over_budget",
    "cancelled",
    "lease_lost",
    # K5: the run's shared call counter could not be read; no request was started (transient, never a budget stop).
    "calls_unverifiable",
    # D2: the server's own control state (cancel flag, lease, live guard) could not be read (:func:`control_read`).
    "control_unavailable",
    # A gemini_openai_compatible key that is not an official Google key, with no usable PARTROUTE_AI_GATEWAY_URL_GEMINI
    # (nor legacy PARTROUTE_AI_GATEWAY_URL; providers/gemini_routing.py): no request was made.
    "gateway_not_configured",
    # P1 (option repair_feedback, ``services/engine_pipeline.RaceBuilder``): a race round in which no CAD worker could give
    # a verdict (every member unavailable, cancelled or superseded): the system's failure, raised with class ``local``.
    "cad_worker_unavailable",
]

_RETRYABLE_BY_DEFAULT = {"rate_limited", "network", "timeout"}

# --- failure classes (generation reliability J, .trellis/tasks/archive/2026-10/10-13-generation-reliability/design.md §2.1) ------------
# ``code`` says what the provider / SDK reported; ``failure_class`` says what kind of failure it is and so what to do:
# only the transient classes are retried (bounded, ai/retry.py), the others name the recovery a person or the run takes.

FailureClass = Literal[
    "connection", "rate_limited", "server_error", "overloaded", "stream_broken", "no_response",
    "auth", "permission", "quota", "bad_request",
    # not provider errors: model content, CAD kernel, checker (K10: could not evaluate), STEP export read-back,
    # capability, the stops of a run / step, and the server's own control state (local)
    "unparsable", "geometry_error", "checker_error", "export_error", "unsupported", "cancelled", "budget", "lease_lost",
    "local",
]
FAILURE_CLASSES: tuple[str, ...] = (
    "connection", "rate_limited", "server_error", "overloaded", "stream_broken", "no_response",
    "auth", "permission", "quota", "bad_request",
    "unparsable", "geometry_error", "checker_error", "export_error", "unsupported", "cancelled", "budget", "lease_lost",
    "local",
)
#: Transient: retried automatically (at most ai/retry.MAX_ATTEMPTS attempts, backoff, Retry-After).
RETRYABLE_CLASSES = frozenset({"connection", "rate_limited", "server_error", "overloaded", "stream_broken", "no_response"})
#: Stops: never retried in place; the run continues later (what is done is kept).
STOP_CLASSES = frozenset({"cancelled", "budget", "lease_lost"})
#: Raised through a modeling loop instead of a repair round or a rule fallback: the stops, and a local failure (the
#: server could not read its own control state; the model's design is not at fault).
NO_REPAIR_CLASSES = STOP_CLASSES | {"local"}
#: The recovery action of each class (design §2.1 table).
RECOVERY_BY_CLASS: dict[str, str] = {
    **{c: "retry" for c in RETRYABLE_CLASSES},
    "auth": "configure_model", "permission": "configure_model", "quota": "configure_model",
    "bad_request": "fix_input",
    "unparsable": "retry_definition", "geometry_error": "retry_definition",
    # BHD1 C32: the checker's own failure is no verdict on the geometry; after its one in-run requirement correction
    # (never a geometry repair or a rebuild) the kept candidate is checked again once the checker is fixed
    # (POST /assembly-builds/{build}/definitions/{key}/recheck)
    "checker_error": "recheck_after_checker_fix", "export_error": "retry_definition",
    "unsupported": "change_input",
    **{c: "continue" for c in STOP_CLASSES},
    "local": "retry_definition",
}

_CLASS_BY_CODE: dict[str, str] = {
    "missing_key": "auth", "auth_failed": "auth", "master_key_missing": "auth", "decrypt_failed": "auth",
    "gateway_not_configured": "auth",
    "credential_changed": "auth", "credential_cleared": "auth", "credential_revoked": "auth",
    "permission_denied": "permission", "config_disabled": "permission", "model_not_found": "permission",
    "quota_exceeded": "quota", "rate_limited": "rate_limited",
    "invalid_request": "bad_request", "unsupported_capability": "bad_request",
    "network": "connection", "timeout": "no_response",
    "bad_response": "unparsable", "unknown": "bad_request",
    "budget_exhausted": "budget", "cancelled": "cancelled", "lease_lost": "lease_lost",
    "calls_unverifiable": "connection", "control_unavailable": "local",
}


def classify(code: str | None, http_status: int | None = None) -> str:
    """The failure class of a provider error code (and HTTP status when there was one): 5xx / 408 are ``server_error``
    whatever the SDK called them, 429 is ``rate_limited`` unless it is a quota; the rest follows the code. Stream
    failures (``overloaded``, ``stream_broken``, ``no_response`` after the stream opened) are set by the adapters, which
    know whether any output had arrived."""
    if http_status is not None and (http_status >= 500 or http_status == 408) and code not in ("quota_exceeded",):
        return "server_error"
    if http_status == 429 and code != "quota_exceeded":
        return "rate_limited"
    return _CLASS_BY_CODE.get(code or "", "bad_request")

# Inline attachments travel base64-encoded inside the request body. 20 MB of
# raw bytes is a conservative ceiling that every supported API accepts
# (Gemini PDFs: 50 MB, OpenAI files: 50 MB per request).
MAX_INLINE_BYTES = 20 * 1024 * 1024

IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp"}
PDF_MIME_TYPE = "application/pdf"
ATTACHMENT_MIME_TYPES = IMAGE_MIME_TYPES | {PDF_MIME_TYPE}


class ProviderError(Exception):
    """A provider (not model-content) failure, mapped to a stable code.

    ``partial`` is set by agents to the outcome recorded so far (steps and
    ai_calls records) so callers can persist them before retrying.

    ``failure_class`` (design §2.1): what kind of failure this is, derived from the code and HTTP status unless the
    adapter knows better (a stream that broke after partial output is ``stream_broken``, one that reported an error
    before any output ``overloaded``). ``attempts`` is set by the tracer when it gives up: how many requests the
    logical call made.
    """

    def __init__(
        self,
        code: ProviderErrorCode,
        message: str,
        *,
        retryable: bool | None = None,
        provider: str | None = None,
        http_status: int | None = None,
        retry_after_s: float | None = None,
        failure_class: FailureClass | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code: ProviderErrorCode = code
        self.message = message
        self.retryable = code in _RETRYABLE_BY_DEFAULT if retryable is None else retryable
        self.provider = provider
        self.http_status = http_status
        self.retry_after_s = retry_after_s
        self.failure_class: str = failure_class or classify(code, http_status)
        self.partial: Any = None
        # Provider request id when the provider reported one (kept in the call ledger, never a secret).
        self.request_id: str | None = None
        self.attempts: int | None = None
        # Why the tracer stopped retrying this failure (``ai/retry.next_delay``: ``not_transient``, ``attempts_used``,
        # ``retry_after_too_long``, ``deadline``, ``first_token_wait``), set where it gives up; None when it never went
        # through the retry loop (a selection or live-guard failure, a limit's own stop). Routing R2's takeover reads it
        # (``routing_rules.takeover_reason``); not part of :meth:`to_dict`.
        self.retry_stop: str | None = None
        # Routing R2 part B: a request cut because no output came within the provider's ``first_token_wait_s`` (a
        # ``timeout`` of class ``no_response``); ``retry.next_delay`` never sends it again. RT7: ``response_opened`` - the
        # cut request's response had opened (the gateway answered): stop ``first_token_wait``, a model failure; else stop
        # ``response_wait``, a route failure.
        self.first_token_cut = False
        self.response_opened = False
        # A terminal provider failure may still report billed usage (for example an output cutoff).
        # Keep each reported dimension for the trace; missing counts remain unknown.
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        # RC11-A04: the earlier HTTP requests of this call the adapter recovered from (rejected_attempt), oldest first
        self.http_attempts: list[dict[str, Any]] = []

    @property
    def recovery(self) -> str:
        return RECOVERY_BY_CLASS.get(self.failure_class, "retry")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message, "retryable": self.retryable,
                               "failure_class": self.failure_class}
        if self.provider:
            out["provider"] = self.provider
        if self.http_status is not None:
            out["http_status"] = self.http_status
        if self.retry_after_s is not None:
            out["retry_after_s"] = self.retry_after_s
        if self.attempts is not None:
            out["attempts"] = self.attempts
        return out


def control_read(read: Callable[[], Any], stage: str) -> Any:
    """D2: one read of the server's own control state (``stage`` cancel / lease / live_guard). A ProviderError the read
    raises is its answer (a disabled config, a stop); anything else — the database did not answer — becomes
    ``control_unavailable`` (class ``local``, not retried, recovery ``retry_definition``) from the original exception,
    with a fixed text and the exception type only (a driver's message can carry the host or the SQL)."""
    try:
        return read()
    except ProviderError:
        raise
    except Exception as exc:
        raise _unavailable(stage, exc) from exc


def _unavailable(stage: str, exc: BaseException) -> ProviderError:
    return ProviderError("control_unavailable", f"the server could not read its {stage} state ({type(exc).__name__})",
                         retryable=False)


#: C14: control reads of this process — answered, unknown (``control_read_unknown_total``) and the slowest answer.
CONTROL_READS: dict[str, float] = {"reads": 0, "unknown_total": 0, "max_ms": 0.0}


class ControlRead:
    """C11: one control state a step attempt reads again and again (its run's cancel flag, its lease, a live guard).

    A read the database does not answer is *unknown*: None is returned (never a stop, never "cancelled"), the warning
    ``control_read_unknown`` is logged, counted, and ``on_unknown(stage, exc)`` is told once per outage. The state last
    read stands until the reads have gone unanswered for ``tolerance_s`` (default the node lease: what the database
    still grants this attempt), counted from the first unanswered read of the outage — a quiet gap between two reads
    (a drawing package drawn for minutes) is no outage; a read failing after that is ``control_unavailable``
    (:func:`control_read`), as before. Callers that start new work wait while the state is unknown
    (``retry.CallLimits``: admission paused). A ProviderError the read raises is its answer."""

    def __init__(self, read: Callable[[], Any], stage: str, *, tolerance_s: float | None = None,
                 on_unknown: Callable[[str, BaseException], None] | None = None) -> None:
        from ...config import get_settings

        self.read, self.stage, self.on_unknown = read, stage, on_unknown
        self.tolerance_s = float(get_settings().node_lease_seconds if tolerance_s is None else tolerance_s)
        self.unknown_since: float | None = None

    def __call__(self) -> Any:
        started = time.monotonic()
        try:
            value = self.read()
        except ProviderError:
            raise
        except Exception as exc:
            now = time.monotonic()
            first = self.unknown_since is None
            if first:
                self.unknown_since = now
            if now - self.unknown_since >= self.tolerance_s:
                raise _unavailable(self.stage, exc) from exc
            CONTROL_READS["unknown_total"] += 1
            _log.warning("control_read_unknown: the %s state is unreadable (%s) for %.1f s; tolerated until %.0f s without an answer",
                         self.stage, type(exc).__name__, now - self.unknown_since, self.tolerance_s)
            if first and self.on_unknown is not None:
                self.on_unknown(self.stage, exc)
            return None
        self.unknown_since = None
        CONTROL_READS["reads"] += 1
        CONTROL_READS["max_ms"] = max(CONTROL_READS["max_ms"], round((time.monotonic() - started) * 1000, 1))
        return value


class Capabilities(BaseModel):
    """What a configured model can do. Declared by the admin, refined by tests."""

    model_config = ConfigDict(extra="forbid")

    text: bool = True
    vision: bool = False
    tools: bool = False
    structured: bool = True

    def missing(self, required: set[str] | Sequence[str]) -> list[str]:
        return [c for c in CAPABILITY_NAMES if c in set(required) and not getattr(self, c)]


class CredentialState(BaseModel):
    """Where a config's key comes from and whether it is usable (never the key itself).

    ``source`` env: ``ModelConfig.secret_ref`` names the server variable; direct: an encrypted
    key stored by the server (``version`` = its credential version, ``key_version`` = the
    master key that encrypted it). ``status`` cleared / revoked / none: no usable key."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["env", "direct"] = "env"
    version: int | None = None
    status: Literal["active", "cleared", "revoked", "none"] = "active"
    key_version: str | None = None


class ModelConfig(BaseModel):
    """Mirror of a ``model_configs`` row (design.md §4); the key never lives here."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    id: str | None = None
    label: str
    provider: ProviderKind
    model_id: str = Field(min_length=1)
    base_url: str | None = None
    secret_ref: str | None = None
    capabilities: Capabilities = Field(default_factory=Capabilities)
    is_default: bool = False
    default_for: list[str] = Field(default_factory=list)
    probe: dict[str, Any] | None = None
    enabled: bool = True
    # Bumped on every connection-relevant change (provider, model, base URL, capabilities, credential).
    config_version: int | None = None
    # None: a plain environment reference (``secret_ref``), as before W1.
    credential: CredentialState | None = None

    @model_validator(mode="after")
    def _check(self) -> "ModelConfig":
        if self.provider == "openai_compatible" and not self.base_url:
            raise ValueError("openai_compatible configs need a base_url (e.g. https://host/v1)")
        if self.provider == "gemini_openai_compatible":
            from .gemini_routing import GEMINI_OPENAI_BASE_URL, is_official_url

            if self.base_url and not is_official_url(self.base_url):
                raise ValueError("the base URL of a Gemini OpenAI-compatible configuration is fixed to "
                                 f"{GEMINI_OPENAI_BASE_URL}")
        if self.base_url and not re.match(r"^https?://", self.base_url):
            raise ValueError("base_url must start with http:// or https://")
        return self


class Message(BaseModel):
    """One conversation turn. System instructions are passed separately."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str


class ImagePart(BaseModel):
    """An inline attachment: PNG / JPEG / WEBP image or a PDF."""

    model_config = ConfigDict(extra="forbid")

    mime_type: str
    data: bytes = Field(repr=False)
    name: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "ImagePart":
        if self.mime_type not in ATTACHMENT_MIME_TYPES:
            raise ValueError(f"unsupported attachment type {self.mime_type}; use PNG, JPEG, WEBP or PDF")
        if not self.data:
            raise ValueError("attachment is empty")
        return self

    @classmethod
    def from_bytes(cls, data: bytes, mime_type: str | None = None, name: str | None = None) -> "ImagePart":
        """Build a part, sniffing the type from magic bytes when it is missing or generic."""
        sniffed = sniff_mime(data)
        if sniffed and (not mime_type or mime_type in {"application/octet-stream", "binary/octet-stream"}):
            mime_type = sniffed
        return cls(mime_type=mime_type or "application/octet-stream", data=data, name=name)

    @property
    def is_pdf(self) -> bool:
        return self.mime_type == PDF_MIME_TYPE

    def data_url(self) -> str:
        return f"data:{self.mime_type};base64,{base64.b64encode(self.data).decode('ascii')}"

    def summary(self) -> dict[str, Any]:
        """Metadata safe to store in call records (never the bytes)."""
        return {
            "name": self.name,
            "mime_type": self.mime_type,
            "bytes": len(self.data),
            "sha256": hashlib.sha256(self.data).hexdigest(),
        }


def sniff_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF"):
        return PDF_MIME_TYPE
    return None


StructuredMode = Literal["json_schema_strict", "json_schema", "json_object", "prompt_only", "simulated"]


class StructuredResult(BaseModel):
    """Result of one structured-generation call.

    ``data`` is the parsed JSON object, or ``None`` with ``parse_error`` set
    when the model returned malformed JSON (a model mistake the agents repair,
    not a provider failure).
    """

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    data: dict[str, Any] | None
    text: str
    parse_error: str | None = None
    provider: str
    model_id: str
    request_id: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int = 0
    finish_reason: str | None = None
    structured_mode: StructuredMode
    notes: list[str] = Field(default_factory=list)
    simulated: bool = False
    #: Streaming adapters: milliseconds from sending the request to the first text piece (None when unknown).
    first_token_ms: int | None = None
    #: The part of ``tokens_in`` the provider reports it read from its prompt cache (Chat Completions
    #: ``prompt_tokens_details.cached_tokens``, Responses ``input_tokens_details.cached_tokens``, Gemini
    #: ``cached_content_token_count``); None when it reported none. Read only: nothing is sent differently and the cost
    #: figures keep the full input price.
    tokens_in_cached: int | None = None
    #: RC11-A04: the earlier HTTP requests of this call the adapter recovered from (:func:`rejected_attempt`), oldest
    #: first; this result is the last request.
    http_attempts: list[dict[str, Any]] = Field(default_factory=list)


def rejected_attempt(err: ProviderError, *, mode: str | None, started: float, then: str) -> dict[str, Any]:
    """One HTTP request of a call that the adapter answered by changing the request (a rejected parameter or schema
    mode) and sending it again (RC11-A04). ``started``: its ``time.time()``. The tracer records it as its own failed
    ``ai_calls`` row of the call (no usage is known); ``then`` says what the adapter did next."""
    return {"mode": mode, "started_at": datetime.fromtimestamp(started, timezone.utc).isoformat(timespec="milliseconds"),
            "latency_ms": int((time.time() - started) * 1000), "error_code": err.code,
            "error": f"{err.code}: {clip(err.message, 500)}", "failure_class": err.failure_class,
            "request_id": err.request_id, "then": then}


class ConnectionTest(BaseModel):
    """Outcome of :meth:`ModelProvider.test_connection`.

    ``detected`` maps capability names to True / False, or None when the test
    could not determine it (e.g. tool calling is never probed).
    """

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    ok: bool
    provider: str
    model_id: str
    latency_ms: int | None = None
    error_code: ProviderErrorCode | None = None
    error_message: str | None = None
    retryable: bool | None = None
    detected: dict[str, bool | None] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)
    simulated: bool = False
    #: gemini_openai_compatible only: the route class the key took (never the endpoint or the key).
    route: Literal["official", "gateway"] | None = None


class ListedModel(BaseModel):
    """One model an endpoint offers to a key (:meth:`ModelProvider.list_models`); ``id`` is a model_id."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str | None = None


#: At most this many listed models are returned (gateways can route hundreds).
LIST_MODELS_MAX = 500


#: A ``missing_key`` message outside an administrator's configuration view (F-P1, AC35): the error is stored with requests
#: and shown to requesters, so it never names the key's variable or a secret file's path.
KEY_UNAVAILABLE = "no usable key on the server"
#: A ``gateway_not_configured`` message outside an administrator's view (F-P1): ``gemini_routing``'s own text names the
#: gateway's setting.
GATEWAY_UNAVAILABLE = "this key goes to the server's gateway, which is not configured"


def resolve_secret(secret_ref: str | None, *, env: Mapping[str, str] | None = None, detailed: bool = False) -> str:
    """Resolve ``env:NAME`` or ``file:/path`` to the key. Never logs or echoes it.

    ``file:`` supports secrets mounted as files (Cloud Run + Secret Manager).
    Raises ProviderError(missing_key), never naming the value; only ``detailed``
    (an administrator's view) names the reference, else :data:`KEY_UNAVAILABLE`.
    """
    if not secret_ref:
        raise ProviderError("missing_key", "this model configuration has no secret_ref (expected env:NAME)")
    scheme, _, target = secret_ref.partition(":")
    if scheme == "env" and target:
        value = (env if env is not None else os.environ).get(target, "")
        if not value.strip():
            raise ProviderError("missing_key", f"environment variable {target} is not set on the server" if detailed
                                else KEY_UNAVAILABLE)
        return value.strip()
    if scheme == "file" and target:
        path = Path(target)
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            raise ProviderError("missing_key", f"secret file {target} is not readable on the server" if detailed
                                else KEY_UNAVAILABLE) from None
        if not value:
            raise ProviderError("missing_key", f"secret file {target} is empty" if detailed else KEY_UNAVAILABLE)
        return value
    raise ProviderError("missing_key", "secret_ref must look like env:NAME or file:/path")


#: Shortest piece of a configured key that is removed wherever it appears (echoed prefixes, clipped keys).
MIN_KEY_FRAGMENT = 8
#: Key-shaped tokens of the major providers / gateways, also masked echoes such as ``sk-proj-ab…wxyz``.
_KEY_SHAPED = re.compile(r"\bsk[-_][A-Za-z0-9_\-*.…]{6,}|\bAIza[0-9A-Za-z_\-]{8,}|\bAQ\.[0-9A-Za-z_\-]{8,}"
                         r"|\b(?:gsk|xai|ghp|hf)[-_][A-Za-z0-9]{8,}")
#: "Incorrect API key provided: <token>" and similar echoes of whatever key a gateway received.
_KEY_ECHO = re.compile(r"(?i)(\bapi[\s_-]?key\b[^:=\n]{0,30}[:=]\s*)[^\s,;'\"]{6,}")


def _key_fragments(text: str, secret: str) -> list[tuple[int, int]]:
    """Spans of ``text`` that are a piece (>= MIN_KEY_FRAGMENT chars) of ``secret``, longest match from each start."""
    n = MIN_KEY_FRAGMENT
    if len(secret) < n:
        return []
    grams = {secret[i:i + n] for i in range(len(secret) - n + 1)}
    spans: list[tuple[int, int]] = []
    i = 0
    while i <= len(text) - n:
        if text[i:i + n] in grams:
            j = i + n
            while j < len(text) and text[i:j + 1] in secret:
                j += 1
            spans.append((i, j))
            i = j
        else:
            i += 1
    return spans


class EndpointHost(str):
    """F-P1: an endpoint's host among :func:`redact`'s secrets (:func:`endpoint_secrets`). It is removed wherever it
    stands as a whole name (:func:`host_pattern`: any case, any length, e.g. ``gw`` or ``proxy``), and a host of
    :data:`MIN_KEY_FRAGMENT` or more characters also by its pieces of that length, in any case (a host a clip cut off);
    never by the key rules' 6-character floor."""


#: Hosts match in any case; an ASCII-only fold keeps every index (``str.lower`` may lengthen a character).
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def host_pattern(hosts: Iterable[str | None]) -> re.Pattern[str] | None:
    """One pattern matching each of ``hosts`` as a whole name, in any case: never inside a longer name (``gw`` not in
    ``gwx`` or ``my-gw``); a longer host's own tail is (``api.gw`` → ``api.***``). None without a host."""
    names = sorted({h.lower() for h in hosts if h}, key=lambda h: (-len(h), h))
    return _host_pattern(tuple(names)) if names else None


@functools.lru_cache(maxsize=32)
def _host_pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w-])", re.IGNORECASE)


def redact(text: str | None, secrets: Sequence[str | None]) -> str:
    """Remove any secret value, any piece of one (>= 8 chars: echoed prefixes, clipped keys) and obvious
    key-shaped tokens from text; an :class:`EndpointHost` wherever it stands as a whole name (:func:`host_pattern`), and
    any piece of one (>= 8 chars, any case). Redact before any clip: ``clip(redact(text, secrets), n)``."""
    out = text or ""
    endpoint = [s for s in secrets if isinstance(s, EndpointHost)]
    hosts = host_pattern(endpoint)
    if hosts is not None:
        out = hosts.sub("***", out)
    for h in endpoint:  # a host cut off (a clip before this redaction) or inside a longer word: its pieces, as a key's
        spans = _key_fragments(out.translate(_ASCII_LOWER), h.translate(_ASCII_LOWER))
        for a, b in reversed(spans):
            out = out[:a] + "***" + out[b:]
    for s in secrets:
        if isinstance(s, EndpointHost):
            continue
        if s and len(s) >= 6:
            out = out.replace(s, "***")
            spans = _key_fragments(out, s)
            for a, b in reversed(spans):
                out = out[:a] + "***" + out[b:]
    # API keys of the major providers, in case a proxy echoes a different key; bearer tokens of gateways.
    out = _KEY_SHAPED.sub("***", out)
    out = _KEY_ECHO.sub(r"\1***", out)
    out = re.sub(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/\-]{12,}=*", r"\1***", out)
    return out


def endpoint_secrets(base_url: str | None) -> tuple[str, ...]:
    """F-P1 (AC35): what :func:`redact` also removes from a server's error text, besides the key: the host of the
    endpoint the client calls (a gateway's or a CDN's error page may name it, and the text is stored with the request
    and read by its requester), as an :class:`EndpointHost`: a whole-name rule of any length, plus its pieces of 8.
    Empty without a base URL (the SDK's own public default)."""
    from urllib.parse import urlsplit

    try:
        host = urlsplit(base_url.strip()).hostname if isinstance(base_url, str) else None
    except ValueError:
        return ()
    return (EndpointHost(host),) if host else ()


def clip(text: str | None, limit: int = 500) -> str:
    s = text or ""
    return s if len(s) <= limit else s[: limit - 1] + "…"


_FENCE_RE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?```\s*$", re.DOTALL)


def parse_json_object(text: str) -> tuple[dict[str, Any] | None, str | None]:
    """Parse a JSON object from model text; tolerate code fences and stray prose."""
    s = (text or "").strip()
    if not s:
        return None, "empty response text"
    m = _FENCE_RE.match(s)
    if m:
        s = m.group(1).strip()
    try:
        data = json.loads(s)
    except json.JSONDecodeError as first:
        start, end = s.find("{"), s.rfind("}")
        if start == -1 or end <= start:
            return None, f"response is not JSON: {first.msg} at char {first.pos}"
        try:
            data = json.loads(s[start : end + 1])
        except json.JSONDecodeError as e:
            return None, f"response is not valid JSON: {e.msg} at char {e.pos}"
    if not isinstance(data, dict):
        return None, f"expected a JSON object, got {type(data).__name__}"
    return data, None


def map_transport_error(exc: BaseException, provider: str) -> ProviderError | None:
    """Classify httpx / httpx2 / socket transport errors (google-genai uses httpx,
    openai 3.x uses httpx2). Returns None when ``exc`` is not a transport error."""
    for name in ("httpx", "httpx2"):
        try:
            mod = __import__(name)
        except ImportError:  # pragma: no cover
            continue
        if isinstance(exc, mod.TimeoutException):
            return ProviderError("timeout", "the model provider did not respond in time", provider=provider)
        if isinstance(exc, mod.TransportError):
            return ProviderError("network", f"cannot reach the model provider ({type(exc).__name__})", provider=provider)
    if isinstance(exc, TimeoutError):
        return ProviderError("timeout", "the model provider did not respond in time", provider=provider)
    if isinstance(exc, ConnectionError):
        return ProviderError("network", f"cannot reach the model provider ({type(exc).__name__})", provider=provider)
    return None


def check_attachments(images: Sequence[ImagePart] | None, provider: str, *, allow_pdf: bool = True) -> None:
    """Enforce the inline-size limit and PDF support before sending anything."""
    if not images:
        return
    total = sum(len(i.data) for i in images)
    if total > MAX_INLINE_BYTES:
        raise ProviderError(
            "invalid_request",
            f"attachments total {total / 1_048_576:.1f} MB, above the {MAX_INLINE_BYTES // 1_048_576} MB inline limit",
            provider=provider,
        )
    if not allow_pdf and any(i.is_pdf for i in images):
        raise ProviderError(
            "unsupported_capability",
            "this provider endpoint does not accept PDF input; upload page images (PNG/JPEG) instead",
            provider=provider,
        )


def schema_prompt_suffix(json_schema: dict[str, Any]) -> str:
    """Instructions appended when the schema is carried in the prompt instead of the native format."""
    return (
        "\n\nRespond with a single JSON object only (no prose, no code fences). "
        "It must validate against this JSON Schema:\n"
        + json.dumps(json_schema, separators=(",", ":"), ensure_ascii=False)
    )


#: Compatible chat requests do not repeat an operation schema. The model already knows how to
#: model; the server validates the returned object. A reply with a requirement list also gets the key
#: index of each requirement kind (:func:`compatible_prompt_guidance`). The design-plan contract is not
#: one of those schemas: without it the model invents the envelope and enums, and server validation rejects the reply.
JSON_REPLY_HINT = (
    "\n\nReturn one JSON object only, no prose or code fences. "
    "Follow the fields named in the instructions. The server checks the object."
)
_PROMPT_SCHEMA_NAMES = frozenset({"partroute_design_plan", "partroute_drawing_model_plan",
                                  "partroute_drawing_candidate_patch", "partroute_drawing_source_review",
                                  "partroute_drawing_capability_review"})


def compatible_schema_mode(config: ModelConfig) -> StructuredMode:
    """Select a deployment-approved schema dialect for one saved compatible config."""
    from app.config import get_settings

    if config.id and config.id in get_settings().ai_compatible_non_strict_config_ids:
        return "json_schema"
    return "json_schema_strict"


def compatible_prompt_guidance(json_schema: dict[str, Any], schema_name: str | None = None) -> str:
    """System-prompt suffix for one compatible chat request.

    Operation schemas stay out: a short JSON reminder, and for a reply with a requirement list the key index of
    every requirement kind generated from that reply schema (names only; a field stated only in the schema would
    otherwise never reach the model). Small design/source-plan, source-review and candidate-patch contracts
    are copied in portable, reference-inlined form: the model must emit their exact envelope, and a
    response-schema parameter is not how this gateway receives it.
    """
    from .schema_dialects import key_index, wire_schema_for_compatible

    if schema_name not in _PROMPT_SCHEMA_NAMES:
        return JSON_REPLY_HINT + key_index(json_schema, "requirements", "requirement")
    return schema_prompt_suffix(wire_schema_for_compatible(json_schema, strict=False))


def schema_budget_text(json_schema: dict[str, Any], config: ModelConfig | None, *,
                       schema_name: str | None = None) -> str:
    """Schema text counted by context budgets, including compatible-server prompt guidance.

    Compatible operation requests count a short JSON reminder and any requirement key index. Plan/review/patch
    requests count the schema copied into the prompt. Other providers retain the source schema.
    """
    from .gemini_routing import CHAT_COMPLETIONS_KINDS

    if config is not None and config.provider in CHAT_COMPLETIONS_KINDS:
        return compatible_prompt_guidance(json_schema, schema_name)
    return json.dumps(json_schema, ensure_ascii=False)


def safe_schema_name(name: str) -> str:
    """OpenAI requires ^[A-Za-z0-9_-]{1,64}$ for schema names; use it everywhere."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", name or "result")[:64]
    return cleaned or "result"


def probe_png(rgb: tuple[int, int, int] = (220, 20, 20), size: int = 16) -> bytes:
    """A tiny solid-colour PNG used by connection tests to probe vision support."""
    raw = b"".join(b"\x00" + bytes(rgb) * size for _ in range(size))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


PROBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "color": {"type": "string", "enum": ["red", "green", "blue", "other"]},
    },
    "required": ["ok", "color"],
    "additionalProperties": False,
}
PROBE_SYSTEM = "You are a connectivity probe. Answer with the requested JSON only."
PROBE_TEXT = 'Return {"ok": true, "color": "other"}.'
PROBE_VISION_TEXT = 'Return {"ok": true, "color": <dominant colour of the attached image: red, green, blue or other>}.'


class ModelProvider(ABC):
    """Adapter interface (design.md §8)."""

    provider_name: ClassVar[str] = "base"
    #: The step of a routing R2 frozen chain this provider serves (1-3): set by ``services.routing_takeover.Unit.provider``
    #: and stamped on each call's identity (``ai_calls.chain_step``); None for any other provider (a version-1 bundle, the
    #: flag off, a reader not converted to the chain).
    chain_step: int | None = None
    #: Routing R2 part B (hang cover): the longest wait for a request's first output, set by
    #: ``services.routing_takeover.Unit.provider`` on the step a unit started on when its bundle froze ``routing.hang_cover``
    #: and a next step could take over (``routing_rules.FIRST_TOKEN_WAIT_S``). A request with no output by then is cut:
    #: ``timeout``, class ``no_response``, ``ProviderError.first_token_cut``. RT9: a request whose own limit is not longer
    #: than this waits half its limit (``timeouts.first_token_seconds``). None (every other provider): no such wait,
    #: the request's own time limits only, as before.
    first_token_wait_s: float | None = None
    #: F-P1: True only on an administrator's connection test, detection or model list (``services.ai.provider_from_snapshot``
    #: with ``guard`` False, ``api.ai.list_models``): a call-time resolve error may then name a server setting (the
    #: gateway's, ``gemini_routing.routed_base_url``). Every other provider's errors are stored with the request and read
    #: by its requester.
    detailed_errors: bool = False

    def __init__(self, config: ModelConfig, *, env: Mapping[str, str] | None = None) -> None:
        self.config = config
        self._env = env
        self._bound_secret: str | None = None
        self._guard: Callable[[], None] | None = None
        #: The frozen model slot (assistant / modeling / intake / planning) this provider was built for: set by
        #: ``services.ai.provider_from_snapshot`` and stamped on each call's identity; None for any other provider.
        self.frozen_slot: str | None = None

    @property
    def model_id(self) -> str:
        return self.config.model_id

    @property
    def config_id(self) -> str | None:
        return self.config.id

    @property
    def capabilities(self) -> Capabilities:
        return self.config.capabilities

    @property
    def simulated(self) -> bool:
        return False

    def resolve_secret(self) -> str:
        if self._bound_secret is not None:
            return self._bound_secret
        return resolve_secret(self.config.secret_ref, env=self._env, detailed=self.detailed_errors)

    def bind_secret(self, secret: str) -> None:
        """Use this key instead of resolving ``secret_ref`` (the server resolver's direct / frozen keys)."""
        self._bound_secret = secret

    def bind_guard(self, guard: Callable[[], None]) -> None:
        """``guard()`` runs before every model request and raises ProviderError when the configuration
        was disabled or its credential cleared / revoked meanwhile (live restrictions, W1)."""
        self._guard = guard

    def check_live(self) -> None:
        if self._guard is not None:
            control_read(self._guard, "live_guard")

    @contextmanager
    def prefer_prompt_schema(self) -> Iterator[None]:
        """Scope a schema-transport compatibility preference without changing model configuration.

        Adapters opt in when native structured decoding is unsuitable for a caller's schema. The default
        keeps their existing protocol; every caller still validates the reply with the original schema.
        """
        yield

    @contextmanager
    def prompt_cache_key(self, key: str | None) -> Iterator[None]:
        """Scope a prompt-cache routing key for the requests made in this context (option ``prompt_cache``, task
        11-19-modeling-speed-quick-wins design §9.3). Only the Chat Completions adapter sends one; the default sends
        nothing, so every other adapter's requests are unchanged. ``None``: no key."""
        yield

    @abstractmethod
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
        """Ask for one JSON object shaped by ``json_schema``.

        Images (or PDFs) are attached to the last user message. Raises
        ProviderError for provider failures; returns ``data=None`` with
        ``parse_error`` when the model's text is not a JSON object.
        """

    @abstractmethod
    def test_connection(self, *, timeout_s: float = 20) -> ConnectionTest:
        """Cheap live check: auth, model id, structured output, optional vision probe."""

    def list_models(self, *, timeout_s: float = 15) -> list[ListedModel]:
        """The models the endpoint offers to this key, sorted by id (a listing call, no generation).
        Raises ProviderError; providers that cannot list say so with ``unsupported_capability``."""
        raise ProviderError("unsupported_capability", f"{self.provider_name} cannot list its models",
                            provider=self.provider_name, retryable=False)

    def _probe(self, timeout_s: float) -> ConnectionTest:
        """Shared connection probe built on :meth:`generate_structured`."""
        detected: dict[str, bool | None] = {"text": None, "structured": None, "vision": None, "tools": None}
        details: dict[str, Any] = {}
        want_vision = self.capabilities.vision
        try:
            if want_vision:
                try:
                    res = self.generate_structured(
                        PROBE_SYSTEM,
                        [Message(role="user", content=PROBE_VISION_TEXT)],
                        PROBE_SCHEMA,
                        schema_name="connection_probe",
                        images=[ImagePart(mime_type="image/png", data=probe_png(), name="probe.png")],
                        timeout_s=timeout_s,
                    )
                    detected["vision"] = bool(res.data and res.data.get("color") == "red")
                except ProviderError as e:
                    if e.code not in {"invalid_request", "unsupported_capability"}:
                        raise
                    detected["vision"] = False
                    details["vision_error"] = e.message
                    res = None
                if res is None:
                    res = self.generate_structured(
                        PROBE_SYSTEM, [Message(role="user", content=PROBE_TEXT)], PROBE_SCHEMA,
                        schema_name="connection_probe", timeout_s=timeout_s,
                    )
            else:
                res = self.generate_structured(
                    PROBE_SYSTEM, [Message(role="user", content=PROBE_TEXT)], PROBE_SCHEMA,
                    schema_name="connection_probe", timeout_s=timeout_s,
                )
        except ProviderError as e:
            return ConnectionTest(
                ok=False, provider=self.provider_name, model_id=self.model_id,
                error_code=e.code, error_message=e.message, retryable=e.retryable,
                detected=detected, details=details, simulated=self.simulated,
            )
        detected["text"] = True
        detected["structured"] = res.data is not None and res.structured_mode in {"json_schema_strict", "json_schema", "simulated"}
        details.update({"structured_mode": res.structured_mode, "reported_model": res.model_id, "notes": res.notes})
        ok = res.data is not None and res.data.get("ok") is True
        return ConnectionTest(
            ok=ok,
            provider=self.provider_name,
            model_id=self.model_id,
            latency_ms=res.latency_ms,
            error_code=None if ok else "bad_response",
            error_message=None if ok else f"probe reply was not the expected JSON: {clip(res.parse_error or res.text, 200)}",
            retryable=None if ok else False,
            detected=detected,
            details=details,
            simulated=self.simulated,
        )
