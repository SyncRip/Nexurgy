"""Appearance of part and assembly revisions and their derived STEP exports (task 10-27-automatic-coloring design §5).

View permission reads, design permission writes. A write names the version it was made from (``expected_seq``, 0 for
none; 409 ``appearance_conflict`` otherwise) and returns the new view; a write that changes nothing stores no version
and returns the view as it is. GET never writes.

``POST .../exports`` (design permission) creates or reuses a derived file (:mod:`app.services.appearance_exports`):
201 ``{export_id, blob_sha, filename, manifest, cached}``, downloaded with ``GET /blobs/{sha}?filename=``. The old
``GET .../step`` / ``parts.zip`` downloads stay the canonical color-less originals.

While the appearance capability is rolled back (feature ``appearance`` off) both POSTs are 409 ``feature_disabled``
after the permission check; the GETs, the derived files already stored and the originals stay readable."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..appearance.contract import Scope
from ..db import get_db, releaser
from ..errors import not_found
from ..models import ModelRevision, User
from ..security import current_user
from ..services import appearance as svc
from ..services import appearance_exports as exports
from ..services import feature_flags as features
from .assemblies import load_revision
from .parts import load_part

router = APIRouter(tags=["appearance"])


class TargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Scope
    part_id: uuid.UUID | None = None  # a part revision's definition targets default to its own part
    path: str | None = Field(default=None, max_length=500)
    region: str | None = Field(default=None, max_length=200)


class AssignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: TargetIn
    srgb: str = Field(max_length=32)  # #RRGGBB (checked by the service: 422 invalid_color)
    alpha: float | None = None


class AppearanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_seq: int = Field(ge=0)
    op: Literal["assign", "auto", "clear_auto", "restore"]
    mode: Literal["merge", "replace"] | None = None
    assignments: list[AssignmentIn] = Field(default_factory=list, max_length=500)
    restore_id: uuid.UUID | None = None
    note: str | None = Field(default=None, max_length=2000)


class ExportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal["AP203", "AP214"]
    appearance: str = Field(default="current", max_length=64)  # "current" | "none" | an appearance id of this revision
    # AP203 is geometry only by contract: its colors are listed as omitted whatever this says
    on_color_loss: Literal["reject", "allow"] = "reject"


class AssemblyExportIn(ExportIn):
    kind: Literal["step", "parts_zip"] = "step"
    path: str | None = Field(default=None, max_length=500)  # a sub-tree of a STEP: instance ids from the root, "/"-joined


def _part_rev(db: Session, user: User, revision_id: uuid.UUID, action: str) -> ModelRevision:
    rev = db.get(ModelRevision, revision_id)
    if rev is None:
        raise not_found("revision")
    load_part(db, user, rev.part_id, action)
    return rev


def _part(db: Session, user: User, revision_id: uuid.UUID, action: str) -> svc.Geometry:
    return svc.part_geometry(db, _part_rev(db, user, revision_id, action))


def _assembly(db: Session, user: User, revision_id: uuid.UUID, action: str) -> svc.Geometry:
    rev, _ = load_revision(db, user, revision_id, action)
    return svc.assembly_geometry(db, rev)


def _write(db: Session, user: User, geom: svc.Geometry, body: AppearanceIn) -> dict:
    features.require_enabled("appearance")  # after the design-permission check that loaded ``geom``
    svc.apply(db, user.id, geom, op=body.op, expected_seq=body.expected_seq, mode=body.mode,
              assignments=[a.model_dump(mode="json") for a in body.assignments], restore_id=body.restore_id,
              note=body.note)
    db.commit()
    return svc.view(db, geom)


@router.get("/revisions/{revision_id}/appearance")
def get_part_appearance(revision_id: uuid.UUID, appearance_id: uuid.UUID | None = None, user: User = Depends(current_user),
                        db: Session = Depends(get_db)) -> dict:
    return svc.view(db, _part(db, user, revision_id, "view"), appearance_id=appearance_id)


@router.post("/revisions/{revision_id}/appearance", status_code=201)
def post_part_appearance(revision_id: uuid.UUID, body: AppearanceIn, user: User = Depends(current_user),
                         db: Session = Depends(get_db)) -> dict:
    return _write(db, user, _part(db, user, revision_id, "design"), body)


@router.get("/assembly-revisions/{revision_id}/appearance")
def get_assembly_appearance(revision_id: uuid.UUID, appearance_id: uuid.UUID | None = None,
                            user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return svc.view(db, _assembly(db, user, revision_id, "view"), appearance_id=appearance_id)


@router.post("/assembly-revisions/{revision_id}/appearance", status_code=201)
def post_assembly_appearance(revision_id: uuid.UUID, body: AppearanceIn, user: User = Depends(current_user),
                             db: Session = Depends(get_db)) -> dict:
    return _write(db, user, _assembly(db, user, revision_id, "design"), body)


@router.post("/revisions/{revision_id}/exports", status_code=201)
def post_part_export(revision_id: uuid.UUID, body: ExportIn, user: User = Depends(current_user),
                     db: Session = Depends(get_db)) -> dict:
    rev = _part_rev(db, user, revision_id, "design")
    colored, layer = exports.choose(db, svc.PART, rev.id, body.appearance)
    row, cached = exports.part_export(db, user.id, rev, protocol=body.protocol, colored=colored, layer=layer,
                                      on_color_loss=body.on_color_loss, budget=exports.Budget(release=releaser(db)))  # C13
    db.commit()
    return exports.export_out(row, cached)


@router.post("/assembly-revisions/{revision_id}/exports", status_code=201)
def post_assembly_export(revision_id: uuid.UUID, body: AssemblyExportIn, user: User = Depends(current_user),
                         db: Session = Depends(get_db)) -> dict:
    rev, _ = load_revision(db, user, revision_id, "design")
    colored, layer = exports.choose(db, svc.ASSEMBLY, rev.id, body.appearance)
    row, cached = exports.assembly_export(db, user.id, rev, kind=body.kind, protocol=body.protocol, colored=colored, layer=layer,
                                          on_color_loss=body.on_color_loss, path=body.path,
                                          budget=exports.Budget(release=releaser(db)))  # C13: nothing held while it writes
    db.commit()
    return exports.export_out(row, cached)
