"""The project's automatic-coloring setting (DEC11) and the snapshot every root request freezes of it (DEC02).

``projects.auto_color`` is NULL until someone sets it: new roots then resolve the profile default (on) and record
``resolved_from="profile_default"``; an explicit value records ``resolved_from="project"``. The snapshot is frozen once
per root (AI workspace request, workflow run) and inherited by its children, wakes and retries; a rerun is a new root.
A request or run without a snapshot predates the setting (legacy): it never infers colors and nothing backfills it.
Reading a project or an old run never writes.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from ..appearance.contract import PROFILE_VERSION
from ..models import Project
from . import feature_flags as features

#: What ``ac-core/1`` does for a project that never chose.
PROFILE_DEFAULT = True


def effective(project: Project) -> tuple[bool, str]:
    """(on, resolved_from) of the project's current setting."""
    if project.auto_color is None:
        return PROFILE_DEFAULT, "profile_default"
    return bool(project.auto_color), "project"


def setting_out(project: Project) -> dict[str, Any]:
    return {"auto_color": project.auto_color, "auto_color_effective": effective(project)[0]}


def freeze_snapshot(db: Session, project_id: uuid.UUID | None) -> dict[str, Any] | None:
    """The snapshot a new root stores (None without a project: there is nothing to color)."""
    project = db.get(Project, project_id) if project_id else None  # the row the request's policy resolution read
    if project is None:
        return None
    on, source = effective(project)
    return {"v": 1, "auto_color": on, "resolved_from": source, "project_version": project.version,
            "profile_version": PROFILE_VERSION}


def freeze_run(db: Session, run: Any) -> None:
    """Freeze the snapshot into a new root run's inputs (its nodes, agent tools, retries and wakes read it there)."""
    if (snapshot := freeze_snapshot(db, run.project_id)) is not None:
        run.inputs = {**(run.inputs or {}), "appearance_snapshot": snapshot}


def run_snapshot(run: Any) -> dict[str, Any] | None:
    """A run's frozen snapshot, or None for a run from before it (legacy) or none at all."""
    snapshot = (getattr(run, "inputs", None) or {}).get("appearance_snapshot")
    return snapshot if isinstance(snapshot, dict) and snapshot.get("v") == 1 else None


def snapshot_allows_auto(snapshot: Any) -> bool:
    """Whether a frozen snapshot lets this chain color new geometry automatically; a legacy chain (no snapshot) never,
    nor any chain while the deployment's appearance capability is rolled back (feature ``appearance`` off): runs frozen
    before the rollback stop coloring too, and continue once it is back on."""
    return (features.enabled("appearance") and isinstance(snapshot, dict) and snapshot.get("v") == 1
            and snapshot.get("auto_color") is True)
