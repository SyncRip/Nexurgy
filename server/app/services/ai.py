"""Model configs from the database → provider adapters; AI call records.

Simulation (a deterministic fake model) is used ONLY when
PARTROUTE_AI_SIMULATION=true. Every simulated result is labelled
`simulated: true` in revisions, steps and ai_calls, and never counts as a
real model run.

One resolver (W1, architecture §7) serves every use: ``provider_for`` (all real calls), the
connection test, ``/system/capabilities``, the model list readiness and the context budgets.
An AI operation, a planning attempt and a run resolve the explicit or default configuration
into an exact **snapshot** before their first context build (``freeze_model``)::

    {"v": 1, "purpose", "requested_config_id", "config_id", "config_version", "label", "provider",
     "model_id", "base_url", "capabilities", "credential": {"source", "version", "env_generation"?},
     "resolved_at"}

(or ``{"v": 1, "purpose", "requested_config_id", "simulated": true}``). A snapshot holds no key and
no reference value; it points at a credential version. ``provider_for(db, purpose, snapshot)`` builds
the provider of exactly that snapshot and enforces the live restrictions: a disabled configuration,
a cleared / revoked credential version and a changed environment value stop it with
config_disabled / credential_cleared / credential_revoked / credential_changed; a replaced (not
revoked) older direct key keeps serving the snapshots made with it. Later edits of the
configuration only affect new snapshots. Nothing silently switches model, provider or key. The one
exception is model routing R2's frozen chain (``services/routing_chains.py``, bundle version 2): the
next step frozen at the root takes over only on the listed codes, and the takeover is recorded and shown.
"""

from __future__ import annotations

import functools
import logging
import re
import time
import uuid
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session, object_session

from ..ai import call_identity, registry
from ..ai.providers.base import (
    GATEWAY_UNAVAILABLE,
    KEY_UNAVAILABLE,
    MIN_KEY_FRAGMENT,
    Capabilities,
    CredentialState,
    ModelConfig,
    ModelProvider,
    ProviderError,
    endpoint_secrets,
    host_pattern,
    resolve_secret,
)
from ..ai.providers.gemini_routing import GATEWAY_NOT_CONFIGURED_MESSAGE, gateway_base_url, openai_gateway_url
from ..ai.registry import (
    REQUIRED_CAPABILITIES,
    config_status,
    credential_issue,
    select_config,
)
from ..config import get_settings
from ..models import AiCall, ModelConfigRow, ModelCredential
from . import model_credentials as creds

#: A config id, or a frozen snapshot (dict) from :func:`freeze_model` — the third argument of ``provider_for``.
ModelRef = uuid.UUID | str | dict | None
SNAPSHOT_VERSION = 1
CORE_PURPOSES = ("assistant", "modeling", "intake", "planning")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _uuid(v: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(v)) if v else None
    except ValueError:
        return None


# --- configs ---------------------------------------------------------------------------------------


def to_config(row: ModelConfigRow, cred: ModelCredential | None = None) -> ModelConfig:
    """The pydantic mirror of a row, with its credential state (never the key)."""
    if cred is None and row.credential_source == "direct" and row.credential_version is not None:
        sess = object_session(row)
        cred = creds.credential(sess, row.id, row.credential_version) if sess is not None and row.id is not None else None
    state = CredentialState(
        source=row.credential_source or "env",  # type: ignore[arg-type]
        version=row.credential_version,
        status=row.credential_status or "active",  # type: ignore[arg-type]
        key_version=cred.key_version if cred is not None else None,
    )
    from .model_probes import projection

    return ModelConfig(
        default_for=list(row.default_for or []), probe=projection(row, object_session(row)),
        id=str(row.id) if row.id else None,
        label=row.label,
        provider=row.provider,  # type: ignore[arg-type]
        model_id=row.model_id,
        base_url=row.base_url,
        secret_ref=row.secret_ref,
        capabilities=row.capabilities or {},
        is_default=row.is_default,
        enabled=row.enabled,
        config_version=row.config_version,
        credential=state,
    )


def enabled_configs(db: Session) -> list[ModelConfig]:
    return [to_config(r) for r in db.scalars(select(ModelConfigRow).where(ModelConfigRow.enabled.is_(True))).all()]


def all_configs(db: Session) -> list[ModelConfig]:
    return [to_config(r) for r in db.scalars(select(ModelConfigRow)).all()]


# --- snapshots -------------------------------------------------------------------------------------


def is_snapshot(ref: Any) -> bool:
    return isinstance(ref, dict) and ref.get("v") == SNAPSHOT_VERSION and (bool(ref.get("config_id")) or ref.get("simulated") is True)


#: Snapshot keys a requester never receives (F-P1, AC35): the gateway URL, and the route id (a hash of the host and the
#: key's reference, against which a guess could be confirmed).
PRIVATE_SNAPSHOT_KEYS = ("base_url", "route_id")
#: Error codes whose stored text may name a key's variable or file, a master key or a server setting: a requester's reply
#: shows this text instead (F-P1; also rows stored before ``registry.credential_issue`` stopped naming them).
PUBLIC_ERROR_TEXT = {
    "missing_key": KEY_UNAVAILABLE,
    "master_key_missing": "no usable credential master key on the server, so the stored key cannot be used",
    "decrypt_failed": "the stored key was encrypted with a master key this server does not have",
    "gateway_not_configured": GATEWAY_UNAVAILABLE,
}
#: Text an error of another code joined in (``registry.select_config`` under ``config_disabled``; rows stored before the
#: source stopped naming them) or a call-time ``ai.credentials`` text holds, and what a requester reads instead: a key's
#: variable or file, the gateway's setting, the credential master key's setting, version and parse error. A quoted error
#: is often clipped (``clip``: cut anywhere, "…" appended; a placement note, a model-call step), so each also matches a
#: cut tail: the variable or file without its sentence, a setting's name without its parentheses (F-P1 round 4).
_PRIVATE_TEXT = (
    (re.compile(r"environment variable \S+(?: is not set on the server)?"), KEY_UNAVAILABLE),
    (re.compile(r"secret file (?:.+? is (?:not readable on the server|empty)|\S+)"), KEY_UNAVAILABLE),
    (re.compile(re.escape(GATEWAY_NOT_CONFIGURED_MESSAGE)), GATEWAY_UNAVAILABLE),
    (re.compile(r"\s*\(PARTROUTE_[A-Z0-9_]+\)"), ""),
    (re.compile(r"PARTROUTE_[A-Z0-9_]*"), "a server setting"),
    (re.compile(r"(en|de)crypted with master key [^\s,()]+"), r"\1crypted with a master key"),
    (re.compile(r"the credential master key is misconfigured: .*"), "the credential master key is misconfigured"),
)
#: One search before :data:`_PRIVATE_TEXT` (every string of a walked reply passes here): none of its texts can match
#: without one of these.
_PRIVATE_HINT = re.compile(r"environment variable|secret file|PARTROUTE_|master key")
#: F-P1 round 5: how long this process keeps the endpoint hosts it read (:func:`_stored_hosts`); saving a configuration
#: here forgets them at once (``api.ai._saved``).
HOSTS_TTL_S = 30.0
_hosts_read: tuple[float, frozenset[str]] | None = None


def forget_endpoint_hosts() -> None:
    """The next scrub reads the endpoint hosts again (a configuration was saved; tests: the tables were emptied)."""
    global _hosts_read
    _hosts_read = None


def _stored_hosts() -> frozenset[str]:
    """Every host a configuration's ``base_url`` names, now or when an administrator saved it (the
    ``model_config.create`` / ``update`` audit rows: a configuration pointed elsewhere since). One short control read
    per :data:`HOSTS_TTL_S`; a read that fails keeps the last set (a reply never fails on it)."""
    global _hosts_read
    now, held = time.monotonic(), _hosts_read
    if held is not None and now - held[0] < HOSTS_TTL_S:
        return held[1]
    from ..db import control_scope
    from ..models import AuditLog

    try:
        with control_scope() as db:
            urls = [*db.scalars(select(ModelConfigRow.base_url).where(ModelConfigRow.base_url.is_not(None))),
                    *db.scalars(select(AuditLog.data["fields"]["base_url"].astext).where(
                        AuditLog.subject_type == "model_config",
                        AuditLog.action.in_(("model_config.create", "model_config.update"))))]
        hosts = frozenset(h.lower() for u in urls for h in endpoint_secrets(u))
    except Exception as exc:  # noqa: BLE001 - the last set read (or none) until the next try
        logging.getLogger("partroute.control").warning("endpoint hosts not read (%s); the last set is kept", type(exc).__name__)
        hosts = held[1] if held is not None else frozenset()
    _hosts_read = (now, hosts)
    return hosts


def _host_rule() -> re.Pattern[str] | None:
    """F-P1 round 5: the endpoint hosts no requester reads, as one whole-name pattern (``base.host_pattern``): every
    configuration's (:func:`_stored_hosts`) and both gateways'. Text stored before the providers redacted them
    (``base.endpoint_secrets``: an error page naming its host) is answered with "***" in their place. Only a host that is a
    DNS name or an IP address (a dot in it; an IPv6 one's colons) is rewritten: a single-label one (``localhost``,
    ``proxy``, ``ai``) is an ordinary word of an AI answer or a user's text; the providers redact it at the source."""
    gateways = (*endpoint_secrets(gateway_base_url()), *endpoint_secrets(openai_gateway_url()))
    hosts = {h.lower() for h in (*_stored_hosts(), *gateways) if "." in h or ":" in h}
    return _reply_host_pattern(tuple(sorted(hosts, key=lambda h: (-len(h), h)))) if hosts else None


@functools.lru_cache(maxsize=32)
def _reply_host_pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    """``base.host_pattern(names)``, and each host's start of :data:`MIN_KEY_FRAGMENT` or more characters that a clip cut
    off (followed by its "…": a placement note, a model-call step or the ledger of a row stored before the providers
    redacted before clipping)."""
    whole = host_pattern(names)
    assert whole is not None
    cut = []
    for host in (h for h in names if len(h) > MIN_KEY_FRAGMENT):
        rest = ""
        for ch in reversed(host[MIN_KEY_FRAGMENT:-1]):
            rest = f"(?:{re.escape(ch)}{rest})?"
        cut.append(re.escape(host[:MIN_KEY_FRAGMENT]) + rest)
    return re.compile(whole.pattern + r"|(?<![\w-])(?:" + "|".join(cut) + r")(?=…)", re.IGNORECASE) if cut else whole


def public_message(code: Any, message: Any) -> Any:
    """An error's text as a requester may read it (F-P1): :data:`PUBLIC_ERROR_TEXT` of its code, else the text without a
    key reference or server setting joined into it (:data:`_PRIVATE_TEXT`; ``code`` None: that scrub alone, for any
    text) and without an endpoint's host (:func:`_host_rule`). Anything else is returned as it is."""
    return _public_text(code, message, _host_rule()) if isinstance(message, str) else message


def _public_text(code: Any, message: str, hosts: re.Pattern[str] | None) -> str:
    if isinstance(code, str) and code in PUBLIC_ERROR_TEXT:
        text = PUBLIC_ERROR_TEXT[code]
    elif not _PRIVATE_HINT.search(message) and (hosts is None or not hosts.search(message)):
        return message
    else:
        text = message
        for pattern, public in _PRIVATE_TEXT:
            text = pattern.sub(public, text)
        if hosts is not None:
            text = hosts.sub("***", text)
    return message if text == message else text


def _error_code(value: dict) -> Any:
    """The code :func:`public_message` reads for a record's ``message`` / ``detail``: a credential code of the record
    (``code``, ``reason``, ``provider_code``) or of its ``details`` (an operation's ``ai_unavailable`` keeps it there, its
    message being the provider's). A wrapper whose ``details`` keep the provider's text as ``detail`` has a message of its
    own (no key named; a material's chunk, "the AI model could not answer"): only that ``detail`` is replaced, by its
    own ``reason`` once the walk reaches ``details``."""
    details = value.get("details") if isinstance(value.get("details"), dict) else {}
    inner = [] if "detail" in details else [details.get("reason"), details.get("provider_code")]
    codes = [value.get("code"), value.get("reason"), value.get("provider_code"), *inner]
    return next((c for c in codes if isinstance(c, str) and c in PUBLIC_ERROR_TEXT), None)


def public_snapshots(value: Any) -> Any:
    """``value`` as a requester may see it (F-P1, AC35), at any depth: every frozen snapshot without
    :data:`PRIVATE_SNAPSHOT_KEYS` (a snapshot holds no key or key name), every error record's ``message`` /
    ``detail`` through :func:`public_message` (a selection error is stored with its snapshot), and every other string
    (a coverage item's ``reason``, a summary line, a warning) through its pattern scrub alone, so a code-valued field
    stays a code; every string without an endpoint's host (:func:`_host_rule`, read once per call). Parts without any
    of these are returned as they are; the stored value is never changed (calls, routing and resume read it)."""
    return _public(value, _host_rule())


def _public(value: Any, hosts: re.Pattern[str] | None) -> Any:
    if isinstance(value, str):
        return _public_text(None, value, hosts)
    if isinstance(value, dict):
        drop = is_snapshot(value)
        code = _error_code(value)
        out = {k: _public_text(code, v, hosts) if k in ("message", "detail") and isinstance(v, str) else _public(v, hosts)
               for k, v in value.items() if not (drop and k in PRIVATE_SNAPSHOT_KEYS)}
        return value if len(out) == len(value) and all(out[k] is value[k] for k in out) else out
    if isinstance(value, list):
        items = [_public(v, hosts) for v in value]
        return value if all(a is b for a, b in zip(items, value, strict=True)) else items
    return value


def require_simulation_allowed() -> None:
    """Simulation is a dev/test facility, including replay of an already frozen simulated model."""
    if get_settings().env == "prod":
        raise ProviderError("simulation_forbidden", "simulation is not allowed in production", retryable=False)


def _choose(db: Session, purpose: str, preferred_id: uuid.UUID | str | None) -> ModelConfig:
    """Offline explicit/purpose/global assignment; unavailable assignments raise a stable ProviderError."""
    pid = str(preferred_id) if preferred_id else None
    return select_config(all_configs(db), purpose=purpose, preferred_id=pid)  # type: ignore[arg-type]


def _snapshot_of(db: Session, cfg: ModelConfig, purpose: str, requested: uuid.UUID | str | None) -> dict[str, Any]:
    row = db.get(ModelConfigRow, uuid.UUID(str(cfg.id)))
    assert row is not None
    cred = creds.ensure_current(db, row)
    if cred is None:
        raise ProviderError("missing_key", f"model config '{row.label}' has no usable key", retryable=False)
    credential: dict[str, Any] = {"source": cred.source, "version": cred.version}
    if cred.source == "env":
        assert cred.env_ref is not None
        value = resolve_secret(cred.env_ref)  # missing_key names neither the variable nor the value (F-P1)
        credential["env_generation"] = creds.env_generation(db, cred.env_ref, value)
    return {
        "v": SNAPSHOT_VERSION,
        "purpose": purpose,
        "requested_config_id": str(requested) if requested else None,
        "config_id": str(row.id),
        "config_version": row.config_version,
        "label": row.label,
        "provider": row.provider,
        "model_id": row.model_id,
        "base_url": row.base_url,
        "capabilities": Capabilities.model_validate(row.capabilities or {}).model_dump(),
        "credential": credential,
        "resolved_at": _now_iso(),
    }


def _simulated_snapshot(purpose: str, requested: uuid.UUID | str | None) -> dict[str, Any]:
    require_simulation_allowed()
    return {"v": SNAPSHOT_VERSION, "purpose": purpose, "requested_config_id": str(requested) if requested else None,
            "simulated": True, "resolved_at": _now_iso()}


def freeze_model(db: Session, purpose: str, preferred_id: uuid.UUID | str | None) -> dict[str, Any]:
    """Resolve the explicit (or default) configuration for ``purpose`` into an exact snapshot.

    Raises ProviderError (stable code) when nothing usable is configured; with simulation on, the
    snapshot is the labelled simulated model instead. Writes only credential bookkeeping rows
    (env generation, a missing version row); the caller commits."""
    if get_settings().ai_simulation:
        require_simulation_allowed()
    try:
        cfg = _choose(db, purpose, preferred_id)
        return _snapshot_of(db, cfg, purpose, preferred_id)
    except ProviderError:
        if get_settings().ai_simulation:
            return _simulated_snapshot(purpose, preferred_id)
        raise


def freeze_model_bundle(db: Session, *, purposes=None, preferred=None, kind=None, slot=None) -> dict[str, Any]:
    """Capture every retained purpose, including a failed selection. Never defer default selection.

    With the flag ``routing`` on and ``takeover_enabled`` in the newest routing settings the bundle is version 2
    (``routing_chains.freeze_bundle``: every routed kind's chain beside the same ``entries``; ``kind`` / ``slot`` name the
    root's own unit). Otherwise it is version 1, exactly as before routing R2 (``kind`` and ``slot`` are not read)."""
    from . import routing_chains

    settings_row = routing_chains.takeover_settings(db)
    if settings_row is not None:
        return routing_chains.freeze_bundle(db, settings_row, purposes=purposes, preferred=preferred, kind=kind, slot=slot)
    entries = {}
    for purpose in (CORE_PURPOSES if purposes is None else purposes):
        try:
            entries[purpose] = {"snapshot": freeze_model(db, purpose, (preferred or {}).get(purpose))}
        except ProviderError as exc:
            entries[purpose] = {"error": exc.to_dict()}
    return {"v": SNAPSHOT_VERSION, "entries": entries}


def refreeze_failed(db: Session, bundle: Any, *, preferred=None) -> Any:
    """A copy of ``bundle`` whose failed selections are resolved again; frozen snapshots stay exactly as they were.

    A failed slot froze no model, so a retry has nothing immutable to keep there. Re-resolving it lets the recovery the
    error named (run detection, enter a key, assign a default) take effect instead of replaying the old failure. A
    version-2 bundle (routing R2) also resolves its chains' error steps again (``routing_chains.refreeze_steps``: the same
    configuration, appended to ``snapshots``), and an entry derived from a chain is read again from it, never by the slot
    rule."""
    if not isinstance(bundle, dict) or not isinstance(bundle.get("entries"), dict):
        return bundle
    chained = None
    if bundle.get("chains") is not None:
        from . import routing_chains

        if routing_chains.is_chained(bundle):
            chained = routing_chains
            bundle = routing_chains.refreeze_steps(db, bundle)
    entries = {}
    for purpose, entry in bundle["entries"].items():
        if isinstance(entry, dict) and entry.get("error"):
            derived = chained.derived_entry(bundle, entry) if chained is not None else None
            if derived is not None:
                entry = derived
            else:
                try:
                    entry = {"snapshot": freeze_model(db, purpose, (preferred or {}).get(purpose))}
                except ProviderError as exc:
                    entry = {"error": exc.to_dict()}
        entries[purpose] = entry
    return {**bundle, "entries": entries}


def bundle_model_ref(bundle: Any, purpose: str, *, legacy_snapshot: Any = None) -> dict[str, Any]:
    """Only read a frozen bundle; failure/missing slots never consult current defaults."""
    entry = (bundle.get("entries") or {}).get(purpose) if isinstance(bundle, dict) else None
    if isinstance(entry, dict) and entry.get("error"):
        error = entry["error"]
        raise ProviderError(error.get("code") or "model_snapshot_missing", error.get("message") or "model selection failed",
                            retryable=bool(error.get("retryable")), provider=error.get("provider"))
    snap = entry.get("snapshot") if isinstance(entry, dict) else None
    if not is_snapshot(snap):
        snap = legacy_snapshot
    if not is_snapshot(snap):
        raise ProviderError("model_snapshot_missing", "the original model snapshot is missing; start a new request", retryable=False)
    cfg = snapshot_config(snap)
    if cfg is not None:
        registry.require_capabilities(cfg, REQUIRED_CAPABILITIES.get(purpose, set()))
    return {**deepcopy(snap), "purpose": purpose}


def try_freeze_model(db: Session, purpose: str, preferred_id: uuid.UUID | str | None) -> dict[str, Any] | None:
    """:func:`freeze_model`, or None when nothing is usable: the use site then resolves and fails with the precise error."""
    try:
        return freeze_model(db, purpose, preferred_id)
    except ProviderError:
        return None


def frozen_ref(snapshot: Any, fallback_id: uuid.UUID | str | None) -> ModelRef:
    """What to pass to ``provider_for`` / context builds: the frozen snapshot when there is one, else the config id."""
    return snapshot if is_snapshot(snapshot) else fallback_id


def snapshot_config(snap: dict[str, Any]) -> ModelConfig | None:
    """The configuration a snapshot froze (None for the simulated model). No key, no reference."""
    if snap.get("simulated"):
        return None
    c = snap.get("credential") or {}
    return ModelConfig(
        id=str(snap["config_id"]), label=str(snap.get("label") or ""), provider=snap["provider"], model_id=snap["model_id"],
        base_url=snap.get("base_url"), capabilities=snap.get("capabilities") or {}, is_default=False, enabled=True,
        config_version=snap.get("config_version"),
        credential=CredentialState(source=c.get("source") or "env", version=c.get("version"), status="active"),
    )


def _live_check(db: Session, config_id: str, version: int | None, *, require_enabled: bool = True) -> tuple[ModelConfigRow, ModelCredential]:
    row = db.get(ModelConfigRow, uuid.UUID(config_id))
    if row is None:
        raise ProviderError("config_disabled", "the model configuration of this request no longer exists", retryable=False)
    if require_enabled and not row.enabled:
        raise ProviderError("config_disabled", f"model configuration '{row.label}' was disabled", retryable=False)
    cred = creds.credential(db, row.id, version)
    if cred is None:
        raise ProviderError("credential_cleared", f"the key of '{row.label}' used by this request no longer exists", retryable=False)
    if cred.status in ("cleared", "revoked"):
        raise ProviderError(f"credential_{cred.status}", f"the key of '{row.label}' used by this request was {cred.status}",  # type: ignore[arg-type]
                            retryable=False)
    return row, cred


def _guard(config_id: str, version: int | None):
    """Live restriction checked before every model request of a snapshot provider (own short session on the control
    pool; C11: unknown while the database does not answer, ``ControlRead``)."""
    from ..ai.providers.base import ControlRead

    def check() -> None:
        from ..db import control_scope

        with control_scope() as s:
            _live_check(s, config_id, version)

    return ControlRead(check, "live_guard")


def provider_from_snapshot(db: Session, snap: dict[str, Any], purpose: str | None = None, *,
                           guard: bool = True) -> tuple[ModelProvider, ModelConfig | None]:
    """The provider of exactly this snapshot, or ProviderError with a stable code (no request is made).

    ``guard`` False (connection tests of a saved, possibly disabled configuration): the enabled flag is not
    required and no per-request guard is bound; cleared / revoked credentials still stop it. A direct key that cannot
    be decrypted raises its code with :data:`PUBLIC_ERROR_TEXT` (F-P1), the detailed text only with ``guard`` False,
    which alone also builds a provider with ``detailed_errors`` (its call-time gateway error names the setting)."""
    if snap.get("simulated"):
        require_simulation_allowed()
        simulated = registry.build_simulated_provider((purpose or snap.get("purpose") or "modeling"))  # type: ignore[arg-type]
        simulated.frozen_slot = purpose if purpose in CORE_PURPOSES else None
        return simulated, None
    c = snap.get("credential") or {}
    row, cred = _live_check(db, str(snap["config_id"]), c.get("version"), require_enabled=guard)
    cfg = snapshot_config(snap)
    assert cfg is not None
    need = REQUIRED_CAPABILITIES.get(purpose or "", set())
    missing = cfg.capabilities.missing(need)
    if missing:
        raise ProviderError("unsupported_capability", f"model config '{cfg.label}' ({cfg.model_id}) lacks: {', '.join(missing)}",
                            provider=cfg.provider, retryable=False)
    if cred.source == "env":
        assert cred.env_ref is not None
        value = resolve_secret(cred.env_ref)
        if creds.env_generation(db, cred.env_ref, value, record=False) != c.get("env_generation"):
            raise ProviderError("credential_changed", f"the server's key behind '{cfg.label}' changed since this request started; "
                                "start it again to use the new key", retryable=False)
        secret = value
        cfg = cfg.model_copy(update={"secret_ref": cred.env_ref})
    else:
        try:
            secret = creds.decrypt(cred)
        except ProviderError as e:
            if not guard:
                raise  # an administrator's connection test or detection: the text names the master key and its setting
            # F-P1: stored with the request and read by its requester; selection never decrypts, so a wrong master key
            # is only found here
            raise ProviderError(e.code, PUBLIC_ERROR_TEXT.get(e.code, KEY_UNAVAILABLE), retryable=e.retryable) from None
    provider = registry.build_provider(cfg)  # looked up at call time (tests patch registry.build_provider)
    provider.bind_secret(secret)
    provider.frozen_slot = purpose if purpose in CORE_PURPOSES else None  # the slot every call of it is stamped with
    if guard:
        provider.bind_guard(_guard(str(row.id), cred.version))
    else:
        provider.detailed_errors = True  # an administrator's test or detection: a call-time resolve error may name a setting
    return provider, cfg


def snapshot_for_test(db: Session, row: ModelConfigRow) -> dict[str, Any]:
    """Snapshot of one saved configuration for its connection test (enabled or not; no capability requirement).
    Raises ProviderError with the credential's stable code when it has no usable key (an administrator's tests and
    detections only: the text names the key's variable or file)."""
    cfg = to_config(row)
    problem = credential_issue(cfg, detailed=True)
    if problem is not None:
        raise problem
    return _snapshot_of(db, cfg, "test", row.id)


def provider_for(db: Session, purpose: str, preferred_id: ModelRef) -> tuple[ModelProvider, ModelConfig | None]:
    """Pick the node's config (or the default) and build its adapter.

    ``preferred_id`` is a config id (resolved now, like before) or a frozen snapshot from
    :func:`freeze_model` (built exactly, with the live restrictions). Raises ProviderError
    (missing_key / config_disabled / credential_changed / …) with a message the UI can show
    when nothing usable is configured.
    """
    if is_snapshot(preferred_id):
        return provider_from_snapshot(db, preferred_id, purpose)  # type: ignore[arg-type]
    snap = freeze_model(db, purpose, preferred_id)  # type: ignore[arg-type]
    return provider_from_snapshot(db, snap, purpose)


def config_for(db: Session, purpose: str, ref: ModelRef) -> ModelConfig | None:
    """The config ``provider_for`` would use (None = simulated / nothing usable). No network, no key."""
    if is_snapshot(ref):
        return snapshot_config(ref)  # type: ignore[arg-type]
    try:
        return _choose(db, purpose, ref if not isinstance(ref, dict) else None)
    except ProviderError:
        return None


# --- frozen snapshots of runs and roles ------------------------------------------------------------

#: Node types that call a model, and the purpose they resolve.
AI_NODE_PURPOSE = {"model_3d": "modeling", "drawing_reconstruct": "modeling", "drawing_intake": "intake",
                   # W8: spec extraction chooses its model like planning (ai/spec_agent.PROVIDER_PURPOSE); parts are modeled
                   "engineering_spec": "planning", "concept_design": "planning", "assembly_from_spec": "modeling"}
#: Agent profile purpose → model purposes its calls use.
ROLE_PURPOSES = {"execute": ("agent_execute",), "review": ("agent_review",), "planner": ("planning",),
                 "general": ("agent_execute", "agent_review")}


def _entry_key(purpose: str, preferred_id: Any) -> str:
    return f"{purpose}:{preferred_id or 'default'}"


def freeze_run_models(db: Session, run: Any, *, seed: dict[str, Any] | None = None,
                      bundle: dict[str, Any] | None = None) -> None:
    """Freeze each graph choice once, preserving inherited failures as well as successful snapshots.

    Routing R2 (design §3.5): the entries keep their ``purpose:preferred`` keys and values (``workflow_design._source``
    hashes what ``run_model_ref`` reads). A run started by an operation whose bundle is version 2 copies its ``routing``,
    ``snapshots`` and ``chains`` beside them (``"v": 2``); a failed entry derived from a chain keeps its ``chain``, so a
    retry reads it again from the chain. A run with no operation that has an AI node freezes every routed kind's chains
    when new roots freeze version 2 (``routing_chains.run_bundle``); otherwise the run is version 1, as before. Converted
    places read their kind's chain (``routing_takeover.run_chain``), unconverted ones ``run_model_ref``."""
    entries: dict[str, Any] = {}
    for n in (run.graph_snapshot or {}).get("nodes") or []:
        purpose = AI_NODE_PURPOSE.get(n.get("type"))
        if purpose is None:
            continue
        preferred = (n.get("params") or {}).get("model_config_id") or None
        key = _entry_key(purpose, preferred)
        if key in entries:
            continue
        try:
            if bundle is not None and not preferred:
                entries[key] = bundle_model_ref(bundle, purpose, legacy_snapshot=seed)
            elif is_snapshot(seed) and seed.get("purpose") == purpose and (seed.get("requested_config_id") or None) == (str(preferred) if preferred else None):
                entries[key] = deepcopy(seed)
            else:
                entries[key] = freeze_model(db, purpose, preferred)
        except ProviderError as exc:
            entries[key] = {"v": SNAPSHOT_VERSION, "error": exc.to_dict()}
            source = ((bundle or {}).get("entries") or {}).get(purpose) if bundle is not None and not preferred else None
            if isinstance(source, dict) and isinstance(source.get("chain"), str):
                entries[key]["chain"] = source["chain"]
    from . import routing_chains

    # A run with no AI node reads no chain; a run whose operation froze no bundle (only its legacy ``seed``) is not a root
    # and keeps that operation's version-1 behaviour (AC21): only a run with no operation (no seed, no bundle) freezes.
    chained = routing_chains.run_bundle(db, bundle) if entries and (bundle is not None or seed is None) else None
    run.model_snapshot = ({"v": SNAPSHOT_VERSION, "entries": entries} if chained is None
                          else {"v": routing_chains.BUNDLE_VERSION, "entries": entries, **chained})


def refreeze_failed_run_models(db: Session, run: Any) -> None:
    """Resolve the run's failed selections again before a retry (see :func:`refreeze_failed`); snapshots stay. A run with
    chains (routing R2) also resolves its chains' error steps again (``routing_chains.refreeze_steps``), and an entry taken
    from a chain is read again from it, never by the slot rule."""
    stored = getattr(run, "model_snapshot", None) or {}
    entries = dict(stored.get("entries") or {})
    from . import routing_chains

    chained = routing_chains.is_chained(stored)
    bundle = routing_chains.refreeze_steps(db, stored) if chained else stored
    changed = bundle is not stored
    for key, entry in entries.items():
        if not (isinstance(entry, dict) and entry.get("error")):
            continue
        purpose, _, preferred = key.partition(":")
        derived = routing_chains.derived_entry(bundle, entry) if chained else None
        if derived is not None:
            entries[key] = ({**deepcopy(derived["snapshot"]), "purpose": purpose} if derived.get("snapshot") is not None
                            else {"v": SNAPSHOT_VERSION, "error": derived["error"], "chain": derived["chain"]})
        else:
            try:
                entries[key] = freeze_model(db, purpose, None if preferred in ("", "default") else preferred)
            except ProviderError as exc:
                entries[key] = {"v": SNAPSHOT_VERSION, "error": exc.to_dict()}
        changed = True
    if changed:
        run.model_snapshot = {**bundle, "entries": entries}


def run_model_ref(run: Any, purpose: str, preferred_id: uuid.UUID | str | None) -> ModelRef:
    """Resolve a node only from the run's original snapshot, never a newly selected default."""
    entries = ((getattr(run, "model_snapshot", None) or {}).get("entries") or {}) if run is not None else {}
    snap = entries.get(_entry_key(purpose, str(preferred_id) if preferred_id else None))
    if is_snapshot(snap):
        return snap
    if isinstance(snap, dict) and snap.get("error"):
        return bundle_model_ref({"entries": {purpose: snap}}, purpose)
    raise ProviderError("model_snapshot_missing", "this run has no original model snapshot; start a new run", retryable=False)


def freeze_role_models(db: Session, model_config_id: uuid.UUID | str | None, profile_purpose: str | None) -> dict[str, Any]:
    """{model purpose: snapshot} of an agent role, frozen when a collaboration run starts."""
    out: dict[str, Any] = {}
    for purpose in ROLE_PURPOSES.get(profile_purpose or "general", ROLE_PURPOSES["general"]):
        snap = try_freeze_model(db, purpose, model_config_id)
        if snap is not None:
            out[purpose] = snap
    return out


def role_model_ref(role_snapshot: dict[str, Any], purpose: str) -> ModelRef:
    """A role's frozen snapshot for ``purpose`` (agent_execute also serves its tools' modeling calls), else its config id."""
    snaps = role_snapshot.get("model_snapshots") or {}
    snap = snaps.get(purpose) or (snaps.get("agent_execute") if purpose == "modeling" else None)
    if is_snapshot(snap):
        return snap
    raw = role_snapshot.get("model_config_id")
    if not raw and isinstance(role_snapshot.get("model_config"), dict):
        raw = role_snapshot["model_config"].get("id")
    return _uuid(raw)


# --- call records ----------------------------------------------------------------------------------


def call_error(data: dict[str, Any]) -> dict[str, Any] | None:
    """``ai_calls.error`` of a call record: code, message and (when reported) the provider request id. Generation
    reliability J: the failure class, its recovery action and what came next (``retry``: waited ``in_s`` before the next
    attempt, or ``stopped`` with why it was not retried)."""
    if not data.get("error"):
        return None
    out = {"code": data.get("error_code"), "message": data.get("error")}
    if data.get("request_id"):
        out["request_id"] = data["request_id"]
    from ..ai.providers.base import RECOVERY_BY_CLASS, classify

    cls = data.get("failure_class") or classify(data.get("error_code"))
    out["failure_class"] = cls
    out["recovery"] = RECOVERY_BY_CLASS.get(cls, "retry")
    if data.get("retry"):
        out["retry"] = data["retry"]
    return out


def provider_request_id(row: AiCall) -> str | None:
    """Provider request id of a stored call: the response's for a successful call, the error's for a failed one."""
    for blob in (row.response, row.error):
        rid = blob.get("request_id") if isinstance(blob, dict) else None
        if isinstance(rid, str) and rid:
            return rid
    return None


def _keep_full_messages(db: Session, request: dict[str, Any], full: dict[str, str], *,
                        prefix: str | None = None) -> dict[str, Any]:
    """BHD1 C33: each user turn the audit cut (``truncated``, its ``sha256`` in ``full``) is stored whole as a blob — its
    private blocks redacted as every stored record's, after whatever redaction the record's own content had (``full``
    travels with it: ``scrub_outcome``) — and named ``full_blob`` (with ``full_length``; ``full_redacted`` when the
    stored text is not the original, so its hash is not the original ``sha256``).

    Scoring E6: with ``prefix`` (a folder under ``eval/live/``, else ``ValueError`` before anything is written: an
    evaluation subject's ``calls/``) the text goes to the key ``prefix + sha256`` with no ``blobs`` row and is named
    ``full_key`` (``reconstruction: full_key``); it expires with the subject's folder. A store that fails leaves the turn
    as the audit cut it (``reconstruction: unknown``), logged by the error's class only: the call row is still written."""
    from ..ai.prompts import redact_private_blocks
    from ..storage import blob_store, save_blob, sha256_hex

    if prefix is not None:
        parts = prefix.split("/")
        if (not prefix.startswith("eval/live/") or not prefix.endswith("/") or "\\" in prefix or len(parts) < 4
                or any(p in ("", ".", "..") for p in parts[2:-1])):
            raise ValueError("a whole-turn prefix is a folder under eval/live/")
    if not full:
        return request
    messages = []
    for m in request.get("messages") or []:
        whole = full.get(m.get("sha256")) if m.get("truncated") and m.get("role") == "user" else None
        if whole is not None:
            kept = redact_private_blocks(whole)
            data = kept.encode("utf-8")
            if prefix is None:
                blob = save_blob(db, data, "text/plain; charset=utf-8")
                m = {**m, "full_blob": blob, "full_length": len(kept), "reconstruction": "full_blob",
                     **({"full_redacted": True} if blob != m["sha256"] else {})}
            else:
                digest = sha256_hex(data)
                try:
                    blob_store().put(prefix + digest, data, "text/plain; charset=utf-8")
                except Exception as exc:  # noqa: BLE001 - the row keeps the cut turn (E6 plan review P3)
                    logging.getLogger("partroute.evaluation").warning(
                        "a whole user turn of an evaluation call was not stored (%s); its row keeps the cut turn",
                        type(exc).__name__)
                else:
                    m = {**m, "full_key": prefix + digest, "full_length": len(kept), "reconstruction": "full_key",
                         **({"full_redacted": True} if digest != m["sha256"] else {})}
        messages.append(m)
    return {**request, "messages": messages}


def full_message(db: Session, user: Any, call_id: uuid.UUID, index: int) -> tuple[str, dict[str, Any]]:
    """BHD1 C33: the whole content of message ``index`` of call ``call_id`` (its ai_calls row) the audit cut, read back
    and verified against its ``full_blob`` SHA-256: (text, the audit facts). A call of an AI workspace operation (made by
    the operation, or by a node of the operation's run) is read only by that operation's owner
    (``assistant.load_operation``: its conversation is owner-only), any other call by a member of the run's project; and
    either only while the reader may change the project's models. Anyone else, a call of no project, or a message that
    was never cut is 404 with no detail. Bytes that are no longer stored are 410 ``input_gone`` keeping the recorded
    facts; a hash mismatch is 500. F-P1: the verified text is answered through :func:`public_message` (a turn quotes a
    child's or a step's stored error, also one stored before the fix: a key's variable, a server setting, an endpoint's
    host); ``facts["full_public"]`` says when that changed it (the blob's hash then names the stored bytes only)."""
    from ..errors import AppError, not_found
    from ..models import AiOperation, NodeRun, WorkflowRun
    from ..security import project_access
    from ..storage import read_blob, sha256_hex
    from .assistant import load_operation

    row = db.get(AiCall, call_id)
    run_id = db.scalar(select(NodeRun.run_id).where(NodeRun.id == row.node_run_id)) if row is not None and row.node_run_id else None
    operation_id = (row.ai_operation_id if row is not None and row.ai_operation_id is not None else
                    db.scalar(select(AiOperation.id).where(AiOperation.run_id == run_id)) if run_id is not None else None)
    messages = (row.request or {}).get("messages") if row is not None else None
    message = messages[index] if isinstance(messages, list) and 0 <= index < len(messages) else None
    if (run_id is None and operation_id is None) or not isinstance(message, dict) or not message.get("full_blob"):
        raise not_found("model input")
    try:
        project_id = (load_operation(db, user, operation_id)[0].project_id if operation_id is not None else
                      db.scalar(select(WorkflowRun.project_id).where(WorkflowRun.id == run_id)))
        project_access(db, user, project_id, "design")
    except AppError:
        raise not_found("model input") from None
    facts = {k: message.get(k) for k in ("role", "original_length", "sha256", "full_blob", "full_length", "full_redacted")
             if message.get(k) is not None}
    try:
        data = read_blob(db, message["full_blob"])[0]
    except FileNotFoundError:
        raise AppError(410, "input_gone", "the whole model input is no longer stored", facts) from None
    if sha256_hex(data) != message["full_blob"]:
        raise AppError(500, "input_integrity_failed", "the stored model input does not match its recorded SHA-256", facts)
    text = data.decode("utf-8")
    public = public_message(None, text)
    if public is not text:
        facts["full_public"] = True
    return public, facts


def record_calls(db: Session, calls: list[Any], node_run_id: uuid.UUID | None, *, ai_operation_id: uuid.UUID | None = None,
                 full_prefix: str | None = None) -> list[AiCall]:
    """Write one ai_calls row per call record (returned; ids are set on flush). Run steps pass ``node_run_id``;
    calls made directly by an AI workspace operation (ask) pass ``ai_operation_id``. A record's ``id`` is its row: a
    call written already (durably as it finished, ``trace.record_scope``, or by an earlier recording) is that row,
    attributed and redacted as this recording says, never a second one.

    The link and content columns are set again by every recording (the attribution a later writer knows). The identity
    columns (``call_identity.IDENTITY_COLUMNS``: role, slot, configuration version, policy, request kind, request root,
    ...) are written once: only while the stored value is null, so a recording that carries less, or another identity,
    never changes what the first write said; ``call_scope`` may move from ``live`` to a non-live scope, never back.

    ``full_prefix`` (scoring E6, the evaluation sink: ``eval/live/<subject>/calls/``) stores the whole user turns under
    that folder instead of as ``blobs`` rows (:func:`_keep_full_messages`)."""
    datas = [c.model_dump() if hasattr(c, "model_dump") else dict(c) for c in calls]
    for c, data in zip(calls, datas):
        data["request"] = _keep_full_messages(db, data.get("request") or {}, getattr(c, "full_messages", None) or {},
                                              prefix=full_prefix)
    ids = {uuid.UUID(d["id"]) for d in datas if d.get("id")}
    written: dict[uuid.UUID, AiCall] = {}
    if ids:
        with db.no_autoflush:  # the caller's pending rows flush when they always did
            written = {r.id: r for r in db.scalars(select(AiCall).where(AiCall.id.in_(ids)))}
        written.update({o.id: o for o in db.new if isinstance(o, AiCall) and o.id in ids})
    rows: list[AiCall] = []
    for c, data in zip(calls, datas):
        cfg_id = data.get("model_config_id")
        fields = dict(
            node_run_id=node_run_id,
            ai_operation_id=ai_operation_id,
            model_config_id=uuid.UUID(cfg_id) if cfg_id else None,
            provider=data.get("provider", "unknown"),
            model_id=data.get("model_id", "unknown"),
            purpose=data.get("purpose", "unknown"),
            request=data.get("request") or {},
            response=data.get("response"),
            status=data.get("status", "error"),
            error=call_error(data),
            latency_ms=data.get("latency_ms"),
            tokens_in=data.get("tokens_in"),
            tokens_out=data.get("tokens_out"),
            simulated=bool(data.get("simulated")),
        )
        ident = getattr(c, "identity", None) or (c.get("identity") if isinstance(c, dict) else None) or call_identity.stamp_record(data)
        key = uuid.UUID(data["id"]) if data.get("id") else None
        row = written.get(key) if key else None
        if row is None:
            known = {k: ident[k] for k in call_identity.IDENTITY_COLUMNS if ident.get(k) is not None}
            row = AiCall(**({"id": key} if key else {}), **fields, **known, call_scope=ident.get("call_scope") or "live")
            db.add(row)
            if key:
                written[key] = row
        else:
            for k, v in fields.items():
                setattr(row, k, v)
            for k in call_identity.IDENTITY_COLUMNS:
                if getattr(row, k) is None and ident.get(k) is not None:
                    setattr(row, k, ident[k])
            if row.call_scope == "live" and ident.get("call_scope") not in (None, "live"):
                row.call_scope = ident["call_scope"]
        rows.append(row)
    return rows


# --- output ----------------------------------------------------------------------------------------


def _test_out(db: Session, row: ModelConfigRow) -> dict[str, Any] | None:
    """``last_test`` with ``stale``: made for another config / credential version, or the env value changed since."""
    lt = row.last_test
    if not isinstance(lt, dict):
        return None
    out = dict(lt)
    stale = lt.get("config_version") != row.config_version
    tested = lt.get("credential") or {}
    if not stale and row.credential_source == "env" and tested.get("env_generation") is not None and row.secret_ref:
        stale = creds.current_env_generation(db, row.secret_ref, record=False) != tested.get("env_generation")
    out["stale"] = bool(stale)
    return out


def last_uses(db: Session, config_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, dict[str, Any]]]:
    """Latest real (not simulated) live call per config and purpose: shown apart from readiness and the probe. Calls of
    evaluation work (``call_scope`` other than ``live``) are never a configuration's last use."""
    if not config_ids:
        return {}
    rows = db.execute(text(
        "SELECT DISTINCT ON (model_config_id, purpose) id, model_config_id, purpose, status, error, created_at "
        "FROM ai_calls WHERE model_config_id = ANY(:ids) AND simulated = false AND call_scope = 'live' "
        "ORDER BY model_config_id, purpose, created_at DESC"), {"ids": list(config_ids)}).all()
    out: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    for rid, cid, purpose, status, error, at in rows:
        out.setdefault(cid, {})[purpose] = {"call_id": str(rid), "status": status,
                                            "error_code": (error or {}).get("code") if isinstance(error, dict) else None,
                                            "at": at.isoformat() if at else None}
    return out


def config_out(row: ModelConfigRow, *, db: Session | None = None, uses: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """A configuration as the API returns it: source, presence, versions and test state — never a key or ciphertext."""
    sess = db or object_session(row)
    cred_rows = creds.versions(sess, row.id) if sess is not None and row.id is not None else []
    current = next((c for c in cred_rows if c.version == row.credential_version), None)
    status = config_status(to_config(row, current), detailed=True)  # F-P1: an administrator's text (``public_config``)
    return {
        "id": str(row.id),
        "label": row.label,
        "provider": row.provider,
        "model_id": row.model_id,
        "base_url": row.base_url,
        # env:NAME of an environment credential (a variable name, not a key); null for a direct key.
        "secret_ref": row.secret_ref,
        "credential_source": row.credential_source,
        "credential_status": row.credential_status,
        "credential_version": row.credential_version,
        "config_version": row.config_version,
        "credential_versions": [
            {"version": c.version, "source": c.source, "status": c.status,
             "created_at": c.created_at.isoformat() if c.created_at else None,
             "replaced_at": c.replaced_at.isoformat() if c.replaced_at else None,
             "revoked_at": c.revoked_at.isoformat() if c.revoked_at else None,
             "cleared_at": c.cleared_at.isoformat() if c.cleared_at else None}
            for c in cred_rows
        ],
        "capabilities": row.capabilities,
        "is_default": row.is_default,
        "default_for": list(row.default_for or []),
        "probe": to_config(row, current).probe,
        "ready_for": {purpose: config_status(to_config(row, current), purpose=purpose).ready for purpose in CORE_PURPOSES},
        "enabled": row.enabled,
        "key_present": status.key_present,
        "ready": status.ready,
        "issues": status.issues,
        "issue_codes": status.issue_codes,
        "last_test": _test_out(sess, row) if sess is not None else row.last_test,
        # P1 capability diagnosis (POST /ai/model-configs/{id}/diagnose), bound to the config version like last_test.
        "last_diagnose": ({**row.last_diagnose, "stale": row.last_diagnose.get("config_version") != row.config_version}
                          if isinstance(row.last_diagnose, dict) else None),
        "last_use": uses or {},
    }


#: A configuration as a non-administrator receives it (F-P1, AC35): which models exist and whether they are usable. Never
#: ``base_url``, ``secret_ref`` or a stored test or detection (their messages may name the endpoint or the key's variable).
PUBLIC_CONFIG_FIELDS = ("id", "label", "provider", "model_id", "capabilities", "is_default", "default_for", "enabled",
                        "key_present", "ready", "ready_for", "issues", "issue_codes")


def public_config(out: dict[str, Any]) -> dict[str, Any]:
    """:func:`config_out` for a non-administrator: :data:`PUBLIC_CONFIG_FIELDS` only; an issue of a credential code gets
    :data:`PUBLIC_ERROR_TEXT` (the administrator's text names the key's variable or file, or a server setting)."""
    public = {k: out[k] for k in PUBLIC_CONFIG_FIELDS if k in out}
    public["issues"] = [public_message(code, text) for text, code in zip(out["issues"], out["issue_codes"], strict=False)]
    return public
