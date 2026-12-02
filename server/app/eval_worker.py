"""The evaluation worker (scoring E2, design section 7.1): ``python -m app.eval_worker``.

One process, role ``dedicated``: ``PARTROUTE_EVAL_WORKER_THREADS`` evaluation threads with ``PARTROUTE_EVAL_CAD_SLOTS`` CAD
slots, its maintenance and sweeps threads, and ``/healthz`` on ``$PORT`` when that is set (a Cloud Run service must listen;
compose's healthcheck reads it). No workflow, agent, assistant or recognition thread: this is not ``app.worker``.

With the ``evaluation`` flag off it writes only its presence and claims nothing. SIGTERM / SIGINT only set an event; the
release runs on the main thread: no new claim, every running job of this process yielded (its attempt given back), the
executors interrupted, the threads joined for at most 8 s (``docker stop -t 10`` and Cloud Run kill at 10 s), exit 0. Run it
in exec form (``["python", "-m", "app.eval_worker"]``) so the signal reaches Python itself.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading

from . import log_setup
from .config import get_settings

log = logging.getLogger("partroute.evaluation")

#: The longest the stop waits for running executors after their release.
SHUTDOWN_S = 8.0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log_setup.quiet_http_clients()  # no model request's URL (the gateway host) in the log
    s = get_settings()
    s.validate_runtime_environment()
    from .cad import runtime_profile

    runtime_profile.require()  # evaluation work builds, checks and renders on the API's CAD stack
    if s.env != "test":  # as the API's lifespan: tests run without the ocp tool worker
        runtime_profile.require_worker()
    from .cad.dwg import dwg_runtime

    dwg_runtime(s.libredwg_bin_dir)  # probed once before any job, never inside a job's transaction
    from .db import session_scope
    from .evaluation import executors
    from .evaluation.pool import EvalPool
    from .services.feature_flags import record_rollout

    with session_scope() as db:
        record_rollout(db, source="eval_worker")
    log.info("evaluation worker: executors for %s", ", ".join(executors.load()) or "no job kind")
    port = os.environ.get("PORT")
    pool = EvalPool(role="dedicated", threads=s.eval_worker_threads, cad_slots=s.eval_cad_slots,
                    health_port=int(port) if port else None)
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    pool.start()
    done.wait()
    log.info("evaluation worker %s: stop requested", pool.worker_id)
    pool.shutdown(deadline_s=SHUTDOWN_S)
    return 0


if __name__ == "__main__":
    sys.exit(main())
