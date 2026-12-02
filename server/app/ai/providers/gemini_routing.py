"""Key-based endpoint routing of ``gemini_openai_compatible`` model configurations.

A configuration of this kind speaks Chat Completions like ``openai_compatible``, but its endpoint follows the key:
an official Google key goes to Google's OpenAI-compatible endpoint (:data:`GEMINI_OPENAI_BASE_URL`), any other key
goes to the deployment's Gemini gateway (``PARTROUTE_AI_GATEWAY_URL_GEMINI``, else the legacy
``PARTROUTE_AI_GATEWAY_URL``). An official key is never sent to the gateway, and a non-Google key without a usable
gateway setting fails closed (``gateway_not_configured``) before any client exists: there is no fallback to Google.

An ``openai_compatible`` configuration goes to the deployment's OpenAI gateway (``PARTROUTE_AI_GATEWAY_URL_OPENAI``)
when that is an http(s) URL, else to its stored ``base_url`` (:data:`OPENAI_BASE_URL` for configurations made in the
web); it never fails for want of the setting. Both client-construction points (``openai_provider`` and
``harness/tool_agent``) call :func:`effective_base_url` / :func:`routed_base_url` / :func:`compatible_base_url`, so
every request path, connection test, detection and model list goes to the same address.

Pure: no database, no network. Settings are read only through ``get_settings()``. See PROVIDER_NOTES.md,
"Gemini OpenAI-compatible (key-routed)".
"""

from __future__ import annotations

import re
from typing import Final, Literal

from .base import GATEWAY_UNAVAILABLE, ModelConfig, ProviderError

GEMINI_OPENAI_BASE_URL: Final = "https://generativelanguage.googleapis.com/v1beta/openai/"
ROUTED_KIND: Final = "gemini_openai_compatible"
#: OpenAI's standard base URL: what the web stores for a new ``openai_compatible`` configuration (modelConfigForm.ts).
OPENAI_BASE_URL: Final = "https://api.openai.com/v1"
COMPATIBLE_KIND: Final = "openai_compatible"
#: Google Gemini API key prefixes (community-established, not in Google's docs; evidence 2026-11-16 in
#: .trellis/tasks/11-16-gemini-openai-compatible-routing/research/). AQ. = auth key (AI Studio default since 2026-05-28),
#: AIza = Standard key (still valid when restricted). Case-sensitive.
OFFICIAL_KEY_PREFIXES: Final = ("AQ.", "AIza")
#: Kinds that speak Chat Completions at a base URL (the compatible prompt / budget / transport rules apply).
CHAT_COMPLETIONS_KINDS: Final = frozenset({COMPATIBLE_KIND, ROUTED_KIND})

Route = Literal["official", "gateway"]

_GATEWAY_URL = re.compile(r"^https?://[^\s/]+\S*$")
#: Never names the key or the setting's value; names the setting, so only an administrator's view raises it (``detailed``),
#: every other caller :data:`~.base.GATEWAY_UNAVAILABLE` (F-P1: a call-time error is stored with the request).
GATEWAY_NOT_CONFIGURED_MESSAGE: Final = (
    "this key is not an official Google key, so it goes to the server's gateway, but PARTROUTE_AI_GATEWAY_URL_GEMINI is "
    "not set to an http(s) URL on this server"
)


def key_route(key: str) -> Route:
    """``official`` when the trimmed key starts with an official Google prefix, else ``gateway``."""
    return "official" if (key or "").strip().startswith(OFFICIAL_KEY_PREFIXES) else "gateway"


def _http_url(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if value and _GATEWAY_URL.match(value) else None


def gateway_base_url() -> str | None:
    """The Gemini route's gateway: ``PARTROUTE_AI_GATEWAY_URL_GEMINI``, or when that is unset or empty the legacy
    ``PARTROUTE_AI_GATEWAY_URL``; None when the one in effect is not an http(s) URL."""
    from app.config import get_settings

    s = get_settings()
    return _http_url((s.ai_gateway_url_gemini or "").strip() or s.ai_gateway_url)


def openai_gateway_url() -> str | None:
    """The OpenAI route's gateway (``PARTROUTE_AI_GATEWAY_URL_OPENAI``), or None when unset, empty or not http(s)."""
    from app.config import get_settings

    return _http_url(get_settings().ai_gateway_url_openai)


def compatible_base_url(stored: str | None) -> str | None:
    """The address an ``openai_compatible`` client uses: the OpenAI gateway when configured, else ``stored``."""
    return openai_gateway_url() or stored


def routed_base_url(key: str, *, detailed: bool = False) -> tuple[Route, str]:
    """The route class and endpoint for ``key``. Raises ProviderError(gateway_not_configured) for a non-Google key when
    no usable gateway is configured; the gateway setting is never consulted for an official key. Its text names the
    setting only when ``detailed`` (an administrator's configuration view, test, detection or model list)."""
    if key_route(key) == "official":
        return "official", GEMINI_OPENAI_BASE_URL
    url = gateway_base_url()
    if url is None:
        raise ProviderError("gateway_not_configured", GATEWAY_NOT_CONFIGURED_MESSAGE if detailed else GATEWAY_UNAVAILABLE,
                            retryable=False, provider=ROUTED_KIND)
    return "gateway", url


def effective_base_url(config: ModelConfig, key: str, *, detailed: bool = False) -> str | None:
    """The base URL a client for ``config`` uses with ``key``: routed for the routed kind, the OpenAI gateway (when
    configured) for ``openai_compatible``, else ``config.base_url``."""
    if config.provider == ROUTED_KIND:
        return routed_base_url(key, detailed=detailed)[1]
    if config.provider == COMPATIBLE_KIND:
        return compatible_base_url(config.base_url)
    return config.base_url


def is_official_url(url: str | None) -> bool:
    """True when ``url`` is Google's OpenAI-compatible base URL (whitespace and trailing slash tolerant)."""
    return url is not None and url.strip().rstrip("/") == GEMINI_OPENAI_BASE_URL.rstrip("/")
