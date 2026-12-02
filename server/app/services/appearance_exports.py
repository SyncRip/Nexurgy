"""Derived STEP exports of part and assembly revisions (task 10-27-automatic-coloring design §5 "Derived exports";
development brief §6–7, routes R01–R05).

A derived export is a file written on request in an explicit protocol (AP203 | AP214) with the colors of one appearance
version, or none. The canonical geometry is never touched: a part revision's ``step_sha`` and the files of
``GET /assembly-revisions/{id}/step`` / ``parts.zip`` stay the color-less originals. Each derived file is its own blob
with a ``derived_exports`` row whose ``cache_key`` covers everything that goes into the file (subject and geometry
fingerprint, the ids of the appearance versions read, kind, protocol, scope path, names, writer / map / profile versions,
loss policy): the same request returns that row as it is — a restored version is a new id, so its file names it, never
the older version it copies — and nothing is stored when a check fails.

Colors are the appearance view's resolution (:mod:`app.appearance.resolve`): a part revision's own layer and, in an
assembly, the assembly layer of the chosen version above each part's current layer. Face colors name faces of the
build's face map; they are bound to the faces of the shape actually written (the solid read from the stored
``step_sha``) by signature (:func:`app.cad.face_regions.match_faces`). A face that matches none or several faces is a
binding failure, never moved to a neighbour.

- **AP214** carries body and face colors; alpha is never written (listed as ``alpha_not_written``). The written file is
  read back by OCCT (:func:`app.cad.step_protocol.verify_colors`): any mismatch is 422 ``color_binding_mismatch``.
- **AP203** is pure geometry by contract (DEC05): written strictly (a part of several solids is 422
  ``step_protocol_unmet``, never switched to AP214) and without colors whatever ``on_color_loss`` says, so a colored
  appearance with ``reject`` is still exported, geometry only; every color it has is listed as
  ``colors_omitted_ap203``. Its read-back checks that the file carries no color.
- **Instance colors** are not written (instance gate closed, ``assembly_step.INSTANCE_COLORS_SUPPORTED``). A definition
  whose occurrences in the exported scope all show the same colors is written with those colors: the file holds that
  one definition and every instance of it shows them, so nothing is lost and no definition is copied. When its
  occurrences differ, ``reject`` is 422 ``color_scope_not_supported`` listing them, and ``allow`` writes the
  definition's own colors and lists every occurrence that loses its color. A parts zip is one file per definition with
  the definition's own colors: an occurrence that differs from them is refused or listed the same way.
- **Unbound colors**: an assignment that is stale, missing, ambiguous or unsupported, or a face color without exactly
  one face in the written shape, is 422 ``appearance_target_stale`` with ``reject`` (the colors cannot be complete) and
  is left out and listed with ``allow``. An assembly-layer one is required only when its target names something the file
  holds (:func:`_required`): a suppressed or vanished instance or part is not exported.
- A **single-part file** is checked against the canonical STEP (:func:`app.cad.step_protocol.geometry_equivalence`): a
  failure is 422 ``export_geometry_mismatch``.

Only same-kernel (OCCT) read-back runs; external CAD receivers were not run (DEC07: ``external_receivers:
not_executed``). OCCT work holds :data:`app.services.revisions.KERNEL_LOCK` (taken after the shapes are loaded:
``part_shape`` takes it itself), one file at a time: a parts zip takes it per part.

**Limits** (brief §10): a request whose scope holds more definitions, leaf occurrences or faces than the module
limits is 422 ``export_too_large`` before anything is loaded (:func:`_within_limits`). An export — or a whole delivery,
whose files share one — has a wall-clock budget (:data:`EXPORT_BUDGET_S`, :class:`Budget`) checked before each step
still to come: each shape load, each slice of a kernel-lock wait, the write, the read-back, the geometry check. A step
that would start past it is not started: 504 ``export_timeout``, nothing stored. A file whose steps are all done is
stored and cached, even when its last step ended late. Run by a workflow step, the same checks read that step's
limits: cancelled or lease lost is :class:`ExportStopped`, out of time ``export_timeout``.

:class:`DeliveryColors` is a delivery's use of the same path (R05): AP214 writes every STEP of the delivery with the
appearance versions read once when the delivery reads them first, under the delivery's loss policy, and a file that
does not carry every required color makes the delivery partial; AP203 stays geometry only and declares what it omits.

While the appearance capability is rolled back (feature ``appearance`` off) no derived file is made: a request is 409
``feature_disabled`` and a delivery takes the color-less files (see :class:`DeliveryColors`). Stored files stay.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..appearance import contract as C
from ..appearance import resolve as R
from ..appearance import roles
from ..errors import AppError, not_found
from ..models import AppearanceRevision, Assembly, AssemblyRevision, DerivedExport, ModelRevision, Part
from ..storage import read_blob, save_blob
from . import appearance as A
from . import feature_flags as features
from .audit import audit

log = logging.getLogger("partroute.appearance")

MANIFEST_SCHEMA = "partroute.export_manifest/1"
PROTOCOLS = ("AP203", "AP214")
KINDS = ("step", "parts_zip")
LOSS_POLICIES = ("reject", "allow")
RECEIVER = "occt-same-kernel"
#: Losses a file declares by its protocol's nature and no loss policy refuses: STEP keeps RGB only, AP203 no color at
#: all. Every other loss is a color the appearance requires that the file does not carry.
DECLARED_ONLY = ("alpha_not_written", "colors_omitted_ap203")
_ZIP_TIME = (2000, 1, 1, 0, 0, 0)
#: The size one export may hold: distinct part definitions written, leaf occurrences resolved and faces resolved (each
#: occurrence's part revision's faces). Measured on the repo sample 总装配.STEP — 28 definitions, 104 leaf instances,
#: 1360 faces; its colored STEP took 0.7 s here and its parts zip 1.4 s — ten times that or more stays well inside
#: :data:`EXPORT_BUDGET_S`.
MAX_EXPORT_DEFINITIONS = 300
MAX_EXPORT_OCCURRENCES = 1000
MAX_EXPORT_FACES = 20000
#: The wall-clock seconds one export (or one whole delivery) may take, checked before each step still to come.
EXPORT_BUDGET_S = 300.0
#: The slice of a kernel-lock wait between two budget checks.
_LOCK_SLICE_S = 0.05
#: The stops of a running step after which nothing more is made for it (out of time only ends the export).
_HALTS = ("cancelled", "lease_lost")


class ExportStopped(AppError):
    """The step that runs the export was cancelled or lost its lease: not a failure of one file, so a caller that falls
    back per file (a delivery) does not; it stops and records nothing."""


def _halt(should_stop: Callable[[], Any] | None, stage: str) -> Any:
    """:class:`ExportStopped` when the running step's stop (``should_stop``: :meth:`app.ai.retry.CallLimits.
    interrupt_reason`) is a cancel or a lost lease; returns any other stop (out of time), else None."""
    stop = should_stop() if should_stop is not None else None
    if stop is not None and stop.kind in _HALTS:
        raise ExportStopped(409, stop.code, f"{stop.message}; stopped before {stage}", {"stage": stage})
    return stop


def free(release: Callable[[], bool] | None, stage: str) -> None:
    """WP03 C13: end the caller's transaction (``release``: a request's commit, a step's checkpoint) before ``stage`` so
    no connection is held while shapes load and files are written or packed; :class:`ExportStopped` when the step lost
    its claim (nothing more is made for it)."""
    if release is not None and not release():
        raise ExportStopped(409, "lease_lost", f"this attempt no longer holds the step; stopped before {stage}", {"stage": stage})


class Budget:
    """The deadline of one export, or of one whole delivery (:data:`EXPORT_BUDGET_S` from its start; every file of a
    delivery shares it), and the stop check of the step that runs it (``should_stop``; None for a direct request). It
    bounds the work still to come: :meth:`check` runs before each step — shape loads and kernel-lock waits included
    (:meth:`shape`, :meth:`kernel`) — and never after the last one, so a file whose steps are done is kept. A step that
    has started (one OCCT read, write or check) is not preempted: an export ends at most one step past the deadline."""

    def __init__(self, should_stop: Callable[[], Any] | None = None, release: Callable[[], bool] | None = None):
        self.started = time.monotonic()
        self.deadline = self.started + EXPORT_BUDGET_S
        self.should_stop = should_stop
        self.release = release

    def free(self, stage: str) -> None:
        free(self.release, stage)

    def check(self, stage: str) -> None:
        """:class:`ExportStopped` (see :func:`_halt`), or 504 ``export_timeout`` once this budget or the step's time is
        used up: ``stage`` is not started."""
        stop = _halt(self.should_stop, stage)
        if stop is None and time.monotonic() <= self.deadline:
            return
        why = stop.message if stop is not None else f"its {EXPORT_BUDGET_S:.0f} s budget is used up"
        raise AppError(504, "export_timeout", f"the export ran out of time before {stage} ({why}); nothing was stored",
                       {"stage": stage, "budget_s": EXPORT_BUDGET_S, "elapsed_s": round(time.monotonic() - self.started, 1)})

    def shape(self, db: Session, rev: ModelRevision, stage: str, data: bytes | None = None) -> Any:
        """``part_shape`` of ``rev`` (from its STEP ``data`` when read before) under this budget: it calls its
        ``cancelled`` hook before and after the read and between short kernel-lock wait slices, and here the hook is
        :meth:`check`, which raises this export's stop."""
        from .assemblies import part_shape

        def go_on() -> bool:
            self.check(stage)
            return False

        return part_shape(db, rev, cancelled=go_on, data=data)

    @contextmanager
    def kernel(self, stage: str) -> Iterator[None]:
        """The kernel lock for ``stage``, waited for in short slices with :meth:`check` before each one."""
        from .revisions import KERNEL_LOCK

        self.check(stage)
        while not KERNEL_LOCK.acquire(timeout=_LOCK_SLICE_S):
            self.check(stage)
        try:
            yield
        finally:
            KERNEL_LOCK.release()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _schemas(data: bytes) -> list[str]:
    from ..cad.step_source import file_schemas

    return file_schemas(data[:16384].decode("latin-1", errors="replace"))


def _stem(text: str) -> str:
    from .assemblies import _safe

    return _safe(text)


# ─── which appearance ─────────────────────────────────────────────────────────────────────────────────────────────


def choose(db: Session, kind: str, subject_id: uuid.UUID, value: str) -> tuple[bool, AppearanceRevision | None]:
    """``(colored, version)`` of a request's ``appearance``: ``current`` (the subject's latest version; None when it has
    none), ``none`` (no colors at all) or the id of one version of this subject (404 for any other subject's)."""
    if value == "none":
        return False, None
    if value == "current":
        return True, A.latest(db, kind, subject_id)
    try:
        appearance_id = uuid.UUID(str(value))
    except ValueError:
        raise AppError(422, "validation_error", "appearance is 'current', 'none' or an appearance id of this revision") from None
    return True, A.load(db, kind, subject_id, appearance_id)


class Pins:
    """The current appearance version of each subject that one export (or one whole delivery) reads, each read once:
    every file of a delivery shows the same versions, whatever is saved meanwhile."""

    def __init__(self, db: Session):
        self.db = db
        self.rows: dict[tuple[str, uuid.UUID], AppearanceRevision | None] = {}

    def latest(self, kind: str, subject_id: uuid.UUID) -> AppearanceRevision | None:
        key = (kind, subject_id)
        if key not in self.rows:
            self.rows[key] = A.latest(self.db, kind, subject_id)
        return self.rows[key]

    def parts(self, revision_ids: list[uuid.UUID]) -> dict[uuid.UUID, AppearanceRevision | None]:
        missing = {i for i in revision_ids if (A.PART, i) not in self.rows}
        if missing:
            found = A._latest_of_parts(self.db, missing)
            self.rows.update({(A.PART, i): found.get(i) for i in missing})
        return {i: self.rows[(A.PART, i)] for i in revision_ids}


def brief(row: AppearanceRevision | None) -> dict[str, Any] | None:
    return None if row is None else {"id": str(row.id), "seq": row.seq, "sha": row.appearance_sha}


# ─── colors of the written definitions ────────────────────────────────────────────────────────────────────────────


@dataclass
class _Def:
    """One part definition written to a file: its revision, product name and shape (the solid of its stored STEP), its
    occurrence paths in the exported scope and the resolved colors (``ResolvedPart``) it is written with."""

    key: str
    rev: ModelRevision
    name: str
    occurrences: list[str] = field(default_factory=list)
    shape: Any = None
    #: The canonical STEP bytes (single-part files are checked against them).
    canonical: bytes | None = None
    resolved: dict[str, Any] | None = None
    #: The occurrences whose (identical) colors the definition is written with, when they are not its own.
    promoted: list[str] = field(default_factory=list)

    @property
    def face_map(self) -> list[dict[str, Any]]:
        return (self.rev.face_regions or {}).get("faces") or []


def _paint(resolved: dict[str, Any], faces: int) -> tuple[Any, ...]:
    """What a resolved part shows in a file: the body color and every face's color (sRGB; alpha is not written)."""
    body = (resolved.get("body") or {}).get("srgb")
    own = {f: g["color"]["srgb"] for g in resolved.get("faces") or [] for f in g["face_ids"]}
    return body, tuple(own.get(i, body) for i in range(faces))


def _resolve(defs: list[_Def], layers: dict[str, list[R.Layer]], *, per_definition: bool) -> list[dict[str, Any]]:
    """Set each definition's written colors (see the module doc); returns the occurrence colors no file carries.
    ``per_definition`` (a parts zip): always the definition's own colors."""
    lost: list[dict[str, Any]] = []
    for d in defs:
        n = len(d.face_map)
        own = R.resolve_part(layers[d.key], A._atoms(d.rev))
        occ = {p: R.resolve_part(layers[d.key], A._atoms(d.rev, p)) for p in d.occurrences}
        paints = {p: _paint(r, n) for p, r in occ.items()}
        mine = _paint(own, n)
        if not per_definition and occ and len(set(paints.values())) == 1:
            first = min(occ)
            d.resolved = occ[first]
            d.promoted = sorted(occ) if paints[first] != mine else []
            continue
        d.resolved = own
        for p in sorted(occ):
            if paints[p] != mine:
                body, faces = paints[p]
                lost.append({"code": "occurrence_color_not_written", "path": p, "definition": d.key, "name": d.name,
                             "body": body, "faces": sorted({c for c in faces if c is not None and c != body})})
    return lost


def _unbound(a: C.Assignment, layer: str, definition: str | None = None) -> dict[str, Any]:
    return {"code": f"assignment_{a.binding.state}", "layer": layer, "target": a.target.model_dump(mode="json", exclude_none=True),
            "source": a.source, "srgb": a.srgb, "detail": a.binding.detail, **({"definition": definition} if definition else {})}


def _required(a: C.Assignment, parts: set[uuid.UUID], leaves: list[str]) -> bool:
    """Whether an assembly-layer assignment that does not bind names something the file holds: the whole product, a
    part written in it (``parts``) or an occurrence at or above one of its exported leaves (``leaves``: paths from the
    root). A suppressed or vanished instance or part is not in the file, so its color is not required."""
    t = a.target
    if t.scope == "product-default":
        return True
    if t.path is None:
        return t.part_id in parts
    return any(p == t.path or p.startswith(f"{t.path}/") for p in leaves)


def _bind_faces(d: _Def) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """Face colors of ``d`` keyed by the face index of its written shape, and the build faces that have no single face
    there (design §4: the face map's signatures against the faces of the stored STEP's solid)."""
    from ..cad.face_regions import match_faces

    wanted = {f: g["color"] for g in (d.resolved or {}).get("faces") or [] for f in g["face_ids"]}
    if not wanted:
        return {}, []
    fmap = d.face_map
    hits = match_faces(d.shape, [f["sig"] for f in fmap]) if all("sig" in f for f in fmap) else [None] * len(fmap)
    out: dict[int, dict[str, Any]] = {}
    lost = []
    for fid, color in sorted(wanted.items()):
        j = hits[fid] if fid < len(hits) else None
        if j is None:
            lost.append({"code": "face_unmatched", "definition": d.key, "name": d.name, "face_id": fid, "srgb": color["srgb"],
                         "detail": "this face of the build has no single face in the stored STEP"})
        else:
            out[j] = {**color, "face_id": fid}
    return out, lost


@dataclass
class _Written:
    """What one file's writer gets (``parts``: WriteParts, colored unless AP203) and what its manifest declares."""

    parts: list[Any]
    written: list[dict[str, Any]]
    losses: list[dict[str, Any]]
    expected: list[dict[str, Any]]  # verify_colors expectation (AP214), parts by product name (None: the only part)


def _written(defs: list[_Def], protocol: str, *, single: bool) -> _Written:
    from ..cad import assembly_step as S
    from ..cad.face_regions import face_sig, faces_of

    out = _Written([], [], [], [])
    for d in defs:
        res = d.resolved or {}
        faces, unmatched = _bind_faces(d)
        out.losses += unmatched
        body = res.get("body")
        where = {"definition": d.key, "name": d.name, **({"occurrences": d.promoted} if d.promoted else {})}
        for target, fid, j, c in ([("body", None, None, body)] if body else []) + [("face", c["face_id"], j, c) for j, c in sorted(faces.items())]:
            item = {**where, "target": target, **({"face_id": fid} if fid is not None else {}), "srgb": c["srgb"],
                    "source": c["source"], "scope": c["scope"], "layer": c["layer"]}
            if protocol == "AP203":
                out.losses.append({**item, "code": "colors_omitted_ap203"})
                continue
            out.written.append({**item, **({"file_face": j} if j is not None else {})})
            if c.get("alpha") is not None and c["alpha"] < 1.0:
                out.losses.append({**item, "code": "alpha_not_written", "alpha": c["alpha"]})
        if protocol == "AP203":
            out.parts.append(S.WritePart(d.key, d.name, d.shape))
            continue
        out.parts.append(S.WritePart(d.key, d.name, d.shape, color=S.Color(body["srgb"]) if body else None,
                                     face_colors={j: S.Color(c["srgb"]) for j, c in faces.items()}))
        shape_faces = faces_of(d.shape) if faces else []
        out.expected.append({"part": None if single else d.name, "body": body["srgb"] if body else None,
                             "faces": [{"sig": face_sig(shape_faces[j]), "srgb": c["srgb"]} for j, c in sorted(faces.items())]})
    return out


def _refuse(on_color_loss: str, protocol: str, unbound: list[dict[str, Any]], occurrences: list[dict[str, Any]]) -> None:
    """``reject`` with AP214: every color the appearance requires must be written."""
    if on_color_loss != "reject" or protocol != "AP214":
        return
    if unbound:
        raise AppError(422, "appearance_target_stale", "some colors of this appearance do not bind to the exported geometry, so "
                       "the colored file cannot be complete; fix the appearance or export with on_color_loss=allow",
                       {"unbound": unbound[:50]})
    if occurrences:
        raise AppError(422, "color_scope_not_supported", "instances of one part show different colors and STEP instance colors are "
                       "not written (no receiver has confirmed them); export with on_color_loss=allow to write each part's own "
                       "colors and list the instance colors as lost", {"occurrences": occurrences[:50]})


def _readback(data: bytes, w: _Written, protocol: str) -> dict[str, Any]:
    """Same-kernel read-back of the colors of one written file (AP203: it must carry none); 422
    ``color_binding_mismatch``."""
    from ..cad import step_protocol as SP

    report = SP.verify_colors(data, w.expected if protocol == "AP214" else [])
    out = {"status": report["status"], "checked": report["checked"], "max_channel_error": report["max_channel_error"],
           "receiver": RECEIVER, **({"expected": "no_colors"} if protocol == "AP203" else {})}
    if report["status"] != "passed":
        raise AppError(422, "color_binding_mismatch", "the written STEP does not read back with the colors it was written with",
                       {"readback": out, "mismatches": report["mismatches"][:50]})
    return out


def _geometry(canonical: bytes, data: bytes) -> dict[str, Any]:
    """A derived single-part file against the canonical STEP of its revision; 422 ``export_geometry_mismatch``."""
    from ..cad import step_protocol as SP

    check = SP.geometry_equivalence(canonical, data)
    if check["status"] != "passed":
        raise AppError(422, "export_geometry_mismatch", f"the derived STEP does not hold the canonical geometry "
                       f"({', '.join(check['failed'])})", {"geometry_check": check})
    return check


def _load(db: Session, defs: list[_Def], budget: Budget, *, canonical: bool) -> None:
    """Each definition's shape (the solid of its stored STEP) under ``budget`` and, for single-part files, its
    canonical bytes; before the kernel lock (``part_shape`` takes it). C13: every STEP is read first, then the caller's
    transaction ends (:meth:`Budget.free`): the shapes load and the file is written with no connection held."""
    steps = {d.key: read_blob(db, d.rev.step_sha)[0] for d in defs if d.rev.step_sha}
    budget.free("loading the shapes")
    for d in defs:
        d.shape = budget.shape(db, d.rev, f"loading {d.name}", steps.get(d.key))
        if canonical:
            d.canonical = steps[d.key]


def _write_one(d: _Def, protocol: str, on_color_loss: str, budget: Budget) -> tuple[bytes, _Written, dict[str, Any], dict[str, Any]]:
    """One single-part file of ``d``: (bytes, what it carries, read-back, geometry check), ``budget`` checked before
    each step after the write. The caller holds the kernel lock."""
    from ..cad import assembly_step as S

    w = _written([d], protocol, single=True)
    _refuse(on_color_loss, protocol, [x for x in w.losses if x["code"] == "face_unmatched"], [])
    p = w.parts[0]
    try:
        data = S.write_part(p.shape, p.name, protocol=protocol, color=p.color, face_colors=p.face_colors, strict=True)
    except S.StepAssemblyError as exc:
        raise AppError(422, exc.code, exc.message, {**exc.details, "model_revision_id": d.key}) from None
    budget.check(f"reading back {d.name}")
    readback = _readback(data, w, protocol)
    budget.check(f"the geometry check of {d.name}")
    assert d.canonical is not None
    return data, w, readback, _geometry(d.canonical, data)


def _file(name: str, data: bytes, written: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    from ..cad.step_protocol import protocol_of

    return {"name": name, "sha256": _sha(data), "protocol": protocol_of(data), "file_schema": _schemas(data),
            "colors": len(written), **extra}


# ─── storage ──────────────────────────────────────────────────────────────────────────────────────────────────────


def _key(**parts: Any) -> str:
    """The cache key of a derived export: what it is made of plus every writer identity, the CAD kernel version
    included."""
    from ..cad.race_build import KERNEL_VERSION
    from .assemblies import _canon

    return _canon({**parts, "writer": C.WRITER_VERSION, "map": C.MAP_VERSION, "profile": C.PROFILE_VERSION,
                   "kernel": KERNEL_VERSION})


def _hit(db: Session, key: str) -> DerivedExport | None:
    return db.scalar(select(DerivedExport).where(DerivedExport.cache_key == key))


def _store(db: Session, user_id: uuid.UUID | None, *, project_id: uuid.UUID, subject_kind: str, subject_id: uuid.UUID,
           layer: AppearanceRevision | None, kind: str, protocol: str, key: str, data: bytes, content_type: str,
           manifest: dict[str, Any]) -> DerivedExport:
    sha = save_blob(db, data, content_type)
    row = DerivedExport(project_id=project_id, subject_kind=subject_kind, subject_id=subject_id,
                        appearance_revision_id=layer.id if layer is not None else None, kind=kind, protocol=protocol,
                        cache_key=key, blob_sha=sha, manifest=manifest, created_by=user_id)
    try:
        with db.begin_nested():
            db.add(row)
    except IntegrityError:  # the same request was stored first by another session: its row is this export
        found = _hit(db, key)
        assert found is not None
        return found
    audit(db, action="export.derived", subject_type=subject_kind, subject_id=subject_id, user_id=user_id, project_id=project_id,
          data={"export_id": str(row.id), "kind": kind, "protocol": protocol, "blob_sha": sha,
                "appearance_revision_id": str(layer.id) if layer is not None else None})
    return row


def _manifest(*, kind: str, protocol: str, on_color_loss: str, geometry: dict[str, Any], appearance: dict[str, Any] | None,
              path: str | None, written: list[dict[str, Any]], losses: list[dict[str, Any]], readback: dict[str, Any],
              geometry_check: dict[str, Any], files: list[dict[str, Any]], filename: str, **extra: Any) -> dict[str, Any]:
    """``partroute.export_manifest/1`` (design §5)."""
    actual = {f["protocol"] for f in files}
    return {"schema": MANIFEST_SCHEMA, "kind": kind, "filename": filename, "requested_protocol": protocol,
            "actual_protocol": actual.pop() if len(actual) == 1 else None,
            "file_schema": files[0]["file_schema"] if files else [], "geometry": geometry, "appearance": appearance, **extra,
            "profile_version": C.PROFILE_VERSION, "writer_version": C.WRITER_VERSION, "map_version": C.MAP_VERSION,
            "rule_version": roles.RULE_VERSION, "units": "mm", "scope": {"path": path, "color_scope": "definition"},
            "on_color_loss": on_color_loss, "color": {"written": written, "losses": losses}, "readback": readback,
            "geometry_check": geometry_check, "external_receivers": "not_executed", "files": files}


def export_out(row: DerivedExport, cached: bool) -> dict[str, Any]:
    """The API answer: ``{export_id, blob_sha, filename, manifest, cached}`` (download: ``GET /blobs/{sha}?filename=``)."""
    return {"export_id": str(row.id), "blob_sha": row.blob_sha, "filename": row.manifest.get("filename"), "manifest": row.manifest,
            "cached": cached}


def _check_request(protocol: str, on_color_loss: str, kind: str = "step") -> None:
    """A derived file is new appearance work: 409 ``feature_disabled`` while it is rolled back (the caller has checked
    the permission first)."""
    features.require_enabled("appearance")
    if protocol not in PROTOCOLS:
        raise AppError(422, "step_protocol_unsupported", f"protocol must be one of {', '.join(PROTOCOLS)}")
    if on_color_loss not in LOSS_POLICIES:
        raise AppError(422, "validation_error", "on_color_loss is reject or allow")
    if kind not in KINDS:
        raise AppError(422, "validation_error", "kind is step or parts_zip")


def _within_limits(defs: list[_Def]) -> None:
    """422 ``export_too_large`` when the scope exceeds the module limits, before anything is loaded. A part revision's
    faces are its build's count (``metrics.faces``; its face map's length for a build without one)."""
    uses = [max(1, len(d.occurrences)) for d in defs]  # a part revision's own file: one use
    counts = {"definitions": len(defs), "occurrences": sum(uses),
              "faces": sum(n * int((d.rev.metrics or {}).get("faces") or len(d.face_map)) for d, n in zip(defs, uses))}
    limits = {"definitions": MAX_EXPORT_DEFINITIONS, "occurrences": MAX_EXPORT_OCCURRENCES, "faces": MAX_EXPORT_FACES}
    if any(counts[k] > limits[k] for k in counts):
        raise AppError(422, "export_too_large", "this export is larger than one derived file may be; export a sub-tree "
                       "(path) at a time, or download the canonical color-less STEP / parts.zip", {"counts": counts, "limits": limits})


# ─── part revision (R01) ──────────────────────────────────────────────────────────────────────────────────────────


def part_export(db: Session, user_id: uuid.UUID | None, rev: ModelRevision, *, protocol: str, colored: bool,
                layer: AppearanceRevision | None, on_color_loss: str = "reject",
                budget: Budget | None = None) -> tuple[DerivedExport, bool]:
    """The derived STEP of one part revision with the colors of ``layer`` (a version of this revision; nothing when
    ``colored`` is False). Returns the export row and whether it was cached. ``budget``: a delivery's (its deadline and
    its step's stop check); else a new one."""
    _check_request(protocol, on_color_loss)
    part = db.get(Part, rev.part_id)
    assert part is not None
    if not rev.step_sha:
        raise AppError(422, "definition_without_step", f"part revision R{rev.rev_no} has no STEP (mesh reference)",
                       {"model_revision_id": str(rev.id)})
    d = _Def(str(rev.id), rev, part.name)
    _within_limits([d])
    layer = layer if colored else None
    filename = f"{_stem(part.number)}_R{rev.rev_no}_{protocol}.step"
    key = _key(subject=[A.PART, str(rev.id)], fingerprint=rev.step_sha, appearance=str(layer.id) if layer else None,
               kind="step", protocol=protocol, path=None, on_color_loss=on_color_loss, names=[part.name, filename])
    if (hit := _hit(db, key)) is not None:
        return hit, True
    budget = budget or Budget()
    geom = A.part_geometry(db, rev)
    items = A.items_of(layer, geom)
    _resolve([d], {d.key: [R.Layer("part", items)]}, per_definition=True)
    unbound = [_unbound(a, "part") for a in items if a.binding.state != "resolved"]
    _refuse(on_color_loss, protocol, unbound, [])
    _load(db, [d], budget, canonical=True)
    with budget.kernel("writing the file"):
        data, w, readback, check = _write_one(d, protocol, on_color_loss, budget)
    manifest = _manifest(kind="step", protocol=protocol, on_color_loss=on_color_loss,
                         geometry={"kind": A.PART, "id": str(rev.id), "fingerprint": geom.fingerprint}, appearance=brief(layer),
                         path=None, written=w.written, losses=unbound + w.losses, readback=readback, geometry_check=check,
                         files=[_file(filename, data, w.written, geometry_check=check["status"])], filename=filename)
    row = _store(db, user_id, project_id=geom.project_id, subject_kind=A.PART, subject_id=rev.id, layer=layer, kind="step",
                 protocol=protocol, key=key, data=data, content_type="model/step", manifest=manifest)
    return row, False


# ─── assembly revision (R02–R04) ──────────────────────────────────────────────────────────────────────────────────


def _scope(tree: Any, rev: AssemblyRevision, path: str) -> tuple[AssemblyRevision | None, ModelRevision | None]:
    """What ``path`` names in the revision's exported (non-suppressed) structure: a sub-assembly instance (its
    revision) or a leaf (its part revision). 404 for any other path."""
    if not C.PATH_RE.match(path):
        raise AppError(422, "validation_error", f"not an occurrence path: {path!r}")
    rid = str(rev.id)
    segments = path.split("/")
    for i, seg in enumerate(segments):
        comp = next((c for c in tree.children(rid) if c.instance_id == seg and not c.suppressed), None)
        if comp is None or (comp.kind == "part" and i < len(segments) - 1):
            raise not_found("occurrence")
        if comp.kind == "part":
            return None, tree.part_revision(str(comp.model_revision_id))
        rid = str(comp.child_revision_id)
    return tree.revision(rid), None


def _unique_names(db: Session, defs: list[_Def]) -> None:
    """Product names a reader can tell apart (the read-back finds parts by name): definitions of different parts that
    share a name get their part number added (two revisions of one part already differ by ``R<n>``)."""
    counts: dict[str, int] = {}
    for d in defs:
        counts[d.name] = counts.get(d.name, 0) + 1
    for d in defs:
        if counts[d.name] > 1:
            part = db.get(Part, d.rev.part_id)
            d.name = f"{d.name} ({part.number if part else d.key[:8]})"
    if len({d.name for d in defs}) != len(defs):
        for d in defs:
            d.name = f"{d.name} [{d.key[:8]}]"


def _zip(defs: list[_Def], numbers: dict[str, str], protocol: str, on_color_loss: str, budget: Budget
         ) -> tuple[list[tuple[str, bytes]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """The single-part files of a parts zip (one per definition, its own colors): entries, file records, written colors,
    losses and the read-back summary. Each part holds the kernel lock while it is written and checked."""
    entries, files, written, losses, checked, worst = [], [], [], [], 0, 0.0
    for d in defs:
        with budget.kernel(f"writing {d.name}"):
            data, w, readback, check = _write_one(d, protocol, on_color_loss, budget)
        name = f"parts/{_stem(numbers[d.key])}_R{d.rev.rev_no}.step"
        entries.append((name, data))
        files.append(_file(name, data, w.written, definition=d.key, part_id=str(d.rev.part_id), rev_no=d.rev.rev_no,
                           color_scope="definition", readback=readback["status"], geometry_check=check["status"]))
        written += [{**x, "file": name} for x in w.written]
        losses += [{**x, "file": name} for x in w.losses]
        checked += readback["checked"]
        worst = max(worst, readback["max_channel_error"])
    readback = {"status": "passed", "checked": checked, "max_channel_error": worst, "receiver": RECEIVER, "files": len(files),
                **({"expected": "no_colors"} if protocol == "AP203" else {})}
    return entries, files, written, losses, readback


def _zip_bytes(entries: list[tuple[str, bytes]], manifest: dict[str, Any]) -> bytes:
    """Deterministic zip (fixed dates, entry order) of the part files and ``manifest.json``."""
    buf = io.BytesIO()
    body = json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in [*entries, ("manifest.json", body)]:
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


def assembly_export(db: Session, user_id: uuid.UUID | None, rev: AssemblyRevision, *, kind: str, protocol: str, colored: bool,
                    layer: AppearanceRevision | None, on_color_loss: str = "reject", path: str | None = None,
                    pins: Pins | None = None, budget: Budget | None = None) -> tuple[DerivedExport, bool]:
    """The derived STEP (``kind`` step: the whole revision, or the sub-tree at ``path`` — a sub-assembly instance with
    the structure and transforms below it, or one leaf as a single-part file) or parts zip (one STEP per definition) of
    an assembly revision. Colors: the assembly layer ``layer`` (a version of this revision) above each part's current
    layer (read through ``pins``); none when ``colored`` is False. Returns the row and whether it was cached.
    ``budget``: a delivery's (its deadline and its step's stop check); else a new one."""
    from ..cad import assembly_step as S
    from . import assemblies as asm_svc

    _check_request(protocol, on_color_loss, kind)
    if path is not None and kind != "step":
        raise AppError(422, "export_path_not_supported", "a parts zip holds every definition; path selects a sub-tree of a STEP")
    asm = db.get(Assembly, rev.assembly_id)
    assert asm is not None
    pins = pins or Pins(db)
    layer = layer if colored else None
    tree = asm_svc.Tree(db, rev.id)
    tree.stats()  # size budget
    sub, leaf = _scope(tree, rev, path) if path is not None else (rev, None)
    asms: list[Any] = []
    root = ""
    if leaf is not None:
        part = tree.part(leaf.part_id)
        defs = [_Def(str(leaf.id), leaf, part.name if part else str(leaf.id), [path])]  # type: ignore[list-item]
        labels: Any = [defs[0].key, defs[0].name]
    else:
        assert sub is not None
        parts, asms, root, revs = asm_svc._write_structure(db, sub, shapes=False)
        prefix = f"{path}/" if path else ""
        occ: dict[str, list[str]] = {}
        for lf in (tree if sub.id == rev.id else asm_svc.Tree(db, sub.id)).leaves():
            occ.setdefault(lf.part_key, []).append(prefix + "/".join(lf.path))
        defs = [_Def(p.key, revs[p.key], p.name, occ.get(p.key, [])) for p in parts]
        _unique_names(db, defs)
        for p, d in zip(parts, defs):
            p.name = d.name
        labels = asm_svc._structure_key(parts, asms, root)
    _within_limits(defs)
    numbers = {d.key: getattr(db.get(Part, d.rev.part_id), "number", d.key) for d in defs} if kind == "parts_zip" else {}
    part_rows = pins.parts([d.rev.id for d in defs]) if colored else {}
    stem = f"{_stem(asm.number)}_A{rev.rev_no}" + (f"_{path.rsplit('/', 1)[-1]}" if path else "")
    filename = f"{stem}_parts_{protocol}.zip" if kind == "parts_zip" else f"{stem}_{protocol}.step"
    identity = None if not colored else {"assembly": str(layer.id) if layer else None,
                                         "parts": sorted((str(i), str(r.id)) for i, r in part_rows.items() if r is not None)}
    key = _key(subject=[A.ASSEMBLY, str(rev.id)], fingerprint=rev.content_sha256, appearance=identity, kind=kind,
               protocol=protocol, path=path, on_color_loss=on_color_loss, names=[labels, numbers, filename])
    if (hit := _hit(db, key)) is not None:
        return hit, True

    budget = budget or Budget()
    geom = A.assembly_geometry(db, rev)
    asm_items = A.items_of(layer, geom)
    layers = {d.key: [R.Layer("part", C.load(r.assignments) if (r := part_rows.get(d.rev.id)) else []),
                      R.Layer("assembly", asm_items)] for d in defs}
    lost = _resolve(defs, layers, per_definition=kind == "parts_zip")
    in_file, leaves = {d.rev.part_id for d in defs}, [p for d in defs for p in d.occurrences]
    unbound = [_unbound(a, "part", d.key) for d in defs for a in layers[d.key][0].assignments if a.binding.state != "resolved"]
    unbound += [_unbound(a, "assembly") for a in asm_items if a.binding.state != "resolved" and _required(a, in_file, leaves)]
    _refuse(on_color_loss, protocol, unbound, lost)
    _load(db, defs, budget, canonical=kind == "parts_zip" or leaf is not None)
    common: dict[str, Any] = {
        "kind": kind, "protocol": protocol, "on_color_loss": on_color_loss, "path": path, "filename": filename,
        "geometry": {"kind": A.ASSEMBLY, "id": str(rev.id), "fingerprint": geom.fingerprint}, "appearance": brief(layer),
        "structure": {"definitions": len(defs), "occurrences": sum(len(d.occurrences) for d in defs)},
        **({"part_appearances": [{"revision_id": str(i), **(brief(r) or {})} for i, r in part_rows.items() if r is not None]}
           if colored else {})}
    if kind == "parts_zip":  # each part takes the kernel lock on its own (_zip)
        entries, files, written, losses, readback = _zip(defs, numbers, protocol, on_color_loss, budget)
        manifest = _manifest(**common, written=written, losses=unbound + lost + losses, readback=readback,
                             geometry_check={"status": "passed", "files": len(files)}, files=files)
        data = _zip_bytes(entries, manifest)
    else:
        with budget.kernel("writing the file"):
            if leaf is not None:
                data, w, readback, check = _write_one(defs[0], protocol, on_color_loss, budget)
            else:
                w = _written(defs, protocol, single=False)
                _refuse(on_color_loss, protocol, [x for x in w.losses if x["code"] == "face_unmatched"], [])
                try:
                    data = S.write_assembly(w.parts, asms, root, protocol=protocol, strict=True)
                except S.StepAssemblyError as exc:
                    raise AppError(422, exc.code, exc.message, {**exc.details, "assembly_revision_id": str(rev.id)}) from None
                budget.check("reading the file back")
                readback = _readback(data, w, protocol)
                check = {"status": "not_executed", "reason": "an assembly file: each definition is the solid of its part "
                                                             "revision's canonical STEP; single-part files are checked"}
        manifest = _manifest(**common, written=w.written, losses=unbound + lost + w.losses, readback=readback,
                             geometry_check=check, files=[_file(filename, data, w.written, geometry_check=check["status"])])
    row = _store(db, user_id, project_id=asm.project_id, subject_kind=A.ASSEMBLY, subject_id=rev.id, layer=layer, kind=kind,
                 protocol=protocol, key=key, data=data, content_type="application/zip" if kind == "parts_zip" else "model/step",
                 manifest=manifest)
    return row, False


# ─── deliveries (R05) ─────────────────────────────────────────────────────────────────────────────────────────────


class DeliveryColors:
    """The colors of one delivery. With AP214 every assembly / sub-assembly / part STEP is the derived export of its
    subject with that subject's appearance as the delivery first reads it (:class:`Pins`: read once for the whole
    delivery), under the delivery's ``on_color_loss``. A file that does not carry every color its appearance requires is
    never counted as delivered complete: when the colored export is refused (``reject``) or fails, the color-less file
    is delivered; with ``allow`` the file with its declared losses. Either way it is listed under ``unmet``, its file
    source says ``color_unmet`` and ``lack`` (the delivery's missing list) records item ``color_unmet`` — the delivery
    is partial, like a ``protocol_unmet`` file. With AP203 the files do not change: each subject whose file would carry
    colors (:meth:`_colors`) is listed under ``colors_omitted_ap203``.

    While the appearance capability is rolled back no derived file is made: each AP214 file is the color-less one, and
    one that would carry colors (:meth:`_colors`) is ``color_unmet`` (reason ``feature_disabled``).

    One :class:`Budget` bounds every colored export of the delivery (one deadline for all its files). Its stop check
    ``should_stop`` is the workflow step's the delivery runs in (its ``retry.current_limits()``'s
    :meth:`app.ai.retry.CallLimits.interrupt_reason`; None outside one), read before each file (:meth:`halt`) and
    before each step of an export. Cancelled or lease lost raises :class:`ExportStopped` through the delivery; such a
    stop does not go away, so the delivery's last :meth:`halt`, before it is recorded, raises it whatever caught it on
    the way: nothing is recorded and earlier deliveries and exports stay. Out of time (the delivery's budget or the
    step's) makes each file whose colored export is not made yet (and not cached) ``color_unmet``
    (``export_timeout``). :meth:`manifest` is the delivery manifest's ``appearance`` block."""

    def __init__(self, db: Session, user_id: uuid.UUID | None, protocol: str, on_color_loss: str,
                 lack: Callable[..., None], should_stop: Callable[[], Any] | None = None,
                 release: Callable[[], bool] | None = None):
        self.db, self.user_id, self.protocol, self.on_color_loss, self.lack = db, user_id, protocol, on_color_loss, lack
        self.budget = Budget(should_stop, release)
        self.pins = Pins(db)
        self.files: list[dict[str, Any]] = []
        self.omitted: list[dict[str, Any]] = []
        self.unmet: list[dict[str, Any]] = []

    def halt(self, stage: str) -> None:
        """:class:`ExportStopped` once the delivery's step is cancelled or lost its lease."""
        _halt(self.budget.should_stop, stage)

    def assembly(self, rev: AssemblyRevision, path: str, item: str) -> tuple[bytes | None, dict[str, Any]]:
        """``(bytes, source fields)`` of the STEP delivered at ``path`` as ``item``; bytes None: deliver the color-less
        file."""
        layer = self.pins.latest(A.ASSEMBLY, rev.id)
        return self._file(path, item, A.ASSEMBLY, rev.id, layer, lambda: assembly_export(
            self.db, self.user_id, rev, kind="step", protocol="AP214", colored=True, layer=layer,
            on_color_loss=self.on_color_loss, pins=self.pins, budget=self.budget))

    def part(self, rev: ModelRevision, path: str, item: str) -> tuple[bytes | None, dict[str, Any]]:
        layer = self.pins.latest(A.PART, rev.id)
        return self._file(path, item, A.PART, rev.id, layer, lambda: part_export(
            self.db, self.user_id, rev, protocol="AP214", colored=True, layer=layer, on_color_loss=self.on_color_loss,
            budget=self.budget))

    def _file(self, path: str, item: str, kind: str, subject_id: uuid.UUID, layer: AppearanceRevision | None,
              make: Callable[[], tuple[DerivedExport, bool]]) -> tuple[bytes | None, dict[str, Any]]:
        subject = {"kind": kind, "id": str(subject_id)}
        self.halt(path)
        if self.protocol != "AP214":
            if colors := self._colors(kind, subject_id, layer):
                self.omitted.append({"path": path, "subject": subject, "appearance": brief(layer), "assignments": colors})
            return None, {}
        if not features.enabled("appearance"):
            return None, self._unmet(path, item, subject, "feature_disabled", "colored exports are turned off on this "
                                     "deployment; the color-less file is delivered") if self._colors(kind, subject_id, layer) else {}
        try:  # an export writes only when it stores its file (``_store``, its own savepoint): a failure leaves nothing
            row, _ = make()
        except ExportStopped:
            raise
        except AppError as exc:
            return None, self._unmet(path, item, subject, exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001 - an OCCT failure loses this file's colors, not the delivery
            log.warning("colored export of %s for a delivery failed", path, exc_info=True)
            return None, self._unmet(path, item, subject, "colored_export_failed", f"{type(exc).__name__}: {exc}"[:300])
        self.files.append({"path": path, "subject": subject, "export_id": str(row.id), "sha256": row.blob_sha,
                           "manifest": row.manifest})
        fields = {"derived_export_id": str(row.id), "appearance": row.manifest.get("appearance")}
        if lost := [x for x in row.manifest["color"]["losses"] if x["code"] not in DECLARED_ONLY]:
            fields |= self._unmet(path, item, subject, "colors_lost", f"{len(lost)} color(s) of its appearance are not in "
                                  "the file (exported with on_color_loss=allow; see its manifest)", losses=len(lost))
        return read_blob(self.db, row.blob_sha)[0], fields

    def _colors(self, kind: str, subject_id: uuid.UUID, layer: AppearanceRevision | None) -> int:
        """How many assignments the subject's colored file would be painted from: its own layer's and, for an assembly,
        the current part layer's of each part definition it writes (the versions its export reads through :class:`Pins`).
        An assembly whose parts are colored has colors even without a layer of its own."""
        own = len(layer.assignments) if layer is not None else 0
        if kind != A.ASSEMBLY:
            return own
        from .assemblies import Tree

        parts = sorted({uuid.UUID(leaf.part_key) for leaf in Tree(self.db, subject_id).leaves()})
        return own + sum(len(r.assignments) for r in self.pins.parts(parts).values() if r is not None)

    def _unmet(self, path: str, item: str, subject: dict[str, Any], reason: str, message: str, **extra: Any) -> dict[str, Any]:
        self.unmet.append({"path": path, "subject": subject, "code": reason, "message": message, **extra})
        self.lack(item, "color_unmet", f"{path}: not every color of its appearance is written ({message})", path=path,
                  subject=subject, reason=reason)
        return {"color_unmet": reason}

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"step_protocol": self.protocol, "frozen_at": "delivery", "external_receivers": "not_executed",
                               "subjects": [{"kind": k, "id": str(i), "appearance": brief(r)} for (k, i), r in self.pins.rows.items()]}
        if self.protocol == "AP214":
            out.update(on_color_loss=self.on_color_loss, files=self.files, unmet=self.unmet,
                       losses=[{**x, "file": f["path"]} for f in self.files for x in f["manifest"]["color"]["losses"]])
        else:
            out["colors_omitted_ap203"] = self.omitted
        return out
