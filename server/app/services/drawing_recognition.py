"""Drawing recognition runs (task 10-29-drawing-recognition, design §0 Runs / Apply / Identity, §5).

A run recognises chosen pages of one file version's exact bytes. Intake is synchronous (:func:`create_run`): the
magic bytes decide the format, every page is catalogued, refusals are explicit 422s. The pages are then worked one at a
time by the recognition worker threads:

1. :func:`claim_page` — short transaction, database only: the oldest queued page (``FOR UPDATE SKIP LOCKED``) gets a
   lease token;
2. :func:`process` — **no session open** (A37) except short ones of its own: the provider of the run's frozen model
   snapshot is built (live restrictions), the source bytes are read once from storage, the page is opened and its
   content hash taken, the cache is looked up (a completed page of the same project with the same key, never by name —
   N16), else the pipeline runs. Every stage boundary is a check that extends the lease (heartbeat) and stops a page that
   was canceled, lost its lease or spent its budget. Every failure is the page's outcome, never the queue's;
3. :func:`write_back` — short transaction: applied only while the lease token still matches and the run is not
   canceled; otherwise the result is discarded and recorded (A27). Model crop calls are always kept in the ledger
   (``ai_calls`` rows and the run's ``data_flow``: provider, model, crops, bytes, never image data).

:func:`apply` turns the completed pages into a drawing document version (first apply: a new document; later: a merge
into a stated base version that never replaces a person's edit — N17). GETs never start work or write (N27). Lock order
everywhere is run row, then page rows. The recognition library is reached only through :mod:`app.recognition.pipeline`.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..ai import call_identity
from ..ai.providers.base import ImagePart, Message, ModelProvider, ProviderError, clip
from ..ai.trace import AiCallRecord, Tracer
from ..cad import drafting
from ..cad.annotation_spec import READER_FAILED, PageLedgerEntry
from ..db import end_request_session, session_scope
from ..domain.hashing import sha256_hex
from ..errors import AppError, conflict, not_found
from ..models import (
    Blob,
    DrawingDocument,
    DrawingDocumentVersion,
    DrawingRecognitionPage,
    DrawingRecognitionRun,
    File,
    FileVersion,
    User,
)
from ..recognition import pipeline
from ..security import ProjectAccess
from ..storage import blob_store, read_blob, save_blob
from . import ai as ai_svc
from . import drawing_documents as docs
from . import feature_flags as features
from .audit import audit

log = logging.getLogger("partroute.recognition")

FEATURE = "drawing_recognition"
LEASE_SECONDS = 300
#: The model text reader works on crops only, through the vision purpose (design §0 Text readers).
MODEL_PURPOSE = "intake"
MODEL_SCHEMA_NAME = "drawing_crop_reading"
MODEL_PROMPT_LABEL = "drawing-recognition.crops"
MODEL_TIMEOUT_S = 90.0
ACTIVE_PAGE = ("queued", "running")
COMPLETED_PAGE = ("succeeded", "needs_review")
RETRYABLE_PAGE = ("failed", "canceled")
CLAIM_SCAN = 20

Run = DrawingRecognitionRun
Page = DrawingRecognitionPage


def retryable(page: Page) -> bool:
    """A page that can be queued again: failed or canceled, or completed by a reader that did not read it completely
    (degraded: its result was never cached, so a retry reads it again — C5)."""
    return page.status in RETRYABLE_PAGE or (page.status in COMPLETED_PAGE
                                             and pipeline.degraded((page.summary or {}).get("conditions") or []))


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #


def run_status(statuses: list[str]) -> str:
    """A run's status from its pages (brief §6): never from an API 200 or an OCR reply."""
    if any(s in ACTIVE_PAGE for s in statuses):
        return "queued" if all(s == "queued" for s in statuses) else "running"
    completed = sum(1 for s in statuses if s in COMPLETED_PAGE)
    if completed == len(statuses):
        return "succeeded" if all(s == "succeeded" for s in statuses) else "needs_review"
    if completed:
        return "partial"
    return "failed" if "failed" in statuses else "canceled"


def pages_of(db: Session, run: Run, *, lock: bool = False) -> list[Page]:
    q = select(Page).where(Page.run_id == run.id).order_by(Page.page_index)
    if lock:  # the locked rows as they are now, not as this session read them before
        q = q.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(q).all())


#: Run statuses at which a recognition request has ended (the others: still queued or running).
ENDED_RUN = ("succeeded", "needs_review", "partial", "failed", "canceled")


def _refresh(db: Session, run: Run) -> None:
    before = run.status
    run.status = run_status(list(db.scalars(select(Page.status).where(Page.run_id == run.id)).all()))
    if run.status in ENDED_RUN and run.status != before:  # a page change that does not end the run writes nothing
        from . import outcomes

        outcomes.write_recognition_run(db, run)  # scoring E1: the run's end as one outcome row (guarded, never raises)


def _lock_run(db: Session, run_id: uuid.UUID) -> Run:
    run = db.scalar(select(Run).where(Run.id == run_id).with_for_update().execution_options(populate_existing=True))
    if run is None:
        raise not_found("drawing recognition")
    return run


def _clear_lease(page: Page) -> None:
    page.lease_token = None
    page.lease_until = None


# --------------------------------------------------------------------------- #
# source intake (synchronous, no side effects until the run is written)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Source:
    file_version: FileVersion
    file: File
    name: str
    data: bytes


def read_source(db: Session, project_id: uuid.UUID, file_version_id: uuid.UUID) -> Source:
    """The exact bytes of a file version of this project (another project's id is a 404, like a missing one)."""
    fv = db.get(FileVersion, file_version_id)
    f = db.get(File, fv.file_id) if fv else None
    if fv is None or f is None or f.project_id != project_id:
        raise not_found("file version")
    try:
        data, _ = read_blob(db, fv.blob_sha256)
    except FileNotFoundError as exc:
        raise AppError(409, "source_missing", "the file's bytes are missing from storage", {"sha256": fv.blob_sha256}) from exc
    return Source(file_version=fv, file=f, name=fv.original_name or f.name, data=data)


def _check_size(src: Source) -> pipeline.Limits:
    limits = pipeline.get().limits()
    if len(src.data) > limits.max_source_bytes:
        raise AppError(422, "source_too_large", f"the source has {len(src.data)} bytes; at most {limits.max_source_bytes}",
                       {"bytes": len(src.data), "max_source_bytes": limits.max_source_bytes})
    return limits


def inspect(src: Source) -> pipeline.Catalog:
    """Catalog every page (CPU work: callers hold no session). Magic bytes decide the format, the name never does."""
    _check_size(src)
    try:
        return pipeline.get().catalog(src.data, src.name)
    except pipeline.SourceRejected as exc:
        raise AppError(422, exc.code, exc.message, exc.details) from exc


def catalog(db: Session, project_id: uuid.UUID, file_version_id: uuid.UUID) -> dict[str, Any]:
    """The page catalog of a file version (no side effects). The read transaction ends before the source is parsed."""
    src = read_source(db, project_id, file_version_id)
    end_request_session(db)
    cat = inspect(src)
    limits = pipeline.get().limits()
    return {"file_version_id": str(src.file_version.id), "name": src.name, "sha256": src.file_version.blob_sha256,
            "kind": cat.kind, "format": cat.format, "page_count": len(cat.pages),
            "pages": [{"index": p.index, "page_id": p.page_id, "width_mm": p.width_mm, "height_mm": p.height_mm,
                       "status": p.status, "error": p.error} for p in cat.pages],
            "limits": {"max_run_pages": limits.max_run_pages, "max_source_bytes": limits.max_source_bytes}}


def thumbnail(db: Session, project_id: uuid.UUID, file_version_id: uuid.UUID, index: int, width: int) -> bytes:
    """A page thumbnail PNG (no side effects; no session while it renders)."""
    src = read_source(db, project_id, file_version_id)
    end_request_session(db)
    _check_size(src)
    try:
        return pipeline.get().thumbnail(src.data, src.name, index, width)
    except pipeline.SourceRejected as exc:
        raise AppError(422, exc.code, exc.message, exc.details) from exc
    except pipeline.PageFailed as exc:
        raise AppError(404 if exc.code == pipeline.PAGE_NOT_FOUND else 422, exc.code, exc.message, {"page_index": index}) from exc


def _chosen(pages: list[int] | None, cat: pipeline.Catalog, limits: pipeline.Limits) -> list[int]:
    n = len(cat.pages)
    if pages is not None and len(set(pages)) != len(pages):
        raise AppError(422, "invalid_pages", "a page is chosen twice", {"pages": pages})
    chosen = sorted(pages) if pages is not None else list(range(n))
    bad = [i for i in chosen if not 0 <= i < n]
    if not chosen or bad:
        raise AppError(422, "invalid_pages", f"choose pages between 0 and {n - 1}", {"page_count": n, "invalid": bad})
    if len(chosen) > limits.max_run_pages:
        # never a silent cut (N12): the person chooses the subset
        raise AppError(422, "too_many_pages", f"{len(chosen)} pages chosen; one run takes at most {limits.max_run_pages}",
                       {"chosen": len(chosen), "page_count": n, "max_run_pages": limits.max_run_pages})
    return chosen


def _model_ref(snap: dict[str, Any]) -> dict[str, Any]:
    if snap.get("simulated"):
        return {"provider": "simulated", "model_id": "simulated", "simulated": True}
    return {"provider": snap["provider"], "model_id": snap["model_id"], "config_id": snap["config_id"],
            "config_version": snap.get("config_version"), "simulated": False}


def _freeze_reader(db: Session, requested: bool) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The run's model text reader: the frozen vision snapshot (purpose ``intake``), or off with the reason."""
    if not requested:
        return None, {"requested": False, "enabled": False, "reason": {"code": "disabled_by_request", "message": "readers.model is false"}}
    try:
        snap = ai_svc.freeze_model(db, MODEL_PURPOSE, None)
    except ProviderError as exc:
        return None, {"requested": True, "enabled": False, "reason": {"code": exc.code, "message": clip(exc.message, 300)}}
    return snap, {"requested": True, "enabled": True, "reason": None, **_model_ref(snap)}


def _page_options(cat: pipeline.Catalog, capture: str | None, sheet_size: str | None) -> pipeline.PageOptions:
    """The capture options: how an image was taken (a scan or a photo) and the sheet size the person states. A PDF
    page is a scan when it is one raster image, so a PDF source takes no ``capture``; its stated ``sheet_size`` applies
    to its scanned pages (a scanner's page box is metadata, contract R3), never to a vector page, whose boxes are
    exact."""
    if cat.kind != "image":
        if capture is not None:
            raise AppError(422, "options_not_applicable", "capture applies to image sources only",
                           {"source_kind": cat.kind})
        return pipeline.PageOptions(sheet_size=sheet_size)  # type: ignore[arg-type]
    return pipeline.PageOptions(capture=capture or "scan", sheet_size=sheet_size)  # type: ignore[arg-type]


def create_run(db: Session, access: ProjectAccess, *, file_version_id: uuid.UUID, pages: list[int] | None = None,
               model_reader: bool = True, execution_policy: str = "standard", capture: str | None = None,
               sheet_size: str | None = None) -> Run:
    """Intake and a queued run (C01). The caller authorized ``design`` and has nothing pending in ``db``: the read
    transaction ends before the source is parsed (no session during CPU work). Caller commits."""
    features.require_enabled(FEATURE)
    project_id = access.project.id
    src = read_source(db, project_id, file_version_id)
    end_request_session(db)
    cat = inspect(src)
    pipe = pipeline.get()
    limits = pipe.limits()
    chosen = _chosen(pages, cat, limits)
    page_options = _page_options(cat, capture, sheet_size)
    snapshot, reader = _freeze_reader(db, model_reader)
    run = Run(project_id=project_id, file_version_id=src.file_version.id, source_sha256=src.file_version.blob_sha256,
              source_kind=cat.kind, source_name=src.name[:300], execution_policy=execution_policy,
              options={"pages": chosen, "readers": {"model": model_reader}, "source_format": cat.format,
                       **page_options.key()},
              profile=limits.profile, versions=pipe.versions(), model_snapshot=snapshot, page_count=len(cat.pages),
              data_flow={"model_reader": reader, "calls": 0, "crops": 0, "bytes": 0, "discarded": 0}, created_by=access.user.id)
    db.add(run)
    db.flush()
    db.add_all([Page(run_id=run.id, page_index=i, page_id=cat.pages[i].page_id) for i in chosen])
    audit(db, action="drawing_recognition.create", subject_type="drawing_recognition", subject_id=run.id, user_id=access.user.id,
          project_id=project_id, data={"file_version_id": str(src.file_version.id), "sha256": run.source_sha256, "pages": chosen,
                                       "page_count": run.page_count, "model_reader": reader})
    db.flush()
    return run


# --------------------------------------------------------------------------- #
# page work: claim → process (no session) → write back
# --------------------------------------------------------------------------- #


@dataclass
class Claim:
    page_id: uuid.UUID
    run_id: uuid.UUID
    project_id: uuid.UUID
    page_index: int
    attempt: int
    lease_token: uuid.UUID
    storage_key: str
    name: str
    profile: str
    model_snapshot: dict[str, Any] | None
    budget_s: float
    options: pipeline.PageOptions = field(default_factory=pipeline.PageOptions)
    started: float = field(default_factory=time.monotonic)
    execution_policy: str | None = None  # the run's frozen policy: the identity of the page's model calls


def claim_page() -> Claim | None:
    """Claim the oldest queued page (short transaction, database only). None when nothing is claimable or the feature is
    off (queued pages then wait; nothing new is spent while recognition is rolled back)."""
    if not features.enabled(FEATURE):
        return None
    with session_scope() as db:
        candidates = db.execute(select(Page.run_id, Page.id).join(Run, Run.id == Page.run_id).where(Page.status == "queued")
                                .order_by(Run.created_at, Page.page_index).limit(CLAIM_SCAN)).all()
        for run_id, page_id in candidates:
            run = db.scalar(select(Run).where(Run.id == run_id).with_for_update(skip_locked=True))
            page = db.scalar(select(Page).where(Page.id == page_id, Page.status == "queued").with_for_update(skip_locked=True)) if run else None
            if run is None or page is None:
                continue
            now = _now()
            page.status, page.lease_token, page.lease_until = "running", uuid.uuid4(), now + timedelta(seconds=LEASE_SECONDS)
            page.started_at, page.finished_at, page.error = now, None, None
            _refresh(db, run)
            storage_key = db.scalar(select(Blob.storage_key).where(Blob.sha256 == run.source_sha256))  # the FK keeps the row
            opts = run.options or {}
            return Claim(page_id=page.id, run_id=run.id, project_id=run.project_id, page_index=page.page_index, attempt=page.attempt,
                         lease_token=page.lease_token, storage_key=str(storage_key), name=run.source_name, profile=run.profile,
                         model_snapshot=run.model_snapshot, budget_s=pipeline.get().limits().page_budget_s,
                         options=pipeline.PageOptions(capture=opts.get("capture") or "scan", sheet_size=opts.get("sheet_size")),
                         execution_policy=run.execution_policy)
    return None


class _StageCheck:
    """``check(stage)`` between pipeline stages: stops a page that is over its budget, canceled or no longer leased, and
    extends the lease (heartbeat) in its own short transaction."""

    def __init__(self, claim: Claim) -> None:
        self.claim = claim
        self.marks: list[tuple[str, float]] = []

    def __call__(self, stage: str) -> None:
        self.marks.append((stage, time.monotonic()))
        if time.monotonic() - self.claim.started > self.claim.budget_s:
            raise pipeline.Stopped("budget_exceeded", stage)
        with session_scope() as db:
            extended = db.execute(update(Page).where(Page.id == self.claim.page_id, Page.lease_token == self.claim.lease_token,
                                                     Page.status == "running")
                                  .values(lease_until=_now() + timedelta(seconds=LEASE_SECONDS))).rowcount
            if not extended:  # cancel clears the lease of every active page; a takeover replaced it
                status = db.scalar(select(Page.status).where(Page.id == self.claim.page_id))
                raise pipeline.Stopped("canceled" if status in (None, "canceled") else "lease_lost", stage)

    def timings(self) -> dict[str, Any]:
        end = time.monotonic()
        marks = [*self.marks, ("end", end)]
        stages = {name: round(marks[i + 1][1] - t, 3) for i, (name, t) in enumerate(marks[:-1])}
        return {"total_s": round(end - self.claim.started, 3), "stages": stages}


class _ModelReader:
    """The model text reader handed to the pipeline (``pipeline.ModelCall``): one structured call on crop images (never
    a full page) through the provider of the run's frozen snapshot. Every request is a call record (written as ai_calls
    at write-back); the data flow counts crops and bytes, never the image data. A failed call is remembered even when
    the caller carries on without it, so a degraded page is never cached."""

    def __init__(self, provider: ModelProvider, check: _StageCheck, version: str) -> None:
        self.provider, self.check, self.version = provider, check, version
        self.tracer = Tracer(unit="drawing_recognition")
        self.crops = 0
        self.bytes = 0
        self.error: dict[str, Any] | None = None

    def __call__(self, images: list[bytes], system: str, user: str, schema: dict[str, Any], *,
                 crops: int) -> dict[str, Any]:
        self.check("model")
        parts = [ImagePart.from_bytes(data, name=f"crop-{i + 1}") for i, data in enumerate(images)]
        self.crops += crops  # text crops sent (a contact sheet holds several), never the page
        self.bytes += sum(len(p.data) for p in parts)
        left = self.check.claim.budget_s - (time.monotonic() - self.check.claim.started)
        try:
            res = self.tracer.model_call(self.provider, purpose=MODEL_PURPOSE, system=system, system_version=MODEL_PROMPT_LABEL,
                                         messages=[Message(role="user", content=user)], json_schema=schema,
                                         schema_name=MODEL_SCHEMA_NAME, images=parts, timeout_s=max(1.0, min(MODEL_TIMEOUT_S, left)))
            if res.data is None:
                raise ProviderError("bad_response", f"the model reply is not a JSON object: {clip(res.parse_error, 200)}", retryable=False)
        except ProviderError as exc:
            self.error = {"code": exc.code, "message": clip(exc.message, 300)}
            raise
        return res.data


@dataclass
class Outcome:
    kind: Literal["done", "cached", "failed"]
    reader: dict[str, Any] = field(default_factory=dict)  # what this page's model reader was: off | on | unavailable | failed
    page_hash: str | None = None
    cache_key: str | None = None  # None: not cacheable (never reached a result, or a degraded one)
    output: pipeline.PageOutput | None = None
    cached: uuid.UUID | None = None  # the completed page whose result is reused
    error: dict[str, Any] | None = None
    stopped: str | None = None  # canceled | lease_lost | budget_exceeded
    calls: list[AiCallRecord] = field(default_factory=list)
    crops: int = 0
    bytes: int = 0
    timings: dict[str, Any] = field(default_factory=dict)


def cache_key(page_hash: str, *, profile: str, versions: dict[str, str], reader: dict[str, Any],
              options: dict[str, Any]) -> str:
    """sha256 of the page content hash, the profile, the front-end versions, the model reader (off / unavailable / the
    frozen provider, model and configuration version) and the page options (image capture, stated sheet size) — what
    changes a page's result (design §0 Runs). Never a file name (N16)."""
    return sha256_hex({"page_hash": page_hash, "profile": profile, "versions": versions,
                       "reader": {k: v for k, v in reader.items() if k != "error"}, "options": options})


def _model_provider(claim: Claim) -> tuple[ModelProvider | None, dict[str, Any]]:
    """The provider of the run's frozen snapshot (its own short session: live restrictions, key) and the reader state."""
    if claim.model_snapshot is None:
        return None, {"status": "off"}
    try:
        with session_scope() as db:
            provider, _ = ai_svc.provider_from_snapshot(db, claim.model_snapshot, MODEL_PURPOSE)
    except ProviderError as exc:  # the page still runs; its model reader is unavailable (and keyed so)
        return None, {"status": "unavailable", "code": exc.code, "error": {"code": exc.code, "message": clip(exc.message, 300)}}
    return provider, {"status": "on", **_model_ref(claim.model_snapshot)}


def _cache_hit(claim: Claim, key: str) -> uuid.UUID | None:
    with session_scope() as db:
        return db.scalar(select(Page.id).join(Run, Run.id == Page.run_id)
                         .where(Run.project_id == claim.project_id, Page.cache_key == key, Page.status.in_(COMPLETED_PAGE),
                                Page.id != claim.page_id)
                         .order_by(Page.finished_at.desc()).limit(1))


def process(claim: Claim) -> Outcome:
    """All work of one page with no database session held across it (only the provider build, the stage checks and the
    cache lookup open short ones). Never raises: every failure is the page's outcome. The page's model calls belong to
    its recognition run (``call_identity``)."""
    with call_identity.scope(call_identity.CallIdentity(request_kind="recognition_run", root_request_id=claim.run_id,
                                                        execution_policy=claim.execution_policy)):
        return _process(claim)


def _process(claim: Claim) -> Outcome:
    pipe = pipeline.get()
    check = _StageCheck(claim)
    out = Outcome(kind="failed")
    reader: _ModelReader | None = None
    try:
        provider, out.reader = _model_provider(claim)
        reader = (_ModelReader(provider, check, f"{out.reader.get('provider')}/{out.reader.get('model_id')}")
                  if provider is not None else None)
        check("open")
        try:
            data = blob_store().get(claim.storage_key)
        except FileNotFoundError as exc:
            raise pipeline.PageFailed("source_missing", "the source bytes are missing from storage") from exc
        page = pipe.open_page(data, claim.name, claim.page_index, claim.options)
        out.page_hash = page.page_hash
        key = cache_key(page.page_hash, profile=claim.profile, versions=pipe.versions(), reader=out.reader,
                        options=claim.options.key())
        out.cached = _cache_hit(claim, key)
        if out.cached is not None:
            out.kind, out.cache_key = "cached", key
        else:
            out.output = page.process(model=reader, check=check)
            out.kind = "done"
            if f"{READER_FAILED}model" in out.output.conditions:  # the pipeline carried on without the model
                out.reader = {**out.reader, "status": "failed", "error": (reader.error if reader else None)
                              or {"code": "model_reader_failed", "message": "the model reader failed; read by Tesseract only"}}
            if not out.output.degraded:  # a page a reader did not read completely is never cached
                out.cache_key = key
    except pipeline.Stopped as exc:
        out.stopped = exc.reason
        out.error = {"code": "page_budget_exceeded" if exc.reason == "budget_exceeded" else exc.reason,
                     "message": f"stopped at {exc.stage}", "stage": exc.stage}
    except pipeline.PageFailed as exc:
        out.error = {"code": exc.code, "message": clip(exc.message, 500)}
    except ProviderError as exc:
        out.error = {"code": exc.code, "message": clip(exc.message, 500), "retryable": exc.retryable}
    except Exception as exc:  # noqa: BLE001 - one page's crash fails that page only
        log.exception("recognition page %s crashed", claim.page_id)
        out.error = {"code": "internal_error", "message": clip(f"{type(exc).__name__}: {exc}", 500)}
    if reader is not None:
        out.calls, out.crops, out.bytes = list(reader.tracer.calls), reader.crops, reader.bytes
    out.timings = check.timings()
    return out


def write_back(claim: Claim, out: Outcome) -> str:
    """Short transaction under the lease (A27). The page's new status, or ``discarded`` when the lease was taken over or
    the run canceled meanwhile (the result is not written; the discard and the model calls are still recorded)."""
    with session_scope() as db:
        run = _lock_run(db, claim.run_id)
        page = db.scalar(select(Page).where(Page.id == claim.page_id).with_for_update())
        rows = ai_svc.record_calls(db, out.calls, None)
        db.flush()
        flow = {"calls": len(out.calls), "crops": out.crops, "bytes": out.bytes, "call_ids": [str(r.id) for r in rows]}
        run.data_flow = {**run.data_flow, **{k: int(run.data_flow.get(k) or 0) + flow[k] for k in ("calls", "crops", "bytes")}}
        if page is None or page.lease_token != claim.lease_token or page.status != "running" or run.cancel_requested:
            reason = "canceled" if run.cancel_requested or (page is not None and page.status == "canceled") else "lease_lost"
            run.data_flow = {**run.data_flow, "discarded": int(run.data_flow.get("discarded") or 0) + 1}
            audit(db, action="drawing_recognition.page_discarded", subject_type="drawing_recognition", subject_id=run.id,
                  user_id=None, project_id=run.project_id,
                  data={"page_index": claim.page_index, "attempt": claim.attempt, "reason": reason, "outcome": out.kind,
                        "stopped": out.stopped, "call_ids": flow["call_ids"]})
            return "discarded"
        _clear_lease(page)
        page.finished_at = _now()
        page.page_hash, page.cache_key, page.timings = out.page_hash, out.cache_key, out.timings
        base = {"model_reader": out.reader, "data_flow": flow}
        if out.kind == "done" and out.output is not None:
            page.result_sha = save_blob(db, out.output.result, "application/json")
            render = out.output.render
            page.render_sha = save_blob(db, render.png, "image/png")
            page.status = out.output.status
            page.summary = {**out.output.summary, **base,
                            "render": {"dpi": render.dpi, "width_px": render.width_px, "height_px": render.height_px}}
        elif out.kind == "cached" and out.cached is not None:
            # a cached page is complete and never degraded (only those are retried): its blobs are reused as they are
            hit = db.get(Page, out.cached)
            assert hit is not None and hit.result_sha
            page.status, page.result_sha, page.render_sha = hit.status, hit.result_sha, hit.render_sha
            page.cache_from = hit.cache_from or hit.id
            page.summary = {**hit.summary, **base, "cached": True}
        else:
            page.status, page.error, page.summary = "failed", out.error, base
        _refresh(db, run)
        return page.status


def run_next() -> bool:
    """Worker entry: claim one page and run it to its write-back. False when nothing was claimable. Never raises."""
    try:
        claim = claim_page()
        if claim is None:
            return False
        write_back(claim, process(claim))
        return True
    except Exception:  # noqa: BLE001 - the loop must survive; an unwritten claim is failed when its lease ends
        log.exception("recognition worker step failed")
        return False


def process_pending(max_pages: int) -> int:
    """Run up to ``max_pages`` queued pages synchronously (tests, inline use); the number processed."""
    done = 0
    while done < max_pages and run_next():
        done += 1
    return done


def recover_expired(db: Session) -> int:
    """Pages whose lease ended without a write-back (the worker died or hung): failed ``lease_expired``, retryable alone.
    A late write-back of the old claim is discarded (its token is gone). Caller commits."""
    now = _now()
    expired = db.execute(select(Page.run_id, Page.id).where(Page.status == "running", Page.lease_until < now)).all()
    n = 0
    for run_id, page_id in expired:
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update(skip_locked=True))
        page = db.scalar(select(Page).where(Page.id == page_id, Page.status == "running", Page.lease_until < now)
                         .with_for_update(skip_locked=True)) if run else None
        if run is None or page is None:
            continue
        page.status, page.finished_at = "failed", now
        page.error = {"code": "lease_expired", "message": "the worker did not finish the page before its lease ended; retry it"}
        _clear_lease(page)
        _refresh(db, run)
        n += 1
    return n


# --------------------------------------------------------------------------- #
# cancel / retry
# --------------------------------------------------------------------------- #


def cancel(db: Session, run: Run, user: User) -> Run:
    """Queued and running pages become canceled at once; a running page's worker stops at its next stage check (its lease
    is gone) and its late result is discarded. Completed pages are kept. Caller commits."""
    run = _lock_run(db, run.id)
    active = [p for p in pages_of(db, run, lock=True) if p.status in ACTIVE_PAGE]
    if not active:
        raise conflict("run_not_active", "nothing of this recognition is queued or running", status=run.status)
    now = _now()
    for p in active:
        p.status, p.finished_at = "canceled", now
        p.error = {"code": "canceled", "message": "canceled by a person"}
        _clear_lease(p)
    run.cancel_requested = True
    _refresh(db, run)
    audit(db, action="drawing_recognition.cancel", subject_type="drawing_recognition", subject_id=run.id, user_id=user.id,
          project_id=run.project_id, data={"pages": [p.page_index for p in active]})
    db.flush()
    return run


def retry(db: Session, run: Run, user: User, pages: list[int]) -> Run:
    """Queue failed, canceled or degraded pages again (attempt + 1; :func:`retryable`); every other page is kept as it
    is (A03). Caller commits."""
    features.require_enabled(FEATURE)
    run = _lock_run(db, run.id)
    by_index = {p.page_index: p for p in pages_of(db, run, lock=True)}
    missing = sorted(set(pages) - set(by_index))
    if not pages or missing:
        raise AppError(422, "pages_not_in_run", "retry pages of this run only", {"pages": missing, "run_pages": sorted(by_index)})
    refused = {i: by_index[i].status for i in sorted(set(pages)) if not retryable(by_index[i])}
    if refused:
        raise conflict("pages_not_retryable", "only failed, canceled or degraded pages are retried", pages=refused)
    for i in sorted(set(pages)):
        p = by_index[i]
        p.status, p.attempt = "queued", p.attempt + 1
        p.error, p.result_sha, p.render_sha, p.cache_key, p.cache_from = None, None, None, None, None
        p.summary, p.timings, p.started_at, p.finished_at = {}, {}, None, None
    run.cancel_requested = False
    import hashlib

    from . import outcomes

    marks = ",".join(f"{i}.{by_index[i].attempt}" for i in sorted(set(pages)))  # each page with the attempt it is queued for
    outcomes.event(db, "retry", source=("drawing_recognition_runs", run.id), actor=user, ref={"pages": sorted(set(pages))},
                   dedupe_key=f"retry:{run.id}:{hashlib.sha256(marks.encode()).hexdigest()[:24]}")  # scoring E1
    _refresh(db, run)
    audit(db, action="drawing_recognition.retry", subject_type="drawing_recognition", subject_id=run.id, user_id=user.id,
          project_id=run.project_id, data={"pages": sorted(set(pages))})
    db.flush()
    return run


# --------------------------------------------------------------------------- #
# apply: run results → drawing document version
# --------------------------------------------------------------------------- #


def page_ledger(run: Run, pages: list[Page], source_id: str) -> list[dict[str, Any]]:
    """This run's view of every catalogued page of the source (N12): a page it chose as it ended (status, paper scale,
    error), every other page ``not_selected``. The replica joins it with the document's earlier entries (a page not
    chosen keeps its entry) and gives each placed page its sheet and its result's conditions (the one source)."""
    by_index = {p.page_index: p for p in pages}
    out = []
    for i in range(run.page_count):
        p = by_index.get(i)
        if p is None:
            entry = PageLedgerEntry(source_id=source_id, run_id=str(run.id), page_index=i, page_id=f"P-{i + 1}",
                                    status="not_selected")
        else:
            error = (p.error or {}).get("code")
            # F-P1: a reader's provider error is kept in the version, which every project member reads: its public text
            message = ai_svc.public_message(error, (p.error or {}).get("message"))
            entry = PageLedgerEntry(source_id=source_id, run_id=str(run.id), page_index=i, page_id=p.page_id, page_hash=p.page_hash or "",
                                    status=p.status,  # type: ignore[arg-type]
                                    paper_scale_status=(p.summary or {}).get("paper_scale_status"),
                                    error=f"{error}: {clip(message, 300)}" if error else None)
        out.append(entry.model_dump(mode="json"))
    return out


def _source_id(sources: list[dict[str, Any]], sha256: str) -> str:
    """The document's id for this source: the same bytes keep their id, a new source gets the next one."""
    same = next((s for s in sources if s.get("kind") == "recognition" and s.get("sha256") == sha256), None)
    if same is not None:
        return str(same["id"])
    numbers = [int(s["id"][2:]) for s in sources if str(s.get("id", "")).startswith("S-") and str(s["id"])[2:].isdigit()]
    return f"S-{max(numbers, default=0) + 1}"


def _source_entry(run: Run, source_id: str, done: list[Page], earlier: dict[str, Any] | None) -> dict[str, Any]:
    pages = sorted({*((earlier or {}).get("pages") or []), *(p.page_index for p in done)})
    return {"id": source_id, "kind": "recognition", "file_version_id": str(run.file_version_id), "name": run.source_name,
            "sha256": run.source_sha256, "format": (run.options or {}).get("source_format") or run.source_kind,
            "run_id": str(run.id), "profile": run.profile, "page_count": run.page_count, "pages": pages}


def _blob(db: Session, sha: str) -> bytes:
    try:
        return read_blob(db, sha)[0]
    except FileNotFoundError as exc:
        raise AppError(409, "file_missing", "a page result is missing from storage", {"sha256": sha}) from exc


def _inputs(db: Session, run: Run, done: list[Page]) -> list[pipeline.PageInput]:
    """One record per completed page: its own identity in this source (a cached result may come from an equal page at
    another index or in another source), its result and its render as the sheet's underlay."""
    out = []
    for p in done:
        r = p.summary.get("render") or {}
        underlay = {"sha256": p.render_sha, "content_type": "image/png", "width_px": r.get("width_px"), "height_px": r.get("height_px"),
                    "dpi": r.get("dpi"), "name": f"{run.source_name} {p.page_id}"[:300], "file_version_id": str(run.file_version_id)}
        out.append(pipeline.PageInput(page_index=p.page_index, page_id=p.page_id, page_hash=p.page_hash or "",
                                      result=_blob(db, str(p.result_sha)), underlay=underlay))
    return out


_LIMITED = ("sheets", "underlays", "entities")


def _replica(build: Any) -> Any:
    """Run the replica (``build()``). Content over a drawing document limit (sheets / underlays / entities) is the
    person's choice of pages: 422 ``too_many_<what>``; any other invalid content is a server error, never a version."""
    try:
        return build()
    except ValidationError as exc:
        over = next((e["loc"][0] for e in exc.errors() if e.get("type") == "too_long" and e["loc"] and e["loc"][0] in _LIMITED), None)
        if over is not None:
            raise AppError(422, f"too_many_{over}", f"the drawing document would hold more {over} than it can "
                           "(apply fewer pages, or into a new document)", {"limit": {"sheets": drafting.MAX_SHEETS,
                           "underlays": drafting.MAX_SHEETS, "entities": drafting.MAX_ENTITIES}[over]}) from exc
        raise AppError(500, "recognition_state_invalid", "the recognised drawing content is not a valid drawing state",
                       {"errors": [e.get("msg") for e in exc.errors()[:10]]}) from exc
    except drafting.DraftingError as exc:
        raise AppError(500, "recognition_state_invalid", exc.message, exc.details) from exc


def _labels(run: Run, base: list[str]) -> list[str]:
    simulated = bool((run.model_snapshot or {}).get("simulated"))
    return [*base, "simulated"] if simulated and "simulated" not in base else list(base)


def _ai_record(run: Run) -> dict[str, Any] | None:
    if run.model_snapshot is None:
        return None
    return {"purpose": MODEL_PURPOSE, "recognition_run_id": str(run.id), "model_snapshot": run.model_snapshot,
            "data_flow": {k: run.data_flow.get(k) for k in ("model_reader", "calls", "crops", "bytes")}}


def create_from_recognition(db: Session, run: Run, user: User, *, state: drafting.DraftState, source: dict[str, Any],
                            title: str, number: str | None, commands: list[dict[str, Any]]) -> DrawingDocumentVersion:
    """A new drawing document whose version 1 is the recognised content (origin ``recognition``). Caller commits."""
    title, number = docs.new_identity(db, run.project_id, title, number)
    doc = DrawingDocument(project_id=run.project_id, number=number, title=title, created_by=user.id)
    db.add(doc)
    db.flush()
    v = docs._save_version(db, doc, state=state, parent=None, origin="recognition", policy=run.execution_policy, sources=[source],
                           unsupported=[], commands=commands, user=user, labels=_labels(run, []),
                           units={"units_known": True, "units": "mm"}, ai=_ai_record(run), note=f"recognised from {run.source_name}")
    audit(db, action="drawing_document.create", subject_type="drawing_document", subject_id=doc.id, user_id=user.id,
          project_id=run.project_id, data={"number": number, "mode": "recognition", "execution_policy": run.execution_policy,
                                           "recognition_run_id": str(run.id)})
    return v


def _seen(run: Run, pages: list[Page]) -> tuple[Any, ...]:
    """What an apply was built from: the run's applied version and every page's status, result and render."""
    return run.applied_version_id, tuple((p.page_index, p.status, p.result_sha, p.render_sha) for p in pages)


def apply(db: Session, run: Run, user: User, *, document_id: uuid.UUID | None = None, base_version_id: uuid.UUID | None = None,
          title: str | None = None, number: str | None = None) -> tuple[DrawingDocumentVersion, list[dict[str, Any]]]:
    """The run's completed pages as a drawing document version, and the merge conflicts (N17). Every chosen page must be
    finished. Without ``document_id``: a new document (once per run). With it: a merge into ``base_version_id``, which
    must be the head (409 ``version_conflict``).

    The page results are read and the drawing content is built (or merged into the base version) before any row lock
    is taken (D7); the run, its pages and the document are then locked only to check that what the content was built
    from is still current (optimistic: the pages' results and the run's applied version — 409 ``run_changed``; the
    document head — 409 ``version_conflict``) and to write. Caller commits."""
    features.require_enabled(FEATURE)
    pages = pages_of(db, run)
    open_pages = [p.page_index for p in pages if p.status in ACTIVE_PAGE]
    if open_pages:
        raise conflict("run_not_finished", "every chosen page must be finished before the result is applied", pages=open_pages)
    done = [p for p in pages if p.status in COMPLETED_PAGE]
    if not done:
        raise conflict("no_page_results", "no page of this recognition has a result", status=run.status)
    seen = _seen(run, pages)
    pipe = pipeline.get()
    command = {"op": "recognition", "run_id": str(run.id), "pages": [p.page_index for p in done]}
    head: DrawingDocumentVersion | None = None
    if document_id is None:
        if run.applied_version_id is not None:
            raise conflict("already_applied", "this recognition was already applied; apply it into that document with its head version",
                           document_id=str(run.document_id) if run.document_id else None, version_id=str(run.applied_version_id))
        source_id = _source_id([], run.source_sha256)
        inputs, ledger = _inputs(db, run, done), page_ledger(run, pages, source_id)
        state = _replica(lambda: drafting.DraftState.model_validate(
            pipe.build_state(inputs, source_id=source_id, run_id=str(run.id), ledger=ledger)))
        conflicts: list[dict[str, Any]] = []
    else:
        if base_version_id is None:
            raise AppError(422, "base_version_required", "applying into an existing document needs the head version it is based on")
        target = db.get(DrawingDocument, document_id)
        if target is None or target.project_id != run.project_id:  # another project's document is not found (A39)
            raise not_found("drawing document")
        head = docs._head(db, target, base_version_id)  # versions are immutable: the base is read without a lock
        source_id = _source_id(list(head.sources), run.source_sha256)
        base = drafting.content_dict(docs.state_of(head))
        inputs, ledger = _inputs(db, run, done), page_ledger(run, pages, source_id)
        content, conflicts = _replica(lambda: pipe.merge_into(base, inputs, source_id=source_id, run_id=str(run.id), ledger=ledger))
        state = _replica(lambda: drafting.DraftState.model_validate(content))
    # lock order: run, its pages, then the document
    run = _lock_run(db, run.id)
    if _seen(run, pages_of(db, run, lock=True)) != seen:
        raise conflict("run_changed", "the recognition changed while it was being applied; apply it again")
    if head is None:
        v = create_from_recognition(db, run, user, state=state, source=_source_entry(run, source_id, done, None),
                                    title=title or run.source_name, number=number, commands=[command])
    else:
        assert document_id is not None and base_version_id is not None
        doc = docs._lock(db, document_id)
        head = docs._head(db, doc, base_version_id)
        earlier = next((s for s in head.sources if s.get("id") == source_id), None)
        sources = [s for s in head.sources if s.get("id") != source_id] + [_source_entry(run, source_id, done, earlier)]
        v = docs._save_version(db, doc, state=state, parent=head, origin="recognition", policy=run.execution_policy,
                               sources=sources, unsupported=list(head.unsupported), commands=[{**command, "conflicts": len(conflicts)}],
                               user=user, labels=_labels(run, list(head.labels)), units=docs._units_of(head), ai=_ai_record(run),
                               note=f"recognised from {run.source_name}")
    run.document_id, run.applied_version_id = v.document_id, v.id
    audit(db, action="drawing_recognition.apply", subject_type="drawing_recognition", subject_id=run.id, user_id=user.id,
          project_id=run.project_id, data={"document_id": str(v.document_id), "version_id": str(v.id), "version_no": v.version_no,
                                           "pages": command["pages"], "conflicts": len(conflicts)})
    db.flush()
    return v, conflicts


# --------------------------------------------------------------------------- #
# reads
# --------------------------------------------------------------------------- #


def page_out(p: Page) -> dict[str, Any]:
    # F-P1: the model reader's state (``summary.model_reader``, from _model_provider) and the page's error keep a provider
    # error's text: never a key's variable or file
    return {"index": p.page_index, "page_id": p.page_id, "page_hash": p.page_hash, "status": p.status, "attempt": p.attempt,
            "retryable": retryable(p), "cached": p.cache_from is not None, "cache_from": str(p.cache_from) if p.cache_from else None,
            "has_result": p.result_sha is not None, "has_render": p.render_sha is not None,
            "summary": ai_svc.public_snapshots(p.summary), "error": ai_svc.public_snapshots(p.error),
            "timings": p.timings, "started_at": _iso(p.started_at), "finished_at": _iso(p.finished_at)}


def run_out(run: Run, pages: list[Page] | None = None) -> dict[str, Any]:
    out = {"id": str(run.id), "project_id": str(run.project_id), "file_version_id": str(run.file_version_id),
           "source": {"sha256": run.source_sha256, "kind": run.source_kind, "name": run.source_name}, "status": run.status,
           "execution_policy": run.execution_policy, "options": run.options, "profile": run.profile, "versions": run.versions,
           "model_snapshot": ai_svc.public_snapshots(run.model_snapshot),  # F-P1: without base_url
           "page_count": run.page_count, "cancel_requested": run.cancel_requested,
           "data_flow": ai_svc.public_snapshots(run.data_flow),  # F-P1: the model reader's reason never names a key's variable
           "document_id": str(run.document_id) if run.document_id else None,
           "applied_version_id": str(run.applied_version_id) if run.applied_version_id else None, "error": run.error,
           "created_by": str(run.created_by), "created_at": _iso(run.created_at), "updated_at": _iso(run.updated_at)}
    if pages is not None:
        out["pages"] = [page_out(p) for p in pages]
        out["counts"] = {s: sum(1 for p in pages if p.status == s) for s in sorted({p.status for p in pages})}
    return out


def list_runs(db: Session, project_id: uuid.UUID, *, limit: int = 50) -> list[dict[str, Any]]:
    runs = db.scalars(select(Run).where(Run.project_id == project_id).order_by(Run.created_at.desc()).limit(limit)).all()
    return [run_out(r) for r in runs]


#: F-P1 round 7: what a project member reads for a model reader's failure in a page result's ``warnings``. The stored one
#: quotes the provider's text cut at 200 without "…" (``recognition.ocr``), so a host cut there in a row stored before the
#: providers redacted hosts is neither a whole name nor a cut the reply rule finds; the reason stays in the page's
#: ``summary.model_reader.error``.
READER_FAILED_WARNING = "model_reader_failed: the model reader failed; every raster text run has one reader (needs review)"


def public_result(data: bytes) -> bytes:
    """F-P1: a page result as a project member reads it. A reader's failure is kept in its ``warnings``
    ("model_reader_failed: ProviderError: code: message", cut at 200): answered as :data:`READER_FAILED_WARNING`; any
    other text written before the provider's errors stopped naming a key's variable or a server setting is answered
    without it (``ai.public_snapshots``). Any other result is answered as stored, byte for byte; the stored result is
    never changed."""
    text = data.decode("utf-8", errors="replace")
    if "model_reader_failed:" not in text and ai_svc.public_message(None, text) == text:
        return data
    try:
        stored = json.loads(text)
    except ValueError:
        return data
    value, warnings = stored, stored.get("warnings") if isinstance(stored, dict) else None
    if isinstance(warnings, list):
        # A raster region's warning carries its kind in front ("image region: model_reader_failed: ...",
        # recognition/pipeline.py _regions): the failure is replaced wherever it starts, the prefix kept.
        fixed = [w[:w.index("model_reader_failed:")] + READER_FAILED_WARNING
                 if isinstance(w, str) and "model_reader_failed:" in w else w for w in warnings]
        value = stored if fixed == warnings else {**stored, "warnings": fixed}
    public = ai_svc.public_snapshots(value)
    return data if public is stored else json.dumps(public, ensure_ascii=False).encode("utf-8")


def page_file(db: Session, run: Run, index: int, what: Literal["result", "render"]) -> bytes:
    page = db.scalar(select(Page).where(Page.run_id == run.id, Page.page_index == index))
    if page is None:
        raise not_found("page")
    sha = page.result_sha if what == "result" else page.render_sha
    if sha is None:
        raise AppError(404, f"{what}_not_available", f"page {page.page_id} has no {what}", {"status": page.status})
    return _blob(db, sha)
