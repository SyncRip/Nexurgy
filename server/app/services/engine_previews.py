"""Model stage previews (task 11-05-model-stage-layout, parent design §6; flag ``model_stage``).

While the flag is on, a modeling request (``engine_pipeline.RaceBuilder``, the flag read once when it starts) asks for
a bounded GLB (:mod:`app.cad.preview_glb`) of every race candidate, heal output and diagnosed file and names it in its
record: ``candidates[].preview``, ``heals[].preview`` (also a rejected output that is no candidate) and
``diagnoses[].preview`` (the diagnosed prefix, whose MapShapes numbers the findings use). A reference is
``{sha256, status, bytes, faces, edges}``: ``sha256`` is the exact file's (a candidate's STEP, a diagnosis's input);
``status`` is ``pending`` (queued) | ``coarse`` (the coarsest level is stored; a finer one replaces it when it fits) |
``ready`` | ``too_large`` | ``failed``; ``bytes`` / ``faces`` / ``edges`` come with the first stored level; ``mesh_ms``
(task 11-19-modeling-speed-quick-wins) is the meshing time of the levels made so far (0 for a reused preview), the
preview thread's own time, which the request's timing record sums (``timings.previews``). Everything
else about a preview is in its GLB's ``asset.extras`` (the format meshed, the op each face descends from).

Meshing is off the modeling loop: :func:`request` queues the file and returns its reference at once. One background
thread meshes, the coarsest level of every queued file before any finer level, and reuses a preview already stored for
the sha (its time refreshed) instead of meshing it again. The loop copies what finished into its references whenever
it writes the record (:func:`fill`) and, when it ends, waits at most :data:`SETTLE_S` for none to be pending
(:func:`settle`). Making a preview never stops or fails the loop.

Late levels (RC-07): the operation's record store passes the record through :func:`stored`, which brings its references
up to date and, for the terminal record (a running one is stored again with fresh references), remembers the operation
for each preview that can still change; when the background thread stores a later level of one, it writes that level
into the operation's stored record (:func:`_late`: the references only, under the row lock; the operation's status is
never touched), so a final level that lands after the request ended is shown.

Storage: the blob store under ``previews/tmp/<sha>.glb`` (no ``blobs`` row: a derived artifact). :func:`keep` marks the
final (else the best useful) candidate's preview (``previews/keep/<sha>``); :func:`prune` (the first workflow worker
thread, hourly) deletes the unmarked ones neither written nor reused for :data:`TTL`.
``GET /ai/operations/{id}/engine/previews/{sha}.glb`` (:func:`serve`) reads one the operation's record names.
"""

from __future__ import annotations

import copy
import heapq
import itertools
import logging
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from ..errors import not_found
from ..models import User
from ..storage import blob_store

log = logging.getLogger(__name__)

TTL = timedelta(days=7)
GLB = "model/gltf-binary"
#: How long the end of a modeling request waits for its previews to leave ``pending``.
SETTLE_S = 5.0
_TMP, _KEEP = "previews/tmp/", "previews/keep/"
_SHA = re.compile(r"[0-9a-f]{64}")
_FINAL = frozenset({"ready", "too_large", "failed"})
_COARSE, _FINE = 0, 1  # queue tiers: the coarse level of every queued file first
_REMEMBER = 1024  # finished states kept for the references still to be filled

_cv = threading.Condition()
_queue: list[tuple[int, int, str]] = []  # (tier, order, sha)
_order = itertools.count()
_work: dict[str, tuple[tuple[str, bytes], list[str | None] | None]] = {}  # sha -> (part, face origins) while queued
_state: OrderedDict[str, dict[str, Any]] = OrderedDict()  # sha -> the reference's fields
_owners: dict[str, set[str]] = {}  # sha -> operations whose stored record names it while it can still change
_thread: threading.Thread | None = None


def enabled() -> bool:
    from . import feature_flags

    return feature_flags.enabled("model_stage")


def request(part: tuple[str, bytes], sha: str, labels: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Queue the preview of the exact ``part`` ``(format, bytes)`` under ``sha`` (``labels``: the worker's face labels,
    in MapShapes order); the record's reference, which :func:`fill` keeps current."""
    global _thread
    with _cv:
        if sha not in _work:  # a known sha is queued again: the worker reuses the stored preview and refreshes its time
            _work[sha] = (part, [(lab or {}).get("origin") for lab in labels] if labels else None)
            _state[sha] = {"status": "pending"}
            heapq.heappush(_queue, (_COARSE, next(_order), sha))
            if _thread is None or not _thread.is_alive():
                _thread = threading.Thread(target=_run, name="model-stage-previews", daemon=True)
                _thread.start()
            _cv.notify_all()
        ref = {"sha256": sha, **_state[sha]}
        _state.move_to_end(sha)
        for old in [k for k in _state if k not in _work][: max(0, len(_state) - _REMEMBER)]:
            del _state[old]
    return ref


def fill(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bring ``refs`` (references :func:`request` returned) up to date in place; the ones that can still change."""
    with _cv:
        for ref in refs:
            ref.update(_state.get(ref["sha256"], {}))
    return [ref for ref in refs if ref["status"] not in _FINAL]


def settle(refs: list[dict[str, Any]], timeout_s: float = SETTLE_S, *, final: bool = False) -> list[dict[str, Any]]:
    """:func:`fill` once none of ``refs`` is pending (``final``: none can change) or ``timeout_s`` passed."""
    waiting = ("pending", "coarse") if final else ("pending",)
    with _cv:
        _cv.wait_for(lambda: all(_state.get(r["sha256"], {}).get("status") not in waiting for r in refs), timeout_s)
    return fill(refs)


def stored(op_id: Any, record: dict[str, Any]) -> dict[str, Any]:
    """``record`` as it is stored on operation ``op_id`` (``op.result["engine"]``): its preview references brought up to
    date in place; a terminal record (``status`` set) also has the operation remembered for each one that can still
    change (:func:`_late` writes its later levels there). Called by the record store under the operation's row lock."""
    with _cv:
        for ref in preview_dicts(record):
            ref.update(_state.get(ref["sha256"], {}))
            if ref["sha256"] in _work and record.get("status"):
                _owners.setdefault(ref["sha256"], set()).add(str(op_id))
    return record


def _run() -> None:
    while True:
        with _cv:
            _cv.wait_for(lambda: bool(_queue))
            tier, _, sha = heapq.heappop(_queue)
            (part, origins), before = _work[sha], _state[sha]
        fields = _make(sha, part, origins, before if tier == _FINE else None)
        with _cv:
            _state[sha] = fields
            if fields["status"] == "coarse":
                heapq.heappush(_queue, (_FINE, next(_order), sha))
                owners = set(_owners.get(sha, ()))
            else:
                del _work[sha]
                owners = _owners.pop(sha, set())
            _cv.notify_all()
        if owners:
            _late(sha, fields, owners)


def _late(sha: str, fields: dict[str, Any], owners: set[str]) -> None:
    """The level of ``sha`` just stored, written into each owner operation's stored record: only its references to
    ``sha`` change, under the row lock (a later record store refreshes its own references through :func:`stored`)."""
    from sqlalchemy import select, text

    from ..db import session_scope
    from ..models import AiOperation

    for op_id in owners:
        try:
            with session_scope() as s:
                s.execute(text("SET LOCAL lock_timeout = '3s'"))
                op = s.scalar(select(AiOperation).where(AiOperation.id == uuid.UUID(op_id)).with_for_update())
                engine = copy.deepcopy((op.result or {}).get("engine")) if op is not None else None
                refs = [r for r in preview_dicts(engine) if r["sha256"] == sha and r.get("status") != fields["status"]]
                for ref in refs:
                    ref.update(fields)
                if refs:
                    op.result = {**op.result, "engine": engine}
        except Exception:  # noqa: BLE001 - a preview never fails anything; the record keeps the earlier level
            log.warning("model stage preview %s was not written into operation %s", sha[:12], op_id, exc_info=True)


def _make(sha: str, part: tuple[str, bytes], origins: list[str | None] | None,
          coarse: dict[str, Any] | None) -> dict[str, Any]:
    """One level of the preview of ``sha``: the coarsest (``coarse`` None), else the finest of the others within the
    bound, replacing the stored ``coarse`` one; the reference's fields."""
    from ..cad import preview_glb
    from .revisions import KERNEL_LOCK

    store, key = blob_store(), _TMP + f"{sha}.glb"
    before = int((coarse or {}).get("mesh_ms") or 0)  # mesh_ms: the meshing time of every level so far (lock held)
    meshed = [0.0]
    try:
        if coarse is None and store.touch(key):  # stored already (an earlier request, another process): reused
            return {**_fields(store.get(key), "ready"), "mesh_ms": 0}
        try:
            with KERNEL_LOCK:
                started = time.monotonic()
                try:
                    glb, _ = preview_glb.mesh(part[1], part[0], face_origins=origins,
                                              levels=preview_glb.LOD[-1:] if coarse is None else preview_glb.LOD[:-1])
                finally:
                    meshed[0] = time.monotonic() - started
        except preview_glb.TooLarge:
            ms = before + int(meshed[0] * 1000)
            return {"status": "too_large", "mesh_ms": ms} if coarse is None else {**coarse, "status": "ready",
                                                                                  "mesh_ms": ms}
        store.put(key, glb, GLB, replace=coarse is not None)
        return {**_fields(glb, "coarse" if coarse is None else "ready"), "mesh_ms": before + int(meshed[0] * 1000)}
    except Exception:  # noqa: BLE001 - a preview never fails the modeling loop
        log.warning("model stage preview of %s failed", sha[:12], exc_info=True)
        ms = before + int(meshed[0] * 1000)
        return {"status": "failed", "mesh_ms": ms} if coarse is None else {**coarse, "status": "ready", "mesh_ms": ms}


def _fields(glb: bytes, status: str) -> dict[str, Any]:
    from ..cad import preview_glb

    extras = preview_glb.extras(glb)
    return {"status": status, "bytes": len(glb), "faces": extras["faces"], "edges": extras["edges"]}


def keep(ref: dict[str, Any] | None) -> None:
    """Keep the final (or best) candidate's preview past :data:`TTL`: a mark, so a preview still queued is kept too."""
    if not ref or ref.get("status") in ("too_large", "failed"):
        return
    try:
        blob_store().put(_KEEP + ref["sha256"], b"", "application/octet-stream")
    except Exception:  # noqa: BLE001 - retention only; the preview stays for TTL
        log.warning("model stage preview %s was not kept", ref["sha256"][:12], exc_info=True)


def read(sha: str) -> bytes:
    """The preview bytes; FileNotFoundError while none is stored (queued, or expired)."""
    store, key = blob_store(), _TMP + f"{sha}.glb"
    if not store.exists(key):
        raise FileNotFoundError(sha)
    return store.get(key)


def prune(now: datetime | None = None) -> int:
    """Delete the previews not kept that were neither written nor reused for :data:`TTL`; how many."""
    store, cutoff = blob_store(), (now or datetime.now(UTC)) - TTL
    kept = {key.removeprefix(_KEEP) for key, _ in store.listing(_KEEP)}
    old = [key for key, at in store.listing(_TMP)
           if at < cutoff and key.removeprefix(_TMP).removesuffix(".glb") not in kept]
    for key in old:
        store.delete(key)
    return len(old)


def preview_dicts(node: Any) -> Iterator[dict[str, Any]]:
    """Every ``preview`` reference in a record (a multi-part request's ``parts[].record`` included)."""
    if isinstance(node, dict):
        ref = node.get("preview")
        if isinstance(ref, dict) and isinstance(ref.get("sha256"), str):
            yield ref
        for value in node.values():
            yield from preview_dicts(value)
    elif isinstance(node, list):
        for value in node:
            yield from preview_dicts(value)


_preview_dicts = preview_dicts  # the earlier private name (tests read it)


def serve(db: Session, user: User, operation_id: uuid.UUID, sha: str) -> bytes:
    """One preview the operation's modeling record names, with the operation's access (404 first), then 409
    ``feature_disabled`` while the flag is off; 404 for a hash the record does not name or a preview not stored."""
    from . import assistant, feature_flags

    record = assistant.engine_out(db, user, operation_id)
    feature_flags.require_enabled("model_stage")
    if not _SHA.fullmatch(sha) or sha not in {ref["sha256"] for ref in preview_dicts(record)}:
        raise not_found("preview")
    try:
        return read(sha)
    except FileNotFoundError:
        raise not_found("preview") from None


__all__ = ["GLB", "SETTLE_S", "TTL", "enabled", "fill", "keep", "prune", "read", "request", "serve", "settle", "stored"]
