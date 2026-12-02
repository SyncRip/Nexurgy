"""The requester's comparison of a live subject's results (scoring E4, design section 7; AC21, AC22).

Only the **requester** of a subject sees it (``eval_subjects.requester_user_id``), and only while they can view its project
and the flag ``evaluation`` is on; anyone else, administrators included, gets 404, and the requester gets 410
``evaluation_expired`` once ``details_expire_at`` passed (or E6 deleted the details). Every function here only reads.

* A subject is **ready** when its served result exists and none of its redo jobs is queued or running (max wait, mode off
  and model removal end them, so ready always comes). A redo that ended ``not_run`` wrote no result: a ready subject may
  show fewer results than the models that took part.
* **Labels** A, B, C are computed at read, once ready, by ``live_scores.labels`` (``sha256(seed:result id)``): never stored,
  never dependent on which result served. Before ready a subject shows no result (``in_progress``).
* Each result carries an opaque **token**, ``sha256(subject:result:content digest)[:32]``, never the digest itself: a
  served result's digest is its revision's STEP sha, which the request's card shows, so the raw digest would name the
  served label. A mark (step 8) sends the token back; a token that no longer matches answers 409 ``subject_changed``.
  The token identifies one stored result, not its geometry: two results are never said to be "the same" (a redo's STEP
  differs from the served one's in its header even for equal geometry, and comparing digests would single the served
  one out).
* A reply holds ids, labels, codes and numbers only. Never a model, provider, configuration, origin, prompt version, job,
  result id, token count, cost, production time or wall time (the served time is the whole request, a redo's its model
  and CAD time: the longer one would be the served one), nor the save gate's findings (only a served result has them).
  The check is projected onto the keys every result has; a result that was not built shows no check (a failed served
  request keeps its outcome's check status, a failed redo ``not_applicable``: shown, they would tell the two apart).
* Files by label: ``mesh.json``, ``model.glb``, ``model.step``; a served result's from its revision's blobs, an extra
  one's from its ``eval/live/<subject>/...`` keys; the content type and download name depend only on the file name
  (``result-A.step``), never on the stored row; no ``ETag`` (it would carry the digest).
* **Marks** (step 8, AC23): the requester marks a labelled result of a ready subject ``acceptable``, ``not_acceptable``
  or ``cannot_tell`` (:func:`mark`), or skips every result still unmarked (:func:`skip`, value ``skipped``). A mark is one
  append-only ``score_events`` row (``mark:<result>:<client_request_id>``; a repeat returns the first, another value
  under the same id is 409 ``idempotency_conflict``) naming the user's previous current mark of that result in
  ``supersedes_id``, never an update; a comment is a ``mark_comment`` detail. Marks and skips of one subject are
  serialized on its row (``FOR NO KEY UPDATE``), so each new mark supersedes the one before. A mark is evidence about a
  model only: it changes no approval, verification, acceptance or ``artifact_checks`` row.
* **Review texts** (``review_text`` details, E5 writes them) are shown only once every result of the subject has the
  requester's current mark (``skipped`` counts): ``reviews`` is null before, ``[{label, text}]`` after.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..errors import AppError, conflict, not_found
from ..models import (
    AiConversation,
    AiOperation,
    EvalDetail,
    EvalJob,
    EvalResult,
    EvalSubject,
    ModelRevision,
    ProjectMember,
    ScoreEvent,
    User,
)
from ..security import ACTION_ROLES
from ..services import feature_flags as features
from ..storage import blob_store, read_blob
from . import live_scores

#: The files of a result by name: (``artifact_keys`` name of an extra result, ``ModelRevision`` column of a served one,
#: content type, download suffix or None for an inline file).
FILES = {
    "mesh.json": ("mesh", "mesh_sha", "application/json", None),
    "model.glb": ("glb", "glb_sha", "model/gltf-binary", "glb"),
    "model.step": ("step", "step_sha", "model/step", "step"),
}
#: The keys of a result's check every result has (``live.check_of_revision`` and ``redo.check_of`` both write them).
CHECK_KEYS = ("scope", "scope_reasons", "items_total", "items_failed", "items_not_evaluated", "unrequested", "features")
LIVE_PREFIX = "eval/live/"
READY, IN_PROGRESS, EXPIRED = "ready", "in_progress", "expired"
PENDING_JOB_STATUSES = ("queued", "running")
#: The values the requester marks a result with; ``skipped`` is written by :func:`skip` only.
MARK_CHOICES = ("acceptable", "not_acceptable", "cannot_tell")
COMMENT_MAX = 500


def require_flag() -> None:
    """The comparison exists only while the flag is on: 404 for every caller otherwise (AC21), never 409."""
    if not features.enabled("evaluation"):
        raise not_found("evaluation")


def expired_error() -> AppError:
    return AppError(410, "evaluation_expired", "this comparison has expired")


def not_ready_error() -> AppError:
    return AppError(409, "not_ready", "the results are not all in yet")


def token_of(subject_id: Any, result_id: Any, digest: str | None) -> str:
    """The opaque token of one result: the subject, the result and its content digest, never the digest alone."""
    return hashlib.sha256(f"{subject_id}:{result_id}:{digest or ''}".encode()).hexdigest()[:32]


def _now() -> datetime:
    return datetime.now(UTC)


def is_expired(subject: EvalSubject, now: datetime | None = None) -> bool:
    return subject.details_deleted_at is not None or subject.details_expire_at <= (now or _now())


def _viewable_projects(db: Session, user_id: uuid.UUID, project_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """The projects of ``project_ids`` the user is a member of with ``view`` (one statement)."""
    if not project_ids:
        return set()
    rows = db.execute(select(ProjectMember.project_id, ProjectMember.role).where(
        ProjectMember.user_id == user_id, ProjectMember.project_id.in_(project_ids))).all()
    return {pid for pid, role in rows if role in ACTION_ROLES["view"]}


def _accessible(db: Session, user: User, subjects: list[EvalSubject]) -> list[EvalSubject]:
    """The subjects whose requester is ``user`` and whose project the user can still view."""
    own = [s for s in subjects if s.requester_user_id == user.id and s.project_id is not None]
    viewable = _viewable_projects(db, user.id, {s.project_id for s in own})
    return [s for s in own if s.project_id in viewable]


def subject_for(db: Session, user: User, subject_id: uuid.UUID) -> EvalSubject:
    """One subject of the requester: 404 for anyone else (and with the flag off), 410 once expired."""
    require_flag()
    subject = db.get(EvalSubject, subject_id)
    if subject is None or not _accessible(db, user, [subject]):
        raise not_found("evaluation")
    if is_expired(subject):
        raise expired_error()
    return subject


# --- one subject's state --------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SubjectState:
    """A subject, its results, whether it is ready, and (once ready) ``{label: result}`` in label order."""

    subject: EvalSubject
    results: tuple[EvalResult, ...]
    ready: bool
    labelled: dict[str, EvalResult]


def states(db: Session, subjects: list[EvalSubject]) -> dict[uuid.UUID, SubjectState]:
    """The state of each subject, in two statements whatever their number (results, then pending redo jobs)."""
    ids = [s.id for s in subjects]
    if not ids:
        return {}
    by_subject: dict[uuid.UUID, list[EvalResult]] = defaultdict(list)
    for r in db.scalars(select(EvalResult).where(EvalResult.subject_id.in_(ids))):
        by_subject[r.subject_id].append(r)
    pending = set(db.scalars(select(EvalJob.subject_id).where(
        EvalJob.subject_id.in_(ids), EvalJob.kind == "redo", EvalJob.status.in_(PENDING_JOB_STATUSES)).distinct()))
    out = {}
    for s in subjects:
        results = by_subject.get(s.id, [])
        ready = any(r.origin == "served" for r in results) and s.id not in pending
        labelled: dict[str, EvalResult] = {}
        if ready:
            names = live_scores.labels(s.compare_order_seed, [r.id for r in results])
            labelled = {names[str(r.id)]: r for r in sorted(results, key=lambda r: names[str(r.id)])}
        out[s.id] = SubjectState(s, tuple(results), ready, labelled)
    return out


def current_mark_events(db: Session, user_id: uuid.UUID,
                        result_ids: list[uuid.UUID]) -> dict[uuid.UUID, Mapping[str, Any]]:
    """``{result id: mark event}``: the user's newest mark of each result that no later mark supersedes (one statement)."""
    if not result_ids:
        return {}
    events: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    for row in db.execute(select(ScoreEvent.id, ScoreEvent.result_key, ScoreEvent.mark_value, ScoreEvent.supersedes_id,
                                 ScoreEvent.occurred_at, ScoreEvent.idempotency_key, ScoreEvent.event_type).where(
            ScoreEvent.event_type == "mark", ScoreEvent.result_key.in_(result_ids),
            ScoreEvent.author_user_id == user_id)):
        events[row.result_key].append(dict(row._mapping))
    out = {}
    for rid, evs in events.items():
        mark = live_scores.current_mark(evs)
        if mark is not None:
            out[rid] = mark
    return out


def current_marks(db: Session, user_id: uuid.UUID, result_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """``{result id: mark value}`` of :func:`current_mark_events`."""
    return {rid: ev["mark_value"] for rid, ev in current_mark_events(db, user_id, result_ids).items()}


# --- views ----------------------------------------------------------------------------------------------------------------

def _built(result: EvalResult) -> bool:
    keys = result.artifact_keys or {}
    return bool(keys.get("revision_id") if result.origin == "served" else keys.get("step"))


def _check(result: EvalResult) -> dict[str, Any] | None:
    """The check every built result has, on the keys both writers fill; None for a result that was not built."""
    if not _built(result):
        return None
    numbers = result.check_numbers or {}
    out: dict[str, Any] = {"status": result.check_status}
    for key in CHECK_KEYS:
        value = numbers.get(key)
        if key == "scope_reasons":
            value = [str(v) for v in value or [] if v is not None]
        out[key] = value
    return out


def _files(result: EvalResult, revisions: dict[uuid.UUID, ModelRevision]) -> list[str]:
    keys = result.artifact_keys or {}
    if result.origin == "served":
        rev = revisions.get(_uuid(keys.get("revision_id")))
        return [name for name, (_, column, _, _) in FILES.items() if rev is not None and getattr(rev, column)]
    return [name for name, (key, _, _, _) in FILES.items() if keys.get(key)]


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _result_out(state: SubjectState, label: str, result: EvalResult, marks: dict[uuid.UUID, str],
                revisions: dict[uuid.UUID, ModelRevision]) -> dict[str, Any]:
    out: dict[str, Any] = {"label": label, "status": result.status, "check": _check(result),
                           "files": _files(result, revisions), "mark": marks.get(result.id),
                           "token": token_of(state.subject.id, result.id, result.content_digest)}
    if state.subject.task_kind == "main_agent":
        # the reply the person already reads in the conversation (a main-agent subject has only that one result)
        out["reply_message_id"] = (result.artifact_keys or {}).get("message_id")
    return out


def subject_out(state: SubjectState, marks: dict[uuid.UUID, str],
                revisions: dict[uuid.UUID, ModelRevision], *, now: datetime | None = None) -> dict[str, Any]:
    s = state.subject
    expired = is_expired(s, now)
    view = READY if state.ready and not expired else (EXPIRED if expired else IN_PROGRESS)
    results = [] if view != READY else [_result_out(state, label, r, marks, revisions)
                                        for label, r in state.labelled.items()]
    return {"id": str(s.id), "task_kind": s.task_kind, "request_kind": s.request_kind, "operation_id": str(s.source_op_id),
            "state": view, "expires_at": s.details_expire_at.isoformat(), "results": results,
            "marked": view == READY and bool(results) and all(r["mark"] is not None for r in results),
            "reviews": None}  # the review texts, once marked (:func:`_fill_reviews`)


def _revisions(db: Session, states_: list[SubjectState]) -> dict[uuid.UUID, ModelRevision]:
    ids = {_uuid((r.artifact_keys or {}).get("revision_id")) for st in states_ for r in st.results if r.origin == "served"}
    ids.discard(None)
    if not ids:
        return {}
    return {rev.id: rev for rev in db.scalars(select(ModelRevision).where(ModelRevision.id.in_(ids)))}


def _fill_reviews(db: Session, views: list[tuple[dict[str, Any], SubjectState]]) -> None:
    """The review-text gate: each view whose subject is ``marked`` gets ``reviews`` = ``[{label, text}]`` of its results'
    ``review_text`` details (E5 writes them; none before), in label order; the others keep null. One statement."""
    marked = {st.subject.id: out for out, st in views if out["marked"]}
    if not marked:
        return
    label_of = {r.id: label for out, st in views if out["marked"] for label, r in st.labelled.items()}
    texts: dict[uuid.UUID, list[dict[str, str]]] = defaultdict(list)
    for subject_id, result_id, payload in db.execute(
            select(EvalDetail.subject_id, EvalDetail.result_id, EvalDetail.payload).where(
                EvalDetail.subject_id.in_(list(marked)), EvalDetail.kind == "review_text")
            .order_by(EvalDetail.created_at, EvalDetail.id)):
        label, body = label_of.get(result_id), (payload or {}).get("text")
        if label is not None and isinstance(body, str):
            texts[subject_id].append({"label": label, "text": body})
    for subject_id, out in marked.items():
        out["reviews"] = sorted(texts.get(subject_id, []), key=lambda x: x["label"])


def _views(db: Session, user: User, ordered: list[SubjectState], *, now: datetime | None = None) -> list[dict[str, Any]]:
    """The views of ``ordered`` for ``user``: marks, revisions and review texts read in bulk."""
    marks = current_marks(db, user.id, [r.id for st in ordered if st.ready for r in st.results])
    revisions = _revisions(db, [st for st in ordered if st.ready])
    outs = [subject_out(st, marks, revisions, now=now) for st in ordered]
    _fill_reviews(db, list(zip(outs, ordered, strict=True)))
    return outs


def request_view(db: Session, user: User, root_op_id: uuid.UUID) -> dict[str, Any]:
    """The comparison of one request (a root operation): each of its subjects the requester may see, ready ones with their
    labelled results. 404 when there is none (or the flag is off), 410 when every one has expired."""
    require_flag()
    subjects = _accessible(db, user, list(db.scalars(select(EvalSubject).where(EvalSubject.root_op_id == root_op_id)
                                                     .order_by(EvalSubject.created_at, EvalSubject.id))))
    if not subjects:
        raise not_found("evaluation")
    now = _now()
    if all(is_expired(s, now) for s in subjects):
        raise expired_error()
    by_id = states(db, subjects)
    return {"root_op_id": str(root_op_id), "subjects": _views(db, user, [by_id[s.id] for s in subjects], now=now)}


# --- the requests waiting for a mark --------------------------------------------------------------------------------------

def awaiting_marks(db: Session, user: User, *, conversation_id: uuid.UUID | None = None,
                   viewable: Collection[uuid.UUID] | None = None) -> dict[uuid.UUID, list[uuid.UUID]]:
    """``{root operation id: [subject ids]}`` of the user's unexpired, ready subjects with two or more results of which one
    has no mark (the notice and the ``/todos`` source ``evaluation_mark``): a main-agent reply alone never qualifies. Bulk
    reads only (subjects, memberships, results, pending jobs, marks; one statement each), within one conversation when
    ``conversation_id`` is given. ``viewable``: projects the caller already read the user's view membership of (the inbox's
    projects); only their subjects are read, and the membership is not read again."""
    now = _now()
    stmt = select(EvalSubject).where(EvalSubject.requester_user_id == user.id, EvalSubject.details_deleted_at.is_(None),
                                     EvalSubject.details_expire_at > now)
    if conversation_id is not None:
        stmt = stmt.where(EvalSubject.root_op_id.in_(
            select(AiOperation.id).where(AiOperation.conversation_id == conversation_id)))
    if viewable is not None:
        if not viewable:
            return {}
        stmt = stmt.where(EvalSubject.project_id.in_(list(viewable)))
    rows = list(db.scalars(stmt.order_by(EvalSubject.created_at, EvalSubject.id)))
    subjects = rows if viewable is not None else _accessible(db, user, rows)
    by_id = states(db, subjects)
    candidates = [s for s in subjects if by_id[s.id].ready and len(by_id[s.id].results) >= 2]
    marks = current_marks(db, user.id, [r.id for s in candidates for r in by_id[s.id].results])
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    for s in candidates:
        if any(r.id not in marks for r in by_id[s.id].results):
            out.setdefault(s.root_op_id, []).append(s.id)
    return out


def conversation_requests(db: Session, user: User, conversation_id: uuid.UUID) -> dict[str, Any]:
    """The requests of one of the user's conversations that wait for the user's marks. 404 when the conversation is not
    the user's or its project is no longer viewable (as every ``/ai/*`` read), or the flag is off."""
    require_flag()
    conv = db.get(AiConversation, conversation_id)
    if conv is None or conv.user_id != user.id or not _viewable_projects(db, user.id, {conv.project_id}):
        raise not_found("conversation")
    waiting = awaiting_marks(db, user, conversation_id=conversation_id)
    return {"items": [{"root_op_id": str(root), "subjects": [str(s) for s in ids]} for root, ids in waiting.items()]}


# --- files ----------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class File:
    data: bytes
    content_type: str
    download_name: str | None


def result_file(db: Session, user: User, subject_id: uuid.UUID, label: str, name: str) -> File:
    """One file of a labelled result: 404 / 410 as :func:`subject_for`, 409 ``not_ready`` before the labels exist, 404 for
    an unknown label or file name or a file the result does not have."""
    subject = subject_for(db, user, subject_id)
    if name not in FILES:
        raise not_found("file")
    state = states(db, [subject])[subject.id]
    if not state.ready:
        raise not_ready_error()
    result = state.labelled.get(label)
    if result is None:
        raise not_found("result")
    key_name, column, content_type, suffix = FILES[name]
    keys = result.artifact_keys or {}
    try:
        if result.origin == "served":
            rev_id = _uuid(keys.get("revision_id"))
            rev = db.get(ModelRevision, rev_id) if rev_id is not None else None
            digest = getattr(rev, column) if rev is not None else None
            if not digest:
                raise not_found("file")
            data, _ = read_blob(db, digest)
        else:
            key = keys.get(key_name)
            if not isinstance(key, str) or not key.startswith(f"{LIVE_PREFIX}{subject.id}/"):
                raise not_found("file")
            data = blob_store().get(key)
    except FileNotFoundError:
        raise not_found("file") from None
    return File(data, content_type, f"result-{label}.{suffix}" if suffix else None)


# --- marks and skip (step 8; AC23) ----------------------------------------------------------------------------------------

def mark_key(result_id: uuid.UUID, client_request_id: uuid.UUID) -> str:
    return f"mark:{result_id}:{client_request_id}"


def _ready_locked(db: Session, user: User, subject_id: uuid.UUID) -> SubjectState:
    """The requester's subject (404 / 410 as :func:`subject_for`), its row locked ``FOR NO KEY UPDATE`` until the commit
    (marks and skips of one subject one after another; a result insert's ``KEY SHARE`` is not blocked), then read: 409
    ``not_ready`` before its labels exist. ``details_deleted_at`` is read again under the lock (scoring E6, B1): an expiry
    pass may have marked the subject between :func:`subject_for`'s read and the lock, and a ``mark_comment`` written after
    its mark would never expire (410)."""
    subject = subject_for(db, user, subject_id)
    deleted = db.scalar(select(EvalSubject.details_deleted_at).where(EvalSubject.id == subject.id)
                        .with_for_update(key_share=True))
    if deleted is not None:
        raise expired_error()
    state = states(db, [subject])[subject.id]
    if not state.ready:
        raise not_ready_error()
    return state


def _insert_mark(db: Session, user: User, subject: EvalSubject, result: EvalResult, *, value: str, key: str,
                 supersedes: uuid.UUID | None) -> uuid.UUID | None:
    """One ``mark`` event copying its result's kind, policy, origin, production time and model identity (as every event of
    a result does); the author is the person. None when the key exists (nothing written)."""
    return db.execute(pg_insert(ScoreEvent).values(
        id=uuid.uuid4(), event_type="mark", idempotency_key=key, result_id=result.id, result_key=result.id,
        subject_key=subject.id, origin=result.origin, kind=subject.task_kind, execution_policy=subject.execution_policy,
        result_produced_at=result.produced_at, model_config_id=result.model_config_id,
        config_version=result.config_version, provider=result.provider, model_id_reported=result.model_id_reported,
        mark_value=value, supersedes_id=supersedes, author_kind="human", author_user_id=user.id,
    ).on_conflict_do_nothing(index_elements=[ScoreEvent.idempotency_key]).returning(ScoreEvent.id)).scalar_one_or_none()


def mark(db: Session, user: User, subject_id: uuid.UUID, label: str, *, value: str, comment: str | None, token: str,
         client_request_id: uuid.UUID) -> tuple[dict[str, Any], bool]:
    """Mark one labelled result: ``({mark: {label, value}, subject: view}, created)``.

    Refusals in order: 404 / 410 as :func:`subject_for`; 409 ``not_ready``; 404 for an unknown label; 409
    ``subject_changed`` when ``token`` is not the result's (:func:`token_of`); 422 ``invalid_mark`` (``skipped`` is the
    skip route's) and ``comment_too_long`` (over :data:`COMMENT_MAX` characters once trimmed). The same
    ``client_request_id`` for the same result returns the first mark (``created`` false), or 409
    ``idempotency_conflict`` with another value (the comment is not compared). A new mark names the user's current mark of
    the result in ``supersedes_id``; a non-blank comment becomes a ``mark_comment`` detail. The caller commits."""
    state = _ready_locked(db, user, subject_id)
    subject, result = state.subject, state.labelled.get(label)
    if result is None:
        raise not_found("result")
    if token != token_of(subject.id, result.id, result.content_digest):
        raise conflict("subject_changed", "this result is not the one you read: read the comparison again")
    if value not in MARK_CHOICES:
        raise AppError(422, "invalid_mark", "a mark is acceptable, not_acceptable or cannot_tell",
                       {"allowed": list(MARK_CHOICES)})
    text = (comment or "").strip() or None
    if text is not None and len(text) > COMMENT_MAX:
        raise AppError(422, "comment_too_long", f"a comment holds at most {COMMENT_MAX} characters", {"max": COMMENT_MAX})
    key = mark_key(result.id, client_request_id)
    first = db.scalar(select(ScoreEvent.mark_value).where(ScoreEvent.idempotency_key == key))
    if first is not None:
        if first != value:
            raise conflict("idempotency_conflict", "this client_request_id was already used with another mark")
        return {"mark": {"label": label, "value": first}, "subject": _views(db, user, [state])[0]}, False
    previous = current_mark_events(db, user.id, [result.id]).get(result.id)
    event_id = _insert_mark(db, user, subject, result, value=value, key=key,
                            supersedes=previous["id"] if previous is not None else None)
    if event_id is not None and text is not None:
        db.add(EvalDetail(subject_id=subject.id, result_id=result.id, kind="mark_comment",
                          payload={"text": text, "event_id": str(event_id)}))
        db.flush()
    # ``event_id`` None (the key written meanwhile) cannot happen under the row lock; it answers as a repeat
    return {"mark": {"label": label, "value": value}, "subject": _views(db, user, [state])[0]}, event_id is not None


def skip(db: Session, user: User, subject_id: uuid.UUID, *, client_request_id: uuid.UUID) -> tuple[dict[str, Any], bool]:
    """Mark every result of the subject the user has not marked ``skipped``: ``({skipped: [label], subject: view},
    created)``, ``created`` false when nothing was left to skip (a repeat). Refusals as :func:`mark` up to ``not_ready``.
    The caller commits."""
    state = _ready_locked(db, user, subject_id)
    current = current_mark_events(db, user.id, [r.id for r in state.results])
    skipped = []
    for label, result in state.labelled.items():
        if result.id in current:
            continue
        if _insert_mark(db, user, state.subject, result, value="skipped", key=mark_key(result.id, client_request_id),
                        supersedes=None) is not None:
            skipped.append(label)
    return {"skipped": skipped, "subject": _views(db, user, [state])[0]}, bool(skipped)
