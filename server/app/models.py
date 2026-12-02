"""ORM models. Table design: .trellis/tasks/archive/2026-10/10-02-v04-platform/design.md §4.

Enumerations are stored as text with CHECK constraints so that adding a value
is a one-line migration. Every id is a UUID; times are timestamptz.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

ROLES = ("owner", "designer", "process", "quoter", "viewer")
PART_STATUSES = ("draft", "in_design", "in_review", "released", "archived")
FILE_KINDS = ("model_step", "model_mesh", "drawing_pdf", "drawing_image", "drawing_dxf", "document", "other")
# recheck (BHD1 C30): an assembly definition's kept candidate saved after a passing recheck (its stored STEP)
REVISION_SOURCES = ("manual", "ai", "import", "copy", "recheck")
APPROVAL_STAGES = ("design", "process", "quote")
APPROVAL_SUBJECTS = ("model_revision", "drawing", "process_plan", "quote", "intake")
RUN_STATUSES = ("queued", "running", "waiting", "succeeded", "partial", "failed", "cancelled")
NODE_STATUSES = ("pending", "ready", "running", "waiting_human", "succeeded", "failed", "cancelled", "skipped")
PROVIDERS = ("gemini", "openai", "openai_compatible", "gemini_openai_compatible")
PROJECT_LIFECYCLE = ("draft", "active", "on_hold", "completed", "cancelled")
TASK_STATUSES = ("todo", "in_progress", "in_review", "done", "cancelled")
TASK_PRIORITIES = ("low", "normal", "high", "urgent")
ASSET_TYPES = ("part_model", "drawing", "process_plan", "quote", "document", "intake", "process_module",
               "assembly_model", "assembly_drawing", "drawing_document", "engineering_spec", "delivery_manifest")
ASSET_AVAILABILITY = ("building", "ready", "failed")
ASSET_PUBLISH = ("draft", "published", "deprecated")
SUBMISSION_STATUSES = ("pending", "approved", "rejected", "withdrawn")
REQUEST_KINDS = ("engineering", "task_acceptance", "milestone_review")
REQUEST_STATUSES = ("pending", "approved", "rejected", "withdrawn", "superseded")
# P3 / P4 (docs/archive/project-task-asset-design.zh-CN.md §5, §4.1, §6.1)
MEMBER_CAPABILITIES = ("template_manager",)
TEMPLATE_VERSION_STATUSES = ("published", "deprecated")
MILESTONE_STATUSES = ("open", "in_review", "accepted")
REVIEW_STATUSES = ("pending", "approved", "rejected", "withdrawn", "superseded")
# Agent collaboration (.trellis/tasks/archive/2026-10/10-08-agent-collaboration/design.md §2)
AGENT_PURPOSES = ("execute", "review", "planner", "general")
EXECUTION_MODES = ("full_auto", "semi_auto")
ACTOR_KINDS = ("human", "agent")
WORKFLOW_KINDS = ("tool", "collaboration")
PLANNING_SOURCES = ("ai", "manual")
# completed_unverified (W7 Turbo): the node's real outputs are saved and released downstream without any review,
# approval or acceptance (never counted as accepted).
NODE_TASK_PHASES = ("blocked", "ready", "executing", "submitted", "in_review", "rework", "accepted", "failed", "cancelled",
                    "completed_unverified")
AGENT_EXECUTION_ROLES = ("execute", "pre_review", "review", "planner")
AGENT_EXECUTION_STATUSES = ("running", "delivered", "blocked", "failed", "superseded", "cancelled")
# P1 execution layer (.trellis/tasks/10-11-agent-execution-layer/design.md §6): executor kinds, named by role (not framework).
AGENT_RUNTIMES = ("native", "tool_agent", "workspace_agent")
# Timeline event types of one attempt (design §6.4); P3 adds command / file_change / confirmation.
AGENT_EVENT_TYPES = ("system", "model_call", "message", "tool_call", "tool_result", "question", "deliver", "blocked", "verdict", "status",
                     # P3 (a1c0ffee0024): the workspace agent's terminal commands, file changes and confirmations
                     "command", "file_change", "confirmation")
RESOURCE_KINDS = ("input", "candidate", "formal", "failed", "superseded", "evidence")
ARCHIVE_STATUSES = ("none", "pending", "archived", "failed")
COLLECTION_STATUSES = ("active", "deprecated")
INDEX_STATUSES = ("pending", "indexing", "ready", "partial", "failed")
ITEM_INDEX_STATUSES = ("pending", "ready", "failed", "not_applicable")
ITEM_KINDS = ("formal", "history", "candidate", "failed", "evidence")
KNOWLEDGE_USAGES = ("reference", "baseline")
USAGE_CONFIRMATIONS = ("none", "pending", "confirmed", "rejected")
# Unified AI workspace (.trellis/tasks/archive/2026-10/10-08-ai-workspace/design.md §2)
AI_OPERATION_KINDS = ("task_draft", "model_create", "model_modify", "drawing_intake", "ask", "drawing_generate", "drawing_reconstruct",
                      "workflow_edit", "assembly_create", "assembly_modify", "workflow_create", "spec_extract", "drafting_create", "drafting_modify")
AI_OPERATION_STATUSES = ("pending", "running", "waiting_input", "succeeded", "failed", "cancelled")
AI_MESSAGE_ROLES = ("user", "assistant")
# card: a run / workflow the conversation follows (AI work panel, .trellis/tasks/archive/2026-10/10-12-ai-work-panel/design.md §2.4).
AI_MESSAGE_KINDS = ("request", "operation", "answer", "choice", "notice", "card")
# AI native (.trellis/tasks/archive/2026-10/10-15-ai-native-orchestrator/design.md §1.6): what the main agent asks before a write tool —
# nothing (auto), only before creating a task (confirm_task, the default) or before every write (step).
AI_AUTONOMY = ("auto", "confirm_task", "step")
AI_TASK_DRAFT_STATUSES = ("open", "used", "discarded")

# General mechanical engineering (docs/development/mechanical-engineering/w0-contract.zh-CN.md).
# Execution policy is chosen per request and frozen before context building / planning; standard is the default.
EXECUTION_POLICIES = ("standard", "turbo")
# S5: where a run's frozen policy came from (explicit > inherited from the source version > project default > standard).
POLICY_SOURCES = ("explicit", "inherited", "project_default", "default")
# Three separate state dimensions (architecture §2): execution (RUN_STATUSES incl. partial), engineering check, acceptance.
CHECK_STATUSES = ("not_requested", "skipped_turbo", "pending", "passed", "failed", "unknown")
ACCEPTANCE_STATUSES = ("not_requested", "pending", "accepted", "rejected")
REPRESENTATION_LEVELS = ("exact", "nominal", "simplified")
PROCUREMENT_KINDS = ("make", "buy", "standard", "unknown")
FACT_STATUSES = ("asserted", "derived", "assumed", "conflicting", "unknown")
# Explicit target kinds for AI / workflow references (the legacy part routes keep working).
TARGET_KINDS = ("part_revision", "assembly_revision", "drawing_document_version")
# W1 model credentials (architecture §7): where a config's key comes from and the state of one credential version.
CREDENTIAL_SOURCES = ("env", "direct")
CREDENTIAL_STATUSES = ("active", "replaced", "cleared", "revoked")
CONFIG_CREDENTIAL_STATUSES = ("active", "cleared", "revoked", "none")


# Scoring E1 (.trellis/tasks/archive/2026-11/11-18-scoring-call-identity-and-outcomes/design.md §3): the identity of every AI call and the
# enumerations of the request-outcome tables. Migrations copy these value lists as literals.
MODEL_SLOTS = ("assistant", "modeling", "intake", "planning")  # the four frozen purposes, == services.ai.CORE_PURPOSES
CALL_SCOPES = ("live", "evaluation", "review", "fixed_case", "reviewer_test")
AI_ROLES = ("main_agent", "ask", "part_modeling", "drawing_modeling", "race_decision", "drawing_capability_review",
            "drawing_source_plan", "drawing_source_patch", "drawing_source_review", "assembly_placement",
            "assembly_placement_review", "assembly_edit", "drafting", "drafting_edit", "drawing_config", "drawing_intake",
            "drawing_recognition", "design_planner", "engineering_design", "spec_extract", "spec_skeleton",
            "spec_resolve", "spec_answer", "spec_structure_review", "spec_alias", "workflow_edit", "material_reader",
            "collab_planner", "collab_executor", "collab_reviewer", "prompt_enhancer", "task_draft", "peer_reviewer")
AI_REQUEST_KINDS = AI_OPERATION_KINDS + ("main_agent_turn", "workflow_run", "spec_version", "recognition_run",
                                         "drafting_document", "collaboration_execution", "collaboration_planning",
                                         "prompt_enhancement")
# Request outcomes (scoring E1, design §3.2): one row per request end, never updated; later events are appended.
OUTCOME_SOURCES = ("ai_operations", "workflow_runs", "engineering_spec_versions", "drawing_recognition_runs",
                   "drawing_document_versions", "agent_executions", "ai_enhancements", "ai_calls")
OUTCOME_STATUSES = ("succeeded", "failed", "cancelled", "partial", "needs_input", "interrupted")
OUTCOME_CLASSES = ("ok", "model_failure", "provider_failure", "system_failure", "stopped_by_user", "budget_stop",
                   "needs_clarification", "not_run")
OUTCOME_CHECK_STATUSES = ("passed", "passed_limited", "failed", "unknown", "not_applicable", "skipped_turbo")
SERVED_RANKS = ("first", "fallback", "final")
OUTCOME_EVENT_KINDS = ("undo", "retry", "applied", "rejected", "accepted", "confirmed", "corrected", "restored")

# Evaluation settings and queue (scoring E2, design section 3): the ten task kinds, the settings mode, the job kinds and
# states. Migrations a1c0ffee0050 / a1c0ffee0051 copy these value lists as literals; app/evaluation/kinds.py mirrors
# EVAL_KINDS.
EVAL_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "collab_review", "main_agent",
              "design_planning", "spec_extraction", "other")
EVAL_MODES = ("with_evaluations", "primary_and_fallback")
EVAL_JOB_KINDS = ("redo", "review", "fixed_case", "reviewer_test")
EVAL_JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled", "not_run")
# inputs_unavailable, over_budget: E4's redo (migration a1c0ffee0053 rebuilds ck_eval_jobs_not_run_reason).
EVAL_NOT_RUN_REASONS = ("max_wait", "yielded", "settings_off", "model_removed", "model_unavailable", "uncommitted_base",
                        "test_jobs_disabled", "inputs_unavailable", "over_budget")
EVAL_WORKER_ROLES = ("dedicated", "fallback")
# Live evaluation (scoring E4, task 11-18-scoring-live-redo-and-marks, design section 3): subjects, results, details,
# score events, score exports and the index of benchmark runs. Migration a1c0ffee0053 copies these value lists as
# literals; tests/test_eval_live_migration.py pins them, the event, mark and verdict lists to evaluation/live_scores.py
# and the result statuses, arms and purposes to evaluation/benchmark_files.py.
EVAL_CAPTURE_NOTES = ("design_bound", "inputs_too_large", "uncommitted_base")
EVAL_RESULT_ORIGINS = ("served", "extra")
EVAL_RESULT_STATUSES = ("succeeded", "failed", "asked")
EVAL_DETAIL_KINDS = ("inputs", "check_report", "review_text", "mark_comment", "packet")
SCORE_EVENT_TYPES = ("outcome", "check", "mark", "review", "reset")
SCORE_MARK_VALUES = ("acceptable", "not_acceptable", "cannot_tell", "skipped")
SCORE_VERDICTS = ("pass", "fail", "unknown", "invalid")
EVAL_EXPORT_KINDS = ("scores", "reviewer_tests", "redo_not_run")  # E5 (a1c0ffee0055), E6 (a1c0ffee0056)
EVAL_RUN_ARMS = ("plain", "A", "A_plus", "B", "C")
EVAL_RUN_PURPOSES = ("baseline", "manual", "imported")
EVAL_RUN_STATUSES = ("completed", "stopped_cap")
# Peer review (scoring E5, task 11-18-scoring-peer-review, design section 3): reviewer test states and triggers, and the
# packet modes of a test or a review. Migration a1c0ffee0055 copies these value lists as literals;
# tests/test_eval_review_migration.py pins them (and evaluation/review_rules.py's statuses and counted mode).
REVIEWER_TEST_STATUSES = ("running", "passed", "failed", "incomplete", "cancelled")
REVIEWER_TEST_TRIGGERS = ("auto", "manual")
PACKET_MODES = ("image", "text")
# Model routing R1 (task 11-18-routing-lists-and-settings, design section 4): the kinds that get an allowed list
# (== ai/routing_rules.ROUTED_KINDS) and the sources of a list or settings version. Migration a1c0ffee0052 copies them
# as literals. R4 writes `approval` / `return`.
ROUTING_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "main_agent",
                 "design_planning", "spec_extraction")
ROUTING_LIST_SOURCES = ("edit", "undo", "approval", "return")
ROUTING_SETTINGS_SOURCES = ("edit", "undo")
# Routing R4 (task 11-18-routing-proposals, design section 3): a proposal's type, status and deciding ranking. Migration
# a1c0ffee0057 copies them as literals; tests/test_routing_proposals_migration.py pins them.
ROUTING_PROPOSAL_TYPES = ("change", "return")
ROUTING_PROPOSAL_STATUSES = ("open", "approved", "declined", "superseded", "withdrawn")
ROUTING_PROPOSAL_SOURCES = ("fixed", "live")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# Actor columns (design §2.1): a row is acted on by exactly one actor, a user
# (kind human, the historical default) or an agent profile (kind agent).
def _kind_col() -> Mapped[str]:
    return mapped_column(String(10), default="human", server_default="human", nullable=False)


def _agent_col() -> Mapped[uuid.UUID | None]:
    return mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))


def _actor_check(kind: str, human: str, agent: str, name: str) -> CheckConstraint:
    return CheckConstraint(
        f"({kind} = 'human' AND {human} IS NOT NULL AND {agent} IS NULL) OR ({kind} = 'agent' AND {agent} IS NOT NULL AND {human} IS NULL)",
        name=name,
    )


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("ai_autonomy IN ('auto', 'step')", name="ck_users_ai_autonomy"),
        CheckConstraint("preferences_version > 0", name="ck_users_preferences_version"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ai_autonomy: Mapped[str] = mapped_column(String(20), default="auto", server_default="auto", nullable=False)
    preferences_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_at: Mapped[datetime] = _created()


class AuthToken(Base):
    __tablename__ = "auth_tokens"
    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = _created()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint(_in("status", ("active", "archived")), name="ck_projects_status"),
        CheckConstraint(_in("lifecycle", PROJECT_LIFECYCLE), name="ck_projects_lifecycle"),
        CheckConstraint(_in("default_execution_policy", EXECUTION_POLICIES), name="ck_projects_default_policy"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    # Management lifecycle (design §4.1); archive stays a separate fact (archived_at / status).
    lifecycle: Mapped[str] = mapped_column(String(20), default="active", server_default="active", nullable=False)
    objective: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    hold_reason: Mapped[str | None] = mapped_column(Text)
    # Current stage (P4): advanced only by an approved milestone review or a reopen.
    current_milestone_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("project_milestones.id", ondelete="SET NULL", use_alter=True, name="fk_projects_current_milestone")
    )
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    # New projects start with Turbo enabled. New requests use the saved project setting;
    # changing it never rewrites the policy frozen on existing operations or runs.
    default_execution_policy: Mapped[str] = mapped_column(String(20), default="turbo", server_default="turbo", nullable=False)
    # Automatic coloring of new AI-generated geometry. NULL = never set: new roots resolve the profile default (on)
    # and record that they did; an explicit value always wins. Frozen per root like the policy above.
    auto_color: Mapped[bool | None] = mapped_column(Boolean)
    # CAD tool policy of new modeling requests ({v: 2, preferred_tool, allowed_tools}, app/cad/tool_policy.py; a
    # migrated route choice keeps its original under "migration"). NULL = never set (auto, every tool). Frozen per
    # request like the policy above.
    cad_tools: Mapped[dict | None] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectEngineeringTeam(Base):
    """Current project preferences; execution roots store their own resolved immutable copy."""

    __tablename__ = "project_engineering_teams"
    __table_args__ = (CheckConstraint("version > 0", name="ck_project_engineering_teams_version"),)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (CheckConstraint(_in("role", ROLES), name="ck_project_members_role"),)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    # Extra grants on top of the role (MEMBER_CAPABILITIES), e.g. template_manager.
    capabilities: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list, server_default="{}", nullable=False)
    created_at: Mapped[datetime] = _created()


class Part(Base):
    __tablename__ = "parts"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_parts_project_number"),
        CheckConstraint(_in("status", PART_STATUSES), name="ck_parts_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    material: Mapped[str] = mapped_column(String(40), default="AL6061-T651", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(60)), default=list, nullable=False)
    # Folder is a display grouping only; engineering relations always use ids.
    folder: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"))
    # Highest op number ever used in this part, so ids are never reused.
    op_counter: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Scope contract (cad/scope_contract.py): {"versions": [sealed, ...]} append-only, the last is the head; NULL = none
    # (strict scope). Its head is compared under the part lock when a revision is saved (services/scope_contracts.py).
    scope_contract: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Blob(Base):
    __tablename__ = "blobs"
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created()


class File(Base):
    __tablename__ = "files"
    __table_args__ = (CheckConstraint(_in("kind", FILE_KINDS), name="ck_files_kind"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"), index=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    source_file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("files.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FileVersion(Base):
    __tablename__ = "file_versions"
    __table_args__ = (UniqueConstraint("file_id", "version", name="uq_file_versions_file_version"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    file_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    blob_sha256: Mapped[str] = mapped_column(ForeignKey("blobs.sha256"), nullable=False)
    original_name: Mapped[str] = mapped_column(String(300), nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class ModelRevision(Base):
    __tablename__ = "model_revisions"
    __table_args__ = (
        UniqueConstraint("part_id", "rev_no", name="uq_model_revisions_part_rev"),
        CheckConstraint(_in("source", REVISION_SOURCES), name="ck_model_revisions_source"),
        CheckConstraint(_in("status", ("ready", "failed")), name="ck_model_revisions_status"),
        CheckConstraint(_in("body_kind", ("solid", "surface")), name="ck_model_revisions_body_kind"),
        # blob authorisation: the derived DXF of a DWG source (checks.source.dwg.derived_dxf.blob_sha256)
        Index("ix_model_revisions_checks_gin", "checks", postgresql_using="gin", postgresql_ops={"checks": "jsonb_path_ops"}),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), nullable=False, index=True)
    rev_no: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    base: Mapped[dict | None] = mapped_column(JSONB)
    ops: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    build_key: Mapped[str | None] = mapped_column(String(64))
    kernel_version: Mapped[str | None] = mapped_column(String(80))
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    features: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    holes: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    # Hole-like bores found on an imported base: heuristic, never features.
    detected_holes: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    errors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    warnings: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    step_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    glb_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    mesh_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    # True for STL/OBJ/GLB reference imports: preview and bbox only, no STEP.
    mesh_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    material: Mapped[str] = mapped_column(String(40), nullable=False)
    request_text: Mapped[str | None] = mapped_column(Text)
    ai_summary: Mapped[dict | None] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id", ondelete="SET NULL"))
    source_file_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("file_versions.id", ondelete="SET NULL"))
    # Accepted geometry requirements (cad/requirements.py) and the server check reports bound to this
    # revision's STEP bytes: {"conformance": CheckReport, "step_audit": StepAudit}. None = not evaluated.
    requirements: Mapped[list | None] = mapped_column(JSONB)
    checks: Mapped[dict | None] = mapped_column(JSONB)
    # Which op made each face of this build (cad/face_regions.py, map "face_regions/1"): what appearance face targets
    # bind to. Kept out of ``checks`` because it grows with the face count and is never shown to people or models.
    face_regions: Mapped[dict | None] = mapped_column(JSONB)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    # 11-05-surface-body-lifecycle: solid | surface (faces / open shells, optionally with solids)
    body_kind: Mapped[str] = mapped_column(String(10), default="solid", server_default="solid", nullable=False)
    created_at: Mapped[datetime] = _created()


class Drawing(Base):
    __tablename__ = "drawings"
    __table_args__ = (
        CheckConstraint(_in("kind", ("generated", "uploaded")), name="ck_drawings_kind"),
        # blob authorisation: page files and check reports named in the package (JSONB containment)
        Index("ix_drawings_pages_gin", "pages", postgresql_using="gin", postgresql_ops={"pages": "jsonb_path_ops"}),
        Index("ix_drawings_manifest_gin", "manifest", postgresql_using="gin", postgresql_ops={"manifest": "jsonb_path_ops"}),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), nullable=False, index=True)
    model_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    file_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("file_versions.id", ondelete="SET NULL"))
    svg_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    dxf_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    config: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    views: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    # Drawing package (design §4): ordered pages with their files, the manifest and its hash, and the
    # annotation / DWG check reports. svg_sha / dxf_sha stay as the page-1 alias for older readers.
    pages: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    manifest: Mapped[dict | None] = mapped_column(JSONB)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    checks: Mapped[dict | None] = mapped_column(JSONB)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class Intake(Base):
    """Customer-drawing information organised for planning (drawing-only path)."""

    __tablename__ = "intakes"
    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), nullable=False, index=True)
    file_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("file_versions.id", ondelete="SET NULL"))
    summary: Mapped[dict] = mapped_column(JSONB, nullable=False)  # FeatureSummary (estimated)
    extraction: Mapped[dict | None] = mapped_column(JSONB)  # raw AI extraction with confidences
    method: Mapped[str] = mapped_column(String(20), nullable=False)  # ai / manual
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class ProcessPlan(Base):
    __tablename__ = "process_plans"
    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), nullable=False, index=True)
    model_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id", ondelete="SET NULL"))
    intake_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("intakes.id", ondelete="SET NULL"))
    inputs_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[dict] = mapped_column(JSONB, nullable=False)
    params: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    plan: Mapped[dict] = mapped_column(JSONB, nullable=False)
    rules_version: Mapped[str] = mapped_column(String(160), nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class Quote(Base):
    __tablename__ = "quotes"
    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), nullable=False, index=True)
    process_plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("process_plans.id", ondelete="CASCADE"), nullable=False)
    inputs_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    params: Mapped[dict] = mapped_column(JSONB, nullable=False)
    result: Mapped[dict] = mapped_column(JSONB, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="CNY", nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(_in("stage", APPROVAL_STAGES), name="ck_approvals_stage"),
        CheckConstraint(_in("subject_type", APPROVAL_SUBJECTS), name="ck_approvals_subject"),
        CheckConstraint(_in("decision", ("approved", "rejected")), name="ck_approvals_decision"),
        Index("ix_approvals_subject", "subject_type", "subject_id", "stage"),
        _actor_check("actor_kind", "user_id", "agent_id", "ck_approvals_actor"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    part_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_type: Mapped[str] = mapped_column(String(30), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    stage: Mapped[str] = mapped_column(String(20), nullable=False)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    subject_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Actor: a user with the stage's role, or (full-auto collaboration) an independent review agent.
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    actor_kind: Mapped[str] = _kind_col()
    agent_id: Mapped[uuid.UUID | None] = _agent_col()
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()


class ModelConfigRow(Base):
    __tablename__ = "model_configs"
    __table_args__ = (
        CheckConstraint(_in("provider", PROVIDERS), name="ck_model_configs_provider"),
        CheckConstraint(_in("credential_source", CREDENTIAL_SOURCES), name="ck_model_configs_credential_source"),
        CheckConstraint(_in("credential_status", CONFIG_CREDENTIAL_STATUSES), name="ck_model_configs_credential_status"),
        CheckConstraint("default_for <@ ARRAY['assistant','modeling','intake','planning']::varchar[]", name="ck_model_configs_default_for"),
        Index("uq_model_configs_global_default", text("(1)"), unique=True, postgresql_where=text("is_default")),
        *(Index(f"uq_model_configs_default_{purpose}", text("(1)"), unique=True,
                postgresql_where=text(f"'{purpose}' = ANY(default_for)"))
          for purpose in ("assistant", "modeling", "intake", "planning")),
        # secret_ref is the environment reference of an env credential only; a direct key lives in model_credentials.
        CheckConstraint("(credential_source = 'env' AND (secret_ref IS NOT NULL OR credential_status <> 'active')) "
                        "OR (credential_source = 'direct' AND secret_ref IS NULL)", name="ck_model_configs_secret_ref"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    model_id: Mapped[str] = mapped_column(String(120), nullable=False)
    base_url: Mapped[str | None] = mapped_column(Text)
    secret_ref: Mapped[str | None] = mapped_column(String(200))
    capabilities: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    default_for: Mapped[list[str]] = mapped_column(ARRAY(String(30)), default=list, server_default="{}", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_test: Mapped[dict | None] = mapped_column(JSONB)
    # P1: the latest capability diagnosis (tool calling, parallel calls, strict, usage, streaming), bound to config_version.
    last_diagnose: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()
    # W1 (architecture §7): env | direct; the active credential version (model_credentials.version), NULL when
    # cleared / revoked; config_version is bumped by every connection-relevant change (provider, model, base URL,
    # capabilities, credential) and binds snapshots and connection tests.
    credential_source: Mapped[str] = mapped_column(String(10), default="env", server_default="env", nullable=False)
    credential_status: Mapped[str] = mapped_column(String(12), default="active", server_default="active", nullable=False)
    credential_version: Mapped[int | None] = mapped_column(Integer)
    config_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)


class Workflow(Base):
    __tablename__ = "workflows"
    __table_args__ = (
        CheckConstraint(_in("kind", WORKFLOW_KINDS), name="ck_workflows_kind"),
        Index("uq_workflows_import_request", "project_id", "created_by", "import_request_id", unique=True,
              postgresql_where=text("import_request_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # tool = the node-based tool template; collaboration = a business task graph (collaboration_drafts).
    kind: Mapped[str] = mapped_column(String(20), default="tool", server_default="tool", nullable=False)
    graph: Mapped[dict] = mapped_column(JSONB, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    template_key: Mapped[str | None] = mapped_column(String(60))
    # Draft input policy (P3): {"mode": "standard" | "exploratory", "input_rules": {...}}; frozen per published version.
    policy: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # Imported from the public template library (P4); upgrades are explicit.
    source_public_template_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("public_templates.id", ondelete="SET NULL"))
    import_source: Mapped[dict | None] = mapped_column(JSONB)
    import_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # Part workflow (R1.2): the part's own working copy, started from a template and edited for that
    # part by workflow members. NULL = a project template. Part workflows run their current graph;
    # every run is still an immutable snapshot, and they are never published (save as a template instead).
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowTemplateVersion(Base):
    """Immutable published version of a project workflow template (design §5.1).
    Editing the draft never changes a published version; runs pin one."""

    __tablename__ = "workflow_template_versions"
    __table_args__ = (
        UniqueConstraint("workflow_id", "version_no", name="uq_template_versions_workflow_no"),
        CheckConstraint(_in("status", TEMPLATE_VERSION_STATUSES), name="ck_template_versions_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    graph: Mapped[dict] = mapped_column(JSONB, nullable=False)
    input_schema: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    output_schema: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    policy: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # Draft edit counter (workflows.version) the version was published from.
    draft_version: Mapped[int] = mapped_column(Integer, nullable=False)
    import_source: Mapped[dict | None] = mapped_column(JSONB)
    source_public_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("public_template_versions.id", ondelete="SET NULL", use_alter=True, name="fk_template_versions_source_public")
    )
    status: Mapped[str] = mapped_column(String(20), default="published", nullable=False)
    published_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    published_at: Mapped[datetime] = _created()
    deprecated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    deprecated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deprecation_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)


class PublicTemplate(Base):
    """Cross-project template library entry (design §5.1, P4). Projects import
    a specific published version; they never follow library changes silently."""

    __tablename__ = "public_templates"
    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PublicTemplateVersion(Base):
    __tablename__ = "public_template_versions"
    __table_args__ = (
        UniqueConstraint("public_template_id", "version_no", name="uq_public_template_versions_no"),
        CheckConstraint(_in("status", TEMPLATE_VERSION_STATUSES), name="ck_public_template_versions_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    public_template_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("public_templates.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    graph: Mapped[dict] = mapped_column(JSONB, nullable=False)
    input_schema: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    output_schema: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    policy: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_template_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_template_versions.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), default="published", nullable=False)
    published_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    published_at: Mapped[datetime] = _created()
    deprecated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_workflow_runs_policy"),
        CheckConstraint(f"policy_source IS NULL OR {_in('policy_source', POLICY_SOURCES)}", name="ck_workflow_runs_policy_source"),
        CheckConstraint(_in("status", RUN_STATUSES), name="ck_workflow_runs_status"),
        CheckConstraint(_in("origin", ("workflow", "workspace")), name="ck_workflow_runs_origin"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"), index=True)
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflows.id", ondelete="SET NULL"), index=True)
    workflow_version: Mapped[int | None] = mapped_column(Integer)
    # Pinned published template version (P3); NULL = draft test run, workspace run or legacy run.
    template_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_template_versions.id", ondelete="SET NULL"), index=True)
    origin: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    graph_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    inputs: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    # Task context (design §5.2): optional; historical runs keep task_id NULL.
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    task_baseline_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_baseline_snapshots.id", ondelete="SET NULL"))
    rerun_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    purpose: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    # Frozen at creation (standard | turbo); never switched in place (ME-06).
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    # S5: where the frozen policy came from (POLICY_SOURCES); NULL for runs started before S5.
    policy_source: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Collaboration pause (design §4 C06): workers and the agent runtime skip a paused run.
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    error: Mapped[dict | None] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    # W1: exact model configurations frozen at start (services/ai.freeze_run_models): {"v": 1, "entries": {key: snapshot}}.
    # Routing R2: {"v": 2, "entries", "routing", "snapshots", "chains"} (the chains of the version-2 bundle of the operation
    # that started the run, or frozen for a workflow-page run); the entries keep their keys and values.
    model_snapshot: Mapped[dict | None] = mapped_column(JSONB)


class NodeRun(Base):
    __tablename__ = "node_runs"
    __table_args__ = (
        UniqueConstraint("run_id", "node_id", name="uq_node_runs_run_node"),
        CheckConstraint(_in("status", NODE_STATUSES), name="ck_node_runs_status"),
        Index("ix_node_runs_ready", "status", "lease_until"),
        # blob authorisation: the derived DXF a reconstruction advertises in its outputs
        Index("ix_node_runs_outputs_gin", "outputs", postgresql_using="gin", postgresql_ops={"outputs": "jsonb_path_ops"}),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(String(60), nullable=False)
    node_type: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    inputs: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    outputs: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    # BHD1 WP01 (C01): the attempt that recorded ``outputs`` (engine._record_success). A later attempt that fails, is reset
    # or reclaimed keeps them (resume, history downloads) but they are no current value (engine.current_outputs). NULL:
    # unknown (migration a1c0ffee0045 could not attribute them) — never current.
    outputs_attempt: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[dict | None] = mapped_column(JSONB)
    steps: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AiCall(Base):
    __tablename__ = "ai_calls"
    __table_args__ = (
        CheckConstraint(f"role IS NULL OR {_in('role', AI_ROLES)}", name="ck_ai_calls_role"),
        CheckConstraint(f"slot IS NULL OR {_in('slot', MODEL_SLOTS)}", name="ck_ai_calls_slot"),
        CheckConstraint(f"execution_policy IS NULL OR {_in('execution_policy', EXECUTION_POLICIES)}", name="ck_ai_calls_execution_policy"),
        CheckConstraint(f"request_kind IS NULL OR {_in('request_kind', AI_REQUEST_KINDS)}", name="ck_ai_calls_request_kind"),
        CheckConstraint(_in("call_scope", CALL_SCOPES), name="ck_ai_calls_call_scope"),
        CheckConstraint("chain_step IS NULL OR chain_step BETWEEN 1 AND 3", name="ck_ai_calls_chain_step"),
        # A live call never names an evaluation job; an evaluation, review, fixed-case or reviewer-test call never names a
        # user's node run, operation or collaboration execution (so single-request reads keyed by those never meet one).
        CheckConstraint(
            "(call_scope = 'live' AND eval_job_id IS NULL) OR (call_scope <> 'live' AND node_run_id IS NULL "
            "AND ai_operation_id IS NULL AND agent_execution_id IS NULL)",
            name="ck_ai_calls_scope_links"),
        Index("ix_ai_calls_created_at", "created_at"),
        Index("ix_ai_calls_config_created", "model_config_id", "created_at"),
        Index("ix_ai_calls_eval_job", "eval_job_id", postgresql_where=text("eval_job_id IS NOT NULL")),
        # a request's own calls: the outcome totals of the roots keyed by their request (services/outcomes._api_request)
        Index("ix_ai_calls_root_request", "root_request_id", postgresql_where=text("root_request_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"), index=True)
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    # Collaboration: the agent profile and execution the call belongs to.
    agent_profile_id: Mapped[uuid.UUID | None] = _agent_col()
    agent_execution_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_executions.id", ondelete="SET NULL"))
    # AI workspace: calls made directly by an assistant operation (ask); run steps keep node_run_id.
    ai_operation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_operations.id", ondelete="SET NULL"), index=True)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    model_id: Mapped[str] = mapped_column(String(120), nullable=False)
    purpose: Mapped[str] = mapped_column(String(60), nullable=False)
    request: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    response: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    error: Mapped[dict | None] = mapped_column(JSONB)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = _created()
    # Call identity (scoring E1): written once by services.ai.record_calls from the role map (app/ai/roles.py) and the
    # request's CallIdentity; null on rows written before it existed. call_scope only moves from live to a non-live scope.
    role: Mapped[str | None] = mapped_column(String(40))
    is_repair: Mapped[bool | None] = mapped_column(Boolean)  # null where the role map cannot tell (never counted as 0)
    slot: Mapped[str | None] = mapped_column(String(12))  # the frozen purpose that built the provider; null for collaboration roles
    config_version: Mapped[int | None] = mapped_column(Integer)
    execution_policy: Mapped[str | None] = mapped_column(String(10))
    request_kind: Mapped[str | None] = mapped_column(String(40))
    root_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    call_scope: Mapped[str] = mapped_column(String(14), default="live", server_default="live", nullable=False)
    # the evaluation job a non-live call belongs to (scoring E2); a removed job leaves its calls (spend is real)
    eval_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("eval_jobs.id", ondelete="SET NULL", name="fk_ai_calls_eval_job"))
    chain_step: Mapped[int | None] = mapped_column(SmallInteger)  # filled by model routing


def _optional_actor_check(prefix: str, name: str) -> CheckConstraint:
    """An actor that may be gone: at most one of user / agent, the kind matching the id that is set, and both ids null
    allowed (``ON DELETE SET NULL`` removes a person from a score; the kind stays). Differs from ``_actor_check`` on purpose."""
    return CheckConstraint(
        f"({prefix}_kind IS NULL AND {prefix}_user_id IS NULL AND {prefix}_agent_id IS NULL) "
        f"OR ({prefix}_kind = 'human' AND {prefix}_agent_id IS NULL) OR ({prefix}_kind = 'agent' AND {prefix}_user_id IS NULL)",
        name=name)


class AiRequestOutcome(Base):
    """How one AI request ended (scoring E1): the state at that moment, written once and never updated. A later human or
    system event (undo, retry, approval, ...) is an :class:`AiOutcomeEvent` beside it. ``services/outcomes.py`` writes it."""

    __tablename__ = "ai_request_outcomes"
    __table_args__ = (
        UniqueConstraint("source_table", "source_id", "source_generation", name="uq_ai_request_outcomes_source"),
        CheckConstraint(_in("request_kind", AI_REQUEST_KINDS), name="ck_ai_request_outcomes_request_kind"),
        CheckConstraint(_in("source_table", OUTCOME_SOURCES), name="ck_ai_request_outcomes_source_table"),
        CheckConstraint("source_generation > 0", name="ck_ai_request_outcomes_generation"),
        CheckConstraint(f"requester_kind IS NULL OR {_in('requester_kind', ACTOR_KINDS)}", name="ck_ai_request_outcomes_requester_kind"),
        _optional_actor_check("requester", "ck_ai_request_outcomes_requester"),
        CheckConstraint(f"execution_policy IS NULL OR {_in('execution_policy', EXECUTION_POLICIES)}", name="ck_ai_request_outcomes_policy"),
        CheckConstraint(f"primary_role IS NULL OR {_in('primary_role', AI_ROLES)}", name="ck_ai_request_outcomes_primary_role"),
        CheckConstraint(f"primary_slot IS NULL OR {_in('primary_slot', MODEL_SLOTS)}", name="ck_ai_request_outcomes_primary_slot"),
        CheckConstraint(_in("served_rank", SERVED_RANKS), name="ck_ai_request_outcomes_served_rank"),
        CheckConstraint("takeovers >= 0", name="ck_ai_request_outcomes_takeovers"),
        CheckConstraint(_in("status", OUTCOME_STATUSES), name="ck_ai_request_outcomes_status"),
        CheckConstraint(_in("outcome_class", OUTCOME_CLASSES), name="ck_ai_request_outcomes_outcome_class"),
        CheckConstraint(_in("check_status", OUTCOME_CHECK_STATUSES), name="ck_ai_request_outcomes_check_status"),
        Index("ix_ai_request_outcomes_kind_created", "request_kind", "created_at"),
        Index("ix_ai_request_outcomes_config_created", "primary_config_id", "created_at"),
        Index("ix_ai_request_outcomes_root", "root_request_id"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    request_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    # The request's own record: (table, id, generation). No foreign key: the sources are eight tables, and the task
    # draft's source is its own ai_calls row. A reopened operation ends again under generation + 1.
    source_table: Mapped[str] = mapped_column(String(40), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    root_request_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)  # the value the request's ai_calls carry
    root_op_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_operations.id", ondelete="SET NULL"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    requester_kind: Mapped[str | None] = mapped_column(String(10))
    requester_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    requester_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    execution_policy: Mapped[str | None] = mapped_column(String(10))
    primary_role: Mapped[str | None] = mapped_column(String(40))
    primary_slot: Mapped[str | None] = mapped_column(String(12))
    primary_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    primary_config_version: Mapped[int | None] = mapped_column(Integer)
    # Room for routing (SD §22): the highest chain step that served, whether units were served by several, takeovers.
    served_rank: Mapped[str] = mapped_column(String(10), default="first", server_default="first", nullable=False)
    served_mixed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    takeovers: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0", nullable=False)
    eval_settings_version: Mapped[int | None] = mapped_column(Integer)  # filled by the evaluation settings (E2)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    outcome_class: Mapped[str] = mapped_column(String(20), nullable=False)  # model apart from provider and system (R3)
    check_status: Mapped[str] = mapped_column(String(20), default="not_applicable", server_default="not_applicable", nullable=False)
    check_scope: Mapped[dict | None] = mapped_column(JSONB)  # a pass without a scope reads "scope unknown"
    calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    repairs: Mapped[int | None] = mapped_column(Integer)  # null when any counted call's is_repair is unknown
    tokens_in: Mapped[int | None] = mapped_column(Integer)  # null: not every live call reported it (never 0 for unknown)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    tokens_unknown: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    queue_ms: Mapped[int | None] = mapped_column(Integer)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)  # codes and counts, never text
    created_at: Mapped[datetime] = _created()


class AiTakeover(Base):
    """One takeover of a unit of work by a later step of its frozen chain, or a unit that started on a later step because
    the earlier ones were frozen unusable (``at_start``); routing R2, design section 5.2, migration a1c0ffee0054.

    Written in its own short transaction, ``ON CONFLICT (unit_key, from_step) DO NOTHING``. The request links and the
    configuration ids are **plain UUIDs** (the request may hold its operation row ``FOR UPDATE`` while the row is written; a
    key's ``KEY SHARE`` would wait on it); ``outcome_id`` is the one key, filled by the outcome writer. ``reason_code``,
    ``failure_class`` and ``stop_reason`` copy codes the provider layer owns (no CHECK: an unwritable row means no takeover).
    Ids, versions, model ids, route ids, codes and times only: never content, a key, a URL or a host."""

    __tablename__ = "ai_takeovers"
    __table_args__ = (
        UniqueConstraint("unit_key", "from_step", name="uq_ai_takeovers_unit_step"),
        CheckConstraint(_in("kind", ROUTING_KINDS), name="ck_ai_takeovers_kind"),
        CheckConstraint(_in("slot", MODEL_SLOTS), name="ck_ai_takeovers_slot"),
        CheckConstraint("from_step BETWEEN 1 AND 3 AND to_step BETWEEN 1 AND 3 AND to_step > from_step", name="ck_ai_takeovers_steps"),
        CheckConstraint("char_length(unit_key) > 0 AND char_length(reason_code) > 0", name="ck_ai_takeovers_keys"),
        CheckConstraint("lost_ms >= 0", name="ck_ai_takeovers_lost"),
        CheckConstraint("(settings_version IS NULL OR settings_version >= 0) AND (list_version IS NULL OR list_version >= 0)",
                        name="ck_ai_takeovers_versions"),
        Index("ix_ai_takeovers_created", "created_at"),
        Index("ix_ai_takeovers_kind_created", "kind", "created_at"),
        Index("ix_ai_takeovers_operation", "operation_id"),
        Index("ix_ai_takeovers_run", "run_id"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    root_op_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    operation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    outcome_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_request_outcomes.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    slot: Mapped[str] = mapped_column(String(12), nullable=False)
    unit_key: Mapped[str] = mapped_column(String(120), nullable=False)  # owner id plus attempt or generation (design §4.3)
    from_step: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    to_step: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    from_config_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # null: an at-start step that resolved no configuration
    to_config_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    from_config_version: Mapped[int | None] = mapped_column(Integer)
    to_config_version: Mapped[int | None] = mapped_column(Integer)
    from_model_id: Mapped[str | None] = mapped_column(String(120))
    to_model_id: Mapped[str] = mapped_column(String(120), nullable=False)
    from_route_id: Mapped[str | None] = mapped_column(String(16))
    to_route_id: Mapped[str | None] = mapped_column(String(16))
    reason_code: Mapped[str] = mapped_column(String(40), nullable=False)  # the trigger code, or the frozen error / skip at start
    failure_class: Mapped[str | None] = mapped_column(String(20))
    stop_reason: Mapped[str | None] = mapped_column(String(30))
    at_start: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    lost_ms: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    settings_version: Mapped[int | None] = mapped_column(Integer)  # from the bundle's frozen ``routing``
    list_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created()


class AiOutcomeEvent(Base):
    """Something that happened to a request's result after it ended (undo, retry, approval, ...). Append-only."""

    __tablename__ = "ai_outcome_events"
    __table_args__ = (
        CheckConstraint(_in("kind", OUTCOME_EVENT_KINDS), name="ck_ai_outcome_events_kind"),
        CheckConstraint(f"actor_kind IS NULL OR {_in('actor_kind', ACTOR_KINDS)}", name="ck_ai_outcome_events_actor_kind"),
        _optional_actor_check("actor", "ck_ai_outcome_events_actor"),
        Index("ix_ai_outcome_events_outcome", "outcome_id", "created_at"),
        # a replayed human action (an HTTP retry of an undo or an apply) must not append a second event
        Index("uq_ai_outcome_events_dedupe", "dedupe_key", unique=True, postgresql_where=text("dedupe_key IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    outcome_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_request_outcomes.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_kind: Mapped[str | None] = mapped_column(String(10))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    ref: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)  # ids and codes only
    dedupe_key: Mapped[str | None] = mapped_column(String(160))
    created_at: Mapped[datetime] = _created()


class EvalSettings(Base):
    """Evaluation settings (scoring E2): append-only, the row with the highest ``version`` rules. Writes go through
    ``app/evaluation/settings.py``; an empty table reads as ``settings.SEED`` (tests truncate the migration's seed row)."""

    __tablename__ = "eval_settings"
    __table_args__ = (
        UniqueConstraint("version", name="uq_eval_settings_version"),
        CheckConstraint("version > 0", name="ck_eval_settings_version"),
        CheckConstraint(_in("mode", EVAL_MODES), name="ck_eval_settings_mode"),
        CheckConstraint("parallel_limit BETWEEN 0 AND 16", name="ck_eval_settings_parallel_limit"),
        CheckConstraint("reviewers_per_result BETWEEN 0 AND 3", name="ck_eval_settings_reviewers"),
        CheckConstraint("max_wait_redo_s BETWEEN 300 AND 604800", name="ck_eval_settings_wait_redo"),
        CheckConstraint("max_wait_review_s BETWEEN 300 AND 604800", name="ck_eval_settings_wait_review"),
        CheckConstraint("detail_days BETWEEN 7 AND 30", name="ck_eval_settings_detail_days"),
        _optional_actor_check("author", "ck_eval_settings_author"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(String(24), nullable=False)
    parallel_limit: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    reviewers_per_result: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # stored; peer review (E5) uses it
    max_wait_redo_s: Mapped[int] = mapped_column(Integer, nullable=False)
    max_wait_review_s: Mapped[int] = mapped_column(Integer, nullable=False)
    detail_days: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # stored; capture (E4) copies it, expiry (E6) uses it
    expiry_dry_run: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    author_kind: Mapped[str | None] = mapped_column(String(10))
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()


class EvalKind(Base):
    """One of the ten task kinds with its scoring window and minimum number of results; ``version`` changes with every
    write to the kind's list of models or to its window."""

    __tablename__ = "eval_kinds"
    __table_args__ = (
        CheckConstraint(_in("kind", EVAL_KINDS), name="ck_eval_kinds_kind"),
        CheckConstraint("window_s BETWEEN 3600 AND 2592000", name="ck_eval_kinds_window"),
        CheckConstraint("min_results BETWEEN 1 AND 1000", name="ck_eval_kinds_min_results"),
        CheckConstraint("version > 0", name="ck_eval_kinds_version"),
        _optional_actor_check("author", "ck_eval_kinds_author"),
    )
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    window_s: Mapped[int] = mapped_column(Integer, default=2592000, server_default="2592000", nullable=False)
    min_results: Mapped[int] = mapped_column(SmallInteger, default=20, server_default="20", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    author_kind: Mapped[str | None] = mapped_column(String(10))
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class EvalKindModel(Base):
    """A model configuration on a kind's list. ``takes_part`` is the administrator's permission to send the kind's content to
    the model for redo and review; ``priority_position`` is written by routing only. Rows are never deleted."""

    __tablename__ = "eval_kind_models"
    __table_args__ = (
        UniqueConstraint("kind", "model_config_id", name="uq_eval_kind_models_kind_config"),
        CheckConstraint("priority_position IS NULL OR priority_position BETWEEN 1 AND 32", name="ck_eval_kind_models_position"),
        _optional_actor_check("author", "ck_eval_kind_models_author"),
        Index("ix_eval_kind_models_config", "model_config_id"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(ForeignKey("eval_kinds.kind", ondelete="CASCADE"), nullable=False)
    model_config_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_configs.id", ondelete="CASCADE"), nullable=False)
    takes_part: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    priority_position: Mapped[int | None] = mapped_column(SmallInteger)
    author_kind: Mapped[str | None] = mapped_column(String(10))
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class EvalPrice(Base):
    """A model's price, append-only; the newest row of a configuration is its price. Fen per million tokens; null = unknown
    (never 0: unknown tokens or an unknown price make an unknown cost)."""

    __tablename__ = "eval_prices"
    __table_args__ = (
        CheckConstraint("in_fen_per_mtok IS NULL OR in_fen_per_mtok >= 0", name="ck_eval_prices_in"),
        CheckConstraint("out_fen_per_mtok IS NULL OR out_fen_per_mtok >= 0", name="ck_eval_prices_out"),
        _optional_actor_check("author", "ck_eval_prices_author"),
        Index("ix_eval_prices_config_created", "model_config_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    model_config_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_configs.id", ondelete="CASCADE"), nullable=False)
    in_fen_per_mtok: Mapped[int | None] = mapped_column(Integer)
    out_fen_per_mtok: Mapped[int | None] = mapped_column(Integer)
    author_kind: Mapped[str | None] = mapped_column(String(10))
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()


class EvalJob(Base):
    """One evaluation job (scoring E2, design section 3.2): a redo, review, fixed case or reviewer test. Written only through
    ``app/evaluation/queue.py``: enqueue, claim (``FOR UPDATE SKIP LOCKED`` under one advisory try-lock), the monitor's
    fenced beats, the fenced write-back, yields and sweeps. A running row holds a ``lease_token``; every write of a running
    job is fenced on it. ``params`` and ``summary`` hold ids, numbers and codes only, ``error`` ``{code, class}`` only."""

    __tablename__ = "eval_jobs"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_eval_jobs_dedupe_key"),
        CheckConstraint(_in("kind", EVAL_JOB_KINDS), name="ck_eval_jobs_kind"),
        CheckConstraint(_in("status", EVAL_JOB_STATUSES), name="ck_eval_jobs_status"),
        CheckConstraint("priority BETWEEN 0 AND 99", name="ck_eval_jobs_priority"),
        CheckConstraint(f"task_kind IS NULL OR {_in('task_kind', EVAL_KINDS)}", name="ck_eval_jobs_task_kind"),
        CheckConstraint("attempt >= 0", name="ck_eval_jobs_attempt"),
        CheckConstraint("max_attempts BETWEEN 1 AND 5", name="ck_eval_jobs_max_attempts"),
        CheckConstraint("yields >= 0", name="ck_eval_jobs_yields"),
        CheckConstraint(f"not_run_reason IS NULL OR {_in('not_run_reason', EVAL_NOT_RUN_REASONS)}", name="ck_eval_jobs_not_run_reason"),
        CheckConstraint("(status = 'running') = (lease_token IS NOT NULL)", name="ck_eval_jobs_lease"),
        CheckConstraint("(status = 'not_run') = (not_run_reason IS NOT NULL)", name="ck_eval_jobs_not_run"),
        Index("ix_eval_jobs_claim", "priority", "enqueued_at", "seq", postgresql_where=text("status = 'queued'")),
        Index("ix_eval_jobs_running", "lease_until", postgresql_where=text("status = 'running'")),
        Index("ix_eval_jobs_deadline", "deadline_at", postgresql_where=text("status = 'queued'")),
        Index("ix_eval_jobs_model_kind", "model_config_id", "task_kind", postgresql_where=text("status = 'queued'")),
        Index("ix_eval_jobs_subject", "subject_id", postgresql_where=text("subject_id IS NOT NULL")),
        Index("ix_eval_jobs_run", "run_id", postgresql_where=text("run_id IS NOT NULL")),
        Index("ix_eval_jobs_status_updated", "status", "updated_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(14), nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="queued", server_default="queued", nullable=False)
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # lower first
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)
    task_kind: Mapped[str | None] = mapped_column(String(20))
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    model_snapshot: Mapped[dict | None] = mapped_column(JSONB)  # frozen at first claim; holds no secret
    reviewer_prompt_version: Mapped[str | None] = mapped_column(String(40))
    # Links: the subject and the result are keyed by migration a1c0ffee0053 (E4, ON DELETE SET NULL; use_alter breaks the
    # eval_jobs <-> eval_results cycle); the run and the case stay plain (fixed runs are files, E3).
    subject_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("eval_subjects.id", ondelete="SET NULL", name="fk_eval_jobs_subject"))
    result_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("eval_results.id", ondelete="SET NULL", name="fk_eval_jobs_result", use_alter=True))
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    case_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    params: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # clock_timestamp(): the statement's time, so jobs enqueued in one transaction do not tie; seq breaks a tie
    enqueued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    attempt: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0", nullable=False)
    max_attempts: Mapped[int] = mapped_column(SmallInteger, default=2, server_default="2", nullable=False)
    yields: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0", nullable=False)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # set only while running
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[str | None] = mapped_column(String(80))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # the current or last run
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    not_run_reason: Mapped[str | None] = mapped_column(String(24))
    error: Mapped[dict | None] = mapped_column(JSONB)  # {code, class}, never a message
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class EvalWorker(Base):
    """Presence of an evaluation process (the dedicated worker, or the API's fallback threads), upserted every few seconds;
    rows not seen for a day are pruned. The fallback threads claim nothing while a dedicated row was seen within 60 s."""

    __tablename__ = "eval_workers"
    __table_args__ = (
        CheckConstraint(_in("role", EVAL_WORKER_ROLES), name="ck_eval_workers_role"),
        Index("ix_eval_workers_role_seen", "role", "seen_at"),
    )
    worker_id: Mapped[str] = mapped_column(String(80), primary_key=True)  # <hostname>-<process token>:<pid>:<role>
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    code_version: Mapped[str | None] = mapped_column(String(80))  # PARTROUTE_CODE_VERSION
    threads: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    cad_slots: Mapped[int] = mapped_column(SmallInteger, nullable=False)


#: Non-negative counts where known (eval_results, score_events): unknown is null, never 0.
_EVAL_COUNTS = ("(tokens_in IS NULL OR tokens_in >= 0) AND (tokens_out IS NULL OR tokens_out >= 0) "
                "AND (wall_ms IS NULL OR wall_ms >= 0)")
#: A reset names no result and carries its reason; every other event names its result and copies its origin, policy and
#: production time (score_events).
_SCORE_RESET_TIE = (
    "CASE WHEN event_type = 'reset' THEN result_key IS NULL AND subject_key IS NULL AND result_id IS NULL "
    "AND origin IS NULL AND result_produced_at IS NULL AND reason IS NOT NULL "
    "ELSE result_key IS NOT NULL AND subject_key IS NOT NULL AND origin IS NOT NULL AND execution_policy IS NOT NULL "
    "AND result_produced_at IS NOT NULL AND reason IS NULL AND reassessment_id IS NULL END")
#: A review has its verdict, reviewer configuration, version, prompt version and packet mode; any other event none of the
#: reviewer columns (score_events, scoring E5; migration a1c0ffee0055 builds the same text).
_SCORE_REVIEW_REQUIRED = ("verdict", "reviewer_config_id", "reviewer_config_version", "reviewer_prompt_version",
                          "packet_mode")
_SCORE_REVIEWER_COLUMNS = ("reviewer_config_id", "reviewer_config_version", "reviewer_prompt_version", "reviewer_provider",
                           "reviewer_model_id", "reviewer_model_id_reported", "packet_mode")
_SCORE_REVIEWER_TIE = ("CASE WHEN event_type = 'review' THEN " + " AND ".join(f"{c} IS NOT NULL" for c in _SCORE_REVIEW_REQUIRED)
                       + " ELSE " + " AND ".join(f"{c} IS NULL" for c in _SCORE_REVIEWER_COLUMNS) + " END")
#: The numbers a closed reviewer test has (eval_reviewer_tests; ``lower_bound`` and the token counts may stay null). The
#: names are quoted in SQL (``unknown`` is a keyword); the migration builds the same texts.
_REVIEWER_TEST_CLOSED_COLUMNS = ("wrong_items", "wrong_caught", "right_items", "right_failed", "unknown", "invalid",
                                 "check_items", "check_caught", "by_class", "rule_version")
_REVIEWER_TEST_CLOSED = (
    "CASE WHEN status = 'running' THEN finished_at IS NULL AND lower_bound IS NULL AND "
    + " AND ".join(f'"{c}" IS NULL' for c in _REVIEWER_TEST_CLOSED_COLUMNS)
    + " ELSE finished_at IS NOT NULL AND " + " AND ".join(f'"{c}" IS NOT NULL' for c in _REVIEWER_TEST_CLOSED_COLUMNS)
    + " END")
_REVIEWER_TEST_COUNTS = (
    'items > 0 AND config_version > 0 AND "wrong_items" >= 0 AND "wrong_caught" BETWEEN 0 AND "wrong_items" '
    'AND "right_items" >= 0 AND "right_failed" BETWEEN 0 AND "right_items" AND "unknown" >= 0 '
    'AND "invalid" >= 0 AND "check_items" >= 0 AND "check_caught" BETWEEN 0 AND "check_items" '
    'AND lower_bound BETWEEN 0 AND 1 AND tokens_in >= 0 AND tokens_out >= 0')
_REVIEWER_TEST_TRIGGER_ACTOR = "(\"trigger\" = 'manual') = (actor_kind IS NOT NULL)"


class EvalSubject(Base):
    """One live request taken for evaluation (scoring E4, design sections 3-5): a part job of a root whose frozen block lists
    two or more ``part_model`` configurations (``capture_key`` ``live:<op>:<node run>:<generation>``) or a root turn
    (``main_agent``, ``turn:<op>:<generation>``). Written by capture (``ON CONFLICT (capture_key) DO NOTHING``) and the
    served write; never updated except ``details_deleted_at`` (E6). The request links are **plain UUIDs**: a foreign key
    would make capture's insert wait behind the ``FOR UPDATE`` locks a running request holds on its operation and node run.
    Project and requester are keys ``ON DELETE SET NULL``."""

    __tablename__ = "eval_subjects"
    __table_args__ = (
        UniqueConstraint("capture_key", name="uq_eval_subjects_capture_key"),
        CheckConstraint(_in("task_kind", EVAL_KINDS), name="ck_eval_subjects_task_kind"),
        CheckConstraint(_in("request_kind", AI_REQUEST_KINDS), name="ck_eval_subjects_request_kind"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_eval_subjects_policy"),
        CheckConstraint(_in("mode", EVAL_MODES), name="ck_eval_subjects_mode"),
        CheckConstraint(f"capture_note IS NULL OR {_in('capture_note', EVAL_CAPTURE_NOTES)}", name="ck_eval_subjects_capture_note"),
        CheckConstraint("source_generation > 0", name="ck_eval_subjects_generation"),
        CheckConstraint("settings_version > 0", name="ck_eval_subjects_settings_version"),
        Index("ix_eval_subjects_requester_created", "requester_user_id", "created_at"),
        Index("ix_eval_subjects_root_op", "root_op_id"),
        Index("ix_eval_subjects_source", "source_op_id", "source_generation"),
        Index("ix_eval_subjects_details_expire", "details_expire_at", postgresql_where=text("details_deleted_at IS NULL")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    task_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    request_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(10), nullable=False)
    capture_key: Mapped[str] = mapped_column(String(160), nullable=False)
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    requester_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    root_op_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_op_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # null for a main-agent turn
    base_revision_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    context_build_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # private context by reference, never copied
    source_generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    settings_version: Mapped[int] = mapped_column(Integer, nullable=False)  # of the root's frozen block
    mode: Mapped[str] = mapped_column(String(24), nullable=False)  # of the root's frozen block
    capture_note: Mapped[str | None] = mapped_column(String(20))
    base_step_sha: Mapped[str | None] = mapped_column(String(64))
    compare_order_seed: Mapped[int] = mapped_column(Integer, nullable=False)  # blind labels, computed at read once ready
    details_expire_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    details_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class EvalResult(Base):
    """One result of a subject (design sections 3, 5, 6), never updated: the ``served`` one (written in ``_on_terminal``
    from the outcome row; ``artifact_keys`` ``{revision_id}`` or ``{message_id}``) or an ``extra`` one (a redo's
    write-back; ``eval/live/...`` keys, its job in ``job_id``). ``content_digest`` is what a mark binds to; unknown tokens
    are null, never 0."""

    __tablename__ = "eval_results"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_eval_results_job_id"),
        CheckConstraint(_in("origin", EVAL_RESULT_ORIGINS), name="ck_eval_results_origin"),
        CheckConstraint("origin <> 'served' OR job_id IS NULL", name="ck_eval_results_served_job"),
        CheckConstraint(_in("status", EVAL_RESULT_STATUSES), name="ck_eval_results_status"),
        CheckConstraint(_in("outcome_class", OUTCOME_CLASSES), name="ck_eval_results_outcome_class"),
        CheckConstraint(_in("check_status", OUTCOME_CHECK_STATUSES), name="ck_eval_results_check_status"),
        CheckConstraint(f"calls >= 0 AND {_EVAL_COUNTS}", name="ck_eval_results_counts"),
        Index("ix_eval_results_subject", "subject_id"),
        Index("uq_eval_results_served", "subject_id", unique=True, postgresql_where=text("origin = 'served'")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("eval_subjects.id", ondelete="CASCADE"), nullable=False)
    origin: Mapped[str] = mapped_column(String(10), nullable=False)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("eval_jobs.id", ondelete="SET NULL"))  # null for served
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    config_version: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[str | None] = mapped_column(String(30))
    model_id: Mapped[str | None] = mapped_column(String(120))
    model_id_reported: Mapped[str | None] = mapped_column(String(120))
    # E5 (B24): every id the producer's ok calls reported, sorted (``model_id_reported`` is it when there is one)
    model_ids_reported: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    prompt_versions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    outcome_class: Mapped[str] = mapped_column(String(20), nullable=False)
    check_status: Mapped[str] = mapped_column(String(20), default="not_applicable", server_default="not_applicable", nullable=False)
    check_numbers: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)  # counts, scope, codes
    content_digest: Mapped[str | None] = mapped_column(String(64))
    artifact_keys: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    tokens_unknown: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    wall_ms: Mapped[int | None] = mapped_column(Integer)
    produced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _created()


class EvalDetail(Base):
    """Content kept for a while (design section 3): a subject's captured ``inputs`` (verbatim, read only by the redo, never
    returned by a route), a result's ``check_report`` (numbers and codes), a ``mark_comment``, and E5's ``review_text`` /
    ``packet``. The only evaluation rows E6 deletes."""

    __tablename__ = "eval_details"
    __table_args__ = (
        CheckConstraint(_in("kind", EVAL_DETAIL_KINDS), name="ck_eval_details_kind"),
        Index("ix_eval_details_subject_kind", "subject_id", "kind"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("eval_subjects.id", ondelete="CASCADE"), nullable=False)
    result_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("eval_results.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(14), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()


class ScoreEvent(Base):
    """One score event (design section 3), **append-only**: never updated or deleted under ``app/`` (a grep test). An event of
    a result copies the result's kind, policy, origin, production time and model identity, so scores survive expiry, a
    removed configuration and a reload from ``eval-scores/``; readers group on ``result_key`` / ``subject_key``, never on
    ``result_id`` (null for a reset and after a reload). ``wall_ms`` rides on ``outcome`` events (the live figures' median
    time, which a reload must restore). A ``reset`` names no result and carries its reason. A ``review`` (scoring E5) also
    copies the producer's configured ``model_id`` and every id it reported (``model_ids_reported``, B24) and carries its
    reviewer's identity and packet mode
    (``ck_score_events_reviewer``); whether it counts is decided when scores are read (``review_rules.counted``)."""

    __tablename__ = "score_events"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_score_events_idempotency_key"),
        CheckConstraint(_in("event_type", SCORE_EVENT_TYPES), name="ck_score_events_event_type"),
        CheckConstraint(_in("kind", EVAL_KINDS), name="ck_score_events_kind"),
        CheckConstraint(f"origin IS NULL OR {_in('origin', EVAL_RESULT_ORIGINS)}", name="ck_score_events_origin"),
        CheckConstraint(f"execution_policy IS NULL OR {_in('execution_policy', EXECUTION_POLICIES)}", name="ck_score_events_policy"),
        CheckConstraint(f"status IS NULL OR {_in('status', EVAL_RESULT_STATUSES)}", name="ck_score_events_status"),
        CheckConstraint(f"outcome_class IS NULL OR {_in('outcome_class', OUTCOME_CLASSES)}", name="ck_score_events_outcome_class"),
        CheckConstraint(f"check_status IS NULL OR {_in('check_status', OUTCOME_CHECK_STATUSES)}", name="ck_score_events_check_status"),
        CheckConstraint(f"mark_value IS NULL OR {_in('mark_value', SCORE_MARK_VALUES)}", name="ck_score_events_mark_value"),
        CheckConstraint(f"verdict IS NULL OR {_in('verdict', SCORE_VERDICTS)}", name="ck_score_events_verdict"),
        CheckConstraint(_SCORE_RESET_TIE, name="ck_score_events_reset"),
        CheckConstraint("event_type <> 'outcome' OR (status IS NOT NULL AND outcome_class IS NOT NULL)", name="ck_score_events_outcome"),
        CheckConstraint("event_type <> 'check' OR check_status IS NOT NULL", name="ck_score_events_check"),
        CheckConstraint("(event_type = 'mark') = (mark_value IS NOT NULL) AND (supersedes_id IS NULL OR event_type = 'mark')",
                        name="ck_score_events_mark"),
        CheckConstraint("verdict IS NULL OR event_type = 'review'", name="ck_score_events_review"),
        CheckConstraint("reason IS NULL OR char_length(reason) BETWEEN 1 AND 500", name="ck_score_events_reason"),
        CheckConstraint(_EVAL_COUNTS, name="ck_score_events_counts"),
        _optional_actor_check("author", "ck_score_events_author"),
        CheckConstraint(f"packet_mode IS NULL OR {_in('packet_mode', PACKET_MODES)}", name="ck_score_events_packet_mode"),
        CheckConstraint(_SCORE_REVIEWER_TIE, name="ck_score_events_reviewer"),
        Index("ix_score_events_kind_produced", "kind", "result_produced_at"),
        Index("ix_score_events_result_key", "result_key", "event_type", "occurred_at"),
        Index("ix_score_events_occurred", "occurred_at"),
        Index("ix_score_events_result", "result_id"),
        Index("ix_score_events_reviewer", "reviewer_config_id", "reviewer_config_version"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    event_type: Mapped[str] = mapped_column(String(10), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    # clock_timestamp(): the statement's time, so one transaction's events still order (the export's watermark reads it)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    result_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("eval_results.id", ondelete="SET NULL"))
    result_key: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # the result's id as a plain value
    subject_key: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # the subject's id as a plain value
    origin: Mapped[str | None] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    execution_policy: Mapped[str | None] = mapped_column(String(10))
    result_produced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # the window applies to it
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # a plain copy: survives the configuration's removal
    config_version: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[str | None] = mapped_column(String(30))
    model_id: Mapped[str | None] = mapped_column(String(120))  # E5: the producer's configured id (review events)
    model_id_reported: Mapped[str | None] = mapped_column(String(120))
    # E5 (B24): the producer's reported ids, copied from the result (review events; null on others)
    model_ids_reported: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    status: Mapped[str | None] = mapped_column(String(10))
    outcome_class: Mapped[str | None] = mapped_column(String(20))
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    wall_ms: Mapped[int | None] = mapped_column(Integer)
    check_status: Mapped[str | None] = mapped_column(String(20))
    check_scope: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    mark_value: Mapped[str | None] = mapped_column(String(16))
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("score_events.id", ondelete="SET NULL"))
    author_kind: Mapped[str | None] = mapped_column(String(10))
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    verdict: Mapped[str | None] = mapped_column(String(10))  # E5
    reviewer_config_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # E5
    reviewer_config_version: Mapped[int | None] = mapped_column(Integer)  # E5
    reviewer_prompt_version: Mapped[str | None] = mapped_column(String(40))  # E5
    reviewer_provider: Mapped[str | None] = mapped_column(String(30))  # E5
    reviewer_model_id: Mapped[str | None] = mapped_column(String(120))  # E5
    reviewer_model_id_reported: Mapped[str | None] = mapped_column(String(120))  # E5: the review call's reported id
    packet_mode: Mapped[str | None] = mapped_column(String(10))  # E5
    reassessment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    reason: Mapped[str | None] = mapped_column(String(500))


class EvalExport(Base):
    """One pass of the hourly score export (design section 9), append-only: the new key under ``eval-scores/`` it wrote, the
    number of events and the newest ``occurred_at`` it held (the next pass's watermark)."""

    __tablename__ = "eval_exports"
    __table_args__ = (
        UniqueConstraint("key", name="uq_eval_exports_key"),
        CheckConstraint(_in("kind", EVAL_EXPORT_KINDS), name="ck_eval_exports_kind"),
        CheckConstraint("events >= 0", name="ck_eval_exports_events"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # String(10) before E5's reviewer_tests
    last_occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    events: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = _created()


class EvalRun(Base):
    """A benchmark run loaded from its ``benchmark-run/1`` directory (Part C, design sections 3 and 8): the index the Fixed
    ranking reads. ``id`` is the run id of ``run.json``; ``results`` the newest result line per key, numbers and codes only
    (no artifact path: artifacts stay files in the directory). ``model_config_id`` is mapped only when exactly one
    configuration has the run's provider and model id; ``recorded_config_id`` is the id the run recorded. A removal sets
    ``removed_at``; loading the directory again adds nothing."""

    __tablename__ = "eval_runs"
    __table_args__ = (
        CheckConstraint(_in("kind", EVAL_KINDS), name="ck_eval_runs_kind"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_eval_runs_policy"),
        CheckConstraint(_in("arm", EVAL_RUN_ARMS), name="ck_eval_runs_arm"),
        CheckConstraint(_in("purpose", EVAL_RUN_PURPOSES), name="ck_eval_runs_purpose"),
        CheckConstraint(_in("status", EVAL_RUN_STATUSES), name="ck_eval_runs_status"),
        CheckConstraint("k >= 0", name="ck_eval_runs_k"),
        _optional_actor_check("loader", "ck_eval_runs_loader"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)  # the run id of run.json, never generated here
    batch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # null for an imported run
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(10), nullable=False)
    arm: Mapped[str] = mapped_column(String(10), nullable=False)
    purpose: Mapped[str] = mapped_column(String(12), nullable=False)
    variant: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    recorded_config_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    config_version: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[str | None] = mapped_column(String(30))  # null for a simulated run
    model_id: Mapped[str | None] = mapped_column(String(120))
    label: Mapped[str | None] = mapped_column(String(120))
    k: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    code_version: Mapped[str | None] = mapped_column(String(80))
    code_tree_sha256: Mapped[str | None] = mapped_column(String(64))
    case_sets: Mapped[list] = mapped_column(JSONB, nullable=False)
    results: Mapped[dict] = mapped_column(JSONB, nullable=False)  # per result key
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    loader_kind: Mapped[str | None] = mapped_column(String(10))
    loader_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    loader_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvalReviewerItemSet(Base):
    """One loaded reviewer item set (scoring E5, design sections 3 and 9.1): team-owned items (P1), written once by the
    loader, never updated but for ``archived_at``. The files live under ``blob_prefix``
    (``eval-cases/reviewer/<family>/<version>/``, no ``blobs`` row). The newest unarchived set of a kind is current;
    ``counts`` is ``{right, wrong, by_class}``; ``prompt_version`` the prompt its packets were made for."""

    __tablename__ = "eval_reviewer_item_sets"
    __table_args__ = (
        UniqueConstraint("family", "version", name="uq_eval_reviewer_item_sets_family_version"),
        CheckConstraint(_in("kind", EVAL_KINDS), name="ck_eval_reviewer_item_sets_kind"),
        _optional_actor_check("loader", "ck_eval_reviewer_item_sets_loader"),
        Index("ix_eval_reviewer_item_sets_kind_loaded", "kind", "loaded_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    family: Mapped[str] = mapped_column(String(60), nullable=False)
    version: Mapped[str] = mapped_column(String(40), nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(40), nullable=False)
    counts: Mapped[dict] = mapped_column(JSONB, nullable=False)
    blob_prefix: Mapped[str] = mapped_column(String(200), nullable=False)
    loader_kind: Mapped[str | None] = mapped_column(String(10))
    loader_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    loader_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvalReviewerTest(Base):
    """One reviewer test (scoring E5, design sections 3 and 9.2-9.4) of an identity: kind, configuration, ``config_version``,
    prompt version, packet mode. ``id`` is the ``run_id`` of its item jobs. ``running`` until the closer writes the status,
    the numbers of ``review_rules.score_test`` and ``finished_at`` together (``ck_eval_reviewer_tests_closed``); one running
    test per identity (``uq_eval_reviewer_tests_running``). The newest ``passed`` / ``failed`` test of an identity is its
    qualification; ``incomplete`` and ``cancelled`` qualify nothing, ``text`` tests are never read by counting.
    ``config_id`` / ``item_set_id`` are ``SET NULL`` beside the copies ``provider``, ``model_id``, ``item_set_sha256``.
    A ``manual`` test names its actor, an ``auto`` one none."""

    __tablename__ = "eval_reviewer_tests"
    __table_args__ = (
        CheckConstraint(_in("kind", EVAL_KINDS), name="ck_eval_reviewer_tests_kind"),
        CheckConstraint(_in("packet_mode", PACKET_MODES), name="ck_eval_reviewer_tests_packet_mode"),
        CheckConstraint(_in('"trigger"', REVIEWER_TEST_TRIGGERS), name="ck_eval_reviewer_tests_trigger"),
        CheckConstraint(_in("status", REVIEWER_TEST_STATUSES), name="ck_eval_reviewer_tests_status"),
        CheckConstraint(_REVIEWER_TEST_CLOSED, name="ck_eval_reviewer_tests_closed"),
        CheckConstraint(_REVIEWER_TEST_COUNTS, name="ck_eval_reviewer_tests_counts"),
        CheckConstraint(_REVIEWER_TEST_TRIGGER_ACTOR, name="ck_eval_reviewer_tests_trigger_actor"),
        _optional_actor_check("actor", "ck_eval_reviewer_tests_actor"),
        Index("uq_eval_reviewer_tests_running", "kind", "config_id", "config_version", "reviewer_prompt_version",
              "packet_mode", unique=True, postgresql_where=text("status = 'running'")),
        Index("ix_eval_reviewer_tests_identity", "kind", "config_id", "config_version", "reviewer_prompt_version",
              "packet_mode", "finished_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    config_version: Mapped[int] = mapped_column(Integer, nullable=False)
    reviewer_prompt_version: Mapped[str] = mapped_column(String(40), nullable=False)
    packet_mode: Mapped[str] = mapped_column(String(10), nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    model_id: Mapped[str] = mapped_column(String(120), nullable=False)
    item_set_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("eval_reviewer_item_sets.id", ondelete="SET NULL"))
    item_set_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    trigger: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="running", server_default="running", nullable=False)
    items: Mapped[int] = mapped_column(Integer, nullable=False)
    wrong_items: Mapped[int | None] = mapped_column(Integer)
    wrong_caught: Mapped[int | None] = mapped_column(Integer)
    right_items: Mapped[int | None] = mapped_column(Integer)
    right_failed: Mapped[int | None] = mapped_column(Integer)
    unknown: Mapped[int | None] = mapped_column(Integer)
    invalid: Mapped[int | None] = mapped_column(Integer)
    check_items: Mapped[int | None] = mapped_column(Integer)
    check_caught: Mapped[int | None] = mapped_column(Integer)
    lower_bound: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    by_class: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # None is SQL NULL: the CHECK reads it
    rule_version: Mapped[str | None] = mapped_column(String(20))
    tokens_in: Mapped[int | None] = mapped_column(Integer)  # null = unknown, never 0
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    actor_kind: Mapped[str | None] = mapped_column(String(10))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


#: An undo names the version it undid, and only an undo does (routing_settings, routing_list_versions).
_ROUTING_UNDO_TIE = "(source = 'undo') = (undo_of_version IS NOT NULL) AND (undo_of_version IS NULL OR undo_of_version > 0)"
#: An approval or a return names its proposal, and only they do (routing_list_versions; routing R4, a1c0ffee0057).
_ROUTING_PROPOSAL_TIE = "(source IN ('approval', 'return')) = (proposal_id IS NOT NULL)"


class RoutingSettings(Base):
    """Routing settings (routing R1, design section 4.1): append-only, the row with the highest ``version`` rules; an empty
    table is version 0 (no final fallback, switches off). Written only through ``services/routing_lists.py``. The final
    fallback is a configuration and its entry frozen at write (never a URL, a host, a variable name or a key).
    ``takeover_enabled`` is written since routing R2 (``write_settings``) and frozen by new roots (bundle version 2);
    ``proposals_enabled`` and ``quiet_period_s`` are written since routing R4 (``write_settings``; the hourly proposal
    check reads them, ``services/routing_proposals.py``); ``hang_cover_enabled`` (routing R2 part B, migration
    a1c0ffee0054) is written since part B, frozen by new roots and copied by every write."""

    __tablename__ = "routing_settings"
    __table_args__ = (
        UniqueConstraint("version", name="uq_routing_settings_version"),
        CheckConstraint("version > 0", name="ck_routing_settings_version"),
        CheckConstraint("final_fallback_entry IS NULL OR jsonb_typeof(final_fallback_entry) = 'object'",
                        name="ck_routing_settings_fallback_entry"),
        CheckConstraint("quiet_period_s IS NULL OR quiet_period_s BETWEEN 3600 AND 2592000", name="ck_routing_settings_quiet_period"),
        CheckConstraint(_in("source", ROUTING_SETTINGS_SOURCES), name="ck_routing_settings_source"),
        CheckConstraint(_ROUTING_UNDO_TIE, name="ck_routing_settings_undo"),
        CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="ck_routing_settings_reason"),
        _optional_actor_check("author", "ck_routing_settings_author"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    final_fallback_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    # none_as_null: "no final fallback" is SQL NULL, not the JSON value null (which ck_routing_settings_fallback_entry refuses)
    final_fallback_entry: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    takeover_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    proposals_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    quiet_period_s: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    undo_of_version: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    author_kind: Mapped[str | None] = mapped_column(String(10))
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()
    # Routing R2 part B (hang cover, a1c0ffee0054): added after created_at, as the migration appends it.
    hang_cover_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)


class RoutingListVersion(Base):
    """One version of a routed kind's allowed list (routing R1, design section 4.1), append-only; the kind's highest
    ``version`` rules and a kind with no row is version 0 (no list). ``entries`` is the whole ordered list as full entries
    frozen at write (``services/routing_lists.entry_of``); position = index + 1. ``kind`` has no foreign key (history never
    cascades). An ``approval`` / ``return`` version names its proposal and only such a version does
    (``ck_routing_list_versions_proposal``, routing R4, a1c0ffee0057); the key is NO ACTION: proposals are never
    deleted."""

    __tablename__ = "routing_list_versions"
    __table_args__ = (
        UniqueConstraint("kind", "version", name="uq_routing_list_versions_kind_version"),
        CheckConstraint(_in("kind", ROUTING_KINDS), name="ck_routing_list_versions_kind"),
        CheckConstraint("version > 0", name="ck_routing_list_versions_version"),
        CheckConstraint("CASE WHEN jsonb_typeof(entries) = 'array' THEN jsonb_array_length(entries) <= 32 ELSE false END",
                        name="ck_routing_list_versions_entries"),
        CheckConstraint(_in("source", ROUTING_LIST_SOURCES), name="ck_routing_list_versions_source"),
        CheckConstraint(_ROUTING_UNDO_TIE, name="ck_routing_list_versions_undo"),
        CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="ck_routing_list_versions_reason"),
        _optional_actor_check("author", "ck_routing_list_versions_author"),
        CheckConstraint(_ROUTING_PROPOSAL_TIE, name="ck_routing_list_versions_proposal"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    entries: Mapped[list] = mapped_column(JSONB, nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("routing_proposals.id", name="fk_routing_list_versions_proposal"))
    undo_of_version: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    author_kind: Mapped[str | None] = mapped_column(String(10))
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()


#: The checks of routing_proposals (the same texts as migration a1c0ffee0057; its test compares them).
_ROUTING_PROPOSAL_VERSIONS = "current_config_version > 0 AND proposed_config_version > 0 AND list_version > 0"
_ROUTING_PROPOSAL_MODELS = "jsonb_typeof(current_model) = 'object' AND jsonb_typeof(proposed_model) = 'object'"
_ROUTING_PROPOSAL_EVIDENCE = "jsonb_typeof(evidence) = 'object' AND char_length(evidence_hash) = 64"
_ROUTING_PROPOSAL_CLOSED = "(status = 'open') = (closed_at IS NULL)"
_ROUTING_PROPOSAL_CLOSED_REASON = "(status IN ('superseded', 'withdrawn')) = (closed_reason IS NOT NULL)"
_ROUTING_PROPOSAL_ANSWER = (
    "CASE WHEN status IN ('approved', 'declined') THEN answered_at IS NOT NULL AND answered_by_kind IS NOT NULL "
    "AND char_length(COALESCE(answer_reason, '')) BETWEEN 1 AND 500 AND quiet_until IS NOT NULL "
    "ELSE answered_at IS NULL AND answered_by_kind IS NULL AND answer_reason IS NULL AND quiet_until IS NULL END")
_ROUTING_PROPOSAL_APPROVED = (
    "CASE WHEN status = 'approved' THEN COALESCE(approved_list_version > list_version, false) "
    "AND COALESCE(jsonb_typeof(recheck) = 'object', false) "
    "ELSE approved_list_version IS NULL AND recheck IS NULL END")
_ROUTING_PROPOSAL_CHECK_COUNTS = "duration_ms >= 0 AND recorded >= 0 AND closed >= 0 AND finished_at >= started_at"


class RoutingProposal(Base):
    """One proposal (routing R4, design section 3) to make ``proposed_config_id`` first on ``kind``'s allowed list
    (``change``), or to give the place back to the configuration an approval moved down (``return``). The deciding
    ranking is ``source`` (fixed or live) under ``policy``; both configurations are frozen at creation with their
    versions and ``{label, provider, model_id}`` (the keys are ``SET NULL``, the copies stay); ``list_version`` is the
    list the rule ran against; ``evidence`` is frozen and ``evidence_hash`` is its sha256. ``open`` until approved or
    declined (both with an actor, a reason, ``answered_at`` and ``quiet_until``), ``superseded`` or ``withdrawn`` (both
    with ``closed_reason``); an approval also stores the list version it wrote and the ``recheck`` (never hashed). One
    open proposal per kind (``uq_routing_proposals_open``); never deleted (``routing_list_versions.proposal_id`` names
    it)."""

    __tablename__ = "routing_proposals"
    __table_args__ = (
        CheckConstraint(_in("kind", ROUTING_KINDS), name="ck_routing_proposals_kind"),
        CheckConstraint(_in("type", ROUTING_PROPOSAL_TYPES), name="ck_routing_proposals_type"),
        CheckConstraint(_in("policy", EXECUTION_POLICIES), name="ck_routing_proposals_policy"),
        CheckConstraint(_in("source", ROUTING_PROPOSAL_SOURCES), name="ck_routing_proposals_source"),
        CheckConstraint(_in("status", ROUTING_PROPOSAL_STATUSES), name="ck_routing_proposals_status"),
        CheckConstraint(_ROUTING_PROPOSAL_VERSIONS, name="ck_routing_proposals_versions"),
        CheckConstraint(_ROUTING_PROPOSAL_MODELS, name="ck_routing_proposals_models"),
        CheckConstraint(_ROUTING_PROPOSAL_EVIDENCE, name="ck_routing_proposals_evidence"),
        CheckConstraint(_ROUTING_PROPOSAL_CLOSED, name="ck_routing_proposals_closed"),
        CheckConstraint(_ROUTING_PROPOSAL_CLOSED_REASON, name="ck_routing_proposals_closed_reason"),
        CheckConstraint(_ROUTING_PROPOSAL_ANSWER, name="ck_routing_proposals_answer"),
        CheckConstraint(_ROUTING_PROPOSAL_APPROVED, name="ck_routing_proposals_approved"),
        _optional_actor_check("answered_by", "ck_routing_proposals_answered_by"),
        Index("uq_routing_proposals_open", "kind", unique=True, postgresql_where=text("status = 'open'")),
        Index("ix_routing_proposals_kind_created", "kind", "created_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    type: Mapped[str] = mapped_column(String(10), nullable=False)
    policy: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    current_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    current_config_version: Mapped[int] = mapped_column(Integer, nullable=False)
    current_model: Mapped[dict] = mapped_column(JSONB, nullable=False)
    proposed_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    proposed_config_version: Mapped[int] = mapped_column(Integer, nullable=False)
    proposed_model: Mapped[dict] = mapped_column(JSONB, nullable=False)
    list_version: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="open", server_default="open", nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_reason: Mapped[str | None] = mapped_column(String(40))
    answered_by_kind: Mapped[str | None] = mapped_column(String(10))
    answered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    answered_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    answer_reason: Mapped[str | None] = mapped_column(String(500))
    quiet_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_list_version: Mapped[int | None] = mapped_column(Integer)
    recheck: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # None is SQL NULL: the CHECK reads it
    created_at: Mapped[datetime] = _created()


class RoutingProposalCheck(Base):
    """One hourly proposal check that ran (routing R4, design sections 3 and 6.4): start, finish, duration, proposals
    recorded and closed, and ``outcomes`` (codes and ids per kind). The newest ``started_at`` is the deployment-wide
    "once an hour" marker and the view's "last check". No row while off, disabled, locked or not due; never pruned in
    R4."""

    __tablename__ = "routing_proposal_checks"
    __table_args__ = (
        CheckConstraint(_ROUTING_PROPOSAL_CHECK_COUNTS, name="ck_routing_proposal_checks_counts"),
        CheckConstraint("jsonb_typeof(outcomes) = 'object'", name="ck_routing_proposal_checks_outcomes"),
        Index("ix_routing_proposal_checks_started", "started_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    closed: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    outcomes: Mapped[dict] = mapped_column(JSONB, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # Set when an agent (not a person) performed the action.
    agent_id: Mapped[uuid.UUID | None] = _agent_col()
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(80), nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = _created()


# ---------------------------------------------------------------------------
# Project management layer (docs/archive/project-task-asset-design.zh-CN.md, P1–P2)
# ---------------------------------------------------------------------------


class ProjectMilestone(Base):
    """Ordered stage of a project. Advanced only by an approved milestone review (P4)."""

    __tablename__ = "project_milestones"
    __table_args__ = (
        UniqueConstraint("project_id", "seq", name="uq_milestones_project_seq"),
        CheckConstraint(_in("status", MILESTONE_STATUSES), name="ck_project_milestones_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # Stage deliverable requirements, a closed rule: {"required_asset_types": ["quote", ...]}.
    requirements: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", server_default="open", nullable=False)
    accepted_review_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("milestone_reviews.id", ondelete="SET NULL", use_alter=True, name="fk_milestones_accepted_review")
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_at: Mapped[datetime] = _created()


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_tasks_project_number"),
        CheckConstraint(_in("status", TASK_STATUSES), name="ck_tasks_status"),
        CheckConstraint(_in("priority", TASK_PRIORITIES), name="ck_tasks_priority"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    objective: Mapped[str] = mapped_column(Text, default="", nullable=False)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    milestone_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("project_milestones.id", ondelete="SET NULL"))
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"))
    priority: Mapped[str] = mapped_column(String(20), default="normal", nullable=False)
    # Required for its milestone's stage review (P4); optional tasks never block advancement.
    required: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="todo", nullable=False)
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    start_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_baseline_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("task_baseline_snapshots.id", ondelete="SET NULL", use_alter=True, name="fk_tasks_current_baseline")
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class TaskCollaborator(Base):
    __tablename__ = "task_collaborators"
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    __table_args__ = (CheckConstraint("predecessor_id <> successor_id", name="ck_task_dependencies_self"),)
    predecessor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    successor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)


class AcceptanceCriterion(Base):
    """A condition for task acceptance. rule_spec is a closed, explainable rule
    (asset types, required approvals, estimate/simulation policy, consistency
    slot); it never contains executable user code."""

    __tablename__ = "acceptance_criteria"
    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    allowed_types: Mapped[list[str]] = mapped_column(ARRAY(String(30)), default=list, nullable=False)
    rule_spec: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    manual_required: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = _created()


class Asset(Base):
    """Catalogue entry for one engineering object. Content lives in the
    specialised tables; versions map one-to-one onto specialised rows."""

    __tablename__ = "assets"
    __table_args__ = (CheckConstraint(_in("type", ASSET_TYPES), name="ck_assets_type"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    type: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"), index=True)
    file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("files.id", ondelete="SET NULL"), unique=True)
    # Stable key for "one asset per part and type" (e.g. part:<id>:part_model) or file:<id>.
    natural_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    source_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssetVersion(Base):
    __tablename__ = "asset_versions"
    __table_args__ = (
        UniqueConstraint("asset_id", "version_no", name="uq_asset_versions_asset_no"),
        CheckConstraint(_in("availability", ASSET_AVAILABILITY), name="ck_asset_versions_availability"),
        CheckConstraint(_in("publish_state", ASSET_PUBLISH), name="ck_asset_versions_publish"),
        # Each work package that adds a target column appends it here and in its migration (W6:
        # drawing_document_version_id, migration a1c0ffee0017 rebuilds the constraint from the live column list).
        CheckConstraint(
            "num_nonnulls(model_revision_id, drawing_id, process_plan_id, quote_id, file_version_id, intake_id, process_module_id, "
            "assembly_revision_id, drawing_document_version_id, assembly_drawing_id, delivery_manifest_id) = 1",
            name="ck_asset_versions_one_target",
        ),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("asset_versions.id", ondelete="SET NULL"))
    model_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id", ondelete="CASCADE"), unique=True)
    drawing_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("drawings.id", ondelete="CASCADE"), unique=True)
    process_plan_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("process_plans.id", ondelete="CASCADE"), unique=True)
    quote_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("quotes.id", ondelete="CASCADE"), unique=True)
    file_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("file_versions.id", ondelete="CASCADE"), unique=True)
    intake_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("intakes.id", ondelete="CASCADE"), unique=True)
    process_module_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("process_modules.id", ondelete="CASCADE"), unique=True)
    # W4: assembly_model assets (one asset per assembly, one version per assembly revision).
    assembly_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="CASCADE"), unique=True)
    # W8: delivery_manifest assets (one version per delivery manifest).
    delivery_manifest_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("delivery_manifests.id", ondelete="CASCADE"), unique=True)
    # W6 standalone drafting: one asset version per immutable drawing document version.
    drawing_document_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drawing_document_versions.id", ondelete="CASCADE"), unique=True)
    # W5: assembly_drawing assets (one asset per assembly, one version per drawing package version).
    assembly_drawing_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_drawings.id", ondelete="CASCADE"), unique=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    availability: Mapped[str] = mapped_column(String(20), default="ready", nullable=False)
    publish_state: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    # simulated / estimated / imported / from_failed_run / mesh_reference …
    labels: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list, nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created()


class AssetDependency(Base):
    """Immutable derivation edge, e.g. drawing D4 derived_from model R3."""

    __tablename__ = "asset_dependencies"
    __table_args__ = (CheckConstraint("from_version_id <> to_version_id", name="ck_asset_dependencies_self"),)
    from_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id", ondelete="CASCADE"), primary_key=True)
    to_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id", ondelete="CASCADE"), primary_key=True, index=True)
    relation: Mapped[str] = mapped_column(String(40), nullable=False)


class TaskBaselineSnapshot(Base):
    __tablename__ = "task_baseline_snapshots"
    __table_args__ = (
        UniqueConstraint("task_id", "seq", name="uq_task_baselines_task_seq"),
        _actor_check("adopted_by_kind", "adopted_by", "adopted_by_agent_id", "ck_task_baselines_actor"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    adopted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    adopted_by_kind: Mapped[str] = _kind_col()
    adopted_by_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    adopted_at: Mapped[datetime] = _created()


class TaskBaselineItem(Base):
    __tablename__ = "task_baseline_items"
    snapshot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task_baseline_snapshots.id", ondelete="CASCADE"), primary_key=True)
    slot_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id"), nullable=False)


class RunInputBinding(Base):
    __tablename__ = "run_input_bindings"
    __table_args__ = (UniqueConstraint("run_id", "port_key", name="uq_run_inputs_run_port"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    port_key: Mapped[str] = mapped_column(String(120), nullable=False)
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id"), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = _created()


class RunOutput(Base):
    __tablename__ = "run_outputs"
    __table_args__ = (UniqueConstraint("node_run_id", "output_key", "asset_version_id", name="uq_run_outputs_idempotent"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    node_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("node_runs.id", ondelete="CASCADE"), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    output_key: Mapped[str] = mapped_column(String(60), nullable=False)
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = _created()


class TaskDeliverableDraft(Base):
    __tablename__ = "task_deliverable_drafts"
    __table_args__ = (
        UniqueConstraint("task_id", "asset_version_id", name="uq_deliverables_task_version"),
        _actor_check("selected_by_kind", "selected_by", "selected_by_agent_id", "ck_deliverables_actor"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id"), nullable=False)
    criterion_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid), default=list, nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    selected_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    selected_by_kind: Mapped[str] = _kind_col()
    selected_by_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    selected_at: Mapped[datetime] = _created()


class TaskSubmission(Base):
    """Immutable acceptance submission: frozen criteria, versions, checks."""

    __tablename__ = "task_submissions"
    __table_args__ = (
        UniqueConstraint("task_id", "seq", name="uq_submissions_task_seq"),
        CheckConstraint(_in("status", SUBMISSION_STATUSES), name="ck_submissions_status"),
        Index("uq_submissions_one_pending", "task_id", unique=True, postgresql_where=text("status = 'pending'")),
        _actor_check("submitted_by_kind", "submitted_by", "submitted_by_agent_id", "ck_submissions_actor"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    baseline_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_baseline_snapshots.id"))
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    submitted_by_kind: Mapped[str] = _kind_col()
    submitted_by_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    submitted_at: Mapped[datetime] = _created()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SubmissionItem(Base):
    __tablename__ = "submission_items"
    id: Mapped[uuid.UUID] = _uuid_pk()
    submission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task_submissions.id", ondelete="CASCADE"), nullable=False, index=True)
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id"), nullable=False)
    criterion_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("acceptance_criteria.id", ondelete="SET NULL"))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    check_result: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)


class ApprovalRequest(Base):
    """A pending decision on an exact target version (asset version or task
    submission). Engineering requests may come from a human_review node."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(_in("kind", REQUEST_KINDS), name="ck_approval_requests_kind"),
        CheckConstraint(_in("status", REQUEST_STATUSES), name="ck_approval_requests_status"),
        CheckConstraint("num_nonnulls(asset_version_id, submission_id, milestone_review_id) = 1", name="ck_approval_requests_one_target"),
        Index("ix_approval_requests_inbox", "project_id", "status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(20))  # design / process / quote for engineering requests
    asset_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("asset_versions.id"))
    submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_submissions.id", ondelete="CASCADE"))
    milestone_review_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("milestone_reviews.id", ondelete="CASCADE"))
    target_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(40), default="policy-2026.10-1", nullable=False)
    # NULL = any member whose role may decide this stage (engineering requests from runs).
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalDecision(Base):
    """Append-only decision record."""

    __tablename__ = "approval_decisions"
    __table_args__ = (_actor_check("actor_kind", "actor_id", "actor_agent_id", "ck_approval_decisions_actor"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    request_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("approval_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    actor_kind: Mapped[str] = _kind_col()
    actor_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    target_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Collaboration (design §4 C05): [{criterion_id, result: pass|fail|unknown, reason, evidence_asset_version_ids}]
    criterion_decisions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    created_at: Mapped[datetime] = _created()


class ImpactNotice(Base):
    __tablename__ = "impact_notices"
    __table_args__ = (CheckConstraint(_in("status", ("open", "resolved", "dismissed")), name="ck_impact_notices_status"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_submissions.id", ondelete="SET NULL"))
    from_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_baseline_snapshots.id", ondelete="SET NULL"))
    to_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_baseline_snapshots.id", ondelete="SET NULL"))
    # Stage-level impact (P4): a reopened task or stage affecting an accepted review.
    milestone_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("project_milestones.id", ondelete="SET NULL"))
    milestone_review_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("milestone_reviews.id", ondelete="SET NULL"))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), default="warning", nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    resolution_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = _created()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------------------
# P3 / P4: stage reviews, process modules, outbox (docs/archive/project-task-asset-design.zh-CN.md)
# ---------------------------------------------------------------------------


class MilestoneReview(Base):
    """Immutable stage review: the frozen set of accepted task submissions
    (plus extra stage deliverables) a stage advancement is based on."""

    __tablename__ = "milestone_reviews"
    __table_args__ = (
        UniqueConstraint("milestone_id", "seq", name="uq_milestone_reviews_seq"),
        CheckConstraint(_in("status", REVIEW_STATUSES), name="ck_milestone_reviews_status"),
        Index("uq_milestone_reviews_one_pending", "milestone_id", unique=True, postgresql_where=text("status = 'pending'")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    milestone_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("project_milestones.id", ondelete="CASCADE"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    submitted_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    submitted_at: Mapped[datetime] = _created()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MilestoneReviewItem(Base):
    __tablename__ = "milestone_review_items"
    __table_args__ = (
        CheckConstraint(_in("kind", ("task_submission", "extra_asset")), name="ck_milestone_review_items_kind"),
        CheckConstraint("num_nonnulls(submission_id, asset_version_id) >= 1", name="ck_milestone_review_items_target"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    review_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("milestone_reviews.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_submissions.id"), index=True)
    asset_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("asset_versions.id"))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class ProcessModule(Base):
    """Immutable version content of a reusable process module asset (design §6.1, §9.3).
    Documentation only in this version: applicability, parameters, steps and
    validation scope are explicit; nothing here is executed."""

    __tablename__ = "process_modules"
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # {"materials": [...], "size_range_mm": {"max": [x, y, z], "min": [x, y, z]?}, "equipment": [...], "prerequisites": "", "limitations": ""}
    applicability: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    parameters: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    steps: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    # {"scope": "...", "evidence": "...", "validated_plan_ids": [...]}
    validation: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    source_plan_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("process_plans.id", ondelete="SET NULL"))
    source_steps: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class OutboxEvent(Base):
    """Durable event written in the same transaction as the change it reports
    (design §10.3). A dispatcher turns events into notifications idempotently;
    a failed dispatch never undoes the change."""

    __tablename__ = "outbox_events"
    __table_args__ = (
        Index("ix_outbox_events_pending", "processed_at", "created_at"),
        CheckConstraint("(kind = 'ai.operation.completed' AND ai_operation_id IS NOT NULL AND ai_generation IS NOT NULL AND ai_generation > 0 "
                        "AND ai_event_seq IS NOT NULL AND ai_event_seq > 0 AND ai_phase IS NOT NULL AND ai_phase IN ('terminal','applied','undone') AND "
                        "ai_wake_state IS NOT NULL AND ai_wake_state IN ('pending','assigned','consumed','suppressed','delivery_failed','legacy_consumed')) OR "
                        "(kind <> 'ai.operation.completed' AND ai_operation_id IS NULL AND ai_generation IS NULL "
                        "AND ai_event_seq IS NULL AND ai_phase IS NULL AND ai_wake_state IS NULL "
                        "AND ai_wake_turn_id IS NULL AND ai_notice_seq IS NULL AND ai_consumed_at IS NULL)",
                        name="ck_outbox_events_ai_shape"),
        Index("uq_outbox_ai_generation_phase", "ai_operation_id", "ai_generation", "ai_phase", unique=True,
              postgresql_where=text("kind = 'ai.operation.completed'")),
        Index("uq_outbox_ai_sequence", "ai_operation_id", "ai_event_seq", unique=True,
              postgresql_where=text("kind = 'ai.operation.completed'")),
        Index("ix_outbox_ai_pending", "kind", "ai_wake_state", "created_at", "id"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    # Frozen service events retain their inputs without consuming retry attempts.
    deferred_feature: Mapped[str | None] = mapped_column(String(40))
    deferred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ai_operation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_operations.id", ondelete="CASCADE"), index=True)
    ai_generation: Mapped[int | None] = mapped_column(Integer)
    ai_event_seq: Mapped[int | None] = mapped_column(Integer)
    ai_phase: Mapped[str | None] = mapped_column(String(20))
    ai_wake_state: Mapped[str | None] = mapped_column(String(30))
    ai_wake_turn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_operations.id", ondelete="SET NULL"), index=True)
    ai_notice_seq: Mapped[int | None] = mapped_column(Integer)
    ai_consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("event_id", "user_id", name="uq_notifications_event_user"),
        Index("ix_notifications_inbox", "user_id", "read_at", "created_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("outbox_events.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    link: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = _created()
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------------------
# Agent collaboration workflow (.trellis/tasks/archive/2026-10/10-08-agent-collaboration/design.md §2)
# ---------------------------------------------------------------------------


class AgentProfile(Base):
    """Project-scoped agent: purpose, model, allowed tools, execution modes,
    knowledge scope and budget limits (design §3.2). Running instances keep
    their own snapshot (collaboration_runs.role_snapshots); editing a profile
    never changes them."""

    __tablename__ = "agent_profiles"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_agent_profiles_project_name"),
        CheckConstraint(_in("purpose", AGENT_PURPOSES), name="ck_agent_profiles_purpose"),
        CheckConstraint(_in("runtime", AGENT_RUNTIMES), name="ck_agent_profiles_runtime"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    purpose: Mapped[str] = mapped_column(String(20), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    role_prompt: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    # NULL = the default model config at run time; never a credential.
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    allowed_tools: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list, server_default="{}", nullable=False)
    execution_modes: Mapped[list[str]] = mapped_column(ARRAY(String(20)), default=list, server_default="{}", nullable=False)
    knowledge_scope: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # {max_steps, max_duration_s, max_attempts, max_reworks, max_cost_fen|null} (services.agent_profiles.AgentLimits)
    limits: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # {in_fen_per_1k, out_fen_per_1k}; NULL = cost unknown (never shown as 0).
    pricing: Mapped[dict | None] = mapped_column(JSONB)
    # New profiles use native/tool_agent with closed options (services.agent_profiles.RUNTIME_OPTIONS).
    # workspace_agent and its saved options remain readable for historical records.
    runtime: Mapped[str] = mapped_column(String(20), default="native", server_default="native", nullable=False)
    runtime_options: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CollaborationDraft(Base):
    """Planning state of a collaboration workflow (one per kind=collaboration
    workflow): the demand, mode, default actors, fixed inputs, missing facts
    and validation errors. Started instances never follow the draft."""

    __tablename__ = "collaboration_drafts"
    __table_args__ = (
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_collab_drafts_policy"),
        CheckConstraint(_in("execution_mode", EXECUTION_MODES), name="ck_collab_drafts_mode"),
        CheckConstraint(_in("planning_source", PLANNING_SOURCES), name="ck_collab_drafts_source"),
        CheckConstraint(_in("executor_kind", ACTOR_KINDS), name="ck_collab_drafts_executor_kind"),
        CheckConstraint(_in("reviewer_kind", ACTOR_KINDS), name="ck_collab_drafts_reviewer_kind"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), unique=True, nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    demand: Mapped[str] = mapped_column(Text, default="", nullable=False)
    execution_mode: Mapped[str] = mapped_column(String(20), nullable=False)
    # Chosen before planning; changing it makes a new draft version and re-plans (architecture §3).
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    planning_source: Mapped[str] = mapped_column(String(10), default="ai", server_default="ai", nullable=False)
    planner_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    # Default executor / final reviewer for every node (per-node overrides live in the graph params).
    executor_kind: Mapped[str] = _kind_col()
    executor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    executor_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    reviewer_kind: Mapped[str] = _kind_col()
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewer_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    pre_reviewer_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"))
    # [{slot_key, asset_version_id, content_hash, label}]
    fixed_inputs: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    knowledge_item_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid), default=list, server_default="{}", nullable=False)
    # [{field, question, node_id|null}] — facts the planner could not find; the draft cannot start while any exist.
    missing_information: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    validation_errors: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Turbo (W7): values the planner adopted instead of asking (policy.Assumption dumps); frozen into the run contract.
    assumptions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Last planning record: {provider, model_id, simulated, ai_call_ids, summary, at}
    planning: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    ready_to_start: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class CollaborationRun(Base):
    """Collaboration instance metadata, one-to-one with a workflow run: the
    frozen mode and contract, role snapshots, pause / fork control and the
    archive state (design §2.2, §3.5)."""

    __tablename__ = "collaboration_runs"
    __table_args__ = (
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_collab_runs_policy"),
        UniqueConstraint("project_id", "idempotency_key", name="uq_collab_runs_idempotency"),
        CheckConstraint(_in("execution_mode", EXECUTION_MODES), name="ck_collab_runs_mode"),
        CheckConstraint(_in("archive_status", ARCHIVE_STATUSES), name="ck_collab_runs_archive"),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflows.id", ondelete="SET NULL"))
    template_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_template_versions.id", ondelete="SET NULL"))
    draft_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("collaboration_drafts.id", ondelete="SET NULL"))
    execution_mode: Mapped[str] = mapped_column(String(20), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(120))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    contract: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    contract_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # {agent_profile_id: profile snapshot incl. version} at start; profile edits never reach a running instance.
    role_snapshots: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    # Optimistic version of the control operations (pause / resume / fork).
    control_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pause_reason: Mapped[str | None] = mapped_column(Text)
    forked_from_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    fork_reason: Mapped[str | None] = mapped_column(Text)
    archive_status: Mapped[str] = mapped_column(String(20), default="none", server_default="none", nullable=False)
    archive_error: Mapped[str | None] = mapped_column(Text)
    knowledge_collection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_collections.id", ondelete="SET NULL", use_alter=True, name="fk_collab_runs_knowledge_collection")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class CollaborationNodeTask(Base):
    """One business node of a collaboration run = one Task (design §0, §3.6).
    `phase` is the node's internal stage; the business status is the Task's."""

    __tablename__ = "collaboration_node_tasks"
    __table_args__ = (
        UniqueConstraint("run_id", "node_id", name="uq_collab_node_tasks_run_node"),
        CheckConstraint(_in("phase", NODE_TASK_PHASES), name="ck_collab_node_tasks_phase"),
        CheckConstraint(_in("executor_kind", ACTOR_KINDS), name="ck_collab_node_tasks_executor_kind"),
        CheckConstraint(_in("reviewer_kind", ACTOR_KINDS), name="ck_collab_node_tasks_reviewer_kind"),
        Index("ix_collab_node_tasks_queue", "phase", "lease_until"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(String(60), nullable=False)
    node_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("node_runs.id", ondelete="CASCADE"), unique=True, nullable=False)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), unique=True, nullable=False)
    executor_kind: Mapped[str] = _kind_col()
    executor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    executor_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    reviewer_kind: Mapped[str] = _kind_col()
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewer_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    pre_reviewer_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    input_slots: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    output_slots: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    recipe: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    # Frozen from the executor's profile at start (design §3.9).
    limits: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    phase: Mapped[str] = mapped_column(String(20), default="blocked", server_default="blocked", nullable=False)
    blocked_reason: Mapped[dict | None] = mapped_column(JSONB)
    # {steps, duration_ms, attempts, reworks, cost_fen|null, cost_unknown} — cumulative, never reset.
    budget: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    current_submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_submissions.id", ondelete="SET NULL"))
    accepted_submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_submissions.id", ondelete="SET NULL"))
    # [{slot_key, asset_version_id, content_hash, from_node_id|null}] / [{slot_key, asset_version_id, content_hash}]
    bound_inputs: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Answers a person gave to the questions an agent was blocked on: [{question, answer, by, at}]. The next attempt's
    # state and the CAD tools receive them (as a workflow node receives its clarification answers).
    clarifications: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    formal_outputs: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AgentExecution(Base):
    """One agent attempt on a node: an execution (rework_no counts business
    reworks, attempt_no technical attempts), a pre-review or a final review.
    Results are written back only under the lease token (design §0, §3.9)."""

    __tablename__ = "agent_executions"
    __table_args__ = (
        CheckConstraint(_in("role", AGENT_EXECUTION_ROLES), name="ck_agent_executions_role"),
        CheckConstraint(_in("status", AGENT_EXECUTION_STATUSES), name="ck_agent_executions_status"),
        CheckConstraint(f"runtime IS NULL OR {_in('runtime', AGENT_RUNTIMES)}", name="ck_agent_executions_runtime"),
        Index("ix_agent_executions_node_task", "node_task_id", "created_at"),
        Index("ix_agent_executions_profile_created", "agent_profile_id", "created_at"),
        Index("ux_agent_executions_mcp_token_hash", "mcp_token_hash", unique=True, postgresql_where=text("mcp_token_hash IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    node_task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("collaboration_node_tasks.id", ondelete="CASCADE"), nullable=False)
    agent_profile_id: Mapped[uuid.UUID | None] = _agent_col()
    profile_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    rework_no: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="running", nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    steps: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    tool_calls: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    result: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[dict | None] = mapped_column(JSONB)
    # {tokens_in, tokens_out, calls, cost_fen|null, cost_unknown}
    usage: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_submissions.id", ondelete="SET NULL"))
    decision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("approval_decisions.id", ondelete="SET NULL"))
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_executions.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    # P1: the executor that ran the attempt (NULL before P1), its framework and version, its session id, and when a
    # person asked to stop it (the node is then blocked agent_stopped and the attempt's result is history only).
    runtime: Mapped[str | None] = mapped_column(String(20))
    runtime_impl: Mapped[str | None] = mapped_column(String(60))
    runtime_ref: Mapped[str | None] = mapped_column(String(200))
    stop_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Historical retired-runtime token metadata. Kept for old execution records;
    # new attempts never issue MCP tokens.
    mcp_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    mcp_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentExecutionEvent(Base):
    """One timeline event of an attempt (design §6.4): written under the lease in its own transaction, read by
    seq for the SSE stream and its resume. Payloads never hold prompts or keys; every event carries ``simulated``."""

    __tablename__ = "agent_execution_events"
    __table_args__ = (
        CheckConstraint(_in("type", AGENT_EVENT_TYPES), name="ck_agent_execution_events_type"),
        UniqueConstraint("execution_id", "seq", name="uq_agent_execution_events_seq"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    execution_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_executions.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WorkflowResource(Base):
    """A use of an exact asset version in a collaboration run: input, candidate,
    formal, failed, superseded or evidence (design §2.3, §3.10). Rows are
    immutable; losing the formal status adds a `superseded` row."""

    __tablename__ = "workflow_resources"
    __table_args__ = (
        CheckConstraint(_in("kind", RESOURCE_KINDS), name="ck_workflow_resources_kind"),
        Index("ix_workflow_resources_project_created", "project_id", "created_at", "id"),
        Index("ix_workflow_resources_run_kind", "run_id", "kind"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    node_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("collaboration_node_tasks.id", ondelete="SET NULL"))
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    agent_execution_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_executions.id", ondelete="SET NULL"))
    submission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_submissions.id", ondelete="SET NULL"))
    attempt: Mapped[int | None] = mapped_column(Integer)
    slot_key: Mapped[str | None] = mapped_column(String(80))
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id", ondelete="CASCADE"), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # "metadata" is reserved on declarative classes; the column keeps the contract name.
    meta: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}", nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    created_at: Mapped[datetime] = _created()


class KnowledgeCollection(Base):
    """Archive of one completed collaboration run (design §2.3, §4 C09)."""

    __tablename__ = "knowledge_collections"
    __table_args__ = (
        CheckConstraint(_in("status", COLLECTION_STATUSES), name="ck_knowledge_collections_status"),
        CheckConstraint(_in("index_status", INDEX_STATUSES), name="ck_knowledge_collections_index"),
        CheckConstraint(_in("created_by_kind", ACTOR_KINDS), name="ck_knowledge_collections_actor_kind"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    scope: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active", nullable=False)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_collection_versions.id", ondelete="SET NULL", use_alter=True, name="fk_knowledge_collections_current_version")
    )
    index_status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending", nullable=False)
    index_error: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_by_kind: Mapped[str] = _kind_col()
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_by_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    deprecated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeCollectionVersion(Base):
    """Immutable manifest of an archive; the same manifest never makes a new version."""

    __tablename__ = "knowledge_collection_versions"
    __table_args__ = (
        UniqueConstraint("collection_id", "version_no", name="uq_knowledge_versions_no"),
        UniqueConstraint("collection_id", "manifest_hash", name="uq_knowledge_versions_hash"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    collection_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_collections.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    manifest: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    archived_at: Mapped[datetime] = _created()


class KnowledgeItem(Base):
    """One archived resource of a manifest version; `reusable` = a currently
    valid formal output. Index state is independent of the file."""

    __tablename__ = "knowledge_items"
    __table_args__ = (
        UniqueConstraint("collection_version_id", "resource_id", name="uq_knowledge_items_version_resource"),
        CheckConstraint(_in("kind", ITEM_KINDS), name="ck_knowledge_items_kind"),
        CheckConstraint(_in("index_status", ITEM_INDEX_STATUSES), name="ck_knowledge_items_index"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    collection_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_collection_versions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    resource_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_resources.id", ondelete="SET NULL"))
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id", ondelete="CASCADE"), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    node_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("collaboration_node_tasks.id", ondelete="SET NULL"))
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    slot_key: Mapped[str | None] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    reusable: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    index_status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending", nullable=False)
    extracted_text: Mapped[str | None] = mapped_column(Text)
    index_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class KnowledgeUsage(Base):
    """A reference to, or baseline adoption of, an archived item by a new task.
    Adoption fixes the source; it never carries the source's approvals."""

    __tablename__ = "knowledge_usages"
    __table_args__ = (
        CheckConstraint(_in("usage", KNOWLEDGE_USAGES), name="ck_knowledge_usages_usage"),
        CheckConstraint(_in("confirmation", USAGE_CONFIRMATIONS), name="ck_knowledge_usages_confirmation"),
        CheckConstraint(_in("used_by_kind", ACTOR_KINDS), name="ck_knowledge_usages_actor_kind"),
        Index("ix_knowledge_usages_target", "target_project_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_items.id", ondelete="CASCADE"), nullable=False, index=True)
    collection_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_collection_versions.id", ondelete="CASCADE"), nullable=False)
    asset_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("asset_versions.id", ondelete="CASCADE"), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    target_project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    target_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"))
    target_node_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("collaboration_node_tasks.id", ondelete="SET NULL"))
    target_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    slot_key: Mapped[str | None] = mapped_column(String(80))
    usage: Mapped[str] = mapped_column(String(20), nullable=False)
    baseline_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_baseline_snapshots.id", ondelete="SET NULL"))
    used_by_kind: Mapped[str] = _kind_col()
    used_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    used_by_agent_id: Mapped[uuid.UUID | None] = _agent_col()
    reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    confirmation: Mapped[str] = mapped_column(String(20), default="none", server_default="none", nullable=False)
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


# --- unified AI workspace (.trellis/tasks/archive/2026-10/10-08-ai-workspace/design.md §2) -------------
# A conversation is one person's record of work in one project (optionally a
# task). Each request message snapshots its target and references; an
# operation is one traceable request (it may start a run); a context build
# records what one model call was given. Runs, AI calls and messages keep
# their own jobs.


class AiConversation(Base):
    __tablename__ = "ai_conversations"
    __table_args__ = (Index("ix_ai_conversations_user_project", "user_id", "project_id", "last_activity_at"),
                      CheckConstraint(_in("autonomy", AI_AUTONOMY), name="ck_ai_conversations_autonomy"))
    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    # {"target_key": str | None, "references": [AiRef]} — what the next request will use.
    composer: Mapped[dict] = mapped_column(JSONB, default=lambda: {"target_key": None, "references": []},
                                           server_default=text("""'{"target_key": null, "references": []}'::jsonb"""), nullable=False)
    constraints: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    summary: Mapped[dict | None] = mapped_column(JSONB)
    summary_through_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    next_seq: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    forked_from: Mapped[dict | None] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    autonomy: Mapped[str] = mapped_column(String(20), default="confirm_task", server_default="confirm_task", nullable=False)
    # 11-05-conversation-checkpoints: the branch new messages join; folded branches stay readable.
    active_branch_key: Mapped[str] = mapped_column(String(40), default="main", server_default="main", nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AiMessage(Base):
    __tablename__ = "ai_messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_ai_messages_conversation_seq"),
        CheckConstraint(_in("role", AI_MESSAGE_ROLES), name="ck_ai_messages_role"),
        CheckConstraint(_in("kind", AI_MESSAGE_KINDS), name="ck_ai_messages_kind"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    # Request snapshot (user messages): never changed after the message is written.
    target: Mapped[dict | None] = mapped_column(JSONB)
    references: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    operation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_operations.id", ondelete="SET NULL", use_alter=True, name="fk_ai_messages_operation"))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    branch_key: Mapped[str] = mapped_column(String(40), default="main", server_default="main", nullable=False)
    created_at: Mapped[datetime] = _created()


class AiCheckpoint(Base):
    """11-05-conversation-checkpoints: one row per finished turn — the objects that turn changed, before / after."""
    __tablename__ = "ai_checkpoints"
    # One row per request message (rewritten as its operations end) or per rewind notice: upserted on this key.
    __table_args__ = (Index("ix_ai_checkpoints_conversation_seq", "conversation_id", "message_seq", unique=True),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False)
    message_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    operation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_operations.id", ondelete="SET NULL"))
    branch_key: Mapped[str] = mapped_column(String(40), default="main", server_default="main", nullable=False)
    # [{object_type, object_id, before_version_id | None (created), after_version_id | None (archived)}]
    entries: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    created_at: Mapped[datetime] = _created()


class AiEnhancement(Base):
    """11-05-prompt-enhancer: one enhancement/1 record (provenance and evaluation); never sends anything."""
    __tablename__ = "ai_enhancements"
    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    original: Mapped[str] = mapped_column(Text, nullable=False)
    # {prompt, spans, choices, scope_preview, warnings, locale, target, references, model}
    result: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # {choices: {id: value}, prompt_sent, message_seq} once a send carried this enhancement
    accepted: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()


class AiOperation(Base):
    __tablename__ = "ai_operations"
    __table_args__ = (
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_ai_operations_policy"),
        UniqueConstraint("conversation_id", "client_request_id", name="uq_ai_operations_request"),
        CheckConstraint(_in("kind", AI_OPERATION_KINDS), name="ck_ai_operations_kind"),
        CheckConstraint("generation > 0", name="ck_ai_operations_generation"),
        CheckConstraint(_in("status", AI_OPERATION_STATUSES), name="ck_ai_operations_status"),
        Index("ix_ai_operations_part_status", "part_id", "status"),
        # the evaluation fallback gate: is a user's operation live right now (app/evaluation, scoring E2)
        Index("ix_ai_operations_active_updated", "updated_at", postgresql_where=text("status IN ('pending', 'running')")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_messages.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"), index=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending", nullable=False)
    client_request_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    request: Mapped[dict] = mapped_column(JSONB, nullable=False)
    question: Mapped[dict | None] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[dict | None] = mapped_column(JSONB)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    retry_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_operations.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiDesignPlanVersion(Base):
    """Immutable AI-authored design data, separate from human source and approval."""

    __tablename__ = "ai_design_plan_versions"
    __table_args__ = (
        UniqueConstraint("plan_id", "version", name="uq_ai_design_plan_version"),
        UniqueConstraint("root_operation_id", "choice_id", name="uq_ai_design_plan_choice"),
        CheckConstraint("version > 0", name="ck_ai_design_plan_version"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    plan_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_design_plan_versions.id"))
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"), nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_conversations.id"), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    root_operation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_operations.id"), nullable=False, index=True)
    authoring_operation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_operations.id"), nullable=False)
    choice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_design_choices.id"))
    content: Mapped[dict] = mapped_column(JSONB, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance: Mapped[dict] = mapped_column(JSONB, nullable=False)
    authorization: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()


class WorkflowDesignPlanVersion(Base):
    """Immutable concept authority for one exact workflow node and original text input."""

    __tablename__ = "workflow_design_plan_versions"
    __table_args__ = (
        UniqueConstraint("plan_id", "version", name="uq_workflow_design_plan_version"),
        UniqueConstraint("node_run_id", name="uq_workflow_design_plan_node"),
        CheckConstraint("version = 1", name="ck_workflow_design_plan_version"),
        CheckConstraint("authoring_attempt > 0", name="ck_workflow_design_plan_attempt"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    plan_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id"), nullable=False, index=True)
    node_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("node_runs.id"), nullable=False)
    node_id: Mapped[str] = mapped_column(String(60), nullable=False)
    authoring_attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict] = mapped_column(JSONB, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance: Mapped[dict] = mapped_column(JSONB, nullable=False)
    authorization: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()


class AiDesignChoice(Base):
    """An immutable authenticated response to one exact design question set."""

    __tablename__ = "ai_design_choices"
    __table_args__ = (
        UniqueConstraint("root_operation_id", "client_request_id", name="uq_ai_design_choice_request"),
        UniqueConstraint("plan_version_id", name="uq_ai_design_choice_version"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    root_operation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_operations.id"), nullable=False)
    operation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_operations.id"), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    plan_version_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    client_request_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    request: Mapped[dict] = mapped_column(JSONB, nullable=False)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    parameter_overrides: Mapped[list] = mapped_column(JSONB, nullable=False)
    resume_operation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_operations.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class AiContextBuild(Base):
    """What one model call was given: layers, included / left-out items, budget (estimated) and usage (reported)."""

    __tablename__ = "ai_context_builds"
    id: Mapped[uuid.UUID] = _uuid_pk()
    operation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_operations.id", ondelete="CASCADE"), nullable=False, index=True)
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    model_label: Mapped[str] = mapped_column(String(160), default="", server_default="", nullable=False)
    budget: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    items: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error: Mapped[dict | None] = mapped_column(JSONB)
    summary_through_seq: Mapped[int | None] = mapped_column(Integer)
    usage: Mapped[dict | None] = mapped_column(JSONB)
    # The private part of a modeling context (pinned constraints, conversation memory, other references)
    # as JSON text. Read only by the model_3d handler of the operation's own run; never returned by an API.
    private_context: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class AiTaskDraft(Base):
    """A task draft the main agent stored (AI native, design §1.8): private to its conversation, editable while ``open``,
    turned into a task once (``used``, ``task_id``). ``operation_id`` / ``step_index``: the turn and step that made it
    (unique: a replayed step finds its draft). ``criteria``: the shape ``stages.draft_task`` returns."""

    __tablename__ = "ai_task_drafts"
    __table_args__ = (
        UniqueConstraint("operation_id", "step_index", name="uq_ai_task_drafts_step"),
        CheckConstraint(_in("status", AI_TASK_DRAFT_STATUSES), name="ck_ai_task_drafts_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    operation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_operations.id", ondelete="SET NULL"))
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    objective: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    criteria: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    suggested_workflow_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflows.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), default="open", server_default="open", nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


# =====================================================================================================
# General mechanical engineering — new tables, one section per work package. Add your package's
# classes directly under its own marker only, so parallel work merges cleanly (W0 contract §6).
# =====================================================================================================

# ---- W1 model credentials -----------------------------------------------------------------------------


class ModelCredential(Base):
    """One credential version of a model configuration (architecture §7). An env credential names the server
    variable (``env_ref``); a direct one holds the AES-256-GCM ciphertext of the key (ai/credentials.py), never the
    key. Old versions stay for frozen snapshots (replaced) or as history (cleared / revoked, ciphertext wiped)."""

    __tablename__ = "model_credentials"
    __table_args__ = (
        UniqueConstraint("model_config_id", "version", name="uq_model_credentials_version"),
        CheckConstraint(_in("source", CREDENTIAL_SOURCES), name="ck_model_credentials_source"),
        CheckConstraint(_in("status", CREDENTIAL_STATUSES), name="ck_model_credentials_status"),
        CheckConstraint("(source = 'env' AND env_ref IS NOT NULL AND ciphertext IS NULL) OR (source = 'direct' AND env_ref IS NULL)",
                        name="ck_model_credentials_payload"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    model_config_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_configs.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    env_ref: Mapped[str | None] = mapped_column(String(200))
    algorithm: Mapped[str | None] = mapped_column(String(30))
    cipher_format: Mapped[int | None] = mapped_column(Integer)
    key_version: Mapped[str | None] = mapped_column(String(32))
    nonce: Mapped[bytes | None] = mapped_column(LargeBinary)
    ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active", nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rekeyed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ModelEnvGeneration(Base):
    """Server-side generations of an environment key: a keyed fingerprint of each value seen behind a reference
    → a generation number. Snapshots pin the generation; a different value is ``credential_changed``. Neither the
    value nor the fingerprint is ever returned by an API."""

    __tablename__ = "model_env_generations"
    __table_args__ = (
        UniqueConstraint("env_ref", "fingerprint", name="uq_model_env_generations_fp"),
        UniqueConstraint("env_ref", "generation", name="uq_model_env_generations_gen"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    env_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    first_seen_at: Mapped[datetime] = _created()


class ModelCredentialMeta(Base):
    """Single row (id 1): the random salt of the environment-key fingerprints, created on first use."""

    __tablename__ = "model_credential_meta"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint_salt: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = _created()


# ---- W2 engineering spec ------------------------------------------------------------------------------
# A spec is a project-scoped lineage of immutable versions. A version freezes its sources (exact file
# version ids + sha256, direct text as a blob), the chunks the server actually sent to the model, the
# policy, the provider / calls and the spec JSON (W0 contract §5). Answers and re-extraction always make a
# new version (services/engineering_spec.py).

SPEC_VERSION_STATUSES = ("extracting", "ready", "needs_answers", "failed")
SPEC_VERSION_ORIGINS = ("create", "answer", "reextract", "continue", "rule")  # continue: S3, a failed extraction resumed; rule: a
# server rule derived it from a finished version (generation supplement A-03)
SPEC_CHUNK_STATUSES = ("pending", "sent", "failed", "unread")
SPEC_CHUNK_KINDS = ("text", "drawing", "attachment")


class EngineeringSpec(Base):
    __tablename__ = "engineering_specs"
    __table_args__ = (UniqueConstraint("project_id", "number", name="uq_engineering_specs_project_number"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EngineeringSpecVersion(Base):
    __tablename__ = "engineering_spec_versions"
    __table_args__ = (
        UniqueConstraint("spec_id", "version_no", name="uq_engineering_spec_versions_no"),
        CheckConstraint(_in("status", SPEC_VERSION_STATUSES), name="ck_engineering_spec_versions_status"),
        CheckConstraint(_in("origin", SPEC_VERSION_ORIGINS), name="ck_engineering_spec_versions_origin"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_engineering_spec_versions_policy"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    spec_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("engineering_specs.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("engineering_spec_versions.id", ondelete="SET NULL"))
    origin: Mapped[str] = mapped_column(String(20), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="extracting", server_default="extracting", nullable=False)
    # Model config the request named (None: the default for the purpose); the one really used is in `planning`.
    model_config_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"))
    # Spec JSON (W0 contract §5); empty until extraction finished.
    content: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # Source manifest: [{id, kind, label, file_version_id, file_id, version, name, sha256, bytes, content_type,
    #                    read_status, ranges, error, chunks, answer_of}] — read status is computed from the chunks.
    sources: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Business checks run on this version, e.g. [{"check": "spec.clarification_gate", "status": "pending", ...}].
    checks: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Server validation of the model output: {problems, repairs, demoted, converted}.
    validation: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # {provider, model_id, model_config_id, simulated, prompt_version, ai_call_ids, chunks_total, chunks_sent, repairs}
    planning: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # {stage, code, message, detail, call_ids, retryable, recovery}; stage: context_build | provider_select |
    # provider_call | parse | validate | over_budget | interrupted.
    error: Mapped[dict | None] = mapped_column(JSONB)
    # Answers applied by this version: [{question_id, answer, by, at, source}] (person answers, never assumptions).
    answers: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    # Set while extracting; a version whose heartbeat is too old is reported as interrupted.
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EngineeringSpecChunk(Base):
    """One chunk of one source of a version, and whether the server really sent it to the model.

    ``status`` is written by the server from the provider call result (``sent`` + ``ai_call_id``), never from
    the model's own claim. ``inherited_from_version_id`` marks chunks an answer version reuses from the
    version that read them. The chunk text is stored content-addressed (``text_sha256`` → blobs)."""

    __tablename__ = "engineering_spec_chunks"
    __table_args__ = (
        UniqueConstraint("version_id", "seq", name="uq_engineering_spec_chunks_seq"),
        CheckConstraint(_in("status", SPEC_CHUNK_STATUSES), name="ck_engineering_spec_chunks_status"),
        CheckConstraint(_in("kind", SPEC_CHUNK_KINDS), name="ck_engineering_spec_chunks_kind"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("engineering_spec_versions.id", ondelete="CASCADE"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-based within the version (the "chunk N" of locators)
    source_id: Mapped[str] = mapped_column(String(20), nullable=False)
    source_chunk: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-based within its source
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    locator: Mapped[str] = mapped_column(String(300), nullable=False)
    start: Mapped[int | None] = mapped_column(Integer)  # text: character offset; drawing: first evidence line
    end: Mapped[int | None] = mapped_column(Integer)
    chars: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    text_sha256: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending", nullable=False)
    reason: Mapped[str | None] = mapped_column(String(60))
    ai_call_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_calls.id", ondelete="SET NULL"))
    inherited_from_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("engineering_spec_versions.id", ondelete="SET NULL"))
    meta: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # S3: what the model reported for this chunk (the reply that passed the schema) and the call that returned it
    # (after repairs this is a later call than ``ai_call_id``, the first call that carried the chunk). NULL: no usable
    # reply yet. A continuation reuses sent chunks with findings instead of sending them again.
    findings: Mapped[dict | None] = mapped_column(JSONB)
    call_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ai_calls.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()


# ---- W3 geometry library ------------------------------------------------------------------------------


# ---- W4 static assemblies -----------------------------------------------------------------------------
# Definitions are separate from instances: an assembly revision freezes its direct children, each one an
# exact part model revision or an exact child assembly revision; nested structure comes from child
# assembly revisions (reused, never copied). Revisions are immutable; edits create a new revision.

ASSEMBLY_REVISION_SOURCES = ("manual", "import", "ai", "copy")
ASSEMBLY_REVISION_STATUSES = ("ready", "failed")
ASSEMBLY_DEFINITION_KINDS = ("part", "assembly")
MATE_KINDS = ("fixed", "coaxial", "planar", "parallel", "perpendicular", "offset", "angle", "pattern_match")
MATE_STATUSES = ("pending", "solved", "redundant", "conflict", "broken", "invalid", "dropped", "suppressed", "skipped_turbo")


class Assembly(Base):
    __tablename__ = "assemblies"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_assemblies_project_number"),
        CheckConstraint(_in("status", PART_STATUSES), name="ck_assemblies_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft", nullable=False)
    # Highest instance / mate number ever issued, so stable ids are never reused across revisions.
    instance_counter: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    mate_counter: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssemblyRevision(Base):
    """One immutable baseline of an assembly definition (its direct children, placements and mates).

    ``step_sha`` / ``parts_zip_sha`` record the first export and are never written over (names / BOM properties are
    read live, so every export is a ``derived_exports`` row keyed by those too, never by these columns); ``checks``
    collects the check records run against this exact revision (append-only per check name)."""

    __tablename__ = "assembly_revisions"
    __table_args__ = (
        UniqueConstraint("assembly_id", "rev_no", name="uq_assembly_revisions_rev"),
        CheckConstraint(_in("source", ASSEMBLY_REVISION_SOURCES), name="ck_assembly_revisions_source"),
        CheckConstraint(_in("status", ASSEMBLY_REVISION_STATUSES), name="ck_assembly_revisions_status"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_assembly_revisions_policy"),
        CheckConstraint(_in("check_status", CHECK_STATUSES), name="ck_assembly_revisions_check"),
        CheckConstraint(_in("acceptance_status", ACCEPTANCE_STATUSES), name="ck_assembly_revisions_acceptance"),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_assembly_revisions_parent"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    assembly_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assemblies.id", ondelete="CASCADE"), nullable=False, index=True)
    rev_no: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ready", server_default="ready", nullable=False)
    check_status: Mapped[str] = mapped_column(String(20), default="not_requested", server_default="not_requested", nullable=False)
    acceptance_status: Mapped[str] = mapped_column(String(20), default="not_requested", server_default="not_requested", nullable=False)
    # Canonical hash of the frozen content (children, placements, mates): the asset content hash.
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Engineering spec version this revision was built from (W2 table; plain id, no FK across packages).
    spec_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    spec_ref: Mapped[dict | None] = mapped_column(JSONB)
    stats: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    solve: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    checks: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    verification: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    assumptions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    bom: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    bom_sha256: Mapped[str | None] = mapped_column(String(64))
    step_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    parts_zip_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    source_file_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("file_versions.id", ondelete="SET NULL"))
    # Import / solver / edit notes ({code, message, subject, details}); never silently dropped content.
    notes: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    change: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


class AssemblyComponent(Base):
    """One direct child instance of an assembly revision. ``instance_id`` is stable across revisions."""

    __tablename__ = "assembly_components"
    __table_args__ = (
        UniqueConstraint("revision_id", "instance_id", name="uq_assembly_components_instance"),
        CheckConstraint(_in("definition_kind", ASSEMBLY_DEFINITION_KINDS), name="ck_assembly_components_kind"),
        CheckConstraint(
            "(definition_kind = 'part' AND model_revision_id IS NOT NULL AND part_id IS NOT NULL AND child_revision_id IS NULL "
            "AND child_assembly_id IS NULL) OR (definition_kind = 'assembly' AND child_revision_id IS NOT NULL "
            "AND child_assembly_id IS NOT NULL AND model_revision_id IS NULL AND part_id IS NULL)",
            name="ck_assembly_components_definition",
        ),
        # reverse references: where is a part / part revision / assembly / assembly revision used
        Index("ix_assembly_components_model_revision", "model_revision_id"),
        Index("ix_assembly_components_part", "part_id"),
        Index("ix_assembly_components_child_revision", "child_revision_id"),
        Index("ix_assembly_components_child_assembly", "child_assembly_id"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    revision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="CASCADE"), nullable=False, index=True)
    instance_id: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    definition_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id"))
    model_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id"))
    child_assembly_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assemblies.id"))
    child_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_revisions.id"))
    # Rigid 4x4 row-major local transform (child frame -> this assembly's frame), cad/assembly_model.py.
    transform: Mapped[list] = mapped_column(JSONB, nullable=False)
    fixed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    suppressed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # {"mode": "explicit" | "mated" | "unplaced", "source": "import" | "user" | "spec" | "pattern" | "solver" | ...}
    placement: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    display: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String(200))
    meta: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)


class AssemblyMate(Base):
    """A static mate between semantic datums of two direct children (``b`` is null for fixed / ground).

    ``a`` / ``b`` = {"instance": id, "datum": name, "definition_revision_id": the exact definition the datum
    was bound to}. ``status`` / ``result`` are the solver outcome for this revision."""

    __tablename__ = "assembly_mates"
    __table_args__ = (
        UniqueConstraint("revision_id", "mate_id", name="uq_assembly_mates_mate"),
        CheckConstraint(_in("kind", MATE_KINDS), name="ck_assembly_mates_kind"),
        CheckConstraint(_in("status", MATE_STATUSES), name="ck_assembly_mates_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    revision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="CASCADE"), nullable=False, index=True)
    mate_id: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    a: Mapped[dict] = mapped_column(JSONB, nullable=False)
    b: Mapped[dict | None] = mapped_column(JSONB)
    params: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, server_default="100", nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    suppressed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    source: Mapped[str] = mapped_column(String(20), default="user", server_default="user", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending", nullable=False)
    result: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)


class AssemblyPartProps(Base):
    """BOM attributes of a part used in assemblies: procurement (make / buy / standard / unknown) and
    representation (exact / nominal / simplified). Missing row = unknown procurement, exact representation."""

    __tablename__ = "assembly_part_props"
    __table_args__ = (
        CheckConstraint(_in("procurement", PROCUREMENT_KINDS), name="ck_assembly_part_props_procurement"),
        CheckConstraint(_in("representation", REPRESENTATION_LEVELS), name="ck_assembly_part_props_representation"),
    )
    part_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), primary_key=True)
    procurement: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown", nullable=False)
    representation: Mapped[str] = mapped_column(String(20), default="exact", server_default="exact", nullable=False)
    designation: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    source: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AssemblyRollup(Base):
    """Process / quote roll-up of one frozen assembly revision (its BOM x the parts' plans and quotes)."""

    __tablename__ = "assembly_rollups"
    __table_args__ = (CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_assembly_rollups_policy"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    revision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="CASCADE"), nullable=False, index=True)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    bom_sha256: Mapped[str | None] = mapped_column(String(64))
    inputs_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    params: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    result: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


# ---- W5 assembly drawings -----------------------------------------------------------------------------
# A drawing package (GA + detail sheets) of one exact assembly revision. Rows are immutable: a layout /
# annotation overlay creates the next version of the same package (``parent_id`` = the version it edited,
# one child per version so a lineage stays linear). Every page file and check report is a blob; ``pages``
# keeps the page records (views, dimensions, balloons, hatches, BOM rows) and each file's blob sha256.

PACKAGE_COMPLETENESS = ("complete", "partial")


class AssemblyDrawing(Base):
    __tablename__ = "assembly_drawings"
    __table_args__ = (
        UniqueConstraint("assembly_id", "number", "version", name="uq_assembly_drawings_version"),
        UniqueConstraint("parent_id", name="uq_assembly_drawings_parent"),
        UniqueConstraint("resumed_from_id", name="uq_assembly_drawings_resumed_from"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_assembly_drawings_policy"),
        CheckConstraint(_in("completeness", PACKAGE_COMPLETENESS), name="ck_assembly_drawings_completeness"),
        CheckConstraint(_in("check_status", CHECK_STATUSES), name="ck_assembly_drawings_check"),
        CheckConstraint("version >= 1 AND number >= 1", name="ck_assembly_drawings_numbers"),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_assembly_drawings_parent"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    assembly_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assemblies.id", ondelete="CASCADE"), nullable=False, index=True)
    assembly_revision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="CASCADE"), nullable=False,
                                                            index=True)
    # Package number within the assembly (AD<number>); version within the package (1 = generated, +1 per overlay).
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_drawings.id", ondelete="SET NULL"))
    execution_policy: Mapped[str] = mapped_column(String(20), nullable=False)
    completeness: Mapped[str] = mapped_column(String(20), nullable=False)
    check_status: Mapped[str] = mapped_column(String(20), nullable=False)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    overlay: Mapped[dict | None] = mapped_column(JSONB)
    pages: Mapped[list] = mapped_column(JSONB, nullable=False)
    documents: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    bom_sha256: Mapped[str | None] = mapped_column(String(64))
    checks: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    verification: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    assumptions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    errors: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    warnings: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Wall-clock time, budgets and the DWG runtime of the generation (kept out of the deterministic manifest).
    generation: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    # S3: the partial package this one continued (its complete documents / pages were reused, only the failed ones were
    # generated again; ``generation.progress`` says which). One continuation per package.
    resumed_from_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_drawings.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


# ---- W6 standalone drafting ---------------------------------------------------------------------------
# Standalone 2D drawing documents (capabilities §5, architecture §2 DrawingDocumentVersion). A document belongs
# to a project only: no part, no model revision. Versions are immutable (a trigger refuses UPDATE); every save,
# restore or calibration writes a new version against the head (optimistic concurrency, 409 on a stale base).

DRAWING_DOCUMENT_STATUSES = ("draft", "released")
# recognition: a drawing-recognition run applied into the document (task 10-29, migration a1c0ffee0038).
DRAFTING_ORIGINS = ("empty", "text", "file", "image", "edit", "restore", "calibrate", "recognition")
# Scale of the drawing content: native = units declared by the source (DXF $INSUNITS, text in mm); an image
# underlay is unknown until calibrated (two points + a known distance) or assumed (Turbo, with an Assumption).
SCALE_STATUSES = ("unknown", "calibrated", "assumed", "native")
# DXF is always written (else nothing is saved); partial = the DWG could not be written (evidence kept).
DRAFTING_OUTPUT_STATUSES = ("succeeded", "partial")


class DrawingDocument(Base):
    __tablename__ = "drawing_documents"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_drawing_documents_project_number"),
        CheckConstraint(_in("status", DRAWING_DOCUMENT_STATUSES), name="ck_drawing_documents_status"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft", nullable=False)
    head_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drawing_document_versions.id", ondelete="SET NULL", use_alter=True, name="fk_drawing_documents_head"))
    head_version_no: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DrawingDocumentVersion(Base):
    """One immutable version: frozen sources, sheets, layers, entities (stable ids), blocks, underlays, scale state,
    per-annotation provenance, conflicts, assumptions, the unsupported-object inventory, checks, files and manifest."""

    __tablename__ = "drawing_document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_no", name="uq_drawing_document_versions_no"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_drawing_document_versions_policy"),
        CheckConstraint(_in("origin", DRAFTING_ORIGINS), name="ck_drawing_document_versions_origin"),
        CheckConstraint(_in("scale_status", SCALE_STATUSES), name="ck_drawing_document_versions_scale"),
        CheckConstraint(_in("check_status", CHECK_STATUSES), name="ck_drawing_document_versions_check"),
        CheckConstraint(_in("acceptance_status", ACCEPTANCE_STATUSES), name="ck_drawing_document_versions_acceptance"),
        CheckConstraint(_in("output_status", DRAFTING_OUTPUT_STATUSES), name="ck_drawing_document_versions_output"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("drawing_documents.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("drawing_document_versions.id"))
    restored_from_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("drawing_document_versions.id"))
    origin: Mapped[str] = mapped_column(String(20), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    # Inputs: [{id, kind: text|file_version|image, file_version_id, name, sha256, format, ...}]
    sources: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    sheets: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    layers: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    entities: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    blocks: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    underlays: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    next_entity_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    scale_status: Mapped[str] = mapped_column(String(20), nullable=False)
    calibration: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    # entity id -> {original reading, measured value, person override, AI assumption} (kept separately)
    provenance: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    conflicts: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    assumptions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    open_questions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Drawing recognition (task 10-29): entity id -> field record (annotation_spec.FieldRecord), and the source page
    # ledger (annotation_spec.PageLedgerEntry); empty for documents that were not recognised.
    recognition: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    recognition_pages: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    # Source objects that could not be mapped: [{type, count, preserved, handling, ...}]; never dropped silently.
    unsupported: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    commands: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    check_status: Mapped[str] = mapped_column(String(20), nullable=False)
    acceptance_status: Mapped[str] = mapped_column(String(20), default="not_requested", server_default="not_requested", nullable=False)
    checks: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    verification: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    output_status: Mapped[str] = mapped_column(String(20), nullable=False)
    files: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]", nullable=False)
    dwg: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    dxf_sha: Mapped[str] = mapped_column(ForeignKey("blobs.sha256"), nullable=False)
    dwg_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # simulated / imported / assumed …: source labels travel with the version and its asset version.
    labels: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list, server_default="{}", nullable=False)
    ai: Mapped[dict | None] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()



# ---- W7 turbo runtime ---------------------------------------------------------------------------------

ARTIFACT_CHECK_SUBJECTS = ("model_revision", "drawing", "assembly_revision", "engineering_spec_version")
# Exactly one target column per subject type (S5 added assembly revisions and spec versions: assumption decisions).
ARTIFACT_CHECK_TARGETS = (
    "(subject_type = 'model_revision' AND model_revision_id IS NOT NULL AND drawing_id IS NULL "
    "AND assembly_revision_id IS NULL AND spec_version_id IS NULL) OR "
    "(subject_type = 'drawing' AND drawing_id IS NOT NULL AND model_revision_id IS NULL "
    "AND assembly_revision_id IS NULL AND spec_version_id IS NULL) OR "
    "(subject_type = 'assembly_revision' AND assembly_revision_id IS NOT NULL AND model_revision_id IS NULL "
    "AND drawing_id IS NULL AND spec_version_id IS NULL) OR "
    "(subject_type = 'engineering_spec_version' AND spec_version_id IS NOT NULL AND model_revision_id IS NULL "
    "AND drawing_id IS NULL AND assembly_revision_id IS NULL)"
)


class ArtifactCheck(Base):
    """An engineering check run later on one exact artifact (AC-T08), or a person's decision on one of its assumptions:
    append-only. The check recorded when the artifact was created (e.g. ``skipped_turbo`` in ``ModelRevision.checks``)
    is never rewritten; the artifact's verification reads the newest record bound to its current bytes
    (``subject_sha``)."""

    __tablename__ = "artifact_checks"
    __table_args__ = (
        CheckConstraint(_in("subject_type", ARTIFACT_CHECK_SUBJECTS), name="ck_artifact_checks_subject"),
        CheckConstraint(_in("status", CHECK_STATUSES), name="ck_artifact_checks_status"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_artifact_checks_policy"),
        CheckConstraint(ARTIFACT_CHECK_TARGETS, name="ck_artifact_checks_target"),
        Index("ix_artifact_checks_revision", "model_revision_id", "created_at"),
        Index("ix_artifact_checks_drawing", "drawing_id", "created_at"),
        Index("ix_artifact_checks_assembly_revision", "assembly_revision_id", "created_at"),
        Index("ix_artifact_checks_spec_version", "spec_version_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_type: Mapped[str] = mapped_column(String(30), nullable=False)
    model_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id", ondelete="CASCADE"))
    drawing_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("drawings.id", ondelete="CASCADE"))
    # S5: assumption decisions on an assembly revision / an engineering spec version.
    assembly_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="CASCADE"))
    spec_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("engineering_spec_versions.id", ondelete="CASCADE"))
    # The exact bytes checked: the revision's step_sha / the drawing's manifest_sha256 / the assembly revision's
    # content_sha256 / the canonical hash of the spec version's content.
    subject_sha: Mapped[str | None] = mapped_column(String(64))
    check: Mapped[str] = mapped_column(String(60), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    report: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()



# ---- W8 integration -----------------------------------------------------------------------------------
# A delivery manifest lists the files a delivery requires and the files it really holds (assembly STEP, unique part
# STEP set, BOM, drawing package files) with their hashes and source versions. ``complete`` only when every required
# file exists; anything missing is listed and the manifest is ``partial``. Immutable.

DELIVERY_COMPLETENESS = ("complete", "partial")


class DeliveryManifest(Base):
    __tablename__ = "delivery_manifests"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_delivery_manifests_project_number"),
        CheckConstraint(_in("completeness", DELIVERY_COMPLETENESS), name="ck_delivery_manifests_completeness"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_delivery_manifests_policy"),
        CheckConstraint(_in("check_status", CHECK_STATUSES), name="ck_delivery_manifests_check"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)  # DL-<n> within the project
    # The exact sources (NULL assembly: the assembly was never built, the manifest lists the parts that were).
    assembly_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assembly_revisions.id", ondelete="SET NULL"), index=True)
    spec_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("engineering_spec_versions.id", ondelete="SET NULL"))
    # W5 assembly drawing package (no foreign key: the package table belongs to W5); NULL when none was made.
    drawing_package_id: Mapped[uuid.UUID | None] = mapped_column()
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    completeness: Mapped[str] = mapped_column(String(20), nullable=False)
    check_status: Mapped[str] = mapped_column(String(20), default="not_requested", server_default="not_requested", nullable=False)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    zip_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()


# ---- S3 resume: per-definition progress of the W8 assembly modeling step ------------------------------
# One row per part definition of one build scope (``node_run:<id>``: a canvas / workspace / collaboration node run,
# retried in place by the engine). It records the exact part revision a definition produced, or why it was not built,
# so a retry of that scope skips definitions already built and still valid and builds only the rest.

ASSEMBLY_BUILD_STEP_STATUSES = ("built", "failed", "blocked", "needs_clarification", "not_started")


class AssemblyBuildStep(Base):
    __tablename__ = "assembly_build_steps"
    __table_args__ = (
        UniqueConstraint("scope", "spec_version_id", "definition_key", name="uq_assembly_build_steps_key"),
        CheckConstraint(_in("status", ASSEMBLY_BUILD_STEP_STATUSES), name="ck_assembly_build_steps_status"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_assembly_build_steps_policy"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    spec_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("engineering_spec_versions.id", ondelete="CASCADE"), nullable=False,
                                                       index=True)
    scope: Mapped[str] = mapped_column(String(120), nullable=False)
    definition_key: Mapped[str] = mapped_column(String(60), nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    source: Mapped[str | None] = mapped_column(String(20))  # template | ai_modeling
    part_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"))
    revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_revisions.id", ondelete="SET NULL"))
    # {stage, code, message, retryable, recovery} of a definition that was not built (design §3.1).
    error: Mapped[dict | None] = mapped_column(JSONB)
    # The outcome as the step reported it (assumptions, check summary, notes), replayed when the definition is reused.
    outcome: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    node_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("node_runs.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


APPEARANCE_SUBJECT_KINDS = ("part_revision", "assembly_revision")
DERIVED_EXPORT_KINDS = ("step", "parts_zip")


class AppearanceRevision(Base):
    """One immutable appearance version of one geometry revision (part or assembly).

    Appearance never changes the geometry it decorates: the subject's step_sha, build key, content hash and BOM stay
    as they are, and approvals stay geometry-only. The row with the highest ``seq`` is the subject's current appearance;
    ``assignments`` is the complete list (see app.appearance.contract), never a delta."""

    __tablename__ = "appearance_revisions"
    __table_args__ = (
        UniqueConstraint("subject_kind", "subject_id", "seq", name="uq_appearance_revisions_seq"),
        CheckConstraint(_in("subject_kind", APPEARANCE_SUBJECT_KINDS), name="ck_appearance_revisions_subject"),
        CheckConstraint("seq > 0", name="ck_appearance_revisions_seq"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # model_revisions.id or assembly_revisions.id (plain id: one column for two parent tables).
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    # The previous version of this subject, or the parent geometry's appearance this one was inherited from.
    base_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("appearance_revisions.id", ondelete="SET NULL"))
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_version: Mapped[str] = mapped_column(String(40), nullable=False)
    appearance_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    geometry_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    assignments: Mapped[list] = mapped_column(JSONB, nullable=False)
    # {op, mode?, source, note?, via?}: what made this version (auto, assign, restore, inherit, import, clear_auto).
    intent: Mapped[dict] = mapped_column(JSONB, nullable=False)
    settings_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    provenance: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created()


class DerivedExport(Base):
    """A derived download (explicit protocol, optionally colored) of a geometry revision.

    The canonical geometry blobs are never repointed here; ``cache_key`` covers geometry, appearance, protocol,
    scope and writer/map versions so a cached file is only reused for exactly the same request."""

    __tablename__ = "derived_exports"
    __table_args__ = (
        CheckConstraint(_in("subject_kind", APPEARANCE_SUBJECT_KINDS), name="ck_derived_exports_subject"),
        CheckConstraint(_in("kind", DERIVED_EXPORT_KINDS), name="ck_derived_exports_kind"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    appearance_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("appearance_revisions.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)
    cache_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    blob_sha: Mapped[str] = mapped_column(ForeignKey("blobs.sha256"), nullable=False, index=True)
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created()


# ---- Drawing recognition (task 10-29-drawing-recognition, design §5) -----------------------------------

RECOGNITION_RUN_STATUSES = ("queued", "running", "partial", "needs_review", "failed", "canceled", "succeeded")
RECOGNITION_PAGE_STATUSES = ("queued", "running", "succeeded", "needs_review", "failed", "canceled")
RECOGNITION_SOURCE_KINDS = ("pdf", "image")


class DrawingRecognitionRun(Base):
    """One recognition request on the exact bytes of a file version: the chosen pages, the frozen options, front-end
    versions and model snapshot, and the data-flow record (provider, model, crops, bytes; never image data). ``status``
    is derived from the pages (``services/drawing_recognition.run_status``); a run is applied into a drawing document."""

    __tablename__ = "drawing_recognition_runs"
    __table_args__ = (
        CheckConstraint(_in("status", RECOGNITION_RUN_STATUSES), name="ck_drawing_recognition_runs_status"),
        CheckConstraint(_in("source_kind", RECOGNITION_SOURCE_KINDS), name="ck_drawing_recognition_runs_source_kind"),
        CheckConstraint(_in("execution_policy", EXECUTION_POLICIES), name="ck_drawing_recognition_runs_policy"),
        CheckConstraint("page_count > 0", name="ck_drawing_recognition_runs_page_count"),
        Index("ix_drawing_recognition_runs_project_created", "project_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    file_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("file_versions.id"), nullable=False)
    source_sha256: Mapped[str] = mapped_column(ForeignKey("blobs.sha256"), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(10), nullable=False)
    source_name: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued", nullable=False)
    execution_policy: Mapped[str] = mapped_column(String(20), default="standard", server_default="standard", nullable=False)
    # {pages: [index], readers: {model: bool}}
    options: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    profile: Mapped[str] = mapped_column(String(40), nullable=False)
    # Front-end versions (extractor / readers / prompt / assembler) when the run was created.
    versions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    model_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)  # pages catalogued in the source (not only the chosen ones)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    data_flow: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("drawing_documents.id", ondelete="SET NULL"))
    applied_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("drawing_document_versions.id", ondelete="SET NULL"))
    error: Mapped[dict | None] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class DrawingRecognitionPage(Base):
    """One chosen page of a run. A worker claims it under a lease token (``FOR UPDATE SKIP LOCKED``) and writes back
    only while the token still matches. ``cache_key`` (page content hash + profile + versions + reader / model ids +
    options, never a name) lets an equal page of the same project be reused (``cache_from``)."""

    __tablename__ = "drawing_recognition_pages"
    __table_args__ = (
        UniqueConstraint("run_id", "page_index", name="uq_drawing_recognition_pages_run_index"),
        CheckConstraint(_in("status", RECOGNITION_PAGE_STATUSES), name="ck_drawing_recognition_pages_status"),
        CheckConstraint("page_index >= 0 AND attempt > 0", name="ck_drawing_recognition_pages_counts"),
        Index("ix_drawing_recognition_pages_claim", "status", "lease_until"),
        Index("ix_drawing_recognition_pages_cache_key", "cache_key"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("drawing_recognition_runs.id", ondelete="CASCADE"), nullable=False)
    page_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page_id: Mapped[str] = mapped_column(String(12), nullable=False)  # P-<index+1>: a label inside this source version only
    page_hash: Mapped[str | None] = mapped_column(String(64))  # the page's identity, known once a worker opened the page
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued", nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cache_key: Mapped[str | None] = mapped_column(String(64))
    cache_from: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("drawing_recognition_pages.id", ondelete="SET NULL"))
    result_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))  # PageResult JSON
    render_sha: Mapped[str | None] = mapped_column(ForeignKey("blobs.sha256"))  # page render PNG (the sheet's underlay)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    error: Mapped[dict | None] = mapped_column(JSONB)
    timings: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
