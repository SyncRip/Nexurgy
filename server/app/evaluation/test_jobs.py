"""The test-only sleep job (scoring E2, design section 6.4): a job that proves the queue, its fences and the worker without
a model.

* :func:`test_jobs_enabled`: only with ``PARTROUTE_ENV`` ``test`` or ``dev`` **and** ``PARTROUTE_EVAL_TEST_JOBS=true``;
  ``Settings`` refuses to start with ``env = prod`` and the flag on (``validate_runtime_environment``). Product code never
  enqueues a test job; ``deploy/local/compose.yaml`` does not set the flag (only tests and the local stack drill do).
* :func:`enqueue_sleep` queues one (409 ``test_jobs_disabled`` unless enabled); ``params.test = "sleep"`` marks it, so a
  claim takes it only with test jobs on.
* :class:`SleepExecutor` sleeps ``seconds`` in 0.1 s steps (checking its interrupt unless ``ignore_interrupt``), records
  ``calls`` evenly spaced simulated call records (provider ``test``, model ``sleep``, labelled simulated, tokens unknown)
  through the job's durable sink, and returns ``succeeded`` with a ``write`` that appends one ``audit_log`` row
  ``evaluation.test_write`` for the job: the durable, cross-process count of accepted write-backs. With test jobs off it
  ends ``not_run`` / ``test_jobs_disabled`` (a backstop: the claim already skips test jobs then).

CLI (the local stack drill)::

    python -m app.evaluation.test_jobs enqueue-sleep --seconds 20 --calls 4 [--kind redo] [--cad] [--count N]
                                                     [--ignore-interrupt] [--cap-s S]

prints one job id per line and commits; exit 2 when test jobs are disabled.
"""

from __future__ import annotations

import argparse
import math
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from ..ai.trace import AiCallRecord
from ..config import get_settings
from ..errors import AppError
from ..models import EVAL_JOB_KINDS, EVAL_KINDS, EvalJob
from ..services.audit import audit
from . import queue
from .queue import ClaimedJob, ExecResult

if TYPE_CHECKING:
    from .executors import ExecContext

#: The ``ai_calls.purpose`` of the sleep job's simulated calls (no role: logged once per process on ``partroute.ai.roles``).
SLEEP_PURPOSE = "eval_test_sleep"
#: The sleep step between two interrupt checks.
STEP_S = 0.1
MAX_SECONDS = 86400.0
MAX_CALLS = 1000


def test_jobs_enabled() -> bool:
    """Test jobs run only with ``env`` test or dev and ``eval_test_jobs`` on (production refuses to start with the flag)."""
    s = get_settings()
    return s.env in ("test", "dev") and bool(s.eval_test_jobs)


def _disabled() -> AppError:
    return AppError(409, "test_jobs_disabled",
                    "test jobs need PARTROUTE_ENV test or dev and PARTROUTE_EVAL_TEST_JOBS=true")


def enqueue_sleep(db: Session, *, seconds: float, calls: int = 0, kind: str = "redo", task_kind: str | None = None,
                  cad: bool = False, ignore_interrupt: bool = False, cap_s: float | None = None, priority: int | None = None,
                  max_wait_s: float | None = None) -> uuid.UUID:
    """Queue one sleep job in the caller's transaction (the caller commits); 409 ``test_jobs_disabled`` unless test jobs are
    on. ``cad``: it holds the process's CAD slot while it runs; ``ignore_interrupt``: it never checks its interrupt (it keeps
    its thread past a hard cap); ``cap_s``: its hard cap in seconds (honoured only with test jobs on)."""
    if not test_jobs_enabled():
        raise _disabled()
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) \
            or not 0 <= seconds <= MAX_SECONDS:
        raise ValueError(f"seconds is 0-{MAX_SECONDS:g}")
    if isinstance(calls, bool) or not isinstance(calls, int) or not 0 <= calls <= MAX_CALLS:
        raise ValueError(f"calls is 0-{MAX_CALLS}")
    if cap_s is not None and (isinstance(cap_s, bool) or not isinstance(cap_s, (int, float)) or not cap_s > 0):
        raise ValueError("cap_s is a positive number")
    if kind not in EVAL_JOB_KINDS:
        raise ValueError(f"job kind {kind!r}")
    if task_kind is not None and task_kind not in EVAL_KINDS:
        raise ValueError(f"task kind {task_kind!r}")
    params = {"test": "sleep", "seconds": seconds, "calls": calls, "cad": bool(cad),
              "ignore_interrupt": bool(ignore_interrupt), "cap_s": cap_s}
    job_id = queue.enqueue(db, kind=kind, dedupe_key=f"sleep:{uuid.uuid4()}", task_kind=task_kind, priority=priority,
                           params=params, max_wait_s=max_wait_s)
    assert job_id is not None  # a fresh dedupe key
    return job_id


def _number(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return max(0.0, float(value))


def _call(n: int) -> AiCallRecord:
    return AiCallRecord(model_config_id=None, provider="test", model_id="sleep", purpose=SLEEP_PURPOSE,
                        request={"test": "sleep", "call": n}, response={"test": "sleep"}, status="ok", latency_ms=0,
                        simulated=True, created_at=datetime.now(UTC).isoformat(timespec="milliseconds"))


def _write_back(db: Session, row: EvalJob) -> None:
    """One audit row per accepted write-back: the count AC11 reads (no project: no user listing shows it)."""
    audit(db, action="evaluation.test_write", subject_type="eval_job", subject_id=row.id, user_id=None,
          data={"attempt": row.attempt})


class SleepExecutor:
    """The test-only executor of ``params.test = "sleep"`` jobs (no model: nothing is frozen at claim)."""

    def purpose_of(self, job: ClaimedJob) -> str | None:
        return None

    def run(self, ctx: ExecContext) -> ExecResult:
        if not test_jobs_enabled():
            return ExecResult(status="not_run", not_run_reason="test_jobs_disabled")
        params = ctx.job.params or {}
        seconds = min(_number(params.get("seconds")), MAX_SECONDS)
        calls = min(int(_number(params.get("calls"))), MAX_CALLS)
        obey = params.get("ignore_interrupt") is not True
        start = time.monotonic()
        end = start + seconds
        made = 0

        def due(n: int) -> float:  # the n-th call (from 1), evenly spaced inside the run
            return start + seconds * n / (calls + 1)

        while True:
            if obey:
                ctx.check()
            now = time.monotonic()
            while made < calls and now >= due(made + 1):
                ctx.record_call(_call(made + 1))
                made += 1
                if obey:
                    ctx.check()
            if now >= end and made >= calls:
                break
            next_at = end if made >= calls else min(end, due(made + 1))
            time.sleep(max(0.0, min(STEP_S, next_at - now)))
        return ExecResult(status="succeeded", summary={"seconds": seconds, "calls": made}, write=_write_back)


SLEEP = SleepExecutor()
#: ``params.test`` -> its executor (``executors.executor_for``).
TEST_EXECUTORS = {"sleep": SLEEP}


# --------------------------------------------------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.evaluation.test_jobs",
                                     description="Queue test-only evaluation jobs (env test or dev, PARTROUTE_EVAL_TEST_JOBS=true).")
    sub = parser.add_subparsers(dest="command", required=True)
    sleep = sub.add_parser("enqueue-sleep", help="queue sleep jobs; prints one job id per line")
    sleep.add_argument("--seconds", type=float, required=True)
    sleep.add_argument("--calls", type=int, default=0)
    sleep.add_argument("--kind", choices=EVAL_JOB_KINDS, default="redo")
    sleep.add_argument("--cad", action="store_true", help="hold the worker's CAD slot while it runs")
    sleep.add_argument("--ignore-interrupt", action="store_true", help="never check the interrupt")
    sleep.add_argument("--cap-s", type=float, default=None, help="the job's hard cap in seconds")
    sleep.add_argument("--count", type=int, default=1)
    args = parser.parse_args(argv)
    if not test_jobs_enabled():
        print("refused: test_jobs_disabled (PARTROUTE_ENV must be test or dev and PARTROUTE_EVAL_TEST_JOBS=true)",
              file=sys.stderr)
        return 2
    if not 1 <= args.count <= 100:
        parser.error("--count is 1-100")
    from ..db import session_scope

    with session_scope() as db:
        ids = [enqueue_sleep(db, seconds=args.seconds, calls=args.calls, kind=args.kind, cad=args.cad,
                             ignore_interrupt=args.ignore_interrupt, cap_s=args.cap_s) for _ in range(args.count)]
    for job_id in ids:
        print(job_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
