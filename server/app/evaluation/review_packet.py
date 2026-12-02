"""Review packets (scoring E5 step 4; the task's ``design.md`` §4): what a reviewer of one part model result sees.

A packet is the request and the result as data, never who asked or which result was served (design §4.2):

* ``Q`` the request text (captured ``inputs.text``; a served result without inputs: its revision's ``request_text``), ``X``
  the attached context when any, ``R`` the producer's requirement list (id, kind and geometric fields: no ``label``,
  ``evidence``, ``derived``, ``derivation``, ``assumed``; no ``note`` requirement), ``C`` the check report (status, scope,
  items ``C<n>`` with requirement id, kind, instance, status, expected, measured, tolerance; each unrequested feature an
  item), ``F`` the feature check status, ``M`` metrics of the exact STEP from the render manifest, ``B`` a change's base
  metrics, and, in packet mode ``image``, ``I1`` / ``I2``: views and sections rendered from the exact STEP
  (``cad.candidate_evidence``, under ``revisions.KERNEL_LOCK``) and bound to its sha256.
* Every private needle of the request's context build (``prompts.private_needles``; a piece the request itself states is
  public, decision B10) is replaced by ``prompts.scrub_private`` in ``Q``, ``X``, ``R`` and ``C``.
* Cap :data:`CAP_CHARS` characters of compact JSON: above it the passed check items are cut first, last first, and
  ``C.note`` says how many; nothing else is cut. Mode ``text`` drops ``I1`` / ``I2`` and the images.

:func:`served_material` / :func:`extra_material` read what a packet is made of in the caller's short session (no ORM object
leaves it); :class:`Unavailable` names what is gone (the review job's ``inputs_unavailable``). :func:`get_or_build` returns
the stored packet of a result, building it once: the first builder writes ``I1.png``, ``I2.png`` and then ``packet.json``
with ``put`` without ``replace`` under ``eval/live/<subject>/<result>/review/`` while it holds a transaction advisory lock
keyed on the result (two writers of one key would share its ``.tmp`` file), and every caller returns what is stored. No
``blobs`` row and no ``eval_details`` row (E6 expires the prefix).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

#: Characters of the packet's compact JSON above which passed check items are cut (SD §8.2).
CAP_CHARS = 40_000
#: Shape version of the stored ``packet.json`` document (the packet's ids are those of ``peer-review-part-model/1``).
PACKET_VERSION = 1
LIVE_PREFIX = "eval/live/"
REVIEW_DIR = "review/"
PACKET_FILE = "packet.json"
IMAGE_IDS = ("I1", "I2")
PACKET_MODES = ("image", "text")
#: Requirement fields that are not geometry (E0 check 8: they paraphrase the request beside a value).
REQUIREMENT_DROP = frozenset({"label", "evidence", "derived", "derivation", "assumed"})
CHECK_ITEM_KEYS = ("requirement_id", "kind", "instance", "status", "expected", "measured", "tolerance")
METRIC_KEYS = ("solids", "valid", "faces", "edges", "volume_mm3", "bbox")
BASE_METRIC_KEYS = ("bbox", "volume_mm3", "faces")
IMAGE_DESCRIPTIONS = {
    "I1": "orthographic views (front, top, right, isometric) rendered from the exported solid; the first attached image",
    "I2": "five cross-sections along the longest axis of the exported solid; the second attached image",
}


class Unavailable(Exception):
    """What a packet needs is gone or differs (``code``); the review job ends ``not_run`` / ``inputs_unavailable``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Material:
    """What one result's packet is made of, read in one short session; plain values only. ``step_key`` is the blob store
    key of the exact STEP whose sha256 is ``step_sha256``; ``needles`` the private context's needles."""

    subject_id: uuid.UUID
    result_id: uuid.UUID
    text: str
    context: str | None
    requirements: tuple[dict[str, Any], ...]
    report: dict[str, Any]
    features: str | None
    base_metrics: dict[str, Any] | None
    step_key: str
    step_sha256: str
    needles: tuple[str, ...] = ()

    @property
    def prefix(self) -> str:
        return f"{LIVE_PREFIX}{self.subject_id}/{self.result_id}/{REVIEW_DIR}"


@dataclass(frozen=True)
class Packet:
    """A packet as stored, in one mode: ``packet`` (what the reviewer reads), ``images`` (``(I1, I2)`` PNG bytes in image
    mode, none in text mode), ``sha256`` (of the packet and its images' digests, what the review records), ``cut`` (passed
    check items cut to the cap) and ``step_sha256`` (the STEP the images were rendered from)."""

    packet: dict[str, Any]
    images: tuple[bytes, ...]
    sha256: str
    mode: str
    cut: int
    step_sha256: str


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- the packet (pure) ------------------------------------------------------------------------------------------------

def _requirements(requirements: Sequence[Any]) -> list[dict[str, Any]]:
    return [{k: v for k, v in r.items() if k not in REQUIREMENT_DROP} for r in requirements
            if isinstance(r, Mapping) and r.get("kind") != "note"]


def _check(report: Mapping[str, Any]) -> dict[str, Any]:
    from ..cad.conformance import report_scope

    items = [{k: i.get(k) for k in CHECK_ITEM_KEYS} for i in report.get("items") or [] if isinstance(i, Mapping)]
    items += [{"requirement_id": None, "kind": u.get("kind"), "instance": None, "status": "unrequested",
               **{k: v for k, v in u.items() if k not in ("kind", "message") and v is not None}}
              for u in report.get("unrequested") or [] if isinstance(u, Mapping)]
    return {"status": report.get("status"), "scope": report_scope(report).get("scope"),
            "items": [{"id": f"C{n}", **item} for n, item in enumerate(items, 1)]}


def _note(count: int) -> str:
    return f"{count} passed check items were cut to keep the packet within {CAP_CHARS} characters"


def _fit(packet: dict[str, Any]) -> int:
    """Cut passed check items, last first, until the packet with its note fits the cap (or none is left); how many were
    cut. An item takes its characters and one comma with it."""
    size = len(_dump(packet))
    if size <= CAP_CHARS:
        return 0
    items = packet["C"]["items"]
    passed = [n for n, item in enumerate(items) if item.get("status") == "passed"]
    drop: set[int] = set()
    for n in reversed(passed):
        drop.add(n)
        size -= len(_dump(items[n])) + 1
        if size + len(',"note":') + len(_dump(_note(len(drop)))) <= CAP_CHARS:
            break
    if drop:
        packet["C"]["items"] = [item for n, item in enumerate(items) if n not in drop]
        packet["C"]["note"] = _note(len(drop))
    return len(drop)


def part_packet(m: Material, metrics: Mapping[str, Any], *, mode: str = "image") -> tuple[dict[str, Any], int]:
    """The packet of ``m`` with ``metrics`` (the render manifest's) in ``mode``, private needles scrubbed, cut to the cap;
    and how many passed check items were cut."""
    from ..ai.prompts import scrub_private

    if mode not in PACKET_MODES:
        raise ValueError(f"unknown packet mode {mode!r}")
    needles = list(m.needles)
    packet: dict[str, Any] = {"Q": {"id": "Q", "request": scrub_private(m.text, needles)}}
    if m.context:
        packet["X"] = {"id": "X", "context": scrub_private(m.context, needles)}
    packet["R"] = scrub_private(_requirements(m.requirements), needles)
    packet["C"] = scrub_private(_check(m.report), needles)
    packet["F"] = {"id": "F", "status": m.features or "none"}
    packet["M"] = {"id": "M", **{k: metrics.get(k) for k in METRIC_KEYS if metrics.get(k) is not None}}
    if m.base_metrics is not None:
        packet["B"] = {"id": "B", **{k: m.base_metrics.get(k) for k in BASE_METRIC_KEYS
                                     if m.base_metrics.get(k) is not None}}
    if mode == "image":
        packet.update({i: {"id": i, "description": IMAGE_DESCRIPTIONS[i]} for i in IMAGE_IDS})
    return packet, _fit(packet)


def in_mode(packet: Mapping[str, Any], mode: str) -> dict[str, Any]:
    """``packet`` (stored in mode ``image``) as sent in ``mode``: ``text`` drops ``I1`` / ``I2``."""
    if mode not in PACKET_MODES:
        raise ValueError(f"unknown packet mode {mode!r}")
    return {k: v for k, v in packet.items() if mode == "image" or k not in IMAGE_IDS}


def packet_sha256(packet: Mapping[str, Any], images: Sequence[bytes]) -> str:
    return _sha(json.dumps({"packet": packet, "images": [_sha(i) for i in images]}, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode())


# --- material (the caller's short session) ----------------------------------------------------------------------------

def _subject(db: Any, result: Any) -> Any:
    from sqlalchemy import func, select

    from ..models import EvalSubject
    from . import expiry

    subject = db.get(EvalSubject, result.subject_id)
    if subject is None or subject.task_kind != "part_model":
        raise Unavailable("subject_gone")
    # expired, or due (by the database's clock) and so expiring in the next pass: no packet is written under its folder
    if subject.details_deleted_at is not None or expiry.due_reason(subject, db.scalar(select(func.now()))):
        raise Unavailable("subject_expired")
    return subject


def _inputs(db: Any, subject: Any) -> dict | None:
    from sqlalchemy import select

    from ..models import EvalDetail

    payload = db.scalar(select(EvalDetail.payload).where(EvalDetail.subject_id == subject.id, EvalDetail.kind == "inputs")
                        .order_by(EvalDetail.created_at).limit(1))
    return payload if isinstance(payload, dict) else None


def _needles(db: Any, subject: Any, text: str) -> tuple[str, ...]:
    """The needles of the private context the subject's request had (its context build), a piece the request states
    excluded; a named build that is gone makes the packet unavailable (never sent unscrubbed)."""
    from sqlalchemy import select

    from ..ai.prompts import private_needles
    from ..models import AiContextBuild
    from ..services.assistant_context import private_context_of

    if subject.context_build_id is None:
        return ()
    row = db.execute(select(AiContextBuild.private_context).where(AiContextBuild.id == subject.context_build_id)).first()
    if row is None:
        raise Unavailable("context_build_gone")
    private = private_context_of(row[0], subject.source_op_id)
    return tuple(private_needles(private["constraints"], private["data"], public=[text]))


def _base_metrics(db: Any, subject: Any) -> dict[str, Any] | None:
    from ..models import ModelRevision

    if subject.base_revision_id is None:
        return None
    base = db.get(ModelRevision, subject.base_revision_id)
    if base is None:
        raise Unavailable("base_gone")
    return dict(base.metrics or {})


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def served_material(db: Any, result: Any) -> Material:
    """A served result's material: its stored revision (requirements, ``checks.conformance``, the STEP blob), the
    subject's captured inputs (text and context; without inputs the revision's ``request_text``), the base revision's
    metrics for a change and the private needles."""
    from ..models import Blob, ModelRevision

    subject = _subject(db, result)
    rev_id = _uuid((result.artifact_keys or {}).get("revision_id"))
    rev = db.get(ModelRevision, rev_id) if rev_id is not None else None
    if rev is None or not rev.step_sha:
        raise Unavailable("revision_gone")
    blob = db.get(Blob, rev.step_sha)
    if blob is None:
        raise Unavailable("step_gone")
    inputs = _inputs(db, subject)
    text = inputs.get("text") if inputs is not None else rev.request_text
    if not isinstance(text, str) or not text:
        raise Unavailable("request_gone")
    checks = rev.checks if isinstance(rev.checks, dict) else {}
    report = checks.get("conformance") if isinstance(checks.get("conformance"), dict) else {}
    context = inputs.get("context") if inputs is not None else None
    return Material(subject_id=subject.id, result_id=result.id, text=text,
                    context=context if isinstance(context, str) and context else None,
                    requirements=tuple(r for r in rev.requirements or [] if isinstance(r, dict)), report=report,
                    features=(result.check_numbers or {}).get("features"), base_metrics=_base_metrics(db, subject),
                    step_key=blob.storage_key, step_sha256=rev.step_sha, needles=_needles(db, subject, text))


def _json_blob(key: Any) -> Any:
    from ..storage import blob_store

    if not isinstance(key, str) or not key.startswith(LIVE_PREFIX):
        raise Unavailable("packet_material_gone")
    try:
        return json.loads(blob_store().get(key))
    except FileNotFoundError:
        raise Unavailable("packet_material_gone") from None
    except ValueError:
        raise Unavailable("packet_material_unreadable") from None


def extra_material(db: Any, result: Any) -> Material:
    """An extra (redo) result's material: its ``eval/live/`` keys (``model.step``, ``spec.json``, ``check.json``), the
    subject's captured inputs, the base revision's metrics for a change and the private needles."""
    subject = _subject(db, result)
    inputs = _inputs(db, subject)
    if inputs is None or not isinstance(inputs.get("text"), str):
        raise Unavailable("inputs_gone")
    keys = result.artifact_keys or {}
    if not keys.get("step") or not result.content_digest:
        raise Unavailable("not_built")
    spec, report = _json_blob(keys.get("spec")), _json_blob(keys.get("check"))
    requirements = spec.get("requirements") if isinstance(spec, dict) else None
    if not isinstance(requirements, list) or not isinstance(report, dict):
        raise Unavailable("packet_material_unreadable")
    text, context = inputs["text"], inputs.get("context")
    return Material(subject_id=subject.id, result_id=result.id, text=text,
                    context=context if isinstance(context, str) and context else None,
                    requirements=tuple(r for r in requirements if isinstance(r, dict)), report=report,
                    features=(result.check_numbers or {}).get("features"), base_metrics=_base_metrics(db, subject),
                    step_key=str(keys["step"]), step_sha256=result.content_digest,
                    needles=_needles(db, subject, text))


def material_of(db: Any, result: Any) -> Material:
    """:func:`served_material` or :func:`extra_material` by the result's origin."""
    return served_material(db, result) if result.origin == "served" else extra_material(db, result)


# --- stored packets -----------------------------------------------------------------------------------------------------

def _image_key(prefix: str, image_id: str) -> str:
    return f"{prefix}{image_id}.png"


def _read(store: Any, m: Material, mode: str) -> Packet | None:
    """The stored packet in ``mode``; None when none is stored yet. The images must be the ones the document names."""
    try:
        doc = json.loads(store.get(m.prefix + PACKET_FILE))
    except FileNotFoundError:
        return None
    except ValueError:
        raise Unavailable("packet_unreadable") from None
    if (not isinstance(doc, dict) or doc.get("v") != PACKET_VERSION or doc.get("step_sha256") != m.step_sha256
            or not isinstance(doc.get("packet"), dict)):
        raise Unavailable("packet_mismatch")
    images: tuple[bytes, ...] = ()
    if mode == "image":
        try:
            images = tuple(store.get(_image_key(m.prefix, i)) for i in IMAGE_IDS)
        except FileNotFoundError:
            raise Unavailable("packet_images_gone") from None
        if [_sha(i) for i in images] != [e.get("sha256") for e in doc.get("images") or []]:
            raise Unavailable("packet_mismatch")
    packet = in_mode(doc["packet"], mode)
    return Packet(packet=packet, images=images, sha256=packet_sha256(packet, images), mode=mode,
                  cut=int(doc.get("cut") or 0), step_sha256=doc["step_sha256"])


def _render(step: bytes) -> Any:
    from ..cad.candidate_evidence import CandidateEvidenceError, make_candidate_evidence
    from ..services import revisions as rev_svc

    try:
        with rev_svc.KERNEL_LOCK:
            return make_candidate_evidence(step)
    except CandidateEvidenceError as exc:
        raise Unavailable("render_failed") from exc


def _build(store: Any, m: Material) -> None:
    """Render the exact STEP and write ``I1.png``, ``I2.png`` (read back: a set an earlier builder left is what is used),
    then ``packet.json``; ``put`` never replaces a key."""
    try:
        step = store.get(m.step_key)
    except FileNotFoundError:
        raise Unavailable("step_gone") from None
    if _sha(step) != m.step_sha256:
        raise Unavailable("step_mismatch")
    evidence = _render(step)
    if evidence.manifest.get("step_sha256") != m.step_sha256:
        raise Unavailable("step_mismatch")
    stored = []
    for image_id, data in zip(IMAGE_IDS, evidence.images):
        key = _image_key(m.prefix, image_id)
        store.put(key, data, "image/png")
        stored.append(store.get(key))
    packet, cut = part_packet(m, evidence.manifest.get("metrics") or {}, mode="image")
    doc = {"v": PACKET_VERSION, "step_sha256": m.step_sha256, "cut": cut, "chars": len(_dump(packet)),
           "images": [{"id": i, "sha256": _sha(data), "bytes": len(data)} for i, data in zip(IMAGE_IDS, stored)],
           "packet": packet}
    store.put(m.prefix + PACKET_FILE, _dump(doc).encode(), "application/json")


def get_or_build(m: Material, *, mode: str = "image") -> Packet:
    """The stored packet of ``m``'s result in ``mode``, built first when none is stored: under a transaction advisory lock
    keyed on the result, so one builder writes the set and every caller reads back the same bytes. Raises
    :class:`Unavailable`."""
    from sqlalchemy import text

    from ..db import session_scope
    from ..storage import blob_store

    if mode not in PACKET_MODES:
        raise ValueError(f"unknown packet mode {mode!r}")
    store = blob_store()
    found = _read(store, m, mode)
    if found is not None:
        return found
    with session_scope() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"eval.review_packet:{m.result_id}"})
        found = _read(store, m, mode)
        if found is None:
            _build(store, m)
            found = _read(store, m, mode)
    if found is None:
        raise Unavailable("packet_unreadable")
    return found
