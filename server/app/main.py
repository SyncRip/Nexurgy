"""FastAPI application entry point: `uvicorn app.main:app`."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings
from .errors import install_handlers

log = logging.getLogger("partroute")

API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.validate_runtime_environment()
    from .cad import runtime_profile

    runtime_profile.api_profile.cache_clear()  # judged again with every module loaded
    runtime_profile.require()  # bare OCP 7.9.3.1.1 (OCCT 7.9.3) or no service: no other CAD stack runs
    if settings.env != "test":  # tests run builds in-process or point the tool envs elsewhere on purpose
        runtime_profile.require_worker()  # every build runs on the ocp worker: none, no service
    from .cad.dwg import dwg_runtime
    from .db import session_scope
    from .services.feature_flags import record_rollout

    # AC05: the LibreDWG probe (its tools' --version runs, cached per process) before any request or step: never inside
    # a request's or a drawing step's transaction
    dwg_runtime(settings.libredwg_bin_dir)
    with session_scope() as db:
        record_rollout(db, source="api")
    _sweep_engine_jobs()  # before this process (or its inline worker) starts any CAD job
    worker = None
    if settings.inline_worker and settings.env != "test":
        try:
            from .worker import WorkerPool

            worker = WorkerPool(threads=settings.worker_threads, agent_threads=settings.agent_threads)
            worker.start()
        except ImportError:  # worker not wired yet
            log.warning("inline worker unavailable")
    eval_pool = _start_fallback_pool(settings)
    yield
    try:
        if eval_pool is not None:
            eval_pool.shutdown(5)  # its running jobs back to the queue before the workflow threads stop
    finally:
        if worker is not None:
            worker.stop()


def _start_fallback_pool(settings):
    """Scoring E2 (design section 7.4): the evaluation fallback threads of this API process (``EvalPool(role="fallback")``),
    only with the inline worker, never under test and only while the ``evaluation`` flag is on; None otherwise. They claim
    only while no dedicated worker is seen and no user work waits. No health listener: uvicorn holds ``$PORT``. The
    executors (E4 ``redo``) are registered first (``executors.load``), so the pool's claims take their kinds."""
    from .services import feature_flags

    if not (settings.inline_worker and settings.env != "test" and feature_flags.enabled("evaluation")):
        return None
    from .evaluation import executors
    from .evaluation.pool import EvalPool

    _evaluation_log()
    executors.load()
    pool = EvalPool(role="fallback", threads=settings.evaluation_threads, cad_slots=settings.eval_cad_slots)
    pool.start()
    return pool


#: The worker processes' log line format (``eval_worker.main`` and ``worker.main``, ``logging.basicConfig``).
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def _evaluation_log() -> None:
    """Let the fallback pool's INFO lines (start and stop, yields, reclaims, releases) reach the API's log as the worker's
    do. uvicorn configures only its own loggers, so a ``partroute`` record below WARNING reaches no handler; the root and
    every other logger keep their level (no ``basicConfig``: that would turn on every library's INFO). Only
    ``partroute.evaluation`` is set to INFO; it gets its own stderr handler only when neither it nor the root has one (a root
    handler, e.g. under a test runner, already receives its records), so a line is never written twice and a second call
    adds nothing."""
    logger = logging.getLogger("partroute.evaluation")
    logger.setLevel(logging.INFO)
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        logger.addHandler(handler)


def _sweep_engine_jobs() -> None:
    """Remove the CAD job folders a dead supervisor left (``engine_runner.sweep_orphans``); never stops start-up."""
    try:
        from .cad import engine_runner

        engine_runner.sweep_orphans()
    except Exception:  # noqa: BLE001
        log.exception("engine job sweep failed")


class _DbOwner:
    """AC05: the connections a request checks out are attributed to it (method and path, no query) in the pool's hold
    log and holder list (:func:`app.db.owner`)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        from .db import owner

        with owner(f"{scope['method']} {scope['path']}"):
            await self.app(scope, receive, send)


def create_app() -> FastAPI:
    settings = get_settings()
    settings.validate_runtime_environment()
    from .cad.runtime_profile import require as require_cad_profile

    require_cad_profile()  # before the routers load OCP: another CAD stack fails here, named, not on an import
    from .api import (
        agent_executions,
        agent_profiles,
        ai,
        appearance,
        approval_requests,
        assistant,
        assemblies,
        assembly_drawings,
        assets,
        auth,
        candidates,
        collaboration,
        collaboration_actions,
        conversation_checkpoints,
        deliveries,
        diagnostics,
        drawing_documents,
        drawing_recognition,
        drawings,
        engineering_team,
        engineering_specs,
        evaluation,
        evaluations,
        execution_policy,
        files,
        knowledge,
        manufacturing,
        milestone_reviews,
        model_stage,
        notifications,
        overview,
        parts,
        process_modules,
        projects,
        prompt_enhance,
        resources,
        revisions,
        routing,
        scope_contracts,
        system,
        tasks,
        template_library,
        todos,
        workflows,
    )

    app = FastAPI(title="Nexurgy API", version="0.4.0", lifespan=lifespan)
    app.add_middleware(_DbOwner)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Retry-After"],  # AC06: a cross-origin client reads when to come back after a 503
    )
    install_handlers(app)

    @app.get("/healthz", tags=["system"])
    def healthz() -> dict:
        return {"ok": True}

    for module in (auth, projects, parts, files, revisions, drawings, manufacturing, workflows, ai, assets, tasks, approval_requests, overview,
                   template_library, todos, milestone_reviews, process_modules, notifications,
                   agent_profiles, collaboration, collaboration_actions, resources, knowledge, assistant, system,
                   engineering_specs, engineering_team, assemblies, assembly_drawings, drawing_documents, deliveries, execution_policy, agent_executions,
                   appearance, drawing_recognition, model_stage, prompt_enhance, conversation_checkpoints, scope_contracts,
                   candidates, evaluation, evaluations, diagnostics, routing):
        app.include_router(module.router, prefix=API_PREFIX)
    return app


app = create_app()
