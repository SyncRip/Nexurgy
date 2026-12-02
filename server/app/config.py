"""Runtime configuration. Everything comes from environment variables (or server/.env)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal, get_args

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=SERVER_DIR / ".env",
        env_prefix="PARTROUTE_",
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = "postgresql+psycopg://partroute:partroute@localhost:5544/partroute"
    # AC05: a pooled connection held at least this long is logged at checkin with its owner (request route or workflow
    # step) and PostgreSQL backend pid (app/db.py); a pool timeout also lists who holds the pool.
    database_hold_log_s: float = Field(default=10.0, gt=0)
    # WP03 C14: the business pool (app/db.py engine). The defaults are SQLAlchemy's 5 + 10 / 30 s and stay the default:
    # capacity comes from short holds, not a bigger pool.
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=10, ge=0)
    database_pool_timeout_s: float = Field(default=30.0, gt=0)
    # WP03 C10: the control pool (app/db.py control_scope) — cancel flag, lease renewal, live guard, claim / recover —
    # small, with short checkout and statement timeouts, apart from the business pool so a full business pool never
    # delays a control read.
    control_pool_size: int = Field(default=2, ge=1)
    control_max_overflow: int = Field(default=2, ge=0)
    control_pool_timeout_s: float = Field(default=2.0, gt=0)
    control_statement_timeout_s: float = Field(default=2.0, gt=0)
    # WP03 C12: GET /todos — one computation per (user, query) at a time, its result reused for this many seconds while
    # no write committed in this process (0 = no reuse), each of its statements cancelled after todos_statement_timeout_s.
    todos_cache_ttl_s: float = Field(default=5.0, ge=0)
    todos_statement_timeout_s: float = Field(default=5.0, gt=0)

    # Deployment switches: API and workers must restart with the same values.
    # effective_features (below) applies their dependencies; services.feature_flags the continuation rules.
    feature_collaboration: bool = False
    feature_tasks: bool = False
    feature_stages: bool = False
    feature_process_modules: bool = False
    feature_template_library: bool = False
    feature_turbo_choice: bool = False
    feature_model_choice: bool = False
    # Text-to-CAD quality interaction children (11-05): off until each passes its acceptance.
    feature_prompt_enhancer: bool = False
    feature_model_stage: bool = False
    feature_conversation_checkpoints: bool = False
    # Scoring E2: the evaluation queue, its settings and the per-root evaluation block. Off = nothing evaluates, no
    # evaluation thread starts in the API, the worker writes only its presence, /admin/evaluation/* is 409. Restart API and
    # worker together.
    feature_evaluation: bool = False
    # Model routing R1 (task 11-18-routing-lists-and-settings): the versioned allowed lists per kind, the final fallback and
    # the derived default_for of a slot whose owner kind has a list. Off = no /admin/routing/* route (409), no guard on
    # /model-configs, nothing projected, routing_settings_version null in the evaluation block; default_for stays
    # editable. Restart API and worker together.
    feature_routing: bool = False
    # Surface bodies (open faces / shells as results, CAP-04): on; PARTROUTE_FEATURE_SURFACE_BODIES=false is its rollback.
    feature_surface_bodies: bool = True
    # Automatic coloring and colored exports are a released capability: on by default; false is its rollback.
    feature_appearance: bool = True
    # Surface modeling S1 (curves, ordered lofts, space sweeps, wall thickness): released, on; false is its rollback.
    feature_surface: bool = True
    # Drawing recognition DR-2D (PDF / image drawing → editable drawing version): released, on; false is its rollback.
    feature_drawing_recognition: bool = True
    # P1 modeling options (task 11-19-modeling-feedback-and-hardening, ai/modeling_options.py): off until each one's
    # benchmark comparison; read once per modeling request (run_modeling) or assembly definition, never by design().
    feature_repair_feedback: bool = False
    feature_prompt_cleanup: bool = False
    feature_orientation: bool = False
    # C1a (task 11-19-step-base-facts): measured facts of a change's base STEP in the modeling prompt; off until its
    # benchmark comparison; read once per modeling request (run_modeling), never by design().
    feature_base_facts: bool = False
    # Task 11-19-modeling-speed-quick-wins slice A: a repair round admitted against this run's measured model time plus a
    # CAD allowance instead of the fixed 300 s; off until its benchmark comparison; read once per modeling request.
    feature_repair_admission: bool = False
    # Task 11-19-modeling-speed-quick-wins slice PC: Chat Completions modeling calls carry a per-root prompt_cache_key;
    # off until its benchmark comparison; read once per modeling request.
    feature_prompt_cache: bool = False

    # Comma-separated list of allowed browser origins for CORS.
    cors_origins: str = "http://localhost:5188,http://127.0.0.1:5188,http://localhost:5173"

    storage_backend: Literal["local", "gcs"] = "local"
    storage_dir: Path = SERVER_DIR / "var" / "blobs"
    gcs_bucket: str | None = None
    max_upload_mb: int = 50

    token_ttl_hours: int = 24 * 7

    # Run workflow workers inside the API process (dev / single-service deploys).
    inline_worker: bool = True
    worker_threads: int = 2
    # P1 (execution-layer design §6.6): agent attempts are claimed only by these dedicated threads, apart from the
    # workflow threads (a multi-step agent holds its thread for minutes). 0 = this process runs no agent attempts.
    agent_threads: int = Field(default=1, ge=0, le=16)
    # P4 (design §9): the AI workspace ask runs on the read-only tool agent when its model can call tools ("auto");
    # "native" = the rollback: always the single structured call.
    assistant_runtime: Literal["auto", "native"] = "auto"
    # The read-only `read_modeling_guidance` look-up (app/modeling_guidance) of the ask and main agents. False hides it.
    modeling_guidance_tool: bool = True
    # Ordinary auto/ask requests use the main Agent. Keep these rollback flags through the release observation period.
    # False stops the main Agent; new auto requests use read-only ask without classification or choice cards.
    # assistant_runtime=native also turns the read-only ask tool agent off, retaining the single structured call.
    assistant_orchestrator: bool = True
    # Main-agent turns are claimed only by these dedicated threads (turns of different conversations run side by side; one
    # more thread follows the sub-agents); 0 = none here.
    assistant_threads: int = Field(default=2, ge=0, le=4)
    # Drawing recognition pages are claimed only by these dedicated threads (one page at a time each); 0 = none here.
    recognition_threads: int = Field(default=1, ge=0, le=8)
    worker_poll_seconds: float = 0.5
    node_lease_seconds: int = 300
    # Evaluation worker (scoring E2, app/evaluation, app/eval_worker.py). evaluation_threads: the API's fallback threads (only
    # with the inline worker, never under test, only with the evaluation flag); eval_worker_threads: the dedicated worker's
    # evaluation threads; eval_cad_slots: CAD-building evaluation jobs at once per process.
    evaluation_threads: int = Field(default=1, ge=0, le=4)
    eval_worker_threads: int = Field(default=2, ge=1, le=8)
    eval_cad_slots: int = Field(default=1, ge=1, le=4)
    # The test-only sleep job (app/evaluation/test_jobs.py): refused unless env is dev or test; prod refuses to start with it.
    eval_test_jobs: bool = False
    # Idle waits of an evaluation thread (dedicated, fallback), in seconds.
    eval_poll_s: float = Field(default=2.0, gt=0)
    eval_fallback_poll_s: float = Field(default=5.0, gt=0)
    # A job's lease, its renewal and the monitor's check interval (heartbeat < lease, check < heartbeat).
    eval_lease_s: float = Field(default=300.0, gt=0)
    eval_heartbeat_s: float = Field(default=60.0, gt=0)
    eval_check_s: float = Field(default=5.0, gt=0)
    # The maintenance thread: reclaim / max-wait sweeps and the presence row.
    eval_reclaim_s: float = Field(default=15.0, gt=0)
    eval_presence_s: float = Field(default=20.0, gt=0)
    # PARTROUTE_CODE_VERSION: recorded on the worker's presence row (compose passes SOURCE_REVISION); None = unknown.
    code_version: str | None = None
    # A running node's heartbeat extends its lease, but never past this many seconds after it started
    # (a hung handler is reclaimed instead of holding the node forever).
    node_max_runtime_seconds: int = 3600

    # Seed model configs reference these env vars; keys themselves never enter the DB.
    # R6: GPT (OpenAI Responses API, key env:OPENAI_API_KEY) is the seeded default; Gemini is seeded as an option.
    default_gemini_model: str = "gemini-2.5-flash"
    default_openai_model: str = "gpt-6-astra"
    # The Responses endpoint of the seeded GPT config (e.g. a gateway's https://host/v1); unset = OpenAI's own.
    default_openai_base_url: str | None = None

    cad_tolerance: float = Field(default=0.05, gt=0)

    # Native DWG (app/cad/dwg.py, LibreDWG CLI run as separate processes).
    # None = look the tools up on PATH (the server image installs them in
    # /opt/libredwg/bin). dwg_timeout_s bounds one whole read or write.
    libredwg_bin_dir: Path | None = None
    dwg_timeout_s: float = Field(default=120.0, gt=0)

    # Raster drawing recognition (app/recognition/ocr.py): the Tesseract CLI (a name looked up on PATH, or a path)
    # and an optional tessdata directory (None = the engine's own; dev machines may point it at server/var/tessdata).
    recognition_tesseract_cmd: str = "tesseract"
    recognition_tessdata_dir: Path | None = None

    # Validation repairs of one modeling run (ai/modeling_agent.run_modeling_agent's default max_repairs; BHD1 frozen
    # threshold validation_max_repairs): model replies that fail the server's parse / sketch / requirement rules.
    validation_max_repairs: int = Field(default=2, ge=0)

    # CAD tool workers (cad_engines/README.md): every design is built by the CadQuery / build123d / OCP / SimpleCADAPI
    # tools as isolated worker processes from the environments under engine_env_root (required: the API image ships
    # them; local development needs at least engine-envs/ocp). Each attempt gets a fresh folder under engine_job_root
    # (None = the system temp dir), removed afterwards; the wall time and the process group's resident memory are capped
    # per attempt (engine_job_timeout_s: single-member ocp builds and heal jobs).
    engine_env_root: Path = SERVER_DIR / "var" / "engine-envs"
    engine_job_root: Path | None = None
    engine_job_timeout_s: float = Field(default=120.0, gt=0)
    engine_job_memory_mb: int = Field(default=4096, gt=0)
    # Size caps on what a worker wrote (engine_runner, long-cad-timeouts.md "Worker files, limits and orphans"), fixed
    # from the measured artifacts of the recorded fixtures and a 50 MB import (task 11-19-modeling-feedback-and-hardening,
    # research/p1-artifact-sizes.md): result.json, each artifact / prefix / render / per-op record file (also the
    # worker's RLIMIT_FSIZE) and all of one attempt's files together. A lower value refuses large real parts.
    engine_result_max_bytes: int = Field(default=8 << 20, gt=0)
    engine_artifact_max_mb: int = Field(default=512, gt=0)
    engine_attempt_artifacts_max_mb: int = Field(default=1024, gt=0)
    # Memory gate (engine_runner._admit, AC08): the share of the host's memory (the container's limit, else the machine's)
    # kept available for the API, the database and the web server. A job starts only while that reserve plus its need is
    # available (a first job too), and its RSS cap never reaches into the reserve. The need is the deployment profile's
    # measured engine_admission_memory_mb (None: the reserve alone decides). A started job stays due its need (None: its
    # RSS cap) until it ends; what the reading does not show of it yet is taken off the next job's reading.
    engine_memory_reserve_ratio: float = Field(default=0.1, ge=0, lt=1)
    engine_admission_memory_mb: int | None = Field(default=None, gt=0)
    # Worker race (native OCP kernel design §6.1): every build of a design is a race of the allowed workers that waits
    # up to race_window_s (only a nearer root deadline shortens it); a member's job timeout is the rest of that window.
    # At most engine_max_parallel_jobs worker processes (race members, ocp builds and heal / diagnose / inspect jobs)
    # run at once in this process, across all requests.
    race_window_s: float = Field(default=180.0, ge=180)
    engine_max_parallel_jobs: int = Field(default=8, ge=1)
    # Diagnosis of a failed candidate (native OCP kernel design §7A): the ocp diagnose job and the
    # helpers' inspect jobs (diagnosis_helpers: separate from allowed_tools, helpers make no geometry; [] = none), each
    # with its own wall time; the report given to the LLM and H2 keeps at most these findings / renders / text bytes.
    diagnosis_helpers: list[Literal["simplecadapi"]] = Field(default_factory=lambda: ["simplecadapi"])
    diagnose_timeout_s: float = Field(default=30.0, gt=0)
    inspect_timeout_s: float = Field(default=60.0, gt=0)
    diagnosis_max_findings: int = Field(default=40, ge=1)
    diagnosis_max_renders: int = Field(default=4, ge=0, le=4)  # protocol.MAX_RENDERS
    diagnosis_max_text_bytes: int = Field(default=8192, ge=1)

    # Deterministic fake model when no real key is configured (dev / tests only).
    # Results are labelled simulated everywhere and never count as real runs.
    ai_simulation: bool = False
    # Explicit compatibility exceptions for saved model configs. Restart API/workers together.
    # Other OpenAI-compatible configs keep strict structured output; replies are always validated.
    ai_compatible_non_strict_config_ids: list[str] = Field(default_factory=list)
    # Model gateways per route (app/ai/providers/gemini_routing.py), each a full OpenAI-compatible base URL. Checked at use,
    # not at startup; only "configured" booleans ever leave the server. Restart API/workers together after changing one,
    # then re-run detection.
    # PARTROUTE_AI_GATEWAY_URL_GEMINI: where gemini_openai_compatible configurations send non-Google keys (official Google
    # keys never go there); unset or empty: the legacy PARTROUTE_AI_GATEWAY_URL (local .env files). The one in effect not
    # an http(s) URL: such keys fail with gateway_not_configured, no request.
    ai_gateway_url_gemini: str | None = None
    ai_gateway_url: str | None = None
    # PARTROUTE_AI_GATEWAY_URL_OPENAI: when an http(s) URL, every openai_compatible configuration's requests, detection and
    # model list go there instead of its stored base_url (https://api.openai.com/v1 for configurations made in the web).
    ai_gateway_url_openai: str | None = None
    # Generation reliability J (app/ai/retry.py): first wait before retrying a transient model failure (doubled per
    # attempt, at most 20 s; a provider's Retry-After wins when longer). Tests set 0.
    ai_retry_backoff_s: float = Field(default=2.0, ge=0, le=20)

    # Quote dates are business dates in the shop's timezone, not UTC dates.
    business_timezone: str = "Asia/Shanghai"

    # Deployed demo (GCP): `python -m app.seed` refuses PARTROUTE_ENV=prod unless demo_seed is set, and
    # then only with seed_password (from Secret Manager; never the public development password).
    demo_seed: bool = False
    seed_password: str | None = None
    # Pinned Secret Manager bundle for configurable initial role accounts.
    seed_accounts_json: SecretStr | None = None

    # Task acceptance: a submitter may not accept their own submission unless
    # this is set (demo environments only; PARTROUTE_ALLOW_SELF_REVIEW=true).
    allow_self_review: bool = False

    @model_validator(mode="after")
    def validate_runtime_environment(self) -> Settings:
        if self.env == "prod" and self.ai_simulation:
            raise ValueError("simulation_forbidden: PARTROUTE_AI_SIMULATION must be false in production")
        if self.env == "prod" and self.eval_test_jobs:
            raise ValueError("test_jobs_forbidden: PARTROUTE_EVAL_TEST_JOBS must be false in production")
        if self.eval_heartbeat_s >= self.eval_lease_s:
            raise ValueError("eval_timing: PARTROUTE_EVAL_HEARTBEAT_S must be less than PARTROUTE_EVAL_LEASE_S")
        if self.eval_check_s >= self.eval_heartbeat_s:
            raise ValueError("eval_timing: PARTROUTE_EVAL_CHECK_S must be less than PARTROUTE_EVAL_HEARTBEAT_S")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    # Provider keys (GEMINI_API_KEY, OPENAI_API_KEY …) are read from the process
    # environment by secret_ref, so load server/.env into it without overriding
    # variables that are already set (Cloud Run / Secret Manager wins).
    from dotenv import load_dotenv

    load_dotenv(SERVER_DIR / ".env", override=False)
    return Settings()


FeatureName = Literal["collaboration", "tasks", "stages", "process_modules", "template_library", "turbo_choice", "model_choice",
                      "appearance", "surface", "drawing_recognition",
                      "prompt_enhancer", "model_stage", "conversation_checkpoints", "surface_bodies", "evaluation",
                      "repair_feedback", "prompt_cleanup", "orientation", "base_facts",
                      "repair_admission", "prompt_cache", "routing"]
FEATURE_NAMES: tuple[FeatureName, ...] = get_args(FeatureName)


def effective_features(settings: Settings | None = None) -> dict[FeatureName, bool]:
    """Each deployment feature's effective value: its ``feature_<name>`` setting and the features it depends on (pure,
    Settings only: ``cad/`` and ``services/`` both read it; ``services.feature_flags.enabled`` is the usual reader)."""
    settings = settings or get_settings()
    result = {name: bool(getattr(settings, f"feature_{name}")) for name in FEATURE_NAMES}
    result["collaboration"] = result["collaboration"] and result["tasks"]
    # surface results are built from S1's curves and lofts (fill boundaries, open wires): rolling S1 back rolls them back
    result["surface_bodies"] = result["surface_bodies"] and result["surface"]
    return result
