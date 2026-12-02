"""The review executor (scoring E5 step 5; the task's ``design.md`` §7): one peer review of one part model result by one
reviewer model.

Registered for job kind ``review`` by :func:`executors.load` (purpose: the kind's slot, ``modeling`` for ``part_model``,
``evaluation/kinds.py``; the job's reviewer is frozen at claim, ``executors._freeze``: a refused, simulated or deleted
configuration ends the job ``not_run`` / ``model_unavailable``, never another model). ``queue.FALLBACK_KINDS`` holds
``review``, so the API's idle fallback threads run reviews too. One run:

1. **Model**: the provider of the job's snapshot (``services.ai.provider_from_snapshot``; a ``ProviderError``, or an image
   packet for a snapshot without vision -> ``not_run`` / ``model_unavailable``).
2. **Material**, in one short session closed before any model call: the result, its subject and inputs, its revision or
   ``eval/live/`` keys (``review_packet.material_of``), the producer's identity and the model strings a review text must
   not carry. A result, subject or input that is gone or expired -> ``not_run`` / ``inputs_unavailable`` (the code in the
   summary).
3. **Packet**: read or built once per result (``review_packet.get_or_build``, mode ``params.packet_mode``); unavailable ->
   ``inputs_unavailable``. ``ctx.check()`` before the call.
4. **Call** (``ai.peer_review.review``) inside the job's sink (scope ``review``, role ``peer_reviewer``; the sink keeps a
   cut user turn under ``eval/live/<subject>/calls/``, E6; a stored request keeps image summaries, never bytes), with the
   job's interrupt as the call limits' cancel. A ``ProviderError`` is the reviewer's availability: the job ends ``failed``
   / ``{code, class: provider}`` and writes no event.
5. **Write-back** (``ExecResult.write``, inside the fenced ``queue.complete``): at most two inserts, no I/O: one ``review``
   score event, key ``review:<job id>``, with the producer's identity copied from the result and the reviewer's (snapshot
   configuration and version, provider, model id, the call's reported id, prompt version, packet mode, tokens); and, when
   that event is new, one ``review_text`` detail ``{verdict, findings, limitations, packet_sha256, text}`` in which every
   label, model id and provider of ``model_configs`` and both reported ids read ``[model]``. ``text`` (what the requester's
   comparison shows once every result is marked, ``compare._fill_reviews``) is one line per finding (``aspect - status:
   reason``) and per limitation: no verdict word, no hash, no reviewer identity (decision B6); None when empty. Summary:
   ``{verdict, valid, repairs, tokens_in, tokens_out}``.

A review is a model's output about a model: it writes no ``artifact_checks`` row, approval, verification or decision, and
its pass is never shown as a pass. Whether it counts is decided when scores are read (``review_rules.counted``).
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .queue import ClaimedJob, ExecResult

log = logging.getLogger("partroute.evaluation")

#: What every model string of a review text is replaced by.
MODEL_MARK = "[model]"
#: Model strings shorter than this are replaced only as a whole word (a label ``A`` is no reason to rewrite every A).
MIN_FREE_NAME = 3


class _NotRun(Exception):
    def __init__(self, reason: str, code: str) -> None:
        super().__init__(code)
        self.reason, self.code = reason, code


@dataclass(frozen=True)
class _Material:
    """What the write-back copies and the call reads, as plain values (no ORM object leaves the session)."""

    material: Any  # review_packet.Material
    kind: str
    policy: str
    origin: str
    produced_at: datetime
    producer: dict[str, Any]
    names: tuple[str, ...]


# --- the executor ------------------------------------------------------------------------------------------------------------

class ReviewExecutor:
    """The ``review`` job kind (module doc)."""

    def purpose_of(self, job: ClaimedJob) -> str | None:
        """The kind's first slot (``kinds.SLOTS_OF_KIND``: ``modeling`` for ``part_model``, the only kind reviewed)."""
        from .kinds import SLOTS_OF_KIND

        return (SLOTS_OF_KIND.get(getattr(job, "task_kind", None) or "") or ("modeling",))[0]

    def run(self, ctx: Any) -> ExecResult:
        from ..ai.providers.base import ProviderError

        ctx.check()
        mode = str((ctx.job.params or {}).get("packet_mode") or "image")
        try:
            provider = _provider(ctx.job, mode)
            material = load_material(ctx.job)
            packet = _packet(material, mode)
        except _NotRun as stop:
            log.info("evaluation review %s: not run (%s: %s)", ctx.job.id, stop.reason, stop.code)
            return ExecResult(status="not_run", not_run_reason=stop.reason, summary={"code": stop.code})
        ctx.check()
        try:
            out = _call(ctx, provider, packet)
        except ProviderError as exc:
            ctx.check()  # a failure while stopping is the stop (nothing written), never this reviewer's availability
            log.info("evaluation review %s: provider failure (%s)", ctx.job.id, exc.code)
            return ExecResult(status="failed", error={"code": str(exc.code)[:200], "class": "provider"},
                              summary={"code": str(exc.code)[:200]})
        ctx.check()
        event, detail = rows_of(ctx.job, material, packet, out, mode)
        summary = {"verdict": out.verdict, "valid": out.valid, "repairs": out.repairs, "tokens_in": out.tokens_in,
                   "tokens_out": out.tokens_out}
        return ExecResult(status="succeeded", summary=summary, write=writer(event, detail))


EXECUTOR = ReviewExecutor()


# --- 1-3. model, material, packet ------------------------------------------------------------------------------------------

def _provider(job: ClaimedJob, mode: str) -> Any:
    from ..ai.providers.base import ProviderError
    from ..db import session_scope
    from ..services import ai as ai_svc

    snap = job.model_snapshot or {}
    with session_scope() as db:
        try:
            provider, cfg = ai_svc.provider_from_snapshot(db, snap, EXECUTOR.purpose_of(job))
        except ProviderError as exc:
            raise _NotRun("model_unavailable", str(exc.code)) from None
    if cfg is None:  # the simulated model: never a reviewer
        raise _NotRun("model_unavailable", "simulated")
    if mode == "image" and not cfg.capabilities.vision:
        raise _NotRun("model_unavailable", "no_vision")
    return provider


def load_material(job: ClaimedJob) -> _Material:
    """The result's packet material, the producer's identity and the model strings, in one short session;
    :class:`_NotRun` (``inputs_unavailable``) when anything is gone."""
    from sqlalchemy import select

    from ..db import session_scope
    from ..models import EvalResult, EvalSubject, ModelConfigRow
    from . import review_packet

    with session_scope() as db:
        result = db.get(EvalResult, job.result_id) if job.result_id is not None else None
        if result is None:
            raise _NotRun("inputs_unavailable", "result_gone")
        try:
            material = review_packet.material_of(db, result)
        except review_packet.Unavailable as exc:
            raise _NotRun("inputs_unavailable", exc.code) from None
        subject = db.get(EvalSubject, result.subject_id)
        assert subject is not None  # material_of read it
        producer = {"model_config_id": result.model_config_id, "config_version": result.config_version,
                    "provider": result.provider, "model_id": result.model_id,
                    "model_id_reported": result.model_id_reported,
                    "model_ids_reported": list(result.model_ids_reported or [])}  # every reported id (B24)
        rows = db.execute(select(ModelConfigRow.label, ModelConfigRow.provider, ModelConfigRow.model_id)).all()
        names = model_strings([r.label for r in rows] + [r.provider for r in rows] + [result.provider],
                              [r.model_id for r in rows] + [result.model_id, result.model_id_reported,
                                                            *producer["model_ids_reported"]])
        return _Material(material=material, kind=subject.task_kind, policy=subject.execution_policy,
                         origin=result.origin, produced_at=result.produced_at, producer=producer, names=names)


def _packet(m: _Material, mode: str) -> Any:
    from . import review_packet

    try:
        return review_packet.get_or_build(m.material, mode=mode)
    except review_packet.Unavailable as exc:
        raise _NotRun("inputs_unavailable", exc.code) from None
    except ValueError:  # an unknown packet mode
        raise _NotRun("inputs_unavailable", "packet_mode") from None


# --- 4. the call -------------------------------------------------------------------------------------------------------------

def _call(ctx: Any, provider: Any, packet: Any) -> Any:
    """One review with the job's interrupt as the call limits' cancel (the calls reach the job's sink)."""
    from ..ai import peer_review, retry
    from ..ai.providers.base import ImagePart

    images = [ImagePart(mime_type="image/png", data=data, name=name)
              for name, data in zip(peer_review.IMAGE_IDS, packet.images)]
    with retry.limits_scope(retry.CallLimits(cancelled=ctx.interrupt.is_set)):
        return peer_review.review(provider, packet.packet, images=images)


# --- 5. write-back -------------------------------------------------------------------------------------------------------------

def model_strings(names: Iterable[Any], model_ids: Iterable[Any] = ()) -> tuple[str, ...]:
    """The strings a review text must not carry: ``names`` (labels, providers) as they are and ``model_ids`` as they are
    and normalized (``review_rules.normalize_model_id``)."""
    from .review_rules import normalize_model_id

    values = {v.strip() for v in names if isinstance(v, str) and v.strip()}
    for v in model_ids:
        if isinstance(v, str) and v.strip():
            values.add(v.strip())
            normalized = normalize_model_id(v)
            if normalized:
                values.add(normalized)
    return tuple(sorted(values))


def _names_pattern(names: Iterable[str]) -> re.Pattern[str] | None:
    """One case-insensitive pattern of ``names``, longest first; a string shorter than :data:`MIN_FREE_NAME` matches only
    as a whole word."""
    values = {v for v in names if v}
    if not values:
        return None
    parts = [re.escape(v) if len(v) >= MIN_FREE_NAME else rf"(?<![0-9A-Za-z]){re.escape(v)}(?![0-9A-Za-z])"
             for v in sorted(values, key=lambda v: (-len(v), v))]
    return re.compile("|".join(parts), re.IGNORECASE)


def review_text(findings: Sequence[dict[str, str]], limitations: Sequence[str]) -> str | None:
    """What the requester's comparison shows of one review: a line per finding (``aspect - status: reason``) and per
    limitation; no verdict, hash or reviewer. None when there is nothing to show."""
    lines = [f"{f['aspect']} - {f['status']}: {f['reason']}" for f in findings]
    lines += [f"limitation: {text}" for text in limitations]
    return "\n".join(lines) or None


def payload_of(out: Any, packet_sha256: str, names: Iterable[str]) -> dict[str, Any]:
    """The ``review_text`` detail of review ``out`` (``peer_review.PeerReview``), every string of ``names``
    (:func:`model_strings`) replaced by :data:`MODEL_MARK`."""
    pattern = _names_pattern(names)

    def clean(text: str) -> str:
        return pattern.sub(MODEL_MARK, text) if pattern is not None else text

    findings = [{"aspect": clean(f["aspect"]), "status": f["status"], "evidence": f["evidence"],
                 "reason": clean(f["reason"])} for f in out.findings]
    limitations = [clean(text) for text in out.limitations]
    return {"verdict": out.verdict, "findings": findings, "limitations": limitations, "packet_sha256": packet_sha256,
            "text": review_text(findings, limitations)}


def _clip(value: Any, n: int) -> str | None:
    return str(value)[:n] if value else None


def rows_of(job: ClaimedJob, m: _Material, packet: Any, out: Any, mode: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The ``review`` score event and the ``review_text`` detail of one review (plain values)."""
    from ..ai import peer_review

    snap = job.model_snapshot or {}
    rid = m.material.result_id
    event = {
        "id": uuid.uuid4(), "event_type": "review", "idempotency_key": f"review:{job.id}", "result_id": rid,
        "result_key": rid, "subject_key": m.material.subject_id, "origin": m.origin, "kind": m.kind,
        "execution_policy": m.policy, "result_produced_at": m.produced_at, **m.producer,
        "verdict": out.verdict, "tokens_in": out.tokens_in, "tokens_out": out.tokens_out,
        "reviewer_config_id": job.model_config_id, "reviewer_config_version": snap.get("config_version"),
        "reviewer_prompt_version": peer_review.PROMPT_VERSION,  # the prompt the call sent
        "reviewer_provider": _clip(snap.get("provider"), 30), "reviewer_model_id": _clip(snap.get("model_id"), 120),
        "reviewer_model_id_reported": _clip(out.model_id_reported, 120), "packet_mode": mode}
    # the reviewer's strings as frozen at claim too: its row may have been edited or removed since
    names = (*m.names, *model_strings((snap.get("label"), snap.get("provider")),
                                      [snap.get("model_id"), out.model_id_reported]))
    detail = {"id": uuid.uuid4(), "subject_id": m.material.subject_id, "result_id": rid, "kind": "review_text",
              "payload": payload_of(out, packet.sha256, names)}
    return event, detail


def writer(event: dict[str, Any], detail: dict[str, Any]) -> Callable[[Any, Any], None]:
    """The write-back: the event (``ON CONFLICT`` on its key: a second attempt of the job writes nothing) and, when it is
    new, its detail; at most two statements, no I/O."""

    def write(db: Any, job_row: Any) -> None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from ..models import EvalDetail, ScoreEvent

        new = db.execute(pg_insert(ScoreEvent).values(**event)
                         .on_conflict_do_nothing(index_elements=[ScoreEvent.idempotency_key])
                         .returning(ScoreEvent.id)).scalar_one_or_none()
        if new is not None:
            db.execute(pg_insert(EvalDetail).values(**detail))

    return write
